import json
import os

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
    assert settings.schema_version == 3
    assert settings.llm.timeout_sec == 120
    assert settings.llm.allow_remote is False
    assert settings.llm.api_key_env_var == "LLMSHARE_API_KEY"
    assert settings.tts.provider == "azure"
    assert settings.tts.api_key_env_var == "AZURE_SPEECH_KEY"
    assert settings.tts.voice_candidates == ("zh-TW-HsiaoChenNeural", "zh-TW-HsiaoYuNeural", "zh-TW-YunJheNeural")
    assert settings.tts.rate == 0.8  # A+ new-settings default; stored rate untouched
    assert settings.story.duration_min == 15
    assert settings.story.duration_options_min == (10, 15, 20)
    assert "budget" not in settings.to_dict()  # BudgetSettings removed (audit item 7)
    legacy = AppSettings.from_dict({"schema_version": 3, "budget": {"paid_api_budget_twd": 0}})
    assert "budget" not in legacy.to_dict()


def test_v1_settings_migrate_non_secret_preferences_and_drop_credential_manager_selector(monkeypatch):
    monkeypatch.delenv("AZURE_SPEECH_REGION", raising=False)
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

    assert migrated.schema_version == 3
    assert migrated.llm.model == "retained-model"
    assert migrated.llm.provider == "openai-compatible"
    assert migrated.llm.api_key_env_var == "LLMSHARE_API_KEY"
    assert not hasattr(migrated.llm, "api_key_storage")
    assert not hasattr(migrated.llm, "mock_mode")
    assert migrated.tts.provider == "mock"
    assert migrated.tts.region == "eastus"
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


def test_v2_settings_migrate_effective_environment_region_to_json_once(tmp_path, monkeypatch):
    payload = AppSettings().to_dict()
    payload["schema_version"] = 2
    payload["tts"]["region"] = "eastus"
    payload["tts"]["region_env_var"] = "CUSTOM_REGION"
    monkeypatch.setenv("CUSTOM_REGION", " westus2 ")
    path = tmp_path / "settings.json"
    path.write_text(json.dumps(payload), encoding="utf-8")

    loaded = load_settings(path)

    assert loaded.schema_version == 3
    assert loaded.tts.region == "westus2"
    assert os.environ["CUSTOM_REGION"] == " westus2 "
    migrated_payload = json.loads(path.read_text(encoding="utf-8"))
    assert migrated_payload["tts"]["region"] == "westus2"
    assert "region_env_var" not in migrated_payload["tts"]
    monkeypatch.setenv("CUSTOM_REGION", "centralus")
    assert load_settings(path).tts.region == "westus2"


def test_v2_settings_without_region_env_name_migrate_default_environment_region(tmp_path, monkeypatch):
    payload = AppSettings().to_dict()
    payload["schema_version"] = 2
    payload["tts"]["region"] = ""
    path = tmp_path / "settings.json"
    path.write_text(json.dumps(payload), encoding="utf-8")
    monkeypatch.setenv("AZURE_SPEECH_REGION", "japaneast")

    assert load_settings(path).tts.region == "japaneast"
    assert json.loads(path.read_text(encoding="utf-8"))["tts"]["region"] == "japaneast"
    assert os.environ["AZURE_SPEECH_REGION"] == "japaneast"


def test_v2_settings_migrate_saved_region_when_environment_region_is_invalid(tmp_path, monkeypatch):
    payload = AppSettings().to_dict()
    payload["schema_version"] = 2
    payload["tts"]["region"] = "eastus"
    payload["tts"]["region_env_var"] = "CUSTOM_REGION"
    monkeypatch.setenv("CUSTOM_REGION", "bad.region")
    path = tmp_path / "settings.json"
    path.write_text(json.dumps(payload), encoding="utf-8")

    assert load_settings(path).tts.region == "eastus"
    migrated_payload = json.loads(path.read_text(encoding="utf-8"))
    assert "region_env_var" not in migrated_payload["tts"]


@pytest.mark.parametrize("name", ["", "BAD-NAME"])
def test_invalid_legacy_region_env_var_name_is_rejected(name):
    with pytest.raises(SettingsError):
        AppSettings.from_dict({"schema_version": 2, "tts": {"region_env_var": name}})


def test_settings_save_load_is_utf8_atomic_and_contains_no_secret(tmp_path):
    path = tmp_path / "settings.json"
    settings = AppSettings()
    save_settings(settings, path)
    assert load_settings(path) == settings
    payload = path.read_text(encoding="utf-8")
    assert '"api_key_env_var": "LLMSHARE_API_KEY"' in payload
    assert '"schema_version": 3' in payload
    assert "region_env_var" not in payload
    assert "api_key_storage" not in payload
    assert "mock_mode" not in payload
    assert '"api_key":' not in payload
    assert '"secret":' not in payload
    assert not list(tmp_path.glob("*.tmp"))


def test_settings_reject_secret_and_nonzero_cost():
    with pytest.raises(SettingsError):
        AppSettings.from_dict({"llm": {"api_key": "must-not-persist"}})
    # Legacy budget section is ignored, not a fee gate (audit item 7).
    value = AppSettings().to_dict()
    value["budget"] = {"paid_api_budget_twd": 1}
    assert "budget" not in AppSettings.from_dict(value).to_dict()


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
    assert settings.schema_version == 3


def test_existing_custom_voice_candidates_are_preserved(tmp_path):
    # New three-voice default must not overwrite a stored custom list.
    payload = AppSettings().to_dict()
    payload["tts"]["voice_candidates"] = ["my-custom-voice", "zh-TW-YunJheNeural"]
    payload["tts"]["voice_id"] = "my-custom-voice"
    path = tmp_path / "settings.json"
    path.write_text(json.dumps(payload), encoding="utf-8")
    loaded = load_settings(path)
    assert loaded.tts.voice_candidates == ("my-custom-voice", "zh-TW-YunJheNeural")
    assert loaded.tts.voice_id == "my-custom-voice"
    # Round-trip keeps them too.
    save_settings(loaded, path)
    assert load_settings(path).tts.voice_candidates == loaded.tts.voice_candidates


def test_existing_stored_rate_0_9_is_preserved(tmp_path):
    # A+ default 0.8 is for new settings only; a stored 0.9 stays 0.9
    # through load and round-trip (never silently rewritten).
    payload = AppSettings().to_dict()
    payload["tts"]["rate"] = 0.9
    path = tmp_path / "settings.json"
    path.write_text(json.dumps(payload), encoding="utf-8")
    loaded = load_settings(path)
    assert loaded.tts.rate == 0.9
    save_settings(loaded, path)
    assert load_settings(path).tts.rate == 0.9
    assert json.loads(path.read_text(encoding="utf-8"))["tts"]["rate"] == 0.9


def test_removed_mainland_voices_fall_back_to_taiwan_voice():
    settings = AppSettings.from_dict({
        "schema_version": 3,
        "tts": {
            "voice_id": "zh-CN-XiaoxiaoNeural",
            "voice_candidates": ["zh-CN-XiaoxiaoNeural", "zh-TW-YunJheNeural"],
        },
    })
    assert settings.tts.voice_candidates == ("zh-TW-YunJheNeural",)
    assert settings.tts.voice_id == "zh-TW-YunJheNeural"
    only_removed = AppSettings.from_dict({
        "schema_version": 3,
        "tts": {
            "voice_id": "zh-CN-YunxiNeural",
            "voice_candidates": ["zh-CN-YunxiNeural"],
        },
    })
    assert only_removed.tts.voice_id == only_removed.tts.voice_candidates[0]
    assert "zh-CN" not in only_removed.tts.voice_id
