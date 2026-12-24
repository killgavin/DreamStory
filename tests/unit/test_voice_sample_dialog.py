"""Voice-sample tool: catalogue integrity, bundled files, dialog, standalone."""

from __future__ import annotations

import threading
import wave
from pathlib import Path

import pytest

from app.voice_samples.data import (
    AZURE_MULTILINGUAL_VOICES,
    AZURE_TAIWAN_VOICES,
    GEMINI_VOICES,
    GEMINI_VOICE_DESCRIPTIONS,
    voice_sections,
)
from app.voice_samples.dialog import (
    VoiceSampleDialog,
    fit_window_geometry,
    sample_path,
    voice_samples_dir,
)


def test_gemini_voices_are_official_thirty_with_descriptions():
    assert len(GEMINI_VOICES) == 30
    assert len(set(GEMINI_VOICES)) == 30
    assert "Rasalgethi" in GEMINI_VOICES
    assert set(GEMINI_VOICE_DESCRIPTIONS) == set(GEMINI_VOICES)
    for english, chinese in GEMINI_VOICE_DESCRIPTIONS.values():
        assert english and chinese


def test_sections_are_gemini30_taiwan3_multilingual4():
    sections = voice_sections()
    assert [section.key for section in sections] == ["gemini", "azure-tw", "azure-multilingual"]
    assert [len(section.voices) for section in sections] == [30, 3, 4]
    assert [v.voice_id for v in sections[1].voices] == [
        "zh-TW-HsiaoChenNeural",
        "zh-TW-HsiaoYuNeural",
        "zh-TW-YunJheNeural",
    ]
    assert [v.voice_id for v in sections[2].voices] == [
        "en-US-AvaMultilingualNeural",
        "en-US-AndrewMultilingualNeural",
        "en-US-EmmaMultilingualNeural",
        "en-US-BrianMultilingualNeural",
    ]
    # No mainland-accent voices anywhere in the catalogue.
    assert all("zh-CN" not in v.voice_id and "大陸腔" not in v.description
               for s in sections for v in s.voices)
    assert all("多語臺灣腔" in v.description for v in sections[2].voices)
    assert len(AZURE_TAIWAN_VOICES) == 3 and len(AZURE_MULTILINGUAL_VOICES) == 4


def test_bundled_samples_complete_for_all_sections():
    root = voice_samples_dir()
    present = {path.stem for path in (root / "gemini").glob("*.wav")}
    assert present == set(GEMINI_VOICES)
    for voice in present:
        with wave.open(str(sample_path("gemini", voice)), "rb") as handle:
            assert handle.getnchannels() == 1
            assert handle.getframerate() == 16000
            assert handle.getnframes() > 0
    # Azure samples (zh-TW 3 + multilingual 4) are bundled too, same format.
    for section in voice_sections()[1:]:
        for voice in section.voices:
            path = sample_path(voice.provider, voice.voice_id)
            assert path.is_file(), voice.voice_id
            with wave.open(str(path), "rb") as handle:
                assert handle.getnchannels() == 1
                assert handle.getframerate() == 16000
                assert handle.getnframes() > 0


def test_fit_window_geometry_small_screen_keeps_footer_on_screen():
    # Short / scaled display (mock screen size): desired 760x800
    # centred low on a parent must shrink and shift up so the whole
    # client area stays above the taskbar reserve.
    width, height, x, y = fit_window_geometry(760, 800, 132, 400, 1024, 600)
    assert height <= 600 - 96
    assert y >= 0 and y + height <= 600 - 64
    assert x >= 0 and x + width <= 1024
    # Narrow screen clamps width and x too.
    width, height, x, y = fit_window_geometry(760, 800, 500, 500, 640, 480)
    assert width <= 640 - 32 and x + width <= 640
    assert y + height <= 480 - 64
    # Roomy screen keeps the desired size and position untouched.
    assert fit_window_geometry(760, 800, 100, 50, 1920, 1200) == (760, 800, 100, 50)


def build_dialog(*, on_select="embedded"):
    tkinter = pytest.importorskip("tkinter")
    try:
        root = tkinter.Tk()
    except tkinter.TclError as exc:
        pytest.skip(f"Tk desktop session is unavailable: {exc}")
    root.withdraw()
    selected: list[tuple[str, str]] = []
    played: list[Path] = []
    dialog = VoiceSampleDialog(
        root,
        current_voices={"gemini": "Achernar", "azure": "zh-TW-YunJheNeural"},
        on_select=(
            (lambda provider, voice: selected.append((provider, voice)))
            if on_select == "embedded"
            else None
        ),
        audio_player=lambda path, _event: played.append(path),
        audio_stopper=lambda: None,
    )
    root.update_idletasks()
    return root, dialog, selected, played


