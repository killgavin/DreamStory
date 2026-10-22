"""Text-to-speech adapters and segment orchestration."""

from app.tts.errors import TTSAuthError, TTSQuotaError, TTSTimeoutError, TTSValidationError
from app.tts.providers import AzureTTSAdapter, MockTTSAdapter, TTSAdapter, build_azure_ssml
from app.tts.service import TTSService, make_tts_request

__all__ = [
    "AzureTTSAdapter",
    "MockTTSAdapter",
    "TTSAdapter",
    "TTSAuthError",
    "TTSQuotaError",
    "TTSService",
    "TTSTimeoutError",
    "TTSValidationError",
    "build_azure_ssml",
    "make_tts_request",
]
