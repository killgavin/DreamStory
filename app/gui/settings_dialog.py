"""Settings form for non-secret preferences and explicit environment key management."""

from __future__ import annotations

import os
import queue
import threading
from dataclasses import replace
from tkinter import BooleanVar, Canvas, DoubleVar, Listbox, StringVar, filedialog, messagebox, ttk, Toplevel
from urllib.parse import urlsplit

from app.config.azure_regions import AZURE_REGION_CHOICES, region_display, region_slug
from app.config.paths import DreamStoryPaths
from app.config.settings import (
    BACKGROUND_MUSIC_VOLUME_DB_MAX,
    BACKGROUND_MUSIC_VOLUME_DB_MIN,
    AppSettings,
    SettingsError,
    parse_duration_options,
    save_settings,
    validate_environment_variable_name,
)
from app.llm.adapter import LLMError, OpenAICompatibleAdapter, RemoteAuthorization
from app.security.azure_speech_credentials import (
    AZURE_ENVIRONMENT_VARIABLE,
    AzureSpeechCredentialResolver,
    resolve_azure_region,
)
from app.security.environment_variables import (
    EnvironmentVariableError,
    clear_user_environment_variable,
    save_user_environment_variable,
)
from app.security.llm_credentials import (
    LLM_ENVIRONMENT_VARIABLE,
    LLMCredentialResolver,
)
from app.tts.errors import TTSError, network_error_category
from app.security.gemini_credentials import GEMINI_ENVIRONMENT_VARIABLE
from app.voice_samples.dialog import VoiceSampleDialog, voice_sample_diag
from app.tts.providers import GEMINI_VOICES, AzureTTSAdapter, AzureVoice, verify_gemini_api_key


TTS_PROVIDER_CHOICES = ("azure", "gemini", "mock")

MOCK_PROVIDER_NOTICE = (
    "mock 為離線測試用提示音，不含故事朗讀，也不會呼叫 Azure、不需要 Key 與 Region；"
    "僅供流程測試，不可作為語音品質驗收。"
)
AZURE_PROVIDER_NOTICE = (
    "azure 為 Azure Speech；產生語音前會確認 F0 免費額度，"
    "新增費用上限 NT$0，未知或超出額度一律停止。"
)
GEMINI_PROVIDER_NOTICE = (
    "gemini 為付費 API（Gemini 3.8 Flash TTS，整篇一次生成）；"
    "產生語音前會跳費用確認，Cloud 抵免額是否適用或足夠不保證，不宣稱 NT$0。"
)


def provider_notice(provider: str) -> str:
    if provider == "mock":
        return MOCK_PROVIDER_NOTICE
    if provider == "gemini":
        return GEMINI_PROVIDER_NOTICE
    return AZURE_PROVIDER_NOTICE

def gemini_key_verify_status(result: str, value: object = None) -> str:
    """Wording boundary for the read-only Gemini key check.

    Listing models only proves the key authenticated (and whether the
    TTS model is listed); it does not prove quota, billing, synthesis
    permission, or voice availability, and a failure does not by itself
    identify the cause.
    """
    if result == "listed":
        return (
            "Gemini Key 可認證，模型清單含 Gemini 3.8 Flash TTS；"
            "此唯讀檢查不保證額度／帳務或實際合成成功。記得按憑證列「儲存」保存 Key。"
        )
    if result == "unlisted":
        return (
            "Gemini Key 可認證，但模型清單未含 Gemini 3.8 Flash TTS；"
            "可能是專案權限或模型可用性問題，尚未驗證實際合成。"
        )
    detail = f"詳細：{value}。" if isinstance(value, str) and value else ""
    return (
        "Gemini Key 驗證未通過；無法據此判定是 Key 錯誤、API 未啟用、"
        f"權限或網路問題。{detail}"
    )


def is_loopback_url(base_url: str) -> bool:
    try:
        parsed = urlsplit(base_url)
        return parsed.scheme in {"http", "https"} and parsed.hostname in {"localhost", "127.0.0.1", "::1"}
    except ValueError:
        return False


