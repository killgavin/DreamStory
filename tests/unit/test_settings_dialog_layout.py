"""Regression checks for the reorganized settings dialog layout."""

from __future__ import annotations

from pathlib import Path

import pytest

from app.config.azure_regions import AZURE_REGION_CHOICES
from app.config.paths import DreamStoryPaths
from app.config.settings import AppSettings
from app.gui.settings_dialog import SettingsDialog, gemini_key_verify_status


def make_paths(tmp_path: Path) -> DreamStoryPaths:
    return DreamStoryPaths(
        local_root=tmp_path / "state",
        jobs_dir=tmp_path / "state" / "data" / "jobs",
        story_cache_dir=tmp_path / "state" / "data" / "cache" / "story",
        tts_cache_dir=tmp_path / "state" / "data" / "cache" / "tts",
        default_output_dir=tmp_path / "output",
    )


def build_dialog(tmp_path, monkeypatch):
    tkinter = pytest.importorskip("tkinter")
    try:
        root = tkinter.Tk()
    except tkinter.TclError as exc:
        pytest.skip(f"Tk desktop session is unavailable: {exc}")
    root.withdraw()
    monkeypatch.delenv("AZURE_SPEECH_REGION", raising=False)
    dialog = SettingsDialog(root, make_paths(tmp_path), AppSettings(), lambda _settings: None)
    return root, dialog


def collect_widgets(root):
    widgets = []
    pending = [root]
    while pending:
        widget = pending.pop()
        pending.extend(widget.winfo_children())
        widgets.append(widget)
    return widgets


def label_texts(widgets) -> list[str]:
    return [
        str(item.cget("text"))
        for item in widgets
        if item.winfo_class() in {"Label", "TLabel"} and item.cget("text")
    ]


def button_texts(widgets) -> list[str]:
    return [
        str(item.cget("text"))
        for item in widgets
        if item.winfo_class() in {"Button", "TButton"} and item.cget("text")
    ]


def test_static_notes_are_removed_and_request_buttons_are_merged(tmp_path, monkeypatch):
    root, dialog = build_dialog(tmp_path, monkeypatch)
    try:
        widgets = collect_widgets(dialog.window)
        labels = label_texts(widgets)
        buttons = button_texts(widgets)

        # The three static notes (two grey key notes and the NT$0 red note) are gone.
        assert not any("以遮罩顯示" in text for text in labels)
        # Provider notice is dynamic per provider (azure mentions the
        # NT$0 cap); the old static red note stays gone.
        assert any("NT$0" in text for text in labels)
        assert not any("Machine 層" in text for text in labels)

        # Region is selected directly; only the API-key rows use environment variables.
        assert not hasattr(dialog, "region_env_name")
        assert not hasattr(dialog, "region_env_value")
        assert "儲存環境變數" not in buttons
        assert "清除環境變數" not in buttons

        # Redundant connection-test buttons are gone; each service has one
        # request button that covers both connectivity and listing.
        assert "LLM 連線測試" not in buttons
        assert "取得模型清單" not in buttons
        assert "Azure 連線測試" not in buttons
        assert "取得 Azure 聲線清單" not in buttons
        request_buttons = [text for text in buttons if "連線測試" in text]
        assert len(request_buttons) == 2
        assert any("模型清單" in text for text in request_buttons)
        assert any("聲線清單" in text for text in request_buttons)

        # Status feedback (footer) is still present and is not treated as a note.
        assert dialog.status.get()

        # Provider offers azure/gemini for production and mock for offline testing.
        combos = [item for item in widgets if item.winfo_class() in {"TCombobox", "Combobox"}]
        provider_values = [item.cget("values") for item in combos]
        assert ("azure", "gemini", "mock") in provider_values
        assert any("mock" in tuple(values) for values in provider_values)
    finally:
        dialog._close()
        root.destroy()


def test_region_dropdown_lists_curated_choices_and_uses_saved_value(tmp_path, monkeypatch):
    root, dialog = build_dialog(tmp_path, monkeypatch)
    try:
        assert str(dialog.region_combo.cget("state")) == "readonly"
        values = tuple(dialog.region_combo.cget("values"))
        assert len(values) == 17  # unset entry + 16 curated regions
        assert values[0] == "（未設定，請選擇）"
        assert values[1] == "eastasia｜東亞・香港"
        # Unset stays unset: opening settings never silently picks
        # eastasia to persist on save.
        assert dialog.region_combo.get() == "（未設定，請選擇）"
        assert dialog.azure_region.get() == ""
    finally:
        dialog._close()
        root.destroy()


