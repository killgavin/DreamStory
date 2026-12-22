"""OpenAI-compatible Chat Completions adapter with fail-closed cost gates."""

from __future__ import annotations

import functools
import http.client
import json
import queue
import socket
import ssl
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime
from enum import StrEnum
from typing import Any, Callable, Protocol
from uuid import uuid4

from app.config.settings import LLMSettings
from app.models import (
    PronunciationAnalysisChunk,
    PronunciationCandidate,
    PronunciationCandidateState,
    LLMAttemptDiagnostic,
    LLMDiagnostics,
    StoryRequest,
    StoryKind,
    StoryResult,
)
from app.security.llm_credentials import LLMCredentialResolver
from app.story.validation import (
    IdiomStoryValidator,
    StoryQualityError,
    StoryValidationError,
    StoryValidator,
    story_generation_prompt,
)


class LLMErrorCode(StrEnum):
    AUTH_FAILED = "AUTH_FAILED"
    ACCESS_DENIED = "ACCESS_DENIED"
    INVALID_LLM_OUTPUT = "INVALID_LLM_OUTPUT"
    RATE_LIMITED = "RATE_LIMITED"
    QUOTA_EXHAUSTED = "QUOTA_EXHAUSTED"
    UNKNOWN_LIMIT = "UNKNOWN_LIMIT"
    COST_POLICY_BLOCKED = "COST_POLICY_BLOCKED"
    NETWORK_ERROR = "NETWORK_ERROR"
    TIMEOUT = "TIMEOUT"
    CONNECT_TIMEOUT = "CONNECT_TIMEOUT"
    REQUEST_TIMEOUT = "REQUEST_TIMEOUT"
    TLS_ERROR = "TLS_ERROR"
    MODEL_UNSUPPORTED = "MODEL_UNSUPPORTED"
    CONTENT_REJECTED = "CONTENT_REJECTED"
    PROVIDER_SERVER_ERROR = "PROVIDER_SERVER_ERROR"
    API_ERROR = "API_ERROR"
    STORY_QUALITY_REJECTED = "STORY_QUALITY_REJECTED"
    CANCELLED = "CANCELLED"


class LLMError(RuntimeError):
    """Safe, UI-friendly LLM error that never includes request secrets."""

    def __init__(self, code: LLMErrorCode, message: str, diagnostics: LLMDiagnostics | None = None) -> None:
        self.code = code
        # The detail is the provider-neutral explanation only; request/response payloads stay out.
        self.detail = message
        self.diagnostics = diagnostics
        super().__init__(f"{code.value}: {message}")


@dataclass(frozen=True)
class RemoteAuthorization:
    """One-call user authorization and verified billing facts, never inferred."""

    user_enabled: bool
    target_host: str
    quota_policy_verified: bool
    estimated_cost_twd: float | None
    per_story_budget_twd: float = 0.0
    # Snapshot taken when the user confirms the call budget: whether the
    # sentence-prosody annotation call was included. None = not recorded
    # (direct API callers); runner then falls back to current settings.
    sentence_prosody_authorized: bool | None = None

    def permits(self, settings: LLMSettings) -> bool:
        """Allow a request only when all remote and NT$0 checks are explicit."""
        host = urllib.parse.urlsplit(settings.base_url).hostname
        return bool(
            settings.allow_remote
            and settings.provider == "openai-compatible"
            and self.user_enabled
            and host
            and self.target_host.lower() == host.lower()
            and self.quota_policy_verified
            and self.estimated_cost_twd == 0
            and self.per_story_budget_twd == 0
        )


class StoryProvider(Protocol):
    """Minimal provider interface shared by fake and remote adapters."""

    def generate(self, request: StoryRequest, *, authorization: RemoteAuthorization | None = None,
                 duplicate_hints: tuple[str, ...] = ()) -> StoryResult: ...


class _TotalRequestTimeout(TimeoutError):
    pass


