"""Deterministic local content-driven background-music synthesis (stdlib only).

Core logic: the planning stage emits a ``MusicCue`` (mood, scene texture,
tempo, brightness, melody density, per-phase intensity) inside the existing
planning call, and this module maps it onto local synthesis. Each story
phase (opening/exploration/winding_down/ending) gets its own rendered bed
loop with phase-shaped parameters — brighter opening, darker/denser
exploration around the small problem, warming winding-down, sparse slow
ending — tiled and crossfaded at phase boundaries so there are no seams.
Scene textures (ocean breath, soft rain, forest breeze, night crickets)
are synthesized from filtered noise / gated tones, kept quiet under the
narration. Old stories and imported text without a plan fall back to
keyword detection over the story text, then to the plain alpha bed.

The rhythm modulation slows across phases as a musical pacing design:
about 10 Hz (alpha) in the opening, 8 Hz in exploration, 6 Hz while
winding down and 4 Hz (theta lower edge) at the ending, with depth
shrinking alongside so slower never feels like pulsing. This is a style /
pacing description only; no sleep-aid or therapeutic effect is claimed.
Output stays mono (no headphone-only binaural beats), deterministic per
seed, no network, no API cost, no third-party component. Fades and the
configured bed level (default -12 dB, adjustable -24 to -6 dB) are
applied later by FFmpeg in ``app.audio.processor``.

Key risk: this is an ambient bed, not a rich score. Notes stay sparse,
low and soft, textures stay restrained, and modulation depth stays
shallow, so narration always sits clearly on top.
"""

from __future__ import annotations

import hashlib
import math
import random
import wave
from array import array
from dataclasses import dataclass
from pathlib import Path
from typing import Sequence

from app.models import MusicCue, MusicMood, MusicTexture

SAMPLE_RATE = 44_100
BGM_VERSION = "local-bgm-content-v2"
#: Rhythm modulation per phase: alpha ~10 Hz slowing to theta ~4 Hz,
#: depth shrinking with it so the slower rhythm never pulses.
PHASE_RHYTHM_HZ = (10.0, 8.0, 6.0, 4.0)
PHASE_RHYTHM_DEPTH = (0.06, 0.045, 0.03, 0.018)
#: Back-compat names for the opening (alpha) values.
ALPHA_TREMOLO_HZ = PHASE_RHYTHM_HZ[0]
ALPHA_TREMOLO_DEPTH = PHASE_RHYTHM_DEPTH[0]
#: Nominal chord length at the default 40 BPM feel (one chord per bar).
CHORD_SECONDS = 6.0
TEMPO_BPM = 40
DEFAULT_PHASE_FRACTIONS = (0.20, 0.40, 0.25, 0.15)
_PHASE_LOOP_SECONDS = (24.0, 48.0, 24.0, 24.0)
_CROSSFADE_SECONDS = 8.0
# Major-key chord roots (semitone offsets) I-vi-IV-V, one chord per bar.
_PROGRESSION = (0, -3, 5, 7)
_PENTATONIC = (0, 2, 4, 7, 9, 12)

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
    rhythm_hz: float
    rhythm_depth: float


def _seed_int(seed: str) -> int:
    return int.from_bytes(hashlib.sha256(seed.encode("utf-8")).digest()[:8], "big")


def alpha_tremolo_gain(time_sec: float) -> float:
    """Opening-phase rhythm gain (between 1-depth and 1); kept for compat."""
    phase = 2.0 * math.pi * ALPHA_TREMOLO_HZ * time_sec
    return 1.0 - ALPHA_TREMOLO_DEPTH * (0.5 - 0.5 * math.cos(phase))


def normalize_phase_fractions(fractions: Sequence[float] | None) -> tuple[float, float, float, float]:
    """Validate/normalize four phase fractions, defaulting to 20/40/25/15."""
    if fractions is None:
        return DEFAULT_PHASE_FRACTIONS
    values = tuple(float(value) for value in fractions)
    if len(values) != 4 or any(value <= 0 for value in values):
        return DEFAULT_PHASE_FRACTIONS
    total = sum(values)
    return tuple(value / total for value in values)  # type: ignore[return-value]


def _phase_centers(fractions: tuple[float, float, float, float]) -> tuple[float, ...]:
    centers, start = [], 0.0
    for fraction in fractions:
        centers.append(start + fraction / 2)
        start += fraction
    return tuple(centers)


def _interp_phase(values: Sequence[float], fraction: float, fractions: tuple[float, float, float, float]) -> float:
    """Linearly interpolate per-phase values anchored at phase centers."""
    centers = _phase_centers(fractions)
    if fraction <= centers[0]:
        return float(values[0])
    if fraction >= centers[-1]:
        return float(values[-1])
    for index in range(3):
        if centers[index] <= fraction <= centers[index + 1]:
            span = centers[index + 1] - centers[index]
            ratio = (fraction - centers[index]) / span if span else 0.0
            return float(values[index]) * (1 - ratio) + float(values[index + 1]) * ratio
    return float(values[-1])


