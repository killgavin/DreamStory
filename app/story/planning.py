"""Story planning, structure review and local text checks.

Core logic: every generated story now follows one skeleton — topic reading
plus planning, writing against the plan, structure review, and at most two
bounded revisions. This module owns the plan/review prompt assembly, the
deterministic parsing and mode validation of model output, and the local
(repeated-sentence / over-long-sentence) checks that feed the same review
reasons. ``StoryPlan`` itself lives in ``app.models`` with the other shared
contracts (like ``IdiomResearch``) so requests and manifests can carry it
without import cycles; it is re-exported here.

Key risk: model output is untrusted. Bedtime constraints are enforced or
stripped by mode in code, the idiom source handling is derived from the
research verification status (never from the model), and guardrails for
idiom-metaphor / knowledge / memory topics are appended deterministically
so a forgetful planner cannot drop them.
"""

from __future__ import annotations

import json
import re
from collections import Counter
from collections.abc import Mapping

from app.models import (
    BedtimeTemplate,
    ContractError,
    IdiomResearch,
    MusicCue,
    MusicMood,
    MusicTexture,
    NarrativeStyle,
    ResearchVerificationStatus,
    StoryKind,
    StoryPlan,
    StoryResult,
    TopicType,
)
from app.story.prompts import load_prompt
from app.story.text_format import TEXT_FORMAT_VERSION_CURRENT, canonical_story_text
from app.story.validation import _research_evidence_block

#: Identifies the plan -> write -> review generation flow in cache keys.
#: ``prompt_version="v3"`` keeps its pacing meaning; this is separate.
GENERATION_FLOW_VERSION = "plan-review-v6"
PLAN_PROMPT_FILE = "story_plan_v1.txt"
WRITING_PROMPT_FILE = "story_writing_v1.txt"
STRUCTURE_REVIEW_PROMPT_FILE = "story_structure_review_v1.txt"

#: A narration sentence longer than this is hard to read aloud in one breath.
MAX_SENTENCE_CHARS = 80
_MIN_REPEATED_SENTENCE_CHARS = 8

_PLAN_FIELDS = frozenset({
    "topic_type", "interpretation", "must_preserve", "must_not_do",
    "bedtime_adaptation", "bedtime_template", "small_problem",
    "peak_position", "resolution_position", "refrain", "landing_image",
    "sensory_dimming", "bridge_note", "modern_usage_example", "music",
})
_TOPIC_TYPE_LABELS = {
    "意象": TopicType.IMAGERY,
    "人物場景": TopicType.CHARACTER_SCENE,
    "情節前提": TopicType.PLOT_PREMISE,
    "情緒品格": TopicType.EMOTION_VIRTUE,
    "成語寓意": TopicType.IDIOM_METAPHOR,
    "知識問題": TopicType.KNOWLEDGE_QUESTION,
    "個人回憶": TopicType.PERSONAL_MEMORY,
}
_MOOD_LABELS = {
    "溫暖": MusicMood.WARM,
    "寧靜": MusicMood.CALM,
    "好奇": MusicMood.CURIOUS,
    "微微緊張": MusicMood.GENTLE_TENSION,
    "輕微緊張": MusicMood.GENTLE_TENSION,
}
_TEXTURE_LABELS = {
    "無": MusicTexture.NONE,
    "海浪呼吸": MusicTexture.OCEAN_BREATH,
    "海浪": MusicTexture.OCEAN_BREATH,
    "細雨沙沙": MusicTexture.RAIN_SOFT,
    "細雨": MusicTexture.RAIN_SOFT,
    "森林微風": MusicTexture.FOREST_BREEZE,
    "微風": MusicTexture.FOREST_BREEZE,
    "夜晚蟲鳴": MusicTexture.NIGHT_CRICKETS,
    "蟲鳴": MusicTexture.NIGHT_CRICKETS,
}
_TEMPLATE_LABELS = {
    "出門回家": BedtimeTemplate.GO_AND_RETURN,
    "小問題": BedtimeTemplate.SMALL_PROBLEM,
    "晚安巡禮": BedtimeTemplate.GOODNIGHT_TOUR,
    "圓形重複": BedtimeTemplate.CIRCULAR_REPEAT,
}

