import json

import pytest

from app.imports.text_source import segment_text
from app.core.pipeline import JobStore, make_pronunciation_analysis_chunks
from app.models import (
    JobRequest,
    JobState,
    PronunciationAnalysisResult,
    PronunciationCandidate,
    PronunciationCandidateState,
    PronunciationChunkRecord,
    PronunciationChunkState,
    PronunciationOverride,
    ProcessingMode,
    SegmentState,
    SourceType,
    StoryPhase,
    StoryResult,
    StorySegment,
)


def imported_request(text, *, source_type=SourceType.PASTE, source_path=None, mode=ProcessingMode.DIRECT):
    return JobRequest(
        source_type, mode, text, source_path=source_path, rights_confirmed=True
    )


def test_manifest_references_immutable_source_and_does_not_contain_imported_text(tmp_path):
    private_story = "私密故事內容，不應複製到 manifest"
    store = JobStore(tmp_path / "jobs", segment_chars=8, reserve_bytes=0)
    manifest = store.create_job(imported_request(private_story))
    saved = store.load(manifest.job_id)
    raw = store.manifest_path(manifest.job_id).read_text(encoding="utf-8")
    assert saved.request.source_path
    assert saved.request.content == ""
    assert private_story not in raw
    assert store.restore_source(saved) == private_story
    from app.imports.text_source import persist_source

    with pytest.raises(ValueError, match="already exists"):
        persist_source("changed", source_dir := __import__("pathlib").Path(saved.request.source_path).parent)


def test_long_text_slices_are_contiguous_lossless_and_hash_checked(tmp_path):
    original = ("章節一。\n\n長篇故事，" * 15000)[:100_007]
    store = JobStore(tmp_path / "jobs", segment_chars=997, reserve_bytes=0)
    manifest = store.create_job(imported_request(original))
    restored = store.load(manifest.job_id)
    pieces = [store.get_segment(manifest.job_id, i) for i in range(len(restored.segments))]
    assert "".join(piece.text for piece in pieces) == original
    assert [piece.index for piece in pieces] == list(range(len(pieces)))
    assert all(len(item.text) <= 997 for item in pieces)
    assert restored.segments[0].source_start == 0
    assert restored.segments[-1].source_end == len(original)


def test_recovery_resets_running_and_invalid_done_segment_but_keeps_valid_file(tmp_path):
    store = JobStore(tmp_path / "jobs", segment_chars=5, reserve_bytes=0)
    manifest = store.create_job(imported_request("abcdefghijkl"))
    first_file = tmp_path / "first.wav"
    first_temp = tmp_path / "first.tmp"
    first_temp.write_bytes(b"wave-data")
    store.set_segment_state(manifest.job_id, 0, SegmentState.RUNNING)
    store.commit_segment_artifact(manifest.job_id, 0, first_temp, first_file, cache_key="segment-0")
    store.set_segment_state(manifest.job_id, 1, SegmentState.RUNNING)
    recovered = store.recover(manifest.job_id)
    assert recovered.segments[0].state is SegmentState.DONE
    assert recovered.segments[1].state is SegmentState.PENDING


def test_cache_key_changes_for_voice_and_text_hash_and_identity_is_hash_only(tmp_path):
    store = JobStore(tmp_path / "jobs", segment_chars=20, reserve_bytes=0)
    manifest = store.create_job(imported_request("故事原文"))
    first = store.segment_cache_key(manifest.job_id, 0, voice_id="voice-a", rate=0.9)
    changed_voice = store.segment_cache_key(manifest.job_id, 0, voice_id="voice-b", rate=0.9)
    assert first != changed_voice
    no_pronunciation = store.segment_cache_key(
        manifest.job_id, 0, voice_id="voice-a", rate=0.9, pronunciation_digest=None
    )
    same_pronunciation = store.segment_cache_key(
        manifest.job_id, 0, voice_id="voice-a", rate=0.9, pronunciation_digest=None
    )
    changed_pronunciation = store.segment_cache_key(
        manifest.job_id, 0, voice_id="voice-a", rate=0.9, pronunciation_digest="a" * 64
    )
    assert no_pronunciation == same_pronunciation
    assert no_pronunciation != changed_pronunciation
    identity = store.record_story_identity(manifest.job_id, "標題", "摘要")
    assert len(identity.title_sha256) == len(identity.summary_sha256) == 64
    assert store.story_identity(manifest.job_id) == identity
    assert "摘要" not in (store.job_dir(manifest.job_id) / "story-identity.json").read_text()


