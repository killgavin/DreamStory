"""Offline Mock and explicit Azure Speech REST adapter interface."""

from __future__ import annotations

import hashlib
import json
import math
import sys
import urllib.error
import urllib.request
import wave
from array import array
from dataclasses import dataclass
from pathlib import Path
from typing import Callable, Protocol
from xml.etree.ElementTree import Element, SubElement, tostring

from app.models import TTSProvider, TTSRequest, TTSResult, canonical_pronunciation_digest
from app.tts.errors import (
    TTSError,
    TTSAuthError,
    TTSInvalidRequestError,
    TTSProcessError,
    TTSRateLimitError,
    TTSUnavailableError,
    TTSValidationError,
    network_error_category,
)

MOCK_SAMPLE_RATE = 44_100
# One chunk is at most ~500 characters, but Azure still has to synthesize
# and return a couple of minutes of audio; 30s proved too tight on a slow
# network (network error (timeout) after three retries), so allow 120s.
AZURE_HTTP_TIMEOUT_SEC = 120.0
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
    # Bedtime prosody joins the key only when set, keeping legacy keys
    # byte-for-byte identical for standard-mode requests.
    if float(request.pitch_percent):
        payload["pitch_percent"] = float(request.pitch_percent)
    for name in ("sentence_silence_ms", "comma_silence_ms", "trailing_silence_ms"):
        if getattr(request, name):
            payload[name] = int(getattr(request, name))
    if request.prosody_spans:
        payload["prosody_version"] = request.prosody_version
        payload["prosody_spans"] = [
            [s.start, s.end, float(s.rate), float(s.pitch_percent), int(s.pause_after_ms), s.contour]
            for s in request.prosody_spans
        ]
    pronunciation_digest = canonical_pronunciation_digest(
        request.pronunciation_overrides, request.pronunciation_transform_version
    )
    # Keep requests without active overrides byte-for-byte compatible with the
    # existing cache key payload. Active pronunciation edits are part of audio
    # identity and must not reuse audio synthesized with another reading.
    if pronunciation_digest is not None:
        payload["pronunciation_digest"] = pronunciation_digest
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
        # Mirror the bedtime paragraph pause so mock output has the same
        # shape (and measurable pauses) as Azure output; duration_sec
        # already includes the pause estimate from the caller.
        trailing_frames = min(
            frames // 2,
            round(request.trailing_silence_ms / 1000 * self.sample_rate),
        )
        frames -= trailing_frames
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
            if trailing_frames:
                output.writeframesraw(b"\x00\x00" * trailing_frames)
            output.writeframes(b"")
        duration = _validate_wav(output_path)
        return TTSResult(str(output_path), duration, cache_key, provider_request_id=None)


def _fill_prosody_text(element, text: str, base: int, active) -> None:
    """Fill one prosody element with text and its phoneme overrides.

    Callers guarantee no active override crosses this element's range
    (see _merge_pieces_for_overrides), so every override overlapping
    the range is emitted whole, never clipped or dropped.
    """
    local = [item for item in active if base <= item.start and item.end <= base + len(text)]
    element.text = text[: local[0].start - base] if local else text
    for index, item in enumerate(local):
        phoneme = SubElement(element, "phoneme", {"alphabet": "sapi", "ph": item.reading_bopomofo})
        phoneme.text = item.matched_text
        following = local[index + 1].start if index + 1 < len(local) else base + len(text)
        phoneme.tail = text[item.end - base : following - base]


def _merge_pieces_for_overrides(pieces, active):
    """Merge adjacent prosody pieces an active phoneme override crosses.

    A phoneme element must contain the whole matched word; clipping an
    override at a span boundary would silently drop the user's reading.
    Merging keeps the first piece's rate/pitch (the override starts
    there), the last piece's trailing pause, and drops contour, whose
    time-percentage curve no longer matches the merged length. Only the
    conflicting range loses its finer prosody; the reading never does.
    """
    merged = list(pieces)
    for item in active:
        index = 0
        while index < len(merged) - 1:
            left, right = merged[index], merged[index + 1]
            # Merge only when the shared boundary truly cuts through the
            # override; a neighbouring piece the override merely overlaps
            # (or starts/ends exactly at the boundary) keeps its prosody.
            if item.start < left[1] < item.end:
                merged[index:index + 2] = [(
                    left[0], right[1], left[2], left[3], right[4], None,
                )]
                # Stay on the merged piece: the same override may still
                # cross the next boundary.
                continue
            index += 1
    return merged


