"""WAV validation and atomic FFmpeg/ffprobe MP3 production."""

from __future__ import annotations

import json
import math
import os
import re
import shutil
import struct
import subprocess
import tempfile
import wave
from array import array
from dataclasses import dataclass
from pathlib import Path
from typing import Iterable, Sequence

from app.audio.bgm import BGM_VERSION, synthesize_bgm_wav
from app.audio.profile import (
    BEDTIME_MAX_TRUE_PEAK_DBTP,
    BEDTIME_TARGET_LUFS,
    INTRO_BGM_BOOST_DB,
    INTRO_FADE_IN_SECONDS,
    INTRO_SECONDS,
    ENDING_VOICE_FADE_DB,
    ENDING_VOICE_FADE_SECONDS,
    EQ_CROSSFADE_SECONDS,
    EQ_FRONT_FRACTION,
    INTRO_SETTLE_SECONDS,
    NARRATION_EQ_BACK_FILTERS,
    NARRATION_EQ_FRONT_FILTERS,
    OUTRO_FADE_SECONDS,
    OUTRO_SECONDS,
    STANDARD_MAX_TRUE_PEAK_DBTP,
    STANDARD_TARGET_LUFS,
)
from app.models import MusicCue, safe_error_detail
from app.tts.errors import TTSValidationError
from app.tts.providers import _validate_wav

SAMPLE_RATE = 44_100
BITRATE = "128k"
FADE_SECONDS = 4.0
#: Default music bed level under narration: -15 dB.  It was -12 dB after
#: "too quiet" feedback, but the 2026-12-18 finished file measured loud and
#: flat overall, and simply raising the music was judged the wrong fix;
#: -15 dB relative to narration is the reviewers' consensus.  Existing user
#: settings keep their stored value.  Configurable -24 to -6 dB; see
#: ``background_music_volume_db`` in ``app.config.settings``.
BGM_LEVEL_DB = -15.0
BGM_VOLUME_DB_MIN = -24.0
BGM_VOLUME_DB_MAX = -6.0


def bgm_volume_for_db(level_db: float) -> float:
    """Convert a music-bed level in dB to a linear FFmpeg ``volume`` factor."""
    if isinstance(level_db, bool) or not isinstance(level_db, (int, float)):
        raise ValueError("background music volume must be a number of dB")
    if not BGM_VOLUME_DB_MIN <= float(level_db) <= BGM_VOLUME_DB_MAX:
        raise ValueError(
            f"background music volume must be between {BGM_VOLUME_DB_MIN:g} and {BGM_VOLUME_DB_MAX:g} dB"
        )
    return 10 ** (float(level_db) / 20.0)


#: Static narration-protection ceilings (P1-04 roundtable): after the
#: configured slider, music active RMS must sit at least 8 dB under the
#: narration overall, 6 dB under at the p95 one-second window, and
#: never above the narration in the worst qualifying window.
BGM_PROTECT_ALL_DB = -8.0
BGM_PROTECT_P95_DB = -6.0
BGM_PROTECT_MAX_DB = 0.0


def bgm_compensation_db(
    voice_windows: Sequence[tuple[float, int]],
    music_windows: Sequence[tuple[float, int]],
) -> float:
    """One static whole-story music attenuation (<= 0 dB), not ducking.

    Windows are (mean-square, frame count) per 100 ms over the
    narration span, measured on the processed voice/music stems with
    the slider already applied.  Active voice windows (above -70 dBFS
    and within 25 dB of the P90 active level) form the shared mask;
    compensation only ever lowers the music so the slider can saturate
    early but never reverses.  Raises ValueError when there is no
    usable voice, so the caller degrades to narration-only.
    """
    if not voice_windows or len(voice_windows) != len(music_windows):
        raise ValueError("no usable narration windows for music protection")
    voice_rms = [math.sqrt(ms) for ms, _ in voice_windows]
    audible = sorted(r for r in voice_rms if r > 10 ** (-70 / 20))
    if not audible:
        raise ValueError("narration has no audible windows")
    p90 = audible[min(len(audible) - 1, int(0.9 * len(audible)))]
    threshold = max(10 ** (-70 / 20), p90 * 10 ** (-25 / 20))
    active = [i for i, r in enumerate(voice_rms) if r >= threshold]
    if not active:
        raise ValueError("narration has no active windows")

    # Prefix sums over active frames only, so every window ratio is
    # O(1) and the whole measurement stays O(n) at any story length.
    active_set = set(active)
    voice_prefix = [0.0]
    music_prefix = [0.0]
    frames_prefix = [0]
    for i, (voice_ms, frames) in enumerate(voice_windows):
        if i in active_set:
            voice_prefix.append(voice_prefix[-1] + voice_ms * frames)
            music_prefix.append(
                music_prefix[-1] + music_windows[i][0] * music_windows[i][1]
            )
            frames_prefix.append(frames_prefix[-1] + frames)
        else:
            voice_prefix.append(voice_prefix[-1])
            music_prefix.append(music_prefix[-1])
            frames_prefix.append(frames_prefix[-1])

    def ratio_db(start: int, end: int) -> float:
        voice_sq = voice_prefix[end] - voice_prefix[start]
        music_sq = music_prefix[end] - music_prefix[start]
        if voice_sq <= 0:
            raise ValueError("narration energy is zero")
        if music_sq <= 0:
            return -120.0
        return 10 * math.log10(music_sq / voice_sq)

    d_all = ratio_db(0, len(voice_windows))
    # Sliding one-second windows (10 x 100 ms) stepped every 100 ms,
    # needing >= 0.5 s active voice.  Fixed non-overlapping windows
    # missed quiet phrases straddling a whole-second boundary: the
    # louder halves on both sides averaged the weak second away, so
    # the music could sit above the narration there (P1-04 round 2).
    # Windows starting in the last second shrink to the narration end
    # instead of being dropped, so a quiet final phrase shorter than
    # one second is still measured on its own (P1-04 round 3).
    # A short narration forms a single window from all active frames.
    window_db: list[float] = []
    if len(voice_windows) >= 10:
        for start in range(len(voice_windows)):
            end = min(start + 10, len(voice_windows))
            if frames_prefix[end] - frames_prefix[start] >= 0.5 * SAMPLE_RATE:
                window_db.append(ratio_db(start, end))
    if not window_db:
        window_db = [d_all]
    window_db.sort()
    d_p95 = window_db[min(len(window_db) - 1, int(0.95 * len(window_db)))]
    d_max = window_db[-1]
    return min(
        0.0,
        BGM_PROTECT_ALL_DB - d_all,
        BGM_PROTECT_P95_DB - d_p95,
        BGM_PROTECT_MAX_DB - d_max,
    )


