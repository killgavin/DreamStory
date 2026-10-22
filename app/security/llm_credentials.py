"""Resolve LLM credentials from the configured environment variable only."""

from __future__ import annotations

import os
from enum import StrEnum
from typing import Mapping

from app.config.settings import validate_environment_variable_name


LLM_ENVIRONMENT_VARIABLE = "LLMSHARE_API_KEY"


class LLMCredentialSource(StrEnum):
    ENVIRONMENT = "environment"
    UNSET = "unset"


class ResolvedLLMCredential:
    __slots__ = ("_value", "source")

    def __init__(self, value: str, source: LLMCredentialSource) -> None:
        self._value = value
        self.source = source

    @property
    def value(self) -> str:
        return self._value

    def __repr__(self) -> str:
        return f"ResolvedLLMCredential(source={self.source.value!r}, value=<redacted>)"


class LLMCredentialResolver:
    """Resolve the configured process environment variable; never use key stores."""

    def __init__(
        self,
        *,
        environment_variable_name: str = LLM_ENVIRONMENT_VARIABLE,
        environ: Mapping[str, str] | None = None,
    ) -> None:
        self.environment_variable_name = validate_environment_variable_name(environment_variable_name)
        self._environ = os.environ if environ is None else environ

    def __repr__(self) -> str:
        return f"LLMCredentialResolver(environment_variable_name={self.environment_variable_name!r}, value=<redacted>)"

    def resolve(self) -> ResolvedLLMCredential | None:
        value = self._environ.get(self.environment_variable_name, "").strip()
        if value:
            return ResolvedLLMCredential(value, LLMCredentialSource.ENVIRONMENT)
        return None
