"""Stable, provider-neutral TTS failures for the UI and job layer."""


class TTSError(RuntimeError):
    error_code = "TTS_ERROR"
    retryable = False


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
