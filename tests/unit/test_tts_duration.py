"""Tests for the speech duration estimation helpers used by the GUI."""

from __future__ import annotations

import pytest

from app.tts.duration import (
    chars_for_seconds,
    count_speech_chars,
    duration_gap,
    estimate_speech_seconds,
    story_generation_char_targets,
)


def test_count_and_estimate_follow_formula() -> None:
    text = "很久很久以前，在楚地住著一位名叫季布的人。\n他力氣大、箭術也好。"
    chars = count_speech_chars(text)
    assert chars == len("很久很久以前，在楚地住著一位名叫季布的人。他力氣大、箭術也好。")
    assert estimate_speech_seconds(text, rate=1.0) == pytest.approx(chars * 60 / 250)
    assert estimate_speech_seconds(text, rate=0.8) == pytest.approx(chars * 60 / (250 * 0.8))
    assert count_speech_chars("  \n\t ") == 0
    assert estimate_speech_seconds("") == 0.0


def test_estimate_rate_and_chars_rate_contracts() -> None:
    for invalid in (0, -0.5):
        with pytest.raises(ValueError):
            estimate_speech_seconds("故事", rate=invalid)
        with pytest.raises(ValueError):
            estimate_speech_seconds("故事", chars_per_minute=invalid)


def test_duration_gap_matches_mp3_tolerance_band() -> None:
    assert duration_gap(850.0, 1000.0, 0.15) is None
    assert duration_gap(1150.0, 1000.0, 0.15) is None
    assert duration_gap(849.0, 1000.0, 0.15) == ("short", 151.0)
    assert duration_gap(1151.0, 1000.0, 0.15) == ("long", 151.0)
    assert duration_gap(188.218, 900.0)[0] == "short"
    with pytest.raises(ValueError):
        duration_gap(1.0, 0.0)
    with pytest.raises(ValueError):
        duration_gap(1.0, 10.0, -0.1)


def test_chars_for_seconds_rounds_up_and_validates() -> None:
    assert chars_for_seconds(900.0, rate=0.9) == 3375
    assert chars_for_seconds(0.0) == 0
    with pytest.raises(ValueError):
        chars_for_seconds(-1.0)
    with pytest.raises(ValueError):
        chars_for_seconds(10.0, rate=0.0)


@pytest.mark.parametrize(
    ("duration_min", "rate", "expected"),
    [
        (1, 1.0, (180, 153, 207)),
        (15, 0.9, (2430, 2065, 2795)),
        (20, 0.8, (2880, 2448, 3312)),
        (10000, 1.0, (1800000, 1530000, 2070000)),
    ],
)
def test_story_generation_targets_reuse_rate_aware_duration_conversion(
    duration_min: int, rate: float, expected: tuple[int, int, int]
) -> None:
    """Calculate target and advisory bounds using the shared conversion."""
    assert story_generation_char_targets(duration_min, rate) == expected


def test_story_generation_bounds_round_outward_and_do_not_add_duration_cap() -> None:
    """Round the soft bounds outward and accept large positive durations."""
    assert story_generation_char_targets(7, 0.83) == (1046, 889, 1203)
    assert story_generation_char_targets(5, 0.8, chars_per_minute=200) == (800, 680, 920)
    target, lower, upper = story_generation_char_targets(1_000_000)
    assert target == 180_000_000
    assert lower <= target <= upper
    for invalid_duration in (0, -1, 1.5, True):
        with pytest.raises(ValueError):
            story_generation_char_targets(invalid_duration)  # type: ignore[arg-type]
