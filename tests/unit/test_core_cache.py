import hashlib
import json
from pathlib import Path

from app.core.cache import CrossJobCache, canonical_hash, revision_story_key
from app.core.pipeline import JobStore
from app.models import JobRequest, ProcessingMode, SourceType, StoryKind


def prompt_request(voice_id="voice-one", **overrides):
    return JobRequest(
        SourceType.PROMPT, ProcessingMode.GENERATE, "quiet forest", voice_id=voice_id, **overrides
    )


def legacy_prompt_request(voice_id="voice-one", prompt_version="v1", **overrides):
    return prompt_request(voice_id, prompt_version=prompt_version, **overrides)


def legacy_identity(request: JobRequest, *, with_rate: bool) -> dict[str, object]:
    identity = {
        "source_type": request.source_type.value,
        "processing_mode": request.processing_mode.value,
        "input_sha256": hashlib.sha256(request.content.encode("utf-8")).hexdigest(),
        "duration_min": request.duration_min,
        "locale": request.locale,
        "prompt_version": request.prompt_version,
        "model_version": "",
        "processor_version": "v1",
    }
    if with_rate:
        identity["generation_rate"] = request.rate
    return identity


def test_cross_job_story_cache_hit_skips_factory_and_ignores_voice(tmp_path):
    jobs = JobStore(tmp_path / "jobs", reserve_bytes=0)
    first = jobs.create_job(prompt_request())
    second = jobs.create_job(prompt_request("voice-two"))
    cache = CrossJobCache(tmp_path / "cache", tmp_path / "jobs")
    first_key = cache.story_key_for_manifest(first)
    second_key = cache.story_key_for_manifest(second)
    assert first_key == second_key

    calls = []

    def generate():
        calls.append("called")
        return b'{"title":"Forest"}'

    created = cache.resolve_story(first.job_id, first_key, generate)
    reused = cache.resolve_story(second.job_id, second_key, generate)
    assert created.hit is False
    assert reused.hit is True
    assert created.path == reused.path
    assert calls == ["called"]
    assert not (tmp_path / "jobs" / second.job_id / "cache-refs.json").exists()  # sidecar retired
    cache.record_reference(second.job_id, "story", reused.cache_key)  # legacy dirs still readable
    assert cache.get_for_job(second.job_id, "story").path == reused.path


def test_new_work_story_cache_separates_rates_and_policies(tmp_path: Path) -> None:
    """New-work guidance must not be reused across rate or pacing policy."""
    cache = CrossJobCache(tmp_path / "cache", tmp_path / "jobs")
    generated_slow = prompt_request(rate=0.8)
    generated_fast = prompt_request(rate=1.0)
    assert generated_slow.prompt_version == "v3"
    assert cache.story_key(generated_slow) != cache.story_key(generated_fast)

    same_rate_v2 = prompt_request(rate=0.9, prompt_version="v2")
    same_rate_v3 = prompt_request(rate=0.9)
    assert cache.story_key(same_rate_v2) != cache.story_key(same_rate_v3)


def test_new_work_story_key_ignores_voice_at_the_same_rate(tmp_path: Path) -> None:
    cache = CrossJobCache(tmp_path / "cache", tmp_path / "jobs")
    assert cache.story_key(prompt_request("voice-one", rate=0.9)) == cache.story_key(
        prompt_request("voice-two", rate=0.9)
    )


def test_legacy_v1_story_key_stays_byte_identical_without_rate_carriers(tmp_path: Path) -> None:
    """Pre-policy v1 identity must not gain rate or pacing keys."""
    cache = CrossJobCache(tmp_path / "cache", tmp_path / "jobs")
    slow = legacy_prompt_request(rate=0.8)
    fast = legacy_prompt_request(rate=1.0)
    assert cache.story_key(slow) == canonical_hash(legacy_identity(slow, with_rate=False))
    assert cache.story_key(slow) == cache.story_key(fast)


