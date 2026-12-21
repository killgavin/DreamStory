"""Shared, versioned data contracts for the DreamStory pipeline."""

from __future__ import annotations

from dataclasses import asdict, dataclass, field, is_dataclass
import hashlib
import json
import math
from datetime import datetime, timezone
from enum import StrEnum
from pathlib import Path
import re
from typing import Any, Mapping
from uuid import UUID, uuid4

# Local literal instead of importing NEW_WORK_PROMPT_VERSION: importing
# app.tts.duration runs app/tts/__init__.py, which imports app.models, so the
# contract constant cannot be reached from here. tests/unit/test_models.py
# asserts this value matches app.tts.duration.NEW_WORK_PROMPT_VERSION.
_NEW_WORK_PROMPT_VERSION = "v3"


SCHEMA_VERSION = 2
PRONUNCIATION_TRANSFORM_VERSION = "1"
DEFAULT_VOICE_ID = "zh-TW-HsiaoChenNeural"


class ContractError(ValueError):
    """Raised when persisted or submitted data violates a shared contract."""


@dataclass(frozen=True)
class LLMAttemptDiagnostic:
    """Bounded, content-free metadata for one remote LLM attempt."""

    attempt: int
    elapsed_ms: int
    outcome: str
    http_status: int | None = None
    provider_error_code: str | None = None

    def __post_init__(self) -> None:
        if isinstance(self.attempt, bool) or not isinstance(self.attempt, int) or not 1 <= self.attempt <= 3:
            raise ContractError("LLM diagnostic attempt must be positive")
        if isinstance(self.elapsed_ms, bool) or not isinstance(self.elapsed_ms, int) or self.elapsed_ms < 0:
            raise ContractError("LLM diagnostic elapsed_ms must be nonnegative")
        allowed_outcomes = {
            "success", "AUTH_FAILED", "ACCESS_DENIED", "INVALID_LLM_OUTPUT", "RATE_LIMITED",
            "QUOTA_EXHAUSTED", "UNKNOWN_LIMIT", "COST_POLICY_BLOCKED", "NETWORK_ERROR", "TIMEOUT",
            "CONNECT_TIMEOUT", "REQUEST_TIMEOUT", "TLS_ERROR", "MODEL_UNSUPPORTED", "CONTENT_REJECTED",
            "PROVIDER_SERVER_ERROR", "API_ERROR", "STORY_QUALITY_REJECTED", "CANCELLED",
        }
        if not isinstance(self.outcome, str) or self.outcome not in allowed_outcomes:
            raise ContractError("LLM diagnostic outcome is invalid")
        if self.http_status is not None and (
            isinstance(self.http_status, bool) or not isinstance(self.http_status, int)
            or not 100 <= self.http_status <= 599
        ):
            raise ContractError("LLM diagnostic HTTP status is invalid")
        if self.provider_error_code is not None and (
            not isinstance(self.provider_error_code, str)
            or not re.fullmatch(r"[A-Za-z0-9_.-]{1,80}", self.provider_error_code)
        ):
            raise ContractError("LLM diagnostic provider error code is invalid")


@dataclass(frozen=True)
class LLMDiagnostics:
    """Safe summary for one model operation; never contains request/response text."""

    request_id: str
    model: str
    elapsed_ms: int
    attempts: tuple[LLMAttemptDiagnostic, ...]
    provider_request_id: str | None = None

    def __post_init__(self) -> None:
        try:
            UUID(self.request_id)
        except (ValueError, TypeError, AttributeError):
            raise ContractError("LLM diagnostic request_id must be a UUID") from None
        if not isinstance(self.model, str) or not re.fullmatch(r"[A-Za-z0-9_.:/-]{1,200}", self.model):
            raise ContractError("LLM diagnostic model is invalid")
        if isinstance(self.elapsed_ms, bool) or not isinstance(self.elapsed_ms, int) or self.elapsed_ms < 0:
            raise ContractError("LLM diagnostic elapsed_ms must be nonnegative")
        attempts = tuple(self.attempts)
        if not 1 <= len(attempts) <= 3 or any(not isinstance(item, LLMAttemptDiagnostic) for item in attempts):
            raise ContractError("LLM diagnostic attempts are invalid")
        if tuple(item.attempt for item in attempts) != tuple(range(1, len(attempts) + 1)):
            raise ContractError("LLM diagnostic attempts must be sequential")
        object.__setattr__(self, "attempts", attempts)
        if self.provider_request_id is not None and (
            not isinstance(self.provider_request_id, str)
            or not re.fullmatch(r"[A-Za-z0-9_.:-]{1,100}", self.provider_request_id)
        ):
            raise ContractError("LLM provider request id is invalid")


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


class StoryKind(StrEnum):
    """Story generation policy selector shared by request, prompt, cache and UI.

    Core logic: ORIGINAL keeps the legacy bedtime pacing contract while IDIOM
    switches to source-faithful idiom stories with their own validation policy.
    Key risk: every cache/validator branch must treat a missing value as
    ORIGINAL so pre-existing manifests and jobs keep their behaviour.
    """

    ORIGINAL = "original"
    IDIOM = "idiom"


class NarrativeStyle(StrEnum):
    """Narrative treatment independent from the kind of facts being told."""

    STANDARD = "standard"
    BEDTIME = "bedtime"


class ResearchVerificationStatus(StrEnum):
    """Outcome of comparing retrieved sources against the analysed content."""

    VERIFIED = "VERIFIED"
    PARTIAL = "PARTIAL"
    UNVERIFIED = "UNVERIFIED"


class ReviewStatus(StrEnum):
    """Independent quality-review outcome; UNVERIFIED is never treated as PASS."""

    PASS = "PASS"
    NEEDS_REVISION = "NEEDS_REVISION"
    UNVERIFIED = "UNVERIFIED"


class TTSProvider(StrEnum):
    MOCK = "mock"
    AZURE = "azure"
    GEMINI = "gemini"


class TopicType(StrEnum):
    """Planning-stage reading of a free-form topic; never a UI category.

    Core logic: the planner classifies what the user typed (an image, an
    idiom, a knowledge question, a memory...) so writing rules can follow
    the topic instead of forcing the user to pick a mode first.
    Key risk: idiom-metaphor and knowledge topics must not be written as
    verified facts; the plan records that boundary in ``must_not_do``.
    """

    IMAGERY = "imagery"
    CHARACTER_SCENE = "character_scene"
    PLOT_PREMISE = "plot_premise"
    EMOTION_VIRTUE = "emotion_virtue"
    IDIOM_METAPHOR = "idiom_metaphor"
    KNOWLEDGE_QUESTION = "knowledge_question"
    PERSONAL_MEMORY = "personal_memory"


class BedtimeTemplate(StrEnum):
    """Bedtime story shape chosen during planning."""

    GO_AND_RETURN = "go_and_return"
    SMALL_PROBLEM = "small_problem"
    GOODNIGHT_TOUR = "goodnight_tour"
    CIRCULAR_REPEAT = "circular_repeat"


