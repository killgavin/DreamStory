"""Deterministic local content-driven background-music synthesis (stdlib only).

Design (2027-01-01 roundtable consensus, approved by Gavin): one theme
song per story. A 3-5 note motif is derived deterministically from the
seed (callers pass a story-content hash, so re-mixing the same story
keeps the same theme), stated in the intro/opening and brought back in
the ending/outro. The accompaniment is soft felt-piano chord blocks
(bass root plus triad struck together, pedal-style tails overlapping
into the next chord; harmonic partials, no vibrato, no metallic
inharmonic partials) replacing the old sine pad, arranged per story
phase from the existing ``MusicCue`` plus the plan's ``small_problem``
flag: brighter simple opening, denser/darker exploration around the
small problem, warming winding-down, sparse slow ending. Scene
textures (ocean breath, soft rain, forest breeze, night crickets) are
synthesized from filtered noise / gated tones, kept quiet under the
narration. Old stories and imported text without a plan fall back to
keyword detection over the story text, then to the default cue, and
still render through this engine.

No gaps: chord blocks ring for several seconds with pedal overlap, a
soft same-chord restrike refreshes the sustain mid-slot, and a light
two-tap echo fills narration
pauses. The music-only intro/outro sit outside the narration span:
phase fractions apply to the narration duration only, so a 6 s intro
and 15 s outro never squeeze the four phase boundaries.

Loudness: the rendered bed is RMS-aligned to a fixed target (peak
capped), because felt-piano notes have a high crest factor and plain
peak normalization would make the bed sound too quiet at the same
configured -15 dB mix level. Note samples come from a module-level
wavetable cache keyed by pitch/brightness, so long stories reuse
notes instead of recomputing sines per note; assembly streams through
a disk-backed float file, keeping peak memory independent of duration.

Output stays mono, deterministic per seed, no
network, no API cost, no third-party component. Fades and the
configured bed level (default -15 dB, adjustable -24 to -6 dB) are
applied later by FFmpeg in ``app.audio.processor``.

Key risk: accompaniment must never fight the narration. Velocities
stay low, the pattern stays slow and low-register, and the motif is
the only foreground element, stated sparingly.
"""

from __future__ import annotations

import hashlib
import math
import os
import random
import wave
from array import array
from dataclasses import dataclass
from pathlib import Path
from typing import Sequence

from app.models import MusicCue, MusicMood, MusicTexture

SAMPLE_RATE = 44_100
BGM_VERSION = "local-bgm-chord-piano-v4"
DEFAULT_PHASE_FRACTIONS = (0.20, 0.45, 0.25, 0.10)
_PHASE_LOOP_SECONDS = (24.0, 48.0, 24.0, 24.0)
_CROSSFADE_SECONDS = 2.0
#: RMS target for the rendered bed before the configured mix level.
_TARGET_RMS = 0.14
_PEAK_CAP = 0.88
#: Motif templates: pentatonic semitone offsets from the tonic, 3-5 notes.
_MOTIF_TEMPLATES = (
    (4, 7, 9, 7),
    (7, 9, 12, 9, 7),
    (4, 7, 12, 9),
    (9, 7, 4, 7),
    (4, 9, 7),
    (12, 9, 7, 9),
    (7, 4, 7, 9, 7),
    (9, 12, 9, 7, 4),
)
#: Chord progressions per phase: (root offset, third) per bar.
#: Opening I-vi-IV-V, exploration vi-IV-I-V (borrowed iv when dark),
#: winding IV-I-vi-V, ending I-vi-IV-I.
_PROGRESSIONS = (
    ((0, 4), (-3, 3), (5, 4), (7, 4)),
    ((-3, 3), (5, 4), (0, 4), (7, 4)),
    ((5, 4), (0, 4), (-3, 3), (7, 4)),
    ((0, 4), (-3, 3), (5, 4), (0, 4)),
)
_DARK_EXPLORATION = ((-3, 3), (5, 3), (-3, 3), (7, 4))
#: Chord voicing (offset from chord root, velocity coefficient):
#: bass root plus triad struck together, optional soft top extension.
_CHORD_VOICING = ((-12, 0.15), (None, 0.105), (7, 0.095), (12, 0.085))
_CHORD_TOP = (None, 0.05)  # offset resolved as 12 + third

