"""Resolve the Gemini API key from the configured environment variable.

The key is never stored in settings.json; only the variable name is.
Resolution mirrors the Azure Speech resolver (environment value plus a
short-lived operation snapshot) so the GUI prepare/finish flow is shared.
"""

from __future__ import annotations

from typing import Mapping

from app.security.azure_speech_credentials import AzureSpeechCredentialResolver

GEMINI_ENVIRONMENT_VARIABLE = "GEMINI_API_KEY"


class GeminiCredentialResolver(AzureSpeechCredentialResolver):
    """Environment-backed Gemini key resolver with a redacted repr."""

    def __init__(
        self,
        *,
        environment_variable_name: str = GEMINI_ENVIRONMENT_VARIABLE,
        environ: Mapping[str, str] | None = None,
    ) -> None:
        super().__init__(
            environment_variable_name=environment_variable_name, environ=environ
        )

    def __repr__(self) -> str:
        return (
            "GeminiCredentialResolver("
            f"environment_variable_name={self.environment_variable_name!r}, value=<redacted>)"
        )
