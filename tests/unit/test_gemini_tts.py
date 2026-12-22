"""Gemini 3.8 Flash TTS minimal integration (specs/42); all transport mocked."""

from __future__ import annotations

import base64
import hashlib
import io
import json
import wave
from dataclasses import replace
from pathlib import Path

import pytest

from app.audio.processor import AudioOutput
from app.config.paths import DreamStoryPaths
from app.config.settings import AppSettings, SettingsError
from app.gui.job_runner import JobRunner
from app.llm.adapter import LLMGenerationService
from app.llm.fake import FakeLLMAdapter
from app.models import (
    JobRequest,
    JobState,
    ProcessingMode,
    PronunciationOverride,
    SourceType,
    TTSProvider,
    TTSRequest,
)
from app.tts.chunking import estimate_gemini_calls, gemini_groups
from app.tts.errors import (
    TTSAuthError,
    TTSInvalidRequestError,
    TTSQuotaError,
    TTSUnavailableError,
    TTSUnsupportedError,
    TTSValidationError,
)
from app.tts.providers import (
    GEMINI_MODEL,
    GEMINI_STYLE,
    GeminiTTSAdapter,
    build_gemini_payload,
    tts_cache_key,
    verify_gemini_api_key,
)
from app.story.text_format import split_paragraphs
from app.tts.service import TTSService

FAKE_KEY = "fake-gemini-key-sentinel"


def wav_bytes() -> bytes:
    buffer = io.BytesIO()
    with wave.open(buffer, "wb") as audio:
        audio.setnchannels(1)
        audio.setsampwidth(2)
        audio.setframerate(24_000)
        audio.writeframes(b"\x00\x00" * 2400)
    return buffer.getvalue()


def gemini_response() -> bytes:
    return json.dumps(
        {
            "candidates": [
                {
                    "content": {
                        "parts": [
                            {
                                "inlineData": {
                                    "mimeType": "audio/wav",
                                    "data": base64.b64encode(wav_bytes()).decode(),
                                }
                            }
                        ]
                    }
                }
            ]
        }
    ).encode()


def make_adapter(transport, key=FAKE_KEY):
    return GeminiTTSAdapter(key_provider=lambda: key, transport=transport)


def test_payload_shape_fixed_style_and_voice():
    request = TTSRequest(
        "小熊看星星。\n\n晚安。", voice_id="Achernar", provider=TTSProvider.GEMINI
    )
    payload = build_gemini_payload(request)
    part = payload["contents"][0]["parts"][0]
    assert part["text"] == request.text
    assert part["speech_metadata"]["style"] == GEMINI_STYLE
    assert payload["generationConfig"]["responseModalities"] == ["AUDIO"]
    assert payload["generationConfig"]["speechConfig"]["voiceConfig"]["voice"] == "Achernar"


def test_synthesize_uses_fixed_endpoint_key_header_and_decodes_wav(tmp_path):
    requests = []

    def transport(method, url, headers, body, timeout):
        requests.append((method, url, headers.copy(), body, timeout))
        return 200, gemini_response()

    adapter = make_adapter(transport)
    output = tmp_path / "speech.wav"
    result = adapter.synthesize(
        TTSRequest("整篇故事。", voice_id="Despina", provider="gemini"), output
    )
    method, url, headers, body, _timeout = requests[0]
    assert method == "POST"
    assert url == (
        "https://generativelanguage.googleapis.com/v1beta/models/"
        f"{GEMINI_MODEL}:generateContent"
    )
    assert headers["x-goog-api-key"] == FAKE_KEY
    assert FAKE_KEY not in body.decode("utf-8")
    assert json.loads(body)["generationConfig"]["speechConfig"]["voiceConfig"]["voice"] == "Despina"
    assert output.read_bytes() == wav_bytes()
    assert result.duration_sec == pytest.approx(0.1)
    assert FAKE_KEY not in repr(adapter)
    assert FAKE_KEY not in result.cache_key


@pytest.mark.parametrize(
    ("status", "error_type"),
    [
        (401, TTSAuthError),
        (403, TTSAuthError),
        (429, TTSQuotaError),
        (400, TTSInvalidRequestError),
        (503, TTSUnavailableError),
    ],
)
def test_http_statuses_map_to_safe_errors(status, error_type, tmp_path):
    adapter = make_adapter(lambda *_args: (status, b"raw-provider-body"))
    with pytest.raises(error_type) as exc:
        adapter.synthesize(
            TTSRequest("故事。", voice_id="Achernar", provider="gemini"),
            tmp_path / "x.wav",
        )
    assert f"HTTP {status}" in exc.value.detail
    assert "raw-provider-body" not in exc.value.detail
    assert FAKE_KEY not in exc.value.detail
    # Paid API: quota/auth/invalid must not auto-retry and re-bill.
    if status != 503:
        assert exc.value.retryable is False


def test_invalid_response_and_key_echo_are_rejected_safely(tmp_path):
    adapter = make_adapter(lambda *_args: (200, b'{"candidates": []}'))
    with pytest.raises(TTSValidationError) as exc:
        adapter.synthesize(
            TTSRequest("故事。", voice_id="Achernar", provider="gemini"),
            tmp_path / "x.wav",
        )
    assert "candidates" not in exc.value.detail

    echo = make_adapter(lambda *_args: (200, gemini_response() + FAKE_KEY.encode()))
    with pytest.raises(TTSValidationError):
        echo.synthesize(
            TTSRequest("故事。", voice_id="Achernar", provider="gemini"),
            tmp_path / "y.wav",
        )


