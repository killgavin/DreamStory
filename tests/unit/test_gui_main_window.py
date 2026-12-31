"""UI-boundary tests for safe error text and main-thread event handling."""

from __future__ import annotations

import threading
import time
import os
from dataclasses import replace
from pathlib import Path
from uuid import uuid4

import pytest

from app.audio.processor import AudioOutput
from app.config.paths import DreamStoryPaths
from app.config.settings import AppSettings
from app.gui.main_window import MainWindow
from app.core.manifest import write_manifest
from app.gui.job_runner import JobRunner
from app.llm.adapter import LLMGenerationService
from app.llm.fake import FakeLLMAdapter
from app.models import (
    JobRequest,
    JobState,
    LLMAttemptDiagnostic,
    LLMDiagnostics,
    ProcessingMode,
    SourceType,
    StoryResult,
    StorySegment,
)
from app.tts.providers import MockTTSAdapter
from app.tts.service import TTSService


def test_error_code_has_user_visible_message_without_exception_text() -> None:
    message = MainWindow.error_message("INVALID_LLM_OUTPUT")
    assert "格式驗證失敗" in message
    assert "API Key" not in message
    assert "authorization" not in message.lower()
    assert "模型" in MainWindow.error_message("MODEL_UNSUPPORTED")
    assert "整體請求" in MainWindow.error_message("REQUEST_TIMEOUT")
    assert "TLS" in MainWindow.error_message("TLS_ERROR")


def test_llm_diagnostic_ui_shows_only_validated_scalars() -> None:
    diagnostics = LLMDiagnostics(
        request_id="12345678-1234-5678-1234-567812345678",
        model="deepseek-v4.1-flash",
        elapsed_ms=3000,
        attempts=(LLMAttemptDiagnostic(1, 1000, "RATE_LIMITED", 429, "rate_limit_exceeded"),),
        provider_request_id="provider-req-1",
    )
    formatted = MainWindow._format_llm_diagnostics(diagnostics)
    assert "deepseek-v4.1-flash" in formatted
    assert diagnostics.request_id in formatted
    assert "429" in formatted and "rate_limit_exceeded" in formatted
    assert "1000 ms" in formatted and "3000 ms" in formatted
    assert "provider-req-1" in formatted
    assert MainWindow._format_llm_diagnostics(None) is None


def test_merge_error_details_keeps_order_without_blank_lines() -> None:
    merge = MainWindow._merge_error_details
    assert merge("Azure Speech network error (timeout)", None) == (
        "Azure Speech network error (timeout)"
    )
    assert merge(None, "模型：deepseek-v4.1-flash") == "模型：deepseek-v4.1-flash"
    assert merge("detail", "diagnostics") == "detail\ndiagnostics"
    assert merge(None, None) is None
    assert merge("", "  ") is None


def test_poll_events_error_dialog_includes_payload_detail() -> None:
    """TTS failure detail must reach the dialog, not be dropped for diagnostics."""
    import queue
    from types import SimpleNamespace

    shown: list[tuple[str, str | None]] = []
    diagnostics = LLMDiagnostics(
        request_id="12345678-1234-5678-1234-567812345678",
        model="deepseek-v4.1-flash",
        elapsed_ms=3000,
        attempts=(LLMAttemptDiagnostic(1, 1000, "RATE_LIMITED", 429, "rate_limit_exceeded"),),
    )
    manifest = SimpleNamespace(
        llm_diagnostics=diagnostics,
        request=SimpleNamespace(source_type=SourceType.PASTE),
        story=None,
    )
    events: queue.Queue = queue.Queue()
    events.put(("error", ("job-1", "TTS_UNAVAILABLE", "Azure Speech network error (timeout)")))
    window = SimpleNamespace(
        _assert_ui_thread=lambda: None,
        _events=events,
        _active_action="synthesize_draft",
        _active_job_id=None,
        _restore_pre_generation_backup=lambda: False,
        _refresh_idiom_labels=lambda: None,
        _format_llm_diagnostics=MainWindow._format_llm_diagnostics,
        _merge_error_details=MainWindow._merge_error_details,
        _show_error=lambda code, detail=None: shown.append((code, detail)),
        _finish_job=lambda: None,
        runner=SimpleNamespace(jobs=SimpleNamespace(load=lambda _job_id: manifest)),
        status_var=SimpleNamespace(get=lambda: "", set=lambda _value: None),
        _worker=None,
        _close_requested=False,
        _closing=True,
        root=SimpleNamespace(after=lambda *_a, **_k: None),
    )

    MainWindow._poll_events(window)

    assert len(shown) == 1
    code, detail = shown[0]
    assert code == "TTS_UNAVAILABLE"
    assert detail is not None
    assert detail.startswith("Azure Speech network error (timeout)")
    assert "deepseek-v4.1-flash" in detail  # diagnostics follow, not replace


