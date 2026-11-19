"""Validate generated story data without adding dependencies to frozen models."""

from __future__ import annotations

import json
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass

from app.models import ContractError, StoryPhase, StoryRequest, StoryResult


class StoryValidationError(ValueError):
    """Input or model output violates a deterministic story contract."""

    code = "INVALID_STORY"


class StoryQualityError(StoryValidationError):
    """A semantically unsafe or low-quality story needs regeneration."""

    code = "STORY_QUALITY_REJECTED"

    def __init__(self, reasons: Iterable[str]) -> None:
        self.reasons = tuple(reasons)
        super().__init__("; ".join(self.reasons) or "story quality review failed")


@dataclass(frozen=True)
class StoryReview:
    """Deterministic quality findings and review provenance."""

    reasons: tuple[str, ...]
    manual_review_required: bool = True


_SIMPLIFIED_ONLY = frozenset("这为与时国门发后会对说里开过还进没么从让种经应现东风云书长听见爱亲边发远" )
_NON_TW_TERMS = (
    "視頻",
    "質量",
    "屏幕",
    "激活",
    "軟件",
    "鼠標",
)
_UNSAFE_PHRASES = (
    "快點睡著",
    "立刻睡著",
    "你必須睡",
    "命令你睡",
    "殺死",
    "血淋淋",
    "砍死",
    "自殺",
)
_PHASE_RATIOS = {
    StoryPhase.OPENING: 0.20,
    StoryPhase.EXPLORATION: 0.40,
    StoryPhase.WINDING_DOWN: 0.25,
    StoryPhase.ENDING: 0.15,
}


def validate_topic(topic: str) -> str:
    """Return a trimmed 1–100 character topic or a stable input error code."""
    if not isinstance(topic, str):
        raise StoryValidationError("TOPIC_INVALID: 主題必須是文字")
    normalized = topic.strip()
    if not normalized:
        error = StoryValidationError("TOPIC_REQUIRED: 請輸入故事主題")
        error.code = "TOPIC_REQUIRED"
        raise error
    if len(normalized) > 100:
        error = StoryValidationError("TOPIC_TOO_LONG: 主題最多 100 個字")
        error.code = "TOPIC_TOO_LONG"
        raise error
    return normalized


def story_json_schema() -> dict[str, object]:
    """Return the conservative JSON Schema sent as prompt guidance."""
    return {
        "type": "object",
        "additionalProperties": False,
        "required": ["title", "language", "characters", "segments"],
        "properties": {
            "title": {"type": "string", "minLength": 1},
            "language": {"const": "zh-TW"},
            "characters": {
                "type": "array",
                "minItems": 2,
                "maxItems": 4,
                "items": {"type": "string", "minLength": 1},
            },
            "segments": {
                "type": "array",
                "minItems": 4,
                "items": {
                    "type": "object",
                    "additionalProperties": False,
                    "required": ["index", "text", "phase", "estimated_sec"],
                    "properties": {
                        "index": {"type": "integer", "minimum": 0},
                        "text": {"type": "string", "minLength": 1},
                        "phase": {
                            "enum": [phase.value for phase in StoryPhase]
                        },
                        "estimated_sec": {"type": "number", "exclusiveMinimum": 0},
                    },
                },
            },
        },
    }


def semantic_review_prompt() -> str:
    """Load the separately versioned review prompt bundled with the app."""
    from app.story.prompts import load_prompt

    return load_prompt("review_v1.txt")


