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
from dataclasses import dataclass
from enum import Enum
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
GENERATION_FLOW_VERSION = "plan-review-v12"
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
        "成語寓意只作虛構發想：每篇從日常入場（先安頓故事前提：時間、地點、主角與日常狀態，長度依情節）再讓情境自然展開，"
        "不要一開頭就跳進動作事件，也不要提編造、虛構、成語或來歷等 meta 說明，"
        "不講成語出處、不編造典故；先有情境再在 winding_down 用一句自然的話點出成語正確用法，ending 只做安頓。",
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


def sentence_prosody_applies(enabled: bool, tts_provider: str) -> bool:
    """Sentence prosody annotations only feed Azure SSML; Gemini ignores
    them, so annotating for Gemini wastes one LLM call."""
    return bool(enabled) and str(tts_provider).strip().lower() != "gemini"


def max_remote_llm_calls(
    story_kind: StoryKind | str,
    narrative_style: NarrativeStyle | str = NarrativeStyle.STANDARD,
    *,
    sentence_prosody_enabled: bool = True,
) -> int:
    """Worst-case logical LLM calls for one generate operation.

    Plan 1 + writing up to 3 + structure review up to 3 = 7, plus one
    sentence-prosody annotation call on the final story = 8. Only standard
    idiom adds one research call = 9; idiom bedtime does not research.
    With sentence prosody disabled the historical 7/7/8 bound applies.
    """
    calls = 8 if sentence_prosody_enabled else 7
    if StoryKind(story_kind) is StoryKind.IDIOM and not is_idiom_bedtime(story_kind, narrative_style):
        calls += 1
    return calls


def remote_call_breakdown(
    story_kind: StoryKind | str,
    narrative_style: NarrativeStyle | str = NarrativeStyle.STANDARD,
    *,
    sentence_prosody_enabled: bool = True,
) -> str:
    """Human-readable worst-case call breakdown for the confirmation dialog."""
    parts = []
    if StoryKind(story_kind) is StoryKind.IDIOM and not is_idiom_bedtime(story_kind, narrative_style):
        parts.append("成語查證 1 次")
    parts.extend(["故事規劃 1 次", "寫作最多 3 次", "架構審查最多 3 次"])
    if sentence_prosody_enabled:
        parts.append("句級韻律標註 1 次")
    return "、".join(parts)


def planning_system_prompt() -> str:
    return load_prompt(PLAN_PROMPT_FILE)


def _filter_prompt_sections(
    text: str,
    *,
    drop_headers: frozenset[str],
    mode_bullets: tuple[str, ...] | None = None,
) -> str:
    """Drop whole 【…】 sections (and non-matching mode bullets) by mode.

    Core logic: bedtime-only and idiom-only guidance lives in labelled
    sections so a standard-mode assembly never carries bedtime rules
    (daily-life entry, stimulus dimming) next to "do not apply bedtime
    atmosphere". Filtering is section-based, never keyword-based, so
    rewording a bullet cannot silently leak it into the wrong mode.
    """
    kept: list[str] = []
    dropping = False
    in_mode_section = False
    for line in text.splitlines():
        stripped = line.strip()
        if stripped.startswith("【") and stripped.endswith("】"):
            dropping = stripped in drop_headers
            in_mode_section = stripped == "【各模式的重點】"
            if dropping:
                continue
        elif dropping:
            continue
        elif in_mode_section and mode_bullets is not None and stripped.startswith("- "):
            if not any(stripped.startswith(f"- {prefix}") for prefix in mode_bullets):
                continue
        kept.append(line)
    return "\n".join(kept).strip() + "\n"


def _mode_drop_headers(
    story_kind: StoryKind | str | None,
    narrative_style: NarrativeStyle | str | None,
) -> frozenset[str] | None:
    """Sections to drop for a mode; None keeps the full shared prompt."""
    if story_kind is None or narrative_style is None:
        return None
    kind = StoryKind(story_kind)
    bedtime = NarrativeStyle(narrative_style) is NarrativeStyle.BEDTIME
    drop: set[str] = set()
    if not bedtime:
        drop |= {"【睡前入場（僅睡前模式）】", "【睡前節奏（僅睡前模式）】",
                 "【睡前整體判斷（僅睡前模式）】", "【成語睡前】"}
    if not (kind is StoryKind.IDIOM and bedtime):
        drop.add("【成語睡前】")
    if not (kind is StoryKind.IDIOM and not bedtime):
        drop.add("【成語一般】")
    return frozenset(drop)


