"""Stable, provider-neutral TTS failures for the UI and job layer."""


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


class TTSProcessError(TTSError):
    error_code = "TTS_PROCESS_FAILED"
    retryable = True