def _daemon_call(function: Callable[[], object], timeout_sec: float) -> object:
    """Enforce a wall-clock bound around urllib's connect/read socket timeout."""
    results: queue.Queue[tuple[bool, object]] = queue.Queue(maxsize=1)

    def run() -> None:
        try:
            results.put((True, function()))
        except BaseException as exc:
            results.put((False, exc))

    thread = threading.Thread(target=run, name="dreamstory-llm-http", daemon=True)
    thread.start()
    thread.join(timeout_sec)
    if thread.is_alive():
        raise _TotalRequestTimeout("LLM total timeout exceeded")
    ok, value = results.get_nowait()
    if ok:
        return value  # type: ignore[return-value]
    raise value  # type: ignore[misc]


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    """Prevent forwarding a Bearer token through redirects."""

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


class _TimeoutHTTPConnection(http.client.HTTPConnection):
    """Keep the configured connect timeout while allowing a bounded response read."""

    def __init__(
        self,
        host: str,
        timeout: float | None = None,
        *,
        connect_timeout_sec: float,
        read_timeout_sec: float,
        **kwargs: Any,
    ) -> None:
        self._read_timeout_sec = read_timeout_sec
        super().__init__(host, timeout=connect_timeout_sec, **kwargs)

    def connect(self) -> None:
        """Connect with the short connect timeout, then apply the read timeout."""
        super().connect()
        if self.sock is not None:
            self.sock.settimeout(self._read_timeout_sec)


class _TimeoutHTTPSConnection(http.client.HTTPSConnection):
    """HTTPS counterpart that separates connect and response-read timeouts."""

    def __init__(
        self,
        host: str,
        timeout: float | None = None,
        *,
        connect_timeout_sec: float,
        read_timeout_sec: float,
        **kwargs: Any,
    ) -> None:
        self._read_timeout_sec = read_timeout_sec
        super().__init__(host, timeout=connect_timeout_sec, **kwargs)

    def connect(self) -> None:
        """Complete TCP/TLS setup under the connect timeout, then bound reads."""
        super().connect()
        if self.sock is not None:
            self.sock.settimeout(self._read_timeout_sec)


class _TimeoutHTTPHandler(urllib.request.HTTPHandler):
    """Build HTTP connections with separate connect and response-read limits."""

    def __init__(self, connect_timeout_sec: float, read_timeout_sec: float) -> None:
        super().__init__()
        self._connect_timeout_sec = connect_timeout_sec
        self._read_timeout_sec = read_timeout_sec

    def http_open(self, request: urllib.request.Request) -> Any:
        connection = functools.partial(
            _TimeoutHTTPConnection,
            connect_timeout_sec=self._connect_timeout_sec,
            read_timeout_sec=self._read_timeout_sec,
        )
        return self.do_open(connection, request)


class _TimeoutHTTPSHandler(urllib.request.HTTPSHandler):
    """HTTPS handler with standard TLS validation and separate socket timeouts."""

    def __init__(self, connect_timeout_sec: float, read_timeout_sec: float) -> None:
        super().__init__()
        self._connect_timeout_sec = connect_timeout_sec
        self._read_timeout_sec = read_timeout_sec

    def https_open(self, request: urllib.request.Request) -> Any:
        connection = functools.partial(
            _TimeoutHTTPSConnection,
            connect_timeout_sec=self._connect_timeout_sec,
            read_timeout_sec=self._read_timeout_sec,
        )
        return self.do_open(
            connection,
            request,
            context=self._context,
        )


