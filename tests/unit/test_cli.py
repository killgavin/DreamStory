"""CLI mode: Oracle imp/exp style prompts plus one-line argument runs.

All LLM/TTS work is mock: FakeLLMAdapter for story generation and the
mock TTS provider, so no network or paid call happens here.
"""

from __future__ import annotations

from dataclasses import replace
from pathlib import Path

import pytest

from app.audio.processor import AudioOutput
from app.cli import main
from app.config.paths import DreamStoryPaths
from app.config.settings import AppSettings
from app.gui.job_runner import JobRunner
from app.llm.adapter import LLMGenerationService
from app.llm.fake import FakeLLMAdapter
from app.models import JobState
from app.tts.providers import MockTTSAdapter
from app.tts.service import TTSService


def make_paths(root: Path, output: Path) -> DreamStoryPaths:
    return DreamStoryPaths(
        local_root=root / "local",
        jobs_dir=root / "local" / "data" / "jobs",
        story_cache_dir=root / "local" / "data" / "cache" / "story",
        tts_cache_dir=root / "local" / "data" / "cache" / "tts",
        default_output_dir=output,
    )


def make_settings(output: Path, **tts_overrides) -> AppSettings:
    base = AppSettings()
    return replace(
        base,
        # Loopback LLM skips the remote confirmation, like the GUI.
        llm=replace(base.llm, base_url="http://127.0.0.1:9/v1"),
        tts=replace(base.tts, **{"provider": "mock", **tts_overrides}),
        output_dir=str(output),
    )


class StubAudioProcessor:
    def process_segments(self, _segments, output_path, **_kwargs):
        output = Path(output_path)
        output.parent.mkdir(parents=True, exist_ok=True)
        output.write_bytes(b"stub mp3")
        return AudioOutput(str(output), 60.0)


def make_runner(tmp_path: Path, settings: AppSettings | None = None) -> JobRunner:
    output = tmp_path / "output"
    paths = make_paths(tmp_path / "state", output)
    return JobRunner(
        paths,
        settings or make_settings(output),
        story_service=LLMGenerationService(FakeLLMAdapter()),
        audio_processor=StubAudioProcessor(),
        tts_service_factory=lambda _duration: TTSService(
            MockTTSAdapter(duration_sec=0.05)
        ),
    )


def run_cli(runner: JobRunner, argv, answers=(), *, interactive=True, environ=None):
    lines: list[str] = []
    errors: list[str] = []
    prompts: list[str] = []
    remaining = iter(answers)

    def fake_input(prompt: str = "") -> str:
        prompts.append(prompt)
        try:
            return next(remaining)
        except StopIteration:
            raise EOFError from None

    code = main(
        argv,
        input_fn=fake_input,
        print_fn=lines.append,
        err_fn=errors.append,
        runner=runner,
        environ={} if environ is None else environ,
        interactive=interactive,
    )
    return code, lines, errors, prompts


def test_interactive_prompts_each_parameter_with_defaults(tmp_path: Path) -> None:
    runner = make_runner(tmp_path)
    # mode=3 (成語睡前), topic, minutes Enter=default, tts Enter=default yes
    code, lines, errors, prompts = run_cli(
        runner, [], answers=["3", "刻舟求劍", "", ""]
    )
    assert code == 0, errors
    assert any("模式" in prompt for prompt in prompts)
    assert any("成語" in prompt for prompt in prompts)
    assert any("設定時間" in prompt for prompt in prompts)
    assert any("是否產生語音" in prompt for prompt in prompts)
    text = "\n".join(lines)
    assert "成語睡前故事" in text
    assert "故事文字：" in text
    assert "語音完成：" in text
    output = tmp_path / "output"
    assert list(output.glob("*.txt"))
    assert list(output.glob("*.mp3"))


def test_interactive_invalid_input_reasks_instead_of_crashing(tmp_path: Path) -> None:
    runner = make_runner(tmp_path)
    code, lines, errors, _prompts = run_cli(
        runner,
        [],
        answers=["9", "1", "", "狐狸和月亮", "abc", "10", "maybe", "n"],
    )
    assert code == 0, errors
    text = "\n".join(lines)
    assert "看不懂這個模式" in text
    assert "請輸入正整數分鐘" in text
    assert "請輸入 y 或 n" in text
    assert "語音完成" not in text  # answered n: story only
    assert list((tmp_path / "output").glob("*.txt"))
    assert not list((tmp_path / "output").glob("*.mp3"))


def test_argument_mode_runs_in_one_line(tmp_path: Path) -> None:
    runner = make_runner(tmp_path)
    code, lines, errors, prompts = run_cli(
        runner,
        ["--mode", "idiom-bedtime", "--topic", "刻舟求劍", "--minutes", "10", "--tts"],
        interactive=False,
    )
    assert code == 0, errors
    assert prompts == []
    text = "\n".join(lines)
    assert "故事完成" in text
    assert "語音完成：" in text
    jobs = list(runner.jobs.list_jobs()) if hasattr(runner.jobs, "list_jobs") else None
    assert jobs is None or jobs


