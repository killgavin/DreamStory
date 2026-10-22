"""Background-safe orchestration for local Mock jobs and persisted recovery."""

from __future__ import annotations

import json
import os
import re
import shutil
import threading
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Callable

from app.audio.processor import AudioProcessor
from app.config.paths import DreamStoryPaths
from app.config.settings import AppSettings
from app.core.cache import CrossJobCache
from app.core.manifest import write_manifest
from app.core.pipeline import JobStore
from app.core.request_router import RequestRouter
from app.core.state import transition_job
from app.llm.adapter import LLMGenerationService
from app.llm.fake import FakeLLMAdapter
from app.models import (
    JobManifest,
    JobRequest,
    JobState,
    ProcessingMode,
    SegmentState,
    SourceType,
    StoryRequest,
    StoryResult,
    StorySegment,
    TTSProvider,
    TTSResult,
    to_primitive,
    utc_now,
)
from app.story.validation import StoryValidator, validate_topic
from app.tts.providers import MOCK_SAMPLE_RATE, MockTTSAdapter
from app.tts.service import TTSService, make_tts_request


ProgressCallback = Callable[[dict[str, object]], None]


class JobCancelled(RuntimeError):
    """Raised between safe work units when the user requests cancellation."""


@dataclass(frozen=True)
class JobOutcome:
    job_id: str
    state: JobState
    title: str
    output_path: Path | None
    duration_sec: float | None
    warnings: tuple[str, ...] = ()


def _serialize_story(story: StoryResult) -> bytes:
    return json.dumps(to_primitive(story), ensure_ascii=False, sort_keys=True).encode("utf-8")


def _deserialize_story(payload: bytes) -> StoryResult:
    return StoryResult.from_dict(json.loads(payload.decode("utf-8", errors="strict")))


def _safe_stem(value: str) -> str:
    cleaned = re.sub(r'[<>:"/\\|?*\x00-\x1f]', "_", value).strip(" .")
    return (cleaned[:48].strip(" .") or "DreamStory")


