"""Content-addressed cache helpers with checksum validation."""

from __future__ import annotations

import hashlib
import json
import os
import shutil
import tempfile
import threading
from collections.abc import Iterable
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable, Mapping

from app.core.atomic import replace_atomically
from app.models import JobManifest, JobRequest, NarrativeStyle, ProcessingMode, SourceType, StoryKind
from app.tts.duration import NEW_WORK_PACING_POLICY, pacing_policy_for_prompt_version

#: Imported-text jobs (PASTE/TXT) are not shaped by any story prompt, so their
#: identity keeps the historical default value. This keeps their shared cache
#: reachable across a new-work prompt-version bump.
_IMPORT_PROMPT_IDENTITY = "v2"


def canonical_hash(value: Mapping[str, Any] | list[Any] | tuple[Any, ...]) -> str:
    payload = json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode("utf-8")
    return hashlib.sha256(payload).hexdigest()


def revision_story_key(
    base_key: str,
    *,
    attempt: int,
    notes: Iterable[str] = (),
    previous_digest: str | None = None,
) -> str:
    """Build revised-draft identity while keeping the legacy shape intact.

    Core logic: base/attempt/notes keep the historical identity; the previous
    draft digest joins only when a previous draft actually fed the prompt, so a
    pre-existing revised key is untouched and a different previous draft can
    never reuse another draft's cache entry.
    """
    identity: dict[str, Any] = {"base": base_key, "attempt": attempt, "notes": list(notes)}
    if previous_digest is not None:
        identity["previous_draft"] = previous_digest
    return canonical_hash(identity)


def file_sha256(path: str | Path) -> str:
    digest = hashlib.sha256()
    with Path(path).open("rb") as stream:
        while block := stream.read(1024 * 1024):
            digest.update(block)
    return digest.hexdigest()


def validated_cache_file(path: str | Path, expected_sha256: str | None = None) -> bool:
    candidate = Path(path)
    try:
        if not candidate.is_file() or candidate.stat().st_size <= 0:
            return False
        return expected_sha256 is None or file_sha256(candidate) == expected_sha256
    except OSError:
        return False


@dataclass(frozen=True)
class CacheResolution:
    cache_key: str
    path: Path
    hit: bool


