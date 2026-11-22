"""Tests for the deterministic offline storyboard module."""

from __future__ import annotations

import pytest

from app.imports.text_source import sha256_text
from app.models import Storyboard, StoryboardShot, StoryResult, StorySegment
from app.story.storyboard import (
    SHOT_TARGET_SECONDS,
    STORYBOARD_VERSION,
    StoryboardError,
    generate_storyboard,
    story_snapshot_sha256,
    storyboard_is_current,
    storyboard_to_markdown,
    validate_storyboard,
)
from app.tts.duration import (
    LEGACY_PACING_POLICY,
    NEW_WORK_PACING_POLICY,
    count_speech_chars,
)


def _story(
    *texts: str,
    title: str = "季布一諾",
    metadata: dict[str, object] | None = None,
) -> StoryResult:
    segments = tuple(
        StorySegment(index=index, text=text) for index, text in enumerate(texts)
    )
    return StoryResult(
        title=title,
        language="zh-TW",
        segments=segments,
        metadata=metadata if metadata is not None else {},
    )


_STORY = _story(
    "很久以前，楚地有位名叫季布的人，他說話從不反悔。\n",
    "有一天，門外下起大雨，雨水沿著屋簷滴落。季布點亮油燈，聽見遠處傳來雷聲。\n",
    "朋友連夜趕來，腳步聲驚醒了村裡的鳥。季布笑著說：我一定幫你！",
    metadata={"characters": ["季布", "朋友"]},
)


def test_constants_are_advisory_and_versioned() -> None:
    assert STORYBOARD_VERSION == "v2"
    assert SHOT_TARGET_SECONDS == 8.0


def test_story_snapshot_hash_is_concatenated_segment_text() -> None:
    expected = sha256_text("".join(segment.text for segment in _STORY.segments))
    assert story_snapshot_sha256(_STORY) == expected
    assert len(expected) == 64


def test_generation_is_deterministic() -> None:
    first = generate_storyboard(_STORY)
    second = generate_storyboard(_STORY)
    assert first == second
    assert [shot.shot_id for shot in first.shots] == [
        shot.shot_id for shot in second.shots
    ]
    assert first.storyboard_version == f"{STORYBOARD_VERSION}:{NEW_WORK_PACING_POLICY.version}"
    assert first.storyboard_version.startswith("v2:pacing-")
    assert first.story_sha256 == story_snapshot_sha256(_STORY)


def test_generation_preserves_every_story_character() -> None:
    board = generate_storyboard(_STORY)
    narration = "".join(segment.text for segment in _STORY.segments)
    rebuilt = "".join(shot.story_text for shot in board.shots)
    assert rebuilt == narration
    assert len(rebuilt) == len(narration)


def test_generation_is_contiguous_and_numbered() -> None:
    board = generate_storyboard(_STORY, chars_per_shot=40)
    assert len(board.shots) > 1
    assert [shot.sequence for shot in board.shots] == list(range(len(board.shots)))
    assert all(shot.shot_id == f"shot-{shot.sequence:03d}" for shot in board.shots)
    assert all(shot.story_text.strip() for shot in board.shots)


def test_single_huge_sentence_is_hard_cut() -> None:
    story = _story("甲" * 55)
    board = generate_storyboard(story, chars_per_shot=20)
    assert [len(shot.story_text) for shot in board.shots] == [20, 20, 15]
    assert "".join(shot.story_text for shot in board.shots) == "甲" * 55


def test_characters_come_only_from_metadata_and_shot_text() -> None:
    board = generate_storyboard(_STORY)
    known = set(_STORY.metadata["characters"])  # type: ignore[index]
    for shot in board.shots:
        assert set(shot.characters) <= known
        assert all(name in shot.story_text for name in shot.characters)
    assert any("季布" in shot.characters for shot in board.shots)


