"""Sentence-level narration prosody planning (朗讀導演).

Core logic: after the story is final, Python splits it into sentences and
complete-clause candidates with stable ids; one LLM call sparsely annotates
semantic intent/pace/pause per unit; Python maps labels to bounded numeric
SSML parameters relative to the existing stage baseline.  The model never
edits text and never emits SSML or numbers.
Key risk: annotations are bound to the exact story snapshot hash; any edit
invalidates them and synthesis falls back to the stage-only profile.
"""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass

from app.audio.profile import StageProsody
from app.models import (
    ProsodyAnnotation,
    ProsodyPlan,
    StoryResult,
    TTSProsodySpan,
)
from app.story.prompts import load_prompt
from app.story.text_format import canonical_story_text

#: Bump when mapping values or the annotation contract change; joins the
#: TTS cache key so old audio is never reused under new prosody.
PROSODY_VERSION = "sentence-prosody-v3"
PROSODY_PROMPT_FILE = "prosody_v1.txt"

# Soft-first mapping (2026-12-19): clause narration slightly quicker so
# phrases connect, landing points slightly slower; no forced contrast.
PACE_FACTORS = {"default": 1.0, "slightly_quicker": 1.06, "slower": 0.94}
INTENT_PITCH_DELTA = {
    "calm": -0.5,
    "discovery": 1.5,
    "curious": 1.5,
    "reflective": -0.5,
    "reassuring": -1.5,
    "ending": -1.5,
}
#: Extra pause beyond the stage sentence silence, by pause intent.
PAUSE_EXTRA_MS = {"default": 0, "brief": 150, "reveal": 400}
MIN_SENTENCE_RATE = 0.75
MAX_SENTENCE_RATE = 1.05

DRAGON_VOICE_WARNING = (
    "注意：Dragon 聲線不支援 SSML prosody，句級韻律與四階段"
    "語速／音高／停頓可能不生效；要聽韻律效果請改用一般聲線。"
)


def is_dragon_voice(voice_id: str | None) -> bool:
    """Dragon HD voices ignore SSML prosody (紙鳶研究 V2); warn, never block."""
    return "dragon" in (voice_id or "").lower()

_SENTENCE_ENDERS = "。！？!?…"
_CLAUSE_BREAKS = "，；：,;:"  # 、列舉頓號不切子句，避免碎片
_CLOSERS = "」』）)】〉》”’\"'"


@dataclass(frozen=True)
class ProsodyUnit:
    unit_id: str
    segment_index: int
    start: int
    end: int
    phase: str | None
    kind: str  # "sentence" | "clause"
    text: str


def prosody_system_prompt(bedtime: bool = True) -> str:
    prompt = load_prompt(PROSODY_PROMPT_FILE)
    if bedtime:
        return prompt
    # 一般（非睡前）模式：不套睡前降溫約束，保留自然敘事起伏。
    return (
        prompt.replace("台灣華語睡前故事", "台灣華語故事（一般模式，非睡前）")
        .replace(
            "winding_down 與 ending 階段維持逐漸安靜，不標 slightly_quicker。",
            "一般模式不要求能量往下；依敘事節奏自然標註，"
            "但避免誇張演出與突然拉高音量感。",
        )
    )


def story_snapshot_hash(story: StoryResult, text_format_version: int) -> str:
    canonical = canonical_story_text(story, text_format_version)
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def _sentence_bounds(text: str) -> list[tuple[int, int]]:
    bounds: list[tuple[int, int]] = []
    start = 0
    index = 0
    while index < len(text):
        if text[index] in _SENTENCE_ENDERS:
            end = index + 1
            # 連續句末標點（？！、……）與收尾引號合併為同一句界，不拆句。
            while end < len(text) and text[end] in _SENTENCE_ENDERS + _CLOSERS:
                end += 1
            bounds.append((start, end))
            start = end
            index = end
        else:
            index += 1
    if start < len(text):
        bounds.append((start, len(text)))
    return [(s, e) for s, e in bounds if text[s:e].strip()]


def _clause_bounds(text: str, start: int, end: int) -> list[tuple[int, int]]:
    """Complete-clause candidates inside one sentence.

    A clause boundary needs enough text on both sides so the LLM can only
    pick musically meaningful sub-units, never fragments.
    """
    cuts: list[int] = []
    last = start
    for pos in range(start, end - 1):
        if (
            text[pos] in _CLAUSE_BREAKS
            and pos + 1 - last >= 4  # 與前一子句的相鄰長度
            and end - (pos + 1) >= 4  # 後段至少留一個完整子句
        ):
            cuts.append(pos + 1)
            last = pos + 1
    if not cuts:
        return []
    points = [start, *cuts, end]
    return [(points[i], points[i + 1]) for i in range(len(points) - 1)]