class StoryValidator:
    """Apply local schema, language, safety, role, and pacing checks."""

    def __init__(self, semantic_reviewer: Callable[[StoryResult], Iterable[str]] | None = None):
        self.semantic_reviewer = semantic_reviewer

    def parse(self, payload: str | Mapping[str, object]) -> StoryResult:
        """Parse JSON and convert malformed model output to a stable error."""
        try:
            value = json.loads(payload) if isinstance(payload, str) else payload
            if not isinstance(value, Mapping):
                raise ValueError("root must be object")
            if set(value) - {"title", "language", "characters", "segments"}:
                raise ValueError("unknown fields")
            if not isinstance(value.get("segments"), list):
                raise ValueError("segments must be an array")
            characters = value.get("characters")
            if not isinstance(characters, list) or not 2 <= len(characters) <= 4 or any(
                not isinstance(name, str) or not name.strip() for name in characters
            ):
                raise ValueError("characters must contain 2 to 4 names")
            story_value = dict(value)
            story_value.pop("characters")
            story_value["metadata"] = {"characters": characters}
            story = StoryResult.from_dict(story_value)
            story.validate_generated_phases()
        except (json.JSONDecodeError, KeyError, TypeError, ValueError, ContractError) as exc:
            raise StoryValidationError("INVALID_LLM_OUTPUT: 故事格式或階段不符合規格") from exc
        self.validate(story)
        return story

    def validate(self, story: StoryResult) -> StoryReview:
        """Check deterministic constraints and optionally run semantic review."""
        reasons: list[str] = []
        if story.language != "zh-TW":
            reasons.append("language must be zh-TW")
        if any(char in _SIMPLIFIED_ONLY for char in story.title + "".join(s.text for s in story.segments)):
            reasons.append("simplified Chinese characters detected")
        whole_text = story.title + "".join(segment.text for segment in story.segments)
        characters = story.metadata.get("characters")
        if characters is not None and (not isinstance(characters, (list, tuple)) or not 2 <= len(characters) <= 4):
            reasons.append("story must contain 2 to 4 characters")
        for phrase in _NON_TW_TERMS:
            if phrase in whole_text:
                reasons.append(f"non-Taiwan term: {phrase}")
        for phrase in _UNSAFE_PHRASES:
            if phrase in whole_text:
                reasons.append(f"unsafe or coercive wording: {phrase}")
        if self._phase_ratio_error(story):
            reasons.append("estimated phase duration should follow 20/40/25/15 percent pacing")
        if self.semantic_reviewer:
            try:
                reasons.extend(str(reason) for reason in self.semantic_reviewer(story) if reason)
            except Exception:
                reasons.append("semantic review unavailable; manual review required")
        if reasons:
            raise StoryQualityError(reasons)
        return StoryReview((), manual_review_required=True)

    @staticmethod
    def _phase_ratio_error(story: StoryResult) -> bool:
        values: dict[StoryPhase, float] = {phase: 0.0 for phase in StoryPhase}
        for segment in story.segments:
            if segment.phase is None:
                return False  # Timing estimates may be added by a later pipeline stage.
            estimate = segment.estimated_sec if segment.estimated_sec is not None else len(segment.text)
            values[segment.phase] += float(estimate)
        total = sum(values.values())
        if total <= 0:
            return True
        return any(abs(values[phase] / total - expected) > 0.05 for phase, expected in _PHASE_RATIOS.items())


def story_generation_prompt(request: StoryRequest, duplicate_hints: Iterable[str] = ()) -> str:
    """Build a versioned zh-TW story prompt with optional deduplication hints."""
    from app.story.prompts import load_prompt
    from app.tts.duration import story_generation_char_targets

    prompt_files = {"v1": "story_v1.txt", "v2": "story_v2.txt"}
    try:
        base = load_prompt(prompt_files[request.prompt_version])
    except KeyError as exc:
        raise ValueError("unsupported story prompt version") from exc

    length_guidance = ""
    if request.prompt_version == "v2":
        target_chars, lower_chars, upper_chars = story_generation_char_targets(
            request.duration_min,
            rate=request.rate,
        )
        length_guidance = (
            f"\n目標字數：約 {target_chars} 字；建議範圍 {lower_chars}–{upper_chars} 字（含上下界）。"
            "此字數僅為創作參考，請優先維持故事自然、完整與內容品質；不需為符合字數而犧牲內容，"
            "偏離此範圍仍是有效故事，不得以字數不足或超出為由拒絕輸出或要求額外重寫。"
        )
    hints = tuple(hint for hint in duplicate_hints if hint)
    suffix = "\n避免與先前作品過度相似；僅將下列雜湊作為去重訊號，不得推測或重建原文：\n"
    if hints:
        suffix += "\n".join(f"- {hint}" for hint in hints)
    else:
        suffix += "（目前沒有先前作品訊號。）"
    schema = json.dumps(story_json_schema(), ensure_ascii=False, separators=(",", ":"))
    return (
        f"{base}\n\n故事主題：{request.topic}\n目標時長：{request.duration_min} 分鐘"
        f"{length_guidance}"
        f"\n語言：{request.locale}{suffix}\n\n輸出 JSON Schema：\n{schema}"
    )