#: Narration segment leveling (2027-01-02): whole-piece TTS (Gemini)
#: drifts in loudness across minutes -- one measured story ran 4-5 dB
#: hot at minutes 5-6, exactly what a bedtime story must not do.
#: Active-narration level is measured in 30 s blocks stepped every
#: 10 s, and a slowly varying gain (capped at +/-6 dB, slew-limited
#: to 0.2 dB/s) pulls every block toward the whole-story median.
#: Sentence-level dynamics inside a block are untouched, and the
#: gain moves far too slowly to pump.  Applied to the merged
#: narration before mixing, so the BGM compensation above measures
#: the leveled voice.  Azure's per-segment synthesis benefits the
#: same way (segment-to-segment level steps smooth out); its small
#: intentional stage gains (-0.6/-1.2 dB) are partially offset,
#: which is acceptable next to multi-dB drift, and the ending voice
#: fade is applied later in the narration graph and stays intact.
LEVEL_BLOCK_WINDOWS = 300  # 30 s of 100 ms windows
LEVEL_HOP_WINDOWS = 100  # measure every 10 s
LEVEL_MAX_GAIN_DB = 6.0
LEVEL_SLEW_DB_PER_WINDOW = 0.02  # 0.2 dB per second
LEVEL_MIN_WINDOWS = 900  # under 90 s there is nothing to level
LEVEL_MIN_ACTIVE_WINDOWS = 50  # a block needs >= 5 s of active voice
LEVEL_SKIP_BELOW_DB = 0.3  # already even: leave the audio untouched
#: Leveling's active-voice mask is tighter than BGM protection's
#: P90-25 dB: that wider mask rightly protects quiet phrases from
#: music, but here it let -42 dBFS pause noise into the block
#: levels and manufactured up to 5.8 dB of drift in even narration
#: (roundtable P1-01).  BGM compensation keeps P90-25 dB unchanged.
LEVEL_ACTIVE_BELOW_P90_DB = 18.0


