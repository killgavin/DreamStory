from __future__ import annotations

import io
import json
import os
import threading
import time
import wave
from dataclasses import replace
from pathlib import Path

import pytest

from app.audio.processor import AudioOutput
from app.config.paths import DreamStoryPaths
from app.config.settings import AppSettings, save_settings
from app.gui.job_runner import JobRunner
from app.gui.main_window import MainWindow
from app.gui.settings_dialog import SettingsDialog


class FakeAudioProcessor:
    def process_segments(self, wav_paths, output_path, **_kwargs):
        assert all(Path(path).is_file() for path in wav_paths)
        target = Path(output_path)
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(b"offline fake mp3")
        return AudioOutput(str(target), 0.1)


def make_wav() -> bytes:
    buffer = io.BytesIO()
    with wave.open(buffer, "wb") as audio:
        audio.setnchannels(1)
        audio.setsampwidth(2)
        audio.setframerate(24_000)
        audio.writeframes(b"\x00\x00" * 2400)
    return buffer.getvalue()


def make_paths(tmp_path: Path) -> DreamStoryPaths:
    return DreamStoryPaths(
        local_root=tmp_path / "state",
        jobs_dir=tmp_path / "state" / "data" / "jobs",
        story_cache_dir=tmp_path / "state" / "data" / "cache" / "story",
        tts_cache_dir=tmp_path / "state" / "data" / "cache" / "tts",
        default_output_dir=tmp_path / "output",
    )


def create_root_or_skip(tkinter):
    try:
        root = tkinter.Tk()
    except tkinter.TclError as exc:
        pytest.skip(f"Tk desktop session is unavailable: {exc}")
    root.withdraw()
    return root


def wait_until(root, condition, timeout: float = 10.0) -> None:
    deadline = time.monotonic() + timeout
    while not condition() and time.monotonic() < deadline:
        root.update()
        time.sleep(0.01)
    root.update()
    assert condition()


def test_gui_azure_uses_configured_environment_key_without_persisting_it(
    tmp_path, monkeypatch
):
    tkinter = pytest.importorskip("tkinter")
    root = create_root_or_skip(tkinter)
    key_name = "DREAMSTORY_TEST_AZURE_KEY"
    sentinel = "gui-environment-key-sentinel"
    monkeypatch.setenv(key_name, sentinel)
    monkeypatch.setenv("AZURE_SPEECH_REGION", "eastus")
    monkeypatch.setattr("app.gui.main_window.messagebox.askyesno", lambda *args, **kwargs: True)
    monkeypatch.setattr(
        "app.gui.main_window.simpledialog.askstring",
        lambda *args, **kwargs: pytest.fail("a valid region must not request a replacement key"),
    )
    calls = []

    def transport(method, url, headers, body, timeout):
        calls.append((method, url, headers.copy(), body))
        return 200, make_wav()

    paths = make_paths(tmp_path)
    settings = replace(
        AppSettings(),
        output_dir=str(paths.default_output_dir),
        tts=replace(AppSettings().tts, provider="azure", api_key_env_var=key_name),
    )
    save_settings(settings, paths.settings_file)
    runner = JobRunner(paths, settings, audio_processor=FakeAudioProcessor(), azure_transport=transport)
    window = MainWindow(root, paths=paths, settings=settings, runner=runner)

    try:
        window.source_var.set("貼上故事")
        window._source_changed()
        window.rights_var.set(True)
        window.input_text.insert("1.0", "這是一段用於驗證 Azure TTS 的短故事。")
        window._start_new()
        wait_until(root, lambda: window._worker is None)

        assert "Azure Speech 工作完成" in window.status_var.get()
        assert len(calls) == 1
        assert calls[0][0] == "POST"
        assert calls[0][1] == "https://eastus.tts.speech.microsoft.com/cognitiveservices/v1"
        assert calls[0][2]["Ocp-Apim-Subscription-Key"] == sentinel
        manifest = runner.jobs.load(window._active_job_id)
        assert manifest.tts_region == "eastus"
        stored_bytes = b"".join(
            path.read_bytes()
            for root_path in (paths.local_root, paths.default_output_dir)
            if root_path.exists()
            for path in root_path.rglob("*")
            if path.is_file()
        )
        assert sentinel.encode() not in stored_bytes
        assert sentinel not in window.status_var.get()
    finally:
        window._close()


