"""UI-boundary tests for safe error text and main-thread event handling."""

from __future__ import annotations

import threading
import time
from dataclasses import replace
from pathlib import Path

import pytest

from app.config.paths import DreamStoryPaths
from app.config.settings import AppSettings
from app.gui.main_window import MainWindow
from app.models import JobRequest, ProcessingMode, SourceType
from app.tts.providers import MockTTSAdapter
from app.tts.service import TTSService


def test_error_code_has_user_visible_message_without_exception_text() -> None:
    message = MainWindow.error_message("INVALID_LLM_OUTPUT")
    assert "故事格式驗證失敗" in message
    assert "API Key" not in message
    assert "authorization" not in message.lower()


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
    settings = replace(AppSettings(), output_dir=str(output))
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
    window._start_new()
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

    window = MainWindow(root, paths=paths, settings=AppSettings(), runner=BlockingRunner())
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