def build_azure_ssml(request: TTSRequest) -> str:
    """Build escaped Azure-compatible SSML; this function performs no I/O.

    Without sentence-prosody spans this is the legacy single-prosody form.
    With spans, flat sibling prosody elements carry absolute rate/pitch per
    sentence/clause (no nested-rate ambiguity), sentence pauses are
    explicit breaks, and the caller zeroes Sentenceboundary silence so
    pauses never stack.
    """
    if request.provider is not TTSProvider.AZURE:
        raise TTSValidationError("Azure SSML requires provider=azure")
    rate_percent = round((float(request.rate) - 1.0) * 100)
    pitch_hz = round(float(request.pitch))
    root_attrs = {
        "version": "1.0",
        "xmlns": "http://www.w3.org/2001/10/synthesis",
        "xml:lang": "zh-TW",
    }
    silences = (
        ("Sentenceboundary-exact", request.sentence_silence_ms),
        ("Comma-exact", request.comma_silence_ms),
        ("Tailing-exact", request.trailing_silence_ms),
    )
    if any(value for _kind, value in silences) or request.prosody_spans:
        root_attrs["xmlns:mstts"] = "https://www.w3.org/2001/mstts"
    root = Element("speak", root_attrs)
    voice = SubElement(root, "voice", {"name": request.voice_id})
    for kind, value in silences:
        # 統一停頓契約：有句級 span 時 Sentenceboundary-exact 明確輸出
        # 0ms（句停由 span 的 <break> 承擔），不靠省略推定預設值。
        if value or (kind == "Sentenceboundary-exact" and request.prosody_spans):
            SubElement(voice, "mstts:silence", {"type": kind, "value": f"{int(value)}ms"})
    pitch = (
        f"{float(request.pitch_percent):+g}%"
        if float(request.pitch_percent)
        else f"{pitch_hz:+d}Hz"
    )
    active = sorted(
        (item for item in request.pronunciation_overrides if item.active),
        key=lambda item: (item.start, item.end),
    )
    if not request.prosody_spans:
        prosody = SubElement(voice, "prosody", {"rate": f"{rate_percent:+d}%", "pitch": pitch})
        _fill_prosody_text(prosody, request.text, 0, active)
        return tostring(root, encoding="unicode", short_empty_elements=True)
    cursor = 0
    pieces: list[tuple[int, int, float, float, int, str | None]] = []
    for span in request.prosody_spans:
        if span.start > cursor:
            pieces.append((cursor, span.start, float(request.rate), float(request.pitch_percent), 0, None))
        pieces.append((span.start, span.end, float(span.rate), float(span.pitch_percent),
                       int(span.pause_after_ms), span.contour))
        cursor = span.end
    if cursor < len(request.text):
        pieces.append((cursor, len(request.text), float(request.rate), float(request.pitch_percent), 0, None))
    pieces = _merge_pieces_for_overrides(pieces, active)
    # Fewer SSML boundaries = better phrase 連讀: merge neighbours with
    # identical rate/pitch when no pause break sits between them.
    # Contour pieces never merge: its time-percentage curve would
    # stretch over the combined length.
    merged_pieces: list[tuple[int, int, float, float, int, str | None]] = []
    for piece in pieces:
        if (
            merged_pieces
            and merged_pieces[-1][1] == piece[0]
            and merged_pieces[-1][4] == 0
            and merged_pieces[-1][2] == piece[2]
            and merged_pieces[-1][3] == piece[3]
            and merged_pieces[-1][5] is None
            and piece[5] is None
        ):
            prev = merged_pieces[-1]
            merged_pieces[-1] = (prev[0], piece[1], prev[2], prev[3], piece[4], prev[5])
        else:
            merged_pieces.append(piece)
    pieces = merged_pieces
    for start, end, rate, pitch_percent, pause_ms, contour in pieces:
        attrs = {
            "rate": f"{round((rate - 1.0) * 100):+d}%",
            "pitch": f"{pitch_percent:+g}%",
        }
        if contour:
            attrs["contour"] = contour
        prosody = SubElement(voice, "prosody", attrs)
        _fill_prosody_text(prosody, request.text[start:end], start, active)
        if pause_ms and end < len(request.text):
            SubElement(voice, "break", {"time": f"{pause_ms}ms"})
    return tostring(root, encoding="unicode", short_empty_elements=True)


