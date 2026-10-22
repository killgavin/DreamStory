"""Shared, versioned data contracts for the DreamStory pipeline."""

from __future__ import annotations

from dataclasses import asdict, dataclass, field, is_dataclass
from datetime import datetime, timezone
from enum import StrEnum
from pathlib import Path
from typing import Any, Mapping
from uuid import UUID, uuid4


SCHEMA_VERSION = 1
DEFAULT_VOICE_ID = "zh-TW-HsiaoChenNeural"


class ContractError(ValueError):
    """Raised when persisted or submitted data violates a shared contract."""


class JobState(StrEnum):
    CREATED = "CREATED"
    GENERATING = "GENERATING"
    VALIDATING = "VALIDATING"
    DRAFT_READY = "DRAFT_READY"
    SEGMENTING = "SEGMENTING"
    SYNTHESIZING = "SYNTHESIZING"
    POSTPROCESSING = "POSTPROCESSING"
    VERIFYING = "VERIFYING"
    COMPLETED = "COMPLETED"
    FAILED = "FAILED"
    CANCEL_REQUESTED = "CANCEL_REQUESTED"
    CANCELLED = "CANCELLED"


class SegmentState(StrEnum):
    PENDING = "pending"
    RUNNING = "running"
    DONE = "done"
    FAILED = "failed"


class SourceType(StrEnum):
    PASTE = "paste"
    TXT = "txt"
    PROMPT = "prompt"


class ProcessingMode(StrEnum):
    DIRECT = "direct"
    POLISH = "polish"
    GENERATE = "generate"


class StoryPhase(StrEnum):
    OPENING = "opening"
    EXPLORATION = "exploration"
    WINDING_DOWN = "winding_down"
    ENDING = "ending"


class TTSProvider(StrEnum):
    MOCK = "mock"
    AZURE = "azure"


def utc_now() -> datetime:
    return datetime.now(timezone.utc)


