"""Speech duration estimation for pre-flight story length guidance.

Core logic: estimate = non-whitespace chars * 60 / (chars_per_minute * rate),
calibrated on zh-TW Azure Speech samples (about 250 chars per minute at rate 1.0).
Key risk: the estimate is advisory only; MP3 validation in app.audio.processor
always measures real audio duration and must not consume these values.
"""

from __future__ import annotations

import math

DEFAULT_CHARS_PER_MINUTE = 250.0
DEFAULT_DURATION_TOLERANCE = 0.15
STORY_GENERATION_CHARS_PER_MINUTE = 180.0
STORY_GENERATION_CHAR_TOLERANCE = 0.15


def count_speech_chars(text: str) -> int:
    """Count characters that contribute to speech (whitespace excluded)."""
    return sum(1 for char in text if not char.isspace())


def estimate_speech_seconds(
    text: str,
    rate: float = 1.0,
    chars_per_minute: float = DEFAULT_CHARS_PER_MINUTE,
) -> float:
    """Estimate spoken duration in seconds: chars * 60 / (chars_per_minute * rate)."""
    if rate <= 0:
        raise ValueError("rate must be positive")
    if chars_per_minute <= 0:
        raise ValueError("chars_per_minute must be positive")
    return count_speech_chars(text) * 60.0 / (chars_per_minute * rate)


def duration_gap(
    estimate_sec: float,
    target_sec: float,
    tolerance: float = DEFAULT_DURATION_TOLERANCE,
) -> tuple[str, float] | None:
    """Return ("short" | "long", gap seconds) outside tolerance; None within.

    The tolerance only controls advisory GUI warnings; it does not validate audio output.
    """
    if target_sec <= 0:
        raise ValueError("target_sec must be positive")
    if tolerance < 0:
        raise ValueError("tolerance must be non-negative")
    gap = estimate_sec - target_sec
    if abs(gap) <= target_sec * tolerance:
        return None
    return ("short" if gap < 0 else "long", abs(gap))


def chars_for_seconds(
    seconds: float,
    rate: float = 1.0,
    chars_per_minute: float = DEFAULT_CHARS_PER_MINUTE,
) -> int:
    """Characters needed to reach the target length (rounded up)."""
    if seconds < 0:
        raise ValueError("seconds must be non-negative")
    if rate <= 0 or chars_per_minute <= 0:
        raise ValueError("rate and chars_per_minute must be positive")
    return math.ceil(seconds * chars_per_minute * rate / 60.0)


def story_generation_char_targets(
    duration_min: int,
    rate: float = 1.0,
    tolerance: float = STORY_GENERATION_CHAR_TOLERANCE,
    chars_per_minute: float = STORY_GENERATION_CHARS_PER_MINUTE,
) -> tuple[int, int, int]:
    """Return target, inclusive lower, and inclusive upper story character guidance.

    Core logic: reuse ``chars_for_seconds`` at the generation baseline of 180
    characters per minute by default, then round advisory tolerance bounds
    outward. The explicit pace parameter leaves room for future voice calibration.
    Key risk: these values guide generation only; they are not a story length
    limit or an output validation rule.
    """
    if isinstance(duration_min, bool) or not isinstance(duration_min, int) or duration_min <= 0:
        raise ValueError("duration_min must be a positive integer")
    if tolerance < 0 or tolerance >= 1:
        raise ValueError("tolerance must be in the range [0, 1)")

    target = chars_for_seconds(
        duration_min * 60,
        rate=rate,
        chars_per_minute=chars_per_minute,
    )
    lower = math.floor(target * (1 - tolerance))
    upper = math.ceil(target * (1 + tolerance))
    return target, lower, upper