class MusicMood(StrEnum):
    """Overall background-music mood chosen from the story content."""

    WARM = "warm"
    CALM = "calm"
    CURIOUS = "curious"
    GENTLE_TENSION = "gentle_tension"


class MusicTexture(StrEnum):
    """Programmatically synthesizable scene texture under the music bed."""

    NONE = "none"
    OCEAN_BREATH = "ocean_breath"
    RAIN_SOFT = "rain_soft"
    FOREST_BREEZE = "forest_breeze"
    NIGHT_CRICKETS = "night_crickets"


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


def safe_error_detail(value: object, limit: int = 400) -> str:
    """Return a printable single-line diagnostic string that is safe to persist and show.

    Core logic: drop control characters, collapse whitespace, and bound the length so a
    provider/tool failure can be recorded without corrupting JSON or the UI layout.
    Key risk: callers must pass already-sanitized text; this helper never sees raw headers.
    """
    text = str(value) if value is not None else ""
    printable = "".join(character if character.isprintable() else " " for character in text)
    collapsed = re.sub(r"\s+", " ", printable).strip()
    return collapsed[:limit]


@dataclass(frozen=True)
class ResearchSource:
    """One externally retrieved reference used to ground an idiom story.

    Core logic: a source is only "verified" when it carries a machine-checkable
    locator (URL or bibliographic identifier) plus the retrieval channel so the
    reader can tell an actually fetched document from a model-invented citation.
    Key risk: never treat a URL merely *written by the model* as evidence; the
    retrieval layer must have produced ``retrieved_via`` out-of-band.
    """

    title: str
    locator: str
    publisher: str = ""
    retrieved_via: str = "manual"

    def __post_init__(self) -> None:
        if not isinstance(self.title, str) or not self.title.strip():
            raise ContractError("research source title is required")
        if not isinstance(self.locator, str) or not self.locator.strip():
            raise ContractError("research source needs a URL or document identifier")
        if not isinstance(self.retrieved_via, str) or not self.retrieved_via.strip():
            raise ContractError("research source retrieval channel is required")


@dataclass(frozen=True)
class IdiomResearch:
    """Grounded idiom research passed to the creative prompt and quality review.

    Core logic: split immutable facts from creative latitude so the writer and
    the independent reviewer share the same evidence; ``uncertainties`` records
    everything that could not be confirmed instead of silently dropping it.
    Key risk: VERIFIED must never be reachable without at least one retrieved
    source, otherwise an ungrounded citation could be marked as pass.
    """

    idiom: str
    meaning: str
    source_title: str
    core_event: str
    causality: str
    outcome: str
    moral: str
    sources: tuple[ResearchSource, ...] = ()
    people: tuple[str, ...] = ()
    immutable_facts: tuple[str, ...] = ()
    uncertainties: tuple[str, ...] = ()
    verification_status: str = ResearchVerificationStatus.UNVERIFIED
    research_prompt_version: str = "v1"

    def __post_init__(self) -> None:
        if not isinstance(self.idiom, str) or not 1 <= len(self.idiom.strip()) <= 40:
            raise ContractError("idiom must contain 1 to 40 characters")
        for name, value in (
            ("meaning", self.meaning),
            ("source_title", self.source_title),
            ("core_event", self.core_event),
            ("causality", self.causality),
            ("outcome", self.outcome),
            ("moral", self.moral),
        ):
            if not isinstance(value, str) or not value.strip():
                raise ContractError(f"idiom research {name} is required")
        sources = tuple(self.sources)
        if any(not isinstance(item, ResearchSource) for item in sources):
            raise ContractError("idiom research sources are invalid")
        for value in (self.people, self.immutable_facts, self.uncertainties):
            if not isinstance(value, (list, tuple)):
                raise ContractError("idiom research lists must be sequences")
            if any(not isinstance(item, str) or not item.strip() for item in value):
                raise ContractError("idiom research list entries must be nonempty strings")
        try:
            status = ResearchVerificationStatus(self.verification_status)
        except ValueError as exc:
            raise ContractError("unsupported research verification status") from exc
        if status is ResearchVerificationStatus.VERIFIED and not sources:
            raise ContractError("verified research requires at least one retrieved source")
        if not isinstance(self.research_prompt_version, str) or not self.research_prompt_version.strip():
            raise ContractError("research prompt version is required")
        object.__setattr__(self, "sources", sources)
        object.__setattr__(self, "people", tuple(self.people))
        object.__setattr__(self, "immutable_facts", tuple(self.immutable_facts))
        object.__setattr__(self, "uncertainties", tuple(self.uncertainties))
        object.__setattr__(self, "verification_status", status)

    def to_dict(self) -> dict[str, Any]:
        return to_primitive(self)

    @classmethod
    def from_dict(cls, value: Mapping[str, Any]) -> IdiomResearch:
        return cls(
            idiom=value["idiom"],
            meaning=value["meaning"],
            source_title=value["source_title"],
            core_event=value["core_event"],
            causality=value["causality"],
            outcome=value["outcome"],
            moral=value["moral"],
            sources=tuple(ResearchSource(**item) for item in value.get("sources", ())),
            people=tuple(value.get("people", ())),
            immutable_facts=tuple(value.get("immutable_facts", ())),
            uncertainties=tuple(value.get("uncertainties", ())),
            verification_status=value.get("verification_status", ResearchVerificationStatus.UNVERIFIED),
            research_prompt_version=value.get("research_prompt_version", "v1"),
        )


@dataclass(frozen=True)
class MusicCue:
    """Content-driven background-music parameters from the planning stage.

    Core logic: the planner fills this in during the existing planning call
    (no extra LLM call), and ``app.audio.bgm`` maps it onto local synthesis:
    mood/texture pick the colour, tempo/brightness/melody_density shape the
    bed, and ``phase_intensity`` (opening/exploration/winding_down/ending)
    drives the emotional curve. The rhythm modulation itself always slows
    across phases (about 10/8/6/4 Hz, depth shrinking with it) as a musical
    pacing design only; no sleep-aid or therapeutic effect is claimed.
    Key risk: values come from untrusted model output, so construction
    clamps every numeric field into its safe range instead of trusting it.
    """

    mood: str = MusicMood.WARM
    texture: str = MusicTexture.NONE
    tempo_bpm: float = 40.0
    brightness: float = 0.5
    melody_density: float = 0.4
    phase_intensity: tuple[float, float, float, float] = (0.55, 0.75, 0.45, 0.25)
    source: str = "default"

    def __post_init__(self) -> None:
        try:
            object.__setattr__(self, "mood", MusicMood(self.mood))
        except ValueError as exc:
            raise ContractError("unsupported music mood") from exc
        try:
            object.__setattr__(self, "texture", MusicTexture(self.texture))
        except ValueError as exc:
            raise ContractError("unsupported music texture") from exc
        object.__setattr__(self, "tempo_bpm", _clamped_number(self.tempo_bpm, 32.0, 52.0, "music tempo_bpm"))
        object.__setattr__(self, "brightness", _clamped_number(self.brightness, 0.0, 1.0, "music brightness"))
        object.__setattr__(
            self, "melody_density", _clamped_number(self.melody_density, 0.0, 1.0, "music melody_density")
        )
        intensity = tuple(self.phase_intensity) if isinstance(self.phase_intensity, (list, tuple)) else ()
        if len(intensity) != 4:
            raise ContractError("music phase_intensity must have four values")
        object.__setattr__(
            self,
            "phase_intensity",
            tuple(_clamped_number(value, 0.0, 1.0, "music phase_intensity") for value in intensity),
        )
        if self.source not in {"plan", "keyword", "default"}:
            raise ContractError("unsupported music cue source")

    def to_dict(self) -> dict[str, Any]:
        return to_primitive(self)

    @classmethod
    def from_dict(cls, value: Mapping[str, Any] | None) -> MusicCue:
        if not isinstance(value, Mapping):
            return cls()
        return cls(
            mood=value.get("mood", MusicMood.WARM),
            texture=value.get("texture", MusicTexture.NONE),
            tempo_bpm=value.get("tempo_bpm", 40.0),
            brightness=value.get("brightness", 0.5),
            melody_density=value.get("melody_density", 0.4),
            phase_intensity=tuple(value.get("phase_intensity", (0.55, 0.75, 0.45, 0.25))),
            source=value.get("source", "default"),
        )


