"""OpenAI-compatible Chat Completions adapter with fail-closed cost gates."""

from __future__ import annotations

import json
import queue
import socket
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime
from enum import StrEnum
from typing import Callable, Protocol
from uuid import uuid4

from app.config.settings import LLMSettings
from app.models import (
    PronunciationAnalysisChunk,
    PronunciationCandidate,
    PronunciationCandidateState,
    StoryRequest,
    StoryResult,
)
from app.security.llm_credentials import LLMCredentialResolver
from app.story.validation import StoryQualityError, StoryValidationError, StoryValidator, story_generation_prompt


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
    API_ERROR = "API_ERROR"
    STORY_QUALITY_REJECTED = "STORY_QUALITY_REJECTED"
    CANCELLED = "CANCELLED"


class LLMError(RuntimeError):
    """Safe, UI-friendly LLM error that never includes request secrets."""

    def __init__(self, code: LLMErrorCode, message: str) -> None:
        self.code = code
        # The detail is the provider-neutral explanation only; request/response payloads stay out.
        self.detail = message
        super().__init__(f"{code.value}: {message}")


@dataclass(frozen=True)
class RemoteAuthorization:
    """One-call user authorization and verified billing facts, never inferred."""

    user_enabled: bool
    target_host: str
    quota_policy_verified: bool
    estimated_cost_twd: float | None
    per_story_budget_twd: float = 0.0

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


def _daemon_call(function: Callable[[], bytes], timeout_sec: float) -> bytes:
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
        raise TimeoutError("LLM total timeout exceeded")
    ok, value = results.get_nowait()
    if ok:
        return value  # type: ignore[return-value]
    raise value  # type: ignore[misc]


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    """Prevent forwarding a Bearer token through redirects."""

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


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
        self._opener = opener or urllib.request.build_opener(_NoRedirect())
        self.temperature = temperature
        self.last_usage: dict[str, object] | None = None
        self.last_request_id: str | None = None

    def generate(self, request: StoryRequest, *, authorization: RemoteAuthorization | None = None,
                 duplicate_hints: tuple[str, ...] = ()) -> StoryResult:
        """Generate and locally validate one story, retrying only transient errors."""
        self._require_authorization(authorization)
        api_key = self._read_key()
        body = json.dumps({
            "model": self.settings.model,
            "messages": [
                {"role": "system", "content": story_generation_prompt(request, duplicate_hints)},
                {"role": "user", "content": "請依照系統要求創作故事，並只輸出 JSON。"},
            ],
            "temperature": self.temperature,
        }, ensure_ascii=False).encode("utf-8")
        content = self._complete(body, api_key, authorization=authorization)
        try:
            return StoryValidator().parse(content)
        except StoryValidationError:
            raise LLMError(LLMErrorCode.INVALID_LLM_OUTPUT, "model output did not match the story contract") from None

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
        last_error: LLMError | None = None
        self.last_usage = None
        self.last_request_id = str(uuid4())
        for attempt in range(3):
            try:
                if authorization is not None:
                    self._require_authorization(authorization)
                self._check_cancelled(cancel_event)
                raw = self._post(body, api_key)
                self.last_usage = _extract_usage(raw)
                return _extract_content(raw)
            except _HTTPFailure as failure:
                mapped, _retry_after_value, retryable = _classify_http_failure(failure)
                if not retryable or attempt == 2:
                    raise mapped from None
                # Keep the contract's bounded 2s/5s backoff independent of provider headers.
                self._sleep(2.0 if attempt == 0 else 5.0)
                last_error = mapped
            except TimeoutError:
                last_error = LLMError(LLMErrorCode.TIMEOUT, "LLM request timed out")
                if attempt == 2:
                    raise last_error from None
                self._sleep(2.0 if attempt == 0 else 5.0)
            except (urllib.error.URLError, socket.timeout, OSError) as exc:
                reason_type = type(exc.reason).__name__ if isinstance(exc, urllib.error.URLError) else type(exc).__name__
                last_error = LLMError(LLMErrorCode.NETWORK_ERROR, f"LLM network request failed ({reason_type})")
                if attempt == 2:
                    raise last_error from None
                self._sleep(2.0 if attempt == 0 else 5.0)
        raise last_error or LLMError(LLMErrorCode.API_ERROR, "LLM request failed")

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
            raw = self._get(url, api_key)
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

    def _post(self, body: bytes, api_key: str) -> bytes:
        url = self.settings.base_url.rstrip("/") + "/chat/completions"
        request = urllib.request.Request(url, data=body, method="POST", headers={
            "Authorization": f"Bearer {api_key}", "Content-Type": "application/json",
        })
        return self._request(request)

    def _get(self, url: str, api_key: str) -> bytes:
        request = urllib.request.Request(url, method="GET", headers={"Authorization": f"Bearer {api_key}"})
        return self._request(request)

    def _request(self, request: urllib.request.Request) -> bytes:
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
        return body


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
        if finish_reason not in (None, "stop"):
            raise ValueError("completion did not finish normally")
        content = choice["message"]["content"]
        if not isinstance(content, str) or not content.strip():
            raise ValueError("empty content")
        return content
    except (UnicodeError, json.JSONDecodeError, KeyError, IndexError, TypeError, ValueError):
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
    if failure.status in {500, 502, 503, 504}:
        return LLMError(LLMErrorCode.API_ERROR, "provider had a temporary server error"), None, True
    return LLMError(LLMErrorCode.API_ERROR, f"provider returned HTTP {failure.status}"), None, False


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
