"""Offline integration coverage for pronunciation review orchestration."""

from __future__ import annotations

from dataclasses import replace
from pathlib import Path
import threading
from typing import Callable

from app.audio.processor import AudioOutput, AudioProcessor
from app.config.paths import DreamStoryPaths
from app.config.settings import AppSettings
from app.gui.job_runner import JobRunner
from app.llm.adapter import RemoteAuthorization
from app.llm.adapter import LLMGenerationService
from app.llm.fake import FakeLLMAdapter
from app.models import (
    JobRequest,
    JobState,
    PronunciationOverride,
    PronunciationOverrideSource,
    ProcessingMode,
    SourceType,
    PronunciationAnalysisChunk,
    PronunciationCandidate,
    TTSRequest,
    TTSResult,
)
from app.core.pipeline import write_manifest
from app.tts.errors import TTSUnsupportedError
from app.tts.providers import MockTTSAdapter
from app.tts.service import TTSService


def _runner(
    tmp_path: Path,
    *,
    analyzer: object | None = None,
    story_service: LLMGenerationService | None = None,
    service_factory: Callable[[float], TTSService] | None = None,
    audio_processor: AudioProcessor | None = None,
) -> JobRunner:
    """Build an isolated runner using deterministic local TTS/audio fakes."""
    output = tmp_path / "audio"
    paths = DreamStoryPaths(
        local_root=tmp_path / "state",
        jobs_dir=tmp_path / "state" / "data" / "jobs",
        story_cache_dir=tmp_path / "state" / "data" / "cache" / "story",
        tts_cache_dir=tmp_path / "state" / "data" / "cache" / "tts",
        default_output_dir=output,
    )
    settings = replace(AppSettings(), tts=replace(AppSettings().tts, provider="mock"), output_dir=str(output))
    return JobRunner(
        paths,
        settings,
        story_service=story_service,
        audio_processor=audio_processor,
        pronunciation_analyzer=analyzer,
        tts_service_factory=service_factory or (lambda _duration: TTSService(MockTTSAdapter(0.05))),
    )


def _request(text: str) -> JobRequest:
    """Create a rights-confirmed direct-text request for offline fixtures."""
    return JobRequest(
        SourceType.PASTE,
        ProcessingMode.DIRECT,
        text,
        rights_confirmed=True,
    )


def test_polish_review_uses_saved_offline_draft_as_tts_snapshot(tmp_path: Path) -> None:
    """Review and synthesis use one local polish result while source stays intact."""
    source = "  銀行行長長度  "
    fake = FakeLLMAdapter(polish_transform=lambda text: f"修飾：{text.strip()}")
    requests: list[TTSRequest] = []

    class RecordingAdapter:
        def synthesize(self, request: TTSRequest, output_path: Path) -> TTSResult:
            """Capture the exact synthesis text and create an offline WAV."""
            requests.append(request)
            return MockTTSAdapter(0.05).synthesize(request, output_path)

    class StubAudioProcessor:
        def process_segments(
            self,
            _segments: tuple[Path, ...],
            output_path: str | Path,
            *,
            expected_duration_sec: float | None = None,
            duration_tolerance: float = 0.15,
        ) -> AudioOutput:
            """Write a local placeholder file without invoking FFmpeg."""
            output = Path(output_path)
            output.parent.mkdir(parents=True, exist_ok=True)
            output.write_bytes(b"offline-mp3")
            return AudioOutput(str(output), expected_duration_sec or 1.0)

    runner = _runner(
        tmp_path,
        story_service=LLMGenerationService(fake),
        service_factory=lambda _duration: TTSService(RecordingAdapter()),
        audio_processor=StubAudioProcessor(),
    )
    request = JobRequest(
        SourceType.PASTE,
        ProcessingMode.POLISH,
        source,
        rights_confirmed=True,
    )

    prepared = runner.prepare_polished_pronunciation_review(request)
    assert prepared.state is JobState.DRAFT_READY
    assert runner.jobs.restore_source(prepared) == source
    assert fake.polish_calls == [source]
    polished_text, _digest = runner.get_pronunciation_snapshot(prepared.job_id)
    assert polished_text == "修飾：銀行行長長度"
    assert requests == []

    outcome = runner.synthesize_prepared_job(prepared.job_id)
    assert outcome.state is JobState.COMPLETED
    assert [item.text for item in requests] == [polished_text]
    assert fake.polish_calls == [source]

    override = PronunciationOverride(
        start=4,
        end=5,
        matched_text="行",
        reading_bopomofo="ㄏㄤˊ",
        source_text_sha256=runner.get_pronunciation_snapshot(prepared.job_id)[1],
    )
    plan = runner.plan_pronunciation_revision(prepared.job_id, (override,))
    child = runner.jobs.create_pronunciation_revision_job(prepared.job_id, (override,), plan)
    assert runner.jobs.restore_source(child) == source
    assert runner.jobs.pronunciation_snapshot(child.job_id)[0] == polished_text


