from __future__ import annotations

import wave

import pytest

from app.core.cache import CrossJobCache
from app.models import PronunciationOverride, TTSProvider, TTSRequest
from app.tts.chunking import MAX_TTS_CHUNK_CHARS, merge_wav_files, split_tts_request
from app.tts.errors import TTSUnavailableError
from app.tts.providers import AZURE_HTTP_TIMEOUT_SEC, AzureTTSAdapter, MockTTSAdapter
from app.tts.service import DEFAULT_SEGMENT_TIMEOUT_SEC, TTSService


def _sentences(count: int, char: str = "山") -> str:
    return "".join(f"{char * 99}。" for _ in range(count))


def test_timeouts_are_widened_for_chunked_synthesis():
    assert AZURE_HTTP_TIMEOUT_SEC == 120.0
    adapter = AzureTTSAdapter("eastasia", key_provider=lambda: "key")
    assert adapter.timeout_sec == 120.0
    # Per-chunk ceiling: HTTP timeout plus write/validate margin.
    assert DEFAULT_SEGMENT_TIMEOUT_SEC == 150.0
    assert TTSService(MockTTSAdapter()).timeout_sec == 150.0


def test_short_request_is_one_chunk_with_original_request():
    request = TTSRequest("小熊回家了。")
    chunks = split_tts_request(request)
    assert len(chunks) == 1
    assert chunks[0].request is request
    assert (chunks[0].start, chunks[0].end) == (0, len(request.text))


def test_long_text_splits_on_sentence_boundaries_within_limit():
    text = _sentences(19)  # 1,900 chars, like the failing 1,871-char story
    chunks = split_tts_request(TTSRequest(text))
    assert len(chunks) == 4
    assert all(len(chunk.text) <= MAX_TTS_CHUNK_CHARS for chunk in chunks)
    assert all(chunk.text.endswith("。") for chunk in chunks)
    assert "".join(chunk.text for chunk in chunks) == text
    for chunk in chunks:
        assert text[chunk.start : chunk.end] == chunk.text


def test_overlong_sentence_splits_at_clause_punctuation_then_hard_cut():
    clause_text = "，" .join("風" * 199 for _ in range(4)) + "。"
    chunks = split_tts_request(TTSRequest(clause_text))
    assert all(len(chunk.text) <= MAX_TTS_CHUNK_CHARS for chunk in chunks)
    assert "".join(chunk.text for chunk in chunks) == clause_text
    assert chunks[0].text.endswith("，")

    hard_text = "月" * 1_200 + "。"
    hard_chunks = split_tts_request(TTSRequest(hard_text))
    assert [len(chunk.text) for chunk in hard_chunks] == [500, 500, 201]
    assert "".join(chunk.text for chunk in hard_chunks) == hard_text


def test_whitespace_only_spans_are_dropped():
    text = _sentences(6) + "\n\n   \n" + _sentences(6, "水")
    chunks = split_tts_request(TTSRequest(text))
    assert all(chunk.text.strip() for chunk in chunks)
    assert "".join(chunk.text for chunk in chunks).replace("\n", "").replace(" ", "") == text.replace("\n", "").replace(" ", "")


def test_overrides_are_remapped_and_never_split():
    text = _sentences(6) + "小熊回家了。" + _sentences(6, "水")
    start = text.index("小熊")
    override = PronunciationOverride(
        start=start,
        end=start + 2,
        matched_text="小熊",
        reading_bopomofo="ㄒㄧㄠˇ ㄒㄩㄥˊ",
        source_text_sha256="b" * 64,
    )
    chunks = split_tts_request(TTSRequest(text, pronunciation_overrides=(override,)))
    owners = [chunk for chunk in chunks if chunk.request.pronunciation_overrides]
    assert len(owners) == 1
    local = owners[0].request.pronunciation_overrides[0]
    assert owners[0].text[local.start : local.end] == "小熊"
    assert owners[0].start + local.start == start