def writing_guidance_prompt(
    story_kind: StoryKind | str | None = None,
    narrative_style: NarrativeStyle | str | None = None,
) -> str:
    text = load_prompt(WRITING_PROMPT_FILE)
    drop = _mode_drop_headers(story_kind, narrative_style)
    return text if drop is None else _filter_prompt_sections(text, drop_headers=drop)


def structure_review_system_prompt(
    story_kind: StoryKind | str | None = None,
    narrative_style: NarrativeStyle | str | None = None,
) -> str:
    text = load_prompt(STRUCTURE_REVIEW_PROMPT_FILE)
    drop = _mode_drop_headers(story_kind, narrative_style)
    if drop is None:
        return text
    kind = StoryKind(story_kind)  # type: ignore[arg-type]
    bedtime = NarrativeStyle(narrative_style) is NarrativeStyle.BEDTIME  # type: ignore[arg-type]
    if kind is StoryKind.IDIOM:
        mode_bullet = "成語睡前" if bedtime else "成語一般"
    else:
        mode_bullet = "原創睡前" if bedtime else "知識主題"
    return _filter_prompt_sections(
        text,
        drop_headers=drop,
        mode_bullets=(mode_bullet, "知識主題", "段落格式"),
    )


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
        f"目標時長（參考值）：約 {duration_min} 分鐘；內容完整與自然收尾優先，達不到不要灌水、超過不要刻意截短造成虎頭蛇尾。",
        "語言：zh-TW",
    ]
    if is_idiom_bedtime(kind, style):
        lines.append(
            "成語睡前走直接寓意：topic_type 固定 idiom_metaphor，不查證、不講出處、不編典故；"
            "每篇從日常入場（先安頓故事前提：時間、地點、主角與日常狀態，長度依情節），成語情境從日常長出來，不跳進動作事件、不提編造、虛構、成語或來歷等 meta 說明，寓意由情節演出，"
            "先有情境再在 winding_down 用一句自然的話點出成語正確用法，ending 只做安頓；"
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
            "small_problem 時必填（可寫一個或一組相關小事），其餘模板可留空或填有幫助的方向；"
            "peak_position、resolution_position、"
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


# Legacy (pre-v11) system rules that may sit inside a saved plan snapshot.
# A reused old plan must not re-inject the retired sentence-count opening
# or phase-ratio anchors into writing/review; translate at assembly time
# only, never rewrite the stored snapshot or re-plan. Every entry is a
# complete known rule sentence/clause copied from the retired prompts or
# guardrails — never a bare phrase — so ordinary story content that merely
# mentions e.g. 「一兩句話」 passes through untouched.
_LEGACY_PLAN_RULE_REWRITES = (
    # Retired sentence-count opening rules (exact legacy wording).
    (
        "開頭先用一至兩句交代故事前提（時間、地點、主角與日常狀態）再進入故事主體",
        "每篇從日常入場，先安頓故事前提（時間、地點、主角與日常狀態，長度依情節）再讓情境自然展開",
    ),
    (
        "開頭先用一至兩句交代故事前提（時間、地點、主角與日常狀態的安頓開場，如「河邊住著一隻小水獺，每天傍晚都去渡口等船」）；前提是故事世界內的設定，再進入故事主體",
        "每篇從日常入場，先安頓故事前提（時間、地點、主角與日常狀態，如「河邊住著一隻小水獺，每天傍晚都去渡口等船」，長度依情節）再讓情境自然展開",
    ),
    (
        "開頭先用一至兩句交代故事前提（時間、地點、主角與日常狀態）再進入故事主體；寓意是否由情節演出",
        "開頭是否有日常入場（先安頓故事前提：時間、地點、主角與日常狀態，長度依情節）再讓情境自然展開；寓意是否由情節演出",
    ),
    (
        "開頭是否先用一至兩句交代故事前提（時間、地點、主角與日常狀態）再進入故事主體；寓意是否由情節演出",
        "開頭是否有日常入場（先安頓故事前提：時間、地點、主角與日常狀態，長度依情節）再讓情境自然展開；寓意是否由情節演出",
    ),
    (
        "改用一至兩句交代故事前提（時間、地點、主角與日常狀態）再進故事主體",
        "改從日常入場安頓故事前提（時間、地點、主角與日常狀態，長度依情節）再讓情境自然展開",
    ),
    (
        "開頭用一兩句安頓出一個具體世界：時間、地點、光線、聲音，以及主角正在做的小事",
        "每篇從日常入場，先安頓一個具體世界：時間、地點、光線、聲音，以及主角正在做的日常小事，長度依情節",
    ),
    (
        "開頭一兩句就讓聽眾進入一個具體的地方：時間、光線、聲音，以及誰在那裡做著什麼小事",
        "每篇從日常入場，先讓聽眾進入一個具體的地方：時間、光線、聲音，以及誰在那裡做著什麼日常小事，長度依情節",
    ),
    # Retired phase-ratio rules (exact legacy wording) become the
    # qualitative four-phase guidance; no numeric anchor survives.
    (
        "四階段時間比例約 15/45/25/15 僅供參考，不是硬性驗收標準。",
        "四階段是定性功能，不設比例，長度依情節。",
    ),
    (
        "四階段 opening／exploration／winding_down／ending 的預設參考約 15/45/25/15，僅為節奏指引，不是驗收門檻，可依題材與長度彈性調整。",
        "四階段 opening／exploration／winding_down／ending 是定性功能，不設比例，長度依情節。",
    ),
    (
        "四階段時間比例約 15/45/25/15，僅為節奏參考，不是驗收門檻，可依題材自然調整。",
        "四階段是定性功能，不設比例，長度依情節。",
    ),
    (
        "四階段 opening／exploration／winding_down／ending 的預設參考約 15/45/25/15；這僅為節奏指引，不是驗收門檻，可依題材與長度調整。",
        "四階段 opening／exploration／winding_down／ending 是定性功能，不設比例，長度依情節。",
    ),
    (
        "四階段比例與 15/45/25/15 不同；比例不同本身不是退件理由。",
        "四階段長度比例與任何預設不同；比例、句數、密度與創意偏好都不是退件理由。",
    ),
    # Short retired ratio clause (no trailing guidance); longer entries
    # above win first because translation tries longest matches first.
    (
        "四階段時間比例約 15/45/25/15",
        "四階段是定性功能，不設比例，長度依情節",
    ),
)


_QUOTE_PAIRS = (("「", "」"), ("『", "』"), ("“", "”"))
_NEGATION_MARKERS = ("不要", "不得", "禁止", "不是", "並非", "勿", "避免")


def _is_quoted_or_negated(text: str, start: int) -> bool:
    """True when the match is quoted content or under a negation.

    A legacy sentence quoted as story content, or mentioned only to
    forbid/deny it, keeps its original wording and meaning.
    """
    prefix = text[:start]
    for open_q, close_q in _QUOTE_PAIRS:
        if prefix.rfind(open_q) > prefix.rfind(close_q):
            return True
    window = prefix[-16:]
    return any(marker in window for marker in _NEGATION_MARKERS)


def _translate_legacy_plan_text(text: str) -> str:
    """Translate known legacy rule sentences, longest match first.

    Callers restrict this to bedtime mode and rule fields only; quoted
    or negated occurrences are left untouched.
    """
    for legacy, current in sorted(
        _LEGACY_PLAN_RULE_REWRITES, key=lambda pair: len(pair[0]), reverse=True
    ):
        out: list[str] = []
        pos = 0
        while True:
            idx = text.find(legacy, pos)
            if idx < 0:
                out.append(text[pos:])
                break
            out.append(text[pos:idx])
            out.append(legacy if _is_quoted_or_negated(text, idx) else current)
            pos = idx + len(legacy)
        text = "".join(out)
    return text


def plan_prompt_block(
    plan: StoryPlan,
    story_kind: StoryKind | str | None = None,
    narrative_style: NarrativeStyle | str | None = None,
) -> str:
    """Render the plan as read-only writing/review context.

    Legacy-rule translation is narrowly scoped: bedtime modes only,
    and only the rule field (must_not_do, where guardrails land).
    Content fields (interpretation, must_preserve, adaptation, ...)
    and non-bedtime modes render verbatim, so quoted or negated
    legacy wording in story content is never rewritten. The snapshot
    itself and the plan digest are untouched. Without a mode, no
    translation happens.
    """
    bedtime = (
        narrative_style is not None
        and NarrativeStyle(narrative_style) is NarrativeStyle.BEDTIME
    )

    def rule_text(item: str) -> str:
        return _translate_legacy_plan_text(item) if bedtime else item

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
        lines.extend(f"- {rule_text(item)}" for item in plan.must_not_do)
    if plan.bedtime_adaptation:
        lines.append(f"睡前調整：{plan.bedtime_adaptation}")
    if plan.small_problem:
        lines.append(f"小問題方向（可自然發展、合併或延伸，不必只寫這一項）：{plan.small_problem}")
    if plan.refrain:
        lines.append(f"可選回返意象（refrain，適合時自然出現、不強制）：{plan.refrain}")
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
            lines.append("成語睡前直接寓意：每篇從日常入場（先安頓故事前提：時間、地點、主角與日常狀態，長度依情節），成語情境從日常長出來，不跳進動作事件、不提編造、虛構、成語或來歷等 meta 說明，不講出處；寓意由情節演出，先有情境再在 winding_down 用一句自然的話點出成語正確用法，ending 只做安頓、不再解說或重述教訓。不要橋接段或長篇免責。")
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
        plan_prompt_block(plan, kind, narrative_style),
    ]
    if kind is StoryKind.IDIOM and not is_idiom_bedtime(kind, narrative_style):
        lines.append(_research_evidence_block(research))
    hints = [f.message for f in local_text_checks(story, bedtime=NarrativeStyle(narrative_style) is NarrativeStyle.BEDTIME) if f.level is LocalCheckLevel.HINT]
    if hints:
        lines.append("\n【本機查核提示（HINT，僅供判斷）】")
        lines.append(
            "以下為程式偵測到的可疑位置，不是缺陷判定：請自行判斷是否真的影響"
            "朗讀或理解，不得僅因提示存在或出現數量就退件；同類問題合併指出，"
            "輕微問題不單獨觸發 NEEDS_REVISION。"
        )
        lines.extend(f"- {hint}" for hint in hints)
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


