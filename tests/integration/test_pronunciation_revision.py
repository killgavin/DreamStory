import wave
from pathlib import Path
from dataclasses import replace

import pytest

from app.core.manifest import write_manifest
from app.core.pipeline import JobStore
from app.models import (
    JobRequest,
    JobState,
    ProcessingMode,
    PronunciationOverride,
    SegmentState,
    SourceType,
)


def _completed_imported_job(tmp_path, *, text="銀行行員長大", segment_chars=4):
    store = JobStore(tmp_path / "jobs", segment_chars=segment_chars, reserve_bytes=0)
    manifest = store.create_job(
        JobRequest(SourceType.PASTE, ProcessingMode.DIRECT, text, rights_confirmed=True)
    )
    job_directory = store.job_dir(manifest.job_id)
    for index in range(len(manifest.segments)):
        temporary = tmp_path / f"segment-{index}.tmp.wav"
        with wave.open(str(temporary), "wb") as output:
            output.setnchannels(1)
            output.setsampwidth(2)
            output.setframerate(8000)
            output.writeframes(b"\\x00\\x00" * 800)
        store.set_segment_state(manifest.job_id, index, SegmentState.RUNNING)
        final = job_directory / "segments" / f"{index:04d}.wav"
        store.commit_segment_artifact(manifest.job_id, index, temporary, final, cache_key=f"key-{index}")

    for state in (JobState.SEGMENTING, JobState.SYNTHESIZING, JobState.POSTPROCESSING, JobState.VERIFYING):
        store.transition(manifest.job_id, state)
    output_path = tmp_path / "original.mp3"
    output_path.write_bytes(b"fake-mp3")
    current = store.load(manifest.job_id)
    write_manifest(
        replace(
            current,
            output_path=str(output_path),
            duration_sec=1.0,
            tts_provider="mock",
        ),
        store.manifest_path(manifest.job_id),
    )
    store.transition(manifest.job_id, JobState.COMPLETED)
    return store, manifest.job_id


def test_revision_preview_reuses_only_unaffected_verified_segments(tmp_path):
    store, parent_id = _completed_imported_job(tmp_path)
    text, digest = store.pronunciation_snapshot(parent_id)
    override = PronunciationOverride(0, 2, "銀行", "ㄧㄣˊ ㄏㄤˊ", digest)
    parent_path = store.manifest_path(parent_id)
    parent_bytes = parent_path.read_bytes()
    parent_wavs = {
        item.index: Path(item.file_path).read_bytes()
        for item in store.load(parent_id).segments
    }

    plan = store.plan_pronunciation_revision(parent_id, (override,))
    assert plan.total_segments == 2
    assert plan.reused_segment_indices == (1,)
    assert plan.regenerate_segment_indices == (0,)
    assert plan.requires_full_regeneration is False
    assert plan.estimated_azure_calls == 0

    child = store.create_pronunciation_revision_job(parent_id, (override,), plan)
    assert child.parent_job_id == parent_id
    assert child.revision_number == 1
    assert child.state is JobState.SEGMENTING
    assert child.segments[0].state is SegmentState.PENDING
    assert child.segments[1].state is SegmentState.DONE
    assert Path(child.segments[1].file_path).parent == store.job_dir(child.job_id) / "segments"
    assert Path(child.segments[1].file_path).read_bytes() == parent_wavs[1]
    assert store.pronunciation_snapshot(child.job_id) == (text, digest)
    assert store.segment_overrides(child.job_id, 0)[0].start == 0
    assert store.manifest_path(parent_id).read_bytes() == parent_bytes
    assert {
        item.index: Path(item.file_path).read_bytes()
        for item in store.load(parent_id).segments
    } == parent_wavs
    assert tuple(item.job_id for item in store.list_revisions(parent_id)) == (child.job_id,)


def test_missing_unaffected_wav_requires_full_revision_plan(tmp_path):
    store, parent_id = _completed_imported_job(tmp_path)
    parent = store.load(parent_id)
    missing = parent.segments[1]
    Path(missing.file_path).unlink()
    Path(missing.file_path).with_suffix(".wav.sha256").unlink()
    _text, digest = store.pronunciation_snapshot(parent_id)
    override = PronunciationOverride(0, 2, "銀行", "ㄧㄣˊ ㄏㄤˊ", digest)

    plan = store.plan_pronunciation_revision(parent_id, (override,))
    assert plan.requires_full_regeneration is True
    assert plan.requires_resegmentation is False
    assert plan.reused_segment_indices == ()
    assert plan.regenerate_segment_indices == (0, 1)
    assert "unavailable" in plan.reason


