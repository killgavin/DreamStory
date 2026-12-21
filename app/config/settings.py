"""Validated, non-secret application settings with atomic persistence."""

from __future__ import annotations

import json
import os
import tempfile
from dataclasses import asdict, dataclass
from pathlib import Path
import re
from typing import Any, Mapping
from urllib.parse import urlsplit

from app.models import DEFAULT_VOICE_ID


class SettingsError(ValueError):
    """Raised when settings are malformed or violate an approved limit."""


_ENV_NAME_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")
_REGION_SLUG_RE = re.compile(r"^[a-z0-9]+(?:-[a-z0-9]+)*$")

#: Background-music bed level under narration, in dB. Default -15 dB: the
#: -12 dB default made the finished bedtime file loud and flat overall
#: (2026-12-18 measurement), and raising the music alone was the wrong fix.
#: Existing stored settings keep their value.
BACKGROUND_MUSIC_VOLUME_DB_MIN = -24.0
BACKGROUND_MUSIC_VOLUME_DB_MAX = -6.0
BACKGROUND_MUSIC_VOLUME_DB_DEFAULT = -15.0


def validate_environment_variable_name(name: str) -> str:
    """Return a safe environment variable name without interpolating it into a shell."""
    if not isinstance(name, str) or not _ENV_NAME_RE.fullmatch(name):
        raise SettingsError("environment variable name is invalid")
    return name


def normalize_azure_region(region: str) -> str:
    """Return a normalized Azure region slug, or an empty string if invalid."""
    if not isinstance(region, str):
        return ""
    normalized = region.strip().lower()
    return normalized if _REGION_SLUG_RE.fullmatch(normalized) else ""


def parse_duration_options(value: str) -> tuple[int, ...]:
    """Parse a pipe-delimited list of positive duration minutes."""
    if not isinstance(value, str) or not value.strip():
        raise SettingsError("duration options are required")
    values: list[int] = []
    seen: set[int] = set()
    for part in value.split("|"):
        token = part.strip()
        if not token or not token.isdecimal():
            raise SettingsError("duration options must be positive integers separated by |")
        minutes = int(token)
        if minutes <= 0:
            raise SettingsError("duration options must be positive")
        if minutes not in seen:
            values.append(minutes)
            seen.add(minutes)
    if not values:
        raise SettingsError("duration options are required")
    return tuple(values)


@dataclass(frozen=True)
class LLMSettings:
    provider: str = "openai-compatible"
    base_url: str = "https://llm-share.duotify.com/v1"
    model: str = "deepseek-v4.1-flash"
    timeout_sec: int = 120
    connect_timeout_sec: int = 10
    allow_remote: bool = False
    auth_scheme: str = "bearer"
    api_key_env_var: str = "LLMSHARE_API_KEY"

    def __post_init__(self) -> None:
        if self.provider != "openai-compatible":
            raise SettingsError("unsupported LLM provider")
        if not self.model.strip():
            raise SettingsError("LLM model is required")
        if self.timeout_sec <= 0 or self.connect_timeout_sec <= 0:
            raise SettingsError("LLM timeouts must be positive")
        if self.auth_scheme != "bearer":
            raise SettingsError("auth_scheme must be bearer")
        validate_environment_variable_name(self.api_key_env_var)
        parsed = urlsplit(self.base_url)
        loopback = parsed.hostname in {"localhost", "127.0.0.1", "::1"}
        if parsed.scheme != "https" and not (parsed.scheme == "http" and loopback):
            raise SettingsError("base_url must use HTTPS; HTTP is allowed only for loopback stubs")
        if not parsed.hostname or parsed.username or parsed.password or parsed.fragment:
            raise SettingsError("base_url must not contain credentials or a fragment")


