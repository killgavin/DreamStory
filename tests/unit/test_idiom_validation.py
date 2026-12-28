"""Offline unit tests for idiom parsing, quality gating and the idiom prompt.

The idiom mode must stay source-faithful: relaxed structure (no bedtime pacing,
no 2-4 cast limit), strict narration purity, and a review matrix where only
verified research can ever reach PASS.
"""

from __future__ import annotations

import json

import pytest

from app.models import (
    IdiomResearch,
    NarrativeStyle,
    ResearchSource,
    ResearchVerificationStatus,
    ReviewStatus,
    StoryKind,
    StoryPhase,
    StoryRequest,
    StoryResult,
    StorySegment,
)
from app.story.validation import (
    IdiomStoryValidator,
    StoryQualityError,
    StoryValidationError,
    StoryValidator,
    idiom_json_schema,
    idiom_story_generation_prompt,
)
from app.tts.duration import (
    LEGACY_PACING_POLICY,
    NEW_WORK_PACING_POLICY,
)

IDIOM = "畫蛇添足"
MORAL = "做事應恰如其分，過度添加反而敗事。"
CLEAN_TEXT = "楚國門客比賽畫蛇，先畫完的人又替蛇添足，後人便用「畫蛇添足」形容多此一舉。"
IMMUTABLE_FACT = "先畫完蛇的人又替蛇添足，破壞了原本的作品。"

SOURCE = ResearchSource(
    title="教育部《成語典》：畫蛇添足",
    locator="https://dict.idioms.moe.edu.tw/idiomView.jsp?ID=123",
    publisher="教育部",
    retrieved_via="fixture",
)


def make_story(*texts: str, title: str | None = None, characters: tuple[str, ...] = ()) -> StoryResult:
    return StoryResult(
        title=title if title is not None else f"{IDIOM}的故事",
        language="zh-TW",
        segments=tuple(StorySegment(index, text) for index, text in enumerate(texts)),
        metadata={"characters": list(characters)},
    )


def make_research(
    status: ResearchVerificationStatus,
    *,
    people: tuple[str, ...] = (),
    immutable_facts: tuple[str, ...] = (IMMUTABLE_FACT,),
    uncertainties: tuple[str, ...] = (),
) -> IdiomResearch:
    return IdiomResearch(
        idiom=IDIOM,
        meaning="多做無益，反而破壞原本的成果。",
        source_title=SOURCE.title,
        core_event="楚國幾名門客比賽畫蛇，其中一人先畫完又替蛇添足。",
        causality="先畫完的人自認有餘裕，於是替蛇添足。",
        outcome="添足的蛇不成蛇，該門客因此失去原本的酒。",
        moral=MORAL,
        sources=(SOURCE,),
        people=people,
        immutable_facts=immutable_facts,
        uncertainties=uncertainties,
        verification_status=status,
    )


def idiom_payload(**overrides: object) -> dict[str, object]:
    payload: dict[str, object] = {
        "title": f"{IDIOM}的故事",
        "language": "zh-TW",
        "characters": [],
        "segments": [{"index": 0, "text": CLEAN_TEXT}],
    }
    payload.update(overrides)
    return payload


def test_parse_accepts_one_phaseless_segment_and_empty_cast() -> None:
    """Idiom JSON is not forced into the bedtime four-phase / 2-4 cast contract."""
    payload = idiom_payload()

    story = IdiomStoryValidator().parse(json.dumps(payload, ensure_ascii=False))

    assert len(story.segments) == 1
    assert story.segments[0].phase is None
    assert story.metadata["characters"] == []
    with pytest.raises(StoryValidationError):
        StoryValidator().parse(payload)


def test_bedtime_idiom_prompt_is_versioned_and_schema_requires_phase_tags() -> None:
    request = StoryRequest(
        IDIOM,
        duration_min=5,
        story_kind=StoryKind.IDIOM,
        narrative_style=NarrativeStyle.BEDTIME,
        research=make_research(ResearchVerificationStatus.UNVERIFIED),
    )

    prompt = idiom_story_generation_prompt(request)
    schema = idiom_json_schema(require_phases=True)
    segments = schema["properties"]["segments"]

    assert "15/45/25/15" not in prompt and "日常入場" in prompt
    assert "直接寓意" in prompt and "睡前" in prompt and "【研究資料" not in prompt
    assert "idiom_bedtime_story_v1.txt" in prompt or "opening" in prompt
    assert segments["items"]["required"] == ["index", "text", "phase"]
    assert idiom_json_schema()["properties"]["segments"]["items"]["required"] == ["index", "text"]


