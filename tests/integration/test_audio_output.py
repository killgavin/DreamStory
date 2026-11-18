from __future__ import annotations

import shutil
import subprocess
import wave
from array import array

import pytest

from app.audio.processor import AudioProcessor, AudioValidationError
from app.models import TTSRequest
from app.tts.providers import MockTTSAdapter


pytestmark = pytest.mark.skipif(
    not shutil.which("ffmpeg") or not shutil.which("ffprobe"),
    reason="ffmpeg and ffprobe must be supplied on PATH",
)


def test_segments_merge_to_contract_mp3_in_unicode_space_path(tmp_path):
    source_dir = tmp_path / "中文 輸入"
    target_dir = tmp_path / "中文 輸出"
    source_dir.mkdir()
    adapter = MockTTSAdapter(duration_sec=1.0)
    first = adapter.synthesize(TTSRequest("第一段"), source_dir / "片段 1.wav")
    second = adapter.synthesize(TTSRequest("第二段"), source_dir / "片段 2.wav")
    target = target_dir / "睡前故事 最終.mp3"

    result = AudioProcessor().process_segments([first.path, second.path], target, expected_duration_sec=2.0)

    assert target.is_file() and target.stat().st_size > 0
    assert result.path == str(target.resolve())
    assert result.duration_sec == pytest.approx(2.0, abs=0.15)


def test_invalid_later_segment_does_not_replace_existing_mp3(tmp_path):
    adapter = MockTTSAdapter(duration_sec=0.2)
    valid = adapter.synthesize(TTSRequest("有效"), tmp_path / "valid.wav")
    invalid = tmp_path / "invalid.wav"
    invalid.write_bytes(b"not a wav")
    output = tmp_path / "existing.mp3"
    output.write_bytes(b"known-good-original")

    with pytest.raises(AudioValidationError):
        AudioProcessor().process_segments([valid.path, invalid], output)

    assert output.read_bytes() == b"known-good-original"


@pytest.mark.parametrize("expected_duration_sec", [0.1, 10.0])
def test_duration_outside_target_still_publishes_valid_audio(tmp_path, expected_duration_sec):
    adapter = MockTTSAdapter(duration_sec=1.0)
    wav_result = adapter.synthesize(TTSRequest("固定一秒"), tmp_path / "one-second.wav")
    output = tmp_path / "existing.mp3"
    output.write_bytes(b"existing file")

    result = AudioProcessor().process_segments(
        [wav_result.path], output, expected_duration_sec=expected_duration_sec
    )

    assert output.is_file()
    assert output.read_bytes() != b"existing file"
    assert result.duration_sec == pytest.approx(1.0, abs=0.15)


def test_long_segment_list_uses_batch_merge_and_fades_ending(tmp_path):
    adapter = MockTTSAdapter(duration_sec=2.0)
    wavs = [adapter.synthesize(TTSRequest(f"段落 {index}"), tmp_path / f"片段 {index}.wav").path for index in range(3)]
    output = tmp_path / "分批 合併.mp3"
    processor = AudioProcessor(batch_size=2)

    result = processor.process_segments(wavs, output, expected_duration_sec=6.0)

    decoded = subprocess.run(
        [shutil.which("ffmpeg"), "-hide_banner", "-loglevel", "error", "-i", str(output), "-f", "s16le", "-ac", "1", "-ar", "44100", "pipe:1"],
        capture_output=True, check=True,
    ).stdout
    samples = array("h")
    samples.frombytes(decoded)
    sample_rate = 44_100
    before_fade = samples[1 * sample_rate : 2 * sample_rate]
    near_end = samples[5 * sample_rate + sample_rate // 2 : 5 * sample_rate + sample_rate * 3 // 4]
    rms_before = (sum(sample * sample for sample in before_fade) / len(before_fade)) ** 0.5
    rms_near_end = (sum(sample * sample for sample in near_end) / len(near_end)) ** 0.5

    assert result.duration_sec == pytest.approx(6.0, abs=0.15)
    assert rms_near_end < rms_before * 0.2


def test_long_silence_is_reported_as_warning_not_trimmed(tmp_path):
    silent = tmp_path / "有 8 秒靜音.wav"
    sample_rate = 44_100
    with wave.open(str(silent), "wb") as output:
        output.setnchannels(1)
        output.setsampwidth(2)
        output.setframerate(sample_rate)
        output.writeframes(b"\x00\x00" * (sample_rate * 8 + sample_rate // 2))

    result = AudioProcessor().process_segments([silent], tmp_path / "保留停頓.mp3")

    assert result.warnings == ("Audio contains a silence interval longer than 8 seconds; no content was removed.",)
    assert result.duration_sec >= 8.4


def test_missing_ffmpeg_is_reported_without_falling_back_to_download(tmp_path):
    from app.audio.processor import AudioToolUnavailableError

    wav = MockTTSAdapter(duration_sec=0.1).synthesize(TTSRequest("故事"), tmp_path / "input.wav")
    processor = AudioProcessor(ffmpeg=None, ffprobe=None)
    processor.ffmpeg = None

    with pytest.raises(AudioToolUnavailableError, match="ffmpeg executable was not found on PATH"):
        processor.process_segments([wav.path], tmp_path / "output.mp3")