def test_key_rows_use_independent_show_checkbuttons(tmp_path, monkeypatch):
    root, dialog = build_dialog(tmp_path, monkeypatch)
    try:
        assert dialog.llm_key_entry.cget("show") == "*"
        assert dialog.azure_key_entry.cget("show") == "*"

        dialog.llm_key_visible.set(True)
        dialog._apply_key_visibility("llm")
        assert dialog.llm_key_entry.cget("show") == ""
        assert dialog.azure_key_entry.cget("show") == "*"

        dialog.azure_key_visible.set(True)
        dialog._apply_key_visibility("azure")
        assert dialog.azure_key_entry.cget("show") == ""

        dialog.llm_key_visible.set(False)
        dialog._apply_key_visibility("llm")
        assert dialog.llm_key_entry.cget("show") == "*"
        assert dialog.azure_key_entry.cget("show") == ""

        # The visibility checkbox flips the BooleanVar and its command applies
        # the new state to the entry; simulate that pair directly.
        dialog.azure_key_visible.set(False)
        dialog._apply_key_visibility("azure")
        dialog.azure_key_visible.set(not dialog.azure_key_visible.get())
        dialog._apply_key_visibility("azure")
        assert dialog.azure_key_visible.get() is True
        assert dialog.azure_key_entry.cget("show") == ""
        dialog.azure_key_visible.set(not dialog.azure_key_visible.get())
        dialog._apply_key_visibility("azure")
        assert dialog.azure_key_visible.get() is False
        assert dialog.azure_key_entry.cget("show") == "*"

    finally:
        dialog._close()
        root.destroy()


def test_provider_switch_hides_irrelevant_fields(tmp_path, monkeypatch):
    root, dialog = build_dialog(tmp_path, monkeypatch)
    try:
        root.update_idletasks()
        # Default azure: Azure fields visible, Gemini fields hidden.
        assert dialog.region_combo.winfo_ismapped()
        assert dialog.azure_key_entry.winfo_ismapped()
        assert not dialog.gemini_voice_combo.winfo_ismapped()
        assert not dialog.gemini_voice_sample_button.winfo_ismapped()
        assert dialog.azure_voice_sample_button.winfo_ismapped()
        assert not dialog.gemini_key_entry.winfo_ismapped()
        assert not dialog.gemini_key_verify_button.winfo_ismapped()

        dialog.azure_provider.set("gemini")
        dialog._on_provider_changed()
        root.update_idletasks()
        assert dialog.gemini_voice_combo.winfo_ismapped()
        assert dialog.gemini_voice_sample_button.winfo_ismapped()
        assert not dialog.azure_voice_sample_button.winfo_ismapped()
        assert dialog.gemini_key_entry.winfo_ismapped()
        assert dialog.gemini_key_verify_button.winfo_ismapped()
        assert not dialog.region_combo.winfo_ismapped()
        assert not dialog.azure_key_entry.winfo_ismapped()
        # Gemini voice is a dropdown of the prebuilt voices, like Azure.
        values = tuple(dialog.gemini_voice_combo.cget("values"))
        assert "Achernar" in values and "Despina" in values and "Rasalgethi" in values
        assert len(values) == 30
        assert dialog.llm_key_entry.winfo_ismapped()

        dialog.azure_provider.set("mock")
        dialog._on_provider_changed()
        root.update_idletasks()
        assert not dialog.region_combo.winfo_ismapped()
        assert not dialog.gemini_voice_combo.winfo_ismapped()
        assert not dialog.gemini_voice_sample_button.winfo_ismapped()
        assert not dialog.azure_voice_sample_button.winfo_ismapped()
        assert not dialog.azure_key_entry.winfo_ismapped()
        assert not dialog.gemini_key_entry.winfo_ismapped()
        assert dialog.llm_key_entry.winfo_ismapped()

        dialog.azure_provider.set("azure")
        dialog._on_provider_changed()
        root.update_idletasks()
        assert dialog.region_combo.winfo_ismapped()
        assert dialog.azure_key_entry.winfo_ismapped()
        # Switching only hides/shows fields; it never writes values back
        # into the settings object (saving is the explicit save path).
        assert dialog.settings == AppSettings()
        assert dialog.gemini_voice.get() == "Achernar"
    finally:
        dialog._close()
        root.destroy()