def _clamped_number(value: object, low: float, high: float, name: str) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ContractError(f"{name} must be a number")
    return min(high, max(low, float(value)))


@dataclass(frozen=True)
class StoryPlan:
    """Planning snapshot shared by writing and structure review.

    Core logic: one immutable plan carries the topic reading
    (``topic_type``/``interpretation``/``must_preserve``/``must_not_do``/
    ``bedtime_adaptation``), the bedtime shape (template, small problem,
    peak/resolution positions, refrain, landing image, sensory dimming)
    and, for idiom modes, the meaning bridge plus a modern usage example.
    The same snapshot is persisted in the manifest so a draft can always be
    traced back to the plan it was written and reviewed against.
    Key risk: bedtime fields stay empty for standard idiom stories so the
    general idiom mode never inherits bedtime constraints by accident, and
    ``idiom_handling`` is set by code from the research status, never
    trusted from the model.
    """

    topic_type: str
    interpretation: str
    must_preserve: tuple[str, ...] = ()
    must_not_do: tuple[str, ...] = ()
    bedtime_adaptation: str = ""
    bedtime_template: str | None = None
    small_problem: str = ""
    peak_position: float | None = None
    resolution_position: float | None = None
    refrain: str = ""
    landing_image: str = ""
    sensory_dimming: str = ""
    bridge_note: str = ""
    modern_usage_example: str = ""
    idiom_handling: str = ""
    plan_version: str = "plan-v1"
    music: MusicCue = field(default_factory=MusicCue)

    def __post_init__(self) -> None:
        try:
            object.__setattr__(self, "topic_type", TopicType(self.topic_type))
        except ValueError as exc:
            raise ContractError("unsupported topic type") from exc
        if not isinstance(self.interpretation, str) or not self.interpretation.strip():
            raise ContractError("story plan interpretation is required")
        for name in ("must_preserve", "must_not_do"):
            values = getattr(self, name)
            if not isinstance(values, (list, tuple)):
                raise ContractError(f"story plan {name} must be a sequence")
            if any(not isinstance(item, str) or not item.strip() for item in values):
                raise ContractError(f"story plan {name} entries must be nonempty strings")
            object.__setattr__(self, name, tuple(item.strip() for item in values))
        for name in (
            "bedtime_adaptation", "small_problem", "refrain", "landing_image",
            "sensory_dimming", "bridge_note", "modern_usage_example",
            "idiom_handling", "plan_version",
        ):
            if not isinstance(getattr(self, name), str):
                raise ContractError(f"story plan {name} must be text")
        if not self.plan_version.strip():
            raise ContractError("story plan version is required")
        if self.bedtime_template is not None:
            try:
                object.__setattr__(self, "bedtime_template", BedtimeTemplate(self.bedtime_template))
            except ValueError as exc:
                raise ContractError("unsupported bedtime template") from exc
        for name, bound in (("peak_position", 1.0), ("resolution_position", 1.0)):
            value = getattr(self, name)
            if value is None:
                continue
            if isinstance(value, bool) or not isinstance(value, (int, float)):
                raise ContractError(f"story plan {name} must be a number")
            if not math.isfinite(float(value)):
                raise ContractError(f"story plan {name} must be a finite number")
            if not 0 < float(value) <= bound:
                raise ContractError(f"story plan {name} must be within (0, {bound}]")
            object.__setattr__(self, name, float(value))
        if (
            self.peak_position is not None
            and self.resolution_position is not None
            and self.resolution_position < self.peak_position
        ):
            raise ContractError("story plan resolution cannot precede the peak")
        if isinstance(self.music, Mapping):
            object.__setattr__(self, "music", MusicCue.from_dict(self.music))
        if not isinstance(self.music, MusicCue):
            raise ContractError("story plan music must use the music cue contract")

    def to_dict(self) -> dict[str, Any]:
        return to_primitive(self)

    @classmethod
    def from_dict(cls, value: Mapping[str, Any]) -> StoryPlan:
        return cls(
            topic_type=value["topic_type"],
            interpretation=value["interpretation"],
            must_preserve=tuple(value.get("must_preserve", ())),
            must_not_do=tuple(value.get("must_not_do", ())),
            bedtime_adaptation=value.get("bedtime_adaptation", ""),
            bedtime_template=value.get("bedtime_template"),
            small_problem=value.get("small_problem", ""),
            peak_position=value.get("peak_position"),
            resolution_position=value.get("resolution_position"),
            refrain=value.get("refrain", ""),
            landing_image=value.get("landing_image", ""),
            sensory_dimming=value.get("sensory_dimming", ""),
            bridge_note=value.get("bridge_note", ""),
            modern_usage_example=value.get("modern_usage_example", ""),
            idiom_handling=value.get("idiom_handling", ""),
            plan_version=value.get("plan_version", "plan-v1"),
            music=MusicCue.from_dict(value.get("music")) if isinstance(value.get("music"), Mapping) else MusicCue(),
        )