class LocalCheckLevel(str, Enum):
    """Severity of a deterministic local text check finding.

    ERROR is a confirmed defect that may drive bounded revision; HINT is a
    suspicious location handed to the reviewer for judgement and must never
    reject on its own; METRIC is a recorded statistic that is neither sent
    to the reviewer (numbers would bias it) nor persisted to the manifest.
    """

    ERROR = "ERROR"
    HINT = "HINT"
    METRIC = "METRIC"


@dataclass(frozen=True)
class LocalCheckFinding:
    level: LocalCheckLevel
    kind: str
    message: str


#: Unspoken-form suspects: clock times, digit+unit/abbreviation, bare digits
#: and standalone unit abbreviations. Detection only locates candidates; the
#: reviewer decides whether a predictable misreading actually occurs.
_UNSPOKEN_PATTERNS = (
    re.compile(r"\d{1,2}:\d{2}(?::\d{2})?"),
    re.compile(r"\d+(?:\.\d+)?\s*(?:km|cm|mm|kg|mg|ml|min|hr|sec|°C|%|m|g|l)(?![A-Za-z])", re.IGNORECASE),
    re.compile(r"(?<![A-Za-z])(?:km|cm|mm|kg|mg|ml|min|hr|sec)(?![A-Za-z])", re.IGNORECASE),
    re.compile(r"\d+(?:\.\d+)?"),
)
_PUNCT_STACK_RE = re.compile(r"(?:…{3,}|—{3,}|-{3,}|。{2,}|？{2,}|！{2,}|\?{2,}|!{2,}|、{2,}|，{2,})")
_MAX_HINT_EXAMPLES = 3
_MAX_SENTENCE_COMMAS = 4