def rhythm_at(fraction: float, phase_fractions: Sequence[float] | None = None) -> tuple[float, float]:
    """Rhythm (Hz, depth) at a story position: 10→8→6→4 Hz, depth shrinking."""
    fractions = normalize_phase_fractions(phase_fractions)
    return (
        _interp_phase(PHASE_RHYTHM_HZ, fraction, fractions),
        _interp_phase(PHASE_RHYTHM_DEPTH, fraction, fractions),
    )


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
        rhythm_hz=PHASE_RHYTHM_HZ[index],
        rhythm_depth=PHASE_RHYTHM_DEPTH[index],
    )


def cue_from_text(text: str) -> MusicCue:
    """Keyword fallback cue for old/imported stories without a plan.

    Scene texture wins by keyword count; mood follows tension/curiosity/
    calm keywords. No keyword at all returns the plain default cue, which
    renders the previous alpha-style bed.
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


def synthesize_bgm_wav(
    path: str | Path,
    duration_sec: float,
    *,
    seed: str = "",
    cue: MusicCue | None = None,
    phase_fractions: Sequence[float] | None = None,
) -> Path:
    """Write a mono 44.1 kHz 16-bit content-shaped music bed WAV.

    Each phase loop is rendered with its own parameters, tiled across the
    phase's share of the duration and crossfaded at boundaries; the
    slowing rhythm modulation is then applied over the whole bed.
    """
    if duration_sec <= 0:
        raise ValueError("background music duration must be positive")
    cue = cue or MusicCue()
    fractions = normalize_phase_fractions(phase_fractions)
    rng = random.Random(_seed_int(seed or "dreamstory"))
    base_midi = rng.choice((53, 55, 57, 59)) + round((cue.brightness - 0.5) * 4)
    total_frames = int(duration_sec * SAMPLE_RATE)
    samples = array("f", bytes(4 * total_frames))
    boundaries = [0]
    for fraction in fractions:
        boundaries.append(boundaries[-1] + int(fraction * total_frames))
    boundaries[-1] = total_frames
    crossfade = int(_CROSSFADE_SECONDS * SAMPLE_RATE)
    for index in range(4):
        start, end = boundaries[index], boundaries[index + 1]
        if end <= start:
            continue
        loop = _render_phase_loop(cue, index, base_midi, rng, max_seconds=(end - start) / SAMPLE_RATE + _CROSSFADE_SECONDS)
        # Tile the loop across this phase; only the crossfade windows at
        # boundaries blend sample-by-sample, the core is slice-copied.
        region_start = max(0, start - crossfade // 2) if index else 0
        region_end = min(total_frames, end + crossfade // 2) if index < 3 else total_frames
        loop_frames = len(loop)
        core_start = start + crossfade // 2 if index else 0
        core_end = end - crossfade // 2 if index < 3 else total_frames
        if core_end > core_start:
            offset = (core_start - region_start) % loop_frames
            tiled = (loop[offset:] + loop * ((core_end - core_start) // loop_frames + 1))[: core_end - core_start]
            samples[core_start:core_end] = tiled
        for frame in range(region_start, min(core_start, region_end)):
            weight = (frame - region_start) / crossfade
            weight = weight * weight * (3 - 2 * weight)  # smoothstep, no corner
            value = loop[(frame - region_start) % loop_frames]
            samples[frame] = samples[frame] * (1 - weight) + value * weight
        for frame in range(max(core_end, region_start), region_end):
            weight = 1.0 - (frame - core_end) / crossfade
            weight = min(1.0, max(0.0, weight))
            weight = weight * weight * (3 - 2 * weight)
            value = loop[(frame - region_start) % loop_frames]
            samples[frame] = samples[frame] * (1 - weight) + value * weight
    _apply_rhythm(samples, fractions)
    peak = max(1e-9, max(samples), -min(samples))
    scale = 0.7 / peak * 32767
    pcm = array("h", [max(-32767, min(32767, int(value * scale))) for value in samples]).tobytes()
    target = Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    with wave.open(str(target), "wb") as out:
        out.setnchannels(1)
        out.setsampwidth(2)
        out.setframerate(SAMPLE_RATE)
        out.writeframes(pcm)
    return target


def _apply_rhythm(samples: array, fractions: tuple[float, float, float, float]) -> None:
    """Apply the slowing 10→8→6→4 Hz modulation over the assembled bed."""
    total = len(samples)
    if not total:
        return
    block = 256
    phase = 0.0
    for start in range(0, total, block):
        hz, depth = rhythm_at(start / total, fractions)
        gain = 1.0 - depth * (0.5 - 0.5 * math.cos(2.0 * math.pi * phase))
        phase += hz * block / SAMPLE_RATE
        end = min(total, start + block)
        samples[start:end] = array("f", [value * gain for value in samples[start:end]])


def _freq(midi: float) -> float:
    return 440.0 * 2.0 ** ((midi - 69) / 12.0)


def _render_phase_loop(cue: MusicCue, phase_index: int, base_midi: int, rng: random.Random, *, max_seconds: float | None = None) -> array:
    """Render one phase's bed loop (24 s, exploration 48 s for variety)."""
    params = phase_music_params(cue, phase_index)
    loop_seconds = _PHASE_LOOP_SECONDS[phase_index]
    if max_seconds is not None:
        loop_seconds = min(loop_seconds, max(4.0, max_seconds))
    frames = int(loop_seconds * SAMPLE_RATE)
    samples = [0.0] * frames
    bar_seconds = 240.0 / (cue.tempo_bpm * params.tempo_factor)
    bar_count = max(1, round(loop_seconds / bar_seconds))
    bar = frames // bar_count
    harmonic = 0.08 + 0.25 * params.brightness
    pad_amp = 0.045 * (0.7 + 0.6 * params.intensity)
    sin = math.sin
    for bar_index in range(bar_count):
        start = bar_index * bar
        root_offset = _PROGRESSION[bar_index % len(_PROGRESSION)]
        third = 3 if params.darkness > 0.55 and bar_index % 2 == 0 else 4
        tones = (0, third, 7, 11 if params.brightness > 0.45 else 9)
        envelope = [sin(math.pi * i / bar) ** 2 for i in range(bar)]
        segment = samples[start : start + bar]
        for tone in tones:
            omega = 2 * math.pi * _freq(base_midi + root_offset + tone) / SAMPLE_RATE
            segment = [
                value + pad_amp * env * (sin(omega * i) + harmonic * sin(2 * omega * i))
                for i, (value, env) in enumerate(zip(segment, envelope))
            ]
        samples[start : start + bar] = segment
        # Sparse gentle melody; count follows density and intensity.
        expected = params.melody_density * 2.4 * (0.6 + params.intensity)
        note_count = int(expected) + (1 if rng.random() < expected - int(expected) else 0)
        for _ in range(note_count):
            note_start = start + rng.randrange(0, max(1, bar - 2 * SAMPLE_RATE))
            midi = base_midi + 12 + root_offset + rng.choice(_PENTATONIC)
            omega = 2 * math.pi * _freq(midi) / SAMPLE_RATE
            length = min(int(3.5 * SAMPLE_RATE), frames - note_start)
            amp = 0.10 * (0.6 + 0.6 * params.intensity)
            for i in range(length):
                t = i / SAMPLE_RATE
                env = min(1.0, t / 0.4) * math.exp(-1.1 * t)
                samples[note_start + i] += amp * env * (sin(omega * i) + 0.15 * sin(2 * omega * i))
    if cue.texture is not MusicTexture.NONE:
        _add_texture(samples, cue.texture, rng)
    return array("f", samples)