def test_legacy_v2_story_key_keeps_rate_only_identity(tmp_path: Path) -> None:
    cache = CrossJobCache(tmp_path / "cache", tmp_path / "jobs")
    slow = legacy_prompt_request(rate=0.8, prompt_version="v2")
    fast = legacy_prompt_request(rate=1.0, prompt_version="v2")
    assert cache.story_key(slow) == canonical_hash(legacy_identity(slow, with_rate=True))
    assert cache.story_key(slow) != cache.story_key(fast)
    # The prompt-version override path must reproduce the same legacy identity.
    v1_request = legacy_prompt_request(rate=0.8)
    assert cache.story_key(v1_request, prompt_version="v2") == cache.story_key(slow)


def test_imported_job_identity_ignores_the_story_prompt_version(tmp_path: Path) -> None:
    """A prompt-version bump must not orphan cached PASTE/TXT work.

    Core logic: ``prompt_version`` only shapes PROMPT/GENERATE prompts, so
    imported polish/direct jobs keep the historical import identity and stay
    reachable across a new-work version bump.
    Key risk: silently changing this key would make every previously cached
    import result unreachable without deleting anything.
    """
    cache = CrossJobCache(tmp_path / "cache", tmp_path / "jobs")
    for mode in (ProcessingMode.POLISH, ProcessingMode.DIRECT):
        for source_type, extra in ((SourceType.PASTE, {}), (SourceType.TXT, {"source_path": "source.txt"})):
            legacy = JobRequest(
                source_type,
                mode,
                "same story",
                rights_confirmed=True,
                prompt_version="v2",
                **extra,
            )
            current = JobRequest(
                source_type,
                mode,
                "same story",
                rights_confirmed=True,
                **extra,
            )
            assert current.prompt_version == "v3"
            assert cache.story_key(current) == cache.story_key(legacy)


def test_new_work_story_key_carries_rate_and_pacing_policy(tmp_path: Path) -> None:
    cache = CrossJobCache(tmp_path / "cache", tmp_path / "jobs")
    request = prompt_request(rate=0.9)
    expected = legacy_identity(request, with_rate=True)
    expected["pacing_policy"] = "pacing-v2"
    assert cache.story_key(request) == canonical_hash(expected)
    assert cache.story_key(request) != canonical_hash(legacy_identity(request, with_rate=True))


def test_voice_change_reuses_story_but_misses_tts_then_hits_for_same_voice(tmp_path):
    jobs = JobStore(tmp_path / "jobs", reserve_bytes=0)
    first = jobs.create_job(prompt_request())
    second = jobs.create_job(prompt_request("voice-two"))
    cache = CrossJobCache(tmp_path / "cache", tmp_path / "jobs")
    first_story_key = cache.story_key_for_manifest(first)
    second_story_key = cache.story_key_for_manifest(second)
    assert first_story_key == second_story_key

    story_calls = []
    cache.resolve_story(first.job_id, first_story_key, lambda: story_calls.append(1) or b"same story")
    reused_story = cache.resolve_story(
        second.job_id, second_story_key, lambda: story_calls.append(2) or b"unexpected regeneration"
    )
    assert reused_story.hit is True
    assert story_calls == [1]

    tts_one = cache.tts_key("same generated segment", voice_id="voice-one", rate=0.9)
    tts_two = cache.tts_key("same generated segment", voice_id="voice-two", rate=0.9)
    assert tts_one != tts_two
    legacy_key = cache.tts_key("same generated segment", voice_id="voice-one", rate=0.9)
    no_override_key = cache.tts_key(
        "same generated segment", voice_id="voice-one", rate=0.9, pronunciation_digest=None
    )
    changed_pronunciation_key = cache.tts_key(
        "same generated segment", voice_id="voice-one", rate=0.9, pronunciation_digest="a" * 64
    )
    assert legacy_key == no_override_key
    assert legacy_key != changed_pronunciation_key

    calls = []

    def synthesize(label):
        def factory():
            calls.append(label)
            return f"audio-{label}".encode()

        return factory

    first_audio = cache.resolve_tts(first.job_id, 0, tts_one, synthesize("one"))
    changed_voice_audio = cache.resolve_tts(second.job_id, 0, tts_two, synthesize("two"))
    reused_audio = cache.resolve_tts(second.job_id, 0, tts_two, synthesize("should-not-run"))
    assert [first_audio.hit, changed_voice_audio.hit, reused_audio.hit] == [False, False, True]
    assert calls == ["one", "two"]
    cache.record_reference(second.job_id, "tts", reused_audio.cache_key, segment_index=0)
    assert cache.get_for_job(second.job_id, "tts", segment_index=0).path == reused_audio.path