class CrossJobCache:
    """Content-addressed story/TTS artifact cache with per-job key references.

    Factories are invoked only after a checksum-validated cache miss. Story
    factories return JSON/text bytes; TTS factories may return a path so large
    audio files are streamed into the cache without loading them into memory.
    """

    def __init__(self, root: str | Path, jobs_dir: str | Path):
        self.root = Path(root)
        self.jobs_dir = Path(jobs_dir)
        self._lock = threading.RLock()

    @staticmethod
    def story_key(
        request: JobRequest,
        *,
        input_sha256: str | None = None,
        prompt_version: str | None = None,
        model_version: str = "",
        processor_version: str = "v1",
        research_digest: str | None = None,
        generation_flow_version: str | None = None,
        plan_digest: str | None = None,
    ) -> str:
        """Build story identity, including rate only when it changes generation guidance.

        Core logic: the story kind and (for idiom jobs) the research-evidence
        digest are part of the identity so an original bedtime story, a
        differently-grounded idiom story, or the same idiom with a corrected
        source can never share a cached draft. For PROMPT/GENERATE jobs the
        resolved pacing policy decides whether rate and policy identity join the
        key: new-work (250) jobs carry both, so a pacing change can never read a
        draft targeted at the legacy 180 baseline.
        Key risk: omitted values must reproduce the legacy key exactly, so the
        legacy keys keep their historical shape (v1 and legacy idiom: no rate;
        v2: rate only, never ``pacing_policy``).
        """
        if input_sha256 is None:
            if request.source_type is not SourceType.PROMPT and not request.content:
                raise ValueError("input_sha256 is required for persisted imported sources")
            input_sha256 = hashlib.sha256(request.content.encode("utf-8")).hexdigest()
        selected_prompt_version = prompt_version or request.prompt_version
        # ``prompt_version`` only shapes PROMPT/GENERATE story prompts. Imported
        # POLISH/DIRECT work is pinned to the historical default value so that
        # raising the new-work prompt version cannot silently orphan already
        # cached import results (the key stays byte-identical to the previous
        # release for those jobs).
        is_prompt_generation = (
            request.source_type is SourceType.PROMPT
            and request.processing_mode is ProcessingMode.GENERATE
        )
        identity = {
            "source_type": request.source_type.value,
            "processing_mode": request.processing_mode.value,
            "input_sha256": input_sha256,
            "duration_min": request.duration_min,
            "locale": request.locale,
            "prompt_version": selected_prompt_version if is_prompt_generation else _IMPORT_PROMPT_IDENTITY,
            "model_version": model_version,
            "processor_version": processor_version,
        }
        # The plan -> write -> review flow carries its own identity so a
        # planned draft can never be served for a pre-planning request (or
        # vice versa). Omitted values keep every legacy key byte-identical;
        # prompt_version="v3" keeps its pacing meaning either way.
        if generation_flow_version is not None:
            identity["generation_flow_version"] = generation_flow_version
        if plan_digest is not None:
            identity["plan_digest"] = plan_digest
        if request.story_kind is StoryKind.IDIOM:
            identity["story_kind"] = StoryKind.IDIOM.value
            identity["research_digest"] = research_digest or "unverified"
            # General idiom style is the historical identity; only the new
            # bedtime variant needs a discriminator to keep its prompt/result
            # isolated without changing any pre-style cache key.
            if request.effective_narrative_style is NarrativeStyle.BEDTIME:
                identity["narrative_style"] = NarrativeStyle.BEDTIME.value
        if request.source_type is SourceType.PROMPT and request.processing_mode is ProcessingMode.GENERATE:
            pacing_policy = pacing_policy_for_prompt_version(
                selected_prompt_version,
                story_kind=request.story_kind.value,
            )
            # Only the new-work policy carries both rate and policy identity.
            # Legacy v1 and legacy idiom keys stay byte-identical (no rate at
            # all); legacy v2 keys keep their historical rate-only identity.
            if pacing_policy.version == NEW_WORK_PACING_POLICY.version:
                identity["generation_rate"] = request.rate
                identity["pacing_policy"] = pacing_policy.version
            elif selected_prompt_version == "v2":
                identity["generation_rate"] = request.rate
        return canonical_hash(identity)

    @classmethod
    def story_key_for_manifest(
        cls,
        manifest: JobManifest,
        *,
        prompt_version: str | None = None,
        model_version: str = "",
        processor_version: str = "v1",
        research_digest: str | None = None,
        generation_flow_version: str | None = None,
        plan_digest: str | None = None,
    ) -> str:
        return cls.story_key(
            manifest.request,
            input_sha256=manifest.source_content_sha256,
            prompt_version=prompt_version,
            model_version=model_version,
            processor_version=processor_version,
            research_digest=research_digest,
            generation_flow_version=generation_flow_version,
            plan_digest=plan_digest,
        )

    @staticmethod
    def tts_key(
        text: str,
        *,
        voice_id: str,
        rate: float,
        pitch: float = 0.0,
        provider: str = "mock",
        parameters: Mapping[str, Any] | None = None,
        version: str = "v1",
        pronunciation_digest: str | None = None,
    ) -> str:
        payload = {
            "text_sha256": hashlib.sha256(text.encode("utf-8")).hexdigest(),
            "voice_id": voice_id,
            "rate": rate,
            "pitch": pitch,
            "provider": provider,
            "parameters": parameters or {},
            "version": version,
        }
        if pronunciation_digest is not None:
            payload["pronunciation_digest"] = pronunciation_digest
        return canonical_hash(payload)

    def _artifact_path(self, kind: str, key: str) -> Path:
        if kind not in {"story", "tts"} or len(key) != 64 or any(ch not in "0123456789abcdef" for ch in key):
            raise ValueError("unsupported cache kind or key")
        return self.root / kind / f"{key}.cache"

    def _valid_path(self, kind: str, key: str) -> Path | None:
        artifact = self._artifact_path(kind, key)
        try:
            expected = artifact.with_suffix(".sha256").read_text(encoding="ascii")
        except OSError:
            return None
        return artifact if validated_cache_file(artifact, expected) else None

    def get(self, kind: str, key: str) -> CacheResolution | None:
        with self._lock:
            path = self._valid_path(kind, key)
            return CacheResolution(key, path, True) if path else None

    def _put(self, kind: str, key: str, source: bytes | Path) -> Path:
        destination = self._artifact_path(kind, key)
        destination.parent.mkdir(parents=True, exist_ok=True)
        existing = self._valid_path(kind, key)
        if existing:
            return existing
        fd, temp_name = tempfile.mkstemp(prefix=f".{key}.", suffix=".tmp", dir=destination.parent)
        temp = Path(temp_name)
        try:
            with os.fdopen(fd, "wb") as target:
                if isinstance(source, bytes):
                    target.write(source)
                else:
                    source_path = Path(source)
                    with source_path.open("rb") as original:
                        shutil.copyfileobj(original, target, length=1024 * 1024)
                target.flush()
                os.fsync(target.fileno())
            if temp.stat().st_size == 0:
                raise ValueError("cache artifacts cannot be empty")
            digest = file_sha256(temp)
            replace_atomically(temp, destination)
            checksum = destination.with_suffix(".sha256")
            fd, checksum_temp_name = tempfile.mkstemp(prefix=f".{key}.", suffix=".sha256.tmp", dir=destination.parent)
            with os.fdopen(fd, "w", encoding="ascii") as stream:
                stream.write(digest)
                stream.flush()
                os.fsync(stream.fileno())
            replace_atomically(checksum_temp_name, checksum)
            return destination
        except BaseException:
            try:
                temp.unlink(missing_ok=True)
            except OSError:
                pass
            raise

    def record_reference(self, job_id: str, kind: str, key: str, *, segment_index: int | None = None, chunk_index: int | None = None) -> None:
        """Record cache keys next to a job manifest without storing story text."""
        if kind not in {"story", "tts"}:
            raise ValueError("unsupported cache kind")
        path = self.jobs_dir / job_id / "cache-refs.json"
        with self._lock:
            try:
                refs = json.loads(path.read_text(encoding="utf-8"))
            except (OSError, ValueError, TypeError):
                refs = {"schema_version": 1, "story": None, "tts_segments": {}}
            if kind == "story":
                refs["story"] = key
            else:
                if segment_index is None or segment_index < 0:
                    raise ValueError("TTS cache references require a segment index")
                if chunk_index is None:
                    refs["tts_segments"][str(segment_index)] = key
                else:
                    if chunk_index < 0:
                        raise ValueError("TTS chunk index cannot be negative")
                    # Long segments synthesize per chunk; keep every chunk
                    # key without disturbing the legacy per-segment map.
                    refs.setdefault("tts_chunks", {})[f"{segment_index}:{chunk_index}"] = key
            path.parent.mkdir(parents=True, exist_ok=True)
            fd, temp_name = tempfile.mkstemp(prefix=".cache-refs.", suffix=".tmp", dir=path.parent)
            with os.fdopen(fd, "w", encoding="utf-8") as stream:
                json.dump(refs, stream, ensure_ascii=False, sort_keys=True)
                stream.flush()
                os.fsync(stream.fileno())
            replace_atomically(temp_name, path)

    def get_for_job(self, job_id: str, kind: str, *, segment_index: int | None = None, chunk_index: int | None = None) -> CacheResolution | None:
        if kind not in {"story", "tts"}:
            raise ValueError("unsupported cache kind")
        path = self.jobs_dir / job_id / "cache-refs.json"
        try:
            refs = json.loads(path.read_text(encoding="utf-8"))
            key = refs["story"] if kind == "story" else (refs["tts_chunks"][f"{segment_index}:{chunk_index}"] if chunk_index is not None else refs["tts_segments"][str(segment_index)])
        except (OSError, ValueError, KeyError, TypeError):
            return None
        return self.get(kind, key)

    def resolve_story(
        self,
        job_id: str,
        key: str,
        factory: Callable[[], bytes | Path],
    ) -> CacheResolution:
        return self._resolve(job_id, "story", key, factory)

    def resolve_tts(
        self,
        job_id: str,
        segment_index: int,
        key: str,
        factory: Callable[[], bytes | Path],
        *,
        chunk_index: int | None = None,
    ) -> CacheResolution:
        return self._resolve(
            job_id, "tts", key, factory, segment_index=segment_index, chunk_index=chunk_index
        )

    def _resolve(self, job_id: str, kind: str, key: str, factory: Callable[[], bytes | Path],
                 *, segment_index: int | None = None, chunk_index: int | None = None) -> CacheResolution:
        with self._lock:
            hit = self.get(kind, key)
            if hit:
                self.record_reference(job_id, kind, key, segment_index=segment_index, chunk_index=chunk_index)
                return hit
            artifact = self._put(kind, key, factory())
            self.record_reference(job_id, kind, key, segment_index=segment_index, chunk_index=chunk_index)
            return CacheResolution(key, artifact, False)
