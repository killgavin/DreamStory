"""Text-format contract: paragraph segments, versioned canonical join."""

from __future__ import annotations

import hashlib
import json
from dataclasses import replace

import pytest

from app.core.pipeline import JobStore
from app.models import (
    JobManifest,
    JobRequest,
    JobState,
    ProcessingMode,
    PronunciationOverride,
    SourceType,
    StoryPhase,
    StoryResult,
    StorySegment,
)
from app.story.text_format import (
    canonical_story_text,
    normalize_story,
    segment_text_ranges,
    split_paragraphs,
    story_from_editor_text,
)
from app.story.validation import StoryQualityError, StoryValidator


def _story_a() -> StoryResult:
    """Sample-A structure: many short segments, no newlines inside."""
    phases = [StoryPhase.OPENING] * 5 + [StoryPhase.EXPLORATION] * 8
    phases += [StoryPhase.WINDING_DOWN] * 5 + [StoryPhase.ENDING] * 2
    return StoryResult(
        title="合成樣本甲",
        language="zh-TW",
        segments=tuple(
            StorySegment(index=i, text=f"第{i}段的文字在這裡。", phase=phase, estimated_sec=10.0)
            for i, phase in enumerate(phases)
        ),
        metadata={"characters": ["甲", "乙"]},
    )


def _story_b() -> StoryResult:
    """Sample-B structure: few block segments with blank lines inside."""
    blocks = [
        ("第一段文字。\n\n第二段文字。\n\n第三段文字。", StoryPhase.OPENING),
        ("第四段文字。\n\n「晚安。」他說。\n\n第五段文字。", StoryPhase.EXPLORATION),
        ("第六段文字。\r\n\r\n第七段文字。", StoryPhase.WINDING_DOWN),
        ("第八段文字。", StoryPhase.ENDING),
    ]
    return StoryResult(
        title="合成樣本乙",
        language="zh-TW",
        segments=tuple(
            StorySegment(index=i, text=text, phase=phase, estimated_sec=40.0)
            for i, (text, phase) in enumerate(blocks)
        ),
        metadata={"characters": ["甲", "乙"]},
    )


def test_sample_a_v2_canonical_has_blank_lines() -> None:
    story = _story_a()
    assert "\n" not in canonical_story_text(story, 1)
    canonical = canonical_story_text(story, 2)
    assert canonical.count("\n\n") == len(story.segments) - 1


def test_sample_b_normalize_splits_paragraphs() -> None:
    normalized = normalize_story(_story_b())
    assert len(normalized.segments) == 9
    assert all("\n" not in segment.text for segment in normalized.segments)
    assert [segment.index for segment in normalized.segments] == list(range(9))
    assert normalized.segments[1].phase is StoryPhase.OPENING
    # estimated_sec redistributed by character share, total preserved.
    assert sum(s.estimated_sec for s in normalized.segments) == pytest.approx(160.0)


def test_normalize_is_idempotent() -> None:
    for story in (_story_a(), _story_b()):
        once = normalize_story(story)
        assert normalize_story(once) == once


def test_single_newline_is_paragraph_boundary() -> None:
    assert split_paragraphs("甲。\n乙。\n\n\n丙。\r\n丁。") == ("甲。", "乙。", "丙。", "丁。")


def test_segment_ranges_skip_v2_separators() -> None:
    story = normalize_story(_story_b())
    canonical = canonical_story_text(story, 2)
    for segment, (start, end) in zip(story.segments, segment_text_ranges(story, 2)):
        assert canonical[start:end] == segment.text


def test_old_manifest_without_version_defaults_to_legacy() -> None:
    manifest = JobManifest(story=_story_a())
    payload = manifest.to_dict()
    payload.pop("text_format_version")
    loaded = JobManifest.from_dict(json.loads(json.dumps(payload)))
    assert loaded.text_format_version == 1
    assert canonical_story_text(loaded.story, loaded.text_format_version) == "".join(
        segment.text for segment in _story_a().segments
    )


def _prompt_job(store: JobStore) -> str:
    request = JobRequest(SourceType.PROMPT, ProcessingMode.GENERATE, "星空")
    return store.create_job(request).job_id


