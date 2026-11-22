"""Tests for the offline, read-only TTS duration calibration capability.

所有測試只使用暫存目錄與注入的假 duration reader；不呼叫 ffprobe、不連線、
不改寫任何既有檔案。
"""

from __future__ import annotations

import importlib.util
import json
import math
from dataclasses import dataclass, field
from pathlib import Path
from uuid import NAMESPACE_URL, uuid5

import pytest

from app.core.cache import file_sha256
from app.core.manifest import write_manifest
from app.imports.text_source import sha256_text
from app.models import (
    JobManifest,
    JobRequest,
    JobState,
    ProcessingMode,
    SegmentRecord,
    SegmentState,
    SourceType,
    StoryResult,
    StorySegment,
    utc_now,
)
from app.tts.calibration import (
    BIAS_UNDERESTIMATE,
    DERIVATION_LINEAR,
    DERIVATION_MEASURED,
    GROUP_INSUFFICIENT_DATA,
    GROUP_OK,
    CalibrationSample,
    ExclusionReason,
    build_report,
    duration_band,
    render_report,
    scan_jobs,
)


VOICE_A = "zh-TW-HsiaoChenNeural"
VOICE_B = "zh-TW-YunJheNeural"


@dataclass
class FakeDurations:
    """Path -> measured seconds 的假 ffprobe；未登記的路徑回傳預設值。"""

    values: dict[Path, float] = field(default_factory=dict)
    default: float = 900.0
    calls: list[Path] = field(default_factory=list)

    def __call__(self, path: Path) -> float:
        self.calls.append(Path(path))
        return self.values.get(Path(path), self.default)


@dataclass
class BuiltJob:
    """一個合成工作目錄的關鍵參照。"""

    job_id: str
    directory: Path
    audio_path: Path
    text: str


def _split(text: str, parts: int) -> list[str]:
    size = max(1, math.ceil(len(text) / parts))
    return [text[index : index + size] for index in range(0, len(text), size)]


def job_uuid(label: str) -> str:
    """把易讀標籤轉成合法 UUID；manifest 只接受 UUID 形式的 job_id。"""
    return str(uuid5(NAMESPACE_URL, f"dreamstory-test/{label}"))


def build_job(
    root: Path,
    *,
    text: str = "故事" * 500,
    label: str,
    voice_id: str = VOICE_A,
    rate: float = 0.9,
    duration_sec: float = 900.0,
    provider: str | None = "azure",
    state: JobState = JobState.COMPLETED,
    prompt_version: str = "v3",
    parent_label: str | None = None,
    segment_parts: int = 2,
    write_audio: bool = True,
    write_segment_files: bool = True,
    write_checksums: bool = True,
    metadata: dict | None = None,
    tamper: str | None = None,
) -> BuiltJob:
    """建立一個完整可驗證的合成工作，並可用 ``tamper`` 破壞單一環節。"""
    directory = root / label
    job_id = job_uuid(label)
    directory.mkdir(parents=True, exist_ok=True)
    pieces = _split(text, segment_parts)
    records: list[SegmentRecord] = []
    segment_dir = directory / "segments"
    segment_dir.mkdir(parents=True, exist_ok=True)
    for index, piece in enumerate(pieces):
        wav = segment_dir / f"{index:04d}.wav"
        if write_segment_files:
            wav.write_bytes(f"segment-{index}".encode("utf-8"))
            if write_checksums:
                wav.with_suffix(wav.suffix + ".sha256").write_text(file_sha256(wav), encoding="ascii")
        expected_hash = sha256_text(piece)
        if tamper == "text_hash" and index == 0:
            expected_hash = sha256_text(piece + "tampered")
        records.append(
            SegmentRecord(
                index=index,
                state=SegmentState.DONE,
                text_hash=expected_hash,
                file_path=str(wav),
            )
        )
    output_dir = directory / "output"
    output_dir.mkdir(parents=True, exist_ok=True)
    audio_path = output_dir / "final.mp3"
    if write_audio:
        audio_path.write_bytes(b"ID3-synthetic-audio")
    story_text = "".join(pieces)
    manifest = JobManifest(
        job_id=job_id,
        state=state,
        request=JobRequest(
            SourceType.PROMPT,
            ProcessingMode.GENERATE,
            "測試主題",
            voice_id=voice_id,
            rate=rate,
            prompt_version=prompt_version,
        ),
        created_at=utc_now(),
        updated_at=utc_now(),
        source_content_sha256=sha256_text(story_text),
        story=StoryResult(
            title="合成測試故事",
            language="zh-TW",
            segments=tuple(StorySegment(index=index, text=piece) for index, piece in enumerate(pieces)),
        ),
        segments=tuple(records),
        output_path=None if tamper == "no_output_path" else str(audio_path),
        duration_sec=duration_sec if duration_sec > 0 else None,
        tts_provider=provider,
        parent_job_id=job_uuid(parent_label) if parent_label else None,
        source_text_sha256=sha256_text(story_text),
    )
    write_manifest(manifest, directory / "manifest.json")
    if metadata is not None:
        (directory / "audio-metadata.json").write_text(json.dumps(metadata), encoding="utf-8")
    return BuiltJob(job_id, directory, audio_path, story_text)


