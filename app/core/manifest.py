"""Atomic, schema-versioned manifest persistence."""

from __future__ import annotations

import json
import os
import tempfile
from pathlib import Path

from app.core.atomic import replace_atomically
from app.models import JobManifest


class ManifestError(ValueError):
    pass


def write_manifest(manifest: JobManifest, path: str | Path) -> Path:
    target = Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    data = json.dumps(manifest.to_dict(), ensure_ascii=False, indent=2).encode("utf-8")
    fd, temp_name = tempfile.mkstemp(prefix=f".{target.name}.", suffix=".tmp", dir=target.parent)
    try:
        with os.fdopen(fd, "wb") as stream:
            stream.write(data)
            stream.flush()
            os.fsync(stream.fileno())
        replace_atomically(temp_name, target)
    except OSError:
        try:
            os.unlink(temp_name)
        except OSError:
            pass
        raise
    return target


def read_manifest(path: str | Path) -> JobManifest:
    try:
        value = json.loads(Path(path).read_text(encoding="utf-8"))
        if not isinstance(value, dict):
            raise ValueError("manifest root must be an object")
        return JobManifest.from_dict(value)
    except (OSError, UnicodeError, json.JSONDecodeError, KeyError, TypeError, ValueError) as exc:
        raise ManifestError("manifest is missing, corrupt, or has an unsupported schema") from exc