@dataclass(frozen=True)
class StoryRequest:
    topic: str
    duration_min: int = 15
    locale: str = "zh-TW"
    prompt_version: str = _NEW_WORK_PROMPT_VERSION
    seed: int | None = None
    rate: float = 1.0
    story_kind: str = StoryKind.ORIGINAL
    research: IdiomResearch | None = None
    revision_notes: tuple[str, ...] = ()
    narrative_style: str | None = None
    plan: StoryPlan | None = None
    # In-memory revision input only: the previous draft is passed to the writer
    # prompt and hashed into the revision cache identity. It is never persisted
    # and never added to manifests.
    previous_draft: StoryResult | None = None

    def __post_init__(self) -> None:
        if not isinstance(self.topic, str) or not 1 <= len(self.topic.strip()) <= 100:
            raise ContractError("topic must contain 1 to 100 non-whitespace characters")
        if isinstance(self.duration_min, bool) or not isinstance(self.duration_min, int) or self.duration_min <= 0:
            raise ContractError("duration_min must be a positive integer")
        if self.locale != "zh-TW":
            raise ContractError("locale must be zh-TW")
        if not self.prompt_version.strip():
            raise ContractError("prompt_version is required")
        if isinstance(self.rate, bool) or not 0.8 <= float(self.rate) <= 1.0:
            raise ContractError("rate must be between 0.80 and 1.00")
        try:
            object.__setattr__(self, "story_kind", StoryKind(self.story_kind))
        except ValueError as exc:
            raise ContractError("unsupported story kind") from exc
        if self.narrative_style is not None:
            try:
                object.__setattr__(self, "narrative_style", NarrativeStyle(self.narrative_style))
            except ValueError as exc:
                raise ContractError("unsupported narrative style") from exc
        if self.research is not None and not isinstance(self.research, IdiomResearch):
            raise ContractError("research must use the shared idiom research contract")
        if self.research is not None and self.story_kind is not StoryKind.IDIOM:
            raise ContractError("research is only valid for idiom stories")
        if self.plan is not None and not isinstance(self.plan, StoryPlan):
            raise ContractError("plan must use the shared story plan contract")
        if self.previous_draft is not None and not isinstance(self.previous_draft, StoryResult):
            raise ContractError("previous_draft must use the shared story result contract")
        notes = tuple(self.revision_notes)
        if any(not isinstance(item, str) or not item.strip() for item in notes):
            raise ContractError("revision notes must be nonempty strings")
        object.__setattr__(self, "revision_notes", notes)

    @property
    def effective_narrative_style(self) -> NarrativeStyle:
        """Resolve legacy requests by story kind without rewriting their data."""
        if self.narrative_style is not None:
            return NarrativeStyle(self.narrative_style)
        return NarrativeStyle.BEDTIME if self.story_kind is StoryKind.ORIGINAL else NarrativeStyle.STANDARD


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
    prompt_version: str = _NEW_WORK_PROMPT_VERSION
    output_format: str = "mp3"
    story_kind: str = StoryKind.ORIGINAL
    narrative_style: str | None = None

    def __post_init__(self) -> None:
        try:
            object.__setattr__(self, "source_type", SourceType(self.source_type))
            object.__setattr__(self, "processing_mode", ProcessingMode(self.processing_mode))
            object.__setattr__(self, "story_kind", StoryKind(self.story_kind))
        except ValueError as exc:
            raise ContractError("unsupported source type, processing mode, or story kind") from exc
        if self.narrative_style is not None:
            try:
                object.__setattr__(self, "narrative_style", NarrativeStyle(self.narrative_style))
            except ValueError as exc:
                raise ContractError("unsupported narrative style") from exc
            if self.source_type is not SourceType.PROMPT or self.processing_mode is not ProcessingMode.GENERATE:
                raise ContractError("narrative style is only valid for prompt/generate work")
        if self.story_kind is StoryKind.IDIOM and (
            self.source_type is not SourceType.PROMPT
            or self.processing_mode is not ProcessingMode.GENERATE
        ):
            raise ContractError("idiom story kind requires prompt/generate source")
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
        # An omitted style is meaningful for legacy cache compatibility. Keep
        # it omitted until a new UI request explicitly records the chosen style.
        if self.narrative_style is None:
            result.pop("narrative_style", None)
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
            story_kind=value.get("story_kind", StoryKind.ORIGINAL),
            narrative_style=value.get("narrative_style"),
        )

    @property
    def effective_narrative_style(self) -> NarrativeStyle:
        """Resolve old manifests to their original style without migrating them."""
        if self.narrative_style is not None:
            return NarrativeStyle(self.narrative_style)
        return NarrativeStyle.BEDTIME if self.story_kind is StoryKind.ORIGINAL else NarrativeStyle.STANDARD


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



class PronunciationCandidateState(StrEnum):
    LOCATABLE = "locatable"
    NEEDS_MANUAL_LOCATION = "needs_manual_location"
    IGNORED = "ignored"
    ADOPTED = "adopted"


class PronunciationOverrideSource(StrEnum):
    MANUAL = "manual"
    ADOPTED_CANDIDATE = "adopted_candidate"


class PronunciationChunkState(StrEnum):
    PENDING = "pending"
    COMPLETED = "completed"
    FAILED = "failed"
    CANCELLED = "cancelled"


_BOPOMOFO_RE = re.compile(r"^[\u3105-\u3129\u02ca\u02c7\u02cb\u02d9]+(?:\s+[\u3105-\u3129\u02ca\u02c7\u02cb\u02d9]+)*$")
_HAN_WORD_RE = re.compile(r"^[\u3400-\u4dbf\u4e00-\u9fff\uf900-\ufaff\U00020000-\U0003134f]+$")
_SHA256_RE = re.compile(r"^[0-9a-f]{64}$")


def _validate_sha256(value: str, field_name: str) -> None:
    if not isinstance(value, str) or _SHA256_RE.fullmatch(value) is None:
        raise ContractError(f"{field_name} must be a lowercase SHA-256 digest")


@dataclass(frozen=True)
class PronunciationOverride:
    """One user-confirmed reading bound to an exact Unicode code-point range."""

    start: int
    end: int
    matched_text: str
    reading_bopomofo: str
    source_text_sha256: str
    source: PronunciationOverrideSource = PronunciationOverrideSource.MANUAL
    active: bool = True

    def __post_init__(self) -> None:
        if (
            isinstance(self.start, bool) or not isinstance(self.start, int)
            or isinstance(self.end, bool) or not isinstance(self.end, int)
            or self.start < 0 or self.end <= self.start
        ):
            raise ContractError("pronunciation override range must be a nonempty half-open range")
        if not isinstance(self.matched_text, str) or len(self.matched_text) != self.end - self.start:
            raise ContractError("pronunciation override text must match its code-point range")
        if _HAN_WORD_RE.fullmatch(self.matched_text) is None:
            raise ContractError("pronunciation override text must contain only Chinese characters")
        if not isinstance(self.reading_bopomofo, str) or _BOPOMOFO_RE.fullmatch(self.reading_bopomofo) is None:
            raise ContractError("reading_bopomofo must contain only Taiwan Bopomofo symbols")
        _validate_sha256(self.source_text_sha256, "source_text_sha256")
        try:
            object.__setattr__(self, "source", PronunciationOverrideSource(self.source))
        except ValueError as exc:
            raise ContractError("unsupported pronunciation override source") from exc
        if not isinstance(self.active, bool):
            raise ContractError("pronunciation override active flag must be boolean")


