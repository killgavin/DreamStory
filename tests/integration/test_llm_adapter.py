import json
import socket
import ssl
import threading
import time
import urllib.error
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

from app.config.settings import LLMSettings
from app.llm.adapter import (
    LLMError,
    LLMErrorCode,
    OpenAICompatibleAdapter,
    RemoteAuthorization,
    _NoRedirect,
    _TimeoutHTTPHandler,
    _TimeoutHTTPSHandler,
)
from app.models import (
    PronunciationAnalysisChunk,
    PronunciationCandidateState,
    StoryRequest,
)
from app.security.llm_credentials import LLMCredentialResolver


class StubState:
    def __init__(self):
        self.statuses = []
        self.calls = []
        self.expected_api_key = "unit-test-secret"
        self.model_status = 200
        self.expected_model_key = "unit-test-secret"
        self.model_redirect_url = None
        self.limit_code = "rate_limit_exceeded"
        self.polish_response = False
        self.invalid_completion = False
        self.finish_reason = "stop"
        self.pronunciation_response = None
        self.provider_error_code = None
        self.provider_error_message = "slow down"
        self.provider_request_id = "provider-request-123"
        self.completion_refusal = False
        self.response_delay_sec = 0.0


@pytest.fixture
def stub_server():
    state = StubState()

    class Handler(BaseHTTPRequestHandler):
        def do_POST(self):
            size = int(self.headers.get("Content-Length", "0"))
            raw = self.rfile.read(size)
            state.calls.append((self.path, self.headers.get("Authorization") == f"Bearer {state.expected_api_key}", json.loads(raw)))
            if state.response_delay_sec:
                time.sleep(state.response_delay_sec)
            status = state.statuses.pop(0) if state.statuses else 200
            self.send_response(status)
            if status == 429:
                self.send_header("Retry-After", "3")
            self.send_header("X-Request-ID", state.provider_request_id)
            self.send_header("Content-Type", "application/json")
            self.end_headers()
            if status == 200:
                if state.pronunciation_response is not None:
                    content = json.dumps(state.pronunciation_response, ensure_ascii=False)
                elif state.polish_response:
                    content = json.dumps({"text": "這是獨立保存的修飾版本。"}, ensure_ascii=False)
                elif state.completion_refusal:
                    payload = {"choices": [{"message": {"content": None, "refusal": "restricted"}, "finish_reason": "stop"}]}
                    self.wfile.write(json.dumps(payload).encode("utf-8"))
                    return
                elif state.invalid_completion:
                    content = "not-json"
                else:
                    story = {
                        "title": "山谷的星光",
                        "language": "zh-TW",
                        "characters": ["小鹿", "小熊", "小狐狸"],
                        "segments": [
                            {"index": index, "text": text, "phase": phase, "estimated_sec": seconds}
                            for index, (text, phase, seconds) in enumerate((
                                ("小鹿和小熊在山谷邊看星星。", "opening", 20),
                                ("他們和小狐狸沿著溪流散步。", "exploration", 40),
                                ("三位朋友坐下分享點心。", "winding_down", 25),
                                ("大家帶著溫暖回憶道別回家。", "ending", 15),
                            ))
                        ],
                    }
                    content = json.dumps(story, ensure_ascii=False)
                payload = {
                    "choices": [{"message": {"content": content}, "finish_reason": state.finish_reason}],
                    "usage": {"prompt_tokens": 12, "completion_tokens": 34, "total_tokens": 46},
                }
            elif status == 429:
                payload = {"error": {"code": state.provider_error_code or state.limit_code, "message": state.provider_error_message}}
            elif status == 401:
                payload = {"error": {"code": "invalid_api_key", "message": "no"}}
            elif status == 403:
                payload = {"error": {"code": "access_denied"}}
            elif status == 402:
                payload = {"error": {"code": "insufficient_quota"}}
            elif state.provider_error_code:
                payload = {"error": {"code": state.provider_error_code, "message": state.provider_error_message}}
            else:
                payload = {"choices": [{"message": {"content": ""}}]}
            self.wfile.write(json.dumps(payload).encode("utf-8"))

        def do_GET(self):
            state.calls.append((self.path, self.headers.get("Authorization") == f"Bearer {state.expected_model_key}", None))
            if state.model_redirect_url:
                self.send_response(302)
                self.send_header("Location", state.model_redirect_url)
                self.end_headers()
                return
            self.send_response(state.model_status)
            self.send_header("Content-Type", "application/json")
            self.end_headers()
            self.wfile.write(json.dumps({"data": [{"id": "stub-model"}]}).encode("utf-8"))

        def log_message(self, fmt, *args):
            return

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield state, f"http://127.0.0.1:{server.server_port}/v1"
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=2)