def _sample_index(records) -> dict[str, ExclusionReason]:
    return {record.job_ref: record.reason for record in records}


# --- acceptance -----------------------------------------------------------


def test_fully_verifiable_sample_is_accepted_with_proven_pairing(tmp_path: Path) -> None:
    root = tmp_path / "jobs"
    job = build_job(root, text="從前從前，山裡住著一隻白兔。" * 40, label="job-a")
    durations = FakeDurations({job.audio_path: 300.0})

    scan = scan_jobs(root, duration_reader=durations)

    assert scan.exclusions == ()
    assert scan.job_directory_count == 1
    (sample,) = scan.samples
    assert sample.job_id == job_uuid("job-a")
    assert sample.voice_id == VOICE_A
    assert sample.rate == pytest.approx(0.9)
    assert sample.provider == "azure"
    assert sample.text_sha256 == sha256_text(job.text)
    assert sample.text_char_count == len(job.text)
    assert sample.audio_duration_sec == pytest.approx(300.0)
    assert sample.effective_cpm == pytest.approx(len(job.text) * 60.0 / 300.0)
    assert sample.duration_band == duration_band(300.0) == "short"
    assert sample.audio_rel_path is not None
    assert sample.audio_rel_path.endswith("output/final.mp3")
    assert sample.audio_location == "jobs_root"
    assert sample.audio_sha256 == file_sha256(job.audio_path)
    assert sample.prompt_version == "v3"
    assert sample.pacing_policy_version == "pacing-v2"


def test_empty_jobs_root_returns_no_samples_and_no_error(tmp_path: Path) -> None:
    scan = scan_jobs(tmp_path / "does-not-exist", duration_reader=FakeDurations())

    assert scan.job_directory_count == 0
    assert scan.samples == ()
    assert scan.exclusions == ()


# --- exclusions -----------------------------------------------------------


def test_mock_provider_is_excluded(tmp_path: Path) -> None:
    root = tmp_path / "jobs"
    build_job(root, label="job-mock", provider="mock")

    scan = scan_jobs(root, duration_reader=FakeDurations())

    assert scan.samples == ()
    assert [item.reason for item in scan.exclusions] == [ExclusionReason.MOCK_PROVIDER]


def test_unknown_or_missing_provider_is_excluded(tmp_path: Path) -> None:
    root = tmp_path / "jobs"
    build_job(root, label="job-unknown", provider=None)

    scan = scan_jobs(root, duration_reader=FakeDurations())

    assert [item.reason for item in scan.exclusions] == [ExclusionReason.UNKNOWN_PROVIDER]