def _add_texture(samples: list[float], texture: MusicTexture, rng: random.Random) -> None:
    """Add a restrained synthesized scene texture in place."""
    frames = len(samples)
    sin = math.sin
    state = rng.getrandbits(31) or 1
    lowpass = 0.0
    coefficient = {
        MusicTexture.OCEAN_BREATH: 0.010,
        MusicTexture.RAIN_SOFT: 0.080,
        MusicTexture.FOREST_BREEZE: 0.020,
        MusicTexture.NIGHT_CRICKETS: 0.020,
    }[texture]
    for i in range(frames):
        state = (state * 1103515245 + 12345) & 0x7FFFFFFF
        noise = state / 1073741824.0 - 1.0
        lowpass += coefficient * (noise - lowpass)
        t = i / SAMPLE_RATE
        if texture is MusicTexture.OCEAN_BREATH:
            swell = 0.55 + 0.45 * sin(2 * math.pi * 0.07 * t)
            samples[i] += 0.55 * lowpass * swell
        elif texture is MusicTexture.RAIN_SOFT:
            samples[i] += 0.030 * (noise - lowpass)
        elif texture is MusicTexture.FOREST_BREEZE:
            breeze = 0.5 + 0.5 * sin(2 * math.pi * 0.05 * t + 1.3 * sin(2 * math.pi * 0.013 * t))
            samples[i] += 0.35 * lowpass * breeze
        elif texture is MusicTexture.NIGHT_CRICKETS:
            pulse = (t * 2.0) % 1.0
            gate = sin(math.pi * pulse / 0.16) ** 2 if pulse < 0.16 else 0.0
            samples[i] += 0.012 * gate * sin(2 * math.pi * 4300 * t) + 0.10 * lowpass