def test_dialog_marks_current_disables_missing_and_routes_selection():
    root, dialog, selected, played = build_dialog()
    try:
        assert dialog._current_labels[("gemini", "Achernar")].cget("text") == "目前選用"
        assert dialog._current_labels[("azure", "zh-TW-YunJheNeural")].cget("text") == "目前選用"
        # All 37 samples are bundled, so every play button is enabled.
        for button in dialog._play_buttons.values():
            assert str(button.cget("state")) == "normal"

        gemini_voice = next(
            v for s in voice_sections() for v in s.voices if v.voice_id == "Sulafat"
        )
        dialog._select(gemini_voice)
        azure_voice = next(
            v for s in voice_sections() for v in s.voices
            if v.voice_id == "en-US-AvaMultilingualNeural"
        )
        dialog._select(azure_voice)
        assert selected == [("gemini", "Sulafat"), ("azure", "en-US-AvaMultilingualNeural")]

        achernar = next(
            v for s in voice_sections() for v in s.voices if v.voice_id == "Achernar"
        )
        dialog._toggle_play(achernar)
        for _ in range(50):
            root.update()
            if played:
                break
            threading.Event().wait(0.02)
        assert played and played[0].name == "Achernar.wav"
    finally:
        dialog.close()
        root.destroy()


def test_standalone_mode_copies_voice_id():
    root, dialog, _selected, _played = build_dialog(on_select=None)
    try:
        voice = next(
            v for s in voice_sections() for v in s.voices
            if v.voice_id == "zh-TW-YunJheNeural"
        )
        dialog._select(voice)
        assert "zh-TW-YunJheNeural" in dialog.status.get()
        assert root.clipboard_get() == "zh-TW-YunJheNeural"
    finally:
        dialog.close()
        root.destroy()


def test_standalone_entrypoint_importable():
    from app.voice_samples.__main__ import main

    assert callable(main)


def _voice(voice_id):
    return next(v for s in voice_sections() for v in s.voices if v.voice_id == voice_id)


def _pump(root, seconds=0.3):
    import time

    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        root.update()
        threading.Event().wait(0.01)


def test_close_is_idempotent_and_stops_playback():
    root, dialog, _s, _p = build_dialog()
    stops = []
    dialog.audio_stopper = lambda: stops.append(1)
    dialog._playing_key = ("gemini", "Achernar")
    dialog.close()
    dialog.close()  # second call must not raise TclError
    assert dialog._closed and stops
    root.destroy()


def test_rapid_replay_stale_worker_cannot_clear_new_state():
    root, dialog, _s, _p = build_dialog()
    releases = [threading.Event() for _ in range(3)]
    calls = []

    def player(path, cancel):
        index = len(calls)
        calls.append(path)
        if index in (0, 2):
            releases[index].wait(5)

    dialog.audio_player = player
    dialog.audio_stopper = lambda: None
    try:
        voice = _voice("Achernar")
        dialog._toggle_play(voice)      # worker 1 blocks
        _pump(root, 0.1)
        dialog._toggle_play(voice)      # stop
        dialog._toggle_play(voice)      # replay: worker 2 finishes fast
        _pump(root, 0.2)
        assert dialog._playing_key is None  # worker 2 done
        dialog._toggle_play(voice)      # worker 3 playing
        releases[0].set()               # stale worker 1 ends now
        _pump(root, 0.3)
        assert dialog._playing_key == ("gemini", "Achernar")
        assert "播放中" in dialog.status.get()
    finally:
        for event in releases:
            event.set()
        dialog.close()
        root.destroy()


def test_playback_finished_status_and_standalone_copy_label():
    root, dialog, _s, _p = build_dialog()
    try:
        dialog._toggle_play(_voice("Achernar"))
        _pump(root, 0.4)
        assert dialog.status.get().startswith("已播完")
    finally:
        dialog.close()
        root.destroy()
    root, dialog, _s, _p = build_dialog(on_select=None)
    try:
        dialog._select(_voice("Achernar"))
        label = dialog._current_labels[("gemini", "Achernar")]
        assert label.cget("text") == "已複製"
    finally:
        dialog.close()
        root.destroy()


def test_scroll_tag_covers_buttons_labels_and_canvas():
    root, dialog, _s, _p = build_dialog()
    try:
        button = dialog._play_buttons[("gemini", "Achernar")]
        assert dialog._scroll_tags["gemini"] in button.bindtags()
        assert dialog._scroll_tags["gemini"] in dialog._canvases["gemini"].bindtags()
        assert dialog._scroll_tags["gemini"] in dialog._current_labels[("gemini", "Achernar")].bindtags()
        azure_button = dialog._play_buttons[("azure", "zh-TW-YunJheNeural")]
        assert dialog._scroll_tags["azure"] in azure_button.bindtags()
        assert dialog._scroll_tags["gemini"] not in azure_button.bindtags()
    finally:
        dialog.close()
        root.destroy()


