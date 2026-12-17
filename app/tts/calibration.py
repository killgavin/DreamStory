"""TTS 時長校準：離線、只讀、觀測優先的樣本統計。

目的：從既有工作目錄（manifest + 最終音訊）抽取可證明「文字—音訊」配對的樣本，
依 ``voice_id`` + ``rate`` 分組，輸出可重現的中位數、離散度與相對 250 字／分鐘
fallback 的誤差統計，作為未來是否調整 pacing 的證據來源。

核心邏輯：只讀 ``manifest.json``、來源文字、segments 與最終音訊；每筆樣本都必須
通過 provider、完成狀態、文字 SHA-256、segments 完整性與 ffprobe 實測時長驗證，
再以 ``(voice_id, rate)`` 分組；候選係數只在樣本數與時長帶皆達門檻時提出，且一律
``candidate_applied = False``。

關鍵風險：這不是校準生效機制。不得改寫 250 fallback、不得自動套用候選係數、
不得連線、不得改寫 manifest 或音訊、不得刪除快取；任何無法證明配對的樣本都必須
排除並留下原因碼；報告也不得輸出故事全文、金鑰、秘密或絕對私人路徑。
"""

from __future__ import annotations

import json
import math
import shutil
import subprocess
from dataclasses import dataclass
from enum import StrEnum
from pathlib import Path
from typing import Any, Callable, Iterable, Sequence

from app.core.cache import file_sha256
from app.core.manifest import ManifestError, read_manifest
from app.imports.text_source import load_text_source, sha256_text
from app.models import JobManifest, JobState, ProcessingMode, SegmentState, SourceType
from app.tts.duration import (
    DEFAULT_CHARS_PER_MINUTE,
    PACING_POLICY_VERSION,
    count_speech_chars,
    pacing_policy_for_prompt_version,
)

#: 報告結構版本。欄位語意改變時必須升版，讓下游能分辨舊報告。
CALIBRATION_REPORT_VERSION = "calibration-report-v1"

#: 工作目錄內可選的音訊側錄檔名。它只會被讀取；不存在時代表「沒有任何標記」。
AUDIO_METADATA_FILENAME = "audio-metadata.json"

#: 與 app.audio.processor.LONG_SILENCE_SECONDS 對齊；僅用於讀取既有標記。
LONG_SILENCE_THRESHOLD_SEC = 8.0

#: 相對誤差在此範圍內視為 neutral，避免把浮點噪音解讀成偏差方向。
BIAS_TOLERANCE = 0.02

DEFAULT_MIN_SAMPLES = 10
DEFAULT_MIN_BANDS = 2

BAND_SHORT = "short"
BAND_MEDIUM = "medium"
BAND_LONG = "long"

GROUP_OK = "OK"
GROUP_INSUFFICIENT_DATA = "INSUFFICIENT_DATA"

BIAS_OVERESTIMATE = "overestimate"
BIAS_UNDERESTIMATE = "underestimate"
BIAS_NEUTRAL = "neutral"

DERIVATION_MEASURED = "measured_at_rate_1"
DERIVATION_LINEAR = "linear_approximation"

#: 時長帶定義。short < 10 分鐘、medium 10–20 分鐘（含端點）、long > 20 分鐘。
DURATION_BAND_DEFINITIONS: tuple[dict[str, Any], ...] = (
    {"band": BAND_SHORT, "min_sec": 0.0, "max_sec": 600.0, "max_inclusive": False},
    {"band": BAND_MEDIUM, "min_sec": 600.0, "max_sec": 1200.0, "max_inclusive": True},
    {"band": BAND_LONG, "min_sec": 1200.0, "max_sec": None, "max_inclusive": False},
)


class ExclusionReason(StrEnum):
    """穩定的樣本排除原因碼；輸出時不得任意改名，否則統計無法回溯比較。"""

    CORRUPT_MANIFEST = "CORRUPT_MANIFEST"
    MOCK_PROVIDER = "MOCK_PROVIDER"
    UNKNOWN_PROVIDER = "UNKNOWN_PROVIDER"
    JOB_NOT_COMPLETED = "JOB_NOT_COMPLETED"
    PARTIAL_REVISION_AUDIO = "PARTIAL_REVISION_AUDIO"
    MISSING_TEXT = "MISSING_TEXT"
    UNREADABLE_TEXT = "UNREADABLE_TEXT"
    TEXT_HASH_MISMATCH = "TEXT_HASH_MISMATCH"
    UNVERIFIED_TEXT_VERSION = "UNVERIFIED_TEXT_VERSION"
    MISSING_AUDIO = "MISSING_AUDIO"
    AUDIO_UNREADABLE = "AUDIO_UNREADABLE"
    INVALID_DURATION = "INVALID_DURATION"
    UNTRACEABLE_SEGMENT_AUDIO = "UNTRACEABLE_SEGMENT_AUDIO"
    AUDIO_HAS_BACKGROUND_MUSIC = "AUDIO_HAS_BACKGROUND_MUSIC"
    AUDIO_LONG_SILENCE = "AUDIO_LONG_SILENCE"
    DUPLICATE_SAMPLE = "DUPLICATE_SAMPLE"
    UNEXPECTED_ERROR = "UNEXPECTED_ERROR"