def test_analysis_requires_fresh_authorization_and_stops_after_refusal(tmp_path: Path) -> None:
    """A refusal after one chunk must prevent every subsequent analyzer call."""
    calls = []

    class Analyzer:
        def analyze_pronunciation_chunk(
            self,
            chunk: PronunciationAnalysisChunk,
            digest: str,
            *,
            authorization: RemoteAuthorization,
            cancel_event=None,
        ) -> tuple[PronunciationCandidate, ...]:
            """Record one locally authorized request and return no suggestions."""
            calls.append((chunk.chunk_id, digest, authorization))
            return ()

    runner = _runner(tmp_path, analyzer=Analyzer())
    job = runner.prepare_pronunciation_review(_request("行長。" * 1800))
    assert job.state is JobState.DRAFT_READY
    auth = RemoteAuthorization(
        user_enabled=True,
        target_host="llm-share.duotify.com",
        quota_policy_verified=True,
        estimated_cost_twd=0,
    )
    prompts = []

    def authorize(chunk, index, total):
        prompts.append((chunk.chunk_id, index, total))
        return auth if index == 1 else None

    result = runner.analyze_pronunciation(job.job_id, authorization_callback=authorize)
    assert len(prompts) >= 2
    assert len(calls) == 1
    assert result.partial is True
    assert result.chunks[0].state.value == "completed"
    assert all(record.state.value == "cancelled" for record in result.chunks[1:])
    assert runner.jobs.load(job.job_id).pronunciation_overrides == ()


def test_analysis_drops_results_when_saved_prompt_text_changes_mid_request(tmp_path: Path) -> None:
    """A response for an old text hash must never be persisted onto an edited draft."""
    runner = _runner(tmp_path, story_service=LLMGenerationService(FakeLLMAdapter()))
    request = JobRequest(SourceType.PROMPT, ProcessingMode.GENERATE, "安靜的森林")
    job = runner.generate_draft(request)
    old_text, _old_digest = runner.get_pronunciation_snapshot(job.job_id)
    calls = []

    class EditingAnalyzer:
        def analyze_pronunciation_chunk(
            self,
            chunk: PronunciationAnalysisChunk,
            digest: str,
            *,
            authorization: RemoteAuthorization,
            cancel_event: threading.Event | None = None,
        ) -> tuple[PronunciationCandidate, ...]:
            """Edit the persisted draft while a deterministic fake request is running."""
            calls.append(chunk.chunk_id)
            runner.update_draft(job.job_id, "更新後草稿")
            return ()

    runner.pronunciation_analyzer = EditingAnalyzer()
    auth = RemoteAuthorization(True, "llm-share.duotify.com", True, 0)
    try:
        runner.analyze_pronunciation(
            job.job_id,
            authorization_callback=lambda _chunk, _index, _total: auth,
        )
    except ValueError as exc:
        assert "stale" in str(exc)
    else:
        raise AssertionError("analysis result for an old snapshot was accepted")

    current = runner.jobs.load(job.job_id)
    assert old_text != runner.get_pronunciation_snapshot(job.job_id)[0]
    assert calls == ["chunk-00000"]
    assert current.pronunciation_candidates == ()