class OpenAICompatibleAdapter:
    """Standard-library adapter; no request is sent without a verified gate."""

    def __init__(
        self,
        settings: LLMSettings,
        *,
        sleep: Callable[[float], None] = time.sleep,
        random_value: Callable[[], float] | None = None,
        opener: urllib.request.OpenerDirector | None = None,
        temperature: float = 0.7,
        credential_resolver: LLMCredentialResolver | None = None,
    ) -> None:
        if isinstance(temperature, bool) or not 0.0 <= temperature <= 2.0:
            raise ValueError("temperature must be between 0 and 2")
        self.settings = settings
        self._credential_resolver = credential_resolver or LLMCredentialResolver(
            environment_variable_name=settings.api_key_env_var
        )
        self._sleep = sleep
        self._random = random_value
        self._opener = opener or urllib.request.build_opener(
            _NoRedirect(),
            _TimeoutHTTPHandler(settings.connect_timeout_sec, settings.timeout_sec),
            _TimeoutHTTPSHandler(settings.connect_timeout_sec, settings.timeout_sec),
        )
        self.temperature = temperature
        self.last_usage: dict[str, object] | None = None
        self.last_request_id: str | None = None
        self.last_diagnostics: LLMDiagnostics | None = None

    def generate(self, request: StoryRequest, *, authorization: RemoteAuthorization | None = None,
                 duplicate_hints: tuple[str, ...] = ()) -> StoryResult:
        """Generate and locally validate one story, retrying only transient errors."""
        self._require_authorization(authorization)
        api_key = self._read_key()
        body = json.dumps({
            "model": self.settings.model,
            "messages": [
                {"role": "system", "content": story_generation_prompt(request, duplicate_hints)},
                {"role": "user", "content": "請依照系統要求創作故事，並只輸出 JSON。"},            ],
            "temperature": self.temperature,
        }, ensure_ascii=False).encode("utf-8")
        content = self._complete(body, api_key, authorization=authorization)
        try:
            if request.story_kind is StoryKind.IDIOM:
                return IdiomStoryValidator(request.effective_narrative_style).parse(content)
            return StoryValidator().parse(content)
        except StoryValidationError:
            raise LLMError(
                LLMErrorCode.INVALID_LLM_OUTPUT, "model output did not match the story contract",
                self.last_diagnostics,
            ) from None

    def complete_json(
        self,
        system_prompt: str,
        user_prompt: str,
        *,
        authorization: RemoteAuthorization | None = None,
        cancel_event: object | None = None,
    ) -> str:
        """Send one schema-free completion and return raw model text.

        Core logic: research and review prompts need a plain JSON reply, not the
        story contract; authorization and cancellation are still enforced on
        every attempt.
        Key risk: the returned text is untrusted and must be parsed/validated by
        the caller; no key or request body is ever logged.
        """
        if not isinstance(system_prompt, str) or not system_prompt.strip():
            raise LLMError(LLMErrorCode.INVALID_LLM_OUTPUT, "system prompt is empty")
        if not isinstance(user_prompt, str) or not user_prompt.strip():
            raise LLMError(LLMErrorCode.INVALID_LLM_OUTPUT, "user prompt is empty")
        self._require_authorization(authorization)
        self._check_cancelled(cancel_event)
        api_key = self._read_key()
        body = json.dumps({
            "model": self.settings.model,
            "messages": [
                {"role": "system", "content": system_prompt},
                {"role": "user", "content": user_prompt},
            ],
            "temperature": min(self.temperature, 0.3),
        }, ensure_ascii=False).encode("utf-8")
        return self._complete(body, api_key, authorization=authorization, cancel_event=cancel_event)

    def research(
        self,
        idiom: str,
        sources: tuple[object, ...],
        *,
        authorization: RemoteAuthorization | None = None,
    ) -> str:
        """Ask the configured model to analyse an idiom against retrieved sources."""
        from app.story.idiom_research import research_prompt, _load_research_prompt  # noqa: PLC2701

        return self.complete_json(
            _load_research_prompt(),
            research_prompt(idiom, sources),  # type: ignore[arg-type]
            authorization=authorization,
        )

    def polish_text(self, text: str, *, authorization: RemoteAuthorization | None = None,
                    cancel_event: object | None = None) -> str:
        """Return a new derived version while leaving the caller's source untouched."""
        if not isinstance(text, str) or not text.strip():
            raise LLMError(LLMErrorCode.INVALID_LLM_OUTPUT, "source text is empty")
        self._require_authorization(authorization)
        self._check_cancelled(cancel_event)
        api_key = self._read_key()
        from app.story.prompts import load_prompt

        body = json.dumps({
            "model": self.settings.model,
            "messages": [
                {"role": "system", "content": load_prompt("polish_v1.txt")},
                {"role": "user", "content": text},
            ],
            "temperature": min(self.temperature, 0.4),
        }, ensure_ascii=False).encode("utf-8")
        content = self._complete(body, api_key, authorization=authorization, cancel_event=cancel_event)
        try:
            value = json.loads(content)
            polished = value["text"]
            if not isinstance(polished, str) or not polished.strip():
                raise ValueError("empty derived text")
            return polished
        except (json.JSONDecodeError, KeyError, TypeError, ValueError):
            raise LLMError(LLMErrorCode.INVALID_LLM_OUTPUT, "polish response was invalid") from None

    def analyze_pronunciation_chunk(
        self,
        chunk: PronunciationAnalysisChunk,
        source_text_sha256: str,
        *,
        authorization: RemoteAuthorization,
        cancel_event: object | None = None,
    ) -> tuple[PronunciationCandidate, ...]:
        """Ask the model for readings, then locate each suggestion against source text."""
        if not isinstance(chunk, PronunciationAnalysisChunk):
            raise LLMError(LLMErrorCode.INVALID_LLM_OUTPUT, "analysis chunk is invalid")
        if not isinstance(source_text_sha256, str) or len(source_text_sha256) != 64 or any(
            char not in "0123456789abcdef" for char in source_text_sha256
        ):
            raise LLMError(LLMErrorCode.INVALID_LLM_OUTPUT, "source text hash is invalid")
        self._require_authorization(authorization)
        self._check_cancelled(cancel_event)
        api_key = self._read_key()
        from app.story.prompts import load_prompt

        user_payload = {
            "chunk_id": chunk.chunk_id,
            "text": chunk.text,
            "core_start_in_context": chunk.core_start - chunk.context_start,
            "core_end_in_context": chunk.core_end - chunk.context_start,
        }
        body = json.dumps({
            "model": self.settings.model,
            "messages": [
                {"role": "system", "content": load_prompt("pronunciation_review_v1.txt")},
                {"role": "user", "content": json.dumps(user_payload, ensure_ascii=False)},
            ],
            "temperature": min(self.temperature, 0.2),
        }, ensure_ascii=False).encode("utf-8")
        content = self._complete(body, api_key, authorization=authorization, cancel_event=cancel_event)
        try:
            value = json.loads(content)
            if not isinstance(value, dict) or set(value) != {"candidates"} or not isinstance(value["candidates"], list):
                raise ValueError("invalid response shape")
            candidates = []
            core_start = chunk.core_start - chunk.context_start
            core_end = chunk.core_end - chunk.context_start
            core = chunk.text[core_start:core_end]
            for item in value["candidates"]:
                if not isinstance(item, dict) or set(item) != {"quote", "target_character", "reading_bopomofo", "reason"}:
                    raise ValueError("invalid candidate shape")
                quote = item["quote"]
                target = item["target_character"]
                reading = item["reading_bopomofo"]
                reason = item["reason"]
                if not all(isinstance(field, str) for field in (quote, target, reading, reason)):
                    raise ValueError("candidate fields must be strings")
                quote_at = core.find(quote)
                quote_unique = bool(quote) and quote_at >= 0 and core.find(quote, quote_at + 1) < 0
                target_at = quote.find(target) if quote_unique and len(target) == 1 else -1
                target_unique = target_at >= 0 and quote.find(target, target_at + 1) < 0
                if quote_unique and target_unique:
                    offset = chunk.context_start + core_start + quote_at + target_at
                    candidates.append(PronunciationCandidate(
                        quote, target, reading, reason, chunk.chunk_id, source_text_sha256,
                        start=offset, end=offset + 1, state=PronunciationCandidateState.LOCATABLE,
                    ))
                else:
                    candidates.append(PronunciationCandidate(
                        quote, target, reading, reason, chunk.chunk_id, source_text_sha256,
                    ))
            return tuple(candidates)
        except (json.JSONDecodeError, KeyError, TypeError, ValueError):
            raise LLMError(LLMErrorCode.INVALID_LLM_OUTPUT, "pronunciation response was invalid") from None

    def _complete(self, body: bytes, api_key: str, *, authorization: RemoteAuthorization | None = None,
                  cancel_event: object | None = None) -> str:
        """Perform bounded retries for one completion request."""
        attempts: list[LLMAttemptDiagnostic] = []
        operation_started = time.monotonic()
        self.last_usage = None
        self.last_request_id = str(uuid4())
        self.last_diagnostics = None
        provider_request_id: str | None = None
        protected_texts = _request_message_texts(body)

        def diagnostics() -> LLMDiagnostics:
            return LLMDiagnostics(
                request_id=self.last_request_id or str(uuid4()),
                model=_safe_model_label(self.settings.model, api_key, protected_texts),
                elapsed_ms=max(0, round((time.monotonic() - operation_started) * 1000)),
                attempts=tuple(attempts),
                provider_request_id=provider_request_id,
            )

        def fail(error: LLMError) -> LLMError:
            snapshot = diagnostics()
            self.last_diagnostics = snapshot
            return LLMError(error.code, error.detail, snapshot)

        for attempt in range(3):
            attempt_started = time.monotonic()
            provider_request_id = None
            try:
                if authorization is not None:
                    self._require_authorization(authorization)
                self._check_cancelled(cancel_event)
                response = self._post(body, api_key)
                provider_request_id = _provider_request_id(response.headers, api_key, protected_texts)
                self.last_usage = _extract_usage(response.body)
                content = _extract_content(response.body)
                attempts.append(LLMAttemptDiagnostic(attempt + 1, _elapsed_ms(attempt_started), "success", response.status))
                self.last_diagnostics = diagnostics()
                return content
            except _HTTPFailure as failure:
                provider_request_id = _provider_request_id(failure.headers, api_key, protected_texts)
                mapped, _retry_after_value, retryable = _classify_http_failure(failure)
                provider_code = _safe_provider_code(failure)
                attempts.append(LLMAttemptDiagnostic(
                    attempt + 1, _elapsed_ms(attempt_started), mapped.code.value, failure.status, provider_code,
                ))
                if not retryable or attempt == 2:
                    raise fail(mapped) from None
                # Keep the contract's bounded 2s/5s backoff independent of provider headers.
                self._sleep(2.0 if attempt == 0 else 5.0)
            except _TotalRequestTimeout:
                error = LLMError(LLMErrorCode.REQUEST_TIMEOUT, "LLM overall request deadline expired")
                attempts.append(LLMAttemptDiagnostic(attempt + 1, _elapsed_ms(attempt_started), error.code.value))
                if attempt == 2:
                    raise fail(error) from None
                self._sleep(2.0 if attempt == 0 else 5.0)
            except (socket.timeout, TimeoutError) as exc:
                reason = exc.reason if isinstance(exc, urllib.error.URLError) else exc
                code = LLMErrorCode.CONNECT_TIMEOUT if isinstance(reason, (socket.timeout, TimeoutError)) else LLMErrorCode.NETWORK_ERROR
                error = LLMError(code, "LLM connection/socket request timed out" if code is LLMErrorCode.CONNECT_TIMEOUT else "LLM network request failed")
                attempts.append(LLMAttemptDiagnostic(attempt + 1, _elapsed_ms(attempt_started), error.code.value))
                if attempt == 2:
                    raise fail(error) from None
                self._sleep(2.0 if attempt == 0 else 5.0)
            except (urllib.error.URLError, socket.timeout, OSError) as exc:
                reason = exc.reason if isinstance(exc, urllib.error.URLError) else exc
                if isinstance(reason, (socket.timeout, TimeoutError)):
                    error = LLMError(LLMErrorCode.CONNECT_TIMEOUT, "LLM connection/socket request timed out")
                elif isinstance(reason, ssl.SSLError):
                    error = LLMError(LLMErrorCode.TLS_ERROR, "LLM TLS certificate or handshake failed")
                else:
                    error = LLMError(LLMErrorCode.NETWORK_ERROR, "LLM network request failed")
                attempts.append(LLMAttemptDiagnostic(attempt + 1, _elapsed_ms(attempt_started), error.code.value))
                if attempt == 2:
                    raise fail(error) from None
                self._sleep(2.0 if attempt == 0 else 5.0)
            except LLMError as error:
                attempts.append(LLMAttemptDiagnostic(attempt + 1, _elapsed_ms(attempt_started), error.code.value))
                raise fail(error) from None
        raise fail(LLMError(LLMErrorCode.API_ERROR, "LLM request failed"))

    @staticmethod
    def _check_cancelled(cancel_event: object | None) -> None:
        """Honor cooperative cancellation before every network attempt."""
        if cancel_event is not None and callable(getattr(cancel_event, "is_set", None)) and cancel_event.is_set():
            raise LLMError(LLMErrorCode.CANCELLED, "operation cancelled; caller may retain the source version")

    def list_models(
        self,
        *,
        authorization: RemoteAuthorization | None = None,
    ) -> tuple[str, ...]:
        """Fetch model IDs using only the configured environment credential."""
        self._require_authorization(authorization)
        api_key = self._read_key()
        if not api_key:
            raise LLMError(LLMErrorCode.AUTH_FAILED, "API key is not configured")
        url = self.settings.base_url.rstrip("/") + "/models"
        try:
            raw = self._get(url, api_key).body
        except _HTTPFailure as failure:
            error, _, _ = _classify_http_failure(failure)
            raise error from None
        except TimeoutError:
            raise LLMError(LLMErrorCode.TIMEOUT, "model list request timed out") from None
        except (urllib.error.URLError, socket.timeout, OSError):
            raise LLMError(LLMErrorCode.NETWORK_ERROR, "model list request failed") from None
        try:
            payload = json.loads(raw)
            return tuple(item["id"] for item in payload.get("data", ()) if isinstance(item.get("id"), str))
        except (json.JSONDecodeError, AttributeError, TypeError, KeyError):
            raise LLMError(LLMErrorCode.INVALID_LLM_OUTPUT, "model list response was invalid") from None

    def _require_authorization(self, authorization: RemoteAuthorization | None) -> None:
        if authorization is None or not authorization.permits(self.settings):
            raise LLMError(LLMErrorCode.COST_POLICY_BLOCKED, "remote access requires explicit enablement and verified NT$0 cost/quota")

    def _read_key(self) -> str:
        try:
            resolved = self._credential_resolver.resolve()
        except Exception:
            raise LLMError(LLMErrorCode.AUTH_FAILED, "credential environment is unavailable") from None
        if resolved is None:
            raise LLMError(LLMErrorCode.AUTH_FAILED, "API key is not configured")
        return resolved.value

    def _post(self, body: bytes, api_key: str) -> _HTTPResponse:
        url = self.settings.base_url.rstrip("/") + "/chat/completions"
        request = urllib.request.Request(url, data=body, method="POST", headers={
            "Authorization": f"Bearer {api_key}", "Content-Type": "application/json",
        })
        return self._request(request)

    def _get(self, url: str, api_key: str) -> _HTTPResponse:
        request = urllib.request.Request(url, method="GET", headers={"Authorization": f"Bearer {api_key}"})
        return self._request(request)

    def _request(self, request: urllib.request.Request) -> _HTTPResponse:
        def open_read() -> tuple[int, dict[str, str], bytes]:
            with self._opener.open(request, timeout=self.settings.connect_timeout_sec) as response:
                return response.status, dict(response.headers.items()), response.read()
        def open_or_capture_error() -> tuple[int, dict[str, str], bytes]:
            try:
                return open_read()
            except urllib.error.HTTPError as exc:
                return exc.code, dict(exc.headers.items()), exc.read(64 * 1024)

        try:
            status, headers, body = _daemon_call(open_or_capture_error, self.settings.timeout_sec)
        except TimeoutError:
            raise
        if status < 200 or status >= 300:
            raise _HTTPFailure(status, headers, body)
        return _HTTPResponse(status, headers, body)