def make_adapter(
    base_url,
    sleep_calls,
    *,
    environ=None,
    model="deepseek-v4.1-flash",
    timeout_sec=120,
    connect_timeout_sec=10,
):
    settings = LLMSettings(
        base_url=base_url,
        model=model,
        allow_remote=True,
        timeout_sec=timeout_sec,
        connect_timeout_sec=connect_timeout_sec,
    )
    sleeper = sleep_calls.append if hasattr(sleep_calls, "append") else sleep_calls
    resolver = LLMCredentialResolver(
        environ={"LLMSHARE_API_KEY": "unit-test-secret"} if environ is None else environ
    )
    return OpenAICompatibleAdapter(
        settings,
        credential_resolver=resolver,
        sleep=sleeper,
        random_value=lambda: 0,
    )


def authorization(base_url):
    from urllib.parse import urlsplit
    return RemoteAuthorization(True, urlsplit(base_url).hostname, True, 0.0)


def test_default_policy_and_unknown_cost_make_zero_requests(stub_server):
    state, base_url = stub_server
    default = OpenAICompatibleAdapter(LLMSettings(base_url=base_url))
    with pytest.raises(LLMError) as error:
        default.generate(StoryRequest("森林"), authorization=authorization(base_url))
    assert error.value.code == LLMErrorCode.COST_POLICY_BLOCKED
    unknown_cost = RemoteAuthorization(True, "127.0.0.1", True, None)
    explicit = make_adapter(base_url, lambda seconds: None)
    with pytest.raises(LLMError):
        explicit.generate(StoryRequest("森林"), authorization=unknown_cost)
    assert state.calls == []


