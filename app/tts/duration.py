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