class AudioProbeError(RuntimeError):
    """ffprobe 無法提供可用時長；呼叫端必須轉成排除原因而不是讓例外外洩。"""


def ffprobe_duration_seconds(
    audio_path: str | Path,
    *,
    ffprobe: str | None = None,
    timeout_sec: float = 30.0,
) -> float:
    """以 ffprobe 唯讀量測實際音訊秒數。

    核心邏輯：只呼叫 ffprobe 讀取容器 ``format.duration``，不轉檔、不寫檔、不連線，
    也不自行判定正負值，讓上層統一轉成 ``INVALID_DURATION``。
    關鍵風險：此值才是唯一權威時長；任何估算都不得覆蓋它。
    """
    executable = ffprobe or shutil.which("ffprobe")
    if not executable:
        raise AudioProbeError("ffprobe executable was not found")
    try:
        completed = subprocess.run(
            [
                executable,
                "-v",
                "error",
                "-show_entries",
                "format=duration",
                "-of",
                "json",
                str(audio_path),
            ],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=timeout_sec,
            check=False,
        )
    except (OSError, subprocess.SubprocessError) as exc:
        raise AudioProbeError("ffprobe could not be executed") from exc
    if completed.returncode != 0:
        raise AudioProbeError("ffprobe could not read the audio duration")
    try:
        payload = json.loads(completed.stdout)
        value = float(payload["format"]["duration"])
    except (ValueError, KeyError, TypeError) as exc:
        raise AudioProbeError("ffprobe returned no usable duration") from exc
    if not math.isfinite(value):
        raise AudioProbeError("ffprobe returned a non-finite duration")
    return value


@dataclass(frozen=True)
class CalibrationSample:
    """一筆已證明配對的校準樣本；只含識別碼、雜湊與量測值，不含故事全文。"""

    job_id: str
    voice_id: str
    rate: float
    provider: str
    text_sha256: str
    text_char_count: int
    text_source: str
    audio_rel_path: str | None
    audio_location: str
    audio_sha256: str
    audio_size_bytes: int
    audio_duration_sec: float
    duration_band: str
    effective_cpm: float
    segment_count: int
    pronunciation_override_count: int
    prompt_version: str
    pacing_policy_version: str
    manifest_schema_version: int


@dataclass(frozen=True)
class ExclusionRecord:
    """一筆被排除的候選樣本及其原因；``detail`` 只能是無路徑的簡短說明。"""

    job_ref: str
    reason: ExclusionReason
    detail: str


@dataclass(frozen=True)
class CalibrationScan:
    """一次目錄掃描的完整結果：已接受樣本與排除紀錄。

    ``CalibrationScan`` 本身不序列化；報告只由 :func:`build_report` 產生，
    避免出現兩套不同的 JSON 形狀。
    """

    job_directory_count: int
    samples: tuple[CalibrationSample, ...]
    exclusions: tuple[ExclusionRecord, ...]


@dataclass(frozen=True)
class CandidateCoefficient:
    """門檻達成時提出的候選係數；永遠不會被自動套用。"""

    chars_per_minute: float
    rate: float
    derivation: str
    sample_count: int
    duration_bands: tuple[str, ...]
    applied: bool = False
    requires_formal_decision: bool = True

    def to_dict(self) -> dict[str, Any]:
        return {
            "chars_per_minute": _round(self.chars_per_minute, 1),
            "rate": self.rate,
            "derivation": self.derivation,
            "sample_count": self.sample_count,
            "duration_bands": list(self.duration_bands),
            "candidate_applied": self.applied,
            "requires_formal_decision": self.requires_formal_decision,
        }