def test_missing_environment_key_stops_before_creating_job_or_calling_azure(tmp_path, monkeypatch):
    tkinter = pytest.importorskip("tkinter")
    root = create_root_or_skip(tkinter)
    key_name = "DREAMSTORY_MISSING_AZURE_KEY"
    monkeypatch.delenv(key_name, raising=False)
    monkeypatch.setenv("AZURE_SPEECH_REGION", "eastus")
    monkeypatch.setattr("app.gui.main_window.messagebox.askyesno", lambda *args, **kwargs: True)
    monkeypatch.setattr(
        "app.gui.main_window.simpledialog.askstring",
        lambda *args, **kwargs: pytest.fail("manual key prompts are no longer supported"),
    )
    calls = []
    paths = make_paths(tmp_path)
    settings = replace(
        AppSettings(),
        tts=replace(AppSettings().tts, provider="azure", api_key_env_var=key_name),
    )
    runner = JobRunner(paths, settings, audio_processor=FakeAudioProcessor(), azure_transport=lambda *args: calls.append(args))
    window = MainWindow(root, paths=paths, settings=settings, runner=runner)

    try:
        window.source_var.set("貼上故事")
        window._source_changed()
        window.rights_var.set(True)
        window.input_text.insert("1.0", "沒有環境變數時不可呼叫 Azure Speech。")
        window._start_new()

        assert calls == []
        assert window._worker is None
        assert key_name in window.status_var.get()
        assert not list(paths.jobs_dir.glob("*/manifest.json"))
    finally:
        window._close()


def test_settings_dialog_manages_environment_key_and_voice_candidates(tmp_path, monkeypatch):
    tkinter = pytest.importorskip("tkinter")
    root = create_root_or_skip(tkinter)
    key_name = "DREAMSTORY_DIALOG_AZURE_KEY"
    region_name = "DREAMSTORY_DIALOG_REGION"
    sentinel = "settings-environment-key-sentinel"
    monkeypatch.delenv(key_name, raising=False)
    monkeypatch.delenv(region_name, raising=False)
    monkeypatch.delenv("AZURE_SPEECH_REGION", raising=False)
    monkeypatch.setattr("app.gui.settings_dialog.messagebox.askyesno", lambda *args, **kwargs: True)
    saved: list[tuple[str, str]] = []
    cleared: list[str] = []

    def save_environment(name: str, value: str) -> None:
        saved.append((name, value))
        os.environ[name] = value

    def clear_environment(name: str) -> None:
        cleared.append(name)
        os.environ.pop(name, None)

    monkeypatch.setattr("app.gui.settings_dialog.save_user_environment_variable", save_environment)
    monkeypatch.setattr("app.gui.settings_dialog.clear_user_environment_variable", clear_environment)
    paths = make_paths(tmp_path)
    settings = replace(
        AppSettings(),
        tts=replace(AppSettings().tts, provider="mock", api_key_env_var=key_name, region_env_var=region_name),
    )
    requests = []

    def transport(method, url, headers, body, timeout):
        requests.append((threading.get_ident(), method, url, headers.copy(), body))
        return 200, json.dumps(
            [
                {"ShortName": "zh-TW-HsiaoChenNeural", "Locale": "zh-TW", "LocalName": "曉臻"},
                {"ShortName": "en-US-AvaNeural", "Locale": "en-US", "LocalName": "Ava"},
            ]
        ).encode()

    dialog = SettingsDialog(root, paths, settings, lambda _settings: None, azure_transport=transport)
    ui_thread = threading.get_ident()
    try:
        assert dialog.azure_key_entry.cget("show") == "*"
        dialog._toggle_key_visibility("azure")
        assert dialog.azure_key_entry.cget("show") == ""
        dialog._toggle_key_visibility("azure")
        assert dialog.azure_key_entry.cget("show") == "*"

        dialog.azure_key.set(sentinel)
        dialog._save_environment_key("azure")
        assert saved == [(key_name, sentinel)]
        assert os.environ[key_name] == sentinel

        dialog.azure_region.set("eastus")
        # A custom region env var (configured in settings) overrides the dropdown
        # fallback, matching the documented env-first resolution order.
        os.environ[region_name] = "westus2"
        dialog._get_azure_voices()
        wait_until(root, lambda: dialog.available_voice_list.size() == 1)
        assert requests[0][0] != ui_thread
        assert requests[0][1] == "GET"
        assert requests[0][2] == "https://westus2.tts.speech.microsoft.com/cognitiveservices/voices/list"
        assert requests[0][3]["Ocp-Apim-Subscription-Key"] == sentinel
        assert dialog.available_voice_list.get(0).startswith("zh-TW-HsiaoChenNeural")

        dialog.manual_voice_id.set("zh-TW-CustomNeural")
        dialog._add_manual_voice()
        assert "zh-TW-CustomNeural" in tuple(
            dialog.candidate_voice_list.get(index) for index in range(dialog.candidate_voice_list.size())
        )
        # Region env save/clear round-trip (non-secret, plain text).
        dialog.azure_region.set("eastus")
        dialog._save_environment_region()
        assert os.environ[region_name] == "eastus"
        dialog._clear_environment_region()
        assert region_name not in os.environ
        dialog._save()
        assert paths.settings_file.is_file()
        settings_text = paths.settings_file.read_text(encoding="utf-8")
        assert key_name in settings_text
        assert region_name in settings_text
        assert sentinel not in settings_text
        assert "zh-TW-CustomNeural" in settings_text

        dialog._clear_environment_key("azure")
        assert cleared == [region_name, key_name]
        assert key_name not in os.environ
        assert "Machine" in dialog.status.get()
    finally:
        dialog._close()
        root.destroy()
