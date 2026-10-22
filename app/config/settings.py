"""Validated, non-secret application settings with atomic persistence."""

from __future__ import annotations

import json
import os
import tempfile
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any, Mapping
from urllib.parse import urlsplit

from app.models import DEFAULT_VOICE_ID


class SettingsError(ValueError):
    """Raised when settings are malformed or violate an approved limit."""


@dataclass(frozen=True)
class LLMSettings:
    provider: str = "openai-compatible"
    base_url: str = "https://llm-share.duotify.com/v1"
    model: str = "deepseek-v4.1-flash"
    timeout_sec: int = 120
    connect_timeout_sec: int = 10
    allow_remote: bool = False
    auth_scheme: str = "bearer"
    api_key_storage: str = "windows-credential-manager"
    mock_mode: bool = True

    def __post_init__(self) -> None:
        if self.provider not in {"mock", "openai-compatible"}:
            raise SettingsError("unsupported LLM provider")
        if not self.model.strip():
            raise SettingsError("LLM model is required")
        if self.timeout_sec <= 0 or self.connect_timeout_sec <= 0:
            raise SettingsError("LLM timeouts must be positive")
        if self.auth_scheme != "bearer":
            raise SettingsError("auth_scheme must be bearer")
        if self.api_key_storage != "windows-credential-manager":
            raise SettingsError("API keys must use Windows Credential Manager")
        parsed = urlsplit(self.base_url)
        loopback = parsed.hostname in {"localhost", "127.0.0.1", "::1"}
        if parsed.scheme != "https" and not (parsed.scheme == "http" and loopback):
            raise SettingsError("base_url must use HTTPS; HTTP is allowed only for loopback stubs")
        if not parsed.hostname or parsed.username or parsed.password or parsed.fragment:
            raise SettingsError("base_url must not contain credentials or a fragment")
        if self.mock_mode and self.allow_remote:
            raise SettingsError("mock_mode and allow_remote cannot both be enabled")


@dataclass(frozen=True)
class TTSSettings:
    provider: str = "mock"
    region: str = ""
    voice_id: str = DEFAULT_VOICE_ID
    rate: float = 0.9

    def __post_init__(self) -> None:
        if self.provider not in {"mock", "azure"}:
            raise SettingsError("unsupported TTS provider")
        if not self.voice_id.strip():
            raise SettingsError("voice_id is required")
        if isinstance(self.rate, bool) or not 0.8 <= float(self.rate) <= 1.0:
            raise SettingsError("rate must be between 0.80 and 1.00")


@dataclass(frozen=True)
class StorySettings:
    duration_min: int = 15
    locale: str = "zh-TW"

    def __post_init__(self) -> None:
        if self.duration_min not in {10, 15, 20}:
            raise SettingsError("duration_min must be 10, 15, or 20")
        if self.locale != "zh-TW":
            raise SettingsError("locale must be zh-TW")


@dataclass(frozen=True)
class AudioSettings:
    bitrate_kbps: int = 128
    sample_rate_hz: int = 44100
    channels: int = 1
    loudness_target_lufs: float = -19.0
    true_peak_limit_dbtp: float = -2.0
    fade_out_sec: float = 4.0
    long_silence_warning_sec: float = 8.0

    def __post_init__(self) -> None:
        if self.bitrate_kbps != 128 or self.sample_rate_hz != 44100 or self.channels != 1:
            raise SettingsError("audio output must be mono, 44.1 kHz, 128 kbps")
        if self.fade_out_sec <= 0 or self.long_silence_warning_sec <= 0:
            raise SettingsError("audio timing settings must be positive")


@dataclass(frozen=True)
class BudgetSettings:
    paid_api_budget_twd: float = 0.0
    block_unknown_billing: bool = True
    allow_paid_fallback: bool = False

    def __post_init__(self) -> None:
        if self.paid_api_budget_twd != 0:
            raise SettingsError("the approved per-story additional API budget is NT$0")
        if not self.block_unknown_billing:
            raise SettingsError("unknown billing must be blocked")
        if self.allow_paid_fallback:
            raise SettingsError("paid provider fallback is disabled")


@dataclass(frozen=True)
class AppSettings:
    llm: LLMSettings = LLMSettings()
    tts: TTSSettings = TTSSettings()
    story: StorySettings = StorySettings()
    audio: AudioSettings = AudioSettings()
    budget: BudgetSettings = BudgetSettings()
    output_dir: str = ""
    schema_version: int = 1

    def __post_init__(self) -> None:
        if self.schema_version != 1:
            raise SettingsError("unsupported settings schema_version")

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, value: Mapping[str, Any]) -> AppSettings:
        for group in ("llm", "tts", "story", "audio", "budget"):
            section = value.get(group, {})
            if not isinstance(section, Mapping):
                raise SettingsError(f"{group} settings must be an object")
            if any(key.lower() in {"api_key", "azure_key", "secret", "password"} for key in section):
                raise SettingsError("secrets must not be stored in settings.json")
        try:
            return cls(
                llm=LLMSettings(**value.get("llm", {})),
                tts=TTSSettings(**value.get("tts", {})),
                story=StorySettings(**value.get("story", {})),
                audio=AudioSettings(**value.get("audio", {})),
                budget=BudgetSettings(**value.get("budget", {})),
                output_dir=value.get("output_dir", ""),
                schema_version=value.get("schema_version", 1),
            )
        except TypeError as exc:
            raise SettingsError("settings contain unknown or missing fields") from exc


def load_settings(path: str | Path) -> AppSettings:
    settings_path = Path(path)
    if not settings_path.exists():
        return AppSettings()
    try:
        value = json.loads(settings_path.read_text(encoding="utf-8"))
    except (OSError, UnicodeError, json.JSONDecodeError) as exc:
        raise SettingsError("settings file could not be read") from exc
    if not isinstance(value, Mapping):
        raise SettingsError("settings root must be a JSON object")
    return AppSettings.from_dict(value)


def save_settings(settings: AppSettings, path: str | Path) -> None:
    settings_path = Path(path)
    settings_path.parent.mkdir(parents=True, exist_ok=True)
    temporary_path: str | None = None
    try:
        with tempfile.NamedTemporaryFile(
            mode="w", encoding="utf-8", newline="\n", dir=settings_path.parent,
            prefix=f".{settings_path.name}.", suffix=".tmp", delete=False,
        ) as stream:
            temporary_path = stream.name
            json.dump(settings.to_dict(), stream, ensure_ascii=False, indent=2)
            stream.write("\n")
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temporary_path, settings_path)
    except OSError as exc:
        if temporary_path:
            try:
                os.unlink(temporary_path)
            except OSError:
                pass
        raise SettingsError("settings could not be saved atomically") from exc
