"""Offline application-level acceptance coverage for Gate #2 A-D Mock scope."""

from __future__ import annotations

import hashlib
import json
import subprocess
import threading
from dataclasses import replace
from pathlib import Path

import pytest

from app.audio.processor import AudioOutput
from app.config.paths import DreamStoryPaths
from app.config.settings import AppSettings
from app.core.pipeline import JobStore
from app.gui.job_runner import JobRunner
from app.llm.adapter import LLMError, LLMErrorCode, LLMGenerationService
from app.llm.fake import FakeLLMAdapter
from app.models import LLMAttemptDiagnostic, LLMDiagnostics, JobRequest, JobState, ProcessingMode, SourceType, TTSResult
from app.story.validation import story_generation_prompt
from app.tts.duration import count_speech_chars, pacing_policy_for_prompt_version
from app.tts.providers import MockTTSAdapter
from app.tts.service import TTSService


def make_paths(root: Path, output: Path) -> DreamStoryPaths:
    return DreamStoryPaths(
        local_root=root / "local",
        jobs_dir=root / "local" / "data" / "jobs",
        story_cache_dir=root / "local" / "data" / "cache" / "story",
        tts_cache_dir=root / "local" / "data" / "cache" / "tts",
        default_output_dir=output,
    )


def make_settings(output: Path) -> AppSettings:
    return replace(AppSettings(), tts=replace(AppSettings().tts, provider="mock"), output_dir=str(output))


class StubAudioProcessor:
    def process_segments(self, _segments, output_path, *, expected_duration_sec=None, duration_tolerance=0.15):
        output = Path(output_path)
        output.parent.mkdir(parents=True, exist_ok=True)
        output.write_bytes(b"stub mp3")
        return AudioOutput(str(output), expected_duration_sec or 1.0)


@pytest.mark.parametrize("duration_min", (10, 15, 20))
def test_at01_at13_prompt_makes_valid_mock_mp3(tmp_path: Path, duration_min: int) -> None:
    """Keep short Mock drafts reviewable and complete the ffprobe audio flow."""
    output_dir = tmp_path / "輸出 音檔"
    paths = make_paths(tmp_path / "state", output_dir)
    fake = FakeLLMAdapter()
    runner = JobRunner(paths, make_settings(output_dir), story_service=LLMGenerationService(fake))
    request = JobRequest(
        source_type=SourceType.PROMPT,
        processing_mode=ProcessingMode.GENERATE,
        content="狐狸和月亮",
        duration_min=duration_min,
    )

    draft = runner.generate_draft(request)
    draft_manifest = runner.jobs.load(draft.job_id)
    assert draft.state is JobState.DRAFT_READY
    assert draft_manifest.state is JobState.DRAFT_READY
    assert draft_manifest.output_path is None
    assert fake.calls and len(fake.calls) == 1
    story_request, _duplicate_hints = fake.calls[0]
    assert story_request.rate == request.rate
    policy = pacing_policy_for_prompt_version(
        request.prompt_version, story_kind=request.story_kind.value
    )
    target_chars, lower_chars, upper_chars = policy.generation_targets(
        duration_min, request.rate
    )
    prompt = story_generation_prompt(story_request)
    assert draft_manifest.story is not None
    assert all(str(bound) in prompt for bound in (target_chars, lower_chars, upper_chars))
    story_chars = count_speech_chars("".join(segment.text for segment in draft_manifest.story.segments))
    assert story_chars < lower_chars  # A valid short Mock draft remains reviewable.

    resumed_draft = runner.resume(draft.job_id)
    assert resumed_draft.state is JobState.DRAFT_READY
    assert len(fake.calls) == 1  # Loading a saved draft never calls LLM again.

    outcome = runner.synthesize_draft(draft.job_id, runner.get_draft_text(draft.job_id))

    manifest = runner.jobs.load(outcome.job_id)
    assert outcome.state is JobState.COMPLETED
    assert manifest.state is JobState.COMPLETED
    assert manifest.story is not None
    assert len(manifest.segments) == len(manifest.story.segments) == 4
    assert outcome.output_path is not None and outcome.output_path.is_file()
    assert len(fake.calls) == 1  # TTS uses the saved draft and does not regenerate it.
    expected_duration = duration_min * 60
    assert outcome.duration_sec == pytest.approx(expected_duration, rel=0.15)
    probe = subprocess.run(
        ["ffprobe", "-v", "error", "-show_entries", "format=duration:stream=codec_name,channels,sample_rate,bit_rate", "-of", "json", str(outcome.output_path)],
        check=True,
        capture_output=True,
        text=True,
        timeout=30,
    )
    data = json.loads(probe.stdout)
    stream = data["streams"][0]
    assert stream["codec_name"] == "mp3"
    assert stream["channels"] == 1
    assert stream["sample_rate"] == "44100"
    assert int(stream["bit_rate"]) == 128_000
    assert float(data["format"]["duration"]) == pytest.approx(expected_duration, rel=0.15)


