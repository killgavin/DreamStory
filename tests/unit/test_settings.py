import json

import pytest

from app.config.paths import DreamStoryPaths
from app.config.settings import (
    AppSettings,
    SettingsError,
    load_settings,
    parse_duration_options,
    save_settings,
)


def test_defaults_match_approved_mock_profile():
    settings = AppSettings()
    assert settings.schema_version == 2
    assert settings.llm.timeout_sec == 120
    assert settings.llm.allow_remote is False
    assert settings.llm.api_key_env_var == "LLMSHARE_API_KEY"
    assert settings.tts.provider == "azure"
    assert settings.tts.api_key_env_var == "AZURE_SPEECH_KEY"
    assert settings.tts.voice_candidates == ("zh-TW-HsiaoChenNeural",)
    assert settings.story.duration_min == 15
    assert settings.story.duration_options_min == (10, 15, 20)
    assert settings.budget.paid_api_budget_twd == 0
    assert settings.budget.block_unknown_billing is True
    assert settings.budget.allow_paid_fallback is False


def test_v1_settings_migrate_non_secret_preferences_and_drop_credential_manager_selector():
    legacy = {
        "schema_version": 1,
        "llm": {
            "base_url": "https://llm.example/v1",
            "model": "retained-model",
            "api_key_storage": "windows-credential-manager",
            "mock_mode": True,
            "provider": "mock",
            "allow_remote": False,
        },
        "tts": {"provider": "mock", "voice_id": "voice-retained", "region": "eastus"},
        "story": {"duration_min": 20},
        "output_dir": "C:/Stories",
    }

    migrated = AppSettings.from_dict(legacy)

    assert migrated.schema_version == 2
    assert migrated.llm.model == "retained-model"
    assert migrated.llm.provider == "openai-compatible"
    assert migrated.llm.api_key_env_var == "LLMSHARE_API_KEY"
    assert not hasattr(migrated.llm, "api_key_storage")
    assert not hasattr(migrated.llm, "mock_mode")
    assert migrated.tts.provider == "mock"
    assert migrated.tts.voice_candidates == ("voice-retained",)
    assert migrated.story.duration_options_min == (10, 15, 20)
    assert migrated.story.duration_min == 20
    assert migrated.output_dir == "C:/Stories"


def test_legacy_mock_fields_are_dropped_or_normalized_on_load(tmp_path):
    payload = AppSettings().to_dict()
    payload["llm"]["mock_mode"] = True
    payload["llm"]["provider"] = "mock"
    path = tmp_path / "settings.json"
    path.write_text(json.dumps(payload), encoding="utf-8")

    loaded = load_settings(path)

    assert not hasattr(loaded.llm, "mock_mode")
    assert loaded.llm.provider == "openai-compatible"
    assert loaded.tts.provider == "azure"


def test_legacy_settings_without_region_env_var_get_default(tmp_path):
    payload = AppSettings().to_dict()
    del payload["tts"]["region_env_var"]
    path = tmp_path / "settings.json"
    path.write_text(json.dumps(payload), encoding="utf-8")

    loaded = load_settings(path)

    assert loaded.tts.region_env_var == "AZURE_SPEECH_REGION"


def test_invalid_region_env_var_name_is_rejected():
    with pytest.raises(SettingsError):
        AppSettings.from_dict({"tts": {"region_env_var": "BAD-NAME"}})


def test_settings_save_load_is_utf8_atomic_and_contains_no_secret(tmp_path):
    path = tmp_path / "settings.json"
    settings = AppSettings()
    save_settings(settings, path)
    assert load_settings(path) == settings
    payload = path.read_text(encoding="utf-8")
    assert '"api_key_env_var": "LLMSHARE_API_KEY"' in payload
    assert "api_key_storage" not in payload
    assert "mock_mode" not in payload
    assert '"api_key":' not in payload
    assert '"secret":' not in payload
    assert not list(tmp_path.glob("*.tmp"))


def test_settings_reject_secret_and_nonzero_cost():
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


def test_duration_options_parse_positive_integers_trim_and_deduplicate():
    assert parse_duration_options(" 10 | 15|10| 20 ") == (10, 15, 20)
    with pytest.raises(SettingsError):
        parse_duration_options("")
    with pytest.raises(SettingsError):
        parse_duration_options("10||20")
    with pytest.raises(SettingsError):
        parse_duration_options("10|0")
    with pytest.raises(SettingsError):
        parse_duration_options("10|abc")


@pytest.mark.parametrize("name", ["", "9BAD", "HAS-DASH", "HAS SPACE", "A=B"])
def test_invalid_environment_variable_names_are_rejected(name):
    with pytest.raises(SettingsError):
        AppSettings.from_dict({"llm": {"api_key_env_var": name}})


def test_path_resolution_matches_windows_user_contract(tmp_path):
    paths = DreamStoryPaths.from_environment(
        {"LOCALAPPDATA": r"C:\Users\tester\AppData\Local", "USERPROFILE": r"C:\Users\tester"},
        home=tmp_path,
    )
    assert str(paths.local_root).endswith(r"AppData\Local\DreamStory")
    assert str(paths.default_output_dir).endswith(r"Music\DreamStory")
    assert paths.jobs_dir == paths.local_root / "data" / "jobs"


def test_example_settings_is_loadable():
    from pathlib import Path

    example = json.loads(Path("config/settings.example.json").read_text(encoding="utf-8"))
    settings = AppSettings.from_dict(example)
    assert settings.llm.timeout_sec == 120
    assert settings.schema_version == 2