def test_default_opener_keeps_proxy_and_redirect_safety_handlers(monkeypatch):
    for name in ("http_proxy", "https_proxy", "all_proxy", "no_proxy", "HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY", "NO_PROXY"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("https_proxy", "http://127.0.0.1:9")
    adapter = OpenAICompatibleAdapter(LLMSettings())
    handlers = adapter._opener.handlers

    assert any(isinstance(handler, urllib.request.ProxyHandler) for handler in handlers)
    proxy_handler = next(handler for handler in handlers if isinstance(handler, urllib.request.ProxyHandler))
    assert set(proxy_handler.proxies) == {"https"}
    assert any(isinstance(handler, _NoRedirect) for handler in handlers)
    assert any(isinstance(handler, _TimeoutHTTPHandler) for handler in handlers)
    assert any(isinstance(handler, _TimeoutHTTPSHandler) for handler in handlers)


def test_https_timeout_handler_uses_standard_context_without_private_attributes(monkeypatch):
    handler = _TimeoutHTTPSHandler(connect_timeout_sec=10, read_timeout_sec=120)
    captured = {}

    def fake_do_open(connection, request, **kwargs):
        captured.update(connection=connection, request=request, kwargs=kwargs)
        return "stubbed"

    monkeypatch.setattr(handler, "do_open", fake_do_open)
    result = handler.https_open(urllib.request.Request("https://example.invalid/v1/models"))

    assert result == "stubbed"
    assert captured["kwargs"] == {"context": handler._context}
    assert handler._context.check_hostname is True
    assert handler._context.verify_mode == ssl.CERT_REQUIRED
    assert captured["connection"].keywords == {
        "connect_timeout_sec": 10,
        "read_timeout_sec": 120,
    }


def test_bearer_header_and_story_json_contract(stub_server):
    state, base_url = stub_server
    adapter = make_adapter(base_url, lambda seconds: None, model="beam")
    result = adapter.generate(StoryRequest("森林"), authorization=authorization(base_url))
    assert result.title == "山谷的星光"
    assert state.calls[0][0] == "/v1/chat/completions"
    assert state.calls[0][1] is True
    assert set(state.calls[0][2]) == {"model", "messages", "temperature"}
    assert state.calls[0][2]["model"] == "beam"
    assert [message["role"] for message in state.calls[0][2]["messages"]] == ["system", "user"]
    assert '"const":"zh-TW"' in state.calls[0][2]["messages"][0]["content"]
    assert "unit-test-secret" not in repr(state.calls)
    assert adapter.settings.connect_timeout_sec == 10
    assert adapter.settings.timeout_sec == 120
    assert adapter.last_usage == {"prompt_tokens": 12, "completion_tokens": 34, "total_tokens": 46}
    assert adapter.last_request_id
    assert adapter.last_diagnostics is not None
    assert adapter.last_diagnostics.provider_request_id == "provider-request-123"


def test_response_read_timeout_uses_overall_timeout_not_connect_timeout(stub_server):
    """A delayed local response may exceed connect timeout but remain inside request deadline."""
    state, base_url = stub_server
    state.response_delay_sec = 0.15
    adapter = make_adapter(
        base_url,
        lambda _seconds: None,
        timeout_sec=1,
        connect_timeout_sec=0.05,
    )

    result = adapter.generate(StoryRequest("森林"), authorization=authorization(base_url))

    assert result.title == "山谷的星光"
    assert len(state.calls) == 1


def test_local_stub_receives_v2_duration_length_guidance(
    stub_server: tuple[StubState, str],
) -> None:
    """Send the calculated duration guidance through the local HTTP stub."""
    state, base_url = stub_server
    adapter = make_adapter(base_url, lambda seconds: None)
    request = StoryRequest("森林", duration_min=5, prompt_version="v2", rate=0.8)
    result = adapter.generate(request, authorization=authorization(base_url))
    prompt = state.calls[0][2]["messages"][0]["content"]
    assert result.title == "山谷的星光"
    assert "目標字數：約 720 字" in prompt
    assert "建議範圍 612–828 字（含上下界）" in prompt
    assert len(state.calls) == 1


def test_401_maps_without_retry_or_secret_in_error(stub_server):
    state, base_url = stub_server
    state.statuses = [401]
    sleep_calls = []
    adapter = make_adapter(base_url, sleep_calls)
    with pytest.raises(LLMError) as error:
        adapter.generate(StoryRequest("森林"), authorization=authorization(base_url))
    assert error.value.code == LLMErrorCode.AUTH_FAILED
    assert len(state.calls) == 1
    assert sleep_calls == []
    assert "unit-test-secret" not in str(error.value)


def test_429_uses_two_fixed_backoffs_then_rate_limited(stub_server):
    state, base_url = stub_server
    state.statuses = [429, 429, 429]
    sleep_calls = []
    adapter = make_adapter(base_url, sleep_calls)
    with pytest.raises(LLMError) as error:
        adapter.generate(StoryRequest("森林"), authorization=authorization(base_url))
    assert error.value.code == LLMErrorCode.RATE_LIMITED
    assert len(state.calls) == 3
    assert sleep_calls == [2.0, 5.0]


def test_temporary_server_errors_use_bounded_exponential_backoff_with_jitter(stub_server):
    state, base_url = stub_server
    state.statuses = [503, 502]
    sleep_calls = []
    adapter = make_adapter(base_url, sleep_calls)
    result = adapter.generate(StoryRequest("森林"), authorization=authorization(base_url))
    assert result.title == "山谷的星光"
    assert len(state.calls) == 3
    assert sleep_calls == [2.0, 5.0]


def test_pronunciation_analysis_locates_only_unique_quote_and_target_in_core(stub_server):
    state, base_url = stub_server
    state.pronunciation_response = {"candidates": [
        {"quote": "重慶的重", "target_character": "重", "reading_bopomofo": "ㄓㄨㄥˋ", "reason": "地名"},
        {"quote": "重複的重重", "target_character": "重", "reading_bopomofo": "ㄔㄨㄥˊ", "reason": "重複"},
        {"quote": "核心外的重", "target_character": "重", "reading_bopomofo": "ㄓㄨㄥˋ", "reason": "不在核心"},
    ]}
    adapter = make_adapter(base_url, [])
    # Keep ranges derived from the actual source so this test exercises code-point mapping.
    text = "上下文重慶的重與重複的重重核心外的重"
    chunk = PronunciationAnalysisChunk("c1", text, 10, 10 + len(text), 12, 10 + len(text) - 5)
    candidates = adapter.analyze_pronunciation_chunk(
        chunk, "a" * 64, authorization=authorization(base_url)
    )
    assert len(state.calls) == 1
    assert [item.state for item in candidates] == [
        PronunciationCandidateState.NEEDS_MANUAL_LOCATION,
        PronunciationCandidateState.NEEDS_MANUAL_LOCATION,
        PronunciationCandidateState.NEEDS_MANUAL_LOCATION,
    ]
    assert all(item.start is None and item.end is None for item in candidates)


def test_pronunciation_analysis_returns_locatable_exact_target_range(stub_server):
    state, base_url = stub_server
    state.pronunciation_response = {"candidates": [
        {"quote": "重慶", "target_character": "重", "reading_bopomofo": "ㄓㄨㄥˋ", "reason": "地名"},
    ]}
    adapter = make_adapter(base_url, [])
    text = "前文重慶的重後文"
    chunk = PronunciationAnalysisChunk("c2", text, 100, 100 + len(text), 102, 107)
    (candidate,) = adapter.analyze_pronunciation_chunk(
        chunk, "b" * 64, authorization=authorization(base_url)
    )
    assert candidate.state is PronunciationCandidateState.LOCATABLE
    assert candidate.start == 102
    assert candidate.end == 103


def test_pronunciation_analysis_rejects_extra_response_fields(stub_server):
    state, base_url = stub_server
    state.pronunciation_response = {"candidates": [], "offset": 1}
    adapter = make_adapter(base_url, [])
    chunk = PronunciationAnalysisChunk("c3", "重慶", 0, 2, 0, 2)
    with pytest.raises(LLMError) as error:
        adapter.analyze_pronunciation_chunk(chunk, "c" * 64, authorization=authorization(base_url))
    assert error.value.code == LLMErrorCode.INVALID_LLM_OUTPUT


@pytest.mark.parametrize(("status", "code"), [(429, LLMErrorCode.QUOTA_EXHAUSTED), (403, LLMErrorCode.ACCESS_DENIED)])
def test_quota_and_access_errors_do_not_retry(stub_server, status, code):
    state, base_url = stub_server
    state.statuses = [status]
    if status == 429:
        state.limit_code = "insufficient_quota"
    sleep_calls = []
    adapter = make_adapter(base_url, sleep_calls)
    with pytest.raises(LLMError) as error:
        adapter.generate(StoryRequest("森林"), authorization=authorization(base_url))
    assert error.value.code == code
    assert len(state.calls) == 1
    assert sleep_calls == []


def test_unknown_429_does_not_retry(stub_server):
    state, base_url = stub_server
    state.statuses = [429]
    state.limit_code = "other"
    sleep_calls = []
    adapter = make_adapter(base_url, sleep_calls)
    with pytest.raises(LLMError) as raised:
        adapter.generate(StoryRequest("森林"), authorization=authorization(base_url))
    assert raised.value.code == LLMErrorCode.UNKNOWN_LIMIT
    assert len(state.calls) == 1
    assert sleep_calls == []
    assert raised.value.diagnostics.attempts[0].provider_error_code is None
    from app.llm.adapter import _HTTPFailure, _classify_http_failure
    error, delay, retryable = _classify_http_failure(_HTTPFailure(429, {}, b'{"error":{"code":"other"}}'))
    assert error.code == LLMErrorCode.UNKNOWN_LIMIT
    assert delay is None and retryable is False


def test_polish_uses_same_cost_gate_and_returns_a_derived_value(stub_server):
    state, base_url = stub_server
    adapter = make_adapter(base_url, lambda seconds: None)
    source = "原始故事全文，不可覆寫。"
    state.polish_response = True
    result = adapter.polish_text(source, authorization=authorization(base_url))
    assert result == "這是獨立保存的修飾版本。"
    assert source != result
    assert source in state.calls[0][2]["messages"][1]["content"]
    assert "unit-test-secret" not in repr(state.calls)

    state.calls.clear()
    with pytest.raises(LLMError) as error:
        adapter.polish_text(source)
    assert error.value.code == LLMErrorCode.COST_POLICY_BLOCKED
    assert state.calls == []


def test_invalid_model_content_maps_without_retry(stub_server):
    state, base_url = stub_server
    state.invalid_completion = True
    adapter = make_adapter(base_url, lambda seconds: None)
    with pytest.raises(LLMError) as error:
        adapter.generate(StoryRequest("森林"), authorization=authorization(base_url))
    assert error.value.code == LLMErrorCode.INVALID_LLM_OUTPUT
    assert len(state.calls) == 1


def test_truncated_completion_is_rejected(stub_server):
    state, base_url = stub_server
    state.finish_reason = "length"
    adapter = make_adapter(base_url, lambda seconds: None)
    with pytest.raises(LLMError) as error:
        adapter.generate(StoryRequest("森林"), authorization=authorization(base_url))
    assert error.value.code == LLMErrorCode.INVALID_LLM_OUTPUT
    assert len(state.calls) == 1


def test_failure_diagnostics_are_bounded_and_exclude_provider_message_sentinels(stub_server):
    state, base_url = stub_server
    state.statuses = [400]
    state.provider_error_code = "model_not_found"
    state.provider_error_message = "key=unit-test-secret prompt=森林 story=小鹿"
    state.provider_request_id = "foreststory"
    adapter = make_adapter(base_url, lambda seconds: None)
    with pytest.raises(LLMError) as raised:
        adapter.generate(StoryRequest("foreststory"), authorization=authorization(base_url))
    diagnostic = raised.value.diagnostics
    assert raised.value.code is LLMErrorCode.MODEL_UNSUPPORTED
    assert diagnostic.model == "deepseek-v4.1-flash"
    assert diagnostic.provider_request_id is None
    assert diagnostic.attempts[0].http_status == 400
    assert diagnostic.attempts[0].provider_error_code == "model_not_found"
    assert diagnostic.attempts[0].attempt == 1
    assert diagnostic.elapsed_ms >= diagnostic.attempts[0].elapsed_ms
    for secret in ("unit-test-secret", "foreststory", "森林", "小鹿", "prompt=", "story="):
        assert secret not in str(raised.value)
        assert secret not in repr(diagnostic)


def test_content_refusal_has_distinct_safe_classification(stub_server):
    state, base_url = stub_server
    state.completion_refusal = True
    adapter = make_adapter(base_url, lambda seconds: None)
    with pytest.raises(LLMError) as raised:
        adapter.generate(StoryRequest("森林"), authorization=authorization(base_url))
    assert raised.value.code is LLMErrorCode.CONTENT_REJECTED
    assert raised.value.diagnostics.attempts[0].outcome == "CONTENT_REJECTED"


@pytest.mark.parametrize(
    ("failure", "expected"),
    [
        (socket.timeout("private detail"), LLMErrorCode.CONNECT_TIMEOUT),
        (urllib.error.URLError(ssl.SSLCertVerificationError("certificate detail")), LLMErrorCode.TLS_ERROR),
    ],
)
def test_socket_timeout_and_tls_errors_are_classified_without_raw_exception_text(stub_server, failure, expected):
    _state, base_url = stub_server
    adapter = make_adapter(base_url, lambda seconds: None)
    adapter._opener = type("FailingOpener", (), {"open": lambda *_args, **_kwargs: (_ for _ in ()).throw(failure)})()
    with pytest.raises(LLMError) as raised:
        adapter.generate(StoryRequest("森林"), authorization=authorization(base_url))
    assert raised.value.code is expected
    assert str(failure) not in str(raised.value)
    assert len(raised.value.diagnostics.attempts) == 3


def test_total_deadline_timeout_is_distinct_from_socket_timeout(stub_server, monkeypatch):
    import app.llm.adapter as adapter_module

    _state, base_url = stub_server
    adapter = make_adapter(base_url, lambda seconds: None)
    monkeypatch.setattr(adapter_module, "_daemon_call", lambda *_args: (_ for _ in ()).throw(adapter_module._TotalRequestTimeout()))
    with pytest.raises(LLMError) as raised:
        adapter.generate(StoryRequest("森林"), authorization=authorization(base_url))
    assert raised.value.code is LLMErrorCode.REQUEST_TIMEOUT
    assert len(raised.value.diagnostics.attempts) == 3


def test_nontransient_5xx_is_classified_without_expanding_retry_policy(stub_server):
    state, base_url = stub_server
    state.statuses = [501]
    adapter = make_adapter(base_url, lambda seconds: pytest.fail("501 must not retry"))
    with pytest.raises(LLMError) as raised:
        adapter.generate(StoryRequest("森林"), authorization=authorization(base_url))
    assert raised.value.code is LLMErrorCode.PROVIDER_SERVER_ERROR
    assert raised.value.diagnostics.attempts[0].http_status == 501
    assert len(state.calls) == 1


def test_models_endpoint_failure_does_not_prevent_manual_model_use(stub_server):
    state, base_url = stub_server
    state.model_status = 500
    adapter = make_adapter(base_url, lambda seconds: None)
    with pytest.raises(Exception):
        adapter.list_models(authorization=authorization(base_url))
    assert adapter.settings.model == "deepseek-v4.1-flash"
    assert adapter.generate(StoryRequest("森林"), authorization=authorization(base_url)).title == "山谷的星光"


def test_list_models_uses_bearer_get_and_does_not_expose_key(stub_server):
    state, base_url = stub_server
    adapter = make_adapter(base_url, lambda seconds: None)

    assert adapter.list_models(authorization=authorization(base_url)) == ("stub-model",)
    assert state.calls == [("/v1/models", True, None)]
    assert "unit-test-secret" not in repr(state.calls)


def test_list_models_uses_configured_environment_variable(stub_server):
    state, base_url = stub_server
    key = "configured-model-list-secret"
    state.expected_model_key = key
    resolver = LLMCredentialResolver(environment_variable_name="CUSTOM_LLM_KEY", environ={"CUSTOM_LLM_KEY": key})
    adapter = OpenAICompatibleAdapter(
        LLMSettings(base_url=base_url, allow_remote=True, api_key_env_var="CUSTOM_LLM_KEY"),
        credential_resolver=resolver,
    )

    assert adapter.list_models(authorization=authorization(base_url)) == ("stub-model",)
    assert state.calls == [("/v1/models", True, None)]
    assert key not in repr(state.calls)


def test_models_redirect_does_not_forward_bearer_key(stub_server):
    state, base_url = stub_server
    redirect_calls = []

    class RedirectTargetHandler(BaseHTTPRequestHandler):
        def do_GET(self):
            redirect_calls.append(self.headers.get("Authorization"))
            self.send_response(200)
            self.end_headers()

        def log_message(self, fmt, *args):
            return

    redirect_server = ThreadingHTTPServer(("127.0.0.1", 0), RedirectTargetHandler)
    redirect_thread = threading.Thread(target=redirect_server.serve_forever, daemon=True)
    redirect_thread.start()
    state.model_redirect_url = f"http://127.0.0.1:{redirect_server.server_port}/capture"
    configured_key = "configured-model-list-secret"
    state.expected_model_key = configured_key
    adapter = make_adapter(
        base_url,
        lambda seconds: None,
        environ={"LLMSHARE_API_KEY": configured_key},
    )
    try:
        with pytest.raises(LLMError):
            adapter.list_models(authorization=authorization(base_url))
        assert state.calls == [("/v1/models", True, None)]
        assert redirect_calls == []
    finally:
        redirect_server.shutdown()
        redirect_server.server_close()
        redirect_thread.join(timeout=2)


@pytest.mark.parametrize("operation", ("generate", "polish_text", "list_models"))
def test_llm_operations_use_only_environment_key(stub_server, operation):
    state, base_url = stub_server
    environment_key = "environment-only-test-secret"
    state.expected_api_key = environment_key
    state.expected_model_key = environment_key
    adapter = make_adapter(base_url, lambda seconds: None, environ={"LLMSHARE_API_KEY": environment_key})

    if operation == "generate":
        adapter.generate(StoryRequest("森林"), authorization=authorization(base_url))
    elif operation == "polish_text":
        state.polish_response = True
        adapter.polish_text("原始文字", authorization=authorization(base_url))
    else:
        adapter.list_models(authorization=authorization(base_url))

    assert len(state.calls) == 1
    assert state.calls[0][1] is True
    assert environment_key not in repr(state.calls)


def test_revision_request_sends_the_previous_draft_in_the_provider_payload(
    stub_server: tuple[StubState, str],
) -> None:
    """B1-AC2: the real payload, not just the request object, carries the draft."""
    from app.models import StoryPhase, StoryResult, StorySegment

    state, base_url = stub_server
    adapter = make_adapter(base_url, lambda seconds: None)
    previous = StoryResult(
        title="上一版山谷",
        language="zh-TW",
        segments=(
            StorySegment(0, "上一版開頭，小鹿在溪邊停下腳步。", StoryPhase.OPENING, 20),
            StorySegment(1, "上一版中段，溪水繞過石頭。", StoryPhase.EXPLORATION, 45),
            StorySegment(2, "上一版後段，雲收起顏色。", StoryPhase.WINDING_DOWN, 25),
            StorySegment(3, "上一版結尾，燈光落在窗邊。", StoryPhase.ENDING, 10),
        ),
    )
    request = StoryRequest(
        "森林",
        previous_draft=previous,
        revision_notes=("收尾太快，請多留一點安靜。",),
    )
    adapter.generate(request, authorization=authorization(base_url))

    prompt = state.calls[0][2]["messages"][0]["content"]
    assert "【上一版完整草稿" in prompt
    assert "上一版中段，溪水繞過石頭。" in prompt
    assert "收尾太快，請多留一點安靜。" in prompt
    assert "【上一版完整草稿" not in state.calls[0][2]["messages"][1]["content"]


def test_revision_payload_does_not_leak_when_no_previous_draft(stub_server):
    """B1-AC5: the first draft request gains no new prompt section."""
    state, base_url = stub_server
    adapter = make_adapter(base_url, lambda seconds: None)
    adapter.generate(StoryRequest("森林"), authorization=authorization(base_url))
    assert "【上一版完整草稿" not in state.calls[0][2]["messages"][0]["content"]