def test_import_over_100000_chars_preserves_segments_and_merges_mock_audio(tmp_path: Path) -> None:
    output_dir = tmp_path / "長篇 輸出"
    paths = make_paths(tmp_path / "state", output_dir)
    original = "長篇故事段落，月光照在森林小徑上。" * 6_000
    assert len(original) > 100_000
    runner = JobRunner(
        paths,
        make_settings(output_dir),
        job_store=JobStore(paths.jobs_dir, segment_chars=1_000),
    )
    request = JobRequest(
        source_type=SourceType.PASTE,
        processing_mode=ProcessingMode.DIRECT,
        content=original,
        rights_confirmed=True,
    )

    outcome = runner.run(request)

    manifest = runner.jobs.load(outcome.job_id)
    reconstructed = "".join(runner.jobs.get_segment(outcome.job_id, index).text for index in range(len(manifest.segments)))
    assert outcome.state is JobState.COMPLETED
    assert manifest.state is JobState.COMPLETED
    assert len(manifest.segments) > 100  # Exercises AudioProcessor's batched merge path.
    assert [record.index for record in manifest.segments] == list(range(len(manifest.segments)))
    assert reconstructed == original
    assert hashlib.sha256(reconstructed.encode("utf-8")).hexdigest() == manifest.source_content_sha256
    assert all(record.state.value == "done" for record in manifest.segments)
    assert outcome.output_path is not None and outcome.output_path.is_file()
    probe = subprocess.run(
        ["ffprobe", "-v", "error", "-show_entries", "format=duration:stream=codec_name,channels,sample_rate,bit_rate", "-of", "json", str(outcome.output_path)],
        check=True,
        capture_output=True,
        text=True,
        timeout=30,
    )
    data = json.loads(probe.stdout)
    assert data["streams"][0]["codec_name"] == "mp3"
    assert data["streams"][0]["channels"] == 1


