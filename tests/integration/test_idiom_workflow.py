"""Offline integration coverage for the idiom job workflow through ``JobRunner``.

Everything here is Fake/Mock or stubbed: no network, no paid provider, no
Azure Speech. The audio path mirrors ``tests/integration/test_audio_output.py``
(Mock TTS + real ffmpeg merge) and skips only when those tools are absent.
"""

from __future__ import annotations

import json
import shutil
from dataclasses import replace
from pathlib import Path

import pytest

from app.config.paths import DreamStoryPaths
from app.config.settings import AppSettings
from app.gui.job_runner import JobRunner
from app.llm.adapter import LLMGenerationService
from app.llm.fake import FakeLLMAdapter
from app.models import (
    IdiomResearch,
    JobRequest,
    JobState,
    NarrativeStyle,
    ProcessingMode,
    ResearchSource,
    ResearchVerificationStatus,
    ReviewStatus,
    SourceType,
    StoryKind,
    StoryPhase,
    StoryResult,
    StorySegment,
)
from app.story.idiom_research import IdiomResearchService, StaticSourceProvider
from app.story.storyboard import story_snapshot_sha256
from app.tts.duration import LEGACY_PACING_POLICY, NEW_WORK_PACING_POLICY, count_speech_chars
from app.tts.providers import MockTTSAdapter
from app.tts.service import TTSService

IDIOM = "畫蛇添足"
SOURCE = ResearchSource(
    title="教育部《成語典》：畫蛇添足",
    locator="https://dict.idioms.moe.edu.tw/idiomView.jsp?ID=123",
    publisher="教育部",
    retrieved_via="fixture",
)


def make_paths(root: Path, output: Path) -> DreamStoryPaths:
    return DreamStoryPaths(
        local_root=root / "local",
        jobs_dir=root / "local" / "data" / "jobs",
        story_cache_dir=root / "local" / "data" / "cache" / "story",
        tts_cache_dir=root / "local" / "data" / "cache" / "tts",
        default_output_dir=output,
    )


def make_settings(output: Path) -> AppSettings:
    base = AppSettings()
    return replace(base, tts=replace(base.tts, provider="mock"), output_dir=str(output))


def idiom_request(duration_min: int = 1, **overrides: object) -> JobRequest:
    return JobRequest(
        SourceType.PROMPT,
        ProcessingMode.GENERATE,
        IDIOM,
        duration_min=duration_min,
        story_kind=StoryKind.IDIOM,
        **overrides,
    )


def verified_research(**overrides: object) -> IdiomResearch:
    values: dict[str, object] = dict(
        idiom=IDIOM,
        meaning="多做無益，反而破壞原本的成果。",
        source_title=SOURCE.title,
        core_event="楚國門客比賽畫蛇，先畫完的人又替蛇添足。",
        causality="先畫完的人自認有餘裕，於是替蛇添足。",
        outcome="添足的蛇不成蛇，該門客失去原本的酒。",
        moral="做事應恰如其分，過度添加反而敗事。",
        sources=(SOURCE,),
        immutable_facts=("先畫完蛇的人又替蛇添足。",),
        verification_status=ResearchVerificationStatus.VERIFIED,
    )
    values.update(overrides)
    return IdiomResearch(**values)  # type: ignore[arg-type]


def research_payload(research: IdiomResearch) -> dict[str, object]:
    return {
        "idiom": research.idiom,
        "meaning": research.meaning,
        "source_title": research.source_title,
        "core_event": research.core_event,
        "causality": research.causality,
        "outcome": research.outcome,
        "moral": research.moral,
        "people": list(research.people),
        "immutable_facts": list(research.immutable_facts),
        "uncertainties": list(research.uncertainties),
    }


