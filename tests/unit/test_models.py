from datetime import datetime, timezone

import json

import pytest

from app.models import (
    ContractError,
    LLMAttemptDiagnostic,
    LLMDiagnostics,
    JobManifest,
    NarrativeStyle,
    PronunciationAnalysisChunk,
    PronunciationCandidate,
    PronunciationCandidateState,
    PronunciationOverride,
    PronunciationOverrideSource,
    canonical_pronunciation_digest,
    JobRequest,
    ProcessingMode,
    SegmentRecord,
    SegmentState,
    SourceType,
    StoryPhase,
    StoryRequest,
    StoryResult,
    StorySegment,
)

from app.tts.duration import NEW_WORK_PROMPT_VERSION


def test_topic_length_boundaries():
    assert StoryRequest("a").topic == "a"
    assert len(StoryRequest("x" * 100).topic) == 100
    for topic in ("", "  ", "x" * 101):
        with pytest.raises(ContractError):
            StoryRequest(topic)


def test_duration_and_tts_rate_contracts():
    for duration in (1, 10, 15, 20, 30, 180):
        assert StoryRequest("topic", duration_min=duration).duration_min == duration
        assert JobRequest(SourceType.PROMPT, ProcessingMode.GENERATE, "topic", duration_min=duration).duration_min == duration
    for invalid_duration in (0, -1, 1.5, True):
        with pytest.raises(ContractError):
            StoryRequest("topic", duration_min=invalid_duration)
        with pytest.raises(ContractError):
            JobRequest(SourceType.PROMPT, ProcessingMode.GENERATE, "topic", duration_min=invalid_duration)
    for rate in (0.8, 0.9, 1.0):
        JobRequest(SourceType.PROMPT, ProcessingMode.GENERATE, "topic", rate=rate)
    for rate in (0.79, 1.01):
        with pytest.raises(ContractError):
            JobRequest(SourceType.PROMPT, ProcessingMode.GENERATE, "topic", rate=rate)


def test_story_request_rate_and_new_prompt_defaults_are_compatible() -> None:
    """Keep new generation defaults while accepting the selected TTS rate."""
    story_request = StoryRequest("topic")
    assert story_request.rate == 1.0
    assert story_request.prompt_version == NEW_WORK_PROMPT_VERSION
    assert JobRequest(SourceType.PROMPT, ProcessingMode.GENERATE, "topic").prompt_version == NEW_WORK_PROMPT_VERSION
    # app/models.py cannot import the pacing module (app/tts/__init__.py imports
    # app.models), so its local literal must stay in sync with this contract.
    from app.models import _NEW_WORK_PROMPT_VERSION

    assert _NEW_WORK_PROMPT_VERSION == NEW_WORK_PROMPT_VERSION == "v3"
    for rate in (0.8, 0.9, 1.0):
        assert StoryRequest("topic", rate=rate).rate == rate
    for rate in (0.79, 1.01, True):
        with pytest.raises(ContractError):
            StoryRequest("topic", rate=rate)


def test_missing_legacy_manifest_prompt_version_defaults_to_v1() -> None:
    """Load pre-versioned manifests with the legacy story prompt version."""
    manifest = JobManifest(request=JobRequest(SourceType.PROMPT, ProcessingMode.GENERATE, "topic"))
    legacy = manifest.to_dict()
    legacy["request"].pop("prompt_version")
    restored = JobManifest.from_dict(legacy)
    assert restored.request.prompt_version == "v1"


def test_import_rights_confirmation_is_required_at_submission():
    request = JobRequest(SourceType.PASTE, ProcessingMode.DIRECT, "story")
    with pytest.raises(ContractError):
        request.validate_ready_for_processing()
    confirmed = JobRequest(
        SourceType.PASTE, ProcessingMode.DIRECT, "story", rights_confirmed=True
    )
    confirmed.validate_ready_for_processing()


def test_generated_story_phase_contract_and_contiguous_indexes():
    story = StoryResult(
        title="小狐狸",
        language="zh-TW",
        segments=(
            StorySegment(0, "開場", StoryPhase.OPENING, 20),
            StorySegment(1, "探索", StoryPhase.EXPLORATION, 40),
            StorySegment(2, "收束", StoryPhase.WINDING_DOWN, 25),
            StorySegment(3, "結尾", StoryPhase.ENDING, 15),
        ),
    )
    story.validate_generated_phases()
    with pytest.raises(ContractError):
        StoryResult("bad", "zh-TW", (StorySegment(1, "gap"),))
    with pytest.raises(ContractError):
        StoryResult("bad", "zh-TW", (StorySegment(0, "ending", StoryPhase.ENDING),)).validate_generated_phases()