def test_gemini_and_azure_panes_scroll_independently():
    root, dialog, _s, _p = build_dialog()
    try:
        root.update_idletasks()
        root.update()
        gemini_canvas = dialog._canvases["gemini"]
        azure_canvas = dialog._canvases["azure"]
        assert gemini_canvas is not azure_canvas
        # Both pane titles are fixed outside their canvases.
        for provider in ("gemini", "azure"):
            heading = dialog._pane_headings[provider]
            assert heading.master is not dialog._rows_frames[provider]
        # Azure sub-headings live inside the Azure scroll area.
        assert dialog._section_headings["azure-tw"].master is dialog._rows_frames["azure"]
        assert dialog._section_headings["azure-multilingual"].master is dialog._rows_frames["azure"]

        azure_before = azure_canvas.yview()
        dialog._scroll_units("gemini", 10)
        root.update_idletasks()
        assert gemini_canvas.yview()[0] > 0
        assert azure_canvas.yview() == azure_before

        gemini_before = gemini_canvas.yview()
        dialog._scroll_units("azure", 10)
        root.update_idletasks()
        assert azure_canvas.yview()[0] > azure_before[0]
        assert gemini_canvas.yview() == gemini_before

        # Azure entry positioning resets only the Azure pane to its top.
        dialog.scroll_to_provider("azure")
        root.update_idletasks()
        assert azure_canvas.yview()[0] == 0
        assert gemini_canvas.yview() == gemini_before
    finally:
        dialog.close()
        root.destroy()


def test_standalone_dialog_mapped_and_close_ends_root():
    tkinter = pytest.importorskip("tkinter")
    try:
        root = tkinter.Tk()
    except tkinter.TclError as exc:
        pytest.skip(f"Tk unavailable: {exc}")
    root.withdraw()
    closed = []
    dialog = VoiceSampleDialog(
        root, standalone=True, on_close=lambda: (closed.append(1), root.destroy()),
        audio_player=lambda p, e: None, audio_stopper=lambda: None,
    )
    root.update_idletasks()
    root.update()
    assert dialog.window.winfo_ismapped()
    dialog.close()
    assert closed


