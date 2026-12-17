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
from app.story.prompts import (
    POLISH_PROMPT_VERSION,
    STORY_PROCESSOR_VERSION,
    load_prompt,
    story_processor_version,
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


def _story_with_text(text: str) -> StoryResult:
    return replace(
        _story_a(),
        segments=(StorySegment(0, text, StoryPhase.OPENING, 10.0),) + _story_a().segments[1:],
    )


def test_simplified_table_no_false_positive_on_legit_traditional() -> None:
    # 污染/污漬/污水 （污）, 人云亦云/不知所云 （云） are legitimate
    # Traditional; 皇后/公里 are shared forms.
    StoryValidator().validate(
        _story_with_text(
            "河水受到污染，小兔子清洗身上的污漬，大家一起清理污水，"
            "皇后住在三公里外，村裡人云亦云，他卻不知所云。"
        )
    )


def test_simplified_table_catches_restored_and_high_frequency() -> None:
    for text in ("他还会回来。", "他把一顆白石头放在牆上。", "请给我那个样子的小点心，好吗？"):
        with pytest.raises(StoryQualityError):
            StoryValidator().validate(_story_with_text(text))



def _four_phase_story() -> StoryResult:
    return StoryResult(
        title="四段", language="zh-TW",
        segments=tuple(
            StorySegment(i, f"第{i}段文字。", phase, 10.0)
            for i, phase in enumerate(StoryPhase)
        ),
        metadata={"characters": ["甲"]},
    )

def test_normalize_failure_raises_instead_of_returning_raw() -> None:
    blank = StorySegment(0, "有文字。", StoryPhase.OPENING, 10.0)
    object.__setattr__(blank, "text", "  \n\n ")
    story = replace(_four_phase_story(), segments=(blank,) + _four_phase_story().segments[1:])
    with pytest.raises(ValueError, match="phase would be erased"):
        normalize_story(story)
    only_blank = replace(_story_a(), segments=(blank,))
    with pytest.raises(ValueError, match="every segment is blank"):
        normalize_story(only_blank)


def test_normalize_failure_never_persists_v2_manifest(tmp_path) -> None:
    store = JobStore(tmp_path / "jobs")
    job_id = _prompt_job(store)
    blank = StorySegment(0, "有文字。", StoryPhase.OPENING, 10.0)
    object.__setattr__(blank, "text", " \n ")
    story = replace(_four_phase_story(), segments=(blank,) + _four_phase_story().segments[1:])
    with pytest.raises(ValueError):
        store.save_generated_story(job_id, story)
    saved = store.load(job_id)
    assert saved.story is None
    assert saved.text_format_version == 1


def test_unsplit_segment_keeps_exact_estimated_sec() -> None:
    story = replace(
        _story_a(),
        segments=(StorySegment(0, "只有一段。", StoryPhase.OPENING, 0.1),)
        + _story_a().segments[1:],
    )
    assert normalize_story(story).segments[0].estimated_sec == 0.1


def test_text_format_version_rejects_float() -> None:
    payload = JobManifest(story=_story_a()).to_dict()
    payload["text_format_version"] = 2.0
    with pytest.raises(Exception):
        JobManifest.from_dict(json.loads(json.dumps(payload)))
    with pytest.raises(ValueError):
        canonical_story_text(_story_a(), 2.0)  # type: ignore[arg-type]


def _legacy_completed(store: JobStore, story: StoryResult, override=None) -> str:
    from app.core.manifest import write_manifest
    from app.imports.text_source import sha256_text
    from app.models import SegmentRecord

    job_id = _prompt_job(store)
    manifest = store.load(job_id)
    canonical = canonical_story_text(story, 1)
    legacy = replace(
        manifest,
        story=story,
        segments=tuple(
            SegmentRecord(index=s.index, text_hash=sha256_text(s.text)) for s in story.segments
        ),
        source_text_sha256=hashlib.sha256(canonical.encode("utf-8")).hexdigest(),
        pronunciation_overrides=(override,) if override else (),
        state=JobState.COMPLETED,
        text_format_version=1,
    )
    write_manifest(legacy, store.manifest_path(job_id))
    # Simulate a truly old file: drop the version field entirely.
    payload = json.loads(store.manifest_path(job_id).read_text(encoding="utf-8"))
    payload.pop("text_format_version")
    store.manifest_path(job_id).write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
    return job_id


def test_legacy_manifest_load_save_resynthesize_keeps_hash_offset_cache(tmp_path) -> None:
    from app.core.manifest import write_manifest

    store = JobStore(tmp_path / "jobs")
    story = _story_a()
    canonical = canonical_story_text(story, 1)
    start = canonical.index("文字", 30)
    override = PronunciationOverride(
        start, start + 2, "文字", "ㄨㄣˊ ㄗˋ",
        hashlib.sha256(canonical.encode("utf-8")).hexdigest(),
    )
    job_id = _legacy_completed(store, story, override)
    loaded = store.load(job_id)
    assert loaded.text_format_version == 1
    write_manifest(loaded, store.manifest_path(job_id))  # save round-trip
    text, digest = store.pronunciation_snapshot(job_id)
    assert (text, digest) == (canonical, override.source_text_sha256)
    parent_key = store.segment_cache_key(job_id, 3, voice_id="v", rate=0.9)
    child = store.create_resynthesis_revision_job(
        job_id, story=story, request=loaded.request,
        pronunciation_overrides=(override,),
    )
    assert child.text_format_version == 1
    assert store.pronunciation_snapshot(child.job_id) == (text, digest)
    assert child.pronunciation_overrides[0].active
    assert child.pronunciation_overrides[0].start == start
    assert store.segment_cache_key(child.job_id, 3, voice_id="v", rate=0.9) == parent_key


def test_bank_walk_counterexample_override_not_rebound(tmp_path) -> None:
    store = JobStore(tmp_path / "jobs")
    story = StoryResult(
        title="銀行", language="zh-TW",
        segments=(StorySegment(0, "銀行就在前面。", StoryPhase.OPENING, 5.0),),
        metadata={"characters": ["甲"]},
    )
    canonical = canonical_story_text(story, 1)
    override = PronunciationOverride(
        1, 2, "行", "ㄏㄤˊ", hashlib.sha256(canonical.encode("utf-8")).hexdigest()
    )
    job_id = _legacy_completed(store, story, override)
    edited = replace(
        story, segments=(StorySegment(0, "步行就到前面。", StoryPhase.OPENING, 5.0),)
    )
    child = store.create_resynthesis_revision_job(
        job_id, story=edited, request=store.load(job_id).request,
        pronunciation_overrides=(override,),
    )
    # Same offset, same character, different word: must not stay active.
    assert child.pronunciation_overrides
    assert all(not item.active for item in child.pronunciation_overrides)


def test_v2_override_in_later_segment_maps_to_local_offset(tmp_path) -> None:
    store = JobStore(tmp_path / "jobs")
    job_id = _prompt_job(store)
    saved = store.save_generated_story(job_id, _story_b())
    text, digest = store.pronunciation_snapshot(job_id)
    ranges = store.segment_ranges(job_id)
    target_range = ranges[3]
    target = text[target_range.start : target_range.start + 2]
    override = PronunciationOverride(
        target_range.start, target_range.start + 2, target, "ㄒㄧㄠˇ", digest
    )
    store.save_pronunciation_override(job_id, override)
    local = store.segment_overrides(job_id, 3)
    assert len(local) == 1
    assert local[0].start == 0
    assert saved.text_format_version == 2


def test_v2_pronunciation_revision_child_keeps_v2_same_hash(tmp_path) -> None:
    # A cross-paragraph override cannot exist under v2: the matched text
    # would have to include the blank-line separator, which the override
    # contract (Han characters only) rejects.  So a v2 pronunciation
    # revision never needs re-segmentation; the child inherits v2 and
    # the canonical hash/offset are unchanged.  (The v1-on-resegment
    # branch in create_pronunciation_revision_job remains as defence
    # for imported-text parents, covered by test_pronunciation_revision.)
    from app.core.manifest import write_manifest

    store = JobStore(tmp_path / "jobs")
    job_id = _prompt_job(store)
    store.save_generated_story(job_id, _story_b())
    text, digest = store.pronunciation_snapshot(job_id)
    ranges = store.segment_ranges(job_id)
    target = text[ranges[1].start : ranges[1].start + 2]
    override = PronunciationOverride(ranges[1].start, ranges[1].start + 2, target, "ㄒㄧㄠˇ", digest)
    manifest = store.load(job_id)
    output = tmp_path / "parent.mp3"
    output.write_bytes(b"fake-mp3")
    # Mark every segment done with a wav so unaffected segments reuse.
    import wave as _wave
    from app.models import SegmentState as _SS
    for index in range(len(manifest.segments)):
        wav = tmp_path / f"seg-{index}.wav"
        with _wave.open(str(wav), "wb") as out:
            out.setnchannels(1); out.setsampwidth(2); out.setframerate(8000)
            out.writeframes(b"\x00\x00" * 800)
        store.set_segment_state(job_id, index, _SS.RUNNING)
        final = store.job_dir(job_id) / "segments" / f"{index:04d}.wav"
        store.commit_segment_artifact(job_id, index, wav, final, cache_key=f"k{index}")
    manifest = store.load(job_id)
    write_manifest(
        replace(manifest, state=JobState.COMPLETED, tts_provider="mock",
                output_path=str(output), duration_sec=1.0),
        store.manifest_path(job_id),
    )
    plan = store.plan_pronunciation_revision(job_id, (override,))
    assert plan.requires_resegmentation is False
    child = store.create_pronunciation_revision_job(job_id, (override,), plan)
    assert child.text_format_version == 2
    assert store.pronunciation_snapshot(child.job_id) == (text, digest)
    assert child.pronunciation_overrides[0].start == override.start


def test_txt_import_source_hash_unchanged(tmp_path) -> None:
    from app.models import ProcessingMode as _PM
    from app.models import SourceType as _ST

    store = JobStore(tmp_path / "jobs")
    source = "第一段。\r\n\r\n第二段。\n\n\n第三段。  \n"
    manifest = store.create_job(
        JobRequest(_ST.PASTE, _PM.DIRECT, source, rights_confirmed=True)
    )
    text, digest = store.pronunciation_snapshot(manifest.job_id)
    assert text == source
    assert digest == hashlib.sha256(source.encode("utf-8")).hexdigest()
    assert store.load(manifest.job_id).text_format_version == 1


def test_processor_version_base_shared_only_polish_carries_suffix() -> None:
    # R02: the base identity never bumped v1->v2; a polish-prompt change
    # invalidates polish drafts only, GENERATE/DIRECT keys are untouched.
    assert STORY_PROCESSOR_VERSION == "story-validation-v1"
    assert story_processor_version("generate") == "story-validation-v1"
    assert story_processor_version("direct") == "story-validation-v1"
    assert story_processor_version("polish") == f"story-validation-v1:{POLISH_PROMPT_VERSION}"
    assert story_processor_version("generate", pacing_policy_version="pacing-x") == (
        "story-validation-v1:pacing-x"
    )
    assert story_processor_version("generate", idiom_bedtime=True) == (
        "story-validation-v1:idiom-bedtime-v2"
    )


def test_polish_prompt_version_matches_prompt_content() -> None:
    # R03: polish_v1.txt carries the paragraph-boundary rule (v2) plus
    # listening-narrative / minimal-edit rules (v3); if the prompt text
    # changes again, bump POLISH_PROMPT_VERSION with it.
    prompt = load_prompt("polish_v1.txt")
    assert "保留原有段落邊界" in prompt
    assert "不得把多個段落合併成一段" in prompt
    assert "聽覺敘事與最小修改" in prompt
    assert "晚上八點半" in prompt and "三百公尺" in prompt
    assert "最小局部修改" in prompt
    # P1: polish preserves the original emotion/energy trajectory and must
    # not apply bedtime atmosphere / energy-down to imported text.
    assert "原文語意與事實＞保留原文情緒與能量走向＞自然朗讀" in prompt
    assert "不套用睡前氛圍或能量往下改寫原文情緒" in prompt
    assert "＞睡前氛圍與能量往下＞" not in prompt
    # P2 wording matches the writing prompts.
    assert "不過度口語化" in prompt and "自然、清楚的口語句型" in prompt
    assert "不新增刻意維持注意力的懸念" in prompt and "自然未知" in prompt
    assert POLISH_PROMPT_VERSION == "polish-v3"
