"""Sentence prosody end-to-end with the fake LLM and mock TTS."""

from __future__ import annotations

import threading
from dataclasses import replace
from pathlib import Path

from app.audio.processor import AudioOutput
from app.config.paths import DreamStoryPaths
from app.config.settings import AppSettings
from app.gui.job_runner import JobRunner
from app.llm.adapter import LLMError, LLMErrorCode, LLMGenerationService, RemoteAuthorization
from app.llm.fake import FakeLLMAdapter
from app.models import JobRequest, JobState, ProcessingMode, SourceType
from app.tts.providers import MockTTSAdapter
from app.tts.service import TTSService


def _runner(tmp_path: Path, fake: FakeLLMAdapter, requests: list, *, enabled: bool = True, provider: str = "mock"):
    output = tmp_path / "audio"
    paths = DreamStoryPaths(
        local_root=tmp_path / "state",
        jobs_dir=tmp_path / "state" / "data" / "jobs",
        story_cache_dir=tmp_path / "state" / "data" / "cache" / "story",
        tts_cache_dir=tmp_path / "state" / "data" / "cache" / "tts",
        default_output_dir=output,
    )
    settings = replace(
        AppSettings(),
        tts=replace(AppSettings().tts, provider=provider),
        audio=replace(
            AppSettings().audio,
            background_music_enabled=False,
            sentence_prosody_enabled=enabled,
        ),
        output_dir=str(output),
    )

    class StubAudioProcessor:
        def process_segments(self, _segments, output_path, *, expected_duration_sec=None,
                             duration_tolerance=0.15, **_kwargs):
            target = Path(output_path)
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(b"mp3")
            return AudioOutput(str(target), expected_duration_sec or 1.0)

    class RecordingMock:
        def synthesize(self, request, output_path):
            requests.append(request)
            return MockTTSAdapter(duration_sec=0.05).synthesize(request, output_path)

    return JobRunner(
        paths, settings,
        story_service=LLMGenerationService(fake),
        audio_processor=StubAudioProcessor(),
        tts_service_factory=lambda _duration: TTSService(RecordingMock()),
    )


def test_prosody_annotation_saved_and_applied(tmp_path: Path) -> None:
    fake = FakeLLMAdapter()
    requests: list = []
    runner = _runner(tmp_path, fake, requests)
    draft = runner.generate_draft(
        JobRequest(SourceType.PROMPT, ProcessingMode.GENERATE, "星光小徑")
    )
    assert len(fake.prosody_calls) == 1
    manifest = runner.jobs.load(draft.job_id)
    assert manifest.prosody is not None and manifest.prosody.annotations
    text = runner.get_draft_text(draft.job_id)
    outcome = runner.synthesize_draft(draft.job_id, text, voice_id="voice-a", rate=0.9)
    assert outcome.state is JobState.COMPLETED
    assert any(request.prosody_spans for request in requests)
    assert all(
        request.sentence_silence_ms == 0
        for request in requests if request.prosody_spans
    )


def test_prosody_disabled_skips_call_and_spans(tmp_path: Path) -> None:
    fake = FakeLLMAdapter()
    requests: list = []
    runner = _runner(tmp_path, fake, requests, enabled=False)
    draft = runner.generate_draft(
        JobRequest(SourceType.PROMPT, ProcessingMode.GENERATE, "星光小徑")
    )
    assert fake.prosody_calls == []
    assert runner.jobs.load(draft.job_id).prosody is None
    text = runner.get_draft_text(draft.job_id)
    runner.synthesize_draft(draft.job_id, text, voice_id="voice-a", rate=0.9)
    assert all(not request.prosody_spans for request in requests)


def test_prosody_failure_falls_back_to_stage_profile(tmp_path: Path) -> None:
    fake = FakeLLMAdapter(prosody_response="not json")
    requests: list = []
    runner = _runner(tmp_path, fake, requests)
    draft = runner.generate_draft(
        JobRequest(SourceType.PROMPT, ProcessingMode.GENERATE, "星光小徑")
    )
    assert draft.state is JobState.DRAFT_READY
    assert runner.jobs.load(draft.job_id).prosody is None


def test_prosody_annotation_cancel_propagates(tmp_path: Path) -> None:
    # Both provider shapes must end CANCELLED, never DRAFT_READY:
    # an LLMError(CANCELLED), and a generic failure landing after the
    # cancel event was set.
    for name, error in (
        ("llm-cancelled", LLMError(LLMErrorCode.CANCELLED, "operation cancelled")),
        ("generic-after-cancel", RuntimeError("provider blew up")),
    ):
        cancel_event = threading.Event()

        class CancellingFake(FakeLLMAdapter):
            def complete_json(self, system_prompt, user_prompt, **kwargs):
                if "朗讀導演" in system_prompt:
                    self.prosody_calls.append(user_prompt)
                    cancel_event.set()
                    raise error
                return super().complete_json(system_prompt, user_prompt, **kwargs)

        fake = CancellingFake()
        runner = _runner(tmp_path / name, fake, [])
        outcome = runner.generate_draft(
            JobRequest(SourceType.PROMPT, ProcessingMode.GENERATE, "星光小徑"),
            cancel_event=cancel_event,
        )
        assert outcome.state is JobState.CANCELLED
        assert runner.jobs.load(outcome.job_id).prosody is None