def matching_story(research: IdiomResearch, *, title: str | None = None) -> StoryResult:
    people = "、".join(research.people) or "門客"
    return StoryResult(
        title=title or f"{IDIOM}的故事",
        language="zh-TW",
        segments=(
            StorySegment(0, f"楚國有幾位{people}一起比賽畫蛇，先畫完的人得到一壺酒。"),
            StorySegment(1, f"{research.core_event}{research.causality}"),
            StorySegment(2, f"{research.outcome}{research.moral}這就是「{IDIOM}」的由來。"),
        ),
        metadata={"characters": list(research.people)},
    )


class RecordingMockTTS:
    """Record the exact narration handed to TTS and emit a quiet WAV fixture."""

    def __init__(self) -> None:
        self.texts: list[str] = []

    def synthesize(self, request, output_path):
        self.texts.append(request.text)
        return MockTTSAdapter(duration_sec=0.2).synthesize(request, output_path)


class StubAudioProcessor:
    """Return a fixed ``AudioOutput`` so probe warnings can be tested offline."""

    def __init__(self, warnings: tuple[str, ...] = ()) -> None:
        self.warnings = warnings

    def process_segments(self, segments, output_path, *, expected_duration_sec=None, duration_tolerance=0.15):
        from app.audio.processor import AudioOutput

        target = Path(output_path)
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(b"ID3-stub-audio")
        return AudioOutput(str(target), 0.2, self.warnings)


def make_runner(
    tmp_path: Path,
    fake: FakeLLMAdapter,
    *,
    researcher: object | None = None,
) -> tuple[JobRunner, RecordingMockTTS]:
    output_dir = tmp_path / "輸出 音檔"
    paths = make_paths(tmp_path / "state", output_dir)
    recorder = RecordingMockTTS()
    runner = JobRunner(
        paths,
        make_settings(output_dir),
        story_service=LLMGenerationService(fake),
        tts_service_factory=lambda _duration: TTSService(recorder),
        idiom_researcher=researcher,
    )
    return runner, recorder


def test_generate_draft_persists_research_review_and_no_tts(tmp_path: Path) -> None:
    research = verified_research()
    fake = FakeLLMAdapter(
        research_response=research_payload(research),
        response=matching_story(research),
    )
    researcher = IdiomResearchService(fake, StaticSourceProvider((SOURCE,)))
    runner, recorder = make_runner(tmp_path, fake, researcher=researcher)

    outcome = runner.generate_draft(idiom_request())

    manifest = runner.jobs.load(outcome.job_id)
    assert outcome.state is JobState.DRAFT_READY
    assert manifest.state is JobState.DRAFT_READY
    assert manifest.story is not None and runner.get_draft_text(outcome.job_id).strip()
    assert manifest.research == research
    assert manifest.review_status is ReviewStatus.PASS
    assert manifest.review_reasons == ()
    assert manifest.output_path is None
    assert outcome.output_path is None
    assert fake.research_calls == [IDIOM]
    assert recorder.texts == []
    output_dir = runner.paths.default_output_dir
    assert not output_dir.exists() or not any(output_dir.iterdir())


def test_bedtime_idiom_workflow_skips_research_direct_metaphor(tmp_path: Path) -> None:
    research = verified_research()
    fake = FakeLLMAdapter(research_response=research_payload(research))
    researcher = IdiomResearchService(fake, StaticSourceProvider((SOURCE,)))
    runner, recorder = make_runner(tmp_path, fake, researcher=researcher)

    outcome = runner.generate_draft(
        idiom_request(narrative_style=NarrativeStyle.BEDTIME)
    )

    manifest = runner.jobs.load(outcome.job_id)
    assert manifest.request.story_kind is StoryKind.IDIOM
    assert manifest.request.narrative_style is NarrativeStyle.BEDTIME
    assert manifest.research is None
    assert manifest.story is not None
    assert [segment.phase for segment in manifest.story.segments] == list(StoryPhase)
    assert manifest.review_status is ReviewStatus.PASS
    assert fake.research_calls == []
    assert len(fake.calls) == 1
    assert fake.calls[0][0].effective_narrative_style is NarrativeStyle.BEDTIME
    assert recorder.texts == []


