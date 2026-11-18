"""Resolve Azure Speech credentials from the configured environment variable."""

from __future__ import annotations

import os
import re
import threading
from enum import StrEnum
from typing import Mapping

from app.config.settings import validate_environment_variable_name


AZURE_ENVIRONMENT_VARIABLE = "AZURE_SPEECH_KEY"


class AzureCredentialSource(StrEnum):
    ENVIRONMENT = "environment"
    UNSET = "unset"


class ResolvedAzureCredential:
    __slots__ = ("_value", "source")

    def __init__(self, value: str, source: AzureCredentialSource) -> None:
        self._value = value
        self.source = source

    @property
    def value(self) -> str:
        return self._value

    def __repr__(self) -> str:
        return f"ResolvedAzureCredential(source={self.source.value!r}, value=<redacted>)"


class AzureSpeechCredentialResolver:
    """Resolve current environment values and short-lived auth replacements."""

    def __init__(
        self,
        *,
        environment_variable_name: str = AZURE_ENVIRONMENT_VARIABLE,
        environ: Mapping[str, str] | None = None,
    ) -> None:
        self.environment_variable_name = validate_environment_variable_name(environment_variable_name)
        self._environ = os.environ if environ is None else environ
        self._operation_value: str | None = None
        self._lock = threading.RLock()

    def __repr__(self) -> str:
        return f"AzureSpeechCredentialResolver(environment_variable_name={self.environment_variable_name!r}, value=<redacted>)"

    def resolve(self) -> ResolvedAzureCredential | None:
        value = self._environ.get(self.environment_variable_name, "").strip()
        if value:
            return ResolvedAzureCredential(value, AzureCredentialSource.ENVIRONMENT)
        return None

    def begin_operation(self, credential: ResolvedAzureCredential) -> None:
        with self._lock:
            self._operation_value = credential.value

    def current_key(self) -> str | None:
        with self._lock:
            if self._operation_value:
                return self._operation_value
        resolved = self.resolve()
        return resolved.value if resolved else None

    def end_operation(self) -> None:
        with self._lock:
            self._operation_value = None

    def source(self) -> AzureCredentialSource:
        resolved = self.resolve()
        return resolved.source if resolved else AzureCredentialSource.UNSET


_REGION_RE = re.compile(r"^[a-z0-9]+(?:-[a-z0-9]+)*$")


def resolve_azure_region(
    configured: str = "",
    *,
    environ: Mapping[str, str] | None = None,
    variable_name: str = "AZURE_SPEECH_REGION",
) -> str:
    environment = os.environ if environ is None else environ
    name = validate_environment_variable_name(variable_name)
    environment_region = environment.get(name, "").strip().lower()
    if environment_region and _REGION_RE.fullmatch(environment_region):
        return environment_region
    region = configured.strip().lower()
    return region if _REGION_RE.fullmatch(region) else ""
