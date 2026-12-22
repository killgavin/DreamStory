"""Local job store, recovery checks and M3 segment access contract."""

from __future__ import annotations

import hashlib
import json
import shutil
import wave
from dataclasses import dataclass, replace
from pathlib import Path
from uuid import uuid4

from app.core.atomic import replace_atomically
from app.core.cache import canonical_hash, file_sha256, validated_cache_file
from app.core.manifest import read_manifest, write_manifest
from app.core.state import transition_job, transition_segment
from app.imports.text_source import load_text_source, persist_source, segment_text, sha256_text
from app.story.text_format import (
    TEXT_FORMAT_VERSION_CURRENT,
    TEXT_FORMAT_VERSION_LEGACY,
    canonical_story_text,
    normalize_story,
    segment_text_ranges,
)
from app.tts.chunking import split_tts_request
from app.models import (
    IdiomResearch,
    JobManifest,
    JobRequest,
    JobState,
    PronunciationAnalysisChunk,
    PronunciationAnalysisResult,
    PronunciationOverride,
    PronunciationRevisionPlan,
    ProcessingMode,
    ProsodyPlan,
    ReviewStatus,
    SegmentRecord,
    SegmentState,
    SourceType,
    StoryKind,
    StoryPlan,
    StoryResult,
    StorySegment,
    Storyboard,
    TTSRequest,
    canonical_pronunciation_digest,
    safe_error_detail,
    utc_now,
)


class InsufficientResources(RuntimeError):
    pass


@dataclass(frozen=True)
class ResourceCheck:
    available_bytes: int
    required_bytes: int
    sufficient: bool


def check_resources(path: str | Path, required_bytes: int = 0, *, reserve_bytes: int = 64 * 1024 * 1024) -> ResourceCheck:
    if required_bytes < 0 or reserve_bytes < 0:
        raise ValueError("resource estimates cannot be negative")
    probe = Path(path)
    while not probe.exists() and probe != probe.parent:
        probe = probe.parent
    available = shutil.disk_usage(probe).free
    required = required_bytes + reserve_bytes
    return ResourceCheck(available, required, available >= required)


@dataclass(frozen=True)
class TextSegmentRange:
    """A story segment's absolute range in the exact text sent to TTS."""

    index: int
    start: int
    end: int
    text: str


def make_pronunciation_analysis_chunks(
    text: str, *, chunk_chars: int = 2200, overlap_chars: int = 200
) -> tuple[PronunciationAnalysisChunk, ...]:
    """Split long text into context slices with non-overlapping core ranges."""
    if not isinstance(text, str):
        raise TypeError("analysis text must be a string")
    if chunk_chars < 1 or overlap_chars < 0 or overlap_chars >= chunk_chars:
        raise ValueError("analysis chunk and overlap sizes are invalid")
    chunks = []
    for index, core_start in enumerate(range(0, len(text), chunk_chars)):
        core_end = min(len(text), core_start + chunk_chars)
        context_start = max(0, core_start - overlap_chars)
        context_end = min(len(text), core_end + overlap_chars)
        chunks.append(PronunciationAnalysisChunk(
            chunk_id=f"chunk-{index:05d}",
            text=text[context_start:context_end],
            context_start=context_start,
            context_end=context_end,
            core_start=core_start,
            core_end=core_end,
        ))
    return tuple(chunks)


@dataclass(frozen=True)
class StoryIdentity:
    title_sha256: str
    summary_sha256: str