# Deterministic guardrails appended when the planner forgets them. Each entry
# is (required keyword, guardrail text): if no must_not_do entry mentions the
# keyword, the guardrail is added so writing/review always see it.
_GUARDRAILS = {
    TopicType.IDIOM_METAPHOR: (
        "故事前提",
        "成語寓意只作虛構發想：開頭先用一至兩句交代故事前提（時間、地點、主角與日常狀態）再進入故事主體，"
        "不要一開頭就跳進動作事件，也不要提編造、虛構、成語或來歷等 meta 說明，"
        "不講成語出處、不編造典故；在 winding_down 用一句自然的話帶出成語正確用法，ending 只做安頓。",
    ),
    TopicType.KNOWLEDGE_QUESTION: (
        "未查證",
        "知識主題不編造未查證的數據、年代或專有名詞細節。",
    ),
    TopicType.PERSONAL_MEMORY: (
        "不補造",
        "個人回憶不補造使用者沒提到的細節、人物或對話。",
    ),
}
_UNVERIFIED_IDIOM_GUARDRAIL = (
    "未查證",
    "研究未查證：退回純寓意虛構，故事須明說是編的故事、不是成語由來，"
    "不得宣稱根據原典改寫。",
)


class StoryPlanError(ValueError):
    """Planning or structure-review output violates the deterministic contract."""

    code = "STORY_PLAN_INVALID"


def mode_key(story_kind: StoryKind | str, narrative_style: NarrativeStyle | str) -> str:
    """Return the stable mode identifier used in prompts and fixtures."""
    kind = StoryKind(story_kind)
    style = NarrativeStyle(narrative_style)
    if kind is StoryKind.IDIOM:
        return "idiom-bedtime" if style is NarrativeStyle.BEDTIME else "idiom-standard"
    return "original-bedtime" if style is NarrativeStyle.BEDTIME else "original-standard"


def is_idiom_bedtime(story_kind: StoryKind | str, narrative_style: NarrativeStyle | str) -> bool:
    """Idiom bedtime is direct-metaphor fiction and never researches origins."""
    return StoryKind(story_kind) is StoryKind.IDIOM and NarrativeStyle(narrative_style) is NarrativeStyle.BEDTIME


def max_remote_llm_calls(
    story_kind: StoryKind | str,
    narrative_style: NarrativeStyle | str = NarrativeStyle.STANDARD,
) -> int:
    """Worst-case logical LLM calls for one generate operation.

    Plan 1 + writing up to 3 + structure review up to 3 = 7. Only standard
    idiom adds one research call = 8; idiom bedtime is direct metaphor and
    does not research, so it stays at 7 like original.
    """
    if StoryKind(story_kind) is StoryKind.IDIOM and not is_idiom_bedtime(story_kind, narrative_style):
        return 8
    return 7


def remote_call_breakdown(
    story_kind: StoryKind | str,
    narrative_style: NarrativeStyle | str = NarrativeStyle.STANDARD,
) -> str:
    """Human-readable worst-case call breakdown for the confirmation dialog."""
    if StoryKind(story_kind) is StoryKind.IDIOM and not is_idiom_bedtime(story_kind, narrative_style):
        return "成語查證 1 次、故事規劃 1 次、寫作最多 3 次、架構審查最多 3 次"
    return "故事規劃 1 次、寫作最多 3 次、架構審查最多 3 次"


def planning_system_prompt() -> str:
    return load_prompt(PLAN_PROMPT_FILE)


def writing_guidance_prompt() -> str:
    return load_prompt(WRITING_PROMPT_FILE)


def structure_review_system_prompt() -> str:
    return load_prompt(STRUCTURE_REVIEW_PROMPT_FILE)


