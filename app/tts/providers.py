"""Offline Mock and explicit Azure Speech REST adapter interface."""

from __future__ import annotations

import base64
import binascii
import hashlib
import json
import math
import re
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
from app.voice_samples.data import (  # noqa: F401  (re-exported)
    AZURE_SAMPLE_VOICES,
    GEMINI_VOICES,
    GEMINI_VOICE_DESCRIPTIONS,
)
from app.tts.errors import (
    TTSError,
    TTSAuthError,
    TTSInvalidRequestError,
    TTSProcessError,
    TTSQuotaError,
    TTSRateLimitError,
    TTSUnavailableError,
    TTSUnsupportedError,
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

# Gemini 3.8 Flash TTS (specs/42). Whole-story synthesis can take minutes,
# so the HTTP budget is larger than Azure's per-500-char-chunk allowance.
GEMINI_MODEL = "gemini-3.8-flash-tts"
GEMINI_HTTP_TIMEOUT_SEC = 300.0
#: One Gemini call carries the whole story when it fits; longer stories are
#: split only at paragraph (segment) boundaries into groups of at most this
#: many characters (input limit is 8,192 tokens; 6,000 chars stays clear).
GEMINI_MAX_GROUP_CHARS = 6000
#: Fixed short style, reused verbatim for every call (official guidance:
#: long persona text is the main voice-drift cause). Versioned so a style
#: change can never reuse audio synthesized with the previous wording.
GEMINI_STYLE_VERSION = "gemini-style-v1"
GEMINI_STYLE = (
    "臺灣華語，溫暖柔和的睡前故事朗讀：咬字輕、詞組連讀、不逐字朗誦，"
    "語速舒緩，結尾漸漸安靜。"
)
#: Read-only model-list endpoint used to verify a Gemini API key without
#: synthesizing audio (no generation, so no paid TTS call).
GEMINI_MODELS_ENDPOINT = "https://generativelanguage.googleapis.com/v1beta/models"
GEMINI_OVERRIDES_BLOCKED_MESSAGE = (
    "Gemini 不支援發音校正（pronunciation overrides），已停止且未送出 "
    "Gemini 請求；請改用 Azure，或停用發音校正後再試。"
)
#: Azure voice IDs are locale-prefixed and Neural-suffixed (including
#: Dragon HD variants such as ``...:DragonHDLatestNeural``). This only
#: classifies legacy manifest voices; a configured Gemini extension ID
#: that happens to match is still honored via exact configuration match.
_AZURE_VOICE_ID_RE = re.compile(r"^[a-z]{2,3}-[A-Z]{2}-.+Neural$")


def is_azure_voice_id(voice_id: str | None) -> bool:
    """Return whether an ID has the canonical Azure Speech voice shape."""
    return bool(_AZURE_VOICE_ID_RE.match((voice_id or "").strip()))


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
    if request.provider is TTSProvider.AZURE and "Multilingual" in request.voice_id:
        # Multilingual voices synthesize under <lang xml:lang="zh-TW">;
        # part of audio identity so pre-lang cached audio is never reused.
        payload["azure_lang"] = "zh-TW"
    if request.provider is TTSProvider.GEMINI:
        # Model + style version are part of Gemini audio identity; legacy
        # mock/Azure keys stay byte-for-byte identical without them.
        payload["gemini_model"] = GEMINI_MODEL
        payload["gemini_style_version"] = GEMINI_STYLE_VERSION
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
            # Declared length must match actual data: a truncated body
            # (valid base64, header intact) must not pass as playable.
            actual = source.readframes(frames)
            if len(actual) != frames * channels * width:
                raise TTSValidationError("TTS adapter returned truncated PCM WAV data")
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
    # Multilingual voices default to their primary locale (en-US);
    # <lang xml:lang="zh-TW"> makes them speak Taiwan-accent Mandarin.
    # Order matches the sample generation: voice > lang > prosody.
    # Plain zh-TW voices need no lang wrapper.
    text_parent = (
        SubElement(voice, "lang", {"xml:lang": "zh-TW"})
        if "Multilingual" in request.voice_id
        else voice
    )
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
        prosody = SubElement(text_parent, "prosody", {"rate": f"{rate_percent:+d}%", "pitch": pitch})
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
        prosody = SubElement(text_parent, "prosody", attrs)
        _fill_prosody_text(prosody, request.text[start:end], start, active)
        if pause_ms and end < len(request.text):
            SubElement(text_parent, "break", {"time": f"{pause_ms}ms"})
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



def build_gemini_payload(request: TTSRequest) -> dict:
    """Build the generateContent body; performs no I/O.

    Shape follows the official Gemini TTS REST documentation: verbatim text
    plus turn-level ``speech_metadata.style``, voice in
    ``speechConfig.voiceConfig.voice``, unary WAV returned as base64
    ``inlineData``. The same fixed style string is reused for every call.
    """
    if request.provider is not TTSProvider.GEMINI:
        raise TTSValidationError("Gemini payload requires provider=gemini")
    return {
        "contents": [
            {
                "role": "user",
                "parts": [
                    {
                        "text": request.text,
                        "speech_metadata": {"style": GEMINI_STYLE},
                    }
                ],
            }
        ],
        "generationConfig": {
            "responseModalities": ["AUDIO"],
            "speechConfig": {"voiceConfig": {"voice": request.voice_id}},
        },
    }


class GeminiTTSAdapter:
    """Explicit requests to the fixed Gemini generateContent endpoint.

    Standard-library urllib only (no new package; Google is a US company,
    so the non-red supply-chain rule holds). The transport is injectable
    and tests mock it -- no test may call the paid API. The API key travels
    only in the ``x-goog-api-key`` header and never appears in errors,
    cache keys, manifests or logs.
    """

    ENDPOINT = (
        "https://generativelanguage.googleapis.com/v1beta/models/"
        f"{GEMINI_MODEL}:generateContent"
    )

    def __init__(
        self,
        *,
        key_provider: Callable[[], str | None] | None = None,
        transport: Callable[[str, str, dict[str, str], bytes | None, float], tuple[int, bytes]] | None = None,
        timeout_sec: float = GEMINI_HTTP_TIMEOUT_SEC,
    ) -> None:
        self._key_provider = key_provider or (lambda: None)
        self._transport = transport or _gemini_https_transport
        self.timeout_sec = timeout_sec

    def __repr__(self) -> str:
        return f"GeminiTTSAdapter(model={GEMINI_MODEL!r}, api_key=<redacted>)"

    def synthesize(self, request: TTSRequest, output_path: Path) -> TTSResult:
        if request.provider is not TTSProvider.GEMINI:
            raise TTSValidationError("GeminiTTSAdapter requires provider=gemini")
        if request.output_format.lower() != "wav":
            raise TTSValidationError("GeminiTTSAdapter only writes WAV")
        if any(item.active for item in request.pronunciation_overrides):
            # Gemini has no phoneme markup; never silently drop a confirmed
            # reading (specs/42 option A).
            raise TTSUnsupportedError(GEMINI_OVERRIDES_BLOCKED_MESSAGE)
        api_key = self._get_key()
        body = json.dumps(build_gemini_payload(request), ensure_ascii=False).encode("utf-8")
        headers = {
            "x-goog-api-key": api_key,
            "Content-Type": "application/json",
            "User-Agent": "DreamStory",
        }
        status, payload = self._request(headers, body)
        _raise_for_gemini_status(status)
        wav_bytes = _decode_gemini_wav(payload, api_key)
        target = Path(output_path)
        target.parent.mkdir(parents=True, exist_ok=True)
        staged = target.with_name(f".{target.name}.gemini.tmp")
        try:
            staged.write_bytes(wav_bytes)
            duration = _validate_wav(staged)
            staged.replace(target)
        except OSError:
            staged.unlink(missing_ok=True)
            raise TTSProcessError("Gemini TTS output could not be written") from None
        except TTSValidationError:
            staged.unlink(missing_ok=True)
            raise
        return TTSResult(str(target), duration, tts_cache_key(request, "gemini-rest-v1"))

    def _get_key(self) -> str:
        try:
            key = self._key_provider()
        except Exception:
            raise TTSAuthError("Gemini API credential is unavailable") from None
        if (
            not isinstance(key, str)
            or not key.strip()
            or any(ord(character) < 32 or ord(character) == 127 for character in key)
        ):
            raise TTSAuthError("Gemini API credential is unavailable")
        return key.strip()

    def _request(
        self, headers: dict[str, str], body: bytes
    ) -> tuple[int, bytes]:
        try:
            status, payload = self._transport(
                "POST", self.ENDPOINT, headers, body, self.timeout_sec
            )
        except TTSError:
            raise
        except (urllib.error.URLError, TimeoutError, OSError) as exc:
            raise TTSUnavailableError(
                f"Gemini TTS network error ({network_error_category(exc)})"
            ) from None
        except Exception:
            raise TTSUnavailableError("Gemini TTS network error (unknown)") from None
        return int(status), bytes(payload)


def _decode_gemini_wav(payload: bytes, api_key: str) -> bytes:
    """Extract base64 WAV from candidates[0].content.parts[].inlineData.

    Only fixed error strings leave this function; the response body (which
    could echo request data) is never recorded or shown.
    """
    if api_key.encode("utf-8") in payload:
        raise TTSValidationError("Gemini TTS response contained credential data")
    try:
        document = json.loads(payload.decode("utf-8"))
        candidate = document["candidates"][0]
        finish = candidate.get("finishReason")
        if finish not in (None, "STOP"):
            raise ValueError("non-normal finish")
        parts = candidate["content"]["parts"]
        inline = next(
            part["inlineData"]
            for part in parts
            if isinstance(part, dict)
            and isinstance(part.get("inlineData"), dict)
            and isinstance(part["inlineData"].get("data"), str)
        )
        mime = str(inline.get("mimeType", "")).split(";")[0].strip().lower()
        if mime not in {"audio/wav", "audio/x-wav", "audio/wave"}:
            raise ValueError("unexpected mime")
        decoded = base64.b64decode(inline["data"], validate=True)
        if not decoded:
            raise ValueError("empty audio")
        return decoded
    except (UnicodeDecodeError, json.JSONDecodeError, KeyError, IndexError,
            TypeError, StopIteration, binascii.Error, ValueError):
        raise TTSValidationError(
            "Gemini TTS returned an invalid audio response"
        ) from None


def _gemini_https_transport(
    method: str, url: str, headers: dict[str, str], body: bytes | None, timeout: float
) -> tuple[int, bytes]:
    if url not in {GeminiTTSAdapter.ENDPOINT, GEMINI_MODELS_ENDPOINT}:
        raise TTSValidationError("Gemini TTS endpoint is invalid")
    request = urllib.request.Request(url, data=body, headers=headers, method=method)
    opener = urllib.request.build_opener(_NoRedirect())
    try:
        with opener.open(request, timeout=timeout) as response:
            return response.status, response.read()
    except urllib.error.HTTPError as exc:
        # Discard the body: provider error payloads must never cross this boundary.
        return exc.code, b""
    except (urllib.error.URLError, TimeoutError, OSError) as exc:
        raise TTSUnavailableError(
            f"Gemini TTS network error ({network_error_category(exc)})"
        ) from None


def _raise_for_gemini_status(status: int) -> None:
    """Map a Gemini HTTP status to a stable error carrying only the code.

    429 is a non-retryable quota error (unlike Azure throttling): Gemini is
    a paid API, so automatic retries must not risk duplicate billing. Network
    failures, timeouts and 5xx may already have billed, so the service
    layer never auto-retries Gemini; manual re-synthesis re-confirms.
    """
    if status == 200:
        return
    if status in (401, 403):
        raise TTSAuthError(f"Gemini TTS authentication failed (HTTP {status})")
    if status == 429:
        raise TTSQuotaError(f"Gemini TTS quota or rate limit reached (HTTP {status})")
    if status == 400:
        raise TTSInvalidRequestError(f"Gemini TTS rejected the request (HTTP {status})")
    if 500 <= status <= 599:
        raise TTSUnavailableError(f"Gemini TTS server error (HTTP {status})")
    raise TTSProcessError(f"Gemini TTS request failed (HTTP {status})")

def verify_gemini_api_key(
    api_key: str,
    *,
    transport: Callable[[str, str, dict[str, str], bytes | None, float], tuple[int, bytes]] | None = None,
    timeout_sec: float = 30.0,
) -> bool:
    """Verify a Gemini key via the read-only model list; never synthesizes.

    Returns True when the TTS model is listed for this key, False when the
    key authenticated but the model is not listed. Raises TTSError with a
    fixed safe detail (status/category only) on auth/network/server
    failure. The key travels only in the header and never appears in
    errors or return values.
    """
    key = api_key.strip() if isinstance(api_key, str) else ""
    if not key or any(ord(c) < 32 or ord(c) == 127 for c in key):
        raise TTSAuthError("Gemini API credential is unavailable")
    send = transport or _gemini_https_transport
    headers = {"x-goog-api-key": key, "User-Agent": "DreamStory"}
    try:
        status, payload = send("GET", GEMINI_MODELS_ENDPOINT, headers, None, timeout_sec)
    except TTSError:
        raise
    except (urllib.error.URLError, TimeoutError, OSError) as exc:
        raise TTSUnavailableError(
            f"Gemini TTS network error ({network_error_category(exc)})"
        ) from None
    except Exception:
        raise TTSUnavailableError("Gemini TTS network error (unknown)") from None
    _raise_for_gemini_status(int(status))
    if key.encode("utf-8") in payload:
        raise TTSValidationError("Gemini TTS response contained credential data")
    try:
        document = json.loads(payload.decode("utf-8"))
        names = {
            str(item.get("name", ""))
            for item in document.get("models", [])
            if isinstance(item, dict)
        }
    except (UnicodeDecodeError, json.JSONDecodeError, AttributeError, TypeError):
        raise TTSValidationError("Gemini TTS returned an invalid model list") from None
    return f"models/{GEMINI_MODEL}" in names or GEMINI_MODEL in names
