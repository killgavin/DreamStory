"""WAV validation and atomic FFmpeg/ffprobe MP3 production."""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import tempfile
import wave
from dataclasses import dataclass
from pathlib import Path
from typing import Iterable, Sequence

from app.audio.bgm import BGM_VERSION, synthesize_bgm_wav
from app.models import MusicCue, safe_error_detail
from app.tts.errors import TTSValidationError
from app.tts.providers import _validate_wav

SAMPLE_RATE = 44_100
BITRATE = "128k"
TARGET_LUFS = -19
MAX_TRUE_PEAK_DBTP = -2
FADE_SECONDS = 4.0
#: Default music bed level under narration: -12 dB (raised from -18 dB, then
#: -15 dB, after listening feedback that the bed was still too quiet). The
#: level is user-configurable in settings between -24 and -6 dB; see
#: ``background_music_volume_db`` in ``app.config.settings``.
BGM_LEVEL_DB = -12.0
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


BGM_VOLUME = bgm_volume_for_db(BGM_LEVEL_DB)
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
            try:
                merged_wav = self._merge_in_batches(inputs, durations, work_dir)
                staged_mp3 = work_dir / "verified-output.mp3"
                bgm_warnings: tuple[str, ...] = ()
                if background_music:
                    try:
                        bgm_wav = synthesize_bgm_wav(
                            work_dir / "bgm.wav",
                            sum(durations),
                            seed=background_music_seed,
                            cue=background_music_cue,
                            phase_fractions=background_music_phase_fractions,
                        )
                        duration = self._encode_mp3_with_bgm(
                            merged_wav, bgm_wav, staged_mp3, durations,
                            volume_db=background_music_volume_db,
                        )
                    except Exception:
                        # Music must never break narration output.
                        bgm_warnings = ("背景音樂產生失敗，已輸出無音樂版本。",)
                        duration = self._encode_mp3(merged_wav, staged_mp3, durations)
                else:
                    duration = self._encode_mp3(merged_wav, staged_mp3, durations)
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

    def _merge_in_batches(self, inputs: Sequence[Path], durations: Sequence[float], work_dir: Path) -> Path:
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
                     "-vn", "-ac", "1", "-ar", str(SAMPLE_RATE), "-c:a", "pcm_s16le", str(merged)]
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
             "-vn", "-ac", "1", "-ar", str(SAMPLE_RATE), "-c:a", "pcm_s16le", str(merged)]
        )
        return merged

    @staticmethod
    def _write_concat_list(path: Path, inputs: Sequence[Path]) -> None:
        with path.open("w", encoding="utf-8", newline="\n") as stream:
            for item in inputs:
                escaped = str(item).replace("'", "'\\''")
                stream.write(f"file '{escaped}'\n")

    def _encode_mp3(self, wav_path: Path, mp3_path: Path, durations: Sequence[float]) -> float:
        total_duration = sum(durations)
        fade_duration = min(FADE_SECONDS, total_duration)
        fade_start = max(0.0, total_duration - fade_duration)
        filters = f"loudnorm=I={TARGET_LUFS}:TP={MAX_TRUE_PEAK_DBTP}:LRA=11,afade=t=out:st={fade_start:.6f}:d={fade_duration:.6f}"
        self._run(
            [self.ffmpeg, "-hide_banner", "-nostdin", "-y", "-i", str(wav_path), "-vn", "-ac", "1", "-ar", str(SAMPLE_RATE),
             "-af", filters, "-c:a", "libmp3lame", "-b:a", BITRATE, "-write_xing", "1", str(mp3_path)]
        )
        return total_duration

    def _encode_mp3_with_bgm(
        self, wav_path: Path, bgm_path: Path, mp3_path: Path, durations: Sequence[float],
        *, volume_db: float = BGM_LEVEL_DB,
    ) -> float:
        """Mix the local music bed under narration at ``volume_db``, then loudnorm.

        Core logic: music fades in/out and is attenuated before ``amix``
        (normalize=0 keeps narration level), then the shared loudnorm/fade
        chain runs on the mix so the final target stays -19 LUFS mono.
        """
        total_duration = sum(durations)
        fade_duration = min(FADE_SECONDS, total_duration)
        fade_start = max(0.0, total_duration - fade_duration)
        graph = (
            f"[1:a]volume={bgm_volume_for_db(volume_db):.6f},afade=t=in:st=0:d=3,"
            f"afade=t=out:st={fade_start:.6f}:d={fade_duration:.6f}[bgm];"
            f"[0:a][bgm]amix=inputs=2:duration=first:normalize=0,"
            f"loudnorm=I={TARGET_LUFS}:TP={MAX_TRUE_PEAK_DBTP}:LRA=11,"
            f"afade=t=out:st={fade_start:.6f}:d={fade_duration:.6f}[out]"
        )
        self._run(
            [self.ffmpeg, "-hide_banner", "-nostdin", "-y", "-i", str(wav_path),
             "-i", str(bgm_path), "-filter_complex", graph, "-map", "[out]",
             "-vn", "-ac", "1", "-ar", str(SAMPLE_RATE),
             "-c:a", "libmp3lame", "-b:a", BITRATE, "-write_xing", "1", str(mp3_path)]
        )
        return total_duration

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
