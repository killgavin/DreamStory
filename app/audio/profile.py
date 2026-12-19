"""Central bedtime narration audio profile (2026-12-18 listening feedback).

All tunable listening parameters live here so they can be adjusted in one
place after real-device listening.  The values come from the ChatGPT/Gemini
discussion of the measured finished file (8:12, -19.5 LUFS, LRA 2.3 LU,
narration starting immediately, only 7 pauses over 0.4 s): quieter overall,
stage-shaped rate/pitch/gain instead of one flat speed, and (v2, from the
user's own reading analysis) slower articulation with shorter pauses
-- target roughly 165-180 chars/min -- plus front/back EQ softening, a
12 s ending voice fade, and
music-only intro/outro so the story does not start or stop abruptly.

Only bedtime narration uses this profile.  Standard (idiom-origin) mode
keeps its previous behaviour; see ``STANDARD_*`` below.
"""

from __future__ import annotations

from dataclasses import dataclass

#: Bump when any value below changes; it joins the TTS cache key so old
#: synthesized segments are never reused under new prosody.
BEDTIME_AUDIO_PROFILE_VERSION = "bedtime-audio-v2"

# --- Final loudness (two-pass: measure, then one fixed gain) ---------------
#: Bedtime target.  -19 LUFS measured "too loud" and flat; -23 LUFS is the
#: broadcast-style reference both reviewers converged on.
BEDTIME_TARGET_LUFS = -24.0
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
#: Front/back softening approved by listening test (2026-12-19): stronger
#: "B" softening for the front ~70% of the narration, lighter "A" for the
#: back, crossfaded over 5 s.  Values are totals (base EQ + tested delta).
NARRATION_EQ_FRONT_FILTERS = (
    "highpass=f=75,"
    "equalizer=f=250:width_type=o:width=1:g=1.2,"
    "equalizer=f=3200:width_type=o:width=1:g=-3.5,"
    "equalizer=f=6000:width_type=o:width=1:g=-1,"
    "highshelf=f=6000:g=-3.5"
)
NARRATION_EQ_BACK_FILTERS = (
    "highpass=f=75,"
    "equalizer=f=250:width_type=o:width=1:g=0.8,"
    "equalizer=f=3200:width_type=o:width=1:g=-2.5,"
    "highshelf=f=6000:g=-2.5"
)
#: Legacy single-chain alias (front values) for any external reference.
NARRATION_EQ_FILTERS = NARRATION_EQ_FRONT_FILTERS
EQ_FRONT_FRACTION = 0.70
EQ_CROSSFADE_SECONDS = 5.0
#: Final narration seconds ease down by this much (voice only, music bed
#: keeps its outro shape); length comes from the recording analysis.
ENDING_VOICE_FADE_SECONDS = 12.0
ENDING_VOICE_FADE_DB = -4.0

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
    "opening": StageProsody(0.94, -1.0, -0.5, 400, 225, 700),
    "exploration": StageProsody(1.00, 0.0, 0.0, 350, 200, 800),
    "winding_down": StageProsody(0.90, -3.0, -1.0, 500, 250, 900),
    "ending": StageProsody(0.88, -5.0, -2.5, 600, 250, 1000),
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