@dataclass(frozen=True)
class CalibrationGroup:
    """同一 ``voice_id`` + ``rate`` 的樣本統計；不同 rate 永不混算。"""

    voice_id: str
    rate: float
    samples: tuple[CalibrationSample, ...]
    sample_count: int
    distinct_job_count: int
    duration_bands: tuple[str, ...]
    status: str
    insufficient_reasons: tuple[str, ...]
    effective_cpm_median: float | None
    effective_cpm_mad: float | None
    effective_cpm_pstdev: float | None
    effective_cpm_min: float | None
    effective_cpm_max: float | None
    relative_error_median: float | None
    relative_error_median_abs: float | None
    relative_error_p90_abs: float | None
    bias_direction: str | None
    implied_cpm_at_rate_1_median: float | None
    implied_derivation: str | None
    candidate: CandidateCoefficient | None
    baseline_cpm: float

    def to_dict(self) -> dict[str, Any]:
        return {
            "voice_id": self.voice_id,
            "rate": self.rate,
            "status": self.status,
            "sample_count": self.sample_count,
            "distinct_job_count": self.distinct_job_count,
            "duration_bands": list(self.duration_bands),
            "insufficient_reasons": list(self.insufficient_reasons),
            "effective_cpm": {
                "median": _round_or_none(self.effective_cpm_median, 4),
                "mad": _round_or_none(self.effective_cpm_mad, 4),
                "pstdev": _round_or_none(self.effective_cpm_pstdev, 4),
                "min": _round_or_none(self.effective_cpm_min, 4),
                "max": _round_or_none(self.effective_cpm_max, 4),
            },
            "baseline_comparison": {
                "baseline_chars_per_minute": self.baseline_cpm,
                "relative_error_median": _round_or_none(self.relative_error_median, 6),
                "relative_error_median_abs": _round_or_none(self.relative_error_median_abs, 6),
                "relative_error_p90_abs": _round_or_none(self.relative_error_p90_abs, 6),
                "bias_direction": self.bias_direction,
                "bias_tolerance": BIAS_TOLERANCE,
            },
            "implied_chars_per_minute_at_rate_1": {
                "median": _round_or_none(self.implied_cpm_at_rate_1_median, 4),
                "derivation": self.implied_derivation,
            },
            "candidate": self.candidate.to_dict() if self.candidate is not None else None,
            "samples": [_sample_payload(item, self.baseline_cpm) for item in self.samples],
        }


@dataclass(frozen=True)
class CalibrationReport:
    """完整校準報告；``candidate_applied`` 固定為 False。"""

    report_version: str
    baseline_cpm: float
    baseline_policy_version: str
    min_samples: int
    min_duration_bands: int
    job_directory_count: int
    groups: tuple[CalibrationGroup, ...]
    exclusions: tuple[ExclusionRecord, ...]
    accepted_sample_count: int
    excluded_candidate_count: int
    candidate_applied: bool = False
    enabling_requires_formal_decision: bool = True

    def to_dict(self) -> dict[str, Any]:
        reason_counts: dict[str, int] = {}
        for record in self.exclusions:
            key = record.reason.value
            reason_counts[key] = reason_counts.get(key, 0) + 1
        ok_groups = sum(1 for group in self.groups if group.status == GROUP_OK)
        return {
            "report_version": self.report_version,
            "capability": "tts-duration-calibration",
            "mode": "observation_only",
            "status": GROUP_OK if ok_groups else GROUP_INSUFFICIENT_DATA,
            "candidate_applied": self.candidate_applied,
            "enabling_requires_formal_decision": self.enabling_requires_formal_decision,
            "baseline": {
                "chars_per_minute": self.baseline_cpm,
                "rate_reference": 1.0,
                "policy_version": self.baseline_policy_version,
                "status": "provisional_fallback_not_measured",
                "unchanged_by_this_report": True,
            },
            "requirements": {
                "min_samples": self.min_samples,
                "min_duration_bands": self.min_duration_bands,
                "duration_bands": [dict(item) for item in DURATION_BAND_DEFINITIONS],
            },
            "summary": {
                "job_directories_scanned": self.job_directory_count,
                "accepted_samples": self.accepted_sample_count,
                "distinct_accepted_jobs": len({item.job_id for item in _all_samples(self.groups)}),
                "excluded_candidates": self.excluded_candidate_count,
                "exclusion_reason_counts": dict(sorted(reason_counts.items())),
                "group_count": len(self.groups),
                "ok_groups": ok_groups,
                "insufficient_groups": len(self.groups) - ok_groups,
                "candidate_proposals": sum(1 for group in self.groups if group.candidate is not None),
            },
            "groups": [group.to_dict() for group in self.groups],
            "exclusions": [_exclusion_payload(item) for item in self.exclusions],
            "notes": _report_notes(),
        }

    def to_json(self, *, indent: int = 2) -> str:
        """序列化為穩定排序的 JSON 文字，供 CLI 與測試比對。"""
        return json.dumps(self.to_dict(), ensure_ascii=False, indent=indent, sort_keys=True)


def duration_band(seconds: float) -> str:
    """依實測秒數回傳時長帶；端點 600 與 1200 秒屬於 medium。"""
    if seconds < 600.0:
        return BAND_SHORT
    if seconds <= 1200.0:
        return BAND_MEDIUM
    return BAND_LONG


