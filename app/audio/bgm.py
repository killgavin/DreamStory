"""Deterministic local alpha-style background-music synthesis (stdlib only).

Core logic: a slow, sparse alpha-style light-music loop is synthesized from
a seed (typically the job id) so the same story always gets the same music,
with no network, no API cost and no third-party component. Long soft chord
pads (slow attack/release, one chord every six seconds, about a 40 BPM
feel with no audible beat) carry a few gentle melody notes, and the whole
bed carries a very shallow ~10 Hz amplitude modulation as a slow alpha
rhythm. This is a musical style description only; no therapeutic or
sleep-aid effect is claimed. Output stays mono to match the existing
narration spec, so no headphone-only binaural beats are used. A short loop
is rendered once and tiled; fades and the configured bed level (default
-12 dB, adjustable -24 to -6 dB in settings) are applied later by FFmpeg
in ``app.audio.processor``.

Key risk: this is an ambient bed, not a rich score. Notes stay sparse,
low and soft, and the modulation depth stays shallow, so narration always
sits clearly on top and nothing pulses or shimmers uncomfortably.
"""

from __future__ import annotations

import hashlib
import math
import random
import struct
import wave
from pathlib import Path

SAMPLE_RATE = 44_100
BGM_VERSION = "local-bgm-alpha-v1"
#: Alpha-style rhythm: ~10 Hz amplitude modulation, very shallow depth
#: (gain swings only between 1-depth and 1, i.e. about +/-0.5 dB).
ALPHA_TREMOLO_HZ = 10.0
ALPHA_TREMOLO_DEPTH = 0.06
#: One chord every six seconds; with four slow pulses per chord this feels
#: like roughly 40 BPM, with no percussive beat.
CHORD_SECONDS = 6.0
TEMPO_BPM = 40
_LOOP_SECONDS = 24.0
# Major-key chord roots (semitone offsets) I-vi-IV-V, one chord per bar.
_PROGRESSION = (0, -3, 5, 7)
_CHORD_TONES = (0, 4, 7, 11)
_PENTATONIC = (0, 2, 4, 7, 9, 12)


def _seed_int(seed: str) -> int:
    return int.from_bytes(hashlib.sha256(seed.encode("utf-8")).digest()[:8], "big")


def alpha_tremolo_gain(time_sec: float) -> float:
    """Return the shallow alpha-rhythm gain (between 1-depth and 1)."""
    phase = 2.0 * math.pi * ALPHA_TREMOLO_HZ * time_sec
    return 1.0 - ALPHA_TREMOLO_DEPTH * (0.5 - 0.5 * math.cos(phase))


def synthesize_bgm_wav(path: str | Path, duration_sec: float, *, seed: str = "") -> Path:
    """Write a mono 44.1 kHz 16-bit WAV bed of ``duration_sec`` seconds."""
    if duration_sec <= 0:
        raise ValueError("background music duration must be positive")
    rng = random.Random(_seed_int(seed or "dreamstory"))
    base_midi = rng.choice((53, 55, 57, 59))  # F3..B3 region, warm and low
    loop = _render_loop(base_midi, rng)
    total_frames = int(duration_sec * SAMPLE_RATE)
    loop_frames = len(loop) // 2
    repeats = (total_frames + loop_frames - 1) // loop_frames
    pcm = (loop * repeats)[: total_frames * 2]
    target = Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    with wave.open(str(target), "wb") as out:
        out.setnchannels(1)
        out.setsampwidth(2)
        out.setframerate(SAMPLE_RATE)
        out.writeframes(pcm)
    return target


def _freq(midi: float) -> float:
    return 440.0 * 2.0 ** ((midi - 69) / 12.0)


def _render_loop(base_midi: int, rng: random.Random) -> bytes:
    frames = int(_LOOP_SECONDS * SAMPLE_RATE)
    samples = [0.0] * frames
    bar = frames // len(_PROGRESSION)
    for bar_index, root_offset in enumerate(_PROGRESSION):
        start = bar_index * bar
        # Soft pad: chord tones with slow attack/release across the bar,
        # fundamental-heavy so nothing sounds bright or sharp.
        for tone in _CHORD_TONES:
            freq = _freq(base_midi + root_offset + tone)
            amp = 0.045
            for i in range(bar):
                env = math.sin(math.pi * i / bar) ** 2
                t = i / SAMPLE_RATE
                samples[start + i] += amp * env * (
                    math.sin(2 * math.pi * freq * t)
                    + 0.18 * math.sin(2 * math.pi * freq * 2 * t)
                )
        # Sparse gentle melody: one or two soft notes per bar, slow
        # attack and long release, kept in a low register.
        for _ in range(rng.randint(1, 2)):
            note_start = start + rng.randrange(0, bar - 2 * SAMPLE_RATE)
            midi = base_midi + 12 + root_offset + rng.choice(_PENTATONIC)
            freq = _freq(midi)
            length = int(3.5 * SAMPLE_RATE)
            for i in range(min(length, frames - note_start)):
                t = i / SAMPLE_RATE
                attack = min(1.0, t / 0.4)
                env = attack * math.exp(-1.1 * t)
                samples[note_start + i] += 0.10 * env * (
                    math.sin(2 * math.pi * freq * t)
                    + 0.15 * math.sin(2 * math.pi * freq * 2 * t)
                )
    # Alpha rhythm: shallow ~10 Hz amplitude modulation over the whole bed.
    for i in range(frames):
        samples[i] *= alpha_tremolo_gain(i / SAMPLE_RATE)
    peak = max(1e-9, max(abs(s) for s in samples))
    scale = 0.7 / peak
    return struct.pack(
        f"<{frames}h",
        *(max(-32767, min(32767, int(s * scale * 32767))) for s in samples),
    )