def test_editing_draft_invalidates_previous_segments_and_voice_uses_edit(tmp_path: Path) -> None:
    output_dir = tmp_path / "audio"
    paths = make_paths(tmp_path / "state", output_dir)
    fake = FakeLLMAdapter()
    calls: list[str] = []

    class CountingMock:
        def synthesize(self, request, output_path):
            calls.append(request.text)
            return MockTTSAdapter(duration_sec=0.05).synthesize(request, output_path)

    runner = JobRunner(
        paths,
        make_settings(output_dir),
        story_service=LLMGenerationService(fake),
        audio_processor=StubAudioProcessor(),
        tts_service_factory=lambda _duration: TTSService(CountingMock()),
    )
    request = JobRequest(SourceType.PROMPT, ProcessingMode.GENERATE, "星光小徑")
    draft = runner.generate_draft(request)
    old_manifest = runner.jobs.load(draft.job_id)
    old_record = old_manifest.segments[0]
    old_temp = tmp_path / "old.tmp"
    old_audio = runner.jobs.job_dir(draft.job_id) / "segments" / "0000.wav"
    old_temp.write_bytes(b"old segment")
    runner.jobs.set_segment_state(draft.job_id, 0, "running")
    runner.jobs.commit_segment_artifact(draft.job_id, 0, old_temp, old_audio, cache_key="old-cache-key")

    edited = "小鹿和小熊沿著星光小徑慢慢散步，聽著溫柔溪水，說晚安後安心回家。"
    updated = runner.update_draft(draft.job_id, edited)
    assert runner.get_draft_text(draft.job_id) == edited
    assert updated.segments[0].state.value == "pending"
    assert updated.segments[0].text_hash != old_record.text_hash
    assert updated.segments[0].cache_key is None
    assert updated.segments[0].file_path is None
    assert old_audio.is_file()  # Invalidation drops the reference without deleting job/cache artifacts.

    outcome = runner.synthesize_draft(draft.job_id, edited)
    assert outcome.state is JobState.COMPLETED
    assert runner.jobs.load(draft.job_id).output_path
    assert calls == [edited]
    assert len(fake.calls) == 1


def test_generation_failure_can_retry_before_a_draft_is_saved(tmp_path: Path) -> None:
    output_dir = tmp_path / "audio"
    paths = make_paths(tmp_path / "state", output_dir)

    class FailOnce:
        def __init__(self):
            self.calls = 0
            self.fake = FakeLLMAdapter()

        def generate(self, request, *, authorization=None, duplicate_hints=()):
            self.calls += 1
            if self.calls == 1:
                raise RuntimeError("first attempt failed")
            return self.fake.generate(request, authorization=authorization, duplicate_hints=duplicate_hints)

        def polish_text(self, text, *, authorization=None, cancel_event=None):
            return text

        def complete_json(self, system_prompt, user_prompt, *, authorization=None, cancel_event=None):
            return self.fake.complete_json(
                system_prompt, user_prompt,
                authorization=authorization, cancel_event=cancel_event,
            )

    provider = FailOnce()
    runner = JobRunner(paths, make_settings(output_dir), story_service=LLMGenerationService(provider))
    events: list[dict[str, object]] = []
    request = JobRequest(SourceType.PROMPT, ProcessingMode.GENERATE, "森林晚安")
    with pytest.raises(RuntimeError, match="first attempt failed"):
        runner.generate_draft(request, progress=events.append)
    job_id = str(events[0]["job_id"])
    assert runner.jobs.load(job_id).state is JobState.FAILED
    assert runner.jobs.get_job_story(job_id) is None

    retried = runner.resume(job_id)
    assert retried.state is JobState.DRAFT_READY
    assert runner.jobs.get_job_story(job_id) is not None
    assert provider.calls == 2


def test_llm_failure_diagnostics_are_persisted_on_the_job(tmp_path: Path) -> None:
    output_dir = tmp_path / "audio"
    paths = make_paths(tmp_path / "state", output_dir)
    diagnostics = LLMDiagnostics(
        request_id="12345678-1234-5678-1234-567812345678",
        model="deepseek-v4.1-flash",
        elapsed_ms=1200,
        attempts=(LLMAttemptDiagnostic(1, 1200, "REQUEST_TIMEOUT"),),
    )

    class FailingProvider:
        def __init__(self):
            self.calls = 0
            self.fake = FakeLLMAdapter()

        def generate(self, request, *, authorization=None, duplicate_hints=()):
            self.calls += 1
            if self.calls == 1:
                raise LLMError(LLMErrorCode.REQUEST_TIMEOUT, "overall request deadline expired", diagnostics)
            return self.fake.generate(request, authorization=authorization, duplicate_hints=duplicate_hints)

        def complete_json(self, system_prompt, user_prompt, *, authorization=None, cancel_event=None):
            return self.fake.complete_json(
                system_prompt, user_prompt,
                authorization=authorization, cancel_event=cancel_event,
            )

    provider = FailingProvider()
    runner = JobRunner(paths, make_settings(output_dir), story_service=LLMGenerationService(provider))
    events: list[dict[str, object]] = []
    request = JobRequest(SourceType.PROMPT, ProcessingMode.GENERATE, "森林晚安")
    with pytest.raises(LLMError):
        runner.generate_draft(request, progress=events.append)
    job_id = str(events[0]["job_id"])
    failed = runner.jobs.load(job_id)
    assert failed.state is JobState.FAILED
    assert failed.llm_diagnostics == diagnostics
    persisted = json.loads(runner.jobs.manifest_path(job_id).read_text(encoding="utf-8"))
    diagnostics_json = json.dumps(persisted["llm_diagnostics"], ensure_ascii=False)
    assert "森林晚安" not in diagnostics_json
    assert "overall request deadline expired" not in diagnostics_json
    resumed = runner.resume(job_id)
    assert resumed.state is JobState.DRAFT_READY
    assert runner.jobs.load(job_id).llm_diagnostics is None


