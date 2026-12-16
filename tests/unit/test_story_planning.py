"""Offline coverage for planning, structure review and local text checks.

Everything here is Fake/stub based: no network, no paid provider, no Azure.
"""

from __future__ import annotations

import json
from dataclasses import replace
from pathlib import Path

import pytest

from app.config.paths import DreamStoryPaths
from app.config.settings import AppSettings
from app.core.cache import CrossJobCache
from app.gui.job_runner import JobRunner
from app.llm.adapter import LLMGenerationService
from app.llm.fake import FakeLLMAdapter
from app.models import (
    BedtimeTemplate,
    IdiomResearch,
    JobManifest,
    JobRequest,
    JobState,
    NarrativeStyle,
    ProcessingMode,
    ResearchSource,
    ResearchVerificationStatus,
    ReviewStatus,
    SourceType,
    StoryKind,
    StoryPhase,
    StoryRequest,
    StoryResult,
    StorySegment,
    TopicType,
)
from app.story.planning import (
    GENERATION_FLOW_VERSION,
    StoryPlanError,
    local_text_reasons,
    max_remote_llm_calls,
    parse_story_plan,
    parse_structure_review,
    remote_call_breakdown,
)
from app.story.prompts import load_prompt
from app.story.validation import idiom_story_generation_prompt, story_generation_prompt


def bedtime_plan_payload(**overrides: object) -> dict[str, object]:
    payload: dict[str, object] = {
        "topic_type": "成語寓意",
        "interpretation": "借成語寓意編一則睡前小故事。",
        "must_preserve": ["點石成金的寓意"],
        "must_not_do": ["不寫驚嚇場面"],
        "bedtime_adaptation": "把貪心縮小成一個睡前小問題。",
        "bedtime_template": "小問題",
        "small_problem": "小狐狸撿到一顆會發光的石頭，捨不得放下。",
        "peak_position": 60,
        "resolution_position": 70,
        "refrain": "晚安，慢慢來。",
        "landing_image": "月光落在窗台上。",
        "sensory_dimming": "燈光變柔、聲音變小。",
        "bridge_note": "",
        "modern_usage_example": "",
    }
    payload.update(overrides)
    return payload


def verified_research() -> IdiomResearch:
    source = ResearchSource(
        title="教育部《成語典》：守株待兔",
        locator="https://dict.idioms.moe.edu.tw/",
        publisher="教育部",
        retrieved_via="fixture",
    )
    return IdiomResearch(
        idiom="守株待兔",
        meaning="不知變通，妄想不勞而獲。",
        source_title=source.title,
        core_event="農夫看見兔子撞樹而死，之後守在樹旁等兔子。",
        causality="農夫以為還會有兔子撞上來。",
        outcome="田地荒蕪，也沒有等到兔子。",
        moral="不能靠偶然的好運過日子。",
        sources=(source,),
        people=("農夫",),
        immutable_facts=("農夫守在樹旁等兔子。",),
        verification_status=ResearchVerificationStatus.VERIFIED,
    )


def make_runner(tmp_path: Path, fake: FakeLLMAdapter) -> JobRunner:
    output_dir = tmp_path / "out"
    paths = DreamStoryPaths(
        local_root=tmp_path / "local",
        jobs_dir=tmp_path / "local" / "data" / "jobs",
        story_cache_dir=tmp_path / "local" / "data" / "cache" / "story",
        tts_cache_dir=tmp_path / "local" / "data" / "cache" / "tts",
        default_output_dir=output_dir,
    )
    base = AppSettings()
    settings = replace(base, tts=replace(base.tts, provider="mock"), output_dir=str(output_dir))
    return JobRunner(paths, settings, story_service=LLMGenerationService(fake))


def test_parse_bedtime_plan_normalizes_labels_percents_and_guardrail() -> None:
    plan = parse_story_plan(
        json.dumps(bedtime_plan_payload(), ensure_ascii=False),
        story_kind=StoryKind.ORIGINAL,
        narrative_style=NarrativeStyle.BEDTIME,
    )
    assert plan.topic_type is TopicType.IDIOM_METAPHOR
    assert plan.bedtime_template is BedtimeTemplate.SMALL_PROBLEM
    assert plan.peak_position == 0.60
    assert plan.resolution_position == 0.70
    # The planner forgot the fiction guardrail; code appends it.
    assert any("虛構" in note and "不講成語出處" in note for note in plan.must_not_do)
    assert plan.bridge_note == "" and plan.modern_usage_example == ""


