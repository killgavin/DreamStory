"""UI tests for the idiom-story mode added to the create/history tabs.

The widget-level tests reuse the helpers used by ``test_gui_main_window`` so a
missing desktop session skips cleanly instead of failing. Label formatting is
also covered through pure helpers, which need no display at all.
"""

from __future__ import annotations

import gc
import json
from dataclasses import replace
from pathlib import Path

import pytest

from app.config.paths import DreamStoryPaths
from app.config.settings import AppSettings
from app.gui.job_runner import JobRunner
from app.gui.main_window import MainWindow
from app.llm.adapter import LLMGenerationService
from app.llm.fake import FakeLLMAdapter
from app.models import (
    IdiomResearch,
    JobManifest,
    JobRequest,
    NarrativeStyle,
    ProcessingMode,
    ResearchSource,
    ResearchVerificationStatus,
    ReviewStatus,
    SourceType,
    StoryKind,
    StoryResult,
    StorySegment,
)


def _make_paths(tmp_path: Path) -> tuple[DreamStoryPaths, AppSettings]:
    output = tmp_path / "output"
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
    return paths, settings


def _create_window(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    tkinter = pytest.importorskip("tkinter")
    try:
        root = tkinter.Tk()
    except tkinter.TclError as exc:
        pytest.skip(f"Tk desktop session is unavailable: {exc}")
    root.withdraw()
    monkeypatch.setattr("app.gui.main_window.messagebox.askyesno", lambda *args, **kwargs: True)
    monkeypatch.setattr("app.gui.main_window.messagebox.showerror", lambda *args, **kwargs: None)
    paths, settings = _make_paths(tmp_path)
    runner = JobRunner(paths, settings, story_service=LLMGenerationService(FakeLLMAdapter()))
    window = MainWindow(root, paths=paths, settings=settings, runner=runner)
    # Tk widgets form cycles that the cyclic collector would reclaim from the
    # LLM worker thread; freeing a tkinter.Variable there calls Tcl off the main
    # thread and aborts the process. Freeze the widget graph for the test body.
    gc.collect()
    gc.freeze()
    return root, paths, runner, window


def _sample_story(title: str = "守株待兔的故事") -> StoryResult:
    return StoryResult(
        title=title,
        language="zh-TW",
        segments=(
            StorySegment(0, "宋國的農夫在田裡工作，忽然有隻兔子撞上樹樁。", None, 3.0),
            StorySegment(1, "農夫撿到兔子，此後天天守在樹下，不再耕田。", None, 3.0),
        ),
        metadata={"characters": ["農夫"], "source": "test"},
    )


def _research(status: ResearchVerificationStatus = ResearchVerificationStatus.UNVERIFIED) -> IdiomResearch:
    sources: tuple[ResearchSource, ...] = ()
    if status is not ResearchVerificationStatus.UNVERIFIED:
        sources = (ResearchSource("韓非子·五蠹", "https://example.invalid/hanfeizi", "古典文獻"),)
    return IdiomResearch(
        idiom="守株待兔",
        meaning="比喻死守經驗而不懂變通",
        source_title=sources[0].title if sources else "未查證",
        core_event="農夫看見兔子撞樹樁",
        causality="兔子奔跑時撞上樹樁",
        outcome="農夫因此荒廢耕作",
        moral="做事要腳踏實地",
        sources=sources,
        people=("農夫",),
        immutable_facts=("兔子撞上樹樁",) if sources else (),
        uncertainties=() if sources else ("離線環境沒有可引用的來源",),
        verification_status=status,
    )


def _idiom_job_with_board(runner: JobRunner):
    request = JobRequest(
        source_type=SourceType.PROMPT,
        processing_mode=ProcessingMode.GENERATE,
        content="守株待兔",
        story_kind=StoryKind.IDIOM,
    )
    manifest = runner.jobs.create_job(request)
    runner.jobs.save_generated_story(manifest.job_id, _sample_story())
    board = runner.generate_storyboard(manifest.job_id)
    return manifest.job_id, runner.jobs.load(manifest.job_id), board


def _close_window(window: MainWindow, root) -> None:
    """Close the window and release the frozen Tk graph on the main thread."""
    import tkinter

    window._close()
    try:
        root.update()
    except tkinter.TclError:
        pass
    gc.unfreeze()
    gc.collect()


def _wait_for_worker(root, window: MainWindow, timeout: float = 30.0) -> None:
    """Join the worker, then pump the queue directly.

    Relying only on ``root.update()`` is flaky on hosts where the Tcl library is
    partially available; joining the thread and calling the poll handler once
    keeps the assertion about the outcome deterministic.
    """
    import tkinter

    worker = window._worker
    if worker is not None:
        worker.join(timeout)
        assert not worker.is_alive(), "worker did not finish in time"
    try:
        root.update()
        window._poll_events()
        root.update()
    except tkinter.TclError as exc:
        pytest.skip(f"Tk session became unavailable mid-test: {exc}")
    assert window._worker is None


def test_story_option_labels_default_to_original() -> None:
    assert MainWindow._story_option_label(None) == "原創睡前故事"
    assert MainWindow._story_option_label(StoryKind.ORIGINAL) == "原創睡前故事"
    assert MainWindow._story_option_label(StoryKind.IDIOM) == "成語典故故事"
    assert MainWindow._story_option_tree_label(None) == "原創睡前"
    assert MainWindow._story_option_tree_label(StoryKind.IDIOM) == "成語"
    assert MainWindow._story_option_label(StoryKind.IDIOM, NarrativeStyle.BEDTIME) == "成語睡前故事"
    assert MainWindow._story_option_tree_label(StoryKind.IDIOM, NarrativeStyle.BEDTIME) == "成語睡前"


def test_storyboard_status_text_covers_missing_current_and_stale(tmp_path: Path) -> None:
    assert MainWindow._storyboard_status_text(_sample_story(), None) == "分鏡：尚未產生"

    paths, settings = _make_paths(tmp_path)
    runner = JobRunner(paths, settings)
    _job_id, manifest, board = _idiom_job_with_board(runner)
    assert manifest.storyboard is not None
    assert MainWindow._storyboard_status_text(
        manifest.story, board, manifest.text_format_version
    ) == f"分鏡：已產生（{len(board.shots)} 場景）"

    # Keep one shot but bind the board to a different story snapshot hash,
    # which is exactly the "story was edited" state the GUI must report.
    tampered = replace(board, story_sha256="0" * 64)
    assert MainWindow._storyboard_status_text(manifest.story, tampered, manifest.text_format_version) == "分鏡：故事已修改，需重新產生"


def test_review_status_text_reports_idiom_status_and_research() -> None:
    assert (
        MainWindow._review_status_text(None, story_kind=StoryKind.ORIGINAL)
        == "審查狀態：不適用（原創睡前故事）"
    )
    request = JobRequest(
        source_type=SourceType.PROMPT,
        processing_mode=ProcessingMode.GENERATE,
        content="守株待兔",
        story_kind=StoryKind.IDIOM,
    )

    manifest = JobManifest(request=request)
    assert "審查狀態：UNVERIFIED" in MainWindow._review_status_text(manifest)
    assert "未查證" in MainWindow._review_status_text(manifest)

    reviewed = replace(
        manifest,
        review_status=ReviewStatus.NEEDS_REVISION,
        review_reasons=("故事沒有使用成語「守株待兔」",),
        research=_research(ResearchVerificationStatus.PARTIAL),
    )
    text = MainWindow._review_status_text(reviewed)
    assert "審查狀態：NEEDS_REVISION" in text
    assert "故事沒有使用成語" in text
    assert "部分查證" in text


def test_idiom_mode_switches_topic_label_and_request_kind(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root, _paths, _runner, window = _create_window(tmp_path, monkeypatch)
    launched: list[dict] = []
    monkeypatch.setattr(window, "_launch_job", lambda **kwargs: launched.append(kwargs))
    try:
        assert window._selected_story_kind() is StoryKind.ORIGINAL
        assert window.story_kind_var.get() == "原創睡前故事"
        assert window.topic_frame.cget("text") == "故事主題"

        window.story_kind_var.set("成語典故故事")
        window._story_kind_changed()
        assert window._selected_story_kind() is StoryKind.IDIOM
        assert window.topic_frame.cget("text") == "成語典故"
        assert "輸入成語" in window.status_var.get()

        window.topic_text.insert("1.0", "守株待兔")
        window._generate_story()
        assert len(launched) == 1
        assert launched[0]["request"].story_kind is StoryKind.IDIOM
        assert launched[0]["request"].narrative_style is NarrativeStyle.STANDARD
        assert launched[0]["request"].content == "守株待兔"
        assert launched[0]["action"] == "generate_draft"

        window.story_kind_var.set("成語睡前故事")
        window._story_kind_changed()
        assert window._selected_story_kind() is StoryKind.IDIOM
        assert window._selected_narrative_style() is NarrativeStyle.BEDTIME
        assert "睡前節奏" in window.status_var.get()
        window._generate_story()
        assert len(launched) == 2
        assert launched[1]["request"].story_kind is StoryKind.IDIOM
        assert launched[1]["request"].narrative_style is NarrativeStyle.BEDTIME

        window.topic_text.delete("1.0", "end")
        window.topic_text.insert("1.0", "兔" * 101)
        window._generate_story()
        assert len(launched) == 2
        assert window.status_var.get().startswith("TOPIC_TOO_LONG：")
    finally:
        _close_window(window, root)


def test_imported_source_forces_original_and_disables_selector(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root, _paths, _runner, window = _create_window(tmp_path, monkeypatch)
    try:
        window.story_kind_var.set("成語典故故事")
        window._story_kind_changed()
        assert window._selected_story_kind() is StoryKind.IDIOM

        window.source_var.set("貼上故事")
        window._source_changed()
        assert window.story_kind_var.get() == "原創睡前故事"
        assert window._selected_story_kind() is StoryKind.ORIGINAL
        assert str(window.story_kind_combo.cget("state")) == "disabled"

        window.source_var.set("主題生成")
        window._source_changed()
        assert str(window.story_kind_combo.cget("state")) == "readonly"
    finally:
        _close_window(window, root)


def test_story_type_switch_reverts_when_draft_save_fails(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root, _paths, _runner, window = _create_window(tmp_path, monkeypatch)
    try:
        window._current_draft_job_id = "some-job"
        window._draft_dirty = True
        monkeypatch.setattr(window, "_persist_draft", lambda *_args, **_kwargs: False)
        window.story_kind_var.set("成語典故故事")
        window._story_kind_changed()
        assert window.story_kind_var.get() == "原創睡前故事"
        assert window._selected_story_kind() is StoryKind.ORIGINAL
        assert window.topic_frame.cget("text") == "故事主題"
    finally:
        _close_window(window, root)


def test_idiom_draft_generation_reports_review_and_storyboard_labels(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root, _paths, runner, window = _create_window(tmp_path, monkeypatch)
    try:
        window.story_kind_var.set("成語典故故事")
        window._story_kind_changed()
        window.topic_text.insert("1.0", "守株待兔")
        window._generate_story()
        _wait_for_worker(root, window)

        job_id = window._current_draft_job_id
        assert job_id is not None
        manifest = runner.jobs.load(job_id)
        assert manifest.request.story_kind is StoryKind.IDIOM
        assert manifest.review_status is not None
        assert "成語典故；審查：" in window.status_var.get() or "審查狀態" in window.review_status_var.get()
        assert "審查狀態：不適用" not in window.review_status_var.get()
        assert "查證：" in window.review_status_var.get()
        assert window.storyboard_status_var.get() == "分鏡：尚未產生"
        assert str(window.storyboard_button.cget("state")) == "normal"
        assert str(window.export_storyboard_button.cget("state")) == "disabled"

        window._generate_storyboard()
        assert "個場景" in window.history_status_var.get()
        assert window.storyboard_status_var.get().startswith("分鏡：已產生（")
        assert str(window.export_storyboard_button.cget("state")) == "normal"
        assert window._storyboard_markdown is not None
        assert window._storyboard_markdown.startswith("#")

        window._set_story_editor_text(window.input_text.get("1.0", "end-1c") + "補充一句。")
        window._draft_dirty = True
        window._save_current_draft()
        assert runner.jobs.load(job_id).storyboard is None
        assert window.storyboard_status_var.get() == "分鏡：故事已修改，需重新產生"
        assert str(window.export_storyboard_button.cget("state")) == "disabled"
    finally:
        _close_window(window, root)


def test_export_storyboard_writes_markdown(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root, paths, runner, window = _create_window(tmp_path, monkeypatch)
    target = tmp_path / "board.md"
    monkeypatch.setattr("app.gui.main_window.filedialog.asksaveasfilename", lambda **_kwargs: str(target))
    try:
        window.story_kind_var.set("成語典故故事")
        window._story_kind_changed()
        window.topic_text.insert("1.0", "守株待兔")
        window._generate_story()
        _wait_for_worker(root, window)
        window._generate_storyboard()
        window._export_storyboard()
        assert target.is_file()
        assert "守株待兔" in target.read_text(encoding="utf-8")
        assert target.name in window.history_status_var.get()
    finally:
        _close_window(window, root)


def test_original_jobs_show_structure_review_and_hide_storyboard(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root, _paths, _runner, window = _create_window(tmp_path, monkeypatch)
    try:
        window.topic_text.insert("1.0", "海邊夜晚的星星")
        window._generate_story()
        _wait_for_worker(root, window)
        assert window.review_status_var.get().startswith("審查狀態：PASS")
        assert window.storyboard_status_var.get() == "分鏡：尚未產生"
        assert str(window.storyboard_button.cget("state")) == "disabled"
        assert str(window.export_storyboard_button.cget("state")) == "disabled"
    finally:
        _close_window(window, root)


def test_history_shows_kind_column_and_restores_story_kind(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root, paths, runner, window = _create_window(tmp_path, monkeypatch)
    try:
        idiom_request = JobRequest(
            source_type=SourceType.PROMPT,
            processing_mode=ProcessingMode.GENERATE,
            content="守株待兔",
            story_kind=StoryKind.IDIOM,
        )
        idiom = runner.jobs.create_job(idiom_request)
        bedtime = runner.jobs.create_job(
            JobRequest(
                source_type=SourceType.PROMPT,
                processing_mode=ProcessingMode.GENERATE,
                content="畫蛇添足",
                story_kind=StoryKind.IDIOM,
                narrative_style=NarrativeStyle.BEDTIME,
            )
        )

        legacy_request = JobRequest(
            source_type=SourceType.PROMPT,
            processing_mode=ProcessingMode.GENERATE,
            content="海邊夜晚的星星",
        )
        legacy = runner.jobs.create_job(legacy_request)
        # Simulate a pre-existing manifest written before story_kind existed.
        payload = legacy.to_dict()
        payload["request"].pop("story_kind", None)

        legacy_path = runner.jobs.manifest_path(legacy.job_id)
        legacy_path.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")

        window.refresh_history()
        columns = tuple(window.history_tree["columns"])
        assert "kind" in columns
        assert window.history_tree.heading("kind")["text"] == "類型"
        assert window.history_tree.set(idiom.job_id, "kind") == "成語"
        assert window.history_tree.set(bedtime.job_id, "kind") == "成語睡前"
        assert window.history_tree.set(legacy.job_id, "kind") == "原創睡前"

        window.history_tree.selection_set(idiom.job_id)
        root.update()
        assert window.story_kind_var.get() == "成語典故故事"
        assert window._selected_story_kind() is StoryKind.IDIOM
        assert window.topic_frame.cget("text") == "成語典故"

        window.history_tree.selection_set(bedtime.job_id)
        root.update()
        assert window.story_kind_var.get() == "成語睡前故事"
        assert window._selected_story_kind() is StoryKind.IDIOM
        assert window._selected_narrative_style() is NarrativeStyle.BEDTIME

        window.history_tree.selection_set(legacy.job_id)
        root.update()
        assert window.story_kind_var.get() == "原創睡前故事"
        assert window._selected_story_kind() is StoryKind.ORIGINAL
        assert window.review_status_var.get() == "審查狀態：不適用（原創睡前故事）"
    finally:
        _close_window(window, root)


def test_idiom_error_codes_have_traditional_chinese_messages() -> None:
    for code in (
        "IDIOM_RESEARCH_FAILED",
        "IDIOM_RESEARCH_INVALID",
        "IDIOM_RESEARCH_MISMATCH",
        "STORYBOARD_INVALID",
    ):
        message = MainWindow.error_message(code)
        assert message and not message.startswith("工作失敗（")
        assert "API Key" not in message
