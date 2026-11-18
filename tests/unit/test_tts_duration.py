"""Tests for the speech duration estimation helpers used by the GUI."""

from __future__ import annotations

import pytest

from app.tts.duration import (
    chars_for_seconds,
    count_speech_chars,
    duration_gap,
    estimate_speech_seconds,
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