def scan_jobs(
    jobs_root: str | Path,
    *,
    duration_reader: Callable[[Path], float] | None = None,
) -> CalibrationScan:
    """掃描工作根目錄，回傳已驗證樣本與所有排除原因。

    核心邏輯：逐一面對每個工作目錄獨立驗證；任何資料問題都轉成 ``ExclusionRecord``，
    讓單一壞工作不影響其他樣本。目錄不存在時視為空掃描（CLI 另行檢查路徑）。
    關鍵風險：只讀不寫；``duration_reader`` 可注入，讓測試完全離線且不依賴 ffprobe。
    """
    root = Path(jobs_root)
    reader = duration_reader or ffprobe_duration_seconds
    job_directories = _job_directories(root)
    samples: list[CalibrationSample] = []
    exclusions: list[ExclusionRecord] = []
    # Dedupe on the *content* that proves a sample, not on the job id: copying
    # one synthesized story into ten job folders must never satisfy the
    # "10 independent samples" gate. Same text + same voice/rate + same audio
    # bytes is one observation, whichever job id carries it.
    accepted_keys: set[tuple[str, str, str, float, str, float]] = set()
    for directory in job_directories:
        try:
            candidate = _sample_from_job(directory, root, reader)
        except Exception as exc:  # noqa: BLE001 - 單一工作失敗不得中斷整體掃描
            exclusions.append(
                ExclusionRecord(_directory_reference(directory), ExclusionReason.UNEXPECTED_ERROR, type(exc).__name__)
            )
            continue
        if not isinstance(candidate, CalibrationSample):
            exclusions.append(candidate)
            continue
        duplicate_key = (
            candidate.text_sha256,
            candidate.audio_sha256,
            candidate.voice_id,
            candidate.rate,
            candidate.prompt_version,
            round(candidate.audio_duration_sec, 3),
        )
        if duplicate_key in accepted_keys:
            exclusions.append(
                ExclusionRecord(
                    candidate.job_id,
                    ExclusionReason.DUPLICATE_SAMPLE,
                    "same text/audio/voice/rate/prompt-version sample already accepted under another job",
                )
            )
            continue
        accepted_keys.add(duplicate_key)
        samples.append(candidate)
    samples.sort(key=lambda item: (item.voice_id, item.rate, item.job_id))
    exclusions.sort(key=lambda item: (item.reason.value, item.job_ref))
    return CalibrationScan(len(job_directories), tuple(samples), tuple(exclusions))


def collect_samples(
    jobs_root: str | Path,
    *,
    duration_reader: Callable[[Path], float] | None = None,
) -> tuple[CalibrationSample, ...]:
    """只回傳已接受樣本的便利入口；排除明細請改用 :func:`scan_jobs`。"""
    return scan_jobs(jobs_root, duration_reader=duration_reader).samples


def build_report(
    samples: Iterable[CalibrationSample],
    *,
    exclusions: Iterable[ExclusionRecord] = (),
    job_directory_count: int | None = None,
    baseline_cpm: float = DEFAULT_CHARS_PER_MINUTE,
    min_samples: int = DEFAULT_MIN_SAMPLES,
    min_bands: int = DEFAULT_MIN_BANDS,
) -> CalibrationReport:
    """把樣本分組並計算統計、門檻狀態與候選係數。

    核心邏輯：以 ``(voice_id, rate)`` 為唯一分組鍵，先算描述統計，再只用
    「樣本數、獨立工作數、時長帶數」判定門檻；未達門檻一律 ``INSUFFICIENT_DATA``。
    關鍵風險：候選係數僅是待決策的提案，``candidate_applied`` 永遠為 False；
    rate 不等於 1.0 的回推值只能標記 ``linear_approximation``。
    """
    if isinstance(baseline_cpm, bool) or not isinstance(baseline_cpm, (int, float)):
        raise ValueError("baseline_cpm must be a positive number")
    if not math.isfinite(float(baseline_cpm)) or float(baseline_cpm) <= 0:
        raise ValueError("baseline_cpm must be a positive finite number")
    if isinstance(min_samples, bool) or not isinstance(min_samples, int) or min_samples < 1:
        raise ValueError("min_samples must be a positive integer")
    if isinstance(min_bands, bool) or not isinstance(min_bands, int) or min_bands < 1:
        raise ValueError("min_bands must be a positive integer")
    accepted = tuple(samples)
    excluded = tuple(exclusions)
    buckets: dict[tuple[str, float], list[CalibrationSample]] = {}
    for sample in accepted:
        buckets.setdefault((sample.voice_id, float(sample.rate)), []).append(sample)
    groups = tuple(
        _build_group(
            voice_id,
            rate,
            tuple(buckets[(voice_id, rate)]),
            baseline_cpm=float(baseline_cpm),
            min_samples=min_samples,
            min_bands=min_bands,
        )
        for voice_id, rate in sorted(buckets)
    )
    return CalibrationReport(
        report_version=CALIBRATION_REPORT_VERSION,
        baseline_cpm=float(baseline_cpm),
        baseline_policy_version=PACING_POLICY_VERSION,
        min_samples=min_samples,
        min_duration_bands=min_bands,
        job_directory_count=job_directory_count if job_directory_count is not None else len({item.job_id for item in accepted}),
        groups=groups,
        exclusions=excluded,
        accepted_sample_count=len(accepted),
        excluded_candidate_count=len(excluded),
    )


def render_report(report: CalibrationReport) -> str:
    """把報告轉成 CLI 用的 JSON 文字；內容不含故事全文或絕對路徑。"""
    return report.to_json()