class JobStore:
    """Owns local source files and manifests; never stores imported text in JSON."""

    def __init__(self, jobs_dir: str | Path, *, segment_chars: int = 4000, reserve_bytes: int = 64 * 1024 * 1024):
        if segment_chars < 1:
            raise ValueError("segment_chars must be positive")
        self.jobs_dir = Path(jobs_dir)
        self.segment_chars = segment_chars
        self.reserve_bytes = reserve_bytes

    def job_dir(self, job_id: str) -> Path:
        return self.jobs_dir / job_id

    def manifest_path(self, job_id: str) -> Path:
        return self.job_dir(job_id) / "manifest.json"

    def create_job(self, request: JobRequest, *, required_bytes: int = 0) -> JobManifest:
        request.validate_ready_for_processing()
        original_text = request.content
        if request.source_type is SourceType.TXT and not original_text:
            from app.imports.text_source import read_txt

            original_text = read_txt(request.source_path or "")
        # A TXT request carrying content is the caller's read snapshot:
        # fee preview, duration warning, and synthesis must all see the
        # same text even if the source file changes after selection,
        # so the snapshot wins over re-reading source_path here.
        if request.source_type in (SourceType.PASTE, SourceType.TXT) and not original_text:
            raise ValueError("imported text cannot be empty")

        manifest_seed = JobManifest(request=request)
        job_id = manifest_seed.job_id
        directory = self.job_dir(job_id)
        resource_check = check_resources(directory.parent, required_bytes, reserve_bytes=self.reserve_bytes)
        if not resource_check.sufficient:
            raise InsufficientResources(
                f"insufficient disk space: need {resource_check.required_bytes} bytes, have {resource_check.available_bytes}"
            )
        directory.mkdir(parents=True, exist_ok=False)
        source_hash = sha256_text(original_text)
        if request.source_type in (SourceType.PASTE, SourceType.TXT):
            source_path = persist_source(original_text, directory)
            request = replace(request, content="", source_path=str(source_path))
            chunks = segment_text(original_text, self.segment_chars)
            records = tuple(
                SegmentRecord(index=item.index, text_hash=item.sha256, source_start=item.start, source_end=item.end)
                for item in chunks
            )
        else:
            records = ()
        manifest = replace(
            manifest_seed,
            request=request,
            source_content_sha256=source_hash,
            source_text_sha256=source_hash if request.source_type in (SourceType.PASTE, SourceType.TXT) else None,
            segments=records,
            updated_at=utc_now(),
        )
        write_manifest(manifest, self.manifest_path(job_id))
        return manifest

    def load(self, job_id: str) -> JobManifest:
        return read_manifest(self.manifest_path(job_id))

    def restore_source(self, manifest: JobManifest) -> str:
        request = manifest.request
        if request.source_type is SourceType.PROMPT:
            return request.content
        if not request.source_path:
            raise ValueError("manifest does not reference the immutable source file")
        text = load_text_source(request.source_path)
        if sha256_text(text) != manifest.source_content_sha256:
            raise ValueError("immutable source hash does not match the manifest")
        return text

    def pronunciation_snapshot(self, job_id: str) -> tuple[str, str]:
        """Return the exact TTS text snapshot and its SHA-256 digest."""
        manifest = self.load(job_id)
        if manifest.request.processing_mode is not ProcessingMode.DIRECT:
            story = self.get_job_story(job_id)
            if story is None:
                raise ValueError("job has no saved TTS text snapshot")
            text = canonical_story_text(story, manifest.text_format_version)
        else:
            text = self.restore_source(manifest)
        digest = sha256_text(text)
        if manifest.source_text_sha256 is not None and manifest.source_text_sha256 != digest:
            raise ValueError("TTS text snapshot hash does not match the manifest")
        return text, digest

    def segment_ranges(self, job_id: str) -> tuple[TextSegmentRange, ...]:
        """Map every persisted TTS segment into the exact full-text snapshot."""
        text, _digest = self.pronunciation_snapshot(job_id)
        manifest = self.load(job_id)
        ranges = []
        if manifest.story is not None:
            # v2 canonical text has blank-line separators between
            # paragraphs; ranges skip them so offsets stay exact.
            for item, (start, end) in zip(
                manifest.story.segments,
                segment_text_ranges(manifest.story, manifest.text_format_version),
            ):
                if text[start:end] != item.text:
                    raise ValueError("story segment mapping does not match the TTS snapshot")
                ranges.append(TextSegmentRange(item.index, start, end, item.text))
            if ranges and ranges[-1].end != len(text):
                raise ValueError("story segment mapping does not cover the TTS snapshot")
            return tuple(ranges)
        for record in manifest.segments:
            if record.source_start is None or record.source_end is None:
                raise ValueError("imported TTS segment has no source position")
            start, end = record.source_start, record.source_end
            segment_text = text[start:end]
            if len(segment_text) != end - start or sha256_text(segment_text) != record.text_hash:
                raise ValueError("imported TTS segment mapping failed validation")
            ranges.append(TextSegmentRange(record.index, start, end, segment_text))
        return tuple(ranges)

    def save_pronunciation_analysis(
        self, job_id: str, result: PronunciationAnalysisResult
    ) -> JobManifest:
        """Persist only results tied to the current snapshot; keep confirmed overrides."""
        text, digest = self.pronunciation_snapshot(job_id)
        if result.source_text_sha256 != digest:
            raise ValueError("analysis result belongs to a stale TTS text snapshot")
        for candidate in result.candidates:
            if candidate.source_text_sha256 != digest:
                raise ValueError("candidate belongs to a stale TTS text snapshot")
            if candidate.start is not None and text[candidate.start:candidate.end] != candidate.target_character:
                raise ValueError("candidate range does not match its verified target")
        manifest = self.load(job_id)
        updated = replace(
            manifest,
            source_text_sha256=digest,
            pronunciation_candidates=result.candidates,
            pronunciation_chunks=result.chunks,
            updated_at=utc_now(),
        )
        write_manifest(updated, self.manifest_path(job_id))
        return updated

    def save_pronunciation_override(
        self, job_id: str, override: PronunciationOverride, *, replace_existing: bool = False
    ) -> JobManifest:
        """Save an explicit user choice after snapshot, range, and overlap checks."""
        text, digest = self.pronunciation_snapshot(job_id)
        if override.source_text_sha256 != digest or text[override.start:override.end] != override.matched_text:
            raise ValueError("pronunciation override belongs to a stale or mismatched text range")
        manifest = self.load(job_id)
        retained = []
        for existing in manifest.pronunciation_overrides:
            if not existing.active:
                retained.append(existing)
                continue
            if (existing.start, existing.end) == (override.start, override.end):
                if existing == override:
                    return manifest
                if not replace_existing:
                    raise ValueError("a different pronunciation is already set at this position")
                retained.append(replace(existing, active=False))
                continue
            if existing.start < override.end and override.start < existing.end:
                raise ValueError("pronunciation override overlaps another confirmed position")
            retained.append(existing)
        updated = replace(
            manifest,
            source_text_sha256=digest,
            pronunciation_overrides=tuple(retained) + (override,),
            updated_at=utc_now(),
        )
        write_manifest(updated, self.manifest_path(job_id))
        return updated

    def remove_pronunciation_override(self, job_id: str, start: int, end: int) -> JobManifest:
        """Deactivate an override without deleting its confirmation history."""
        manifest = self.load(job_id)
        found = False
        overrides = []
        for item in manifest.pronunciation_overrides:
            if item.active and (item.start, item.end) == (start, end):
                overrides.append(replace(item, active=False))
                found = True
            else:
                overrides.append(item)
        if not found:
            return manifest
        updated = replace(manifest, pronunciation_overrides=tuple(overrides), updated_at=utc_now())
        write_manifest(updated, self.manifest_path(job_id))
        return updated

    def segment_overrides(self, job_id: str, index: int) -> tuple[PronunciationOverride, ...]:
        """Convert active full-text overrides to one segment's local code-point offsets."""
        text, digest = self.pronunciation_snapshot(job_id)
        ranges = self.segment_ranges(job_id)
        if not 0 <= index < len(ranges):
            raise IndexError(index)
        target = ranges[index]
        local = []
        for item in self.load(job_id).pronunciation_overrides:
            if not item.active:
                continue
            if item.source_text_sha256 != digest or text[item.start:item.end] != item.matched_text:
                raise ValueError("confirmed pronunciation override is stale")
            overlaps = item.start < target.end and target.start < item.end
            if overlaps and not (target.start <= item.start and item.end <= target.end):
                raise ValueError("pronunciation override crosses a TTS segment boundary")
            if target.start <= item.start and item.end <= target.end:
                local.append(replace(item, start=item.start - target.start, end=item.end - target.start))
        return tuple(sorted(local, key=lambda item: (item.start, item.end)))

    def get_segment(self, job_id: str, index: int) -> StorySegment:
        """M3/M4 contract: retrieve a source slice or generated story segment."""
        manifest = self.load(job_id)
        if not 0 <= index < len(manifest.segments):
            raise IndexError(index)
        record = manifest.segments[index]
        if record.source_start is None or record.source_end is None:
            if manifest.story is None or index >= len(manifest.story.segments):
                raise ValueError("segment is not backed by source offsets or a generated story")
            text = manifest.story.segments[index].text
        else:
            text = self.restore_source(manifest)[record.source_start : record.source_end]
        if sha256_text(text) != record.text_hash:
            raise ValueError("segment source checksum does not match manifest")
        if manifest.story is not None:
            story_segment = manifest.story.segments[index]
            if story_segment.text != text:
                raise ValueError("manifest story segment does not match its text hash record")
            return story_segment
        return StorySegment(index=index, text=text)

    def save_generated_story(self, job_id: str, story: StoryResult) -> JobManifest:
        """Persist generated/polished story text plus hash/state records.

        Direct imports are deliberately excluded: their original text remains
        only in the immutable source file referenced by the manifest. Any
        existing storyboard is dropped because it was bound to older text.
        """
        manifest = self.load(job_id)
        if manifest.request.processing_mode is ProcessingMode.DIRECT:
            raise ValueError("direct imported text must remain in its immutable source file")
        # New output always lands in the current text format: one
        # paragraph per segment, blank-line canonical join (v2).
        story = normalize_story(story)
        records = tuple(
            SegmentRecord(index=item.index, text_hash=sha256_text(item.text))
            for item in story.segments
        )
        canonical = canonical_story_text(story, TEXT_FORMAT_VERSION_CURRENT)
        snapshot_hash = sha256_text(canonical)
        updated = replace(
            manifest,
            story=story,
            segments=records,
            source_text_sha256=snapshot_hash,
            storyboard=None,
            prosody=None,
            text_format_version=TEXT_FORMAT_VERSION_CURRENT,
            updated_at=utc_now(),
        )
        write_manifest(updated, self.manifest_path(job_id))
        return updated

    def save_research(self, job_id: str, research: IdiomResearch) -> JobManifest:
        """Store the grounded research snapshot separately from story text.

        Core logic: research, story and storyboard are persisted as separate
        traceable artifacts; the research digest feeds the story cache key.
        Key risk: only idiom jobs may carry research, and it must never be
        silently replaced by model-written sources.
        """
        manifest = self.load(job_id)
        if manifest.request.story_kind is not StoryKind.IDIOM:
            raise ValueError("research can only be stored for idiom jobs")
        if not isinstance(research, IdiomResearch):
            raise ValueError("research must use the shared idiom research contract")
        updated = replace(manifest, research=research, updated_at=utc_now())
        write_manifest(updated, self.manifest_path(job_id))
        return updated

    def save_plan(self, job_id: str, plan: StoryPlan) -> JobManifest:
        """Persist the planning snapshot before writing begins.

        Core logic: the plan is saved separately from story text (like the
        research snapshot) so writing, structure review and later history
        inspection all trace back to the exact plan that was used. Editing
        the draft later keeps the snapshot as history; only the review
        status and storyboard are invalidated by edits.
        Key risk: only prompt/generate jobs have plans; imported-text work
        must never gain one implicitly.
        """
        manifest = self.load(job_id)
        if manifest.request.processing_mode is not ProcessingMode.GENERATE:
            raise ValueError("plan can only be stored for generate jobs")
        if not isinstance(plan, StoryPlan):
            raise ValueError("plan must use the shared story plan contract")
        updated = replace(manifest, plan=plan, updated_at=utc_now())
        write_manifest(updated, self.manifest_path(job_id))
        return updated

    def save_storyboard(self, job_id: str, storyboard: Storyboard) -> JobManifest:
        """Persist a storyboard that must match the currently saved story text."""
        from app.story.storyboard import story_snapshot_sha256

        manifest = self.load(job_id)
        if not isinstance(storyboard, Storyboard):
            raise ValueError("storyboard must use the shared storyboard contract")
        if manifest.story is None:
            raise ValueError("a saved story is required before generating a storyboard")
        if storyboard.story_sha256 != story_snapshot_sha256(manifest.story, manifest.text_format_version):
            raise ValueError("storyboard does not belong to the current saved story version")
        updated = replace(manifest, storyboard=storyboard, updated_at=utc_now())
        write_manifest(updated, self.manifest_path(job_id))
        return updated

    def save_review(
        self,
        job_id: str,
        status: ReviewStatus | str,
        reasons: tuple[str, ...] | list[str] = (),
    ) -> JobManifest:
        """Persist the independent quality-review outcome and its reasons."""
        manifest = self.load(job_id)
        updated = replace(
            manifest,
            review_status=ReviewStatus(status),
            review_reasons=tuple(reasons),
            updated_at=utc_now(),
        )
        write_manifest(updated, self.manifest_path(job_id))
        return updated

    def save_prosody_plan(self, job_id: str, plan: ProsodyPlan) -> JobManifest:
        """Persist sentence-prosody annotations bound to the saved story."""
        manifest = self.load(job_id)
        if not isinstance(plan, ProsodyPlan):
            raise ValueError("prosody must use the prosody plan contract")
        if manifest.source_text_sha256 != plan.story_sha256:
            raise ValueError("prosody plan does not match the saved story version")
        updated = replace(manifest, prosody=plan, updated_at=utc_now())
        write_manifest(updated, self.manifest_path(job_id))
        return updated

    def save_edited_draft(self, job_id: str, story: StoryResult) -> JobManifest:
        """Replace a generated prompt draft and invalidate all text-derived outputs."""
        manifest = self.load(job_id)
        if manifest.request.source_type is not SourceType.PROMPT:
            raise ValueError("only generated prompt stories have editable drafts")
        if manifest.state is JobState.COMPLETED:
            raise ValueError("completed jobs cannot be edited")
        # An edited draft is new text, so it moves to the current
        # format; overrides bound to the old snapshot deactivate below.
        story = normalize_story(story)
        records = tuple(
            SegmentRecord(index=item.index, text_hash=sha256_text(item.text))
            for item in story.segments
        )
        canonical = canonical_story_text(story, TEXT_FORMAT_VERSION_CURRENT)
        snapshot_hash = sha256_text(canonical)
        overrides = tuple(
            replace(item, active=False) if item.active and item.source_text_sha256 != snapshot_hash else item
            for item in manifest.pronunciation_overrides
        )
        updated = replace(
            manifest,
            story=story,
            segments=records,
            source_text_sha256=snapshot_hash,
            pronunciation_overrides=overrides,
            storyboard=None,
            prosody=None,
            text_format_version=TEXT_FORMAT_VERSION_CURRENT,
            review_status=None,
            review_reasons=(),
            output_path=None,
            duration_sec=None,
            error_code=None,
            error_detail=None,
            updated_at=utc_now(),
        )
        write_manifest(updated, self.manifest_path(job_id))
        return updated

    def get_job_story(self, job_id: str) -> StoryResult | None:
        """Reload a persisted generated story and verify its segment hashes."""
        manifest = self.load(job_id)
        story = manifest.story
        if story is None:
            return None
        if len(story.segments) != len(manifest.segments):
            raise ValueError("manifest story and segment records have different lengths")
        for story_segment, record in zip(story.segments, manifest.segments):
            if story_segment.index != record.index or sha256_text(story_segment.text) != record.text_hash:
                raise ValueError("manifest story segment failed its checksum validation")
        return story

    def transition(self, job_id: str, target: JobState | str) -> JobManifest:
        manifest = self.load(job_id)
        updated = replace(manifest, state=transition_job(manifest.state, target), updated_at=utc_now())
        write_manifest(updated, self.manifest_path(job_id))
        return updated

    def set_segment_state(
        self, job_id: str, index: int, target: SegmentState | str, *, cache_key: str | None = None,
        file_path: str | None = None, error_code: str | None = None, error_detail: str | None = None,
    ) -> JobManifest:
        manifest = self.load(job_id)
        records = list(manifest.segments)
        current = records[index]
        state = transition_segment(current.state, target)
        records[index] = replace(
            current, state=state, cache_key=cache_key if cache_key is not None else current.cache_key,
            file_path=file_path if file_path is not None else current.file_path,
            error_code=error_code if state is SegmentState.FAILED else None,
            error_detail=error_detail if state is SegmentState.FAILED else None,
        )
        updated = replace(manifest, segments=tuple(records), updated_at=utc_now())
        write_manifest(updated, self.manifest_path(job_id))
        return updated

    def commit_segment_artifact(self, job_id: str, index: int, temp_path: str | Path, final_path: str | Path,
                                *, cache_key: str) -> JobManifest:
        """Promote a verified nonempty temporary artifact and persist its checksum."""
        temporary, final = Path(temp_path), Path(final_path)
        if not temporary.is_file() or temporary.stat().st_size <= 0:
            raise ValueError("segment artifact must be a nonempty temporary file")
        final.parent.mkdir(parents=True, exist_ok=True)
        digest = file_sha256(temporary)
        replace_atomically(temporary, final)
        checksum_path = final.with_suffix(final.suffix + ".sha256")
        checksum_temp = checksum_path.with_suffix(checksum_path.suffix + ".tmp")
        checksum_temp.write_text(digest, encoding="ascii")
        replace_atomically(checksum_temp, checksum_path)
        return self.set_segment_state(
            job_id, index, SegmentState.DONE, cache_key=cache_key, file_path=str(final.resolve())
        )

    def recover(self, job_id: str) -> JobManifest:
        """Verify source and completed segments; invalidate only unusable entries."""
        manifest = self.load(job_id)
        if manifest.request.source_type is not SourceType.PROMPT:
            self.restore_source(manifest)
        self.get_job_story(job_id)
        records: list[SegmentRecord] = []
        for record in manifest.segments:
            state = record.state
            if state is SegmentState.RUNNING:
                state = SegmentState.PENDING
            if state is SegmentState.DONE:
                artifact = Path(record.file_path or "")
                try:
                    expected = artifact.with_suffix(artifact.suffix + ".sha256").read_text(encoding="ascii")
                except OSError:
                    expected = None
                if not validated_cache_file(artifact, expected):
                    state = SegmentState.PENDING
            records.append(replace(record, state=state, error_code=None if state is SegmentState.PENDING else record.error_code,
                               error_detail=None if state is SegmentState.PENDING else record.error_detail))
        job_state = JobState.CANCELLED if manifest.state is JobState.CANCEL_REQUESTED else manifest.state
        updated = replace(manifest, state=job_state, segments=tuple(records), updated_at=utc_now())
        write_manifest(updated, self.manifest_path(job_id))
        return updated

    def _revision_ranges(
        self, text: str, overrides: tuple[PronunciationOverride, ...]
    ) -> tuple[TextSegmentRange, ...]:
        """Re-segment text without placing a segment boundary inside an override."""
        chunks = segment_text(text, self.segment_chars)
        boundaries = {item.end for item in chunks[:-1]}
        boundaries = {
            boundary for boundary in boundaries
            if not any(item.start < boundary < item.end for item in overrides)
        }
        starts = (0, *sorted(boundaries))
        ends = (*sorted(boundaries), len(text))
        return tuple(
            TextSegmentRange(index, start, end, text[start:end])
            for index, (start, end) in enumerate(zip(starts, ends))
        )

    def _valid_revision_wav(self, parent_job_id: str, record: SegmentRecord) -> bool:
        """Require a completed WAV and checksum wholly inside its parent job."""
        if record.state is not SegmentState.DONE or not record.file_path:
            return False
        parent_root = self.job_dir(parent_job_id).resolve()
        try:
            artifact = Path(record.file_path).resolve(strict=True)
            if not artifact.is_relative_to(parent_root) or not artifact.is_file():
                return False
            checksum_path = artifact.with_suffix(artifact.suffix + ".sha256")
            expected = checksum_path.read_text(encoding="ascii").strip()
            if not validated_cache_file(artifact, expected):
                return False
            with wave.open(str(artifact), "rb") as audio:
                return audio.getnframes() > 0 and audio.getframerate() > 0
        except (OSError, ValueError, wave.Error, EOFError):
            return False

    def list_revisions(self, parent_job_id: str) -> tuple[JobManifest, ...]:
        """Return direct child revisions in ascending revision-number order."""
        self.load(parent_job_id)
        revisions = []
        if not self.jobs_dir.exists():
            return ()
        for path in self.jobs_dir.glob("*/manifest.json"):
            try:
                manifest = read_manifest(path)
            except (OSError, ValueError):
                continue
            if manifest.parent_job_id == parent_job_id:
                revisions.append(manifest)
        return tuple(sorted(revisions, key=lambda item: (item.revision_number, item.created_at)))

    def plan_pronunciation_revision(
        self, parent_job_id: str, confirmed_overrides: tuple[PronunciationOverride, ...]
    ) -> PronunciationRevisionPlan:
        """Build a side-effect-free preview of safe reuse and required regeneration."""
        parent = self.load(parent_job_id)
        if parent.state is not JobState.COMPLETED:
            raise ValueError("only completed jobs can be revised")
        if parent.tts_provider is None:
            raise ValueError("parent job does not record the TTS provider needed for a revision")
        if parent.tts_provider == "azure" and not parent.tts_region:
            raise ValueError("parent Azure region is unavailable")
        if not parent.output_path or not Path(parent.output_path).is_file() or Path(parent.output_path).stat().st_size <= 0:
            raise ValueError("parent audio output is missing or invalid")
        text, digest = self.pronunciation_snapshot(parent_job_id)
        overrides = tuple(item for item in confirmed_overrides if item.active)
        ordered = sorted(overrides, key=lambda item: (item.start, item.end))
        for item in ordered:
            if item.source_text_sha256 != digest or text[item.start:item.end] != item.matched_text:
                raise ValueError("confirmed override does not match the parent text snapshot")
        if any(left.end > right.start for left, right in zip(ordered, ordered[1:])):
            raise ValueError("confirmed pronunciation overrides overlap")

        parent_ranges = self.segment_ranges(parent_job_id)
        parent_overrides = {
            (item.start, item.end): item.reading_bopomofo
            for item in parent.pronunciation_overrides
            if item.active
        }
        revision_overrides = {
            (item.start, item.end): item.reading_bopomofo
            for item in ordered
        }
        changed_ranges = tuple(
            (start, end)
            for start, end in sorted(set(parent_overrides) | set(revision_overrides))
            if parent_overrides.get((start, end)) != revision_overrides.get((start, end))
        )
        if not changed_ranges:
            raise ValueError("revision does not change confirmed pronunciation settings")

        changed = set()
        requires_resegmentation = False
        for start, end in changed_ranges:
            containing = [
                segment for segment in parent_ranges
                if segment.start <= start and end <= segment.end
            ]
            if len(containing) == 1:
                changed.add(containing[0].index)
            elif (start, end) in revision_overrides:
                requires_resegmentation = True
            else:
                # Removing an existing reading restores the provider default;
                # every segment touched by that exact span must be regenerated.
                changed.update(
                    segment.index for segment in parent_ranges
                    if segment.start < end and start < segment.end
                )

        if requires_resegmentation:
            target_ranges = self._revision_ranges(text, tuple(ordered))
            for item in ordered:
                if sum(segment.start <= item.start and item.end <= segment.end for segment in target_ranges) != 1:
                    raise ValueError("override cannot be mapped safely after re-segmenting the story")
            regenerate = tuple(segment.index for segment in target_ranges)
            reused = ()
            full = True
            reason = "A confirmed word crosses a TTS segment boundary; all text will be safely re-segmented."
        else:
            target_ranges = parent_ranges
            missing = [
                record.index for record in parent.segments
                if record.index not in changed and not self._valid_revision_wav(parent_job_id, record)
            ]
            if missing:
                regenerate = tuple(segment.index for segment in target_ranges)
                reused = ()
                full = True
                reason = "Some unaffected parent segment WAVs are unavailable; a full revision is required."
            else:
                regenerate = tuple(sorted(changed))
                reused = tuple(item.index for item in target_ranges if item.index not in changed)
                full = False
                reason = None
        next_revision = max((item.revision_number for item in self.list_revisions(parent_job_id)), default=0) + 1
        return PronunciationRevisionPlan(
            parent_job_id=parent_job_id,
            revision_number=next_revision,
            total_segments=len(target_ranges),
            reused_segment_indices=reused,
            regenerate_segment_indices=regenerate,
            requires_full_regeneration=full,
            requires_resegmentation=requires_resegmentation,
            reason=reason,
            estimated_azure_calls=(
                sum(
                    len(split_tts_request(TTSRequest(text[segment.start : segment.end])))
                    for segment in target_ranges
                    if segment.index in regenerate
                )
                if parent.tts_provider == "azure"
                else 0
            ),
            estimated_cost_ntd=None,
        )

    def create_pronunciation_revision_job(
        self,
        parent_job_id: str,
        confirmed_overrides: tuple[PronunciationOverride, ...],
        plan: PronunciationRevisionPlan,
    ) -> JobManifest:
        """Create an isolated child job and copy only checksum-verified reusable WAVs."""
        current_plan = self.plan_pronunciation_revision(parent_job_id, confirmed_overrides)
        if current_plan != plan:
            raise ValueError("revision preview is stale; review the updated plan")
        parent = self.load(parent_job_id)
        text, digest = self.pronunciation_snapshot(parent_job_id)
        child_id = str(uuid4())
        directory = self.job_dir(child_id)
        resource_check = check_resources(directory.parent, 0, reserve_bytes=self.reserve_bytes)
        if not resource_check.sufficient:
            raise InsufficientResources("insufficient disk space to create a revision job")
        directory.mkdir(parents=True, exist_ok=False)

        request = parent.request
        try:
            if request.source_type is not SourceType.PROMPT:
                # A child revision stores the parent's immutable imported source,
                # while its story snapshot separately preserves any POLISH result.
                source_text = self.restore_source(parent)
                source_path = persist_source(source_text, directory)
                request = replace(request, content="", source_path=str(source_path))

            if plan.requires_resegmentation:
                ranges = self._revision_ranges(text, tuple(item for item in confirmed_overrides if item.active))
                if parent.story is None:
                    records = tuple(
                        SegmentRecord(
                            index=item.index,
                            text_hash=sha256_text(item.text),
                            source_start=item.start,
                            source_end=item.end,
                        )
                        for item in ranges
                    )
                    story = None
                else:
                    story = replace(
                        parent.story,
                        segments=tuple(StorySegment(item.index, item.text) for item in ranges),
                    )
                    records = tuple(
                        SegmentRecord(index=item.index, text_hash=sha256_text(item.text))
                        for item in ranges
                    )
            else:
                story = parent.story
                ranges = self.segment_ranges(parent_job_id)
                records = tuple(
                    replace(
                        item,
                        state=SegmentState.PENDING,
                        cache_key=None,
                        file_path=None,
                        error_code=None,
                        error_detail=None,
                    )
                    for item in parent.segments
                )

            child = JobManifest(
                job_id=child_id,
                state=JobState.CREATED,
                request=request,
                source_content_sha256=parent.source_content_sha256,
                source_text_sha256=digest,
                story=story,
                segments=records,
                parent_job_id=parent_job_id,
                revision_number=plan.revision_number,
                pronunciation_overrides=tuple(item for item in confirmed_overrides if item.active),
                tts_provider=parent.tts_provider,
                tts_region=parent.tts_region,
                # Same text, same format: offsets must not move.  A
                # re-segmented child tiles the exact canonical text, so
                # it records legacy join even for a v2 parent.
                text_format_version=(
                    TEXT_FORMAT_VERSION_LEGACY
                    if plan.requires_resegmentation and parent.story is not None
                    else parent.text_format_version
                ),
            )
            write_manifest(child, self.manifest_path(child_id))

            if not plan.requires_full_regeneration:
                parent_records = {item.index: item for item in parent.segments}
                child_records = list(child.segments)
                for index in plan.reused_segment_indices:
                    source_record = parent_records[index]
                    if not self._valid_revision_wav(parent_job_id, source_record):
                        raise ValueError("parent segment changed after revision preview")
                    source = Path(source_record.file_path or "").resolve(strict=True)
                    target = directory / "segments" / f"{index:04d}.wav"
                    target.parent.mkdir(parents=True, exist_ok=True)
                    staged = target.with_name(f".{target.name}.copy.tmp")
                    shutil.copyfile(source, staged)
                    source_digest = file_sha256(source)
                    if file_sha256(staged) != source_digest:
                        raise ValueError("copied parent WAV failed checksum verification")
                    replace_atomically(staged, target)
                    checksum = target.with_suffix(target.suffix + ".sha256")
                    checksum_temp = checksum.with_suffix(checksum.suffix + ".tmp")
                    checksum_temp.write_text(source_digest, encoding="ascii")
                    replace_atomically(checksum_temp, checksum)
                    child_records[index] = replace(
                        child_records[index],
                        state=SegmentState.DONE,
                        cache_key=source_record.cache_key,
                        file_path=str(target.resolve()),
                    )
                    child = replace(child, segments=tuple(child_records), updated_at=utc_now())
                    write_manifest(child, self.manifest_path(child_id))

            return self.transition(child_id, JobState.SEGMENTING)
        except BaseException:
            try:
                failed = self.load(child_id)
                if failed.state is JobState.CREATED:
                    failed = replace(
                        failed,
                        state=JobState.FAILED,
                        error_code="REVISION_PREPARATION_FAILED",
                        error_detail=safe_error_detail("revision preparation failed before the child job was usable"),
                        updated_at=utc_now(),
                    )
                    write_manifest(failed, self.manifest_path(child_id))
            except BaseException:
                pass
            raise

    def root_job_id(self, job_id: str) -> str:
        """Walk parent links to the original work a revision belongs to."""
        seen: set[str] = set()
        current = self.load(job_id)
        while current.parent_job_id is not None and current.parent_job_id not in seen:
            seen.add(current.job_id)
            try:
                current = self.load(current.parent_job_id)
            except (OSError, ValueError):
                break
        return current.job_id

    def create_resynthesis_revision_job(
        self,
        parent_job_id: str,
        *,
        story: StoryResult,
        request: JobRequest,
        pronunciation_overrides: tuple[PronunciationOverride, ...],
    ) -> JobManifest:
        """Create a child revision for re-synthesizing a completed story.

        Core logic: the parent manifest and MP3 stay untouched; the child
        carries the (possibly edited) story, the caller's voice/rate request
        and re-bound pronunciation overrides, attached to the root work with
        the next revision number shared with pronunciation revisions.
        Key risk: never mutate or overwrite the completed parent, and never
        carry text-derived artifacts (storyboard/review/candidates) across
        an edit that invalidates them.
        """
        parent = self.load(parent_job_id)
        if parent.state is not JobState.COMPLETED:
            raise ValueError("only completed jobs can be re-synthesized as a revision")
        if parent.story is None:
            raise ValueError("parent job has no saved story")
        root_id = self.root_job_id(parent_job_id)
        revision_number = max(
            (item.revision_number for item in self.list_revisions(root_id)), default=0
        ) + 1
        if story == parent.story:
            # Unedited re-synthesis keeps the parent format exactly, so
            # offsets and segment cache keys are unchanged.
            version = parent.text_format_version
        else:
            story = normalize_story(story)
            version = TEXT_FORMAT_VERSION_CURRENT
        text = canonical_story_text(story, version)
        digest = sha256_text(text)
        text_unchanged = digest == parent.source_text_sha256
        child_id = str(uuid4())
        directory = self.job_dir(child_id)
        resource_check = check_resources(directory.parent, 0, reserve_bytes=self.reserve_bytes)
        if not resource_check.sufficient:
            raise InsufficientResources("insufficient disk space to create a revision job")
        directory.mkdir(parents=True, exist_ok=False)
        records = tuple(
            SegmentRecord(index=item.index, text_hash=sha256_text(item.text))
            for item in story.segments
        )
        child = JobManifest(
            job_id=child_id,
            state=JobState.CREATED,
            request=request,
            source_content_sha256=parent.source_content_sha256,
            source_text_sha256=digest,
            story=story,
            segments=records,
            parent_job_id=root_id,
            revision_number=revision_number,
            pronunciation_candidates=parent.pronunciation_candidates if text_unchanged else (),
            # Defence in depth: an active override may only ride along
            # when the text hash is unchanged; never re-bind to edits.
            pronunciation_overrides=(
                pronunciation_overrides
                if text_unchanged
                else tuple(
                    replace(item, active=False) if item.active else item
                    for item in pronunciation_overrides
                )
            ),
            pronunciation_chunks=parent.pronunciation_chunks if text_unchanged else (),
            research=parent.research,
            storyboard=parent.storyboard if text_unchanged else None,
            plan=parent.plan,
            review_status=parent.review_status if text_unchanged else None,
            review_reasons=parent.review_reasons if text_unchanged else (),
            prosody=parent.prosody if text_unchanged else None,
            text_format_version=version,
        )
        write_manifest(child, self.manifest_path(child_id))
        return self.transition(child_id, JobState.SEGMENTING)

    def update_request_voice_rate(
        self, job_id: str, *, voice_id: str | None = None, rate: float | None = None
    ) -> JobManifest:
        """Apply the UI-selected voice/rate to a not-yet-completed job."""
        manifest = self.load(job_id)
        if manifest.state is JobState.COMPLETED:
            raise ValueError("completed jobs keep their recorded voice and rate")
        request = replace(
            manifest.request,
            voice_id=voice_id if voice_id is not None else manifest.request.voice_id,
            rate=rate if rate is not None else manifest.request.rate,
        )
        if request == manifest.request:
            return manifest
        updated = replace(manifest, request=request, updated_at=utc_now())
        write_manifest(updated, self.manifest_path(job_id))
        return updated

    def segment_cache_key(self, job_id: str, index: int, *, voice_id: str, rate: float, pitch: float = 0.0,
                          provider: str = "mock", parameters: dict | None = None, version: str = "v1",
                          pronunciation_digest: str | None = None) -> str:
        """Build one segment identity, deriving its confirmed pronunciation digest when omitted."""
        record = self.load(job_id).segments[index]
        if pronunciation_digest is None:
            pronunciation_digest = canonical_pronunciation_digest(self.segment_overrides(job_id, index))
        payload = {
            "text_hash": record.text_hash, "voice_id": voice_id, "rate": rate, "pitch": pitch,
            "provider": provider, "parameters": parameters or {}, "version": version,
        }
        if pronunciation_digest is not None:
            payload["pronunciation_digest"] = pronunciation_digest
        return canonical_hash(payload)

    def record_story_identity(self, job_id: str, title: str, summary: str) -> StoryIdentity:
        identity = StoryIdentity(
            hashlib.sha256(title.encode("utf-8")).hexdigest(),
            hashlib.sha256(summary.encode("utf-8")).hexdigest(),
        )
        # This index contains hashes only and is intentionally separate from the manifest.
        path = self.job_dir(job_id) / "story-identity.json"
        payload = json.dumps(identity.__dict__, sort_keys=True).encode("utf-8")
        temp = path.with_suffix(".tmp")
        temp.write_bytes(payload)
        temp.replace(path)
        return identity

    def story_identity(self, job_id: str) -> StoryIdentity | None:
        path = self.job_dir(job_id) / "story-identity.json"
        try:
            return StoryIdentity(**json.loads(path.read_text(encoding="utf-8")))
        except (OSError, ValueError, TypeError):
            return None