@dataclass(frozen=True)
class _HTTPResponse:
    status: int
    headers: dict[str, str]
    body: bytes


class _HTTPFailure(Exception):
    def __init__(self, status: int, headers: dict[str, str], body: bytes) -> None:
        self.status = status
        self.headers = headers
        try:
            self.payload = json.loads(body.decode("utf-8"))
        except (UnicodeError, json.JSONDecodeError):
            self.payload = {}


def _extract_content(raw: bytes) -> str:
    try:
        payload = json.loads(raw.decode("utf-8"))
        choice = payload["choices"][0]
        finish_reason = choice.get("finish_reason")
        message = choice.get("message", {})
        if finish_reason in {"content_filter", "refusal"} or (
            isinstance(message, dict) and isinstance(message.get("refusal"), str) and message["refusal"].strip()
        ):
            raise LLMError(LLMErrorCode.CONTENT_REJECTED, "provider refused or filtered the requested content")
        if finish_reason not in (None, "stop"):
            raise ValueError("completion did not finish normally")
        content = message["content"]
        if not isinstance(content, str) or not content.strip():
            raise ValueError("empty content")
        return content
    except LLMError:
        raise
    except (UnicodeError, json.JSONDecodeError, KeyError, IndexError, TypeError, ValueError, AttributeError):
        raise LLMError(LLMErrorCode.INVALID_LLM_OUTPUT, "completion response was empty or invalid") from None


