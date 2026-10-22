import queue
import threading

import pytest

from app.config.settings import AppSettings
from app.gui.settings_dialog import SettingsDialog


class FakeVar:
    def __init__(self, value=""):
        self.value = value

    def get(self):
        return self.value

    def set(self, value):
        self.value = value


class FakeCombo:
    def __init__(self):
        self.configured = None

    def configure(self, **kwargs):
        self.configured = kwargs["values"]


class FakeWindow:
    def winfo_exists(self):
        return True

    def after(self, *_args):
        return None


def make_dialog(monkeypatch, base_url="https://llm.example/v1", key="test-env-key"):
    if key:
        monkeypatch.setenv("CUSTOM_LLM_KEY", key)
    else:
        monkeypatch.delenv("CUSTOM_LLM_KEY", raising=False)
    dialog = object.__new__(SettingsDialog)
    dialog.base_url = FakeVar(base_url)
    dialog.llm_key_env_name = FakeVar("CUSTOM_LLM_KEY")
    dialog.llm_key = FakeVar(key)
    dialog.llm_model = FakeVar("selected-model")
    dialog.model_options = ("old-model",)
    dialog.model_combo = FakeCombo()
    dialog.settings = AppSettings()
    dialog.llm_test_environ = {"CUSTOM_LLM_KEY": key} if key else {}
    dialog.window = FakeWindow()
    dialog.status = FakeVar()
    dialog.test_events = queue.Queue()
    dialog.testing = False
    dialog._closed = False
    return dialog


def install_fake_adapter(monkeypatch, result=("test-model",), error=None):
    calls = []

    class FakeAdapter:
        def __init__(self, settings, *, credential_resolver):
            self.settings = settings
            self.credential_resolver = credential_resolver

        def list_models(self, *, authorization):
            calls.append((self.settings, authorization, threading.get_ident()))
            if error is not None:
                raise error
            return result

    monkeypatch.setattr("app.gui.settings_dialog.OpenAICompatibleAdapter", FakeAdapter)
    return calls


def _allow_remote(monkeypatch, prompts):
    monkeypatch.setattr(
        "app.gui.settings_dialog.messagebox.askyesno",
        lambda *args, **kwargs: prompts.append((args, kwargs)) or True,
    )


def test_remote_test_requires_confirmation_and_only_calls_models(monkeypatch):
    dialog = make_dialog(monkeypatch)
    prompts = []
    _allow_remote(monkeypatch, prompts)
    calls = install_fake_adapter(monkeypatch)
    ui_thread = threading.get_ident()

    dialog._test_llm_connection()

    kind, result = dialog.test_events.get(timeout=2)
    settings, authorization, worker_thread = calls[0]
    assert kind == "llm-test-ok"
    assert len(calls) == 1
    assert settings.base_url == "https://llm.example/v1"
    assert settings.api_key_env_var == "CUSTOM_LLM_KEY"
    assert settings.allow_remote is True and settings.mock_mode is False
    assert authorization.target_host == "llm.example"
    assert authorization.estimated_cost_twd == 0
    assert authorization.per_story_budget_twd == 0
    assert worker_thread != ui_thread
    assert result == (("test-model",), "llm.example", True)
    prompt_text = prompts[0][0][1]
    assert "/models" in prompt_text and "NT$0" in prompt_text
    assert "test-env-key" not in prompt_text


def test_model_fetch_updates_choices_without_changing_selection(monkeypatch):
    dialog = make_dialog(monkeypatch)
    dialog.llm_model.set("selected-model")
    prompts = []
    _allow_remote(monkeypatch, prompts)
    install_fake_adapter(monkeypatch, result=("model-a", "model-b"))

    dialog._get_llm_models()
    event = dialog.test_events.get(timeout=2)
    dialog.test_events.put(event)
    SettingsDialog._poll_test_events(dialog)

    assert event[0] == "llm-models-ok"
    assert dialog.model_options == ("model-a", "model-b")
    assert dialog.model_combo.configured == ("model-a", "model-b")
    assert dialog.llm_model.get() == "selected-model"


def test_model_fetch_failure_preserves_choices_and_selection(monkeypatch):
    from app.llm.adapter import LLMError, LLMErrorCode

    dialog = make_dialog(monkeypatch)
    prompts = []
    _allow_remote(monkeypatch, prompts)
    install_fake_adapter(monkeypatch, error=LLMError(LLMErrorCode.AUTH_FAILED, "secret"))

    dialog._get_llm_models()
    event = dialog.test_events.get(timeout=2)
    dialog.test_events.put(event)
    SettingsDialog._poll_test_events(dialog)

    assert event[0] == "llm-models-error"
    assert dialog.model_options == ("old-model",)
    assert dialog.llm_model.get() == "selected-model"
    assert "secret" not in dialog.status.get()


def test_missing_environment_key_stops_before_consent_or_request(monkeypatch):
    dialog = make_dialog(monkeypatch, key="")
    prompts = []
    monkeypatch.setattr("app.gui.settings_dialog.messagebox.askyesno", lambda *a, **k: prompts.append(True))
    calls = install_fake_adapter(monkeypatch)

    dialog._test_llm_connection()

    assert prompts == []
    assert calls == []
    assert dialog.testing is False
    assert dialog.test_events.empty()
    assert "尚未連線" in dialog.status.get()


def test_declining_remote_test_sends_no_request(monkeypatch):
    dialog = make_dialog(monkeypatch)
    monkeypatch.setattr("app.gui.settings_dialog.messagebox.askyesno", lambda *args, **kwargs: False)
    calls = install_fake_adapter(monkeypatch)

    dialog._test_llm_connection()

    assert calls == []
    assert dialog.testing is False
    assert "已取消" in dialog.status.get()
    assert dialog.test_events.empty()


def test_remote_http_url_is_rejected_without_prompt_or_request(monkeypatch):
    dialog = make_dialog(monkeypatch, "http://llm.example/v1")
    prompts = []
    monkeypatch.setattr("app.gui.settings_dialog.messagebox.askyesno", lambda *a, **k: prompts.append(True))
    calls = install_fake_adapter(monkeypatch)

    dialog._test_llm_connection()

    assert prompts == []
    assert calls == []
    assert "HTTPS" in dialog.status.get()


def test_loopback_stub_does_not_require_remote_confirmation(monkeypatch):
    dialog = make_dialog(monkeypatch, "http://127.0.0.1:9000/v1")
    monkeypatch.setattr("app.gui.settings_dialog.messagebox.askyesno", lambda *a, **k: pytest.fail("unexpected prompt"))
    calls = install_fake_adapter(monkeypatch)

    dialog._test_llm_connection()

    assert dialog.test_events.get(timeout=2)[0] == "llm-test-ok"
    assert len(calls) == 1
    assert calls[0][1].target_host == "127.0.0.1"
