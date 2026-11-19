from pathlib import Path

from app.core.cache import CrossJobCache
from app.core.pipeline import JobStore
from app.models import JobRequest, ProcessingMode, SourceType


def prompt_request(voice_id="voice-one"):
    return JobRequest(
        SourceType.PROMPT, ProcessingMode.GENERATE, "quiet forest", voice_id=voice_id
    )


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
    assert cache.get_for_job(second.job_id, "story").path == reused.path


def test_generated_story_cache_varies_by_rate_but_import_cache_does_not(tmp_path: Path) -> None:
    """Separate v2 target guidance by rate while preserving legacy cache reuse."""
    cache = CrossJobCache(tmp_path / "cache", tmp_path / "jobs")
    generated_slow = prompt_request()
    generated_fast = JobRequest(
        SourceType.PROMPT,
        ProcessingMode.GENERATE,
        "quiet forest",
        voice_id="voice-one",
        rate=1.0,
    )
    assert cache.story_key(generated_slow) != cache.story_key(generated_fast)

    legacy_slow = JobRequest(
        SourceType.PROMPT,
        ProcessingMode.GENERATE,
        "quiet forest",
        rate=0.8,
        prompt_version="v1",
    )
    legacy_fast = JobRequest(
        SourceType.PROMPT,
        ProcessingMode.GENERATE,
        "quiet forest",
        rate=1.0,
        prompt_version="v1",
    )
    assert cache.story_key(legacy_slow) == cache.story_key(legacy_fast)
    assert cache.story_key(legacy_slow, prompt_version="v2") != cache.story_key(
        legacy_fast, prompt_version="v2"
    )

    imported_slow = JobRequest(
        SourceType.PASTE,
        ProcessingMode.DIRECT,
        "same story",
        voice_id="voice-one",
        rate=0.8,
        rights_confirmed=True,
    )
    imported_fast = JobRequest(
        SourceType.PASTE,
        ProcessingMode.DIRECT,
        "same story",
        voice_id="voice-two",
        rate=1.0,
        rights_confirmed=True,
    )
    assert cache.story_key(imported_slow) == cache.story_key(imported_fast)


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