def _build_group(
    voice_id: str,
    rate: float,
    samples: tuple[CalibrationSample, ...],
    *,
    baseline_cpm: float,
    min_samples: int,
    min_bands: int,
) -> CalibrationGroup:
    """建立單一 voice+rate 群組的描述統計與門檻判定。"""
    cpms = [sample.effective_cpm for sample in samples]
    relative_errors = [_relative_error(sample, baseline_cpm) for sample in samples]
    absolute_errors = [abs(value) for value in relative_errors]
    median_cpm = _median(cpms)
    bands = tuple(sorted({sample.duration_band for sample in samples}))
    distinct_jobs = len({sample.job_id for sample in samples})
    insufficient: list[str] = []
    if len(samples) < min_samples:
        insufficient.append("SAMPLE_COUNT_BELOW_MINIMUM")
    if distinct_jobs < min_samples:
        insufficient.append("DISTINCT_JOBS_BELOW_MINIMUM")
    if len(bands) < min_bands:
        insufficient.append("DURATION_BANDS_BELOW_MINIMUM")
    status = GROUP_INSUFFICIENT_DATA if insufficient else GROUP_OK
    derivation = DERIVATION_MEASURED if rate == 1.0 else DERIVATION_LINEAR
    implied = (median_cpm / rate) if median_cpm is not None and rate > 0 else None
    candidate = None
    if status == GROUP_OK and median_cpm is not None and implied is not None:
        candidate = CandidateCoefficient(
            chars_per_minute=implied,
            rate=rate,
            derivation=derivation,
            sample_count=len(samples),
            duration_bands=bands,
        )
    return CalibrationGroup(
        voice_id=voice_id,
        rate=rate,
        samples=samples,
        sample_count=len(samples),
        distinct_job_count=distinct_jobs,
        duration_bands=bands,
        status=status,
        insufficient_reasons=tuple(insufficient),
        effective_cpm_median=median_cpm,
        effective_cpm_mad=_median([abs(value - median_cpm) for value in cpms]) if median_cpm is not None else None,
        effective_cpm_pstdev=_pstdev(cpms),
        effective_cpm_min=min(cpms) if cpms else None,
        effective_cpm_max=max(cpms) if cpms else None,
        relative_error_median=_median(relative_errors),
        relative_error_median_abs=_median(absolute_errors),
        relative_error_p90_abs=_percentile(absolute_errors, 0.9),
        bias_direction=_bias_direction(_median(relative_errors)),
        implied_cpm_at_rate_1_median=implied,
        implied_derivation=derivation if implied is not None else None,
        candidate=candidate,
        baseline_cpm=baseline_cpm,
    )


def _sample_from_job(
    directory: Path,
    root: Path,
    duration_reader: Callable[[Path], float],
) -> CalibrationSample | ExclusionRecord:
    """驗證單一工作目錄；成功回傳樣本，失敗回傳排除紀錄。"""
    manifest_path = directory / "manifest.json"
    try:
        manifest = read_manifest(manifest_path)
    except ManifestError as exc:
        return ExclusionRecord(_directory_reference(directory), ExclusionReason.CORRUPT_MANIFEST, type(exc).__name__)
    reference = manifest.job_id
    provider = (manifest.tts_provider or "").strip().lower()
    if provider == "mock":
        return ExclusionRecord(reference, ExclusionReason.MOCK_PROVIDER, "mock audio is a tone, not speech")
    if provider != "azure":
        return ExclusionRecord(reference, ExclusionReason.UNKNOWN_PROVIDER, "provider is missing or unsupported")
    if manifest.state is not JobState.COMPLETED:
        return ExclusionRecord(reference, ExclusionReason.JOB_NOT_COMPLETED, f"state={manifest.state.value}")
    if manifest.parent_job_id is not None:
        return ExclusionRecord(
            reference,
            ExclusionReason.PARTIAL_REVISION_AUDIO,
            "revision job reuses parent segment audio",
        )
    metadata_exclusion = _audio_metadata_exclusion(directory, reference)
    if metadata_exclusion is not None:
        return metadata_exclusion
    text_result = _verified_text(manifest)
    if isinstance(text_result, ExclusionRecord):
        return text_result
    text = text_result
    char_count = count_speech_chars(text)
    if char_count <= 0:
        return ExclusionRecord(reference, ExclusionReason.MISSING_TEXT, "text has no speech characters")
    audio_path = _resolve_output_path(manifest)
    if audio_path is None or not audio_path.is_file():
        return ExclusionRecord(reference, ExclusionReason.MISSING_AUDIO, "final audio file is missing")
    traceability = _segment_traceability(manifest, directory)
    if traceability is not None:
        return traceability
    try:
        duration = float(duration_reader(audio_path))
    except AudioProbeError as exc:
        return ExclusionRecord(reference, ExclusionReason.AUDIO_UNREADABLE, str(exc))
    except Exception as exc:  # noqa: BLE001 - 注入的 reader 也必須被容錯
        return ExclusionRecord(reference, ExclusionReason.AUDIO_UNREADABLE, type(exc).__name__)
    if not math.isfinite(duration) or duration <= 0:
        return ExclusionRecord(reference, ExclusionReason.INVALID_DURATION, "measured duration is not positive")
    try:
        audio_digest = file_sha256(audio_path)
        audio_size = audio_path.stat().st_size
    except OSError as exc:
        return ExclusionRecord(reference, ExclusionReason.AUDIO_UNREADABLE, type(exc).__name__)
    relative_audio = _relative_audio_path(audio_path, root)
    return CalibrationSample(
        job_id=reference,
        voice_id=manifest.request.voice_id,
        rate=float(manifest.request.rate),
        provider=provider,
        text_sha256=sha256_text(text),
        text_char_count=char_count,
        text_source=_text_source_name(manifest),
        audio_rel_path=relative_audio,
        audio_location="jobs_root" if relative_audio is not None else "outside_jobs_root",
        audio_sha256=audio_digest,
        audio_size_bytes=audio_size,
        audio_duration_sec=duration,
        duration_band=duration_band(duration),
        effective_cpm=char_count * 60.0 / duration,
        segment_count=len(manifest.segments),
        pronunciation_override_count=sum(1 for item in manifest.pronunciation_overrides if item.active),
        prompt_version=manifest.request.prompt_version,
        pacing_policy_version=pacing_policy_for_prompt_version(
            manifest.request.prompt_version, story_kind=manifest.request.story_kind
        ).version,
        manifest_schema_version=manifest.schema_version,
    )


