"""Sample-listening window shared by DreamStory settings and standalone use.

Embedded mode (``on_select`` given): picking a voice routes it back to the
host. Standalone mode (``on_select=None``): picking copies the voice ID to
the clipboard and shows it. Playback uses winsound on Windows; voices
without a bundled sample keep their row with playback disabled.

Lifecycle notes (round-1 review fixes): ``close()`` is idempotent, every
playback request carries a generation token so a stale worker can never
clear a newer request's state, worker callbacks reach Tk only through a
queue polled on the main thread, and standalone mode does not bind the
window as transient to a withdrawn root (which left it unmapped).
"""

from __future__ import annotations

import os
import queue
import sys
import threading
import wave
from pathlib import Path
from tkinter import Canvas, StringVar, TclError, Toplevel, ttk
from tkinter import font as tkfont
from typing import Callable

from app.voice_samples.data import SAMPLE_TEXT, VoiceSample, voice_sections


# Serializes the cancel-check + PlaySound start against SND_PURGE so a
# worker that passed the cancel check cannot start playing after a stop
# (TOCTOU). Playback itself is asynchronous; the worker waits out the
# file duration interruptibly instead of holding the lock.
# Ownership (round-2 P1-05): every started playback owns a token; only
# the current owner (or stop_sample_audio, the main-thread stop path)
# may issue the global SND_PURGE. A stale worker waking after a newer
# sample started must not purge the newer sound.
_playback_lock = threading.Lock()
_playback_owner: object | None = None


def play_sample_audio(path: Path, cancel_event: threading.Event) -> None:
    """Play a sample WAV in the worker thread unless cancelled (Windows)."""
    import winsound

    global _playback_owner
    owner = object()
    with _playback_lock:
        if cancel_event.is_set():
            return
        winsound.PlaySound(
            str(path), winsound.SND_FILENAME | winsound.SND_ASYNC
        )
        _playback_owner = owner
    try:
        with wave.open(str(path), "rb") as handle:
            duration = handle.getnframes() / float(handle.getframerate())
    except (OSError, wave.Error, ZeroDivisionError):
        duration = 0.0
    cancelled = cancel_event.wait(timeout=duration)
    with _playback_lock:
        if _playback_owner is not owner:
            return  # superseded or already stopped by the main thread
        _playback_owner = None
        if cancelled:
            winsound.PlaySound(None, winsound.SND_PURGE)


def stop_sample_audio() -> None:
    """Stop active sample playback without touching Tk state (Windows)."""
    import winsound

    global _playback_owner
    with _playback_lock:
        _playback_owner = None
        winsound.PlaySound(None, winsound.SND_PURGE)


def voice_samples_dir() -> Path:
    """Bundled sample root for source runs and PyInstaller builds alike.

    Frozen builds unpack ``--add-data`` payloads under ``sys._MEIPASS``;
    the packaging command keeps the same ``app/voice_samples/assets``
    relative layout, so both paths resolve identically.
    """
    if getattr(sys, "frozen", False):
        return Path(sys._MEIPASS) / "app" / "voice_samples" / "assets"  # type: ignore[attr-defined]
    return Path(__file__).resolve().parent / "assets"


def sample_path(provider: str, voice_id: str, root: Path | None = None) -> Path:
    filename = voice_id.replace(":", "_") + ".wav"
    return (root or voice_samples_dir()) / provider / filename


# Tk geometry sizes the client area only: the title bar sits above it
# and the Windows taskbar covers the bottom of the screen, neither of
# which winfo_screenheight() subtracts. Reserving only ~40px let the
# footer slide under the taskbar on shorter / scaled displays.
_SCREEN_RESERVE_X = 32   # side margins
_SCREEN_RESERVE_Y = 96   # title bar + taskbar + margins
_SCREEN_BOTTOM_RESERVE = 64  # taskbar + bottom margin below client area