def _extract_usage(raw: bytes) -> dict[str, object] | None:
    """Retain optional token usage on the adapter instance without logging it."""
    try:
        usage = json.loads(raw.decode("utf-8")).get("usage")
        return dict(usage) if isinstance(usage, dict) else None
    except (UnicodeError, json.JSONDecodeError, AttributeError, TypeError):
        return None


def _classify_http_failure(failure: _HTTPFailure) -> tuple[LLMError, float | None, bool]:
    error = failure.payload.get("error", {}) if isinstance(failure.payload, dict) else {}
    code = str(error.get("code", "")).lower() if isinstance(error, dict) else ""
    message = str(error.get("message", "")).lower() if isinstance(error, dict) else ""
    if failure.status == 401:
        return LLMError(LLMErrorCode.AUTH_FAILED, "provider rejected the API key"), None, False
    if failure.status == 403:
        return LLMError(LLMErrorCode.ACCESS_DENIED, "provider denied access"), None, False
    if failure.status == 429:
        if any(token in f"{code} {message}" for token in ("quota", "insufficient_quota", "billing", "usage_limit")):
            return LLMError(LLMErrorCode.QUOTA_EXHAUSTED, "provider quota is exhausted"), None, False
        retry_after = _retry_after(failure.headers)
        if any(token in f"{code} {message}" for token in ("rate_limit", "rate limit", "too_many_requests")):
            return LLMError(LLMErrorCode.RATE_LIMITED, "provider rate limit reached"), retry_after, True
        return LLMError(LLMErrorCode.UNKNOWN_LIMIT, "provider limit could not be classified"), None, False
    if failure.status in {400, 404} and any(
        token in code for token in ("model_not_found", "model_not_supported", "unsupported_model", "invalid_model")
    ):
        return LLMError(LLMErrorCode.MODEL_UNSUPPORTED, "configured model is not supported by the provider"), None, False
    if 500 <= failure.status <= 599:
        retryable = failure.status in {500, 502, 503, 504}
        return LLMError(LLMErrorCode.PROVIDER_SERVER_ERROR, "provider returned a server error"), None, retryable
    return LLMError(LLMErrorCode.API_ERROR, f"provider returned HTTP {failure.status}"), None, False


