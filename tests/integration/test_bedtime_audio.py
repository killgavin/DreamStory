"""Bedtime render measurement: loudness, intro/outro music, pauses."""

from __future__ import annotations

import json
import re
import shutil
import subprocess

import pytest

from app.audio.processor import AudioProcessingError, AudioProcessor
from app.models import TTSRequest
from app.tts.providers import MockTTSAdapter

pytestmark = pytest.mark.skipif(
    not shutil.which("ffmpeg") or not shutil.which("ffprobe"),
    reason="ffmpeg and ffprobe must be supplied on PATH",
)


def _measure(path) -> dict:
    result = subprocess.run(
        [shutil.which("ffmpeg"), "-hide_banner", "-nostdin", "-i", str(path),
         "-af", "loudnorm=print_format=json", "-f", "null", "-"],
        capture_output=True, text=True, check=True,
    )
    match = re.search(r"\{[^{}]*\"input_i\"[^{}]*\}", result.stderr, re.DOTALL)
    return json.loads(match.group(0))


def _silences(path, noise="-40dB", minimum=0.4) -> list[tuple[float, float]]:
    result = subprocess.run(
        [shutil.which("ffmpeg"), "-hide_banner", "-nostdin", "-i", str(path),
         "-af", f"silencedetect=noise={noise}:d={minimum}", "-f", "null", "-"],
        capture_output=True, text=True, check=True,
    )
    starts = [float(v) for v in re.findall(r"silence_start: ([\d.]+)", result.stderr)]
    ends = [float(v) for v in re.findall(r"silence_end: ([\d.]+)", result.stderr)]
    return list(zip(starts, ends))


def test_bedtime_render_loudness_intro_outro_and_pauses(tmp_path):
    # Four stage-like segments, each with a paragraph pause baked in.
    gains = [0.0, 0.0, -1.5, -3.0]
    wavs = []
    for index, trailing in enumerate((1000, 900, 1300, 1600)):
        adapter = MockTTSAdapter(duration_sec=3.0)
        request = TTSRequest(f"第{index}段故事。", trailing_silence_ms=trailing)
        wavs.append(adapter.synthesize(request, tmp_path / f"seg{index}.wav").path)
    output = tmp_path / "bedtime.mp3"
    result = AudioProcessor().process_segments(
        wavs, output,
        background_music=True,
        background_music_seed="bedtime-test",
        background_music_volume_db=-15.0,
        bedtime_profile=True,
        segment_gains_db=gains,
    )
    # 6 s intro + 12 s narration + 15 s outro.
    assert result.duration_sec == pytest.approx(33.0, abs=0.3)
    measured = _measure(output)
    assert float(measured["input_i"]) == pytest.approx(-24.0, abs=1.0)
    assert float(measured["input_tp"]) <= -3.0
    # Music is present (not silence) in the intro and outro windows:
    # no >0.4 s silence starting inside the first 5 s, and the last
    # silence (final fade) only begins well into the outro.
    silences = _silences(output)
    # Only the fade-in head may dip under the threshold, briefly.
    assert not [(s, e) for s, e in silences if 1.0 < s < 5.0]
    assert all(e - s < 1.0 for s, e in silences if s < 1.0)
    assert silences and silences[-1][0] > 24.0


def test_standard_render_keeps_historical_shape(tmp_path):
    adapter = MockTTSAdapter(duration_sec=8.0)
    wav = adapter.synthesize(TTSRequest("成語典故"), tmp_path / "a.wav")
    output = tmp_path / "standard.mp3"
    result = AudioProcessor().process_segments([wav.path], output)
    assert result.duration_sec == pytest.approx(8.0, abs=0.2)
    measured = _measure(output)
    # Historical chain: dynamic loudnorm to -19, then 4 s ending fade
    # pulls the integrated value a little below target.
    assert -21.5 <= float(measured["input_i"]) <= -18.0


