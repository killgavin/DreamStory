from dataclasses import replace
from types import SimpleNamespace

from app.config.settings import AppSettings, load_settings, save_settings
from app.gui.settings_dialog import MOCK_PROVIDER_NOTICE, SettingsDialog


class FakeVar:
    def __init__(self, value=""):
        self.value = value
        self.callbacks = []

    def get(self):
        return self.value

    def set(self, value):
        self.value = value
        for callback in self.callbacks:
            callback("", "", "write")

    def trace_add(self, _mode, callback):
        self.callbacks.append(callback)


class FakeList:
    def __init__(self, values=()):
        self.values = list(values)

    def size(self):
        return len(self.values)

    def get(self, index):
        return self.values[index]


def make_dialog(tmp_path):
    dialog = object.__new__(SettingsDialog)
    dialog.paths = SimpleNamespace(settings_file=tmp_path / "settings.json")
    dialog.settings = AppSettings()
    dialog.base_url = FakeVar("https://llm.example/v1")
    dialog.llm_model = FakeVar("test-model")
    dialog.llm_key_env_name = FakeVar("CUSTOM_LLM_KEY")
    dialog.llm_key = FakeVar("never-persist-this-sentinel")
    dialog.azure_region = FakeVar("eastus")
    dialog.region_env_name = FakeVar("AZURE_SPEECH_REGION")
    dialog.azure_provider = FakeVar("azure")
    dialog.provider_notice = FakeVar("")
    dialog.window = None
    dialog.azure_key_env_name = FakeVar("CUSTOM_AZURE_KEY")
    dialog.azure_key = FakeVar("another-secret-sentinel")
    dialog.candidate_voice_list = FakeList(("zh-TW-HsiaoChenNeural", "zh-TW-HsiaoYuNeural"))
    dialog.duration_options = FakeVar("10 | 15 | 20")
    dialog.output_dir = FakeVar(str(tmp_path / "output"))
    dialog.background_music = FakeVar(True)
    dialog.background_music_volume = FakeVar(-9.0)
    dialog.status = FakeVar()
    dialog.on_saved = lambda value: None
    return dialog


def test_save_nonsecret_settings_without_persisting_key_fields(tmp_path):
    dialog = make_dialog(tmp_path)
    saved = []
    dialog.on_saved = saved.append

    dialog._save()

    persisted = load_settings(dialog.paths.settings_file)
    assert len(saved) == 1
    assert persisted.llm.model == "test-model"
    assert persisted.llm.api_key_env_var == "CUSTOM_LLM_KEY"
    assert persisted.tts.provider == "azure"
    assert persisted.tts.region == "eastus"
    assert persisted.tts.region_env_var == "AZURE_SPEECH_REGION"
    assert persisted.tts.api_key_env_var == "CUSTOM_AZURE_KEY"
    assert persisted.tts.voice_candidates == ("zh-TW-HsiaoChenNeural", "zh-TW-HsiaoYuNeural")
    assert persisted.story.duration_options_min == (10, 15, 20)
    assert persisted.audio.background_music_enabled is True
    assert persisted.audio.background_music_volume_db == -9.0
    payload = dialog.paths.settings_file.read_text(encoding="utf-8")
    assert "mock_mode" not in payload
    assert "never-persist-this-sentinel" not in payload
    assert "another-secret-sentinel" not in payload
    assert "api_key_storage" not in payload
    assert "Windows 使用者環境變數" in dialog.status.get()


def make_mock_dialog(tmp_path):
    """Build a dialog whose saved provider is the offline mock fixture."""
    dialog = make_dialog(tmp_path)
    dialog.settings = replace(AppSettings(), tts=replace(AppSettings().tts, provider="mock"))
    dialog.azure_provider = FakeVar("mock")
    dialog.provider_notice = FakeVar(MOCK_PROVIDER_NOTICE)
    save_settings(dialog.settings, dialog.paths.settings_file)
    return dialog