def test_parse_plan_rejects_unknown_missing_and_out_of_bound_fields() -> None:
    with pytest.raises(StoryPlanError):
        parse_story_plan(
            bedtime_plan_payload(extra="nope"),
            story_kind=StoryKind.ORIGINAL,
            narrative_style=NarrativeStyle.BEDTIME,
        )
    with pytest.raises(StoryPlanError):
        parse_story_plan(
            bedtime_plan_payload(refrain=""),
            story_kind=StoryKind.ORIGINAL,
            narrative_style=NarrativeStyle.BEDTIME,
        )
    with pytest.raises(StoryPlanError):
        parse_story_plan(
            bedtime_plan_payload(peak_position=0.9),
            story_kind=StoryKind.ORIGINAL,
            narrative_style=NarrativeStyle.BEDTIME,
        )


def test_standard_idiom_plan_strips_bedtime_and_derives_handling() -> None:
    payload = bedtime_plan_payload(
        bridge_note="從農夫守樹走到不知變通的寓意。",
        modern_usage_example="寫作業時提醒自己不能守株待兔，要主動練習。",
    )
    unverified = parse_story_plan(
        payload,
        story_kind=StoryKind.IDIOM,
        narrative_style=NarrativeStyle.STANDARD,
        research=None,
    )
    assert unverified.bedtime_template is None
    assert unverified.peak_position is None
    assert unverified.refrain == ""
    assert unverified.idiom_handling == "unverified_fictional_fallback"
    assert any("不是成語由來" in note for note in unverified.must_not_do)

    # Idiom bedtime is direct metaphor: research is ignored, bridge fields
    # are stripped and topic_type is forced, even if the planner filled them.
    verified = parse_story_plan(
        payload,
        story_kind=StoryKind.IDIOM,
        narrative_style=NarrativeStyle.BEDTIME,
        research=verified_research(),
    )
    assert verified.idiom_handling == "bedtime_metaphor"
    assert verified.topic_type is TopicType.IDIOM_METAPHOR
    assert verified.bridge_note == "" and verified.modern_usage_example == ""
    assert verified.bedtime_template is BedtimeTemplate.SMALL_PROBLEM

    with pytest.raises(StoryPlanError):
        parse_story_plan(
            bedtime_plan_payload(),
            story_kind=StoryKind.IDIOM,
            narrative_style=NarrativeStyle.STANDARD,
            research=verified_research(),
        )


def test_knowledge_and_memory_guardrails_are_appended() -> None:
    for topic_type, keyword in (("knowledge_question", "未查證"), ("personal_memory", "不補造")):
        plan = parse_story_plan(
            bedtime_plan_payload(topic_type=topic_type),
            story_kind=StoryKind.ORIGINAL,
            narrative_style=NarrativeStyle.BEDTIME,
        )
        assert any(keyword in note for note in plan.must_not_do)


def test_local_text_checks_flag_repeats_and_long_sentences_but_not_refrain() -> None:
    refrain = "晚安，慢慢來。"
    long_sentence = "小鹿" + "沿著安靜的溪流慢慢走" * 9 + "。"
    story = StoryResult(
        title="測試",
        language="zh-TW",
        segments=(
            StorySegment(0, f"{refrain}小熊看著星星，覺得很安心。{refrain}", StoryPhase.OPENING),
            StorySegment(1, "小熊看著星星，覺得很安心。", StoryPhase.EXPLORATION),
            StorySegment(2, long_sentence, StoryPhase.WINDING_DOWN),
            StorySegment(3, "大家回到家裡，準備休息。", StoryPhase.ENDING),
        ),
        metadata={"characters": ["小鹿", "小熊"]},
    )
    reasons = local_text_reasons(story, refrain=refrain)
    assert any("重複" in reason for reason in reasons)
    assert any("單句過長" in reason for reason in reasons)
    assert not any("晚安慢慢來" in reason for reason in reasons)


def test_structure_review_parse_and_call_counts() -> None:
    assert parse_structure_review('{"status":"PASS","reasons":[]}') == (True, ())
    passed, reasons = parse_structure_review({"status": "NEEDS_REVISION", "reasons": []})
    assert not passed and reasons
    with pytest.raises(StoryPlanError):
        parse_structure_review('{"status":"UNVERIFIED","reasons":[]}')
    assert max_remote_llm_calls(StoryKind.ORIGINAL) == 7
    assert max_remote_llm_calls(StoryKind.IDIOM) == 8
    assert max_remote_llm_calls(StoryKind.IDIOM, NarrativeStyle.BEDTIME) == 7
    assert "成語查證 1 次" in remote_call_breakdown(StoryKind.IDIOM)
    assert "查證" not in remote_call_breakdown(StoryKind.IDIOM, NarrativeStyle.BEDTIME)