def test_bedtime_idiom_review_requires_ordered_phases_but_not_soft_ratios() -> None:
    research = make_research(ResearchVerificationStatus.VERIFIED)
    validator = IdiomStoryValidator(NarrativeStyle.BEDTIME)
    phases = tuple(StoryPhase)
    correctly_ordered = StoryResult(
        title=f"{IDIOM}的故事",
        language="zh-TW",
        segments=tuple(
            StorySegment(index, CLEAN_TEXT, phase=phase, estimated_sec=(1 if index < 3 else 100))
            for index, phase in enumerate(phases)
        ),
        metadata={"characters": ["門客甲"]},
    )
    missing_phase = make_story(CLEAN_TEXT)
    out_of_order = StoryResult(
        title=f"{IDIOM}的故事",
        language="zh-TW",
        segments=tuple(
            StorySegment(index, CLEAN_TEXT, phase=phase)
            for index, phase in enumerate((phases[0], phases[2], phases[1], phases[3]))
        ),
        metadata={"characters": []},
    )

    assert validator.review(correctly_ordered, research)[0] is ReviewStatus.PASS
    for invalid in (missing_phase, out_of_order):
        status, reasons = validator.review(invalid, research)
        assert status is ReviewStatus.NEEDS_REVISION
        assert any("四個階段" in reason for reason in reasons)
    assert IdiomStoryValidator().review(missing_phase, research)[0] is ReviewStatus.PASS


def test_bedtime_validator_still_rejects_the_relaxed_idiom_payload() -> None:
    """The same payload stays invalid for bedtime stories (no phase/pacing)."""
    payload = idiom_payload(characters=["門客甲", "門客乙"])

    story = IdiomStoryValidator().parse(payload)

    assert [segment.phase for segment in story.segments] == [None]
    with pytest.raises(StoryValidationError):
        StoryValidator().parse(payload)


@pytest.mark.parametrize(
    "payload",
    [
        idiom_payload(extra="not allowed"),
        idiom_payload(
            segments=[
                {"index": 0, "text": CLEAN_TEXT},
                {"index": 2, "text": CLEAN_TEXT},
            ]
        ),
        idiom_payload(segments=[{"index": 0, "text": "   "}]),
        idiom_payload(characters=[f"人物{i}" for i in range(13)]),
    ],
    ids=["unknown-field", "non-contiguous-index", "empty-text", "thirteen-characters"],
)
def test_parse_rejects_malformed_idiom_json_with_localized_message(payload: dict[str, object]) -> None:
    with pytest.raises(StoryValidationError) as excinfo:
        IdiomStoryValidator().parse(payload)

    assert "成語故事格式不符合規格" in str(excinfo.value)


@pytest.mark.parametrize(
    ("text", "needle"),
    [
        ("門客一怒之下殺死了那條蛇。", "殺死"),
        ("这个故事告訴我們做事要小心。", "simplified"),
        ("請先把故事存到屏幕再上傳視頻。", "屏幕"),
    ],
    ids=["unsafe", "simplified", "non-taiwan"],
)
def test_quality_gate_rejects_unsafe_simplified_and_non_tw_wording(text: str, needle: str) -> None:
    with pytest.raises(StoryQualityError) as excinfo:
        IdiomStoryValidator().validate(make_story(text))

    assert needle in "；".join(excinfo.value.reasons)


@pytest.mark.parametrize("marker", ["https://", "分鏡", "畫面描述", "【旁白】", "來源網址"])
def test_narration_leaks_are_quality_errors_and_never_reach_tts(marker: str) -> None:
    """Production notes, URLs and labels must be rejected before synthesis."""
    story = make_story(f"{CLEAN_TEXT}{marker}")

    with pytest.raises(StoryQualityError) as excinfo:
        IdiomStoryValidator().validate(story)

    assert any("narration" in reason for reason in excinfo.value.reasons)


def test_idiom_prompt_carries_research_and_soft_length_guidance() -> None:
    research = make_research(ResearchVerificationStatus.PARTIAL)
    request = StoryRequest(
        IDIOM,
        duration_min=15,
        prompt_version="v2",
        story_kind=StoryKind.IDIOM,
        research=research,
    )

    prompt = idiom_story_generation_prompt(request)
    target, lower, upper = LEGACY_PACING_POLICY.generation_targets(15, 1.0)

    assert (target, lower, upper) == (2700, 2295, 3105)
    assert f"目標字數：約 {target} 字" in prompt
    assert str(lower) in prompt and str(upper) in prompt
    assert IDIOM in prompt
    assert research.source_title in prompt
    assert research.core_event in prompt
    assert research.moral in prompt
    assert IMMUTABLE_FACT in prompt
    assert SOURCE.locator in prompt
    assert "本資料未完全查證" in prompt
    assert "原創睡前故事寫作助手" not in prompt
    assert '"minItems": 2' not in prompt


def test_new_prompt_version_idiom_uses_250_bounds_and_the_v2_prompt_file() -> None:
    """New idiom work gets the unified 250 baseline without losing fact priority."""
    research = make_research(ResearchVerificationStatus.VERIFIED)
    request = StoryRequest(
        IDIOM,
        duration_min=15,
        prompt_version="v3",
        story_kind=StoryKind.IDIOM,
        research=research,
    )

    prompt = idiom_story_generation_prompt(request)
    target, lower, upper = NEW_WORK_PACING_POLICY.generation_targets(15, 1.0)

    assert (target, lower, upper) == (3750, 3187, 4313)
    assert f"目標字數：約 {target} 字" in prompt
    assert f"建議範圍 {lower}–{upper} 字（含上下界）" in prompt
    assert "史實忠實度高於一切" in prompt
    assert "並非驗收條件" in prompt
    assert research.immutable_facts[0] in prompt
    legacy_target, _, _ = LEGACY_PACING_POLICY.generation_targets(15, 1.0)
    assert f"目標字數：約 {legacy_target} 字" not in prompt