class SettingsDialog:
    def __init__(
        self,
        parent,
        paths: DreamStoryPaths,
        settings: AppSettings,
        on_saved,
        *,
        azure_transport=None,
        gemini_transport=None,
    ) -> None:
        self.paths = paths
        self.settings = settings
        self.azure_transport = azure_transport
        self.gemini_transport = gemini_transport
        self._provider_widgets: list[tuple[object, frozenset, dict]] = []
        self.on_saved = on_saved
        self.window = Toplevel(parent)
        self.window.title("DreamStory 設定")
        self.window.transient(parent)
        self.window.resizable(True, True)
        screen_width = self.window.winfo_screenwidth()
        screen_height = self.window.winfo_screenheight()
        width = min(760, max(520, screen_width - 80))
        height = min(920, max(420, screen_height - 80))
        x = max(0, (screen_width - width) // 2)
        y = max(0, (screen_height - height) // 2)
        self.window.geometry(f"{width}x{height}+{x}+{y}")
        self.window.minsize(min(560, width), min(420, height))
        self.test_events: queue.Queue[tuple[str, object]] = queue.Queue()
        self.testing = False
        self._closed = False
        self._voice_sample_dialog: VoiceSampleDialog | None = None
        self._poll_test_id: str | None = None
        self._available_voices: tuple[AzureVoice, ...] = ()

        self.base_url = StringVar(value=settings.llm.base_url)
        self.llm_model = StringVar(value=settings.llm.model)
        self.llm_key_env_name = StringVar(value=settings.llm.api_key_env_var)
        self.llm_key = StringVar(value=os.environ.get(settings.llm.api_key_env_var, ""))
        self.llm_key_visible = BooleanVar(value=False)
        self.azure_region = StringVar(value=settings.tts.region)
        self.azure_key_env_name = StringVar(value=settings.tts.api_key_env_var)
        self.azure_key = StringVar(value=os.environ.get(settings.tts.api_key_env_var, ""))
        self.azure_key_visible = BooleanVar(value=False)
        self.gemini_key_env_name = StringVar(value=settings.tts.gemini_api_key_env_var)
        self.gemini_key = StringVar(value=os.environ.get(settings.tts.gemini_api_key_env_var, ""))
        self.gemini_key_visible = BooleanVar(value=False)
        self.gemini_voice = StringVar(value=settings.tts.gemini_voice_id)
        self.azure_voice_selected = StringVar(value=settings.tts.voice_id)
        self.azure_provider = StringVar(value=settings.tts.provider)
        # Both providers stay selectable: "mock" is an offline fixture used for
        # end-to-end flow testing, "azure" is the production provider. The
        # notice below the dropdown explains what mock does and does not do.
        self.provider_notice = StringVar(value=provider_notice(settings.tts.provider))
        self.duration_options = StringVar(value="|".join(str(item) for item in settings.story.duration_options_min))
        # Show the effective default when the JSON setting remains empty.
        self.output_dir = StringVar(value=settings.output_dir or str(paths.default_output_dir))
        self.background_music = BooleanVar(value=settings.audio.background_music_enabled)
        self.background_music_volume = DoubleVar(value=settings.audio.background_music_volume_db)
        self.background_music_volume_label = StringVar()
        self.sentence_prosody = BooleanVar(value=settings.audio.sentence_prosody_enabled)
        self.prosody_contour = BooleanVar(value=settings.audio.prosody_contour_enabled)
        self._refresh_background_music_volume_label()
        self.status = StringVar(value="API Key 只保存在 Windows 使用者環境變數；一般設定儲存不會儲存 Key。")
        self.model_options: tuple[str, ...] = ()
        self.llm_key_env_name.trace_add("write", lambda *_: self._refresh_environment_key("llm"))
        self.azure_key_env_name.trace_add("write", lambda *_: self._refresh_environment_key("azure"))
        self.gemini_key_env_name.trace_add("write", lambda *_: self._refresh_environment_key("gemini"))
        frame = ttk.Frame(self.window, padding=12)
        frame.grid(row=0, column=0, sticky="nsew")
        self.window.columnconfigure(0, weight=1)
        self.window.rowconfigure(0, weight=1)
        frame.columnconfigure(0, weight=1)
        frame.rowconfigure(0, weight=1)

        content = ttk.Frame(frame)
        content.grid(row=0, column=0, sticky="nsew")
        content.columnconfigure(0, weight=1)
        content.rowconfigure(0, weight=1)
        self.scroll_canvas = Canvas(content, highlightthickness=0)
        self.scroll_canvas.grid(row=0, column=0, sticky="nsew")
        scrollbar = ttk.Scrollbar(content, orient="vertical", command=self.scroll_canvas.yview)
        scrollbar.grid(row=0, column=1, sticky="ns")
        self.scroll_canvas.configure(yscrollcommand=scrollbar.set)
        scroll_frame = ttk.Frame(self.scroll_canvas)
        scroll_window = self.scroll_canvas.create_window((0, 0), window=scroll_frame, anchor="nw")
        scroll_frame.bind(
            "<Configure>",
            lambda _event: self.scroll_canvas.configure(scrollregion=self.scroll_canvas.bbox("all")),
        )
        self.scroll_canvas.bind(
            "<Configure>",
            lambda event: self.scroll_canvas.itemconfigure(scroll_window, width=event.width),
        )
        self._scroll_binding_tag = f"DreamStorySettingsScroll{id(self)}"

        def add_scroll_binding(widget) -> None:
            widget.bindtags((self._scroll_binding_tag, *widget.bindtags()))
            for child in widget.winfo_children():
                add_scroll_binding(child)

        self.window.bind_class(self._scroll_binding_tag, "<MouseWheel>", self._scroll_settings_content)

        llm = ttk.LabelFrame(scroll_frame, text="LLM", padding=8)
        llm.grid(row=0, column=0, columnspan=2, sticky="ew", pady=(0, 8))
        scroll_frame.columnconfigure(0, weight=1)
        llm.columnconfigure(1, weight=1)
        ttk.Label(llm, text="API Base URL").grid(row=0, column=0, sticky="w", padx=(0, 8), pady=3)
        ttk.Entry(llm, textvariable=self.base_url).grid(row=0, column=1, columnspan=3, sticky="ew", pady=3)
        ttk.Label(llm, text="Model").grid(row=1, column=0, sticky="w", padx=(0, 8), pady=3)
        self.model_combo = ttk.Combobox(llm, textvariable=self.llm_model, values=(), width=48)
        self.model_combo.grid(row=1, column=1, columnspan=2, sticky="ew", pady=3)
        ttk.Button(llm, text="連線測試並載入模型清單", command=self._get_llm_models).grid(
            row=1, column=3, padx=(6, 0)
        )

        tts = ttk.LabelFrame(scroll_frame, text="TTS 連線", padding=8)
        tts.grid(row=1, column=0, columnspan=2, sticky="ew", pady=(0, 8))
        tts.columnconfigure(1, weight=1)
        ttk.Label(tts, text="Provider").grid(row=0, column=0, sticky="w", padx=(0, 8), pady=3)
        self.provider_combo = ttk.Combobox(
            tts,
            textvariable=self.azure_provider,
            state="readonly",
            values=TTS_PROVIDER_CHOICES,
            width=18,
        )
        self.provider_combo.grid(row=0, column=1, sticky="w", pady=3)
        self.provider_combo.bind("<<ComboboxSelected>>", self._on_provider_changed)
        provider_notice_label = ttk.Label(
            tts, textvariable=self.provider_notice, foreground="#b45309", wraplength=520
        )
        provider_notice_label.grid(row=1, column=1, columnspan=3, sticky="ew", pady=3)
        provider_notice_label.bind(
            "<Configure>",
            lambda event: provider_notice_label.configure(
                wraplength=max(160, event.width - 4)
            ),
        )
        azure_region_label = ttk.Label(tts, text="Azure Speech Region")
        azure_region_label.grid(row=2, column=0, sticky="w", padx=(0, 8), pady=3)
        region_select = ttk.Frame(tts)
        region_select.grid(row=2, column=1, columnspan=3, sticky="ew", pady=3)
        self._register_provider_widget(azure_region_label, {"azure"})
        self._register_provider_widget(region_select, {"azure"})
        region_select.columnconfigure(0, weight=1)
        self.region_combo = ttk.Combobox(
            region_select,
            state="readonly",
            values=(region_display(""), *(label for _slug, label in AZURE_REGION_CHOICES)),
            width=34,
        )
        self.region_combo.grid(row=0, column=0, sticky="ew")
        # Unset stays unset: opening settings must not silently pick
        # eastasia and persist it on save.
        self.region_combo.set(region_display(self.azure_region.get()))
        self.azure_region.set(region_slug(self.region_combo.get()))
        self.region_combo.bind(
            "<<ComboboxSelected>>",
            lambda _event: self.azure_region.set(region_slug(self.region_combo.get())),
        )
        gemini_voice_label = ttk.Label(tts, text="Gemini 聲線")
        gemini_voice_label.grid(row=3, column=0, sticky="w", padx=(0, 8), pady=3)
        gemini_voice_row = ttk.Frame(tts)
        gemini_voice_row.grid(row=3, column=1, sticky="w", pady=3)
        self.gemini_voice_combo = ttk.Combobox(
            gemini_voice_row,
            textvariable=self.gemini_voice,
            values=GEMINI_VOICES,
            width=18,
        )
        self.gemini_voice_combo.grid(row=0, column=0, sticky="w")
        self.gemini_voice_sample_button = ttk.Button(
            gemini_voice_row, text="範例聆聽",
            command=lambda: self._open_voice_samples("gemini"),
        )
        self.gemini_voice_sample_button.grid(row=0, column=1, sticky="w", padx=(6, 0))
        gemini_voice_note = ttk.Label(
            tts, text="預建聲線下拉；也可輸入延伸聲線 ID。與 Azure 聲線分開保存。",
            foreground="#b45309", wraplength=520,
        )
        gemini_voice_note.grid(row=4, column=1, columnspan=3, sticky="ew", pady=3)
        gemini_voice_note.bind(
            "<Configure>",
            lambda event: gemini_voice_note.configure(
                wraplength=max(160, event.width - 4)
            ),
        )
        self.gemini_key_verify_button = ttk.Button(
            tts, text="驗證 Gemini Key（唯讀查模型，不合成）", command=self._verify_gemini_key
        )
        self.gemini_key_verify_button.grid(row=5, column=1, columnspan=3, sticky="ew", pady=3)
        for _widget in (gemini_voice_label, gemini_voice_row, gemini_voice_note,
                        self.gemini_key_verify_button):
            self._register_provider_widget(_widget, {"gemini"})

        credentials = ttk.LabelFrame(scroll_frame, text="憑證管理（Windows 使用者環境變數）", padding=8)
        credentials.grid(row=2, column=0, columnspan=2, sticky="ew", pady=(0, 8))
        credentials.columnconfigure(2, weight=1)
        for column, heading in enumerate(("服務", "環境變數名稱", "值", "顯示", "儲存", "清除")):
            ttk.Label(credentials, text=heading).grid(
                row=0, column=column, sticky="w", padx=(0, 8), pady=(0, 2)
            )
        ttk.Label(credentials, text="LLM").grid(row=1, column=0, sticky="w", padx=(0, 8), pady=3)
        ttk.Entry(credentials, textvariable=self.llm_key_env_name, width=20).grid(row=1, column=1, sticky="ew", pady=3)
        self.llm_key_entry = ttk.Entry(credentials, textvariable=self.llm_key, show="*")
        self.llm_key_entry.grid(row=1, column=2, sticky="ew", padx=(6, 0), pady=3)
        ttk.Checkbutton(
            credentials,
            text="",
            variable=self.llm_key_visible,
            command=lambda: self._apply_key_visibility("llm"),
        ).grid(row=1, column=3, padx=(6, 0))
        ttk.Button(credentials, text="儲存", command=lambda: self._save_environment_key("llm")).grid(
            row=1, column=4, padx=(6, 0)
        )
        ttk.Button(credentials, text="清除", command=lambda: self._clear_environment_key("llm")).grid(
            row=1, column=5, padx=(6, 0)
        )
        azure_cred_label = ttk.Label(credentials, text="Azure")
        azure_cred_label.grid(row=2, column=0, sticky="w", padx=(0, 8), pady=3)
        azure_cred_env = ttk.Entry(credentials, textvariable=self.azure_key_env_name, width=20)
        azure_cred_env.grid(row=2, column=1, sticky="ew", pady=3)
        self.azure_key_entry = ttk.Entry(credentials, textvariable=self.azure_key, show="*")
        self.azure_key_entry.grid(row=2, column=2, sticky="ew", padx=(6, 0), pady=3)
        azure_cred_show = ttk.Checkbutton(
            credentials,
            text="",
            variable=self.azure_key_visible,
            command=lambda: self._apply_key_visibility("azure"),
        )
        azure_cred_show.grid(row=2, column=3, padx=(6, 0))
        azure_cred_save = ttk.Button(credentials, text="儲存", command=lambda: self._save_environment_key("azure"))
        azure_cred_save.grid(row=2, column=4, padx=(6, 0))
        azure_cred_clear = ttk.Button(credentials, text="清除", command=lambda: self._clear_environment_key("azure"))
        azure_cred_clear.grid(row=2, column=5, padx=(6, 0))
        for _widget in (azure_cred_label, azure_cred_env, self.azure_key_entry,
                        azure_cred_show, azure_cred_save, azure_cred_clear):
            self._register_provider_widget(_widget, {"azure"})
        gemini_cred_label = ttk.Label(credentials, text="Gemini")
        gemini_cred_label.grid(row=3, column=0, sticky="w", padx=(0, 8), pady=3)
        gemini_cred_env = ttk.Entry(credentials, textvariable=self.gemini_key_env_name, width=20)
        gemini_cred_env.grid(row=3, column=1, sticky="ew", pady=3)
        self.gemini_key_entry = ttk.Entry(credentials, textvariable=self.gemini_key, show="*")
        self.gemini_key_entry.grid(row=3, column=2, sticky="ew", padx=(6, 0), pady=3)
        gemini_cred_show = ttk.Checkbutton(
            credentials,
            text="",
            variable=self.gemini_key_visible,
            command=lambda: self._apply_key_visibility("gemini"),
        )
        gemini_cred_show.grid(row=3, column=3, padx=(6, 0))
        gemini_cred_save = ttk.Button(credentials, text="儲存", command=lambda: self._save_environment_key("gemini"))
        gemini_cred_save.grid(row=3, column=4, padx=(6, 0))
        gemini_cred_clear = ttk.Button(credentials, text="清除", command=lambda: self._clear_environment_key("gemini"))
        gemini_cred_clear.grid(row=3, column=5, padx=(6, 0))
        for _widget in (gemini_cred_label, gemini_cred_env, self.gemini_key_entry,
                        gemini_cred_show, gemini_cred_save, gemini_cred_clear):
            self._register_provider_widget(_widget, {"gemini"})

        voices = ttk.LabelFrame(scroll_frame, text="聲線管理（Azure）", padding=8)
        # Story output (incl. background volume) comes before the tall Azure
        # voice-management block so it is not pushed below the fold.
        voices.grid(row=4, column=0, columnspan=2, sticky="ew", pady=(0, 8))
        self._register_provider_widget(voices, {"azure"})
        voices.columnconfigure(1, weight=1)
        ttk.Button(voices, text="取得 Azure 聲線清單（含連線測試）", command=self._get_azure_voices).grid(
            row=0, column=0, columnspan=2, sticky="w", pady=(0, 5)
        )
        self.azure_voice_sample_button = ttk.Button(
            voices, text="範例聆聽", command=lambda: self._open_voice_samples("azure")
        )
        self.azure_voice_sample_button.grid(row=0, column=2, sticky="w", padx=(6, 0), pady=(0, 5))
        ttk.Label(voices, text="Azure zh-TW 聲線").grid(row=1, column=0, sticky="nw", padx=(0, 8))
        self.available_voice_list = Listbox(voices, selectmode="extended", height=4, exportselection=False)
        self.available_voice_list.grid(row=1, column=1, sticky="ew", pady=3)
        ttk.Button(voices, text="加入候選 →", command=self._add_selected_voices).grid(row=1, column=2, padx=6)
        ttk.Label(voices, text="已儲存候選").grid(row=2, column=0, sticky="nw", padx=(0, 8))
        self.candidate_voice_list = Listbox(voices, selectmode="extended", height=3, exportselection=False)
        self.candidate_voice_list.grid(row=2, column=1, sticky="ew", pady=3)
        ttk.Button(voices, text="移除選取", command=self._remove_selected_voices).grid(row=2, column=2, padx=6)
        manual = ttk.Frame(voices)
        manual.grid(row=3, column=1, sticky="ew", pady=(3, 5))
        self.manual_voice_id = StringVar()
        ttk.Entry(manual, textvariable=self.manual_voice_id).grid(row=0, column=0, sticky="ew")
        manual.columnconfigure(0, weight=1)
        ttk.Button(manual, text="新增手動聲線 ID", command=self._add_manual_voice).grid(row=0, column=1, padx=(6, 0))
        for voice in settings.tts.voice_candidates:
            self.candidate_voice_list.insert("end", voice)

        story = ttk.LabelFrame(scroll_frame, text="故事輸出設定", padding=8)
        story.grid(row=3, column=0, columnspan=2, sticky="ew", pady=(0, 8))
        story.columnconfigure(1, weight=1)
        ttk.Label(story, text="時長清單（分鐘，以 | 分隔）").grid(row=0, column=0, sticky="w", padx=(0, 8), pady=3)
        ttk.Entry(story, textvariable=self.duration_options).grid(row=0, column=1, sticky="ew", pady=3)
        ttk.Label(story, text="輸出目錄").grid(row=1, column=0, sticky="w", padx=(0, 8), pady=3)
        output = ttk.Frame(story)
        output.grid(row=1, column=1, sticky="ew", pady=3)
        output.columnconfigure(0, weight=1)
        ttk.Entry(output, textvariable=self.output_dir).grid(row=0, column=0, sticky="ew")
        ttk.Button(output, text="瀏覽…", command=self._choose_output).grid(row=0, column=1, padx=(6, 0))
        ttk.Checkbutton(
            story, text="背景音樂（本機產生，混在旁白下方）", variable=self.background_music,
            command=self._refresh_background_music_volume_state,
        ).grid(row=2, column=1, sticky="w", pady=3)
        ttk.Label(story, text="背景音量").grid(row=3, column=0, sticky="w", padx=(0, 8), pady=3)
        volume_row = ttk.Frame(story)
        volume_row.grid(row=3, column=1, sticky="ew", pady=3)
        volume_row.columnconfigure(0, weight=1)
        self.background_music_volume_scale = ttk.Scale(
            volume_row,
            from_=BACKGROUND_MUSIC_VOLUME_DB_MIN,
            to=BACKGROUND_MUSIC_VOLUME_DB_MAX,
            orient="horizontal",
            variable=self.background_music_volume,
            command=self._on_background_music_volume_changed,
        )
        self.background_music_volume_scale.grid(row=0, column=0, sticky="ew")
        ttk.Label(volume_row, textvariable=self.background_music_volume_label).grid(
            row=0, column=1, sticky="w", padx=(8, 0)
        )
        self._refresh_background_music_volume_state()
        prosody_check = ttk.Checkbutton(
            story, text="句級朗讀韻律（定稿後多一次 LLM 標註，句內語速起伏）",
            variable=self.sentence_prosody,
        )
        prosody_check.grid(row=4, column=1, sticky="w", pady=3)
        self._register_provider_widget(prosody_check, {"azure", "mock"})
        contour_check = ttk.Checkbutton(
            story, text="音高輪廓 contour（實驗，預設關閉）",
            variable=self.prosody_contour,
        )
        contour_check.grid(row=5, column=1, sticky="w", pady=3)
        self._register_provider_widget(contour_check, {"azure"})

        add_scroll_binding(scroll_frame)

        footer = ttk.Frame(frame)
        footer.grid(row=1, column=0, sticky="ew", pady=(8, 0))
        footer.columnconfigure(0, weight=1)
        status_label = ttk.Label(footer, textvariable=self.status, wraplength=700)
        status_label.grid(row=0, column=0, sticky="ew", pady=(0, 8))
        status_label.bind(
            "<Configure>",
            lambda event: status_label.configure(wraplength=max(160, event.width - 4)),
        )
        buttons = ttk.Frame(footer)
        buttons.grid(row=1, column=0, sticky="e")
        ttk.Button(buttons, text="儲存設定", command=self._save).grid(row=0, column=0, padx=(0, 8))
        ttk.Button(buttons, text="關閉", command=self._close).grid(row=0, column=1)
        self._refresh_provider_visibility()
        self.window.protocol("WM_DELETE_WINDOW", self._close)
        self._poll_test_id = self.window.after(100, self._poll_test_events)

    def _set_key_var(self, service: str) -> tuple[StringVar, StringVar, str]:
        if service == "llm":
            return self.llm_key_env_name, self.llm_key, LLM_ENVIRONMENT_VARIABLE
        if service == "gemini":
            return self.gemini_key_env_name, self.gemini_key, GEMINI_ENVIRONMENT_VARIABLE
        return self.azure_key_env_name, self.azure_key, AZURE_ENVIRONMENT_VARIABLE

    def _refresh_environment_key(self, service: str) -> None:
        name_var, key_var, _default_name = self._set_key_var(service)
        name = name_var.get().strip()
        if not name:
            key_var.set("")
            return
        key_var.set(os.environ.get(name, ""))

    def _apply_key_visibility(self, service: str) -> None:
        if service == "llm":
            self.llm_key_entry.configure(show="" if self.llm_key_visible.get() else "*")
        elif service == "gemini":
            self.gemini_key_entry.configure(show="" if self.gemini_key_visible.get() else "*")
        else:
            self.azure_key_entry.configure(show="" if self.azure_key_visible.get() else "*")

    def _save_environment_key(self, service: str) -> None:
        name_var, key_var, _default_name = self._set_key_var(service)
        try:
            name = validate_environment_variable_name(name_var.get().strip())
            save_user_environment_variable(name, key_var.get())
        except (SettingsError, EnvironmentVariableError):
            self.status.set("環境變數儲存失敗；請確認名稱及 Windows 使用者環境變數權限。")
            return
        self.status.set(f"已儲存 {name} 至 Windows 使用者環境變數，並更新目前程序。")

    def _clear_environment_key(self, service: str) -> None:
        name_var, key_var, _default_name = self._set_key_var(service)
        try:
            name = validate_environment_variable_name(name_var.get().strip())
            clear_user_environment_variable(name)
        except (SettingsError, EnvironmentVariableError):
            self.status.set("環境變數清除失敗；請確認名稱及 Windows 使用者環境變數權限。")
            return
        key_var.set("")
        self.status.set(
            f"已清除 {name} 的使用者層與目前程序值；同名 Machine 環境變數不會被清除，重新啟動後可能再次取得。"
        )

    def _build_llm_settings(self) -> tuple[object, RemoteAuthorization, bool]:
        base_url = self.base_url.get().strip()
        name = validate_environment_variable_name(self.llm_key_env_name.get().strip())
        parsed = urlsplit(base_url)
        llm_settings = replace(
            self.settings.llm,
            base_url=base_url,
            model=self.llm_model.get().strip() or self.settings.llm.model,
            api_key_env_var=name,
            allow_remote=True,
        )
        target_host = parsed.hostname or ""
        is_remote = not is_loopback_url(base_url)
        if is_remote and parsed.scheme != "https":
            raise SettingsError("remote LLM URL must use HTTPS")
        key = LLMCredentialResolver(environment_variable_name=name).resolve()
        if key is None:
            raise SettingsError("LLM environment key is not configured")
        if is_remote:
            confirmed = messagebox.askyesno(
                "確認遠端 LLM 連線",
                f"此請求會將環境變數 {name} 的 Key 傳送至 {target_host}，且只呼叫 /models。\n\n"
                "只有在已核實符合 NT$0 費用與額度政策時才繼續。是否繼續？",
                parent=self.window,
                default="no",
            )
            if not confirmed:
                raise InterruptedError("cancelled")
        authorization = RemoteAuthorization(True, target_host, True, 0, 0)
        return llm_settings, authorization, is_remote

    def _start_llm_models_request(self, kind: str) -> None:
        if self.testing:
            return
        try:
            llm_settings, authorization, is_remote = self._build_llm_settings()
        except InterruptedError:
            self.status.set("已取消 LLM 請求；未送出連線。")
            return
        except Exception as exc:
            if isinstance(exc, SettingsError):
                if "HTTPS" in str(exc):
                    self.status.set("遠端 LLM 必須使用 HTTPS；尚未連線。")
                else:
                    self.status.set("LLM 設定或環境變數 Key 無效；尚未連線。")
            else:
                self.status.set("LLM Base URL 或連線設定無效；尚未連線。")
            return
        resolver = LLMCredentialResolver(environment_variable_name=llm_settings.api_key_env_var)
        adapter = OpenAICompatibleAdapter(llm_settings, credential_resolver=resolver)
        target_host = urlsplit(llm_settings.base_url).hostname or ""
        self.testing = True
        self.status.set(f"正在背景向 {target_host} 查詢 /models…")

        def check() -> None:
            try:
                models = adapter.list_models(authorization=authorization)
                self.test_events.put((f"{kind}-ok", (models, target_host, is_remote)))
            except (LLMError, OSError, TimeoutError):
                self.test_events.put((f"{kind}-error", (target_host, is_remote)))
            except Exception:
                self.test_events.put((f"{kind}-error", (target_host, is_remote)))

        threading.Thread(target=check, name=f"dreamstory-llm-{kind}", daemon=True).start()

    def _get_llm_models(self) -> None:
        self._start_llm_models_request("llm-models")

    def _azure_adapter(self) -> AzureTTSAdapter:
        region = resolve_azure_region(self.azure_region.get())
        name = validate_environment_variable_name(self.azure_key_env_name.get().strip())
        if not region:
            raise SettingsError("Azure Speech region is invalid")
        if AzureSpeechCredentialResolver(environment_variable_name=name).resolve() is None:
            raise SettingsError("Azure Speech environment key is not configured")
        confirmed = messagebox.askyesno(
            "確認 Azure Speech 連線",
            "此請求只讀取 Azure Speech 聲線清單，不會送出合成文字。是否繼續？",
            parent=self.window,
            default="no",
        )
        if not confirmed:
            raise InterruptedError("cancelled")
        resolver = AzureSpeechCredentialResolver(environment_variable_name=name)
        return AzureTTSAdapter(region, key_provider=resolver.current_key, transport=self.azure_transport)

    def _get_azure_voices(self) -> None:
        if self.testing:
            return
        try:
            adapter = self._azure_adapter()
        except InterruptedError:
            self.status.set("已取消 Azure 聲線清單取得；未送出請求。")
            return
        except Exception:
            self.status.set("請確認 Azure Speech Region 與環境變數 Key；尚未取得聲線。")
            return
        self.testing = True
        self.status.set("正在背景取得 Azure zh-TW 聲線清單…")

        def fetch() -> None:
            try:
                voices = tuple(voice for voice in adapter.list_voices() if voice.locale.lower() == "zh-tw")
                self.test_events.put(("azure-voices-ok", voices))
            except TTSError as exc:
                # detail is a fixed safe category/status string (network vs
                # server), never exception text, keys or response bodies.
                self.test_events.put(("azure-voices-error", exc.detail))
            except (OSError, TimeoutError) as exc:
                self.test_events.put(
                    ("azure-voices-error", f"Azure Speech network error ({network_error_category(exc)})")
                )
            except Exception:
                self.test_events.put(("azure-voices-error", None))

        threading.Thread(target=fetch, name="dreamstory-azure-voice-list", daemon=True).start()

    def _add_selected_voices(self) -> None:
        selected = self.available_voice_list.curselection()
        current = {self.candidate_voice_list.get(index) for index in range(self.candidate_voice_list.size())}
        for index in selected:
            voice = self._available_voices[index]
            if voice.short_name not in current:
                self.candidate_voice_list.insert("end", voice.short_name)
                current.add(voice.short_name)

    def _add_manual_voice(self) -> None:
        voice_id = self.manual_voice_id.get().strip()
        if not voice_id or any(ord(char) < 32 for char in voice_id):
            self.status.set("請輸入有效的聲線 ID。")
            return
        current = {self.candidate_voice_list.get(index) for index in range(self.candidate_voice_list.size())}
        if voice_id not in current:
            self.candidate_voice_list.insert("end", voice_id)
        self.manual_voice_id.set("")

    def _remove_selected_voices(self) -> None:
        for index in reversed(self.candidate_voice_list.curselection()):
            self.candidate_voice_list.delete(index)
        if self.candidate_voice_list.size() == 0:
            self.status.set("至少保留一個聲線候選。")

    def _poll_test_events(self) -> None:
        if self._closed:
            return
        try:
            while True:
                kind, value = self.test_events.get_nowait()
                self.testing = False
                if kind == "llm-models-ok":
                    models, host, _is_remote = value
                    self.model_options = tuple(models)
                    self.model_combo.configure(values=self.model_options)
                    self.status.set(f"LLM 連線成功（{host}）；已取得 {len(models)} 個模型選項，目前模型選擇未變更。")
                elif kind == "llm-models-error":
                    host, _is_remote = value
                    self.status.set(f"LLM 連線測試失敗（{host}）；原模型選項與選擇已保留。")
                elif kind == "azure-voices-ok":
                    self._available_voices = tuple(value)
                    self.available_voice_list.delete(0, "end")
                    for voice in self._available_voices:
                        self.available_voice_list.insert("end", f"{voice.short_name} — {voice.local_name}")
                    self.status.set(f"Azure Speech 連線成功；已取得 {len(self._available_voices)} 個 zh-TW 聲線，選取後加入候選。")
                elif kind == "gemini-key-ok":
                    self.status.set(gemini_key_verify_status("listed" if value else "unlisted"))
                elif kind == "gemini-key-error":
                    self.status.set(gemini_key_verify_status("error", value))
                elif kind == "azure-voices-error":
                    detail = f"詳細：{value}。" if isinstance(value, str) and value else ""
                    self.status.set(f"Azure Speech 連線測試或聲線清單取得失敗；既有候選清單保留。{detail}")
        except queue.Empty:
            pass
        try:
            if not self._closed and self.window.winfo_exists():
                self._poll_test_id = self.window.after(100, self._poll_test_events)
        except Exception:
            self._closed = True

    def _choose_output(self) -> None:
        selected = filedialog.askdirectory(parent=self.window, initialdir=self.output_dir.get() or str(self.paths.default_output_dir))
        if selected:
            self.output_dir.set(selected)

    def _register_provider_widget(self, widget, providers) -> None:
        """Remember a widget's grid slot so provider switching can hide it.

        Layout is intentionally untouched: irrelevant fields are only
        grid_remove()d and restored to their original slot.
        """
        self._provider_widgets.append((widget, frozenset(providers), dict(widget.grid_info())))

    def _refresh_provider_visibility(self) -> None:
        provider = self.azure_provider.get()
        for widget, providers, info in getattr(self, "_provider_widgets", []):
            if provider in providers:
                widget.grid(**info)
            else:
                widget.grid_remove()

    def _on_provider_changed(self, *_args: object) -> None:
        """Explain the selected provider and hide irrelevant fields."""
        self.provider_notice.set(provider_notice(self.azure_provider.get()))
        self._refresh_provider_visibility()

    def _open_voice_samples(self, provider: str) -> None:
        """Open the shared sample-listening window (all three sections).

        ``provider`` only records which button opened it; selection is
        routed back to the matching provider's field either way.
        """

        def on_select(selected_provider: str, voice_id: str) -> None:
            # Cross-provider picks update the hidden section; say so, or
            # the user sees no change on the visible settings page.
            note = (
                ""
                if selected_provider == self.azure_provider.get()
                else "（目前畫面顯示的是另一供應商，切換後可見）"
            )
            if selected_provider == "gemini":
                self.gemini_voice.set(voice_id)
                self.status.set(
                    f"Gemini 聲線已選用 {voice_id}；按「儲存設定」後生效。{note}"
                )
            else:
                self.azure_voice_selected.set(voice_id)
                current_candidates = [
                    self.candidate_voice_list.get(index)
                    for index in range(self.candidate_voice_list.size())
                ]
                if voice_id not in current_candidates:
                    self.candidate_voice_list.insert("end", voice_id)
                    current_candidates.append(voice_id)
                index = current_candidates.index(voice_id)
                self.candidate_voice_list.selection_clear(0, "end")
                self.candidate_voice_list.selection_set(index)
                self.candidate_voice_list.see(index)
                self.status.set(
                    f"Azure 聲線已選用 {voice_id}；按「儲存設定」後生效。{note}"
                )

        current = {
            "gemini": self.gemini_voice.get().strip(),
            "azure": self.azure_voice_selected.get().strip(),
        }
        voice_sample_diag(f"settings button clicked provider={provider}")
        existing = getattr(self, "_voice_sample_dialog", None)
        if (
            existing is not None
            and not existing._closed
            and existing.window.winfo_exists()
        ):
            voice_sample_diag("reusing existing dialog, bring to front")
            existing.bring_to_front(current, provider=provider)
            return
        self._voice_sample_dialog = None
        try:
            self._voice_sample_dialog = VoiceSampleDialog(
                self.window,
                current_voices=current,
                on_select=on_select,
                initial_provider=provider,
                on_close=lambda: setattr(self, "_voice_sample_dialog", None),
            )
        except Exception as exc:
            import traceback

            voice_sample_diag(
                "open failed:\n" + "".join(traceback.format_exception(exc))
            )
            # A Tk callback exception only reaches stderr, invisible in
            # the GUI: the button would look dead. Surface it instead.
            self._voice_sample_dialog = None
            self.status.set(f"範例聆聽視窗開啟失敗：{exc}")
            messagebox.showerror(
                "範例聆聽", f"視窗開啟失敗：{exc}", parent=self.window
            )

    def _verify_gemini_key(self) -> None:
        """Read-only key check: list models, never synthesize (no paid call)."""
        if self.testing:
            return
        key = self.gemini_key.get().strip() or os.environ.get(
            self.gemini_key_env_name.get().strip(), ""
        ).strip()
        if not key:
            self.status.set("尚未輸入 Gemini Key；請先在憑證管理填入（可先驗證再儲存）。")
            return
        confirmed = messagebox.askyesno(
            "確認 Gemini Key 驗證",
            "此請求只向 generativelanguage.googleapis.com 唯讀查詢模型清單，"
            "不會合成語音、不會產生付費 TTS 呼叫；結果只證明 Key 可認證與"
            "模型是否列出，不保證額度／帳務或實際合成成功。是否繼續？",
            parent=self.window,
            default="no",
        )
        if not confirmed:
            self.status.set("已取消 Gemini Key 驗證；未送出請求。")
            return
        self.testing = True
        self.status.set("正在背景唯讀查詢 Gemini 模型清單…")

        def check() -> None:
            try:
                listed = verify_gemini_api_key(key, transport=self.gemini_transport)
                self.test_events.put(("gemini-key-ok", listed))
            except TTSError as exc:
                self.test_events.put(("gemini-key-error", exc.detail))
            except Exception:
                self.test_events.put(("gemini-key-error", None))

        threading.Thread(target=check, name="dreamstory-gemini-key-verify", daemon=True).start()

    def _refresh_background_music_volume_label(self) -> None:
        volume_db = round(float(self.background_music_volume.get()))
        self.background_music_volume_label.set(
            f"{volume_db} dB（旁白下方，數字越大背景音越明顯）"
        )

    def _on_background_music_volume_changed(self, _value=None) -> None:
        # Snap the slider to whole dB steps so the saved value is predictable.
        self.background_music_volume.set(round(float(self.background_music_volume.get())))
        self._refresh_background_music_volume_label()

    def _refresh_background_music_volume_state(self) -> None:
        scale = getattr(self, "background_music_volume_scale", None)
        if scale is not None:
            scale.configure(state="normal" if self.background_music.get() else "disabled")

    def _save(self) -> None:
        try:
            durations = parse_duration_options(self.duration_options.get())
            llm_env_name = validate_environment_variable_name(self.llm_key_env_name.get().strip())
            azure_env_name = validate_environment_variable_name(self.azure_key_env_name.get().strip())
            # getattr fallbacks keep light duck-typed doubles (and any
            # partially built dialog) saving with the stored Gemini values.
            gemini_env_var = getattr(self, "gemini_key_env_name", None)
            gemini_env_name = validate_environment_variable_name(
                gemini_env_var.get().strip()
                if gemini_env_var is not None
                else self.settings.tts.gemini_api_key_env_var
            )
            gemini_voice_var = getattr(self, "gemini_voice", None)
            gemini_voice = (
                gemini_voice_var.get().strip()
                if gemini_voice_var is not None
                else self.settings.tts.gemini_voice_id
            )
            if not gemini_voice:
                raise SettingsError("gemini_voice_id is required")
            provider = self.azure_provider.get()
            if provider not in TTS_PROVIDER_CHOICES:
                raise SettingsError("unsupported TTS provider")
            candidates = tuple(self.candidate_voice_list.get(index) for index in range(self.candidate_voice_list.size()))
            if not candidates:
                raise SettingsError("at least one voice candidate is required")
            duration_default = self.settings.story.duration_min
            if duration_default not in durations:
                duration_default = 15 if 15 in durations else durations[0]
        except (SettingsError, OSError, ValueError, TypeError):
            self.status.set("設定未儲存；請檢查 TTS Provider、環境變數名稱、時長清單、聲線候選與其他欄位。")
            return
        try:
            updated = replace(
                self.settings,
                llm=replace(
                    self.settings.llm,
                    base_url=self.base_url.get().strip(),
                    model=self.llm_model.get().strip(),
                    api_key_env_var=llm_env_name,
                    allow_remote=False,
                ),
                tts=replace(
                    self.settings.tts,
                    region=resolve_azure_region(self.azure_region.get()),
                    provider=provider,
                    api_key_env_var=azure_env_name,
                    voice_candidates=candidates,
                    voice_id=(
                        self.azure_voice_selected.get()
                        if getattr(self, "azure_voice_selected", None) is not None
                        and self.azure_voice_selected.get() in candidates
                        else self.settings.tts.voice_id
                        if self.settings.tts.voice_id in candidates
                        else candidates[0]
                    ),
                    gemini_voice_id=gemini_voice,
                    gemini_api_key_env_var=gemini_env_name,
                ),
                audio=replace(
                    self.settings.audio,
                    background_music_enabled=bool(getattr(self, "background_music", None).get()) if getattr(self, "background_music", None) is not None else self.settings.audio.background_music_enabled,
                    sentence_prosody_enabled=bool(getattr(self, "sentence_prosody", None).get()) if getattr(self, "sentence_prosody", None) is not None else self.settings.audio.sentence_prosody_enabled,
                    prosody_contour_enabled=bool(getattr(self, "prosody_contour", None).get()) if getattr(self, "prosody_contour", None) is not None else self.settings.audio.prosody_contour_enabled,
                    background_music_volume_db=(
                        float(round(float(self.background_music_volume.get())))
                        if getattr(self, "background_music_volume", None) is not None
                        else self.settings.audio.background_music_volume_db
                    ),
                ),
                story=replace(
                    self.settings.story,
                    duration_min=duration_default,
                    duration_options_min=durations,
                ),
                output_dir=self.output_dir.get().strip(),
            )
            save_settings(updated, self.paths.settings_file)
        except (SettingsError, OSError, ValueError, TypeError):
            self.status.set("設定未儲存；請檢查環境變數名稱、時長清單、聲線候選與其他欄位。")
            return
        self.settings = updated
        # Keep in-memory selections in sync with what was saved (e.g. a
        # removed Azure candidate falls back; the sample window's
        # "currently selected" mark must not keep the stale voice).
        if getattr(self, "azure_voice_selected", None) is not None:
            self.azure_voice_selected.set(updated.tts.voice_id)
        child = getattr(self, "_voice_sample_dialog", None)
        if child is not None and not child._closed:
            # Already-open sample window must not keep marking a voice
            # that saving just fell back from (round-2 P2-06).
            child.refresh_current_voices(
                {
                    "gemini": updated.tts.gemini_voice_id,
                    "azure": updated.tts.voice_id,
                }
            )
        self.on_saved(updated)
        self.status.set("一般設定已儲存；API Key 仍只保存在 Windows 使用者環境變數。")

    def _close(self) -> None:
        if getattr(self, "_closed", False):
            return
        self._closed = True
        poll_id = getattr(self, "_poll_test_id", None)
        if poll_id is not None:
            try:
                self.window.after_cancel(poll_id)
            except Exception:
                pass
            self._poll_test_id = None
        child = getattr(self, "_voice_sample_dialog", None)
        if child is not None:
            child.close()  # stops playback before the parent goes away
            self._voice_sample_dialog = None
        self.window.unbind_class(self._scroll_binding_tag, "<MouseWheel>")
        self.window.destroy()

    def _scroll_settings_content(self, event):
        steps = -int(event.delta / 120)
        if steps == 0 and event.delta:
            steps = 1 if event.delta < 0 else -1
        self.scroll_canvas.yview_scroll(steps, "units")
        return "break"