def test_missing_key_fails_before_transport(tmp_path):
    calls = []
    adapter = make_adapter(lambda *args: calls.append(args), key=None)
    with pytest.raises(TTSAuthError):
        adapter.synthesize(
            TTSRequest("故事。", voice_id="Achernar", provider="gemini"),
            tmp_path / "x.wav",
        )
    assert calls == []


def test_active_overrides_block_gemini_without_calling_transport(tmp_path):
    calls = []
    adapter = make_adapter(lambda *args: calls.append(args) or (200, gemini_response()))
    text = "銀行在河邊。"
    override = PronunciationOverride(
        start=0,
        end=2,
        matched_text="銀行",
        reading_bopomofo="ㄧㄣˊ ㄏㄤˊ",
        source_text_sha256=hashlib.sha256(text.encode()).hexdigest(),
        active=True,
    )
    request = TTSRequest(
        text,
        voice_id="Achernar",
        provider="gemini",
        pronunciation_overrides=(override,),
    )
    with pytest.raises(TTSUnsupportedError) as exc:
        adapter.synthesize(request, tmp_path / "x.wav")
    assert "改用 Azure" in exc.value.detail
    assert calls == []


def test_service_never_chunks_gemini_into_small_pieces(tmp_path):
    calls = []

    def transport(_method, _url, _headers, body, _timeout):
        calls.append(json.loads(body)["contents"][0]["parts"][0]["text"])
        return 200, gemini_response()

    service = TTSService(make_adapter(transport), sleep=lambda _s: None)
    long_text = "山" * 3000 + "。"
    service.synthesize_segment(
        TTSRequest(long_text, voice_id="Achernar", provider="gemini"),
        tmp_path / "long.wav",
    )
    assert calls == [long_text]


def test_cache_key_isolates_provider_voice_and_style_identity():
    gemini = TTSRequest("同一篇。", voice_id="Achernar", provider="gemini")
    other_voice = replace(gemini, voice_id="Despina")
    azure = TTSRequest("同一篇。", voice_id="Achernar", provider="azure")
    assert tts_cache_key(gemini) != tts_cache_key(other_voice)
    assert tts_cache_key(gemini) != tts_cache_key(azure)


def test_grouping_whole_story_then_paragraph_boundaries():
    assert [g.text for g in gemini_groups(["甲。", "乙。"])] == ["甲。\n\n乙。"]
    groups = gemini_groups(["山" * 4000, "水" * 4000, "星" * 100])
    assert [g.segment_indices for g in groups] == [(0,), (1, 2)]
    oversize = gemini_groups(["句。" * 4000])  # 8,000 chars, one segment
    assert len(oversize) == 2
    assert all(len(g.text) <= 6000 for g in oversize)
    assert estimate_gemini_calls("甲。\n\n乙。") == 1


def test_settings_defaults_and_legacy_compatibility():
    settings = AppSettings()
    assert settings.tts.provider == "azure"  # default unchanged
    assert settings.tts.gemini_voice_id == "Achernar"
    assert settings.tts.gemini_api_key_env_var == "GEMINI_API_KEY"

    legacy = AppSettings().to_dict()
    del legacy["tts"]["gemini_voice_id"]
    del legacy["tts"]["gemini_api_key_env_var"]
    legacy["tts"]["provider"] = "azure"
    legacy["tts"]["voice_id"] = "zh-TW-YunJheNeural"
    loaded = AppSettings.from_dict(legacy)
    assert loaded.tts.provider == "azure"
    assert loaded.tts.voice_id == "zh-TW-YunJheNeural"
    assert loaded.tts.gemini_voice_id == "Achernar"

    gemini = AppSettings.from_dict(
        {**AppSettings().to_dict(), "tts": {**AppSettings().to_dict()["tts"], "provider": "gemini"}}
    )
    assert gemini.tts.provider == "gemini"
    # The key itself must never be stored in settings.json.
    poisoned = AppSettings().to_dict()
    poisoned["tts"]["gemini_api_key"] = FAKE_KEY
    with pytest.raises(SettingsError):
        AppSettings.from_dict(poisoned)
    with pytest.raises(SettingsError):
        replace(settings.tts, gemini_api_key_env_var="not a name!")


def make_gemini_runner(tmp_path: Path, calls: list) -> JobRunner:
    output = tmp_path / "audio"
    paths = DreamStoryPaths(
        local_root=tmp_path / "state",
        jobs_dir=tmp_path / "state" / "data" / "jobs",
        story_cache_dir=tmp_path / "state" / "data" / "cache" / "story",
        tts_cache_dir=tmp_path / "state" / "data" / "cache" / "tts",
        default_output_dir=output,
    )
    settings = replace(
        AppSettings(),
        tts=replace(AppSettings().tts, provider="gemini"),
        audio=replace(AppSettings().audio, background_music_enabled=False),
        output_dir=str(output),
    )

    class StubAudioProcessor:
        def __init__(self):
            self.calls = []
        def process_segments(self, segments, output_path, **_kwargs):
            segments = list(segments)
            self.calls.append((segments, _kwargs))
            assert len(segments) >= 1
            target = Path(output_path)
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(b"mp3:gemini")
            return AudioOutput(str(target), 1.0)

    def transport(_method, _url, headers, body, _timeout):
        calls.append((headers.get("x-goog-api-key"), json.loads(body)))
        return 200, gemini_response()

    return JobRunner(
        paths,
        settings,
        story_service=LLMGenerationService(FakeLLMAdapter()),
        audio_processor=StubAudioProcessor(),
        gemini_transport=transport,
    )


