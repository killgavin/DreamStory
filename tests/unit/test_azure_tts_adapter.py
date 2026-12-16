from __future__ import annotations

import io
import json
import wave

import pytest

from app.models import TTSProvider, TTSRequest
from app.core.cache import CrossJobCache
from app.tts.errors import TTSAuthError, TTSInvalidRequestError, TTSProcessError, TTSQuotaError, TTSRateLimitError, TTSUnavailableError, TTSValidationError
from app.tts.providers import AzureTTSAdapter, _NoRedirect
from app.tts.service import TTSService


def wav_bytes() -> bytes:
    buffer = io.BytesIO()
    with wave.open(buffer, "wb") as audio:
        audio.setnchannels(1)
        audio.setsampwidth(2)
        audio.setframerate(24_000)
        audio.writeframes(b"\x00\x00" * 2400)
    return buffer.getvalue()


def make_adapter(region, key, transport):
    return AzureTTSAdapter(region, key_provider=lambda: key, transport=transport)


def test_synthesize_uses_only_fixed_regional_speech_host_and_key_header(tmp_path):
    requests = []

    def transport(method, url, headers, body, timeout):
        requests.append((method, url, headers.copy(), body, timeout))
        return 200, wav_bytes()

    adapter = make_adapter("westus2", "fake-api-key", transport)
    request = TTSRequest("小熊 & 星星", provider=TTSProvider.AZURE)
    output = tmp_path / "speech.wav"

    result = adapter.synthesize(request, output)

    method, url, headers, body, timeout = requests[0]
    assert method == "POST"
    assert url == "https://westus2.tts.speech.microsoft.com/cognitiveservices/v1"
    assert headers["Ocp-Apim-Subscription-Key"] == "fake-api-key"
    assert headers["Content-Type"] == "application/ssml+xml"
    assert "fake-api-key" not in body.decode("utf-8")
    assert timeout > 0
    assert result.path == str(output)
    assert output.is_file()
    assert result.cache_key
    assert "fake-api-key" not in repr(adapter)


def test_response_echoing_key_is_rejected_before_writing_output(tmp_path):
    sentinel = "response-key-sentinel"
    adapter = make_adapter("eastus", sentinel, lambda *_args: (200, wav_bytes() + sentinel.encode()))
    target = tmp_path / "unsafe.wav"

    with pytest.raises(TTSValidationError) as exc:
        adapter.synthesize(TTSRequest("story", provider="azure"), target)

    assert sentinel not in str(exc.value)
    assert not target.exists()


def test_cache_identity_is_provider_specific_and_never_contains_key(tmp_path):
    request = TTSRequest("same story", provider="azure")
    first = make_adapter("eastus", "first-secret", lambda *_args: (200, wav_bytes()))
    second = make_adapter("eastus", "second-secret", lambda *_args: (200, wav_bytes()))

    first_result = first.synthesize(request, tmp_path / "first.wav")
    second_result = second.synthesize(request, tmp_path / "second.wav")

    assert first_result.cache_key == second_result.cache_key
    assert "first-secret" not in first_result.cache_key
    assert "second-secret" not in second_result.cache_key


def test_job_cache_separates_mock_and_azure_provider_without_credentials(tmp_path):
    cache = CrossJobCache(tmp_path / "cache", tmp_path / "jobs")
    mock_key = cache.tts_key("same story", voice_id="voice", rate=0.9, provider="mock", parameters={}, version="mock-tts-v1")
    azure_key = cache.tts_key(
        "same story", voice_id="voice", rate=0.9, provider="azure",
        parameters={"region": "eastus", "output_format": "riff-24khz-16bit-mono-pcm"}, version="azure-rest-v1",
    )

    assert mock_key != azure_key
    assert "api_key" not in azure_key


def test_connection_uses_voices_list_without_synthesis_text():
    requests = []

    def transport(method, url, headers, body, timeout):
        requests.append((method, url, headers, body))
        return 200, json.dumps([{"Name": "voice-1"}, {"Name": "voice-2"}]).encode()

    adapter = make_adapter("eastus", "test-key", transport)

    assert adapter.test_connection() == 2
    assert requests == [(
        "GET",
        "https://eastus.tts.speech.microsoft.com/cognitiveservices/voices/list",
        {"Ocp-Apim-Subscription-Key": "test-key", "User-Agent": "DreamStory"},
        None,
    )]


def test_list_voices_returns_only_safe_fields_and_can_be_filtered_to_traditional_chinese():
    payload = json.dumps([
        {"ShortName": "zh-TW-HsiaoChenNeural", "Locale": "zh-TW", "LocalName": "曉臻"},
        {"ShortName": "en-US-AvaNeural", "Locale": "en-US", "LocalName": "Ava"},
        {"ShortName": "malformed"},
    ]).encode()
    adapter = make_adapter("eastus", "test-key", lambda *_args: (200, payload))

    voices = adapter.list_voices()

    assert [(voice.short_name, voice.locale, voice.local_name) for voice in voices] == [
        ("en-US-AvaNeural", "en-US", "Ava"),
        ("zh-TW-HsiaoChenNeural", "zh-TW", "曉臻"),
    ]


def test_auth_failure_is_sanitized_and_never_redirects_injected_transport(tmp_path):
    calls = []

    def transport(method, url, headers, body, timeout):
        calls.append(url)
        return 302, b"redirect payload containing test-key"

    adapter = make_adapter("eastus", "test-key", transport)
    with pytest.raises(TTSProcessError) as exc:
        adapter.synthesize(TTSRequest("story", provider="azure"), tmp_path / "out.wav")
    assert len(calls) == 1
    assert "test-key" not in str(exc.value)
    assert not (tmp_path / "out.wav").exists()