@dataclass(frozen=True)
class TTSSettings:
    provider: str = "azure"
    region: str = ""
    voice_id: str = DEFAULT_VOICE_ID
    api_key_env_var: str = "AZURE_SPEECH_KEY"
    # All three standard zh-TW voices selectable out of the box so the
    # user can A/B articulation softness without fetching the Azure list.
    voice_candidates: tuple[str, ...] = (
        "zh-TW-HsiaoChenNeural",
        "zh-TW-HsiaoYuNeural",
        "zh-TW-YunJheNeural",
    )
    # A+ listening test (2026-12-20): 0.8 felt right, 0.9 still fast.
    # New-settings default only; a stored rate is never rewritten.
    rate: float = 0.8
    # Gemini 3.8 Flash TTS (specs/42): independent voice/key-env fields so
    # switching providers never pollutes the Azure voice or key settings.
    # The key itself lives only in the named environment variable.
    gemini_voice_id: str = "Achernar"
    gemini_api_key_env_var: str = "GEMINI_API_KEY"

    def __post_init__(self) -> None:
        if self.provider not in {"mock", "azure", "gemini"}:
            raise SettingsError("unsupported TTS provider")
        if not self.voice_id.strip():
            raise SettingsError("voice_id is required")
        if not isinstance(self.gemini_voice_id, str) or not self.gemini_voice_id.strip():
            raise SettingsError("gemini_voice_id is required")
        object.__setattr__(self, "gemini_voice_id", self.gemini_voice_id.strip())
        validate_environment_variable_name(self.gemini_api_key_env_var)
        validate_environment_variable_name(self.api_key_env_var)
        if not isinstance(self.voice_candidates, (list, tuple)) or any(
            not isinstance(item, str) or not item.strip() for item in self.voice_candidates
        ):
            raise SettingsError("voice_candidates must contain non-empty voice IDs")
        candidates = tuple(dict.fromkeys(item.strip() for item in self.voice_candidates))
        if not candidates:
            candidates = (self.voice_id.strip(),)
        object.__setattr__(self, "voice_candidates", candidates)
        if isinstance(self.rate, bool) or not 0.8 <= float(self.rate) <= 1.0:
            raise SettingsError("rate must be between 0.80 and 1.00")