def planning_user_prompt(
    *,
    topic: str,
    duration_min: int,
    story_kind: StoryKind | str,
    narrative_style: NarrativeStyle | str,
    research: IdiomResearch | None = None,
) -> str:
    """Build the planning request with mode, topic and research evidence."""
    kind = StoryKind(story_kind)
    style = NarrativeStyle(narrative_style)
    lines = [
        f"【模式】{mode_key(kind, style)}",
        f"主題：{topic}",
        f"目標時長：{duration_min} 分鐘",
        "語言：zh-TW",
    ]
    if is_idiom_bedtime(kind, style):
        lines.append(
            "成語睡前走直接寓意：topic_type 固定 idiom_metaphor，不查證、不講出處、不編典故；"
            "開頭先交代故事前提（時間、地點、主角與日常狀態）再進入故事主體，不跳進動作事件、不提編造、虛構、成語或來歷等 meta 說明，寓意由情節演出，"
            "在 winding_down 用一句自然的話帶出成語正確用法，ending 只做安頓；"
            "不要寓意橋接段、現代例子段或長篇免責說明。bridge_note 與 modern_usage_example 填空字串。"
        )
    elif kind is StoryKind.IDIOM:
        lines.append(_research_evidence_block(research))
        if research is None or research.verification_status is ResearchVerificationStatus.UNVERIFIED:
            lines.append(
                "研究狀態為未查證：規劃須退回純寓意虛構，並安排在故事中明說"
                "這是編的故事、不是成語由來。"
            )
    if style is NarrativeStyle.BEDTIME:
        lines.append(
            "本模式為睡前故事：必須填 bedtime_template、landing_image、"
            "sensory_dimming 與 bedtime_adaptation。small_problem 只在 bedtime_template 為 "
            "small_problem 時必填，其餘模板可留空；peak_position、resolution_position、"
            "refrain 為選填（沒有問題或不想重複句時填 null／空字串，不要為了填空而製造衝突）。"
        )
    else:
        lines.append(
            "本模式不套睡前約束：bedtime_template、peak_position、"
            "resolution_position 填 null，bedtime_adaptation、small_problem、"
            "refrain、landing_image、sensory_dimming 填空字串。"
        )
    if kind is StoryKind.IDIOM and not is_idiom_bedtime(kind, style):
        lines.append("成語一般模式必須填 bridge_note（寓意橋接）與 modern_usage_example（現代用法例子）。")
    lines.append(
        "只輸出 JSON 物件，欄位：topic_type、interpretation、must_preserve、"
        "must_not_do、bedtime_adaptation、bedtime_template、small_problem、"
        "peak_position、resolution_position、refrain、landing_image、"
        "sensory_dimming、bridge_note、modern_usage_example、music。"
    )
    lines.append(
        "music 為配樂提示物件（不影響故事文字）：mood 只能是 warm／calm／curious／gentle_tension，"
        "texture 只能是 none／ocean_breath／rain_soft／forest_breeze／night_crickets，"
        "tempo_bpm 32–52，brightness 與 melody_density 0–1，"
        "phase_intensity 為四個 0–1 數字（opening／exploration／winding_down／ending 強度，"
        "睡前故事 ending 應最低）。依場景與情緒選值，例如海邊 ocean_breath、雨夜 rain_soft。"
    )
    return "\n".join(lines)


