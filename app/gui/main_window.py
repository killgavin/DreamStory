"""Responsive Traditional Chinese desktop UI for the offline A-D prototype."""

from __future__ import annotations

import os
import queue
import threading
from pathlib import Path
from tkinter import BooleanVar, StringVar, Text, Tk, filedialog, messagebox, ttk

from app.config.paths import DreamStoryPaths
from app.config.settings import AppSettings, load_settings
from app.core.manifest import read_manifest
from app.gui.job_runner import JobOutcome, JobRunner
from app.gui.settings_dialog import SettingsDialog
from app.models import JobRequest, JobState, ProcessingMode, SourceType
from app.security.credentials import WindowsCredentialStore
from app.imports.text_source import read_txt
from app.story.validation import StoryValidationError, validate_topic


_ERROR_MESSAGES = {
    "TOPIC_REQUIRED": "請輸入 1 到 100 個字的故事主題。",
    "TOPIC_TOO_LONG": "故事主題最多 100 個字。",
    "TOPIC_INVALID": "故事主題格式不正確。",
    "INVALID_LLM_OUTPUT": "本機 Mock 故事格式驗證失敗；可以從歷史工作重試。",
    "STORY_QUALITY_REJECTED": "故事未通過內容檢查；請修改主題後重試。",
    "LLM_RETRIES_EXHAUSTED": "故事產生重試已用完；原始匯入文字仍保留。",
    "AUTH_FAILED": "LLM 驗證失敗；目前離線 Mock 流程不會重試遠端服務。",
    "ACCESS_DENIED": "LLM 服務拒絕此請求；目前離線 Mock 流程不會重試遠端服務。",
    "RATE_LIMITED": "LLM 服務回報速率限制；目前離線 Mock 流程不會重試遠端服務。",
    "QUOTA_EXHAUSTED": "LLM 服務回報額度不足；NT$0 政策禁止繼續請求。",
    "UNKNOWN_LIMIT": "無法核實 LLM 費用或額度；NT$0 政策禁止繼續請求。",
    "COST_POLICY_BLOCKED": "LLM 請求不符合 NT$0 費用政策；工作已停止。",
    "NETWORK_ERROR": "LLM 網路請求失敗；目前離線 Mock 流程不會改連其他服務。",
    "TIMEOUT": "LLM 請求逾時；目前離線 Mock 流程不會改連其他服務。",
    "API_ERROR": "LLM 請求失敗；錯誤細節已隱藏以保護憑證。",
    "AUDIO_TOOL_MISSING": "找不到 FFmpeg 或 ffprobe；請安裝並加入 PATH 後重試。",
    "AUDIO_OUTPUT_INVALID": "音訊檢查失敗；未發布不完整 MP3。",
    "AUDIO_PROCESS_TIMEOUT": "音訊處理逾時；可從歷史工作重試。",
    "AUDIO_PROCESSING_FAILED": "音訊處理失敗；可從歷史工作重試。",
    "TTS_TIMEOUT": "片段音訊處理逾時；已完成片段會保留。",
    "TTS_QUOTA_ERROR": "語音服務回報額度限制；目前只使用離線 Mock。",
    "TTS_AUTH_ERROR": "語音服務驗證失敗；目前只使用離線 Mock。",
    "TTS_PROVIDER_DISABLED": "此語音服務尚未啟用；目前只使用離線 Mock。",
    "TTS_OUTPUT_INVALID": "片段音訊格式無效；已完成片段會保留。",
    "SOURCE_READ_FAILED": "無法讀取 TXT；請確認檔案為 UTF-8 或 UTF-8 BOM。",
    "CANCELLED": "工作已取消；已完成片段已保留，可從歷史工作繼續。",
    "RIGHTS_CONFIRMATION_REQUIRED": "請先確認對匯入故事文字具有適當使用權。",
    "REQUEST_INVALID": "工作設定不完整；請檢查時長、聲線與語速。",
}