def test_verified_research_can_pass_but_different_research_misses_the_story_cache(tmp_path: Path) -> None:
    first_research = verified_research()
    second_research = verified_research(
        core_event="楚國門客比賽畫蛇，後來有人替蛇添足。",
        outcome="添足的蛇不成蛇，眾人因此笑了起來。",
    )
    fake = FakeLLMAdapter(
        research_response=research_payload(first_research),
        response=matching_story(first_research),
    )
    runner, recorder = make_runner(tmp_path, fake)
    output_dir = runner.paths.default_output_dir

    first = runner.generate_draft(idiom_request(), research=first_research)

    assert runner.jobs.load(first.job_id).review_status is ReviewStatus.PASS
    assert len(fake.calls) == 1

    second_fake = FakeLLMAdapter(response=matching_story(second_research, title="另一個版本的故事"))
    runner.story_service = LLMGenerationService(second_fake)
    second = runner.generate_draft(idiom_request(), research=second_research)

    second_manifest = runner.jobs.load(second.job_id)
    assert second_manifest.research == second_research
    assert len(second_fake.calls) == 1  # A new research digest cannot reuse the old draft.
    assert runner.get_draft_text(second.job_id) != runner.get_draft_text(first.job_id)
    assert second_manifest.output_path is None
    assert recorder.texts == []
    assert not output_dir.exists() or not any(output_dir.iterdir())


@pytest.mark.skipif(
    not shutil.which("ffmpeg") or not shutil.which("ffprobe"),
    reason="ffmpeg and ffprobe must be supplied on PATH",
)
def test_update_draft_clears_storyboard_and_review_then_synthesizes_edited_text(tmp_path: Path) -> None:
    research = verified_research()
    fake = FakeLLMAdapter(response=matching_story(research))
    runner, recorder = make_runner(
        tmp_path, fake, researcher=IdiomResearchService(fake, StaticSourceProvider((SOURCE,)))
    )

    draft = runner.generate_draft(idiom_request(), research=research)
    board = runner.generate_storyboard(draft.job_id)
    assert board.story_sha256 == story_snapshot_sha256(runner.jobs.get_job_story(draft.job_id), runner.jobs.load(draft.job_id).text_format_version)
    assert runner.jobs.load(draft.job_id).review_status is ReviewStatus.PASS

    edited = "楚國門客比賽畫蛇，先畫完的人替蛇添足，最後失去原本的酒。"
    updated = runner.update_draft(draft.job_id, edited)

    assert runner.get_draft_text(draft.job_id) == edited
    assert updated.storyboard is None
    assert runner.get_storyboard(draft.job_id) is None
    assert updated.review_status is None
    assert updated.review_reasons == ()
    assert all(segment.phase is None for segment in updated.story.segments)

    outcome = runner.synthesize_draft(draft.job_id, edited)

    final = runner.jobs.load(outcome.job_id)
    assert outcome.state is JobState.COMPLETED
    assert final.state is JobState.COMPLETED
    assert final.story is not None
    assert "".join(segment.text for segment in final.story.segments) == edited
    assert recorder.texts and "".join(recorder.texts) == edited
    assert len(fake.calls) == 1  # Synthesis never regenerates the draft.
    assert final.output_path is not None and Path(final.output_path).is_file()


