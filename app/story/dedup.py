"""Privacy-preserving duplicate hints based on normalized title/summary hashes."""

from __future__ import annotations

import hashlib
import re
import unicodedata
from collections.abc import Iterable


def content_hash(text: str) -> str:
    """Return a stable SHA-256 digest without retaining the source text."""
    normalized = unicodedata.normalize("NFKC", text).casefold()
    normalized = re.sub(r"\s+", " ", normalized).strip()
    return hashlib.sha256(normalized.encode("utf-8")).hexdigest()


def duplicate_hints(titles: Iterable[str] = (), summaries: Iterable[str] = ()) -> tuple[str, ...]:
    """Create separate title and summary digests for prompt-only deduplication."""
    return tuple(
        [f"title_sha256:{content_hash(value)}" for value in titles if value.strip()]
        + [f"summary_sha256:{content_hash(value)}" for value in summaries if value.strip()]
    )