def test_manifest_plan_roundtrip_and_legacy_compat() -> None:
    plan = parse_story_plan(
        bedtime_plan_payload(),
        story_kind=StoryKind.ORIGINAL,
        narrative_style=NarrativeStyle.BEDTIME,
    )
    manifest = JobManifest(plan=plan)
    restored = JobManifest.from_dict(manifest.to_dict())
    assert restored.plan == plan

    legacy = manifest.to_dict()
    legacy.pop("plan")
    assert JobManifest.from_dict(legacy).plan is None


def test_cache_key_carries_flow_and_plan_only_when_present() -> None:
    request = JobRequest(SourceType.PROMPT, ProcessingMode.GENERATE, "星星旅行", duration_min=1)
    legacy_key = CrossJobCache.story_key(request)
    assert CrossJobCache.story_key(
        request, generation_flow_version=None, plan_digest=None
    ) == legacy_key
    planned_key = CrossJobCache.story_key(
        request,
        generation_flow_version=GENERATION_FLOW_VERSION,
        plan_digest="a" * 64,
    )
    assert planned_key != legacy_key
    assert planned_key != CrossJobCache.story_key(
        request,
        generation_flow_version=GENERATION_FLOW_VERSION,
        plan_digest="b" * 64,
    )


def test_writing_prompts_include_plan_and_revision_notes() -> None:
    plan = parse_story_plan(
        bedtime_plan_payload(),
        story_kind=StoryKind.ORIGINAL,
        narrative_style=NarrativeStyle.BEDTIME,
    )
    prompt = story_generation_prompt(
        StoryRequest("點石成金", plan=plan, revision_notes=("降落段太吵，請安靜收尾。",))
    )
    assert "依規劃寫作" in prompt
    assert "小問題" in prompt or "small_problem" in prompt
    assert "降落段太吵" in prompt
    # Pacing identity is untouched by planning.
    assert 'prompt_version="v3"' not in prompt

    idiom_plan = parse_story_plan(
        bedtime_plan_payload(
            bridge_note="從農夫守樹走到不知變通的寓意。",
            modern_usage_example="寫作業時提醒自己不能守株待兔。",
        ),
        story_kind=StoryKind.IDIOM,
        narrative_style=NarrativeStyle.BEDTIME,
        research=verified_research(),
    )
    idiom_prompt = idiom_story_generation_prompt(
        StoryRequest(
            "守株待兔",
            story_kind=StoryKind.IDIOM,
            narrative_style=NarrativeStyle.BEDTIME,
            research=verified_research(),
            plan=idiom_plan,
        )
    )
    assert "直接寓意" in idiom_prompt
    assert "【研究資料" not in idiom_prompt
    assert "寓意橋接：" not in idiom_prompt
    for name in ("story_plan_v1.txt", "story_writing_v1.txt", "story_structure_review_v1.txt"):
        assert load_prompt(name)


def test_original_flow_plans_writes_reviews_and_saves_snapshot(tmp_path: Path) -> None:
    fake = FakeLLMAdapter()
    runner = make_runner(tmp_path, fake)
    events: list[dict[str, object]] = []
    outcome = runner.generate_draft(
        JobRequest(SourceType.PROMPT, ProcessingMode.GENERATE, "點石成金", duration_min=1),
        progress=events.append,
    )
    manifest = runner.jobs.load(outcome.job_id)
    assert outcome.state is JobState.DRAFT_READY
    assert manifest.plan is not None
    assert manifest.review_status is ReviewStatus.PASS
    assert len(fake.plan_calls) == 1
    assert len(fake.calls) == 1
    assert len(fake.structure_review_calls) == 1
    assert fake.calls[0][0].plan == manifest.plan
    messages = [str(event["message"]) for event in events]
    assert messages.index("判讀主題並規劃故事架構") < messages.index("寫作故事草稿")
    assert messages.index("寫作故事草稿") < messages.index("架構審查故事草稿")