def test_mock_provider_is_selectable_and_saves_without_extra_prompt(monkeypatch, tmp_path):
    dialog = make_mock_dialog(tmp_path)
    saved = []
    dialog.on_saved = saved.append
    prompts = []
    monkeypatch.setattr(
        "app.gui.settings_dialog.messagebox.askyesno",
        lambda *args, **kwargs: prompts.append(args) or True,
    )

    dialog._save()

    assert prompts == []  # mock is a supported provider, not a legacy value.
    assert len(saved) == 1
    assert load_settings(dialog.paths.settings_file).tts.provider == "mock"
    assert "已儲存" in dialog.status.get()


def test_switching_from_mock_to_azure_persists_azure(monkeypatch, tmp_path):
    dialog = make_mock_dialog(tmp_path)
    saved = []
    dialog.on_saved = saved.append
    # Selecting azure in the readonly combobox updates the variable and the notice.
    dialog.azure_provider.set("azure")
    dialog._on_provider_changed()

    dialog._save()

    assert dialog.provider_notice.get() == ""
    assert load_settings(dialog.paths.settings_file).tts.provider == "azure"
    assert len(saved) == 1


def test_azure_provider_save_never_asks_for_confirmation(monkeypatch, tmp_path):
    dialog = make_dialog(tmp_path)
    calls = []
    monkeypatch.setattr(
        "app.gui.settings_dialog.messagebox.askyesno",
        lambda *args, **kwargs: calls.append(args) or True,
    )

    dialog._save()

    assert calls == []
    assert load_settings(dialog.paths.settings_file).tts.provider == "azure"


def test_invalid_duration_or_empty_voice_candidates_prevents_save(tmp_path):
    dialog = make_dialog(tmp_path)
    dialog.duration_options.set("10||20")

    dialog._save()

    assert not dialog.paths.settings_file.exists()
    assert "未儲存" in dialog.status.get()

    dialog.duration_options.set("10|20")
    dialog.candidate_voice_list.values.clear()
    dialog._save()
    assert not dialog.paths.settings_file.exists()


def test_explicit_environment_key_save_and_clear_use_selected_name(monkeypatch, tmp_path):
    dialog = make_dialog(tmp_path)
    calls = []
    monkeypatch.setattr(
        "app.gui.settings_dialog.save_user_environment_variable",
        lambda name, value: calls.append(("save", name, value)),
    )
    monkeypatch.setattr(
        "app.gui.settings_dialog.clear_user_environment_variable",
        lambda name: calls.append(("clear", name)),
    )

    dialog._save_environment_key("llm")
    assert calls == [("save", "CUSTOM_LLM_KEY", "never-persist-this-sentinel")]
    assert "never-persist-this-sentinel" not in dialog.status.get()

    dialog._clear_environment_key("llm")
    assert calls[-1] == ("clear", "CUSTOM_LLM_KEY")
    assert dialog.llm_key.get() == ""
    assert "同名 Machine 環境變數" in dialog.status.get()


def test_changing_env_var_names_refreshes_both_display_fields(monkeypatch, tmp_path):
    dialog = make_dialog(tmp_path)
    monkeypatch.setenv("DREAMSTORY_TEST_LLM_KEY", "isolated-llm-sentinel")
    monkeypatch.setenv("DREAMSTORY_TEST_AZURE_KEY", "isolated-azure-sentinel")
    dialog.llm_key_env_name.trace_add("write", lambda *_: dialog._refresh_environment_key("llm"))
    dialog.azure_key_env_name.trace_add("write", lambda *_: dialog._refresh_environment_key("azure"))

    dialog.llm_key_env_name.set("DREAMSTORY_TEST_LLM_KEY")
    dialog.azure_key_env_name.set("DREAMSTORY_TEST_AZURE_KEY")

    assert dialog.llm_key.get() == "isolated-llm-sentinel"
    assert dialog.azure_key.get() == "isolated-azure-sentinel"

    dialog.llm_key_env_name.set("DREAMSTORY_UNSET_LLM_KEY")
    dialog.azure_key_env_name.set("DREAMSTORY_UNSET_AZURE_KEY")
    assert dialog.llm_key.get() == ""
    assert dialog.azure_key.get() == ""