def test_cache_checksum_corruption_is_miss_and_factory_repairs_entry(tmp_path):
    jobs = JobStore(tmp_path / "jobs", reserve_bytes=0)
    job = jobs.create_job(prompt_request())
    cache = CrossJobCache(tmp_path / "cache", tmp_path / "jobs")
    key = cache.tts_key("segment", voice_id="voice", rate=0.9)
    first = cache.resolve_tts(job.job_id, 0, key, lambda: b"valid-audio")
    first.path.write_bytes(b"corrupt")
    calls = []
    repaired = cache.resolve_tts(job.job_id, 0, key, lambda: calls.append(1) or b"restored-audio")
    assert repaired.hit is False
    assert repaired.path.read_bytes() == b"restored-audio"
    assert calls == [1]


def test_persisted_import_cache_key_requires_manifest_source_hash(tmp_path):
    jobs = JobStore(tmp_path / "jobs", reserve_bytes=0)
    imported = jobs.create_job(
        JobRequest(SourceType.PASTE, ProcessingMode.DIRECT, "private text", rights_confirmed=True)
    )
    cache = CrossJobCache(tmp_path / "cache", tmp_path / "jobs")
    assert len(cache.story_key_for_manifest(imported)) == 64
    try:
        cache.story_key(imported.request)
    except ValueError as exc:
        assert "input_sha256" in str(exc)
    else:
        raise AssertionError("persisted import key silently hashed empty manifest content")


def idiom_request(topic="畫蛇添足", **overrides):
    return JobRequest(
        SourceType.PROMPT,
        ProcessingMode.GENERATE,
        topic,
        story_kind=StoryKind.IDIOM,
        **overrides,
    )


def test_idiom_story_key_is_distinct_from_the_original_key(tmp_path):
    """An idiom job must never reuse an original bedtime draft for the same topic."""
    cache = CrossJobCache(tmp_path / "cache", tmp_path / "jobs")
    original = prompt_request()
    idiom = idiom_request()

    assert cache.story_key(original) != cache.story_key(idiom)
    # Two ORIGINAL requests with identical parameters still share one key.
    assert cache.story_key(original) == cache.story_key(prompt_request())


def test_idiom_story_key_separates_research_digests(tmp_path):
    cache = CrossJobCache(tmp_path / "cache", tmp_path / "jobs")
    request = idiom_request()

    first = cache.story_key(request, research_digest="a" * 64)
    second = cache.story_key(request, research_digest="b" * 64)
    repeat = cache.story_key(request, research_digest="a" * 64)
    fallback = cache.story_key(request)

    assert first != second
    assert first == repeat
    assert fallback not in {first, second}


def test_new_policy_idiom_story_key_separates_digest_and_story_kind(tmp_path):
    """New-work idiom drafts stay separated by evidence digest and story kind."""
    cache = CrossJobCache(tmp_path / "cache", tmp_path / "jobs")
    idiom = idiom_request()
    assert idiom.prompt_version == "v3"

    first = cache.story_key(idiom, research_digest="a" * 64)
    second = cache.story_key(idiom, research_digest="b" * 64)
    assert first != second
    assert first != cache.story_key(prompt_request(), research_digest="a" * 64)