def test_confirmed_pronunciation_changes_only_its_segment_cache_key(tmp_path):
    """A persisted override changes its segment identity without affecting neighbors."""
    store = JobStore(tmp_path / "jobs", segment_chars=2, reserve_bytes=0)
    manifest = store.create_job(imported_request("甲行乙丙"))
    before = tuple(
        store.segment_cache_key(manifest.job_id, index, voice_id="voice-a", rate=0.9)
        for index in range(len(manifest.segments))
    )
    _text, digest = store.pronunciation_snapshot(manifest.job_id)
    store.save_pronunciation_override(
        manifest.job_id,
        PronunciationOverride(1, 2, "行", "ㄏㄤˊ", digest),
    )
    after = tuple(
        store.segment_cache_key(manifest.job_id, index, voice_id="voice-a", rate=0.9)
        for index in range(len(manifest.segments))
    )

    assert len(before) == 2
    assert after[0] != before[0]
    assert after[1] == before[1]


def test_manifest_source_hash_mismatch_fails_restore(tmp_path):
    store = JobStore(tmp_path / "jobs", reserve_bytes=0)
    manifest = store.create_job(imported_request("unchanged"))
    from pathlib import Path

    Path(manifest.request.source_path).write_text("tampered", encoding="utf-8")
    with pytest.raises(ValueError, match="hash"):
        store.restore_source(store.load(manifest.job_id))


def test_generated_story_and_segment_hashes_restore_from_manifest(tmp_path):
    store = JobStore(tmp_path / "jobs", reserve_bytes=0)
    manifest = store.create_job(
        JobRequest(SourceType.PROMPT, ProcessingMode.GENERATE, "quiet forest")
    )
    story = StoryResult(
        "Forest walk",
        "zh-TW",
        (
            StorySegment(0, "A soft opening.", StoryPhase.OPENING, 20),
            StorySegment(1, "The quiet ending.", StoryPhase.ENDING, 15),
        ),
    )
    store.save_generated_story(manifest.job_id, story)

    reloaded_store = JobStore(tmp_path / "jobs", reserve_bytes=0)
    assert reloaded_store.get_job_story(manifest.job_id) == story
    assert reloaded_store.get_segment(manifest.job_id, 0) == story.segments[0]
    restored_manifest = reloaded_store.load(manifest.job_id)
    assert [record.text_hash for record in restored_manifest.segments]
    assert [record.state for record in restored_manifest.segments] == [SegmentState.PENDING] * 2


def test_direct_import_cannot_be_saved_as_manifest_story(tmp_path):
    store = JobStore(tmp_path / "jobs", reserve_bytes=0)
    manifest = store.create_job(imported_request("never copy this import"))
    direct_story = StoryResult("Imported", "zh-TW", (StorySegment(0, "never copy this import"),))
    with pytest.raises(ValueError, match="immutable source"):
        store.save_generated_story(manifest.job_id, direct_story)
    raw = store.manifest_path(manifest.job_id).read_text(encoding="utf-8")
    assert "never copy this import" not in raw