def test_manifest_round_trip_is_versioned_and_timezone_aware():
    now = datetime(2026, 10, 22, tzinfo=timezone.utc)
    request = JobRequest(SourceType.PROMPT, ProcessingMode.GENERATE, "星空")
    manifest = JobManifest(
        request=request,
        created_at=now,
        updated_at=now,
        segments=(SegmentRecord(0, SegmentState.PENDING, text_hash="abc"),),
    )
    restored = JobManifest.from_dict(manifest.to_dict())
    assert restored.job_id == manifest.job_id
    assert restored.schema_version == 2
    assert restored.created_at == now
    assert restored.segments[0].state is SegmentState.PENDING


def test_optional_llm_diagnostics_round_trip_and_old_manifest_compatibility():
    diagnostic = LLMDiagnostics(
        request_id="12345678-1234-5678-1234-567812345678",
        model="deepseek-v4.1-flash",
        elapsed_ms=1250,
        attempts=(LLMAttemptDiagnostic(1, 1250, "AUTH_FAILED", 401, "invalid_api_key"),),
        provider_request_id="provider-req-1",
    )
    manifest = JobManifest(llm_diagnostics=diagnostic)
    restored = JobManifest.from_dict(manifest.to_dict())
    assert restored.llm_diagnostics == diagnostic
    legacy = manifest.to_dict()
    legacy.pop("llm_diagnostics")
    assert JobManifest.from_dict(legacy).llm_diagnostics is None
    for invalid in ("key=value", "topic story text", "line\nbreak"):
        with pytest.raises(ContractError):
            LLMAttemptDiagnostic(1, 1, "ERROR", provider_error_code=invalid)
    with pytest.raises(ContractError):
        LLMDiagnostics(
            request_id=diagnostic.request_id,
            model="topic text that should not be persisted",
            elapsed_ms=1,
            attempts=(LLMAttemptDiagnostic(1, 1, "ERROR"),),
        )


def test_import_manifest_omits_duplicate_story_text():
    request = JobRequest(
        SourceType.PASTE,
        ProcessingMode.DIRECT,
        "a private story",
        rights_confirmed=True,
    )
    manifest = JobManifest(request=request)
    assert "content" not in manifest.to_dict()["request"]
    assert manifest.to_dict()["request"]["rights_confirmed"] is True


def test_v1_manifest_migrates_to_empty_pronunciation_contract():
    manifest = JobManifest(request=JobRequest(SourceType.PROMPT, ProcessingMode.GENERATE, "topic"))
    legacy = manifest.to_dict()
    legacy["schema_version"] = 1
    for key in (
        "source_text_sha256", "pronunciation_candidates", "pronunciation_overrides",
        "pronunciation_chunks", "parent_job_id", "revision_number",
    ):
        legacy.pop(key)
    restored = JobManifest.from_dict(legacy)
    assert restored.schema_version == 2
    assert restored.pronunciation_overrides == ()
    assert restored.parent_job_id is None
    assert restored.revision_number == 0


def test_pronunciation_contract_uses_codepoint_ranges_and_bopomofo_only():
    digest = "a" * 64
    text = "😀銀行行員"
    override = PronunciationOverride(
        start=1,
        end=3,
        matched_text="銀行",
        reading_bopomofo="ㄧㄣˊ ㄏㄤˊ",
        source_text_sha256=digest,
        source=PronunciationOverrideSource.MANUAL,
    )
    from app.models import TTSRequest

    request = TTSRequest(text=text, pronunciation_overrides=(override,))
    assert request.pronunciation_overrides == (override,)
    with pytest.raises(ContractError, match="does not match"):
        TTSRequest(text="😀行員銀行", pronunciation_overrides=(override,))
    with pytest.raises(ContractError, match="Bopomofo"):
        PronunciationOverride(1, 2, "行", "<phoneme>", digest)


def test_analysis_chunk_and_candidate_ranges_are_verified_contracts():
    digest = "b" * 64
    chunk = PronunciationAnalysisChunk("chunk-0", "😀銀行", 0, 3, 1, 3)
    candidate = PronunciationCandidate(
        quote="銀行",
        target_character="行",
        reading_bopomofo="ㄏㄤˊ",
        reason="詞語中的讀音",
        chunk_id=chunk.chunk_id,
        source_text_sha256=digest,
        start=2,
        end=3,
        state=PronunciationCandidateState.LOCATABLE,
    )
    assert chunk.context_end - chunk.context_start == len(chunk.text)
    assert candidate.start == 2
    with pytest.raises(ContractError, match="core range"):
        PronunciationAnalysisChunk("bad", "text", 0, 4, 3, 5)