def test_characters_are_per_shot_and_absent_when_not_mentioned() -> None:
    story = _story(
        "季布走進村子。",
        "老人坐在樹下。",
        metadata={"characters": ["季布", "老人"]},
    )
    board = generate_storyboard(story, chars_per_shot=8)
    assert [shot.story_text for shot in board.shots] == ["季布走進村子。", "老人坐在樹下。"]
    assert board.shots[0].characters == ("季布",)
    assert board.shots[1].characters == ("老人",)


def test_missing_metadata_yields_no_characters() -> None:
    story = _story("季布走進村子，遇見一位老人。")
    board = generate_storyboard(story)
    assert all(shot.characters == () for shot in board.shots)


def test_character_order_follows_story_appearance() -> None:
    story = _story(
        "朋友先到，季布後到。",
        metadata={"characters": ["季布", "朋友"]},
    )
    board = generate_storyboard(story)
    assert board.shots[0].characters == ("朋友", "季布")


def test_sound_effects_use_keyword_map_and_default() -> None:
    cases = {
        "雨落了下來。": "雨聲",
        "風吹過溪水，鳥在叫。": "風聲、流水聲、鳥鳴",
        "他推開門，燈火搖動，遠方有雷。": "木門聲、燈火輕響、遠雷",
        "靜靜地坐著。": "環境底噪",
    }
    for text, expected in cases.items():
        board = generate_storyboard(_story(text))
        assert len(board.shots) == 1
        assert board.shots[0].sound_effect == expected


def test_sound_effects_are_limited_to_three_unique_labels() -> None:
    story = _story("風、雨、溪水、鳥、腳步、門、燈、雷全都出現了。")
    board = generate_storyboard(story)
    effects = board.shots[0].sound_effect.split("、")
    assert effects == ["雨聲", "風聲", "流水聲"]
    assert len(effects) == len(set(effects))


def test_estimated_seconds_follow_new_work_pacing_policy() -> None:
    text = "門外下起大雨，季布點亮油燈。" * 6
    story = _story(text)
    board = generate_storyboard(story, chars_per_shot=1000)
    shot = board.shots[0]
    expected = max(
        1.0,
        round(
            count_speech_chars(shot.story_text) * 60 / NEW_WORK_PACING_POLICY.chars_per_minute,
            1,
        ),
    )
    assert NEW_WORK_PACING_POLICY.chars_per_minute == 250.0
    assert shot.estimated_sec == pytest.approx(expected)


def test_prompt_version_selects_the_timing_baseline() -> None:
    """Legacy work keeps 180-based timing while new work defaults to 250."""
    story = _story("門外下起大雨，季布點亮油燈。" * 6)
    new_board = generate_storyboard(story, chars_per_shot=1000, prompt_version="v3")
    legacy_board = generate_storyboard(story, chars_per_shot=1000, prompt_version="v2")
    chars = count_speech_chars(new_board.shots[0].story_text)
    assert new_board.shots[0].estimated_sec == pytest.approx(
        max(1.0, round(chars * 60 / NEW_WORK_PACING_POLICY.chars_per_minute, 1))
    )
    assert legacy_board.shots[0].estimated_sec == pytest.approx(
        max(1.0, round(chars * 60 / LEGACY_PACING_POLICY.chars_per_minute, 1))
    )
    assert legacy_board.shots[0].estimated_sec > new_board.shots[0].estimated_sec


def test_storyboard_version_records_the_baseline_that_timed_it() -> None:
    """A legacy 180-timed board must not claim the new 250 version."""
    story = _story("門外下起大雨，季布點亮油燈。" * 6)
    new_board = generate_storyboard(story, chars_per_shot=1000, prompt_version="v3")
    legacy_board = generate_storyboard(story, chars_per_shot=1000, prompt_version="v2")
    assert new_board.storyboard_version == "v2:pacing-v2"
    assert legacy_board.storyboard_version == "v2:pacing-v1"
    assert new_board.storyboard_version != legacy_board.storyboard_version


