"""Re-pressing 「產生語音」creates revision children; parents stay untouched."""

from __future__ import annotations

import hashlib
import re
from dataclasses import replace
from pathlib import Path

from app.audio.processor import AudioOutput
from app.config.paths import DreamStoryPaths
from app.config.settings import AppSettings
from app.gui.job_runner import JobRunner
from app.llm.adapter import LLMGenerationService
from app.llm.fake import FakeLLMAdapter
from app.models import (
    JobRequest,
    JobState,
    ProcessingMode,
    PronunciationOverride,
    SourceType,
)
from app.tts.providers import MockTTSAdapter
from app.tts.service import TTSService


def make_runner(tmp_path: Path, calls: list) -> JobRunner:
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
        tts=replace(AppSettings().tts, provider="mock"),
        audio=replace(AppSettings().audio, background_music_enabled=False),
        output_dir=str(output),
    )

    class StubAudioProcessor:
        def process_segments(self, _segments, output_path, *, expected_duration_sec=None,
                             duration_tolerance=0.15, background_music=False,
                             background_music_seed=None):
            target = Path(output_path)
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(f"mp3:{target.name}".encode())
            return AudioOutput(str(target), expected_duration_sec or 1.0)

    class CountingMock:
        def synthesize(self, request, output_path):
            calls.append((request.voice_id, request.rate, request.text))
            return MockTTSAdapter(duration_sec=0.05).synthesize(request, output_path)

    return JobRunner(
        paths,
        settings,
        story_service=LLMGenerationService(FakeLLMAdapter()),
        audio_processor=StubAudioProcessor(),
        tts_service_factory=lambda _duration: TTSService(CountingMock()),
    )


def completed_story(runner: JobRunner) -> tuple[str, str]:
    draft = runner.generate_draft(
        JobRequest(SourceType.PROMPT, ProcessingMode.GENERATE, "星光小徑")
    )
    text = runner.get_draft_text(draft.job_id)
    outcome = runner.synthesize_draft(draft.job_id, text, voice_id="voice-a", rate=0.9)
    assert outcome.state is JobState.COMPLETED
    return draft.job_id, text


def test_resynthesize_same_voice_rate_hits_cache_and_keeps_parent(tmp_path: Path) -> None:
    calls: list = []
    runner = make_runner(tmp_path, calls)
    parent_id, text = completed_story(runner)
    parent = runner.jobs.load(parent_id)
    parent_bytes = Path(parent.output_path or "").read_bytes()
    calls_after_first = len(calls)
    assert calls_after_first > 0

    outcome = runner.synthesize_draft(parent_id, text, voice_id="voice-a", rate=0.9)

    assert outcome.state is JobState.COMPLETED
    assert outcome.job_id != parent_id
    assert len(calls) == calls_after_first  # cross-job TTS cache, no new synthesis
    child = runner.jobs.load(outcome.job_id)
    assert child.parent_job_id == parent_id
    assert child.revision_number == 1
    assert outcome.output_path is not None and "-r1" in outcome.output_path.name
    assert Path(parent.output_path or "").read_bytes() == parent_bytes
    assert runner.jobs.load(parent_id).output_path == parent.output_path
    assert [item.job_id for item in runner.list_revisions(parent_id)] == [child.job_id]


def test_switching_voice_and_rate_applies_and_revision_numbers_increment(tmp_path: Path) -> None:
    calls: list = []
    runner = make_runner(tmp_path, calls)
    parent_id, text = completed_story(runner)
    first = runner.synthesize_draft(parent_id, text, voice_id="voice-b", rate=0.8)
    # Bedtime stage factor applies on top of the user rate (ending segment:
    # 0.8 x 0.88 clamped to the 0.75 artefact floor).
    assert calls and calls[-1][0] == "voice-b" and calls[-1][1] == 0.75
    child = runner.jobs.load(first.job_id)
    assert child.request.voice_id == "voice-b" and child.request.rate == 0.8
    assert first.output_path is not None and "-r1" in first.output_path.name

    # Pressing again from the revision itself attaches to the root work.
    second = runner.synthesize_draft(first.job_id, text, voice_id="voice-c", rate=1.0)
    grandchild = runner.jobs.load(second.job_id)
    assert grandchild.parent_job_id == parent_id
    assert grandchild.revision_number == 2
    assert second.output_path is not None and "-r2" in second.output_path.name
    assert calls[-1][0] == "voice-c" and calls[-1][1] == 0.88  # 1.0 x ending factor
    assert [item.revision_number for item in runner.list_revisions(parent_id)] == [1, 2]