def test_pronunciation_digest_is_ordered_canonically_and_empty_is_legacy_compatible():
    digest = "c" * 64
    first = PronunciationOverride(0, 1, "行", "ㄏㄤˊ", digest)
    second = PronunciationOverride(2, 3, "長", "ㄔㄤˊ", digest)
    inactive = PronunciationOverride(4, 5, "行", "ㄒㄧㄥˊ", digest, active=False)
    assert canonical_pronunciation_digest(()) is None
    assert canonical_pronunciation_digest((first, second)) == canonical_pronunciation_digest((second, first, inactive))
    assert canonical_pronunciation_digest((first,), "2") != canonical_pronunciation_digest((first,), "1")


def _idiom_research(**overrides):
    from app.models import IdiomResearch, ResearchSource, ResearchVerificationStatus

    source = ResearchSource(
        title="教育部《成語典》：畫蛇添足",
        locator="https://dict.idioms.moe.edu.tw/idiomView.jsp?ID=123",
        publisher="教育部",
        retrieved_via="fixture",
    )
    values = dict(
        idiom="畫蛇添足",
        meaning="多做無益，反而破壞原本的成果。",
        source_title=source.title,
        core_event="楚國門客比賽畫蛇，先畫完的人又替蛇添足。",
        causality="先畫完的人自認有餘裕，於是替蛇添足。",
        outcome="添足的蛇不成蛇，該門客失去原本的酒。",
        moral="做事應恰如其分，過度添加反而敗事。",
        sources=(source,),
        immutable_facts=("先畫完蛇的人又替蛇添足。",),
        verification_status=ResearchVerificationStatus.VERIFIED,
    )
    values.update(overrides)
    return IdiomResearch(**values)


def _idiom_manifest(**overrides):
    from app.models import JobManifest, StoryKind

    request = JobRequest(
        SourceType.PROMPT,
        ProcessingMode.GENERATE,
        "畫蛇添足",
        story_kind=StoryKind.IDIOM,
    )
    values = dict(request=request)
    values.update(overrides)
    return JobManifest(**values)


def test_idiom_story_kind_requires_prompt_generate_source():
    from app.models import StoryKind

    for source_type, mode in (
        (SourceType.PASTE, ProcessingMode.GENERATE),
        (SourceType.PROMPT, ProcessingMode.POLISH),
        (SourceType.TXT, ProcessingMode.DIRECT),
    ):
        with pytest.raises(ContractError, match="prompt/generate"):
            JobRequest(
                source_type,
                mode,
                "畫蛇添足",
                source_path=None,
                rights_confirmed=True,
                story_kind=StoryKind.IDIOM,
            )


def test_idiom_research_verified_requires_a_retrieved_source():
    from app.models import ResearchVerificationStatus

    with pytest.raises(ContractError, match="at least one retrieved source"):
        _idiom_research(sources=(), verification_status=ResearchVerificationStatus.VERIFIED)
    # PARTIAL/UNVERIFIED may legitimately carry no source.
    assert _idiom_research(sources=(), verification_status=ResearchVerificationStatus.UNVERIFIED).sources == ()


def test_story_request_rejects_research_on_an_original_story():
    from app.models import StoryKind

    research = _idiom_research()
    with pytest.raises(ContractError, match="only valid for idiom"):
        StoryRequest("畫蛇添足", story_kind=StoryKind.ORIGINAL, research=research)
    assert StoryRequest("畫蛇添足", story_kind=StoryKind.IDIOM, research=research).research is research


def test_manifest_round_trip_preserves_story_kind_research_and_review():
    from app.models import ReviewStatus, StoryKind, StoryResult, StorySegment

    research = _idiom_research()
    story = StoryResult(
        title="畫蛇添足的故事",
        language="zh-TW",
        segments=(StorySegment(0, "楚國門客比賽畫蛇，先畫完的人又替蛇添足。"),),
        metadata={"characters": []},
    )
    manifest = _idiom_manifest(
        story=story,
        research=research,
        review_status=ReviewStatus.UNVERIFIED,
        review_reasons=("研究資料僅部分查證。",),
    )

    legacy_json = manifest.to_dict()
    restored = JobManifest.from_dict(legacy_json)

    assert restored.request.story_kind is StoryKind.IDIOM
    assert restored.research == research
    assert restored.review_status is ReviewStatus.UNVERIFIED
    assert restored.review_reasons == ("研究資料僅部分查證。",)
    assert restored.to_dict() == legacy_json