_TEXTURE_KEYWORDS: tuple[tuple[MusicTexture, tuple[str, ...]], ...] = (
    (MusicTexture.OCEAN_BREATH, ("海浪", "海邊", "大海", "沙灘", "小船", "船", "湖邊", "溪流", "小溪", "河流")),
    (MusicTexture.RAIN_SOFT, ("下雨", "雨聲", "雨夜", "細雨", "雨滴", "窗邊的雨")),
    (MusicTexture.NIGHT_CRICKETS, ("蟲鳴", "夏夜", "螢火蟲", "田野", "院子", "中庭")),
    (MusicTexture.FOREST_BREEZE, ("森林", "樹葉", "微風", "草原", "山谷", "花園", "樹林")),
)
_MOOD_KEYWORDS: tuple[tuple[MusicMood, tuple[str, ...]], ...] = (
    (MusicMood.GENTLE_TENSION, ("緊張", "害怕", "擔心", "不安", "心跳")),
    (MusicMood.CURIOUS, ("好奇", "探險", "發現", "祕密", "秘密")),
    (MusicMood.CALM, ("安靜", "寧靜", "月光", "晚安", "平靜")),
)


@dataclass(frozen=True)
class PhaseMusicParams:
    """Synthesis parameters for one story phase, derived from a cue."""

    intensity: float
    brightness: float
    melody_density: float
    tempo_factor: float
    darkness: float


@dataclass(frozen=True)
class PhaseArrangement:
    """Arrangement ladder for one phase: progression, density, colour."""

    progression: tuple[tuple[int, int], ...]
    chords_per_bar: int  # chord changes per bar (exploration: 2)
    restrike_scale: float  # soft same-chord pedal refresh mid-slot
    garnish: bool  # rare single arpeggio tone (exploration only)
    top_voice: bool  # add soft octave-third extension to the voicing
    velocity: float
    texture_gain: float
    motif_mode: str  # "full" | "fragment" | "soft" | "none"


def _seed_int(seed: str) -> int:
    return int.from_bytes(hashlib.sha256(seed.encode("utf-8")).digest()[:8], "big")


def motif_for_seed(seed: str) -> tuple[int, ...]:
    """The story's 3-5 note theme motif (pentatonic offsets from tonic).

    Deterministic per seed; callers seed with a story-content hash so
    the same story always gets the same theme across re-mixes.
    """
    rng = random.Random(_seed_int("motif:" + (seed or "dreamstory")))
    return rng.choice(_MOTIF_TEMPLATES)


def normalize_phase_fractions(fractions: Sequence[float] | None) -> tuple[float, float, float, float]:
    """Validate/normalize four phase fractions, defaulting to 20/45/25/10."""
    if fractions is None:
        return DEFAULT_PHASE_FRACTIONS
    values = tuple(float(value) for value in fractions)
    if len(values) != 4 or any(value <= 0 for value in values):
        return DEFAULT_PHASE_FRACTIONS
    total = sum(values)
    return tuple(value / total for value in values)  # type: ignore[return-value]



def phase_music_params(cue: MusicCue, phase_index: int) -> PhaseMusicParams:
    """Map a cue plus phase index onto synthesis parameters.

    Opening is brighter, exploration darkens with intensity/tension,
    winding-down warms back up, and the ending is sparse and slow.
    """
    index = min(3, max(0, int(phase_index)))
    intensity = cue.phase_intensity[index]
    brightness_offset = (0.15, -0.10, 0.05, -0.10)[index]
    mood_brightness = {
        MusicMood.WARM: 0.05,
        MusicMood.CALM: -0.05,
        MusicMood.CURIOUS: 0.10,
        MusicMood.GENTLE_TENSION: -0.10,
    }[cue.mood]
    brightness = min(1.0, max(0.0, cue.brightness + brightness_offset + mood_brightness))
    density_factor = (1.0, 1.2, 0.7, 0.35)[index]
    tempo_factor = (1.0, 1.05, 0.92, 0.80)[index]
    darkness = 0.0
    if index == 1:
        darkness = min(1.0, intensity * (0.9 if cue.mood is MusicMood.GENTLE_TENSION else 0.6))
    elif index == 3:
        darkness = 0.25
    return PhaseMusicParams(
        intensity=intensity,
        brightness=brightness,
        melody_density=min(1.0, cue.melody_density * density_factor),
        tempo_factor=tempo_factor,
        darkness=darkness,
    )