def test_storyboard_is_rebound_after_an_edit_and_markdown_export_is_utf8(tmp_path: Path) -> None:
    research = verified_research()
    fake = FakeLLMAdapter(response=matching_story(research))
    runner, _recorder = make_runner(tmp_path, fake)

    draft = runner.generate_draft(idiom_request(), research=research)
    old_board = runner.generate_storyboard(draft.job_id)
    target = tmp_path / "分鏡 匯出" / "storyboard.md"
    written = runner.export_storyboard_markdown(draft.job_id, target)

    text = written.read_text(encoding="utf-8")
    assert written == target
    assert text.endswith("\n")
    assert all(shot.shot_id in text for shot in old_board.shots)

    runner.update_draft(draft.job_id, "楚國門客比賽畫蛇，先畫完的人替蛇添足，最後失去原本的酒。")
    assert runner.get_storyboard(draft.job_id) is None
    with pytest.raises(ValueError, match="no current storyboard"):
        runner.export_storyboard_markdown(draft.job_id, target)

    new_board = runner.generate_storyboard(draft.job_id)
    assert new_board.storyboard_version == f"v2:{NEW_WORK_PACING_POLICY.version}"
    assert new_board.story_sha256 != old_board.story_sha256
    assert new_board.story_sha256 == story_snapshot_sha256(runner.jobs.get_job_story(draft.job_id), runner.jobs.load(draft.job_id).text_format_version)
    assert runner.get_storyboard(draft.job_id) == new_board


def test_storyboard_timing_follows_the_job_pacing_policy(tmp_path: Path) -> None:
    """Legacy and new jobs must not be timed on the wrong baseline.

    Core logic: ``JobRunner.generate_storyboard()`` resolves the policy from the
    manifest's ``prompt_version``, so a saved legacy draft keeps 180-based shot
    timings instead of silently switching to the new 250 fallback.
    Key risk: timing is advisory, but mixing baselines would misreport every
    shot of a re-generated legacy board.
    """
    legacy_request = JobRequest(
        SourceType.PROMPT,
        ProcessingMode.GENERATE,
        "狐狸和月亮",
        duration_min=1,
        prompt_version="v2",
    )
    legacy_runner, _ = make_runner(tmp_path / "legacy", FakeLLMAdapter())
    legacy_draft = legacy_runner.generate_draft(legacy_request)
    legacy_board = legacy_runner.generate_storyboard(legacy_draft.job_id)
    legacy_shot = legacy_board.shots[0]
    legacy_chars = count_speech_chars(legacy_shot.story_text)
    assert legacy_shot.estimated_sec == pytest.approx(
        max(1.0, round(legacy_chars * 60 / (LEGACY_PACING_POLICY.chars_per_minute * legacy_request.rate), 1))
    )

    new_runner, _ = make_runner(tmp_path / "new", FakeLLMAdapter())
    new_draft = new_runner.generate_draft(
        JobRequest(SourceType.PROMPT, ProcessingMode.GENERATE, "狐狸和月亮", duration_min=1)
    )
    new_board = new_runner.generate_storyboard(new_draft.job_id)
    new_shot = new_board.shots[0]
    new_chars = count_speech_chars(new_shot.story_text)
    assert new_shot.estimated_sec == pytest.approx(
        max(1.0, round(new_chars * 60 / (NEW_WORK_PACING_POLICY.chars_per_minute * 0.9), 1))
    )
    assert legacy_shot.estimated_sec > new_shot.estimated_sec


def test_audio_probe_silence_warning_is_persisted_for_calibration(tmp_path: Path) -> None:
    """The processor's long-silence warning must reach a file calibration reads.

    Core logic: ``AudioOutput.warnings`` was previously dropped, so the offline
    calibration could never exclude a long-silence product even though the
    processor detected it. The job now writes ``audio-metadata.json``.
    Key risk: this is observation only; it must not alter the MP3, the manifest
    state or the cache, and must not fire when there is no warning.
    """
    silence_warning = "Audio contains a silence interval longer than 8 seconds; no content was removed."
    fake = FakeLLMAdapter()
    runner, _ = make_runner(tmp_path, fake)
    runner.audio = StubAudioProcessor((silence_warning,))

    draft = runner.generate_draft(
        JobRequest(SourceType.PROMPT, ProcessingMode.GENERATE, "狐狸和月亮", duration_min=1)
    )
    outcome = runner.synthesize_draft(draft.job_id, runner.get_draft_text(draft.job_id))

    metadata_path = runner.jobs.job_dir(outcome.job_id) / "audio-metadata.json"
    assert metadata_path.is_file()
    payload = json.loads(metadata_path.read_text(encoding="utf-8"))
    assert payload["long_silence_sec"] >= 8.0

    quiet_runner, _ = make_runner(tmp_path / "quiet", FakeLLMAdapter())
    quiet_runner.audio = StubAudioProcessor(())
    quiet_draft = quiet_runner.generate_draft(
        JobRequest(SourceType.PROMPT, ProcessingMode.GENERATE, "狐狸和月亮", duration_min=1)
    )
    quiet_outcome = quiet_runner.synthesize_draft(
        quiet_draft.job_id, quiet_runner.get_draft_text(quiet_draft.job_id)
    )
    assert not (quiet_runner.jobs.job_dir(quiet_outcome.job_id) / "audio-metadata.json").exists()


