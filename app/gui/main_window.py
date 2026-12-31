"""Responsive Traditional Chinese UI for DreamStory creation, history, and settings."""

from __future__ import annotations

import hashlib
import os
import queue
import shutil
import stat
import threading
from dataclasses import replace
from pathlib import Path
from tkinter import BooleanVar, StringVar, Text, Tk, filedialog, messagebox, simpledialog, ttk
from urllib.parse import urlsplit

from app.config.paths import DreamStoryPaths
from app.config.settings import AppSettings, load_settings, save_settings
from app.core.manifest import read_manifest
from app.gui.job_runner import JobOutcome, JobRunner
from app.gui.settings_dialog import SettingsDialog
from app.gui.pronunciation_review_dialog import PronunciationReviewDialog
from app.models import (
    IdiomResearch,
    JobManifest,
    JobRequest,
    JobState,
    LLMDiagnostics,
    NarrativeStyle,
    ProcessingMode,
    ResearchVerificationStatus,
    ReviewStatus,
    SourceType,
    StoryKind,
)
from app.security.azure_speech_credentials import AzureSpeechCredentialResolver, resolve_azure_region
from app.security.gemini_credentials import GeminiCredentialResolver
from app.llm.adapter import RemoteAuthorization
from app.tts.duration import (
    NEW_WORK_PACING_POLICY,
    PacingPolicy,
    count_speech_chars,
    duration_gap,
    effective_rate_for_provider,
    pacing_policy_for_prompt_version,
)
from app.imports.text_source import read_txt
from app.story.planning import max_remote_llm_calls, remote_call_breakdown, sentence_prosody_applies
from app.story.prosody import DRAGON_VOICE_WARNING, is_dragon_voice
from app.story.storyboard import storyboard_is_current, storyboard_to_markdown
from app.story.validation import StoryValidationError, validate_topic
from app.tts.providers import GEMINI_VOICES, is_azure_voice_id


_ERROR_MESSAGES = {
    "TOPIC_REQUIRED": "請輸入 1 到 100 個字的故事主題。",
    "TOPIC_TOO_LONG": "故事主題最多 100 個字。",
    "TOPIC_INVALID": "故事主題格式不正確。",
    "INVALID_LLM_OUTPUT": "故事回應格式驗證失敗；可檢查工作診斷後重試。",
    "STORY_QUALITY_REJECTED": "故事未通過內容檢查；請修改主題後重試。",
    "LLM_RETRIES_EXHAUSTED": "故事產生重試已用完；原始匯入文字仍保留。",
    "AUTH_FAILED": "LLM 驗證失敗；請確認已儲存的環境變數 Key。",
    "ACCESS_DENIED": "LLM 服務拒絕此請求；請檢查服務權限與設定。",
    "RATE_LIMITED": "LLM 服務回報速率限制；目前離線 Mock 流程不會重試遠端服務。",
    "QUOTA_EXHAUSTED": "LLM 服務回報額度不足；NT$0 政策禁止繼續請求。",
    "UNKNOWN_LIMIT": "無法核實 LLM 費用或額度；NT$0 政策禁止繼續請求。",
    "COST_POLICY_BLOCKED": "LLM 請求不符合 NT$0 費用政策；工作已停止。",
    "NETWORK_ERROR": "LLM 網路請求失敗；不會自動改連其他服務。",
    "TIMEOUT": "LLM 請求逾時；不會自動改連其他服務。",
    "CONNECT_TIMEOUT": "LLM 連線／Socket 階段逾時；請檢查網路與服務可用性。",
    "REQUEST_TIMEOUT": "LLM 整體請求超過時限；可確認模型服務狀態後再決定是否重試。",
    "TLS_ERROR": "LLM TLS 憑證或交握失敗；請檢查系統時間、網路與憑證環境。",
    "MODEL_UNSUPPORTED": "目前供應商不支援所選模型；請確認模型 ID。",
    "CONTENT_REJECTED": "供應商拒絕或過濾了這次內容；系統未保存供應商原始訊息。",
    "PROVIDER_SERVER_ERROR": "LLM 供應商回報伺服器錯誤；是否重試依既有有限重試政策處理。",
    "API_ERROR": "LLM 請求失敗；錯誤細節已隱藏以保護憑證。",
    "AUDIO_TOOL_MISSING": "找不到 FFmpeg 或 ffprobe；請安裝並加入 PATH 後重試。",
    "AUDIO_OUTPUT_INVALID": "音訊輸出未通過檢查（格式、聲道、取樣率、位元率或時長不符）；未發布不完整 MP3，詳細數據請見下方說明。",
    "AUDIO_PROCESS_TIMEOUT": "音訊處理逾時；可從歷史工作重試。",
    "AUDIO_PROCESSING_FAILED": "音訊處理失敗（FFmpeg/ffprobe 執行錯誤）；可從歷史工作重試，錯誤細節請見下方說明。",
    "TTS_TIMEOUT": "片段音訊處理逾時；已完成片段會保留。",
    "TTS_QUOTA_ERROR": "語音服務回報額度限制；工作已停止。",
    "TTS_AUTH_ERROR": "語音服務（Azure Speech／Gemini）認證失敗或替代輸入已取消；工作已停止。",
    "TTS_PROVIDER_DISABLED": "目前的 TTS provider 無法使用；請檢查設定。",
    "TTS_UNAVAILABLE": "語音服務（Azure Speech／Gemini）連線或伺服器暫時無法使用；詳細欄位會區分網路錯誤（network error）與伺服器錯誤（server error / HTTP 狀態碼），可稍後重按「產生語音」。",
    "TTS_INVALID_REQUEST": "語音服務（Azure Speech／Gemini）拒絕了這次語音請求；請檢查聲線與文字後重試，詳細欄位含 HTTP 狀態碼。",
    "TTS_UNSUPPORTED": "目前的 TTS provider 不支援這項功能；工作已停止，未送出請求。詳細欄位會說明原因與替代做法。",
    "TTS_PROCESS_FAILED": "語音合成處理失敗；可從歷史工作重試，錯誤細節請見下方說明。",
    "TTS_OUTPUT_INVALID": "片段音訊格式無效；已完成片段會保留。",
    "SOURCE_READ_FAILED": "無法讀取 TXT；請確認檔案為 UTF-8 或 UTF-8 BOM。",
    "CANCELLED": "工作已取消；已完成片段已保留，可從歷史工作繼續。",
    "RIGHTS_CONFIRMATION_REQUIRED": "請先確認對匯入故事文字具有適當使用權。",
    "REQUEST_INVALID": "工作設定不完整；請檢查時長、聲線與語速。",
    "IDIOM_RESEARCH_FAILED": "成語查證未完成；目前沒有產生任何故事內容，請檢查設定後再試。",
    "IDIOM_RESEARCH_INVALID": "成語查證資料格式不完整；系統已停止，未產生故事內容。",
    "IDIOM_RESEARCH_MISMATCH": "查證結果與輸入的成語不一致；請確認成語後重新產生。",
    "STORYBOARD_INVALID": "分鏡與目前故事內容不一致；請先儲存故事，再重新產生分鏡。",
}


def _window_pacing_policy(window: object) -> PacingPolicy:
    """Return the window's pacing policy, defaulting to the new-work baseline.

    Core logic: the advisory estimate helpers are also exercised through light
    duck-typed doubles that only supply the Tk variables they need, so a missing
    resolver falls back to the new-work policy instead of disabling the estimate.
    Key risk: this fallback is advisory text only; it never gates output.
    """
    resolver = getattr(window, "_current_pacing_policy", None)
    return resolver() if callable(resolver) else NEW_WORK_PACING_POLICY