@dataclass(frozen=True)
class PronunciationCandidate:
    """Untrusted model suggestion plus a server-verified optional source position."""

    quote: str
    target_character: str
    reading_bopomofo: str
    reason: str
    chunk_id: str
    source_text_sha256: str
    start: int | None = None
    end: int | None = None
    state: PronunciationCandidateState = PronunciationCandidateState.NEEDS_MANUAL_LOCATION

    def __post_init__(self) -> None:
        if not isinstance(self.quote, str) or not self.quote.strip():
            raise ContractError("pronunciation candidate quote is required")
        if not isinstance(self.target_character, str) or len(self.target_character) != 1 or _HAN_WORD_RE.fullmatch(self.target_character) is None:
            raise ContractError("pronunciation candidate target must be one Chinese character")
        if not isinstance(self.reading_bopomofo, str) or _BOPOMOFO_RE.fullmatch(self.reading_bopomofo) is None:
            raise ContractError("reading_bopomofo must contain only Taiwan Bopomofo symbols")
        if not isinstance(self.reason, str) or not self.reason.strip() or not self.chunk_id:
            raise ContractError("pronunciation candidate reason and chunk_id are required")
        _validate_sha256(self.source_text_sha256, "source_text_sha256")
        try:
            state = PronunciationCandidateState(self.state)
        except ValueError as exc:
            raise ContractError("unsupported pronunciation candidate state") from exc
        object.__setattr__(self, "state", state)
        if (self.start is None) != (self.end is None):
            raise ContractError("candidate start and end must be specified together")
        if self.start is not None:
            if (
                isinstance(self.start, bool) or not isinstance(self.start, int)
                or isinstance(self.end, bool) or not isinstance(self.end, int)
                or self.start < 0 or self.end != self.start + 1
            ):
                raise ContractError("located candidate range must identify one code point")
            if state is PronunciationCandidateState.NEEDS_MANUAL_LOCATION:
                raise ContractError("located candidate cannot require manual location")
        elif state in {PronunciationCandidateState.LOCATABLE, PronunciationCandidateState.ADOPTED}:
            raise ContractError("locatable candidate requires a verified source range")


@dataclass(frozen=True)
class PronunciationAnalysisChunk:
    """A context slice with an unambiguous core range, all in code-point offsets."""

    chunk_id: str
    text: str
    context_start: int
    context_end: int
    core_start: int
    core_end: int

    def __post_init__(self) -> None:
        if not self.chunk_id or not isinstance(self.text, str) or not self.text:
            raise ContractError("analysis chunk id and text are required")
        if min(self.context_start, self.core_start) < 0 or self.context_end <= self.context_start:
            raise ContractError("analysis chunk ranges must be nonempty and nonnegative")
        if self.context_end - self.context_start != len(self.text):
            raise ContractError("analysis context range must match text code-point length")
        if not self.context_start <= self.core_start < self.core_end <= self.context_end:
            raise ContractError("analysis core range must be inside its context range")


@dataclass(frozen=True)
class PronunciationChunkRecord:
    """Persisted completion state for one pronunciation-analysis core range."""

    chunk_id: str
    core_start: int
    core_end: int
    state: PronunciationChunkState = PronunciationChunkState.PENDING
    error_code: str | None = None
    error_detail: str | None = None

    def __post_init__(self) -> None:
        if not self.chunk_id or self.core_start < 0 or self.core_end <= self.core_start:
            raise ContractError("analysis chunk record requires a valid core range")
        try:
            object.__setattr__(self, "state", PronunciationChunkState(self.state))
        except ValueError as exc:
            raise ContractError("unsupported pronunciation chunk state") from exc
        if self.error_detail is not None and (not isinstance(self.error_detail, str) or not self.error_detail.strip()):
            raise ContractError("chunk error_detail must be a nonempty string when provided")