def test_original_bedtime_request_still_produces_four_phases(tmp_path: Path) -> None:
    fake = FakeLLMAdapter()
    runner, recorder = make_runner(tmp_path, fake)

    outcome = runner.generate_draft(
        JobRequest(SourceType.PROMPT, ProcessingMode.GENERATE, "狐狸和月亮")
    )

    manifest = runner.jobs.load(outcome.job_id)
    assert outcome.state is JobState.DRAFT_READY
    assert manifest.research is None
    assert manifest.plan is not None
    assert manifest.review_status is ReviewStatus.PASS
    assert manifest.story is not None
    assert [segment.phase for segment in manifest.story.segments] == list(StoryPhase)
    assert fake.research_calls == []
    assert len(fake.plan_calls) == 1
    assert len(fake.structure_review_calls) == 1
    assert recorder.texts == []

class ScriptedProvider:
    """Return one prepared story per call so the revision loop is observable."""

    def __init__(self, stories: list[StoryResult]) -> None:
        self._stories = list(stories)
        self.calls = 0

    def generate(self, request, *, authorization=None, duplicate_hints=()):  # noqa: ANN001
        self.calls += 1
        index = min(self.calls - 1, len(self._stories) - 1)
        return self._stories[index]

    def polish_text(self, text, *, authorization=None, cancel_event=None):  # noqa: ANN001
        return text

    def complete_json(self, system_prompt, user_prompt, *, authorization=None, cancel_event=None):  # noqa: ANN001
        # Planning/structure-review fixtures come from the offline fake.
        return FakeLLMAdapter().complete_json(
            system_prompt, user_prompt,
            authorization=authorization, cancel_event=cancel_event,
        )


def test_revision_loop_is_bounded_and_keeps_the_best_available_draft(tmp_path: Path) -> None:
    """A story that never mentions the idiom is retried at most twice, then kept."""
    research = verified_research()
    bad_story = StoryResult(
        title="與成語無關的標題",
        language="zh-TW",
        segments=(StorySegment(0, "從前有個人做了一件和成語無關的事，故事裡沒有出現指定的成語。"),),
        metadata={"characters": ["門客"]},
    )
    provider = ScriptedProvider([bad_story, bad_story, bad_story])
    output_dir = tmp_path / "輸出 音檔"
    paths = make_paths(tmp_path / "state", output_dir)
    runner = JobRunner(
        paths,
        make_settings(output_dir),
        story_service=LLMGenerationService(provider),
        tts_service_factory=lambda _duration: TTSService(RecordingMockTTS()),
    )

    outcome = runner.generate_draft(idiom_request(), research=research)

    manifest = runner.jobs.load(outcome.job_id)
    assert outcome.state is JobState.DRAFT_READY
    assert provider.calls == 1 + JobRunner.MAX_STORY_REVISIONS
    assert manifest.review_status is ReviewStatus.NEEDS_REVISION
    assert any("已達自動修正上限" in reason for reason in manifest.review_reasons)
    assert manifest.story is not None