def test_dialog_centres_on_screen_after_layout():
    """Centring uses the laid-out size at first show, not __init__ sizes."""
    tkinter = pytest.importorskip("tkinter")
    try:
        root = tkinter.Tk()
    except tkinter.TclError as exc:
        pytest.skip(f"Tk unavailable: {exc}")
    root.withdraw()
    dialog = VoiceSampleDialog(
        root, standalone=True,
        audio_player=lambda p, e: None, audio_stopper=lambda: None,
    )
    try:
        # Let after_idle show + centre + verify passes run.
        for _ in range(10):
            root.update_idletasks()
            root.update()
        win = dialog.window
        assert dialog._centered
        screen_w = win.winfo_screenwidth()
        screen_h = win.winfo_screenheight()
        if win.winfo_width() <= screen_w - 32:
            error_x = (win.winfo_rootx() + win.winfo_width() // 2) - screen_w // 2
            assert abs(error_x) <= 4, (error_x, win.winfo_rootx(), win.winfo_width(), screen_w)
        if win.winfo_height() <= screen_h - 96:
            error_y = (win.winfo_rooty() + win.winfo_height() // 2) - screen_h // 2
            assert abs(error_y) <= 4, (error_y, win.winfo_rooty(), win.winfo_height(), screen_h)
        # Footer stays on screen regardless.
        assert win.winfo_rooty() + win.winfo_height() <= screen_h - 64 + 4
    finally:
        dialog.close()
        root.destroy()


# -- round-2 regressions ---------------------------------------------------

class _FakeWinsound:
    SND_FILENAME = 0x00020000
    SND_ASYNC = 0x0001
    SND_PURGE = 0x0040

    def __init__(self):
        self.events = []
        self.active = None
        self._lock = threading.Lock()

    def PlaySound(self, sound, flags):
        with self._lock:
            if flags & self.SND_PURGE:
                self.events.append(("PURGE", self.active, threading.current_thread().name))
                self.active = None
            else:
                stem = Path(sound).stem
                self.events.append(("START", stem, threading.current_thread().name))
                self.active = stem


class _FakeWaveHandle:
    def __init__(self, seconds):
        self._frames = int(seconds * 16000)

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def getnframes(self):
        return self._frames

    def getframerate(self):
        return 16000


@pytest.mark.parametrize(
    "first,second",
    [("Achernar", "Kore"), ("Achernar", "Achernar")],
    ids=["cross-voice", "same-voice-replay"],
)
def test_stale_worker_cannot_purge_new_playback(first, second, monkeypatch):
    """P1-05: old worker delayed in wave.open must not stop new sound."""
    import sys

    from app.voice_samples import dialog as dialog_module

    fake = _FakeWinsound()
    monkeypatch.setitem(sys.modules, "winsound", fake)
    release_first_open = threading.Event()
    first_open_entered = threading.Event()
    second_open_entered = threading.Event()
    opens = []

    def fake_wave_open(path, _mode):
        opens.append(path)
        if len(opens) == 1:
            first_open_entered.set()
            release_first_open.wait(5)
            return _FakeWaveHandle(0)
        second_open_entered.set()
        return _FakeWaveHandle(30)

    monkeypatch.setattr(dialog_module.wave, "open", fake_wave_open)
    root = sample_path("gemini", first).parent
    cancel_first = threading.Event()
    cancel_second = threading.Event()
    worker_first = threading.Thread(
        target=dialog_module.play_sample_audio,
        args=(root / f"{first}.wav", cancel_first),
        name="old-worker",
    )
    worker_first.start()
    assert first_open_entered.wait(5)
    # Main-thread stop path (switch voice / close), then new playback.
    cancel_first.set()
    dialog_module.stop_sample_audio()
    worker_second = threading.Thread(
        target=dialog_module.play_sample_audio,
        args=(root / f"{second}.wav", cancel_second),
        name="new-worker",
    )
    worker_second.start()
    assert second_open_entered.wait(5)
    release_first_open.set()  # stale worker wakes and sees cancellation
    worker_first.join(5)
    assert not worker_first.is_alive()
    # No purge from the stale worker; the new sound is still active.
    assert fake.active == second
    assert fake.events == [
        ("START", first, "old-worker"),
        ("PURGE", first, threading.current_thread().name),
        ("START", second, "new-worker"),
    ]
    cancel_second.set()
    worker_second.join(5)
    assert not worker_second.is_alive()
    assert fake.active is None
    assert fake.events[-1] == ("PURGE", second, "new-worker")


@pytest.mark.parametrize("scaling", [2.0, 2.667])
def test_high_dpi_minimum_size_keeps_names_and_list_visible(scaling):
    """P2-01: at min size, names fit and the list keeps real height."""
    tkinter = pytest.importorskip("tkinter")
    try:
        root = tkinter.Tk()
    except tkinter.TclError as exc:
        pytest.skip(f"Tk unavailable: {exc}")
    root.withdraw()
    root.tk.call("tk", "scaling", scaling)
    dialog = VoiceSampleDialog(
        root,
        standalone=True,
        audio_player=lambda p, e: None,
        audio_stopper=lambda: None,
    )
    try:
        min_width, min_height = dialog._min_size
        dialog.window.geometry(f"{min_width}x{min_height}")
        root.update_idletasks()
        root.update()
        for key in [("gemini", "Achernar"), ("azure", "en-US-AvaMultilingualNeural")]:
            label = dialog._name_labels[key]
            assert label.winfo_width() >= label.winfo_reqwidth() - 2, key
        # Each pane's list area must hold real rows, not collapse.
        for provider in ("gemini", "azure"):
            assert dialog._canvases[provider].winfo_height() >= 100, provider
    finally:
        dialog.close()
        root.destroy()


def test_open_has_no_diag_log_or_watchdog(tmp_path, monkeypatch):
    """Diagnostic log/watchdog were removed after the freeze was fixed."""
    import app.voice_samples.dialog as dialog_module

    assert not hasattr(dialog_module, "voice_sample_diag")
    assert not hasattr(dialog_module, "voice_sample_log_path")
    monkeypatch.setenv("TMPDIR", str(tmp_path))
    root, dialog, _selected, _played = build_dialog()
    try:
        root.update_idletasks(); root.update()
        assert not hasattr(dialog, "_watchdog_file")
        assert list(tmp_path.glob("*.log")) == []
    finally:
        dialog.close()
        root.destroy()


def test_resize_updates_wrap_without_configure_storm():
    root, dialog, _selected, _played = build_dialog()
    try:
        root.deiconify()
        dialog.window.geometry("900x800+0+0")
        for _ in range(10):
            root.update_idletasks(); root.update()
        assert int(dialog._intro_label.cget("wraplength")) == 900 - 28
        # Descriptions carry no wraplength feedback handlers.
        for label in dialog._desc_labels:
            assert not label.bind("<Configure>")
    finally:
        dialog.close()
        root.destroy()