def test_runner_whole_story_one_call_and_cache_hit_on_repress(tmp_path):
    calls: list = []
    runner = make_gemini_runner(tmp_path, calls)
    draft = runner.generate_draft(
        JobRequest(SourceType.PROMPT, ProcessingMode.GENERATE, "星光小徑")
    )
    text = runner.get_draft_text(draft.job_id)
    outcome = runner.synthesize_draft(
        draft.job_id, text, voice_id="zh-TW-YunJheNeural", rate=0.8,
        gemini_key_provider=lambda: FAKE_KEY, gemini_authorized_calls=1,
    )
    assert outcome.state is JobState.COMPLETED
    assert len(calls) == 1  # whole story, never 500-char chunks
    key, payload = calls[0]
    assert key == FAKE_KEY
    sent_text = payload["contents"][0]["parts"][0]["text"]
    assert sent_text == text
    # Azure UI voice does not leak into the Gemini request.
    assert payload["generationConfig"]["speechConfig"]["voiceConfig"]["voice"] == "Achernar"
    manifest = runner.jobs.load(outcome.job_id)
    assert manifest.tts_provider == "gemini"
    assert manifest.tts_region is None
    assert all(record.cache_key for record in manifest.segments)

    again = runner.synthesize_draft(
        outcome.job_id, text, voice_id="zh-TW-YunJheNeural", rate=0.8,
        gemini_key_provider=lambda: FAKE_KEY,
    )
    assert again.state is JobState.COMPLETED
    assert len(calls) == 1  # cross-job cache hit: no second paid call


def test_runner_blocks_active_overrides_before_any_call(tmp_path):
    calls: list = []
    runner = make_gemini_runner(tmp_path, calls)
    draft = runner.generate_draft(
        JobRequest(SourceType.PROMPT, ProcessingMode.GENERATE, "星光小徑")
    )
    text = runner.get_draft_text(draft.job_id)
    manifest = runner.jobs.load(draft.job_id)
    override = PronunciationOverride(
        start=0,
        end=1,
        matched_text=text[0],
        reading_bopomofo="ㄒㄧㄥ",
        source_text_sha256=hashlib.sha256(text.encode()).hexdigest(),
        active=True,
    )
    runner.save_pronunciation_override(draft.job_id, override)
    assert manifest.job_id == draft.job_id
    with pytest.raises(TTSUnsupportedError) as exc:
        runner.synthesize_draft(
            draft.job_id, text, gemini_key_provider=lambda: FAKE_KEY
        )
    assert "改用 Azure" in exc.value.detail
    assert calls == []


def test_preview_requires_paid_confirmation_and_blocks_overrides(tmp_path):
    calls: list = []
    runner = make_gemini_runner(tmp_path, calls)
    draft = runner.generate_draft(
        JobRequest(SourceType.PROMPT, ProcessingMode.GENERATE, "星光小徑")
    )
    with pytest.raises(ValueError, match="paid-API confirmation"):
        runner.preview_pronunciation(
            draft.job_id, 0, 5, gemini_key_provider=lambda: FAKE_KEY
        )
    assert calls == []
    path = runner.preview_pronunciation(
        draft.job_id, 0, 5,
        gemini_key_provider=lambda: FAKE_KEY,
        gemini_cost_verified=True,
    )
    assert path.is_file()
    assert len(calls) == 1


def test_fee_confirmation_dialog_is_fail_closed(monkeypatch):
    from app.gui import main_window as mw

    window = object.__new__(mw.MainWindow)
    window.root = None
    window.settings = AppSettings()
    messages: list[str] = []

    class FakeStatus:
        def set(self, value):
            messages.append(value)

    window.status_var = FakeStatus()

    class FakeCredentials:
        def resolve(self):
            return object()

        def begin_operation(self, _resolved):  # pragma: no cover
            raise AssertionError("must not begin without confirmation/key")

    window.gemini_credentials = FakeCredentials()
    seen: dict = {}

    def deny(title, message, parent=None, default=None):
        seen.update(title=title, message=message, default=default)
        return False

    monkeypatch.setattr(mw.messagebox, "askyesno", deny)
    assert window._prepare_gemini_operation(2) is False
    assert "付費 API" in seen["message"]
    assert "Cloud 抵免額" in seen["message"]
    assert "實際待呼叫 2 次" in seen["message"]
    assert "本次 Gemini 聲線：「Achernar」" in seen["message"]
    assert seen["default"] == "no"

    # A history fallback is authorized explicitly: the confirmation
    # names both the unusable history voice and the fallback voice.
    assert window._prepare_gemini_operation(
        1, voice_id="Despina", fallback_from="zh-TW-YunJheNeural"
    ) is False
    assert "歷史聲線「zh-TW-YunJheNeural」無法沿用於 Gemini" in seen["message"]
    assert "本次改用「Despina」" in seen["message"]

    # No key: fail closed before any confirmation dialog.
    window.gemini_credentials.resolve = lambda: None
    monkeypatch.setattr(mw.messagebox, "askyesno",
                        lambda *a, **k: (_ for _ in ()).throw(AssertionError("dialog before key check")))
    assert window._prepare_gemini_operation(1) is False
    assert any("GEMINI_API_KEY" in message for message in messages)
    # Pure cache hit: no dialog, no key needed.
    assert window._prepare_gemini_operation(0) is True