def test_missing_audio_file_is_excluded(tmp_path: Path) -> None:
    root = tmp_path / "jobs"
    build_job(root, label="job-noaudio", write_audio=False)

    scan = scan_jobs(root, duration_reader=FakeDurations())

    assert [item.reason for item in scan.exclusions] == [ExclusionReason.MISSING_AUDIO]


@pytest.mark.parametrize("bad_duration", [0.0, -12.5])
def test_zero_or_negative_measured_duration_is_excluded(tmp_path: Path, bad_duration: float) -> None:
    root = tmp_path / "jobs"
    job = build_job(root, label="job-badlen")
    durations = FakeDurations({job.audio_path: bad_duration})

    scan = scan_jobs(root, duration_reader=durations)

    assert [item.reason for item in scan.exclusions] == [ExclusionReason.INVALID_DURATION]


def test_audio_reader_failure_is_excluded_not_raised(tmp_path: Path) -> None:
    root = tmp_path / "jobs"
    build_job(root, label="job-unreadable")

    def broken(path: Path) -> float:
        raise OSError("probe failed")

    scan = scan_jobs(root, duration_reader=broken)

    assert [item.reason for item in scan.exclusions] == [ExclusionReason.AUDIO_UNREADABLE]


def test_text_hash_mismatch_is_excluded(tmp_path: Path) -> None:
    root = tmp_path / "jobs"
    build_job(root, label="job-mismatch", tamper="text_hash")

    scan = scan_jobs(root, duration_reader=FakeDurations())

    assert [item.reason for item in scan.exclusions] == [ExclusionReason.TEXT_HASH_MISMATCH]


def test_failed_job_state_is_excluded(tmp_path: Path) -> None:
    root = tmp_path / "jobs"
    build_job(root, label="job-failed", state=JobState.FAILED)

    scan = scan_jobs(root, duration_reader=FakeDurations())

    assert [item.reason for item in scan.exclusions] == [ExclusionReason.JOB_NOT_COMPLETED]


def test_untraceable_segment_audio_is_excluded(tmp_path: Path) -> None:
    root = tmp_path / "jobs"
    build_job(root, label="job-untraceable", write_segment_files=False)

    scan = scan_jobs(root, duration_reader=FakeDurations())

    assert [item.reason for item in scan.exclusions] == [ExclusionReason.UNTRACEABLE_SEGMENT_AUDIO]


def test_segment_checksum_mismatch_is_excluded(tmp_path: Path) -> None:
    root = tmp_path / "jobs"
    job = build_job(root, label="job-checksum")
    (job.directory / "segments" / "0000.wav").write_bytes(b"replaced")

    scan = scan_jobs(root, duration_reader=FakeDurations())

    assert [item.reason for item in scan.exclusions] == [ExclusionReason.UNTRACEABLE_SEGMENT_AUDIO]


def test_revision_job_reusing_parent_audio_is_excluded(tmp_path: Path) -> None:
    root = tmp_path / "jobs"
    build_job(root, label="parent")
    build_job(root, label="child", parent_label="parent")

    scan = scan_jobs(root, duration_reader=FakeDurations())

    reasons = {item.job_ref: item.reason for item in scan.exclusions}
    assert reasons == {job_uuid("child"): ExclusionReason.PARTIAL_REVISION_AUDIO}
    assert [item.job_id for item in scan.samples] == [job_uuid("parent")]


def test_background_music_and_long_silence_metadata_are_excluded(tmp_path: Path) -> None:
    root = tmp_path / "jobs"
    build_job(root, label="job-bgm", metadata={"background_music": True})
    build_job(root, label="job-silence", metadata={"long_silence_sec": 12.0})

    scan = scan_jobs(root, duration_reader=FakeDurations())

    assert _sample_index(scan.exclusions) == {
        job_uuid("job-bgm"): ExclusionReason.AUDIO_HAS_BACKGROUND_MUSIC,
        job_uuid("job-silence"): ExclusionReason.AUDIO_LONG_SILENCE,
    }