def test_editing_generated_draft_resegments_and_invalidates_old_audio(tmp_path):
    store = JobStore(tmp_path / "jobs", segment_chars=8, reserve_bytes=0)
    manifest = store.create_job(
        JobRequest(SourceType.PROMPT, ProcessingMode.GENERATE, "quiet forest")
    )
    original = StoryResult(
        "Forest walk",
        "zh-TW",
        (
            StorySegment(0, "小鹿在林間看著星光。", StoryPhase.OPENING, 20),
            StorySegment(1, "晚風輕輕吹過。", StoryPhase.EXPLORATION, 40),
            StorySegment(2, "朋友們分享點心。", StoryPhase.WINDING_DOWN, 25),
            StorySegment(3, "他們安心回家。", StoryPhase.ENDING, 15),
        ),
        metadata={"characters": ["小鹿", "小熊"]},
    )
    store.save_generated_story(manifest.job_id, original)
    temp_audio = tmp_path / "old.wav.tmp"
    old_audio = tmp_path / "old.wav"
    temp_audio.write_bytes(b"old audio")
    store.set_segment_state(manifest.job_id, 0, SegmentState.RUNNING)
    store.commit_segment_artifact(manifest.job_id, 0, temp_audio, old_audio, cache_key="old-key")

    edited_text = "小鹿在林間看著月光。朋友們輕聲道晚安，沿著小徑安心回家。"
    edited = StoryResult(
        "Forest walk",
        "zh-TW",
        tuple(
            StorySegment(index=chunk.index, text=chunk.text)
            for chunk in segment_text(edited_text, 8)
        ),
        metadata=original.metadata,
    )
    updated = store.save_edited_draft(manifest.job_id, edited)

    assert store.get_job_story(manifest.job_id) == edited
    assert "".join(store.get_segment(manifest.job_id, i).text for i in range(len(updated.segments))) == edited_text
    assert updated.story is not None and updated.story.metadata == original.metadata
    assert all(record.state is SegmentState.PENDING for record in updated.segments)
    assert all(record.cache_key is None and record.file_path is None for record in updated.segments)
    assert old_audio.is_file()  # The shared/local artifact is not deleted; its manifest reference is invalidated.


def test_recovery_normalizes_cancel_requested_and_keeps_valid_done_checkpoint(tmp_path):
    store = JobStore(tmp_path / "jobs", segment_chars=5, reserve_bytes=0)
    manifest = store.create_job(imported_request("abcdefghijkl"))
    audio_temp = tmp_path / "complete.tmp"
    audio_path = tmp_path / "complete.wav"
    audio_temp.write_bytes(b"valid-audio")
    store.set_segment_state(manifest.job_id, 0, SegmentState.RUNNING)
    store.commit_segment_artifact(manifest.job_id, 0, audio_temp, audio_path, cache_key="checkpoint-0")
    store.transition(manifest.job_id, JobState.CANCEL_REQUESTED)

    recovered = store.recover(manifest.job_id)
    assert recovered.state is JobState.CANCELLED
    assert recovered.segments[0].state is SegmentState.DONE
    resumed = store.transition(manifest.job_id, JobState.SEGMENTING)
    assert resumed.state is JobState.SEGMENTING
    assert resumed.segments[0].state is SegmentState.DONE


def test_pronunciation_snapshot_and_segment_ranges_use_codepoints(tmp_path):
    source = "😀銀行行員長大"
    store = JobStore(tmp_path / "jobs", segment_chars=4, reserve_bytes=0)
    manifest = store.create_job(imported_request(source))
    snapshot, digest = store.pronunciation_snapshot(manifest.job_id)
    ranges = store.segment_ranges(manifest.job_id)
    assert snapshot == source
    assert digest == manifest.source_text_sha256
    assert "".join(item.text for item in ranges) == source
    assert [(item.start, item.end) for item in ranges][0] == (0, 4)
    assert all(snapshot[item.start:item.end] == item.text for item in ranges)