def local_text_checks(
    story: StoryResult, *, refrain: str = "", check_opening_meta: bool = False,
    bedtime: bool = True,
) -> tuple[LocalCheckFinding, ...]:
    """Run every deterministic text check, classified ERROR/HINT/METRIC.

    Core logic: only confirmed defects (opening meta-disclaimer, a segment
    breaking the one-paragraph data contract) are ERROR. Unspoken digits /
    times / unit abbreviations, exclamation marks and punctuation stacking
    are HINTs — merged by kind with capped examples — for the reviewer's
    judgement. 「的」 density, per-sentence 「的」 counts, long sentences and
    repeats are METRICs: recorded for observation, never a rejection or
    revision reason (the writing prompt already governs modifier stacking
    at the source, and natural reading may need the particles).
    """
    findings: list[LocalCheckFinding] = []
    if check_opening_meta:
        findings.extend(
            LocalCheckFinding(LocalCheckLevel.ERROR, "opening_meta", reason)
            for reason in opening_meta_reasons(story)
        )
    newline_segments = [seg.index for seg in story.segments if "\n" in seg.text]
    if newline_segments:
        findings.append(LocalCheckFinding(
            LocalCheckLevel.ERROR, "segment_newline",
            f"段落格式缺陷：segment {newline_segments} 段內含換行，一個 segment 應是一個自然段落；"
            "請依語意修正：若換行兩邊仍是同一自然段，移除多餘換行併回一段；"
            "若確實是多個自然段，才拆成多個 segment。",
        ))
    findings.extend(_hint_findings(story, bedtime=bedtime))
    findings.extend(_metric_findings(story, refrain=refrain))
    return tuple(findings)


