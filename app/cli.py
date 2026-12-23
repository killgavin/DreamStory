"""Command-line story generation + narration, Oracle imp/exp style.

Run with ``python -m app.cli``:

- No arguments: ask for each required parameter one by one (mode, topic
  or idiom, duration minutes, whether to synthesize speech); every
  question shows its default and Enter accepts it.
- With arguments: one line runs the whole flow, e.g.
  ``python -m app.cli --mode idiom-bedtime --topic 刻舟求劍 --minutes 10 --tts``.
  Missing values are still asked for when stdin is a terminal; in a
  batch file (no terminal) only ``--topic`` is required and the rest
  fall back to the defaults below.

All provider/voice/key/BGM configuration comes from the existing
settings file shared with the GUI; CLI flags only override a single run
and are never written back (except an Azure region typed at the prompt,
mirroring the GUI).  Fee confirmations mirror the GUI: remote LLM and
Azure F0 confirm up front, Gemini paid calls confirm with the actual
cache-miss count after the draft exists.  ``--yes`` skips every
confirmation for batch use.
"""

from __future__ import annotations

import argparse
import re
import sys
import threading
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Callable, Mapping
from urllib.parse import urlsplit

from app.config.paths import DreamStoryPaths
from app.config.settings import AppSettings, SettingsError, load_settings, save_settings
from app.gui.job_runner import JobRunner
from app.llm.adapter import RemoteAuthorization
from app.models import (
    JobRequest,
    JobState,
    NarrativeStyle,
    ProcessingMode,
    SourceType,
    StoryKind,
)
from app.security.azure_speech_credentials import (
    AzureSpeechCredentialResolver,
    resolve_azure_region,
)
from app.security.gemini_credentials import GeminiCredentialResolver
from app.story.planning import (
    max_remote_llm_calls,
    remote_call_breakdown,
    sentence_prosody_applies,
)
from app.story.validation import StoryValidationError, validate_topic

#: CLI mode name -> (story kind, narrative style, display label).
MODES: dict[str, tuple[StoryKind, NarrativeStyle, str]] = {
    "original": (StoryKind.ORIGINAL, NarrativeStyle.BEDTIME, "原創睡前故事"),
    "idiom": (StoryKind.IDIOM, NarrativeStyle.STANDARD, "成語典故故事"),
    "idiom-bedtime": (StoryKind.IDIOM, NarrativeStyle.BEDTIME, "成語睡前故事"),
}

_MODE_ALIASES = {
    "1": "original",
    "2": "idiom",
    "3": "idiom-bedtime",
    "原創": "original",
    "原創睡前": "original",
    "原創睡前故事": "original",
    "成語": "idiom",
    "成語典故": "idiom",
    "成語典故故事": "idiom",
    "成語睡前": "idiom-bedtime",
    "成語睡前故事": "idiom-bedtime",
}

_YES_WORDS = {"y", "yes", "是", "好", "要"}
_NO_WORDS = {"n", "no", "否", "不要"}


class CliError(Exception):
    """User-facing CLI failure with a process exit code."""

    def __init__(self, message: str, exit_code: int = 1) -> None:
        super().__init__(message)
        self.exit_code = exit_code


@dataclass
class CliOptions:
    mode: str
    topic: str
    minutes: int
    tts: bool
    provider: str
    voice: str
    rate: float
    yes: bool
    print_story: bool


class _Parser(argparse.ArgumentParser):
    def error(self, message: str) -> None:  # noqa: D102 - argparse hook
        self.print_usage(sys.stderr)
        print(f"錯誤：{message}（用 --help 看完整說明）", file=sys.stderr)
        raise SystemExit(2)


