"""Sentence-aware TTS text chunking and WAV concatenation.

Long story segments sent to Azure in one request can exceed the HTTP
timeout while the service synthesizes several minutes of audio.  Splitting
into ~500-character chunks keeps each request small, lets a failure retry
only its own chunk, and makes the cross-job TTS cache reusable per chunk.
"""

from __future__ import annotations

import wave
from dataclasses import dataclass, replace
from pathlib import Path

from app.models import PronunciationOverride, TTSProsodySpan, TTSProvider, TTSRequest
from app.tts.errors import TTSValidationError

MAX_TTS_CHUNK_CHARS = 500

_SENTENCE_ENDERS = "。！？!?…"
_CLOSERS = "」』）)】〉》”’\"'"
_CLAUSE_BREAKS = "，、；：,;:"


@dataclass(frozen=True)
class TTSChunk:
    """One synthesis chunk with its offsets in the original segment text."""

    index: int
    start: int
    end: int
    request: TTSRequest
    #: Sentence-prosody pause landing exactly on this chunk boundary; the
    #: caller adds it to the chunk trailing silence instead of an SSML
    #: break, so it never stacks with Tailing-exact.
    pause_extra_ms: int = 0

    @property
    def text(self) -> str:
        return self.request.text


def _sentence_bounds(text: str) -> list[tuple[int, int]]:
    """Split into sentence spans, keeping enders and closing quotes attached."""
    bounds: list[tuple[int, int]] = []
    start = 0
    index = 0
    while index < len(text):
        if text[index] in _SENTENCE_ENDERS or text[index] == "\n":
            end = index + 1
            while end < len(text) and text[end] in _CLOSERS:
                end += 1
            bounds.append((start, end))
            start = end
            index = end
        else:
            index += 1
    if start < len(text):
        bounds.append((start, len(text)))
    return bounds


def _adjust_for_overrides(
    cut: int, floor: int, overrides: tuple[PronunciationOverride, ...]
) -> int:
    """Move a cut so it never lands inside an active pronunciation override."""
    for item in overrides:
        if item.active and item.start < cut < item.end:
            return item.start if item.start > floor else item.end
    return cut


def _split_long_span(
    text: str,
    start: int,
    end: int,
    max_chars: int,
    overrides: tuple[PronunciationOverride, ...],
) -> list[tuple[int, int]]:
    """Split an over-long sentence at clause punctuation, else hard-cut."""
    spans: list[tuple[int, int]] = []
    cursor = start
    while end - cursor > max_chars:
        limit = cursor + max_chars
        cut = -1
        for pos in range(limit, cursor, -1):
            if text[pos - 1] in _CLAUSE_BREAKS:
                cut = pos
                break
        if cut <= cursor:
            cut = limit
        cut = _adjust_for_overrides(cut, cursor, overrides)
        if cut <= cursor:  # override longer than a chunk: keep it whole
            cut = min(end, max(limit, cut))
        spans.append((cursor, cut))
        cursor = cut
    if cursor < end:
        spans.append((cursor, end))
    return spans


def split_tts_request(
    request: TTSRequest, max_chars: int = MAX_TTS_CHUNK_CHARS
) -> list[TTSChunk]:
    """Split a request into sentence-aware chunks of at most ``max_chars``.

    Sentences are never cut unless a single sentence exceeds the limit, in
    which case clause punctuation is preferred and a hard cut is the last
    resort.  Whitespace-only spans are dropped.  Active pronunciation
    overrides are remapped to chunk-local offsets; a boundary is moved so
    an override is never split across chunks.  Short requests return one
    chunk carrying the original request object unchanged.
    """
    if max_chars <= 0:
        raise ValueError("max_chars must be positive")
    text = request.text
    overrides = tuple(item for item in request.pronunciation_overrides if item.active)
    if len(text) <= max_chars:
        return [TTSChunk(0, 0, len(text), request)]

    spans: list[tuple[int, int]] = []
    current: tuple[int, int] | None = None
    for start, end in _sentence_bounds(text):
        if not text[start:end].strip():
            continue
        if end - start > max_chars:
            if current is not None:
                spans.append(current)
                current = None
            spans.extend(_split_long_span(text, start, end, max_chars, overrides))
        elif current is None:
            current = (start, end)
        elif end - current[0] <= max_chars:
            current = (current[0], end)
        else:
            spans.append(current)
            current = (start, end)
    if current is not None:
        spans.append(current)
    if not spans:  # whitespace-only text: keep original behaviour
        return [TTSChunk(0, 0, len(text), request)]

    chunks: list[TTSChunk] = []
    for start, end in spans:
        local = tuple(
            replace(item, start=item.start - start, end=item.end - start)
            for item in overrides
            if start <= item.start and item.end <= end
        )
        local_spans = []
        pause_extra = 0
        for span in request.prosody_spans:
            if span.end <= start or span.start >= end:
                continue
            clipped_start = max(span.start, start) - start
            clipped_end = min(span.end, end) - start
            pause = span.pause_after_ms if span.end < end else 0
            if span.end == end and end < len(text):
                pause_extra = max(pause_extra, span.pause_after_ms)
            local_spans.append(TTSProsodySpan(
                clipped_start, clipped_end, span.rate, span.pitch_percent,
                pause_after_ms=pause,
                contour=span.contour if span.start >= start and span.end <= end else None,
            ))
        chunk_request = replace(
            request, text=text[start:end], pronunciation_overrides=local,
            prosody_spans=tuple(local_spans),
        )
        chunks.append(TTSChunk(len(chunks), start, end, chunk_request, pause_extra))
    return chunks


