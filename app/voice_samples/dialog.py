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


class VoiceSampleDialog:
    """Scrollable three-section voice list with play/stop and pick actions."""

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

        self.window = Toplevel(parent)
        self.window.title("聲線範例聆聽")
        if not standalone:
            self.window.transient(parent)
        self.window.resizable(True, True)
        # Provisional size only; _apply_minimum_size() derives the real
        # minimum from actual widget metrics once every row exists, so
        # high-DPI scaling cannot truncate names or crush the list.
        self._provisional_size = (
            min(760, max(440, self.window.winfo_screenwidth() - 80)),
            min(800, max(440, self.window.winfo_screenheight() - 80)),
        )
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
        intro.bind(
            "<Configure>",
            lambda event: intro.configure(wraplength=max(40, event.width - 4)),
        )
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
        status_label.bind(
            "<Configure>",
            lambda event: status_label.configure(wraplength=max(40, event.width - 4)),
        )

        content = self._content = ttk.Frame(self.window, padding=(12, 4, 12, 12))
        content.grid(row=1, column=0, sticky="nsew")
        content.columnconfigure(0, weight=1)
        content.rowconfigure(0, weight=1)
        canvas = Canvas(content, highlightthickness=0)
        canvas.grid(row=0, column=0, sticky="nsew")
        scrollbar = self._scrollbar = ttk.Scrollbar(content, orient="vertical", command=canvas.yview)
        scrollbar.grid(row=0, column=1, sticky="ns")
        canvas.configure(yscrollcommand=scrollbar.set)
        rows_frame = ttk.Frame(canvas)
        rows_window = canvas.create_window((0, 0), window=rows_frame, anchor="nw")
        rows_frame.bind(
            "<Configure>",
            lambda _event: canvas.configure(scrollregion=canvas.bbox("all")),
        )
        canvas.bind(
            "<Configure>",
            lambda event: canvas.itemconfigure(rows_window, width=event.width),
        )
        self._canvas = canvas
        self._rows_frame = rows_frame
        self._scroll_tag = f"DreamStoryVoiceSamplesScroll{id(self)}"
        self.window.bind_class(self._scroll_tag, "<MouseWheel>", self._scroll_rows)
        self.window.bind_class(
            self._scroll_tag, "<Button-4>", lambda _e: self._scroll_units(-3)
        )
        self.window.bind_class(
            self._scroll_tag, "<Button-5>", lambda _e: self._scroll_units(3)
        )
        rows_frame.columnconfigure(0, weight=1)

        row_index = 0
        for section in voice_sections():
            heading = ttk.Label(rows_frame, text=section.title)
            heading.grid(row=row_index, column=0, sticky="w", pady=(10, 4))
            self._section_headings[section.key] = heading
            row_index += 1
            for voice in section.voices:
                self._add_row(rows_frame, row_index, voice)
                row_index += 1
        # Wheel scrolling must work over every child (names, descriptions,
        # buttons, canvas), not just the row frames.
        self._apply_scroll_tag(self.window)

        footer = self._footer = ttk.Frame(self.window, padding=(12, 0, 12, 12))
        footer.grid(row=2, column=0, sticky="ew")
        footer.columnconfigure(0, weight=1)
        ttk.Button(footer, text="關閉", command=self.close).grid(row=0, column=1, sticky="e")
        self.window.protocol("WM_DELETE_WINDOW", self.close)
        self._apply_minimum_size()
        self._poll_id = self.window.after(50, self._poll_callbacks)
        if initial_provider:
            self.window.after_idle(lambda: self.scroll_to_provider(initial_provider))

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
            + self._scrollbar.winfo_reqwidth()
            + 24  # content padding
            + 8   # row padding
            + 22  # gaps between text/mark/buttons
            + 16  # buffer (font metrics differ slightly on Windows)
        )
        # Measure header/footer/rows as they will lay out at min width.
        for label in self._desc_labels:
            label.configure(wraplength=max(40, text_column - 4))
        for label in (self._intro_label, self._status_label):
            label.configure(wraplength=max(40, min_width - 28))
        self.window.update_idletasks()
        try:
            scaling = float(self.window.tk.call("tk", "scaling"))
        except (TclError, ValueError):
            scaling = 1.333
        row_heights = sorted(row.winfo_reqheight() for row in self._rows)
        list_height = max(3 * row_heights[0], int(160 * scaling))
        min_height = (
            self._header.winfo_reqheight()
            + self._footer.winfo_reqheight()
            + 16  # content vertical padding
            + list_height
        )
        min_height = min(
            min_height, max(380, self.window.winfo_screenheight() - 80)
        )
        self._min_size = (min_width, min_height)
        self.window.minsize(min_width, min_height)
        width = max(self._provisional_size[0], min_width)
        height = max(self._provisional_size[1], min_height)
        width = min(width, max(min_width, self.window.winfo_screenwidth() - 40))
        height = min(
            height, max(min_height, self.window.winfo_screenheight() - 40)
        )
        self.window.geometry(f"{width}x{height}")

    # -- scrolling ------------------------------------------------------
    def _apply_scroll_tag(self, widget) -> None:
        try:
            tags = widget.bindtags()
        except TclError:
            return
        if self._scroll_tag not in tags:
            widget.bindtags((self._scroll_tag, *tags))
        for child in widget.winfo_children():
            self._apply_scroll_tag(child)

    def _scroll_units(self, steps: int):
        self._canvas.yview_scroll(steps, "units")
        return "break"

    def _scroll_rows(self, event):
        steps = -int(event.delta / 120)
        if steps == 0 and event.delta:
            steps = 1 if event.delta < 0 else -1
        return self._scroll_units(steps)

    def scroll_to_provider(self, provider: str) -> None:
        """Position the list at the given provider's section."""
        if self._closed:
            return
        key = "gemini" if provider == "gemini" else "azure-tw"
        heading = self._section_headings.get(key)
        if heading is None:
            return
        self.window.update_idletasks()
        total = self._rows_frame.winfo_height()
        if total > 0:
            self._canvas.yview_moveto(max(0.0, heading.winfo_y() / total))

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
        self.window.deiconify()
        self.window.lift()
        self.window.focus_force()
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
            text_frame, text=voice.description, foreground="#555555", wraplength=340
        )
        desc_label.grid(row=1, column=0, sticky="ew")
        self._desc_labels.append(desc_label)
        desc_label.bind(
            "<Configure>",
            lambda event, label=desc_label: label.configure(
                wraplength=max(40, event.width - 4)
            ),
        )
        current_label = ttk.Label(row, text="")
        current_label.grid(row=0, column=1, sticky="e", padx=(8, 0))
        self._current_labels[key] = current_label

        path = sample_path(voice.provider, voice.voice_id, self.samples_root)
        play_button = ttk.Button(
            row,
            text="播放" if path.is_file() else "無範例",
            state="normal" if path.is_file() else "disabled",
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
        self._refresh_current_labels()

    def _refresh_current_labels(self) -> None:
        for (provider, voice_id), label in self._current_labels.items():
            if self.on_select is not None:
                text = (
                    "目前選用"
                    if self.current_voices.get(provider) == voice_id
                    else ""
                )
            else:
                text = (
                    "已複製"
                    if self._last_copied == (provider, voice_id)
                    else ""
                )
            label.configure(text=text)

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
        for sequence in ("<MouseWheel>", "<Button-4>", "<Button-5>"):
            try:
                self.window.unbind_class(self._scroll_tag, sequence)
            except TclError:
                pass
        try:
            self.window.destroy()
        except TclError:
            pass
        if self.on_close is not None:
            self.on_close()