def canonical_pronunciation_digest(
    overrides: tuple[PronunciationOverride, ...] | list[PronunciationOverride],
    transform_version: str = PRONUNCIATION_TRANSFORM_VERSION,
) -> str | None:
    """Hash effective local overrides identically for provider and cache keys."""
    active = sorted(
        (item for item in overrides if item.active),
        key=lambda item: (item.start, item.end, item.reading_bopomofo),
    )
    if not active:
        return None
    if not transform_version or not transform_version.strip():
        raise ContractError("pronunciation transform version is required")
    payload = {
        "transform_version": transform_version,
        "overrides": [
            {
                "start": item.start,
                "end": item.end,
                "matched_text": item.matched_text,
                "reading_bopomofo": item.reading_bopomofo,
            }
            for item in active
        ],
    }
    encoded = json.dumps(payload, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


@dataclass(frozen=True)
class PronunciationAnalysisResult:
    """Combined analysis output, including partial chunk outcomes and candidate hints."""

    source_text_sha256: str
    candidates: tuple[PronunciationCandidate, ...] = ()
    chunks: tuple[PronunciationChunkRecord, ...] = ()
    partial: bool = False

    def __post_init__(self) -> None:
        _validate_sha256(self.source_text_sha256, "source_text_sha256")
        candidates = tuple(self.candidates)
        chunks = tuple(self.chunks)
        if any(item.source_text_sha256 != self.source_text_sha256 for item in candidates):
            raise ContractError("candidate snapshot hash does not match analysis result")
        if not isinstance(self.partial, bool):
            raise ContractError("analysis partial flag must be boolean")
        object.__setattr__(self, "candidates", candidates)
        object.__setattr__(self, "chunks", chunks)


@dataclass(frozen=True)
class PronunciationRevisionPlan:
    """Side-effect-free preview of the audio work required for a pronunciation revision."""

    parent_job_id: str
    revision_number: int
    total_segments: int
    reused_segment_indices: tuple[int, ...]
    regenerate_segment_indices: tuple[int, ...]
    requires_full_regeneration: bool
    requires_resegmentation: bool = False
    reason: str | None = None
    estimated_azure_calls: int = 0
    estimated_cost_ntd: float | None = None

    def __post_init__(self) -> None:
        try:
            UUID(self.parent_job_id)
        except (ValueError, TypeError, AttributeError) as exc:
            raise ContractError("revision plan parent_job_id must be a UUID") from exc
        if self.revision_number < 1 or self.total_segments < 0 or self.estimated_azure_calls < 0:
            raise ContractError("revision plan counts are invalid")
        reused = tuple(self.reused_segment_indices)
        regenerate = tuple(self.regenerate_segment_indices)
        if any(index < 0 or index >= self.total_segments for index in reused + regenerate):
            raise ContractError("revision plan segment index is out of range")
        if set(reused).intersection(regenerate):
            raise ContractError("revision plan cannot reuse and regenerate the same segment")
        if set(reused).union(regenerate) != set(range(self.total_segments)):
            raise ContractError("revision plan must account for every segment")
        if self.requires_full_regeneration and (reused or len(regenerate) != self.total_segments):
            raise ContractError("full regeneration plan must regenerate every segment")
        if not isinstance(self.requires_full_regeneration, bool) or not isinstance(self.requires_resegmentation, bool):
            raise ContractError("revision regeneration flags must be boolean")
        if self.requires_resegmentation and not self.requires_full_regeneration:
            raise ContractError("resegmentation requires a full regeneration")
        if self.estimated_cost_ntd is not None and self.estimated_cost_ntd < 0:
            raise ContractError("estimated cost cannot be negative")
        object.__setattr__(self, "reused_segment_indices", reused)
        object.__setattr__(self, "regenerate_segment_indices", regenerate)


PROSODY_INTENTS = frozenset({"calm", "discovery", "curious", "reflective", "reassuring", "ending"})
PROSODY_PACES = frozenset({"default", "slightly_quicker", "slower"})
PROSODY_PAUSES = frozenset({"default", "brief", "reveal"})


@dataclass(frozen=True)
class ProsodyAnnotation:
    """One sparse sentence/clause narration annotation from the LLM.

    Core logic: the model only picks a program-assigned unit id plus
    semantic labels; Python maps labels to numeric SSML parameters, so
    untrusted output can never inject SSML or extreme values.
    """

    unit_id: str
    intent: str = "calm"
    pace: str = "default"
    pause_after: str = "default"

    def __post_init__(self) -> None:
        if not isinstance(self.unit_id, str) or not self.unit_id.strip():
            raise ContractError("prosody unit_id is required")
        if self.intent not in PROSODY_INTENTS:
            raise ContractError("unsupported prosody intent")
        if self.pace not in PROSODY_PACES:
            raise ContractError("unsupported prosody pace")
        if self.pause_after not in PROSODY_PAUSES:
            raise ContractError("unsupported prosody pause")


@dataclass(frozen=True)
class ProsodyPlan:
    """Sentence-prosody annotations bound to one exact story snapshot."""

    version: str
    story_sha256: str
    annotations: tuple[ProsodyAnnotation, ...] = ()

    def __post_init__(self) -> None:
        if not isinstance(self.version, str) or not self.version.strip():
            raise ContractError("prosody version is required")
        _validate_sha256(self.story_sha256, "prosody story_sha256")
        annotations = tuple(self.annotations)
        if any(not isinstance(item, ProsodyAnnotation) for item in annotations):
            raise ContractError("prosody annotations are invalid")
        if len({item.unit_id for item in annotations}) != len(annotations):
            raise ContractError("prosody annotations cannot repeat a unit")
        object.__setattr__(self, "annotations", annotations)

    @classmethod
    def from_dict(cls, value: Mapping[str, Any]) -> "ProsodyPlan":
        return cls(
            version=value["version"],
            story_sha256=value["story_sha256"],
            annotations=tuple(
                ProsodyAnnotation(**item) for item in value.get("annotations", ())
            ),
        )


@dataclass(frozen=True)
class TTSProsodySpan:
    """Absolute-rate SSML span inside one TTS request text."""

    start: int
    end: int
    rate: float
    pitch_percent: float = 0.0
    pause_after_ms: int = 0
    contour: str | None = None

    def __post_init__(self) -> None:
        if isinstance(self.start, bool) or isinstance(self.end, bool) or not 0 <= self.start < self.end:
            raise ContractError("prosody span offsets are invalid")
        if isinstance(self.rate, bool) or not 0.7 <= float(self.rate) <= 1.1:
            raise ContractError("prosody span rate must be between 0.70 and 1.10")
        if isinstance(self.pitch_percent, bool) or not -20.0 <= float(self.pitch_percent) <= 20.0:
            raise ContractError("prosody span pitch_percent is invalid")
        if isinstance(self.pause_after_ms, bool) or not isinstance(self.pause_after_ms, int) or not 0 <= self.pause_after_ms <= 5000:
            raise ContractError("prosody span pause_after_ms is invalid")
        if self.contour is not None and (not isinstance(self.contour, str) or not self.contour.strip()):
            raise ContractError("prosody span contour is invalid")


@dataclass(frozen=True)
class TTSRequest:
    text: str
    voice_id: str = DEFAULT_VOICE_ID
    rate: float = 0.9
    pitch: float = 0.0
    output_format: str = "wav"
    provider: TTSProvider = TTSProvider.MOCK
    provider_options: Mapping[str, Any] = field(default_factory=dict)
    pronunciation_overrides: tuple[PronunciationOverride, ...] = ()
    pronunciation_transform_version: str = "1"
    #: Bedtime prosody (app.audio.profile); all default to the legacy
    #: behaviour so standard mode and old cache keys stay unchanged.
    pitch_percent: float = 0.0
    sentence_silence_ms: int = 0
    comma_silence_ms: int = 0
    trailing_silence_ms: int = 0
    prosody_spans: tuple[TTSProsodySpan, ...] = ()
    prosody_version: str = ""

    def __post_init__(self) -> None:
        if not isinstance(self.text, str) or not self.text:
            raise ContractError("TTS text cannot be empty")
        try:
            object.__setattr__(self, "provider", TTSProvider(self.provider))
        except ValueError as exc:
            raise ContractError("unsupported TTS provider") from exc
        if not self.voice_id.strip():
            raise ContractError("voice_id is required")
        # User-facing rate stays 0.80-1.00 (JobRequest); a TTSRequest rate
        # may already carry a bedtime stage factor, clamped at 0.75 there.
        if isinstance(self.rate, bool) or not 0.7 <= float(self.rate) <= 1.1:
            raise ContractError("rate must be between 0.70 and 1.10")
        if isinstance(self.pitch_percent, bool) or not -20.0 <= float(self.pitch_percent) <= 20.0:
            raise ContractError("pitch_percent must be between -20 and 20")
        for name in ("sentence_silence_ms", "comma_silence_ms", "trailing_silence_ms"):
            value = getattr(self, name)
            if isinstance(value, bool) or not isinstance(value, int) or not 0 <= value <= 5000:
                raise ContractError(f"{name} must be an integer between 0 and 5000")
        if self.output_format.lower() not in {"wav", "mp3"}:
            raise ContractError("TTS output_format must be wav or mp3")
        if not self.pronunciation_transform_version.strip():
            raise ContractError("pronunciation_transform_version is required")
        spans = tuple(self.prosody_spans)
        if any(not isinstance(item, TTSProsodySpan) for item in spans):
            raise ContractError("prosody spans must use the shared contract")
        if any(item.end > len(self.text) for item in spans):
            raise ContractError("prosody span exceeds request text")
        ordered = sorted(spans, key=lambda item: (item.start, item.end))
        if any(left.end > right.start for left, right in zip(ordered, ordered[1:])):
            raise ContractError("prosody spans cannot overlap")
        object.__setattr__(self, "prosody_spans", ordered)
        overrides = tuple(self.pronunciation_overrides)
        if any(not isinstance(item, PronunciationOverride) for item in overrides):
            raise ContractError("TTS pronunciation overrides must use the shared contract")
        active = sorted((item for item in overrides if item.active), key=lambda item: (item.start, item.end))
        for item in active:
            if item.end > len(self.text) or self.text[item.start:item.end] != item.matched_text:
                raise ContractError("TTS pronunciation override does not match request text")
        if any(left.end > right.start for left, right in zip(active, active[1:])):
            raise ContractError("TTS pronunciation overrides cannot overlap")
        object.__setattr__(self, "pronunciation_overrides", overrides)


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
    error_detail: str | None = None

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
        if self.error_detail is not None and (not isinstance(self.error_detail, str) or not self.error_detail.strip()):
            raise ContractError("segment error_detail must be a nonempty string when provided")


@dataclass(frozen=True)
class StoryboardShot:
    """One animation shot bound to a saved story version.

    Core logic: the shot cites the exact story text slice it illustrates so a
    later diff can detect drift between storyboard and edited story.
    Key risk: shots must not introduce events that contradict the idiom source.
    """

    shot_id: str
    sequence: int
    story_text: str
    visual: str
    characters: tuple[str, ...] = ()
    action: str = ""
    sound_effect: str = ""
    estimated_sec: float = 1.0

    def __post_init__(self) -> None:
        if not isinstance(self.shot_id, str) or not self.shot_id.strip():
            raise ContractError("storyboard shot id is required")
        if isinstance(self.sequence, bool) or not isinstance(self.sequence, int) or self.sequence < 0:
            raise ContractError("storyboard sequence must be a nonnegative integer")
        for name, value in (("story_text", self.story_text), ("visual", self.visual)):
            if not isinstance(value, str) or not value.strip():
                raise ContractError(f"storyboard {name} is required")
        characters = tuple(self.characters)
        if any(not isinstance(item, str) or not item.strip() for item in characters):
            raise ContractError("storyboard characters must be nonempty strings")
        if isinstance(self.estimated_sec, bool) or not isinstance(self.estimated_sec, (int, float)) or self.estimated_sec <= 0:
            raise ContractError("storyboard estimated_sec must be positive")
        object.__setattr__(self, "characters", characters)
        object.__setattr__(self, "estimated_sec", float(self.estimated_sec))


@dataclass(frozen=True)
class Storyboard:
    """Deterministic shot list derived from one immutable story text snapshot."""

    story_sha256: str
    shots: tuple[StoryboardShot, ...]
    storyboard_version: str = "v1"

    def __post_init__(self) -> None:
        _validate_sha256(self.story_sha256, "story_sha256")
        shots = tuple(self.shots)
        if not shots:
            raise ContractError("storyboard must contain at least one shot")
        if [item.sequence for item in shots] != list(range(len(shots))):
            raise ContractError("storyboard sequences must be contiguous and start at 0")
        if not isinstance(self.storyboard_version, str) or not self.storyboard_version.strip():
            raise ContractError("storyboard version is required")
        object.__setattr__(self, "shots", shots)

    def to_dict(self) -> dict[str, Any]:
        return to_primitive(self)

    @classmethod
    def from_dict(cls, value: Mapping[str, Any]) -> Storyboard:
        return cls(
            story_sha256=value["story_sha256"],
            shots=tuple(StoryboardShot(**item) for item in value["shots"]),
            storyboard_version=value.get("storyboard_version", "v1"),
        )


def join_story_segments(segments, text_format_version: int) -> str:
    """Join segment texts under a text-format join rule (single source).

    Lives in models so JobManifest validation and
    ``app.story.text_format.canonical_story_text`` share one implementation
    without a circular import.  Version 1 joins with no separator,
    version 2 with one blank line; anything else (including floats such
    as 2.0) is rejected.
    """
    if type(text_format_version) is not int or text_format_version not in (1, 2):
        raise ValueError(f"unsupported text_format_version: {text_format_version!r}")
    separator = "\n\n" if text_format_version == 2 else ""
    return separator.join(item.text for item in segments)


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
    error_detail: str | None = None
    llm_diagnostics: LLMDiagnostics | None = None
    schema_version: int = SCHEMA_VERSION
    source_text_sha256: str | None = None
    pronunciation_candidates: tuple[PronunciationCandidate, ...] = ()
    pronunciation_overrides: tuple[PronunciationOverride, ...] = ()
    pronunciation_chunks: tuple[PronunciationChunkRecord, ...] = ()
    parent_job_id: str | None = None
    revision_number: int = 0
    tts_provider: str | None = None
    tts_region: str | None = None
    research: IdiomResearch | None = None
    storyboard: Storyboard | None = None
    plan: StoryPlan | None = None
    review_status: str | None = None
    review_reasons: tuple[str, ...] = ()
    background_music_enabled: bool | None = None
    background_music_version: str | None = None
    background_music_volume_db: float | None = None
    background_music_cue: MusicCue | None = None
    # Join-rule version, not story age: 1 = no-separator segment join
    # (legacy manifests, and re-segmented children whose segment text
    # already embeds the separators); 2 = one paragraph per segment,
    # blank-line join.  See app/story/text_format.py for the contract.
    text_format_version: int = 1
    prosody: ProsodyPlan | None = None

    def __post_init__(self) -> None:
        try:
            UUID(self.job_id)
            object.__setattr__(self, "state", JobState(self.state))
        except (ValueError, TypeError, AttributeError) as exc:
            raise ContractError("job_id or state is invalid") from exc
        if self.schema_version != SCHEMA_VERSION:
            raise ContractError("unsupported manifest schema_version")
        if self.source_text_sha256 is not None:
            _validate_sha256(self.source_text_sha256, "source_text_sha256")
        if self.parent_job_id is not None:
            try:
                UUID(self.parent_job_id)
            except (ValueError, TypeError, AttributeError) as exc:
                raise ContractError("parent_job_id must be a UUID") from exc
            if self.parent_job_id == self.job_id:
                raise ContractError("a job cannot be its own parent")
        if isinstance(self.revision_number, bool) or not isinstance(self.revision_number, int) or self.revision_number < 0:
            raise ContractError("revision_number must be nonnegative")
        if self.tts_provider is not None:
            try:
                object.__setattr__(self, "tts_provider", TTSProvider(self.tts_provider).value)
            except ValueError as exc:
                raise ContractError("unsupported manifest TTS provider") from exc
        if self.tts_region is not None and (not isinstance(self.tts_region, str) or not self.tts_region.strip()):
            raise ContractError("manifest TTS region must be a nonempty string when provided")
        if self.created_at.tzinfo is None or self.updated_at.tzinfo is None:
            raise ContractError("manifest timestamps must be timezone-aware")
        records = tuple(self.segments)
        object.__setattr__(self, "segments", records)
        candidates = tuple(self.pronunciation_candidates)
        overrides = tuple(self.pronunciation_overrides)
        chunks = tuple(self.pronunciation_chunks)
        if any(not isinstance(item, PronunciationCandidate) for item in candidates):
            raise ContractError("manifest pronunciation candidates are invalid")
        if any(not isinstance(item, PronunciationOverride) for item in overrides):
            raise ContractError("manifest pronunciation overrides are invalid")
        if any(not isinstance(item, PronunciationChunkRecord) for item in chunks):
            raise ContractError("manifest pronunciation chunk records are invalid")
        if self.source_text_sha256 and any(item.source_text_sha256 != self.source_text_sha256 for item in overrides if item.active):
            raise ContractError("active pronunciation override belongs to a different text snapshot")
        active_overrides = sorted((item for item in overrides if item.active), key=lambda item: (item.start, item.end))
        if any(left.end > right.start for left, right in zip(active_overrides, active_overrides[1:])):
            raise ContractError("active pronunciation overrides cannot overlap")
        object.__setattr__(self, "pronunciation_candidates", candidates)
        object.__setattr__(self, "pronunciation_overrides", overrides)
        object.__setattr__(self, "pronunciation_chunks", chunks)
        if [item.index for item in records] != list(range(len(records))):
            raise ContractError("manifest segment indexes must be contiguous")
        if self.duration_sec is not None and self.duration_sec <= 0:
            raise ContractError("duration_sec must be positive when provided")
        if self.error_detail is not None and (not isinstance(self.error_detail, str) or not self.error_detail.strip()):
            raise ContractError("error_detail must be a nonempty string when provided")
        if self.llm_diagnostics is not None and not isinstance(self.llm_diagnostics, LLMDiagnostics):
            raise ContractError("llm_diagnostics must use the safe diagnostics contract")
        if self.research is not None and not isinstance(self.research, IdiomResearch):
            raise ContractError("manifest research must use the idiom research contract")
        if self.research is not None and self.request.story_kind is not StoryKind.IDIOM:
            raise ContractError("manifest research is only valid for idiom jobs")
        if self.plan is not None and not isinstance(self.plan, StoryPlan):
            raise ContractError("manifest plan must use the story plan contract")
        if self.storyboard is not None:
            if not isinstance(self.storyboard, Storyboard):
                raise ContractError("manifest storyboard must use the storyboard contract")
            if self.story is not None:
                story_hash = hashlib.sha256(
                    join_story_segments(self.story.segments, self.text_format_version).encode("utf-8")
                ).hexdigest()
                if self.storyboard.story_sha256 != story_hash:
                    raise ContractError("storyboard does not match the saved story version")
        if self.review_status is not None:
            try:
                object.__setattr__(self, "review_status", ReviewStatus(self.review_status))
            except ValueError as exc:
                raise ContractError("unsupported review status") from exc
        reasons = tuple(self.review_reasons)
        if any(not isinstance(item, str) or not item.strip() for item in reasons):
            raise ContractError("review reasons must be nonempty strings")
        object.__setattr__(self, "review_reasons", reasons)
        if self.background_music_volume_db is not None:
            volume_db = self.background_music_volume_db
            if isinstance(volume_db, bool) or not isinstance(volume_db, (int, float)):
                raise ContractError("background_music_volume_db must be a number when provided")
            if not -24.0 <= float(volume_db) <= -6.0:
                raise ContractError("background_music_volume_db must be between -24 and -6 dB")
            object.__setattr__(self, "background_music_volume_db", float(volume_db))
        if type(self.text_format_version) is not int or self.text_format_version not in (1, 2):
            raise ContractError("unsupported text_format_version")
        if isinstance(self.background_music_cue, Mapping):
            object.__setattr__(self, "background_music_cue", MusicCue.from_dict(self.background_music_cue))
        if self.background_music_cue is not None and not isinstance(self.background_music_cue, MusicCue):
            raise ContractError("background_music_cue must use the music cue contract")
        if isinstance(self.prosody, Mapping):
            object.__setattr__(self, "prosody", ProsodyPlan.from_dict(self.prosody))
        if self.prosody is not None and not isinstance(self.prosody, ProsodyPlan):
            raise ContractError("prosody must use the prosody plan contract")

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
            "error_detail": self.error_detail,
            "llm_diagnostics": to_primitive(self.llm_diagnostics),
            "source_text_sha256": self.source_text_sha256,
            "pronunciation_candidates": to_primitive(self.pronunciation_candidates),
            "pronunciation_overrides": to_primitive(self.pronunciation_overrides),
            "pronunciation_chunks": to_primitive(self.pronunciation_chunks),
            "parent_job_id": self.parent_job_id,
            "revision_number": self.revision_number,
            "tts_provider": self.tts_provider,
            "tts_region": self.tts_region,
            "research": to_primitive(self.research),
            "storyboard": to_primitive(self.storyboard),
            "plan": to_primitive(self.plan),
            "review_status": self.review_status.value if self.review_status is not None else None,
            "review_reasons": list(self.review_reasons),
            "background_music_enabled": self.background_music_enabled,
            "background_music_version": self.background_music_version,
            "background_music_volume_db": self.background_music_volume_db,
            "background_music_cue": to_primitive(self.background_music_cue),
            "text_format_version": self.text_format_version,
            "prosody": to_primitive(self.prosody),
        }

    @classmethod
    def from_dict(cls, value: Mapping[str, Any]) -> JobManifest:
        input_version = value.get("schema_version", 1)
        if input_version not in (1, 2):
            raise ContractError("unsupported manifest schema_version")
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
            error_detail=value.get("error_detail"),
            llm_diagnostics=(
                LLMDiagnostics(
                    request_id=value["llm_diagnostics"]["request_id"],
                    model=value["llm_diagnostics"]["model"],
                    elapsed_ms=value["llm_diagnostics"]["elapsed_ms"],
                    attempts=tuple(LLMAttemptDiagnostic(**item) for item in value["llm_diagnostics"]["attempts"]),
                    provider_request_id=value["llm_diagnostics"].get("provider_request_id"),
                )
                if value.get("llm_diagnostics") else None
            ),
            schema_version=SCHEMA_VERSION,
            source_text_sha256=value.get("source_text_sha256"),
            pronunciation_candidates=tuple(PronunciationCandidate(**item) for item in value.get("pronunciation_candidates", ())),
            pronunciation_overrides=tuple(PronunciationOverride(**item) for item in value.get("pronunciation_overrides", ())),
            pronunciation_chunks=tuple(PronunciationChunkRecord(**item) for item in value.get("pronunciation_chunks", ())),
            parent_job_id=value.get("parent_job_id"),
            revision_number=value.get("revision_number", 0),
            tts_provider=value.get("tts_provider"),
            tts_region=value.get("tts_region"),
            research=IdiomResearch.from_dict(value["research"]) if value.get("research") else None,
            storyboard=Storyboard.from_dict(value["storyboard"]) if value.get("storyboard") else None,
            plan=StoryPlan.from_dict(value["plan"]) if value.get("plan") else None,
            review_status=value.get("review_status"),
            review_reasons=tuple(value.get("review_reasons", ())),
            background_music_enabled=value.get("background_music_enabled"),
            background_music_version=value.get("background_music_version"),
            background_music_volume_db=value.get("background_music_volume_db"),
            background_music_cue=(
                MusicCue.from_dict(value["background_music_cue"])
                if isinstance(value.get("background_music_cue"), Mapping) else None
            ),
            text_format_version=value.get("text_format_version", 1),
            prosody=(
                ProsodyPlan.from_dict(value["prosody"])
                if isinstance(value.get("prosody"), Mapping) else None
            ),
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