@dataclass(frozen=True)
class AzureVoice:
    short_name: str
    locale: str
    local_name: str


class AzureTTSAdapter:
    """Make explicit requests to a fixed public Azure Speech regional endpoint."""

    def __init__(
        self,
        region: str = "",
        *,
        key_provider: Callable[[], str | None] | None = None,
        transport: Callable[[str, str, dict[str, str], bytes | None, float], tuple[int, bytes]] | None = None,
        timeout_sec: float = AZURE_HTTP_TIMEOUT_SEC,
    ) -> None:
        from app.security.azure_speech_credentials import resolve_azure_region

        # The caller resolves the region (env-first via the configured variable
        # name); validate the slug here without re-reading the default env name.
        self.region = resolve_azure_region(region)
        self._key_provider = key_provider or (lambda: None)
        self._transport = transport or _azure_https_transport
        self.timeout_sec = timeout_sec

    def __repr__(self) -> str:
        return f"AzureTTSAdapter(region={self.region!r}, api_key=<redacted>)"

    def build_ssml(self, request: TTSRequest) -> str:
        return build_azure_ssml(request)

    def synthesize(self, request: TTSRequest, output_path: Path) -> TTSResult:
        if request.provider is not TTSProvider.AZURE:
            raise TTSValidationError("AzureTTSAdapter requires provider=azure")
        if request.output_format.lower() != "wav":
            raise TTSValidationError("AzureTTSAdapter only writes WAV")
        api_key = self._get_key()
        body = self.build_ssml(request).encode("utf-8")
        headers = {
            "Ocp-Apim-Subscription-Key": api_key,
            "Content-Type": "application/ssml+xml",
            "X-Microsoft-OutputFormat": "riff-24khz-16bit-mono-pcm",
            "User-Agent": "DreamStory",
        }
        status, payload = self._request("POST", self._url("/cognitiveservices/v1"), headers, body)
        _raise_for_azure_status(status)
        if api_key.encode("utf-8") in payload:
            raise TTSValidationError("Azure Speech response contained credential data")
        target = Path(output_path)
        target.parent.mkdir(parents=True, exist_ok=True)
        try:
            target.write_bytes(payload)
            duration = _validate_wav(target)
        except OSError:
            target.unlink(missing_ok=True)
            raise TTSProcessError("Azure Speech output could not be written") from None
        except TTSValidationError:
            target.unlink(missing_ok=True)
            raise
        return TTSResult(str(target), duration, tts_cache_key(request, "azure-rest-v1"))

    def list_voices(self) -> tuple[AzureVoice, ...]:
        """Return the safe display fields from the Azure voices endpoint."""
        voices = self._fetch_voices()
        result = []
        for item in voices:
            if not isinstance(item, dict):
                continue
            short_name = item.get("ShortName") or item.get("shortName")
            locale = item.get("Locale") or item.get("locale")
            local_name = item.get("LocalName") or item.get("localName") or short_name
            if isinstance(short_name, str) and short_name.strip() and isinstance(locale, str) and locale.strip():
                result.append(AzureVoice(short_name.strip(), locale.strip(), str(local_name).strip()))
        return tuple(sorted(result, key=lambda voice: (voice.locale.lower(), voice.short_name.lower())))

    def test_connection(self) -> int:
        """Check the Speech voices endpoint without sending synthesis text."""
        return len(self._fetch_voices())

    def _fetch_voices(self) -> list[object]:
        api_key = self._get_key()
        headers = {"Ocp-Apim-Subscription-Key": api_key, "User-Agent": "DreamStory"}
        status, payload = self._request(
            "GET", self._url("/cognitiveservices/voices/list"), headers, None
        )
        _raise_for_azure_status(status)
        try:
            voices = json.loads(payload.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError):
            raise TTSProcessError("Azure Speech returned an invalid connection response") from None
        if not isinstance(voices, list):
            raise TTSProcessError("Azure Speech returned an invalid connection response")
        return voices

    def _get_key(self) -> str:
        if not self.region:
            raise TTSValidationError("Azure Speech region is missing or invalid")
        try:
            key = self._key_provider()
        except Exception:
            raise TTSAuthError("Azure Speech credential is unavailable") from None
        if (
            not isinstance(key, str)
            or not key.strip()
            or any(ord(character) < 32 or ord(character) == 127 for character in key)
        ):
            raise TTSAuthError("Azure Speech credential is unavailable")
        return key.strip()


    def _url(self, path: str) -> str:
        return f"https://{self.region}.tts.speech.microsoft.com{path}"

    def _request(
        self, method: str, url: str, headers: dict[str, str], body: bytes | None
    ) -> tuple[int, bytes]:
        expected_host = f"{self.region}.tts.speech.microsoft.com"
        if not self.region or not url.startswith(f"https://{expected_host}/"):
            raise TTSValidationError("Azure Speech endpoint is invalid")
        try:
            status, payload = self._transport(method, url, headers, body, self.timeout_sec)
        except TTSError:
            # Already classified by the transport (e.g. network category);
            # pass it through instead of flattening it to a generic message.
            raise
        except (urllib.error.URLError, TimeoutError, OSError) as exc:
            raise TTSUnavailableError(
                f"Azure Speech network error ({network_error_category(exc)})"
            ) from None
        except Exception:
            raise TTSUnavailableError("Azure Speech network error (unknown)") from None
        return int(status), bytes(payload)


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def _azure_https_transport(
    method: str, url: str, headers: dict[str, str], body: bytes | None, timeout: float
) -> tuple[int, bytes]:
    request = urllib.request.Request(url, data=body, headers=headers, method=method)
    opener = urllib.request.build_opener(_NoRedirect())
    try:
        with opener.open(request, timeout=timeout) as response:
            return response.status, response.read()
    except urllib.error.HTTPError as exc:
        # Discard the body: provider error payloads must never cross this boundary.
        return exc.code, b""
    except (urllib.error.URLError, TimeoutError, OSError) as exc:
        # Only the fixed category word is recorded; the exception text can
        # embed host/proxy details and must not cross this boundary.
        raise TTSUnavailableError(
            f"Azure Speech network error ({network_error_category(exc)})"
        ) from None


def _raise_for_azure_status(status: int) -> None:
    """Map an Azure HTTP status to a stable error carrying only the status code.

    The response body is discarded by the transport, so the numeric code is
    the only server-side diagnostic recorded -- enough to tell an Azure 5xx
    apart from a local network failure in the manifest and error dialog.
    """
    if status == 200:
        return
    if status in (401, 403):
        raise TTSAuthError(f"Azure Speech authentication failed (HTTP {status})")
    if status == 429:
        raise TTSRateLimitError(f"Azure Speech quota or rate limit reached (HTTP {status})")
    if status == 400:
        raise TTSInvalidRequestError(f"Azure Speech rejected the request (HTTP {status})")
    if 500 <= status <= 599:
        raise TTSUnavailableError(f"Azure Speech server error (HTTP {status})")
    raise TTSProcessError(f"Azure Speech request failed (HTTP {status})")