def _hot_wav(path, seconds=3.0, amplitude=0.99):
    import math
    import struct
    import wave

    frames = int(seconds * 44100)
    with wave.open(str(path), "wb") as out:
        out.setnchannels(1)
        out.setsampwidth(2)
        out.setframerate(44100)
        out.writeframes(b"".join(
            struct.pack("<h", int(amplitude * 32767 * math.sin(2 * math.pi * 440 * i / 44100)))
            for i in range(frames)
        ))
    return path


def test_bedtime_hot_narration_true_peak_ceiling(tmp_path):
    # Near-full-scale narration + music bed: float intermediates must not
    # clip, and the encoded MP3 true peak stays under the -3 dBTP ceiling.
    wav = _hot_wav(tmp_path / "hot.wav")
    output = tmp_path / "hot.mp3"
    AudioProcessor().process_segments(
        [wav], output,
        background_music=True, background_music_seed="hot",
        background_music_volume_db=-6.0,
        bedtime_profile=True, segment_gains_db=[0.0],
    )
    measured = _measure(output)
    assert float(measured["input_tp"]) <= -3.0
    assert float(measured["input_i"]) == pytest.approx(-24.0, abs=1.5)


def test_bgm_mix_failure_degrades_to_narration_only(tmp_path):
    adapter = MockTTSAdapter(duration_sec=2.0)
    wav = adapter.synthesize(TTSRequest("晚安故事。"), tmp_path / "a.wav")
    processor = AudioProcessor()
    original = processor._render_mix
    attempts = []

    def flaky(*args, **kwargs):
        attempts.append(kwargs.get("bgm_wav") or (args[1] if len(args) > 1 else None))
        if len(attempts) == 1:
            raise RuntimeError("simulated mix failure")
        return original(*args, **kwargs)

    processor._render_mix = flaky  # instance attribute shadows the method
    output = tmp_path / "degraded.mp3"
    result = processor.process_segments(
        [wav.path], output,
        background_music=True, background_music_seed="degrade",
        bedtime_profile=True, segment_gains_db=[0.0],
    )
    assert output.is_file()
    assert any("無音樂版本" in warning for warning in result.warnings)
    # Narration-only bedtime padding: 1.0 + 2.0 + 2.5 s.
    assert result.duration_sec == pytest.approx(5.5, abs=0.3)


def test_merge_with_gains_batches_long_story(tmp_path):
    adapter = MockTTSAdapter(duration_sec=0.2)
    wavs = [
        adapter.synthesize(TTSRequest(f"第{i}段。"), tmp_path / f"s{i}.wav").path
        for i in range(7)
    ]
    output = tmp_path / "long.mp3"
    result = AudioProcessor(batch_size=3).process_segments(
        wavs, output, bedtime_profile=True,
        segment_gains_db=[0.0, -1.5, -3.0, 0.0, -1.5, -3.0, -3.0],
    )
    # No music: 1.0 intro + 1.4 narration + 2.5 outro.
    assert result.duration_sec == pytest.approx(4.9, abs=0.3)


def _stubbed_processor(measurements):
    """Processor with scripted loudness measurements and recorded encodes."""
    processor = AudioProcessor()
    encodes = []
    queue = list(measurements)
    processor._measure_loudness = lambda path: queue.pop(0)
    processor._encode_with_gain = lambda mix, mp3, filters: encodes.append(filters)
    return processor, encodes


def test_tp_still_over_ceiling_after_three_encodes_raises(tmp_path):
    processor, encodes = _stubbed_processor(
        [(-23.0, -1.0), (-23.0, -2.0), (-23.5, -2.5), (-24.0, -2.9)]
    )
    with pytest.raises(AudioProcessingError):
        processor._measure_and_encode(
            tmp_path / "mix.wav", tmp_path / "out.mp3", -23.0, -3.0
        )
    assert len(encodes) == 3


