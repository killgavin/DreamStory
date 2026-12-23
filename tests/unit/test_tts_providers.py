from __future__ import annotations

import hashlib
import wave
import xml.etree.ElementTree as ET

import pytest

from app.models import ContractError, JobRequest, ProcessingMode, PronunciationOverride, SourceType, TTSProvider, TTSRequest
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


def pronunciation_override(start, end, matched_text, reading="ㄒㄧㄠˇ ㄒㄩㄥˊ"):
    return PronunciationOverride(
        start=start,
        end=end,
        matched_text=matched_text,
        reading_bopomofo=reading,
        source_text_sha256="a" * 64,
    )


def test_azure_ssml_segments_local_pronunciation_overrides_and_escapes_text():
    request = TTSRequest(
        "今天小熊 & 星星來了",
        provider=TTSProvider.AZURE,
        pronunciation_overrides=(
            pronunciation_override(2, 4, "小熊"),
            pronunciation_override(7, 9, "星星", "ㄒㄧㄥ ㄒㄧㄥ"),
        ),
    )

    prosody = ET.fromstring(build_azure_ssml(request)).find("{http://www.w3.org/2001/10/synthesis}voice/{http://www.w3.org/2001/10/synthesis}prosody")

    assert prosody is not None
    assert prosody.text == "今天"
    phonemes = prosody.findall("{http://www.w3.org/2001/10/synthesis}phoneme")
    assert [(item.attrib, item.text, item.tail) for item in phonemes] == [
        ({"alphabet": "sapi", "ph": "ㄒㄧㄠˇ ㄒㄩㄥˊ"}, "小熊", " & "),
        ({"alphabet": "sapi", "ph": "ㄒㄧㄥ ㄒㄧㄥ"}, "星星", "來了"),
    ]


def test_tts_contract_rejects_mismatched_and_overlapping_pronunciation_ranges():
    valid = pronunciation_override(0, 2, "小熊")
    overlapping = pronunciation_override(1, 2, "熊")

    with pytest.raises(ContractError, match="does not match"):
        TTSRequest("小熊", provider="azure", pronunciation_overrides=(pronunciation_override(0, 2, "熊熊"),))
    with pytest.raises(ContractError, match="cannot overlap"):
        TTSRequest("小熊", provider="azure", pronunciation_overrides=(valid, overlapping))


def test_pronunciation_digest_changes_cache_key_and_empty_key_stays_legacy_compatible():
    import json

    text = "小熊"
    base = TTSRequest(text, provider="azure")
    shared = pronunciation_override(0, 2, text)
    altered = pronunciation_override(0, 2, text, "ㄒㄧㄠ ㄒㄩㄥ")

    assert tts_cache_key(TTSRequest(text, provider="azure", pronunciation_overrides=(shared,))) != tts_cache_key(
        TTSRequest(text, provider="azure", pronunciation_overrides=(altered,))
    )
    legacy_payload = {
        "provider": base.provider.value,
        "adapter_version": "1",
        "voice": base.voice_id,
        "text": base.text,
        "rate": float(base.rate),
        "pitch": float(base.pitch),
        "ssml_version": "1",
        "output_format": base.output_format.lower(),
        "provider_options": dict(base.provider_options),
    }
    legacy_canonical = json.dumps(legacy_payload, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    assert tts_cache_key(base) == hashlib.sha256(legacy_canonical.encode("utf-8")).hexdigest()


def test_azure_ssml_escapes_text_and_passes_voice_rate_pitch():
    request = TTSRequest(
        "小熊 & <星星>", voice_id="zh-TW-TestNeural", rate=0.9, pitch=2,
        provider=TTSProvider.AZURE,
    )

    ssml = build_azure_ssml(request)
    root = ET.fromstring(ssml)
    voice = root.find("{http://www.w3.org/2001/10/synthesis}voice")
    prosody = voice.find("{http://www.w3.org/2001/10/synthesis}prosody")

    assert voice.attrib["name"] == "zh-TW-TestNeural"
    assert prosody.attrib == {"rate": "-10%", "pitch": "+2Hz"}
    assert prosody.text == request.text
    assert "&amp;" in ssml and "&lt;" in ssml and "&gt;" in ssml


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


@pytest.mark.parametrize("rate", [0.69, 1.11])  # stage/sentence-factored rate may reach 0.75-1.05
def test_tts_contract_rejects_rate_outside_allowed_bounds(rate):
    with pytest.raises(ValueError, match="rate"):
        TTSRequest("故事", rate=rate)


def test_azure_ssml_multilingual_voice_wraps_lang_zh_tw():
    ns = "{http://www.w3.org/2001/10/synthesis}"
    multi = TTSRequest(
        "夜裡的風", provider=TTSProvider.AZURE,
        voice_id="en-US-AvaMultilingualNeural", rate=0.8,
    )
    ssml = build_azure_ssml(multi)
    lang = ET.fromstring(ssml).find(f"{ns}voice/{ns}lang")
    assert lang is not None and lang.attrib == {"{http://www.w3.org/XML/1998/namespace}lang": "zh-TW"}
    prosody = lang.find(f"{ns}prosody")
    assert prosody is not None and prosody.text == "夜裡的風"
    assert prosody.attrib["rate"] == "-20%"
    # Plain zh-TW voices get no lang wrapper (legacy form unchanged).
    plain = TTSRequest(
        "夜裡的風", provider=TTSProvider.AZURE,
        voice_id="zh-TW-YunJheNeural", rate=0.8,
    )
    assert "<lang" not in build_azure_ssml(plain)