@dataclass(frozen=True)
class StorySettings:
    duration_min: int = 15
    duration_options_min: tuple[int, ...] = (10, 15, 20)
    locale: str = "zh-TW"

    def __post_init__(self) -> None:
        if not isinstance(self.duration_options_min, (list, tuple)):
            raise SettingsError("duration_options_min must be a list of positive integers")
        options = tuple(dict.fromkeys(self.duration_options_min))
        if not options or any(isinstance(item, bool) or not isinstance(item, int) or item <= 0 for item in options):
            raise SettingsError("duration options must contain positive integers")
        object.__setattr__(self, "duration_options_min", options)
        if isinstance(self.duration_min, bool) or not isinstance(self.duration_min, int) or self.duration_min <= 0:
            raise SettingsError("duration_min must be a positive integer")
        if self.duration_min not in options:
            raise SettingsError("duration_min must be present in duration_options_min")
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
    background_music_enabled: bool = True
    background_music_volume_db: float = BACKGROUND_MUSIC_VOLUME_DB_DEFAULT
    sentence_prosody_enabled: bool = True
    prosody_contour_enabled: bool = False

    def __post_init__(self) -> None:
        if self.bitrate_kbps != 128 or self.sample_rate_hz != 44100 or self.channels != 1:
            raise SettingsError("audio output must be mono, 44.1 kHz, 128 kbps")
        if self.fade_out_sec <= 0 or self.long_silence_warning_sec <= 0:
            raise SettingsError("audio timing settings must be positive")
        if not isinstance(self.background_music_enabled, bool):
            raise SettingsError("background_music_enabled must be a boolean")
        if not isinstance(self.sentence_prosody_enabled, bool):
            raise SettingsError("sentence_prosody_enabled must be a boolean")
        if not isinstance(self.prosody_contour_enabled, bool):
            raise SettingsError("prosody_contour_enabled must be a boolean")
        volume_db = self.background_music_volume_db
        if isinstance(volume_db, bool) or not isinstance(volume_db, (int, float)):
            raise SettingsError("background_music_volume_db must be a number")
        if not BACKGROUND_MUSIC_VOLUME_DB_MIN <= float(volume_db) <= BACKGROUND_MUSIC_VOLUME_DB_MAX:
            raise SettingsError(
                "background_music_volume_db must be between "
                f"{BACKGROUND_MUSIC_VOLUME_DB_MIN:g} and {BACKGROUND_MUSIC_VOLUME_DB_MAX:g} dB"
            )
        object.__setattr__(self, "background_music_volume_db", float(volume_db))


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
    schema_version: int = 3

    def __post_init__(self) -> None:
        if self.schema_version != 3:
            raise SettingsError("unsupported settings schema_version")

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, value: Mapping[str, Any]) -> AppSettings:
        schema_version = value.get("schema_version", 1)
        if isinstance(schema_version, bool) or not isinstance(schema_version, int) or schema_version not in {1, 2, 3}:
            raise SettingsError("unsupported settings schema_version")
        for group in ("llm", "tts", "story", "audio", "budget"):
            if not isinstance(value.get(group, {}), Mapping):
                raise SettingsError(f"{group} settings must be an object")
        # v1 used Credential Manager. The legacy selector is discarded while
        # all other non-secret preferences are migrated to environment names.
        llm_section = dict(value.get("llm", {}))
        tts_section = dict(value.get("tts", {}))
        story_section = dict(value.get("story", {}))
        legacy_region_env_name = tts_section.pop("region_env_var", None)
        if schema_version < 3:
            region_env_name = validate_environment_variable_name(
                "AZURE_SPEECH_REGION"
                if legacy_region_env_name is None
                else legacy_region_env_name
            )
            environment_region = normalize_azure_region(os.environ.get(region_env_name, ""))
            if environment_region:
                # Preserve the old env-first behavior once, then make settings.json
                # the sole source of truth for the region.
                tts_section["region"] = environment_region
        # v1 used Credential Manager and older files recorded mock_mode. Both
        # are unknown fields now and are discarded while all other non-secret
        # preferences are kept. A retired llm provider "mock" normalizes to the
        # only supported provider; tts provider "mock" remains a first-class
        # offline test provider and is preserved unchanged.
        llm_section.pop("api_key_storage", None)
        llm_section.pop("mock_mode", None)
        if llm_section.get("provider") == "mock":
            llm_section["provider"] = "openai-compatible"
        if schema_version == 1:
            llm_section.setdefault("api_key_env_var", "LLMSHARE_API_KEY")
            tts_section.setdefault("api_key_env_var", "AZURE_SPEECH_KEY")
            tts_section.setdefault("voice_candidates", (tts_section.get("voice_id") or DEFAULT_VOICE_ID,))
            story_section.setdefault("duration_options_min", (10, 15, 20))
            options = story_section["duration_options_min"]
            if not isinstance(options, (list, tuple)) or not options:
                raise SettingsError("duration_options_min must contain positive integers")
            if story_section.get("duration_min", 15) not in options:
                story_section["duration_min"] = 15 if 15 in options else options[0]
        for group in ("llm", "tts", "story", "audio", "budget"):
            section = {"llm": llm_section, "tts": tts_section, "story": story_section}.get(group, value.get(group, {}))
            if any(key.lower() in {"api_key", "azure_key", "gemini_key", "gemini_api_key", "secret", "password"} for key in section):
                raise SettingsError("secrets must not be stored in settings.json")
        try:
            return cls(
                llm=LLMSettings(**llm_section),
                tts=TTSSettings(**tts_section),
                story=StorySettings(**story_section),
                audio=AudioSettings(**value.get("audio", {})),
                budget=BudgetSettings(**value.get("budget", {})),
                output_dir=value.get("output_dir", ""),
                schema_version=3,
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
    settings = AppSettings.from_dict(value)
    source_version = value.get("schema_version", 1)
    if isinstance(source_version, int) and not isinstance(source_version, bool) and source_version < 3:
        save_settings(settings, settings_path)
    return settings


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