def phase_arrangement(
    cue: MusicCue, phase_index: int, *, small_problem: bool = False
) -> PhaseArrangement:
    """Arrangement ladder driven by cue mood/intensity and small_problem.

    Phase contrast comes from chord rhythm, density and register:
    opening one chord per bar, exploration two chord changes per bar
    (darker borrowed iv around a small problem) with a rare arpeggio
    garnish, winding-down slower, ending single long-sustain chords.
    The ending thins out but never stops, so narration pauses fill.
    """
    index = min(3, max(0, int(phase_index)))
    params = phase_music_params(cue, index)
    progression = _PROGRESSIONS[index]
    if index == 1 and (small_problem or cue.mood is MusicMood.GENTLE_TENSION):
        progression = _DARK_EXPLORATION
    velocity = (0.55, 0.7, 0.5, 0.38)[index] * (0.7 + 0.6 * params.intensity)
    texture_gain = (0.7, 1.0, 0.7, 0.4)[index]
    motif_mode = ("full", "fragment", "soft", "full")[index]
    return PhaseArrangement(
        progression=progression,
        chords_per_bar=2 if index == 1 else 1,
        restrike_scale=(0.45, 0.35, 0.40, 0.20)[index]
        * (0.7 + 0.6 * params.melody_density),
        garnish=index == 1 and params.melody_density >= 0.3,
        top_voice=index in (0, 1),
        velocity=velocity,
        texture_gain=texture_gain,
        motif_mode=motif_mode,
    )


def cue_from_text(text: str) -> MusicCue:
    """Keyword fallback cue for old/imported stories without a plan.

    Scene texture wins by keyword count; mood follows tension/curiosity/
    calm keywords. No keyword at all returns the plain default cue,
    which still renders through the felt-piano engine.
    """
    texture, best = MusicTexture.NONE, 0
    for candidate, keywords in _TEXTURE_KEYWORDS:
        score = sum(text.count(keyword) for keyword in keywords)
        if score > best:
            texture, best = candidate, score
    mood = MusicMood.WARM
    mood_found = False
    for candidate, keywords in _MOOD_KEYWORDS:
        if any(keyword in text for keyword in keywords):
            mood, mood_found = candidate, True
            break
    if texture is MusicTexture.NONE and not mood_found:
        return MusicCue()
    presets = {
        MusicTexture.OCEAN_BREATH: (36.0, 0.40, 0.30),
        MusicTexture.RAIN_SOFT: (36.0, 0.35, 0.25),
        MusicTexture.FOREST_BREEZE: (40.0, 0.55, 0.40),
        MusicTexture.NIGHT_CRICKETS: (36.0, 0.40, 0.30),
        MusicTexture.NONE: (40.0, 0.50, 0.40),
    }
    tempo, brightness, density = presets[texture]
    if mood is MusicMood.CURIOUS:
        tempo, brightness, density = tempo + 4, min(1.0, brightness + 0.1), min(1.0, density + 0.15)
    elif mood is MusicMood.GENTLE_TENSION:
        brightness = max(0.0, brightness - 0.1)
    elif mood is MusicMood.CALM:
        tempo, density = max(32.0, tempo - 2), max(0.0, density - 0.1)
    return MusicCue(
        mood=mood,
        texture=texture,
        tempo_bpm=tempo,
        brightness=brightness,
        melody_density=density,
        phase_intensity=(0.55, 0.75, 0.45, 0.25),
        source="keyword",
    )


def resolve_music_cue(plan_cue: MusicCue | None, story_text: str = "") -> MusicCue:
    """Prefer a planner cue; otherwise keyword fallback over the text."""
    if plan_cue is not None and plan_cue.source == "plan":
        return plan_cue
    if story_text.strip():
        return cue_from_text(story_text)
    return plan_cue or MusicCue()


_STREAM_CHUNK_FRAMES = 256 * 172  # ~1s streaming chunk


class _FloatFile:
    """Disk-backed float sample buffer with bounded memory.

    Long beds (a 100k-char import is hours of audio) must not hold the
    whole bed, a tiled copy, and a PCM list in RAM at once. Samples live
    in a temporary float32 file beside the target; every pass reads and
    writes one-second chunks, so peak memory is independent of duration
    while the sample math stays identical to the in-memory version.
    """

    def __init__(self, path: Path, frames: int) -> None:
        self._file = path.open("w+b")
        self.frames = frames
        self._file.truncate(frames * 4)

    def close(self) -> None:
        self._file.close()

    def read(self, start: int, end: int) -> array:
        self._file.seek(start * 4)
        data = array("f")
        data.frombytes(self._file.read((end - start) * 4))
        return data

    def write(self, start: int, values: array) -> None:
        self._file.seek(start * 4)
        self._file.write(values.tobytes())


# --- Felt-piano note wavetable cache -------------------------------------
# One rendered note per (midi, brightness bucket), reused across every
# story and phase. Harmonic partials only (no inharmonic metallic
# partials, no vibrato), higher partials decay faster, soft felt attack.

