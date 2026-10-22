"""Settings form with masked Windows-only secret storage and loopback Stub checks."""

from __future__ import annotations

import queue
import threading
from dataclasses import replace
from tkinter import BooleanVar, StringVar, filedialog, messagebox, ttk
from tkinter import Toplevel
from urllib.parse import urlsplit

from app.config.paths import DreamStoryPaths
from app.config.settings import AppSettings, SettingsError, load_settings, save_settings
from app.llm.adapter import LLMError, OpenAICompatibleAdapter, RemoteAuthorization
from app.security.credentials import CredentialStoreError, WindowsCredentialStore


def is_loopback_stub_url(base_url: str) -> bool:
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
        credentials: WindowsCredentialStore,
        on_saved,
    ) -> None:
        self.paths = paths
        self.settings = settings
        self.credentials = credentials
        self.on_saved = on_saved
        self.window = Toplevel(parent)
        self.window.title("DreamStory 設定")
        self.window.transient(parent)
        self.window.resizable(False, False)
        self.test_events: queue.Queue[tuple[str, object]] = queue.Queue()
        self.testing = False
        self._closed = False

        self.base_url = StringVar(value=settings.llm.base_url)
        self.model = StringVar(value=settings.llm.model)
        self.llm_key = StringVar()
        self.azure_region = StringVar(value=settings.tts.region)
        self.azure_key = StringVar()
        self.output_dir = StringVar(value=settings.output_dir)
        self.show_key_status = BooleanVar(value=False)

        frame = ttk.Frame(self.window, padding=16)
        frame.grid(row=0, column=0, sticky="nsew")
        frame.columnconfigure(1, weight=1)

        ttk.Label(frame, text="LLM API Base URL").grid(row=0, column=0, sticky="w", padx=(0, 10), pady=4)
        ttk.Entry(frame, textvariable=self.base_url, width=48).grid(row=0, column=1, sticky="ew", pady=4)
        ttk.Label(frame, text="Model").grid(row=1, column=0, sticky="w", padx=(0, 10), pady=4)
        ttk.Entry(frame, textvariable=self.model, width=48).grid(row=1, column=1, sticky="ew", pady=4)
        ttk.Label(frame, text="LLM API Key").grid(row=2, column=0, sticky="w", padx=(0, 10), pady=4)
        ttk.Entry(frame, textvariable=self.llm_key, show="*", width=48).grid(row=2, column=1, sticky="ew", pady=4)

        llm_buttons = ttk.Frame(frame)
        llm_buttons.grid(row=3, column=1, sticky="w", pady=(0, 10))
        ttk.Button(llm_buttons, text="清除 LLM Key", command=lambda: self._clear_secret("llm-share")).grid(row=0, column=0, padx=(0, 8))
        ttk.Button(llm_buttons, text="Stub 連線測試", command=self._test_stub_connection).grid(row=0, column=1)

        ttk.Separator(frame).grid(row=4, column=0, columnspan=2, sticky="ew", pady=7)
        ttk.Label(frame, text="Azure Speech Region").grid(row=5, column=0, sticky="w", padx=(0, 10), pady=4)
        ttk.Entry(frame, textvariable=self.azure_region, width=48).grid(row=5, column=1, sticky="ew", pady=4)
        ttk.Label(frame, text="Azure Speech Key").grid(row=6, column=0, sticky="w", padx=(0, 10), pady=4)
        ttk.Entry(frame, textvariable=self.azure_key, show="*", width=48).grid(row=6, column=1, sticky="ew", pady=4)
        ttk.Button(frame, text="清除 Azure Key", command=lambda: self._clear_secret("azure-speech")).grid(row=7, column=1, sticky="w", pady=(0, 3))
        ttk.Label(frame, text="Azure 真實合成尚未啟用（階段 E）；此設定不會觸發連線。", foreground="#8a4b08").grid(
            row=8, column=0, columnspan=2, sticky="w", pady=(0, 8)
        )

        ttk.Label(frame, text="輸出目錄").grid(row=9, column=0, sticky="w", padx=(0, 10), pady=4)
        output = ttk.Frame(frame)
        output.grid(row=9, column=1, sticky="ew", pady=4)
        ttk.Entry(output, textvariable=self.output_dir, width=40).grid(row=0, column=0, sticky="ew")
        ttk.Button(output, text="瀏覽…", command=self._choose_output).grid(row=0, column=1, padx=(8, 0))

        ttk.Label(frame, text="每篇新增 API 費用上限 NT$0；未知或正費用一律阻擋。", foreground="#8a1c1c").grid(
            row=10, column=0, columnspan=2, sticky="w", pady=(8, 6)
        )
        self.status = StringVar(value="一般故事流程使用本機 Fake LLM 與 Mock TTS，不需 Key。")
        ttk.Label(frame, textvariable=self.status, wraplength=460).grid(row=11, column=0, columnspan=2, sticky="w", pady=(0, 8))

        buttons = ttk.Frame(frame)
        buttons.grid(row=12, column=0, columnspan=2, sticky="e")
        ttk.Button(buttons, text="儲存", command=self._save).grid(row=0, column=0, padx=(0, 8))
        ttk.Button(buttons, text="關閉", command=self._close).grid(row=0, column=1)
        self.window.protocol("WM_DELETE_WINDOW", self._close)

        self.window.after(100, self._poll_test_events)

    def _choose_output(self) -> None:
        selected = filedialog.askdirectory(parent=self.window, initialdir=self.output_dir.get() or str(self.paths.default_output_dir))
        if selected:
            self.output_dir.set(selected)

    def _save(self) -> None:
        try:
            updated = replace(
                self.settings,
                llm=replace(
                    self.settings.llm,
                    base_url=self.base_url.get().strip(),
                    model=self.model.get().strip(),
                    mock_mode=True,
                    allow_remote=False,
                ),
                tts=replace(self.settings.tts, region=self.azure_region.get().strip(), provider="mock"),
                output_dir=self.output_dir.get().strip(),
            )
            save_settings(updated, self.paths.settings_file)
            if self.llm_key.get():
                self.credentials.set_secret("llm-share", self.llm_key.get())
            if self.azure_key.get():
                self.credentials.set_secret("azure-speech", self.azure_key.get())
        except (SettingsError, CredentialStoreError, OSError) as exc:
            self.status.set(f"設定未完成：{type(exc).__name__}。請確認欄位及 Windows Credential Manager。")
            return
        self.settings = updated
        self.llm_key.set("")
        self.azure_key.set("")
        self.on_saved(updated)
        self.status.set("設定已儲存；金鑰只存於 Windows Credential Manager。")

    def _clear_secret(self, account: str) -> None:
        try:
            self.credentials.clear_secret(account)
        except CredentialStoreError:
            self.status.set("無法清除金鑰；請確認 Windows Credential Manager 可用。")
            return
        self.status.set("已清除所選金鑰。")

    def _test_stub_connection(self) -> None:
        base_url = self.base_url.get().strip()
        if not is_loopback_stub_url(base_url):
            self.status.set("連線測試只允許 localhost／127.0.0.1／::1 的本機 Stub；不會連線到遠端服務。")
            return
        if self.testing:
            return
        try:
            secret = self.credentials.get_secret("llm-share")
        except CredentialStoreError:
            self.status.set("Windows Credential Manager 不可用，Stub 連線測試已停止。")
            return
        if not secret:
            self.status.set("請先在 Windows Credential Manager 設定 Stub 測試 Key。")
            return
        try:
            parsed = urlsplit(base_url)
            llm_settings = replace(
                self.settings.llm,
                base_url=base_url,
                provider="openai-compatible",
                mock_mode=False,
                allow_remote=True,
            )
        except (ValueError, SettingsError):
            self.status.set("Stub URL 或設定格式無效。")
            return
        authorization = RemoteAuthorization(
            user_enabled=True,
            target_host=parsed.hostname or "",
            quota_policy_verified=True,
            estimated_cost_twd=0,
            per_story_budget_twd=0,
        )
        self.testing = True
        self.status.set("正在背景連線到本機 Stub…")

        def check() -> None:
            try:
                models = OpenAICompatibleAdapter(llm_settings, self.credentials).list_models(authorization=authorization)
                self.test_events.put(("ok", models))
            except (LLMError, CredentialStoreError, OSError, TimeoutError) as exc:
                self.test_events.put(("error", type(exc).__name__))

        threading.Thread(target=check, name="dreamstory-stub-check", daemon=True).start()

    def _poll_test_events(self) -> None:
        if self._closed:
            return
        try:
            while True:
                kind, value = self.test_events.get_nowait()
                self.testing = False
                if kind == "ok":
                    count = len(value) if isinstance(value, tuple) else 0
                    self.status.set(f"本機 Stub 連線成功；取得 {count} 個 model ID。未呼叫遠端服務。")
                else:
                    self.status.set(f"本機 Stub 連線失敗（{value}）；未呼叫遠端服務。")
        except queue.Empty:
            pass
        try:
            if self.window.winfo_exists():
                self.window.after(100, self._poll_test_events)
        except Exception:
            self._closed = True

    def _close(self) -> None:
        self._closed = True
        self.window.destroy()
