"""Sample-listening window shared by DreamStory settings and standalone use.

Embedded mode (``on_select`` given): picking a voice routes it back to the
host. Standalone mode (``on_select=None``): picking copies the voice ID to
the clipboard and shows it. Playback uses winsound on Windows; voices
without a bundled sample keep their row with playback disabled.
"""

from __future__ import annotations

import sys
import threading
from pathlib import Path
from tkinter import Canvas, StringVar, TclError, Toplevel, ttk
from typing import Callable

from app.voice_samples.data import SAMPLE_TEXT, VoiceSample, voice_sections


def play_sample_audio(path: Path, cancel_event: threading.Event) -> None:
    """Play a sample WAV in the worker thread unless cancelled (Windows)."""
    if cancel_event.is_set():
        return
    import winsound

    winsound.PlaySound(str(path), winsound.SND_FILENAME)


def stop_sample_audio() -> None:
    """Stop active sample playback without touching Tk state (Windows)."""
    import winsound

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
        samples_root: Path | None = None,
        audio_player: Callable[[Path, threading.Event], None] | None = None,
        audio_stopper: Callable[[], None] | None = None,
    ) -> None:
        self.current_voices = dict(current_voices or {})
        self.on_select = on_select
        self.samples_root = samples_root
        self.audio_player = audio_player or play_sample_audio
        self.audio_stopper = audio_stopper or stop_sample_audio
        self._playing_key: tuple[str, str] | None = None
        self._cancel_event = threading.Event()
        self._play_buttons: dict[tuple[str, str], ttk.Button] = {}
        self._current_labels: dict[tuple[str, str], ttk.Label] = {}
        self._closed = False

        self.window = Toplevel(parent)
        self.window.title("聲線範例聆聽")
        self.window.transient(parent)
        self.window.resizable(True, True)
        width = min(680, max(500, self.window.winfo_screenwidth() - 80))
        height = min(800, max(440, self.window.winfo_screenheight() - 80))
        self.window.geometry(f"{width}x{height}")
        self.window.minsize(min(500, width), min(380, height))
        self.window.columnconfigure(0, weight=1)
        self.window.rowconfigure(1, weight=1)

        header = ttk.Frame(self.window, padding=(12, 12, 12, 4))
        header.grid(row=0, column=0, sticky="ew")
        header.columnconfigure(0, weight=1)
        intro = ttk.Label(
            header, text=f"每支範例朗讀同一句：「{SAMPLE_TEXT}」", wraplength=600
        )
        intro.grid(row=0, column=0, sticky="ew")
        intro.bind(
            "<Configure>",
            lambda event: intro.configure(wraplength=max(160, event.width - 4)),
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
        status_label.bind(
            "<Configure>",
            lambda event: status_label.configure(wraplength=max(160, event.width - 4)),
        )

        content = ttk.Frame(self.window, padding=(12, 4, 12, 12))
        content.grid(row=1, column=0, sticky="nsew")
        content.columnconfigure(0, weight=1)
        content.rowconfigure(0, weight=1)
        canvas = Canvas(content, highlightthickness=0)
        canvas.grid(row=0, column=0, sticky="nsew")
        scrollbar = ttk.Scrollbar(content, orient="vertical", command=canvas.yview)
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
        self._scroll_tag = f"DreamStoryVoiceSamplesScroll{id(self)}"
        self.window.bind_class(self._scroll_tag, "<MouseWheel>", self._scroll_rows)
        rows_frame.columnconfigure(0, weight=1)

        row_index = 0
        for section in voice_sections():
            heading = ttk.Label(rows_frame, text=section.title)
            heading.grid(row=row_index, column=0, sticky="w", pady=(10, 4))
            heading.bindtags((self._scroll_tag, *heading.bindtags()))
            row_index += 1
            for voice in section.voices:
                self._add_row(rows_frame, row_index, voice)
                row_index += 1

        footer = ttk.Frame(self.window, padding=(12, 0, 12, 12))
        footer.grid(row=2, column=0, sticky="ew")
        footer.columnconfigure(0, weight=1)
        ttk.Button(footer, text="關閉", command=self.close).grid(row=0, column=1, sticky="e")
        self.window.protocol("WM_DELETE_WINDOW", self.close)

    def _add_row(self, parent, index: int, voice: VoiceSample) -> None:
        key = (voice.provider, voice.voice_id)
        row = ttk.Frame(parent, padding=(4, 3))
        row.grid(row=index, column=0, sticky="ew")
        row.columnconfigure(0, weight=1)
        row.bindtags((self._scroll_tag, *row.bindtags()))

        text_frame = ttk.Frame(row)
        text_frame.grid(row=0, column=0, sticky="ew")
        text_frame.columnconfigure(0, weight=1)
        ttk.Label(text_frame, text=voice.display_name).grid(row=0, column=0, sticky="w")
        desc_label = ttk.Label(
            text_frame, text=voice.description, foreground="#555555", wraplength=340
        )
        desc_label.grid(row=1, column=0, sticky="ew")
        desc_label.bind(
            "<Configure>",
            lambda event, label=desc_label: label.configure(
                wraplength=max(120, event.width - 4)
            ),
        )
        current_label = ttk.Label(
            row,
            text="目前選用"
            if self.current_voices.get(voice.provider) == voice.voice_id
            else "",
        )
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
        ttk.Button(
            row,
            text="選用此聲線" if self.on_select is not None else "複製聲線 ID",
            command=lambda v=voice: self._select(v),
        ).grid(row=0, column=3, padx=(6, 0))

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
        self._cancel_event = threading.Event()
        cancel_event = self._cancel_event
        self._playing_key = key
        self._refresh_play_buttons()
        self.status.set(f"播放中：{voice.display_name}（再點一次停止）")

        def play() -> None:
            try:
                self.audio_player(path, cancel_event)
            except Exception:
                # winsound is Windows-only; surface that instead of crashing.
                self._after_safely(
                    lambda: self.status.set("播放失敗；範例播放需要 Windows 音效支援。")
                )
            finally:
                if self._playing_key == key:
                    self._after_safely(self._playback_finished)

        threading.Thread(target=play, name="dreamstory-voice-sample", daemon=True).start()

    def _after_safely(self, callback) -> None:
        """Schedule on the Tk thread; ignore a window already gone."""
        if self._closed:
            return
        try:
            self.window.after(0, callback)
        except (RuntimeError, TclError):
            pass

    def _playback_finished(self) -> None:
        self._playing_key = None
        self._refresh_play_buttons()

    def _stop_playback(self) -> None:
        self._cancel_event.set()
        if self._playing_key is not None:
            try:
                self.audio_stopper()
            except Exception:
                pass
        self._playing_key = None
        self._refresh_play_buttons()

    def _refresh_play_buttons(self) -> None:
        for key, button in self._play_buttons.items():
            if str(button.cget("state")) == "disabled":
                continue
            button.configure(text="停止" if key == self._playing_key else "播放")

    def _select(self, voice: VoiceSample) -> None:
        self.current_voices[voice.provider] = voice.voice_id
        for (provider, voice_id), label in self._current_labels.items():
            label.configure(
                text="目前選用"
                if self.current_voices.get(provider) == voice_id
                else ""
            )
        if self.on_select is not None:
            self.on_select(voice.provider, voice.voice_id)
            self.status.set(
                f"已選用 {voice.voice_id}，帶回設定視窗；記得按「儲存設定」。"
            )
        else:
            self.window.clipboard_clear()
            self.window.clipboard_append(voice.voice_id)
            self.status.set(f"聲線 ID：{voice.voice_id}（已複製到剪貼簿）")

    def _scroll_rows(self, event):
        steps = -int(event.delta / 120)
        if steps == 0 and event.delta:
            steps = 1 if event.delta < 0 else -1
        self._canvas.yview_scroll(steps, "units")
        return "break"

    def close(self) -> None:
        self._closed = True
        self._stop_playback()
        self.window.unbind_class(self._scroll_tag, "<MouseWheel>")
        self.window.destroy()
