import json

import pytest

from app.config.paths import DreamStoryPaths
from app.config.settings import AppSettings, SettingsError, load_settings, save_settings


def test_defaults_match_approved_mock_profile():
    settings = AppSettings()
    assert settings.llm.timeout_sec == 120
    assert settings.llm.mock_mode is True
    assert settings.llm.allow_remote is False
    assert settings.tts.provider == "mock"
    assert settings.story.duration_min == 15
    assert settings.budget.paid_api_budget_twd == 0
    assert settings.budget.block_unknown_billing is True
    assert settings.budget.allow_paid_fallback is False


def test_settings_save_load_is_utf8_atomic_and_contains_no_secret(tmp_path):
    path = tmp_path / "settings.json"
    settings = AppSettings()
    save_settings(settings, path)
    assert load_settings(path) == settings
    assert b'"api_key":' not in path.read_bytes()
    assert b'"secret":' not in path.read_bytes()
    assert not list(tmp_path.glob("*.tmp"))


def test_settings_reject_secret_and_nonzero_cost(tmp_path):
    with pytest.raises(SettingsError):
        AppSettings.from_dict({"llm": {"api_key": "must-not-persist"}})
    value = AppSettings().to_dict()
    value["budget"]["paid_api_budget_twd"] = 1
    with pytest.raises(SettingsError):
        AppSettings.from_dict(value)


def test_settings_reject_edge_provider_and_non_loopback_http():
    value = AppSettings().to_dict()
    value["tts"]["provider"] = "edge"
    with pytest.raises(SettingsError):
        AppSettings.from_dict(value)
    value = AppSettings().to_dict()
    value["llm"]["base_url"] = "http://example.com/v1"
    with pytest.raises(SettingsError):
        AppSettings.from_dict(value)


def test_path_resolution_matches_windows_user_contract(tmp_path):
    paths = DreamStoryPaths.from_environment(
        {"LOCALAPPDATA": r"C:\\Users\\tester\\AppData\\Local", "USERPROFILE": r"C:\\Users\\tester"},
        home=tmp_path,
    )
    assert str(paths.local_root).endswith(r"AppData\Local\DreamStory")
    assert str(paths.default_output_dir).endswith(r"Music\DreamStory")
    assert paths.jobs_dir == paths.local_root / "data" / "jobs"


def test_example_settings_is_loadable():
    from pathlib import Path

    example = json.loads(Path("config/settings.example.json").read_text(encoding="utf-8"))
    settings = AppSettings.from_dict(example)
    assert settings.tts.provider == "mock"
    assert settings.llm.timeout_sec == 120
