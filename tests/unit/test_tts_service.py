from __future__ import annotations

import time

import pytest

from app.models import PronunciationOverride, TTSRequest, TTSResult
from app.tts.errors import TTSAuthError, TTSTimeoutError
from app.tts.providers import MockTTSAdapter
from app.tts.service import DEFAULT_SEGMENT_TIMEOUT_SEC, TTSService, classify_provider_error


class FlakyAdapter:
    def __init__(self, failures: int):
        self.failures = failures
        self.calls = 0
        self.success = MockTTSAdapter(duration_sec=0.05)

    def synthesize(self, request, output_path):
        self.calls += 1
        if self.calls <= self.failures:
            raise ConnectionError("offline transient")
        return self.success.synthesize(request, output_path)


class SlowAdapter:
    def synthesize(self, request, output_path):
        time.sleep(0.15)
        return TTSResult(str(output_path), 1.0, "key")


def test_default_timeout_is_90_seconds():
    assert DEFAULT_SEGMENT_TIMEOUT_SEC == 90.0
    assert TTSService(MockTTSAdapter()).timeout_sec == 90.0


def test_transient_error_retries_up_to_three_total_attempts(tmp_path):
    adapter = FlakyAdapter(failures=2)
    service = TTSService(adapter, retry_delay=lambda _: 0, sleep=lambda _: None)

    result = service.synthesize_segment(TTSRequest("故事"), tmp_path / "segment.wav")

    assert adapter.calls == 3
    assert result.path == str(tmp_path / "segment.wav")
    assert (tmp_path / "segment.wav").is_file()


def test_service_forwards_pronunciation_overrides_to_adapter(tmp_path):
    override = PronunciationOverride(
        start=0,
        end=2,
        matched_text="小熊",
        reading_bopomofo="ㄒㄧㄠˇ ㄒㄩㄥˊ",
        source_text_sha256="b" * 64,
    )
    request = TTSRequest("小熊", pronunciation_overrides=(override,))

    class RecordingAdapter:
        received = None

        def synthesize(self, received, output_path):
            self.received = received
            return MockTTSAdapter(duration_sec=0.05).synthesize(received, output_path)

    adapter = RecordingAdapter()

    TTSService(adapter).synthesize_segment(request, tmp_path / "pronunciation.wav")

    assert adapter.received is request
    assert adapter.received.pronunciation_overrides == (override,)


def test_non_retryable_auth_error_stops_after_one_attempt(tmp_path):
    class AuthAdapter:
        calls = 0

        def synthesize(self, request, output_path):
            self.calls += 1
            error = RuntimeError("secret-free auth failure")
            error.status_code = 401
            raise error

    adapter = AuthAdapter()
    with pytest.raises(TTSAuthError):
        TTSService(adapter, retry_delay=lambda _: 0, sleep=lambda _: None).synthesize_segment(
            TTSRequest("故事"), tmp_path / "segment.wav"
        )
    assert adapter.calls == 1


def test_segment_timeout_is_classified_and_existing_segment_survives(tmp_path):
    output = tmp_path / "segment.wav"
    output.write_bytes(b"previous artifact")

    with pytest.raises(TTSTimeoutError) as exc:
        TTSService(SlowAdapter(), timeout_sec=0.02, max_attempts=1).synthesize_segment(TTSRequest("故事"), output)

    assert exc.value.error_code == "TTS_TIMEOUT"
    assert output.read_bytes() == b"previous artifact"


@pytest.mark.parametrize(
    ("status", "expected"),
    [(401, "TTS_AUTH_ERROR"), (403, "TTS_AUTH_ERROR"), (429, "TTS_QUOTA_ERROR"), (400, "TTS_INVALID_REQUEST")],
)
def test_provider_error_classification(status, expected):
    error = RuntimeError("provider error")
    error.status_code = status
    assert classify_provider_error(error).error_code == expected