_NOTE_SECONDS = 5.0  # pedal-length ring so chord tails overlap
_BASE_MIDI = 57
_note_cache: dict[tuple[int, int], array] = {}
_base_note_cache: dict[int, array] = {}
_tail_fade: list[float] | None = None


def _freq(midi: float) -> float:
    return 440.0 * 2.0 ** ((midi - 69) / 12.0)


def _base_note(bucket: int) -> array:
    """One felt-piano note at the base pitch per brightness bucket.

    Other pitches are resampled from this wavetable (sampler-style):
    higher notes naturally decay faster, lower notes ring longer, and
    generating a story never recomputes sines per pitch.
    """
    cached = _base_note_cache.get(bucket)
    if cached is not None:
        return cached
    freq = _freq(_BASE_MIDI)
    bright = float(bucket)
    partials = (
        (1, 1.0, 0.65),
        (2, 0.30 + 0.22 * bright, 1.3),
        (3, 0.07 + 0.12 * bright, 2.2),
        (4, 0.02 + 0.05 * bright, 3.2),
    )
    frames = int(_NOTE_SECONDS * SAMPLE_RATE)
    sin = math.sin
    exp = math.exp
    samples = [0.0] * frames
    for multiple, amp, decay in partials:
        omega = 2 * math.pi * freq * multiple / SAMPLE_RATE
        samples = [
            value + amp * (i / 353 if i < 353 else 1.0)
            * exp(-decay * i / SAMPLE_RATE) * sin(omega * i)
            for i, value in enumerate(samples)
        ]
    result = array("f", samples)
    _base_note_cache[bucket] = result
    return result


def _piano_note(midi: int, brightness: float) -> array:
    bucket = 1 if brightness > 0.55 else 0
    key = (int(midi), bucket)
    cached = _note_cache.get(key)
    if cached is not None:
        return cached
    global _tail_fade
    base = _base_note(bucket)
    frames = len(base)
    if _tail_fade is None:
        fade_start = frames - int(0.35 * SAMPLE_RATE)
        _tail_fade = [
            1.0 if i < fade_start else (frames - i) / (frames - fade_start)
            for i in range(frames)
        ]
    ratio = 2.0 ** ((int(midi) - _BASE_MIDI) / 12.0)
    if ratio == 1.0:
        result = base
    else:
        out_frames = min(frames, int((len(base) - 1) / ratio) + 1)
        result = array("f", [
            base[int(i * ratio)] * _tail_fade[i] for i in range(out_frames)
        ])
    _note_cache[key] = result
    return result


def _mix_note(
    samples: list[float],
    start_frame: int,
    midi: int,
    velocity: float,
    brightness: float,
    *,
    wrap: bool = False,
) -> None:
    """Add one piano note into a segment; optionally wrap tail to start."""
    note = _piano_note(midi, brightness)
    total = len(samples)
    if wrap:
        start_frame %= total
        first = min(len(note), total - start_frame)
        segment = samples[start_frame:start_frame + first]
        samples[start_frame:start_frame + first] = [
            value + velocity * sample for value, sample in zip(segment, note)
        ]
        rest = len(note) - first
        if rest > 0:
            segment = samples[:rest]
            samples[:rest] = [
                value + velocity * sample
                for value, sample in zip(segment, note[first:first + rest])
            ]
        return
    if start_frame >= total:
        return
    start = max(0, start_frame)
    offset = start - start_frame
    take = min(len(note) - offset, total - start)
    if take <= 0:
        return
    segment = samples[start:start + take]
    samples[start:start + take] = [
        value + velocity * sample
        for value, sample in zip(segment, note[offset:offset + take])
    ]


def _add_echo(samples: list[float], *, wrap: bool) -> None:
    """Light two-tap echo (room feel) that fills pauses between notes."""
    total = len(samples)
    source = list(samples)
    for delay_sec, gain in ((0.19, 0.16), (0.37, 0.07)):
        delay = int(delay_sec * SAMPLE_RATE)
        if wrap:
            rotated = source[-delay:] + source[:-delay]
            samples[:] = [value + gain * echo for value, echo in zip(samples, rotated)]
        else:
            samples[delay:] = [
                value + gain * echo
                for value, echo in zip(samples[delay:], source[:-delay])
            ]