def test_gemini_key_verify_wording_boundary():
    listed = gemini_key_verify_status("listed")
    assert "可認證" in listed and "不保證額度／帳務或實際合成成功" in listed
    unlisted = gemini_key_verify_status("unlisted")
    assert "可認證" in unlisted and "尚未驗證實際合成" in unlisted
    error = gemini_key_verify_status("error", "Gemini TTS auth error (HTTP 403)")
    assert "無法據此判定" in error and "HTTP 403" in error


def test_voice_sample_window_singleton_parent_close_and_azure_sync(tmp_path, monkeypatch):
    root, dialog = build_dialog(tmp_path, monkeypatch)
    try:
        dialog._open_voice_samples("azure")
        first = dialog._voice_sample_dialog
        assert first is not None
        dialog._open_voice_samples("gemini")  # reopen reuses, no second window
        assert dialog._voice_sample_dialog is first
        stops = []
        first.audio_stopper = lambda: stops.append(1)
        first._playing_key = ("azure", "zh-TW-YunJheNeural")
        # Removed-candidate residual: selected voice not in candidates
        # must sync back to the saved voice after _save().
        dialog.azure_voice_selected.set("en-US-AvaMultilingualNeural")
        first.refresh_current_voices(
            {"gemini": "Achernar", "azure": "en-US-AvaMultilingualNeural"}
        )
        xiaoxiao_label = first._current_labels[("azure", "en-US-AvaMultilingualNeural")]
        assert xiaoxiao_label.cget("text") == "目前選用"
        dialog._save()
        assert dialog.azure_voice_selected.get() == dialog.settings.tts.voice_id
        assert dialog.azure_voice_selected.get() != "en-US-AvaMultilingualNeural"
        # P2-06: the already-open window syncs immediately, no reopen.
        assert first.current_voices["azure"] == dialog.settings.tts.voice_id
        assert xiaoxiao_label.cget("text") == "" 
        dialog._close()  # parent close cleans up child + stops playback
        assert dialog._poll_test_id is None  # test-event poll cancelled
        assert first._closed and stops
        assert dialog._voice_sample_dialog is None
        dialog._close()  # idempotent
    finally:
        root.destroy()


def test_voice_sample_buttons_invoke_open_mapped_window(tmp_path, monkeypatch):
    """Regression: clicking 範例聆聽 must visibly open the window.

    First open previously had no position/lift, so on Windows it could
    open fully behind the settings window and look like a dead button.
    """
    root, dialog = build_dialog(tmp_path, monkeypatch)
    try:
        root.deiconify()
        root.update_idletasks(); root.update()
        for provider, button in (
            ("azure", dialog.azure_voice_sample_button),
            ("gemini", dialog.gemini_voice_sample_button),
        ):
            dialog.azure_provider.set(provider)
            dialog._on_provider_changed()
            root.update_idletasks(); root.update()
            assert button.winfo_ismapped()
            button.invoke()
            root.update_idletasks(); root.update()
            child = dialog._voice_sample_dialog
            assert child is not None and not child._closed
            assert child.window.winfo_ismapped()
            assert child.window.winfo_viewable()
            assert child.window.state() == "normal"
            # Explicit on-screen position, not left to the WM.
            assert child.window.winfo_rootx() >= 0
            assert child.window.winfo_rooty() >= 0
            child.close()
            root.update_idletasks(); root.update()
            assert dialog._voice_sample_dialog is None
    finally:
        dialog._close()
        root.destroy()


def test_voice_sample_open_failure_is_surfaced(tmp_path, monkeypatch):
    root, dialog = build_dialog(tmp_path, monkeypatch)
    try:
        import app.gui.settings_dialog as settings_module

        def boom(*_args, **_kwargs):
            raise RuntimeError("boom-open")

        monkeypatch.setattr(settings_module, "VoiceSampleDialog", boom)
        errors = []
        monkeypatch.setattr(
            settings_module.messagebox, "showerror",
            lambda *a, **k: errors.append(a),
        )
        dialog.azure_voice_sample_button.invoke()  # must not raise
        assert dialog._voice_sample_dialog is None
        assert "開啟失敗" in dialog.status.get()
        assert "boom-open" in dialog.status.get()
        assert errors
    finally:
        dialog._close()
        root.destroy()