def _hint_findings(story: StoryResult, *, bedtime: bool = True) -> list[LocalCheckFinding]:
    text = canonical_story_text(story, TEXT_FORMAT_VERSION_CURRENT)
    findings: list[LocalCheckFinding] = []
    # Unspoken forms: collect non-overlapping matches, longest patterns first.
    claimed: list[tuple[int, int]] = []
    examples: list[str] = []
    total = 0
    for pattern in _UNSPOKEN_PATTERNS:
        for match in pattern.finditer(text):
            if any(match.start() < end and start < match.end() for start, end in claimed):
                continue
            claimed.append(match.span())
            total += 1
            if len(examples) < _MAX_HINT_EXAMPLES and match.group(0) not in examples:
                examples.append(match.group(0))
    if total:
        findings.append(LocalCheckFinding(
            LocalCheckLevel.HINT, "unspoken_form",
            f"疑似未轉寫成念法的數字／時間／單位縮寫（代表位置：{'、'.join(examples)}）："
            "僅在可預期明顯誤讀或理解困難時才列為聽感問題，不得依出現數量退件。",
        ))
    exclamation_contexts = [
        text[max(0, m.start() - 8):m.end() + 2].replace("\n", " ")
        for m in re.finditer(r"[！!]", text)
    ]
    if exclamation_contexts:
        shown = "、".join(dict.fromkeys(exclamation_contexts[:_MAX_HINT_EXAMPLES]))
        concern = (
            "是否拉高語氣能量、破壞睡前氛圍" if bedtime
            else "是否讓語氣過度高亢、與故事節奏不合"
        )
        findings.append(LocalCheckFinding(
            LocalCheckLevel.HINT, "exclamation",
            f"驚嘆號（代表位置：{shown}）：請判斷{concern}；"
            "正常對話中的驚嘆號允許保留，不得依出現數量退件。",
        ))
    stacks = _PUNCT_STACK_RE.findall(text)
    dense_commas = [
        sentence for sentence in _split_sentences(text)
        if sentence.count("，") + sentence.count("、") > _MAX_SENTENCE_COMMAS
    ]
    if stacks or dense_commas:
        parts = []
        if stacks:
            shown = "、".join(dict.fromkeys(stacks[:_MAX_HINT_EXAMPLES]))
            parts.append(f"連續標點（代表位置：{shown}）")
        if dense_commas:
            parts.append(f"單句逗號過密（代表句：{dense_commas[0].strip()[:30]}…）")
        findings.append(LocalCheckFinding(
            LocalCheckLevel.HINT, "punctuation_stack",
            "疑似標點堆疊：" + "；".join(parts)
            + "：請判斷是否切碎感官畫面或造成朗讀結巴，僅明顯影響聽感時才列入。",
        ))
    return findings


