"""TTS request construction, error classification, timeout and retry policy."""

from __future__ import annotations

import hashlib
import queue
import threading
import time
from pathlib import Path
from typing import Callable

from dataclasses import replace

from app.models import JobRequest, PronunciationOverride, TTSProvider, TTSRequest, TTSResult
from app.tts.errors import (
    TTSError,
    TTSAuthError,
    TTSInvalidRequestError,
    TTSQuotaError,
    TTSProcessError,
    TTSTimeoutError,
    TTSUnavailableError,
    TTSValidationError,
    network_error_category,
)
from app.tts.chunking import merge_wav_files, split_tts_request
from app.tts.providers import AZURE_HTTP_TIMEOUT_SEC, TTSAdapter, _validate_wav

# Per-chunk ceiling: the Azure HTTP timeout (120s) plus margin for writing
# and validating the WAV.  A segment's total budget scales with its chunk
# count because each chunk gets this allowance independently.
DEFAULT_SEGMENT_TIMEOUT_SEC = AZURE_HTTP_TIMEOUT_SEC + 30.0
MAX_TOTAL_ATTEMPTS = 3


def make_tts_request(
    text: str,
    job_request: JobRequest,
    provider: TTSProvider = TTSProvider.MOCK,
    *,
    pronunciation_overrides: tuple[PronunciationOverride, ...] = (),
) -> TTSRequest:
    """Carry voice, rate, and confirmed local pronunciation edits to the adapter."""
    return TTSRequest(
        text=text,
        voice_id=job_request.voice_id,
        rate=job_request.rate,
        provider=provider,
        pronunciation_overrides=pronunciation_overrides,
    )


def classify_provider_error(exc: BaseException) -> TTSError:
    """Map common adapter/provider failures to stable, UI-safe codes."""
    if isinstance(exc, TTSError):
        return exc
    status = getattr(exc, "status_code", None) or getattr(exc, "status", None)
    code = str(getattr(exc, "code", "")).upper()
    message = str(exc).lower()
    # Only the numeric status / fixed network category is recorded; the raw
    # provider message is inspected for classification but never persisted.
    http_suffix = f" (HTTP {status})" if isinstance(status, int) else ""
    if status in (401, 403) or "unauthorized" in message or "forbidden" in message:
        return TTSAuthError(f"TTS provider authentication failed{http_suffix}")
    if status == 429 or "quota" in message or "throttl" in message or "too many requests" in message:
        return TTSQuotaError(f"TTS provider quota or rate limit reached{http_suffix}")
    if "ssml" in message or "invalidargument" in code or status == 400:
        return TTSInvalidRequestError(f"TTS provider rejected the request{http_suffix}")
    if isinstance(status, int) and 500 <= status <= 599:
        return TTSUnavailableError(f"TTS provider server error (HTTP {status})")
    if isinstance(exc, TimeoutError):
        return TTSTimeoutError("TTS provider network error (timeout)")
    if isinstance(exc, (ConnectionError, OSError)):
        return TTSUnavailableError(f"TTS provider network error ({network_error_category(exc)})")
    return TTSProcessError("TTS synthesis failed")


