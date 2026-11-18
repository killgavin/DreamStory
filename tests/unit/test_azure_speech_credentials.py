import json

import pytest

from app.security.azure_speech_credentials import (
    AzureCredentialSource,
    AzureSpeechCredentialResolver,
    ResolvedAzureCredential,
    resolve_azure_region,
)


def test_resolver_uses_configured_environment_name_only():
    resolver = AzureSpeechCredentialResolver(
        environment_variable_name="CUSTOM_AZURE_TOKEN",
        environ={"CUSTOM_AZURE_TOKEN": " env-key "},
    )

    resolved = resolver.resolve()

    assert resolved is not None
    assert resolved.value == "env-key"
    assert resolved.source is AzureCredentialSource.ENVIRONMENT
    assert "env-key" not in repr(resolved)
    assert "env-key" not in repr(resolver)


def test_missing_environment_key_returns_none_without_storage_fallback():
    resolver = AzureSpeechCredentialResolver(environ={})
    assert resolver.resolve() is None
    assert resolver.current_key() is None


def test_begin_and_end_operation_pin_the_environment_value():
    environment = {"AZURE_SPEECH_KEY": "initial-value"}
    resolver = AzureSpeechCredentialResolver(environ=environment)
    resolved = resolver.resolve()
    assert resolved is not None
    resolver.begin_operation(resolved)
    environment["AZURE_SPEECH_KEY"] = "changed-value"

    assert resolver.current_key() == "initial-value"
    resolver.end_operation()
    assert resolver.current_key() == "changed-value"


def test_resolved_credential_cannot_be_serialized_to_json():
    secret = "unique-credential-sentinel"
    resolved = ResolvedAzureCredential(secret, AzureCredentialSource.ENVIRONMENT)
    with pytest.raises(TypeError) as exc:
        json.dumps(resolved)
    assert secret not in str(exc.value)
    assert secret not in repr(resolved)


@pytest.mark.parametrize("region", ["westus2", "east-us", "japaneast"])
def test_region_accepts_expected_azure_region_slug(region):
    assert resolve_azure_region("", environ={"AZURE_SPEECH_REGION": region}) == region


@pytest.mark.parametrize("region", ["", "https://host", "westus2.attacker", "../westus2", "-westus"])
def test_region_rejects_missing_or_host_injection_values(region):
    assert resolve_azure_region(region, environ={}) == ""


def test_environment_region_has_priority_over_gui_value():
    assert resolve_azure_region("eastus", environ={"AZURE_SPEECH_REGION": "westus2"}) == "westus2"


def test_invalid_environment_region_can_be_corrected_by_gui_value():
    assert resolve_azure_region("eastus", environ={"AZURE_SPEECH_REGION": "bad.region"}) == "eastus"


def test_custom_environment_variable_name_is_honoured():
    assert (
        resolve_azure_region("eastus", environ={"CUSTOM_REGION": "westus2"}, variable_name="CUSTOM_REGION")
        == "westus2"
    )
    assert resolve_azure_region("eastus", environ={}, variable_name="CUSTOM_REGION") == "eastus"


def test_default_variable_name_keeps_backwards_compatibility():
    assert resolve_azure_region("", environ={"AZURE_SPEECH_REGION": "japaneast"}) == "japaneast"