def parse_story_plan(
    payload: str | Mapping[str, object],
    *,
    story_kind: StoryKind | str,
    narrative_style: NarrativeStyle | str,
    research: IdiomResearch | None = None,
) -> StoryPlan:
    """Parse and mode-validate a planner payload into a ``StoryPlan``.

    Core logic: unknown fields are rejected, Chinese enum labels and percent
    positions are normalized, bedtime fields are required for bedtime modes
    and stripped for standard idiom, and ``idiom_handling`` plus topic
    guardrails are derived in code from the research status and topic type.
    Key risk: a malformed plan must fail loudly here instead of silently
    steering writing and review with half a plan.
    """
    kind = StoryKind(story_kind)
    style = NarrativeStyle(narrative_style)
    data = _coerce_object(payload, "故事規劃")
    unknown = sorted(str(key) for key in data if key not in _PLAN_FIELDS)
    if unknown:
        raise StoryPlanError(f"STORY_PLAN_INVALID: 故事規劃包含未允許的欄位：{'、'.join(unknown)}")

    topic_type = _parse_topic_type(data.get("topic_type"))
    values: dict[str, object] = {
        "topic_type": topic_type,
        "interpretation": _required_text(data, "interpretation"),
        "must_preserve": _text_list(data, "must_preserve"),
        "must_not_do": list(_text_list(data, "must_not_do")),
        "bedtime_adaptation": _optional_text(data, "bedtime_adaptation"),
        "bedtime_template": _parse_template(data.get("bedtime_template")),
        "small_problem": _optional_text(data, "small_problem"),
        "peak_position": _parse_position(data.get("peak_position"), "peak_position"),
        "resolution_position": _parse_position(data.get("resolution_position"), "resolution_position"),
        "refrain": _optional_text(data, "refrain"),
        "landing_image": _optional_text(data, "landing_image"),
        "sensory_dimming": _optional_text(data, "sensory_dimming"),
        "bridge_note": _optional_text(data, "bridge_note"),
        "modern_usage_example": _optional_text(data, "modern_usage_example"),
        "music": _parse_music_cue(data.get("music")),
    }

    if style is NarrativeStyle.BEDTIME:
        missing = [
            name for name in (
                "bedtime_adaptation", "landing_image", "sensory_dimming",
            )
            if not str(values[name]).strip()
        ]
        if values["bedtime_template"] is None:
            missing.append("bedtime_template")
        # Only the small_problem template needs an actual problem. Zero-conflict
        # stories (goodnight tour, circular repeat, go and return) may leave it
        # empty, and peak/resolution/refrain are optional creative guidance.
        if (
            values["bedtime_template"] is BedtimeTemplate.SMALL_PROBLEM
            and not str(values["small_problem"]).strip()
        ):
            missing.append("small_problem")
        if missing:
            raise StoryPlanError(
                "STORY_PLAN_INVALID: 睡前規劃缺少必要欄位：" + "、".join(missing)
            )
    else:
        # Standard idiom never inherits bedtime constraints, even if the
        # planner filled them in anyway.
        values.update(
            bedtime_adaptation="",
            bedtime_template=None,
            small_problem="",
            peak_position=None,
            resolution_position=None,
            refrain="",
            landing_image="",
            sensory_dimming="",
        )

    idiom_handling = ""
    if is_idiom_bedtime(kind, style):
        values["topic_type"] = TopicType.IDIOM_METAPHOR
        values["bridge_note"] = ""
        values["modern_usage_example"] = ""
        idiom_handling = "bedtime_metaphor"
        _append_guardrail(values, *_GUARDRAILS[TopicType.IDIOM_METAPHOR])
    elif kind is StoryKind.IDIOM:
        if not str(values["bridge_note"]).strip() or not str(values["modern_usage_example"]).strip():
            raise StoryPlanError(
                "STORY_PLAN_INVALID: 成語規劃必須包含 bridge_note 與 modern_usage_example"
            )
        status = research.verification_status if research is not None else ResearchVerificationStatus.UNVERIFIED
        if status is ResearchVerificationStatus.VERIFIED:
            idiom_handling = "verified_core_bridge"
        elif status is ResearchVerificationStatus.PARTIAL:
            idiom_handling = "partial_core_bridge"
        else:
            idiom_handling = "unverified_fictional_fallback"
            _append_guardrail(values, *_UNVERIFIED_IDIOM_GUARDRAIL)
    else:
        values["bridge_note"] = ""
        values["modern_usage_example"] = ""
        guardrail = _GUARDRAILS.get(topic_type)
        if guardrail is not None:
            _append_guardrail(values, *guardrail)

    values["must_not_do"] = tuple(values["must_not_do"])  # type: ignore[arg-type]
    try:
        return StoryPlan(idiom_handling=idiom_handling, **values)  # type: ignore[arg-type]
    except ContractError as exc:
        raise StoryPlanError(f"STORY_PLAN_INVALID: {exc}") from exc


