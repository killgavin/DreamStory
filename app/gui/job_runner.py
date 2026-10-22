"""Background-safe orchestration for story drafts, TTS jobs, and persisted recovery."""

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
from app.imports.text_source import segment_text
from app.llm.adapter import LLMGenerationService, OpenAICompatibleAdapter, RemoteAuthorization
from app.llm.fake import FakeLLMAdapter
from app.security.llm_credentials import LLMCredentialResolver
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
from app.tts.providers import AzureTTSAdapter, MOCK_SAMPLE_RATE, MockTTSAdapter
from app.tts.service import TTSService, make_tts_request


ProgressCallback = Callable[[dict[str, object]], None]
AzureKeyProvider = Callable[[], str | None]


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
    """Coordinate configured story and TTS services with persisted job recovery."""

    def __init__(
        self,
        paths: DreamStoryPaths,
        settings: AppSettings,
        *,
        job_store: JobStore | None = None,
        story_service: LLMGenerationService | None = None,
        audio_processor: AudioProcessor | None = None,
        tts_service_factory: Callable[[float], TTSService] | None = None,
        azure_transport: Callable | None = None,
    ) -> None:
        self.paths = paths
        self.settings = settings
        self.jobs = job_store or JobStore(paths.jobs_dir)
        self.cache = CrossJobCache(paths.local_root / "data" / "cache", paths.jobs_dir)
        self.router = RequestRouter()
        # Fake generation is available only when explicitly injected by callers.
        # Prompt generation without an injected provider uses configured LLM settings.
        self.story_service = story_service
        self.audio = audio_processor or AudioProcessor()
        self.tts_service_factory = tts_service_factory or self._make_mock_tts
        self.azure_transport = azure_transport

    def run(
        self,
        request: JobRequest,
        *,
        progress: ProgressCallback | None = None,
        cancel_event: threading.Event | None = None,
        azure_key_provider: AzureKeyProvider | None = None,
    ) -> JobOutcome:
        request.validate_ready_for_processing()
        if request.source_type is SourceType.PROMPT:
            raise ValueError("prompt requests must use generate_draft then synthesize_draft")
        manifest = self.jobs.create_job(request)
        if progress:
            progress({"job_id": manifest.job_id, "state": manifest.state.value, "message": "工作已建立"})
        return self._execute(
            manifest.job_id,
            progress=progress,
            cancel_event=cancel_event,
            azure_key_provider=azure_key_provider,
        )

    def generate_draft(
        self,
        request: JobRequest,
        *,
        authorization: RemoteAuthorization | None = None,
        progress: ProgressCallback | None = None,
        cancel_event: threading.Event | None = None,
    ) -> JobOutcome:
        """Create a prompt job, save its story, and stop before any TTS work."""
        request.validate_ready_for_processing()
        if request.source_type is not SourceType.PROMPT or request.processing_mode is not ProcessingMode.GENERATE:
            raise ValueError("draft generation requires a prompt/generate request")
        manifest = self.jobs.create_job(request)
        emit = progress or (lambda _event: None)
        emit({"job_id": manifest.job_id, "state": JobState.CREATED.value, "message": "工作已建立"})
        return self._generate_draft_for_job(
            manifest.job_id,
            authorization=authorization,
            progress=emit,
            cancel_event=cancel_event or threading.Event(),
        )

    def get_draft_text(self, job_id: str) -> str:
        """Return the persisted draft text in the same order shown by the editor."""
        story = self.jobs.get_job_story(job_id)
        if story is None:
            return ""
        return "".join(segment.text for segment in story.segments)

    def update_draft(self, job_id: str, editable_text: str) -> JobManifest:
        """Persist edited text as the canonical story and invalidate old segments."""
        if not isinstance(editable_text, str) or not editable_text.strip():
            raise ValueError("draft text cannot be empty")
        manifest = self.jobs.load(job_id)
        if manifest.request.source_type is not SourceType.PROMPT or manifest.story is None:
            raise ValueError("job does not have a generated draft")
        if manifest.state is JobState.COMPLETED:
            raise ValueError("completed jobs cannot be edited")
        if editable_text == self.get_draft_text(job_id):
            return manifest
        chunks = segment_text(editable_text, self.jobs.segment_chars)
        updated_story = StoryResult(
            title=manifest.story.title,
            language=manifest.story.language,
            segments=tuple(StorySegment(index=chunk.index, text=chunk.text) for chunk in chunks),
            metadata=manifest.story.metadata,
        )
        StoryValidator().validate(updated_story)
        return self.jobs.save_edited_draft(job_id, updated_story)

    def synthesize_draft(
        self,
        job_id: str,
        editable_text: str,
        *,
        progress: ProgressCallback | None = None,
        cancel_event: threading.Event | None = None,
        azure_key_provider: AzureKeyProvider | None = None,
    ) -> JobOutcome:
        """Save the current editor text and synthesize it without invoking LLM."""
        manifest = self.jobs.load(job_id)
        if manifest.request.source_type is not SourceType.PROMPT or manifest.story is None:
            raise ValueError("job does not have a generated draft")
        manifest = self.update_draft(job_id, editable_text)
        if manifest.state is JobState.DRAFT_READY:
            self.jobs.transition(job_id, JobState.SEGMENTING)
        elif manifest.state not in {JobState.FAILED, JobState.CANCELLED, JobState.SEGMENTING, JobState.SYNTHESIZING}:
            raise ValueError(f"draft cannot be synthesized from {manifest.state.value}")
        return self._execute(
            job_id,
            progress=progress,
            cancel_event=cancel_event,
            azure_key_provider=azure_key_provider,
        )

    def resume(
        self,
        job_id: str,
        *,
        progress: ProgressCallback | None = None,
        cancel_event: threading.Event | None = None,
        azure_key_provider: AzureKeyProvider | None = None,
        authorization: RemoteAuthorization | None = None,
    ) -> JobOutcome:
        manifest = self.jobs.recover(job_id)
        if manifest.state is JobState.DRAFT_READY:
            return self._draft_outcome(manifest)
        if manifest.request.source_type is SourceType.PROMPT and manifest.story is None:
            return self._generate_draft_for_job(
                job_id,
                authorization=authorization,
                progress=progress or (lambda _event: None),
                cancel_event=cancel_event or threading.Event(),
            )
        return self._execute(
            job_id,
            progress=progress,
            cancel_event=cancel_event,
            azure_key_provider=azure_key_provider,
        )

    def _generate_draft_for_job(
        self,
        job_id: str,
        *,
        authorization: RemoteAuthorization | None,
        progress: ProgressCallback,
        cancel_event: threading.Event,
    ) -> JobOutcome:
        manifest = self.jobs.load(job_id)
        if manifest.story is not None:
            if manifest.state is JobState.DRAFT_READY:
                return self._draft_outcome(manifest)
            raise ValueError("a saved draft already exists; resume or synthesize it instead")
        if manifest.request.source_type is not SourceType.PROMPT:
            raise ValueError("only prompt jobs can generate a draft")
        try:
            service = self._story_service_for(manifest.request.processing_mode)
            if self.story_service is None:
                remote_settings = replace(self.settings.llm, mock_mode=False, allow_remote=True)
                if authorization is None or not authorization.permits(remote_settings):
                    from app.llm.adapter import LLMError, LLMErrorCode

                    raise LLMError(
                        LLMErrorCode.COST_POLICY_BLOCKED,
                        "remote generation requires explicit per-call authorization and verified NT$0 cost",
                    )
            manifest = self._move_to_generation(manifest)
            progress({"job_id": job_id, "state": JobState.GENERATING.value, "message": "準備故事文字"})
            story = self._resolve_story(
                job_id,
                manifest,
                manifest.request.content,
                cancel_event,
                authorization=authorization,
                story_service=service,
            )
            self.jobs.save_generated_story(job_id, story)
            self.jobs.transition(job_id, JobState.VALIDATING)
            ready = self.jobs.transition(job_id, JobState.DRAFT_READY)
            progress({"job_id": job_id, "state": JobState.DRAFT_READY.value, "message": "故事草稿已產生，可編輯後產生語音"})
            return self._draft_outcome(ready)
        except JobCancelled:
            self._mark_cancelled(job_id, None)
            return self._draft_outcome(self.jobs.load(job_id))
        except Exception as exc:
            self._mark_failed(job_id, None, self._error_code(exc))
            raise

    def _story_service_for(self, mode: ProcessingMode) -> LLMGenerationService:
        if self.story_service is not None:
            return self.story_service
        if mode is ProcessingMode.GENERATE:
            remote_settings = replace(self.settings.llm, mock_mode=False, allow_remote=True)
            resolver = LLMCredentialResolver(
                environment_variable_name=self.settings.llm.api_key_env_var,
            )
            return LLMGenerationService(
                OpenAICompatibleAdapter(remote_settings, credential_resolver=resolver)
            )
        # Existing local polish remains an explicit offline Mock operation.
        return LLMGenerationService(FakeLLMAdapter())

    @staticmethod
    def _draft_outcome(manifest: JobManifest) -> JobOutcome:
        return JobOutcome(
            manifest.job_id,
            manifest.state,
            manifest.story.title if manifest.story else JobRunner._import_title(manifest.request),
            Path(manifest.output_path) if manifest.output_path else None,
            manifest.duration_sec,
        )

    def _execute(
        self,
        job_id: str,
        *,
        progress: ProgressCallback | None,
        cancel_event: threading.Event | None,
        azure_key_provider: AzureKeyProvider | None,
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

            if manifest.request.processing_mode is ProcessingMode.GENERATE and story is None:
                raise RuntimeError("prompt job has no saved draft; retry generation explicitly")
            if manifest.request.processing_mode is ProcessingMode.POLISH and story is None:
                manifest = self._move_to_generation(manifest)
                emit({"job_id": job_id, "state": JobState.GENERATING.value, "message": "準備故事文字"})
                story = self._resolve_story(
                    job_id,
                    manifest,
                    route.text,
                    cancelled,
                    story_service=self._story_service_for(manifest.request.processing_mode),
                )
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
            segment_duration = (expected_duration / segment_count) if expected_duration else 1.0
            if self.settings.tts.provider == TTSProvider.MOCK.value:
                tts_service = self.tts_service_factory(segment_duration)
            else:
                if azure_key_provider is None:
                    raise RuntimeError("Azure Speech credentials were not prepared")
                tts_service = TTSService(
                    AzureTTSAdapter(
                        region=self.settings.tts.region,
                        key_provider=azure_key_provider,
                        transport=self.azure_transport,
                    )
                )
            staged_segments: list[Path] = []
            for index in range(segment_count):
                if cancelled.is_set():
                    raise JobCancelled("cancel requested")
                current_segment = index
                manifest = self.jobs.load(job_id)
                record = manifest.segments[index]
                final_segment = self.jobs.job_dir(job_id) / "segments" / f"{index:04d}.wav"
                segment = self.jobs.get_segment(job_id, index)
                provider = TTSProvider(self.settings.tts.provider)
                tts_request = make_tts_request(segment.text, manifest.request, provider)
                if provider is TTSProvider.MOCK:
                    parameters = {
                        "mock_duration_sec": round(segment_duration, 3),
                        "sample_rate": MOCK_SAMPLE_RATE,
                    }
                    cache_version = "mock-tts-v1"
                else:
                    parameters = {"region": self.settings.tts.region, "output_format": "riff-24khz-16bit-mono-pcm"}
                    cache_version = "azure-rest-v1"
                cache_key = self.cache.tts_key(
                    segment.text,
                    voice_id=tts_request.voice_id,
                    rate=tts_request.rate,
                    provider=provider.value,
                    parameters=parameters,
                    version=cache_version,
                )
                if (
                    record.state is SegmentState.DONE
                    and record.cache_key == cache_key
                    and record.file_path
                    and Path(record.file_path).is_file()
                ):
                    staged_segments.append(Path(record.file_path))
                    emit(self._segment_event(job_id, index, segment_count, cache_hit=True))
                    continue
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

    def _resolve_story(
        self,
        job_id: str,
        manifest: JobManifest,
        input_text: str,
        cancel_event: threading.Event,
        *,
        authorization: RemoteAuthorization | None = None,
        story_service: LLMGenerationService,
    ) -> StoryResult:
        if cancel_event.is_set():
            raise JobCancelled("cancel requested")
        key = self.cache.story_key_for_manifest(
            manifest,
            model_version=f"{self.settings.llm.provider}:{self.settings.llm.model}",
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
                story = story_service.generate(request, authorization=authorization)
                story.validate_generated_phases()
                StoryValidator().validate(story)
                return _serialize_story(story)

            segments: list[StorySegment] = []
            for index in range(len(manifest.segments)):
                if cancel_event.is_set():
                    raise JobCancelled("cancel requested")
                source_segment = self.jobs.get_segment(job_id, index)
                polished = story_service.polish_text(source_segment.text, cancel_event=cancel_event)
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
        if manifest.request.processing_mode is ProcessingMode.GENERATE and all(
            segment.phase is not None for segment in story.segments
        ):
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
