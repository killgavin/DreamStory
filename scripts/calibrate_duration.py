"""離線、只讀的 TTS 時長校準 CLI。

目的：對既有工作目錄產生可重現的校準觀測報告，供未來是否調整 pacing 的正式決策使用。

核心邏輯：解析參數 → 以 :func:`app.tts.calibration.scan_jobs` 掃描（預設 ffprobe 量測）
→ :func:`app.tts.calibration.build_report` 分組統計 → 輸出 JSON 到 stdout 或 ``--output``。

關鍵風險：本工具只讀；不啟用候選係數、不改寫 250 fallback、不連線、不刪除任何檔案。
``INSUFFICIENT_DATA`` 是正常結果，因此仍以 exit code 0 結束；只有參數或 I/O 錯誤才非零。
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

if __package__ in (None, ""):
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.tts.calibration import (  # noqa: E402 - repo root must be on sys.path for direct execution
    DEFAULT_MIN_SAMPLES,
    build_report,
    render_report,
    scan_jobs,
)
from app.tts.duration import DEFAULT_CHARS_PER_MINUTE  # noqa: E402


def _positive_float(value: str) -> float:
    """驗證 ``--baseline-cpm`` 為正有限數。"""
    try:
        parsed = float(value)
    except (TypeError, ValueError) as exc:
        raise argparse.ArgumentTypeError("must be a number") from exc
    if not parsed > 0 or parsed != parsed or parsed in (float("inf"), float("-inf")):
        raise argparse.ArgumentTypeError("must be a positive finite number")
    return parsed


def _positive_int(value: str) -> int:
    """驗證 ``--min-samples`` 為正整數。"""
    try:
        parsed = int(value)
    except (TypeError, ValueError) as exc:
        raise argparse.ArgumentTypeError("must be an integer") from exc
    if parsed < 1:
        raise argparse.ArgumentTypeError("must be at least 1")
    return parsed


def build_parser() -> argparse.ArgumentParser:
    """建立 CLI 參數解析器；所有選項皆為唯讀查詢參數。"""
    parser = argparse.ArgumentParser(
        prog="calibrate_duration.py",
        description="Offline, read-only TTS duration calibration report (observation only).",
    )
    parser.add_argument("--jobs-dir", required=True, type=Path, help="jobs root directory to scan (read-only)")
    parser.add_argument("--output", type=Path, default=None, help="write the report to this file instead of stdout")
    parser.add_argument("--format", choices=("json",), default="json", help="report format (only json is supported)")
    parser.add_argument(
        "--baseline-cpm",
        type=_positive_float,
        default=DEFAULT_CHARS_PER_MINUTE,
        help="baseline chars per minute used only for comparison (default: 250)",
    )
    parser.add_argument(
        "--min-samples",
        type=_positive_int,
        default=DEFAULT_MIN_SAMPLES,
        help="minimum independent samples before a group may propose a candidate (default: 10)",
    )
    return parser


def main(argv: list[str] | None = None) -> int:
    """執行掃描並輸出報告；資料不足仍回傳 0。

    核心邏輯：目錄不存在或不是目錄時以 exit code 2 快速失敗，避免誤讀錯誤路徑；
    其餘情況一律產生報告（可能為零樣本），並確保 stdout/stderr 可安全管線化。
    關鍵風險：``--output`` 會覆寫指定檔案，因此路徑必須由使用者明確提供。
    """
    parser = build_parser()
    args = parser.parse_args(argv)
    jobs_dir: Path = args.jobs_dir
    if not jobs_dir.is_dir():
        print(f"error: jobs directory does not exist or is not a directory: {jobs_dir}", file=sys.stderr)
        return 2
    scan = scan_jobs(jobs_dir)
    report = build_report(
        scan.samples,
        exclusions=scan.exclusions,
        job_directory_count=scan.job_directory_count,
        baseline_cpm=args.baseline_cpm,
        min_samples=args.min_samples,
    )
    payload = render_report(report) + "\n"
    if args.output is not None:
        try:
            args.output.parent.mkdir(parents=True, exist_ok=True)
            args.output.write_text(payload, encoding="utf-8")
        except OSError as exc:
            print(f"error: could not write report: {type(exc).__name__}", file=sys.stderr)
            return 2
        print(f"report written to {args.output} ({report.accepted_sample_count} samples)", file=sys.stderr)
        return 0
    sys.stdout.write(payload)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
