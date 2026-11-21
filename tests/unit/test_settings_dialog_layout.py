"""Regression checks for the reorganized settings dialog layout."""

from __future__ import annotations

from pathlib import Path

import pytest

from app.config.azure_regions import AZURE_REGION_CHOICES
from app.config.paths import DreamStoryPaths
from app.config.settings import AppSettings
from app.gui.settings_dialog import SettingsDialog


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
        assert not any("費用上限" in text for text in labels)
        assert not any("Machine 層" in text for text in labels)

        # Region column keeps an editable env-var name and a plain (unmasked) value.
        assert "環境變數名稱" in labels
        assert "目前環境變數值" in labels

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

        # Provider offers azure for production and mock for offline flow testing.
        combos = [item for item in widgets if item.winfo_class() in {"TCombobox", "Combobox"}]
        provider_values = [item.cget("values") for item in combos]
        assert ("azure", "mock") in provider_values
        assert any("mock" in tuple(values) for values in provider_values)
    finally:
        dialog._close()
        root.destroy()


def test_region_dropdown_lists_curated_choices_with_env_var_column(tmp_path, monkeypatch):
    root, dialog = build_dialog(tmp_path, monkeypatch)
    try:
        assert dialog.region_env_name.get() == "AZURE_SPEECH_REGION"
        assert dialog.region_env_value.get() == ""
        assert str(dialog.region_combo.cget("state")) == "readonly"
        values = tuple(dialog.region_combo.cget("values"))
        assert len(values) == 16
        assert all("｜" in label for label in values)
        assert values[0] == "eastasia｜東亞・香港"
        # The dropdown is bound to the settings.json fallback slug, not free text.
        assert dialog.region_combo.get() in values
        assert dialog.azure_region.get() in {
            slug for slug, _label in AZURE_REGION_CHOICES
        }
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

        # The legacy toggle helper flips the current state and stays consistent
        # with the checkbox state (used by integration tests and programmatic
        # callers).
        dialog.azure_key_visible.set(False)
        dialog._apply_key_visibility("azure")
        dialog._toggle_key_visibility("azure")
        assert dialog.azure_key_visible.get() is True
        assert dialog.azure_key_entry.cget("show") == ""
        dialog._toggle_key_visibility("azure")
        assert dialog.azure_key_visible.get() is False
        assert dialog.azure_key_entry.cget("show") == "*"

        # Region env value is plain text (no masking) and refreshes when the
        # configured environment variable name changes.
        assert dialog.region_env_value.get() == ""
        monkeypatch.setenv("CUSTOM_REGION", "westus2")
        dialog.region_env_name.set("CUSTOM_REGION")
        dialog._refresh_region_env_value()
        assert dialog.region_env_value.get() == "westus2"
    finally:
        dialog._close()
        root.destroy()