def plan_prompt_block(plan: StoryPlan) -> str:
    """Render the plan as read-only writing/review context."""
    lines = [
        "\n【故事規劃】",
        f"主題判讀：{plan.topic_type.value}",
        f"理解方式：{plan.interpretation}",
    ]
    if plan.must_preserve:
        lines.append("必須保留：")
        lines.extend(f"- {item}" for item in plan.must_preserve)
    if plan.must_not_do:
        lines.append("不能做的事：")
        lines.extend(f"- {item}" for item in plan.must_not_do)
    if plan.bedtime_adaptation:
        lines.append(f"睡前調整：{plan.bedtime_adaptation}")
    if plan.bedtime_template is not None:
        lines.append(f"睡前模板：{plan.bedtime_template.value}")
    if plan.small_problem:
        lines.append(f"小問題：{plan.small_problem}")
    if plan.peak_position is not None:
        lines.append(f"最刺激時刻位置參考：約全篇 {plan.peak_position:.0%} 附近")
    if plan.resolution_position is not None:
        lines.append(f"主要情節收束位置參考：約全篇 {plan.resolution_position:.0%} 附近，之後以安頓收尾為主")
    if plan.refrain:
        lines.append(f"重複安頓句（refrain）：{plan.refrain}")
    if plan.landing_image:
        lines.append(f"降落畫面：{plan.landing_image}")
    if plan.sensory_dimming:
        lines.append(f"感官漸弱：{plan.sensory_dimming}")
    if plan.bridge_note:
        lines.append(f"寓意橋接：{plan.bridge_note}")
    if plan.modern_usage_example:
        lines.append(f"現代用法例子方向：{plan.modern_usage_example}")
    if plan.idiom_handling:
        lines.append(f"成語處理方式（程式判定）：{plan.idiom_handling}")
        if plan.idiom_handling == "unverified_fictional_fallback":
            lines.append("研究未查證：故事須明說是編的故事、不是成語由來。")
        if plan.idiom_handling == "bedtime_metaphor":
            lines.append("成語睡前直接寓意：開頭先交代故事前提（時間、地點、主角與日常狀態）再進入故事主體，不跳進動作事件、不提編造、虛構、成語或來歷等 meta 說明，不講出處；寓意由情節演出，並在 winding_down 用一句自然的話帶出成語正確用法，ending 只做安頓、不再解說或重述教訓。不要橋接段或長篇免責。")
    return "\n".join(lines)


def structure_review_user_prompt(
    story: StoryResult,
    *,
    plan: StoryPlan,
    story_kind: StoryKind | str,
    narrative_style: NarrativeStyle | str,
    research: IdiomResearch | None = None,
) -> str:
    """Build the structure-review request from plan, research and draft."""
    kind = StoryKind(story_kind)
    lines = [
        f"【模式】{mode_key(kind, narrative_style)}",
        plan_prompt_block(plan),
    ]
    if kind is StoryKind.IDIOM and not is_idiom_bedtime(kind, narrative_style):
        lines.append(_research_evidence_block(research))
    lines.append("\n【故事草稿】")
    lines.append(f"標題：{story.title}")
    for segment in story.segments:
        phase = segment.phase.value if segment.phase is not None else "（未標階段）"
        lines.append(f"[{segment.index}][{phase}] {segment.text}")
    lines.append('\n只輸出 JSON：{"status":"PASS|NEEDS_REVISION","reasons":["..."]}')
    return "\n".join(lines)


