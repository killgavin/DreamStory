import os
import sys
import types

import pytest

from app.security.environment_variables import (
    EnvironmentVariableError,
    clear_user_environment_variable,
    save_user_environment_variable,
)
from app.security.llm_credentials import (
    LLMCredentialResolver,
    LLMCredentialSource,
    ResolvedLLMCredential,
)


def test_environment_key_uses_configured_name_and_redacts_repr():
    resolver = LLMCredentialResolver(
        environment_variable_name="CUSTOM_LLM_TOKEN",
        environ={"CUSTOM_LLM_TOKEN": " environment-secret "},
    )

    resolved = resolver.resolve()

    assert resolved is not None
    assert resolved.value == "environment-secret"
    assert resolved.source is LLMCredentialSource.ENVIRONMENT
    assert "environment-secret" not in repr(resolved)
    assert "environment-secret" not in repr(resolver)


def test_missing_or_blank_environment_key_has_no_credential_manager_fallback():
    assert LLMCredentialResolver(environ={}).resolve() is None
    assert LLMCredentialResolver(environ={"LLMSHARE_API_KEY": "  "}).resolve() is None


@pytest.mark.parametrize("name", ["", "9BAD", "HAS-DASH", "HAS SPACE", "A=B"])
def test_resolver_rejects_invalid_environment_names(name):
    with pytest.raises(ValueError):
        LLMCredentialResolver(environment_variable_name=name)


def test_resolved_credential_repr_redacts_the_value():
    credential = ResolvedLLMCredential("secret-sentinel", LLMCredentialSource.ENVIRONMENT)
    assert "secret-sentinel" not in repr(credential)
    assert "redacted" in repr(credential)


class _FakeRegistryKey:
    def __init__(self, store):
        self.store = store

    def __enter__(self):
        return self

    def __exit__(self, *_args):
        return False


def _fake_winreg():
    values = {}

    def delete_value(_key, name):
        if name not in values:
            raise FileNotFoundError(name)
        del values[name]

    module = types.SimpleNamespace(
        HKEY_CURRENT_USER=object(),
        KEY_SET_VALUE=2,
        REG_SZ=1,
        CreateKeyEx=lambda *_args: _FakeRegistryKey(values),
        OpenKey=lambda *_args: _FakeRegistryKey(values),
        SetValueEx=lambda _key, name, _reserved, _kind, value: values.__setitem__(name, value),
        DeleteValue=delete_value,
    )
    module.values = values
    return module


def test_save_and_clear_user_environment_key_persist_and_update_process(monkeypatch):
    registry = _fake_winreg()
    monkeypatch.setitem(sys.modules, "winreg", registry)
    monkeypatch.delenv("CUSTOM_TOKEN", raising=False)

    save_user_environment_variable("CUSTOM_TOKEN", "secret-value")

    assert registry.values == {"CUSTOM_TOKEN": "secret-value"}
    assert os.environ["CUSTOM_TOKEN"] == "secret-value"

    clear_user_environment_variable("CUSTOM_TOKEN")

    assert registry.values == {}
    assert "CUSTOM_TOKEN" not in os.environ


def test_invalid_env_value_is_not_saved_or_exposed(monkeypatch):
    registry = _fake_winreg()
    monkeypatch.setitem(sys.modules, "winreg", registry)
    with pytest.raises(EnvironmentVariableError):
        save_user_environment_variable("BAD-NAME", "secret-sentinel")
    with pytest.raises(EnvironmentVariableError):
        save_user_environment_variable("GOOD_NAME", "secret\x00sentinel")
    assert registry.values == {}