class SequencedReviewFake(FakeLLMAdapter):
    """Structure review fails once, then passes, to observe one revision."""

    def __init__(self) -> None:
        super().__init__()
        self._reviews = [
            {"status": "NEEDS_REVISION", "reasons": ["降落段太吵，請安靜收尾。"]},
            {"status": "PASS", "reasons": []},
        ]

    def complete_json(self, system_prompt, user_prompt, *, authorization=None, cancel_event=None):  # noqa: ANN001
        if "架構審查員" in system_prompt and self._reviews:
            self.structure_review_response = self._reviews.pop(0)
        return super().complete_json(
            system_prompt, user_prompt,
            authorization=authorization, cancel_event=cancel_event,
        )


def test_revision_loop_feeds_reasons_and_stops_at_pass(tmp_path: Path) -> None:
    fake = SequencedReviewFake()
    runner = make_runner(tmp_path, fake)
    outcome = runner.generate_draft(
        JobRequest(SourceType.PROMPT, ProcessingMode.GENERATE, "星星旅行", duration_min=1)
    )
    manifest = runner.jobs.load(outcome.job_id)
    assert manifest.review_status is ReviewStatus.PASS
    assert len(fake.calls) == 2
    assert len(fake.structure_review_calls) == 2
    assert fake.calls[1][0].revision_notes == ("降落段太吵，請安靜收尾。",)


def test_revision_loop_is_bounded_at_two_rounds(tmp_path: Path) -> None:
    fake = FakeLLMAdapter(
        structure_review_response={"status": "NEEDS_REVISION", "reasons": ["能量沒有往下走。"]}
    )
    runner = make_runner(tmp_path, fake)
    outcome = runner.generate_draft(
        JobRequest(SourceType.PROMPT, ProcessingMode.GENERATE, "星星旅行", duration_min=1)
    )
    manifest = runner.jobs.load(outcome.job_id)
    assert manifest.review_status is ReviewStatus.NEEDS_REVISION
    assert any("已達自動修正上限" in reason for reason in manifest.review_reasons)
    assert len(fake.plan_calls) == 1
    assert len(fake.calls) == 3
    assert len(fake.structure_review_calls) == 3
    assert manifest.story is not None  # Draft is kept for manual judgement.


def test_idiom_bedtime_skips_research_and_can_pass(tmp_path: Path) -> None:
    fake = FakeLLMAdapter()
    runner = make_runner(tmp_path, fake)
    outcome = runner.generate_draft(
        JobRequest(
            SourceType.PROMPT, ProcessingMode.GENERATE, "守株待兔",
            duration_min=1, story_kind=StoryKind.IDIOM,
            narrative_style=NarrativeStyle.BEDTIME,
        )
    )
    manifest = runner.jobs.load(outcome.job_id)
    assert manifest.plan is not None
    assert manifest.plan.idiom_handling == "bedtime_metaphor"
    assert manifest.research is None
    assert fake.research_calls == []
    assert manifest.review_status is ReviewStatus.PASS
    assert len(fake.calls) == 1
    assert len(fake.structure_review_calls) == 1


def test_local_text_checks_flag_de_density_but_not_normal_text() -> None:
    filler = "溫暖的燈光照著小小的房間，慢慢的風吹著輕輕的窗簾，孩子的眼睛亮亮的。" * 12
    story = StoryResult(
        title="測試", language="zh-TW",
        segments=(StorySegment(0, filler, StoryPhase.OPENING),),
        metadata={"characters": []},
    )
    reasons = local_text_reasons(story)
    assert any("密度過高" in reason for reason in reasons)
    assert any("單句「的」過多" in reason for reason in reasons)

    normal = StoryResult(
        title="測試", language="zh-TW",
        segments=(StorySegment(0, "小安走進中庭，看見長椅下有一個布包。她撿起來，走到管理室交給阿姨。" * 6, StoryPhase.OPENING),),
        metadata={"characters": []},
    )
    assert not any("的" in reason for reason in local_text_reasons(normal))