def parse_structure_review(payload: str | Mapping[str, object]) -> tuple[bool, tuple[str, ...]]:
    """Parse a structure-review verdict; invalid output raises StoryPlanError."""
    data = _coerce_object(payload, "架構審查")
    status = data.get("status")
    if status not in {"PASS", "NEEDS_REVISION"}:
        raise StoryPlanError("STORY_PLAN_INVALID: 架構審查 status 必須是 PASS 或 NEEDS_REVISION")
    reasons = _text_list(data, "reasons")
    if status == "PASS":
        return True, ()
    return False, reasons or ("架構審查未通過，但未提供具體原因。",)


#: Meta-disclaimer phrases that must not open a bedtime story (2026-12-16
#: Gavin: no "這是編出來的故事 / 借一句老話" throat-clearing; go straight
#: into the scene). Checked only in the opening ~150 chars so normal
#: in-story wording later is never flagged.
_OPENING_META_PATTERNS = (
    r"編出來",
    r"編的故事",
    r"這是編",
    r"虛構的故事",
    r"虛構發想",
    r"不說[^。]{0,12}來歷",
    r"不是[^。]{0,12}由來",
    r"借一句老話",
    r"一句老話",
    r"成語的意思是",
    r"這句成語",
    r"成語的來歷",
    r"成語的出處",
)


def local_text_reasons(
    story: StoryResult, *, refrain: str = "", check_opening_meta: bool = False
) -> tuple[str, ...]:
    """Return every deterministic text finding, substantive first.

    Core logic: opening meta-disclaimers are substantive defects (they break the
    requirement to start inside the story world), while repeated sentences,
    long sentences and 「的」 density are style statistics. Keeping both in one
    helper preserves the diagnostics; the review loop only acts on the
    substantive part (see ``substantive_text_reasons``).
    """
    reasons: list[str] = []
    if check_opening_meta:
        reasons.extend(opening_meta_reasons(story))
    reasons.extend(text_statistics_reasons(story, refrain=refrain))
    return tuple(dict.fromkeys(reasons))


def opening_meta_reasons(story: StoryResult) -> tuple[str, ...]:
    """Return opening meta-disclaimer findings: real defects, not statistics."""
    opening = canonical_story_text(story, TEXT_FORMAT_VERSION_CURRENT)[:150]
    for pattern in _OPENING_META_PATTERNS:
        match = re.search(pattern, opening)
        if match:
            return (
                f"開頭出現 meta 說明「{match.group(0)}」：不要提編造、虛構、成語或來歷，"
                "請刪掉這類開場白，改用一至兩句交代故事前提（時間、地點、主角與日常狀態）再進故事主體。",
            )
    return ()


def substantive_text_reasons(story: StoryResult, *, check_opening_meta: bool = False) -> tuple[str, ...]:
    """Return only findings that are story defects rather than style numbers."""
    return opening_meta_reasons(story) if check_opening_meta else ()


