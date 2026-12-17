"""Central bedtime narration audio profile (2026-12-18 listening feedback).

All tunable listening parameters live here so they can be adjusted in one
place after real-device listening.  The values come from the ChatGPT/Gemini
discussion of the measured finished file (8:12, -19.5 LUFS, LRA 2.3 LU,
narration starting immediately, only 7 pauses over 0.4 s): quieter overall,
stage-shaped rate/pitch/gain instead of one flat speed, wider pauses, and
music-only intro/outro so the story does not start or stop abruptly.

Only bedtime narration uses this profile.  Standard (idiom-origin) mode
keeps its previous behaviour; see ``STANDARD_*`` below.
"""

from __future__ import annotations

from dataclasses import dataclass

#: Bump when any value below changes; it joins the TTS cache key so old
#: synthesized segments are never reused under new prosody.
BEDTIME_AUDIO_PROFILE_VERSION = "bedtime-audio-v1"

# --- Final loudness (two-pass: measure, then one fixed gain) ---------------
#: Bedtime target.  -19 LUFS measured "too loud" and flat; -23 LUFS is the
#: broadcast-style reference both reviewers converged on.
BEDTIME_TARGET_LUFS = -23.0
BEDTIME_MAX_TRUE_PEAK_DBTP = -3.0
#: Standard mode keeps the historical target, only the measurement method
#: changes (fixed gain instead of dynamic loudnorm compression).
STANDARD_TARGET_LUFS = -19.0
STANDARD_MAX_TRUE_PEAK_DBTP = -2.0

# --- Music-only intro / outro ----------------------------------------------
INTRO_SECONDS = 6.0
OUTRO_SECONDS = 15.0
INTRO_FADE_IN_SECONDS = 2.5
#: Music eases from intro level down to the under-narration bed level over
#: this window right before the narration enters (and back up after it).
INTRO_SETTLE_SECONDS = 1.5
OUTRO_FADE_SECONDS = 9.0
#: Intro/outro music sits this far above the under-narration bed level.
INTRO_BGM_BOOST_DB = 5.0

# --- Narration EQ softening -------------------------------------------------
#: Gentle values: remove rumble, tame presence harshness, soften the top.
#: No reverb and no sidechain ducking (reviewers disagreed / artefact risk).
NARRATION_EQ_FILTERS = (
    "highpass=f=75,"
    "equalizer=f=3200:width_type=o:width=1:g=-1.8,"
    "highshelf=f=6000:g=-2"
)

# --- Per-stage prosody -------------------------------------------------------
#: Azure rate below about -25% starts to drag/artefact, so the effective
#: rate (user rate x stage factor) is clamped here instead of stacking.
MIN_EFFECTIVE_RATE = 0.75


@dataclass(frozen=True)
class StageProsody:
    rate_factor: float
    pitch_percent: float
    gain_db: float
    sentence_silence_ms: int
    comma_silence_ms: int
    paragraph_silence_ms: int


#: Keyed by StoryPhase value.  Energy walks downhill: exploration is the
#: reference, winding_down/ending get slower, lower, quieter, airier.
BEDTIME_STAGE_PROSODY: dict[str, StageProsody] = {
    "opening": StageProsody(0.95, -1.0, 0.0, 550, 300, 1000),
    "exploration": StageProsody(1.00, 0.0, 0.0, 450, 280, 900),
    "winding_down": StageProsody(0.88, -3.0, -1.5, 750, 320, 1300),
    "ending": StageProsody(0.80, -5.0, -3.0, 950, 350, 1600),
}

#: Segments without a phase (imported text read as bedtime, legacy drafts)
#: use the calm middle rather than the fastest stage.
DEFAULT_STAGE_PROSODY = BEDTIME_STAGE_PROSODY["winding_down"]


def stage_prosody(phase: object | None) -> StageProsody:
    value = getattr(phase, "value", phase)
    return BEDTIME_STAGE_PROSODY.get(str(value), DEFAULT_STAGE_PROSODY)


def effective_rate(user_rate: float, prosody: StageProsody) -> float:
    """User rate scaled by the stage factor, clamped against drag artefacts."""
    return round(max(MIN_EFFECTIVE_RATE, float(user_rate) * prosody.rate_factor), 4)


_SENTENCE_ENDERS = "。！？!?…"
_CLAUSE_BREAKS = "，、；：,;:"
_CLOSERS = "」』）)】〉》”’\"' \t\r\n"


def chunk_trailing_silence_ms(text: str, prosody: StageProsody) -> int:
    """Pause after a non-final TTS chunk, from its ending punctuation.

    A chunk boundary is a sentence (or clause) boundary the synthesizer
    would otherwise run straight through, because the exact-silence
    settings only apply inside one request.  The pause rides the chunk
    tail (``Tailing-exact``); the next chunk adds no leading silence, so
    the two never stack.  A hard cut mid-sentence gets no pause.
    """
    stripped = text.rstrip(_CLOSERS)
    if not stripped:
        return 0
    last = stripped[-1]
    if last in _SENTENCE_ENDERS:
        return prosody.sentence_silence_ms
    if last in _CLAUSE_BREAKS:
        return prosody.comma_silence_ms
    return 0