def narration_leveling_gains_db(
    voice_windows: Sequence[tuple[float, int]],
) -> list[float]:
    """Per-100 ms leveling gain (dB) for merged narration windows.

    Windows are (mean-square, frames) as in ``bgm_compensation_db``;
    a tighter active-voice mask (above -70 dBFS, within
    ``LEVEL_ACTIVE_BELOW_P90_DB`` of the P90 active level) keeps
    pauses and their noise floor out of the block
    levels.  Block measurement overlaps neighbouring minutes, which
    dilutes a step drift, so the correction is iterated: measure,
    apply virtually, measure again.  Returns all zeros for short,
    silent, or already-even narration -- leveling must never make
    things worse.
    """
    count = len(voice_windows)
    zeros = [0.0] * count
    if count < LEVEL_MIN_WINDOWS:
        return zeros
    voice_rms = [math.sqrt(ms) for ms, _ in voice_windows]
    audible = sorted(r for r in voice_rms if r > 10 ** (-70 / 20))
    if not audible:
        return zeros
    p90 = audible[min(len(audible) - 1, int(0.9 * len(audible)))]
    threshold = max(
        10 ** (-70 / 20), p90 * 10 ** (-LEVEL_ACTIVE_BELOW_P90_DB / 20)
    )
    active = [r >= threshold for r in voice_rms]

    # Block starts every 10 s; the final block anchors to the end so
    # the tail is measured even when it is not hop-aligned.
    starts = list(range(0, count - LEVEL_BLOCK_WINDOWS + 1, LEVEL_HOP_WINDOWS))
    if starts[-1] != count - LEVEL_BLOCK_WINDOWS:
        starts.append(count - LEVEL_BLOCK_WINDOWS)
    centers = [(start + start + LEVEL_BLOCK_WINDOWS - 1) / 2 for start in starts]

    def block_levels(mean_squares: Sequence[float]) -> list[float | None]:
        levels: list[float | None] = []
        for start in starts:
            energy = 0.0
            frames = 0
            active_windows = 0
            for i in range(start, start + LEVEL_BLOCK_WINDOWS):
                if active[i]:
                    energy += mean_squares[i] * voice_windows[i][1]
                    frames += voice_windows[i][1]
                    active_windows += 1
            if active_windows >= LEVEL_MIN_ACTIVE_WINDOWS and energy > 0:
                levels.append(10 * math.log10(energy / frames))
            else:
                levels.append(None)
        return levels

    def interpolate(block_gains: Sequence[float]) -> list[float]:
        gains: list[float] = []
        block_index = 0
        for i in range(count):
            while block_index + 1 < len(centers) and centers[block_index + 1] < i:
                block_index += 1
            if i <= centers[0]:
                gains.append(block_gains[0])
            elif i >= centers[-1]:
                gains.append(block_gains[-1])
            else:
                span = centers[block_index + 1] - centers[block_index]
                frac = (i - centers[block_index]) / span
                gains.append(
                    block_gains[block_index] * (1 - frac)
                    + block_gains[block_index + 1] * frac
                )
        return gains

    def smooth(gains: list[float]) -> list[float]:
        radius = 50  # 10 s moving average
        prefix = [0.0]
        for gain in gains:
            prefix.append(prefix[-1] + gain)
        return [
            (prefix[min(count, i + radius + 1)] - prefix[max(0, i - radius)])
            / (min(count, i + radius + 1) - max(0, i - radius))
            for i in range(count)
        ]

    gains = [0.0] * count
    for _ in range(3):
        adjusted = [
            voice_windows[i][0] * 10 ** (gains[i] / 10) for i in range(count)
        ]
        levels = block_levels(adjusted)
        valid = [level for level in levels if level is not None]
        if len(valid) < 3:
            return zeros
        ordered = sorted(valid)
        target = ordered[len(ordered) // 2] if len(ordered) % 2 else (
            ordered[len(ordered) // 2 - 1] + ordered[len(ordered) // 2]
        ) / 2
        desired: list[float | None] = [
            None if level is None else target - level for level in levels
        ]
        if max(abs(d) for d in desired if d is not None) < 0.1:
            break
        # Fill unmeasurable blocks (long pauses) by interpolation so
        # the gain holds steady through them instead of jumping.
        known = [i for i, d in enumerate(desired) if d is not None]
        block_deltas: list[float] = []
        for i in range(len(desired)):
            delta = desired[i]
            if delta is not None:
                block_deltas.append(delta)
            elif i < known[0]:
                block_deltas.append(desired[known[0]] or 0.0)
            elif i > known[-1]:
                block_deltas.append(desired[known[-1]] or 0.0)
            else:
                before = max(k for k in known if k < i)
                after = min(k for k in known if k > i)
                frac = (i - before) / (after - before)
                block_deltas.append(
                    (desired[before] or 0.0) * (1 - frac)
                    + (desired[after] or 0.0) * frac
                )
        deltas = smooth(interpolate(block_deltas))
        gains = [
            max(-LEVEL_MAX_GAIN_DB, min(LEVEL_MAX_GAIN_DB, gains[i] + deltas[i]))
            for i in range(count)
        ]
    if max(abs(gain) for gain in gains) < LEVEL_SKIP_BELOW_DB:
        return zeros
    # Slew-limit both ways so no step or pumping can appear.
    for i in range(1, count):
        delta = gains[i] - gains[i - 1]
        if delta > LEVEL_SLEW_DB_PER_WINDOW:
            gains[i] = gains[i - 1] + LEVEL_SLEW_DB_PER_WINDOW
        elif delta < -LEVEL_SLEW_DB_PER_WINDOW:
            gains[i] = gains[i - 1] - LEVEL_SLEW_DB_PER_WINDOW
    for i in range(count - 2, -1, -1):
        delta = gains[i] - gains[i + 1]
        if delta > LEVEL_SLEW_DB_PER_WINDOW:
            gains[i] = gains[i + 1] + LEVEL_SLEW_DB_PER_WINDOW
        elif delta < -LEVEL_SLEW_DB_PER_WINDOW:
            gains[i] = gains[i + 1] - LEVEL_SLEW_DB_PER_WINDOW
    return gains


LONG_SILENCE_SECONDS = 8.0
MERGE_BATCH_SIZE = 100


class AudioProcessingError(RuntimeError):
    """Audio processing failure with a stable code for job/UI mapping."""

    error_code = "AUDIO_PROCESSING_FAILED"

    def __init__(self, message: str = "", *, detail: str | None = None) -> None:
        """Carry a printable diagnostic detail alongside the stable error code.

        Core logic: the detail defaults to the message so simple failures stay self-describing.
        Key risk: callers must pass sanitized text only; tool output must never contain credentials.
        """
        super().__init__(message)
        self.detail = detail if detail is not None else message


class AudioToolUnavailableError(AudioProcessingError):
    error_code = "AUDIO_TOOL_MISSING"


class AudioValidationError(AudioProcessingError):
    error_code = "AUDIO_OUTPUT_INVALID"


class AudioTimeoutError(AudioProcessingError):
    error_code = "AUDIO_PROCESS_TIMEOUT"


@dataclass(frozen=True)
class AudioOutput:
    path: str
    duration_sec: float
    warnings: tuple[str, ...] = ()


def _wav_data_size(stream) -> int:
    """Locate a WAV data chunk; leave the stream at its first sample.

    The stdlib wave module cannot read IEEE-float WAVs, so the RIFF
    chunks are walked directly.
    """
    header = stream.read(12)
    if len(header) < 12 or header[:4] != b"RIFF" or header[8:12] != b"WAVE":
        raise ValueError("stem is not a WAV file")
    while True:
        chunk_header = stream.read(8)
        if len(chunk_header) < 8:
            break
        chunk_id = chunk_header[:4]
        chunk_size = int.from_bytes(chunk_header[4:], "little")
        if chunk_id == b"data":
            return chunk_size
        stream.seek(chunk_size + (chunk_size % 2), 1)
    raise ValueError("stem WAV has no data chunk")


def _window_mean_squares(
    path: Path, start_frame: int, frames: int
) -> list[tuple[float, int]]:
    """100 ms (mean-square, frames) windows of a mono float WAV span."""
    window = SAMPLE_RATE // 10
    windows: list[tuple[float, int]] = []
    with path.open("rb") as stream:
        available = _wav_data_size(stream) // 4
        start = min(start_frame, available)
        stream.seek(start * 4, 1)
        remaining = min(frames, available - start)
        while remaining > 0:
            take = min(window, remaining)
            data = array("f")
            data.frombytes(stream.read(take * 4))
            if not data:
                break
            windows.append((sum(v * v for v in data) / len(data), len(data)))
            remaining -= len(data)
    if not windows:
        raise ValueError("stem has no narration-span frames")
    return windows


def _apply_leveling_gains(
    float_wav: Path, leveled_wav: Path, gains_db: Sequence[float]
) -> None:
    """Stream a mono float WAV through the per-100 ms gain curve.

    Done in Python rather than an FFmpeg ``volume`` expression: the
    piecewise expression needed one term per 5 s, and FFmpeg's eval
    recursion limit rejected it from ~97 terms (8.5-9 minutes of
    continuous drift -- normal story length), silently falling back
    to unleveled audio (roundtable P1-02).  Streaming also avoids
    any command-line length limit.  The factor interpolates across
    each 100 ms window toward the next window's gain.
    """
    window = SAMPLE_RATE // 10
    factors = [10 ** (gain / 20) for gain in gains_db]
    with float_wav.open("rb") as source, leveled_wav.open("wb") as sink:
        frames = _wav_data_size(source) // 4
        data_size = frames * 4
        # IEEE-float (format 3) mono WAV header, fmt chunk with cbSize.
        sink.write(
            b"RIFF" + struct.pack("<I", 38 + data_size) + b"WAVE"
            + b"fmt " + struct.pack(
                "<IHHIIHHH", 18, 3, 1, SAMPLE_RATE, SAMPLE_RATE * 4, 4, 32, 0
            )
            + b"data" + struct.pack("<I", data_size)
        )
        remaining = frames
        index = 0
        while remaining > 0:
            take = min(window, remaining)
            data = array("f")
            data.frombytes(source.read(take * 4))
            if not data:
                break
            factor = factors[min(index, len(factors) - 1)]
            next_factor = factors[min(index + 1, len(factors) - 1)]
            if factor == next_factor:
                scaled = array("f", (value * factor for value in data))
            else:
                step = (next_factor - factor) / len(data)
                scaled = array(
                    "f",
                    (
                        value * (factor + step * offset)
                        for offset, value in enumerate(data)
                    ),
                )
            sink.write(scaled.tobytes())
            remaining -= len(data)
            index += 1


class AudioProcessor:
    def __init__(
        self,
        ffmpeg: str | None = None,
        ffprobe: str | None = None,
        timeout_sec: float = 300.0,
        batch_size: int = MERGE_BATCH_SIZE,
    ) -> None:
        self.ffmpeg = ffmpeg or shutil.which("ffmpeg")
        self.ffprobe = ffprobe or shutil.which("ffprobe")
        self.timeout_sec = timeout_sec
        self.batch_size = batch_size
        if timeout_sec <= 0 or batch_size < 2:
            raise ValueError("timeout_sec must be positive and batch_size at least 2")

    def process_segments(
        self,
        wav_paths: Iterable[str | Path],
        output_path: str | Path,
        expected_duration_sec: float | None = None,
        duration_tolerance: float = 0.15,
        background_music: bool = False,
        background_music_seed: str = "",
        background_music_volume_db: float = BGM_LEVEL_DB,
        background_music_cue: MusicCue | None = None,
        background_music_phase_fractions: Sequence[float] | None = None,
        background_music_small_problem: bool = False,
        bedtime_profile: bool = False,
        segment_gains_db: Sequence[float] | None = None,
    ) -> AudioOutput:
        """Merge WAV segments and atomically replace output only after validation.

        Core logic: validate every source WAV first, then merge/encode/probe and validate the
        published MP3 format and positive measured duration. The requested duration is advisory.
        Key risk: only the final os.replace touches the destination, so failures never leave
        a partial MP3 behind.
        """
        if not self.ffmpeg or not self.ffprobe:
            missing = "ffmpeg" if not self.ffmpeg else "ffprobe"
            raise AudioToolUnavailableError(f"{missing} executable was not found on PATH")
        inputs = [Path(path).resolve() for path in wav_paths]
        if not inputs:
            raise AudioValidationError("at least one WAV segment is required")
        durations: list[float] = []
        for path in inputs:
            if not path.is_file():
                raise AudioValidationError(
                    f"WAV segment does not exist: {path}",
                    detail=f"missing segment file: {path}",
                )
            try:
                durations.append(_validate_wav(path))
            except TTSValidationError as exc:
                raise AudioValidationError(
                    f"invalid WAV segment: {path}",
                    detail=f"{path}: {safe_error_detail(exc)}",
                ) from exc
        target = Path(output_path).resolve()
        target.parent.mkdir(parents=True, exist_ok=True)
        if (expected_duration_sec is not None and expected_duration_sec <= 0) or duration_tolerance < 0:
            raise ValueError("expected duration must be positive and tolerance non-negative")
        if background_music:
            bgm_volume_for_db(background_music_volume_db)  # validate before mixing

        with tempfile.TemporaryDirectory(prefix=".dreamstory-audio-", dir=target.parent) as temp_name:
            work_dir = Path(temp_name)
            gains = list(segment_gains_db) if segment_gains_db is not None else [0.0] * len(inputs)
            if len(gains) != len(inputs):
                raise ValueError("segment_gains_db must match the segment count")
            narration_duration = sum(durations)
            if bedtime_profile:
                intro = INTRO_SECONDS if background_music else 1.0
                outro = OUTRO_SECONDS if background_music else 2.5
                target_lufs, max_tp = BEDTIME_TARGET_LUFS, BEDTIME_MAX_TRUE_PEAK_DBTP
            else:
                intro = outro = 0.0
                target_lufs, max_tp = STANDARD_TARGET_LUFS, STANDARD_MAX_TRUE_PEAK_DBTP
            try:
                if any(gains):
                    merged_wav = self._merge_with_gains(inputs, gains, durations, work_dir)
                else:
                    merged_wav = self._merge_in_batches(inputs, durations, work_dir)
                # Level narration drift before mixing (and before the
                # BGM compensation measures the voice).  A leveling
                # failure keeps the unleveled narration: this step
                # must never break output.
                leveling_warnings: tuple[str, ...] = ()
                try:
                    merged_wav = self._level_narration(
                        merged_wav, work_dir, narration_duration
                    )
                except Exception:
                    leveling_warnings = ("旁白響度拉平失敗，已使用未拉平版本。",)
                staged_mp3 = work_dir / "verified-output.mp3"
                bgm_warnings: tuple[str, ...] = leveling_warnings
                bgm_wav: Path | None = None
                if background_music:
                    try:
                        bgm_wav = synthesize_bgm_wav(
                            work_dir / "bgm.wav",
                            intro + narration_duration + outro,
                            seed=background_music_seed,
                            cue=background_music_cue,
                            phase_fractions=background_music_phase_fractions,
                            intro_seconds=intro,
                            outro_seconds=outro,
                            small_problem=background_music_small_problem,
                        )
                    except Exception:
                        # Music must never break narration output.
                        bgm_warnings = (*leveling_warnings, "背景音樂產生失敗，已輸出無音樂版本。")
                        bgm_wav = None
                        if bedtime_profile:
                            intro, outro = 1.0, 2.5
                mix_wav = work_dir / "mix.wav"
                try:
                    duration = self._render_mix(
                        merged_wav, bgm_wav, mix_wav,
                        narration_duration=narration_duration,
                        intro=intro, outro=outro,
                        volume_db=background_music_volume_db,
                        bedtime_profile=bedtime_profile,
                    )
                except Exception:
                    if bgm_wav is None:
                        raise
                    # A failed music mix degrades to narration-only; only a
                    # narration render failure fails the whole job.
                    bgm_warnings = (*leveling_warnings, "背景音樂混音失敗，已輸出無音樂版本。")
                    bgm_wav = None
                    if bedtime_profile:
                        intro, outro = 1.0, 2.5
                    duration = self._render_mix(
                        merged_wav, None, mix_wav,
                        narration_duration=narration_duration,
                        intro=intro, outro=outro,
                        volume_db=background_music_volume_db,
                        bedtime_profile=bedtime_profile,
                    )
                # Free the large intermediates before measuring/encoding;
                # long stories otherwise hold three full-length WAVs.
                merged_wav.unlink(missing_ok=True)
                if bgm_wav is not None:
                    bgm_wav.unlink(missing_ok=True)
                if bedtime_profile:
                    encode_warnings = self._measure_and_encode(
                        mix_wav, staged_mp3, target_lufs, max_tp
                    )
                else:
                    # Standard mode keeps the historical pipeline exactly:
                    # one-pass dynamic loudnorm, then the ending fade.
                    encode_warnings = ()
                    self._encode_standard(mix_wav, staged_mp3, duration)
                bgm_warnings = (*bgm_warnings, *encode_warnings)
                info = self._probe(staged_mp3)
                self._validate_mp3(info, staged_mp3)
                actual_duration = float(info["format"]["duration"])
                warnings = [*bgm_warnings, *self._silence_warnings(staged_mp3)]
                # This is the only operation touching the destination; source survives failures.
                os.replace(staged_mp3, target)
                return AudioOutput(str(target), actual_duration, tuple(warnings))
            except AudioProcessingError:
                raise
            except subprocess.TimeoutExpired as exc:
                raise AudioTimeoutError("FFmpeg or ffprobe exceeded the audio processing time limit") from exc
            except (OSError, subprocess.SubprocessError, ValueError, KeyError, TypeError) as exc:
                raise AudioProcessingError("audio processing failed before verified output was published") from exc

    def _merge_in_batches(self, inputs: Sequence[Path], durations: Sequence[float], work_dir: Path, codec: str = "pcm_s16le") -> Path:
        current = list(inputs)
        current_durations = list(durations)
        batch_number = 0
        while len(current) > self.batch_size:
            next_batch: list[Path] = []
            next_durations: list[float] = []
            for offset in range(0, len(current), self.batch_size):
                group = current[offset : offset + self.batch_size]
                group_durations = current_durations[offset : offset + self.batch_size]
                concat_file = work_dir / f"concat-{batch_number}.txt"
                self._write_concat_list(concat_file, group)
                merged = work_dir / f"batch-{batch_number}.wav"
                self._run(
                    [self.ffmpeg, "-hide_banner", "-nostdin", "-y", "-f", "concat", "-safe", "0", "-i", str(concat_file),
                     "-vn", "-ac", "1", "-ar", str(SAMPLE_RATE), "-c:a", codec, str(merged)]
                )
                next_batch.append(merged)
                next_durations.append(sum(group_durations))
                batch_number += 1
            current, current_durations = next_batch, next_durations
        concat_file = work_dir / "concat-final.txt"
        self._write_concat_list(concat_file, current)
        merged = work_dir / "merged.wav"
        self._run(
            [self.ffmpeg, "-hide_banner", "-nostdin", "-y", "-f", "concat", "-safe", "0", "-i", str(concat_file),
             "-vn", "-ac", "1", "-ar", str(SAMPLE_RATE), "-c:a", codec, str(merged)]
        )
        return merged

    @staticmethod
    def _write_concat_list(path: Path, inputs: Sequence[Path]) -> None:
        with path.open("w", encoding="utf-8", newline="\n") as stream:
            for item in inputs:
                escaped = str(item).replace("'", "'\\''")
                stream.write(f"file '{escaped}'\n")

    def _merge_with_gains(
        self, inputs: Sequence[Path], gains: Sequence[float],
        durations: Sequence[float], work_dir: Path,
    ) -> Path:
        """Concatenate segments applying a per-segment gain (stage shaping).

        Gains are applied here, after synthesis, so the TTS cache stays
        gain-independent and re-mixing never re-synthesizes.  Work is
        batched (never every segment as one FFmpeg input list) and the
        intermediates are float PCM, so a hot segment plus gain cannot
        clip before the final loudness gain is applied.
        """
        batch_files: list[Path] = []
        batch_durations: list[float] = []
        for offset in range(0, len(inputs), self.batch_size):
            group = inputs[offset : offset + self.batch_size]
            group_gains = gains[offset : offset + self.batch_size]
            merged = work_dir / f"gain-batch-{offset // self.batch_size}.wav"
            argv = [self.ffmpeg, "-hide_banner", "-nostdin", "-y"]
            for path in group:
                argv += ["-i", str(path)]
            chains = []
            labels = []
            for index, gain in enumerate(group_gains):
                label = f"a{index}"
                chains.append(
                    f"[{index}:a]aresample={SAMPLE_RATE},"
                    f"aformat=sample_fmts=flt:channel_layouts=mono,"
                    f"volume={float(gain):.2f}dB[{label}]"
                )
                labels.append(f"[{label}]")
            chains.append(f"{''.join(labels)}concat=n={len(group)}:v=0:a=1[out]")
            argv += ["-filter_complex", ";".join(chains), "-map", "[out]",
                     "-ac", "1", "-ar", str(SAMPLE_RATE), "-c:a", "pcm_f32le", str(merged)]
            self._run(argv)
            batch_files.append(merged)
            batch_durations.append(sum(durations[offset : offset + self.batch_size]))
        if len(batch_files) == 1:
            return batch_files[0]
        return self._merge_in_batches(
            batch_files, batch_durations, work_dir, codec="pcm_f32le"
        )

    def _level_narration(
        self, narration_wav: Path, work_dir: Path, narration_duration: float
    ) -> Path:
        """Apply the slow leveling gain curve; return the wav to mix.

        The merged narration is converted to float PCM (it may be
        s16), measured in 100 ms windows, and -- only when the drift
        is worth correcting -- streamed through the smoothed gain
        curve in Python (see ``_apply_leveling_gains``).  Even
        narration returns the original path.
        """
        if narration_duration * 10 < LEVEL_MIN_WINDOWS:
            return narration_wav
        float_wav = work_dir / "narration-float.wav"
        self._run(
            [self.ffmpeg, "-hide_banner", "-nostdin", "-y", "-i", str(narration_wav),
             "-vn", "-ac", "1", "-ar", str(SAMPLE_RATE),
             "-c:a", "pcm_f32le", str(float_wav)]
        )
        windows = _window_mean_squares(
            float_wav, 0, int(narration_duration * SAMPLE_RATE)
        )
        gains = narration_leveling_gains_db(windows)
        if max(abs(gain) for gain in gains) < LEVEL_SKIP_BELOW_DB:
            float_wav.unlink(missing_ok=True)
            return narration_wav
        leveled = work_dir / "narration-leveled.wav"
        _apply_leveling_gains(float_wav, leveled, gains)
        float_wav.unlink(missing_ok=True)
        return leveled

    @staticmethod
    def _bedtime_narration_graph(
        narration_duration: float, intro: float, outro: float, total: float
    ) -> str:
        """Narration chain: front/back EQ softening + ending voice fade.

        Front ~70% gets the stronger tested "B" EQ, the back the lighter
        "A", crossfaded so no seam is audible.  The last
        ENDING_VOICE_FADE_SECONDS of voice (not music) ease down by
        ENDING_VOICE_FADE_DB with a smoothstep curve, mirroring how the
        user's own reading settles by volume rather than by dragging.
        """
        split = narration_duration * EQ_FRONT_FRACTION
        fade = min(EQ_CROSSFADE_SECONDS, narration_duration * 0.2)
        end_factor = 10 ** (ENDING_VOICE_FADE_DB / 20.0)
        fade_start = max(0.0, narration_duration - ENDING_VOICE_FADE_SECONDS)
        fade_len = max(0.001, narration_duration - fade_start)
        drop = 1.0 - end_factor
        volume_expr = (
            f"if(lt(t,{fade_start:.3f}),1,"
            f"1-{drop:.4f}*pow((t-{fade_start:.3f})/{fade_len:.3f},2)"
            f"*(3-2*(t-{fade_start:.3f})/{fade_len:.3f}))"
        )
        tail = [f"volume='{volume_expr}':eval=frame"]
        if intro > 0:
            tail.append(f"adelay={round(intro * 1000)}:all=1")
        if outro > 0:
            tail.append(f"apad=pad_dur={outro:.3f}")
        tail.append(f"atrim=0:{total:.3f}")
        if narration_duration < 3.0 or fade <= 0.05 or split <= fade:
            return f"[0:a]{NARRATION_EQ_FRONT_FILTERS},{','.join(tail)}[narr]"
        # Complementary linear crossfade via volume envelopes
        # (acrossfade ate samples/timestamps in testing; envelopes
        # preserve duration).  Front/back are the same correlated
        # signal through different EQ, so gains must sum to 1 --
        # equal-power cos/sin would bump +3 dB at the midpoint.
        front_env = (
            f"if(lt(t,{split:.3f}),1,if(gt(t,{split + fade:.3f}),0,"
            f"1-(t-{split:.3f})/{fade:.3f}))"
        )
        back_env = (
            f"if(lt(t,{split:.3f}),0,if(gt(t,{split + fade:.3f}),1,"
            f"(t-{split:.3f})/{fade:.3f}))"
        )
        return (
            "[0:a]asplit=2[front_in][back_in];"
            f"[front_in]{NARRATION_EQ_FRONT_FILTERS},"
            f"volume='{front_env}':eval=frame[front];"
            f"[back_in]{NARRATION_EQ_BACK_FILTERS},"
            f"volume='{back_env}':eval=frame[back];"
            f"[front][back]amix=inputs=2:duration=first:normalize=0,"
            f"{','.join(tail)}[narr]"
        )

    def _render_mix(
        self, narration_wav: Path, bgm_wav: Path | None, mix_wav: Path, *,
        narration_duration: float, intro: float, outro: float,
        volume_db: float, bedtime_profile: bool,
    ) -> float:
        """Render narration (+ optional music bed) to a mix WAV; return duration.

        Bedtime: narration is EQ-softened, delayed by the music intro and
        padded through the outro; the bed eases from intro level down under
        the narration and back up for the outro, then fades out long.
        Standard mode keeps the historical shape (music under narration,
        3 s fade-in, 4 s fade-out) with no intro/outro or EQ.
        """
        total = intro + narration_duration + outro
        if bedtime_profile:
            narration_graph = self._bedtime_narration_graph(
                narration_duration, intro, outro, total
            )
        else:
            narration_chain = []
            if intro > 0:
                narration_chain.append(f"adelay={round(intro * 1000)}:all=1")
            if outro > 0:
                narration_chain.append(f"apad=pad_dur={outro:.3f}")
            # Standard mode: no fade here; the historical ending fade runs
            # after loudnorm in _encode_standard, on the whole mix.
            narration_chain.append(f"atrim=0:{total:.3f}")
            narration_graph = f"[0:a]{','.join(narration_chain)}[narr]"
        if bgm_wav is None:
            graph = narration_graph.replace("[narr]", "[out]")
            argv = [self.ffmpeg, "-hide_banner", "-nostdin", "-y", "-i", str(narration_wav),
                    "-filter_complex", graph, "-map", "[out]"]
        else:
            bed = bgm_volume_for_db(volume_db)

            def bgm_chain(level: float) -> str:
                if bedtime_profile:
                    intro_level = bgm_volume_for_db(
                        min(volume_db + INTRO_BGM_BOOST_DB, -6.0))
                    ratio = intro_level / bed
                    settle = INTRO_SETTLE_SECONDS
                    narr_end = intro + narration_duration
                    envelope = (
                        f"if(lt(t,{intro - settle:.3f}),{ratio:.4f},"
                        f"if(lt(t,{intro:.3f}),{ratio:.4f}+(1-{ratio:.4f})*(t-{intro - settle:.3f})/{settle:.3f},"
                        f"if(lt(t,{narr_end:.3f}),1,"
                        f"if(lt(t,{narr_end + settle:.3f}),1+({ratio:.4f}-1)*(t-{narr_end:.3f})/{settle:.3f},"
                        f"{ratio:.4f}))))"
                    )
                    fade_out_start = max(0.0, total - OUTRO_FADE_SECONDS)
                    return (
                        f"volume='{level:.6f}*({envelope})':eval=frame,"
                        f"afade=t=in:st=0:d={INTRO_FADE_IN_SECONDS}:curve=hsin,"
                        f"afade=t=out:st={fade_out_start:.3f}:d={OUTRO_FADE_SECONDS}:curve=hsin,"
                        f"atrim=0:{total:.3f}"
                    )
                fade_duration = min(FADE_SECONDS, total)
                fade_start = max(0.0, total - fade_duration)
                return (
                    f"volume={level:.6f},afade=t=in:st=0:d=3:curve=hsin,"
                    f"afade=t=out:st={fade_start:.3f}:d={fade_duration:.3f}:curve=hsin,atrim=0:{total:.3f}"
                )

            # P1-04: measure the processed voice/music stems (slider and
            # envelopes applied) and derive one static compensation so
            # the music never covers the narration.  Failure or silent
            # narration raises, degrading to narration-only upstream.
            compensation_db = self._measure_bgm_compensation(
                narration_wav, bgm_wav, mix_wav.parent,
                narration_graph=narration_graph,
                bgm_chain=bgm_chain(bed),
                intro=intro, narration_duration=narration_duration,
            )
            level = bed * 10 ** (compensation_db / 20.0)
            graph = (
                f"{narration_graph};"
                f"[1:a]{bgm_chain(level)}[bgm];"
                f"[narr][bgm]amix=inputs=2:duration=first:normalize=0[out]"
            )
            argv = [self.ffmpeg, "-hide_banner", "-nostdin", "-y", "-i", str(narration_wav),
                    "-i", str(bgm_wav), "-filter_complex", graph, "-map", "[out]"]
        # Float intermediate: narration + bed can exceed 0 dBFS before the
        # final loudness gain; s16 here would clip irreversibly.
        argv += ["-ac", "1", "-ar", str(SAMPLE_RATE), "-c:a", "pcm_f32le", str(mix_wav)]
        self._run(argv)
        return total

    def _measure_bgm_compensation(
        self, narration_wav: Path, bgm_wav: Path, work_dir: Path, *,
        narration_graph: str, bgm_chain: str,
        intro: float, narration_duration: float,
    ) -> float:
        """Render processed stems once and compute static compensation.

        Both stems come from the exact graphs used for the final mix
        (EQ, ending voice fade, slider, intro/outro envelope), so the
        relative-level ceilings are measured on what will be heard.
        Only 100 ms window statistics are kept; stems are deleted.
        """
        voice_stem = work_dir / "stem-voice.wav"
        music_stem = work_dir / "stem-bgm.wav"
        graph = f"{narration_graph};[1:a]{bgm_chain}[bgm]"
        try:
            self._run([
                self.ffmpeg, "-hide_banner", "-nostdin", "-y",
                "-i", str(narration_wav), "-i", str(bgm_wav),
                "-filter_complex", graph,
                "-map", "[narr]", "-ac", "1", "-ar", str(SAMPLE_RATE),
                "-c:a", "pcm_f32le", str(voice_stem),
                "-map", "[bgm]", "-ac", "1", "-ar", str(SAMPLE_RATE),
                "-c:a", "pcm_f32le", str(music_stem),
            ])
            start_frame = int(intro * SAMPLE_RATE)
            frames = int(narration_duration * SAMPLE_RATE)
            voice = _window_mean_squares(voice_stem, start_frame, frames)
            music = _window_mean_squares(music_stem, start_frame, frames)
            return bgm_compensation_db(voice, music)
        finally:
            voice_stem.unlink(missing_ok=True)
            music_stem.unlink(missing_ok=True)

    def _measure_loudness(self, path: Path) -> tuple[float, float] | None:
        """Integrated LUFS and true peak via loudnorm analysis, or None."""
        try:
            result = self._run(
                [self.ffmpeg, "-hide_banner", "-nostdin", "-i", str(path),
                 "-af", "loudnorm=print_format=json", "-f", "null", "-"]
            )
            match = re.search(r"\{[^{}]*\"input_i\"[^{}]*\}", result.stderr, re.DOTALL)
            if not match:
                return None
            measured = json.loads(match.group(0))
            input_i = float(measured["input_i"])
            input_tp = float(measured["input_tp"])
        except Exception:
            return None
        if input_i <= -70.0:  # silence: no meaningful gain
            return None
        return input_i, input_tp

    def _encode_with_gain(self, mix_wav: Path, mp3_path: Path, filters: str) -> None:
        self._run(
            [self.ffmpeg, "-hide_banner", "-nostdin", "-y", "-i", str(mix_wav), "-vn",
             "-ac", "1", "-ar", str(SAMPLE_RATE), "-af", filters,
             "-c:a", "libmp3lame", "-b:a", BITRATE, "-write_xing", "1", str(mp3_path)]
        )

    def _encode_standard(self, mix_wav: Path, mp3_path: Path, duration: float) -> None:
        """Historical standard-mode chain: dynamic loudnorm, then fade out."""
        fade_duration = min(FADE_SECONDS, duration)
        fade_start = max(0.0, duration - fade_duration)
        filters = (
            f"loudnorm=I={STANDARD_TARGET_LUFS:g}:TP={STANDARD_MAX_TRUE_PEAK_DBTP:g}:LRA=11,"
            f"afade=t=out:st={fade_start:.6f}:d={fade_duration:.6f}:curve=hsin"
        )
        self._encode_with_gain(mix_wav, mp3_path, filters)

    def _measure_and_encode(
        self, mix_wav: Path, mp3_path: Path, target_lufs: float, max_tp: float
    ) -> tuple[str, ...]:
        """Two-pass loudness with a verified true-peak ceiling.

        Measure the float mix, apply one fixed gain (preserving the
        stage-shaped dynamics the old dynamic loudnorm flattened), then
        measure the encoded MP3 itself: MP3 encoding can raise the true
        peak, so the pre-encode cap reserves 0.5 dB (encode target
        ``max_tp - 0.5``, i.e. -3.5 dBTP for bedtime) and an over-ceiling
        result is re-encoded at reduced gain, bounded to 3 encodes.
        The peak cap is never overridden by a gain floor.  The loop is
        closed: an unverifiable final MP3, or a true peak still above
        the ceiling after 3 encodes, raises instead of publishing.
        Initial measurement failure falls back to one-pass loudnorm but
        still verifies (and if needed re-encodes) the final MP3.  When
        the peak cap forces loudness below the target tolerance the
        output is allowed with a warning -- quieter is safe for bedtime.
        """
        warnings: list[str] = []
        measured = self._measure_loudness(mix_wav)
        if measured is None:
            warnings.append("響度量測失敗，已使用動態 loudnorm 輸出。")
            loudnorm_i, loudnorm_tp = target_lufs, max_tp
            for attempt in range(3):
                self._encode_with_gain(
                    mix_wav, mp3_path,
                    f"loudnorm=I={loudnorm_i:g}:TP={loudnorm_tp:g}:LRA=11",
                )
                final = self._verify_final(mp3_path)
                final_i, final_tp = final
                if final_tp <= max_tp and final_i <= target_lufs + 0.5:
                    self._warn_if_quiet(warnings, final_i, target_lufs)
                    return tuple(warnings)
                if attempt == 2:
                    break
                if final_tp > max_tp:
                    loudnorm_tp -= final_tp - max_tp + 0.5
                if final_i > target_lufs + 0.5:
                    loudnorm_i -= final_i - target_lufs
            raise AudioProcessingError(
                "final MP3 true peak still above ceiling after 3 encodes",
                detail=f"true_peak={final_tp:.2f} ceiling={max_tp:g}",
            )
        input_i, input_tp = measured
        loudness_gain = target_lufs - input_i
        peak_gain = (max_tp - 0.5) - input_tp
        gain_db = min(loudness_gain, peak_gain, 20.0)
        peak_capped = peak_gain < loudness_gain
        for attempt in range(3):
            self._encode_with_gain(mix_wav, mp3_path, f"volume={gain_db:.2f}dB")
            final_i, final_tp = self._verify_final(mp3_path)
            reduction = 0.0
            if final_tp > max_tp:
                reduction = max(reduction, final_tp - max_tp + 0.2)
            if final_i > target_lufs + 0.5:
                reduction = max(reduction, final_i - target_lufs)
            if reduction <= 0:
                if peak_capped:
                    self._warn_if_quiet(warnings, final_i, target_lufs)
                return tuple(warnings)
            if attempt == 2:
                break
            gain_db -= reduction
        if final_tp > max_tp:
            raise AudioProcessingError(
                "final MP3 true peak still above ceiling after 3 encodes",
                detail=f"true_peak={final_tp:.2f} ceiling={max_tp:g}",
            )
        warnings.append("輸出響度仍高於目標，已降增益重編三次。")
        return tuple(warnings)

    def _verify_final(self, mp3_path: Path) -> tuple[float, float]:
        """Measure the encoded MP3; unverifiable output never passes."""
        final = self._measure_loudness(mp3_path)
        if final is None:
            raise AudioProcessingError(
                "final MP3 loudness verification failed; output not published"
            )
        return final

    @staticmethod
    def _warn_if_quiet(
        warnings: list[str], final_i: float, target_lufs: float
    ) -> None:
        if final_i < target_lufs - 1.0:
            warnings.append(
                f"true peak 上限使輸出響度低於目標（{final_i:.1f} LUFS，"
                f"目標 {target_lufs:g} LUFS），已照常輸出。"
            )

    def _probe(self, path: Path) -> dict:
        result = self._run(
            [self.ffprobe, "-v", "error", "-show_entries", "format=duration,size,format_name:stream=codec_name,channels,sample_rate,bit_rate",
             "-of", "json", str(path)]
        )
        try:
            data = json.loads(result.stdout)
            streams = data["streams"]
            if len(streams) != 1:
                raise AudioValidationError(
                    "final MP3 must contain exactly one audio stream",
                    detail=f"ffprobe reported {len(streams)} streams",
                )
            return {"format": data["format"], "stream": streams[0]}
        except (json.JSONDecodeError, KeyError, TypeError) as exc:
            raise AudioValidationError("ffprobe returned incomplete audio metadata") from exc

    @staticmethod
    def _validate_mp3(info: dict, path: Path) -> None:
        """Verify MP3 format and that ffprobe reports a positive measured duration.

        Requested/estimated duration is not an output constraint; actual duration is reported.
        """
        stream = info["stream"]
        container = info["format"]
        if not path.is_file() or path.stat().st_size <= 0 or "mp3" not in container.get("format_name", ""):
            raise AudioValidationError(
                "output is not a non-empty MP3",
                detail=f"format={container.get('format_name', 'unknown')} size={path.stat().st_size if path.is_file() else 0}B",
            )
        if stream.get("codec_name") != "mp3":
            raise AudioValidationError(
                "output codec is not MP3",
                detail=f"stream codec={stream.get('codec_name', 'unknown')}",
            )
        if int(stream.get("channels", 0)) != 1 or int(stream.get("sample_rate", 0)) != SAMPLE_RATE:
            raise AudioValidationError(
                f"MP3 must be mono at {SAMPLE_RATE // 1000} kHz",
                detail=f"channels={stream.get('channels', 'unknown')} sample_rate={stream.get('sample_rate', 'unknown')}",
            )
        if int(stream.get("bit_rate", 0)) != 128_000:
            raise AudioValidationError(
                "MP3 must use 128 kbps CBR",
                detail=f"bit_rate={stream.get('bit_rate', 'unknown')}",
            )
        try:
            duration = float(container["duration"])
        except (KeyError, TypeError, ValueError) as exc:
            raise AudioValidationError("ffprobe did not report a valid duration") from exc
        if duration <= 0:
            raise AudioValidationError("MP3 duration must be positive", detail=f"MP3 duration {duration:.3f}s")

    def _silence_warnings(self, path: Path) -> list[str]:
        result = self._run(
            [self.ffmpeg, "-hide_banner", "-nostats", "-i", str(path), "-af", f"silencedetect=noise=-50dB:d={LONG_SILENCE_SECONDS}", "-f", "null", "-"]
        )
        # ffmpeg writes filter diagnostics to stderr. A detected interval is a warning only.
        if re.search(r"silence_(?:start|duration)", result.stderr):
            return ["Audio contains a silence interval longer than 8 seconds; no content was removed."]
        return []

    def _run(self, argv: list[str]) -> subprocess.CompletedProcess[str]:
        """Run one audio tool and report failures with tool name, exit code and stderr tail.

        Core logic: keep argv[0] as the tool name plus the last 500 characters of stderr so
        FFmpeg/ffprobe failures stay diagnosable without dumping whole transcripts.
        Key risk: tool output may contain local paths; it must never contain credentials.
        """
        tool_name = Path(argv[0]).name
        try:
            result = subprocess.run(argv, capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=self.timeout_sec, check=False)
        except FileNotFoundError as exc:
            raise AudioToolUnavailableError(f"required audio tool is unavailable: {argv[0]}") from exc
        if result.returncode != 0:
            stderr_tail = (result.stderr or "")[-500:].strip()
            raise AudioProcessingError(
                f"audio tool failed with exit code {result.returncode}: {stderr_tail}",
                detail=f"tool={tool_name} exit={result.returncode} stderr={stderr_tail}",
            )
        return result