def text_statistics_reasons(story: StoryResult, *, refrain: str = "") -> tuple[str, ...]:
    """Return advisory style statistics that must never reject or revise alone.

    Core logic: repeated sentences, over-long sentences and 「的」 density are
    diagnostics for a human or for the reviewer's judgement. Planned refrain
    text is removed from both the numerator and the denominator of the density
    check so intentional repetition is not counted, while the rest of the same
    sentence still is.
    """
    sentences = _split_sentences(canonical_story_text(story, TEXT_FORMAT_VERSION_CURRENT))
    refrain_key = _normalize_sentence(refrain)
    reasons: list[str] = []
    counts = Counter(
        key for key in (_normalize_sentence(sentence) for sentence in sentences)
        if len(key) >= _MIN_REPEATED_SENTENCE_CHARS
        and key != refrain_key
        and not (refrain_key and refrain_key in key)
    )
    for key, count in counts.items():
        if count > 1:
            reasons.append(f"句子重複出現 {count} 次：「{key[:24]}…」，請改寫或刪除重複內容（refrain 除外）。")
    # Filler check calibrated on a real draft: 93 的 in 2027 chars
    # (4.59/100) with 30 reduplicated-adjective+的. Normal narration sits
    # well under 3/100, so >3.0/100 or a sentence with >=3 的 is a diagnostic.
    # Refrain text is excluded from both the count and the length it occupies.
    # The base text is the canonical (text-format v2) join; the blank-line
    # separators are formatting, not narration, so they are excluded from
    # both the count and the denominator.
    narrative_text = _without_refrain(
        canonical_story_text(story, TEXT_FORMAT_VERSION_CURRENT), refrain
    ).replace("\n", "")
    de_count = narrative_text.count("的")
    if len(narrative_text) >= 300 and de_count / len(narrative_text) * 100 > 3.0:
        reasons.append(
            f"「的」密度偏高（每百字 {de_count / len(narrative_text) * 100:.1f} 個，超過 3.0 個）："
            "可減少「的」串連的修飾語與疊字形容詞（如慢慢的、暖暖的），改用動詞與具體動作；"
            "此數字僅供參考，不是退件或自動修稿理由。"
        )
    de_sentences = [
        sentence for sentence in sentences
        if sentence.count("的") >= 3 and _normalize_sentence(sentence) != refrain_key
        and not (refrain_key and refrain_key in _normalize_sentence(sentence))
    ]
    for sentence in de_sentences[:3]:
        reasons.append(
            f"單句「的」偏多（{sentence.count('的')} 個）：「{sentence.strip()[:24]}…」，"
            "可拆開修飾語、改用動詞敘述；此數字僅供參考，不是退件理由。"
        )
    for sentence in sentences:
        if len(sentence.strip()) > MAX_SENTENCE_CHARS:
            reasons.append(
                f"單句偏長（{len(sentence.strip())} 字，超過 {MAX_SENTENCE_CHARS} 字）："
                f"「{sentence.strip()[:24]}…」，可拆成較短的句子方便朗讀；此數字僅供參考。"
            )
    return tuple(dict.fromkeys(reasons))


def _without_refrain(text: str, refrain: str) -> str:
    """Remove planned refrain text only, keeping the surrounding narration."""
    stripped = refrain.strip()
    if stripped:
        text = text.replace(stripped, "")
    return text


def _split_sentences(text: str) -> list[str]:
    parts = re.split(r"(?<=[。！？!?…])|\n+", text)
    return [part.strip() for part in parts if part.strip()]


def _normalize_sentence(sentence: str) -> str:
    return re.sub(r"[\s，。！？!?…、；：,.\"'「」『』（）()]+", "", sentence)


def _append_guardrail(values: dict[str, object], keyword: str, text: str) -> None:
    notes = values["must_not_do"]
    assert isinstance(notes, list)
    if not any(keyword in note for note in notes):
        notes.append(text)


def _coerce_object(payload: str | Mapping[str, object], label: str) -> Mapping[str, object]:
    if isinstance(payload, str):
        try:
            parsed = json.loads(payload)
        except json.JSONDecodeError as exc:
            raise StoryPlanError(f"STORY_PLAN_INVALID: {label}回傳的內容不是有效 JSON") from exc
        if not isinstance(parsed, dict):
            raise StoryPlanError(f"STORY_PLAN_INVALID: {label}回傳的 JSON 必須是物件")
        return parsed
    if isinstance(payload, Mapping):
        return payload
    raise StoryPlanError(f"STORY_PLAN_INVALID: {label}回傳的內容必須是 JSON 字串或物件")


def _required_text(data: Mapping[str, object], name: str) -> str:
    value = data.get(name)
    if not isinstance(value, str) or not value.strip():
        raise StoryPlanError(f"STORY_PLAN_INVALID: 故事規劃缺少必要欄位 {name}")
    return value.strip()


def _optional_text(data: Mapping[str, object], name: str) -> str:
    value = data.get(name, "")
    if value is None:
        return ""
    if not isinstance(value, str):
        raise StoryPlanError(f"STORY_PLAN_INVALID: 故事規劃欄位 {name} 必須是文字")
    return value.strip()