class MainWindow:
    """Keep all slow work in a worker and apply queue events on the Tk thread."""

    _STORY_OPTION_LABELS = {
        (StoryKind.ORIGINAL, NarrativeStyle.BEDTIME): "原創睡前故事",
        (StoryKind.IDIOM, NarrativeStyle.STANDARD): "成語典故故事",
        (StoryKind.IDIOM, NarrativeStyle.BEDTIME): "成語睡前故事",
    }
    _STORY_OPTION_TREE_LABELS = {
        (StoryKind.ORIGINAL, NarrativeStyle.BEDTIME): "原創睡前",
        (StoryKind.IDIOM, NarrativeStyle.STANDARD): "成語",
        (StoryKind.IDIOM, NarrativeStyle.BEDTIME): "成語睡前",
    }
    _RESEARCH_LABELS = {
        ResearchVerificationStatus.VERIFIED: "已查證",
        ResearchVerificationStatus.PARTIAL: "部分查證",
        ResearchVerificationStatus.UNVERIFIED: "未查證",
    }
    # History rows show a human state label, not the raw enum name.
    _HISTORY_STATE_LABELS = {
        JobState.CREATED: "已建立",
        JobState.GENERATING: "產生中",
        JobState.VALIDATING: "檢查中",
        JobState.DRAFT_READY: "草稿就緒",
        JobState.SEGMENTING: "切段中",
        JobState.SYNTHESIZING: "配音中",
        JobState.POSTPROCESSING: "後製中",
        JobState.VERIFYING: "驗證中",
        JobState.COMPLETED: "已完成",
        JobState.FAILED: "失敗",
        JobState.CANCEL_REQUESTED: "取消中",
        JobState.CANCELLED: "已取消",
    }

    def __init__(
        self,
        root: Tk | None = None,
        *,
        paths: DreamStoryPaths | None = None,
        settings: AppSettings | None = None,
        runner: JobRunner | None = None,
    ) -> None:
        self.root = root or Tk()
        self.paths = paths or DreamStoryPaths.from_environment()
        self.settings = settings or load_settings(self.paths.settings_file)
        self.azure_credentials = AzureSpeechCredentialResolver(
            environment_variable_name=self.settings.tts.api_key_env_var
        )
        self.gemini_credentials = GeminiCredentialResolver(
            environment_variable_name=self.settings.tts.gemini_api_key_env_var
        )
        self.runner = runner or JobRunner(self.paths, self.settings)
        self._events: queue.Queue[tuple[str, object]] = queue.Queue()
        self._cancel_event: threading.Event | None = None
        self._worker: threading.Thread | None = None
        self._ui_thread_id = threading.get_ident()
        self._close_requested = False
        self._closing = False
        self._source_file: Path | None = None
        self._active_job_id: str | None = None
        self._active_action: str | None = None
        self._current_draft_job_id: str | None = None
        self._current_pronunciation_job_id: str | None = None
        self._draft_dirty = False
        # User-typed paste text has no job to persist into; guard it
        # explicitly so switching source/history never drops it silently.
        self._paste_dirty = False
        self._applied_source = "主題生成"
        # (text, job_id, dirty) snapshot taken when generation starts and
        # the editor is cleared; restored if generation fails/cancels.
        self._pre_generation_backup: tuple[str, str | None, bool] | None = None
        self._suppress_draft_change = False
        self._draft_save_after_id: str | None = None
        self._applied_story_kind: StoryKind = StoryKind.ORIGINAL
        self._applied_narrative_style: NarrativeStyle = NarrativeStyle.BEDTIME
        self._storyboard_markdown: str | None = None
        self._storyboard_job_id: str | None = None
        self._storyboard_stale_job_id: str | None = None
        self._history: dict[str, object] = {}
        self._pronunciation_dialog: PronunciationReviewDialog | None = None
        self._pronunciation_prepare_operation = 0

        self.root.title("DreamStory｜睡前故事")
        self.root.geometry("1280x900")
        self.root.minsize(1000, 700)
        self.root.protocol("WM_DELETE_WINDOW", self._close)
        self._build_ui()
        self.refresh_history()
        self.root.after(80, self._poll_events)

    @staticmethod
    def error_message(code: str) -> str:
        """Return a safe, user-readable message without exposing exception text."""
        return _ERROR_MESSAGES.get(code, f"工作失敗（{code}）；可檢查歷史工作後重試。")

    @staticmethod
    def _bind_wraplength(label) -> None:
        """Wrap a label to its actual column width, never a fixed guess.

        Fixed wraplengths wider than the column silently clipped the
        right-hand warnings/status at 1280x900 and worse at minimum size.
        The label must be gridded sticky="ew" so its width is the column's.
        """
        def _resize(event, _label=label):
            width = max(160, event.width - 4)
            try:
                if abs(int(_label.cget("wraplength")) - width) > 2:
                    _label.configure(wraplength=width)
            except Exception:
                pass
        label.bind("<Configure>", _resize)

    def _build_ui(self) -> None:
        """Single-page layout: settings + history on the left, editor right.

        Everything lives on one page (no Notebook tabs) so the workflow --
        set up, generate, edit, synthesize, pick from history -- never needs
        a tab switch.  Both columns stretch with the window; the editor and
        the history tree absorb the extra space.
        """
        self.root.columnconfigure(0, weight=1)
        self.root.rowconfigure(0, weight=1)
        main = ttk.Frame(self.root, padding=12)
        main.grid(row=0, column=0, sticky="nsew")
        main.columnconfigure(0, weight=2, minsize=430)
        main.columnconfigure(1, weight=3, minsize=520)
        main.rowconfigure(0, weight=1)

        left = ttk.Frame(main)
        left.grid(row=0, column=0, sticky="nsew", padx=(0, 12))
        left.columnconfigure(0, weight=1)
        left.rowconfigure(1, weight=1)
        self._build_create_panel(left)
        self._build_history_panel(left)

        right = ttk.Frame(main)
        right.grid(row=0, column=1, sticky="nsew")
        right.columnconfigure(0, weight=1)
        right.rowconfigure(0, weight=1)
        self._build_editor_panel(right)

        self._source_changed()
        self._refresh_tts_mode_text()

    def _build_create_panel(self, parent: ttk.Frame) -> None:
        panel = ttk.LabelFrame(parent, text="建立故事", padding=10)
        panel.grid(row=0, column=0, sticky="ew", pady=(0, 12))
        panel.columnconfigure(1, weight=1)

        ttk.Label(panel, text="故事類型").grid(row=0, column=0, sticky="w", padx=(0, 6), pady=4)
        self.story_kind_var = StringVar(
            value=self._STORY_OPTION_LABELS[(StoryKind.ORIGINAL, NarrativeStyle.BEDTIME)]
        )
        self.story_kind_combo = ttk.Combobox(
            panel,
            textvariable=self.story_kind_var,
            state="readonly",
            values=tuple(self._STORY_OPTION_LABELS.values()),
            width=16,
        )
        self.story_kind_combo.grid(row=0, column=1, sticky="ew", pady=4)
        self.story_kind_combo.bind("<<ComboboxSelected>>", self._story_kind_changed)
        ttk.Label(panel, text="內容來源").grid(row=1, column=0, sticky="w", padx=(0, 6), pady=4)
        self.source_var = StringVar(value="主題生成")
        self.source_combo = ttk.Combobox(
            panel, textvariable=self.source_var, state="readonly", values=("主題生成", "貼上故事", "匯入 TXT"), width=16
        )
        self.source_combo.grid(row=1, column=1, sticky="ew", pady=4)
        self.source_combo.bind("<<ComboboxSelected>>", self._source_changed)
        self.file_button = ttk.Button(panel, text="選擇 UTF-8 TXT…", command=self._choose_txt, state="disabled")
        self.file_button.grid(row=2, column=1, sticky="e", pady=(0, 2))
        self.file_label = StringVar(value="")
        file_label_widget = ttk.Label(panel, textvariable=self.file_label, foreground="#555555", wraplength=380)
        file_label_widget.grid(row=3, column=1, sticky="ew")
        self._bind_wraplength(file_label_widget)

        options = ttk.LabelFrame(panel, text="輸出設定", padding=8)
        options.grid(row=4, column=0, columnspan=2, sticky="ew", pady=(8, 10))
        options.columnconfigure(1, weight=1)
        options.columnconfigure(3, weight=1)
        ttk.Label(options, text="時長").grid(row=0, column=0, sticky="w")
        duration_options = tuple(str(value) for value in self.settings.story.duration_options_min)
        default_duration = str(self.settings.story.duration_min)
        if default_duration not in duration_options:
            duration_options = (default_duration, *duration_options)
        self.duration_var = StringVar(value=default_duration)
        self.duration_combo = ttk.Combobox(options, textvariable=self.duration_var, state="readonly", values=duration_options, width=8)
        self.duration_combo.grid(row=0, column=1, sticky="w", padx=(4, 16))
        ttk.Label(options, text="語速").grid(row=0, column=2, sticky="w")
        rate_options = ("0.80", "0.85", "0.90", "0.95", "1.00")
        default_rate = f"{self.settings.tts.rate:.2f}"
        if default_rate not in rate_options:
            rate_options = tuple(sorted({*rate_options, default_rate}, key=float))
        self._saved_rate = default_rate
        self.rate_var = StringVar(value=default_rate)
        self.rate_combo = ttk.Combobox(options, textvariable=self.rate_var, state="readonly", values=rate_options, width=8)
        self.rate_combo.grid(row=0, column=3, sticky="w", padx=(4, 0))
        self.voice_label_var = StringVar(value="聲線")
        ttk.Label(options, textvariable=self.voice_label_var).grid(row=1, column=0, sticky="w", pady=(6, 0))
        voice_options = tuple(self.settings.tts.voice_candidates)
        default_voice = self.settings.tts.voice_id if self.settings.tts.voice_id in voice_options else (
            voice_options[0] if voice_options else "zh-TW-HsiaoChenNeural"
        )
        # Voice selection is per provider: Azure candidates and Gemini
        # prebuilt voices are separate lists, each remembered separately.
        self._saved_voice_by_provider = {
            "azure": default_voice,
            "gemini": self.settings.tts.gemini_voice_id,
            "mock": default_voice,
        }
        self._voice_refreshing = False
        # History voice context for the selected job: the manifest's
        # recorded provider/voice, plus the original voice that cannot
        # be reused under Gemini and must be shown as an explicit
        # fallback (dropdown warning + fee confirmation), never silent.
        self._history_voice_job_id: str | None = None
        self._history_recorded_provider: str | None = None
        self._history_recorded_voice: str | None = None
        self._gemini_fallback_from: str | None = None
        self.voice_var = StringVar(value=default_voice)
        self.voice_combo = ttk.Combobox(
            options, textvariable=self.voice_var, state="readonly", values=voice_options or (default_voice,), width=26
        )
        self.voice_combo.grid(row=1, column=1, columnspan=3, sticky="ew", padx=(4, 0), pady=(6, 0))
        self.voice_warning_var = StringVar(value="")
        voice_warning_label = ttk.Label(
            options, textvariable=self.voice_warning_var, wraplength=340,
            foreground="#b45309",
        )
        voice_warning_label.grid(row=2, column=1, columnspan=3, sticky="ew", padx=(4, 0))
        self._bind_wraplength(voice_warning_label)
        self.voice_var.trace_add("write", lambda *_: self._on_voice_changed())
        self._refresh_voice_options()
        self._refresh_voice_warning()
        self.duration_combo.bind("<<ComboboxSelected>>", self._refresh_duration_estimate)
        self.rate_combo.bind("<<ComboboxSelected>>", self._refresh_duration_estimate)

        self.mode_frame = ttk.LabelFrame(panel, text="既有故事處理方式", padding=8)
        self.mode_frame.grid(row=5, column=0, columnspan=2, sticky="ew", pady=(0, 8))
        self.mode_var = StringVar(value=ProcessingMode.DIRECT.value)
        ttk.Radiobutton(self.mode_frame, text="直接朗讀（不呼叫 LLM）", variable=self.mode_var, value=ProcessingMode.DIRECT.value).grid(row=0, column=0, sticky="w")
        ttk.Radiobutton(self.mode_frame, text="本機 Mock 修飾（保留原文）", variable=self.mode_var, value=ProcessingMode.POLISH.value).grid(row=1, column=0, sticky="w", pady=(4, 0))
        self.rights_var = BooleanVar(value=False)
        self.rights_check = ttk.Checkbutton(
            self.mode_frame, text="我確認對匯入文字具有適當使用權", variable=self.rights_var
        )
        self.rights_check.grid(row=2, column=0, sticky="w", pady=(6, 0))

        self.topic_frame = ttk.LabelFrame(panel, text="故事主題", padding=8)
        self.topic_frame.grid(row=6, column=0, columnspan=2, sticky="ew")
        self.topic_frame.columnconfigure(0, weight=1)
        self.topic_text = Text(self.topic_frame, height=2, wrap="word", undo=True)
        self.topic_text.grid(row=0, column=0, sticky="ew")
        self.generate_story_button = ttk.Button(
            self.topic_frame, text="生成故事文字", command=self._generate_story
        )
        self.generate_story_button.grid(row=1, column=0, sticky="e", pady=(6, 0))

    def _build_editor_panel(self, parent: ttk.Frame) -> None:
        text_frame = ttk.LabelFrame(parent, text="故事文字（可編輯）", padding=8)
        text_frame.grid(row=0, column=0, sticky="nsew", pady=(0, 8))
        text_frame.columnconfigure(0, weight=1)
        text_frame.rowconfigure(0, weight=1)
        self.input_text = Text(text_frame, height=14, wrap="word", undo=True)
        self.input_text.grid(row=0, column=0, sticky="nsew")
        self.input_text.bind("<<Modified>>", self._draft_text_changed)
        scrollbar = ttk.Scrollbar(text_frame, orient="vertical", command=self.input_text.yview)
        scrollbar.grid(row=0, column=1, sticky="ns")
        self.input_text.configure(yscrollcommand=scrollbar.set)
        self.estimate_var = StringVar(value="字數 0｜預估朗讀 0 分 0 秒")
        self.estimate_label = ttk.Label(
            text_frame, textvariable=self.estimate_var, foreground="#555555", wraplength=900
        )
        self._bind_wraplength(self.estimate_label)
        self.estimate_label.grid(row=1, column=0, columnspan=2, sticky="ew", pady=(4, 0))
        self.storyboard_status_var = StringVar(value=self._storyboard_status_text(None, None))
        self.storyboard_status_label = ttk.Label(
            text_frame, textvariable=self.storyboard_status_var, foreground="#555555", wraplength=900
        )
        self._bind_wraplength(self.storyboard_status_label)
        self.storyboard_status_label.grid(row=2, column=0, columnspan=2, sticky="ew")
        self.review_status_var = StringVar(value=self._review_status_text(None))
        self.review_status_label = ttk.Label(
            text_frame, textvariable=self.review_status_var, foreground="#555555", wraplength=900
        )
        self._bind_wraplength(self.review_status_label)
        self.review_status_label.grid(row=3, column=0, columnspan=2, sticky="ew")

        self.mock_warning = StringVar()
        mock_warning_label = ttk.Label(parent, textvariable=self.mock_warning, foreground="#8a1c1c", wraplength=600)
        mock_warning_label.grid(row=1, column=0, sticky="ew", pady=(2, 6))
        self._bind_wraplength(mock_warning_label)
        self.fee_policy_var = StringVar(value="")
        fee_policy_label = ttk.Label(
            parent, textvariable=self.fee_policy_var, foreground="#8a1c1c", wraplength=600
        )
        fee_policy_label.grid(row=2, column=0, sticky="ew", pady=(0, 8))
        self._bind_wraplength(fee_policy_label)

        controls = ttk.Frame(parent)
        controls.grid(row=3, column=0, sticky="ew")
        controls.columnconfigure(4, weight=1)
        self.status_var = StringVar(value="已就緒。請輸入主題生成故事草稿，再編輯並產生語音。")
        self.status_label = ttk.Label(controls, textvariable=self.status_var, wraplength=600)
        self.status_label.grid(row=0, column=0, columnspan=5, sticky="ew", pady=(0, 8))
        self._bind_wraplength(self.status_label)
        self.progress = ttk.Progressbar(controls, mode="determinate", maximum=100)
        self.progress.grid(row=1, column=0, columnspan=5, sticky="ew", pady=(0, 8))
        self.save_draft_button = ttk.Button(controls, text="儲存草稿", command=self._save_current_draft, state="disabled")
        self.save_draft_button.grid(row=2, column=0, sticky="w")
        self.pronunciation_button = ttk.Button(
            controls, text="AI 檢查多音字", command=self._open_pronunciation_before
        )
        self.pronunciation_button.grid(row=2, column=1, sticky="w", padx=(8, 0))
        self.start_button = ttk.Button(controls, text="產生語音", command=self._start_new, state="disabled")
        self.start_button.grid(row=2, column=2, sticky="w", padx=(8, 0))
        self.cancel_button = ttk.Button(controls, text="取消", command=self._cancel, state="disabled")
        self.cancel_button.grid(row=2, column=3, sticky="w", padx=(8, 0))
        self.storyboard_button = ttk.Button(
            controls, text="產生分鏡", command=self._generate_storyboard, state="disabled"
        )
        self.storyboard_button.grid(row=3, column=0, sticky="w", pady=(8, 0))
        self.export_storyboard_button = ttk.Button(
            controls, text="匯出分鏡…", command=self._export_storyboard, state="disabled"
        )
        self.export_storyboard_button.grid(row=3, column=1, sticky="w", padx=(8, 0), pady=(8, 0))
        ttk.Button(controls, text="設定…", command=self._open_settings).grid(
            row=3, column=4, sticky="e", pady=(8, 0)
        )

    def _build_history_panel(self, parent: ttk.Frame) -> None:
        panel = ttk.LabelFrame(parent, text="工作歷史", padding=10)
        panel.grid(row=1, column=0, sticky="nsew")
        panel.columnconfigure(0, weight=1)
        panel.rowconfigure(0, weight=1)
        # show="tree headings": the #0 tree column carries the title
        # plus the expand/collapse arrow and child indentation.
        # The old show="headings" hid that column, so revision
        # children were inserted under parents but completely
        # invisible (no arrow to expand, no indent to read).
        columns = ("kind", "state", "created", "output")
        self.history_tree = ttk.Treeview(
            panel, columns=columns, show="tree headings", selectmode="browse"
        )
        self.history_tree.heading("#0", text="標題（▶ 可展開修正版）", anchor="w")
        self.history_tree.column("#0", width=200, minwidth=140, stretch=True, anchor="w")
        for column, label, width, stretch in (
            ("kind", "類型", 64, False),
            ("state", "狀態", 76, False),
            ("created", "建立時間", 132, False),
            ("output", "輸出檔案", 180, False),
        ):
            self.history_tree.heading(column, text=label)
            self.history_tree.column(column, width=width, minwidth=width, stretch=stretch, anchor="w")
        # Revision children read as subordinate at a glance.
        self.history_tree.tag_configure("revision", foreground="#555555")
        self.history_tree.tag_configure("failed", foreground="#b91c1c")
        self.history_tree.grid(row=0, column=0, sticky="nsew")
        scroll = ttk.Scrollbar(panel, orient="vertical", command=self.history_tree.yview)
        scroll.grid(row=0, column=1, sticky="ns")
        hscroll = ttk.Scrollbar(panel, orient="horizontal", command=self.history_tree.xview)
        hscroll.grid(row=1, column=0, sticky="ew")
        self.history_tree.configure(yscrollcommand=scroll.set, xscrollcommand=hscroll.set)
        self.history_tree.bind("<<TreeviewSelect>>", self._history_selected)
        buttons = ttk.Frame(panel)
        buttons.grid(row=2, column=0, columnspan=2, sticky="ew", pady=(10, 0))
        ttk.Button(buttons, text="重新整理", command=self.refresh_history).grid(row=0, column=0, padx=(0, 8), pady=(0, 6))
        self.resume_button = ttk.Button(buttons, text="重試／恢復工作", command=self._resume_selected, state="disabled")
        self.resume_button.grid(row=0, column=1, padx=(0, 8), pady=(0, 6))
        ttk.Button(buttons, text="播放 MP3", command=self._play_selected).grid(row=0, column=2, pady=(0, 6))
        ttk.Button(buttons, text="開啟工作資料夾", command=self._open_work_folder).grid(row=1, column=0, padx=(0, 8), pady=(0, 6))
        ttk.Button(buttons, text="開啟輸出資料夾", command=self._open_output_folder).grid(row=1, column=1, padx=(0, 8), pady=(0, 6))
        ttk.Button(buttons, text="刪除工作", command=self._delete_selected).grid(row=1, column=2, pady=(0, 6))
        self.pronunciation_history_button = ttk.Button(
            buttons, text="校正發音／建立修正版", command=self._open_pronunciation_after, state="disabled"
        )
        self.pronunciation_history_button.grid(row=2, column=0, columnspan=3, sticky="w")
        self.new_version_button = ttk.Button(
            buttons, text="建立新版本（載入文字重產）", command=self._new_version_selected, state="disabled"
        )
        self.new_version_button.grid(row=3, column=0, columnspan=3, sticky="w", pady=(6, 0))
        self.history_status_var = StringVar(value="")
        history_status_label = ttk.Label(panel, textvariable=self.history_status_var, wraplength=400)
        history_status_label.grid(row=4, column=0, columnspan=2, sticky="ew", pady=(8, 0))
        self._bind_wraplength(history_status_label)

    def _confirm_discard_paste(self) -> bool:
        """True when no user-typed paste text would be lost, or user agrees."""
        if not getattr(self, "_paste_dirty", False):
            return True
        if not self.input_text.get("1.0", "end-1c").strip():
            self._paste_dirty = False
            return True
        if messagebox.askyesno(
            "捨棄尚未儲存的貼上文字",
            "目前貼上的文字尚未建立工作，切換後將被捨棄。\n仍要捨棄嗎？",
            parent=self.root,
            default="no",
        ):
            self._paste_dirty = False
            return True
        return False

    def _source_changed(self, _event=None) -> None:
        source = self.source_var.get()
        imported = source in {"貼上故事", "匯入 TXT"}
        is_txt = source == "匯入 TXT"
        if (
            getattr(self, "_applied_source", "主題生成") == "貼上故事"
            and source != "貼上故事"
            and not self._confirm_discard_paste()
        ):
            self.source_var.set("貼上故事")
            return
        if self._current_draft_job_id and self._draft_dirty:
            if not self._persist_draft(
                self._current_draft_job_id,
                self.input_text.get("1.0", "end-1c"),
                allow_discard_completed=True,
            ):
                self.source_var.set("主題生成")
                return
        if imported and self._selected_story_kind() is not StoryKind.ORIGINAL:
            self.story_kind_var.set(self._STORY_OPTION_LABELS[(StoryKind.ORIGINAL, NarrativeStyle.BEDTIME)])
            self._applied_story_kind = StoryKind.ORIGINAL
            self._applied_narrative_style = NarrativeStyle.BEDTIME
        self.story_kind_combo.configure(state="disabled" if imported else "readonly")
        if source == "主題生成":
            self.topic_frame.grid()
            self._apply_story_kind_ui(announce=False)
            self.input_text.configure(state="normal")
            self._set_story_editor_text("")
            self._current_draft_job_id = None
            self._draft_dirty = False
            self.save_draft_button.configure(state="disabled")
            self.start_button.configure(text="產生語音", state="disabled")
            self.generate_story_button.configure(state="normal")
        else:
            self.topic_frame.grid_remove()
            self._current_draft_job_id = None
            self._draft_dirty = False
            self.save_draft_button.configure(state="disabled")
            self.generate_story_button.configure(state="disabled")
            self.start_button.configure(text="開始工作", state="normal")
        self.rights_var.set(False)
        self.file_button.configure(state="normal" if is_txt else "disabled")
        self.mode_frame.grid() if imported else self.mode_frame.grid_remove()
        self.rights_check.configure(state="normal" if imported else "disabled")
        if is_txt:
            # Never carry the previous mode's text into TXT mode: the
            # editor stays empty (disabled) until a file is chosen.
            self._source_file = None
            self.file_label.set("尚未選擇 TXT 檔案")
            self._set_story_editor_text("", editable=False)
        else:
            self._source_file = None
            self.file_label.set("")
            self.input_text.configure(state="normal")
            if imported:
                self._set_story_editor_text("")
        self._applied_source = source
        self._clear_history_voice_context()
        self._refresh_tts_mode_text()
        self._refresh_duration_estimate()
        self._refresh_idiom_labels()

    def _story_kind_changed(self, _event=None) -> None:
        """Switch story policy without silently discarding an unsaved draft."""
        if self.source_var.get() != "主題生成":
            self.story_kind_var.set(self._STORY_OPTION_LABELS[(StoryKind.ORIGINAL, NarrativeStyle.BEDTIME)])
            return
        if self._current_draft_job_id and self._draft_dirty:
            if not self._persist_draft(
                self._current_draft_job_id,
                self.input_text.get("1.0", "end-1c"),
                allow_discard_completed=True,
            ):
                self.story_kind_var.set(
                    self._STORY_OPTION_LABELS[(self._applied_story_kind, self._applied_narrative_style)]
                )
                return
        self._apply_story_kind_ui()

    def _apply_story_kind_ui(self, *, announce: bool = True) -> None:
        """Reflect the selected story kind in the topic frame and guidance text."""
        kind = self._selected_story_kind()
        style = self._selected_narrative_style()
        self._applied_story_kind = kind
        self._applied_narrative_style = style
        if kind is StoryKind.IDIOM:
            self.topic_frame.configure(text="成語典故")
            if announce:
                if style is NarrativeStyle.BEDTIME:
                    self.status_var.set("請輸入成語；系統會先整理研究資料，再以睡前節奏產生草稿。")
                else:
                    self.status_var.set("請輸入成語（例如「守株待兔」）後產生草稿。")
        else:
            self.topic_frame.configure(text="故事主題")
            if announce:
                self.status_var.set("已就緒。請輸入主題生成故事草稿，再編輯並產生語音。")
        self.generate_story_button.configure(text="生成故事文字")
        self._refresh_idiom_labels()

    def _selected_story_kind(self) -> StoryKind:
        """Map the read-only combobox value onto the shared story-kind contract."""
        return self._selected_story_option()[0]

    def _selected_story_option(self) -> tuple[StoryKind, NarrativeStyle]:
        """Resolve one of the three visible choices to its independent contracts."""
        for option, label in self._STORY_OPTION_LABELS.items():
            if self.story_kind_var.get() == label:
                return option
        return StoryKind.ORIGINAL, NarrativeStyle.BEDTIME

    def _selected_narrative_style(self) -> NarrativeStyle:
        return self._selected_story_option()[1]

    @classmethod
    def _story_option_label(
        cls,
        kind: StoryKind | str | None,
        style: NarrativeStyle | str | None = None,
    ) -> str:
        """Format a persisted kind/style pair, with legacy style defaults."""
        selected_kind = StoryKind(kind or StoryKind.ORIGINAL)
        selected_style = NarrativeStyle(style) if style is not None else (
            NarrativeStyle.BEDTIME if selected_kind is StoryKind.ORIGINAL else NarrativeStyle.STANDARD
        )
        return cls._STORY_OPTION_LABELS.get(
            (selected_kind, selected_style),
            cls._STORY_OPTION_LABELS[(StoryKind.ORIGINAL, NarrativeStyle.BEDTIME)],
        )

    @classmethod
    def _story_option_tree_label(
        cls,
        kind: StoryKind | str | None,
        style: NarrativeStyle | str | None = None,
    ) -> str:
        selected_kind = StoryKind(kind or StoryKind.ORIGINAL)
        selected_style = NarrativeStyle(style) if style is not None else (
            NarrativeStyle.BEDTIME if selected_kind is StoryKind.ORIGINAL else NarrativeStyle.STANDARD
        )
        return cls._STORY_OPTION_TREE_LABELS.get(
            (selected_kind, selected_style),
            cls._STORY_OPTION_TREE_LABELS[(StoryKind.ORIGINAL, NarrativeStyle.BEDTIME)],
        )

    @classmethod
    def _research_label(cls, research: IdiomResearch | None) -> str:
        if research is None:
            return cls._RESEARCH_LABELS[ResearchVerificationStatus.UNVERIFIED]
        try:
            status = ResearchVerificationStatus(research.verification_status)
        except ValueError:
            status = ResearchVerificationStatus.UNVERIFIED
        return cls._RESEARCH_LABELS[status]

    @classmethod
    def _storyboard_status_text(cls, story, storyboard, text_format_version: int = 1) -> str:
        """Format the storyboard label without needing any Tk widget."""
        if storyboard is None:
            return "分鏡：尚未產生"
        if story is None or not storyboard_is_current(story, storyboard, text_format_version):
            return "分鏡：故事已修改，需重新產生"
        return f"分鏡：已產生（{len(storyboard.shots)} 場景）"

    @classmethod
    def _review_status_text(cls, manifest: JobManifest | None, *, story_kind: StoryKind | None = None) -> str:
        """Format the review label for every generated mode.

        Legacy original jobs without a saved review keep the historical
        not-applicable text; new original drafts show their structure-review
        status, and idiom jobs additionally show the research label.
        """
        kind = manifest.request.story_kind if manifest is not None else (story_kind or StoryKind.ORIGINAL)
        if manifest is None:
            if kind is not StoryKind.IDIOM:
                return "審查狀態：不適用（原創睡前故事）"
            return "審查狀態：尚未產生。"
        if kind is not StoryKind.IDIOM and manifest.review_status is None:
            return "審查狀態：不適用（原創睡前故事）"
        status = manifest.review_status or ReviewStatus.UNVERIFIED
        text = f"審查狀態：{status.value}"
        if manifest.review_reasons:
            text += f"（{manifest.review_reasons[0]}）"
        if kind is StoryKind.IDIOM:
            return f"{text}｜查證：{cls._research_label(manifest.research)}"
        return text

    def _current_manifest_for_draft(self) -> JobManifest | None:
        job_id = self._current_draft_job_id
        return self._manifest_for_job(job_id) if job_id else None

    def _manifest_for_job(self, job_id: str) -> JobManifest | None:
        """Read the persisted manifest first so labels never lag behind a save."""
        try:
            manifest = self.runner.jobs.load(job_id)
        except (OSError, ValueError, TypeError):
            return self._history.get(job_id)
        self._history[job_id] = manifest
        return manifest

    def _refresh_idiom_labels(self, manifest: JobManifest | None = None) -> None:
        """Keep the storyboard/review labels and buttons aligned with the saved job."""
        if manifest is None:
            manifest = self._current_manifest_for_draft()
        kind = manifest.request.story_kind if manifest is not None else self._selected_story_kind()
        story = manifest.story if manifest is not None else None
        storyboard = manifest.storyboard if manifest is not None else None
        current = (
            storyboard
            if story is not None and storyboard is not None and storyboard_is_current(story, storyboard, manifest.text_format_version)
            else None
        )
        if current is not None:
            self._storyboard_stale_job_id = None
        # update_draft drops the stored board, so the only way to explain why a
        # previously generated board disappeared is the flag set at save time.
        stale = bool(
            manifest is not None
            and current is None
            and self._storyboard_stale_job_id == manifest.job_id
        )
        self.storyboard_status_var.set(
            "分鏡：故事已修改，需重新產生" if stale else self._storyboard_status_text(story, storyboard, manifest.text_format_version if manifest is not None else 1)
        )
        self.review_status_var.set(self._review_status_text(manifest, story_kind=kind))
        idiom_draft = bool(kind is StoryKind.IDIOM and story is not None)
        can_export = bool(idiom_draft and current is not None)
        idle = not (self._worker and self._worker.is_alive())
        self.storyboard_button.configure(state="normal" if idiom_draft and idle else "disabled")
        self.export_storyboard_button.configure(state="normal" if can_export else "disabled")

    def _generate_storyboard(self) -> None:
        """Build the deterministic storyboard for the saved draft and remember its Markdown."""
        job_id = self._current_draft_job_id
        if not job_id:
            self.status_var.set("請先產生並儲存故事草稿，再產生分鏡。")
            return
        if self._draft_dirty and not self._persist_draft(job_id, self.input_text.get("1.0", "end-1c")):
            return
        try:
            storyboard = self.runner.generate_storyboard(job_id)
            manifest = self.runner.jobs.load(job_id)
        except OSError:
            self.history_status_var.set("分鏡產生失敗；無法寫入工作資料夾，請確認磁碟與權限。")
            return
        except (ValueError, TypeError) as exc:
            code = getattr(exc, "code", None)
            if isinstance(code, str) and code:
                self._show_error(code)
            else:
                self.status_var.set("請先儲存故事草稿，再產生與目前內容相符的分鏡。")
            return
        title = manifest.story.title if manifest.story is not None else ""
        self._storyboard_markdown = storyboard_to_markdown(storyboard, title=title)
        self._storyboard_job_id = job_id
        self._storyboard_stale_job_id = None
        self._history[job_id] = manifest
        self.history_status_var.set(
            f"分鏡 {len(storyboard.shots)} 個場景（版本 {storyboard.story_sha256[:8]}）"
        )
        self._refresh_idiom_labels()

    def _export_storyboard(self) -> None:
        job_id = self._storyboard_job_id or self._current_draft_job_id
        if not job_id:
            self.status_var.set("目前沒有可匯出的分鏡。")
            return
        chosen = filedialog.asksaveasfilename(
            parent=self.root,
            title="匯出分鏡",
            defaultextension=".md",
            initialfile="storyboard.md",
            filetypes=(("Markdown", "*.md"), ("文字檔", "*.txt"), ("所有檔案", "*.*")),
        )
        if not chosen:
            return
        try:
            path = self.runner.export_storyboard_markdown(job_id, chosen)
        except OSError:
            self.history_status_var.set("分鏡匯出失敗；請確認目標資料夾可寫入且檔案未被鎖定。")
            return
        except (ValueError, TypeError) as exc:
            code = getattr(exc, "code", None)
            if isinstance(code, str) and code:
                self._show_error(code)
            else:
                self.history_status_var.set("沒有與目前故事相符的分鏡可匯出；請先產生分鏡。")
            return
        self.history_status_var.set(f"分鏡已匯出：{path}")

    def _refresh_editor_state(self) -> None:
        """Single source of truth for editor editability.

        The editor is locked only while a worker is running or when the
        source is an imported TXT file (read-only by design).  Every other
        state -- freshly generated draft, completed work, history-loaded
        draft -- must leave the text editable immediately.
        """
        editor = getattr(self, "input_text", None)
        if editor is None:
            return
        running = bool(self._worker and self._worker.is_alive())
        read_only_source = self.source_var.get() == "匯入 TXT"
        editor.configure(state="disabled" if running or read_only_source else "normal")

    def _set_story_editor_text(
        self, text: str, *, editable: bool = True, focus: bool = False
    ) -> None:
        self._suppress_draft_change = True
        try:
            self.input_text.configure(state="normal")
            self.input_text.delete("1.0", "end")
            if text:
                self.input_text.insert("1.0", text)
            self.input_text.edit_modified(False)
            if not editable:
                self.input_text.configure(state="disabled")
        finally:
            self._suppress_draft_change = False
        # Programmatic loads are the new baseline, not unsaved typing.
        self._paste_dirty = False
        self._refresh_duration_estimate()
        if focus and editable:
            # Land the caret in the editor so the user can type at once
            # after generation instead of hunting for focus.
            try:
                self.input_text.mark_set("insert", "1.0")
                self.input_text.see("1.0")
                self.input_text.focus_set()
            except Exception:
                pass

    def _draft_text_changed(self, _event=None) -> None:
        try:
            modified = self.input_text.edit_modified()
            self.input_text.edit_modified(False)
        except Exception:
            return
        if not modified or self._suppress_draft_change:
            return
        self._refresh_duration_estimate()
        if self.source_var.get() == "貼上故事":
            self._paste_dirty = True
            return
        if self.source_var.get() != "主題生成":
            return
        if not self._current_draft_job_id:
            return
        self._draft_dirty = True
        manifest = self._history.get(self._current_draft_job_id or "")
        completed = manifest is not None and manifest.state is JobState.COMPLETED
        self.save_draft_button.configure(state="disabled" if completed else "normal")
        if completed:
            self.status_var.set("已編輯完成版文字；按「產生語音」會建立新版本，原版保留。")

    @staticmethod
    def _format_mmss(seconds: float) -> str:
        minutes, rest = divmod(int(round(seconds)), 60)
        return f"{minutes} 分 {rest} 秒"

    def _current_pacing_policy(self) -> PacingPolicy:
        """Resolve the one pacing policy that applies to the displayed work.

        Core logic: a loaded draft keeps the baseline recorded in its manifest
        ``prompt_version`` (so a saved v1/v2 or legacy idiom draft still reports
        180), while anything else uses the new-work default. This keeps the GUI
        estimate and the generation target on the same baseline.
        Key risk: showing a 250 estimate for legacy 180 work would misreport the
        length of a draft whose text was generated to a different target.
        """
        job_id = self._current_draft_job_id
        if not job_id:
            return NEW_WORK_PACING_POLICY
        # The live estimate runs on every keystroke, so prefer the manifest that
        # is already in memory and only fall back to one disk read.
        manifest = self._history.get(job_id) or self._current_manifest_for_draft()
        request = getattr(manifest, "request", None)
        prompt_version = getattr(request, "prompt_version", None)
        if isinstance(prompt_version, str) and prompt_version.strip():
            kind = getattr(request, "story_kind", StoryKind.ORIGINAL)
            return pacing_policy_for_prompt_version(
                prompt_version,
                story_kind=kind.value if isinstance(kind, StoryKind) else str(kind),
            )
        return NEW_WORK_PACING_POLICY

    def _refresh_duration_estimate(self, _event=None) -> None:
        """Show live char count and estimated speech length under the story editor.

        Core logic: estimate = chars * 60 / (policy.cpm * rate) using the single
        resolved pacing policy for this work; compare against the selected
        duration with an advisory ±15% warning band.
        Key risk: estimation is advisory only and must never gate output validity.
        """
        text = self.input_text.get("1.0", "end-1c")
        chars = count_speech_chars(text)
        policy = _window_pacing_policy(self)
        if chars == 0:
            self.estimate_var.set("字數 0｜預估朗讀 0 分 0 秒")
            self.estimate_label.configure(foreground="#555555")
            return
        try:
            rate = effective_rate_for_provider(
                self.settings.tts.provider, float(self.rate_var.get())
            )
            target_sec = int(self.duration_var.get()) * 60
        except (ValueError, TypeError):
            self.estimate_var.set(f"字數 {chars}｜預估朗讀 {self._format_mmss(policy.seconds_for(text))}")
            self.estimate_label.configure(foreground="#555555")
            return
        estimate = policy.seconds_for(text, rate)
        target_min = target_sec // 60
        summary = f"字數 {chars}｜預估朗讀 {self._format_mmss(estimate)}"
        gap = duration_gap(estimate, target_sec)
        if gap is None:
            self.estimate_var.set(f"{summary}｜與參考時長 {target_min} 分鐘相符（±15%）")
            self.estimate_label.configure(foreground="#555555")
            return
        kind, gap_sec = gap
        if kind == "short":
            detail = f"比參考時長 {target_min} 分鐘短約 {round(gap_sec)} 秒（參考值，不需為湊時長補字）"
        else:
            detail = f"比參考時長 {target_min} 分鐘長約 {round(gap_sec)} 秒（參考值，不需為湊時長刪減）"
        self.estimate_var.set(f"{summary}｜{detail}")
        self.estimate_label.configure(foreground="#8a1c1c")

    def _confirm_duration_match(self, text: str) -> bool:
        """Warn when the estimate leaves the target ±15% band; the user may continue.

        Core logic: askyesno once before any job, TTS or LLM work; "no" aborts
        with nothing created and the existing draft untouched. The estimate uses
        the same resolved pacing policy as the editor label.
        Key risk: advisory only — returning True must keep the normal flow intact.
        """
        chars = count_speech_chars(text)
        if chars == 0:
            return True  # Blank input is reported by the existing required-field errors.
        try:
            rate = effective_rate_for_provider(
                self.settings.tts.provider, float(self.rate_var.get())
            )
            target_sec = int(self.duration_var.get()) * 60
        except (ValueError, TypeError):
            return True
        policy = _window_pacing_policy(self)
        estimate = policy.seconds_for(text, rate)
        gap = duration_gap(estimate, target_sec)
        if gap is None:
            return True
        kind, gap_sec = gap
        target_min = target_sec // 60
        if kind == "short":
            message = (
                f"目前文字預估朗讀 {self._format_mmss(estimate)}，比參考時長 {target_min} 分鐘短約 {round(gap_sec)} 秒。\n"
                "設定時長只是參考值，內容完整與自然收尾優先，不需為湊時長補字。\n"
                "此時長差異提醒不會阻擋有效 MP3 輸出。\n仍要繼續產生語音嗎？"
            )
        else:
            message = (
                f"目前文字預估朗讀 {self._format_mmss(estimate)}，比參考時長 {target_min} 分鐘長約 {round(gap_sec)} 秒。\n"
                "設定時長只是參考值，內容完整與自然收尾優先，不需為湊時長刪減。\n"
                "此時長差異提醒不會阻擋有效 MP3 輸出。\n仍要繼續產生語音嗎？"
            )
        return bool(messagebox.askyesno("預估朗讀時長提醒", message, parent=self.root))

    def _persist_draft(
        self, job_id: str, text: str, *, allow_discard_completed: bool = False
    ) -> bool:
        previous = self._manifest_for_job(job_id)
        if previous is not None and previous.state is JobState.COMPLETED:
            # Completed work is immutable; edited text only lives in the
            # editor until 「產生語音」turns it into a revision child.
            if allow_discard_completed and messagebox.askyesno(
                "捨棄尚未產生語音的編輯",
                "目前編輯尚未產生語音，切換後將被捨棄。\n"
                "若要保留，請選「否」並按「產生語音」建立新版本。\n仍要捨棄嗎？",
                parent=self.root,
                default="no",
            ):
                self._draft_dirty = False
                return True
            self.history_status_var.set(
                "已完成工作的編輯不會覆寫原版；按「產生語音」會建立新版本。"
            )
            return False
        had_storyboard = bool(previous is not None and previous.storyboard is not None)
        try:
            manifest = self.runner.update_draft(job_id, text)
        except (OSError, ValueError, TypeError):
            self.history_status_var.set("故事草稿儲存失敗；原有已儲存內容仍保留。")
            return False
        self._history[job_id] = manifest
        self._draft_dirty = False
        self.save_draft_button.configure(state="disabled")
        if had_storyboard and manifest.storyboard is None:
            # update_draft drops the board; remember it so the label can explain
            # "stale" rather than pretending no storyboard was ever produced.
            self._storyboard_stale_job_id = job_id
            self._storyboard_job_id = None
            self._storyboard_markdown = None
        self._refresh_idiom_labels(manifest)
        return True

    def _save_current_draft(self) -> None:
        job_id = self._current_draft_job_id
        if not job_id:
            self.status_var.set("目前沒有可儲存的故事草稿。")
            return
        manifest = self._manifest_for_job(job_id)
        if manifest is not None and manifest.state is JobState.COMPLETED:
            self.status_var.set("已完成工作不覆寫儲存；按「產生語音」會建立新版本。")
            return
        if self._persist_draft(job_id, self.input_text.get("1.0", "end-1c")):
            self.status_var.set("故事草稿已儲存至工作歷史。")

    def _generate_story(self) -> None:
        if self._worker and self._worker.is_alive():
            return
        if self.source_var.get() != "主題生成":
            return
        story_kind, narrative_style = self._selected_story_option()
        try:
            topic = validate_topic(self.topic_text.get("1.0", "end-1c"))
            request = JobRequest(
                source_type=SourceType.PROMPT,
                processing_mode=ProcessingMode.GENERATE,
                content=topic,
                duration_min=int(self.duration_var.get()),
                voice_id=self.voice_var.get(),
                rate=float(self.rate_var.get()),
                story_kind=story_kind,
                narrative_style=narrative_style,
            )
        except StoryValidationError as exc:
            self._show_error(getattr(exc, "code", "TOPIC_INVALID"))
            return
        except (ValueError, TypeError):
            self._show_error("REQUEST_INVALID")
            return
        authorization = self._prepare_llm_authorization(story_kind, narrative_style)
        if authorization is None:
            # Confirmation cancelled: leave the editor exactly as it was.
            return
        # Unsaved edits keep their existing protection: save the draft, or
        # ask before discarding edits to completed work.  Declining aborts
        # generation without clearing anything.
        backup = (
            self.input_text.get("1.0", "end-1c"),
            self._current_draft_job_id,
            self._draft_dirty,
        )
        if backup[2] and backup[1] and not self._persist_draft(
            backup[1], backup[0], allow_discard_completed=True
        ):
            return
        # Clear the editor as generation starts so completion is obvious
        # at a glance (old text lingering looks like "not done yet").
        # The backup is restored verbatim on failure/cancellation.
        self._pre_generation_backup = backup
        self._set_story_editor_text("")
        self._current_draft_job_id = None
        self._draft_dirty = False
        self._launch_job(request=request, action="generate_draft", authorization=authorization)
        self.status_var.set("故事生成中…編輯器已清空，完成後會顯示新草稿。")

    def _prepare_llm_authorization(
        self,
        story_kind: StoryKind = StoryKind.ORIGINAL,
        narrative_style: NarrativeStyle = NarrativeStyle.STANDARD,
    ) -> RemoteAuthorization | None:
        base_url = self.settings.llm.base_url.strip()
        try:
            parsed = urlsplit(base_url)
            if parsed.scheme not in {"http", "https"} or not parsed.hostname:
                raise ValueError("invalid LLM URL")
        except ValueError:
            self.status_var.set("LLM Base URL 無效；沒有送出請求。請先檢查設定。")
            return None
        host = parsed.hostname or ""
        # One snapshot for both the dialog budget and the runner: settings
        # may change while generation runs, and the authorized call count
        # must not drift with them.
        prosody_authorized = sentence_prosody_applies(
            self.settings.audio.sentence_prosody_enabled, self.settings.tts.provider
        )
        is_loopback = host.lower() in {"localhost", "127.0.0.1", "::1"}
        if not is_loopback and parsed.scheme != "https":
            self.status_var.set("遠端 LLM 必須使用 HTTPS；沒有送出請求。")
            return None
        if not is_loopback and not messagebox.askyesno(
            "確認遠端 LLM 故事生成",
            f"這次會將主題文字與生成要求送到 {host}，並使用設定的 LLM API Key。\n\n"
            f"本次操作最多送出 {max_remote_llm_calls(story_kind, narrative_style, sentence_prosody_enabled=prosody_authorized)} 次 LLM 呼叫"
            f"（{remote_call_breakdown(story_kind, narrative_style, sentence_prosody_enabled=prosody_authorized)}）；提早通過審查或命中快取時會更少。"
            "每次呼叫遇暫時性錯誤時，最多再重試 2 次。\n\n"
            "只有在你已核實此服務符合 NT$0 費用與額度政策時才繼續；費用或額度未知時請取消。\n"
            "是否繼續？",
            parent=self.root,
            default="no",
        ):
            self.status_var.set("已取消 LLM 故事生成；未送出請求。")
            return None
        return RemoteAuthorization(
            user_enabled=True,
            target_host=host,
            quota_policy_verified=True,
            estimated_cost_twd=0,
            per_story_budget_twd=0,
            sentence_prosody_authorized=prosody_authorized,
        )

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
        self._refresh_duration_estimate()

    def _start_new(self) -> None:
        if self._worker and self._worker.is_alive():
            return
        source_label = self.source_var.get()
        if source_label == "主題生成":
            if not self._confirm_duration_match(self.input_text.get("1.0", "end-1c")):
                return
            job_id = self._current_draft_job_id
            story_text = self.input_text.get("1.0", "end-1c")
            if not job_id:
                self.status_var.set("請先生成故事文字，再產生語音。")
                return
            if not story_text.strip():
                self._show_error("REQUEST_INVALID")
                return
            current = self._manifest_for_job(job_id)
            effective_provider = (
                self.settings.tts.provider
                if current is None or current.state is JobState.COMPLETED
                else (current.tts_provider or self.settings.tts.provider)
            )
            if not self._prepare_tts_operation(
                effective_provider, story_text,
                job_id=job_id, draft_text=story_text,
            ):
                return
            voice_id = self.voice_var.get()
            try:
                rate = float(self.rate_var.get())
            except (ValueError, TypeError):
                self._show_error("REQUEST_INVALID")
                return
            voice_rate_unchanged = bool(
                current
                and current.request.voice_id == voice_id
                and current.request.rate == rate
                and current.state is not JobState.COMPLETED
            )
            if self._current_pronunciation_job_id == job_id and voice_rate_unchanged:
                try:
                    prepared_text, prepared_hash = self.runner.get_pronunciation_snapshot(job_id)
                    if prepared_text == story_text and prepared_hash == hashlib.sha256(story_text.encode("utf-8")).hexdigest():
                        self._launch_job(job_id=job_id, action="synthesize_prepared")
                        return
                except (OSError, ValueError, TypeError):
                    pass
                self._current_pronunciation_job_id = None
            self._launch_job(
                job_id=job_id,
                action="synthesize_draft",
                draft_text=story_text,
                voice_id=voice_id,
                rate=rate,
            )
            return
        raw_text = self.input_text.get("1.0", "end-1c")
        try:
            duration_min = int(self.duration_var.get())
            rate = float(self.rate_var.get())
            if not self.rights_var.get():
                self._show_error("RIGHTS_CONFIRMATION_REQUIRED")
                return
            mode = ProcessingMode(self.mode_var.get())
            if source_label == "匯入 TXT":
                if self._source_file is None or not self._source_file.is_file():
                    self._show_error("SOURCE_READ_FAILED")
                    return
                # One read snapshot feeds the duration warning, the fee
                # preview, and job creation; the editor copy may be
                # stale and the file may change during confirmation.
                try:
                    raw_text = read_txt(self._source_file)
                except (OSError, ValueError):
                    self._show_error("SOURCE_READ_FAILED")
                    return
                if not raw_text.strip():
                    self._show_error("SOURCE_READ_FAILED")
                    return
                request = JobRequest(
                    source_type=SourceType.TXT,
                    processing_mode=mode,
                    content=raw_text,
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
        if not self._confirm_duration_match(raw_text):
            return
        effective_provider = self.settings.tts.provider
        prepared_job_id = None
        if self._current_pronunciation_job_id:
            try:
                prepared_manifest = self.runner.jobs.load(self._current_pronunciation_job_id)
                if self._prepared_matches(prepared_manifest, request, raw_text):
                    prepared_job_id = prepared_manifest.job_id
                    effective_provider = (
                        prepared_manifest.tts_provider or self.settings.tts.provider
                    )
            except (OSError, ValueError, TypeError):
                pass
        if not self._prepare_tts_operation(
            effective_provider, raw_text,
            job_id=prepared_job_id, processing_mode=mode,
        ):
            return
        # The snapshot is persisted with the job now; it is no longer
        # unsaved typing the history guard must protect.
        self._paste_dirty = False
        if prepared_job_id:
            # Synthesize the exact persisted text the pronunciation
            # review (and its overrides) was bound to.
            self._launch_job(job_id=prepared_job_id, action="synthesize_prepared")
            return
        self._launch_job(request=request, action="run")

    @staticmethod
    def _prepared_matches(manifest, request: JobRequest, text_snapshot: str) -> bool:
        """Semantic prepared-job match (persisted request differs in form).

        JobStore rewrites an import request to content="" plus the
        job-local source.txt, so dataclass equality never matches the
        GUI request; compare the fields synthesis actually uses plus
        the source-text hash of the current snapshot.
        """
        if manifest.state is not JobState.DRAFT_READY:
            return False
        saved = manifest.request
        return (
            saved.source_type is request.source_type
            and saved.processing_mode is request.processing_mode
            and saved.duration_min == request.duration_min
            and saved.voice_id == request.voice_id
            and saved.rate == request.rate
            and saved.rights_confirmed == request.rights_confirmed
            # source_content_sha256 keeps the imported original even
            # after a POLISH save rewrites source_text_sha256 to the
            # polished snapshot hash.
            and (manifest.source_content_sha256 or manifest.source_text_sha256)
            == hashlib.sha256(text_snapshot.encode("utf-8")).hexdigest()
        )

    def _open_pronunciation_before(self) -> None:
        """Open review on the exact persisted text that a later TTS job will use."""
        if self._worker and self._worker.is_alive():
            self.status_var.set("請等待目前工作完成，再開啟發音檢查。")
            return
        try:
            if self.source_var.get() == "主題生成":
                job_id = self._current_draft_job_id
                story_text = self.input_text.get("1.0", "end-1c")
                if not job_id or not story_text.strip():
                    self.status_var.set("請先生成非空故事草稿。")
                    return
                manifest = self._manifest_for_job(job_id)
                if manifest is not None and manifest.state is JobState.COMPLETED and self._draft_dirty:
                    self.status_var.set(
                        "已完成版文字已編輯；請先按「產生語音」建立新版本，再對新版本做發音檢查。"
                    )
                    return
                if self._draft_dirty:
                    self.runner.update_draft(job_id, story_text)
                    self._draft_dirty = False
            else:
                mode = ProcessingMode(self.mode_var.get())
                raw_text = self.input_text.get("1.0", "end-1c")
                if self.source_var.get() == "匯入 TXT":
                    if self._source_file is None or not self._source_file.is_file():
                        self.status_var.set("找不到 TXT 來源，無法建立發音檢查工作。")
                        return
                    # Snapshot once: review, fee preview, and synthesis
                    # all bind to this exact text.
                    raw_text = read_txt(self._source_file)
                if not raw_text.strip() or not self.rights_var.get():
                    self.status_var.set("請輸入故事文字並確認使用權；空白內容不會送出分析。")
                    return
                duration_min, rate = int(self.duration_var.get()), float(self.rate_var.get())
                if self.source_var.get() == "匯入 TXT":
                    request = JobRequest(
                        source_type=SourceType.TXT, processing_mode=mode, content=raw_text,
                        source_path=str(self._source_file), rights_confirmed=True, duration_min=duration_min,
                        voice_id=self.voice_var.get(), rate=rate,
                    )
                else:
                    request = JobRequest(
                        source_type=SourceType.PASTE, processing_mode=mode, content=raw_text,
                        rights_confirmed=True, duration_min=duration_min, voice_id=self.voice_var.get(), rate=rate,
                    )
                if mode is ProcessingMode.DIRECT:
                    job_id = self.runner.prepare_pronunciation_review(request).job_id
                else:
                    self._prepare_polished_pronunciation_review(request)
                    return
            self._current_pronunciation_job_id = job_id
            # The typed text is persisted in the prepared job now.
            self._paste_dirty = False
            self._open_pronunciation_dialog(job_id, revision_mode=False)
        except (OSError, ValueError, TypeError) as exc:
            self.status_var.set(f"無法開啟發音檢查：{exc}")

    def _prepare_polished_pronunciation_review(self, request: JobRequest) -> None:
        """Save the existing offline POLISH result before exposing it for review."""
        self._assert_ui_thread()
        self._pronunciation_prepare_operation += 1
        operation = self._pronunciation_prepare_operation
        self._cancel_event = threading.Event()
        self._active_action = "prepare_pronunciation_review"
        self._active_job_id = None
        self.start_button.configure(state="disabled")
        self.pronunciation_button.configure(state="disabled")
        self.generate_story_button.configure(state="disabled")
        self.save_draft_button.configure(state="disabled")
        self.input_text.configure(state="disabled")
        self.topic_text.configure(state="disabled")
        self.cancel_button.configure(state="normal")
        self.status_var.set("正在保存 Mock 修飾後的實際 TTS 文字；不會開始合成。")

        def work() -> None:
            """Prepare a saved POLISH draft off the Tk thread and queue its result."""
            try:
                manifest = self.runner.prepare_polished_pronunciation_review(
                    request,
                    progress=lambda event: self._events.put(("progress", event)),
                    cancel_event=self._cancel_event,
                )
                self._events.put(("pronunciation_prepared", (operation, manifest)))
            except Exception as exc:
                self._events.put(
                    (
                        "pronunciation_prepare_error",
                        (operation, self.runner._error_code(exc), self.runner._error_detail(exc)),
                    )
                )

        self._worker = threading.Thread(target=work, name="dreamstory-pronunciation-prepare", daemon=True)
        self._worker.start()

    def _open_pronunciation_after(self) -> None:
        """Open correction only for a completed history job with readable source text."""
        manifest = self._selected_manifest()
        if manifest is None:
            self.history_status_var.set("請先選取已完成的工作。")
            return
        if manifest.state is not JobState.COMPLETED:
            self.history_status_var.set("只有已完成的工作可以從歷史進行發音校正。")
            return
        try:
            text, digest = self.runner.get_pronunciation_snapshot(manifest.job_id)
            if not text or not digest:
                raise ValueError("此工作沒有可讀取的合成文字。")
            self._open_pronunciation_dialog(manifest.job_id, revision_mode=True)
        except (OSError, ValueError, TypeError) as exc:
            self.history_status_var.set(f"無法校正此歷史工作：{exc}；不能從音檔重建文字。")

    def _open_pronunciation_dialog(self, job_id: str, *, revision_mode: bool) -> None:
        """Create the modal pronunciation dialog on the Tk owner thread."""
        self._assert_ui_thread()
        self._pronunciation_dialog = PronunciationReviewDialog(
            self.root,
            self.runner,
            job_id,
            revision_mode=revision_mode,
            azure_prepare=self._prepare_azure_operation,
            azure_key_provider=self.azure_credentials.current_key,
            azure_finish=self.azure_credentials.end_operation,
            gemini_prepare=self._prepare_gemini_operation,
            gemini_key_provider=self.gemini_credentials.current_key,
            gemini_finish=self.gemini_credentials.end_operation,
            on_complete=self.refresh_history,
        )

    def _resume_selected(self) -> None:
        selected = self._selected_job_id()
        if not selected or self._worker and self._worker.is_alive():
            return
        manifest = self._selected_manifest()
        authorization = None
        retrying_story_generation = bool(
            manifest and manifest.request.source_type is SourceType.PROMPT and manifest.story is None
        )
        if retrying_story_generation:
            authorization = self._prepare_llm_authorization(
                manifest.request.story_kind if manifest else StoryKind.ORIGINAL,
                manifest.request.effective_narrative_style if manifest else NarrativeStyle.STANDARD,
            )
            if authorization is None:
                return
        if not retrying_story_generation:
            effective_provider = (
                self.settings.tts.provider
                if manifest is None or manifest.state is JobState.COMPLETED
                else (manifest.tts_provider or self.settings.tts.provider)
            )
            # Prompt drafts synthesize with the dropdown voice; every
            # other resume path reuses the manifest voice, so the fee
            # confirmation must resolve that exact voice/provider pair.
            uses_dropdown_voice = bool(
                manifest
                and manifest.request.source_type is SourceType.PROMPT
                and manifest.story is not None
            )
            editor_text = self.input_text.get("1.0", "end-1c")
            if not self._prepare_tts_operation(
                effective_provider,
                editor_text,
                voice_id=None if uses_dropdown_voice else (
                    manifest.request.voice_id if manifest else None
                ),
                recorded_provider=None if uses_dropdown_voice else (
                    manifest.tts_provider if manifest else None
                ),
                # History resume synthesizes the persisted source, so
                # the fee preview must count that -- not a blank or
                # unrelated editor. Prompt drafts synthesize the editor
                # text validated into story segments.
                job_id=selected,
                draft_text=editor_text if uses_dropdown_voice else None,
            ):
                return
        if manifest and manifest.request.source_type is SourceType.PROMPT and manifest.story is not None:
            self._launch_job(
                job_id=selected,
                action="synthesize_draft",
                draft_text=self.input_text.get("1.0", "end-1c"),
                voice_id=self.voice_var.get(),
                rate=float(self.rate_var.get()),
            )
            return
        self._launch_job(job_id=selected, action="resume", authorization=authorization)

    def _restore_pre_generation_backup(self) -> bool:
        """Put back the editor snapshot taken when generation started."""
        backup = self._pre_generation_backup
        if backup is None:
            return False
        self._pre_generation_backup = None
        text, job_id, dirty = backup
        self._current_draft_job_id = job_id
        # Point finish/history selection at the restored job so the
        # queued TreeviewSelect cannot reload the failed/cancelled job
        # over the restored text.
        self._active_job_id = job_id
        self._set_story_editor_text(text, focus=True)
        self._draft_dirty = dirty
        return True

    def _launch_job(
        self,
        *,
        request: JobRequest | None = None,
        job_id: str | None = None,
        action: str = "run",
        authorization: RemoteAuthorization | None = None,
        draft_text: str | None = None,
        voice_id: str | None = None,
        rate: float | None = None,
        research: IdiomResearch | None = None,
    ) -> None:
        self._cancel_event = threading.Event()
        self._active_job_id = job_id
        self._active_action = action
        worker_job_id = [job_id]
        self.start_button.configure(state="disabled")
        self.generate_story_button.configure(state="disabled")
        self.save_draft_button.configure(state="disabled")
        self.input_text.configure(state="disabled")
        self.topic_text.configure(state="disabled")
        self.cancel_button.configure(state="normal")
        self.resume_button.configure(state="disabled")
        self.progress.configure(value=0, maximum=100)
        self.status_var.set("工作執行中；視窗仍可操作。")

        def report(event: dict[str, object]) -> None:
            if isinstance(event.get("job_id"), str):
                worker_job_id[0] = str(event["job_id"])
            self._events.put(("progress", event))

        def work() -> None:
            try:
                if action == "generate_draft" and request is not None:
                    outcome = self.runner.generate_draft(
                        request,
                        authorization=authorization,
                        progress=report,
                        cancel_event=self._cancel_event,
                        research=research,
                    )
                elif action == "synthesize_prepared" and job_id:
                    outcome = self.runner.synthesize_prepared_job(
                        job_id,
                        progress=report,
                        cancel_event=self._cancel_event,
                        azure_key_provider=self.azure_credentials.current_key,
                        gemini_key_provider=self.gemini_credentials.current_key,
                        gemini_authorized_calls=getattr(self, "_gemini_authorized_calls", 0),
                    )
                elif action == "synthesize_draft" and job_id and draft_text is not None:
                    outcome = self.runner.synthesize_draft(
                        job_id,
                        draft_text,
                        voice_id=voice_id,
                        rate=rate,
                        progress=report,
                        cancel_event=self._cancel_event,
                        azure_key_provider=self.azure_credentials.current_key,
                        gemini_key_provider=self.gemini_credentials.current_key,
                        gemini_authorized_calls=getattr(self, "_gemini_authorized_calls", 0),
                    )
                elif action == "resume" and job_id:
                    outcome = self.runner.resume(
                        job_id,
                        authorization=authorization,
                        progress=report,
                        cancel_event=self._cancel_event,
                        azure_key_provider=self.azure_credentials.current_key,
                        gemini_key_provider=self.gemini_credentials.current_key,
                        gemini_authorized_calls=getattr(self, "_gemini_authorized_calls", 0),
                    )
                elif job_id:
                    outcome = self.runner.resume(
                        job_id,
                        progress=report,
                        cancel_event=self._cancel_event,
                        azure_key_provider=self.azure_credentials.current_key,
                        gemini_key_provider=self.gemini_credentials.current_key,
                        gemini_authorized_calls=getattr(self, "_gemini_authorized_calls", 0),
                    )
                elif request is not None:
                    outcome = self.runner.run(
                        request,
                        progress=report,
                        cancel_event=self._cancel_event,
                        azure_key_provider=self.azure_credentials.current_key,
                        gemini_key_provider=self.gemini_credentials.current_key,
                        gemini_authorized_calls=getattr(self, "_gemini_authorized_calls", 0),
                    )
                else:
                    raise RuntimeError("request or job_id is required")
                self._events.put(("done", outcome))
            except Exception as exc:
                self._events.put(
                    ("error", (worker_job_id[0], self.runner._error_code(exc), self.runner._error_detail(exc)))
                )
            finally:
                self.azure_credentials.end_operation()
                self.gemini_credentials.end_operation()

        self._worker = threading.Thread(target=work, name="dreamstory-job", daemon=True)
        self._worker.start()

    def _cancel(self) -> None:
        if self._cancel_event is not None:
            self._cancel_event.set()
            if self._active_action == "prepare_pronunciation_review":
                self._pronunciation_prepare_operation += 1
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
                    if payload.state is JobState.DRAFT_READY:
                        self._pre_generation_backup = None
                        self._current_draft_job_id = payload.job_id
                        self._set_story_editor_text(self.runner.get_draft_text(payload.job_id), focus=True)
                        self._draft_dirty = False
                        self._refresh_idiom_labels()
                        message = f"故事草稿已儲存：{payload.title}。可編輯內容後產生語音。"
                        manifest = self._current_manifest_for_draft()
                        if manifest is not None and manifest.request.story_kind is StoryKind.IDIOM:
                            status = manifest.review_status or ReviewStatus.UNVERIFIED
                            message = f"{message}（成語典故；審查：{status.value}）"
                        self.status_var.set(message)
                    elif self._active_action == "generate_draft":
                        # Cancelled (or otherwise not draft-ready): the
                        # editor was cleared at start, so restore it.
                        if self._restore_pre_generation_backup():
                            self.status_var.set(
                                f"故事生成未完成（{payload.state.value}）；已還原生成前的文字。"
                            )
                        else:
                            self.status_var.set(f"故事草稿已儲存：{payload.title}。可編輯內容後產生語音。")
                    else:
                        if payload.state is JobState.COMPLETED and self.source_var.get() == "主題生成":
                            # Adopt the finished job (a revision child when
                            # re-synthesizing) so the next press creates the
                            # next revision instead of touching the parent.
                            try:
                                text = self.runner.get_draft_text(payload.job_id)
                            except (OSError, ValueError, TypeError):
                                text = ""
                            if text:
                                self._current_draft_job_id = payload.job_id
                                self._set_story_editor_text(text, focus=True)
                                self._draft_dirty = False
                        if self.settings.tts.provider == "azure":
                            message = f"Azure Speech 工作完成：{payload.title}；檔案：{payload.output_path or '尚無'}。"
                        elif self.settings.tts.provider == "gemini":
                            message = f"Gemini TTS 工作完成：{payload.title}；檔案：{payload.output_path or '尚無'}。"
                        else:
                            message = (
                                f"Mock 工作完成：{payload.title}；檔案：{payload.output_path or '尚無'}。"
                                "此 MP3 為提示音測試產物。"
                            )
                        if payload.warnings:
                            message = f"{message} {' '.join(payload.warnings)}"
                        if payload.state is JobState.COMPLETED:
                            message = f"{message} 可切換人聲或速度，再按「產生語音」建立新版本。"
                        self.status_var.set(message)
                    self._finish_job()
                elif kind == "error" and isinstance(payload, tuple):
                    job_id, code, detail = payload
                    diagnostic_detail = None
                    restored_backup = (
                        self._active_action == "generate_draft"
                        and self._restore_pre_generation_backup()
                    )
                    if job_id and not restored_backup:
                        self._active_job_id = str(job_id)
                        try:
                            manifest = self.runner.jobs.load(str(job_id))
                            diagnostic_detail = self._format_llm_diagnostics(manifest.llm_diagnostics)
                            if manifest.request.source_type is SourceType.PROMPT and manifest.story is not None:
                                self._current_draft_job_id = str(job_id)
                                self._set_story_editor_text(self.runner.get_draft_text(str(job_id)))
                        except (OSError, ValueError, TypeError):
                            pass
                    self._refresh_idiom_labels()
                    # The payload detail (e.g. TTS network/server category)
                    # is the primary explanation; LLM diagnostics, when
                    # present, follow it.  Never drop the payload detail.
                    self._show_error(
                        str(code),
                        self._merge_error_details(
                            str(detail) if detail else None, diagnostic_detail
                        ),
                    )
                    if restored_backup:
                        self.status_var.set(
                            f"{self.status_var.get()}\n已還原生成前的文字。"
                        )
                    self._finish_job()
                elif kind == "pronunciation_prepared" and isinstance(payload, tuple):
                    operation, manifest = payload
                    if operation != self._pronunciation_prepare_operation or (
                        self._cancel_event is not None and self._cancel_event.is_set()
                    ):
                        self.status_var.set("修飾稿準備已取消；結果不會開啟校正，也不會開始合成。")
                        self._finish_job()
                        continue
                    self._current_pronunciation_job_id = manifest.job_id
                    self._paste_dirty = False
                    self._active_job_id = manifest.job_id
                    self._finish_job()
                    self._open_pronunciation_dialog(manifest.job_id, revision_mode=False)
                elif kind == "pronunciation_prepare_error" and isinstance(payload, tuple):
                    operation, code, detail = payload
                    if operation != self._pronunciation_prepare_operation:
                        self.status_var.set("修飾稿準備已取消；沒有開啟校正。")
                    else:
                        self._show_error(str(code), str(detail) if detail else None)
                    self._finish_job()
        except queue.Empty:
            pass
        if self._worker is not None and not self._worker.is_alive():
            self._worker = None
            # The done event may be handled while the worker thread is
            # still tearing down; _refresh_tts_mode_text then disables
            # buttons/editor for a "running" worker.  Refresh once the
            # thread is really gone so nothing stays locked.
            self._refresh_editor_state()
            self._refresh_tts_mode_text()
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
        # Editor stays editable after completion: edits plus another
        # 「產生語音」press create a revision child, never overwrite.
        self.input_text.configure(state="normal")
        self.topic_text.configure(state="normal")
        self.start_button.configure(state="normal")
        self.pronunciation_button.configure(state="normal")
        self.generate_story_button.configure(state="normal" if self.source_var.get() == "主題生成" else "disabled")
        self.cancel_button.configure(state="disabled")
        self.refresh_history()
        if self._active_job_id and self.history_tree.exists(self._active_job_id):
            self.history_tree.selection_set(self._active_job_id)
            self.history_tree.see(self._active_job_id)
        self._cancel_event = None
        self._active_action = None
        self._refresh_tts_mode_text()

    def _show_error(self, code: str, detail: str | None = None) -> None:
        """Show the failure immediately in a modal dialog and mirror it in the status bar.

        Core logic: the popup pairs the stable code with its Chinese explanation plus the
        sanitized diagnostic detail (measured values, tool output tail) so the user can act.
        Key risk: details are already sanitized upstream and never contain credential values.
        """
        message = self.error_message(code)
        status = f"{code}：{message}"
        popup = f"錯誤代碼：{code}\n\n{message}"
        if detail:
            status = f"{status}\n詳細：{detail}"
            popup = f"{popup}\n\n詳細：{detail}"
        self.status_var.set(status)
        messagebox.showerror("工作失敗", popup, parent=self.root)

    @staticmethod
    def _merge_error_details(*details: str | None) -> str | None:
        """Join non-empty error details in order, without blank lines."""
        parts = [detail.strip() for detail in details if detail and detail.strip()]
        return "\n".join(parts) if parts else None

    @staticmethod
    def _format_llm_diagnostics(diagnostics: LLMDiagnostics | None) -> str | None:
        """Format only validated scalar diagnostics; provider message text is never shown."""
        if diagnostics is None:
            return None
        attempts = ", ".join(
            f"#{item.attempt} {item.outcome} {item.elapsed_ms} ms"
            + (f" HTTP {item.http_status}" if item.http_status is not None else "")
            + (f" provider code {item.provider_error_code}" if item.provider_error_code else "")
            for item in diagnostics.attempts
        )
        detail = (
            f"模型：{diagnostics.model}；本機追蹤 ID：{diagnostics.request_id}；"
            f"總耗時：{diagnostics.elapsed_ms} ms；嘗試：{attempts}"
        )
        if diagnostics.provider_request_id:
            detail += f"；供應商 Request ID：{diagnostics.provider_request_id}"
        return detail

    def refresh_history(self) -> None:
        """Reload history and insert revision children beneath their source jobs."""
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
        loaded = []
        for path in manifests:
            try:
                manifest = read_manifest(path)
            except (OSError, ValueError, TypeError):
                continue
            loaded.append(manifest)
            self._history[manifest.job_id] = manifest
        # Insert parents before children so Treeview can represent the full lineage.
        loaded.sort(key=lambda item: (item.parent_job_id is not None, item.revision_number, -item.created_at.timestamp()))
        child_counts: dict[str, int] = {}
        for manifest in loaded:
            if manifest.parent_job_id in self._history:
                child_counts[manifest.parent_job_id] = (
                    child_counts.get(manifest.parent_job_id, 0) + 1
                )
        for manifest in loaded:
            title = self.runner._title(manifest) or "匯入故事"
            created = manifest.created_at.astimezone().strftime("%Y-%m-%d %H:%M")
            output = manifest.output_path or ""
            parent_exists = manifest.parent_job_id in self._history
            parent_id = manifest.parent_job_id if parent_exists else ""
            if parent_id:
                # Indented by the tree column; the ↳ + 修正版 label
                # makes the parent/child relation explicit even when
                # titles are identical.
                text = f"↳ 修正版 #{manifest.revision_number}｜{title}"
            elif child_counts.get(manifest.job_id):
                text = f"{title}（{child_counts[manifest.job_id]} 個修正版）"
            else:
                text = title
            tags = []
            if parent_id:
                tags.append("revision")
            if manifest.state is JobState.FAILED:
                tags.append("failed")
            self.history_tree.insert(
                parent_id, "end", iid=manifest.job_id,
                text=text,
                # Parents start expanded so children are visible
                # without hunting for the arrow; user can collapse.
                open=True,
                tags=tuple(tags),
                values=(
                    (
                        self._story_option_tree_label(
                            manifest.request.story_kind,
                            manifest.request.narrative_style,
                        )
                        if manifest.request.source_type is SourceType.PROMPT
                        else (
                            "貼上故事" if manifest.request.source_type is SourceType.PASTE
                            else "匯入 TXT"
                        ) + ("・修飾" if manifest.request.processing_mode is ProcessingMode.POLISH else "")
                    ),
                    self._HISTORY_STATE_LABELS.get(manifest.state, manifest.state.value),
                    created,
                    output,
                ),
            )

    def _history_selected(self, _event=None) -> None:
        """Refresh available history actions for the selected parent or revision."""
        job_id = self._selected_job_id()
        manifest = self._history.get(job_id or "")
        if not job_id:
            # refresh_history() deletes tree items, which queues a
            # deselection event; that must never wipe the editor or the
            # current draft (it races with the user's first keystrokes
            # right after generation finishes).
            self._refresh_tts_mode_text()
            return
        if getattr(self, "_paste_dirty", False) and not self._confirm_discard_paste():
            self.history_status_var.set("已保留編輯中的貼上文字，未載入歷史工作。")
            return
        if self._current_draft_job_id and self._current_draft_job_id != job_id and self._draft_dirty:
            old_job_id = self._current_draft_job_id
            if not self._persist_draft(
                old_job_id, self.input_text.get("1.0", "end-1c"), allow_discard_completed=True
            ):
                if self.history_tree.exists(old_job_id):
                    self.history_tree.selection_set(old_job_id)
                return
        if manifest and manifest.request.source_type is SourceType.PROMPT:
            if self.source_var.get() != "主題生成":
                self.source_var.set("主題生成")
                self._source_changed()
            self.story_kind_var.set(
                self._story_option_label(
                    manifest.request.story_kind,
                    manifest.request.narrative_style,
                )
            )
            self._applied_story_kind = self._selected_story_kind()
            self._apply_story_kind_ui(announce=False)
            self.topic_text.delete("1.0", "end")
            self.topic_text.insert("1.0", manifest.request.content)
            self.duration_var.set(str(manifest.request.duration_min))
            self._apply_history_voice(manifest)
            self._set_history_rate(manifest.request.rate)
            if manifest.story is not None:
                already_loaded = self._current_draft_job_id == manifest.job_id
                self._current_draft_job_id = manifest.job_id
                if already_loaded and self._draft_dirty:
                    # Re-selecting the job already in the editor (e.g. the
                    # programmatic selection in _finish_job) must not
                    # reload saved text over unsaved edits.
                    pass
                elif not already_loaded:
                    self._set_story_editor_text(
                        self.runner.get_draft_text(manifest.job_id), focus=True
                    )
                    self._draft_dirty = False
                self._refresh_editor_state()
            else:
                self._current_draft_job_id = None
                self._set_story_editor_text("")
                self._draft_dirty = False
        elif manifest is not None:
            # Imported history: show its persisted text (read-only for
            # TXT, editable copy for paste) instead of a blank editor.
            self._current_draft_job_id = None
            self._draft_dirty = False
            label = "匯入 TXT" if manifest.request.source_type is SourceType.TXT else "貼上故事"
            if self.source_var.get() != label:
                self.source_var.set(label)
                self._source_changed()
            self.mode_var.set(manifest.request.processing_mode.value)
            self.duration_var.set(str(manifest.request.duration_min))
            self._apply_history_voice(manifest)
            self._set_history_rate(manifest.request.rate)
            try:
                text, _digest = self.runner.jobs.pronunciation_snapshot(manifest.job_id)
            except Exception:
                text = ""
            self._set_story_editor_text(
                text, editable=manifest.request.source_type is not SourceType.TXT
            )
            if manifest.request.source_type is SourceType.TXT:
                self.file_label.set("歷史匯入 TXT（唯讀顯示；建立新版本可載入為貼上故事）")
            self.rights_var.set(False)
        elif self.source_var.get() == "主題生成":
            self._current_draft_job_id = None
            self._draft_dirty = False
            self._set_story_editor_text("")
        self._refresh_idiom_labels(manifest)
        can_resume = bool(
            manifest
            and getattr(manifest, "state", None) is not JobState.COMPLETED
            and getattr(manifest, "state", None) is not JobState.DRAFT_READY
        )
        self.resume_button.configure(state="normal" if can_resume else "disabled")
        can_review = bool(manifest and manifest.state is JobState.COMPLETED)
        self.pronunciation_history_button.configure(state="normal" if can_review else "disabled")
        if getattr(self, "new_version_button", None) is not None:
            self.new_version_button.configure(
                state="normal" if can_review and not (self._worker and self._worker.is_alive()) else "disabled"
            )
        if self._worker and self._worker.is_alive():
            self.resume_button.configure(state="disabled")
        if manifest:
            output = getattr(manifest, "output_path", None)
            if output and Path(output).is_file():
                self.history_status_var.set(f"可離線播放：{output}")
            else:
                self.history_status_var.set(f"工作狀態：{manifest.state.value}；目前沒有已驗證的輸出 MP3。")
        self._refresh_tts_mode_text()

    def _new_version_selected(self) -> None:
        """Load a completed job's text for re-synthesis as a new version.

        Prompt drafts re-synthesize in place as a linked revision child
        via「產生語音」; imported text loads as an editable paste copy
        (rights must be re-confirmed) and starts a fresh job, so the
        completed original is never overwritten.
        """
        manifest = self._selected_manifest()
        if manifest is None or manifest.state is not JobState.COMPLETED:
            self.history_status_var.set("請先選取已完成的工作，再建立新版本。")
            return
        if manifest.request.source_type is SourceType.PROMPT:
            self._history_selected()
            self.status_var.set(
                "已載入完成版文字；可改聲線／語速／文字後按「產生語音」，"
                "會建立修正版子工作，原版保留。"
            )
            return
        if getattr(self, "_paste_dirty", False) and not self._confirm_discard_paste():
            self.history_status_var.set("已保留編輯中的貼上文字，未載入新版本。")
            return
        try:
            text, _digest = self.runner.jobs.pronunciation_snapshot(manifest.job_id)
        except Exception:
            self.history_status_var.set("無法讀取此工作的文字，不能建立新版本。")
            return
        if self.source_var.get() != "貼上故事":
            self.source_var.set("貼上故事")
            self._source_changed()
        self.mode_var.set(manifest.request.processing_mode.value)
        self.duration_var.set(str(manifest.request.duration_min))
        self._apply_history_voice(manifest)
        self._set_history_rate(manifest.request.rate)
        self._set_story_editor_text(text, focus=True)
        self.rights_var.set(False)
        self.status_var.set(
            "已載入歷史文字為新版本草稿；確認使用權後按「開始工作」重新產生，"
            "原完成版保留不覆寫。"
        )
        self._refresh_tts_mode_text()

    def _selected_job_id(self) -> str | None:
        selection = self.history_tree.selection()
        return selection[0] if selection else None

    def _selected_manifest(self):
        job_id = self._selected_job_id()
        return self._history.get(job_id or "")

    @staticmethod
    def _has_reparse_attribute(path: Path) -> bool:
        try:
            value = path.lstat()
        except OSError:
            return False
        return stat.S_ISLNK(value.st_mode) or bool(getattr(value, "st_file_attributes", 0) & 0x400)

    @classmethod
    def _path_chain_has_reparse_point(cls, path: Path) -> bool:
        current = path
        while True:
            if cls._has_reparse_attribute(current):
                return True
            if current.parent == current:
                return False
            current = current.parent

    @classmethod
    def _tree_has_reparse_point(cls, directory: Path) -> bool:
        for root, directories, files in os.walk(directory, topdown=True, followlinks=False):
            parent = Path(root)
            for name in (*directories, *files):
                if cls._has_reparse_attribute(parent / name):
                    return True
        return False

    def _validated_job_directory(self, manifest) -> Path | None:
        try:
            jobs_root = self.paths.jobs_dir.resolve(strict=True)
            candidate = self.runner.jobs.job_dir(manifest.job_id)
            if self._path_chain_has_reparse_point(candidate) or self._tree_has_reparse_point(candidate):
                return None
            resolved = candidate.resolve(strict=True)
            if resolved.parent != jobs_root or not resolved.is_dir():
                return None
            return resolved
        except (OSError, RuntimeError, ValueError):
            return None

    def _open_work_folder(self) -> None:
        manifest = self._selected_manifest()
        folder = self._validated_job_directory(manifest) if manifest else None
        if folder is None:
            self.history_status_var.set("找不到安全有效的工作資料夾。")
            return
        try:
            os.startfile(str(folder))
        except (OSError, AttributeError):
            self.history_status_var.set("無法開啟工作資料夾；請確認 Windows 檔案總管可用。")

    def _open_output_folder(self) -> None:
        manifest = self._selected_manifest()
        output = Path(manifest.output_path) if manifest and manifest.output_path else None
        if output is None or not output.is_file():
            self.history_status_var.set("找不到此工作的輸出資料夾。")
            return
        folder = output.parent
        if self._path_chain_has_reparse_point(output) or not folder.is_dir():
            self.history_status_var.set("輸出路徑不存在或包含不支援的連結；沒有開啟資料夾。")
            return
        try:
            os.startfile(str(folder))
        except (OSError, AttributeError):
            self.history_status_var.set("無法開啟資料夾；請確認 Windows 檔案總管可用。")

    def _delete_selected(self) -> None:
        """Protect active jobs and parents with children before existing deletion flow."""
        manifest = self._selected_manifest()
        if manifest is None:
            self.history_status_var.set("請先選取要刪除的工作。")
            return
        active_states = {
            JobState.CREATED,
            JobState.GENERATING,
            JobState.VALIDATING,
            JobState.SEGMENTING,
            JobState.SYNTHESIZING,
            JobState.POSTPROCESSING,
            JobState.VERIFYING,
            JobState.CANCEL_REQUESTED,
        }
        if manifest.state in active_states or (
            self._active_job_id == manifest.job_id and self._worker and self._worker.is_alive()
        ):
            self.history_status_var.set("工作執行期間不可刪除。")
            return
        try:
            revisions = self.runner.list_revisions(manifest.job_id)
        except Exception:
            self.history_status_var.set("無法確認此工作的修正版清單；為保護歷史關聯，暫不刪除。")
            return
        if revisions:
            child_names = "、".join(f"#{item.revision_number} ({item.job_id})" for item in revisions)
            self.history_status_var.set(f"此工作有修正版子工作，請先逐一刪除 child：{child_names}。不會遞迴刪除。")
            return
        work_dir = self._validated_job_directory(manifest)
        if work_dir is None:
            self.history_status_var.set("工作資料夾路徑不安全或無法驗證；沒有刪除任何資料。")
            return
        output = Path(manifest.output_path) if manifest.output_path else None
        output_to_delete: Path | None = None
        if output is not None and output.exists():
            try:
                resolved_output = output.resolve(strict=True)
                cache_root = (self.paths.local_root / "data" / "cache").resolve(strict=False)
                if (
                    self._path_chain_has_reparse_point(output)
                    or not resolved_output.is_file()
                    or resolved_output.suffix.lower() != ".mp3"
                ):
                    raise ValueError("輸出目標不是安全的一般檔案")
                if resolved_output == cache_root or cache_root in resolved_output.parents:
                    raise ValueError("輸出目標位於共用快取")
                output_to_delete = resolved_output
            except (OSError, RuntimeError, ValueError):
                self.history_status_var.set(f"輸出檔路徑不安全或無法驗證：{output}；沒有刪除任何資料。")
                return
        title = manifest.story.title if manifest.story else manifest.request.content[:48]
        output_display = str(output) if output else "（尚無輸出檔）"
        manifest_file = work_dir / "manifest.json"
        try:
            manifest_bytes = manifest_file.read_bytes()
        except OSError:
            self.history_status_var.set(f"無法保護工作記錄檔：{manifest_file}；未刪除任何資料。")
            return
        if not messagebox.askyesno(
            "確認刪除工作",
            f"確定永久刪除工作「{title or '未命名工作'}」及其輸出檔案嗎？\n\n"
            f"工作資料夾：{work_dir}\n輸出檔案：{output_display}\n\n"
            "此操作無法復原。",
            parent=self.root,
            default="no",
        ):
            self.history_status_var.set("已取消刪除工作。")
            return
        try:
            if output_to_delete is not None:
                output_to_delete.unlink()
            shutil.rmtree(work_dir)
        except OSError as exc:
            # rmtree can remove part of the job tree before failing. Restore the
            # manifest so the history row remains available for a retry.
            try:
                if not self._path_chain_has_reparse_point(manifest_file):
                    manifest_file.parent.mkdir(parents=True, exist_ok=True)
                    if not manifest_file.exists():
                        manifest_file.write_bytes(manifest_bytes)
            except OSError:
                pass
            self.refresh_history()
            failed_path = getattr(exc, "filename", None) or work_dir
            self.history_status_var.set(f"刪除未完成，失敗路徑：{failed_path}。工作記錄已保留，可確認路徑後重試。")
            return
        self.refresh_history()
        self.history_status_var.set("工作資料夾與輸出音訊已刪除；共用快取保留。")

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
        SettingsDialog(
            self.root,
            self.paths,
            self.settings,
            self._settings_saved,
            azure_transport=getattr(self.runner, "azure_transport", None),
        )

    def _settings_saved(self, settings: AppSettings) -> None:
        # Only a voice actually changed inside the settings dialog
        # replaces the main-window selection; saving unrelated settings
        # must not overwrite a Gemini/Azure voice chosen on the main
        # window (the two providers behave symmetrically).
        voice_changed_in_dialog = (
            settings.tts.gemini_voice_id != self.settings.tts.gemini_voice_id
            or settings.tts.voice_id != self.settings.tts.voice_id
        )
        self.settings = settings
        self.runner.settings = settings
        self.azure_credentials = AzureSpeechCredentialResolver(
            environment_variable_name=settings.tts.api_key_env_var
        )
        self.gemini_credentials = GeminiCredentialResolver(
            environment_variable_name=settings.tts.gemini_api_key_env_var
        )
        duration_options = tuple(str(value) for value in settings.story.duration_options_min)
        self.duration_combo.configure(values=duration_options)
        if self.duration_var.get() not in duration_options:
            fallback = str(settings.story.duration_min)
            self.duration_var.set(fallback if fallback in duration_options else duration_options[0])
        self._refresh_voice_options(settings, from_settings=voice_changed_in_dialog)
        self._refresh_tts_mode_text()

    def _refresh_pronunciation_buttons(self) -> None:
        """Pronunciation correction is Azure-only; hide its entries on Gemini.

        The underlying feature and its Gemini blocking message stay in
        place -- only the two entry buttons follow the provider, and
        switching provider in settings updates them immediately via
        _settings_saved -> _refresh_tts_mode_text.
        """
        provider = getattr(getattr(self, "settings", None), "tts", None)
        provider_name = provider.provider if provider is not None else "azure"
        for button in (
            getattr(self, "pronunciation_button", None),
            getattr(self, "pronunciation_history_button", None),
        ):
            if button is None:
                continue
            if provider_name == "gemini":
                button.grid_remove()
            else:
                button.grid()

    def _refresh_tts_mode_text(self) -> None:
        self._refresh_pronunciation_buttons()
        self._refresh_editor_state()
        provider = getattr(getattr(self, "settings", None), "tts", None)
        provider_name = provider.provider if provider is not None else "azure"
        if getattr(self, "fee_policy_var", None) is not None:
            self.fee_policy_var.set({
                "gemini": "Gemini 為付費 API：產生前確認實際呼叫次數與授權上限，不適用 NT$0 上限。",
                "azure": "Azure 新增費用上限：NT$0；未知或正費用一律阻擋，產生前會再次確認。",
                "mock": "Mock 為離線測試音，不呼叫付費 API。",
            }.get(provider_name, ""))
        if self.source_var.get() == "主題生成":
            self.start_button.configure(text="產生語音")
            if getattr(getattr(self, "settings", None), "tts", None) is not None and self.settings.tts.provider == "gemini":
                self.mock_warning.set(
                    "主題故事使用設定的 LLM；語音選用 Gemini 付費 TTS（整篇生成），"
                    "產生語音前會跳費用確認。語速不適用於 Gemini（固定）。"
                )
            else:
                self.mock_warning.set("主題故事使用設定的 LLM；遠端服務每次生成前都會確認 NT$0 費用與額度政策。")
            manifest = self._history.get(self._current_draft_job_id or "")
            can_synthesize = bool(
                self._current_draft_job_id
                and manifest
                and manifest.story is not None
                and manifest.state
                in {
                    JobState.DRAFT_READY,
                    JobState.COMPLETED,
                    JobState.FAILED,
                    JobState.CANCELLED,
                }
            )
            self.start_button.configure(
                state="normal" if can_synthesize and not (self._worker and self._worker.is_alive()) else "disabled"
            )
            self.generate_story_button.configure(
                state="normal" if not (self._worker and self._worker.is_alive()) else "disabled"
            )
            self.save_draft_button.configure(
                state=(
                    "normal"
                    if self._draft_dirty
                    and can_synthesize
                    and manifest is not None
                    and manifest.state is not JobState.COMPLETED
                    else "disabled"
                )
            )
        else:
            if self.settings.tts.provider == "azure":
                self.start_button.configure(text="開始 Azure TTS 工作")
                self.mock_warning.set("目前選用 Azure Speech；開始工作前會再次確認免費額度，Mock 不會自動替代。")
            elif self.settings.tts.provider == "gemini":
                self.start_button.configure(text="開始 Gemini TTS 工作")
                self.mock_warning.set(
                    "目前選用 Gemini 付費 TTS（整篇生成）；開始工作前會跳費用確認，"
                    "不會自動改用 Azure／Mock。語速不適用於 Gemini（固定）。"
                )
            else:
                self.start_button.configure(text="開始 Mock 工作")
                self.mock_warning.set("目前輸出為離線 Mock 測試音（提示音），不含故事朗讀；不會呼叫 Azure。")
            self.start_button.configure(state="normal" if not (self._worker and self._worker.is_alive()) else "disabled")
            self.pronunciation_button.configure(state="normal")
            self.generate_story_button.configure(state="disabled")
            self.save_draft_button.configure(state="disabled")
        self._refresh_idiom_labels()

    def _on_voice_changed(self) -> None:
        if not getattr(self, "_voice_refreshing", False):
            provider = getattr(getattr(self, "settings", None), "tts", None)
            provider = provider.provider if provider is not None else "azure"
            saved = getattr(self, "_saved_voice_by_provider", None)
            if saved is not None and self.voice_var.get():
                saved[provider] = self.voice_var.get()
        self._refresh_voice_warning()

    def _refresh_voice_options(self, settings=None, *, from_settings: bool = False) -> None:
        """Show the current provider's voice list on the main window."""
        settings = settings or self.settings
        provider = settings.tts.provider
        saved = getattr(self, "_saved_voice_by_provider", None)
        if saved is None:
            saved = self._saved_voice_by_provider = {}
        previous_saved = saved.get(provider)
        if provider == "gemini":
            options = GEMINI_VOICES
            # Configured custom ID and a history job's recorded actual
            # Gemini custom voice both stay selectable; neither is
            # silently replaced by the prebuilt list.
            for extra in (
                getattr(self, "_history_recorded_voice", None)
                if getattr(self, "_history_recorded_provider", None) == "gemini"
                else None,
                settings.tts.gemini_voice_id,
            ):
                if extra and extra not in options:
                    options = (extra, *options)
            selected = settings.tts.gemini_voice_id if from_settings else saved.get("gemini", settings.tts.gemini_voice_id)
            if selected not in options:
                selected = settings.tts.gemini_voice_id
            label, state, rate_state = "Gemini 聲線", "readonly", "disabled"
        elif provider == "mock":
            options = tuple(settings.tts.voice_candidates) or (settings.tts.voice_id,)
            selected = saved.get("azure", options[0])
            if selected not in options:
                selected = options[0]
            label, state, rate_state = "聲線（Mock 不使用）", "disabled", "disabled"
        else:
            options = tuple(settings.tts.voice_candidates) or (settings.tts.voice_id,)
            recorded = (
                getattr(self, "_history_recorded_voice", None)
                if getattr(self, "_history_recorded_provider", None) == "azure"
                else None
            )
            if recorded and recorded not in options:
                options = (recorded, *options)
            selected = (
                settings.tts.voice_id if from_settings
                else saved.get("azure", settings.tts.voice_id)
            )
            if selected not in options:
                selected = settings.tts.voice_id if settings.tts.voice_id in options else options[0]
            label, state, rate_state = "Azure 聲線", "readonly", "readonly"
        if (
            previous_saved
            and previous_saved not in options
            and previous_saved != selected
            and not from_settings
            and getattr(self, "status_var", None) is not None
        ):
            # A deleted candidate must not silently swap the voice.
            self.status_var.set(
                f"先前選取的聲線「{previous_saved}」已不在清單中，"
                f"已改用「{selected}」。"
            )
        saved[provider] = selected
        if getattr(self, "rate_var", None) is not None:
            previous_provider = getattr(self, "_rate_display_provider", None)
            if provider == "gemini" and previous_provider != "gemini":
                self._saved_rate = self.rate_var.get()
                self.rate_var.set("1.00")
            elif provider != "gemini" and previous_provider == "gemini":
                # Restore the Azure/Mock rate from before Gemini forced
                # the fixed 1.00 display.
                self.rate_var.set(getattr(self, "_saved_rate", self.rate_var.get()))
            self._rate_display_provider = provider
        self._voice_refreshing = True
        try:
            self.voice_label_var.set(label)
            self.voice_combo.configure(values=options, state=state)
            self.voice_var.set(selected)
            if getattr(self, "rate_combo", None) is not None:
                self.rate_combo.configure(state=rate_state)
        finally:
            self._voice_refreshing = False
        self._refresh_voice_warning()

    def _set_history_rate(self, rate: float) -> None:
        """Show a history rate without breaking Gemini's fixed 1.00."""
        if self.settings.tts.provider == "gemini":
            self._saved_rate = f"{rate:.2f}"
            self.rate_var.set("1.00")
            self._rate_display_provider = "gemini"
        else:
            self.rate_var.set(f"{rate:.2f}")

    def _apply_history_voice(self, manifest) -> None:
        voice = str(manifest.request.voice_id).strip()
        recorded_provider = manifest.tts_provider
        current_provider = self.settings.tts.provider
        saved = getattr(self, "_saved_voice_by_provider", None)
        self._history_voice_job_id = getattr(manifest, "job_id", None)
        self._history_recorded_provider = recorded_provider
        self._history_recorded_voice = voice or None
        self._gemini_fallback_from = None
        # A Gemini manifest proves its custom voice was actually used
        # only when the ID is not an old Azure voice (see JobRunner).
        recorded_gemini = bool(
            recorded_provider == "gemini"
            and voice
            and (
                voice in GEMINI_VOICES
                or voice == self.settings.tts.gemini_voice_id
                or not (
                    is_azure_voice_id(voice)
                    or voice == self.settings.tts.voice_id
                    or voice in self.settings.tts.voice_candidates
                )
            )
        )
        if recorded_gemini:
            if saved is not None:
                saved["gemini"] = voice
        elif recorded_provider == "azure" and voice:
            if saved is not None:
                saved["azure"] = voice
            if current_provider == "gemini" and voice not in GEMINI_VOICES \
                    and voice != self.settings.tts.gemini_voice_id:
                self._gemini_fallback_from = voice
        elif current_provider == "gemini" and voice not in GEMINI_VOICES \
                and voice != self.settings.tts.gemini_voice_id:
            # No recorded Gemini proof (old Azure/mock/unrecorded job,
            # or a Gemini manifest still carrying an Azure voice):
            # keep the current Gemini selection and name the fallback.
            self._gemini_fallback_from = voice
        # Refresh whenever the shown provider is affected: recorded
        # voice for this provider, or an explicit Gemini fallback.
        if current_provider in {"gemini", "azure"}:
            self._refresh_voice_options()
        self._refresh_voice_warning()

    def _history_gemini_fallback_from(self) -> str | None:
        """Original history voice that Gemini cannot reuse, if any."""
        voice = getattr(self, "_history_recorded_voice", None)
        if not voice:
            return getattr(self, "_gemini_fallback_from", None)
        if voice in GEMINI_VOICES or voice == self.settings.tts.gemini_voice_id:
            return None
        if getattr(self, "_history_recorded_provider", None) == "gemini" and not (
            is_azure_voice_id(voice)
            or voice == self.settings.tts.voice_id
            or voice in self.settings.tts.voice_candidates
        ):
            return None
        return voice

    def _clear_history_voice_context(self) -> None:
        self._history_voice_job_id = None
        self._history_recorded_provider = None
        self._history_recorded_voice = None
        self._gemini_fallback_from = None
        if getattr(self, "voice_warning_var", None) is not None:
            self._refresh_voice_warning()

    def _refresh_voice_warning(self) -> None:
        provider = getattr(getattr(self, "settings", None), "tts", None)
        provider_name = provider.provider if provider is not None else "azure"
        warning = ""
        if provider_name == "gemini":
            fallback_from = self._history_gemini_fallback_from()
            if fallback_from:
                warning = (
                    f"歷史聲線「{fallback_from}」無法沿用於 Gemini，"
                    f"將改用「{self.voice_var.get()}」；費用確認會再次顯示。"
                )
        # Dragon 聲線不吃 SSML prosody：只警告不阻擋，使用者仍可選用。
        if not warning and provider_name == "azure" and is_dragon_voice(self.voice_var.get()):
            warning = DRAGON_VOICE_WARNING
        if self.voice_warning_var.get() != warning:
            self.voice_warning_var.set(warning)

    def _prepare_azure_operation(self) -> bool:
        if not messagebox.askyesno(
            "Azure Speech 費用確認",
            "請確認此 Azure Speech resource 為 F0，且本月仍在免費額度內。\n\n"
            "若方案或剩餘額度未知，請選「否」停止工作。每篇新增 API 費用上限為 NT$0。",
            parent=self.root,
            default="no",
        ):
            self.status_var.set("已取消 Azure TTS；沒有送出 Azure 請求。")
            return False
        region = resolve_azure_region(self.settings.tts.region)
        if not region:
            entered_region = simpledialog.askstring(
                "Azure Speech Region",
                "請輸入 Azure Speech Region（儲存於一般設定）：",
                parent=self.root,
            )
            region = resolve_azure_region(entered_region or "")
            if not region:
                self.status_var.set("Region 未設定或格式無效；沒有送出 Azure 請求。")
                return False
            self.settings = replace(self.settings, tts=replace(self.settings.tts, region=region))
            self.runner.settings = self.settings
            try:
                save_settings(self.settings, self.paths.settings_file)
            except Exception:
                self.status_var.set("Region 無法安全儲存；Azure 工作已停止，沒有送出請求。")
                return False
        resolved = self.azure_credentials.resolve()
        if resolved is None:
            self.status_var.set(
                f"找不到環境變數 {self.settings.tts.api_key_env_var}；請在設定頁儲存 Azure Speech Key。沒有送出 Azure 請求。"
            )
            return False
        self.azure_credentials.begin_operation(resolved)
        return True

    def _prepare_gemini_operation(
        self,
        estimated_calls: int = 1,
        *,
        voice_id: str | None = None,
        fallback_from: str | None = None,
    ) -> bool:
        """Fail-closed paid-API confirmation for Gemini TTS (specs/42).

        Order: key validation first, then confirmation of the actual
        cache-miss call count and the exact voice that will be used;
        0 misses needs no confirmation. A history voice that cannot be
        reused is named here with its fallback voice, so authorizing
        the paid calls also authorizes that explicit voice change.
        Overrides are blocked earlier in the runner/adapter entry points.
        """
        calls = max(0, int(estimated_calls))
        actual_voice = (voice_id or self.settings.tts.gemini_voice_id).strip()
        self._gemini_authorized_calls = 0
        resolved = self.gemini_credentials.resolve()
        if calls == 0:
            # Pure cache hit: no paid call, no key or confirmation needed.
            # Still surface a fallback in the status bar, never silently.
            if fallback_from:
                self.status_var.set(
                    f"歷史聲線「{fallback_from}」無法沿用於 Gemini，"
                    f"本次改用「{actual_voice}」（快取命中，無付費呼叫）。"
                )
            if resolved is not None:
                self.gemini_credentials.begin_operation(resolved)
            self._gemini_authorized_calls = 0
            return True
        if resolved is None:
            self.status_var.set(
                f"找不到環境變數 {self.settings.tts.gemini_api_key_env_var}；"
                "請在設定頁儲存 Gemini Key。沒有送出 Gemini 請求。"
            )
            return False
        voice_notice = f"本次 Gemini 聲線：「{actual_voice}」。\n"
        if fallback_from:
            voice_notice = (
                f"歷史聲線「{fallback_from}」無法沿用於 Gemini，"
                f"本次改用「{actual_voice}」。\n"
            )
        if not messagebox.askyesno(
            "Gemini TTS 費用確認",
            "Gemini 3.8 Flash TTS 是付費 API，不適用 NT$0 政策。\n\n"
            + voice_notice
            + f"本次實際待呼叫 {calls} 次（已扣除快取命中；整篇一次生成，"
            "超長才依段落切大段）。金額未確定，Cloud 抵免額是否適用"
            "或足夠不保證。失敗不自動重試；人工重產會重新確認。\n\n"
            "Gemini 不支援發音校正（overrides）：若有啟用中的發音校正，"
            "工作會停止並提示改用 Azure，不會靜默忽略。\n\n"
            "確認要繼續嗎？",
            parent=self.root,
            default="no",
        ):
            self.status_var.set("已取消 Gemini TTS；沒有送出 Gemini 請求。")
            return False
        self.gemini_credentials.begin_operation(resolved)
        self._gemini_authorized_calls = calls
        return True

    def _prepare_tts_operation(
        self,
        provider: str,
        text: str = "",
        *,
        voice_id: str | None = None,
        recorded_provider: str | None = None,
        job_id: str | None = None,
        segment_texts=None,
        processing_mode: ProcessingMode | None = None,
        draft_text: str | None = None,
    ) -> bool:
        if provider == "azure":
            return self._prepare_azure_operation()
        if provider == "gemini":
            requested_voice = voice_id if voice_id is not None else self.voice_var.get()
            # History proof applies only to the job it came from; a new
            # import/topic must not inherit a stale recorded voice.
            if recorded_provider is None and getattr(
                self, "_current_draft_job_id", None
            ) and self._current_draft_job_id == getattr(
                self, "_history_voice_job_id", None
            ):
                recorded_provider = getattr(
                    self, "_history_recorded_provider", None
                )
            actual_voice, fallback_from = self.runner.resolve_gemini_voice(
                requested_voice, recorded_provider=recorded_provider
            )
            # When the dropdown already shows the fallback selection,
            # resolve() sees a valid Gemini voice; the history context
            # still names the original voice that is being replaced.
            if fallback_from is None and recorded_provider is not None and getattr(
                self, "_current_draft_job_id", None
            ) == getattr(self, "_history_voice_job_id", None):
                history_fallback = self._history_gemini_fallback_from()
                if history_fallback and history_fallback != actual_voice:
                    fallback_from = history_fallback
            calls = self.runner.gemini_paid_call_count(
                text,
                voice_id=requested_voice,
                recorded_provider=recorded_provider,
                job_id=job_id,
                segment_texts=segment_texts,
                processing_mode=processing_mode,
                draft_text=draft_text,
            )
            return self._prepare_gemini_operation(
                calls, voice_id=actual_voice, fallback_from=fallback_from
            )
        return True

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
        if self._current_draft_job_id and self._draft_dirty:
            if not self._persist_draft(
                self._current_draft_job_id,
                self.input_text.get("1.0", "end-1c"),
                allow_discard_completed=True,
            ):
                self.status_var.set("草稿儲存失敗，視窗保持開啟；請先複製文字或重試儲存。")
                return
        self._destroy_root()

    def _destroy_root(self) -> None:
        self._closing = True
        self.root.destroy()


def launch() -> None:
    root = Tk()
    MainWindow(root)
    root.mainloop()
