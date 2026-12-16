"""Long segments synthesize in chunks through the job runner and cache."""

from __future__ import annotations

import json
from pathlib import Path

from app.models import JobRequest, JobState, ProcessingMode, SourceType
from tests.integration.test_resynthesis_revision import make_runner


def test_long_segment_chunks_cache_and_progress(tmp_path: Path) -> None:
    calls: list = []
    runner = make_runner(tmp_path, calls)
    draft = runner.generate_draft(
        JobRequest(SourceType.PROMPT, ProcessingMode.GENERATE, "刻舟求劍")
    )
    long_text = "".join(f"{'山' * 99}。" for _ in range(19))  # 1,900 chars
    events: list[dict] = []
    outcome = runner.synthesize_draft(
        draft.job_id, long_text, voice_id="voice-a", rate=0.85,
        progress=events.append,
    )
    assert outcome.state is JobState.COMPLETED
    # Every adapter call is one <=500-char chunk, never the whole segment.
    assert calls
    assert all(len(text) <= 500 for _voice, _rate, text in calls)
    chunk_events = [event for event in events if "chunk" in event]
    assert chunk_events
    assert chunk_events[-1]["chunk"] == chunk_events[-1]["chunk_total"]
    assert "段完成" in str(chunk_events[-1]["message"])
    refs = json.loads(
        (runner.jobs.job_dir(draft.job_id) / "cache-refs.json").read_text(encoding="utf-8")
    )
    assert refs["tts_chunks"]

    # Re-synthesizing the same text hits the per-chunk cache: no new calls.
    calls_after_first = len(calls)
    again = runner.synthesize_draft(draft.job_id, long_text, voice_id="voice-a", rate=0.85)
    assert again.state is JobState.COMPLETED
    assert len(calls) == calls_after_first