class TTSService:
    def __init__(
        self,
        adapter: TTSAdapter,
        timeout_sec: float = DEFAULT_SEGMENT_TIMEOUT_SEC,
        max_attempts: int = MAX_TOTAL_ATTEMPTS,
        retry_delay: Callable[[int], float] | None = None,
        sleep: Callable[[float], None] = time.sleep,
    ) -> None:
        if timeout_sec <= 0:
            raise ValueError("timeout_sec must be positive")
        if not 1 <= max_attempts <= MAX_TOTAL_ATTEMPTS:
            raise ValueError("max_attempts must be between 1 and 3 total attempts")
        self.adapter = adapter
        self.timeout_sec = timeout_sec
        self.max_attempts = max_attempts
        self.retry_delay = retry_delay or (lambda attempt: min(0.25 * (2 ** (attempt - 1)), 1.0))
        self.sleep = sleep

    def synthesize_segment(
        self,
        request: TTSRequest,
        output_path: Path,
        *,
        progress: Callable[[int, int], None] | None = None,
    ) -> TTSResult:
        """Synthesize one segment, chunking long text into ~500-char pieces.

        Each chunk is retried independently, so a transient failure only
        redoes its own chunk; chunk WAVs are concatenated into the segment
        artifact.  ``progress(done_chunks, total_chunks)`` fires after each
        chunk completes.

        Gemini requests are never split into ~500-char chunks (specs/42):
        the caller already grouped the text at paragraph boundaries, and
        spliced small pieces drift in voice/loudness.
        """
        target = Path(output_path)
        if request.provider is TTSProvider.GEMINI:
            result = self._synthesize_one(request, target)
            if progress is not None:
                progress(1, 1)
            return result
        chunks = split_tts_request(request)
        if len(chunks) == 1:
            result = self._synthesize_one(request, target)
            if progress is not None:
                progress(1, 1)
            return result
        target.parent.mkdir(parents=True, exist_ok=True)
        chunk_paths: list[Path] = []
        cache_keys: list[str] = []
        try:
            for chunk in chunks:
                chunk_path = target.with_name(
                    f".{target.stem}.chunk{chunk.index}.{threading.get_ident()}.tmp.wav"
                )
                chunk_request = chunk.request
                if chunk.pause_extra_ms:
                    chunk_request = replace(
                        chunk_request,
                        trailing_silence_ms=min(5000, max(chunk_request.trailing_silence_ms, chunk.pause_extra_ms)),
                    )
                result = self._synthesize_one(chunk_request, chunk_path)
                chunk_paths.append(chunk_path)
                cache_keys.append(result.cache_key)
                if progress is not None:
                    progress(chunk.index + 1, len(chunks))
            duration = merge_wav_files(chunk_paths, target)
        finally:
            for chunk_path in chunk_paths:
                chunk_path.unlink(missing_ok=True)
        combined_key = hashlib.sha256("\n".join(cache_keys).encode("utf-8")).hexdigest()
        return TTSResult(str(target), duration, combined_key, None)

    def _synthesize_one(self, request: TTSRequest, output_path: Path) -> TTSResult:
        """Synthesize one chunk; each attempt gets an isolated temporary WAV."""
        target = Path(output_path)
        target.parent.mkdir(parents=True, exist_ok=True)
        last_error: TTSError | None = None
        transient_attempt = 0
        # Gemini is paid and a timeout/5xx may already have billed: never
        # auto-retry it (specs/42); manual re-synthesis re-confirms cost.
        attempts = 1 if request.provider is TTSProvider.GEMINI else self.max_attempts
        while transient_attempt < attempts:
            transient_attempt += 1
            attempt = transient_attempt
            staged = target.with_name(f".{target.stem}.{threading.get_ident()}.{attempt}.tmp.wav")
            try:
                result = self._call_with_timeout(request, staged)
                duration = _validate_wav(staged)
                # Provider paths may differ; persist the validated staged artifact atomically.
                staged.replace(target)
                return TTSResult(str(target), duration, result.cache_key, result.provider_request_id)
            except BaseException as exc:
                error = classify_provider_error(exc)
                last_error = error
                try:
                    staged.unlink(missing_ok=True)
                except OSError:
                    pass
                if not error.retryable or transient_attempt >= attempts:
                    raise error from exc
                self.sleep(self.retry_delay(transient_attempt))
        assert last_error is not None
        raise last_error

    def _call_with_timeout(self, request: TTSRequest, output_path: Path) -> TTSResult:
        result_queue: queue.Queue[tuple[bool, object]] = queue.Queue(maxsize=1)

        def invoke() -> None:
            try:
                result_queue.put((True, self.adapter.synthesize(request, output_path)))
            except BaseException as exc:
                result_queue.put((False, exc))

        worker = threading.Thread(target=invoke, name="dreamstory-tts-segment", daemon=True)
        worker.start()
        try:
            succeeded, result = result_queue.get(timeout=self.timeout_sec)
        except queue.Empty as exc:
            def remove_late_output() -> None:
                worker.join()
                try:
                    output_path.unlink(missing_ok=True)
                except OSError:
                    pass

            threading.Thread(target=remove_late_output, name="dreamstory-tts-timeout-cleanup", daemon=True).start()
            raise TTSTimeoutError(f"TTS segment exceeded its {self.timeout_sec:g} second time limit") from exc
        if succeeded:
            if not isinstance(result, TTSResult):
                raise TTSValidationError("TTS adapter returned an invalid result")
            return result
        assert isinstance(result, BaseException)
        raise result
