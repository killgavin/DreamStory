"""Atomic file replacement with a bounded retry for transient sharing violations.

`os.replace` is an atomic rename on NTFS, but on Windows a freshly written
``.tmp`` file can be temporarily locked by a third-party scanner (observed:
PC-cillin antivirus, and also Windows Search/Defender indexers). While such a
handle is open, the rename fails with a sharing violation (``WinError 32``) or
an access denial (``WinError 5``) even though the operation itself is valid.
A single long import job performs hundreds of manifest/checksum writes, so a
per-call failure rate of roughly 1/1500 is enough to abort a run at a random
segment index. A short bounded retry absorbs that window.

Key risk: retrying must never mask a real failure or leak temporary files.
Only `PermissionError` and `OSError` carrying ``winerror`` 5 or 32 are retried,
and only while attempts remain; every other `OSError` (missing source, read-only
volume, cross-device move, ...) is re-raised on the first call without sleeping.
This helper deliberately does not unlink or otherwise clean up either path:
callers own their temp-file cleanup semantics and simply re-raise.
"""

from __future__ import annotations

import os
import time

# WinError 5: access denied, WinError 32: file in use by another process.
_TRANSIENT_WINERRORS = frozenset({5, 32})

# Delay grows as base_delay * 2**n and the exponent is capped so that callers
# raising `attempts` cannot produce long, unbounded backoffs.
_MAX_BACKOFF_EXPONENT = 4


def _is_transient(exc: OSError) -> bool:
    if isinstance(exc, PermissionError):
        return True
    winerror = getattr(exc, "winerror", None)
    return winerror is not None and winerror in _TRANSIENT_WINERRORS


def replace_atomically(
    src: str | os.PathLike,
    dst: str | os.PathLike,
    *,
    attempts: int = 5,
    base_delay: float = 0.02,
    sleep=time.sleep,
) -> None:
    """`os.replace(src, dst)` retried on transient Windows sharing violations."""
    if attempts < 1:
        raise ValueError("attempts must be at least 1")
    if base_delay < 0:
        raise ValueError("base_delay must not be negative")
    for attempt in range(attempts):
        try:
            os.replace(src, dst)
            return
        except OSError as exc:
            if attempt + 1 >= attempts or not _is_transient(exc):
                raise
        sleep(base_delay * 2 ** min(attempt, _MAX_BACKOFF_EXPONENT))
