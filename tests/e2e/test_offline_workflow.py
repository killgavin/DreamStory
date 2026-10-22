"""Offline application-level acceptance coverage for Gate #2 A-D Mock scope."""

from __future__ import annotations

import hashlib
import json
import subprocess
import threading
from dataclasses import replace
from pathlib import Path

import pytest

from app.config.paths import DreamStoryPaths
from app.config.settings import AppSettings
from app.core.pipeline import JobStore
from app.gui.job_runner import JobRunner
from app.llm.adapter import LLMGenerationService
from app.llm.fake import FakeLLMAdapter
from app.models import JobRequest, JobState, ProcessingMode, SourceType, TTSResult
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
    return replace(AppSettings(), output_dir=str(output))


@pytest.mark.parametrize("duration_min", (10, 15, 20))
def test_at01_at13_prompt_makes_valid_mock_mp3(tmp_path: Path, duration_min: int) -> None:
    output_dir = tmp_path / "輸出 音檔"
    paths = make_paths(tmp_path / "state", output_dir)
    runner = JobRunner(paths, make_settings(output_dir))
    request = JobRequest(
        source_type=SourceType.PROMPT,
        processing_mode=ProcessingMode.GENERATE,
        content="狐狸和月亮",
        duration_min=duration_min,
    )

    outcome = runner.run(request)

    manifest = runner.jobs.load(outcome.job_id)
    assert outcome.state is JobState.COMPLETED
    assert manifest.state is JobState.COMPLETED
    assert manifest.story is not None
    assert len(manifest.segments) == len(manifest.story.segments) == 4
    assert outcome.output_path is not None and outcome.output_path.is_file()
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
