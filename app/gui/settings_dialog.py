"""Settings form for non-secret preferences and explicit environment key management."""

from __future__ import annotations

import os
import queue
import threading
from dataclasses import replace
from tkinter import BooleanVar, Canvas, Listbox, StringVar, filedialog, messagebox, ttk, Toplevel
from urllib.parse import urlsplit

from app.config.paths import DreamStoryPaths
from app.config.settings import (
    AppSettings,
    SettingsError,
    load_settings,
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
from app.tts.errors import TTSAuthError, TTSError
from app.tts.providers import AzureTTSAdapter, AzureVoice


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
    ) -> None:
        self.paths = paths
        self.settings = settings
        self.azure_transport = azure_transport
        self.on_saved = on_saved
        self.window = Toplevel(parent)
        self.window.title("DreamStory 設定")
        self.window.transient(parent)
        self.window.resizable(True, True)
        screen_width = self.window.winfo_screenwidth()
        screen_height = self.window.winfo_screenheight()
        width = min(760, max(520, screen_width - 80))
        height = min(850, max(420, screen_height - 80))
        x = max(0, (screen_width - width) // 2)
        y = max(0, (screen_height - height) // 2)
        self.window.geometry(f"{width}x{height}+{x}+{y}")
        self.window.minsize(min(560, width), min(420, height))
        self.test_events: queue.Queue[tuple[str, object]] = queue.Queue()
        self.testing = False
        self._closed = False
        self._available_voices: tuple[AzureVoice, ...] = ()

        self.base_url = StringVar(value=settings.llm.base_url)
        self.llm_model = StringVar(value=settings.llm.model)
        self.llm_key_env_name = StringVar(value=settings.llm.api_key_env_var)
        self.llm_key = StringVar(value=os.environ.get(settings.llm.api_key_env_var, ""))
        self.llm_key_visible = BooleanVar(value=False)
        self.azure_region = StringVar(value=resolve_azure_region(settings.tts.region))
        self.azure_key_env_name = StringVar(value=settings.tts.api_key_env_var)
        self.azure_key = StringVar(value=os.environ.get(settings.tts.api_key_env_var, ""))
        self.azure_key_visible = BooleanVar(value=False)
        self.azure_provider = StringVar(value=settings.tts.provider)
        self.duration_options = StringVar(value="|".join(str(item) for item in settings.story.duration_options_min))
        # Show the effective default when the JSON setting remains empty.
        self.output_dir = StringVar(value=settings.output_dir or str(paths.default_output_dir))
        self.status = StringVar(value="API Key 只保存在 Windows 使用者環境變數；一般設定儲存不會儲存 Key。")
        self.model_options: tuple[str, ...] = ()
        self.llm_key_env_name.trace_add("write", lambda *_: self._refresh_environment_key("llm"))
        self.azure_key_env_name.trace_add("write", lambda *_: self._refresh_environment_key("azure"))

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
        ttk.Label(llm, text="Key 環境變數名稱").grid(row=1, column=0, sticky="w", padx=(0, 8), pady=3)
        ttk.Entry(llm, textvariable=self.llm_key_env_name).grid(row=1, column=1, columnspan=3, sticky="ew", pady=3)
        ttk.Label(llm, text="目前環境變數值").grid(row=2, column=0, sticky="w", padx=(0, 8), pady=3)
        self.llm_key_entry = ttk.Entry(llm, textvariable=self.llm_key, show="*")
        self.llm_key_entry.grid(row=2, column=1, sticky="ew", pady=3)
        self.llm_show_button = ttk.Button(llm, text="顯示", command=lambda: self._toggle_key_visibility("llm"))
        self.llm_show_button.grid(row=2, column=2, padx=(6, 0))
        ttk.Button(llm, text="儲存環境變數", command=lambda: self._save_environment_key("llm")).grid(row=2, column=3, padx=(6, 0))
        ttk.Button(llm, text="清除已儲存 LLM Key", command=lambda: self._clear_environment_key("llm")).grid(
            row=3, column=1, sticky="w", pady=(3, 6)
        )
        ttk.Label(
            llm,
            text="Key 以遮罩顯示；只清除使用者層與目前程序值。若 Machine 層有同名值，重啟後仍可能取得。",
            foreground="#555555",
            wraplength=680,
        ).grid(row=4, column=0, columnspan=4, sticky="w", pady=(0, 5))
        llm_actions = ttk.Frame(llm)
        llm_actions.grid(row=5, column=0, columnspan=4, sticky="w", pady=(2, 4))
        ttk.Button(llm_actions, text="取得模型清單", command=self._get_llm_models).grid(row=0, column=0, padx=(0, 8))
        ttk.Button(llm_actions, text="LLM 連線測試", command=self._test_llm_connection).grid(row=0, column=1)
        ttk.Label(llm, text="Model").grid(row=6, column=0, sticky="w", padx=(0, 8), pady=3)
        self.model_combo = ttk.Combobox(llm, textvariable=self.llm_model, values=(), width=48)
        self.model_combo.grid(row=6, column=1, columnspan=3, sticky="ew", pady=3)

        tts = ttk.LabelFrame(scroll_frame, text="TTS 與聲線候選", padding=8)
        tts.grid(row=1, column=0, columnspan=2, sticky="ew", pady=(0, 8))
        tts.columnconfigure(1, weight=1)
        ttk.Label(tts, text="Provider").grid(row=0, column=0, sticky="w", padx=(0, 8), pady=3)
        ttk.Combobox(tts, textvariable=self.azure_provider, state="readonly", values=("mock", "azure"), width=18).grid(
            row=0, column=1, sticky="w", pady=3
        )
        ttk.Label(tts, text="Azure Speech Region").grid(row=1, column=0, sticky="w", padx=(0, 8), pady=3)
        ttk.Entry(tts, textvariable=self.azure_region).grid(row=1, column=1, columnspan=3, sticky="ew", pady=3)
        ttk.Label(tts, text="Key 環境變數名稱").grid(row=2, column=0, sticky="w", padx=(0, 8), pady=3)
        ttk.Entry(tts, textvariable=self.azure_key_env_name).grid(row=2, column=1, columnspan=3, sticky="ew", pady=3)
        ttk.Label(tts, text="目前環境變數值").grid(row=3, column=0, sticky="w", padx=(0, 8), pady=3)
        self.azure_key_entry = ttk.Entry(tts, textvariable=self.azure_key, show="*")
        self.azure_key_entry.grid(row=3, column=1, sticky="ew", pady=3)
        self.azure_show_button = ttk.Button(tts, text="顯示", command=lambda: self._toggle_key_visibility("azure"))
        self.azure_show_button.grid(row=3, column=2, padx=(6, 0))
        ttk.Button(tts, text="儲存環境變數", command=lambda: self._save_environment_key("azure")).grid(row=3, column=3, padx=(6, 0))
        tts_key_actions = ttk.Frame(tts)
        tts_key_actions.grid(row=4, column=1, columnspan=3, sticky="w", pady=(3, 5))
        ttk.Button(tts_key_actions, text="清除已儲存 Azure Speech Key", command=lambda: self._clear_environment_key("azure")).grid(
            row=0, column=0, padx=(0, 8)
        )
        ttk.Button(tts_key_actions, text="Azure 連線測試", command=self._test_azure_connection).grid(row=0, column=1)
        ttk.Label(
            tts,
            text="Key 以遮罩顯示；只清除使用者層與目前程序值。",
            foreground="#555555",
        ).grid(row=5, column=0, columnspan=4, sticky="w", pady=(0, 4))
        ttk.Button(tts, text="取得 Azure 聲線清單", command=self._get_azure_voices).grid(
            row=6, column=0, sticky="w", pady=(5, 3)
        )
        ttk.Label(tts, text="Azure zh-TW 聲線").grid(row=7, column=0, sticky="nw", padx=(0, 8))
        self.available_voice_list = Listbox(tts, selectmode="extended", height=5, exportselection=False)
        self.available_voice_list.grid(row=7, column=1, sticky="ew", pady=3)
        ttk.Button(tts, text="加入候選 →", command=self._add_selected_voices).grid(row=7, column=2, padx=6)
        ttk.Label(tts, text="已儲存候選").grid(row=8, column=0, sticky="nw", padx=(0, 8))
        self.candidate_voice_list = Listbox(tts, selectmode="extended", height=4, exportselection=False)
        self.candidate_voice_list.grid(row=8, column=1, sticky="ew", pady=3)
        ttk.Button(tts, text="移除選取", command=self._remove_selected_voices).grid(row=8, column=2, padx=6)
        manual = ttk.Frame(tts)
        manual.grid(row=9, column=1, sticky="ew", pady=(3, 5))
        self.manual_voice_id = StringVar()
        ttk.Entry(manual, textvariable=self.manual_voice_id).grid(row=0, column=0, sticky="ew")
        manual.columnconfigure(0, weight=1)
        ttk.Button(manual, text="新增手動聲線 ID", command=self._add_manual_voice).grid(row=0, column=1, padx=(6, 0))
        for voice in settings.tts.voice_candidates:
            self.candidate_voice_list.insert("end", voice)

        story = ttk.LabelFrame(scroll_frame, text="故事輸出設定", padding=8)
        story.grid(row=2, column=0, columnspan=2, sticky="ew", pady=(0, 8))
        story.columnconfigure(1, weight=1)
        ttk.Label(story, text="時長清單（分鐘，以 | 分隔）").grid(row=0, column=0, sticky="w", padx=(0, 8), pady=3)
        ttk.Entry(story, textvariable=self.duration_options).grid(row=0, column=1, sticky="ew", pady=3)
        ttk.Label(story, text="輸出目錄").grid(row=1, column=0, sticky="w", padx=(0, 8), pady=3)
        output = ttk.Frame(story)
        output.grid(row=1, column=1, sticky="ew", pady=3)
        output.columnconfigure(0, weight=1)
        ttk.Entry(output, textvariable=self.output_dir).grid(row=0, column=0, sticky="ew")
        ttk.Button(output, text="瀏覽…", command=self._choose_output).grid(row=0, column=1, padx=(6, 0))

        ttk.Label(scroll_frame, text="每篇新增 API 費用上限 NT$0；未知或正費用一律阻擋。", foreground="#8a1c1c").grid(
            row=3, column=0, columnspan=2, sticky="w", pady=(0, 5)
        )
        add_scroll_binding(scroll_frame)

        footer = ttk.Frame(frame)
        footer.grid(row=1, column=0, sticky="ew", pady=(8, 0))
        footer.columnconfigure(0, weight=1)
        ttk.Label(footer, textvariable=self.status, wraplength=700).grid(row=0, column=0, sticky="w", pady=(0, 8))
        buttons = ttk.Frame(footer)
        buttons.grid(row=1, column=0, sticky="e")
        ttk.Button(buttons, text="儲存設定", command=self._save).grid(row=0, column=0, padx=(0, 8))
        ttk.Button(buttons, text="關閉", command=self._close).grid(row=0, column=1)
        self.window.protocol("WM_DELETE_WINDOW", self._close)
        self.window.after(100, self._poll_test_events)

    def _set_key_var(self, service: str) -> tuple[StringVar, StringVar, str]:
        if service == "llm":
            return self.llm_key_env_name, self.llm_key, LLM_ENVIRONMENT_VARIABLE
        return self.azure_key_env_name, self.azure_key, AZURE_ENVIRONMENT_VARIABLE

    def _refresh_environment_key(self, service: str) -> None:
        name_var, key_var, _default_name = self._set_key_var(service)
        name = name_var.get().strip()
        if not name:
            key_var.set("")
            return
        key_var.set(os.environ.get(name, ""))

    def _toggle_key_visibility(self, service: str) -> None:
        if service == "llm":
            visible = not self.llm_key_visible.get()
            self.llm_key_visible.set(visible)
            self.llm_key_entry.configure(show="" if visible else "*")
            self.llm_show_button.configure(text="隱藏" if visible else "顯示")
        else:
            visible = not self.azure_key_visible.get()
            self.azure_key_visible.set(visible)
            self.azure_key_entry.configure(show="" if visible else "*")
            self.azure_show_button.configure(text="隱藏" if visible else "顯示")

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
            mock_mode=False,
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

    def _test_llm_connection(self) -> None:
        self._start_llm_models_request("llm-test")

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

    def _test_azure_connection(self) -> None:
        if self.testing:
            return
        try:
            adapter = self._azure_adapter()
        except InterruptedError:
            self.status.set("已取消 Azure Speech 測試；未送出請求。")
            return
        except Exception:
            self.status.set("請確認 Azure Speech Region 與環境變數 Key；尚未連線。")
            return
        self.testing = True
        self.status.set("正在背景測試 Azure Speech 聲線清單連線…")

        def check() -> None:
            try:
                count = adapter.test_connection()
                self.test_events.put(("azure-test-ok", count))
            except (TTSError, OSError, TimeoutError):
                self.test_events.put(("azure-test-error", None))
            except Exception:
                self.test_events.put(("azure-test-error", None))

        threading.Thread(target=check, name="dreamstory-azure-connection-test", daemon=True).start()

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
            except (TTSError, OSError, TimeoutError):
                self.test_events.put(("azure-voices-error", None))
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
                    self.status.set(f"已取得 {len(models)} 個 LLM 模型選項（{host}）；目前模型選擇未變更。")
                elif kind == "llm-models-error":
                    host, _is_remote = value
                    self.status.set(f"無法取得 {host} 的模型清單；原模型選項與選擇已保留。")
                elif kind == "llm-test-ok":
                    models, host, _is_remote = value
                    self.status.set(f"LLM 連線成功（{host}）；/models 回傳 {len(models)} 個模型，未呼叫故事生成。")
                elif kind == "llm-test-error":
                    host, _is_remote = value
                    self.status.set(f"LLM 連線測試失敗（{host}）；未呼叫故事生成。")
                elif kind == "azure-test-ok":
                    self.status.set(f"Azure Speech 連線成功；聲線端點回傳 {int(value)} 個項目，未送出合成文字。")
                elif kind == "azure-test-error":
                    self.status.set("Azure Speech 連線測試失敗；未送出合成文字。")
                elif kind == "azure-voices-ok":
                    self._available_voices = tuple(value)
                    self.available_voice_list.delete(0, "end")
                    for voice in self._available_voices:
                        self.available_voice_list.insert("end", f"{voice.short_name} — {voice.local_name}")
                    self.status.set(f"已取得 {len(self._available_voices)} 個 Azure zh-TW 聲線；選取後加入候選。")
                elif kind == "azure-voices-error":
                    self.status.set("Azure zh-TW 聲線清單取得失敗；既有候選清單保留。")
        except queue.Empty:
            pass
        try:
            if self.window.winfo_exists():
                self.window.after(100, self._poll_test_events)
        except Exception:
            self._closed = True

    def _choose_output(self) -> None:
        selected = filedialog.askdirectory(parent=self.window, initialdir=self.output_dir.get() or str(self.paths.default_output_dir))
        if selected:
            self.output_dir.set(selected)

    def _save(self) -> None:
        try:
            durations = parse_duration_options(self.duration_options.get())
            llm_env_name = validate_environment_variable_name(self.llm_key_env_name.get().strip())
            azure_env_name = validate_environment_variable_name(self.azure_key_env_name.get().strip())
            candidates = tuple(self.candidate_voice_list.get(index) for index in range(self.candidate_voice_list.size()))
            if not candidates:
                raise SettingsError("at least one voice candidate is required")
            duration_default = self.settings.story.duration_min
            if duration_default not in durations:
                duration_default = 15 if 15 in durations else durations[0]
            updated = replace(
                self.settings,
                llm=replace(
                    self.settings.llm,
                    base_url=self.base_url.get().strip(),
                    model=self.llm_model.get().strip(),
                    api_key_env_var=llm_env_name,
                    mock_mode=True,
                    allow_remote=False,
                ),
                tts=replace(
                    self.settings.tts,
                    region=resolve_azure_region(self.azure_region.get()),
                    provider=self.azure_provider.get(),
                    api_key_env_var=azure_env_name,
                    voice_candidates=candidates,
                    voice_id=self.settings.tts.voice_id if self.settings.tts.voice_id in candidates else candidates[0],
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
        self.on_saved(updated)
        self.status.set("一般設定已儲存；API Key 仍只保存在 Windows 使用者環境變數。")

    def _close(self) -> None:
        self._closed = True
        self.window.unbind_class(self._scroll_binding_tag, "<MouseWheel>")
        self.window.destroy()

    def _scroll_settings_content(self, event):
        steps = -int(event.delta / 120)
        if steps == 0 and event.delta:
            steps = 1 if event.delta < 0 else -1
        self.scroll_canvas.yview_scroll(steps, "units")
        return "break"
