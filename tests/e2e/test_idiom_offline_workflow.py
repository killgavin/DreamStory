"""One offline end-to-end idiom happy path: research → draft → edit → audio.

Follows the scaffolding of ``tests/e2e/test_offline_workflow.py``: a temp
``DreamStoryPaths``, Mock TTS, and the real ffmpeg merge, so the whole path is
deterministic and requires no network and no paid provider. When ffmpeg is
unavailable the merge is stubbed and only the audio assertions are relaxed.
"""

from __future__ import annotations

import json
import shutil
import subprocess
from dataclasses import replace
from pathlib import Path

from app.audio.processor import AudioOutput, AudioProcessor
from app.config.paths import DreamStoryPaths
from app.config.settings import AppSettings
from app.gui.job_runner import JobRunner
from app.llm.adapter import LLMGenerationService
from app.llm.fake import FakeLLMAdapter
from app.models import (
    JobRequest,
    JobState,
    ProcessingMode,
    ResearchSource,
    ResearchVerificationStatus,
    ReviewStatus,
    SourceType,
    StoryKind,
    StoryResult,
    StorySegment,
)
from app.story.idiom_research import IdiomResearchService, StaticSourceProvider
from app.story.storyboard import story_snapshot_sha256, storyboard_is_current
from app.tts.providers import MockTTSAdapter
from app.tts.service import TTSService

IDIOM = "畫蛇添足"
SOURCE = ResearchSource(
    title="教育部《成語典》：畫蛇添足",
    locator="https://dict.idioms.moe.edu.tw/idiomView.jsp?ID=123",
    publisher="教育部",
    retrieved_via="fixture",
)
EDITED_TEXT = (
    "楚國有幾位門客一起比賽畫蛇，先畫完的人可以得到一壺酒。"
    "先畫完的人覺得自己還有餘裕，便替蛇添上了腳。"
    "添了腳的蛇不再是蛇，他因此失去原本的酒。"
    "後來大家用「畫蛇添足」提醒彼此：做事應恰如其分，過度添加反而敗事。"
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


AUDIO_TOOLS_AVAILABLE = bool(shutil.which("ffmpeg") and shutil.which("ffprobe"))


class StubAudioProcessor:
    """Fallback merger used only when ffmpeg/ffprobe are absent from PATH."""

    def process_segments(self, _segments, output_path, *, expected_duration_sec=None, duration_tolerance=0.15):
        output = Path(output_path)
        output.parent.mkdir(parents=True, exist_ok=True)
        output.write_bytes(b"stub mp3")
        return AudioOutput(str(output), expected_duration_sec or 1.0)


class RecordingMockTTS:
    """Record the exact narration handed to TTS and emit a quiet WAV fixture."""

    def __init__(self) -> None:
        self.texts: list[str] = []

    def synthesize(self, request, output_path):
        self.texts.append(request.text)
        return MockTTSAdapter(duration_sec=0.2).synthesize(request, output_path)


def generated_story(*, title: str = "畫蛇添足的故事") -> StoryResult:
    """A draft written as if it had followed the grounded research."""
    return StoryResult(
        title=title,
        language="zh-TW",
        segments=(
            StorySegment(0, "楚國幾位門客比賽畫蛇，先畫好的人可以得到一壺酒。"),
            StorySegment(1, "有一個人最快畫完，他看看四周，覺得時間還很充裕。"),
            StorySegment(2, "他替蛇加上四隻腳，結果那條蛇看起來一點也不像蛇了。"),
            StorySegment(3, "最後他輸了比賽，大家便用「畫蛇添足」形容多此一舉。"),
        ),
        metadata={"characters": ["門客"]},
    )


def test_idiom_job_runs_from_research_to_audio_with_a_matching_storyboard(tmp_path: Path) -> None:
    output_dir = tmp_path / "輸出 音檔"
    paths = make_paths(tmp_path / "state", output_dir)
    fake = FakeLLMAdapter(
        response=generated_story(),
        research_response={
            "idiom": IDIOM,
            "meaning": "多做無益，反而破壞原本的成果。",
            "source_title": SOURCE.title,
            "core_event": "楚國門客比賽畫蛇，先畫完的人又替蛇添足。",
            "causality": "先畫完的人自認有餘裕，於是替蛇添足。",
            "outcome": "添足的蛇不成蛇，該門客失去原本的酒。",
            "moral": "做事應恰如其分，過度添加反而敗事。",
            "people": ["門客"],
            "immutable_facts": ["先畫完蛇的人又替蛇添足。"],
            "uncertainties": [],
        },
    )
    recorder = RecordingMockTTS()
    runner = JobRunner(
        paths,
        make_settings(output_dir),
        story_service=LLMGenerationService(fake),
        audio_processor=AudioProcessor() if AUDIO_TOOLS_AVAILABLE else StubAudioProcessor(),
        tts_service_factory=lambda _duration: TTSService(recorder),
        idiom_researcher=IdiomResearchService(fake, StaticSourceProvider((SOURCE,))),
    )
    request = JobRequest(
        SourceType.PROMPT,
        ProcessingMode.GENERATE,
        IDIOM,
        duration_min=1,
        story_kind=StoryKind.IDIOM,
    )

    draft = runner.generate_draft(request)
    draft_manifest = runner.jobs.load(draft.job_id)

    assert draft.state is JobState.DRAFT_READY
    assert draft_manifest.research is not None
    assert draft_manifest.research.verification_status is ResearchVerificationStatus.VERIFIED
    assert draft_manifest.research.sources == (SOURCE,)
    assert draft_manifest.review_status is ReviewStatus.PASS
    assert draft_manifest.output_path is None
    assert recorder.texts == []  # Generating a draft never reaches TTS.
    assert fake.research_calls == [IDIOM]

    updated = runner.update_draft(draft.job_id, EDITED_TEXT)
    assert updated.review_status is None
    assert updated.storyboard is None
    assert runner.get_draft_text(draft.job_id) == EDITED_TEXT
    assert len(fake.calls) == 1  # Editing never regenerates the story.

    outcome = runner.synthesize_draft(draft.job_id, EDITED_TEXT)

    final = runner.jobs.load(outcome.job_id)
    assert outcome.state is JobState.COMPLETED
    assert final.state is JobState.COMPLETED
    assert final.story is not None
    assert "".join(segment.text for segment in final.story.segments) == EDITED_TEXT
    assert recorder.texts and "".join(recorder.texts) == EDITED_TEXT
    assert len(fake.calls) == 1
    assert outcome.output_path is not None and outcome.output_path.is_file()
    assert final.output_path is not None and Path(final.output_path).is_file()

    board = runner.generate_storyboard(outcome.job_id)
    assert board.story_sha256 == story_snapshot_sha256(final.story, final.text_format_version)
    assert board.storyboard_version == "v2:pacing-v2"
    assert storyboard_is_current(final.story, board, final.text_format_version)
    assert runner.get_storyboard(outcome.job_id) == board

    if AUDIO_TOOLS_AVAILABLE:
        probe = subprocess.run(
            [
                "ffprobe",
                "-v",
                "error",
                "-show_entries",
                "format=duration:stream=codec_name,channels",
                "-of",
                "json",
                str(outcome.output_path),
            ],
            check=True,
            capture_output=True,
            text=True,
            timeout=30,
        )
        stream = json.loads(probe.stdout)["streams"][0]
        assert stream["codec_name"] == "mp3"
        assert stream["channels"] == 1