def _verified_text(manifest: JobManifest) -> str | ExclusionRecord:
    """重建實際送入 TTS 的完整文字，並以 SHA-256 證明它屬於目前版本。

    核心邏輯：非 DIRECT 工作取 story segments 串接並逐段比對 ``text_hash``；
    DIRECT 工作重讀不可變來源檔並比對 ``source_content_sha256`` 與各段位移雜湊。
    關鍵風險：缺少 ``source_text_sha256`` 代表無證據顯示音訊屬於此文字版本，必須排除。
    """
    if manifest.request.processing_mode is ProcessingMode.DIRECT:
        if manifest.request.source_type not in (SourceType.PASTE, SourceType.TXT):
            return ExclusionRecord(manifest.job_id, ExclusionReason.MISSING_TEXT, "direct job has no source file")
        source_path = manifest.request.source_path
        if not source_path:
            return ExclusionRecord(manifest.job_id, ExclusionReason.MISSING_TEXT, "source file reference is missing")
        try:
            text = load_text_source(source_path)
        except (OSError, ValueError, UnicodeError) as exc:
            return ExclusionRecord(manifest.job_id, ExclusionReason.UNREADABLE_TEXT, type(exc).__name__)
        if not text:
            return ExclusionRecord(manifest.job_id, ExclusionReason.MISSING_TEXT, "source text is empty")
        if manifest.source_content_sha256 != sha256_text(text):
            return ExclusionRecord(manifest.job_id, ExclusionReason.TEXT_HASH_MISMATCH, "source hash mismatch")
        for record in manifest.segments:
            if record.source_start is None or record.source_end is None:
                return ExclusionRecord(manifest.job_id, ExclusionReason.TEXT_HASH_MISMATCH, "segment has no range")
            if sha256_text(text[record.source_start : record.source_end]) != record.text_hash:
                return ExclusionRecord(manifest.job_id, ExclusionReason.TEXT_HASH_MISMATCH, "segment hash mismatch")
        if manifest.source_text_sha256 != sha256_text(text):
            return ExclusionRecord(
                manifest.job_id,
                ExclusionReason.UNVERIFIED_TEXT_VERSION,
                "no bound text snapshot hash",
            )
        return text
    if manifest.story is None:
        return ExclusionRecord(manifest.job_id, ExclusionReason.MISSING_TEXT, "story text is missing")
    story_segments = manifest.story.segments
    if len(story_segments) != len(manifest.segments):
        return ExclusionRecord(manifest.job_id, ExclusionReason.TEXT_HASH_MISMATCH, "segment count mismatch")
    for story_segment, record in zip(story_segments, manifest.segments):
        if sha256_text(story_segment.text) != record.text_hash:
            return ExclusionRecord(manifest.job_id, ExclusionReason.TEXT_HASH_MISMATCH, "segment hash mismatch")
    from app.story.text_format import canonical_story_text

    text = canonical_story_text(manifest.story, manifest.text_format_version)
    if not text.strip():
        return ExclusionRecord(manifest.job_id, ExclusionReason.MISSING_TEXT, "story text is empty")
    if manifest.source_text_sha256 is None:
        return ExclusionRecord(
            manifest.job_id,
            ExclusionReason.UNVERIFIED_TEXT_VERSION,
            "no bound text snapshot hash",
        )
    if manifest.source_text_sha256 != sha256_text(text):
        return ExclusionRecord(manifest.job_id, ExclusionReason.TEXT_HASH_MISMATCH, "text snapshot hash mismatch")
    return text


