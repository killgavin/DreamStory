from __future__ import annotations

import hashlib
import wave
import xml.etree.ElementTree as ET

import pytest

from app.models import JobRequest, ProcessingMode, SourceType, TTSProvider, TTSRequest
from app.tts.errors import TTSAuthError
from app.tts.providers import AzureTTSAdapter, MockTTSAdapter, build_azure_ssml, tts_cache_key
from app.tts.service import make_tts_request


def test_mock_tts_is_offline_deterministic_and_valid_wav(tmp_path):
    adapter = MockTTSAdapter(duration_sec=0.15)
    request = TTSRequest("小熊看星星")
    first = adapter.synthesize(request, tmp_path / "a.wav")
    second = adapter.synthesize(request, tmp_path / "b.wav")

    assert first.duration_sec == pytest.approx(0.15, abs=1 / 44_100)
    assert first.cache_key == second.cache_key
    assert hashlib.sha256((tmp_path / "a.wav").read_bytes()).digest() == hashlib.sha256((tmp_path / "b.wav").read_bytes()).digest()


def test_long_mock_duration_builds_one_second_period_and_reuses_it(tmp_path, monkeypatch):
    import app.tts.providers as providers

    original_sin = providers.math.sin
    calls = 0

    def count_sin(value):
        nonlocal calls
        calls += 1
        return original_sin(value)

    monkeypatch.setattr(providers.math, "sin", count_sin)
    sample_rate = 8_000
    duration_sec = 17.5
    path = tmp_path / "long-mock.wav"

    result = MockTTSAdapter(duration_sec=duration_sec, sample_rate=sample_rate).synthesize(TTSRequest("長篇"), path)

    with wave.open(str(path), "rb") as audio:
        assert audio.getnchannels() == 1
        assert audio.getsampwidth() == 2
        assert audio.getframerate() == sample_rate
        assert audio.getnframes() == round(duration_sec * sample_rate)
        frames = audio.readframes(audio.getnframes())

    period = frames[: sample_rate * 2]
    assert frames[: len(period) * 17] == period * 17
    assert frames[len(period) * 17 :] == period[: sample_rate]
    assert calls == sample_rate
    assert result.duration_sec == pytest.approx(duration_sec)


def test_tts_request_carries_job_voice_and_rate_unchanged():
    job = JobRequest(SourceType.PASTE, ProcessingMode.DIRECT, "故事內容", voice_id="zh-TW-HsiaoChenNeural", rate=0.8)

    request = make_tts_request("一段文字", job)

    assert request.voice_id == job.voice_id
    assert request.rate == job.rate
    assert request.provider is TTSProvider.MOCK


def test_tts_cache_key_changes_when_voice_or_rate_changes():
    baseline = TTSRequest("相同文字", voice_id="voice-a", rate=0.9)

    assert tts_cache_key(baseline) != tts_cache_key(TTSRequest("相同文字", voice_id="voice-b", rate=0.9))
    assert tts_cache_key(baseline) != tts_cache_key(TTSRequest("相同文字", voice_id="voice-a", rate=0.8))


def test_azure_ssml_escapes_text_and_passes_voice_rate_pitch():
    request = TTSRequest(
        "小熊 & <星星>", voice_id="zh-TW-TestNeural", rate=0.9, pitch=2,
        provider=TTSProvider.AZURE,
    )

    root = ET.fromstring(build_azure_ssml(request))
    voice = root.find("voice")
    prosody = voice.find("prosody")

    assert voice.attrib["name"] == "zh-TW-TestNeural"
    assert prosody.attrib == {"rate": "-10%", "pitch": "+2Hz"}
    assert prosody.text == request.text


def test_azure_adapter_without_key_fails_before_network(tmp_path):
    request = TTSRequest("故事", provider=TTSProvider.AZURE)
    calls = []

    with pytest.raises(TTSAuthError) as exc:
        AzureTTSAdapter("eastus", transport=lambda *args: calls.append(args)).synthesize(
            request, tmp_path / "never-created.wav"
        )

    assert exc.value.error_code == "TTS_AUTH_ERROR"
    assert not calls
    assert not (tmp_path / "never-created.wav").exists()


@pytest.mark.parametrize("rate", [0.79, 1.01])
def test_tts_contract_rejects_rate_outside_allowed_bounds(rate):
    with pytest.raises(ValueError, match="rate"):
        TTSRequest("故事", rate=rate)