def merge_wav_files(sources: list[Path], destination: Path) -> float:
    """Concatenate PCM WAV files with identical parameters; return duration."""
    if not sources:
        raise TTSValidationError("no TTS chunk audio to merge")
    destination = Path(destination)
    destination.parent.mkdir(parents=True, exist_ok=True)
    params = None
    total_frames = 0
    staged = destination.with_name(f".{destination.stem}.merge.tmp.wav")
    try:
        with wave.open(str(staged), "wb") as output:
            for source in sources:
                with wave.open(str(source), "rb") as chunk:
                    chunk_params = (
                        chunk.getnchannels(),
                        chunk.getsampwidth(),
                        chunk.getframerate(),
                    )
                    if params is None:
                        params = chunk_params
                        output.setnchannels(params[0])
                        output.setsampwidth(params[1])
                        output.setframerate(params[2])
                    elif chunk_params != params:
                        raise TTSValidationError(
                            "TTS chunk audio parameters do not match"
                        )
                    frames = chunk.getnframes()
                    total_frames += frames
                    output.writeframes(chunk.readframes(frames))
        if params is None or total_frames <= 0:
            raise TTSValidationError("TTS chunk audio is empty")
        staged.replace(destination)
    except BaseException:
        staged.unlink(missing_ok=True)
        raise
    return total_frames / params[2]


@dataclass(frozen=True)
class GeminiGroup:
    """One Gemini synthesis call: whole story, or a paragraph-boundary group."""

    segment_indices: tuple[int, ...]
    text: str


def gemini_groups(
    segment_texts: list[str] | tuple[str, ...], max_chars: int = 6000
) -> list[GeminiGroup]:
    """Group segments for whole-story Gemini synthesis (specs/42).

    The whole story is one call when it fits ``max_chars``; longer stories
    split only at segment (paragraph) boundaries into the fewest large
    groups. A single segment longer than the limit is split sentence-aware
    at the same large limit -- never into ~500-char Azure chunks, which
    measurably drift in voice/loudness when spliced. Segment indices may
    repeat only for such an oversize single segment.
    """
    if max_chars <= 0:
        raise ValueError("max_chars must be positive")
    groups: list[GeminiGroup] = []
    current: list[int] = []
    current_len = 0

    def flush() -> None:
        nonlocal current, current_len
        if current:
            groups.append(
                GeminiGroup(
                    tuple(current),
                    "\n\n".join(segment_texts[index] for index in current),
                )
            )
            current = []
            current_len = 0

    for index, text in enumerate(segment_texts):
        if len(text) > max_chars:
            flush()
            request = TTSRequest(
                text=text, voice_id="Achernar", provider=TTSProvider.GEMINI
            )
            for chunk in split_tts_request(request, max_chars=max_chars):
                groups.append(GeminiGroup((index,), chunk.text))
            continue
        added = len(text) if not current else current_len + 2 + len(text)
        if current and added > max_chars:
            flush()
            added = len(text)
        current.append(index)
        current_len = added
    flush()
    return groups


def estimate_gemini_calls(text: str, max_chars: int = 6000) -> int:
    """Estimate Gemini calls for confirmation dialogs from editor text."""
    paragraphs = [part for part in text.split("\n\n") if part.strip()]
    if not paragraphs:
        return 1
    return max(1, len(gemini_groups(paragraphs, max_chars=max_chars)))