@pytest.mark.parametrize("transport_result", [(503, b""), (429, b"")])
def test_service_never_auto_retries_gemini(tmp_path, transport_result):
    calls = []
    def transport(*args):
        calls.append(args)
        return transport_result
    service = TTSService(make_adapter(transport), sleep=lambda _s: None)
    with pytest.raises(Exception):
        service.synthesize_segment(
            TTSRequest("故事。", voice_id="Achernar", provider="gemini"),
            tmp_path / "x.wav")
    assert len(calls) == 1


def test_service_timeout_never_auto_retries_gemini(tmp_path):
    calls = []
    def transport(*args):
        calls.append(args)
        raise TimeoutError("slow")
    service = TTSService(make_adapter(transport), sleep=lambda _s: None)
    with pytest.raises(Exception):
        service.synthesize_segment(
            TTSRequest("故事。", voice_id="Achernar", provider="gemini"),
            tmp_path / "x.wav")
    assert len(calls) == 1


def _response(mime="audio/wav", finish="STOP", data=None):
    return json.dumps({"candidates": [{"finishReason": finish, "content": {"parts": [
        {"inlineData": {"mimeType": mime,
                        "data": base64.b64encode(wav_bytes()).decode() if data is None else data}}]}}]}).encode()


@pytest.mark.parametrize("payload", [
    _response(mime="audio/L16"), _response(mime=""), _response(finish="MAX_TOKENS"),
    _response(data=""), _response(data="!!!not-base64!!!"),
])
def test_unexpected_mime_finish_or_empty_audio_rejected(tmp_path, payload):
    adapter = make_adapter(lambda *_a: (200, payload))
    existing = tmp_path / "keep.wav"
    existing.write_bytes(b"previous-playable")
    with pytest.raises(TTSValidationError):
        adapter.synthesize(
            TTSRequest("故事。", voice_id="Achernar", provider="gemini"), existing)
    assert existing.read_bytes() == b"previous-playable"


def test_paid_call_count_deducts_cache_hits(tmp_path):
    calls: list = []
    runner = make_gemini_runner(tmp_path, calls)
    draft = runner.generate_draft(
        JobRequest(SourceType.PROMPT, ProcessingMode.GENERATE, "星光小徑"))
    text = runner.get_draft_text(draft.job_id)
    assert runner.gemini_paid_call_count(text, segment_texts=split_paragraphs(text)) == 1
    runner.synthesize_draft(draft.job_id, text, gemini_key_provider=lambda: FAKE_KEY, gemini_authorized_calls=1)
    assert runner.gemini_paid_call_count(text, segment_texts=split_paragraphs(text)) == 0


def test_zero_authorization_makes_no_paid_call(tmp_path):
    calls: list = []
    runner = make_gemini_runner(tmp_path, calls)
    draft = runner.generate_draft(
        JobRequest(SourceType.PROMPT, ProcessingMode.GENERATE, "星光小徑"))
    text = runner.get_draft_text(draft.job_id)
    with pytest.raises(Exception, match="確認次數上限"):
        runner.synthesize_draft(draft.job_id, text,
                                gemini_key_provider=lambda: FAKE_KEY,
                                gemini_authorized_calls=0)
    assert calls == []


def test_cache_invalidation_cannot_exceed_confirmed_calls(tmp_path):
    # Two groups, only one confirmed call: second dispatch must stop.
    calls: list = []
    runner = make_gemini_runner(tmp_path, calls)
    draft = runner.generate_draft(
        JobRequest(SourceType.PROMPT, ProcessingMode.GENERATE, "星光小徑"))
    long_text = "山" * 4000 + "。\n\n" + "水" * 4000 + "。"
    with pytest.raises(Exception, match="確認次數上限"):
        runner.synthesize_draft(draft.job_id, long_text,
                                gemini_key_provider=lambda: FAKE_KEY,
                                gemini_authorized_calls=1)
    assert len(calls) == 1


@pytest.mark.parametrize("bad", [
    b"not-a-wav-at-all",
    wav_bytes()[:20],                      # truncated header/body
    wav_bytes()[:-100],                    # declared frames > actual data
])
def test_malformed_wav_rejected_and_existing_kept(tmp_path, bad):
    payload = _response(data=base64.b64encode(bad).decode())
    adapter = make_adapter(lambda *_a: (200, payload))
    existing = tmp_path / "keep.wav"
    existing.write_bytes(b"previous-playable")
    with pytest.raises(TTSValidationError):
        adapter.synthesize(
            TTSRequest("故事。", voice_id="Achernar", provider="gemini"), existing)
    assert existing.read_bytes() == b"previous-playable"


def test_zero_frame_wav_rejected(tmp_path):
    buffer = io.BytesIO()
    with wave.open(buffer, "wb") as audio:
        audio.setnchannels(1); audio.setsampwidth(2); audio.setframerate(24_000)
        audio.writeframes(b"")
    payload = _response(data=base64.b64encode(buffer.getvalue()).decode())
    adapter = make_adapter(lambda *_a: (200, payload))
    with pytest.raises(TTSValidationError):
        adapter.synthesize(
            TTSRequest("故事。", voice_id="Achernar", provider="gemini"),
            tmp_path / "x.wav")


