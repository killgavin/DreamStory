from datetime import datetime, timezone

import pytest

from app.models import (
    ContractError,
    JobManifest,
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
    assert restored.schema_version == 1
    assert restored.created_at == now
    assert restored.segments[0].state is SegmentState.PENDING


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