def fit_window_geometry(
    width: int, height: int, x: int, y: int, screen_width: int, screen_height: int
) -> tuple[int, int, int, int]:
    """Clamp a desired window geometry fully inside the usable screen.

    Size is capped to the screen minus decoration/taskbar reserves
    (even if that is below the content minimum: off-screen is worse
    than scrolling), and the position is clamped so the whole client
    area, footer included, stays above the taskbar reserve.
    """
    width = min(width, max(320, screen_width - _SCREEN_RESERVE_X))
    height = min(height, max(320, screen_height - _SCREEN_RESERVE_Y))
    x = max(0, min(x, max(0, screen_width - width)))
    y = max(0, min(y, max(0, screen_height - _SCREEN_BOTTOM_RESERVE - height)))
    return width, height, x, y


class VoiceSampleDialog:
    """Voice list split into two independently scrolling panes.

    Upper pane: Gemini (30). Lower pane: Azure (Taiwan 3 + other
    Chinese 4, with sub-headings inside its scroll area). Pane titles
    stay fixed; the wheel scrolls only the pane under the pointer.
    Stacked vertically (not side by side) so the existing row layout
    and high-DPI minimum width are preserved.
    """

    def __init__(
        self,
        parent,
        *,
        current_voices: dict[str, str] | None = None,
        on_select: Callable[[str, str], None] | None = None,
        on_close: Callable[[], None] | None = None,
        standalone: bool = False,
        initial_provider: str | None = None,
        samples_root: Path | None = None,
        audio_player: Callable[[Path, threading.Event], None] | None = None,
        audio_stopper: Callable[[], None] | None = None,
    ) -> None:
        self.current_voices = dict(current_voices or {})
        self.on_select = on_select
        self.on_close = on_close
        self.standalone = standalone
        self.samples_root = samples_root
        self.audio_player = audio_player or play_sample_audio
        self.audio_stopper = audio_stopper or stop_sample_audio
        self._playing_key: tuple[str, str] | None = None
        self._cancel_event = threading.Event()
        self._generation = 0
        self._callbacks: queue.SimpleQueue[Callable[[], None]] = queue.SimpleQueue()
        self._poll_id: str | None = None
        self._play_buttons: dict[tuple[str, str], ttk.Button] = {}
        self._select_buttons: list[ttk.Button] = []
        self._name_labels: dict[tuple[str, str], ttk.Label] = {}
        self._desc_labels: list[ttk.Label] = []
        self._rows: list[ttk.Frame] = []
        self._current_labels: dict[tuple[str, str], ttk.Label] = {}
        self._section_headings: dict[str, ttk.Label] = {}
        self._last_copied: tuple[str, str] | None = None
        self._closed = False
        self._centered = False
        self._parent = parent
        self._last_wrap_width: int | None = None
        # Resolve the assets root and list sample files ONCE. The old
        # per-row sample_path() called Path(__file__).resolve() plus
        # is_file() 37 times during construction.
        root = samples_root or voice_samples_dir()
        self._samples_root_resolved = root
        self._existing_samples: set[tuple[str, str]] = set()
        for provider_name in ("gemini", "azure"):
            try:
                for entry in os.scandir(root / provider_name):
                    if entry.name.endswith(".wav"):
                        self._existing_samples.add(
                            (provider_name, entry.name[: -len(".wav")])
                        )
            except OSError:
                pass

        self.window = Toplevel(parent)
        self.window.title("聲線範例聆聽")
        if not standalone:
            self.window.transient(parent)
        self.window.resizable(True, True)
        # Provisional size only; _apply_minimum_size() derives the real
        # minimum from actual widget metrics once every row exists, so
        # high-DPI scaling cannot truncate names or crush the list.
        self._provisional_size = fit_window_geometry(
            760,
            800,
            0,
            0,
            self.window.winfo_screenwidth(),
            self.window.winfo_screenheight(),
        )[:2]
        self.window.geometry(
            f"{self._provisional_size[0]}x{self._provisional_size[1]}"
        )
        self.window.columnconfigure(0, weight=1)
        self.window.rowconfigure(1, weight=1)

        header = self._header = ttk.Frame(self.window, padding=(12, 12, 12, 4))
        header.grid(row=0, column=0, sticky="ew")
        header.columnconfigure(0, weight=1)
        intro = ttk.Label(
            header,
            text=(
                f"每支範例朗讀同一句：「{SAMPLE_TEXT}」"
                "（Gemini 由 AI Studio 網站產生、Azure 語速 0.8，"
                "生成條件不完全一致，比較時請留意；Azure 形容為主觀聽感）"
            ),
            wraplength=600,
        )
        intro.grid(row=0, column=0, sticky="ew")
        self._intro_label = intro
        hint = (
            "點「播放」聆聽；「選用此聲線」會帶回設定視窗，儲存設定後生效。"
            if on_select is not None
            else "點「播放」聆聽；「複製聲線 ID」會把 ID 複製到剪貼簿。"
        )
        self.status = StringVar(value=hint)
        status_label = ttk.Label(
            header, textvariable=self.status, foreground="#b45309", wraplength=600
        )
        status_label.grid(row=1, column=0, sticky="ew", pady=(4, 0))
        self._status_label = status_label

        content = self._content = ttk.Frame(self.window, padding=(12, 4, 12, 12))
        content.grid(row=1, column=0, sticky="nsew")
        content.columnconfigure(0, weight=1)
        # Gemini has 30 voices, Azure 7: give Gemini the larger share,
        # but keep Azure tall enough to browse without much scrolling.
        content.rowconfigure(0, weight=3)
        content.rowconfigure(1, weight=2)

        sections = voice_sections()
        self._canvases: dict[str, Canvas] = {}
        self._scrollbars: dict[str, ttk.Scrollbar] = {}
        self._rows_frames: dict[str, ttk.Frame] = {}
        self._pane_headings: dict[str, ttk.Label] = {}
        self._scroll_tags: dict[str, str] = {}
        panes = (
            ("gemini", "Gemini 預建聲線（30）", (sections[0],), False),
            ("azure", "Azure 聲線（7）", sections[1:], True),
        )
        for pane_row, (provider, title, pane_sections, sub_headings) in enumerate(panes):
            pane = ttk.Frame(content)
            pane.grid(row=pane_row, column=0, sticky="nsew",
                      pady=(0, 6) if pane_row == 0 else (6, 0))
            pane.columnconfigure(0, weight=1)
            pane.rowconfigure(1, weight=1)
            # Fixed pane title: outside the canvas, never scrolls away.
            heading = ttk.Label(pane, text=title)
            heading.grid(row=0, column=0, sticky="w", pady=(4, 4))
            self._pane_headings[provider] = heading
            if not sub_headings:
                self._section_headings[pane_sections[0].key] = heading

            # height=1: requested height must not fight the 3:2 grid
            # weights that divide space between the two panes.
            canvas = Canvas(pane, highlightthickness=0, height=1)
            canvas.grid(row=1, column=0, sticky="nsew")
            scrollbar = ttk.Scrollbar(pane, orient="vertical", command=canvas.yview)
            scrollbar.grid(row=1, column=1, sticky="ns")
            canvas.configure(yscrollcommand=scrollbar.set)
            rows_frame = ttk.Frame(canvas)
            rows_window = canvas.create_window((0, 0), window=rows_frame, anchor="nw")
            # Same-value guards: configure->relayout->configure must
            # terminate even if the platform re-fires Configure.
            def _sync_scrollregion(_event, c=canvas):
                region = c.bbox("all")
                if region is not None and tuple(
                    int(v) for v in str(c.cget("scrollregion")).split()
                ) != tuple(region):
                    c.configure(scrollregion=region)

            def _sync_rows_width(event, c=canvas, w=rows_window):
                if int(c.itemcget(w, "width")) != event.width:
                    c.itemconfigure(w, width=event.width)

            rows_frame.bind("<Configure>", _sync_scrollregion)
            canvas.bind("<Configure>", _sync_rows_width)
            rows_frame.columnconfigure(0, weight=1)
            self._canvases[provider] = canvas
            self._scrollbars[provider] = scrollbar
            self._rows_frames[provider] = rows_frame

            row_index = 0
            for section in pane_sections:
                if sub_headings:
                    sub = ttk.Label(rows_frame, text=section.title)
                    sub.grid(row=row_index, column=0, sticky="w", pady=(10, 4))
                    self._section_headings[section.key] = sub
                    row_index += 1
                for voice in section.voices:
                    self._add_row(rows_frame, row_index, voice)
                    row_index += 1

            # One bind tag per pane so the wheel scrolls only the pane
            # under the pointer; applied to every child (names,
            # descriptions, buttons, canvas), not just row frames.
            tag = f"DreamStoryVoiceSamplesScroll{provider}{id(self)}"
            self._scroll_tags[provider] = tag
            self.window.bind_class(
                tag, "<MouseWheel>",
                lambda event, p=provider: self._scroll_rows(p, event),
            )
            self.window.bind_class(
                tag, "<Button-4>",
                lambda _e, p=provider: self._scroll_units(p, -3),
            )
            self.window.bind_class(
                tag, "<Button-5>",
                lambda _e, p=provider: self._scroll_units(p, 3),
            )
            self._apply_scroll_tag(pane, tag)

        footer = self._footer = ttk.Frame(self.window, padding=(12, 0, 12, 12))
        footer.grid(row=2, column=0, sticky="ew")
        footer.columnconfigure(0, weight=1)
        ttk.Button(footer, text="關閉", command=self.close).grid(row=0, column=1, sticky="e")
        self.window.protocol("WM_DELETE_WINDOW", self.close)
        self.window.bind("<Configure>", self._on_window_configure)
        self._apply_minimum_size()
        self._poll_id = self.window.after(50, self._poll_callbacks)
        if initial_provider:
            self.window.after_idle(lambda: self.scroll_to_provider(initial_provider))
        # First open must come to the front explicitly: on Windows a
        # transient child created without position/lift can open fully
        # behind the (same-width) settings window, so the button looks
        # dead. bring_to_front() already did this for reopens only.
        self.window.after_idle(self._show_window)

    def _show_window(self) -> None:
        if self._closed:
            return
        try:
            self.window.deiconify()
            if not self._centered:
                self._center_on_screen()
            self.window.lift()
            # focus_set, not focus_force: force can fight Windows
            # foreground rules; the window is transient to settings.
            self.window.focus_set()
        except TclError:
            pass

    def _center_on_screen(self) -> None:
        """Centre using the *laid-out* size, once, at first show.

        _apply_minimum_size() runs in __init__ before the window is
        mapped: its geometry is computed from requested sizes of
        not-yet-realised ttk widgets, which on Windows (theme fonts,
        scaling) can differ from the final size -- the window then
        grows/shrinks from the pre-computed top-left corner and ends
        up visibly off-centre (Gavin: '置中看不出成效'). _show_window
        runs via after_idle, so by here layout has settled; measure
        the actual size (and requested size, in case the window
        manager has not applied minsize yet) and centre that.
        update_idletasks() here is a single idle-time layout pass,
        not inside the button callback that froze on Windows.
        """
        self._centered = True
        self.window.update_idletasks()
        screen_width = self.window.winfo_screenwidth()
        screen_height = self.window.winfo_screenheight()
        # Desired size is the provisional 760x800 unless content
        # minimums demand more. If the laid-out window already came
        # up larger than that (theme/scaling grew it), centre the
        # actual size; if it came up smaller (geometry not yet
        # applied at measure time), keep the desired size -- never
        # shrink the dialog below its designed size.
        width = max(
            self._provisional_size[0],
            self._min_size[0],
            self.window.winfo_width(),
        )
        height = max(
            self._provisional_size[1],
            self._min_size[1],
            self.window.winfo_height(),
        )
        x = (screen_width - width) // 2
        y = (screen_height - height) // 2
        width, height, x, y = fit_window_geometry(
            width, height, x, y, screen_width, screen_height
        )
        self.window.geometry(f"{width}x{height}+{x}+{y}")
        # One verification pass after the window manager has actually
        # placed the window (decorations can offset the client area
        # from the requested +x+y, especially on Windows).
        self.window.after_idle(self._verify_centered)

    def _verify_centered(self) -> None:
        if self._closed:
            return
        try:
            self.window.update_idletasks()
            width = self.window.winfo_width()
            height = self.window.winfo_height()
            if width <= 1 or height <= 1:
                return
            screen_width = self.window.winfo_screenwidth()
            screen_height = self.window.winfo_screenheight()
            # Only correct when the window fits with room to centre;
            # clamped (oversized) windows stay clamped by design.
            if width > screen_width - _SCREEN_RESERVE_X:
                return
            if height > screen_height - _SCREEN_RESERVE_Y:
                return
            error_x = (self.window.winfo_rootx() + width // 2) - screen_width // 2
            error_y = (self.window.winfo_rooty() + height // 2) - screen_height // 2
            if abs(error_x) <= 2 and abs(error_y) <= 2:
                return
            x = self.window.winfo_rootx() - error_x
            y = self.window.winfo_rooty() - error_y
            width, height, x, y = fit_window_geometry(
                width, height, x, y, screen_width, screen_height
            )
            self.window.geometry(f"{width}x{height}+{x}+{y}")
        except TclError:
            pass

    def _on_window_configure(self, event) -> None:
        # Only the toplevel's own resize, only when width changed:
        # updating intro/status wraplength cannot resize the window,
        # so this cannot feed back into itself.
        if event.widget is not self.window or self._closed:
            return
        if event.width == self._last_wrap_width or event.width <= 1:
            return
        self._last_wrap_width = event.width
        wrap = max(40, event.width - 28)
        for label in (self._intro_label, self._status_label):
            if int(label.cget("wraplength")) != wrap:
                label.configure(wraplength=wrap)

    def _apply_minimum_size(self) -> None:
        """Minimum size from real metrics (round-2 P2-01).

        Width: widest name (or a readable description column), the
        'currently selected' mark, both row buttons at their requested
        widths, scrollbar and all padding. Height: header + footer at
        that width plus at least three rows of list, so scaling up the
        fonts grows the minimum instead of crushing the canvas to a
        few pixels. Capped to the screen so the window stays usable.
        """
        measure = tkfont.nametofont("TkDefaultFont").measure
        text_column = max(
            max(
                measure(voice.display_name)
                for section in voice_sections()
                for voice in section.voices
            ),
            measure("聲線範例聆聽範例"),
        )
        min_width = (
            text_column
            + max(measure("目前選用"), measure("已複製"))
            + max(button.winfo_reqwidth() for button in self._play_buttons.values())
            + max(button.winfo_reqwidth() for button in self._select_buttons)
            + self._scrollbars["gemini"].winfo_reqwidth()
            + 24  # content padding
            + 8   # row padding
            + 22  # gaps between text/mark/buttons
            + 16  # buffer (font metrics differ slightly on Windows)
        )
        # Measure header/footer/rows as they will lay out at min width.
        for label in (self._intro_label, self._status_label):
            label.configure(wraplength=max(40, min_width - 28))
        # No update_idletasks(): forcing a full layout/redraw of ~250
        # widgets inside the button callback is another freeze
        # suspect on Windows. winfo_req* computes requested sizes
        # on demand without pumping the event loop.
        try:
            scaling = float(self.window.tk.call("tk", "scaling"))
        except (TclError, ValueError):
            scaling = 1.333
        row_heights = sorted(row.winfo_reqheight() for row in self._rows)
        # Combined list height for both panes (split 3:2 by grid
        # weights), so neither pane collapses at the minimum size.
        pane_list_height = max(3 * row_heights[len(row_heights) // 2], int(160 * scaling))
        pane_headings = sum(
            heading.winfo_reqheight() + 8
            for heading in self._pane_headings.values()
        )
        min_height = (
            self._header.winfo_reqheight()
            + self._footer.winfo_reqheight()
            + 16  # content vertical padding
            + 12  # gap between panes
            + pane_headings
            + 2 * pane_list_height
        )
        screen_width = self.window.winfo_screenwidth()
        screen_height = self.window.winfo_screenheight()
        # Cap the minimum itself to the usable screen: a minsize taller
        # than the display forces the footer off-screen no matter where
        # the window is placed.
        min_width, min_height = fit_window_geometry(
            min_width, min_height, 0, 0, screen_width, screen_height
        )[:2]
        self._min_size = (min_width, min_height)
        self.window.minsize(min_width, min_height)
        width = max(self._provisional_size[0], min_width)
        height = max(self._provisional_size[1], min_height)
        # Explicit position, centred on the screen (Gavin's call, not
        # on the parent): without +x+y Windows may place the window
        # behind the parent, and parent-centring could push the
        # footer below the visible area.
        x = (screen_width - width) // 2
        y = (screen_height - height) // 2
        width, height, x, y = fit_window_geometry(
            width, height, x, y, screen_width, screen_height
        )
        self.window.geometry(f"{width}x{height}+{x}+{y}")

    # -- scrolling ------------------------------------------------------
    def _apply_scroll_tag(self, widget, tag: str) -> None:
        try:
            tags = widget.bindtags()
        except TclError:
            return
        if tag not in tags:
            widget.bindtags((tag, *tags))
        for child in widget.winfo_children():
            self._apply_scroll_tag(child, tag)

    def _scroll_units(self, provider: str, steps: int):
        self._canvases[provider].yview_scroll(steps, "units")
        return "break"

    def _scroll_rows(self, provider: str, event):
        steps = -int(event.delta / 120)
        if steps == 0 and event.delta:
            steps = 1 if event.delta < 0 else -1
        return self._scroll_units(provider, steps)

    def scroll_to_provider(self, provider: str) -> None:
        """Bring the given provider's pane to its top (directly visible).

        Both panes are always on screen now, so positioning means
        resetting that pane's own scroll to the first voice.
        """
        if self._closed:
            return
        key = "gemini" if provider == "gemini" else "azure"
        canvas = self._canvases.get(key)
        if canvas is None:
            return
        canvas.yview_moveto(0.0)

    def refresh_current_voices(self, current_voices: dict[str, str]) -> None:
        """Sync 'currently selected' marks in place (no raise/scroll)."""
        if self._closed:
            return
        self.current_voices = dict(current_voices)
        self._refresh_current_labels()

    def bring_to_front(self, current_voices: dict[str, str] | None = None,
                       provider: str | None = None) -> None:
        """Reuse the single instance: refresh marks, raise, reposition."""
        if self._closed:
            return
        if current_voices is not None:
            self.refresh_current_voices(current_voices)
        self._show_window()
        if provider:
            self.scroll_to_provider(provider)

    # -- rows ------------------------------------------------------------
    def _add_row(self, parent, index: int, voice: VoiceSample) -> None:
        key = (voice.provider, voice.voice_id)
        row = ttk.Frame(parent, padding=(4, 3))
        self._rows.append(row)
        row.grid(row=index, column=0, sticky="ew")
        row.columnconfigure(0, weight=1)

        text_frame = ttk.Frame(row)
        text_frame.grid(row=0, column=0, sticky="ew")
        text_frame.columnconfigure(0, weight=1)
        name_label = ttk.Label(text_frame, text=voice.display_name)
        name_label.grid(row=0, column=0, sticky="w")
        self._name_labels[key] = name_label
        desc_label = ttk.Label(
            text_frame, text=voice.description, foreground="#555555"
        )
        desc_label.grid(row=1, column=0, sticky="ew")
        self._desc_labels.append(desc_label)
        # No per-label <Configure> wraplength handlers: 39 of them
        # formed a configure->relayout->configure chain that is a
        # prime suspect for the Windows main-thread freeze. Short
        # descriptions do not need wrapping; intro/status wrap is
        # updated once per window resize (guarded, see below).
        current_label = ttk.Label(row, text="")
        current_label.grid(row=0, column=1, sticky="e", padx=(8, 0))
        self._current_labels[key] = current_label

        has_sample = (
            voice.provider,
            voice.voice_id.replace(":", "_"),
        ) in self._existing_samples
        play_button = ttk.Button(
            row,
            text="播放" if has_sample else "無範例",
            state="normal" if has_sample else "disabled",
            command=lambda v=voice: self._toggle_play(v),
        )
        play_button.grid(row=0, column=2, padx=(8, 0))
        self._play_buttons[key] = play_button
        select_button = ttk.Button(
            row,
            text="選用此聲線" if self.on_select is not None else "複製聲線 ID",
            command=lambda v=voice: self._select(v),
        )
        select_button.grid(row=0, column=3, padx=(6, 0))
        self._select_buttons.append(select_button)
        # Only this row's mark (was: refresh all rows per row, O(n^2)
        # widget configures during construction).
        current_label.configure(text=self._current_text(voice.provider, voice.voice_id))

    def _current_text(self, provider: str, voice_id: str) -> str:
        if self.on_select is not None:
            return "目前選用" if self.current_voices.get(provider) == voice_id else ""
        return "已複製" if self._last_copied == (provider, voice_id) else ""

    def _refresh_current_labels(self) -> None:
        for (provider, voice_id), label in self._current_labels.items():
            label.configure(text=self._current_text(provider, voice_id))

    # -- playback ---------------------------------------------------------
    def _toggle_play(self, voice: VoiceSample) -> None:
        key = (voice.provider, voice.voice_id)
        if self._playing_key == key:
            self._stop_playback()
            self.status.set("已停止播放。")
            return
        self._stop_playback()
        path = sample_path(voice.provider, voice.voice_id, self.samples_root)
        if not path.is_file():
            self.status.set("此聲線尚無範例音檔。")
            return
        self._generation += 1
        generation = self._generation
        cancel_event = threading.Event()
        self._cancel_event = cancel_event
        self._playing_key = key
        self._refresh_play_buttons()
        self.status.set(f"播放中：{voice.display_name}（再點一次停止）")

        def play() -> None:
            error = False
            try:
                self.audio_player(path, cancel_event)
            except Exception:
                # winsound is Windows-only; surface that instead of crashing.
                error = True
            self._callbacks.put(
                lambda: self._playback_finished(generation, voice, error)
            )

        threading.Thread(target=play, name="dreamstory-voice-sample", daemon=True).start()

    def _poll_callbacks(self) -> None:
        """Drain worker callbacks on the Tk main thread."""
        if self._closed:
            return
        while True:
            try:
                callback = self._callbacks.get_nowait()
            except queue.Empty:
                break
            callback()
        if not self._closed:
            self._poll_id = self.window.after(50, self._poll_callbacks)

    def _playback_finished(self, generation: int, voice: VoiceSample,
                           error: bool) -> None:
        # A stale worker (superseded by stop/replay) must not clear the
        # newer request's state or overwrite its status.
        if self._closed or generation != self._generation:
            return
        self._playing_key = None
        self._refresh_play_buttons()
        if error:
            self.status.set("播放失敗；範例播放需要 Windows 音效支援。")
        elif self._cancel_event.is_set():
            self.status.set("已停止播放。")
        else:
            self.status.set(f"已播完：{voice.display_name}")

    def _stop_playback(self) -> None:
        # Invalidate any in-flight worker callback before stopping.
        self._generation += 1
        self._cancel_event.set()
        if self._playing_key is not None:
            try:
                self.audio_stopper()
            except Exception:
                pass
        self._playing_key = None
        if not self._closed:
            self._refresh_play_buttons()

    def _refresh_play_buttons(self) -> None:
        for key, button in self._play_buttons.items():
            if str(button.cget("state")) == "disabled":
                continue
            button.configure(text="停止" if key == self._playing_key else "播放")

    # -- selection ---------------------------------------------------------
    def _select(self, voice: VoiceSample) -> None:
        if self.on_select is not None:
            self.current_voices[voice.provider] = voice.voice_id
            self._refresh_current_labels()
            self.on_select(voice.provider, voice.voice_id)
            self.status.set(
                f"已選用 {voice.voice_id}，帶回設定視窗；記得按「儲存設定」。"
            )
        else:
            self._last_copied = (voice.provider, voice.voice_id)
            self._refresh_current_labels()
            self.window.clipboard_clear()
            self.window.clipboard_append(voice.voice_id)
            self.status.set(f"聲線 ID：{voice.voice_id}（已複製到剪貼簿）")

    # -- lifecycle -----------------------------------------------------------
    def close(self) -> None:
        """Idempotent: safe from footer, WM_DELETE, and parent cleanup."""
        if self._closed:
            return
        self._closed = True
        self._stop_playback()
        if self._poll_id is not None:
            try:
                self.window.after_cancel(self._poll_id)
            except TclError:
                pass
            self._poll_id = None
        for tag in self._scroll_tags.values():
            for sequence in ("<MouseWheel>", "<Button-4>", "<Button-5>"):
                try:
                    self.window.unbind_class(tag, sequence)
                except TclError:
                    pass
        try:
            self.window.destroy()
        except TclError:
            pass
        if self.on_close is not None:
            self.on_close()