def _render_chord(
    samples: list[float],
    *,
    start_sec: float,
    base_midi: int,
    root_offset: int,
    third: int,
    velocity: float,
    brightness: float,
    top_voice: bool,
    wrap: bool,
) -> None:
    """Strike one chord block: bass root + triad together, pedal ring.

    Tones land within ~36 ms of each other (a pianist's chord, not an
    arpeggio); each rings for seconds so tails overlap the next chord.
    """
    voicing = list(_CHORD_VOICING)
    if top_voice:
        voicing.append(_CHORD_TOP)
    for index, (offset, coefficient) in enumerate(voicing):
        if offset is None:
            offset = 12 + third if index == len(voicing) - 1 and top_voice else third
        _mix_note(
            samples,
            int((start_sec + index * 0.012) * SAMPLE_RATE),
            base_midi + root_offset + offset,
            coefficient * velocity,
            brightness,
            wrap=wrap,
        )


def _render_accompaniment(
    samples: list[float],
    *,
    base_midi: int,
    progression: tuple[tuple[int, int], ...],
    bar_seconds: float,
    chords_per_bar: int,
    restrike_scale: float,
    garnish: bool,
    top_voice: bool,
    velocity: float,
    brightness: float,
    wrap: bool,
    velocity_end: float | None = None,
) -> None:
    """Continuous chord-block accompaniment across a segment.

    One chord change per slot (bar / chords_per_bar), a soft same-chord
    restrike mid-slot refreshes the pedal sustain, and exploration may
    add one quiet arpeggio garnish tone. Long overlapping tails plus
    the restrike mean there is never a silent gap.
    """
    duration = len(samples) / SAMPLE_RATE
    slot = bar_seconds / max(1, chords_per_bar)
    chord_index = 0
    t = 0.0
    while t < duration:
        root_offset, third = progression[chord_index % len(progression)]
        frac = t / duration if duration else 0.0
        vel = velocity if velocity_end is None else velocity + (velocity_end - velocity) * frac
        # Gentle per-chord shaping so the bed breathes, not metronomes.
        vel *= 0.92 + 0.08 * math.sin(chord_index * 1.7)
        _render_chord(
            samples, start_sec=t, base_midi=base_midi,
            root_offset=root_offset, third=third, velocity=vel,
            brightness=brightness, top_voice=top_voice, wrap=wrap,
        )
        if restrike_scale > 0 and t + slot / 2 < duration:
            _render_chord(
                samples, start_sec=t + slot / 2, base_midi=base_midi,
                root_offset=root_offset, third=third,
                velocity=vel * restrike_scale,
                brightness=brightness, top_voice=False, wrap=wrap,
            )
        if garnish and t + slot * 0.75 < duration:
            _mix_note(
                samples,
                int((t + slot * 0.75) * SAMPLE_RATE),
                base_midi + root_offset + 19,
                0.055 * vel,
                brightness,
                wrap=wrap,
            )
        chord_index += 1
        t += slot


def _render_motif(
    samples: list[float],
    *,
    base_midi: int,
    motif: tuple[int, ...],
    start_sec: float,
    spacing: float,
    velocity: float,
    brightness: float,
    wrap: bool,
    resolve: bool = False,
) -> None:
    """State the theme motif; optionally resolve onto the tonic."""
    notes = motif + ((0,) if resolve else ())
    for index, offset in enumerate(notes):
        _mix_note(
            samples,
            int((start_sec + index * spacing) * SAMPLE_RATE),
            base_midi + 12 + offset,
            0.20 * velocity,
            brightness,
            wrap=wrap,
        )


def _render_phase_loop(
    cue: MusicCue,
    phase_index: int,
    base_midi: int,
    motif: tuple[int, ...],
    rng: random.Random,
    *,
    small_problem: bool = False,
    max_seconds: float | None = None,
) -> array:
    """Render one phase's seamless accompaniment loop.

    Note tails wrap around the loop end, so tiling never clicks or
    drops energy. The motif is stated in opening/ending loops, as a
    fragment in exploration, and softly in winding-down.
    """
    params = phase_music_params(cue, phase_index)
    arrangement = phase_arrangement(cue, phase_index, small_problem=small_problem)
    loop_seconds = _PHASE_LOOP_SECONDS[phase_index]
    if max_seconds is not None:
        loop_seconds = min(loop_seconds, max(6.0, max_seconds))
    bar_seconds = 240.0 / (cue.tempo_bpm * params.tempo_factor)
    bar_count = max(2, round(loop_seconds / bar_seconds))
    frames = int(bar_count * bar_seconds * SAMPLE_RATE)
    samples = [0.0] * frames
    _render_accompaniment(
        samples,
        base_midi=base_midi,
        progression=arrangement.progression,
        bar_seconds=bar_seconds,
        chords_per_bar=arrangement.chords_per_bar,
        restrike_scale=arrangement.restrike_scale,
        garnish=arrangement.garnish,
        top_voice=arrangement.top_voice,
        velocity=arrangement.velocity,
        brightness=params.brightness,
        wrap=True,
    )
    if arrangement.motif_mode == "full":
        _render_motif(
            samples,
            base_midi=base_midi,
            motif=motif,
            start_sec=0.3,
            spacing=1.15 if phase_index == 0 else 1.5,
            velocity=arrangement.velocity,
            brightness=params.brightness,
            wrap=True,
            resolve=phase_index == 3,
        )
    elif arrangement.motif_mode == "fragment":
        for start in (bar_seconds, 3 * bar_seconds):
            if start < frames / SAMPLE_RATE - 2:
                _render_motif(
                    samples,
                    base_midi=base_midi,
                    motif=motif[:3],
                    start_sec=start,
                    spacing=0.95,
                    velocity=arrangement.velocity * 0.8,
                    brightness=params.brightness,
                    wrap=True,
                )
    elif arrangement.motif_mode == "soft":
        _render_motif(
            samples,
            base_midi=base_midi,
            motif=motif[:3],
            start_sec=0.3,
            spacing=1.4,
            velocity=arrangement.velocity * 0.75,
            brightness=params.brightness,
            wrap=True,
        )
    if cue.texture is not MusicTexture.NONE:
        _add_texture(samples, cue.texture, rng, gain=arrangement.texture_gain)
    _add_echo(samples, wrap=True)
    return array("f", samples)