def test_initial_measurement_failure_still_verifies_final(tmp_path):
    # Dynamic loudnorm fallback, but the final MP3 is measured and an
    # over-ceiling result is re-encoded with a lower loudnorm TP target.
    processor, encodes = _stubbed_processor(
        [None, (-23.0, -2.0), (-23.2, -3.4)]
    )
    warnings = processor._measure_and_encode(
        tmp_path / "mix.wav", tmp_path / "out.mp3", -23.0, -3.0
    )
    assert len(encodes) == 2
    assert all("loudnorm" in item for item in encodes)
    assert any("動態 loudnorm" in warning for warning in warnings)


def test_final_measurement_failure_never_passes(tmp_path):
    processor, _encodes = _stubbed_processor([(-30.0, -10.0), None])
    with pytest.raises(AudioProcessingError):
        processor._measure_and_encode(
            tmp_path / "mix.wav", tmp_path / "out.mp3", -23.0, -3.0
        )
    # Same on the dynamic-loudnorm fallback path.
    processor, _encodes = _stubbed_processor([None, None])
    with pytest.raises(AudioProcessingError):
        processor._measure_and_encode(
            tmp_path / "mix.wav", tmp_path / "out.mp3", -23.0, -3.0
        )


def test_peak_cap_quiet_output_allowed_with_warning(tmp_path):
    # Hot peaks cap the gain far below the loudness target: output is
    # allowed (quieter is safe) but must carry a warning.
    processor, encodes = _stubbed_processor([(-30.0, 0.0), (-26.5, -3.5)])
    warnings = processor._measure_and_encode(
        tmp_path / "mix.wav", tmp_path / "out.mp3", -23.0, -3.0
    )
    assert len(encodes) == 1
    assert any("低於目標" in warning for warning in warnings)


def _mean_volume_db(path, start, end) -> float:
    result = subprocess.run(
        [shutil.which("ffmpeg"), "-hide_banner", "-nostdin", "-i", str(path),
         "-af", f"atrim={start}:{end},volumedetect", "-f", "null", "-"],
        capture_output=True, text=True, check=True,
    )
    match = re.search(r"mean_volume:\s*(-?[\d.]+) dB", result.stderr)
    assert match, result.stderr
    return float(match.group(1))


def test_eq_crossfade_midpoint_has_no_level_bump(tmp_path):
    # Actual-audio regression: front/back EQ are the same correlated
    # signal, so equal-power cos/sin gains summed to +3 dB at the
    # crossfade midpoint.  Complementary linear gains (sum = 1) must
    # keep the midpoint level in line with both sides.  100 s of
    # 1 kHz sine: split at 70 s, 5 s crossfade, ending fade at 88 s.
    source = tmp_path / "sine.wav"
    subprocess.run(
        [shutil.which("ffmpeg"), "-hide_banner", "-nostdin", "-y",
         "-f", "lavfi", "-i", "sine=frequency=1000:duration=100",
         "-af", "volume=0.5", "-ar", "44100", "-ac", "1", str(source)],
        capture_output=True, text=True, check=True,
    )
    graph = AudioProcessor._bedtime_narration_graph(100.0, 0.0, 0.0, 100.0)
    rendered = tmp_path / "rendered.wav"
    subprocess.run(
        [shutil.which("ffmpeg"), "-hide_banner", "-nostdin", "-y",
         "-i", str(source), "-filter_complex", graph.replace("[narr]", "[out]"),
         "-map", "[out]", "-c:a", "pcm_f32le", str(rendered)],
        capture_output=True, text=True, check=True,
    )
    before = _mean_volume_db(rendered, 65.0, 69.0)
    midpoint = _mean_volume_db(rendered, 71.5, 73.5)
    after = _mean_volume_db(rendered, 76.0, 80.0)
    # Front/back EQ differ slightly at 1 kHz, hence the tolerance;
    # the old cos/sin bump was ~+3 dB and would fail by far.
    assert midpoint <= max(before, after) + 0.7
    assert midpoint >= min(before, after) - 0.7
