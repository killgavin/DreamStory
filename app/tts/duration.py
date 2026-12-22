"""Speech duration estimation and the shared story pacing policy.

Core logic: estimate = non-whitespace chars * 60 / (chars_per_minute * rate).
New work uses a single provisional fallback of 250 chars per minute at rate 1.0
for story generation targets, draft estimates and storyboard timing. 250 is a
provisional fallback, not a measured optimum; real audio duration is always
measured by ffprobe in app.audio.processor and must never consume these values.
Key risk: pacing is versioned. Legacy v1/v2 (and legacy idiom) work keeps the
180 chars-per-minute generation baseline so saved drafts and caches keep their
original meaning, while new work resolves to the 250 policy through a distinct
prompt version. Changing a global constant alone would silently make new work
read old cached drafts.
"""

from __future__ import annotations

import math
from dataclasses import dataclass

DEFAULT_CHARS_PER_MINUTE = 250.0
DEFAULT_DURATION_TOLERANCE = 0.15

#: New-work generation baseline. Kept as a named constant so documentation and
#: legacy code paths can refer to it; :data:`NEW_WORK_PACING_POLICY` is the value
#: every new-work calculation must actually use.
STORY_GENERATION_CHARS_PER_MINUTE = 250.0

#: Historical generation baseline. Never change it: legacy work must keep
#: reproducing the drafts and cache keys that were built at 180 cpm.
LEGACY_STORY_GENERATION_CHARS_PER_MINUTE = 180.0
STORY_GENERATION_CHAR_TOLERANCE = 0.15

#: Pacing policies are part of the story identity. Never reuse a version string
#: for a different baseline, or new work can read a draft generated to a
#: different target length.
PACING_POLICY_VERSION = "pacing-v2"
LEGACY_PACING_POLICY_VERSION = "pacing-v1"

#: Prompt version that marks newly created work. It is the cache-identity
#: discriminator that keeps the 250 fallback away from legacy 180 drafts.
NEW_WORK_PROMPT_VERSION = "v3"



@dataclass(frozen=True)
class PacingPolicy:
    """One versioned baseline used by every new-work duration calculation.

    Core logic: carry the version string next to the baseline so a policy can
    never be applied without also being identified in a cache key.
    Key risk: this object is advisory metadata; it must not be persisted as a
    claim that the baseline was measured.
    """

    version: str
    chars_per_minute: float
    char_tolerance: float = STORY_GENERATION_CHAR_TOLERANCE

    def __post_init__(self) -> None:
        if not isinstance(self.version, str) or not self.version.strip():
            raise ValueError("pacing policy version is required")
        if not isinstance(self.chars_per_minute, (int, float)) or isinstance(self.chars_per_minute, bool):
            raise ValueError("chars_per_minute must be a positive number")
        if not math.isfinite(self.chars_per_minute) or self.chars_per_minute <= 0:
            raise ValueError("chars_per_minute must be positive")
        if not 0 <= self.char_tolerance < 1:
            raise ValueError("char_tolerance must be in the range [0, 1)")

    def generation_targets(self, duration_min: int, rate: float = 1.0) -> tuple[int, int, int]:
        """Return ``(target, lower, upper)`` using this policy's baseline."""
        return story_generation_char_targets(
            duration_min,
            rate=rate,
            tolerance=self.char_tolerance,
            chars_per_minute=self.chars_per_minute,
        )

    def seconds_for(self, text: str, rate: float = 1.0) -> float:
        """Estimate spoken seconds for ``text`` using this policy's baseline."""
        return estimate_speech_seconds(text, rate=rate, chars_per_minute=self.chars_per_minute)

    def chars_for(self, seconds: float, rate: float = 1.0) -> int:
        """Characters that fill ``seconds`` using this policy's baseline."""
        return chars_for_seconds(seconds, rate=rate, chars_per_minute=self.chars_per_minute)


#: Provisional unified fallback for newly created work. 250 is explicitly not a
#: verified optimum; only an offline calibration report may propose a candidate.
NEW_WORK_PACING_POLICY = PacingPolicy(
    version=PACING_POLICY_VERSION,
    chars_per_minute=STORY_GENERATION_CHARS_PER_MINUTE,
)

#: Legacy generation baseline preserved so v1/v2 and legacy idiom work keeps its
#: saved drafts, caches and retry semantics.
LEGACY_PACING_POLICY = PacingPolicy(
    version=LEGACY_PACING_POLICY_VERSION,
    chars_per_minute=LEGACY_STORY_GENERATION_CHARS_PER_MINUTE,
)


def is_new_work_prompt_version(prompt_version: str, *, story_kind: str = "original") -> bool:
    """Return whether ``prompt_version`` selects the 250 new-work pacing policy.

    Core logic: one prompt version (``v3``) marks new work for both story kinds,
    so a single cache discriminator keeps every 250 draft away from legacy 180
    drafts. Anything else (including unknown legacy strings) keeps the 180
    baseline, so an unrecognised historical manifest cannot change meaning.
    Key risk: treating an unknown version as new would silently re-target
    already-saved drafts on retry.
    """
    if not isinstance(prompt_version, str):
        return False
    return prompt_version.strip().lower() == NEW_WORK_PROMPT_VERSION


def pacing_policy_for_prompt_version(prompt_version: str, *, story_kind: str = "original") -> PacingPolicy:
    """Resolve the pacing policy that belongs to ``prompt_version``.

    Core logic: a single place maps prompt identity to pacing baseline, so
    generation targets, GUI estimates and storyboard timing cannot drift.
    Key risk: callers must persist the returned ``version`` in any cache key
    they build from these numbers.
    """
    return (
        NEW_WORK_PACING_POLICY
        if is_new_work_prompt_version(prompt_version, story_kind=story_kind)
        else LEGACY_PACING_POLICY
    )


def effective_rate_for_provider(provider: str, rate: float) -> float:
    """Coarse provider rate for duration estimates.

    Gemini synthesis ignores the Azure rate setting (fixed 1.0 in the
    adapter path), so estimates for Gemini must not apply the UI rate;
    Azure/mock keep the selected rate. This is a rough correction only:
    the configured duration is a reference value, not a target to hit.
    """
    return 1.0 if str(provider).strip().lower() == "gemini" else rate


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

    Core logic: reuse ``chars_for_seconds`` at the configured generation
    baseline (250 for new work through :func:`pacing_policy_for_prompt_version`,
    180 for legacy work), then round advisory tolerance bounds outward. The
    explicit pace parameter leaves room for future voice calibration.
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
