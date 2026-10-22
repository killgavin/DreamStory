"""Strict text loading, immutable source persistence and lossless chunking."""

from __future__ import annotations

import hashlib
import os
from dataclasses import dataclass
from pathlib import Path


class ImportErrorDetail(ValueError):
    """Raised when a source cannot be read without silently changing text."""


@dataclass(frozen=True)
class TextChunk:
    index: int
    text: str
    start: int
    end: int
    sha256: str


def sha256_text(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def read_txt(path: str | Path, *, block_size: int = 1024 * 1024) -> str:
    """Read UTF-8/UTF-8 BOM incrementally; reject malformed UTF-8."""
    decoder = __import__("codecs").getincrementaldecoder("utf-8-sig")(errors="strict")
    parts: list[str] = []
    try:
        with Path(path).open("rb") as stream:
            while block := stream.read(block_size):
                parts.append(decoder.decode(block, final=False))
            parts.append(decoder.decode(b"", final=True))
    except UnicodeDecodeError as exc:
        raise ImportErrorDetail("TXT must be valid UTF-8 or UTF-8 BOM") from exc
    except OSError as exc:
        raise ImportErrorDetail("TXT source could not be read") from exc
    return "".join(parts)


def load_text_source(path: str | Path) -> str:
    """Strictly reload a previously persisted UTF-8 source file."""
    try:
        return Path(path).read_bytes().decode("utf-8", errors="strict")
    except UnicodeDecodeError as exc:
        raise ImportErrorDetail("persisted source is not valid UTF-8") from exc
    except OSError as exc:
        raise ImportErrorDetail("persisted source could not be read") from exc


def persist_source(text: str, directory: str | Path, *, filename: str = "source.txt") -> Path:
    """Create a source file once; an existing file is never overwritten."""
    if not isinstance(text, str):
        raise ImportErrorDetail("source content must be text")
    target_dir = Path(directory)
    target_dir.mkdir(parents=True, exist_ok=True)
    target = target_dir / filename
    payload = text.encode("utf-8")
    try:
        with target.open("xb") as stream:
            stream.write(payload)
            stream.flush()
            os.fsync(stream.fileno())
    except FileExistsError as exc:
        raise ImportErrorDetail("immutable source already exists") from exc
    except OSError as exc:
        raise ImportErrorDetail("source could not be persisted") from exc
    return target.resolve()


def _preferred_boundary(text: str, start: int, hard_end: int, min_end: int) -> int:
    """Prefer paragraph/sentence boundaries without dropping boundary chars."""
    for separators in ("\n\n", "\n", "。！？!?；;", "，,、 "):
        found = -1
        for position in range(min_end, hard_end):
            if text[position] in separators:
                found = position + 1
        if found > start:
            return found
    return hard_end


def segment_text(text: str, max_chars: int) -> tuple[TextChunk, ...]:
    """Split into bounded, contiguous slices whose concatenation is exact."""
    if not isinstance(max_chars, int) or isinstance(max_chars, bool) or max_chars < 1:
        raise ValueError("max_chars must be a positive integer")
    if not text:
        return ()
    chunks: list[TextChunk] = []
    start = 0
    while start < len(text):
        hard_end = min(start + max_chars, len(text))
        min_end = start + max(1, max_chars // 2)
        end = hard_end if hard_end == len(text) else _preferred_boundary(text, start, hard_end, min_end)
        chunk = text[start:end]
        chunks.append(TextChunk(len(chunks), chunk, start, end, sha256_text(chunk)))
        start = end
    if "".join(item.text for item in chunks) != text:
        raise AssertionError("segmenter did not preserve source text")
    return tuple(chunks)