def test_second_group_failure_preserves_old_output_and_no_post(tmp_path):
    calls: list = []
    runner = make_gemini_runner(tmp_path, calls)
    draft = runner.generate_draft(
        JobRequest(SourceType.PROMPT, ProcessingMode.GENERATE, "星光小徑"))
    text = runner.get_draft_text(draft.job_id)
    outcome = runner.synthesize_draft(
        draft.job_id, text, gemini_key_provider=lambda: FAKE_KEY,
        gemini_authorized_calls=1)
    old_output = Path(outcome.output_path)
    old_bytes = old_output.read_bytes()
    post_calls_before = len(runner.audio.calls)
    # Fail the second group of a two-group revision.
    state = {"n": 0}
    def flaky(_m, _u, headers, body, _t):
        state["n"] += 1
        calls.append((headers.get("x-goog-api-key"), json.loads(body)))
        if state["n"] == 2:
            return 503, b""
        return 200, gemini_response()
    runner.gemini_transport = flaky
    long_text = "山" * 4000 + "。\n\n" + "水" * 4000 + "。"
    with pytest.raises(Exception):
        runner.synthesize_draft(outcome.job_id, long_text,
                                gemini_key_provider=lambda: FAKE_KEY,
                                gemini_authorized_calls=2)
    assert old_output.read_bytes() == old_bytes
    assert len(runner.audio.calls) == post_calls_before  # no post on failure


def test_multi_group_success_posts_once_without_stage_gains(tmp_path):
    calls: list = []
    runner = make_gemini_runner(tmp_path, calls)
    draft = runner.generate_draft(
        JobRequest(SourceType.PROMPT, ProcessingMode.GENERATE, "星光小徑"))
    long_text = "山" * 4000 + "。\n\n" + "水" * 4000 + "。"
    outcome = runner.synthesize_draft(
        draft.job_id, long_text, gemini_key_provider=lambda: FAKE_KEY,
        gemini_authorized_calls=2)
    assert outcome.state is JobState.COMPLETED
    assert len(calls) == 2
    assert len(runner.audio.calls) == 1
    segments, kwargs = runner.audio.calls[0]
    assert len(segments) == 2
    gains = kwargs.get("segment_gains_db") or []
    assert all(g == 0.0 for g in gains)


def test_verify_gemini_api_key_read_only_model_list():
    requests = []

    def transport(method, url, headers, body, timeout):
        requests.append((method, url, headers.copy(), body))
        return 200, json.dumps(
            {"models": [{"name": f"models/{GEMINI_MODEL}"}, {"name": "models/other"}]}
        ).encode()

    assert verify_gemini_api_key(FAKE_KEY, transport=transport) is True
    method, url, headers, body = requests[0]
    assert method == "GET"
    assert url == "https://generativelanguage.googleapis.com/v1beta/models"
    assert headers["x-goog-api-key"] == FAKE_KEY
    assert body is None  # no synthesis payload, no paid generation


def test_verify_gemini_api_key_auth_failure_and_unlisted_model():
    def auth_transport(method, url, headers, body, timeout):
        return 403, b'{"error": "secret detail"}'

    with pytest.raises(TTSAuthError) as excinfo:
        verify_gemini_api_key(FAKE_KEY, transport=auth_transport)
    assert "403" in str(excinfo.value)
    assert FAKE_KEY not in str(excinfo.value)
    assert "secret detail" not in str(excinfo.value)

    def unlisted(method, url, headers, body, timeout):
        return 200, json.dumps({"models": [{"name": "models/other"}]}).encode()

    assert verify_gemini_api_key(FAKE_KEY, transport=unlisted) is False
    with pytest.raises(TTSAuthError):
        verify_gemini_api_key("  ", transport=unlisted)


def test_runner_gemini_voice_selection_and_azure_fallback():
    runner = object.__new__(JobRunner)
    base = AppSettings()
    runner.settings = replace(
        base, tts=replace(base.tts, provider="gemini", gemini_voice_id="Despina")
    )
    # Prebuilt main-window choice wins over the configured default.
    assert runner._gemini_voice_id("Achernar") == "Achernar"
    assert runner._gemini_voice_id(" Achernar ") == "Achernar"
    # Azure IDs from old jobs (any locale) and unknown IDs never leak.
    assert runner._gemini_voice_id("zh-TW-YunJheNeural") == "Despina"
    assert runner._gemini_voice_id("en-US-AvaNeural") == "Despina"
    assert runner._gemini_voice_id("SomeUnknownVoice") == "Despina"
    # Blank values fall back; resolving never writes back to settings.
    assert runner._gemini_voice_id(None) == "Despina"
    assert runner._gemini_voice_id("") == "Despina"
    assert runner._gemini_voice_id("   ") == "Despina"
    assert runner.settings.tts.gemini_voice_id == "Despina"

    # A custom extension ID is honored exactly when it is the configured
    # gemini_voice_id, even if it looks Azure-shaped.
    runner.settings = replace(
        base,
        tts=replace(base.tts, provider="gemini", gemini_voice_id="zh-CustomNeural"),
    )
    assert runner._gemini_voice_id("zh-CustomNeural") == "zh-CustomNeural"
    assert runner._gemini_voice_id("zh-TW-YunJheNeural") == "zh-CustomNeural"
    assert runner._gemini_voice_id(None) == "zh-CustomNeural"

    # History compatibility: a Gemini manifest recording a custom
    # extension voice reuses it after the configured default changes;
    # an old Azure voice (even on a Gemini manifest from before the
    # dropdown recorded the actual voice) or an Azure/unrecorded
    # manifest falls back, and resolve() names the fallback source.
    runner.settings = replace(
        base, tts=replace(base.tts, provider="gemini", gemini_voice_id="Despina")
    )
    assert runner.resolve_gemini_voice(
        "my-gemini-voice-v2", recorded_provider="gemini"
    ) == ("my-gemini-voice-v2", None)
    assert runner.resolve_gemini_voice(
        "zh-TW-YunJheNeural", recorded_provider="gemini"
    ) == ("Despina", "zh-TW-YunJheNeural")
    assert runner.resolve_gemini_voice(
        "my-gemini-voice-v2", recorded_provider="azure"
    ) == ("Despina", "my-gemini-voice-v2")
    assert runner.resolve_gemini_voice(
        "my-gemini-voice-v2", recorded_provider=None
    ) == ("Despina", "my-gemini-voice-v2")
    assert runner.resolve_gemini_voice(
        "Achernar", recorded_provider="azure"
    ) == ("Achernar", None)