class MainWindow:
    """Keep all slow work in a worker and apply queue events on the Tk thread."""

    def __init__(
        self,
        root: Tk | None = None,
        *,
        paths: DreamStoryPaths | None = None,
        settings: AppSettings | None = None,
        runner: JobRunner | None = None,
        credentials: WindowsCredentialStore | None = None,
    ) -> None:
        self.root = root or Tk()
        self.paths = paths or DreamStoryPaths.from_environment()
        self.settings = settings or load_settings(self.paths.settings_file)
        self.credentials = credentials or WindowsCredentialStore()
        self.runner = runner or JobRunner(self.paths, self.settings)
        self._events: queue.Queue[tuple[str, object]] = queue.Queue()
        self._cancel_event: threading.Event | None = None
        self._worker: threading.Thread | None = None
        self._ui_thread_id = threading.get_ident()
        self._close_requested = False
        self._closing = False
        self._source_file: Path | None = None
        self._active_job_id: str | None = None
        self._history: dict[str, object] = {}

        self.root.title("DreamStory｜離線 Mock 原型")
        self.root.geometry("900x760")
        self.root.minsize(780, 640)
        self.root.protocol("WM_DELETE_WINDOW", self._close)
        self._build_ui()
        self.refresh_history()
        self.root.after(80, self._poll_events)

    @staticmethod
    def error_message(code: str) -> str:
        """Return a safe, user-readable message without exposing exception text."""
        return _ERROR_MESSAGES.get(code, f"工作失敗（{code}）；可檢查歷史工作後重試。")

    def _build_ui(self) -> None:
        self.root.columnconfigure(0, weight=1)
        self.root.rowconfigure(0, weight=1)
        self.notebook = ttk.Notebook(self.root)
        self.notebook.grid(row=0, column=0, sticky="nsew", padx=12, pady=12)
        self.create_tab = ttk.Frame(self.notebook, padding=12)
        self.history_tab = ttk.Frame(self.notebook, padding=12)
        self.notebook.add(self.create_tab, text="建立故事")
        self.notebook.add(self.history_tab, text="工作歷史")
        self._build_create_tab()
        self._build_history_tab()

    def _build_create_tab(self) -> None:
        tab = self.create_tab
        tab.columnconfigure(1, weight=1)
        tab.rowconfigure(4, weight=1)

        ttk.Label(tab, text="內容來源").grid(row=0, column=0, sticky="w", padx=(0, 10), pady=4)
        self.source_var = StringVar(value="主題生成")
        self.source_combo = ttk.Combobox(
            tab, textvariable=self.source_var, state="readonly", values=("主題生成", "貼上故事", "匯入 TXT"), width=20
        )
        self.source_combo.grid(row=0, column=1, sticky="w", pady=4)
        self.source_combo.bind("<<ComboboxSelected>>", self._source_changed)
        self.file_button = ttk.Button(tab, text="選擇 UTF-8 TXT…", command=self._choose_txt, state="disabled")
        self.file_button.grid(row=0, column=2, sticky="e", padx=(8, 0), pady=4)
        self.file_label = StringVar(value="")
        ttk.Label(tab, textvariable=self.file_label, foreground="#555555").grid(row=1, column=1, columnspan=2, sticky="w")

        options = ttk.LabelFrame(tab, text="輸出設定", padding=8)
        options.grid(row=2, column=0, columnspan=3, sticky="ew", pady=(8, 10))
        for column in range(6):
            options.columnconfigure(column, weight=1 if column in (1, 3, 5) else 0)
        ttk.Label(options, text="時長").grid(row=0, column=0, sticky="w")
        self.duration_var = StringVar(value="15")
        self.duration_combo = ttk.Combobox(options, textvariable=self.duration_var, state="readonly", values=("10", "15", "20"), width=8)
        self.duration_combo.grid(row=0, column=1, sticky="w", padx=(4, 16))
        ttk.Label(options, text="聲線候選").grid(row=0, column=2, sticky="w")
        self.voice_var = StringVar(value="zh-TW-HsiaoChenNeural")
        self.voice_combo = ttk.Combobox(
            options, textvariable=self.voice_var, state="readonly", values=("zh-TW-HsiaoChenNeural",), width=26
        )
        self.voice_combo.grid(row=0, column=3, sticky="w", padx=(4, 16))
        ttk.Label(options, text="語速").grid(row=0, column=4, sticky="w")
        self.rate_var = StringVar(value="0.90")
        self.rate_combo = ttk.Combobox(options, textvariable=self.rate_var, state="readonly", values=("0.80", "0.85", "0.90", "0.95", "1.00"), width=8)
        self.rate_combo.grid(row=0, column=5, sticky="w", padx=(4, 0))

        self.mode_frame = ttk.LabelFrame(tab, text="既有故事處理方式", padding=8)
        self.mode_frame.grid(row=3, column=0, columnspan=3, sticky="ew", pady=(0, 8))
        self.mode_var = StringVar(value=ProcessingMode.DIRECT.value)
        ttk.Radiobutton(self.mode_frame, text="直接朗讀（不呼叫 LLM）", variable=self.mode_var, value=ProcessingMode.DIRECT.value).grid(row=0, column=0, sticky="w", padx=(0, 18))
        ttk.Radiobutton(self.mode_frame, text="本機 Mock 修飾（保留原文）", variable=self.mode_var, value=ProcessingMode.POLISH.value).grid(row=0, column=1, sticky="w")
        self.rights_var = BooleanVar(value=False)
        self.rights_check = ttk.Checkbutton(
            self.mode_frame, text="我確認對匯入文字具有適當使用權", variable=self.rights_var
        )
        self.rights_check.grid(row=1, column=0, columnspan=2, sticky="w", pady=(6, 0))

        text_frame = ttk.LabelFrame(tab, text="主題或故事文字", padding=8)
        text_frame.grid(row=4, column=0, columnspan=3, sticky="nsew", pady=(0, 8))
        text_frame.columnconfigure(0, weight=1)
        text_frame.rowconfigure(0, weight=1)
        self.input_text = Text(text_frame, height=14, wrap="word", undo=True)
        self.input_text.grid(row=0, column=0, sticky="nsew")
        scrollbar = ttk.Scrollbar(text_frame, orient="vertical", command=self.input_text.yview)
        scrollbar.grid(row=0, column=1, sticky="ns")
        self.input_text.configure(yscrollcommand=scrollbar.set)

        self.mock_warning = StringVar(
            value="目前輸出為離線 Mock 測試音（提示音），不含故事朗讀；Azure 階段 E 尚未啟用。"
        )
        ttk.Label(tab, textvariable=self.mock_warning, foreground="#8a1c1c", wraplength=820).grid(
            row=5, column=0, columnspan=3, sticky="w", pady=(2, 6)
        )
        ttk.Label(tab, text="本機 API 新增費用上限：NT$0；未知或正費用一律阻擋。", foreground="#8a1c1c").grid(
            row=6, column=0, columnspan=3, sticky="w", pady=(0, 8)
        )

        controls = ttk.Frame(tab)
        controls.grid(row=7, column=0, columnspan=3, sticky="ew")
        self.status_var = StringVar(value="已就緒。一般流程使用本機 Fake LLM 與 Mock TTS，不需 API Key。")
        self.status_label = ttk.Label(controls, textvariable=self.status_var, wraplength=610)
        self.status_label.grid(row=0, column=0, columnspan=3, sticky="w", pady=(0, 8))
        self.progress = ttk.Progressbar(controls, mode="determinate", maximum=100)
        self.progress.grid(row=1, column=0, columnspan=3, sticky="ew", pady=(0, 8))
        controls.columnconfigure(0, weight=1)
        self.start_button = ttk.Button(controls, text="開始 Mock 工作", command=self._start_new)
        self.start_button.grid(row=2, column=0, sticky="w")
        self.cancel_button = ttk.Button(controls, text="取消", command=self._cancel, state="disabled")
        self.cancel_button.grid(row=2, column=1, sticky="w", padx=8)
        ttk.Button(controls, text="設定…", command=self._open_settings).grid(row=2, column=2, sticky="e")

        self._source_changed()

    def _build_history_tab(self) -> None:
        tab = self.history_tab
        tab.columnconfigure(0, weight=1)
        tab.rowconfigure(0, weight=1)
        columns = ("title", "state", "created", "output")
        self.history_tree = ttk.Treeview(tab, columns=columns, show="headings", selectmode="browse")
        for column, label, width in (
            ("title", "標題", 260),
            ("state", "狀態", 120),
            ("created", "建立時間", 160),
            ("output", "輸出檔案", 300),
        ):
            self.history_tree.heading(column, text=label)
            self.history_tree.column(column, width=width, anchor="w")
        self.history_tree.grid(row=0, column=0, sticky="nsew")
        scroll = ttk.Scrollbar(tab, orient="vertical", command=self.history_tree.yview)
        scroll.grid(row=0, column=1, sticky="ns")
        self.history_tree.configure(yscrollcommand=scroll.set)
        self.history_tree.bind("<<TreeviewSelect>>", self._history_selected)
        buttons = ttk.Frame(tab)
        buttons.grid(row=1, column=0, columnspan=2, sticky="ew", pady=(10, 0))
        ttk.Button(buttons, text="重新整理", command=self.refresh_history).grid(row=0, column=0, padx=(0, 8))
        self.resume_button = ttk.Button(buttons, text="重試／恢復工作", command=self._resume_selected, state="disabled")
        self.resume_button.grid(row=0, column=1, padx=(0, 8))
        ttk.Button(buttons, text="開啟輸出資料夾", command=self._open_output_folder).grid(row=0, column=2, padx=(0, 8))
        ttk.Button(buttons, text="播放 MP3", command=self._play_selected).grid(row=0, column=3)
        self.history_status_var = StringVar(value="")
        ttk.Label(tab, textvariable=self.history_status_var, wraplength=800).grid(row=2, column=0, columnspan=2, sticky="w", pady=(8, 0))

    def _source_changed(self, _event=None) -> None:
        source = self.source_var.get()
        imported = source in {"貼上故事", "匯入 TXT"}
        is_txt = source == "匯入 TXT"
        self.rights_var.set(False)
        self.file_button.configure(state="normal" if is_txt else "disabled")
        self.mode_frame.grid() if imported else self.mode_frame.grid_remove()
        self.rights_check.configure(state="normal" if imported else "disabled")
        if not is_txt:
            self._source_file = None
            self.file_label.set("")
            self.input_text.configure(state="normal")
            if source == "主題生成":
                self.input_text.delete("1.0", "end")

    def _choose_txt(self) -> None:
        chosen = filedialog.askopenfilename(
            parent=self.root,
            title="選擇 UTF-8 TXT",
            filetypes=(("文字檔", "*.txt"), ("所有檔案", "*.*")),
        )
        if not chosen:
            return
        try:
            content = read_txt(chosen)
        except Exception:
            self._show_error("SOURCE_READ_FAILED")
            return
        self._source_file = Path(chosen)
        self.file_label.set(str(self._source_file))
        self.input_text.configure(state="normal")
        self.input_text.delete("1.0", "end")
        self.input_text.insert("1.0", content)
        self.input_text.configure(state="disabled")

    def _start_new(self) -> None:
        if self._worker and self._worker.is_alive():
            return
        source_label = self.source_var.get()
        raw_text = self.input_text.get("1.0", "end-1c")
        try:
            duration_min = int(self.duration_var.get())
            rate = float(self.rate_var.get())
            if source_label == "主題生成":
                topic = validate_topic(raw_text)
                request = JobRequest(
                    source_type=SourceType.PROMPT,
                    processing_mode=ProcessingMode.GENERATE,
                    content=topic,
                    duration_min=duration_min,
                    voice_id=self.voice_var.get(),
                    rate=rate,
                )
            else:
                if not self.rights_var.get():
                    self._show_error("RIGHTS_CONFIRMATION_REQUIRED")
                    return
                mode = ProcessingMode(self.mode_var.get())
                if source_label == "匯入 TXT":
                    if self._source_file is None or not self._source_file.is_file():
                        self._show_error("SOURCE_READ_FAILED")
                        return
                    request = JobRequest(
                        source_type=SourceType.TXT,
                        processing_mode=mode,
                        content="",
                        source_path=str(self._source_file),
                        rights_confirmed=True,
                        duration_min=duration_min,
                        voice_id=self.voice_var.get(),
                        rate=rate,
                    )
                else:
                    if not raw_text.strip():
                        self._show_error("SOURCE_READ_FAILED")
                        return
                    request = JobRequest(
                        source_type=SourceType.PASTE,
                        processing_mode=mode,
                        content=raw_text,
                        rights_confirmed=True,
                        duration_min=duration_min,
                        voice_id=self.voice_var.get(),
                        rate=rate,
                    )
        except StoryValidationError as exc:
            code = getattr(exc, "code", "TOPIC_INVALID")
            self._show_error(code)
            return
        except (ValueError, TypeError):
            self._show_error("REQUEST_INVALID")
            return
        self._launch_job(request=request)

    def _resume_selected(self) -> None:
        selected = self._selected_job_id()
        if not selected or self._worker and self._worker.is_alive():
            return
        self._launch_job(job_id=selected)

    def _launch_job(self, *, request: JobRequest | None = None, job_id: str | None = None) -> None:
        self._cancel_event = threading.Event()
        self._active_job_id = job_id
        worker_job_id = [job_id]
        self.start_button.configure(state="disabled")
        self.cancel_button.configure(state="normal")
        self.resume_button.configure(state="disabled")
        self.progress.configure(value=0, maximum=100)
        self.status_var.set("工作執行中；視窗仍可操作。Mock 輸出不含朗讀聲音。")

        def report(event: dict[str, object]) -> None:
            if isinstance(event.get("job_id"), str):
                worker_job_id[0] = str(event["job_id"])
            self._events.put(("progress", event))

        def work() -> None:
            try:
                if job_id:
                    outcome = self.runner.resume(job_id, progress=report, cancel_event=self._cancel_event)
                elif request is not None:
                    outcome = self.runner.run(request, progress=report, cancel_event=self._cancel_event)
                else:
                    raise RuntimeError("request or job_id is required")
                self._events.put(("done", outcome))
            except Exception as exc:
                code = self.runner._error_code(exc)
                self._events.put(("error", (worker_job_id[0], code)))

        self._worker = threading.Thread(target=work, name="dreamstory-job", daemon=True)
        self._worker.start()

    def _cancel(self) -> None:
        if self._cancel_event is not None:
            self._cancel_event.set()
            self.status_var.set("正在停止於安全工作邊界；已完成片段會保留。")
            self.cancel_button.configure(state="disabled")

    def _poll_events(self) -> None:
        self._assert_ui_thread()
        try:
            while True:
                kind, payload = self._events.get_nowait()
                if kind == "progress" and isinstance(payload, dict):
                    self._apply_progress(payload)
                elif kind == "done" and isinstance(payload, JobOutcome):
                    self._active_job_id = payload.job_id
                    self.progress.configure(value=100)
                    self.status_var.set(
                        f"Mock 工作完成：{payload.title}；檔案：{payload.output_path or '尚無'}。此 MP3 為提示音測試產物。"
                    )
                    self._finish_job()
                elif kind == "error" and isinstance(payload, tuple):
                    job_id, code = payload
                    if job_id:
                        self._active_job_id = str(job_id)
                    self._show_error(str(code))
                    self._finish_job()
        except queue.Empty:
            pass
        if self._worker is not None and not self._worker.is_alive():
            self._worker = None
        if self._close_requested and self._worker is None:
            self._destroy_root()
            return
        if not self._closing:
            self.root.after(80, self._poll_events)

    def _apply_progress(self, event: dict[str, object]) -> None:
        job_id = event.get("job_id")
        if isinstance(job_id, str):
            self._active_job_id = job_id
        message = str(event.get("message", "工作執行中"))
        if "segment" in event and "total" in event:
            total = max(int(event["total"]), 1)
            segment = int(event["segment"])
            self.progress.configure(value=min(100, segment * 100 / total))
        self.status_var.set(message)
        if event.get("state") == JobState.COMPLETED.value:
            self.refresh_history()

    def _finish_job(self) -> None:
        self.start_button.configure(state="normal")
        self.cancel_button.configure(state="disabled")
        self.refresh_history()
        if self._active_job_id and self.history_tree.exists(self._active_job_id):
            self.history_tree.selection_set(self._active_job_id)
            self.history_tree.see(self._active_job_id)
        self._cancel_event = None

    def _show_error(self, code: str) -> None:
        message = self.error_message(code)
        self.status_var.set(f"{code}：{message}")

    def refresh_history(self) -> None:
        for item in self.history_tree.get_children(""):
            self.history_tree.delete(item)
        self._history.clear()
        try:
            manifests = sorted(
                self.paths.jobs_dir.glob("*/manifest.json"),
                key=lambda path: path.stat().st_mtime,
                reverse=True,
            )
        except OSError:
            manifests = []
        for path in manifests:
            try:
                manifest = read_manifest(path)
            except (OSError, ValueError, TypeError):
                continue
            title = manifest.story.title if manifest.story else (
                Path(manifest.request.source_path).stem if manifest.request.source_path else manifest.request.content[:48]
            )
            created = manifest.created_at.astimezone().strftime("%Y-%m-%d %H:%M")
            output = manifest.output_path or ""
            self._history[manifest.job_id] = manifest
            self.history_tree.insert(
                "", "end", iid=manifest.job_id,
                values=(title or "匯入故事", manifest.state.value, created, output),
            )

    def _history_selected(self, _event=None) -> None:
        job_id = self._selected_job_id()
        manifest = self._history.get(job_id or "")
        can_resume = bool(
            manifest
            and getattr(manifest, "state", None) is not JobState.COMPLETED
        )
        self.resume_button.configure(state="normal" if can_resume else "disabled")
        if manifest:
            output = getattr(manifest, "output_path", None)
            if output and Path(output).is_file():
                self.history_status_var.set(f"可離線播放：{output}")
            else:
                self.history_status_var.set(f"工作狀態：{manifest.state.value}；目前沒有已驗證的輸出 MP3。")

    def _selected_job_id(self) -> str | None:
        selection = self.history_tree.selection()
        return selection[0] if selection else None

    def _selected_manifest(self):
        job_id = self._selected_job_id()
        return self._history.get(job_id or "")

    def _open_output_folder(self) -> None:
        manifest = self._selected_manifest()
        output = Path(manifest.output_path) if manifest and manifest.output_path else None
        folder = output.parent if output and output.is_file() else self.runner.jobs.job_dir(manifest.job_id) if manifest else None
        if folder is None or not folder.is_dir():
            self.history_status_var.set("找不到此工作的輸出資料夾。")
            return
        try:
            os.startfile(str(folder))
        except (OSError, AttributeError):
            self.history_status_var.set("無法開啟資料夾；請確認 Windows 檔案總管可用。")

    def _play_selected(self) -> None:
        manifest = self._selected_manifest()
        output = Path(manifest.output_path) if manifest and manifest.output_path else None
        if output is None or not output.is_file():
            self.history_status_var.set("此工作沒有可播放的 MP3。")
            return
        try:
            os.startfile(str(output))
        except (OSError, AttributeError):
            self.history_status_var.set("無法開啟 MP3；請確認 Windows 預設播放器可用。")

    def _open_settings(self) -> None:
        SettingsDialog(self.root, self.paths, self.settings, self.credentials, self._settings_saved)

    def _settings_saved(self, settings: AppSettings) -> None:
        self.settings = settings
        # Settings UI cannot select a live provider. The job runner remains offline.
        self.runner.settings = settings

    def _assert_ui_thread(self) -> None:
        if threading.get_ident() != self._ui_thread_id:
            raise RuntimeError("Tk widgets may only be updated from the main thread")

    def _close(self) -> None:
        if self._closing or self._close_requested:
            return
        if self._worker is not None and self._worker.is_alive():
            self._close_requested = True
            if self._cancel_event is not None:
                self._cancel_event.set()
            self.status_var.set("已收到關閉要求；目前音訊處理會在安全完成後關閉視窗。")
            self.cancel_button.configure(state="disabled")
            return
        self._destroy_root()

    def _destroy_root(self) -> None:
        self._closing = True
        self.root.destroy()


def launch() -> None:
    root = Tk()
    MainWindow(root)
    root.mainloop()
