"""Offline Mock and deliberately disabled Azure TTS adapter interface."""

from __future__ import annotations

import hashlib
import json
import math
import sys
import wave
from array import array
from pathlib import Path
from typing import Protocol
from xml.etree.ElementTree import Element, SubElement, tostring

from app.models import TTSProvider, TTSRequest, TTSResult
from app.tts.errors import TTSNotEnabledError, TTSValidationError

MOCK_SAMPLE_RATE = 44_100
ADAPTER_VERSION = "1"
SSML_VERSION = "1"


class TTSAdapter(Protocol):
    """Provider contract. Adapters write a validated WAV to output_path."""

    def synthesize(self, request: TTSRequest, output_path: Path) -> TTSResult: ...


def tts_cache_key(request: TTSRequest, adapter_version: str = ADAPTER_VERSION) -> str:
    """Return the canonical RC6 TTS key, including all synthesis parameters."""
    payload = {
        "provider": request.provider.value,
        "adapter_version": adapter_version,
        "voice": request.voice_id,
        "text": request.text,
        "rate": float(request.rate),
        "pitch": float(request.pitch),
        "ssml_version": SSML_VERSION,
        "output_format": request.output_format.lower(),
        "provider_options": dict(request.provider_options),
    }
    canonical = json.dumps(payload, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def _validate_wav(path: Path) -> float:
    try:
        with wave.open(str(path), "rb") as source:
            channels = source.getnchannels()
            rate = source.getframerate()
            width = source.getsampwidth()
            frames = source.getnframes()
            compression = source.getcomptype()
            if channels < 1 or rate < 1 or width not in (1, 2, 3, 4) or frames <= 0 or compression != "NONE":
                raise TTSValidationError("TTS adapter returned empty or unsupported PCM WAV data")
            return frames / rate
    except (wave.Error, EOFError, OSError) as exc:
        raise TTSValidationError("TTS adapter returned an unreadable WAV file") from exc


class MockTTSAdapter:
    """Create deterministic PCM WAV fixtures without credentials or network."""

    def __init__(self, duration_sec: float = 1.0, sample_rate: int = MOCK_SAMPLE_RATE) -> None:
        if duration_sec <= 0:
            raise ValueError("duration_sec must be positive")
        if sample_rate < 8_000:
            raise ValueError("sample_rate must be at least 8000 Hz")
        self.duration_sec = duration_sec
        self.sample_rate = sample_rate

    def synthesize(self, request: TTSRequest, output_path: Path) -> TTSResult:
        if request.provider is not TTSProvider.MOCK:
            raise TTSValidationError("MockTTSAdapter requires provider=mock")
        if request.output_format.lower() != "wav":
            raise TTSValidationError("MockTTSAdapter only writes WAV")
        output_path = Path(output_path)
        output_path.parent.mkdir(parents=True, exist_ok=True)
        cache_key = tts_cache_key(request)
        # A stable, quiet tone makes a real decodable fixture; no random state is used.
        digest = hashlib.sha256(request.text.encode("utf-8")).digest()
        frequency = 180 + int.from_bytes(digest[:2], "big") % 220
        frames = round(self.duration_sec * self.sample_rate)
        # The integer-Hz tone is periodic at exactly one second. Build that
        # period once, then stream reusable blocks instead of calling Python
        # once for every output sample (15-minute fixtures have ~40M frames).
        period_samples = array(
            "h",
            (
                int(1_500 * math.sin(2 * math.pi * frequency * offset / self.sample_rate))
                for offset in range(self.sample_rate)
            ),
        )
        if sys.byteorder != "little":
            period_samples.byteswap()
        period = period_samples.tobytes()
        full_seconds, remainder = divmod(frames, self.sample_rate)
        block_seconds = 16
        full_block = period * block_seconds
        with wave.open(str(output_path), "wb") as output:
            output.setnchannels(1)
            output.setsampwidth(2)
            output.setframerate(self.sample_rate)
            for _ in range(full_seconds // block_seconds):
                output.writeframesraw(full_block)
            remaining_seconds = full_seconds % block_seconds
            if remaining_seconds:
                output.writeframesraw(period * remaining_seconds)
            if remainder:
                output.writeframesraw(period[: remainder * 2])
            output.writeframes(b"")
        duration = _validate_wav(output_path)
        return TTSResult(str(output_path), duration, cache_key, provider_request_id=None)


def build_azure_ssml(request: TTSRequest) -> str:
    """Build escaped Azure-compatible SSML; this function performs no I/O."""
    if request.provider is not TTSProvider.AZURE:
        raise TTSValidationError("Azure SSML requires provider=azure")
    rate_percent = round((float(request.rate) - 1.0) * 100)
    pitch_hz = round(float(request.pitch))
    root = Element("speak", {"version": "1.0", "xml:lang": "zh-TW"})
    voice = SubElement(root, "voice", {"name": request.voice_id})
    prosody = SubElement(voice, "prosody", {"rate": f"{rate_percent:+d}%", "pitch": f"{pitch_hz:+d}Hz"})
    prosody.text = request.text
    return tostring(root, encoding="unicode", short_empty_elements=True)


class AzureTTSAdapter:
    """Azure integration seam. Live requests are intentionally unavailable in M3."""

    def build_ssml(self, request: TTSRequest) -> str:
        return build_azure_ssml(request)

    def synthesize(self, request: TTSRequest, output_path: Path) -> TTSResult:
        del output_path
        if request.provider is not TTSProvider.AZURE:
            raise TTSValidationError("AzureTTSAdapter requires provider=azure")
        self.build_ssml(request)
        raise TTSNotEnabledError("Azure TTS is deferred; no network request was sent")
