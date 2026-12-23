"""Voice-sample tool: catalogue integrity, bundled files, dialog, standalone."""

from __future__ import annotations

import threading
import wave
from pathlib import Path

import pytest

from app.voice_samples.data import (
    AZURE_OTHER_CHINESE_VOICES,
    AZURE_TAIWAN_VOICES,
    GEMINI_VOICES,
    GEMINI_VOICE_DESCRIPTIONS,
    voice_sections,
)
from app.voice_samples.dialog import VoiceSampleDialog, sample_path, voice_samples_dir


def test_gemini_voices_are_official_thirty_with_descriptions():
    assert len(GEMINI_VOICES) == 30
    assert len(set(GEMINI_VOICES)) == 30
    assert "Rasalgethi" in GEMINI_VOICES
    assert set(GEMINI_VOICE_DESCRIPTIONS) == set(GEMINI_VOICES)
    for english, chinese in GEMINI_VOICE_DESCRIPTIONS.values():
        assert english and chinese


def test_sections_are_gemini30_taiwan3_other_chinese4():
    sections = voice_sections()
    assert [section.key for section in sections] == ["gemini", "azure-tw", "azure-cn"]
    assert [len(section.voices) for section in sections] == [30, 3, 4]
    assert [v.voice_id for v in sections[1].voices] == [
        "zh-TW-HsiaoChenNeural",
        "zh-TW-HsiaoYuNeural",
        "zh-TW-YunJheNeural",
    ]
    assert [v.voice_id for v in sections[2].voices] == [
        "zh-CN-XiaoxiaoNeural",
        "zh-CN-XiaohanNeural",
        "zh-CN-XiaoyiNeural",
        "zh-CN-YunxiNeural",
    ]
    # Mainland-accent candidates must say so in their description.
    assert all("大陸腔" in v.description for v in sections[2].voices)
    assert len(AZURE_TAIWAN_VOICES) == 3 and len(AZURE_OTHER_CHINESE_VOICES) == 4


def test_bundled_samples_complete_for_all_sections():
    root = voice_samples_dir()
    present = {path.stem for path in (root / "gemini").glob("*.wav")}
    assert present == set(GEMINI_VOICES)
    for voice in present:
        with wave.open(str(sample_path("gemini", voice)), "rb") as handle:
            assert handle.getnchannels() == 1
            assert handle.getframerate() == 16000
            assert handle.getnframes() > 0
    # Azure samples (zh-TW 3 + zh-CN 4) are bundled too, same format.
    for section in voice_sections()[1:]:
        for voice in section.voices:
            path = sample_path(voice.provider, voice.voice_id)
            assert path.is_file(), voice.voice_id
            with wave.open(str(path), "rb") as handle:
                assert handle.getnchannels() == 1
                assert handle.getframerate() == 16000
                assert handle.getnframes() > 0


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
            if v.voice_id == "zh-CN-XiaoxiaoNeural"
        )
        dialog._select(azure_voice)
        assert selected == [("gemini", "Sulafat"), ("azure", "zh-CN-XiaoxiaoNeural")]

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