def _elapsed_ms(started: float) -> int:
    return max(0, round((time.monotonic() - started) * 1000))


def _safe_model_label(model: str, api_key: str, protected_texts: tuple[str, ...]) -> str:
    safe = model.isascii() and len(model) <= 200 and all(char.isalnum() or char in "_.:/-" for char in model)
    echoed = any(len(text) >= 4 and model in text for text in protected_texts)
    return model if safe and (not api_key or api_key not in model) and not echoed else "unavailable"


def _safe_provider_code(failure: _HTTPFailure) -> str | None:
    error = failure.payload.get("error", {}) if isinstance(failure.payload, dict) else {}
    value = error.get("code") if isinstance(error, dict) else None
    if not isinstance(value, str) or not 1 <= len(value) <= 80:
        return None
    allowed = {
        "invalid_api_key", "access_denied", "insufficient_quota", "quota_exceeded",
        "rate_limit_exceeded", "rate_limited", "too_many_requests", "model_not_found",
        "model_not_supported", "unsupported_model", "invalid_model",
    }
    return value if value.lower() in allowed else None


def _provider_request_id(
    headers: dict[str, str], api_key: str, protected_texts: tuple[str, ...],
) -> str | None:
    """Read only bounded request-id headers; never retain arbitrary response headers."""
    for name, value in headers.items():
        if name.lower() in {"x-request-id", "request-id"} and isinstance(value, str):
            candidate = value.strip()
            if (1 <= len(candidate) <= 100 and all(char.isalnum() or char in "_.:-" for char in candidate)
                    and (not api_key or api_key not in candidate)
                    and not any(len(candidate) >= 4 and candidate in text for text in protected_texts)):
                return candidate
    return None