def test_duration_confirmation_says_target_difference_does_not_block_output(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from types import SimpleNamespace

    captured: dict[str, str] = {}

    def askyesno(_title: str, message: str, **_kwargs: object) -> bool:
        captured["message"] = message
        return True

    monkeypatch.setattr("app.gui.main_window.messagebox.askyesno", askyesno)
    window = SimpleNamespace(
        rate_var=SimpleNamespace(get=lambda: "0.9"),
        duration_var=SimpleNamespace(get=lambda: "10"),
        root=None,
        _format_mmss=MainWindow._format_mmss,
    )

    assert MainWindow._confirm_duration_match(window, "很短的故事")
    assert "不會阻擋有效 MP3 輸出" in captured["message"]
    assert "會在最後驗證時被拒絕發布" not in captured["message"]


def test_gui_progress_is_applied_on_tk_main_thread(tmp_path: Path) -> None:
    tkinter = pytest.importorskip("tkinter")
    try:
        root = tkinter.Tk()
    except tkinter.TclError as exc:
        pytest.skip(f"Tk desktop session is unavailable: {exc}")
    root.withdraw()
    output = tmp_path / "audio"
    paths = DreamStoryPaths(
        local_root=tmp_path / "state",
        jobs_dir=tmp_path / "state" / "data" / "jobs",
        story_cache_dir=tmp_path / "state" / "data" / "cache" / "story",
        tts_cache_dir=tmp_path / "state" / "data" / "cache" / "tts",
        default_output_dir=output,
    )
    settings = replace(AppSettings(), tts=replace(AppSettings().tts, provider="mock"), output_dir=str(output))
    work_thread_ids: list[int] = []

    class ThreadRecordingMock:
        def synthesize(self, request, output_path):
            work_thread_ids.append(threading.get_ident())
            return MockTTSAdapter(duration_sec=0.05).synthesize(request, output_path)

    from app.gui.job_runner import JobRunner

    runner = JobRunner(paths, settings, tts_service_factory=lambda _duration: TTSService(ThreadRecordingMock()))
    window = MainWindow(root, paths=paths, settings=settings, runner=runner)
    applied_thread_ids: list[int] = []
    apply_progress = window._apply_progress

    def record_progress(event):
        applied_thread_ids.append(threading.get_ident())
        apply_progress(event)

    window._apply_progress = record_progress
    window._generate_story()
    assert window.status_var.get().startswith("TOPIC_REQUIRED：")
    window._show_error("INVALID_LLM_OUTPUT")
    assert window.status_var.get().startswith("INVALID_LLM_OUTPUT：")
    labels = []
    pending = [root]
    while pending:
        widget = pending.pop()
        pending.extend(widget.winfo_children())
        try:
            label = widget.cget("text")
        except tkinter.TclError:
            continue
        if label:
            labels.append(str(label))
    assert not any("自然聲" in label or "背景音" in label for label in labels)
    request = JobRequest(
        source_type=SourceType.PASTE,
        processing_mode=ProcessingMode.DIRECT,
        content="一段供離線介面驗證的短故事。",
        rights_confirmed=True,
    )
    try:
        window._launch_job(request=request)
        deadline = time.monotonic() + 30
        while window._worker is not None and time.monotonic() < deadline:
            root.update()
            time.sleep(0.01)
        root.update()
        assert window._worker is None
        assert applied_thread_ids
        assert set(applied_thread_ids) == {threading.get_ident()}
        assert work_thread_ids
        assert all(worker_id != threading.get_ident() for worker_id in work_thread_ids)
        assert "Mock 工作完成" in window.status_var.get()
    finally:
        window._close()


def test_prompt_gui_separates_story_generation_from_voice_and_uses_saved_edits(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Exercise prompt-to-draft behavior with only the injected Fake LLM adapter."""
    tkinter = pytest.importorskip("tkinter")
    try:
        root = tkinter.Tk()
    except tkinter.TclError as exc:
        pytest.skip(f"Tk desktop session is unavailable: {exc}")
    root.withdraw()
    monkeypatch.setattr("app.gui.main_window.messagebox.askyesno", lambda *args, **kwargs: True)
    output = tmp_path / "audio"
    paths = DreamStoryPaths(
        local_root=tmp_path / "state",
        jobs_dir=tmp_path / "state" / "data" / "jobs",
        story_cache_dir=tmp_path / "state" / "data" / "cache" / "story",
        tts_cache_dir=tmp_path / "state" / "data" / "cache" / "tts",
        default_output_dir=output,
    )
    settings = replace(
        AppSettings(),
        tts=replace(AppSettings().tts, provider="mock"),
        output_dir=str(output),
        llm=replace(AppSettings().llm, base_url="http://localhost:11434/v1"),
    )
    fake = FakeLLMAdapter()

    class StubAudioProcessor:
        def process_segments(self, _segments, output_path, *, expected_duration_sec=None, duration_tolerance=0.15):
            target = Path(output_path)
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(b"stub mp3")
            return AudioOutput(str(target), expected_duration_sec or 1.0)

    runner = JobRunner(
        paths,
        settings,
        story_service=LLMGenerationService(fake),
        audio_processor=StubAudioProcessor(),
        tts_service_factory=lambda _duration: TTSService(MockTTSAdapter(duration_sec=0.05)),
    )
    window = MainWindow(root, paths=paths, settings=settings, runner=runner)

    def wait_for_worker() -> None:
        deadline = time.monotonic() + 15
        while window._worker is not None and time.monotonic() < deadline:
            root.update()
            time.sleep(0.01)
        root.update()
        assert window._worker is None

    try:
        window.topic_text.insert("1.0", "海邊夜晚的星星")
        window._generate_story()
        wait_for_worker()

        assert len(fake.calls) == 1
        job_id = window._current_draft_job_id
        assert job_id is not None
        manifest = runner.jobs.load(job_id)
        assert manifest.state is JobState.DRAFT_READY
        assert manifest.output_path is None
        assert window.input_text.get("1.0", "end-1c") == runner.get_draft_text(job_id)

        # Regression: right after generation the editor must be editable
        # at once -- normal state, keyboard focus, real keystrokes land,
        # and the draft is marked dirty without any manual flag flipping.
        assert str(window.input_text.cget("state")) == "normal"
        root.deiconify()
        root.update()
        assert root.focus_get() is window.input_text
        window.input_text.event_generate("<KeyPress>", keysym="X")
        root.update()
        assert window._draft_dirty is True
        assert str(window.save_draft_button.cget("state")) == "normal"
        assert str(window.start_button.cget("state")) == "normal"
        # Programmatic re-selection of the same job (as _finish_job does)
        # and a queued deselection must not wipe unsaved edits.
        edited_text = window.input_text.get("1.0", "end-1c")
        window._history_selected()
        root.update()
        assert window.input_text.get("1.0", "end-1c") == edited_text
        assert window._draft_dirty is True
        window.history_tree.selection_remove(window.history_tree.selection())
        window._history_selected()
        root.update()
        assert window.input_text.get("1.0", "end-1c") == edited_text
        assert window._current_draft_job_id == job_id
        window.history_tree.selection_set(job_id)
        root.update()

        edited = "這是使用者編輯後、需要持久保存的故事稿。"
        window._set_story_editor_text(edited)
        window._draft_dirty = True
        window._save_current_draft()
        assert runner.get_draft_text(job_id) == edited

        window._start_new()
        wait_for_worker()
        assert len(fake.calls) == 1
        assert runner.jobs.load(job_id).state is JobState.COMPLETED
        assert window._history[job_id].output_path is not None
    finally:
        window._close()


def test_estimate_label_updates_live_and_flags_duration_mismatch(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Keep char count and estimated speech length in sync with text and options."""
    root, _paths, _runner, window = _create_history_window(tmp_path, monkeypatch)
    try:
        window.source_var.set("貼上故事")
        window._source_changed()
        window.duration_var.set("10")

        window.input_text.insert("1.0", "字" * 2500)
        root.update()
        assert "字數 2500" in window.estimate_var.get()
        assert "相符" in window.estimate_var.get()
        assert str(window.estimate_label.cget("foreground")) == "#555555"

        window.rate_var.set("0.80")
        window._refresh_duration_estimate()
        assert "12 分 30 秒" in window.estimate_var.get()
        assert "長約" in window.estimate_var.get()
        assert str(window.estimate_label.cget("foreground")) == "#8a1c1c"

        window.duration_var.set("20")
        window._refresh_duration_estimate()
        assert "短約" in window.estimate_var.get()

        window._set_story_editor_text("")
        assert window.estimate_var.get() == "字數 0｜預估朗讀 0 分 0 秒"
        assert str(window.estimate_label.cget("foreground")) == "#555555"
    finally:
        window._close()


def test_estimate_follows_the_loaded_drafts_pacing_policy(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A loaded legacy draft keeps its 180 baseline instead of the 250 default."""
    root, _paths, runner, window = _create_history_window(tmp_path, monkeypatch)
    try:
        legacy_request = JobRequest(
            source_type=SourceType.PROMPT,
            processing_mode=ProcessingMode.GENERATE,
            content="海邊夜晚的星星",
            prompt_version="v2",
        )
        manifest = runner.jobs.create_job(legacy_request)
        runner.jobs.save_generated_story(
            manifest.job_id,
            StoryResult(
                title="海邊夜晚的星星",
                language="zh-TW",
                segments=(StorySegment(0, "海邊的星星很安靜。"),),
            ),
        )
        window._current_draft_job_id = manifest.job_id
        assert window._current_pacing_policy().chars_per_minute == 180.0

        window._current_draft_job_id = None
        assert window._current_pacing_policy().chars_per_minute == 250.0
    finally:
        window._close()


def test_estimate_label_updates_on_txt_import(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    root, _paths, _runner, window = _create_history_window(tmp_path, monkeypatch)
    source = tmp_path / "story.txt"
    source.write_text("匯入的文字也會即時估算。", encoding="utf-8")
    monkeypatch.setattr("app.gui.main_window.filedialog.askopenfilename", lambda **_kwargs: str(source))
    try:
        window.source_var.set("匯入 TXT")
        window._source_changed()
        window._choose_txt()
        assert "字數 12" in window.estimate_var.get()
        assert "預估朗讀" in window.estimate_var.get()
    finally:
        window._close()


def test_duration_warning_gate_applies_to_all_flows(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """A declined estimate warning aborts before any job is created for every flow."""
    root, paths, _runner, window = _create_history_window(tmp_path, monkeypatch)
    prompts: list[str] = []
    monkeypatch.setattr(
        "app.gui.main_window.messagebox.askyesno",
        lambda _title, message, **_kwargs: prompts.append(message) or False,
    )
    launched: list[dict] = []
    monkeypatch.setattr(window, "_launch_job", lambda **kwargs: launched.append(kwargs))
    try:
        window.source_var.set("貼上故事")
        window._source_changed()
        window.rights_var.set(True)
        window.input_text.insert("1.0", "太短")
        window._start_new()
        assert len(prompts) == 1 and "短約" in prompts[0]
        assert launched == []
        assert window._worker is None
        assert not paths.jobs_dir.exists() or not any(paths.jobs_dir.iterdir())

        source = tmp_path / "import.txt"
        source.write_text("匯入但字數不足的內容。", encoding="utf-8")
        window.source_var.set("匯入 TXT")
        window._source_changed()
        window._source_file = source
        window.rights_var.set(True)
        window._start_new()
        assert len(prompts) == 2 and "短約" in prompts[1]
        assert launched == []

        window.source_var.set("主題生成")
        window._source_changed()
        window.input_text.insert("1.0", "主題草稿字數不足。")
        status_before = window.status_var.get()
        window._start_new()
        assert len(prompts) == 3
        assert launched == []
        assert window.status_var.get() == status_before

        monkeypatch.setattr("app.gui.main_window.messagebox.askyesno", lambda *args, **kwargs: True)
        window._start_new()
        assert window.status_var.get().startswith("請先生成故事文字")

        window.source_var.set("貼上故事")
        window._source_changed()
        window.rights_var.set(True)
        window.input_text.insert("1.0", "確認後可繼續的貼上內容。")
        window._start_new()
        assert len(launched) == 1
        assert launched[0]["request"].source_type is SourceType.PASTE
    finally:
        window._close()


def test_close_waits_for_active_worker_cleanup(tmp_path: Path) -> None:
    tkinter = pytest.importorskip("tkinter")
    try:
        root = tkinter.Tk()
    except tkinter.TclError as exc:
        pytest.skip(f"Tk desktop session is unavailable: {exc}")
    root.withdraw()
    output = tmp_path / "audio"
    paths = DreamStoryPaths(
        local_root=tmp_path / "state",
        jobs_dir=tmp_path / "state" / "data" / "jobs",
        story_cache_dir=tmp_path / "state" / "data" / "cache" / "story",
        tts_cache_dir=tmp_path / "state" / "data" / "cache" / "tts",
        default_output_dir=output,
    )
    started = threading.Event()
    release = threading.Event()

    class BlockingRunner:
        def run(self, request, *, progress, cancel_event):
            started.set()
            release.wait(timeout=10)
            raise RuntimeError("worker finished after cancellation")

        @staticmethod
        def _error_code(_error):
            return "CANCELLED"

        @staticmethod
        def _error_detail(_error):
            return ""

    window = MainWindow(
        root,
        paths=paths,
        settings=replace(AppSettings(), tts=replace(AppSettings().tts, provider="mock")),
        runner=BlockingRunner(),
    )
    request = JobRequest(
        source_type=SourceType.PASTE,
        processing_mode=ProcessingMode.DIRECT,
        content="關閉期間應等待工作執行緒完成收尾。",
        rights_confirmed=True,
    )
    try:
        window._launch_job(request=request)
        assert started.wait(timeout=5)
        worker = window._worker
        window._close()

        assert window._close_requested
        assert not window._closing
        assert window._cancel_event is not None and window._cancel_event.is_set()
        assert root.winfo_exists()

        release.set()
        deadline = time.monotonic() + 5
        while not window._closing and time.monotonic() < deadline:
            root.update()
            time.sleep(0.01)
        assert window._closing
        assert worker is not None and not worker.is_alive()
    finally:
        release.set()
        if not window._closing:
            window._destroy_root()


def _create_history_window(tmp_path: Path, monkeypatch):
    tkinter = pytest.importorskip("tkinter")
    try:
        root = tkinter.Tk()
    except tkinter.TclError as exc:
        pytest.skip(f"Tk desktop session is unavailable: {exc}")
    root.withdraw()
    output = tmp_path / "output"
    paths = DreamStoryPaths(
        local_root=tmp_path / "state",
        jobs_dir=tmp_path / "state" / "data" / "jobs",
        story_cache_dir=tmp_path / "state" / "data" / "cache" / "story",
        tts_cache_dir=tmp_path / "state" / "data" / "cache" / "tts",
        default_output_dir=output,
    )
    settings = replace(AppSettings(), tts=replace(AppSettings().tts, provider="mock"), output_dir=str(output))
    runner = JobRunner(paths, settings)
    window = MainWindow(root, paths=paths, settings=settings, runner=runner)
    return root, paths, runner, window


def _completed_history_item(runner: JobRunner, *, output_path: Path | None):
    request = JobRequest(
        source_type=SourceType.PASTE,
        processing_mode=ProcessingMode.DIRECT,
        content="供工作歷史刪除測試使用的文字。",
        rights_confirmed=True,
    )
    manifest = runner.jobs.create_job(request)
    manifest = replace(manifest, state=JobState.COMPLETED, output_path=str(output_path) if output_path else None)
    write_manifest(manifest, runner.jobs.manifest_path(manifest.job_id))
    return manifest


def _select_history_item(root, window, job_id: str) -> None:
    window.refresh_history()
    window.history_tree.selection_set(job_id)
    root.update()


def test_history_folder_buttons_open_distinct_paths_and_missing_output_does_not_fallback(tmp_path, monkeypatch):
    root, _paths, runner, window = _create_history_window(tmp_path, monkeypatch)
    output = tmp_path / "output" / "story.mp3"
    output.parent.mkdir(parents=True)
    output.write_bytes(b"mp3")
    manifest = _completed_history_item(runner, output_path=output)
    opened: list[str] = []
    monkeypatch.setattr(os, "startfile", lambda path: opened.append(str(path)), raising=False)
    try:
        _select_history_item(root, window, manifest.job_id)
        work_dir = runner.jobs.job_dir(manifest.job_id).resolve()
        window._open_work_folder()
        window._open_output_folder()
        assert opened == [str(work_dir), str(output.parent)]

        output.unlink()
        opened.clear()
        window._open_output_folder()
        assert opened == []
        assert "輸出資料夾" in window.history_status_var.get()
    finally:
        window._close()


def test_history_delete_cancel_and_confirm_preserve_shared_cache(tmp_path, monkeypatch):
    root, paths, runner, window = _create_history_window(tmp_path, monkeypatch)
    output = tmp_path / "output" / "story.mp3"
    output.parent.mkdir(parents=True)
    output.write_bytes(b"mp3")
    manifest = _completed_history_item(runner, output_path=output)
    work_dir = runner.jobs.job_dir(manifest.job_id)
    shared_cache_file = paths.local_root / "data" / "cache" / "tts" / "shared.wav"
    shared_cache_file.parent.mkdir(parents=True)
    shared_cache_file.write_bytes(b"shared")
    prompts = []
    monkeypatch.setattr(
        "app.gui.main_window.messagebox.askyesno",
        lambda *args, **kwargs: prompts.append(args[1]) or False,
    )
    try:
        _select_history_item(root, window, manifest.job_id)
        window._delete_selected()
        assert work_dir.is_dir() and output.is_file()
        assert manifest.job_id in window._history
        assert str(work_dir) in prompts[0] and str(output) in prompts[0]

        monkeypatch.setattr("app.gui.main_window.messagebox.askyesno", lambda *args, **kwargs: True)
        window._delete_selected()
        assert not work_dir.exists()
        assert not output.exists()
        assert shared_cache_file.read_bytes() == b"shared"
        assert manifest.job_id not in window._history
    finally:
        window._close()


def test_history_delete_rejects_active_job_and_retains_manifest_after_partial_failure(tmp_path, monkeypatch):
    root, paths, runner, window = _create_history_window(tmp_path, monkeypatch)
    output = tmp_path / "output" / "story.mp3"
    output.parent.mkdir(parents=True)
    output.write_bytes(b"mp3")
    manifest = _completed_history_item(runner, output_path=output)
    work_dir = runner.jobs.job_dir(manifest.job_id)
    cache_file = paths.local_root / "data" / "cache" / "story" / "shared.json"
    cache_file.parent.mkdir(parents=True)
    cache_file.write_text("shared", encoding="utf-8")
    confirm_calls = []
    monkeypatch.setattr("app.gui.main_window.messagebox.askyesno", lambda *args, **kwargs: confirm_calls.append(True))
    try:
        active = replace(manifest, state=JobState.SYNTHESIZING)
        write_manifest(active, runner.jobs.manifest_path(active.job_id))
        _select_history_item(root, window, active.job_id)
        window._delete_selected()
        assert confirm_calls == []
        assert work_dir.is_dir()

        write_manifest(manifest, runner.jobs.manifest_path(manifest.job_id))
        window.refresh_history()
        window.history_tree.selection_set(manifest.job_id)
        root.update()
        monkeypatch.setattr("app.gui.main_window.messagebox.askyesno", lambda *args, **kwargs: True)

        def partial_rmtree(path):
            Path(path, "manifest.json").unlink()
            raise PermissionError(13, "blocked", str(Path(path, "remaining.tmp")))

        monkeypatch.setattr("app.gui.main_window.shutil.rmtree", partial_rmtree)
        window._delete_selected()
        assert work_dir.is_dir()
        assert (work_dir / "manifest.json").is_file()
        assert manifest.job_id in window._history
        assert "remaining.tmp" in window.history_status_var.get()
        assert not output.exists()
        assert cache_file.read_text(encoding="utf-8") == "shared"
    finally:
        window._close()


def test_history_parent_with_child_cannot_be_deleted_and_shows_lineage(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Keep a parent row and its output when a revision child still exists."""
    root, _paths, runner, window = _create_history_window(tmp_path, monkeypatch)
    output = tmp_path / "output" / "parent.mp3"
    output.parent.mkdir(parents=True)
    output.write_bytes(b"parent mp3")
    parent = _completed_history_item(runner, output_path=output)
    child = replace(parent, job_id=str(uuid4()), parent_job_id=parent.job_id, revision_number=1)
    child_dir = runner.jobs.job_dir(child.job_id)
    child_dir.mkdir(parents=True)
    write_manifest(child, runner.jobs.manifest_path(child.job_id))
    confirmations = []
    monkeypatch.setattr(
        "app.gui.main_window.messagebox.askyesno",
        lambda *args, **kwargs: confirmations.append(args) or True,
    )
    try:
        _select_history_item(root, window, parent.job_id)
        assert child.job_id in window.history_tree.get_children(parent.job_id)
        # Children must be *visible*: tree column shown, parent
        # expanded with a revision count, child labelled as revision.
        assert "tree" in str(window.history_tree.cget("show"))
        parent_item = window.history_tree.item(parent.job_id)
        assert parent_item["open"] in (1, True, "1")
        assert "1 個修正版" in parent_item["text"]
        child_item = window.history_tree.item(child.job_id)
        assert child_item["text"].startswith("↳ 修正版 #1｜")
        assert "revision" in child_item["tags"]
        assert window.history_tree.set(child.job_id, "state") == "已完成"
        window._delete_selected()
        assert confirmations == []
        assert runner.jobs.job_dir(parent.job_id).is_dir()
        assert output.is_file()
        assert "先逐一刪除 child" in window.history_status_var.get()
    finally:
        window._close()


def test_direct_paste_pronunciation_entry_prepares_reusable_draft_job(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Use the saved review job as the direct synthesis job instead of duplicating it."""
    root, _paths, runner, window = _create_history_window(tmp_path, monkeypatch)
    try:
        window.source_var.set("貼上故事")
        window._source_changed()
        window.rights_var.set(True)
        window.input_text.insert("1.0", "銀行行員沿著河岸散步。")
        window._open_pronunciation_before()

        job_id = window._current_pronunciation_job_id
        assert job_id is not None
        assert runner.jobs.load(job_id).state is JobState.DRAFT_READY
        assert runner.get_pronunciation_snapshot(job_id)[0] == "銀行行員沿著河岸散步。"
        assert window._pronunciation_dialog is not None
        assert window._pronunciation_dialog.job_id == job_id
    finally:
        if window._pronunciation_dialog is not None:
            window._pronunciation_dialog.close()
        window._close()


def test_polish_pronunciation_entry_saves_offline_draft_without_tts(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Prepare a POLISH review job through the runner without invoking synthesis or remote services."""
    root, _paths, runner, window = _create_history_window(tmp_path, monkeypatch)
    original = "銀行行員沿著河岸散步。"
    try:
        window.source_var.set("貼上故事")
        window._source_changed()
        window.mode_var.set(ProcessingMode.POLISH.value)
        window.rights_var.set(True)
        window.input_text.insert("1.0", original)
        window._open_pronunciation_before()
        deadline = time.monotonic() + 15
        while window._worker is not None and time.monotonic() < deadline:
            root.update()
            time.sleep(0.01)
        root.update()

        job_id = window._current_pronunciation_job_id
        assert job_id is not None
        manifest = runner.jobs.load(job_id)
        assert manifest.request.processing_mode is ProcessingMode.POLISH
        assert manifest.state is JobState.DRAFT_READY
        assert manifest.output_path is None
        assert runner.get_pronunciation_snapshot(job_id)[0]
        assert window._pronunciation_dialog is not None
        assert window._pronunciation_dialog.job_id == job_id
    finally:
        if window._pronunciation_dialog is not None:
            window._pronunciation_dialog.close()
        window._close()


def test_completed_story_keeps_synthesize_button_enabled_for_repress() -> None:
    """Completed work can be re-synthesized; only a running worker disables it."""
    from types import SimpleNamespace

    class FakeWidget:
        def __init__(self) -> None:
            self.kwargs: dict = {}

        def configure(self, **kwargs) -> None:
            self.kwargs.update(kwargs)

    manifest = SimpleNamespace(
        state=JobState.COMPLETED,
        story=StoryResult(
            title="星光小徑",
            language="zh-TW",
            segments=(StorySegment(index=0, text="小鹿慢慢走回家。"),),
        ),
    )
    window = SimpleNamespace(
        source_var=SimpleNamespace(get=lambda: "主題生成"),
        start_button=FakeWidget(),
        mock_warning=SimpleNamespace(set=lambda _value: None),
        _history={"job-1": manifest},
        _current_draft_job_id="job-1",
        _worker=None,
        generate_story_button=FakeWidget(),
        save_draft_button=FakeWidget(),
        _draft_dirty=True,
        _refresh_idiom_labels=lambda: None,
        _refresh_editor_state=lambda: None,
        _refresh_pronunciation_buttons=lambda: None,
    )
    MainWindow._refresh_tts_mode_text(window)
    assert window.start_button.kwargs["state"] == "normal"
    # Saving never overwrites a completed work, even with edits pending.
    assert window.save_draft_button.kwargs["state"] == "disabled"

    window._worker = SimpleNamespace(is_alive=lambda: True)
    MainWindow._refresh_tts_mode_text(window)
    assert window.start_button.kwargs["state"] == "disabled"


def test_editor_state_unlocked_except_while_running_or_txt_source() -> None:
    """Editor locks only during a run or for read-only TXT import."""
    from types import SimpleNamespace

    class FakeWidget:
        def __init__(self) -> None:
            self.kwargs: dict = {}

        def configure(self, **kwargs) -> None:
            self.kwargs.update(kwargs)

    source = {"value": "主題生成"}
    window = SimpleNamespace(
        input_text=FakeWidget(),
        source_var=SimpleNamespace(get=lambda: source["value"]),
        _worker=None,
    )
    MainWindow._refresh_editor_state(window)
    assert window.input_text.kwargs["state"] == "normal"

    window._worker = SimpleNamespace(is_alive=lambda: True)
    MainWindow._refresh_editor_state(window)
    assert window.input_text.kwargs["state"] == "disabled"

    window._worker = SimpleNamespace(is_alive=lambda: False)
    MainWindow._refresh_editor_state(window)
    assert window.input_text.kwargs["state"] == "normal"

    source["value"] = "匯入 TXT"
    MainWindow._refresh_editor_state(window)
    assert window.input_text.kwargs["state"] == "disabled"


def test_generate_clears_editor_and_restores_backup_on_failure_or_cancel(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Generation clears the editor at start; failure/cancel restore it.

    Clearing makes completion obvious at a glance when returning to the
    computer.  Cancelling the authorization confirmation must not clear,
    and unsaved edits are saved (existing protection) before clearing.
    """
    from app.gui.job_runner import JobOutcome

    root, _paths, runner, window = _create_history_window(tmp_path, monkeypatch)
    monkeypatch.setattr("app.gui.main_window.messagebox.showerror", lambda *a, **k: None)
    monkeypatch.setattr("app.gui.main_window.messagebox.askyesno", lambda *a, **k: True)
    authorization: list[object] = [None]
    window._prepare_llm_authorization = lambda *a, **k: authorization[0]

    def wait_for_worker() -> None:
        deadline = time.monotonic() + 15
        while window._worker is not None and time.monotonic() < deadline:
            root.update()
            time.sleep(0.01)
        root.update()
        assert window._worker is None

    try:
        window.topic_text.insert("1.0", "海邊夜晚的星星")
        window._set_story_editor_text("舊故事文字。")

        # Authorization cancelled: editor untouched, nothing launched.
        window._generate_story()
        root.update()
        assert window.input_text.get("1.0", "end-1c") == "舊故事文字。"
        assert window._worker is None
        assert window._pre_generation_backup is None

        # Success: editor is empty while generating, new draft after.
        release = threading.Event()

        def fake_success(request, **_kwargs):
            manifest = runner.jobs.create_job(request)
            runner.jobs.save_generated_story(
                manifest.job_id,
                StoryResult(
                    title="新故事",
                    language="zh-TW",
                    segments=(StorySegment(0, "這是新生成的故事文字。"),),
                ),
            )
            runner.jobs.transition(manifest.job_id, JobState.DRAFT_READY)
            assert release.wait(timeout=10)
            return JobOutcome(manifest.job_id, JobState.DRAFT_READY, "新故事", None, None)

        runner.generate_draft = fake_success
        authorization[0] = object()
        window._generate_story()
        root.update()
        assert window.input_text.get("1.0", "end-1c") == ""
        assert "生成中" in window.status_var.get()
        release.set()
        wait_for_worker()
        assert window.input_text.get("1.0", "end-1c") == "這是新生成的故事文字。"
        assert window._pre_generation_backup is None
        job_id = window._current_draft_job_id
        assert job_id is not None

        # Failure: unsaved edits are saved first, then restored verbatim.
        window._set_story_editor_text("要還原的編輯文字。")
        window._draft_dirty = True

        def fake_failure(request, **_kwargs):
            raise RuntimeError("boom")

        runner.generate_draft = fake_failure
        window._generate_story()
        root.update()
        assert window.input_text.get("1.0", "end-1c") == ""
        wait_for_worker()
        root.update()
        assert window.input_text.get("1.0", "end-1c") == "要還原的編輯文字。"
        assert window._current_draft_job_id == job_id
        assert window._draft_dirty is True
        assert runner.get_draft_text(job_id) == "要還原的編輯文字。"
        assert "已還原生成前的文字" in window.status_var.get()

        # Cancellation outcome: same restore.
        runner.generate_draft = lambda request, **_kwargs: JobOutcome(
            "cancelled-job", JobState.CANCELLED, "海邊夜晚的星星", None, None
        )
        window._generate_story()
        wait_for_worker()
        root.update()
        assert window.input_text.get("1.0", "end-1c") == "要還原的編輯文字。"
        assert window._current_draft_job_id == job_id
        assert "已還原生成前的文字" in window.status_var.get()
    finally:
        window._close()


def test_main_window_is_single_page_without_notebook_tabs(tmp_path: Path) -> None:
    """All workflow areas are visible at once; no tab switching remains."""
    tkinter = pytest.importorskip("tkinter")
    try:
        root = tkinter.Tk()
    except tkinter.TclError as exc:
        pytest.skip(f"Tk desktop session is unavailable: {exc}")
    paths = DreamStoryPaths(
        local_root=tmp_path / "state",
        jobs_dir=tmp_path / "state" / "data" / "jobs",
        story_cache_dir=tmp_path / "state" / "data" / "cache" / "story",
        tts_cache_dir=tmp_path / "state" / "data" / "cache" / "tts",
        default_output_dir=tmp_path / "audio",
    )
    window = MainWindow(root, paths=paths)
    try:
        root.update_idletasks()
        root.update()
        assert not hasattr(window, "notebook")
        for name in (
            "story_kind_combo", "source_combo", "duration_combo", "voice_combo",
            "rate_combo", "topic_text", "generate_story_button", "input_text",
            "save_draft_button", "pronunciation_button", "start_button",
            "cancel_button", "history_tree", "resume_button",
            "pronunciation_history_button",
        ):
            assert getattr(window, name).winfo_ismapped(), name
        assert root.minsize() == (1000, 700)
        # Editor and history absorb extra space when the window grows.
        editor_width = window.input_text.winfo_width()
        history_height = window.history_tree.winfo_height()
        root.geometry("1600x1000")
        root.update()
        assert window.input_text.winfo_width() > editor_width
        assert window.history_tree.winfo_height() > history_height
    finally:
        window._close()


def test_main_voice_dropdown_follows_provider(tmp_path: Path) -> None:
    tkinter = pytest.importorskip("tkinter")
    try:
        root = tkinter.Tk()
    except tkinter.TclError as exc:
        pytest.skip(f"Tk desktop session is unavailable: {exc}")
    paths = DreamStoryPaths(
        local_root=tmp_path / "state",
        jobs_dir=tmp_path / "state" / "data" / "jobs",
        story_cache_dir=tmp_path / "state" / "data" / "cache" / "story",
        tts_cache_dir=tmp_path / "state" / "data" / "cache" / "tts",
        default_output_dir=tmp_path / "audio",
    )
    base = AppSettings()
    gemini_settings = replace(
        base, tts=replace(base.tts, provider="gemini", gemini_voice_id="Despina")
    )
    window = MainWindow(root, paths=paths, settings=gemini_settings)
    try:
        root.update_idletasks()
        assert window.voice_label_var.get() == "Gemini 聲線"
        assert window.voice_var.get() == "Despina"
        values = tuple(window.voice_combo.cget("values"))
        assert "Achernar" in values and "zh-TW-YunJheNeural" not in values
        assert str(window.rate_combo.cget("state")) == "disabled"
        window.voice_var.set("Achernar")
        # Switching to Azure restores Azure candidates; back to Gemini
        # remembers the Achernar selection.
        azure_settings = replace(base, tts=replace(base.tts, provider="azure"))
        window._settings_saved(azure_settings)
        assert window.voice_label_var.get() == "Azure 聲線"
        assert window.voice_var.get() in tuple(window.voice_combo.cget("values"))
        assert str(window.rate_combo.cget("state")) == "readonly"
        window._settings_saved(gemini_settings)
        assert window.voice_label_var.get() == "Gemini 聲線"
        assert window.voice_var.get() == "Despina"  # settings value wins on save
        # Selecting/switching voices never writes back into settings:
        # only the settings dialog save path persists a voice.
        assert gemini_settings.tts.gemini_voice_id == "Despina"
        assert azure_settings.tts.voice_id == base.tts.voice_id
        assert window.settings.tts.gemini_voice_id == "Despina"

        # History compatibility: a Gemini manifest's recorded custom
        # voice is shown and selected, not silently replaced.
        from types import SimpleNamespace

        def history(provider, voice):
            return SimpleNamespace(
                job_id="history-job",
                tts_provider=provider,
                request=SimpleNamespace(voice_id=voice),
            )

        window._apply_history_voice(history("gemini", "my-gemini-voice-v2"))
        assert window.voice_var.get() == "my-gemini-voice-v2"
        assert "my-gemini-voice-v2" in tuple(window.voice_combo.cget("values"))
        assert window.voice_warning_var.get() == ""
        # An old Azure history voice falls back to the current Gemini
        # selection, with the fallback named in the warning.
        window.voice_var.set("Despina")
        window._apply_history_voice(history("azure", "zh-TW-YunJheNeural"))
        assert window.voice_var.get() == "Despina"
        assert "zh-TW-YunJheNeural" in window.voice_warning_var.get()
        assert "改用「Despina」" in window.voice_warning_var.get()
        assert "費用確認" in window.voice_warning_var.get()
        # Same for a Gemini manifest still carrying an Azure voice.
        window._apply_history_voice(history("gemini", "zh-TW-YunJheNeural"))
        assert window.voice_var.get() == "Despina"
        assert "無法沿用於 Gemini" in window.voice_warning_var.get()
        # A recorded custom Azure voice is likewise shown under Azure.
        window._settings_saved(azure_settings)
        window._apply_history_voice(history("azure", "my-azure-voice"))
        assert window.voice_var.get() == "my-azure-voice"
        assert "my-azure-voice" in tuple(window.voice_combo.cget("values"))
    finally:
        window._close()


def test_p2_defaults_txt_clear_voice_keep_and_history_import(tmp_path: Path) -> None:
    tkinter = pytest.importorskip("tkinter")
    try:
        root = tkinter.Tk()
    except tkinter.TclError as exc:
        pytest.skip(f"Tk desktop session is unavailable: {exc}")
    paths = DreamStoryPaths(
        local_root=tmp_path / "state",
        jobs_dir=tmp_path / "state" / "data" / "jobs",
        story_cache_dir=tmp_path / "state" / "data" / "cache" / "story",
        tts_cache_dir=tmp_path / "state" / "data" / "cache" / "tts",
        default_output_dir=tmp_path / "audio",
    )
    base = AppSettings()
    settings = replace(
        base,
        story=replace(base.story, duration_min=10),
        tts=replace(base.tts, provider="gemini", gemini_voice_id="Achernar", rate=0.95),
        audio=replace(base.audio, background_music_enabled=False),
    )
    window = MainWindow(root, paths=paths, settings=settings)
    try:
        root.update_idletasks(); root.update()
        # Defaults read settings; Gemini rate display is fixed 1.00.
        assert window.duration_var.get() == "10"
        assert window.rate_var.get() == "1.00"
        assert "付費 API" in window.fee_policy_var.get()
        assert "不適用 NT$0" in window.fee_policy_var.get()
        assert "離線 Mock" not in root.title()
        # Main-window Gemini voice survives an unrelated settings save.
        window.voice_var.set("Despina")
        window._settings_saved(settings)
        assert window.voice_var.get() == "Despina"
        # ...but a voice changed inside the dialog does win.
        changed = replace(settings, tts=replace(settings.tts, gemini_voice_id="Kore"))
        window._settings_saved(changed)
        assert window.voice_var.get() == "Kore"
        window._settings_saved(settings)
        # Switching to Azure restores the saved 0.95 rate display.
        azure = replace(settings, tts=replace(settings.tts, provider="azure"))
        window._settings_saved(azure)
        assert window.rate_var.get() == "0.95"
        assert "NT$0" in window.fee_policy_var.get()
        window._settings_saved(settings)
        assert window.rate_var.get() == "1.00"

        # TXT mode never carries the previous mode's text.
        window.source_var.set("貼上故事"); window._source_changed()
        window._set_story_editor_text("上一模式的文字")
        window.source_var.set("匯入 TXT"); window._source_changed()
        assert window.input_text.get("1.0", "end-1c") == ""
        assert str(window.input_text.cget("state")) == "disabled"

        # Completed paste history: title from text, type label, content
        # shown, new-version entry enabled and loads an editable copy.
        window._settings_saved(
            replace(settings, tts=replace(settings.tts, provider="mock"))
        )
        outcome = window.runner.run(
            JobRequest(SourceType.PASTE, ProcessingMode.DIRECT,
                       "小熊的晚安故事\n\n月亮升起來了。", rights_confirmed=True),
        )
        assert outcome.state is JobState.COMPLETED
        window.refresh_history(); root.update()
        # Title lives in the #0 tree column; values start at 類型.
        assert window.history_tree.item(outcome.job_id, "text") == "小熊的晚安故事"
        values = window.history_tree.item(outcome.job_id, "values")
        assert values[0] == "貼上故事"
        assert values[1] == "已完成"
        window.history_tree.selection_set(outcome.job_id)
        window._history_selected(); root.update()
        assert "月亮升起來了" in window.input_text.get("1.0", "end-1c")
        assert window.rights_var.get() is False  # viewing != rights consent
        assert str(window.new_version_button.cget("state")) == "normal"
        import hashlib

        parent_manifest = window.runner.jobs.manifest_path(outcome.job_id)
        parent_hashes = (
            hashlib.sha256(parent_manifest.read_bytes()).hexdigest(),
            hashlib.sha256(outcome.output_path.read_bytes()).hexdigest(),
        )
        window._new_version_selected(); root.update()
        assert window.source_var.get() == "貼上故事"
        assert "月亮升起來了" in window.input_text.get("1.0", "end-1c")
        assert window.rights_var.get() is False
        # Imported new version is an independent paste job, not a
        # revision child; the parent manifest/MP3 stay byte-identical.
        assert (
            hashlib.sha256(parent_manifest.read_bytes()).hexdigest(),
            hashlib.sha256(outcome.output_path.read_bytes()).hexdigest(),
        ) == parent_hashes
    finally:
        window._close()


def test_paste_dirty_guard_txt_snapshot_prepared_reuse_and_voice_fallback(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    tkinter = pytest.importorskip("tkinter")
    try:
        root = tkinter.Tk()
    except tkinter.TclError as exc:
        pytest.skip(f"Tk desktop session is unavailable: {exc}")
    paths = DreamStoryPaths(
        local_root=tmp_path / "state",
        jobs_dir=tmp_path / "state" / "data" / "jobs",
        story_cache_dir=tmp_path / "state" / "data" / "cache" / "story",
        tts_cache_dir=tmp_path / "state" / "data" / "cache" / "tts",
        default_output_dir=tmp_path / "audio",
    )
    base = AppSettings()
    settings = replace(
        base,
        tts=replace(
            base.tts, provider="mock",
            voice_id="zh-TW-YunJheNeural",
            voice_candidates=("zh-TW-YunJheNeural", "zh-TW-HsiaoChenNeural"),
        ),
        audio=replace(base.audio, background_music_enabled=False),
    )
    window = MainWindow(root, paths=paths, settings=settings)
    try:
        root.update_idletasks(); root.update()
        # Deleted voice candidate: explicit fallback notice, not silent.
        window.voice_var.set("zh-TW-HsiaoChenNeural")
        shrunk = replace(
            settings,
            tts=replace(settings.tts, voice_candidates=("zh-TW-YunJheNeural",)),
        )
        window._settings_saved(shrunk)
        assert window.voice_var.get() == "zh-TW-YunJheNeural"
        assert "已不在清單中" in window.status_var.get()
        window._settings_saved(settings)

        # User-typed paste text: declining the discard prompt keeps it.
        window.source_var.set("貼上故事"); window._source_changed()
        window.input_text.insert("1.0", "還沒儲存的貼上文字")
        root.update()
        assert window._paste_dirty is True
        answers = iter([False, True])
        monkeypatch.setattr(
            "app.gui.main_window.messagebox.askyesno",
            lambda *_a, **_k: next(answers),
        )
        window.source_var.set("匯入 TXT"); window._source_changed()
        assert window.source_var.get() == "貼上故事"
        assert "還沒儲存" in window.input_text.get("1.0", "end-1c")
        window.source_var.set("匯入 TXT"); window._source_changed()
        assert window.source_var.get() == "匯入 TXT"
        assert window.input_text.get("1.0", "end-1c") == ""
        assert window.rights_var.get() is False

        # TXT start reads one snapshot: duration warning sees file text
        # even though the editor is empty/stale.
        source = tmp_path / "故事.txt"
        source.write_text("檔案裡的晚安故事。", encoding="utf-8")
        window._source_file = source
        window.rights_var.set(True)
        seen: list[str] = []
        monkeypatch.setattr(
            window, "_confirm_duration_match",
            lambda text: seen.append(text) or False,
        )
        launched: list[dict] = []
        monkeypatch.setattr(window, "_launch_job", lambda **kw: launched.append(kw))
        window._start_new()
        assert seen == ["檔案裡的晚安故事。"]
        assert launched == []

        # Prepared pronunciation job is reused (same persisted text and
        # overrides), not silently replaced by a fresh import job.
        monkeypatch.setattr(window, "_confirm_duration_match", lambda _t: True)
        prepared = window.runner.prepare_pronunciation_review(
            JobRequest(
                SourceType.TXT, ProcessingMode.DIRECT, "檔案裡的晚安故事。",
                source_path=str(source), rights_confirmed=True,
                duration_min=int(window.duration_var.get()),
                voice_id=window.voice_var.get(),
                rate=float(window.rate_var.get()),
            )
        )
        window._current_pronunciation_job_id = prepared.job_id
        window._start_new()
        assert launched[-1]["action"] == "synthesize_prepared"
        assert launched[-1]["job_id"] == prepared.job_id
        # File changed after review: snapshot hash differs, no reuse.
        source.write_text("改過的檔案內容。", encoding="utf-8")
        window._start_new()
        assert launched[-1]["action"] == "run"
        assert launched[-1]["request"].content == "改過的檔案內容。"
    finally:
        window._close()


def test_pronunciation_buttons_follow_provider(tmp_path: Path) -> None:
    """Gemini hides pronunciation entries; Azure shows them, live on switch."""
    tkinter = pytest.importorskip("tkinter")
    try:
        root = tkinter.Tk()
    except tkinter.TclError as exc:
        pytest.skip(f"Tk desktop session is unavailable: {exc}")
    paths = DreamStoryPaths(
        local_root=tmp_path / "state",
        jobs_dir=tmp_path / "state" / "data" / "jobs",
        story_cache_dir=tmp_path / "state" / "data" / "cache" / "story",
        tts_cache_dir=tmp_path / "state" / "data" / "cache" / "tts",
        default_output_dir=tmp_path / "audio",
    )
    base = AppSettings()
    gemini_settings = replace(base, tts=replace(base.tts, provider="gemini"))
    azure_settings = replace(base, tts=replace(base.tts, provider="azure"))
    window = MainWindow(root, paths=paths, settings=gemini_settings)
    try:
        root.update()
        assert not window.pronunciation_button.winfo_ismapped()
        assert not window.pronunciation_history_button.winfo_ismapped()
        window._settings_saved(azure_settings)
        root.update()
        assert window.pronunciation_button.winfo_ismapped()
        assert window.pronunciation_history_button.winfo_ismapped()
        window._settings_saved(gemini_settings)
        root.update()
        assert not window.pronunciation_button.winfo_ismapped()
        assert not window.pronunciation_history_button.winfo_ismapped()
    finally:
        window._close()