def _render_bookend(
    cue: MusicCue,
    *,
    base_midi: int,
    motif: tuple[int, ...],
    seconds: float,
    outro: bool,
    rng: random.Random,
) -> array:
    """Music-only intro/outro: motif over continuous accompaniment.

    Intro states the theme plainly; outro brings it back slower,
    resolves onto the tonic, and lets velocity settle down. Neither
    squeezes the narration phases, which are timed separately.
    """
    frames = int(seconds * SAMPLE_RATE)
    samples = [0.0] * frames
    params = phase_music_params(cue, 3 if outro else 0)
    progression = _PROGRESSIONS[3 if outro else 0]
    bar_seconds = 240.0 / (cue.tempo_bpm * (0.85 if outro else 1.0))
    _render_accompaniment(
        samples,
        base_midi=base_midi,
        progression=progression,
        bar_seconds=bar_seconds,
        chords_per_bar=1,
        restrike_scale=0.20 if outro else 0.45,
        garnish=False,
        top_voice=not outro,
        velocity=0.42 if outro else 0.55,
        brightness=params.brightness,
        wrap=False,
        velocity_end=0.22 if outro else None,
    )
    spacing = 2.1 if outro else 1.1
    motif_seconds = spacing * (len(motif) + (1 if outro else 0))
    start = max(0.3, (seconds - motif_seconds) / 2) if outro else 0.4
    _render_motif(
        samples,
        base_midi=base_midi,
        motif=motif,
        start_sec=start,
        spacing=spacing,
        velocity=0.5 if outro else 0.6,
        brightness=params.brightness,
        wrap=False,
        resolve=outro,
    )
    if cue.texture is not MusicTexture.NONE:
        _add_texture(samples, cue.texture, rng, gain=0.35 if outro else 0.5)
    _add_echo(samples, wrap=False)
    return array("f", samples)