def test_corrupt_manifest_is_excluded_with_reason(tmp_path: Path) -> None:
    root = tmp_path / "jobs"
    broken = root / "job-corrupt"
    broken.mkdir(parents=True)
    (broken / "manifest.json").write_text("{not json", encoding="utf-8")

    scan = scan_jobs(root, duration_reader=FakeDurations())

    (record,) = scan.exclusions
    assert record.reason is ExclusionReason.CORRUPT_MANIFEST
    assert record.job_ref.startswith("dir-")
    assert "job-corrupt" not in record.job_ref


def test_duplicate_content_across_many_job_ids_cannot_reach_the_threshold(tmp_path: Path) -> None:
    """Copying one product into ten job folders must not satisfy the 10-sample gate.

    Core logic: the independent-sample requirement is about independent audio,
    not folder count, so dedupe keys on text/audio content and voice/rate.
    Key risk: a job-id-based dedupe would let a single re-run fabricate
    ``status: OK`` and a candidate coefficient.
    """
    root = tmp_path / "jobs"
    durations = FakeDurations(default=300.0)
    original = build_job(root, label="origin", text="故事" * 500)
    durations.values[original.audio_path] = 300.0
    for copy_index in range(9):
        label = f"copy-{copy_index:02d}"
        directory = root / label
        (directory / "segments").mkdir(parents=True)
        (directory / "output").mkdir()
        source = json.loads((original.directory / "manifest.json").read_text(encoding="utf-8"))
        source["job_id"] = job_uuid(label)
        (directory / "manifest.json").write_text(json.dumps(source, ensure_ascii=False), encoding="utf-8")
        for child in (original.directory / "segments").iterdir():
            (directory / "segments" / child.name).write_bytes(child.read_bytes())
        copied_audio = directory / "output" / "final.mp3"
        copied_audio.write_bytes(original.audio_path.read_bytes())
        durations.values[copied_audio] = 300.0

    scan = scan_jobs(root, duration_reader=durations)

    assert len(scan.samples) == 1
    assert sum(1 for item in scan.exclusions if item.reason is ExclusionReason.DUPLICATE_SAMPLE) == 9
    report = build_report(scan.samples, exclusions=scan.exclusions)
    assert report.to_dict()["status"] == "INSUFFICIENT_DATA"
    assert report.candidate_applied is False


def test_duplicate_sample_is_excluded_once(tmp_path: Path) -> None:
    root = tmp_path / "jobs"
    first = build_job(root, label="a-first")
    # Same manifest identity written into a second directory name.
    (root / "b-second").mkdir()
    for name in ("manifest.json",):
        (root / "b-second" / name).write_bytes((first.directory / name).read_bytes())
    for child in (first.directory / "segments").iterdir():
        target = root / "b-second" / "segments" / child.name
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(child.read_bytes())
    (root / "b-second" / "output").mkdir()
    (root / "b-second" / "output" / "final.mp3").write_bytes(first.audio_path.read_bytes())

    scan = scan_jobs(root, duration_reader=FakeDurations(default=300.0))

    assert len(scan.samples) == 1
    assert [item.reason for item in scan.exclusions] == [ExclusionReason.DUPLICATE_SAMPLE]


# --- grouping -------------------------------------------------------------