def _metric_findings(story: StoryResult, *, refrain: str = "") -> list[LocalCheckFinding]:
    sentences = _split_sentences(canonical_story_text(story, TEXT_FORMAT_VERSION_CURRENT))
    refrain_key = _normalize_sentence(refrain)
    findings: list[LocalCheckFinding] = []
    counts = Counter(
        key for key in (_normalize_sentence(sentence) for sentence in sentences)
        if len(key) >= _MIN_REPEATED_SENTENCE_CHARS
        and key != refrain_key
        and not (refrain_key and refrain_key in key)
    )
    repeated = sum(1 for count in counts.values() if count > 1)
    if repeated:
        findings.append(LocalCheckFinding(
            LocalCheckLevel.METRIC, "repeated_sentence",
            f"統計記錄：句子重複（refrain 除外）{repeated} 組，僅供觀察，不退件。",
        ))
    # 「的」 statistics are observation only since 2026-12-18: the root cause
    # of the original filler draft was reduplicated-adjective stacking, which
    # the writing prompt now governs; density thresholds only punished the
    # particles natural reading needs. Refrain text stays excluded from both
    # numerator and denominator; blank-line separators are formatting.
    narrative_text = _without_refrain(
        canonical_story_text(story, TEXT_FORMAT_VERSION_CURRENT), refrain
    ).replace("\n", "")
    if narrative_text:
        de_count = narrative_text.count("的")
        density = de_count / len(narrative_text) * 100
        max_per_sentence = max((s.count("的") for s in sentences), default=0)
        findings.append(LocalCheckFinding(
            LocalCheckLevel.METRIC, "de_density",
            f"統計記錄：「的」共 {de_count} 個、每百字 {density:.1f} 個、"
            f"單句最多 {max_per_sentence} 個，僅供觀察，不退件、不觸發修稿。",
        ))
    long_sentences = [s for s in sentences if len(s.strip()) > MAX_SENTENCE_CHARS]
    if long_sentences:
        findings.append(LocalCheckFinding(
            LocalCheckLevel.METRIC, "long_sentence",
            f"統計記錄：單句偏長，超過 {MAX_SENTENCE_CHARS} 字的長句 {len(long_sentences)} 句"
            f"（最長 {max(len(s.strip()) for s in long_sentences)} 字），僅供觀察，不退件。",
        ))
    return findings


def local_text_reasons(
    story: StoryResult, *, refrain: str = "", check_opening_meta: bool = False
) -> tuple[str, ...]:
    """Combined human-readable view of every local finding (all levels)."""
    return tuple(dict.fromkeys(
        finding.message
        for finding in local_text_checks(
            story, refrain=refrain, check_opening_meta=check_opening_meta
        )
    ))


def opening_meta_reasons(story: StoryResult) -> tuple[str, ...]:
    """Return opening meta-disclaimer findings: real defects, not statistics."""
    opening = canonical_story_text(story, TEXT_FORMAT_VERSION_CURRENT)[:150]
    for pattern in _OPENING_META_PATTERNS:
        match = re.search(pattern, opening)
        if match:
            return (
                f"開頭出現 meta 說明「{match.group(0)}」：不要提編造、虛構、成語或來歷，"
                "請刪掉這類開場白，改從日常入場（先安頓故事前提：時間、地點、主角與日常狀態，長度依情節）再讓情境自然展開。",
            )
    return ()


def substantive_text_reasons(story: StoryResult, *, check_opening_meta: bool = False) -> tuple[str, ...]:
    """Return only ERROR findings: defects the review loop may act on."""
    return tuple(
        finding.message
        for finding in local_text_checks(story, check_opening_meta=check_opening_meta)
        if finding.level is LocalCheckLevel.ERROR
    )


def text_statistics_reasons(story: StoryResult, *, refrain: str = "") -> tuple[str, ...]:
    """Return METRIC statistics only; they must never reject or revise."""
    return tuple(
        finding.message
        for finding in _metric_findings(story, refrain=refrain)
    )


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
    "LocalCheckFinding",
    "LocalCheckLevel",
    "local_text_checks",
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
    "sentence_prosody_applies",
    "structure_review_system_prompt",
    "structure_review_user_prompt",
    "substantive_text_reasons",
    "text_statistics_reasons",
    "writing_guidance_prompt",
]