def _as_utc_text(value: datetime) -> str:
    if value.tzinfo is None or value.utcoffset() is None:
        raise ContractError("timestamps must include a timezone")
    return value.astimezone(timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z")


def _parse_datetime(value: str) -> datetime:
    if not isinstance(value, str):
        raise ContractError("timestamp must be a string")
    try:
        result = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError as exc:
        raise ContractError("invalid timestamp") from exc
    if result.tzinfo is None or result.utcoffset() is None:
        raise ContractError("timestamp must include a timezone")
    return result.astimezone(timezone.utc)


def to_primitive(value: Any) -> Any:
    """Convert contract values into JSON-compatible primitives."""
    if isinstance(value, StrEnum):
        return value.value
    if isinstance(value, datetime):
        return _as_utc_text(value)
    if isinstance(value, Path):
        return str(value)
    if is_dataclass(value) and not isinstance(value, type):
        return {key: to_primitive(item) for key, item in asdict(value).items()}
    if isinstance(value, Mapping):
        return {str(key): to_primitive(item) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [to_primitive(item) for item in value]
    return value


@dataclass(frozen=True)
class StoryRequest:
    topic: str
    duration_min: int = 15
    locale: str = "zh-TW"
    prompt_version: str = "v1"
    seed: int | None = None

    def __post_init__(self) -> None:
        if not isinstance(self.topic, str) or not 1 <= len(self.topic.strip()) <= 100:
            raise ContractError("topic must contain 1 to 100 non-whitespace characters")
        if isinstance(self.duration_min, bool) or not isinstance(self.duration_min, int) or self.duration_min <= 0:
            raise ContractError("duration_min must be a positive integer")
        if self.locale != "zh-TW":
            raise ContractError("locale must be zh-TW")
        if not self.prompt_version.strip():
            raise ContractError("prompt_version is required")


@dataclass(frozen=True)
class JobRequest:
    source_type: SourceType
    processing_mode: ProcessingMode
    content: str
    duration_min: int = 15
    voice_id: str = DEFAULT_VOICE_ID
    rate: float = 0.9
    locale: str = "zh-TW"
    source_path: str | None = None
    rights_confirmed: bool = False
    prompt_version: str = "v1"
    output_format: str = "mp3"

    def __post_init__(self) -> None:
        try:
            object.__setattr__(self, "source_type", SourceType(self.source_type))
            object.__setattr__(self, "processing_mode", ProcessingMode(self.processing_mode))
        except ValueError as exc:
            raise ContractError("unsupported source type or processing mode") from exc
        if not isinstance(self.content, str):
            raise ContractError("content must be text")
        if isinstance(self.duration_min, bool) or not isinstance(self.duration_min, int) or self.duration_min <= 0:
            raise ContractError("duration_min must be a positive integer")
        if not self.voice_id.strip():
            raise ContractError("voice_id is required")
        if isinstance(self.rate, bool) or not 0.8 <= float(self.rate) <= 1.0:
            raise ContractError("rate must be between 0.80 and 1.00")
        if self.locale != "zh-TW":
            raise ContractError("locale must be zh-TW")
        if self.output_format.lower() != "mp3":
            raise ContractError("output_format must be mp3")
        if self.source_type is SourceType.PROMPT:
            if self.processing_mode is not ProcessingMode.GENERATE:
                raise ContractError("prompt source requires generate mode")
            if not 1 <= len(self.content.strip()) <= 100:
                raise ContractError("prompt topic must contain 1 to 100 characters")
            if self.source_path is not None:
                raise ContractError("prompt source cannot have a source_path")
        else:
            if self.processing_mode is ProcessingMode.GENERATE:
                raise ContractError("existing-story source cannot use generate mode")
            if not self.content.strip() and not self.source_path:
                raise ContractError("existing-story content or persisted source_path is required")
            if self.source_type is SourceType.TXT and not self.source_path:
                raise ContractError("TXT source requires source_path")

    def validate_ready_for_processing(self) -> None:
        if self.source_type in (SourceType.PASTE, SourceType.TXT) and not self.rights_confirmed:
            raise ContractError("confirm appropriate usage rights before processing imported text")

    def to_manifest_dict(self) -> dict[str, Any]:
        result = to_primitive(self)
        if self.source_type in (SourceType.PASTE, SourceType.TXT):
            # Imported source text is persisted once in its immutable source file.
            result.pop("content", None)
        return result

    @classmethod
    def from_dict(cls, value: Mapping[str, Any]) -> JobRequest:
        return cls(
            source_type=value["source_type"],
            processing_mode=value["processing_mode"],
            content=value.get("content", ""),
            duration_min=value.get("duration_min", 15),
            voice_id=value.get("voice_id", DEFAULT_VOICE_ID),
            rate=value.get("rate", 0.9),
            locale=value.get("locale", "zh-TW"),
            source_path=value.get("source_path"),
            rights_confirmed=bool(value.get("rights_confirmed", False)),
            prompt_version=value.get("prompt_version", "v1"),
            output_format=value.get("output_format", "mp3"),
        )


@dataclass(frozen=True)
class StorySegment:
    index: int
    text: str
    phase: StoryPhase | None = None
    estimated_sec: float | None = None

    def __post_init__(self) -> None:
        if self.index < 0:
            raise ContractError("segment index must be non-negative")
        if not isinstance(self.text, str) or not self.text.strip():
            raise ContractError("segment text cannot be empty")
        if self.phase is not None:
            try:
                object.__setattr__(self, "phase", StoryPhase(self.phase))
            except ValueError as exc:
                raise ContractError("unsupported story phase") from exc
        if self.estimated_sec is not None and self.estimated_sec <= 0:
            raise ContractError("estimated_sec must be positive when provided")


@dataclass(frozen=True)
class StoryResult:
    title: str
    language: str
    segments: tuple[StorySegment, ...]
    metadata: Mapping[str, Any] = field(default_factory=dict)

    def __post_init__(self) -> None:
        if not self.title.strip():
            raise ContractError("title is required")
        if self.language != "zh-TW":
            raise ContractError("language must be zh-TW")
        normalized = tuple(self.segments)
        object.__setattr__(self, "segments", normalized)
        if not normalized:
            raise ContractError("story must contain at least one segment")
        if [item.index for item in normalized] != list(range(len(normalized))):
            raise ContractError("segment indexes must be contiguous and start at 0")

    def validate_generated_phases(self) -> None:
        expected = list(StoryPhase)
        actual = [item.phase for item in self.segments]
        if any(value is None for value in actual):
            raise ContractError("generated story segments require a phase")
        phase_order = [expected.index(value) for value in actual if value is not None]
        if phase_order != sorted(phase_order) or set(actual) != set(expected):
            raise ContractError("generated story phases must contain all four phases in order")

    @classmethod
    def from_dict(cls, value: Mapping[str, Any]) -> StoryResult:
        segments = tuple(
            StorySegment(
                index=item["index"],
                text=item["text"],
                phase=item.get("phase"),
                estimated_sec=item.get("estimated_sec"),
            )
            for item in value.get("segments", ())
        )
        return cls(
            title=value["title"],
            language=value.get("language", "zh-TW"),
            segments=segments,
            metadata=value.get("metadata", {}),
        )


@dataclass(frozen=True)
class TTSRequest:
    text: str
    voice_id: str = DEFAULT_VOICE_ID
    rate: float = 0.9
    pitch: float = 0.0
    output_format: str = "wav"
    provider: TTSProvider = TTSProvider.MOCK
    provider_options: Mapping[str, Any] = field(default_factory=dict)

    def __post_init__(self) -> None:
        if not isinstance(self.text, str) or not self.text:
            raise ContractError("TTS text cannot be empty")
        try:
            object.__setattr__(self, "provider", TTSProvider(self.provider))
        except ValueError as exc:
            raise ContractError("unsupported TTS provider") from exc
        if not self.voice_id.strip():
            raise ContractError("voice_id is required")
        if isinstance(self.rate, bool) or not 0.8 <= float(self.rate) <= 1.0:
            raise ContractError("rate must be between 0.80 and 1.00")
        if self.output_format.lower() not in {"wav", "mp3"}:
            raise ContractError("TTS output_format must be wav or mp3")


@dataclass(frozen=True)
class TTSResult:
    path: str
    duration_sec: float
    cache_key: str
    provider_request_id: str | None = None

    def __post_init__(self) -> None:
        if not self.path.strip() or self.duration_sec <= 0 or not self.cache_key.strip():
            raise ContractError("TTS result requires a path, positive duration, and cache key")


@dataclass(frozen=True)
class SegmentRecord:
    index: int
    state: SegmentState = SegmentState.PENDING
    text_hash: str = ""
    cache_key: str | None = None
    file_path: str | None = None
    source_start: int | None = None
    source_end: int | None = None
    error_code: str | None = None

    def __post_init__(self) -> None:
        if self.index < 0:
            raise ContractError("segment index must be non-negative")
        try:
            object.__setattr__(self, "state", SegmentState(self.state))
        except ValueError as exc:
            raise ContractError("unsupported segment state") from exc
        if (self.source_start is None) != (self.source_end is None):
            raise ContractError("source_start and source_end must be specified together")
        if self.source_start is not None and not 0 <= self.source_start <= self.source_end:
            raise ContractError("invalid source offsets")


@dataclass(frozen=True)
class JobManifest:
    job_id: str = field(default_factory=lambda: str(uuid4()))
    state: JobState = JobState.CREATED
    request: JobRequest = field(default_factory=lambda: JobRequest(SourceType.PROMPT, ProcessingMode.GENERATE, "story"))
    created_at: datetime = field(default_factory=utc_now)
    updated_at: datetime = field(default_factory=utc_now)
    source_content_sha256: str | None = None
    story: StoryResult | None = None
    segments: tuple[SegmentRecord, ...] = ()
    output_path: str | None = None
    duration_sec: float | None = None
    error_code: str | None = None
    schema_version: int = SCHEMA_VERSION

    def __post_init__(self) -> None:
        try:
            UUID(self.job_id)
            object.__setattr__(self, "state", JobState(self.state))
        except (ValueError, TypeError, AttributeError) as exc:
            raise ContractError("job_id or state is invalid") from exc
        if self.schema_version != SCHEMA_VERSION:
            raise ContractError("unsupported manifest schema_version")
        if self.created_at.tzinfo is None or self.updated_at.tzinfo is None:
            raise ContractError("manifest timestamps must be timezone-aware")
        records = tuple(self.segments)
        object.__setattr__(self, "segments", records)
        if [item.index for item in records] != list(range(len(records))):
            raise ContractError("manifest segment indexes must be contiguous")
        if self.duration_sec is not None and self.duration_sec <= 0:
            raise ContractError("duration_sec must be positive when provided")

    def to_dict(self) -> dict[str, Any]:
        return {
            "schema_version": self.schema_version,
            "job_id": self.job_id,
            "state": self.state.value,
            "created_at": _as_utc_text(self.created_at),
            "updated_at": _as_utc_text(self.updated_at),
            "request": self.request.to_manifest_dict(),
            "source_content_sha256": self.source_content_sha256,
            "story": to_primitive(self.story),
            "segments": to_primitive(self.segments),
            "output_path": self.output_path,
            "duration_sec": self.duration_sec,
            "error_code": self.error_code,
        }

    @classmethod
    def from_dict(cls, value: Mapping[str, Any]) -> JobManifest:
        story_value = value.get("story")
        return cls(
            job_id=value["job_id"],
            state=value["state"],
            request=JobRequest.from_dict(value["request"]),
            created_at=_parse_datetime(value["created_at"]),
            updated_at=_parse_datetime(value["updated_at"]),
            source_content_sha256=value.get("source_content_sha256"),
            story=StoryResult.from_dict(story_value) if story_value else None,
            segments=tuple(SegmentRecord(**item) for item in value.get("segments", ())),
            output_path=value.get("output_path"),
            duration_sec=value.get("duration_sec"),
            error_code=value.get("error_code"),
            schema_version=value.get("schema_version", SCHEMA_VERSION),
        )


@dataclass(frozen=True)
class PipelineResult:
    job_id: str
    state: JobState
    output_path: str | None = None
    error_code: str | None = None

    def __post_init__(self) -> None:
        try:
            UUID(self.job_id)
            object.__setattr__(self, "state", JobState(self.state))
        except (ValueError, TypeError) as exc:
            raise ContractError("pipeline result job_id or state is invalid") from exc