def _text_list(data: Mapping[str, object], name: str) -> tuple[str, ...]:
    value = data.get(name, ())
    if isinstance(value, (str, bytes)) or not isinstance(value, (list, tuple)):
        raise StoryPlanError(f"STORY_PLAN_INVALID: 欄位 {name} 必須是字串陣列")
    if any(not isinstance(item, str) or not item.strip() for item in value):
        raise StoryPlanError(f"STORY_PLAN_INVALID: 欄位 {name} 的每個項目都必須是非空字串")
    return tuple(item.strip() for item in value)


def _parse_topic_type(value: object) -> TopicType:
    if isinstance(value, str):
        text = value.strip()
        if text in _TOPIC_TYPE_LABELS:
            return _TOPIC_TYPE_LABELS[text]
        try:
            return TopicType(text)
        except ValueError:
            pass
    raise StoryPlanError("STORY_PLAN_INVALID: 故事規劃 topic_type 不在允許範圍")


def _parse_template(value: object) -> BedtimeTemplate | None:
    if value is None or (isinstance(value, str) and not value.strip()):
        return None
    if isinstance(value, str):
        text = value.strip()
        if text in _TEMPLATE_LABELS:
            return _TEMPLATE_LABELS[text]
        try:
            return BedtimeTemplate(text)
        except ValueError:
            pass
    raise StoryPlanError("STORY_PLAN_INVALID: 故事規劃 bedtime_template 不在允許範圍")


def _parse_position(value: object, name: str) -> float | None:
    if value is None or (isinstance(value, str) and not value.strip()):
        return None
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise StoryPlanError(f"STORY_PLAN_INVALID: 故事規劃 {name} 必須是數字")
    position = float(value)
    if 1 < position <= 100:  # tolerate percent form, e.g. 70 for 0.70
        position /= 100
    return position


def _parse_music_cue(value: object) -> MusicCue:
    """Normalize the optional music cue; bad values fall back, never fail the plan.

    Core logic: Chinese labels map to enums, numbers are clamped by
    ``MusicCue`` itself, and anything unusable degrades to the default cue
    so a sloppy planner cannot break story generation over background music.
    """
    if not isinstance(value, Mapping):
        return MusicCue()
    mood = _enum_or_default(value.get("mood"), _MOOD_LABELS, MusicMood, MusicMood.WARM)
    texture = _enum_or_default(value.get("texture"), _TEXTURE_LABELS, MusicTexture, MusicTexture.NONE)
    intensity = value.get("phase_intensity")
    if not isinstance(intensity, (list, tuple)) or len(intensity) != 4:
        intensity = (0.55, 0.75, 0.45, 0.25)
    try:
        return MusicCue(
            mood=mood,
            texture=texture,
            tempo_bpm=_number_or(value.get("tempo_bpm"), 40.0),
            brightness=_number_or(value.get("brightness"), 0.5),
            melody_density=_number_or(value.get("melody_density"), 0.4),
            phase_intensity=tuple(_number_or(item, fallback) for item, fallback in zip(intensity, (0.55, 0.75, 0.45, 0.25))),
            source="plan",
        )
    except ContractError:
        return MusicCue()


def _enum_or_default(value: object, labels: Mapping[str, object], enum_type: type, default: object) -> object:
    if isinstance(value, str):
        text = value.strip()
        if text in labels:
            return labels[text]
        try:
            return enum_type(text)  # type: ignore[operator]
        except ValueError:
            return default
    return default


def _number_or(value: object, fallback: float) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return fallback
    return float(value)


__all__ = [
    "GENERATION_FLOW_VERSION",
    "MAX_SENTENCE_CHARS",
    "StoryPlan",
    "StoryPlanError",
    "local_text_reasons",
    "max_remote_llm_calls",
    "mode_key",
    "opening_meta_reasons",
    "parse_story_plan",
    "parse_structure_review",
    "plan_prompt_block",
    "planning_system_prompt",
    "planning_user_prompt",
    "remote_call_breakdown",
    "structure_review_system_prompt",
    "structure_review_user_prompt",
    "substantive_text_reasons",
    "text_statistics_reasons",
    "writing_guidance_prompt",
]
