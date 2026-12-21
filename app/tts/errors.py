"""Stable, provider-neutral TTS failures for the UI and job layer."""

from __future__ import annotations

import errno
import socket
import ssl
import urllib.error


def network_error_category(exc: BaseException) -> str:
    """Classify a transport failure into a safe category word for diagnostics.

    Core logic: unwrap urllib's URLError to its underlying reason and map the
    exception type/errno to one of timeout/dns/ssl/connection/network, so the
    UI and manifest can tell "could not reach Azure" apart from an Azure 5xx
    without recording the exception text, URL or any credential material.
    Key risk: exception messages can embed hostnames or proxy details, so only
    the fixed category word ever leaves this function.
    """
    reason: BaseException = exc
    seen: set[int] = set()
    while isinstance(reason, urllib.error.URLError) and isinstance(reason.reason, BaseException):
        if id(reason) in seen:
            break
        seen.add(id(reason))
        reason = reason.reason
    if isinstance(reason, (TimeoutError, socket.timeout)):
        return "timeout"
    if isinstance(reason, ssl.SSLError):
        return "ssl"
    if isinstance(reason, socket.gaierror):
        return "dns"
    if isinstance(reason, ConnectionError):
        return "connection"
    if isinstance(reason, OSError):
        if reason.errno == errno.ETIMEDOUT:
            return "timeout"
        if reason.errno in (errno.ECONNREFUSED, errno.ECONNRESET, errno.ECONNABORTED, errno.EPIPE):
            return "connection"
        if reason.errno in (errno.EHOSTUNREACH, errno.ENETUNREACH):
            return "connection"
    return "network"


class TTSError(RuntimeError):
    error_code = "TTS_ERROR"
    retryable = False

    def __init__(self, message: str = "", *, detail: str | None = None) -> None:
        """Keep the stable code plus a secret-free diagnostic detail for UI/manifest use.

        Core logic: the detail defaults to the message so callers that raise with a
        single safe sentence still produce a diagnosable record.
        Key risk: messages must never carry credentials or raw provider payloads.
        """
        super().__init__(message)
        self.detail = detail if detail is not None else message


class TTSAuthError(TTSError):
    error_code = "TTS_AUTH_ERROR"


class TTSQuotaError(TTSError):
    error_code = "TTS_QUOTA_ERROR"


class TTSRateLimitError(TTSQuotaError):
    """A temporary provider throttle may be retried within the job limit."""

    retryable = True


class TTSInvalidRequestError(TTSError):
    error_code = "TTS_INVALID_REQUEST"


class TTSValidationError(TTSError):
    error_code = "TTS_OUTPUT_INVALID"


class TTSTimeoutError(TTSError):
    error_code = "TTS_TIMEOUT"
    retryable = True


class TTSUnavailableError(TTSError):
    error_code = "TTS_UNAVAILABLE"
    retryable = True


class TTSNotEnabledError(TTSError):
    error_code = "TTS_PROVIDER_DISABLED"


class TTSUnsupportedError(TTSError):
    """The selected provider cannot honour a requested feature (e.g. Gemini
    has no phoneme markup for pronunciation overrides). Never retryable and
    never silently downgraded to another provider."""

    error_code = "TTS_UNSUPPORTED"


class TTSProcessError(TTSError):
    error_code = "TTS_PROCESS_FAILED"
    retryable = True