def test_save_generated_story_lands_in_v2(tmp_path) -> None:
    store = JobStore(tmp_path / "jobs")
    job_id = _prompt_job(store)
    saved = store.save_generated_story(job_id, _story_b())
    assert saved.text_format_version == 2
    assert all("\n" not in segment.text for segment in saved.story.segments)
    text, digest = store.pronunciation_snapshot(job_id)
    assert "\n\n" in text
    assert digest == hashlib.sha256(text.encode("utf-8")).hexdigest()


def test_legacy_override_offset_does_not_move(tmp_path) -> None:
    """A v1 story keeps exact offsets; segment ranges tile the text."""
    store = JobStore(tmp_path / "jobs")
    job_id = _prompt_job(store)
    story = _story_a()
    canonical_v1 = canonical_story_text(story, 1)
    target = "文字"
    start = canonical_v1.index(target, 30)
    override = PronunciationOverride(
        start=start,
        end=start + len(target),
        matched_text=target,
        reading_bopomofo="ㄨㄣˊ ㄗˋ",
        source_text_sha256=hashlib.sha256(canonical_v1.encode("utf-8")).hexdigest(),
    )
    # Persist as a legacy manifest directly (no save_generated_story,
    # which would upgrade new output to v2).
    manifest = store.load(job_id)
    from app.core.manifest import write_manifest
    from app.imports.text_source import sha256_text
    from app.models import SegmentRecord

    legacy = replace(
        manifest,
        story=story,
        segments=tuple(
            SegmentRecord(index=s.index, text_hash=sha256_text(s.text)) for s in story.segments
        ),
        source_text_sha256=override.source_text_sha256,
        pronunciation_overrides=(override,),
        text_format_version=1,
    )
    write_manifest(legacy, store.manifest_path(job_id))
    text, digest = store.pronunciation_snapshot(job_id)
    assert text == canonical_v1
    assert text[override.start : override.end] == target
    ranges = store.segment_ranges(job_id)
    assert ranges[0].start == 0 and ranges[-1].end == len(text)
    containing = [r for r in ranges if r.start <= override.start and override.end <= r.end]
    assert len(containing) == 1
    local = store.segment_overrides(job_id, containing[0].index)
    assert local and local[0].matched_text == target


def test_cache_hash_splits_by_format_version() -> None:
    story = _story_a()
    v1 = hashlib.sha256(canonical_story_text(story, 1).encode("utf-8")).hexdigest()
    v2 = hashlib.sha256(canonical_story_text(story, 2).encode("utf-8")).hexdigest()
    assert v1 != v2


def test_editor_text_round_trips_paragraphs() -> None:
    story = story_from_editor_text(_story_a(), "第一段。\n\n第二段。\n第三段。\n\n\n第四段。")
    assert [s.text for s in story.segments] == ["第一段。", "第二段。", "第三段。", "第四段。"]
    assert canonical_story_text(story, 2) == "第一段。\n\n第二段。\n\n第三段。\n\n第四段。"


def test_simplified_stone_is_caught() -> None:
    story = replace(
        _story_a(),
        segments=(StorySegment(0, "他把一顆白石头放在石牆上。", StoryPhase.OPENING, 10.0),)
        + _story_a().segments[1:],
    )
    with pytest.raises(StoryQualityError):
        StoryValidator().validate(story)


def test_traditional_prose_not_flagged() -> None:
    story = replace(
        _story_a(),
        segments=(
            StorySegment(
                0,
                "石頭落在河邊，孩子們聽著風聲，媽媽說晚安，星星亮晶晶，他們慢慢走回家。",
                StoryPhase.OPENING,
                10.0,
            ),
        )
        + _story_a().segments[1:],
    )
    StoryValidator().validate(story)  # must not raise


def test_shared_traditional_characters_not_flagged_as_simplified() -> None:
    # Characters identical in Traditional and Simplified （作/梯/士/系/然/曾/
    # 常/真/困/溫/燥/郁/游/毽/蜂/蝶/筆/后/里/准） must never be treated as
    # simplified-only; the Phase 1 Fake idiom draft （農夫在田裡工作） exposed
    # 「作」 as a false positive after the merge.
    story = replace(
        _story_a(),
        segments=(
            StorySegment(
                0,
                "農夫在田裡工作，走上樓梯，皇后住在三公里外，系統溫暖而乾燥，"
                "蜜蜂與蝴蝶飛過，真的常常如此，困了就休息，踢毽子游泳都好。",
                StoryPhase.OPENING,
                10.0,
            ),
        )
        + _story_a().segments[1:],
    )
    StoryValidator().validate(story)  # must not raise