def test_argument_mode_no_tts_and_print_story(tmp_path: Path) -> None:
    runner = make_runner(tmp_path)
    code, lines, errors, _ = run_cli(
        runner,
        ["--topic", "狐狸和月亮", "--no-tts", "--print-story"],
        interactive=False,
    )
    assert code == 0, errors
    text = "\n".join(lines)
    assert "語音完成" not in text
    story_files = list((tmp_path / "output").glob("*.txt"))
    assert story_files
    assert story_files[0].read_text(encoding="utf-8").strip() in text


def test_batch_without_topic_is_a_clear_error(tmp_path: Path) -> None:
    runner = make_runner(tmp_path)
    code, _lines, errors, _ = run_cli(runner, ["--minutes", "10"], interactive=False)
    assert code == 2
    assert any("--topic" in error for error in errors)


def test_invalid_minutes_and_rate_are_errors(tmp_path: Path) -> None:
    runner = make_runner(tmp_path)
    code, _l, errors, _ = run_cli(
        runner, ["--topic", "狐狸", "--minutes", "0"], interactive=False
    )
    assert code == 2
    assert any("minutes" in error for error in errors)
    code, _l, errors, _ = run_cli(
        runner, ["--topic", "狐狸", "--rate", "1.5"], interactive=False
    )
    assert code == 2
    assert any("rate" in error for error in errors)


def test_help_lists_modes_and_examples(capsys: pytest.CaptureFixture) -> None:
    with pytest.raises(SystemExit) as excinfo:
        main(["--help"])
    assert excinfo.value.code == 0
    out = capsys.readouterr().out
    assert "--mode" in out and "idiom-bedtime" in out
    assert "--no-tts" in out and "--yes" in out
    assert "刻舟求劍" in out


def test_eof_during_prompts_exits_cleanly(tmp_path: Path) -> None:
    runner = make_runner(tmp_path)
    code, _lines, errors, _ = run_cli(runner, [], answers=[])
    assert code == 2
    assert any("輸入結束" in error for error in errors)


def test_ctrl_c_during_prompts_exits_130(tmp_path: Path) -> None:
    runner = make_runner(tmp_path)

    def interrupting_input(_prompt: str = "") -> str:
        raise KeyboardInterrupt

    errors: list[str] = []
    code = main(
        [],
        input_fn=interrupting_input,
        print_fn=lambda *_a: None,
        err_fn=errors.append,
        runner=runner,
        environ={},
        interactive=True,
    )
    assert code == 130
    assert any("Ctrl+C" in error for error in errors)


def test_provider_and_voice_override_do_not_write_settings(tmp_path: Path) -> None:
    output = tmp_path / "output"
    settings = make_settings(output, provider="azure", region="eastasia")
    runner = make_runner(tmp_path, settings)
    settings_file = runner.paths.settings_file
    code, lines, errors, _ = run_cli(
        runner,
        ["--topic", "狐狸和月亮", "--provider", "mock", "--voice", "TestVoice", "--yes"],
        interactive=False,
    )
    assert code == 0, errors
    assert "mock／TestVoice" in "\n".join(lines)
    assert not settings_file.exists()  # override never persisted


def test_azure_without_key_fails_before_generation(tmp_path: Path) -> None:
    output = tmp_path / "output"
    settings = make_settings(output, provider="azure", region="eastasia")
    runner = make_runner(tmp_path, settings)
    code, _lines, errors, _ = run_cli(
        runner,
        ["--topic", "狐狸和月亮", "--yes"],
        interactive=False,
        environ={},
    )
    assert code == 1
    assert any("AZURE_SPEECH_KEY" in error for error in errors)
    assert not list(output.glob("*.txt"))  # failed fast, no story spent


def test_gemini_fee_confirmation_can_decline(tmp_path: Path) -> None:
    output = tmp_path / "output"
    settings = make_settings(output, provider="gemini")
    runner = make_runner(tmp_path, settings)
    # Gemini transport is never reached: user declines the fee prompt.
    code, lines, errors, prompts = run_cli(
        runner,
        ["--topic", "狐狸和月亮"],
        answers=["", "", "", "n"],  # mode/minutes/tts defaults, then decline fee
        interactive=True,
        environ={"GEMINI_API_KEY": "test-key-not-real"},
    )
    assert code == 0, errors
    text = "\n".join(lines)
    assert "付費 API" in text
    assert "實際待呼叫" in text
    assert "已取消 Gemini 語音" in text
    assert list(output.glob("*.txt"))  # story kept
    assert not list(output.glob("*.mp3"))


def test_gemini_without_key_keeps_story_and_errors(tmp_path: Path) -> None:
    output = tmp_path / "output"
    settings = make_settings(output, provider="gemini")
    runner = make_runner(tmp_path, settings)
    code, lines, errors, _ = run_cli(
        runner,
        ["--topic", "狐狸和月亮", "--yes"],
        interactive=False,
        environ={},
    )
    assert code == 1
    assert any("GEMINI_API_KEY" in error for error in errors)
    assert list(output.glob("*.txt"))


def test_completed_job_state_is_persisted(tmp_path: Path) -> None:
    runner = make_runner(tmp_path)
    code, _lines, errors, _ = run_cli(
        runner, ["--topic", "星光小徑", "--yes"], interactive=False
    )
    assert code == 0, errors
    manifests = [
        runner.jobs.load(path.name)
        for path in runner.paths.jobs_dir.iterdir()
        if path.is_dir()
    ]
    assert manifests and manifests[0].state is JobState.COMPLETED
