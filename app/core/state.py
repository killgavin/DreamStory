"""Approved job and segment state transition rules."""

from app.models import JobState, SegmentState

_ALLOWED = {
    JobState.CREATED: {
        JobState.GENERATING,
        JobState.DRAFT_READY,
        JobState.SEGMENTING,
        JobState.FAILED,
        JobState.CANCEL_REQUESTED,
    },
    JobState.GENERATING: {JobState.VALIDATING, JobState.FAILED, JobState.CANCEL_REQUESTED},
    JobState.VALIDATING: {JobState.DRAFT_READY, JobState.SEGMENTING, JobState.FAILED, JobState.CANCEL_REQUESTED},
    JobState.DRAFT_READY: {JobState.SEGMENTING, JobState.FAILED, JobState.CANCEL_REQUESTED},
    JobState.SEGMENTING: {JobState.SYNTHESIZING, JobState.FAILED, JobState.CANCEL_REQUESTED},
    JobState.SYNTHESIZING: {JobState.POSTPROCESSING, JobState.FAILED, JobState.CANCEL_REQUESTED},
    JobState.POSTPROCESSING: {JobState.VERIFYING, JobState.FAILED, JobState.CANCEL_REQUESTED},
    JobState.VERIFYING: {JobState.COMPLETED, JobState.FAILED, JobState.CANCEL_REQUESTED},
    JobState.CANCEL_REQUESTED: {JobState.CANCELLED, JobState.FAILED},
    JobState.FAILED: {JobState.GENERATING, JobState.SEGMENTING, JobState.SYNTHESIZING, JobState.CANCEL_REQUESTED},
    JobState.CANCELLED: {JobState.GENERATING, JobState.SEGMENTING, JobState.SYNTHESIZING},
    JobState.COMPLETED: set(),
}


def transition_job(current: JobState | str, target: JobState | str) -> JobState:
    current_state, target_state = JobState(current), JobState(target)
    if target_state not in _ALLOWED[current_state]:
        raise ValueError(f"invalid job transition: {current_state.value} -> {target_state.value}")
    return target_state


def transition_segment(current: SegmentState | str, target: SegmentState | str) -> SegmentState:
    current_state, target_state = SegmentState(current), SegmentState(target)
    allowed = {
        SegmentState.PENDING: {SegmentState.RUNNING},
        SegmentState.RUNNING: {SegmentState.DONE, SegmentState.FAILED, SegmentState.PENDING},
        SegmentState.FAILED: {SegmentState.PENDING, SegmentState.RUNNING},
        SegmentState.DONE: {SegmentState.PENDING},
    }
    if target_state not in allowed[current_state]:
        raise ValueError(f"invalid segment transition: {current_state.value} -> {target_state.value}")
    return target_state