@pytest.mark.parametrize("legacy_version", ["v1", "v2", "idiom-v1"])
def test_every_legacy_idiom_version_keeps_the_180_prompt_and_baseline(legacy_version: str) -> None:
    """Saved legacy idiom drafts must keep their original prompt text and 180 target."""
    request = StoryRequest(
        IDIOM,
        duration_min=15,
        prompt_version=legacy_version,
        story_kind=StoryKind.IDIOM,
        research=make_research(ResearchVerificationStatus.VERIFIED),
    )

    prompt = idiom_story_generation_prompt(request)
    target, lower, upper = LEGACY_PACING_POLICY.generation_targets(15, 1.0)

    assert f"目標字數：約 {target} 字；建議範圍 {lower}–{upper} 字（含上下界）" in prompt
    assert "字數只是軟性指引" in prompt
    assert "並非驗收條件" not in prompt


def test_idiom_prompt_warns_for_unverified_research_and_skips_caution_when_verified() -> None:
    verified_prompt = idiom_story_generation_prompt(
        StoryRequest(IDIOM, story_kind=StoryKind.IDIOM, research=make_research(ResearchVerificationStatus.VERIFIED))
    )
    unverified_prompt = idiom_story_generation_prompt(
        StoryRequest(IDIOM, story_kind=StoryKind.IDIOM, research=make_research(ResearchVerificationStatus.UNVERIFIED))
    )

    assert "本資料未完全查證" not in verified_prompt
    assert "本資料未完全查證" in unverified_prompt


def test_length_is_advisory_for_validation_and_review() -> None:
    """Both a far-too-short and a far-too-long story still pass a clean review."""
    verified = make_research(ResearchVerificationStatus.VERIFIED)
    validator = IdiomStoryValidator()

    short_story = make_story(CLEAN_TEXT)
    long_story = make_story(CLEAN_TEXT * 200)

    for story in (short_story, long_story):
        validator.validate(story)
        status, reasons = validator.review(story, verified)
        assert status is ReviewStatus.PASS
        assert reasons == ()


def test_review_status_matrix_follows_verification_status() -> None:
    validator = IdiomStoryValidator()
    clean = make_story(CLEAN_TEXT)

    pass_status, pass_reasons = validator.review(clean, make_research(ResearchVerificationStatus.VERIFIED))
    assert pass_status is ReviewStatus.PASS
    assert pass_reasons == ()

    partial_status, partial_reasons = validator.review(clean, make_research(ResearchVerificationStatus.PARTIAL))
    assert partial_status is ReviewStatus.UNVERIFIED
    assert partial_reasons

    unverified_status, unverified_reasons = validator.review(
        clean, make_research(ResearchVerificationStatus.UNVERIFIED)
    )
    assert unverified_status is ReviewStatus.UNVERIFIED
    assert unverified_reasons

    missing_character = validator.review(
        clean, make_research(ResearchVerificationStatus.VERIFIED, people=("公孫儀",))
    )
    assert missing_character[0] is ReviewStatus.NEEDS_REVISION
    assert missing_character[1]

    missing_idiom_story = make_story(
        "楚國門客比賽畫蛇，先畫完的人又添上腳，結果反而失去原本的酒。",
        title="比賽畫蛇的故事",
    )
    missing_idiom = validator.review(missing_idiom_story, make_research(ResearchVerificationStatus.VERIFIED))
    assert missing_idiom[0] is ReviewStatus.NEEDS_REVISION
    assert missing_idiom[1]


@pytest.mark.parametrize(
    "research",
    [
        None,
        make_research(ResearchVerificationStatus.PARTIAL),
        make_research(ResearchVerificationStatus.UNVERIFIED),
    ],
    ids=["no-research", "partial", "unverified"],
)
def test_unverified_research_is_never_reported_as_pass(research: IdiomResearch | None) -> None:
    status, reasons = IdiomStoryValidator().review(make_story(CLEAN_TEXT), research)

    assert status is not ReviewStatus.PASS
    assert status is ReviewStatus.UNVERIFIED
    assert reasons


def test_parse_keeps_optional_phase_and_estimate_when_the_model_supplies_them() -> None:
    payload = idiom_payload(
        segments=[
            {
                "index": 0,
                "text": CLEAN_TEXT,
                "phase": StoryPhase.OPENING.value,
                "estimated_sec": 42,
            }
        ]
    )

    story = IdiomStoryValidator().parse(payload)

    assert story.segments[0].phase is StoryPhase.OPENING
    assert story.segments[0].estimated_sec == 42