def test_explicit_policy_overrides_the_default_baseline() -> None:
    story = _story("門外下起大雨，季布點亮油燈。" * 6)
    board = generate_storyboard(story, chars_per_shot=1000, policy=LEGACY_PACING_POLICY)
    chars = count_speech_chars(board.shots[0].story_text)
    assert board.shots[0].estimated_sec == pytest.approx(
        max(1.0, round(chars * 60 / LEGACY_PACING_POLICY.chars_per_minute, 1))
    )


def test_slower_rate_increases_estimated_seconds() -> None:
    story = _story("門外下起大雨，季布點亮油燈。" * 6)
    normal = generate_storyboard(story, chars_per_shot=1000, rate=1.0)
    slow = generate_storyboard(story, chars_per_shot=1000, rate=0.9)
    assert slow.shots[0].estimated_sec > normal.shots[0].estimated_sec


def test_estimated_seconds_have_a_one_second_floor() -> None:
    board = generate_storyboard(_story("好。"))
    assert board.shots[0].estimated_sec == 1.0


def test_estimated_seconds_formula_with_selected_rate() -> None:
    story = _story("門外下起大雨，季布點亮油燈。" * 6)
    shot = generate_storyboard(story, chars_per_shot=1000, rate=0.9).shots[0]
    expected = round(
        count_speech_chars(shot.story_text) * 60 / (NEW_WORK_PACING_POLICY.chars_per_minute * 0.9), 1
    )
    assert shot.estimated_sec == pytest.approx(expected)


def test_shots_stay_within_the_requested_window() -> None:
    story = _story("第一句話。第二句話！第三句話？第四句話；第五句話\n第六句話。")
    board = generate_storyboard(story, chars_per_shot=12)
    assert all(len(shot.story_text) <= 12 for shot in board.shots)
    assert len(board.shots) > 1
    assert "".join(shot.story_text for shot in board.shots) == "".join(
        segment.text for segment in story.segments
    )


def test_visual_and_action_are_labelled_and_bounded() -> None:
    board = generate_storyboard(_STORY, chars_per_shot=1000)
    shot = board.shots[0]
    assert shot.visual.startswith("畫面：")
    assert "依故事文字延伸的場景構圖" in shot.visual
    assert "氛圍：" in shot.visual
    assert shot.action.startswith("動作：")
    assert len(shot.action) - len("動作：") <= 60
    assert shot.action.endswith("…")
    assert "\n" not in shot.action


@pytest.mark.parametrize("chars_per_shot", [0, -1, -120, True, False, 1.5, "120", None])
def test_invalid_chars_per_shot_raises(chars_per_shot: object) -> None:
    with pytest.raises(ValueError) as excinfo:
        generate_storyboard(_STORY, chars_per_shot=chars_per_shot)  # type: ignore[arg-type]
    assert isinstance(excinfo.value, StoryboardError)
    assert excinfo.value.code == "STORYBOARD_INVALID"


@pytest.mark.parametrize("rate", [0, -1.0, True, float("inf"), float("nan"), "1.0"])
def test_invalid_rate_raises(rate: object) -> None:
    with pytest.raises(StoryboardError):
        generate_storyboard(_STORY, rate=rate)  # type: ignore[arg-type]


def test_validate_passes_for_fresh_board() -> None:
    board = generate_storyboard(_STORY)
    assert validate_storyboard(_STORY, board) is None
    assert storyboard_is_current(_STORY, board) is True


def test_legacy_v1_board_still_validates_by_story_hash() -> None:
    """A stored v1 board must not be rejected merely for its version string."""
    current = generate_storyboard(_STORY)
    legacy = Storyboard(
        story_sha256=current.story_sha256,
        shots=current.shots,
        storyboard_version="v1",
    )
    assert validate_storyboard(_STORY, legacy) is None
    assert storyboard_is_current(_STORY, legacy) is True
    assert storyboard_to_markdown(legacy, title=_STORY.title).count("- 分鏡版本：v1") == 1