def prosody_units(story: StoryResult) -> tuple[ProsodyUnit, ...]:
    units: list[ProsodyUnit] = []
    for segment in story.segments:
        phase = segment.phase.value if segment.phase is not None else None
        for sent_index, (start, end) in enumerate(_sentence_bounds(segment.text)):
            units.append(ProsodyUnit(
                f"s{segment.index}-{sent_index}", segment.index, start, end,
                phase, "sentence", segment.text[start:end],
            ))
            for clause_index, (c_start, c_end) in enumerate(
                _clause_bounds(segment.text, start, end)
            ):
                units.append(ProsodyUnit(
                    f"c{segment.index}-{sent_index}-{clause_index}",
                    segment.index, c_start, c_end, phase, "clause",
                    segment.text[c_start:c_end],
                ))
    return tuple(units)


def prosody_user_prompt(story: StoryResult) -> str:
    units = [
        {
            "unit_id": unit.unit_id,
            "kind": unit.kind,
            "phase": unit.phase,
            "text": unit.text,
        }
        for unit in prosody_units(story)
    ]
    return (
        "以下是定稿故事的句子與子句單位（kind=clause 為句內完整子句，"
        "只在語意轉折明確時標註）。只回傳 JSON。\n"
        + json.dumps({"units": units}, ensure_ascii=False)
    )


def parse_prosody_plan(
    raw: object, story: StoryResult, text_format_version: int
) -> ProsodyPlan:
    """Validate untrusted annotation JSON; invalid items are dropped.

    Raises ValueError only when the payload is not a JSON object at all;
    unknown/duplicate ids and bad enum values are ignored so one bad item
    never blocks narration.
    """
    if isinstance(raw, str):
        raw = json.loads(raw)
    if not isinstance(raw, dict):
        raise ValueError("prosody payload must be a JSON object")
    schema_version = raw.get("schema_version")
    if schema_version != 1 or isinstance(schema_version, bool):
        raise ValueError("unsupported prosody schema_version")
    units_by_id = {unit.unit_id: unit for unit in prosody_units(story)}
    valid_ids = set(units_by_id)
    annotations: list[ProsodyAnnotation] = []
    seen: set[str] = set()
    items = raw.get("annotations")
    if not isinstance(items, list):
        items = []
    for item in items:
        if not isinstance(item, dict):
            continue
        unit_id = item.get("unit_id")
        if not isinstance(unit_id, str) or unit_id not in valid_ids or unit_id in seen:
            continue  # 非字串 unit_id 個別丟棄，不讓整份標註失敗
        try:
            annotation = ProsodyAnnotation(
                unit_id=unit_id,
                intent=item.get("intent", "calm"),
                pace=item.get("pace", "default"),
                # 停頓僅句級：子句只允許 intent/pace，pause_after 強制預設。
                pause_after=(
                    item.get("pause_after", "default")
                    if units_by_id[unit_id].kind == "sentence"
                    else "default"
                ),
            )
        except Exception:
            continue
        seen.add(unit_id)
        annotations.append(annotation)
    return ProsodyPlan(
        version=PROSODY_VERSION,
        story_sha256=story_snapshot_hash(story, text_format_version),
        annotations=tuple(annotations),
    )


def _contour_for(intent: str) -> str | None:
    if intent in {"discovery", "curious"}:
        return "(0%,+0st) (45%,+1st) (100%,+0st)"
    if intent in {"reassuring", "ending"}:
        return "(0%,+0.5st) (50%,+0st) (100%,-0.5st)"
    return None