def test_cancelled_analysis_makes_zero_analyzer_calls(tmp_path: Path) -> None:
    """Cancellation before the first chunk persists a cancelled state without a request."""
    calls = []

    class Analyzer:
        def analyze_pronunciation_chunk(
            self,
            chunk: PronunciationAnalysisChunk,
            digest: str,
            *,
            authorization: RemoteAuthorization,
            cancel_event: threading.Event | None = None,
        ) -> tuple[PronunciationCandidate, ...]:
            """Record if a request escapes the cancellation check."""
            calls.append(chunk.chunk_id)
            return ()

    runner = _runner(tmp_path, analyzer=Analyzer())
    job = runner.prepare_pronunciation_review(_request("銀行"))
    cancelled = threading.Event()
    cancelled.set()
    result = runner.analyze_pronunciation(
        job.job_id,
        authorization_callback=lambda _chunk, _index, _total: RemoteAuthorization(
            True, "llm-share.duotify.com", True, 0
        ),
        cancel_event=cancelled,
    )
    assert calls == []
    assert result.partial is True
    assert result.chunks[0].state.value == "cancelled"


def test_nonpersistent_analysis_leaves_history_manifest_byte_identical(tmp_path: Path) -> None:
    """Output-history review can analyze a parent without editing its manifest."""
    class Analyzer:
        def analyze_pronunciation_chunk(
            self,
            chunk: PronunciationAnalysisChunk,
            digest: str,
            *,
            authorization: RemoteAuthorization,
            cancel_event: threading.Event | None = None,
        ) -> tuple[PronunciationCandidate, ...]:
            """Return an empty deterministic result without touching the job."""
            return ()

    runner = _runner(tmp_path, analyzer=Analyzer())
    job = runner.prepare_pronunciation_review(_request("銀行"))
    manifest_path = runner.jobs.manifest_path(job.job_id)
    before = manifest_path.read_bytes()
    auth = RemoteAuthorization(True, "llm-share.duotify.com", True, 0)

    result = runner.analyze_pronunciation(
        job.job_id,
        authorization_callback=lambda _chunk, _index, _total: auth,
        persist=False,
    )

    assert result.chunks[0].state.value == "completed"
    assert manifest_path.read_bytes() == before


def test_preview_passes_only_local_confirmed_override_and_is_cleanable(tmp_path: Path) -> None:
    """Preview requests carry only the source-range override and remain disposable."""
    seen = []

    class RecordingAdapter:
        def synthesize(self, request: TTSRequest, output_path: Path) -> TTSResult:
            """Capture the submitted request and produce a valid local WAV."""
            seen.append(request)
            return MockTTSAdapter(0.05).synthesize(request, output_path)

    runner = _runner(tmp_path, service_factory=lambda _duration: TTSService(RecordingAdapter()))
    job = runner.prepare_pronunciation_review(_request("甲行乙行丙"))
    text, digest = runner.get_pronunciation_snapshot(job.job_id)
    override = PronunciationOverride(
        start=1,
        end=2,
        matched_text="行",
        reading_bopomofo="ㄏㄤˊ",
        source_text_sha256=digest,
        source=PronunciationOverrideSource.MANUAL,
    )
    runner.save_pronunciation_override(job.job_id, override)
    preview = runner.preview_pronunciation(job.job_id, 0, len(text))
    assert preview.is_file()
    assert len(seen) == 1
    assert [(item.start, item.end, item.matched_text) for item in seen[0].pronunciation_overrides] == [(1, 2, "行")]
    runner.cleanup_pronunciation_preview(job.job_id, preview)
    assert not preview.exists()


def test_preview_cleanup_rejects_paths_outside_job_preview_directory(tmp_path: Path) -> None:
    """Preview cleanup must leave unrelated user files untouched."""
    runner = _runner(tmp_path)
    job = runner.prepare_pronunciation_review(_request("短文"))
    outside = tmp_path / "keep.wav"
    outside.write_bytes(b"keep")
    try:
        runner.cleanup_pronunciation_preview(job.job_id, outside)
    except ValueError:
        pass
    else:
        raise AssertionError("cleanup accepted a path outside the job preview directory")
    assert outside.read_bytes() == b"keep"