def test_idiom_bedtime_style_has_an_isolated_key_while_standard_keeps_legacy_shape(tmp_path):
    cache = CrossJobCache(tmp_path / "cache", tmp_path / "jobs")
    standard = idiom_request()
    explicit_standard = idiom_request(narrative_style="standard")
    bedtime = idiom_request(narrative_style="bedtime")

    assert cache.story_key(standard, research_digest="a" * 64) == cache.story_key(
        explicit_standard,
        research_digest="a" * 64,
    )
    assert cache.story_key(standard, research_digest="a" * 64) != cache.story_key(
        bedtime,
        research_digest="a" * 64,
    )


def test_legacy_idiom_story_key_is_unchanged_by_rate(tmp_path):
    """Legacy idiom (idiom-v1) work keeps its rate-free identity."""
    cache = CrossJobCache(tmp_path / "cache", tmp_path / "jobs")
    slow = idiom_request(prompt_version="idiom-v1", rate=0.8)
    fast = idiom_request(prompt_version="idiom-v1", rate=1.0)
    assert cache.story_key(slow, research_digest="a" * 64) == cache.story_key(
        fast, research_digest="a" * 64
    )


def test_research_digest_does_not_leak_into_the_original_key(tmp_path):
    cache = CrossJobCache(tmp_path / "cache", tmp_path / "jobs")
    original = prompt_request()

    assert cache.story_key(original) == cache.story_key(original, research_digest="a" * 64)


def test_revision_story_key_keeps_legacy_shape_and_adds_previous_digest() -> None:
    """B1-AC3: a different previous draft can never reuse another revision."""
    legacy = canonical_hash({"base": "k", "attempt": 1, "notes": ["n"]})
    assert revision_story_key("k", attempt=1, notes=("n",)) == legacy
    assert revision_story_key("k", attempt=1, notes=("n",), previous_digest=None) == legacy

    first = revision_story_key("k", attempt=1, notes=("n",), previous_digest="a" * 64)
    assert first == revision_story_key("k", attempt=1, notes=("n",), previous_digest="a" * 64)
    assert first != revision_story_key("k", attempt=1, notes=("n",), previous_digest="b" * 64)
    assert first != revision_story_key("k", attempt=2, notes=("n",), previous_digest="a" * 64)
    assert first != legacy
    # The un-revised (first draft) identity is untouched by the helper.
    assert revision_story_key("k", attempt=0, notes=()) != legacy


def test_legacy_job_dir_with_sidecars_loads_and_reads(tmp_path):
    """Old job dirs keep sidecars; manifest load + legacy readers still work,
    and resolving again neither needs nor rewrites them (audit item 6)."""
    jobs = JobStore(tmp_path / "jobs", reserve_bytes=0)
    manifest = jobs.create_job(prompt_request())
    cache = CrossJobCache(tmp_path / "cache", tmp_path / "jobs")
    key = cache.story_key_for_manifest(manifest)
    created = cache.resolve_story(manifest.job_id, key, lambda: b'{"title":"Old"}')
    job_dir = tmp_path / "jobs" / manifest.job_id
    (job_dir / "cache-refs.json").write_text(
        json.dumps({"schema_version": 1, "story": key, "tts_segments": {}}), encoding="utf-8"
    )
    identity = jobs.record_story_identity(manifest.job_id, "Old", "text")
    assert jobs.load(manifest.job_id).job_id == manifest.job_id
    assert cache.get_for_job(manifest.job_id, "story").path == created.path
    assert jobs.story_identity(manifest.job_id) == identity
    refs_before = (job_dir / "cache-refs.json").read_bytes()
    hit = cache.resolve_story(manifest.job_id, key, lambda: b"must-not-run")
    assert hit.hit is True and hit.path == created.path
    assert (job_dir / "cache-refs.json").read_bytes() == refs_before  # untouched