def _request_message_texts(body: bytes) -> tuple[str, ...]:
    """Extract request message text only for in-memory echo rejection, never persistence."""
    try:
        payload = json.loads(body.decode("utf-8"))
        messages = payload.get("messages", ()) if isinstance(payload, dict) else ()
        return tuple(
            item["content"] for item in messages
            if isinstance(item, dict) and isinstance(item.get("content"), str)
        )
    except (UnicodeError, json.JSONDecodeError, AttributeError, TypeError):
        return ()


def _retry_after(headers: dict[str, str]) -> float | None:
    value = next((v for k, v in headers.items() if k.lower() == "retry-after"), None)
    if value is None:
        return None
    try:
        return max(0.0, float(value))
    except ValueError:
        try:
            date = parsedate_to_datetime(value)
            if date.tzinfo is None:
                date = date.replace(tzinfo=timezone.utc)
            return max(0.0, (date - datetime.now(timezone.utc)).total_seconds())
        except (TypeError, ValueError, OverflowError):
            return None


class LLMGenerationService:
    """Apply semantic review and permit at most two story regenerations."""

    def __init__(self, provider: StoryProvider,
                 semantic_reviewer: Callable[[StoryResult], tuple[str, ...]] | None = None) -> None:
        self.provider = provider
        self.semantic_reviewer = semantic_reviewer

    def generate(self, request: StoryRequest, *, authorization: RemoteAuthorization | None = None,
                 duplicate_hints: tuple[str, ...] = ()) -> StoryResult:
        """Generate up to three attempts and report semantic exhaustion safely."""
        last: StoryQualityError | None = None
        for attempt in range(3):
            story = self.provider.generate(request, authorization=authorization, duplicate_hints=duplicate_hints)
            if self.semantic_reviewer is None:
                return story
            reasons = tuple(reason for reason in self.semantic_reviewer(story) if reason)
            if not reasons:
                return story
            last = StoryQualityError(reasons)
        assert last is not None
        error = LLMError(LLMErrorCode.STORY_QUALITY_REJECTED, str(last))
        error.manual_review_required = True
        error.regeneration_attempts = 2
        raise error

    def polish_text(self, text: str, *, authorization: RemoteAuthorization | None = None,
                    cancel_event: object | None = None) -> str:
        """Return an immutable derived string or propagate cancellation/errors."""
        method = getattr(self.provider, "polish_text", None)
        if method is None:
            raise LLMError(LLMErrorCode.API_ERROR, "configured story provider does not support polish mode")
        return method(text, authorization=authorization, cancel_event=cancel_event)

    def complete_json(self, system_prompt: str, user_prompt: str, *,
                      authorization: RemoteAuthorization | None = None,
                      cancel_event: object | None = None) -> str:
        """Delegate one planning/review JSON call to the configured provider.

        Core logic: planning and structure review share the provider's
        authorization-gated ``complete_json`` channel; a provider without it
        fails loudly instead of silently skipping a stage.
        """
        method = getattr(self.provider, "complete_json", None)
        if method is None:
            raise LLMError(
                LLMErrorCode.API_ERROR,
                "configured story provider does not support planning/review calls",
            )
        return method(
            system_prompt, user_prompt,
            authorization=authorization, cancel_event=cancel_event,
        )
