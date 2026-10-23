import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

from app.config.settings import LLMSettings
from app.llm.adapter import (
    LLMError,
    LLMErrorCode,
    OpenAICompatibleAdapter,
    RemoteAuthorization,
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


@pytest.fixture
def stub_server():
    state = StubState()

    class Handler(BaseHTTPRequestHandler):
        def do_POST(self):
            size = int(self.headers.get("Content-Length", "0"))
            raw = self.rfile.read(size)
            state.calls.append((self.path, self.headers.get("Authorization") == f"Bearer {state.expected_api_key}", json.loads(raw)))
            status = state.statuses.pop(0) if state.statuses else 200
            self.send_response(status)
            if status == 429:
                self.send_header("Retry-After", "3")
            self.send_header("Content-Type", "application/json")
            self.end_headers()
            if status == 200:
                if state.pronunciation_response is not None:
                    content = json.dumps(state.pronunciation_response, ensure_ascii=False)
                elif state.polish_response:
                    content = json.dumps({"text": "這是獨立保存的修飾版本。"}, ensure_ascii=False)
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
                payload = {"error": {"code": state.limit_code, "message": "slow down"}}
            elif status == 401:
                payload = {"error": {"code": "invalid_api_key", "message": "no"}}
            elif status == 403:
                payload = {"error": {"code": "access_denied"}}
            elif status == 402:
                payload = {"error": {"code": "insufficient_quota"}}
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


def make_adapter(base_url, sleep_calls, *, environ=None):
    settings = LLMSettings(
        base_url=base_url,
        mock_mode=False,
        allow_remote=True,
        timeout_sec=120,
        connect_timeout_sec=10,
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


def test_bearer_header_and_story_json_contract(stub_server):
    state, base_url = stub_server
    adapter = make_adapter(base_url, lambda seconds: None)
    result = adapter.generate(StoryRequest("森林"), authorization=authorization(base_url))
    assert result.title == "山谷的星光"
    assert state.calls[0][1] is True
    assert '"const":"zh-TW"' in state.calls[0][2]["messages"][0]["content"]
    assert "unit-test-secret" not in repr(state.calls)
    assert adapter.settings.connect_timeout_sec == 10
    assert adapter.settings.timeout_sec == 120
    assert adapter.last_usage == {"prompt_tokens": 12, "completion_tokens": 34, "total_tokens": 46}
    assert adapter.last_request_id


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
        LLMSettings(base_url=base_url, mock_mode=False, allow_remote=True, api_key_env_var="CUSTOM_LLM_KEY"),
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