def test_auth_failure_stops_without_replacing_environment_key(tmp_path):
    calls = []

    def transport(method, url, headers, body, timeout):
        calls.append(headers["Ocp-Apim-Subscription-Key"])
        return 401, b"sensitive server payload"

    service = TTSService(make_adapter("eastus", "initial-key", transport))
    with pytest.raises(TTSAuthError) as exc:
        service.synthesize_segment(TTSRequest("story", provider="azure"), tmp_path / "segment.wav")

    assert calls == ["initial-key"]
    assert "initial-key" not in str(exc.value)


def test_missing_region_fails_before_transport_call(tmp_path):
    calls = []
    adapter = make_adapter("bad.region", "test-key", lambda *args: calls.append(args))

    with pytest.raises(TTSValidationError):
        adapter.synthesize(TTSRequest("story", provider="azure"), tmp_path / "out.wav")
    assert not calls


@pytest.mark.parametrize(
    ("status", "error_type"),
    [
        (400, TTSInvalidRequestError),
        (401, TTSAuthError),
        (403, TTSAuthError),
        (429, TTSQuotaError),
        (503, TTSUnavailableError),
    ],
)
def test_http_statuses_map_to_stable_safe_errors(status, error_type, tmp_path):
    adapter = make_adapter("eastus", "status-test-key", lambda *args: (status, b"server body with status-test-key"))

    with pytest.raises(error_type) as exc:
        adapter.synthesize(TTSRequest("story", provider="azure"), tmp_path / f"{status}.wav")

    assert "status-test-key" not in str(exc.value)
    assert "server body" not in str(exc.value)


def test_urllib_redirect_handler_never_accepts_redirects():
    import urllib.request

    handler = _NoRedirect()
    request = urllib.request.Request("https://eastus.tts.speech.microsoft.com/cognitiveservices/v1")

    assert handler.redirect_request(
        request, None, 302, "Found", {}, "https://attacker.example/collect"
    ) is None


def test_azure_rate_limit_uses_existing_three_attempt_limit(tmp_path):
    calls = []

    def transport(*_args):
        calls.append(True)
        return 429, b"throttled"

    service = TTSService(
        make_adapter("eastus", "test-key", transport),
        sleep=lambda _delay: None,
        retry_delay=lambda _attempt: 0,
    )
    with pytest.raises(TTSRateLimitError):
        service.synthesize_segment(TTSRequest("story", provider="azure"), tmp_path / "segment.wav")

    assert len(calls) == 3
    assert TTSRateLimitError.error_code == TTSQuotaError.error_code


@pytest.mark.parametrize(
    ("status", "detail"),
    [
        (400, "Azure Speech rejected the request (HTTP 400)"),
        (401, "Azure Speech authentication failed (HTTP 401)"),
        (403, "Azure Speech authentication failed (HTTP 403)"),
        (429, "Azure Speech quota or rate limit reached (HTTP 429)"),
        (500, "Azure Speech server error (HTTP 500)"),
        (503, "Azure Speech server error (HTTP 503)"),
    ],
)
def test_http_status_detail_carries_status_code_without_body_or_key(status, detail, tmp_path):
    adapter = make_adapter(
        "eastus", "detail-test-key", lambda *args: (status, b"server body with detail-test-key")
    )

    with pytest.raises(Exception) as exc:
        adapter.synthesize(TTSRequest("story", provider="azure"), tmp_path / f"{status}.wav")

    assert exc.value.detail == detail
    assert "detail-test-key" not in exc.value.detail
    assert "server body" not in exc.value.detail


@pytest.mark.parametrize(
    ("failure", "category"),
    [
        (TimeoutError("timed out reaching host with detail-test-key"), "timeout"),
        (__import__("socket").gaierror(-2, "Name or service not known detail-test-key"), "dns"),
        (ConnectionRefusedError(111, "Connection refused detail-test-key"), "connection"),
        (ConnectionResetError(104, "Connection reset detail-test-key"), "connection"),
        (__import__("ssl").SSLError("certificate verify failed detail-test-key"), "ssl"),
        (OSError("generic socket failure detail-test-key"), "network"),
    ],
)
def test_network_failures_are_categorized_without_exception_text(failure, category, tmp_path):
    import urllib.error

    def transport(*_args):
        raise urllib.error.URLError(failure)

    adapter = make_adapter("eastus", "detail-test-key", transport)
    with pytest.raises(TTSUnavailableError) as exc:
        adapter.synthesize(TTSRequest("story", provider="azure"), tmp_path / "out.wav")

    assert exc.value.error_code == "TTS_UNAVAILABLE"
    assert exc.value.retryable is True
    assert exc.value.detail == f"Azure Speech network error ({category})"
    assert "detail-test-key" not in exc.value.detail
    assert "detail-test-key" not in str(exc.value)


def test_transport_classified_error_passes_through_unrewritten(tmp_path):
    def transport(*_args):
        raise TTSUnavailableError("Azure Speech network error (dns)")

    adapter = make_adapter("eastus", "detail-test-key", transport)
    with pytest.raises(TTSUnavailableError) as exc:
        adapter.synthesize(TTSRequest("story", provider="azure"), tmp_path / "out.wav")

    assert exc.value.detail == "Azure Speech network error (dns)"