def test_override_at_hard_cut_boundary_moves_cut():
    # Override straddles the 500-char hard cut of one over-long sentence.
    text = "月" * 499 + "小熊" + "月" * 600 + "。"
    override = PronunciationOverride(
        start=499,
        end=501,
        matched_text="小熊",
        reading_bopomofo="ㄒㄧㄠˇ ㄒㄩㄥˊ",
        source_text_sha256="b" * 64,
    )
    chunks = split_tts_request(TTSRequest(text, pronunciation_overrides=(override,)))
    assert chunks[0].end == 499
    local = chunks[1].request.pronunciation_overrides[0]
    assert chunks[1].text[local.start : local.end] == "小熊"


def test_mock_multi_chunk_merge_and_progress(tmp_path):
    service = TTSService(MockTTSAdapter(duration_sec=0.05))
    progress: list[tuple[int, int]] = []
    result = service.synthesize_segment(
        TTSRequest(_sentences(12)),
        tmp_path / "segment.wav",
        progress=lambda done, total: progress.append((done, total)),
    )
    assert progress == [(1, 3), (2, 3), (3, 3)]
    assert result.duration_sec == pytest.approx(0.15, abs=0.01)
    with wave.open(str(tmp_path / "segment.wav"), "rb") as merged:
        assert merged.getnframes() == pytest.approx(0.15 * 44_100, abs=10)


def test_single_chunk_failure_retries_only_that_chunk(tmp_path):
    calls: list[str] = []

    class FlakyChunkAdapter:
        def __init__(self):
            self.mock = MockTTSAdapter(duration_sec=0.02)
            self.failed = False

        def synthesize(self, request, output_path):
            calls.append(request.text[:1])
            if request.text.startswith("水") and not self.failed:
                self.failed = True
                raise TTSUnavailableError("Azure Speech network error (timeout)")
            return self.mock.synthesize(request, output_path)

    text = _sentences(5) + _sentences(5, "水") + _sentences(5, "月")
    service = TTSService(FlakyChunkAdapter(), retry_delay=lambda _: 0, sleep=lambda _: None)
    result = service.synthesize_segment(TTSRequest(text), tmp_path / "segment.wav")
    assert result.duration_sec == pytest.approx(0.06, abs=0.01)
    # Chunk 2 (水) attempted twice; chunks 1 and 3 only once.
    assert calls.count("山") == 1
    assert calls.count("水") == 2
    assert calls.count("月") == 1


def test_chunk_cache_hit_and_refs(tmp_path):
    cache = CrossJobCache(tmp_path / "cache", tmp_path / "jobs")
    made: list[str] = []

    def factory_for(name: str):
        def factory():
            made.append(name)
            path = tmp_path / f"{name}.wav"
            MockTTSAdapter(duration_sec=0.02).synthesize(TTSRequest(name), path)
            return path

        return factory

    key = "a" * 64
    first = cache.resolve_tts("job1", 0, key, factory_for("山"), chunk_index=1)
    second = cache.resolve_tts("job2", 0, key, factory_for("山"), chunk_index=1)
    assert not first.hit and second.hit
    assert made == ["山"]
    cache.record_reference("job2", "tts", key, segment_index=0, chunk_index=1)  # legacy sidecar
    assert cache.get_for_job("job2", "tts", segment_index=0, chunk_index=1).path == first.path


def test_merge_wav_files_rejects_mismatched_parameters(tmp_path):
    MockTTSAdapter(duration_sec=0.02, sample_rate=44_100).synthesize(
        TTSRequest("山"), tmp_path / "a.wav"
    )
    MockTTSAdapter(duration_sec=0.02, sample_rate=24_000).synthesize(
        TTSRequest("水"), tmp_path / "b.wav"
    )
    with pytest.raises(Exception):
        merge_wav_files([tmp_path / "a.wav", tmp_path / "b.wav"], tmp_path / "out.wav")
    assert not (tmp_path / "out.wav").exists()