def _add_override(runner: JobRunner, job_id: str, text: str) -> PronunciationOverride:
    match = re.search(r"[\u3400-\u9fff]{2}", text)
    assert match is not None
    override = PronunciationOverride(
        start=match.start(),
        end=match.end(),
        matched_text=match.group(),
        reading_bopomofo="ㄒㄧㄠˇ ㄌㄨˋ",
        source_text_sha256=hashlib.sha256(text.encode("utf-8")).hexdigest(),
    )
    runner.jobs.save_pronunciation_override(job_id, override)
    return override


def test_edited_text_resynthesizes_and_override_deactivated_even_when_span_kept(tmp_path: Path) -> None:
    calls: list = []
    runner = make_runner(tmp_path, calls)
    parent_id, text = completed_story(runner)
    override = _add_override(runner, parent_id, text)

    edited = text + "月亮也輕輕說了晚安。"
    outcome = runner.synthesize_draft(parent_id, edited, voice_id="voice-a", rate=0.9)

    assert outcome.state is JobState.COMPLETED
    assert runner.get_draft_text(outcome.job_id) == edited
    assert runner.get_draft_text(parent_id) == text  # parent text untouched
    child = runner.jobs.load(outcome.job_id)
    # Hash changed -> every override deactivates, even though the span
    # text is untouched at the same offset (銀行/步行 lesson: same
    # characters do not prove the same word).  Warning tells the user
    # to re-set pronunciation.
    assert child.pronunciation_overrides
    assert all(not item.active for item in child.pronunciation_overrides)
    assert child.pronunciation_overrides[0].matched_text == override.matched_text
    assert any("重新設定發音" in warning for warning in outcome.warnings)


def test_shifted_override_is_deactivated_with_warning_not_silently_applied(tmp_path: Path) -> None:
    calls: list = []
    runner = make_runner(tmp_path, calls)
    parent_id, text = completed_story(runner)
    _add_override(runner, parent_id, text)

    edited = "今晚的故事開始了。" + text
    outcome = runner.synthesize_draft(parent_id, edited, voice_id="voice-a", rate=0.9)

    assert outcome.state is JobState.COMPLETED
    child = runner.jobs.load(outcome.job_id)
    assert child.pronunciation_overrides
    assert all(not item.active for item in child.pronunciation_overrides)
    assert any("發音設定" in warning for warning in outcome.warnings)


def test_bedtime_cache_key_carries_rate_silences_and_digest(tmp_path: Path) -> None:
    """End-to-end: keys job_runner actually computes include prosody."""
    from app.core.cache import CrossJobCache

    calls: list = []
    runner = make_runner(tmp_path, calls)
    captured: list[dict] = []
    original = CrossJobCache.tts_key

    def spy(text, **kwargs):
        captured.append({"text": text, **kwargs})
        return original(text, **kwargs)

    CrossJobCache.tts_key = staticmethod(spy)
    try:
        completed_story(runner)
    finally:
        CrossJobCache.tts_key = staticmethod(original)
    assert captured
    for entry in captured:
        params = entry["parameters"]
        assert params["audio_profile"] == "bedtime-audio-v2"
        # Sentence pauses ride explicit prosody-span breaks now, so the
        # Sentenceboundary silence is zeroed to avoid stacking.
        assert params["sentence_silence_ms"] == 0
        assert params["sentence_prosody"] == "sentence-prosody-v3"
        assert params["prosody_spans"]
        assert params["comma_silence_ms"] > 0
        assert "trailing_silence_ms" in params
        assert "pitch_percent" in params
        # Effective (stage-factored) rate, never above the user rate 0.9.
        assert 0.75 <= entry["rate"] <= 0.9
        assert "pronunciation_digest" in entry