def test_fee_preview_and_synthesis_share_selected_voice_cache_key(tmp_path):
    calls: list = []
    runner = make_gemini_runner(tmp_path, calls)
    # Configured default differs from the main-window selection.
    runner.settings = replace(
        runner.settings,
        tts=replace(runner.settings.tts, gemini_voice_id="Despina"),
    )
    draft = runner.generate_draft(
        JobRequest(SourceType.PROMPT, ProcessingMode.GENERATE, "星光小徑",
                   voice_id="Achernar"))
    text = runner.get_draft_text(draft.job_id)
    assert runner.gemini_paid_call_count(text, voice_id="Achernar", segment_texts=split_paragraphs(text)) == 1
    runner.synthesize_draft(
        draft.job_id, text, voice_id="Achernar",
        gemini_key_provider=lambda: FAKE_KEY, gemini_authorized_calls=1)
    payload = calls[0][1]
    assert payload["generationConfig"]["speechConfig"]["voiceConfig"]["voice"] == "Achernar"
    # Fee preview hits the same cache key synthesis just wrote...
    assert runner.gemini_paid_call_count(text, voice_id="Achernar", segment_texts=split_paragraphs(text)) == 0
    # ...while another voice (or an Azure/blank fallback to Despina) misses.
    assert runner.gemini_paid_call_count(text, voice_id="Despina", segment_texts=split_paragraphs(text)) == 1
    assert runner.gemini_paid_call_count(text, voice_id="zh-TW-YunJheNeural", segment_texts=split_paragraphs(text)) == 1
    assert runner.gemini_paid_call_count(text, voice_id="", segment_texts=split_paragraphs(text)) == 1
    # Pronunciation preview resolves the same selected voice.
    path = runner.preview_pronunciation(
        draft.job_id, 0, 5, gemini_key_provider=lambda: FAKE_KEY,
        gemini_cost_verified=True)
    assert path.is_file()
    preview_payload = calls[-1][1]
    assert preview_payload["generationConfig"]["speechConfig"]["voiceConfig"]["voice"] == "Achernar"


def test_recorded_custom_gemini_voice_reused_in_fee_synthesis_and_revision(tmp_path):
    from app.core.manifest import write_manifest

    calls: list = []
    runner = make_gemini_runner(tmp_path, calls)
    runner.settings = replace(
        runner.settings,
        tts=replace(runner.settings.tts, gemini_voice_id="Despina"),
    )
    custom = "my-gemini-voice-v2"
    draft = runner.generate_draft(
        JobRequest(SourceType.PROMPT, ProcessingMode.GENERATE, "星光小徑",
                   voice_id=custom))
    # Simulate a history manifest that recorded the actual Gemini voice.
    manifest = runner.jobs.load(draft.job_id)
    write_manifest(
        replace(manifest, tts_provider="gemini"),
        runner.jobs.manifest_path(draft.job_id),
    )
    text = runner.get_draft_text(draft.job_id)
    assert runner.gemini_paid_call_count(
        text, voice_id=custom, recorded_provider="gemini",
        segment_texts=split_paragraphs(text),
    ) == 1
    outcome = runner.synthesize_draft(
        draft.job_id, text, voice_id=custom,
        gemini_key_provider=lambda: FAKE_KEY, gemini_authorized_calls=1)
    assert outcome.state is JobState.COMPLETED
    payload = calls[-1][1]
    assert payload["generationConfig"]["speechConfig"]["voiceConfig"]["voice"] == custom
    assert runner.gemini_paid_call_count(
        text, voice_id=custom, recorded_provider="gemini",
        segment_texts=split_paragraphs(text),
    ) == 0
    # Re-synthesizing the completed work creates a revision child with
    # no recorded provider of its own; the parent's proof still applies
    # when the same recorded voice is selected. Edit the text so the
    # revision is a genuine cache miss and must dispatch again.
    revised_text = text + "\n\n小熊輕輕說晚安。"
    revision = runner.synthesize_draft(
        draft.job_id, revised_text, voice_id=custom,
        gemini_key_provider=lambda: FAKE_KEY, gemini_authorized_calls=1)
    assert revision.state is JobState.COMPLETED
    assert revision.job_id != draft.job_id
    payload = calls[-1][1]
    assert payload["generationConfig"]["speechConfig"]["voiceConfig"]["voice"] == custom