def test_pronunciation_chunker_covers_long_unicode_text_without_limit():
    source = ("😀多音字，" * 25002)[:100_007]
    chunks = make_pronunciation_analysis_chunks(source, chunk_chars=2048, overlap_chars=128)
    assert chunks[0].context_start == 0
    assert chunks[-1].core_end == len(source)
    assert all(item.text == source[item.context_start:item.context_end] for item in chunks)
    assert "".join(source[item.core_start:item.core_end] for item in chunks) == source
    assert all(left.core_end == right.core_start for left, right in zip(chunks, chunks[1:]))


def test_analysis_persistence_preserves_overrides_and_rejects_stale_results(tmp_path):
    store = JobStore(tmp_path / "jobs", reserve_bytes=0)
    manifest = store.create_job(imported_request("銀行行員"))
    source, digest = store.pronunciation_snapshot(manifest.job_id)
    override = PronunciationOverride(0, 2, "銀行", "ㄧㄣˊ ㄏㄤˊ", digest)
    store.save_pronunciation_override(manifest.job_id, override)
    candidate = PronunciationCandidate(
        quote="銀行",
        target_character="行",
        reading_bopomofo="ㄏㄤˊ",
        reason="bank usage",
        chunk_id="chunk-00000",
        source_text_sha256=digest,
        start=1,
        end=2,
        state=PronunciationCandidateState.LOCATABLE,
    )
    chunk = PronunciationChunkRecord("chunk-00000", 0, len(source), PronunciationChunkState.COMPLETED)
    result = PronunciationAnalysisResult(digest, (candidate,), (chunk,))
    saved = store.save_pronunciation_analysis(manifest.job_id, result)
    assert saved.pronunciation_overrides == (override,)
    assert saved.pronunciation_candidates == (candidate,)
    with pytest.raises(ValueError, match="stale"):
        store.save_pronunciation_analysis(
            manifest.job_id,
            PronunciationAnalysisResult("b" * 64),
        )


def test_override_conflicts_require_explicit_replacement_and_removal_is_reversible(tmp_path):
    store = JobStore(tmp_path / "jobs", reserve_bytes=0)
    manifest = store.create_job(imported_request("銀行行員"))
    _source, digest = store.pronunciation_snapshot(manifest.job_id)
    original = PronunciationOverride(1, 2, "行", "ㄏㄤˊ", digest)
    changed = PronunciationOverride(1, 2, "行", "ㄒㄧㄥˊ", digest)
    store.save_pronunciation_override(manifest.job_id, original)
    with pytest.raises(ValueError, match="different pronunciation"):
        store.save_pronunciation_override(manifest.job_id, changed)
    replaced = store.save_pronunciation_override(manifest.job_id, changed, replace_existing=True)
    assert [item.active for item in replaced.pronunciation_overrides] == [False, True]
    removed = store.remove_pronunciation_override(manifest.job_id, 1, 2)
    assert not any(item.active for item in removed.pronunciation_overrides)


def test_editing_saved_draft_marks_snapshot_bound_overrides_inactive(tmp_path):
    store = JobStore(tmp_path / "jobs", segment_chars=100, reserve_bytes=0)
    manifest = store.create_job(JobRequest(SourceType.PROMPT, ProcessingMode.GENERATE, "topic"))
    original = StoryResult("Title", "zh-TW", (StorySegment(0, "銀行旁邊有長椅。"),))
    saved = store.save_generated_story(manifest.job_id, original)
    override = PronunciationOverride(0, 2, "銀行", "ㄧㄣˊ ㄏㄤˊ", saved.source_text_sha256)
    store.save_pronunciation_override(manifest.job_id, override)
    edited = StoryResult("Title", "zh-TW", (StorySegment(0, "銀行旁邊有新椅子。"),))
    changed = store.save_edited_draft(manifest.job_id, edited)
    assert changed.source_text_sha256 != saved.source_text_sha256
    assert len(changed.pronunciation_overrides) == 1
    assert changed.pronunciation_overrides[0].active is False