def build_parser() -> argparse.ArgumentParser:
    parser = _Parser(
        prog="python -m app.cli",
        description=(
            "DreamStory CLI：不開 GUI，產生故事並（可選）配音。"
            "不加參數時逐一詢問必要參數（Enter 用預設值）；"
            "設定讀現有設定檔，與 GUI 共用。"
        ),
        epilog=(
            "範例：\n"
            "  python -m app.cli\n"
            "  python -m app.cli --mode idiom-bedtime --topic 刻舟求劍 --minutes 10 --tts\n"
            "  python -m app.cli --topic 狐狸和月亮 --no-tts\n"
            "  python -m app.cli --topic 狐狸和月亮 --provider azure --voice zh-TW-YunJheNeural --yes"
        ),
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    parser.add_argument(
        "--mode",
        choices=sorted(MODES),
        help="故事模式：original=原創睡前故事、idiom=成語典故故事、"
        "idiom-bedtime=成語睡前故事（預設 original）",
    )
    parser.add_argument("--topic", help="主題或成語（1–100 字）")
    parser.add_argument(
        "--minutes", type=int, help="設定時間（分鐘，正整數；預設讀設定檔）"
    )
    tts_group = parser.add_mutually_exclusive_group()
    tts_group.add_argument(
        "--tts", dest="tts", action="store_true", default=None,
        help="產生語音（預設）",
    )
    tts_group.add_argument(
        "--no-tts", dest="tts", action="store_false",
        help="只產生故事文字，不配音",
    )
    parser.add_argument(
        "--provider",
        choices=("azure", "gemini", "mock"),
        help="本次 TTS provider，覆蓋設定檔（不寫回）",
    )
    parser.add_argument(
        "--voice",
        help="本次聲線 ID，覆蓋設定檔（Azure 如 zh-TW-YunJheNeural、"
        "Gemini 如 Achernar；不寫回）",
    )
    parser.add_argument(
        "--rate", type=float, help="本次語速 0.80–1.00（預設讀設定檔）"
    )
    parser.add_argument(
        "--output-dir", help="本次輸出資料夾，覆蓋設定檔（不寫回）"
    )
    parser.add_argument(
        "--settings", help="設定檔路徑（預設與 GUI 相同位置）"
    )
    parser.add_argument(
        "--yes", "-y", action="store_true",
        help="跳過所有確認（遠端 LLM、Azure F0、Gemini 付費），供批次檔使用",
    )
    parser.add_argument(
        "--print-story", action="store_true",
        help="完成後把故事全文印到終端",
    )
    return parser


class _Console:
    """Thin input/output wrapper so tests can feed stdin and capture text."""

    def __init__(
        self,
        input_fn: Callable[[str], str] | None,
        print_fn: Callable[..., None] | None,
        err_fn: Callable[..., None] | None,
    ) -> None:
        self._input = input_fn or input
        self._print = print_fn or print
        self._err = err_fn or (lambda *a, **k: print(*a, file=sys.stderr, **k))

    def say(self, message: str = "") -> None:
        self._print(message)

    def error(self, message: str) -> None:
        self._err(message)

    def ask(self, prompt: str) -> str:
        try:
            return self._input(prompt)
        except EOFError:
            raise CliError("輸入結束，已取消。", exit_code=2) from None

    def ask_yes_no(self, prompt: str, *, default: bool) -> bool:
        suffix = "[Y/n]" if default else "[y/N]"
        while True:
            answer = self.ask(f"{prompt} {suffix}：").strip().lower()
            if not answer:
                return default
            if answer in _YES_WORDS:
                return True
            if answer in _NO_WORDS:
                return False
            self.say("請輸入 y 或 n（直接 Enter 用預設值）。")


def _parse_mode(value: str) -> str | None:
    token = value.strip().lower()
    if token in MODES:
        return token
    return _MODE_ALIASES.get(value.strip())


def _collect_options(
    args: argparse.Namespace,
    settings: AppSettings,
    console: _Console,
    *,
    interactive: bool,
) -> CliOptions:
    """Fill missing parameters Oracle-style: prompt, or default in batch."""
    provider = args.provider or settings.tts.provider
    default_voice = (
        settings.tts.gemini_voice_id if provider == "gemini" else settings.tts.voice_id
    )

    mode = args.mode
    if mode is None:
        if interactive:
            console.say("模式：1=原創睡前故事  2=成語典故故事  3=成語睡前故事")
            while True:
                answer = console.ask("請選擇模式（預設 1）：")
                if not answer.strip():
                    mode = "original"
                    break
                parsed = _parse_mode(answer)
                if parsed is not None:
                    mode = parsed
                    break
                console.say("看不懂這個模式，請輸入 1、2、3 或模式名稱。")
        else:
            mode = "original"

    topic = args.topic
    if topic is None:
        if not interactive:
            raise CliError(
                "缺少 --topic。批次執行請加上 --topic，或直接執行不加參數逐一詢問。",
                exit_code=2,
            )
        label = "成語" if mode != "original" else "主題"
        while True:
            answer = console.ask(f"{label}：")
            try:
                topic = validate_topic(answer)
                break
            except StoryValidationError as exc:
                console.say(f"輸入有誤：{exc}，請重新輸入。")
    else:
        try:
            topic = validate_topic(topic)
        except StoryValidationError as exc:
            raise CliError(str(exc), exit_code=2) from None

    minutes = args.minutes
    if minutes is None:
        if interactive:
            options = "/".join(str(item) for item in settings.story.duration_options_min)
            while True:
                answer = console.ask(
                    f"設定時間（分鐘，常用 {options}，預設 {settings.story.duration_min}）："
                ).strip()
                if not answer:
                    minutes = settings.story.duration_min
                    break
                if answer.isdecimal() and int(answer) > 0:
                    minutes = int(answer)
                    break
                console.say("請輸入正整數分鐘（直接 Enter 用預設值）。")
        else:
            minutes = settings.story.duration_min
    elif minutes <= 0:
        raise CliError("--minutes 必須是正整數。", exit_code=2)

    tts = args.tts
    if tts is None:
        tts = (
            console.ask_yes_no("是否產生語音？", default=True)
            if interactive
            else True
        )

    rate = args.rate if args.rate is not None else settings.tts.rate
    if not 0.8 <= float(rate) <= 1.0:
        raise CliError("--rate 必須介於 0.80 與 1.00。", exit_code=2)

    return CliOptions(
        mode=mode,
        topic=topic,
        minutes=minutes,
        tts=tts,
        provider=provider,
        voice=(args.voice or default_voice).strip(),
        rate=float(rate),
        yes=args.yes,
        print_story=args.print_story,
    )


def _llm_authorization(
    settings: AppSettings,
    options: CliOptions,
    console: _Console,
) -> RemoteAuthorization:
    """Mirror the GUI remote-LLM confirmation, fail-closed."""
    kind, style, _label = MODES[options.mode]
    base_url = settings.llm.base_url.strip()
    parsed = urlsplit(base_url)
    host = parsed.hostname or ""
    if parsed.scheme not in {"http", "https"} or not host:
        raise CliError("LLM Base URL 無效；沒有送出請求。請先檢查設定。", exit_code=2)
    is_loopback = host.lower() in {"localhost", "127.0.0.1", "::1"}
    if not is_loopback and parsed.scheme != "https":
        raise CliError("遠端 LLM 必須使用 HTTPS；沒有送出請求。", exit_code=2)
    prosody_authorized = sentence_prosody_applies(
        settings.audio.sentence_prosody_enabled, options.provider
    )
    if not is_loopback and not options.yes:
        calls = max_remote_llm_calls(
            kind, style, sentence_prosody_enabled=prosody_authorized
        )
        breakdown = remote_call_breakdown(
            kind, style, sentence_prosody_enabled=prosody_authorized
        )
        console.say(
            f"這次會將主題文字與生成要求送到 {host}，並使用設定的 LLM API Key。"
        )
        console.say(
            f"本次操作最多送出 {calls} 次 LLM 呼叫（{breakdown}）；"
            "提早通過審查或命中快取時會更少。每次呼叫遇暫時性錯誤時，最多再重試 2 次。"
        )
        console.say(
            "只有在你已核實此服務符合 NT$0 費用與額度政策時才繼續；"
            "費用或額度未知時請取消。"
        )
        if not console.ask_yes_no("是否繼續？", default=False):
            raise CliError("已取消故事生成；未送出請求。", exit_code=0)
    return RemoteAuthorization(
        user_enabled=True,
        target_host=host,
        quota_policy_verified=True,
        estimated_cost_twd=0,
        per_story_budget_twd=0,
        sentence_prosody_authorized=prosody_authorized,
    )


def _safe_stem(value: str) -> str:
    cleaned = re.sub(r'[<>:"/\\|?*\x00-\x1f]', "_", value).strip(" .")
    return cleaned[:48].strip(" .") or "DreamStory"


def _write_story_text(output_dir: Path, title: str, text: str) -> Path:
    """Save the story text next to the audio; never overwrite a different one."""
    output_dir.mkdir(parents=True, exist_ok=True)
    stem = _safe_stem(title)
    candidate = output_dir / f"{stem}.txt"
    suffix = 2
    while candidate.exists():
        try:
            if candidate.read_text(encoding="utf-8") == text:
                return candidate
        except OSError:
            pass
        candidate = output_dir / f"{stem}-{suffix}.txt"
        suffix += 1
    candidate.write_text(text, encoding="utf-8")
    return candidate


def main(
    argv: list[str] | None = None,
    *,
    input_fn: Callable[[str], str] | None = None,
    print_fn: Callable[..., None] | None = None,
    err_fn: Callable[..., None] | None = None,
    paths: DreamStoryPaths | None = None,
    settings: AppSettings | None = None,
    runner: JobRunner | None = None,
    environ: Mapping[str, str] | None = None,
    interactive: bool | None = None,
) -> int:
    console = _Console(input_fn, print_fn, err_fn)
    effective_argv = list(sys.argv[1:] if argv is None else argv)
    args = build_parser().parse_args(effective_argv)
    if interactive is None:
        # No arguments at all always prompts (Oracle imp style), even
        # with redirected stdin; EOF then exits cleanly.  With arguments,
        # missing values only prompt on a real terminal so batch files
        # never hang waiting for input.
        interactive = not effective_argv or bool(
            sys.stdin and sys.stdin.isatty()
        )
    try:
        return _run(
            args,
            console,
            paths=paths,
            settings=settings,
            runner=runner,
            environ=environ,
            interactive=interactive,
        )
    except CliError as exc:
        if exc.exit_code == 0:
            console.say(str(exc))
        else:
            console.error(f"錯誤：{exc}")
        return exc.exit_code
    except KeyboardInterrupt:
        console.error("已取消（Ctrl+C）。")
        return 130
    except Exception as exc:  # noqa: BLE001 - CLI boundary, message only
        code = getattr(exc, "code", None)
        detail = str(exc).strip() or exc.__class__.__name__
        console.error(f"錯誤：{code + '：' if code else ''}{detail}")
        return 1


def _run(
    args: argparse.Namespace,
    console: _Console,
    *,
    paths: DreamStoryPaths | None,
    settings: AppSettings | None,
    runner: JobRunner | None,
    environ: Mapping[str, str] | None,
    interactive: bool,
) -> int:
    paths = paths or (runner.paths if runner is not None else DreamStoryPaths.from_environment())
    if settings is None:
        if runner is not None and not args.settings:
            settings = runner.settings
        else:
            settings_path = Path(args.settings) if args.settings else paths.settings_file
            try:
                settings = load_settings(settings_path)
            except SettingsError as exc:
                raise CliError(f"設定檔無法載入（{settings_path}）：{exc}", exit_code=2) from None
    # Single-run overrides live only in this process; settings.json is
    # untouched (except an Azure region typed at the prompt, as in the GUI).
    if args.provider or args.voice or args.output_dir:
        tts = settings.tts
        if args.provider:
            tts = replace(tts, provider=args.provider)
        if args.voice:
            if tts.provider == "gemini":
                tts = replace(tts, gemini_voice_id=args.voice.strip())
            else:
                tts = replace(tts, voice_id=args.voice.strip())
        settings = replace(
            settings,
            tts=tts,
            output_dir=args.output_dir if args.output_dir else settings.output_dir,
        )
    if runner is None:
        runner = JobRunner(paths, settings)
    else:
        runner.settings = settings

    console.say("DreamStory CLI（產生故事＋配音）")
    console.say(
        f"設定：TTS provider={settings.tts.provider}，"
        f"輸出資料夾={paths.output_dir(settings.output_dir)}"
    )
    options = _collect_options(args, settings, console, interactive=interactive)
    kind, style, label = MODES[options.mode]
    console.say(
        f"模式：{label}；主題：{options.topic}；設定時間：{options.minutes} 分鐘；"
        f"語音：{'產生' if options.tts else '不產生'}"
        + (f"（{options.provider}／{options.voice}／語速 {options.rate:.2f}）" if options.tts else "")
    )

    authorization = _llm_authorization(settings, options, console)

    azure_credentials = AzureSpeechCredentialResolver(
        environment_variable_name=settings.tts.api_key_env_var, environ=environ
    )
    gemini_credentials = GeminiCredentialResolver(
        environment_variable_name=settings.tts.gemini_api_key_env_var, environ=environ
    )
    if options.tts and options.provider == "azure":
        settings = _prepare_azure(
            settings, paths, azure_credentials, options, console, interactive
        )
        runner.settings = settings

    request = JobRequest(
        source_type=SourceType.PROMPT,
        processing_mode=ProcessingMode.GENERATE,
        content=options.topic,
        duration_min=options.minutes,
        voice_id=options.voice,
        rate=options.rate,
        story_kind=kind,
        narrative_style=style,
    )

    last_message = ""

    def progress(event: dict[str, object]) -> None:
        nonlocal last_message
        message = str(event.get("message") or "").strip()
        if message and message != last_message:
            last_message = message
            console.say(f"  {message}")

    cancel_event = threading.Event()
    draft = runner.generate_draft(
        request,
        authorization=authorization,
        progress=progress,
        cancel_event=cancel_event,
    )
    if draft.state is JobState.CANCELLED:
        raise CliError("故事生成已取消。", exit_code=130)
    story_text = runner.get_draft_text(draft.job_id)
    output_dir = paths.output_dir(settings.output_dir)
    story_path = _write_story_text(output_dir, draft.title, story_text)
    console.say(f"故事完成：《{draft.title}》")
    console.say(f"故事文字：{story_path}")
    if options.print_story:
        console.say("")
        console.say(story_text)
        console.say("")
    if not options.tts:
        return 0

    gemini_authorized_calls = 0
    if options.provider == "gemini":
        actual_voice, fallback_from = runner.resolve_gemini_voice(options.voice)
        if fallback_from:
            console.say(
                f"聲線「{fallback_from}」無法用於 Gemini，本次改用「{actual_voice}」。"
            )
        calls = runner.gemini_paid_call_count(
            job_id=draft.job_id, draft_text=story_text, voice_id=options.voice
        )
        if calls > 0:
            resolved = gemini_credentials.resolve()
            if resolved is None:
                raise CliError(
                    f"找不到環境變數 {settings.tts.gemini_api_key_env_var}；"
                    "請先設定 Gemini Key。故事已保存，沒有送出 Gemini 請求。"
                )
            console.say("Gemini 3.8 Flash TTS 是付費 API，不適用 NT$0 政策。")
            console.say(
                f"本次 Gemini 聲線：「{actual_voice}」；實際待呼叫 {calls} 次"
                "（已扣除快取命中；整篇一次生成，超長才依段落切大段）。"
                "金額未確定，Cloud 抵免額是否適用或足夠不保證。"
                "失敗不自動重試；人工重產會重新確認。"
            )
            if not options.yes and not console.ask_yes_no(
                "確認要繼續產生語音嗎？", default=False
            ):
                console.say("已取消 Gemini 語音；故事文字已保存，沒有送出 Gemini 請求。")
                return 0
            gemini_credentials.begin_operation(resolved)
            gemini_authorized_calls = calls
        else:
            console.say("Gemini 語音全部命中快取，無付費呼叫。")
            resolved = gemini_credentials.resolve()
            if resolved is not None:
                gemini_credentials.begin_operation(resolved)

    try:
        outcome = runner.synthesize_draft(
            draft.job_id,
            story_text,
            voice_id=options.voice,
            rate=options.rate,
            progress=progress,
            cancel_event=cancel_event,
            azure_key_provider=azure_credentials.current_key,
            gemini_key_provider=gemini_credentials.current_key,
            gemini_authorized_calls=gemini_authorized_calls,
        )
    finally:
        azure_credentials.end_operation()
        gemini_credentials.end_operation()
    if outcome.state is JobState.CANCELLED:
        raise CliError("語音產生已取消；故事文字已保存。", exit_code=130)
    for warning in outcome.warnings:
        console.say(f"注意：{warning}")
    console.say(f"語音完成：{outcome.output_path}")
    if outcome.duration_sec:
        console.say(f"音檔長度：約 {outcome.duration_sec / 60:.1f} 分鐘")
    return 0


def _prepare_azure(
    settings: AppSettings,
    paths: DreamStoryPaths,
    credentials: AzureSpeechCredentialResolver,
    options: CliOptions,
    console: _Console,
    interactive: bool,
) -> AppSettings:
    """Mirror the GUI Azure F0 confirmation + region/key preflight.

    Returns the settings to use (a prompt-typed region is saved and
    folded in, exactly as the GUI does).
    """
    if not options.yes:
        console.say(
            "請確認此 Azure Speech resource 為 F0，且本月仍在免費額度內。"
            "若方案或剩餘額度未知，請選「否」停止工作。每篇新增 API 費用上限為 NT$0。"
        )
        if not console.ask_yes_no("是否繼續？", default=False):
            raise CliError("已取消 Azure TTS；沒有送出請求。", exit_code=0)
    region = resolve_azure_region(settings.tts.region)
    if not region:
        if not interactive:
            raise CliError(
                "Azure Speech Region 未設定；請先在 GUI 設定頁填寫，"
                "或以互動模式執行輸入。沒有送出 Azure 請求。",
                exit_code=2,
            )
        entered = console.ask("請輸入 Azure Speech Region（儲存於一般設定）：")
        region = resolve_azure_region(entered)
        if not region:
            raise CliError(
                "Region 未設定或格式無效；沒有送出 Azure 請求。", exit_code=2
            )
        updated = replace(settings, tts=replace(settings.tts, region=region))
        try:
            save_settings(updated, paths.settings_file)
        except Exception:
            raise CliError(
                "Region 無法安全儲存；Azure 工作已停止，沒有送出請求。"
            ) from None
        settings = updated
    resolved = credentials.resolve()
    if resolved is None:
        raise CliError(
            f"找不到環境變數 {settings.tts.api_key_env_var}；"
            "請先設定 Azure Speech Key。沒有送出 Azure 請求。"
        )
    credentials.begin_operation(resolved)
    return settings


if __name__ == "__main__":
    raise SystemExit(main())
