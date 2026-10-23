import pytest

from app.core.state import transition_job, transition_segment
from app.models import JobState, SegmentState


def test_job_state_machine_follows_approved_pipeline():
    state = JobState.CREATED
    for target in (
        JobState.GENERATING,
        JobState.VALIDATING,
        JobState.SEGMENTING,
        JobState.SYNTHESIZING,
        JobState.POSTPROCESSING,
        JobState.VERIFYING,
        JobState.COMPLETED,
    ):
        state = transition_job(state, target)
    assert state is JobState.COMPLETED
    with pytest.raises(ValueError):
        transition_job(JobState.COMPLETED, JobState.GENERATING)


def test_segment_state_machine_supports_retry_and_recovery():
    assert transition_segment(SegmentState.RUNNING, SegmentState.DONE) is SegmentState.DONE
    assert transition_segment(SegmentState.RUNNING, SegmentState.PENDING) is SegmentState.PENDING
    assert transition_segment(SegmentState.FAILED, SegmentState.RUNNING) is SegmentState.RUNNING
    with pytest.raises(ValueError):
        transition_segment(SegmentState.DONE, SegmentState.RUNNING)


def test_draft_ready_waits_for_explicit_synthesis():
    assert transition_job(JobState.CREATED, JobState.DRAFT_READY) is JobState.DRAFT_READY
    assert transition_job(JobState.VALIDATING, JobState.DRAFT_READY) is JobState.DRAFT_READY
    assert transition_job(JobState.DRAFT_READY, JobState.SEGMENTING) is JobState.SEGMENTING
    with pytest.raises(ValueError):
        transition_job(JobState.DRAFT_READY, JobState.COMPLETED)