def test_removing_parent_override_regenerates_its_segment_with_provider_default(tmp_path):
    """Removing a reading creates a child plan that cannot reuse the old phoneme WAV."""
    store, parent_id = _completed_imported_job(tmp_path)
    _text, digest = store.pronunciation_snapshot(parent_id)
    override = PronunciationOverride(0, 2, "銀行", "ㄧㄣˊ ㄏㄤˊ", digest)
    store.save_pronunciation_override(parent_id, override)

    plan = store.plan_pronunciation_revision(parent_id, ())
    assert plan.requires_full_regeneration is False
    assert plan.regenerate_segment_indices == (0,)
    assert plan.reused_segment_indices == (1,)

    child = store.create_pronunciation_revision_job(parent_id, (), plan)
    assert child.pronunciation_overrides == ()
    assert store.segment_overrides(child.job_id, 0) == ()
    assert store.load(parent_id).pronunciation_overrides == (override,)


def test_revision_rejects_unchanged_pronunciation_settings(tmp_path):
    """A child revision must represent an actual change from its parent settings."""
    store, parent_id = _completed_imported_job(tmp_path)
    _text, digest = store.pronunciation_snapshot(parent_id)
    override = PronunciationOverride(0, 2, "銀行", "ㄧㄣˊ ㄏㄤˊ", digest)
    store.save_pronunciation_override(parent_id, override)

    try:
        store.plan_pronunciation_revision(parent_id, (override,))
    except ValueError as exc:
        assert "does not change" in str(exc)
    else:
        raise AssertionError("revision accepted an unchanged pronunciation set")


def test_cross_segment_word_is_previewed_as_full_resegmented_revision(tmp_path):
    store, parent_id = _completed_imported_job(tmp_path)
    _text, digest = store.pronunciation_snapshot(parent_id)
    override = PronunciationOverride(3, 5, "員長", "ㄩㄢˊ ㄔㄤˊ", digest)

    plan = store.plan_pronunciation_revision(parent_id, (override,))
    assert plan.requires_full_regeneration is True
    assert plan.requires_resegmentation is True
    assert plan.reused_segment_indices == ()
    assert plan.total_segments == 1
    assert plan.regenerate_segment_indices == (0,)

    child = store.create_pronunciation_revision_job(parent_id, (override,), plan)
    assert len(child.segments) == 1
    assert child.segments[0].source_start == 0
    assert child.segments[0].source_end == 6
    assert store.segment_overrides(child.job_id, 0)[0].start == 3


def test_revision_rejects_parent_without_tts_provenance_and_does_not_mutate_it(tmp_path):
    store, parent_id = _completed_imported_job(tmp_path)
    parent = store.load(parent_id)
    write_manifest(replace(parent, tts_provider=None), store.manifest_path(parent_id))
    parent_bytes = store.manifest_path(parent_id).read_bytes()
    _text, digest = store.pronunciation_snapshot(parent_id)
    override = PronunciationOverride(0, 2, "銀行", "ㄧㄣˊ ㄏㄤˊ", digest)

    try:
        store.plan_pronunciation_revision(parent_id, (override,))
    except ValueError as exc:
        assert "provider" in str(exc)
    else:
        raise AssertionError("revision plan accepted a parent without provider provenance")
    assert store.manifest_path(parent_id).read_bytes() == parent_bytes


def test_revision_preparation_failure_marks_child_failed(tmp_path, monkeypatch):
    """A failure after the child manifest exists must persist FAILED, not mask it."""
    store, parent_id = _completed_imported_job(tmp_path)
    _text, digest = store.pronunciation_snapshot(parent_id)
    override = PronunciationOverride(0, 2, "銀行", "ㄧㄣˊ ㄏㄤˊ", digest)
    plan = store.plan_pronunciation_revision(parent_id, (override,))
    assert plan.reused_segment_indices == (1,)

    def fail_replace(_source, _target):
        raise OSError("simulated copy failure")

    monkeypatch.setattr("app.core.pipeline.replace_atomically", fail_replace)
    with pytest.raises(OSError, match="simulated copy failure"):
        store.create_pronunciation_revision_job(parent_id, (override,), plan)

    (child,) = store.list_revisions(parent_id)
    # Re-read through a fresh store: persisted state/detail, not memory.
    reloaded = JobStore(tmp_path / "jobs", segment_chars=4, reserve_bytes=0).load(child.job_id)
    assert reloaded.state is JobState.FAILED
    assert reloaded.error_code == "REVISION_PREPARATION_FAILED"
    assert "revision preparation failed" in (reloaded.error_detail or "")