def test_fee_preview_11000_char_single_paragraph_matches_synthesis_groups(tmp_path):
    # P1-01 B: JobStore cuts imports at 4000 chars, so 11,000 chars is
    # 3 segments/groups -- preview must say 3, not the paragraph-only 2.
    calls: list = []
    runner = make_gemini_runner(tmp_path, calls)
    text = "晚" * 11000
    assert runner.gemini_paid_call_count(text) == 3
    outcome = runner.run(
        JobRequest(SourceType.PASTE, ProcessingMode.DIRECT, text,
                   rights_confirmed=True, voice_id="Achernar"),
        gemini_key_provider=lambda: FAKE_KEY, gemini_authorized_calls=3)
    assert outcome.state is JobState.COMPLETED
    assert len(calls) == 3
    # All cached now: preview deducts every group.
    assert runner.gemini_paid_call_count(text) == 0


def test_fee_preview_history_resume_uses_persisted_source_not_editor(tmp_path):
    # P1-01 A: a failed PASTE job resumed with a blank editor previews
    # from its persisted segments (1 call), never 0.
    calls: list = []
    runner = make_gemini_runner(tmp_path, calls)
    text = "月亮升起來了，小熊說晚安。"
    with pytest.raises(Exception, match="確認次數上限"):
        runner.run(
            JobRequest(SourceType.PASTE, ProcessingMode.DIRECT, text,
                       rights_confirmed=True, voice_id="Achernar"),
            gemini_key_provider=lambda: FAKE_KEY, gemini_authorized_calls=0)
    job_id = next(runner.paths.jobs_dir.glob("*/manifest.json")).parent.name
    assert runner.gemini_paid_call_count("", job_id=job_id) == 1
    outcome = runner.resume(
        job_id, gemini_key_provider=lambda: FAKE_KEY, gemini_authorized_calls=1)
    assert outcome.state is JobState.COMPLETED
    assert len(calls) == 1
    assert runner.gemini_paid_call_count("", job_id=job_id) == 0


def test_paste_title_comes_from_text_not_source_filename(tmp_path):
    calls: list = []
    runner = make_gemini_runner(tmp_path, calls)
    outcome = runner.run(
        JobRequest(SourceType.PASTE, ProcessingMode.DIRECT,
                   "小熊的晚安故事\n\n月亮升起來了。",
                   rights_confirmed=True, voice_id="Achernar"),
        gemini_key_provider=lambda: FAKE_KEY, gemini_authorized_calls=1)
    assert outcome.title == "小熊的晚安故事"
    assert outcome.output_path is not None
    assert not outcome.output_path.name.startswith("source-")


def test_fee_preview_oversize_single_segment_repeated_index_partial_cache(tmp_path):
    # >6000-char single segment splits into groups sharing segment
    # index 0. The shared DONE record must never count as a hit for
    # every group; only per-group cross-job cache decides.
    calls: list = []
    runner = make_gemini_runner(tmp_path, calls)
    draft = runner.generate_draft(
        JobRequest(SourceType.PROMPT, ProcessingMode.GENERATE, "星光小徑",
                   voice_id="Achernar"))
    text = "".join(
        f"第{i}顆星星在山谷上方輕輕閃爍，小熊抬頭數著。" for i in range(700)
    )
    assert len(text) > 12000  # one paragraph, three Gemini groups
    preview = lambda: runner.gemini_paid_call_count(
        text, voice_id="Achernar", job_id=draft.job_id, draft_text=text)
    assert preview() == 3
    with pytest.raises(Exception, match="確認次數上限"):
        runner.synthesize_draft(
            draft.job_id, text, voice_id="Achernar",
            gemini_key_provider=lambda: FAKE_KEY, gemini_authorized_calls=2)
    assert len(calls) == 2
    # Segment record is DONE with a file, yet one group is uncached.
    assert preview() == 1
    outcome = runner.synthesize_draft(
        draft.job_id, text, voice_id="Achernar",
        gemini_key_provider=lambda: FAKE_KEY, gemini_authorized_calls=1)
    assert outcome.state is JobState.COMPLETED
    assert len(calls) == 3
    assert preview() == 0
    # Removing one group's cache artifact (segment file kept) makes
    # exactly that group a miss again, for preview and dispatch alike.
    artifacts = sorted(runner.paths.tts_cache_dir.rglob("*.cache"))
    assert len(artifacts) == 3
    artifacts[0].unlink()
    assert preview() == 1
    child = runner.synthesize_draft(
        draft.job_id, text, voice_id="Achernar",
        gemini_key_provider=lambda: FAKE_KEY, gemini_authorized_calls=1)
    assert child.state is JobState.COMPLETED
    assert child.job_id != draft.job_id
    assert len(calls) == 4
    assert preview() == 0


def test_fee_preview_completed_draft_voice_change_and_all_hit(tmp_path):
    calls: list = []
    runner = make_gemini_runner(tmp_path, calls)
    draft = runner.generate_draft(
        JobRequest(SourceType.PROMPT, ProcessingMode.GENERATE, "星光小徑",
                   voice_id="Achernar"))
    text = runner.get_draft_text(draft.job_id)
    preview = lambda voice, draft_text=text: runner.gemini_paid_call_count(
        draft_text, voice_id=voice, job_id=draft.job_id, draft_text=draft_text)
    assert preview("Achernar") == 1
    outcome = runner.synthesize_draft(
        draft.job_id, text, voice_id="Achernar",
        gemini_key_provider=lambda: FAKE_KEY, gemini_authorized_calls=1)
    assert outcome.state is JobState.COMPLETED
    assert len(calls) == 1
    # Unedited completed work: child would hit cross-job cache fully.
    assert preview("Achernar") == 0
    child = runner.synthesize_draft(
        draft.job_id, text, voice_id="Achernar",
        gemini_key_provider=lambda: FAKE_KEY, gemini_authorized_calls=0)
    assert child.state is JobState.COMPLETED
    assert len(calls) == 1  # zero authorized, zero dispatched
    # Voice change and text edit are genuine misses, previewed as such.
    assert preview("Despina") == 1
    edited = text + "\n\n小熊輕輕說晚安。"
    assert preview("Achernar", edited) == 1
    revised = runner.synthesize_draft(
        draft.job_id, edited, voice_id="Despina",
        gemini_key_provider=lambda: FAKE_KEY, gemini_authorized_calls=1)
    assert revised.state is JobState.COMPLETED
    assert len(calls) == 2
    payload = calls[-1][1]
    assert payload["generationConfig"]["speechConfig"]["voiceConfig"]["voice"] == "Despina"


