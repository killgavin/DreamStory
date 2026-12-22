"""Tests for the speech duration estimation helpers used by the GUI."""

from __future__ import annotations

import math

import pytest

from app.tts.duration import (
    DEFAULT_CHARS_PER_MINUTE,
    LEGACY_PACING_POLICY,
    LEGACY_PACING_POLICY_VERSION,
    NEW_WORK_PACING_POLICY,
    NEW_WORK_PROMPT_VERSION,
    PACING_POLICY_VERSION,
    PacingPolicy,
    chars_for_seconds,
    count_speech_chars,
    duration_gap,
    effective_rate_for_provider,
    estimate_speech_seconds,
    is_new_work_prompt_version,
    pacing_policy_for_prompt_version,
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


def test_new_work_policy_is_the_provisional_250_fallback() -> None:
    """250 is a provisional fallback only, never a claimed optimum."""
    assert DEFAULT_CHARS_PER_MINUTE == 250.0
    assert NEW_WORK_PACING_POLICY.chars_per_minute == 250.0
    assert NEW_WORK_PACING_POLICY.version == PACING_POLICY_VERSION == "pacing-v2"
    assert NEW_WORK_PROMPT_VERSION == "v3"


def test_legacy_policy_keeps_the_180_generation_baseline() -> None:
    assert LEGACY_PACING_POLICY.chars_per_minute == 180.0
    assert LEGACY_PACING_POLICY.version == LEGACY_PACING_POLICY_VERSION == "pacing-v1"


@pytest.mark.parametrize(
    ("prompt_version", "story_kind", "expected"),
    [
        ("v1", "original", LEGACY_PACING_POLICY),
        ("v2", "original", LEGACY_PACING_POLICY),
        ("idiom-v1", "idiom", LEGACY_PACING_POLICY),
        ("v1", "idiom", LEGACY_PACING_POLICY),
        ("v2", "idiom", LEGACY_PACING_POLICY),
        ("v3", "original", NEW_WORK_PACING_POLICY),
        ("v3", "idiom", NEW_WORK_PACING_POLICY),
        ("v99", "original", LEGACY_PACING_POLICY),
        ("", "original", LEGACY_PACING_POLICY),
    ],
)
def test_pacing_policy_for_prompt_version(
    prompt_version: str, story_kind: str, expected: PacingPolicy
) -> None:
    """Unknown or legacy versions must never select the 250 baseline."""
    policy = pacing_policy_for_prompt_version(prompt_version, story_kind=story_kind)
    assert policy == expected
    assert policy.chars_per_minute == expected.chars_per_minute
    assert is_new_work_prompt_version(prompt_version, story_kind=story_kind) is (
        expected.version == PACING_POLICY_VERSION
    )


@pytest.mark.parametrize("duration_min", [1, 5, 15, 60])
@pytest.mark.parametrize("rate", [0.80, 0.90, 1.00])
def test_pacing_policy_generation_targets_follow_the_formula(duration_min: int, rate: float) -> None:
    """Target and outward-rounded bounds must match the shared conversion."""
    policy = NEW_WORK_PACING_POLICY
    target, lower, upper = policy.generation_targets(duration_min, rate)
    expected_target = math.ceil(duration_min * 60 * policy.chars_per_minute * rate / 60)
    assert target == expected_target
    assert lower == math.floor(target * (1 - policy.char_tolerance))
    assert upper == math.ceil(target * (1 + policy.char_tolerance))
    assert lower <= target <= upper

    legacy_target, legacy_lower, legacy_upper = LEGACY_PACING_POLICY.generation_targets(duration_min, rate)
    assert legacy_target == math.ceil(duration_min * 60 * 180.0 * rate / 60)
    assert legacy_lower == math.floor(legacy_target * 0.85)
    assert legacy_upper == math.ceil(legacy_target * 1.15)
    assert legacy_target < target


def test_pacing_policy_helpers_match_the_module_level_functions() -> None:
    policy = NEW_WORK_PACING_POLICY
    text = "森林裡的星星"
    assert policy.seconds_for(text, rate=0.9) == pytest.approx(estimate_speech_seconds(text, rate=0.9))
    assert policy.chars_for(900.0, rate=0.9) == chars_for_seconds(900.0, rate=0.9)
    assert policy.generation_targets(15, 0.9) == story_generation_char_targets(15, 0.9)


def test_pacing_policy_rejects_invalid_baselines() -> None:
    for invalid_cpm in (0, -1, float("nan"), float("inf")):
        with pytest.raises(ValueError):
            PacingPolicy(version="pacing-x", chars_per_minute=invalid_cpm)
    with pytest.raises(ValueError):
        PacingPolicy(version="  ", chars_per_minute=250)
    with pytest.raises(ValueError):
        PacingPolicy(version="pacing-x", chars_per_minute=250, char_tolerance=1.0)


@pytest.mark.parametrize(
    ("duration_min", "rate", "expected"),
    [
        (1, 1.0, (250, 212, 288)),
        (5, 0.8, (1000, 850, 1150)),
        (15, 0.9, (3375, 2868, 3882)),
        (20, 0.8, (4000, 3400, 4600)),
        (10000, 1.0, (2500000, 2125000, 2875000)),
    ],
)
def test_story_generation_targets_reuse_rate_aware_duration_conversion(
    duration_min: int, rate: float, expected: tuple[int, int, int]
) -> None:
    """Calculate target and advisory bounds using the shared 250 conversion."""
    assert story_generation_char_targets(duration_min, rate) == expected


def test_story_generation_bounds_round_outward_and_do_not_add_duration_cap() -> None:
    """Round the soft bounds outward and accept large positive durations."""
    assert story_generation_char_targets(7, 0.83) == (1453, 1235, 1671)
    assert story_generation_char_targets(5, 0.8, chars_per_minute=200) == (800, 680, 920)
    target, lower, upper = story_generation_char_targets(1_000_000)
    assert (target, lower, upper) == (250_000_000, 212_500_000, 287_500_000)
    assert lower <= target <= upper
    for invalid_duration in (0, -1, 1.5, True):
        with pytest.raises(ValueError):
            story_generation_char_targets(invalid_duration)  # type: ignore[arg-type]


def test_story_generation_rounding_boundaries_are_outward() -> None:
    """Fractional bounds must floor the lower side and ceil the upper side."""
    # 1 minute at 2.5 cpm -> target ceil(2.5) == 3 -> bounds 2.55 / 3.45.
    assert story_generation_char_targets(1, 1.0, chars_per_minute=2.5) == (3, 2, 4)
    # Integral bounds stay exactly on the tolerance edges.
    assert story_generation_char_targets(1, 1.0, chars_per_minute=100) == (100, 85, 115)


def test_effective_rate_for_provider_gemini_ignores_ui_rate() -> None:
    # Gemini synthesis is fixed at rate 1.0; Azure/mock use the UI rate.
    assert effective_rate_for_provider("gemini", 0.8) == 1.0
    assert effective_rate_for_provider("azure", 0.8) == 0.8
    assert effective_rate_for_provider("mock", 0.9) == 0.9