def test_direct_import_never_calls_llm_and_resume_keeps_done_segment(tmp_path: Path) -> None:
    output_dir = tmp_path / "audio"
    paths = make_paths(tmp_path / "state", output_dir)
    calls: list[str] = []

    class CountingMock:
        def synthesize(self, request, output_path):
            calls.append(request.text)
            return MockTTSAdapter(duration_sec=0.05).synthesize(request, output_path)

    fake = FakeLLMAdapter()
    runner = JobRunner(
        paths,
        make_settings(output_dir),
        job_store=JobStore(paths.jobs_dir, segment_chars=6),
        story_service=LLMGenerationService(fake),
        tts_service_factory=lambda _duration: TTSService(CountingMock()),
    )
    request = JobRequest(
        source_type=SourceType.PASTE,
        processing_mode=ProcessingMode.DIRECT,
        content="abcdefghijklm",
        rights_confirmed=True,
    )
    cancel_after_first_segment = threading.Event()

    def cancel_after_first(event: dict[str, object]) -> None:
        if event.get("segment") == 1:
            cancel_after_first_segment.set()

    cancelled = runner.run(request, progress=cancel_after_first, cancel_event=cancel_after_first_segment)
    assert cancelled.state is JobState.CANCELLED
    assert len(calls) == 1
    cancelled_manifest = runner.jobs.load(cancelled.job_id)
    first_artifact = Path(cancelled_manifest.segments[0].file_path or "")
    first_hash = hashlib.sha256(first_artifact.read_bytes()).hexdigest()

    resumed = runner.resume(cancelled.job_id)

    final_manifest = runner.jobs.load(cancelled.job_id)
    assert resumed.state is JobState.COMPLETED
    assert len(calls) == 3  # The already verified first segment was reused.
    assert hashlib.sha256(first_artifact.read_bytes()).hexdigest() == first_hash
    assert all(record.state.value == "done" for record in final_manifest.segments)
    assert fake.calls == []
    assert fake.polish_calls == []


def test_polish_keeps_import_source_unchanged(tmp_path: Path) -> None:
    output_dir = tmp_path / "audio"
    paths = make_paths(tmp_path / "state", output_dir)
    original = "小鹿沿著溪邊散步，聽見遠方傳來柔和的水聲。"
    fake = FakeLLMAdapter(polish_transform=lambda value: f"修飾：{value}")
    runner = JobRunner(paths, make_settings(output_dir), story_service=LLMGenerationService(fake))
    request = JobRequest(
        source_type=SourceType.PASTE,
        processing_mode=ProcessingMode.POLISH,
        content=original,
        rights_confirmed=True,
    )

    outcome = runner.run(request)

    manifest = runner.jobs.load(outcome.job_id)
    assert outcome.state is JobState.COMPLETED
    assert runner.jobs.restore_source(manifest) == original
    assert manifest.story is not None
    assert manifest.story.segments[0].text == f"修飾：{original}"
    assert fake.polish_calls == [original]