def segment_prosody_spans(
    plan: ProsodyPlan | None,
    story: StoryResult,
    segment_index: int,
    *,
    user_rate: float,
    base: StageProsody,
    contour_enabled: bool = False,
) -> tuple[TTSProsodySpan, ...]:
    """Map annotations for one segment to absolute-rate SSML spans.

    Clause annotations override the sentence annotation on their range.
    Every sentence gets a span (annotated or stage default) so sentence
    pauses are emitted as explicit breaks by the SSML builder and never
    stack with mstts:silence Sentenceboundary.

    A plan written by another prosody version falls back to the stage
    profile: unit ids are only meaningful under the segmentation rules
    that produced them, so a version bump must never silently rebind
    old annotations to different sentences.
    """
    if plan is None or not plan.annotations or plan.version != PROSODY_VERSION:
        return ()
    segment = story.segments[segment_index]
    units = [u for u in prosody_units(story) if u.segment_index == segment_index]
    by_id = {item.unit_id: item for item in plan.annotations}
    sentences = [u for u in units if u.kind == "sentence"]
    clauses = [u for u in units if u.kind == "clause" and u.unit_id in by_id]
    if not any(u.unit_id in by_id for u in units):
        return ()
    phase = segment.phase.value if segment.phase is not None else None

    def params(annotation: ProsodyAnnotation | None) -> tuple[float, float, str | None]:
        factor = PACE_FACTORS[annotation.pace] if annotation else 1.0
        if phase in {"winding_down", "ending"} and factor > 1.0:
            factor = 1.0  # 降溫階段程式端禁加速，不只靠 prompt
        rate = round(
            min(MAX_SENTENCE_RATE, max(MIN_SENTENCE_RATE, user_rate * base.rate_factor * factor)),
            4,
        )
        delta = INTENT_PITCH_DELTA[annotation.intent] if annotation else 0.0
        if phase in {"winding_down", "ending"} and delta > 0:
            delta = 0.0
        # Female/unknown voices: pitch stays exactly 0, intent deltas
        # included (stage pitch drop masculinized them in listening).
        pitch = 0.0 if base.pitch_locked_zero else round(base.pitch_percent + delta, 2)
        contour = None
        # pitch_locked_zero also forbids contour: it is a pitch curve,
        # so allowing it would reintroduce the masculinizing shift.
        if contour_enabled and annotation is not None and not base.pitch_locked_zero:
            contour = _contour_for(annotation.intent)
            if phase in {"winding_down", "ending"} and annotation.intent in {
                "discovery", "curious",
            }:
                contour = None  # 降溫階段不套上揚輪廓
        return rate, pitch, contour

    spans: list[TTSProsodySpan] = []
    for sentence in sentences:
        annotation = by_id.get(sentence.unit_id)
        rate, pitch, contour = params(annotation)
        inner = [c for c in clauses if sentence.start <= c.start and c.end <= sentence.end]
        # 停頓僅句級，子句 pause_after（舊存檔）一律忽略。
        pause_extra = PAUSE_EXTRA_MS[annotation.pause_after] if annotation else 0
        pause = base.sentence_silence_ms + pause_extra
        if not inner:
            spans.append(TTSProsodySpan(
                sentence.start, sentence.end, rate, pitch,
                pause_after_ms=pause,
                contour=contour if sentence.end - sentence.start >= 8 else None,
            ))
            continue
        cursor = sentence.start
        for clause in inner:
            if clause.start > cursor:
                spans.append(TTSProsodySpan(cursor, clause.start, rate, pitch))
            c_rate, c_pitch, _ = params(by_id[clause.unit_id])
            spans.append(TTSProsodySpan(clause.start, clause.end, c_rate, c_pitch))
            cursor = clause.end
        if cursor < sentence.end:
            spans.append(TTSProsodySpan(cursor, sentence.end, rate, pitch))
        # Sentence pause rides the final sub-span.
        last = spans[-1]
        spans[-1] = TTSProsodySpan(
            last.start, last.end, last.rate, last.pitch_percent,
            pause_after_ms=pause,
        )
    return _merge_adjacent_spans(spans)


def _merge_adjacent_spans(spans: list[TTSProsodySpan]) -> tuple[TTSProsodySpan, ...]:
    """Merge neighbouring spans with identical parameters.

    Every SSML prosody boundary risks breaking phrase-level 連讀 and
    re-articulating the next word; identical neighbours (the common case
    for unannotated sentences sharing the stage baseline, separated only
    by a sentence pause) must stay one element, with the pause kept as
    an explicit break inside it via pause_after_ms on the merged span
    only when it is the final piece.  A span carrying a pause therefore
    never merges forward, but merges backward into an identical span.
    """
    merged: list[TTSProsodySpan] = []
    for span in spans:
        if (
            merged
            and merged[-1].end == span.start
            and merged[-1].pause_after_ms == 0
            and merged[-1].rate == span.rate
            and merged[-1].pitch_percent == span.pitch_percent
            # Contour is time-percentage based; merging would stretch
            # its curve over the combined length, so never merge it.
            and merged[-1].contour is None
            and span.contour is None
        ):
            prev = merged[-1]
            merged[-1] = TTSProsodySpan(
                prev.start, span.end, prev.rate, prev.pitch_percent,
                pause_after_ms=span.pause_after_ms, contour=prev.contour,
            )
        else:
            merged.append(span)
    return tuple(merged)