def test_two_voices_and_two_rates_form_four_separate_groups(tmp_path: Path) -> None:
    root = tmp_path / "jobs"
    durations = FakeDurations()
    index = 0
    for voice in (VOICE_A, VOICE_B):
        for rate in (0.8, 1.0):
            for _ in range(2):
                job = build_job(root, label=f"job-{index:02d}", voice_id=voice, rate=rate)
                durations.values[job.audio_path] = 300.0 + index
                index += 1

    report = build_report(scan_jobs(root, duration_reader=durations).samples)

    keys = sorted((group.voice_id, group.rate) for group in report.groups)
    assert keys == sorted(
        [(VOICE_A, 0.8), (VOICE_A, 1.0), (VOICE_B, 0.8), (VOICE_B, 1.0)]
    )
    for group in report.groups:
        assert group.sample_count == 2
        assert all(sample.rate == group.rate for sample in group.samples)
        assert all(sample.voice_id == group.voice_id for sample in group.samples)
    rate_one = next(group for group in report.groups if (group.voice_id, group.rate) == (VOICE_A, 1.0))
    assert rate_one.implied_derivation == DERIVATION_MEASURED
    rate_low = next(group for group in report.groups if (group.voice_id, group.rate) == (VOICE_A, 0.8))
    assert rate_low.implied_derivation == DERIVATION_LINEAR
    assert rate_low.implied_cpm_at_rate_1_median == pytest.approx(rate_low.effective_cpm_median / 0.8)


# --- thresholds -----------------------------------------------------------


def _samples(count: int, *, bands: tuple[float, ...], rate: float = 1.0) -> list[CalibrationSample]:
    """產生指定數量與時長帶分佈的合成樣本，不需要真實檔案。"""
    result = []
    for index in range(count):
        duration = bands[index % len(bands)]
        result.append(
            CalibrationSample(
                job_id=f"sample-{index:02d}",
                voice_id=VOICE_A,
                rate=rate,
                provider="azure",
                text_sha256=sha256_text(f"text-{index}"),
                text_char_count=1000,
                text_source="story",
                audio_rel_path=None,
                audio_location="outside_jobs_root",
                audio_sha256="0" * 64,
                audio_size_bytes=1024,
                audio_duration_sec=duration,
                duration_band=duration_band(duration),
                effective_cpm=1000 * 60.0 / duration,
                segment_count=1,
                pronunciation_override_count=0,
                prompt_version="v3",
                pacing_policy_version="pacing-v2",
                manifest_schema_version=2,
            )
        )
    return result


def test_nine_samples_is_insufficient() -> None:
    report = build_report(_samples(9, bands=(300.0, 900.0)))

    (group,) = report.groups
    assert group.status == GROUP_INSUFFICIENT_DATA
    assert group.candidate is None
    assert "SAMPLE_COUNT_BELOW_MINIMUM" in group.insufficient_reasons


def test_ten_samples_in_one_band_is_insufficient() -> None:
    report = build_report(_samples(10, bands=(300.0,)))

    (group,) = report.groups
    assert group.status == GROUP_INSUFFICIENT_DATA
    assert group.insufficient_reasons == ("DURATION_BANDS_BELOW_MINIMUM",)
    assert group.candidate is None


def test_ten_samples_across_two_bands_is_ok_and_proposes_candidate() -> None:
    report = build_report(_samples(10, bands=(300.0, 900.0)))

    (group,) = report.groups
    assert group.status == GROUP_OK
    assert group.candidate is not None
    assert group.candidate.applied is False
    assert report.candidate_applied is False
    assert report.to_dict()["candidate_applied"] is False
    assert report.to_dict()["enabling_requires_formal_decision"] is True
    assert group.candidate.duration_bands == ("medium", "short")
    assert group.candidate.sample_count == 10


def test_duplicate_job_ids_cannot_reach_the_threshold_alone() -> None:
    samples = _samples(10, bands=(300.0, 900.0))
    same_job = [CalibrationSample(**{**sample.__dict__, "job_id": "one-job"}) for sample in samples]

    report = build_report(same_job)

    (group,) = report.groups
    assert group.distinct_job_count == 1
    assert group.status == GROUP_INSUFFICIENT_DATA
    assert group.insufficient_reasons == ("DISTINCT_JOBS_BELOW_MINIMUM",)


