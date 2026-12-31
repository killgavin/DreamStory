"""Background-safe orchestration for story drafts, TTS jobs, and persisted recovery."""

from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import threading
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Callable, Protocol
from uuid import uuid4

from app.audio.bgm import BGM_VERSION, resolve_music_cue
from app.audio.processor import AudioProcessor
from app.audio.profile import (
    BEDTIME_AUDIO_PROFILE_VERSION,
    StageProsody,
    chunk_trailing_silence_ms,
    effective_rate,
    stage_prosody,
)
from app.config.paths import DreamStoryPaths
from app.config.settings import AppSettings
from app.core.atomic import replace_atomically
from app.core.cache import CrossJobCache, canonical_hash, revision_story_key
from app.core.manifest import write_manifest
from app.core.pipeline import JobStore, make_pronunciation_analysis_chunks
from app.imports.text_source import segment_text
from app.core.request_router import RequestRouter
from app.core.state import transition_job
from app.llm.adapter import (
    LLMError,
    LLMErrorCode,
    LLMGenerationService,
    OpenAICompatibleAdapter,
    RemoteAuthorization,
)
from app.llm.fake import FakeLLMAdapter
from app.security.llm_credentials import LLMCredentialResolver
from app.security.azure_speech_credentials import resolve_azure_region
from app.models import (
    IdiomResearch,
    JobManifest,
    JobRequest,
    JobState,
    LLMDiagnostics,
    NarrativeStyle,
    PronunciationAnalysisChunk,
    PronunciationAnalysisResult,
    PronunciationCandidate,
    PronunciationChunkRecord,
    PronunciationChunkState,
    PronunciationOverride,
    PronunciationRevisionPlan,
    ProcessingMode,
    ReviewStatus,
    SegmentState,
    SourceType,
    StoryKind,
    StoryPlan,
    StoryRequest,
    StoryResult,
    StorySegment,
    Storyboard,
    TTSProvider,
    TTSRequest,
    TTSResult,
    canonical_pronunciation_digest,
    safe_error_detail,
    to_primitive,
    utc_now,
)
from app.story.idiom_research import IdiomResearchService
from app.story.storyboard import (
    generate_storyboard,
    storyboard_to_markdown,
    validate_storyboard,
)
from app.story.validation import (
    IdiomStoryValidator,
    StoryValidator,
    previous_draft_payload,
    validate_topic,
)
from app.story.planning import (
    GENERATION_FLOW_VERSION,
    StoryPlanError,
    parse_story_plan,
    parse_structure_review,
    planning_system_prompt,
    planning_user_prompt,
    sentence_prosody_applies,
    structure_review_system_prompt,
    structure_review_user_prompt,
    substantive_text_reasons,
)
from app.story.prompts import story_processor_version
from app.story.prosody import (
    PROSODY_VERSION,
    parse_prosody_plan,
    prosody_system_prompt,
    prosody_user_prompt,
    segment_prosody_spans,
    story_snapshot_hash,
)
from app.story.text_format import (
    TEXT_FORMAT_VERSION_CURRENT,
    canonical_story_text,
    split_paragraphs,
    story_from_editor_text,
)
from app.tts.duration import LEGACY_PACING_POLICY_VERSION, pacing_policy_for_prompt_version
from app.tts.errors import TTSUnsupportedError
from app.tts.providers import (
    GEMINI_HTTP_TIMEOUT_SEC,
    GEMINI_MAX_GROUP_CHARS,
    GEMINI_MODEL,
    GEMINI_OVERRIDES_BLOCKED_MESSAGE,
    GEMINI_STYLE_VERSION,
    GEMINI_VOICES,
    AzureTTSAdapter,
    GeminiTTSAdapter,
    MOCK_SAMPLE_RATE,
    MockTTSAdapter,
    is_azure_voice_id,
)
from app.tts.chunking import gemini_groups, merge_wav_files, split_tts_request
from app.tts.service import TTSService, make_tts_request


ProgressCallback = Callable[[dict[str, object]], None]
AzureKeyProvider = Callable[[], str | None]
GeminiKeyProvider = Callable[[], str | None]


class PronunciationAnalyzer(Protocol):
    """Adapter contract for one authorization-gated pronunciation chunk."""

    def analyze_pronunciation_chunk(
        self,
        chunk: PronunciationAnalysisChunk,
        source_text_sha256: str,
        *,
        authorization: RemoteAuthorization,
        cancel_event: threading.Event | None = None,
    ) -> tuple[PronunciationCandidate, ...]:
        """Return source-checked suggestions for a single chunk."""
        ...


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


def _idiom_bedtime(manifest: JobManifest) -> bool:
    """Idiom bedtime is direct-metaphor fiction: no research anywhere."""
    return (
        manifest.request.story_kind is StoryKind.IDIOM
        and manifest.request.effective_narrative_style is NarrativeStyle.BEDTIME
    )