def _segment_traceability(manifest: JobManifest, directory: Path) -> ExclusionRecord | None:
    """確認每段已完成的 segment 音訊仍存在且（若有）雜湊相符。

    核心邏輯：完成的工作必須留下全部 DONE 且可讀的 segment 檔案與最終音訊，
    否則無法證明音訊未被局部替換。
    關鍵風險：只讀檔；缺少 checksum 側檔時僅要求檔案存在且非空。
    """
    if not manifest.segments:
        return ExclusionRecord(manifest.job_id, ExclusionReason.UNTRACEABLE_SEGMENT_AUDIO, "no segment records")
    for record in manifest.segments:
        if record.state is not SegmentState.DONE or not record.file_path:
            return ExclusionRecord(
                manifest.job_id,
                ExclusionReason.UNTRACEABLE_SEGMENT_AUDIO,
                f"segment {record.index} is {record.state.value}",
            )
        artifact = Path(record.file_path)
        try:
            if not artifact.is_file() or artifact.stat().st_size <= 0:
                return ExclusionRecord(
                    manifest.job_id,
                    ExclusionReason.UNTRACEABLE_SEGMENT_AUDIO,
                    f"segment {record.index} audio is missing",
                )
            checksum_path = artifact.with_suffix(artifact.suffix + ".sha256")
            if checksum_path.is_file():
                expected = checksum_path.read_text(encoding="ascii").strip()
                if expected and file_sha256(artifact) != expected:
                    return ExclusionRecord(
                        manifest.job_id,
                        ExclusionReason.UNTRACEABLE_SEGMENT_AUDIO,
                        f"segment {record.index} checksum mismatch",
                    )
        except (OSError, UnicodeError) as exc:
            return ExclusionRecord(manifest.job_id, ExclusionReason.UNTRACEABLE_SEGMENT_AUDIO, type(exc).__name__)
    return None


def _audio_metadata_exclusion(directory: Path, job_reference: str) -> ExclusionRecord | None:
    """讀取可選的音訊側錄標記；有背景音樂或長靜音標記時排除。

    核心邏輯：目前流程不持久化靜音告警，因此只能信任既有標記檔；檔案不存在即代表
    沒有任何標記。無法解析的標記檔不得被當成「已標記」，也不能中斷掃描。
    關鍵風險：不得推論未標記的音訊一定乾淨；此函式只負責排除「已知受影響」樣本。
    """
    path = directory / AUDIO_METADATA_FILENAME
    if not path.is_file():
        return None
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeError, ValueError):
        return None
    if not isinstance(payload, dict):
        return None
    if payload.get("background_music") is True:
        return ExclusionRecord(job_reference, ExclusionReason.AUDIO_HAS_BACKGROUND_MUSIC, "metadata marks background music")
    silencing = payload.get("long_silence_sec")
    if isinstance(silencing, (int, float)) and not isinstance(silencing, bool):
        if float(silencing) >= LONG_SILENCE_THRESHOLD_SEC:
            return ExclusionRecord(job_reference, ExclusionReason.AUDIO_LONG_SILENCE, "metadata marks a long silence")
    return None


def _text_source_name(manifest: JobManifest) -> str:
    """標示文字來源類別（story 或 source_file），不揭露任何路徑。"""
    return "source_file" if manifest.request.processing_mode is ProcessingMode.DIRECT else "story"


def _resolve_output_path(manifest: JobManifest) -> Path | None:
    """把 manifest 的最終音訊路徑轉成 Path；空白或無效時回傳 None。"""
    raw = manifest.output_path
    if not isinstance(raw, str) or not raw.strip():
        return None
    return Path(raw)


def _relative_audio_path(audio_path: Path, root: Path) -> str | None:
    """若音訊位於工作根目錄內，回傳相對路徑；否則回傳 None 以避免外洩絕對路徑。"""
    try:
        return audio_path.resolve().relative_to(root.resolve()).as_posix()
    except (OSError, ValueError):
        return None


def _directory_reference(directory: Path) -> str:
    """為無法讀取 manifest 的目錄產生不含原始名稱的穩定參照。"""
    return "dir-" + sha256_text(directory.name)[:12]


def _job_directories(root: Path) -> tuple[Path, ...]:
    """列出含 manifest.json 的工作目錄，並以名稱排序確保輸出可重現。"""
    try:
        if not root.is_dir():
            return ()
        entries = [item for item in root.iterdir() if item.is_dir() and (item / "manifest.json").is_file()]
    except OSError:
        return ()
    return tuple(sorted(entries, key=lambda item: item.name))