def test_report_without_samples_stays_insufficient_and_serialisable() -> None:
    report = build_report([])

    payload = report.to_dict()
    assert payload["groups"] == []
    assert payload["summary"]["accepted_samples"] == 0
    assert payload["candidate_applied"] is False
    json.loads(render_report(report))


@pytest.mark.parametrize("baseline", [0.0, -1.0, float("inf")])
def test_invalid_baseline_is_rejected(baseline: float) -> None:
    with pytest.raises(ValueError):
        build_report([], baseline_cpm=baseline)


# --- statistics -----------------------------------------------------------


def test_group_statistics_match_hand_checked_values() -> None:
    durations = [300.0, 400.0, 500.0, 600.0, 700.0, 800.0, 900.0, 1000.0, 1100.0, 1200.0]
    samples = _samples(10, bands=tuple(durations), rate=0.9)

    report = build_report(samples, baseline_cpm=250.0)

    (group,) = report.groups
    # cpm = 1000 * 60 / duration
    assert group.effective_cpm_median == pytest.approx(80.35714285714286)
    assert group.effective_cpm_mad == pytest.approx(23.084415584415588)
    assert group.effective_cpm_pstdev == pytest.approx(45.674225332555075)
    assert group.effective_cpm_min == pytest.approx(50.0)
    assert group.effective_cpm_max == pytest.approx(200.0)
    # estimate = 1000*60/(250*0.9) = 266.667s; relative error = (estimate - actual)/actual
    assert group.relative_error_median == pytest.approx(-0.6428571428571428)
    assert group.relative_error_median_abs == pytest.approx(0.6428571428571428)
    assert group.relative_error_p90_abs == pytest.approx(0.7595959595959595)
    assert group.bias_direction == BIAS_UNDERESTIMATE
    assert group.implied_cpm_at_rate_1_median == pytest.approx(80.35714285714286 / 0.9)
    assert group.implied_derivation == DERIVATION_LINEAR


def test_bias_direction_reports_overestimate_when_estimates_run_long() -> None:
    durations = [400.0] * 6 + [900.0] * 6
    samples = _samples(12, bands=tuple(durations), rate=1.0)

    report = build_report(samples, baseline_cpm=100.0)

    (group,) = report.groups
    assert group.relative_error_median > 0
    assert group.bias_direction == "overestimate"


def test_duration_band_boundaries_are_inclusive_at_medium() -> None:
    assert duration_band(599.9) == "short"
    assert duration_band(600.0) == "medium"
    assert duration_band(1200.0) == "medium"
    assert duration_band(1200.1) == "long"


def test_zero_sample_report_reports_insufficient_data_status() -> None:
    report = build_report([])

    assert report.to_dict()["status"] == GROUP_INSUFFICIENT_DATA


def test_direct_import_job_with_bound_snapshot_is_accepted(tmp_path: Path) -> None:
    """DIRECT 工作需要 source_text_sha256 才能證明音訊屬於此文字版本。"""
    root = tmp_path / "jobs"
    text = "匯入的故事文字。" * 60
    directory = root / "direct"
    directory.mkdir(parents=True)
    (directory / "source.txt").write_text(text, encoding="utf-8")
    (directory / "segments").mkdir()
    for index, piece in enumerate(_split(text, 2)):
        wav = directory / "segments" / f"{index:04d}.wav"
        wav.write_bytes(b"wav")
        wav.with_suffix(".wav.sha256").write_text(file_sha256(wav), encoding="ascii")
    (directory / "output").mkdir()
    audio = directory / "output" / "final.mp3"
    audio.write_bytes(b"ID3")
    pieces = _split(text, 2)
    cursor = 0
    records = []
    for index, piece in enumerate(pieces):
        records.append(
            SegmentRecord(
                index=index,
                state=SegmentState.DONE,
                text_hash=sha256_text(piece),
                file_path=str(directory / "segments" / f"{index:04d}.wav"),
                source_start=cursor,
                source_end=cursor + len(piece),
            )
        )
        cursor += len(piece)
    manifest = JobManifest(
        job_id=job_uuid("direct"),
        state=JobState.COMPLETED,
        request=JobRequest(
            SourceType.PASTE,
            ProcessingMode.DIRECT,
            "",
            source_path=str(directory / "source.txt"),
            rights_confirmed=True,
            voice_id=VOICE_A,
            rate=0.9,
            prompt_version="v3",
        ),
        source_content_sha256=sha256_text(text),
        source_text_sha256=sha256_text(text),
        segments=tuple(records),
        output_path=str(audio),
        tts_provider="azure",
    )
    write_manifest(manifest, directory / "manifest.json")

    scan = scan_jobs(root, duration_reader=FakeDurations(default=240.0))

    assert scan.exclusions == ()
    (sample,) = scan.samples
    assert sample.text_source == "source_file"
    assert sample.text_char_count == len(text)