def test_fee_preview_polish_unsaved_and_prepared_match_synthesis(tmp_path):
    calls: list = []
    runner = make_gemini_runner(tmp_path, calls)
    text = "\n\n".join(
        "".join(f"第{i}段第{j}句，月光落在小徑上。" for j in range(60))
        for i in range(12)
    )
    assert len(text) > 6000
    preview = runner.gemini_paid_call_count(
        text, voice_id="Achernar", processing_mode=ProcessingMode.POLISH)
    assert preview >= 2
    outcome = runner.run(
        JobRequest(SourceType.PASTE, ProcessingMode.POLISH, text,
                   rights_confirmed=True, voice_id="Achernar"),
        gemini_key_provider=lambda: FAKE_KEY,
        gemini_authorized_calls=preview)
    assert outcome.state is JobState.COMPLETED
    assert len(calls) == preview
    assert runner.gemini_paid_call_count(
        text, voice_id="Achernar", processing_mode=ProcessingMode.POLISH) == 0
    # Prepared (pronunciation review) POLISH job previews from its
    # saved polished segments and synthesizes exactly those.
    prepared = runner.prepare_polished_pronunciation_review(
        JobRequest(SourceType.PASTE, ProcessingMode.POLISH, text + "\n\n尾聲。",
                   rights_confirmed=True, voice_id="Achernar"))
    prepared_preview = runner.gemini_paid_call_count(
        "", voice_id="Achernar", job_id=prepared.job_id)
    assert prepared_preview >= 1
    before = len(calls)
    done = runner.synthesize_prepared_job(
        prepared.job_id, gemini_key_provider=lambda: FAKE_KEY,
        gemini_authorized_calls=prepared_preview)
    assert done.state is JobState.COMPLETED
    assert len(calls) - before == prepared_preview


def test_txt_snapshot_content_wins_over_changed_source_file(tmp_path):
    calls: list = []
    runner = make_gemini_runner(tmp_path, calls)
    source = tmp_path / "故事.txt"
    source.write_text("檔案已被改掉的內容，不該被合成。", encoding="utf-8")
    snapshot = "快照裡的小熊故事。\n\n月亮升起來了。"
    assert runner.gemini_paid_call_count(snapshot, voice_id="Achernar") == 1
    outcome = runner.run(
        JobRequest(SourceType.TXT, ProcessingMode.DIRECT, snapshot,
                   source_path=str(source), rights_confirmed=True,
                   voice_id="Achernar"),
        gemini_key_provider=lambda: FAKE_KEY, gemini_authorized_calls=1)
    assert outcome.state is JobState.COMPLETED
    assert len(calls) == 1
    sent = calls[0][1]["contents"][0]["parts"][0]["text"]
    assert "快照裡的小熊故事" in sent
    assert "檔案已被改掉" not in sent
    manifest = runner.jobs.load(outcome.job_id)
    assert runner.jobs.restore_source(manifest) == snapshot


def test_active_override_blocks_gemini_revision_without_child_or_call(tmp_path):
    calls: list = []
    runner = make_gemini_runner(tmp_path, calls)
    draft = runner.generate_draft(
        JobRequest(SourceType.PROMPT, ProcessingMode.GENERATE, "星光小徑",
                   voice_id="Achernar"))
    text = runner.get_draft_text(draft.job_id)
    outcome = runner.synthesize_draft(
        draft.job_id, text, voice_id="Achernar",
        gemini_key_provider=lambda: FAKE_KEY, gemini_authorized_calls=1)
    assert outcome.state is JobState.COMPLETED
    assert len(calls) == 1
    # Attach an active override bound to the completed text, then try
    # to re-synthesize under Gemini: blocked before any child/call.
    from app.core.manifest import write_manifest

    manifest = runner.jobs.load(draft.job_id)
    override = PronunciationOverride(
        start=0, end=2, matched_text=text[:2],
        reading_bopomofo="ㄒㄧㄠˇ ㄒㄩㄥˊ",
        source_text_sha256=hashlib.sha256(text.encode()).hexdigest(),
        active=True,
    )
    write_manifest(
        replace(manifest, pronunciation_overrides=(override,)),
        runner.jobs.manifest_path(draft.job_id),
    )
    jobs_before = sorted(p.name for p in runner.paths.jobs_dir.iterdir())
    with pytest.raises(TTSUnsupportedError, match="改用 Azure"):
        runner.synthesize_draft(
            draft.job_id, text, voice_id="Achernar",
            gemini_key_provider=lambda: FAKE_KEY, gemini_authorized_calls=1)
    assert len(calls) == 1
    assert sorted(p.name for p in runner.paths.jobs_dir.iterdir()) == jobs_before