def test_unedited_resynthesis_inherits_prosody_and_hits_cache(tmp_path: Path) -> None:
    fake = FakeLLMAdapter()
    requests: list = []
    runner = _runner(tmp_path, fake, requests)
    draft = runner.generate_draft(
        JobRequest(SourceType.PROMPT, ProcessingMode.GENERATE, "星光小徑")
    )
    text = runner.get_draft_text(draft.job_id)
    first = runner.synthesize_draft(draft.job_id, text, voice_id="voice-a", rate=0.9)
    assert first.state is JobState.COMPLETED
    parent_prosody = runner.jobs.load(draft.job_id).prosody
    assert parent_prosody is not None and parent_prosody.annotations
    synthesized = len(requests)
    assert synthesized > 0

    again = runner.synthesize_draft(draft.job_id, text, voice_id="voice-a", rate=0.9)
    assert again.state is JobState.COMPLETED
    assert again.job_id != draft.job_id  # revision child, parent kept
    child = runner.jobs.load(again.job_id)
    assert child.prosody == parent_prosody  # inherited, not re-annotated
    assert len(fake.prosody_calls) == 1  # no extra LLM call
    assert len(requests) == synthesized  # identical audio: cache hit


def test_edited_resynthesis_invalidates_prosody(tmp_path: Path) -> None:
    fake = FakeLLMAdapter()
    requests: list = []
    runner = _runner(tmp_path, fake, requests)
    draft = runner.generate_draft(
        JobRequest(SourceType.PROMPT, ProcessingMode.GENERATE, "星光小徑")
    )
    text = runner.get_draft_text(draft.job_id)
    runner.synthesize_draft(draft.job_id, text, voice_id="voice-a", rate=0.9)
    assert runner.jobs.load(draft.job_id).prosody is not None
    synthesized = len(requests)

    edited = text.replace("小鹿", "小兔", 1)
    assert edited != text
    outcome = runner.synthesize_draft(draft.job_id, edited, voice_id="voice-a", rate=0.9)
    assert outcome.state is JobState.COMPLETED
    assert runner.jobs.load(outcome.job_id).prosody is None
    assert len(fake.prosody_calls) == 1
    assert all(not request.prosody_spans for request in requests[synthesized:])


def test_prosody_version_mismatch_falls_back_in_runner(tmp_path: Path) -> None:
    fake = FakeLLMAdapter()
    requests: list = []
    runner = _runner(tmp_path, fake, requests)
    draft = runner.generate_draft(
        JobRequest(SourceType.PROMPT, ProcessingMode.GENERATE, "星光小徑")
    )
    manifest = runner.jobs.load(draft.job_id)
    assert manifest.prosody is not None
    runner.jobs.save_prosody_plan(
        draft.job_id, replace(manifest.prosody, version="sentence-prosody-v0")
    )
    text = runner.get_draft_text(draft.job_id)
    outcome = runner.synthesize_draft(draft.job_id, text, voice_id="voice-a", rate=0.9)
    assert outcome.state is JobState.COMPLETED
    assert requests and all(not request.prosody_spans for request in requests)


def test_prosody_skipped_for_gemini_provider(tmp_path: Path) -> None:
    fake = FakeLLMAdapter()
    requests: list = []
    runner = _runner(tmp_path, fake, requests, provider="gemini")
    draft = runner.generate_draft(
        JobRequest(SourceType.PROMPT, ProcessingMode.GENERATE, "星光小徑")
    )
    assert draft.state is JobState.DRAFT_READY
    assert fake.prosody_calls == []
    assert runner.jobs.load(draft.job_id).prosody is None


def test_prosody_authorization_snapshot_survives_provider_switch(tmp_path: Path) -> None:
    """Confirm-time snapshot wins over settings changed mid-generation.

    Confirmed as Gemini (budget excludes annotation) then switched to
    Azure: no extra call beyond the authorized budget. Confirmed as
    Azure then switched to Gemini: the authorized call still happens.
    """
    for name, authorized, provider, expected in (
        ("gemini-then-azure", False, "azure", 0),
        ("azure-then-gemini", True, "gemini", 1),
    ):
        fake = FakeLLMAdapter()
        runner = _runner(tmp_path / name, fake, [], enabled=True, provider=provider)
        auth = RemoteAuthorization(
            True, "llm-share.duotify.com", True, 0,
            sentence_prosody_authorized=authorized,
        )
        runner.generate_draft(
            JobRequest(SourceType.PROMPT, ProcessingMode.GENERATE, "星光小徑"),
            authorization=auth,
        )
        assert len(fake.prosody_calls) == expected
