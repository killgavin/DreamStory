from datetime import datetime, timezone

import pytest

from app.models import (
    ContractError,
    LLMAttemptDiagnostic,
    LLMDiagnostics,
    JobManifest,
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
    assert story_request.prompt_version == "v2"
    assert JobRequest(SourceType.PROMPT, ProcessingMode.GENERATE, "topic").prompt_version == "v2"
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