class JobRunner:
    """Coordinate configured story and TTS services with persisted job recovery."""

    # At most two automatic correction rounds for every generated mode
    # (specification 27 §9 for idiom; the same bound now covers original).
    MAX_STORY_REVISIONS = 2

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
        gemini_transport: Callable | None = None,
        pronunciation_analyzer: PronunciationAnalyzer | None = None,
        idiom_researcher: object | None = None,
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
        self.gemini_transport = gemini_transport
        self.pronunciation_analyzer = pronunciation_analyzer
        self.idiom_researcher = idiom_researcher

    def _is_recorded_gemini_voice(
        self, voice: str, recorded_provider: str | None
    ) -> bool:
        """Whether a manifest proves ``voice`` was its actual Gemini voice.

        A Gemini manifest carrying a prebuilt/configured voice, or a
        custom extension ID that is not Azure-shaped and is not one of
        the configured Azure candidates, records the actual voice and
        is reused even after the configured default changes. Older
        Gemini manifests could still carry the Azure UI voice (synthesis
        then used the configured Gemini voice), so Azure-shaped or
        Azure-candidate IDs are never treated as recorded Gemini voices.
        """
        if recorded_provider != TTSProvider.GEMINI.value or not voice:
            return False
        if voice in GEMINI_VOICES or voice == self.settings.tts.gemini_voice_id:
            return True
        return not (
            is_azure_voice_id(voice)
            or voice == self.settings.tts.voice_id
            or voice in self.settings.tts.voice_candidates
        )

    def resolve_gemini_voice(
        self,
        request_voice_id: str | None = None,
        *,
        recorded_provider: str | None = None,
    ) -> tuple[str, str | None]:
        """Resolve the Gemini voice and report any explicit fallback.

        Returns ``(voice_to_use, fallback_from)``. Honored voices are a
        Gemini prebuilt voice, the configured ``gemini_voice_id``
        (including an Azure-shaped custom extension ID entered in
        settings), or a custom voice proven by a Gemini manifest (see
        ``_is_recorded_gemini_voice``). Anything else -- an old Azure
        voice, an unrecorded unknown ID, or a blank value -- falls back
        to the configured Gemini voice; ``fallback_from`` carries the
        original ID (or ``""`` for blank) so the UI can show the change
        in the fee confirmation instead of falling back silently.
        Resolving never writes back to settings.
        """
        configured = self.settings.tts.gemini_voice_id
        voice = (request_voice_id or "").strip()
        if (
            voice in GEMINI_VOICES
            or voice == configured
            or self._is_recorded_gemini_voice(voice, recorded_provider)
        ):
            return voice, None
        return configured, voice

    def _gemini_voice_id(
        self,
        request_voice_id: str | None = None,
        *,
        recorded_provider: str | None = None,
    ) -> str:
        return self.resolve_gemini_voice(
            request_voice_id, recorded_provider=recorded_provider
        )[0]

    def _gemini_group_cache_key(self, group, voice_id: str) -> str:
        """The one cache key shared by fee preview and synthesis."""
        return self.cache.tts_key(
            group.text,
            voice_id=voice_id,
            rate=1.0,
            provider=TTSProvider.GEMINI.value,
            parameters={"model": GEMINI_MODEL, "style_version": GEMINI_STYLE_VERSION,
                        "output_format": "wav-24khz",
                        "group_segments": list(group.segment_indices)},
            version="gemini-rest-v1")

    def _polished_segment_texts(self, source_texts) -> list[str]:
        """Segment texts a POLISH import will synthesize (mock polish)."""
        texts: list[str] = []
        for text in source_texts:
            texts.extend(split_paragraphs(text.strip()))
        return texts

    def _gemini_segment_texts_for_job(self, job_id: str) -> list[str]:
        """Persisted segment texts exactly as synthesis will read them."""
        manifest = self.jobs.load(job_id)
        if manifest.story is not None:
            return [segment.text for segment in manifest.story.segments]
        texts = [
            self.jobs.get_segment(job_id, index).text
            for index in range(len(manifest.segments))
        ]
        if manifest.request.processing_mode is ProcessingMode.POLISH:
            return self._polished_segment_texts(texts)
        return texts

    def gemini_paid_call_count(
        self,
        text: str = "",
        voice_id: str | None = None,
        *,
        recorded_provider: str | None = None,
        job_id: str | None = None,
        segment_texts=None,
        processing_mode: ProcessingMode | None = None,
        draft_text: str | None = None,
    ) -> int:
        """Actual cache-miss calls, grouped exactly as synthesis groups.

        The segment source must match the work that will run: a history
        job reads its persisted segments (never the possibly blank or
        unrelated editor), a generated draft is validated into the same
        story segments ``synthesize_draft`` will persist (edited text
        re-segments, unedited text keeps the manifest segments and
        format), and a new import is cut with the same ``segment_text``
        bounds JobStore applies at creation (4000 chars), so an
        11,000-char single paragraph previews as the 3 groups synthesis
        will dispatch -- not the 2 a paragraph-only split suggests.
        Completed segment records with the same key/file also count as
        hits, mirroring ``_synthesize_gemini_groups`` resume behaviour;
        repeated segment indices (oversize single segment) never count
        as manifest hits, only per-group cross-job cache hits.
        """
        records = None
        if job_id is not None and draft_text is not None:
            manifest = self.jobs.load(job_id)
            try:
                story = self._validated_edited_story(manifest, draft_text)
            except (ValueError, TypeError):
                # Synthesis will surface the validation error; preview
                # with the typed paragraphs so the fee dialog ordering
                # stays as before instead of crashing the GUI thread.
                segment_texts = list(split_paragraphs(draft_text))
            else:
                segment_texts = [segment.text for segment in story.segments]
                # Records align only for an unedited, not-yet-completed
                # draft synthesizing in place. Edited text invalidates
                # them, and a completed work spawns a child with fresh
                # records (cross-job cache hits still count below).
                if story == manifest.story and manifest.state is not JobState.COMPLETED:
                    records = manifest.segments
        elif job_id is not None:
            manifest = self.jobs.load(job_id)
            segment_texts = self._gemini_segment_texts_for_job(job_id)
            records = manifest.segments
            # Records only align with segment texts when no polish
            # re-segmentation happened between persistence and synthesis:
            # an unsaved POLISH job rebuilds fresh records when the
            # polished story is saved, so old records prove nothing.
            if manifest.story is None and (
                manifest.request.processing_mode is ProcessingMode.POLISH
            ):
                records = None
            if records is not None and len(records) != len(segment_texts):
                records = None
        elif segment_texts is None:
            chunks = [chunk.text for chunk in segment_text(text, self.jobs.segment_chars)]
            segment_texts = (
                self._polished_segment_texts(chunks)
                if processing_mode is ProcessingMode.POLISH
                else chunks
            )
        segment_texts = list(segment_texts)
        if not any(part.strip() for part in segment_texts):
            return 0
        voice = self._gemini_voice_id(voice_id, recorded_provider=recorded_provider)
        groups = gemini_groups(segment_texts, max_chars=GEMINI_MAX_GROUP_CHARS)
        index_group_counts: dict[int, int] = {}
        for group in groups:
            for index in set(group.segment_indices):
                index_group_counts[index] = index_group_counts.get(index, 0) + 1
        misses = 0
        for group in groups:
            key = self._gemini_group_cache_key(group, voice)
            if records is not None and not any(
                index_group_counts[index] > 1 for index in group.segment_indices
            ) and all(
                records[index].state is SegmentState.DONE
                and records[index].cache_key == key
                and records[index].file_path
                and Path(records[index].file_path).is_file()
                for index in group.segment_indices
            ):
                continue
            if self.cache.get("tts", key) is None:
                misses += 1
        return misses

    def run(
        self,
        request: JobRequest,
        *,
        progress: ProgressCallback | None = None,
        cancel_event: threading.Event | None = None,
        azure_key_provider: AzureKeyProvider | None = None,
        gemini_key_provider: GeminiKeyProvider | None = None,
        gemini_authorized_calls: int = 0,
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
            gemini_key_provider=gemini_key_provider,
            gemini_authorized_calls=gemini_authorized_calls,
        )

    def generate_draft(
        self,
        request: JobRequest,
        *,
        authorization: RemoteAuthorization | None = None,
        progress: ProgressCallback | None = None,
        cancel_event: threading.Event | None = None,
        research: IdiomResearch | None = None,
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
            research=research,
        )

    def get_draft_text(self, job_id: str) -> str:
        """Return the persisted draft text in the same order shown by the editor."""
        story = self.jobs.get_job_story(job_id)
        if story is None:
            return ""
        return canonical_story_text(story, self.jobs.load(job_id).text_format_version)

    def prepare_pronunciation_review(self, request: JobRequest) -> JobManifest:
        """Persist imported text once so review and later synthesis share one job."""
        request.validate_ready_for_processing()
        if request.source_type is SourceType.PROMPT or request.processing_mode is not ProcessingMode.DIRECT:
            raise ValueError("pronunciation review preparation requires an imported direct-text request")
        manifest = self.jobs.create_job(request)
        return self.jobs.transition(manifest.job_id, JobState.DRAFT_READY)

    def prepare_polished_pronunciation_review(
        self,
        request: JobRequest,
        *,
        progress: ProgressCallback | None = None,
        cancel_event: threading.Event | None = None,
    ) -> JobManifest:
        """Save a local Mock-polished draft before pronunciation review or TTS."""
        request.validate_ready_for_processing()
        if request.source_type is SourceType.PROMPT or request.processing_mode is not ProcessingMode.POLISH:
            raise ValueError("polished review preparation requires an imported polish-mode request")

        manifest = self.jobs.create_job(request)
        cancelled = cancel_event or threading.Event()
        emit = progress or (lambda _event: None)
        try:
            manifest = self.jobs.transition(manifest.job_id, JobState.GENERATING)
            emit({"job_id": manifest.job_id, "state": JobState.GENERATING.value, "message": "準備本機修飾草稿"})

            # This preparation path must remain offline even when a caller injects
            # another story provider for unrelated generation work. A supplied
            # FakeLLMAdapter is safe and useful for deterministic local testing.
            provider = getattr(self.story_service, "provider", None)
            service = (
                self.story_service
                if isinstance(provider, FakeLLMAdapter)
                else LLMGenerationService(FakeLLMAdapter())
            )
            segments: list[StorySegment] = []
            for index, _record in enumerate(manifest.segments):
                if cancelled.is_set():
                    raise JobCancelled("cancel requested")
                source_segment = self.jobs.get_segment(manifest.job_id, index)
                polished = service.polish_text(source_segment.text, cancel_event=cancelled)
                if cancelled.is_set():
                    raise JobCancelled("cancel requested")
                segments.append(StorySegment(index=index, text=polished))
                emit({
                    "job_id": manifest.job_id,
                    "phase": "local-polish",
                    "segment": index + 1,
                    "total": len(manifest.segments),
                })

            story = StoryResult(
                title=f"{self._import_title(request)}（修飾版）",
                language="zh-TW",
                segments=tuple(segments),
                metadata={"source": "local-mock-polish", "manual_review_required": True},
            )
            StoryValidator().validate(story)
            self.jobs.save_generated_story(manifest.job_id, story)
            self.jobs.transition(manifest.job_id, JobState.VALIDATING)
            ready = self.jobs.transition(manifest.job_id, JobState.DRAFT_READY)
            emit({"job_id": manifest.job_id, "state": JobState.DRAFT_READY.value, "message": "修飾草稿已保存，可校正發音"})
            return ready
        except JobCancelled:
            self._mark_cancelled(manifest.job_id, None)
            return self.jobs.load(manifest.job_id)
        except Exception as exc:
            self._mark_failed(manifest.job_id, None, self._error_code(exc), self._error_detail(exc), self._error_diagnostics(exc))
            raise

    def synthesize_prepared_job(
        self,
        job_id: str,
        *,
        progress: ProgressCallback | None = None,
        cancel_event: threading.Event | None = None,
        azure_key_provider: AzureKeyProvider | None = None,
        gemini_key_provider: GeminiKeyProvider | None = None,
        gemini_authorized_calls: int = 0,
    ) -> JobOutcome:
        """Synthesize an already persisted review job without creating a duplicate."""
        manifest = self.jobs.load(job_id)
        if manifest.state is JobState.DRAFT_READY:
            self.jobs.transition(job_id, JobState.SEGMENTING)
        return self._execute(
            job_id,
            progress=progress,
            cancel_event=cancel_event,
            azure_key_provider=azure_key_provider,
            gemini_key_provider=gemini_key_provider,
            gemini_authorized_calls=gemini_authorized_calls,
        )

    def get_pronunciation_snapshot(self, job_id: str) -> tuple[str, str]:
        """Return the current immutable TTS text and its SHA-256 identity."""
        return self.jobs.pronunciation_snapshot(job_id)

    def save_pronunciation_override(
        self, job_id: str, override: PronunciationOverride, *, replace_existing: bool = False
    ) -> JobManifest:
        """Persist one explicit position-bound pronunciation choice."""
        return self.jobs.save_pronunciation_override(job_id, override, replace_existing=replace_existing)

    def remove_pronunciation_override(self, job_id: str, start: int, end: int) -> JobManifest:
        """Deactivate the confirmed pronunciation choice at one source range."""
        return self.jobs.remove_pronunciation_override(job_id, start, end)

    def _pronunciation_analyzer(self) -> PronunciationAnalyzer:
        """Resolve the injected adapter or configured OpenAI-compatible adapter."""
        if self.pronunciation_analyzer is not None:
            return self.pronunciation_analyzer
        provider = getattr(self.story_service, "provider", None)
        if callable(getattr(provider, "analyze_pronunciation_chunk", None)):
            return provider  # type: ignore[return-value]
        remote_settings = replace(self.settings.llm, allow_remote=True)
        resolver = LLMCredentialResolver(environment_variable_name=self.settings.llm.api_key_env_var)
        return OpenAICompatibleAdapter(remote_settings, credential_resolver=resolver)

    def analyze_pronunciation(
        self,
        job_id: str,
        *,
        authorization_callback: Callable[[PronunciationAnalysisChunk, int, int], RemoteAuthorization | None],
        progress: ProgressCallback | None = None,
        cancel_event: threading.Event | None = None,
        persist: bool = True,
    ) -> PronunciationAnalysisResult:
        """Analyze bounded core chunks, requiring fresh authorization for each request.

        Set ``persist=False`` for output-history review so suggestions remain a
        local working copy and the completed parent manifest stays unchanged.
        """
        cancelled = cancel_event or threading.Event()
        emit = progress or (lambda _event: None)
        text, digest = self.jobs.pronunciation_snapshot(job_id)
        chunks = make_pronunciation_analysis_chunks(text)
        analyzer = self._pronunciation_analyzer()
        remote_settings = replace(self.settings.llm, allow_remote=True)
        records = [
            PronunciationChunkRecord(item.chunk_id, item.core_start, item.core_end)
            for item in chunks
        ]
        candidates: list[PronunciationCandidate] = []
        partial = False

        for index, chunk in enumerate(chunks):
            if cancelled.is_set():
                records[index:] = [
                    PronunciationChunkRecord(item.chunk_id, item.core_start, item.core_end, PronunciationChunkState.CANCELLED)
                    for item in chunks[index:]
                ]
                partial = True
                break
            authorization = authorization_callback(chunk, index + 1, len(chunks))
            if authorization is None:
                records[index:] = [
                    PronunciationChunkRecord(item.chunk_id, item.core_start, item.core_end, PronunciationChunkState.CANCELLED)
                    for item in chunks[index:]
                ]
                partial = True
                break
            if not isinstance(authorization, RemoteAuthorization) or not authorization.permits(remote_settings):
                records[index:] = [
                    PronunciationChunkRecord(item.chunk_id, item.core_start, item.core_end, PronunciationChunkState.CANCELLED)
                    for item in chunks[index:]
                ]
                partial = True
                break
            if cancelled.is_set():
                records[index:] = [
                    PronunciationChunkRecord(item.chunk_id, item.core_start, item.core_end, PronunciationChunkState.CANCELLED)
                    for item in chunks[index:]
                ]
                partial = True
                break
            current_text, current_digest = self.jobs.pronunciation_snapshot(job_id)
            if current_digest != digest or current_text != text:
                raise ValueError("pronunciation analysis snapshot changed; discard the stale result")
            emit({"job_id": job_id, "phase": "pronunciation-analysis", "chunk": index + 1, "total": len(chunks)})
            try:
                result = analyzer.analyze_pronunciation_chunk(
                    chunk,
                    digest,
                    authorization=authorization,
                    cancel_event=cancelled,
                )
                candidates.extend(result)
                records[index] = PronunciationChunkRecord(
                    chunk.chunk_id, chunk.core_start, chunk.core_end, PronunciationChunkState.COMPLETED
                )
            except Exception as exc:
                code = self._error_code(exc)
                detail = self._error_detail(exc)
                state = PronunciationChunkState.CANCELLED if cancelled.is_set() else PronunciationChunkState.FAILED
                records[index] = PronunciationChunkRecord(
                    chunk.chunk_id, chunk.core_start, chunk.core_end, state, error_code=code, error_detail=detail,
                )
                records[index + 1:] = [
                    PronunciationChunkRecord(item.chunk_id, item.core_start, item.core_end, PronunciationChunkState.CANCELLED)
                    for item in chunks[index + 1:]
                ]
                partial = True
                break

        # Dedupe verified locations only; unlocated suggestions remain distinct model output.
        unique: dict[tuple[object, ...], PronunciationCandidate] = {}
        for item in candidates:
            key = (item.start, item.end, item.reading_bopomofo, item.quote, item.target_character)
            unique.setdefault(key, item)
        result = PronunciationAnalysisResult(
            source_text_sha256=digest,
            candidates=tuple(unique.values()),
            chunks=tuple(records),
            partial=partial,
        )
        if persist:
            self.jobs.save_pronunciation_analysis(job_id, result)
        return result

    def preview_pronunciation(
        self,
        job_id: str,
        start: int,
        end: int,
        *,
        azure_key_provider: AzureKeyProvider | None = None,
        gemini_key_provider: GeminiKeyProvider | None = None,
        gemini_authorized_calls: int = 0,
        azure_cost_verified: bool = False,
        gemini_cost_verified: bool = False,
        cancel_event: threading.Event | None = None,
    ) -> Path:
        """Synthesize one selected source range without touching output or shared cache."""
        cancelled = cancel_event or threading.Event()
        if cancelled.is_set():
            raise JobCancelled("cancel requested")
        text, digest = self.jobs.pronunciation_snapshot(job_id)
        if isinstance(start, bool) or isinstance(end, bool) or not 0 <= start < end <= len(text):
            raise ValueError("pronunciation preview range is invalid")
        selected = text[start:end]
        manifest = self.jobs.load(job_id)
        local_overrides = []
        for item in manifest.pronunciation_overrides:
            if not item.active:
                continue
            if item.source_text_sha256 != digest or text[item.start:item.end] != item.matched_text:
                raise ValueError("confirmed pronunciation override belongs to a stale snapshot")
            overlaps = item.start < end and start < item.end
            if overlaps and not (start <= item.start and item.end <= end):
                raise ValueError("preview range splits a confirmed pronunciation word")
            if start <= item.start and item.end <= end:
                local_overrides.append(replace(item, start=item.start - start, end=item.end - start))
        provider = TTSProvider(manifest.tts_provider or self.settings.tts.provider)
        request = make_tts_request(
            selected,
            manifest.request,
            provider,
            pronunciation_overrides=tuple(local_overrides),
        )
        preview_dir = self.jobs.job_dir(job_id) / "previews"
        preview_dir.mkdir(parents=True, exist_ok=True)
        output = preview_dir / f"preview-{threading.get_ident()}-{uuid4().hex}.wav"
        if provider is TTSProvider.MOCK:
            service = self.tts_service_factory(1.0)
        elif provider is TTSProvider.GEMINI:
            if local_overrides:
                raise TTSUnsupportedError(GEMINI_OVERRIDES_BLOCKED_MESSAGE)
            if not gemini_cost_verified:
                raise ValueError("Gemini preview requires explicit paid-API confirmation")
            if gemini_key_provider is None:
                raise ValueError("Gemini credentials were not prepared")
            request = replace(
                request,
                voice_id=self._gemini_voice_id(
                    request.voice_id, recorded_provider=manifest.tts_provider
                ),
                rate=1.0,
            )
            service = TTSService(
                GeminiTTSAdapter(
                    key_provider=gemini_key_provider, transport=self.gemini_transport
                ),
                timeout_sec=GEMINI_HTTP_TIMEOUT_SEC + 30.0,
            )
        else:
            if not azure_cost_verified:
                raise ValueError("Azure preview requires verified NT$0 authorization")
            if azure_key_provider is None:
                raise ValueError("Azure Speech credentials were not prepared")
            region = manifest.tts_region or resolve_azure_region(self.settings.tts.region)
            service = TTSService(AzureTTSAdapter(region=region, key_provider=azure_key_provider, transport=self.azure_transport))
        try:
            if cancelled.is_set():
                raise JobCancelled("cancel requested")
            service.synthesize_segment(request, output)
            if cancelled.is_set():
                raise JobCancelled("cancel requested")
            return output
        except BaseException:
            try:
                output.unlink(missing_ok=True)
            except OSError:
                pass
            raise

    def cleanup_pronunciation_preview(self, job_id: str, path: str | Path) -> None:
        """Remove only the requested file beneath this job's preview directory."""
        preview_root = (self.jobs.job_dir(job_id) / "previews").resolve()
        target = Path(path).resolve()
        if not target.is_relative_to(preview_root) or not target.is_file():
            raise ValueError("preview cleanup target is outside its job preview directory")
        target.unlink(missing_ok=True)

    def plan_pronunciation_revision(
        self, parent_job_id: str, confirmed_overrides: tuple[PronunciationOverride, ...]
    ) -> PronunciationRevisionPlan:
        """Return a read-only estimate of safe reuse and regeneration work."""
        plan = self.jobs.plan_pronunciation_revision(parent_job_id, confirmed_overrides)
        parent = self.jobs.load(parent_job_id)
        effective_provider = parent.tts_provider or self.settings.tts.provider
        if (
            effective_provider == TTSProvider.AZURE.value
            and plan.regenerate_segment_indices
            and not plan.estimated_azure_calls
        ):
            # Legacy parents have no recorded provider, so the store plan
            # reports zero Azure calls; the effective provider still sends
            # Azure requests and must go through cost confirmation.
            plan = replace(
                plan, estimated_azure_calls=len(plan.regenerate_segment_indices)
            )
        return plan

    def create_pronunciation_revision(
        self,
        parent_job_id: str,
        confirmed_overrides: tuple[PronunciationOverride, ...],
        plan: PronunciationRevisionPlan,
        *,
        confirm_full_regeneration: bool = False,
        azure_cost_verified: bool = False,
        gemini_cost_verified: bool = False,
        azure_key_provider: AzureKeyProvider | None = None,
        gemini_key_provider: GeminiKeyProvider | None = None,
        gemini_authorized_calls: int = 0,
        progress: ProgressCallback | None = None,
        cancel_event: threading.Event | None = None,
    ) -> JobOutcome:
        """Create and execute a child revision, enforcing explicit full/paid-work gates."""
        current = self.plan_pronunciation_revision(parent_job_id, confirmed_overrides)
        if current != plan:
            raise ValueError("revision preview is stale; review the updated plan")
        if plan.requires_full_regeneration and not confirm_full_regeneration:
            raise ValueError("full pronunciation regeneration requires explicit confirmation")
        parent = self.jobs.load(parent_job_id)
        effective_provider = parent.tts_provider or self.settings.tts.provider
        if effective_provider == TTSProvider.GEMINI.value:
            # A pronunciation revision exists to apply overrides, which
            # Gemini cannot honour; block before creating any child job.
            raise TTSUnsupportedError(GEMINI_OVERRIDES_BLOCKED_MESSAGE)
        if effective_provider == TTSProvider.AZURE.value and plan.estimated_azure_calls > 0:
            if not azure_cost_verified or azure_key_provider is None:
                raise ValueError("Azure revision requires verified NT$0 authorization and credentials")
        child = self.jobs.create_pronunciation_revision_job(parent_job_id, confirmed_overrides, plan)
        return self._execute(
            child.job_id,
            progress=progress,
            cancel_event=cancel_event,
            azure_key_provider=azure_key_provider,
            gemini_key_provider=gemini_key_provider,
            gemini_authorized_calls=gemini_authorized_calls,
        )

    def list_revisions(self, parent_job_id: str) -> tuple[JobManifest, ...]:
        """List child versions in stable revision order for history views."""
        return self.jobs.list_revisions(parent_job_id)

    def generate_storyboard(self, job_id: str) -> Storyboard:
        """Build and persist a storyboard bound to the currently saved story.

        Core logic: the board is derived deterministically from the saved story
        text, so editing the story later makes the stored board stale (the
        manifest drops it on save and ``storyboard_is_current`` reports False).
        Key risk: never mix shots from one version with narration from another.
        """
        manifest = self.jobs.load(job_id)
        story = self.jobs.get_job_story(job_id)
        if story is None:
            raise ValueError("job does not have a saved story")
        board = generate_storyboard(
            story,
            rate=manifest.request.rate,
            prompt_version=manifest.request.prompt_version,
            story_kind=manifest.request.story_kind.value,
            text_format_version=manifest.text_format_version,
        )
        validate_storyboard(story, board, manifest.text_format_version)
        self.jobs.save_storyboard(job_id, board)
        return board

    def get_storyboard(self, job_id: str) -> Storyboard | None:
        """Return the stored storyboard only if it still matches the saved story."""
        from app.story.storyboard import storyboard_is_current

        manifest = self.jobs.load(job_id)
        story = self.jobs.get_job_story(job_id)
        if story is None or manifest.storyboard is None:
            return None
        return manifest.storyboard if storyboard_is_current(story, manifest.storyboard, manifest.text_format_version) else None

    def export_storyboard_markdown(self, job_id: str, target: str | Path) -> Path:
        """Write the current storyboard as deterministic Markdown for review/export."""
        manifest = self.jobs.load(job_id)
        story = self.jobs.get_job_story(job_id)
        if story is None:
            raise ValueError("job does not have a saved story")
        board = self.get_storyboard(job_id)
        if board is None:
            raise ValueError("no current storyboard; generate one from the saved story first")
        path = Path(target)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(storyboard_to_markdown(board, title=story.title), encoding="utf-8", newline="\n")
        return path

    def _validated_edited_story(self, manifest: JobManifest, editable_text: str) -> StoryResult:
        """Validate editor text into a story without persisting anything."""
        if not isinstance(editable_text, str) or not editable_text.strip():
            raise ValueError("draft text cannot be empty")
        if manifest.story is None:
            raise ValueError("job does not have a generated draft")
        if editable_text == canonical_story_text(manifest.story, manifest.text_format_version):
            return manifest.story
        # Edited text is new text: paragraphs the user typed become
        # segments under the current (v2) format contract.
        updated_story = story_from_editor_text(manifest.story, editable_text)
        if manifest.request.story_kind is StoryKind.IDIOM:
            # Edited drafts lose the generated phase split; only structural,
            # language and narration-purity checks may gate saving here.
            IdiomStoryValidator(manifest.request.effective_narrative_style).validate(updated_story)
        else:
            StoryValidator().validate(updated_story)
        return updated_story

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
        updated_story = self._validated_edited_story(manifest, editable_text)
        return self.jobs.save_edited_draft(job_id, updated_story)

    def synthesize_draft(
        self,
        job_id: str,
        editable_text: str,
        *,
        voice_id: str | None = None,
        rate: float | None = None,
        progress: ProgressCallback | None = None,
        cancel_event: threading.Event | None = None,
        azure_key_provider: AzureKeyProvider | None = None,
        gemini_key_provider: GeminiKeyProvider | None = None,
        gemini_authorized_calls: int = 0,
    ) -> JobOutcome:
        """Synthesize the editor text, applying the UI voice/rate selection.

        Core logic: a not-yet-completed draft synthesizes in place; a
        completed work spawns a revision child (parent MP3/manifest kept),
        so the button can be pressed repeatedly after switching voice or
        speed. Same text/voice/rate reuses the cross-job TTS cache.
        Key risk: pronunciation overrides bound to the old text are kept
        only when the canonical text hash is unchanged.  Any edit
        deactivates them all (with a warning to re-set them): matching
        characters at the same offset do not prove the same word
        （銀行→步行 keeps 「行」 but changes its reading), so span
        matching must never re-bind an override to edited text.  This
        matches the edit-save path, which also deactivates on hash change.
        """
        manifest = self.jobs.load(job_id)
        if manifest.request.source_type is not SourceType.PROMPT or manifest.story is None:
            raise ValueError("job does not have a generated draft")
        if manifest.state is JobState.COMPLETED:
            story = self._validated_edited_story(manifest, editable_text)
            request = replace(
                manifest.request,
                voice_id=voice_id if voice_id is not None else manifest.request.voice_id,
                rate=rate if rate is not None else manifest.request.rate,
            )
            canonical = canonical_story_text(
                story,
                manifest.text_format_version if story == manifest.story else TEXT_FORMAT_VERSION_CURRENT,
            )
            digest = hashlib.sha256(canonical.encode("utf-8")).hexdigest()
            text_unchanged = digest == manifest.source_text_sha256
            overrides: list[PronunciationOverride] = []
            dropped = 0
            for item in manifest.pronunciation_overrides:
                if not item.active or text_unchanged:
                    overrides.append(item)
                else:
                    overrides.append(replace(item, active=False))
                    dropped += 1
            if self.settings.tts.provider == TTSProvider.GEMINI.value and any(
                item.active for item in overrides
            ):
                # Block before creating a child job that can only fail.
                raise TTSUnsupportedError(GEMINI_OVERRIDES_BLOCKED_MESSAGE)
            child = self.jobs.create_resynthesis_revision_job(
                job_id,
                story=story,
                request=request,
                pronunciation_overrides=tuple(overrides),
            )
            if progress:
                progress({
                    "job_id": child.job_id,
                    "state": child.state.value,
                    "message": f"建立修正版 #{child.revision_number} 重新產生語音",
                })
            # The revision child starts with no recorded provider; carry
            # the parent's proof only when the selected voice is exactly
            # the parent's recorded actual Gemini voice.
            recorded_provider = (
                manifest.tts_provider
                if request.voice_id == manifest.request.voice_id
                else None
            )
            outcome = self._execute(
                child.job_id,
                progress=progress,
                cancel_event=cancel_event,
                azure_key_provider=azure_key_provider,
                gemini_key_provider=gemini_key_provider,
                gemini_authorized_calls=gemini_authorized_calls,
                gemini_recorded_provider=recorded_provider,
            )
            if dropped:
                outcome = replace(
                    outcome,
                    warnings=outcome.warnings + (
                        f"{dropped} 個發音設定因文字已修改未套用到新版本（已保留為停用紀錄，請重新設定發音）。",
                    ),
                )
            return outcome
        manifest = self.update_draft(job_id, editable_text)
        if voice_id is not None or rate is not None:
            manifest = self.jobs.update_request_voice_rate(job_id, voice_id=voice_id, rate=rate)
        if manifest.state is JobState.DRAFT_READY:
            self.jobs.transition(job_id, JobState.SEGMENTING)
        elif manifest.state not in {JobState.FAILED, JobState.CANCELLED, JobState.SEGMENTING, JobState.SYNTHESIZING}:
            raise ValueError(f"draft cannot be synthesized from {manifest.state.value}")
        return self._execute(
            job_id,
            progress=progress,
            cancel_event=cancel_event,
            azure_key_provider=azure_key_provider,
            gemini_key_provider=gemini_key_provider,
            gemini_authorized_calls=gemini_authorized_calls,
        )

    def resume(
        self,
        job_id: str,
        *,
        progress: ProgressCallback | None = None,
        cancel_event: threading.Event | None = None,
        azure_key_provider: AzureKeyProvider | None = None,
        gemini_key_provider: GeminiKeyProvider | None = None,
        gemini_authorized_calls: int = 0,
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
            gemini_key_provider=gemini_key_provider,
            gemini_authorized_calls=gemini_authorized_calls,
        )

    def _generate_draft_for_job(
        self,
        job_id: str,
        *,
        authorization: RemoteAuthorization | None,
        progress: ProgressCallback,
        cancel_event: threading.Event,
        research: IdiomResearch | None = None,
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
                remote_settings = replace(self.settings.llm, allow_remote=True)
                if authorization is None or not authorization.permits(remote_settings):
                    raise LLMError(
                        LLMErrorCode.COST_POLICY_BLOCKED,
                        "remote generation requires explicit per-call authorization and verified NT$0 cost",
                    )
            if (
                manifest.request.story_kind is StoryKind.IDIOM
                and manifest.request.effective_narrative_style is not NarrativeStyle.BEDTIME
            ):
                manifest = self._research_idiom_job(
                    job_id,
                    manifest,
                    research=research,
                    authorization=authorization,
                    progress=progress,
                    cancel_event=cancel_event,
                )
            manifest = self._move_to_generation(manifest)
            manifest = self._plan_story_job(
                job_id,
                manifest,
                authorization=authorization,
                story_service=service,
                progress=progress,
                cancel_event=cancel_event,
            )
            story, final_review = self._generate_reviewed_story(
                job_id,
                manifest,
                cancel_event,
                authorization=authorization,
                story_service=service,
                progress=progress,
            )
            self.jobs.save_generated_story(job_id, story)
            self.jobs.transition(job_id, JobState.VALIDATING)
            self._save_story_review(job_id, progress, final_review=final_review)
            self._plan_sentence_prosody(
                job_id,
                authorization=authorization,
                story_service=service,
                progress=progress,
                cancel_event=cancel_event,
            )
            ready = self.jobs.transition(job_id, JobState.DRAFT_READY)
            progress({"job_id": job_id, "state": JobState.DRAFT_READY.value, "message": "故事草稿已產生，可編輯後產生語音"})
            return self._draft_outcome(ready)
        except JobCancelled:
            self._mark_cancelled(job_id, None)
            return self._draft_outcome(self.jobs.load(job_id))
        except Exception as exc:
            self._mark_failed(job_id, None, self._error_code(exc), self._error_detail(exc), self._error_diagnostics(exc))
            raise

    def _plan_sentence_prosody(
        self,
        job_id: str,
        *,
        authorization: RemoteAuthorization | None,
        story_service: LLMGenerationService,
        progress: ProgressCallback,
        cancel_event: threading.Event,
    ) -> None:
        """One sparse annotation call on the final story; failure falls back.

        Core logic: annotations bind to the saved snapshot hash, so edits
        invalidate them automatically. Any provider/parse failure keeps
        the stage-only profile instead of blocking the draft. Cancellation
        is never a fallback: a set cancel event or an LLM CANCELLED error
        propagates as JobCancelled so the job ends CANCELLED, not
        DRAFT_READY.
        """
        authorized = getattr(authorization, "sentence_prosody_authorized", None)
        if authorized is None:
            authorized = sentence_prosody_applies(
                self.settings.audio.sentence_prosody_enabled, self.settings.tts.provider
            )
        if not authorized:
            return
        manifest = self.jobs.load(job_id)
        if manifest.story is None or manifest.prosody is not None:
            return
        if cancel_event.is_set():
            raise JobCancelled("cancel requested")
        progress({
            "job_id": job_id,
            "state": JobState.VALIDATING.value,
            "message": "規劃句級朗讀韻律",
        })
        try:
            raw = story_service.complete_json(
                prosody_system_prompt(
                    bedtime=manifest.request.effective_narrative_style
                    is NarrativeStyle.BEDTIME
                ),
                prosody_user_prompt(manifest.story),
                authorization=authorization,
                cancel_event=cancel_event,
            )
            if cancel_event.is_set():
                raise JobCancelled("cancel requested")
            plan = parse_prosody_plan(raw, manifest.story, manifest.text_format_version)
        except JobCancelled:
            raise
        except Exception as exc:
            # The provider reports cooperative cancellation as an
            # LLMError(CANCELLED), and a cancel can also land while a
            # generic failure is in flight; neither may be swallowed
            # into the stage-only fallback.
            if cancel_event.is_set() or (
                isinstance(exc, LLMError) and exc.code is LLMErrorCode.CANCELLED
            ):
                raise JobCancelled("cancel requested") from None
            progress({
                "job_id": job_id,
                "state": JobState.VALIDATING.value,
                "message": "句級韻律標註失敗，改用階段韻律",
            })
            return
        if cancel_event.is_set():
            raise JobCancelled("cancel requested")
        if plan.annotations:
            self.jobs.save_prosody_plan(job_id, plan)

    def _plan_story_job(
        self,
        job_id: str,
        manifest: JobManifest,
        *,
        authorization: RemoteAuthorization | None,
        story_service: LLMGenerationService,
        progress: ProgressCallback,
        cancel_event: threading.Event,
    ) -> JobManifest:
        """Run topic reading + planning and persist the plan snapshot.

        Core logic: one planning call covers topic interpretation and the
        bedtime/idiom shape for every mode (no extra UI category, no extra
        call beyond the skeleton). A plan saved by an earlier attempt is
        reused so an explicit retry does not pay for planning twice.
        Key risk: an invalid plan fails the job loudly instead of steering
        writing and review with half a plan.
        """
        if manifest.plan is not None:
            progress({
                "job_id": job_id,
                "state": JobState.GENERATING.value,
                "message": "沿用已保存的故事規劃",
            })
            return manifest
        if cancel_event.is_set():
            raise JobCancelled("cancel requested")
        progress({
            "job_id": job_id,
            "state": JobState.GENERATING.value,
            "message": "判讀主題並規劃故事架構",
        })
        raw = story_service.complete_json(
            planning_system_prompt(),
            planning_user_prompt(
                topic=manifest.request.content,
                duration_min=manifest.request.duration_min,
                story_kind=manifest.request.story_kind,
                narrative_style=manifest.request.effective_narrative_style,
                research=None if _idiom_bedtime(manifest) else manifest.research,
            ),
            authorization=authorization,
            cancel_event=cancel_event,
        )
        if cancel_event.is_set():
            raise JobCancelled("cancel requested")
        plan = parse_story_plan(
            raw,
            story_kind=manifest.request.story_kind,
            narrative_style=manifest.request.effective_narrative_style,
            research=None if _idiom_bedtime(manifest) else manifest.research,
        )
        return self.jobs.save_plan(job_id, plan)

    def _generate_reviewed_story(
        self,
        job_id: str,
        manifest: JobManifest,
        cancel_event: threading.Event,
        *,
        authorization: RemoteAuthorization | None,
        story_service: LLMGenerationService,
        progress: ProgressCallback,
    ) -> tuple[StoryResult, tuple[ReviewStatus, tuple[str, ...]]]:
        """Write, structure-review, and revise within a bounded loop.

        Core logic: shared by original bedtime, idiom standard and idiom
        bedtime. At most ``MAX_STORY_REVISIONS`` extra attempts; only
        NEEDS_REVISION feeds its reasons into the next writing prompt, and
        each revision receives only the immediately previous draft (round 3
        gets round 2's draft, never round 1's and never the whole history).
        UNVERIFIED idiom research ends the loop without revision (it is not
        a story defect) and can never become PASS. The final reasons are
        always persisted with the draft.
        Key risk: this must never become an unbounded or cost-unbounded loop;
        worst case is 3 writing + 3 review calls (see planning.max_remote_llm_calls).
        """
        plan = manifest.plan
        notes: tuple[str, ...] = ()
        attempt = 0
        previous_story: StoryResult | None = None
        while True:
            if cancel_event.is_set():
                raise JobCancelled("cancel requested")
            progress({
                "job_id": job_id,
                "state": JobState.GENERATING.value,
                "message": "寫作故事草稿" if attempt == 0 else f"依審查意見修正故事，第 {attempt} 輪（最多 {self.MAX_STORY_REVISIONS} 輪）",
            })
            story = self._resolve_story(
                job_id,
                manifest,
                manifest.request.content,
                cancel_event,
                authorization=authorization,
                story_service=story_service,
                revision_notes=notes,
                attempt=attempt,
                plan=plan,
                previous_draft=previous_story,
            )
            progress({
                "job_id": job_id,
                "state": JobState.VALIDATING.value,
                "message": "架構審查故事草稿",
            })
            status, reasons = self._review_story_once(
                manifest,
                story,
                authorization=authorization,
                story_service=story_service,
                cancel_event=cancel_event,
            )
            if status is not ReviewStatus.NEEDS_REVISION or attempt >= self.MAX_STORY_REVISIONS:
                break
            previous_story = story
            attempt += 1
            notes = tuple(reasons)
        if status is ReviewStatus.NEEDS_REVISION:
            reasons = tuple(dict.fromkeys((*reasons, "已達自動修正上限，保留目前草稿供人工判斷。")))
        return story, (status, reasons)

    def _review_story_once(
        self,
        manifest: JobManifest,
        story: StoryResult,
        *,
        authorization: RemoteAuthorization | None,
        story_service: LLMGenerationService,
        cancel_event: threading.Event,
    ) -> tuple[ReviewStatus, tuple[str, ...]]:
        """Combine deterministic checks with one remote structure review.

        Core logic: idiom drafts keep the existing factual review (including
        UNVERIFIED handling); every mode adds local repeated/long-sentence
        checks and one structure-review call against the saved plan.
        Key risk: an invalid review payload becomes a revision reason, never
        a silent pass; provider failures still fail the job.
        """
        plan = manifest.plan
        revision_reasons: list[str] = []
        unverified_notes: tuple[str, ...] = ()
        if manifest.request.story_kind is StoryKind.IDIOM:
            validator = IdiomStoryValidator(manifest.request.effective_narrative_style)
            base_status, base_reasons = validator.review(story, None if _idiom_bedtime(manifest) else manifest.research)
            if base_status is ReviewStatus.NEEDS_REVISION:
                revision_reasons.extend(base_reasons)
            elif base_status is ReviewStatus.UNVERIFIED:
                unverified_notes = base_reasons
        # Local checks are levelled (specs/39): only ERROR findings (opening
        # meta, segment newline) drive bounded revision here. HINTs ride
        # along in the review prompt for judgement; METRIC statistics
        # (「的」 density, long/repeated sentences) never start a revision.
        revision_reasons.extend(substantive_text_reasons(
            story,
            # Bedtime openings go straight into the scene; standard idiom
            # keeps its unverified disclaimer, so it is exempt here.
            check_opening_meta=(
                manifest.request.effective_narrative_style is NarrativeStyle.BEDTIME
            ),
        ))

        if plan is not None:
            if cancel_event.is_set():
                raise JobCancelled("cancel requested")
            raw = story_service.complete_json(
                structure_review_system_prompt(
                    manifest.request.story_kind,
                    manifest.request.effective_narrative_style,
                ),
                structure_review_user_prompt(
                    story,
                    plan=plan,
                    story_kind=manifest.request.story_kind,
                    narrative_style=manifest.request.effective_narrative_style,
                    research=None if _idiom_bedtime(manifest) else manifest.research,
                ),
                authorization=authorization,
                cancel_event=cancel_event,
            )
            if cancel_event.is_set():
                raise JobCancelled("cancel requested")
            try:
                passed, review_reasons = parse_structure_review(raw)
            except StoryPlanError:
                passed, review_reasons = False, ("架構審查回傳格式無效，請依規劃重新檢查故事架構。",)
            if not passed:
                revision_reasons.extend(review_reasons)

        unique = tuple(dict.fromkeys(reason for reason in revision_reasons if reason))
        if unique:
            return ReviewStatus.NEEDS_REVISION, unique
        if unverified_notes:
            return ReviewStatus.UNVERIFIED, unverified_notes
        return ReviewStatus.PASS, ()

    def _save_story_review(
        self,
        job_id: str,
        progress: ProgressCallback,
        *,
        final_review: tuple[ReviewStatus, tuple[str, ...]],
    ) -> None:
        """Persist PASS/NEEDS_REVISION/UNVERIFIED for every generated mode."""
        status, reasons = final_review
        self.jobs.save_review(job_id, status, reasons)
        progress({
            "job_id": job_id,
            "state": JobState.VALIDATING.value,
            "message": f"故事審查：{status.value}",
        })

    def _research_idiom_job(
        self,
        job_id: str,
        manifest: JobManifest,
        *,
        research: IdiomResearch | None,
        authorization: RemoteAuthorization | None,
        progress: ProgressCallback,
        cancel_event: threading.Event,
    ) -> JobManifest:
        """Resolve and persist grounded idiom research before creative writing.

        Core logic: an explicitly supplied research object wins (offline tests
        and manual verification), otherwise a research provider is consulted;
        when neither is configured the job keeps an UNVERIFIED placeholder and
        the story is clearly not presented as verified.
        Key risk: research must be saved before generation so the cache key and
        the draft remain traceable to the exact evidence used.
        """
        if manifest.research is not None:
            return manifest
        if cancel_event.is_set():
            raise JobCancelled("cancel requested")
        progress({"job_id": job_id, "state": JobState.GENERATING.value, "message": "查證成語典故來源"})
        if research is not None:
            resolved = research
        else:
            resolved = self._idiom_researcher().research(
                manifest.request.content,
                authorization=authorization,
            )
        return self.jobs.save_research(job_id, resolved)

    def _idiom_researcher(self) -> object:
        """Return the configured researcher, wiring the remote model when needed.

        Core logic: an injected researcher (tests/offline) always wins; otherwise
        remote generation shares the same authorized OpenAI-compatible adapter,
        so research and writing use one provider and one per-call gate.
        Key risk: never fabricate sources locally — with no adapter the offline
        service returns an explicit UNVERIFIED placeholder.
        """
        if self.idiom_researcher is not None:
            return self.idiom_researcher
        if self.story_service is not None:
            return IdiomResearchService()
        remote_settings = replace(self.settings.llm, allow_remote=True)
        adapter = OpenAICompatibleAdapter(
            remote_settings,
            credential_resolver=LLMCredentialResolver(
                environment_variable_name=self.settings.llm.api_key_env_var,
            ),
        )
        return IdiomResearchService(adapter)

    def _story_service_for(self, mode: ProcessingMode) -> LLMGenerationService:
        if self.story_service is not None:
            return self.story_service
        if mode is ProcessingMode.GENERATE:
            remote_settings = replace(self.settings.llm, allow_remote=True)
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
        gemini_key_provider: GeminiKeyProvider | None = None,
        gemini_authorized_calls: int = 0,
        gemini_recorded_provider: str | None = None,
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
                if manifest.state in {JobState.CREATED, JobState.DRAFT_READY, JobState.FAILED, JobState.CANCELLED}:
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
            # Capture the recorded provider before _execute stamps the
            # selected provider onto the manifest: only the recorded
            # value can prove a custom voice was actually Gemini's.
            recorded_provider = gemini_recorded_provider or manifest.tts_provider
            selected_provider = TTSProvider(manifest.tts_provider or self.settings.tts.provider)
            if selected_provider is TTSProvider.GEMINI and any(
                item.active for item in manifest.pronunciation_overrides
            ):
                # Fail closed before any paid call; never silently ignore a
                # confirmed reading Gemini cannot honour (specs/42).
                raise TTSUnsupportedError(GEMINI_OVERRIDES_BLOCKED_MESSAGE)
            selected_region = (
                None
                if selected_provider is TTSProvider.GEMINI
                else manifest.tts_region
                or (
                    resolve_azure_region(self.settings.tts.region)
                    if selected_provider is TTSProvider.AZURE
                    else None
                )
            )
            if manifest.tts_provider != selected_provider.value or manifest.tts_region != selected_region:
                manifest = replace(
                    manifest,
                    tts_provider=selected_provider.value,
                    tts_region=selected_region,
                    updated_at=utc_now(),
                )
                write_manifest(manifest, self.jobs.manifest_path(job_id))
            segment_count = len(manifest.segments)
            if segment_count == 0:
                raise RuntimeError("job has no readable story segments")
            expected_duration = (
                float(manifest.request.duration_min * 60)
                if manifest.request.source_type is SourceType.PROMPT
                else None
            )
            segment_duration = (expected_duration / segment_count) if expected_duration else 1.0
            if selected_provider is TTSProvider.MOCK:
                tts_service = self.tts_service_factory(segment_duration)
            elif selected_provider is TTSProvider.GEMINI:
                if gemini_key_provider is None:
                    raise RuntimeError("Gemini credentials were not prepared")
                tts_service = TTSService(
                    GeminiTTSAdapter(
                        key_provider=gemini_key_provider,
                        transport=self.gemini_transport,
                    ),
                    timeout_sec=GEMINI_HTTP_TIMEOUT_SEC + 30.0,
                )
            else:
                if azure_key_provider is None:
                    raise RuntimeError("Azure Speech credentials were not prepared")
                tts_service = TTSService(
                    AzureTTSAdapter(
                        region=selected_region,
                        key_provider=azure_key_provider,
                        transport=self.azure_transport,
                    )
                )
            bedtime_profile = (
                manifest.request.effective_narrative_style is NarrativeStyle.BEDTIME
            )
            if selected_provider is TTSProvider.GEMINI:
                def _set_current_segment(index: int | None) -> None:
                    nonlocal current_segment
                    current_segment = index

                staged_segments, segment_gains_db = self._synthesize_gemini_groups(
                    job_id,
                    segment_count,
                    tts_service,
                    emit=emit,
                    cancelled=cancelled,
                    set_current_segment=_set_current_segment,
                    gemini_authorized_calls=gemini_authorized_calls,
                    recorded_provider=recorded_provider,
                )
            else:
                segment_gains_db: list[float] = []
                staged_segments: list[Path] = []
                for index in range(segment_count):
                    if cancelled.is_set():
                        raise JobCancelled("cancel requested")
                    current_segment = index
                    manifest = self.jobs.load(job_id)
                    record = manifest.segments[index]
                    final_segment = self.jobs.job_dir(job_id) / "segments" / f"{index:04d}.wav"
                    segment = self.jobs.get_segment(job_id, index)
                    provider = selected_provider
                    pronunciation_overrides = self.jobs.segment_overrides(job_id, index)
                    tts_request = make_tts_request(
                        segment.text,
                        manifest.request,
                        provider,
                        pronunciation_overrides=pronunciation_overrides,
                    )
                    prosody = (
                        stage_prosody(segment.phase, tts_request.voice_id)
                        if bedtime_profile
                        else None
                    )
                    segment_gains_db.append(prosody.gain_db if prosody else 0.0)
                    # Sentence prosody applies on top of the stage baseline
                    # (neutral baseline in standard mode). Annotations only
                    # apply to the exact snapshot they were planned for; any
                    # edit or legacy manifest falls back to stage-only.
                    base_prosody = prosody or StageProsody(1.0, 0.0, 0.0, 450, 280, 0)
                    sentence_spans = ()
                    if (
                        self.settings.audio.sentence_prosody_enabled
                        and manifest.prosody is not None
                        # Annotations from another prosody version use unit
                        # ids from older segmentation rules; fall back to
                        # the stage profile instead of rebinding them.
                        and manifest.prosody.version == PROSODY_VERSION
                        and manifest.story is not None
                        and index < len(manifest.story.segments)
                        and manifest.story.segments[index].text == segment.text
                        and manifest.prosody.story_sha256
                        == story_snapshot_hash(manifest.story, manifest.text_format_version)
                    ):
                        sentence_spans = segment_prosody_spans(
                            manifest.prosody,
                            manifest.story,
                            index,
                            user_rate=manifest.request.rate,
                            base=base_prosody,
                            contour_enabled=self.settings.audio.prosody_contour_enabled,
                        )
                    if sentence_spans:
                        tts_request = replace(
                            tts_request,
                            rate=effective_rate(manifest.request.rate, base_prosody),
                            pitch_percent=base_prosody.pitch_percent,
                            # Sentence pauses are explicit breaks in the spans;
                            # Sentenceboundary silence would stack on top.
                            sentence_silence_ms=0,
                            comma_silence_ms=base_prosody.comma_silence_ms,
                            trailing_silence_ms=base_prosody.paragraph_silence_ms,
                            prosody_spans=sentence_spans,
                            prosody_version=PROSODY_VERSION,
                        )
                    elif prosody is not None:
                        tts_request = replace(
                            tts_request,
                            rate=effective_rate(manifest.request.rate, prosody),
                            pitch_percent=prosody.pitch_percent,
                            sentence_silence_ms=prosody.sentence_silence_ms,
                            comma_silence_ms=prosody.comma_silence_ms,
                            trailing_silence_ms=prosody.paragraph_silence_ms,
                        )
                    # Long segments synthesize in ~500-char chunks so one Azure
                    # request never has to return minutes of audio inside the
                    # HTTP timeout; each chunk caches and retries on its own.
                    chunks = split_tts_request(tts_request)
                    if len(chunks) > 1 and (prosody is not None or sentence_spans):
                        # Paragraph pause after the last chunk only; earlier
                        # chunks get the sentence/comma pause their ending
                        # punctuation calls for, so boundaries do not run on.
                        # A sentence-prosody pause on the boundary replaces
                        # (never stacks with) that punctuation pause.
                        chunks = [
                            replace(
                                chunk,
                                request=replace(
                                    chunk.request,
                                    trailing_silence_ms=max(
                                        chunk_trailing_silence_ms(chunk.text, base_prosody),
                                        chunk.pause_extra_ms,
                                    ),
                                ),
                            )
                            if chunk.index < len(chunks) - 1 else chunk
                            for chunk in chunks
                        ]

                    def mock_chunk_duration(chunk) -> float:
                        share = len(chunk.text) / max(len(segment.text), 1)
                        base = segment_duration * share
                        if prosody is None and not sentence_spans:
                            return base
                        # Slower stage rate stretches speech; SSML pauses add
                        # on top.  Mock duration mirrors both so offline
                        # verification measures the same shape as Azure output.
                        if chunk.request.prosody_spans:
                            weighted = sum(
                                (span.end - span.start) / span.rate
                                for span in chunk.request.prosody_spans
                            )
                            covered = sum(
                                span.end - span.start for span in chunk.request.prosody_spans
                            )
                            rest = max(len(chunk.text) - covered, 0) / chunk.request.rate
                            effective = len(chunk.text) / max(weighted + rest, 1e-9)
                        else:
                            effective = chunk.request.rate
                        stretched = base * (manifest.request.rate / effective)
                        pauses = (
                            sum(chunk.text.count(mark) for mark in "。！？!?…")
                            * chunk.request.sentence_silence_ms
                            + sum(chunk.text.count(mark) for mark in "，、；：,;:")
                            * chunk.request.comma_silence_ms
                            + sum(span.pause_after_ms for span in chunk.request.prosody_spans)
                            + chunk.request.trailing_silence_ms
                        ) / 1000.0
                        return stretched + pauses
                    chunk_keys: list[str] = []
                    for chunk in chunks:
                        if provider is TTSProvider.MOCK:
                            parameters = {
                                "mock_duration_sec": round(mock_chunk_duration(chunk), 3),
                                "sample_rate": MOCK_SAMPLE_RATE,
                            }
                            cache_version = "mock-tts-v1"
                        else:
                            parameters = {"region": selected_region, "output_format": "riff-24khz-16bit-mono-pcm"}
                            cache_version = "azure-rest-v1"
                        if prosody is not None or chunk.request.prosody_spans:
                            # Prosody is part of audio identity; standard-mode
                            # parameters stay byte-identical to the legacy key
                            # when no sentence prosody applies.
                            parameters = {
                                **parameters,
                                "audio_profile": BEDTIME_AUDIO_PROFILE_VERSION,
                                "pitch_percent": chunk.request.pitch_percent,
                                "sentence_silence_ms": chunk.request.sentence_silence_ms,
                                "comma_silence_ms": chunk.request.comma_silence_ms,
                                "trailing_silence_ms": chunk.request.trailing_silence_ms,
                            }
                            if chunk.request.prosody_spans:
                                parameters = {
                                    **parameters,
                                    "sentence_prosody": PROSODY_VERSION,
                                    "prosody_spans": [
                                        [s.start, s.end, s.rate, s.pitch_percent,
                                         s.pause_after_ms, s.contour]
                                        for s in chunk.request.prosody_spans
                                    ],
                                    "prosody_pause_extra_ms": chunk.pause_extra_ms,
                                }
                        chunk_keys.append(
                            self.cache.tts_key(
                                chunk.text,
                                voice_id=chunk.request.voice_id,
                                rate=chunk.request.rate,
                                provider=provider.value,
                                parameters=parameters,
                                version=cache_version,
                                pronunciation_digest=canonical_pronunciation_digest(
                                    chunk.request.pronunciation_overrides,
                                    chunk.request.pronunciation_transform_version,
                                ),
                            )
                        )
                    # A single chunk keeps the legacy segment cache key; a
                    # multi-chunk segment records the hash of its chunk keys.
                    cache_key = (
                        chunk_keys[0]
                        if len(chunk_keys) == 1
                        else canonical_hash({"tts_chunk_keys": chunk_keys})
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

                    chunk_paths: list[Path] = []
                    all_cache_hit = True
                    for chunk, chunk_key in zip(chunks, chunk_keys):
                        if cancelled.is_set():
                            raise JobCancelled("cancel requested")
                        chunk_wav = work_dir / f"tts-{index:04d}-{chunk.index:02d}.wav"
                        if provider is TTSProvider.MOCK:
                            chunk_service = self.tts_service_factory(
                                max(mock_chunk_duration(chunk), 0.05)
                            )
                        else:
                            chunk_service = tts_service

                        def synthesize(
                            current_request=chunk.request,
                            destination=chunk_wav,
                            service=chunk_service,
                        ) -> Path:
                            result: TTSResult = service.synthesize_segment(
                                current_request, destination
                            )
                            return Path(result.path)

                        resolution = self.cache.resolve_tts(
                            job_id,
                            index,
                            chunk_key,
                            synthesize,
                            chunk_index=chunk.index if len(chunks) > 1 else None,
                        )
                        all_cache_hit = all_cache_hit and resolution.hit
                        chunk_paths.append(Path(resolution.path))
                        if len(chunks) > 1:
                            emit(
                                self._segment_event(
                                    job_id,
                                    index,
                                    segment_count,
                                    cache_hit=resolution.hit,
                                    chunk=chunk.index + 1,
                                    chunk_total=len(chunks),
                                )
                            )
                    if len(chunk_paths) == 1:
                        merged_wav = chunk_paths[0]
                    else:
                        merge_wav_files(chunk_paths, generated_wav)
                        merged_wav = generated_wav
                    final_segment.parent.mkdir(parents=True, exist_ok=True)
                    promoted_wav = work_dir / f"promote-{index:04d}.wav"
                    shutil.copyfile(merged_wav, promoted_wav)
                    self.jobs.commit_segment_artifact(job_id, index, promoted_wav, final_segment, cache_key=cache_key)
                    staged_segments.append(final_segment)
                    emit(self._segment_event(job_id, index, segment_count, cache_hit=all_cache_hit))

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
            bgm_enabled = self.settings.audio.background_music_enabled
            bgm_volume_db = self.settings.audio.background_music_volume_db
            if manifest.story is not None:
                bgm_story_text = canonical_story_text(manifest.story, manifest.text_format_version)
            else:
                # Imported/pasted text has no plan or phased story; keyword
                # fallback reads the TTS segment texts instead.
                try:
                    bgm_story_text = "".join(
                        self.jobs.get_segment(job_id, index).text for index in range(segment_count)
                    )
                except Exception:
                    bgm_story_text = ""
            if bgm_story_text:
                bgm_seed = hashlib.sha256(bgm_story_text.encode("utf-8")).hexdigest()
            else:
                # No readable text: never fall back to the shared
                # empty-string hash (every such story would get the
                # same theme).  Use the stored content hash, else the
                # revision root job id, else this job id.
                bgm_seed = manifest.source_text_sha256 or ""
                if not bgm_seed:
                    root_id = job_id
                    seen = {job_id}
                    parent_id = manifest.parent_job_id
                    while parent_id and parent_id not in seen:
                        seen.add(parent_id)
                        root_id = parent_id
                        try:
                            parent_id = self.jobs.load(parent_id).parent_job_id
                        except Exception:
                            break
                    bgm_seed = root_id
                emit({"job_id": job_id, "state": JobState.POSTPROCESSING.value,
                      "message": "背景音樂種子改用內容雜湊／根工作識別（無可讀文字）"})
            bgm_cue = resolve_music_cue(
                manifest.plan.music if manifest.plan is not None else None,
                bgm_story_text,
            )
            bgm_phase_fractions = self._phase_fractions(manifest)
            revision_suffix = f"-r{manifest.revision_number}" if manifest.parent_job_id else ""
            output_path = output_dir / (
                f"{_safe_stem(title)}-{job_id[:8]}{revision_suffix}"
                f"{'-bgm' if bgm_enabled else ''}.mp3"
            )
            emit({"job_id": job_id, "state": JobState.POSTPROCESSING.value, "message": "合併並驗證 MP3"})
            try:
                audio_output = self.audio.process_segments(
                    staged_segments,
                    output_path,
                    expected_duration_sec=expected_duration,
                    duration_tolerance=0.15,
                    background_music=bgm_enabled,
                    # Seed binds to story content, not job_id, so the
                    # same story keeps the same theme motif on re-mix.
background_music_seed=bgm_seed,
                    background_music_volume_db=bgm_volume_db,
                    background_music_cue=bgm_cue,
                    background_music_phase_fractions=bgm_phase_fractions,
                    background_music_small_problem=bool(
                        manifest.plan is not None and manifest.plan.small_problem
                    ),
                    bedtime_profile=bedtime_profile,
                    segment_gains_db=segment_gains_db,
                )
            except TypeError:
                # Injected legacy processors without BGM kwargs.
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
                background_music_enabled=bgm_enabled,
                background_music_version=BGM_VERSION if bgm_enabled else None,
                background_music_volume_db=bgm_volume_db if bgm_enabled else None,
                background_music_cue=bgm_cue if bgm_enabled else None,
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
            code = self._error_code(exc)
            self._mark_failed(job_id, current_segment, code, self._error_detail(exc), self._error_diagnostics(exc))
            raise

    def _synthesize_gemini_groups(
        self,
        job_id: str,
        segment_count: int,
        tts_service: TTSService,
        *,
        emit: ProgressCallback,
        cancelled: threading.Event,
        set_current_segment: Callable[[int | None], None],
        gemini_authorized_calls: int = 0,
        recorded_provider: str | None = None,
    ) -> tuple[list[Path], list[float]]:
        """Synthesize the whole story per Gemini group (specs/42).

        One call carries the whole story when it fits; longer stories split
        only at paragraph boundaries into large groups. Each group WAV is
        committed to the group's first segment record and every covered
        record shares the group cache key, so resume/recovery and the
        cross-job cache stay coherent without duplicating audio per
        paragraph. Per-segment bedtime gains are disabled on this path
        (the fixed style plus ending fade carry the settling); BGM phase
        fractions and loudness/EQ post-processing are unchanged. The UI
        Azure voice/rate do not apply: voice is ``_gemini_voice_id``-resolved and
        rate is fixed at 1.0 so a rate change never re-bills.
        """
        segment_texts = [
            self.jobs.get_segment(job_id, index).text
            for index in range(segment_count)
        ]
        groups = gemini_groups(segment_texts, max_chars=GEMINI_MAX_GROUP_CHARS)
        voice_id = self._gemini_voice_id(
            self.jobs.load(job_id).request.voice_id,
            recorded_provider=recorded_provider,
        )
        # An oversize single segment split into pieces shares one segment
        # record/file; those groups stage the distinct cache artifacts so
        # a later piece cannot overwrite an earlier staged piece.
        index_group_counts: dict[int, int] = {}
        for group in groups:
            for index in set(group.segment_indices):
                index_group_counts[index] = index_group_counts.get(index, 0) + 1
        staged: list[Path] = []
        # Single-operation paid-call budget (specs/42): every actual
        # dispatch (cache miss) consumes one confirmed call; exceeding
        # the confirmed count stops before any further paid request,
        # even if cache was invalidated after the fee dialog counted.
        dispatched = [0]
        for group in groups:
            if cancelled.is_set():
                raise JobCancelled("cancel requested")
            first_index = group.segment_indices[0]
            set_current_segment(first_index)
            cache_key = self._gemini_group_cache_key(group, voice_id)
            manifest = self.jobs.load(job_id)
            records = [manifest.segments[index] for index in group.segment_indices]
            repeated = any(
                index_group_counts[index] > 1 for index in group.segment_indices
            )
            if (
                not repeated
                and all(
                    record.state is SegmentState.DONE
                    and record.cache_key == cache_key
                    and record.file_path
                    and Path(record.file_path).is_file()
                    for record in records
                )
            ):
                staged.append(Path(records[0].file_path or ""))
                emit(self._segment_event(
                    job_id, group.segment_indices[-1], segment_count, cache_hit=True
                ))
                continue
            for index in group.segment_indices:
                record = self.jobs.load(job_id).segments[index]
                if record.state is SegmentState.DONE:
                    self.jobs.set_segment_state(job_id, index, SegmentState.PENDING)
                self.jobs.set_segment_state(
                    job_id, index, SegmentState.RUNNING, cache_key=cache_key
                )
            work_dir = self.jobs.job_dir(job_id) / "tmp"
            work_dir.mkdir(parents=True, exist_ok=True)
            group_wav = work_dir / f"tts-gemini-{first_index:04d}.wav"
            request = TTSRequest(
                text=group.text,
                voice_id=voice_id,
                rate=1.0,
                provider=TTSProvider.GEMINI,
            )

            def synthesize(
                current_request=request, destination=group_wav
            ) -> Path:
                if dispatched[0] >= max(0, int(gemini_authorized_calls)):
                    raise ValueError(
                        "Gemini 付費呼叫已達本次確認次數上限，已停止且未送出"
                        "額外請求；請重新確認費用後再產生。"
                    )
                dispatched[0] += 1
                result: TTSResult = tts_service.synthesize_segment(
                    current_request, destination
                )
                return Path(result.path)

            resolution = self.cache.resolve_tts(
                job_id, first_index, cache_key, synthesize
            )
            final_segment = (
                self.jobs.job_dir(job_id) / "segments" / f"{first_index:04d}.wav"
            )
            final_segment.parent.mkdir(parents=True, exist_ok=True)
            promoted_wav = work_dir / f"promote-gemini-{first_index:04d}.wav"
            shutil.copyfile(resolution.path, promoted_wav)
            self.jobs.commit_segment_artifact(
                job_id, first_index, promoted_wav, final_segment,
                cache_key=cache_key,
            )
            for index in group.segment_indices[1:]:
                # Covered paragraphs share the group artifact and key; the
                # staged list still carries the group WAV exactly once.
                self.jobs.set_segment_state(
                    job_id, index, SegmentState.DONE,
                    cache_key=cache_key, file_path=str(final_segment.resolve()),
                )
            staged.append(
                Path(resolution.path)
                if index_group_counts[first_index] > 1
                else final_segment
            )
            emit(self._segment_event(
                job_id, group.segment_indices[-1], segment_count,
                cache_hit=resolution.hit,
            ))
        set_current_segment(None)
        return staged, [0.0] * len(staged)

    @staticmethod
    def _phase_fractions(manifest: JobManifest) -> tuple[float, float, float, float] | None:
        """Story-phase shares from estimated seconds or text length.

        Returns None (processor defaults 20/45/25/10) when the story has
        no phased segments, e.g. imported text.
        """
        if manifest.story is None:
            return None
        weights = [0.0, 0.0, 0.0, 0.0]
        order = ("opening", "exploration", "winding_down", "ending")
        for segment in manifest.story.segments:
            if segment.phase is None:
                return None
            weights[order.index(segment.phase.value)] += segment.estimated_sec or len(segment.text)
        if any(weight <= 0 for weight in weights):
            return None
        total = sum(weights)
        return tuple(weight / total for weight in weights)  # type: ignore[return-value]

    def _resolve_story(
        self,
        job_id: str,
        manifest: JobManifest,
        input_text: str,
        cancel_event: threading.Event,
        *, 
        authorization: RemoteAuthorization | None = None,
        story_service: LLMGenerationService,
        revision_notes: tuple[str, ...] = (),
        attempt: int = 0,
        plan: StoryPlan | None = None,
        previous_draft: StoryResult | None = None,
    ) -> StoryResult:
        if cancel_event.is_set():
            raise JobCancelled("cancel requested")
        is_idiom = manifest.request.story_kind is StoryKind.IDIOM
        # Carry the pacing policy in the processor identity so a pacing change
        # can never reuse a draft generated to a different target length.
        # Legacy policies keep the bare processor identity so v1/v2/idiom-v1
        # jobs still hit their existing cached drafts byte-for-byte.
        pacing_policy = pacing_policy_for_prompt_version(
            manifest.request.prompt_version,
            story_kind=manifest.request.story_kind.value,
        )
        # Base identity is mode-independent; only the mode whose prompt
        # changed carries a suffix (polish prompt / idiom-bedtime /
        # non-legacy pacing), so other modes keep their cached drafts.
        processor_version = story_processor_version(
            manifest.request.processing_mode.value,
            pacing_policy_version=(
                pacing_policy.version
                if pacing_policy.version != LEGACY_PACING_POLICY_VERSION
                else None
            ),
            idiom_bedtime=(
                is_idiom
                and manifest.request.effective_narrative_style is NarrativeStyle.BEDTIME
            ),
        )
        key = self.cache.story_key_for_manifest(
            manifest,
            model_version=f"{self.settings.llm.provider}:{self.settings.llm.model}",
            processor_version=processor_version,
            research_digest=(
                canonical_hash(manifest.research.to_dict()) if is_idiom and manifest.research and not _idiom_bedtime(manifest) else None
            ),
            # Every current GENERATE path carries the flow version, even if
            # a caller reaches here without a plan: the writing/review
            # prompts are the current ones either way, so a no-plan draft
            # must never be served from a pre-flow (unversioned) cache entry.
            # Only non-GENERATE modes (polish/direct) keep the legacy shape.
            generation_flow_version=(
                GENERATION_FLOW_VERSION
                if manifest.request.processing_mode is ProcessingMode.GENERATE
                else None
            ),
            plan_digest=canonical_hash(plan.to_dict()) if plan is not None else None,
        )
        if attempt:
            # A revised draft must never be served from the un-revised cache entry.
            key = revision_story_key(
                key,
                attempt=attempt,
                notes=revision_notes,
                previous_digest=(
                    canonical_hash(previous_draft_payload(previous_draft))
                    if previous_draft is not None
                    else None
                ),
            )

        def create_story() -> bytes:
            if manifest.request.processing_mode is ProcessingMode.GENERATE:
                topic = validate_topic(input_text)
                request = StoryRequest(
                    topic=topic,
                    duration_min=manifest.request.duration_min,
                    locale=manifest.request.locale,
                    prompt_version=manifest.request.prompt_version,
                    rate=manifest.request.rate,
                    story_kind=manifest.request.story_kind,
                    narrative_style=manifest.request.narrative_style,
                    research=manifest.research if is_idiom and not _idiom_bedtime(manifest) else None,
                    revision_notes=revision_notes,
                    plan=plan,
                    previous_draft=previous_draft,
                )
                story = story_service.generate(request, authorization=authorization)
                if is_idiom:
                    IdiomStoryValidator(request.effective_narrative_style).validate(story)
                else:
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
        if not is_idiom and manifest.request.processing_mode is ProcessingMode.GENERATE and all(
            segment.phase is not None for segment in story.segments
        ):
            story.validate_generated_phases()
        if is_idiom:
            IdiomStoryValidator(manifest.request.effective_narrative_style).validate(story)
        else:
            StoryValidator().validate(story)
        return story

    def _make_mock_tts(self, duration_sec: float) -> TTSService:
        return TTSService(MockTTSAdapter(duration_sec=max(duration_sec, 0.05)))

    def _move_to_generation(self, manifest: JobManifest) -> JobManifest:
        state = manifest.state
        if state in {JobState.CREATED, JobState.FAILED, JobState.CANCELLED}:
            if manifest.error_code is not None or manifest.error_detail is not None or manifest.llm_diagnostics is not None:
                manifest = replace(
                    manifest,
                    error_code=None,
                    error_detail=None,
                    llm_diagnostics=None,
                    updated_at=utc_now(),
                )
                write_manifest(manifest, self.jobs.manifest_path(manifest.job_id))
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

    def _mark_failed(
        self, job_id: str, segment_index: int | None, code: str, detail: str | None = None,
        diagnostics: LLMDiagnostics | None = None,
    ) -> None:
        """Persist the stable code plus a sanitized diagnostic detail on the failed job."""
        try:
            manifest = self.jobs.load(job_id)
            if segment_index is not None and manifest.segments[segment_index].state is SegmentState.RUNNING:
                self.jobs.set_segment_state(job_id, segment_index, SegmentState.FAILED, error_code=code, error_detail=detail)
            manifest = self.jobs.load(job_id)
            if manifest.state not in {JobState.COMPLETED, JobState.FAILED, JobState.CANCELLED}:
                failed = replace(
                    manifest,
                    state=transition_job(manifest.state, JobState.FAILED),
                    error_code=code,
                    error_detail=detail,
                    llm_diagnostics=diagnostics,
                    updated_at=utc_now(),
                )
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
    def _error_detail(exc: BaseException) -> str:
        """Return one sanitized, secret-free line describing the actual failure.

        Core logic: prefer an explicit ``detail`` attribute (audio/tool/provider errors carry
        measured values), then the exception message, then the exception type name.
        Key risk: the detail is persisted to manifest.json and shown in the UI, so it must
        never include credential values (all current raisers emit sanitized text only).
        """
        detail = getattr(exc, "detail", None)
        if isinstance(detail, str) and detail.strip():
            return safe_error_detail(detail)
        message = str(exc).strip()
        if message:
            return safe_error_detail(message)
        return type(exc).__name__

    @staticmethod
    def _error_diagnostics(exc: BaseException) -> LLMDiagnostics | None:
        diagnostics = getattr(exc, "diagnostics", None)
        return diagnostics if isinstance(diagnostics, LLMDiagnostics) else None

    @staticmethod
    def _title(manifest: JobManifest) -> str:
        if manifest.story:
            return manifest.story.title
        return JobRunner._import_title(manifest.request)

    @staticmethod
    def _import_title(request: JobRequest) -> str:
        # Pasted text persists as source.txt inside the job directory;
        # its stem ("source") is an implementation detail, never a title.
        stem = Path(request.source_path).stem if request.source_path else ""
        if stem and stem != "source":
            return stem
        text = request.content or ""
        if not text and request.source_path:
            try:
                text = Path(request.source_path).read_text(encoding="utf-8", errors="ignore")
            except OSError:
                text = ""
        for line in text.splitlines():
            line = line.strip().lstrip("#").strip()
            if line:
                return line[:48]
        return "匯入故事"

    @staticmethod
    def _segment_event(
        job_id: str,
        index: int,
        total: int,
        *,
        cache_hit: bool,
        chunk: int | None = None,
        chunk_total: int | None = None,
    ) -> dict[str, object]:
        message = f"片段 {index + 1}/{total} 音檔完成"
        event: dict[str, object] = {
            "job_id": job_id,
            "state": JobState.SYNTHESIZING.value,
            "segment": index + 1,
            "total": total,
            "cache_hit": cache_hit,
            "message": message,
        }
        if chunk is not None and chunk_total is not None:
            event["chunk"] = chunk
            event["chunk_total"] = chunk_total
            event["message"] = f"片段 {index + 1}/{total} 第 {chunk}/{chunk_total} 段完成"
        return event