def test_validate_detects_edited_story_text() -> None:
    board = generate_storyboard(_STORY)
    assert board.storyboard_version == f"{STORYBOARD_VERSION}:{NEW_WORK_PACING_POLICY.version}"
    assert validate_storyboard(_STORY, board) is None
    edited = _story(
        _STORY.segments[0].text,
        _STORY.segments[1].text.replace("大雨", "小雨"),
        _STORY.segments[2].text,
        metadata={"characters": ["季布", "朋友"]},
    )
    with pytest.raises(StoryboardError):
        validate_storyboard(edited, board)
    assert storyboard_is_current(edited, board) is False


def test_validate_detects_altered_shot_text() -> None:
    board = generate_storyboard(_STORY)
    shots = list(board.shots)
    original = shots[0]
    shots[0] = StoryboardShot(
        shot_id=original.shot_id,
        sequence=original.sequence,
        story_text=original.story_text + "多出來的內容。",
        visual=original.visual,
        characters=original.characters,
        action=original.action,
        sound_effect=original.sound_effect,
        estimated_sec=original.estimated_sec,
    )
    tampered = Storyboard(
        story_sha256=board.story_sha256,
        shots=tuple(shots),
        storyboard_version=board.storyboard_version,
    )
    with pytest.raises(StoryboardError):
        validate_storyboard(_STORY, tampered)
    assert storyboard_is_current(_STORY, tampered) is False


def test_validate_detects_unknown_character() -> None:
    board = generate_storyboard(_STORY)
    shots = list(board.shots)
    original = shots[0]
    shots[0] = StoryboardShot(
        shot_id=original.shot_id,
        sequence=original.sequence,
        story_text=original.story_text,
        visual=original.visual,
        characters=("陌生人",),
        action=original.action,
        sound_effect=original.sound_effect,
        estimated_sec=original.estimated_sec,
    )
    tampered = Storyboard(
        story_sha256=board.story_sha256,
        shots=tuple(shots),
        storyboard_version=board.storyboard_version,
    )
    with pytest.raises(StoryboardError, match="陌生人"):
        validate_storyboard(_STORY, tampered)


def test_storyboard_is_current_handles_none() -> None:
    assert storyboard_is_current(_STORY, None) is False


def test_markdown_contains_all_fields_and_trailing_newline() -> None:
    board = generate_storyboard(_STORY, chars_per_shot=60)
    markdown = storyboard_to_markdown(board, title=_STORY.title)
    assert markdown.endswith("\n")
    assert not markdown.endswith("\n\n")
    assert "\r" not in markdown
    for token in (
        "# 分鏡腳本：季布一諾",
        board.story_sha256[:12],
        "## shot-000",
        "- 順序：1",
        "- 對應故事文字：",
        "- 畫面描述：",
        "- 人物：",
        "- 動作：",
        "- 建議音效：",
        "- 預估時間(秒)：",
    ):
        assert token in markdown
    assert "http://" not in markdown and "https://" not in markdown
    assert markdown == storyboard_to_markdown(board, title=_STORY.title)


def test_markdown_requires_title() -> None:
    board = generate_storyboard(_STORY)
    for bad_title in ("", "   "):
        with pytest.raises(StoryboardError):
            storyboard_to_markdown(board, title=bad_title)


def test_single_segment_short_story_still_produces_one_shot() -> None:
    story = _story("從前從前。")
    board = generate_storyboard(story, chars_per_shot=1000)
    assert len(board.shots) == 1
    assert board.shots[0].sequence == 0
    assert board.shots[0].shot_id == "shot-000"
    assert board.shots[0].story_text == "從前從前。"
    validate_storyboard(story, board)


def test_whitespace_runs_never_produce_blank_shots() -> None:
    story = _story("。", "   　\n" + "後來的句子。" )
    board = generate_storyboard(story, chars_per_shot=3)
    assert all(shot.story_text.strip() for shot in board.shots)
    assert "".join(shot.story_text for shot in board.shots) == "".join(
        segment.text for segment in story.segments
    )
    validate_storyboard(story, board)