def test_legacy_manifest_without_story_kind_loads_as_original():
    from app.models import StoryKind

    manifest = JobManifest(request=JobRequest(SourceType.PROMPT, ProcessingMode.GENERATE, "topic"))
    legacy = manifest.to_dict()
    legacy["request"].pop("story_kind")

    restored = JobManifest.from_dict(legacy)

    assert restored.request.story_kind is StoryKind.ORIGINAL
    assert restored.request.narrative_style is None
    assert restored.request.effective_narrative_style is NarrativeStyle.BEDTIME
    assert restored.research is None
    assert restored.storyboard is None
    assert restored.review_status is None
    assert restored.review_reasons == ()


def test_legacy_idiom_manifest_defaults_to_standard_narrative_style_without_migration():
    from app.models import StoryKind

    manifest = _idiom_manifest()
    legacy = manifest.to_dict()
    legacy["request"].pop("narrative_style", None)

    restored = JobManifest.from_dict(legacy)

    assert restored.request.story_kind is StoryKind.IDIOM
    assert restored.request.narrative_style is None
    assert restored.request.effective_narrative_style is NarrativeStyle.STANDARD
    assert restored.to_dict() == legacy


def test_explicit_narrative_style_is_validated_and_round_trips():
    request = JobRequest(
        SourceType.PROMPT,
        ProcessingMode.GENERATE,
        "畫蛇添足",
        story_kind="idiom",
        narrative_style=NarrativeStyle.BEDTIME,
    )
    restored = JobRequest.from_dict(request.to_manifest_dict())

    assert restored.narrative_style is NarrativeStyle.BEDTIME
    assert restored.effective_narrative_style is NarrativeStyle.BEDTIME
    with pytest.raises(ContractError, match="unsupported narrative style"):
        JobRequest(
            SourceType.PROMPT,
            ProcessingMode.GENERATE,
            "topic",
            narrative_style="dramatic",
        )
    with pytest.raises(ContractError, match="only valid for prompt/generate"):
        JobRequest(
            SourceType.PASTE,
            ProcessingMode.DIRECT,
            "story",
            rights_confirmed=True,
            narrative_style=NarrativeStyle.BEDTIME,
        )


def test_manifest_rejects_a_storyboard_bound_to_a_different_story():
    from app.models import StoryResult, StorySegment
    from app.story.storyboard import generate_storyboard

    story = StoryResult(
        title="畫蛇添足的故事",
        language="zh-TW",
        segments=(StorySegment(0, "楚國門客比賽畫蛇，先畫完的人又替蛇添足。"),),
    )
    board = generate_storyboard(story)
    edited_story = StoryResult(
        title=story.title,
        language="zh-TW",
        segments=(StorySegment(0, "楚國門客比賽畫蛇，後來大家各自回家。"),),
    )

    with pytest.raises(ContractError, match="storyboard does not match"):
        _idiom_manifest(story=edited_story, storyboard=board)

    manifest = _idiom_manifest(story=story, storyboard=board)
    assert JobManifest.from_dict(manifest.to_dict()).storyboard == board


def test_manifest_rejects_an_unknown_review_status():
    from app.models import ReviewStatus

    manifest = _idiom_manifest(review_status=ReviewStatus.PASS)
    tampered = manifest.to_dict()
    tampered["review_status"] = "APPROVED"

    with pytest.raises(ContractError, match="unsupported review status"):
        JobManifest.from_dict(tampered)


def test_manifest_rejects_research_on_a_non_idiom_job():
    research = _idiom_research()
    original_request = JobRequest(SourceType.PROMPT, ProcessingMode.GENERATE, "topic")

    with pytest.raises(ContractError, match="only valid for idiom"):
        JobManifest(request=original_request, research=research)


def test_story_request_previous_draft_is_runtime_only():
    """B1-AC5: the revision input is validated but never persisted."""
    draft = StoryResult(
        title="山谷夜航",
        language="zh-TW",
        segments=(StorySegment(0, "小鹿停下腳步。", StoryPhase.OPENING),),
    )
    request = StoryRequest("星星旅行", previous_draft=draft)
    assert request.previous_draft is draft
    assert StoryRequest("星星旅行").previous_draft is None

    with pytest.raises(ContractError, match="previous_draft"):
        StoryRequest("星星旅行", previous_draft={"title": "x"})  # type: ignore[arg-type]

    manifest = JobManifest(request=JobRequest(SourceType.PROMPT, ProcessingMode.GENERATE, "topic"))
    assert "previous_draft" not in json.dumps(manifest.to_dict(), ensure_ascii=False)
    assert JobManifest.from_dict(manifest.to_dict()).request == manifest.request