def test_plan_music_cue_parsed_clamped_and_legacy_default() -> None:
    plan = parse_story_plan(
        bedtime_plan_payload(music={
            "mood": "寧靜", "texture": "海浪呼吸", "tempo_bpm": 99,
            "brightness": 2, "melody_density": -1,
            "phase_intensity": [0.5, 0.9, 0.4, 0.1],
        }),
        story_kind=StoryKind.ORIGINAL,
        narrative_style=NarrativeStyle.BEDTIME,
    )
    assert plan.music.mood.value == "calm"
    assert plan.music.texture.value == "ocean_breath"
    assert plan.music.tempo_bpm == 52.0
    assert plan.music.brightness == 1.0
    assert plan.music.melody_density == 0.0
    assert plan.music.phase_intensity == (0.5, 0.9, 0.4, 0.1)
    assert plan.music.source == "plan"
    # Missing or malformed music never fails the plan; it falls back.
    legacy = parse_story_plan(
        bedtime_plan_payload(), story_kind=StoryKind.ORIGINAL, narrative_style=NarrativeStyle.BEDTIME
    )
    assert legacy.music.source == "default"
    junk = parse_story_plan(
        bedtime_plan_payload(music="junk"), story_kind=StoryKind.ORIGINAL, narrative_style=NarrativeStyle.BEDTIME
    )
    assert junk.music.source == "default"
    # Plan snapshot round-trips through the manifest contract.
    from app.models import StoryPlan

    assert StoryPlan.from_dict(plan.to_dict()).music == plan.music
    assert StoryPlan.from_dict(legacy.to_dict()).music == legacy.music


def test_bedtime_opening_premise_prompts_have_no_meta_disclaimer() -> None:
    assert GENERATION_FLOW_VERSION == "plan-review-v4"
    for name in (
        "story_plan_v1.txt",
        "story_writing_v1.txt",
        "story_structure_review_v1.txt",
        "idiom_bedtime_story_v1.txt",
    ):
        prompt = load_prompt(name)
        assert "故事前提" in prompt, name
        assert "開頭輕輕標明" not in prompt, name
        assert "標明是編的故事" not in prompt, name
        assert "標明虛構" not in prompt, name
    writing = load_prompt("story_writing_v1.txt")
    assert "河邊住著一隻小水獺" in writing
    assert "不要一開頭就跳進動作事件" in writing
    review = load_prompt("story_structure_review_v1.txt")
    assert "meta 免責" in review and "借一句老話" in review
    # Standard idiom unverified disclaimer stays (honesty guardrail).
    assert "明說這是編的故事" in writing


def test_local_opening_meta_check_triggers_only_at_opening() -> None:
    bad = StoryResult(
        title="測試", language="zh-TW",
        segments=(StorySegment(
            0,
            "這是一個編出來的小故事。它不說哪句成語的來歷，只借一句老話，講一段河上發生的小事。",
            StoryPhase.OPENING,
        ),),
        metadata={"characters": []},
    )
    reasons = local_text_reasons(bad, check_opening_meta=True)
    assert any("meta" in reason and "故事前提" in reason for reason in reasons)
    # Same phrases later in the story, or without the flag, do not trigger.
    later = StoryResult(
        title="測試", language="zh-TW",
        segments=(
            StorySegment(0, "河邊住著一隻小水獺，每天傍晚都去渡口等船。" * 8, StoryPhase.OPENING),
            StorySegment(1, "奶奶笑著說，這句成語的意思是做事要專心。", StoryPhase.EXPLORATION),
        ),
        metadata={"characters": []},
    )
    assert not any("meta" in r for r in local_text_reasons(later, check_opening_meta=True))
    assert not any("meta" in r for r in local_text_reasons(bad))
    premise = StoryResult(
        title="測試", language="zh-TW",
        segments=(StorySegment(
            0, "河邊住著一隻小水獺，每天傍晚都去渡口等船。今晚船遲到了。", StoryPhase.OPENING
        ),),
        metadata={"characters": []},
    )
    assert not any("meta" in r for r in local_text_reasons(premise, check_opening_meta=True))


def test_fake_idiom_bedtime_opening_is_premise_without_meta() -> None:
    story = FakeLLMAdapter().generate(
        StoryRequest("拾金不昧", story_kind=StoryKind.IDIOM, narrative_style=NarrativeStyle.BEDTIME)
    )
    opening = story.segments[0].text
    assert "編" not in opening and "成語" not in opening
    assert "拾金不昧" in story.segments[-1].text


def test_idiom_metaphor_guardrail_requires_premise_not_meta() -> None:
    plan = parse_story_plan(
        bedtime_plan_payload(topic_type="idiom_metaphor"),
        story_kind=StoryKind.ORIGINAL,
        narrative_style=NarrativeStyle.BEDTIME,
    )
    assert any("故事前提" in note and "meta" in note for note in plan.must_not_do)
    assert not any("標明是編的故事" in note for note in plan.must_not_do)