def _relative_error(sample: CalibrationSample, baseline_cpm: float) -> float:
    """回傳 (baseline 估算秒數 - 實測秒數) / 實測秒數。

    估算公式與 app.tts.duration.estimate_speech_seconds 相同（chars*60/(cpm*rate)），
    只是用已計數的字元數避免重新取得全文。
    """
    estimate_sec = sample.text_char_count * 60.0 / (baseline_cpm * sample.rate)
    return (estimate_sec - sample.audio_duration_sec) / sample.audio_duration_sec


def _bias_direction(median_relative_error: float | None) -> str | None:
    """把相對誤差中位數轉成偏差方向；絕對值在容忍範圍內視為 neutral。"""
    if median_relative_error is None:
        return None
    if median_relative_error > BIAS_TOLERANCE:
        return BIAS_OVERESTIMATE
    if median_relative_error < -BIAS_TOLERANCE:
        return BIAS_UNDERESTIMATE
    return BIAS_NEUTRAL


def _median(values: Sequence[float]) -> float | None:
    """回傳中位數；空序列回傳 None。"""
    if not values:
        return None
    ordered = sorted(values)
    middle = len(ordered) // 2
    if len(ordered) % 2:
        return ordered[middle]
    return (ordered[middle - 1] + ordered[middle]) / 2.0


def _pstdev(values: Sequence[float]) -> float | None:
    """回傳母體標準差；空序列回傳 None。"""
    if not values:
        return None
    mean = sum(values) / len(values)
    variance = sum((value - mean) ** 2 for value in values) / len(values)
    return math.sqrt(variance)


def _percentile(values: Sequence[float], fraction: float) -> float | None:
    """以線性內插回傳百分位數；空序列回傳 None。"""
    if not values:
        return None
    ordered = sorted(values)
    if len(ordered) == 1:
        return ordered[0]
    bounded = min(max(fraction, 0.0), 1.0)
    position = bounded * (len(ordered) - 1)
    lower = math.floor(position)
    upper = math.ceil(position)
    if lower == upper:
        return ordered[lower]
    weight = position - lower
    return ordered[lower] + (ordered[upper] - ordered[lower]) * weight


def _round(value: float, digits: int) -> float:
    """固定小數位數，讓報告在不同平台上位元級穩定。"""
    return round(float(value), digits)


def _round_or_none(value: float | None, digits: int) -> float | None:
    """可有可無的數值一起做固定小數位數處理。"""
    return None if value is None else _round(value, digits)


def _exclusion_payload(record: ExclusionRecord) -> dict[str, Any]:
    """序列化排除紀錄；``job_ref`` 只會是 job id 或匿名目錄雜湊。"""
    return {"job_ref": record.job_ref, "reason": record.reason.value, "detail": record.detail}


def _sample_payload(sample: CalibrationSample, baseline_cpm: float) -> dict[str, Any]:
    """序列化樣本證據與相對基準的估算誤差；不含文字內容。"""
    relative_error = _relative_error(sample, baseline_cpm)
    return {
        "job_id": sample.job_id,
        "voice_id": sample.voice_id,
        "rate": sample.rate,
        "provider": sample.provider,
        "text_sha256": sample.text_sha256,
        "text_char_count": sample.text_char_count,
        "text_source": sample.text_source,
        "audio_rel_path": sample.audio_rel_path,
        "audio_location": sample.audio_location,
        "audio_sha256": sample.audio_sha256,
        "audio_size_bytes": sample.audio_size_bytes,
        "audio_duration_sec": _round(sample.audio_duration_sec, 3),
        "duration_band": sample.duration_band,
        "effective_cpm": _round(sample.effective_cpm, 4),
        "baseline_estimate_sec": _round(sample.text_char_count * 60.0 / (baseline_cpm * sample.rate), 3),
        "relative_error": _round(relative_error, 6),
        "segment_count": sample.segment_count,
        "pronunciation_override_count": sample.pronunciation_override_count,
        "prompt_version": sample.prompt_version,
        "pacing_policy_version": sample.pacing_policy_version,
        "manifest_schema_version": sample.manifest_schema_version,
    }


def _all_samples(groups: Iterable[CalibrationGroup]) -> list[CalibrationSample]:
    """展開所有群組樣本，用於報告摘要的獨立工作計數。"""
    collected: list[CalibrationSample] = []
    for group in groups:
        collected.extend(group.samples)
    return collected


def _report_notes() -> list[str]:
    """固定順序的報告聲明；明確說明未啟用、未連線、未改寫任何既有資料。"""
    return [
        "Observation only: this report never changes the 250 chars-per-minute fallback.",
        "candidate_applied is always false; enabling any candidate requires a new formal decision.",
        "Rate values are never merged; a rate-1.0 coefficient back-derived from another rate is only a linear_approximation.",
        "Mock provider samples are excluded; a synthetic tone can never prove real speech pacing.",
        "Samples must hash-match their bound text snapshot and expose the measured ffprobe duration.",
        "The report contains job ids, hashes and counts only: no story text, secrets or absolute paths.",
    ]