def synthesize_bgm_wav(
    path: str | Path,
    duration_sec: float,
    *,
    seed: str = "",
    cue: MusicCue | None = None,
    phase_fractions: Sequence[float] | None = None,
    intro_seconds: float = 0.0,
    outro_seconds: float = 0.0,
    small_problem: bool = False,
) -> Path:
    """Write a mono 44.1 kHz 16-bit content-shaped music bed WAV.

    Timeline: optional music-only intro, then the four narration
    phases (fractions apply to the narration span only), then the
    optional outro. Phase loops tile and crossfade at boundaries.
    Assembly, RMS/peak scan, and PCM
    conversion all stream through a temporary float file in
    one-second chunks (see ``_FloatFile``).
    """
    if duration_sec <= 0:
        raise ValueError("background music duration must be positive")
    cue = cue or MusicCue()
    fractions = normalize_phase_fractions(phase_fractions)
    intro = max(0.0, float(intro_seconds))
    outro = max(0.0, float(outro_seconds))
    if intro + outro >= duration_sec:
        scale = (duration_sec * 0.5) / (intro + outro)
        intro, outro = intro * scale, outro * scale
    narration = duration_sec - intro - outro
    rng = random.Random(_seed_int(seed or "dreamstory"))
    base_midi = rng.choice((53, 55, 57)) + round((cue.brightness - 0.5) * 4)
    base_midi = min(60, max(50, base_midi))
    motif = motif_for_seed(seed)
    total_frames = int(duration_sec * SAMPLE_RATE)
    target = Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    temp_path = target.with_name(target.name + ".float-tmp")
    wav_temp_path = target.with_name(target.name + ".wav-tmp")
    samples: _FloatFile | None = None
    try:
        samples = _FloatFile(temp_path, total_frames)
        # Region boundaries in frames: [intro] phase0..3 [outro].
        boundaries = [0]
        if intro > 0:
            boundaries.append(int(intro * SAMPLE_RATE))
        narration_start = boundaries[-1]
        cumulative = 0.0
        for fraction in fractions:
            cumulative += fraction
            boundaries.append(
                narration_start + int(cumulative * narration * SAMPLE_RATE)
            )
        boundaries[-1] = int((intro + narration) * SAMPLE_RATE)
        if outro > 0:
            boundaries.append(total_frames)
        boundaries[-1] = total_frames
        regions: list[array] = []
        if intro > 0:
            regions.append(_render_bookend(
                cue, base_midi=base_midi, motif=motif,
                seconds=intro, outro=False, rng=rng,
            ))
        for index in range(4):
            region = 1 + index if intro > 0 else index
            span = (boundaries[region + 1] - boundaries[region]) / SAMPLE_RATE
            regions.append(_render_phase_loop(
                cue, index, base_midi, motif, rng,
                small_problem=small_problem,
                max_seconds=span + _CROSSFADE_SECONDS,
            ))
        if outro > 0:
            regions.append(_render_bookend(
                cue, base_midi=base_midi, motif=motif,
                seconds=outro, outro=True, rng=rng,
            ))
        _assemble_regions(samples, boundaries, regions)
        scale = _rms_scale(samples)
        _write_pcm_wav(samples, wav_temp_path, scale)
        os.replace(wav_temp_path, target)
    finally:
        if samples is not None:
            samples.close()
        temp_path.unlink(missing_ok=True)
        wav_temp_path.unlink(missing_ok=True)
    return target


