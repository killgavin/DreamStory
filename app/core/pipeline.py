"""Local job store, recovery checks and M3 segment access contract."""

from __future__ import annotations

import hashlib
import json
import os
import shutil
from dataclasses import dataclass, replace
from pathlib import Path

from app.core.cache import canonical_hash, file_sha256, validated_cache_file
from app.core.manifest import read_manifest, write_manifest
from app.core.state import transition_job, transition_segment
from app.imports.text_source import load_text_source, persist_source, segment_text, sha256_text
from app.models import (
    JobManifest,
    JobRequest,
    JobState,
    ProcessingMode,
    SegmentRecord,
    SegmentState,
    SourceType,
    StoryResult,
    StorySegment,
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
        if request.source_type is SourceType.TXT:
            from app.imports.text_source import read_txt

            original_text = read_txt(request.source_path or "")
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
            manifest_seed, request=request, source_content_sha256=source_hash, segments=records,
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
        only in the immutable source file referenced by the manifest.
        """
        manifest = self.load(job_id)
        if manifest.request.processing_mode is ProcessingMode.DIRECT:
            raise ValueError("direct imported text must remain in its immutable source file")
        records = tuple(
            SegmentRecord(index=item.index, text_hash=sha256_text(item.text))
            for item in story.segments
        )
        updated = replace(manifest, story=story, segments=records, updated_at=utc_now())
        write_manifest(updated, self.manifest_path(job_id))
        self.record_story_identity(job_id, story.title, "".join(item.text for item in story.segments))
        return updated

    def save_edited_draft(self, job_id: str, story: StoryResult) -> JobManifest:
        """Replace a generated prompt draft and invalidate all text-derived outputs."""
        manifest = self.load(job_id)
        if manifest.request.source_type is not SourceType.PROMPT:
            raise ValueError("only generated prompt stories have editable drafts")
        if manifest.state is JobState.COMPLETED:
            raise ValueError("completed jobs cannot be edited")
        records = tuple(
            SegmentRecord(index=item.index, text_hash=sha256_text(item.text))
            for item in story.segments
        )
        updated = replace(
            manifest,
            story=story,
            segments=records,
            output_path=None,
            duration_sec=None,
            error_code=None,
            updated_at=utc_now(),
        )
        write_manifest(updated, self.manifest_path(job_id))
        self.record_story_identity(job_id, story.title, "".join(item.text for item in story.segments))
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
        file_path: str | None = None, error_code: str | None = None,
    ) -> JobManifest:
        manifest = self.load(job_id)
        records = list(manifest.segments)
        current = records[index]
        state = transition_segment(current.state, target)
        records[index] = replace(
            current, state=state, cache_key=cache_key if cache_key is not None else current.cache_key,
            file_path=file_path if file_path is not None else current.file_path,
            error_code=error_code if state is SegmentState.FAILED else None,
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
        os.replace(temporary, final)
        checksum_path = final.with_suffix(final.suffix + ".sha256")
        checksum_temp = checksum_path.with_suffix(checksum_path.suffix + ".tmp")
        checksum_temp.write_text(digest, encoding="ascii")
        os.replace(checksum_temp, checksum_path)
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
            records.append(replace(record, state=state, error_code=None if state is SegmentState.PENDING else record.error_code))
        job_state = JobState.CANCELLED if manifest.state is JobState.CANCEL_REQUESTED else manifest.state
        updated = replace(manifest, state=job_state, segments=tuple(records), updated_at=utc_now())
        write_manifest(updated, self.manifest_path(job_id))
        return updated

    def segment_cache_key(self, job_id: str, index: int, *, voice_id: str, rate: float, pitch: float = 0.0,
                          provider: str = "mock", parameters: dict | None = None, version: str = "v1") -> str:
        record = self.load(job_id).segments[index]
        return canonical_hash({
            "text_hash": record.text_hash, "voice_id": voice_id, "rate": rate, "pitch": pitch,
            "provider": provider, "parameters": parameters or {}, "version": version,
        })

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