def test_untraceable_text_snapshot_hash_is_excluded(tmp_path: Path) -> None:
    root = tmp_path / "jobs"
    job = build_job(root, label="job-nosnapshot")
    path = job.directory / "manifest.json"
    payload = json.loads(path.read_text(encoding="utf-8"))
    payload["source_text_sha256"] = None
    path.write_text(json.dumps(payload), encoding="utf-8")

    scan = scan_jobs(root, duration_reader=FakeDurations())

    assert [item.reason for item in scan.exclusions] == [ExclusionReason.UNVERIFIED_TEXT_VERSION]


# --- privacy --------------------------------------------------------------
def test_report_never_contains_story_text_or_absolute_paths(tmp_path: Path) -> None:
    root = tmp_path / "jobs"
    secret_sentence = "這是一段絕對不應該出現在校準報告裡面的獨特故事全文句子" * 3
    job = build_job(root, text=secret_sentence, label="job-privacy")
    durations = FakeDurations({job.audio_path: 300.0})

    scan = scan_jobs(root, duration_reader=durations)
    payload = render_report(
        build_report(scan.samples, exclusions=scan.exclusions, job_directory_count=scan.job_directory_count)
    )

    assert secret_sentence not in payload
    assert "絕對不應該出現在校準報告" not in payload
    assert str(tmp_path) not in payload
    assert str(root) not in payload
    assert tmp_path.as_posix() not in payload
    document = json.loads(payload)
    assert document["groups"][0]["samples"][0]["audio_rel_path"] == "job-privacy/output/final.mp3"


def test_exclusions_do_not_leak_paths(tmp_path: Path) -> None:
    root = tmp_path / "jobs"
    broken = root / "job-corrupt"
    broken.mkdir(parents=True)
    (broken / "manifest.json").write_text("not json", encoding="utf-8")

    scan = scan_jobs(root, duration_reader=FakeDurations())
    payload = render_report(build_report(scan.samples, exclusions=scan.exclusions))

    assert "job-corrupt" not in payload
    assert str(tmp_path) not in payload


# --- CLI ------------------------------------------------------------------


def _load_cli():
    path = Path(__file__).resolve().parents[2] / "scripts" / "calibrate_duration.py"
    spec = importlib.util.spec_from_file_location("calibrate_duration_cli", path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_cli_reports_zero_samples_with_exit_code_zero(tmp_path: Path, capsys) -> None:
    cli = _load_cli()
    empty = tmp_path / "jobs"
    empty.mkdir()

    assert cli.main(["--jobs-dir", str(empty), "--format", "json"]) == 0

    payload = json.loads(capsys.readouterr().out)
    assert payload["summary"]["job_directories_scanned"] == 0
    assert payload["summary"]["accepted_samples"] == 0
    assert payload["candidate_applied"] is False


def test_cli_rejects_missing_jobs_directory(tmp_path: Path) -> None:
    cli = _load_cli()

    assert cli.main(["--jobs-dir", str(tmp_path / "missing")]) == 2