def _assemble_regions(
    samples: _FloatFile, boundaries: list[int], regions: list[array]
) -> None:
    """Tile each region across its span, crossfading at boundaries."""
    total_frames = samples.frames
    crossfade = int(_CROSSFADE_SECONDS * SAMPLE_RATE)
    for index, loop in enumerate(regions):
        start, end = boundaries[index], boundaries[index + 1]
        if end <= start or not len(loop):
            continue
        loop_frames = len(loop)
        region_start = max(0, start - crossfade // 2) if index else 0
        region_end = min(total_frames, end + crossfade // 2) if index < len(regions) - 1 else total_frames
        core_start = start + crossfade // 2 if index else 0
        core_end = end - crossfade // 2 if index < len(regions) - 1 else total_frames
        if core_end < core_start:  # very short region: blend whole span
            core_start = core_end = (start + end) // 2
        frame = core_start
        while frame < core_end:
            chunk_end = min(core_end, frame + _STREAM_CHUNK_FRAMES)
            offset = (frame - region_start) % loop_frames
            piece = array("f")
            remaining = chunk_end - frame
            while remaining > 0:
                take = min(remaining, loop_frames - offset)
                piece.extend(loop[offset:offset + take])
                remaining -= take
                offset = 0
            samples.write(frame, piece)
            frame = chunk_end
        for blend_start, blend_end, fade_in in (
            (region_start, min(core_start, region_end), True),
            (max(core_end, region_start), region_end, False),
        ):
            frame = blend_start
            while frame < blend_end:
                chunk_end = min(blend_end, frame + _STREAM_CHUNK_FRAMES)
                current = samples.read(frame, chunk_end)
                for pos in range(frame, chunk_end):
                    if fade_in:
                        weight = (pos - region_start) / crossfade
                    else:
                        weight = 1.0 - (pos - core_end) / crossfade
                        weight = min(1.0, max(0.0, weight))
                    weight = weight * weight * (3 - 2 * weight)
                    value = loop[(pos - region_start) % loop_frames]
                    current[pos - frame] = current[pos - frame] * (1 - weight) + value * weight
                samples.write(frame, current)
                frame = chunk_end


def _rms_scale(samples: _FloatFile) -> float:
    """Scale factor aligning bed RMS to target.

    Chord blocks have high crest factor, so plain peak capping would
    pull the whole bed below the RMS target; peaks are soft-clipped
    in ``_write_pcm_wav`` instead.
    """
    total = samples.frames
    if not total:
        return 1.0
    square_sum = 0.0
    frame = 0
    while frame < total:
        chunk_end = min(total, frame + _STREAM_CHUNK_FRAMES)
        chunk = samples.read(frame, chunk_end)
        if chunk:
            square_sum += sum(value * value for value in chunk)
        frame = chunk_end
    rms = math.sqrt(square_sum / total) or 1e-9
    return _TARGET_RMS / rms


def _write_pcm_wav(samples: _FloatFile, wav_temp_path: Path, scale: float) -> None:
    """Stream float samples to a 16-bit WAV beside the target.

    Written beside the target and replaced only on success, so a
    disk-full or cancelled render never leaves a truncated WAV where
    a previous good bed (or the caller's output) sat.
    """
    total_frames = samples.frames
    with wave.open(str(wav_temp_path), "wb") as out:
        out.setnchannels(1)
        out.setsampwidth(2)
        out.setframerate(SAMPLE_RATE)
        frame = 0
        while frame < total_frames:
            chunk_end = min(total_frames, frame + _STREAM_CHUNK_FRAMES)
            chunk = samples.read(frame, chunk_end)
            # Soft-clip chord peaks above 0.7 toward the 0.88 cap so
            # RMS alignment holds without int16 overflow.
            pcm = array("h", [
                int((value if -0.7 <= value <= 0.7 else
                     math.copysign(0.7 + 0.18 * math.tanh((abs(value) - 0.7) / 0.18), value))
                    * 32767)
                for value in (sample * scale for sample in chunk)
            ])
            out.writeframes(pcm.tobytes())
            frame = chunk_end



def _add_texture(
    samples: list[float], texture: MusicTexture, rng: random.Random, *, gain: float = 1.0
) -> None:
    """Add a restrained synthesized scene texture in place.

    Noise comes from a seeded SHAKE digest (deterministic, C-speed)
    and the lowpass runs decimated by 32, so a long bed does not pay
    a per-sample Python recurrence for a quiet background layer.
    """
    frames = len(samples)
    if not frames:
        return
    noise = hashlib.shake_256(rng.getrandbits(128).to_bytes(16, "big")).digest(frames)
    if texture is MusicTexture.RAIN_SOFT:
        k = gain * 0.030 / 127.5
        samples[:] = [value + k * (byte - 127.5) for value, byte in zip(samples, noise)]
        return
    block = 32
    coefficient = {
        MusicTexture.OCEAN_BREATH: 0.010,
        MusicTexture.FOREST_BREEZE: 0.020,
        MusicTexture.NIGHT_CRICKETS: 0.020,
    }[texture]
    alpha = 1.0 - (1.0 - coefficient) ** block
    lowpass = 0.0
    blocks: list[float] = []
    for start in range(0, frames, block):
        chunk = noise[start:start + block]
        average = (sum(chunk) / len(chunk) - 127.5) / 127.5
        lowpass += alpha * (average - lowpass)
        blocks.append(lowpass)
    expanded = [value for value in blocks for _ in range(block)][:frames]
    sin = math.sin
    if texture is MusicTexture.OCEAN_BREATH:
        swell = [
            0.55 + 0.45 * sin(2 * math.pi * 0.07 * (i * block / SAMPLE_RATE))
            for i in range(len(blocks))
        ]
        swell_expanded = [value for value in swell for _ in range(block)][:frames]
        k = gain * 0.55
        samples[:] = [
            value + k * low * sw
            for value, low, sw in zip(samples, expanded, swell_expanded)
        ]
    elif texture is MusicTexture.FOREST_BREEZE:
        swell = [
            0.5 + 0.5 * sin(
                2 * math.pi * 0.05 * (i * block / SAMPLE_RATE)
                + 1.3 * sin(2 * math.pi * 0.013 * (i * block / SAMPLE_RATE))
            )
            for i in range(len(blocks))
        ]
        swell_expanded = [value for value in swell for _ in range(block)][:frames]
        k = gain * 0.35
        samples[:] = [
            value + k * low * sw
            for value, low, sw in zip(samples, expanded, swell_expanded)
        ]
    else:  # NIGHT_CRICKETS
        period = SAMPLE_RATE // 2
        pattern = []
        for i in range(period):
            pulse = (i / SAMPLE_RATE * 2.0) % 1.0
            gate = sin(math.pi * pulse / 0.16) ** 2 if pulse < 0.16 else 0.0
            pattern.append(0.012 * gate * sin(2 * math.pi * 4300 * i / SAMPLE_RATE))
        chirps = (pattern * (frames // period + 1))[:frames]
        samples[:] = [
            value + gain * (chirp + 0.10 * low)
            for value, chirp, low in zip(samples, chirps, expanded)
        ]