def test_revision_runs_as_child_and_leaves_completed_parent_byte_identical(tmp_path: Path) -> None:
    """Offline revision synthesis creates a child without modifying parent artifacts."""
    class StubAudioProcessor:
        def process_segments(
            self,
            _segments: tuple[Path, ...],
            output_path: str | Path,
            *,
            expected_duration_sec: float | None = None,
            duration_tolerance: float = 0.15,
        ) -> AudioOutput:
            """Write a local placeholder output for the pipeline's publish step."""
            output = Path(output_path)
            output.parent.mkdir(parents=True, exist_ok=True)
            output.write_bytes(b"offline-mp3")
            return AudioOutput(str(output), expected_duration_sec or 1.0)

    runner = _runner(tmp_path, audio_processor=StubAudioProcessor())
    parent = runner.prepare_pronunciation_review(_request("甲行乙。"))
    completed = runner.synthesize_prepared_job(parent.job_id)
    assert completed.state is JobState.COMPLETED
    before_manifest = runner.jobs.manifest_path(parent.job_id).read_bytes()
    before_output = completed.output_path.read_bytes()
    before_segments = {
        item.index: Path(item.file_path).read_bytes()
        for item in runner.jobs.load(parent.job_id).segments
    }

    _text, digest = runner.get_pronunciation_snapshot(parent.job_id)
    override = PronunciationOverride(
        start=1,
        end=2,
        matched_text="行",
        reading_bopomofo="ㄏㄤˊ",
        source_text_sha256=digest,
        source=PronunciationOverrideSource.MANUAL,
    )
    plan = runner.plan_pronunciation_revision(parent.job_id, (override,))
    child_outcome = runner.create_pronunciation_revision(parent.job_id, (override,), plan)

    assert child_outcome.state is JobState.COMPLETED
    child = runner.jobs.load(child_outcome.job_id)
    assert child.parent_job_id == parent.job_id
    assert child.revision_number == 1
    assert Path(child.output_path) != completed.output_path
    assert runner.jobs.manifest_path(parent.job_id).read_bytes() == before_manifest
    assert completed.output_path.read_bytes() == before_output
    assert {
        item.index: Path(item.file_path).read_bytes()
        for item in runner.jobs.load(parent.job_id).segments
    } == before_segments



def test_revision_provider_gate_ignores_settings_switch(tmp_path: Path) -> None:
    """Recorded parent provider governs; Gemini authorization never substitutes.

    An Azure parent with settings switched to Gemini still needs Azure
    verification, and a legacy parent without a recorded provider is
    blocked at planning.  Neither creates a child.
    """
    runner = _runner(tmp_path)
    parent = runner.prepare_pronunciation_review(_request("甲行乙。"))
    assert runner.synthesize_prepared_job(parent.job_id).state is JobState.COMPLETED
    manifest = runner.jobs.load(parent.job_id)
    write_manifest(
        replace(manifest, tts_provider="azure", tts_region="eastasia"),
        runner.jobs.manifest_path(parent.job_id),
    )
    _text, digest = runner.get_pronunciation_snapshot(parent.job_id)
    override = PronunciationOverride(
        start=1, end=2, matched_text="行", reading_bopomofo="ㄏㄤˊ",
        source_text_sha256=digest, source=PronunciationOverrideSource.MANUAL,
    )
    runner.settings = replace(
        runner.settings, tts=replace(runner.settings.tts, provider="gemini")
    )
    plan = runner.plan_pronunciation_revision(parent.job_id, (override,))
    assert plan.estimated_azure_calls > 0
    try:
        runner.create_pronunciation_revision(
            parent.job_id, (override,), plan,
            gemini_cost_verified=True, gemini_authorized_calls=99,
        )
    except ValueError as exc:
        assert "verified NT$0" in str(exc)
    else:
        raise AssertionError("unauthorized Azure revision was not blocked")
    assert runner.list_revisions(parent.job_id) == ()

    write_manifest(
        replace(runner.jobs.load(parent.job_id), tts_provider=None, tts_region=None),
        runner.jobs.manifest_path(parent.job_id),
    )
    try:
        runner.plan_pronunciation_revision(parent.job_id, (override,))
    except ValueError as exc:
        assert "does not record the TTS provider" in str(exc)
    else:
        raise AssertionError("legacy parent revision was not blocked")
    assert runner.list_revisions(parent.job_id) == ()