class JobRunner:
    """Run one job with injected local providers; never enables live providers."""

    def __init__(
        self,
        paths: DreamStoryPaths,
        settings: AppSettings,
        *,
        job_store: JobStore | None = None,
        story_service: LLMGenerationService | None = None,
        audio_processor: AudioProcessor | None = None,
        tts_service_factory: Callable[[float], TTSService] | None = None,
    ) -> None:
        self.paths = paths
        self.settings = settings
        self.jobs = job_store or JobStore(paths.jobs_dir)
        self.cache = CrossJobCache(paths.local_root / "data" / "cache", paths.jobs_dir)
        self.router = RequestRouter()
        # The shipped A-D desktop workflow is deliberately offline. A remote
        # adapter exists for isolated Stub contracts but is never auto-selected.
        self.story_service = story_service or LLMGenerationService(FakeLLMAdapter())
        self.audio = audio_processor or AudioProcessor()
        self.tts_service_factory = tts_service_factory or self._make_mock_tts

    def run(
        self,
        request: JobRequest,
        *,
        progress: ProgressCallback | None = None,
        cancel_event: threading.Event | None = None,
    ) -> JobOutcome:
        request.validate_ready_for_processing()
        manifest = self.jobs.create_job(request)
        if progress:
            progress({"job_id": manifest.job_id, "state": manifest.state.value, "message": "工作已建立"})
        return self._execute(manifest.job_id, progress=progress, cancel_event=cancel_event)

    def resume(
        self,
        job_id: str,
        *,
        progress: ProgressCallback | None = None,
        cancel_event: threading.Event | None = None,
    ) -> JobOutcome:
        self.jobs.recover(job_id)
        return self._execute(job_id, progress=progress, cancel_event=cancel_event)

    def _execute(
        self,
        job_id: str,
        *,
        progress: ProgressCallback | None,
        cancel_event: threading.Event | None,
    ) -> JobOutcome:
        emit = progress or (lambda _event: None)
        cancelled = cancel_event or threading.Event()
        current_segment: int | None = None
        try:
            manifest = self.jobs.load(job_id)
            if manifest.state is JobState.COMPLETED:
                return JobOutcome(
                    job_id,
                    manifest.state,
                    manifest.story.title if manifest.story else self._import_title(manifest.request),
                    Path(manifest.output_path) if manifest.output_path else None,
                    manifest.duration_sec,
                )
            route = self.router.route(manifest.request)
            story = self.jobs.get_job_story(job_id)

            if manifest.request.processing_mode is not ProcessingMode.DIRECT and story is None:
                manifest = self._move_to_generation(manifest)
                emit({"job_id": job_id, "state": JobState.GENERATING.value, "message": "準備故事文字"})
                story = self._resolve_story(job_id, manifest, route.text, cancelled)
                self.jobs.save_generated_story(job_id, story)
                self.jobs.transition(job_id, JobState.VALIDATING)
                manifest = self.jobs.load(job_id)
                emit({"job_id": job_id, "state": JobState.VALIDATING.value, "message": "故事檢查完成"})

            manifest = self.jobs.load(job_id)
            if manifest.request.processing_mode is ProcessingMode.DIRECT:
                title = self._import_title(manifest.request)
                if manifest.state in {JobState.CREATED, JobState.FAILED, JobState.CANCELLED}:
                    self.jobs.transition(job_id, JobState.SEGMENTING)
            else:
                story = self.jobs.get_job_story(job_id)
                if story is None:
                    raise RuntimeError("story generation did not persist a result")
                title = story.title
                manifest = self.jobs.load(job_id)
                if manifest.state is JobState.GENERATING:
                    self.jobs.transition(job_id, JobState.VALIDATING)
                    self.jobs.transition(job_id, JobState.SEGMENTING)
                elif manifest.state is JobState.VALIDATING:
                    self.jobs.transition(job_id, JobState.SEGMENTING)
                elif manifest.state in {JobState.FAILED, JobState.CANCELLED}:
                    self.jobs.transition(job_id, JobState.SYNTHESIZING)

            manifest = self.jobs.load(job_id)
            if manifest.state is JobState.SEGMENTING:
                self.jobs.transition(job_id, JobState.SYNTHESIZING)
            elif manifest.state in {JobState.FAILED, JobState.CANCELLED}:
                self.jobs.transition(job_id, JobState.SYNTHESIZING)

            manifest = self.jobs.load(job_id)
            segment_count = len(manifest.segments)
            if segment_count == 0:
                raise RuntimeError("job has no readable story segments")
            expected_duration = (
                float(manifest.request.duration_min * 60)
                if manifest.request.source_type is SourceType.PROMPT
                else None
            )
            tts_service = self.tts_service_factory(
                (expected_duration / segment_count) if expected_duration else 1.0
            )
            staged_segments: list[Path] = []
            for index in range(segment_count):
                if cancelled.is_set():
                    raise JobCancelled("cancel requested")
                current_segment = index
                manifest = self.jobs.load(job_id)
                record = manifest.segments[index]
                final_segment = self.jobs.job_dir(job_id) / "segments" / f"{index:04d}.wav"
                if record.state is SegmentState.DONE and record.file_path and Path(record.file_path).is_file():
                    staged_segments.append(Path(record.file_path))
                    emit(self._segment_event(job_id, index, segment_count, cache_hit=True))
                    continue

                segment = self.jobs.get_segment(job_id, index)
                tts_request = make_tts_request(segment.text, manifest.request, TTSProvider.MOCK)
                parameters = {
                    "mock_duration_sec": round((expected_duration / segment_count) if expected_duration else 1.0, 3),
                    "sample_rate": MOCK_SAMPLE_RATE,
                }
                cache_key = self.cache.tts_key(
                    segment.text,
                    voice_id=tts_request.voice_id,
                    rate=tts_request.rate,
                    provider=TTSProvider.MOCK.value,
                    parameters=parameters,
                    version="mock-tts-v1",
                )
                if record.state is SegmentState.DONE:
                    self.jobs.set_segment_state(job_id, index, SegmentState.PENDING)
                self.jobs.set_segment_state(job_id, index, SegmentState.RUNNING, cache_key=cache_key)
                work_dir = self.jobs.job_dir(job_id) / "tmp"
                work_dir.mkdir(parents=True, exist_ok=True)
                generated_wav = work_dir / f"tts-{index:04d}.wav"

                def synthesize(current_request=tts_request, destination=generated_wav) -> Path:
                    result: TTSResult = tts_service.synthesize_segment(current_request, destination)
                    return Path(result.path)

                resolution = self.cache.resolve_tts(job_id, index, cache_key, synthesize)
                final_segment.parent.mkdir(parents=True, exist_ok=True)
                promoted_wav = work_dir / f"promote-{index:04d}.wav"
                shutil.copyfile(resolution.path, promoted_wav)
                self.jobs.commit_segment_artifact(job_id, index, promoted_wav, final_segment, cache_key=cache_key)
                staged_segments.append(final_segment)
                emit(self._segment_event(job_id, index, segment_count, cache_hit=resolution.hit))

            current_segment = None
            manifest = self.jobs.load(job_id)
            if manifest.state is JobState.SYNTHESIZING:
                self.jobs.transition(job_id, JobState.POSTPROCESSING)
            elif manifest.state in {JobState.FAILED, JobState.CANCELLED}:
                self.jobs.transition(job_id, JobState.SYNTHESIZING)
                self.jobs.transition(job_id, JobState.POSTPROCESSING)

            if cancelled.is_set():
                raise JobCancelled("cancel requested before audio processing")
            output_dir = self.paths.output_dir(self.settings.output_dir)
            output_dir.mkdir(parents=True, exist_ok=True)
            output_path = output_dir / f"{_safe_stem(title)}-{job_id[:8]}.mp3"
            emit({"job_id": job_id, "state": JobState.POSTPROCESSING.value, "message": "合併並驗證 MP3"})
            audio_output = self.audio.process_segments(
                staged_segments,
                output_path,
                expected_duration_sec=expected_duration,
                duration_tolerance=0.15,
            )
            manifest = self.jobs.load(job_id)
            if manifest.state is JobState.POSTPROCESSING:
                self.jobs.transition(job_id, JobState.VERIFYING)
            elif manifest.state not in {JobState.VERIFYING}:
                raise RuntimeError(f"cannot publish audio from state {manifest.state.value}")
            manifest = self.jobs.load(job_id)
            updated = replace(
                manifest,
                output_path=str(Path(audio_output.path).resolve()),
                duration_sec=audio_output.duration_sec,
                updated_at=utc_now(),
            )
            write_manifest(updated, self.jobs.manifest_path(job_id))
            completed = self.jobs.transition(job_id, JobState.COMPLETED)
            emit({"job_id": job_id, "state": JobState.COMPLETED.value, "message": "Mock 音檔已完成"})
            return JobOutcome(
                job_id,
                completed.state,
                title,
                Path(audio_output.path),
                audio_output.duration_sec,
                audio_output.warnings,
            )
        except JobCancelled:
            self._mark_cancelled(job_id, current_segment)
            manifest = self.jobs.load(job_id)
            return JobOutcome(job_id, manifest.state, self._title(manifest), None, None)
        except Exception as exc:
            self._mark_failed(job_id, current_segment, self._error_code(exc))
            raise

    def _resolve_story(self, job_id: str, manifest: JobManifest, input_text: str, cancel_event: threading.Event) -> StoryResult:
        if cancel_event.is_set():
            raise JobCancelled("cancel requested")
        key = self.cache.story_key_for_manifest(
            manifest,
            model_version="mock-llm-v1",
            processor_version="story-validation-v1",
        )

        def create_story() -> bytes:
            if manifest.request.processing_mode is ProcessingMode.GENERATE:
                topic = validate_topic(input_text)
                request = StoryRequest(
                    topic=topic,
                    duration_min=manifest.request.duration_min,
                    locale=manifest.request.locale,
                    prompt_version=manifest.request.prompt_version,
                )
                story = self.story_service.generate(request)
                story.validate_generated_phases()
                StoryValidator().validate(story)
                return _serialize_story(story)

            segments: list[StorySegment] = []
            for index in range(len(manifest.segments)):
                if cancel_event.is_set():
                    raise JobCancelled("cancel requested")
                source_segment = self.jobs.get_segment(job_id, index)
                polished = self.story_service.polish_text(source_segment.text, cancel_event=cancel_event)
                segments.append(StorySegment(index=index, text=polished))
            story = StoryResult(
                title=f"{self._import_title(manifest.request)}（修飾版）",
                language="zh-TW",
                segments=tuple(segments),
                metadata={"source": "local-mock-polish", "manual_review_required": True},
            )
            StoryValidator().validate(story)
            return _serialize_story(story)

        resolution = self.cache.resolve_story(job_id, key, create_story)
        story = _deserialize_story(resolution.path.read_bytes())
        if manifest.request.processing_mode is ProcessingMode.GENERATE:
            story.validate_generated_phases()
        StoryValidator().validate(story)
        return story

    def _make_mock_tts(self, duration_sec: float) -> TTSService:
        return TTSService(MockTTSAdapter(duration_sec=max(duration_sec, 0.05)))

    def _move_to_generation(self, manifest: JobManifest) -> JobManifest:
        state = manifest.state
        if state in {JobState.CREATED, JobState.FAILED, JobState.CANCELLED}:
            return self.jobs.transition(manifest.job_id, JobState.GENERATING)
        return manifest

    def _mark_cancelled(self, job_id: str, segment_index: int | None) -> None:
        try:
            manifest = self.jobs.load(job_id)
            if segment_index is not None and manifest.segments[segment_index].state is SegmentState.RUNNING:
                self.jobs.set_segment_state(job_id, segment_index, SegmentState.PENDING)
            manifest = self.jobs.load(job_id)
            if manifest.state not in {JobState.COMPLETED, JobState.FAILED, JobState.CANCELLED}:
                if manifest.state is not JobState.CANCEL_REQUESTED:
                    self.jobs.transition(job_id, JobState.CANCEL_REQUESTED)
                self.jobs.transition(job_id, JobState.CANCELLED)
        except (OSError, ValueError, IndexError):
            return

    def _mark_failed(self, job_id: str, segment_index: int | None, code: str) -> None:
        try:
            manifest = self.jobs.load(job_id)
            if segment_index is not None and manifest.segments[segment_index].state is SegmentState.RUNNING:
                self.jobs.set_segment_state(job_id, segment_index, SegmentState.FAILED, error_code=code)
            manifest = self.jobs.load(job_id)
            if manifest.state not in {JobState.COMPLETED, JobState.FAILED, JobState.CANCELLED}:
                failed = replace(manifest, state=transition_job(manifest.state, JobState.FAILED), error_code=code, updated_at=utc_now())
                write_manifest(failed, self.jobs.manifest_path(job_id))
        except (OSError, ValueError, IndexError):
            return

    @staticmethod
    def _error_code(exc: BaseException) -> str:
        code = getattr(exc, "error_code", None)
        if isinstance(code, str) and code:
            return code
        code = getattr(exc, "code", None)
        if getattr(code, "value", None):
            return str(code.value)
        return type(exc).__name__.upper()

    @staticmethod
    def _title(manifest: JobManifest) -> str:
        return manifest.story.title if manifest.story else JobRunner._import_title(manifest.request)

    @staticmethod
    def _import_title(request: JobRequest) -> str:
        if request.source_path:
            return Path(request.source_path).stem or "匯入故事"
        return "匯入故事"

    @staticmethod
    def _segment_event(job_id: str, index: int, total: int, *, cache_hit: bool) -> dict[str, object]:
        return {
            "job_id": job_id,
            "state": JobState.SYNTHESIZING.value,
            "segment": index + 1,
            "total": total,
            "cache_hit": cache_hit,
            "message": f"片段 {index + 1}/{total} 音檔完成",
        }
