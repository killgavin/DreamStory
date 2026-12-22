# DreamStory 主題生成、設定與工作歷史實作計畫

> 對應規格：`19-main-workflow-settings-history.md`\
> 分類：S2\
> 日期：2026-10-22\
> Workflow State：Specification APPROVED；Plan APPROVED；Implementation APPROVED\
> 核准依據：使用者明確指示依完整方案實作；此計畫不授權真實 API、commit 或發布。

## 1. 現況分析

- `app/gui/main_window.py` 目前以同一文字欄與單一按鈕開始主題／故事處理；時長與聲線候選寫死，歷史只開輸出資料夾且輸出缺失時 fallback 至工作資料夾。
- `app/gui/job_runner.py` 預設 `FakeLLMAdapter`，建立故事後直接進入 TTS；目前沒有可停留的草稿狀態或編輯保存路徑。
- `app/models.py` 對時長限制 10/15/20，`app/config/settings.py` 僅接受 schema v1；設定 UI 與 `app/security/` 依賴 Windows Credential Manager/keyring。
- `OpenAICompatibleAdapter.list_models()` 與 Azure voices-list 測試 API 已存在，可擴充為清單載入；`JobStore` 以 manifest 儲存生成故事，且 cache 另置於 job 目錄外。
- Repo 現況為 `main` 且尚無 commit，專案檔案皆未追蹤；實作沿用此基線，不清理或覆寫現有檔案，不另開無法隔離基線的分支。

## 2. 實作工作包

1. **設定與環境變數憑證**：修改 `app/config/settings.py` 完成 v1→v2 非機密欄位遷移、清單解析及驗證；重作 `app/security/` 與 `settings_dialog.py`，使用設定指定的環境變數名稱、Windows 使用者層持久儲存及目前程序更新；移除 keyring 依賴與 Credential Manager 程式路徑。設定例檔補上四個新欄位。
2. **模型／聲線清單**：擴充 OpenAI-compatible adapter 清單操作與 Azure voice list 回傳資料；設定 UI 增加明確的取得按鈕、清單選擇／手動聲線加入。連線測試僅查 `/models`，不觸發生成。
3. **故事工作生命週期**：新增 `JobState.DRAFT_READY`、`JobRunner.generate_draft`、`update_draft`、`synthesize_draft` 介面；manifest.story 為 canonical 草稿，編輯後重新建構分段及 hash，避免沿用錯誤 TTS artifacts。已保存稿件恢復不得重呼叫 LLM；Prompt 生成使用 configured OpenAI-compatible service 並傳入逐次 `RemoteAuthorization`，不得靜默退回 Fake。
4. **主畫面與歷史**：建立故事頁拆分主題輸入／故事編輯／語音操作；動態載入 duration/voice 候選。歷史新增獨立工作／輸出目錄按鈕及刪除確認；拒絕活躍工作、越界／reparse 路徑與非預期目標，僅刪指定工作目錄及單一輸出檔，保留共享 cache。
5. **文件同步**：新增本規格與計畫，更新 README、功能／介面／安全／成本／驗收相關 specs；在 17、18 增加 supersession 註記但保留其原核准與驗證內容。更新 `config/settings.example.json` 由設定工作包負責。既有 archive 與 validation 報告保持不變。

## 3. 介面與資料行為

- `AppSettings.schema_version` 為 2；設定欄位為 `llm.api_key_env_var`、`tts.api_key_env_var`、`story.duration_options_min`、`tts.voice_candidates`。schema v1 載入時保留非機密值，移除舊 `api_key_storage` 語意。
- 環境變數名稱以安全識別符驗證，不允許空白或任意 shell 片段。Key 值只在操作時讀取；Save/clear 明確作用於 Windows User scope 及目前程序，不作用於 Machine scope。
- `JobState.DRAFT_READY` 表示 story 已保存而 TTS 尚未開始。只有 `synthesize_draft` 將工作推進至 TTS；編輯時替換 manifest.story 與其段落 hash/records。
- 歷史刪除先驗證 job ID/根目錄邊界與 reparse 狀態。輸出只依 manifest.output_path 精確刪單一檔案；輸出檔已不存在視為已清除。先刪輸出檔，再刪工作目錄；若任一步驟失敗，保留歷史可重試並顯示實際失敗路徑。

## 4. 風險、回復與界線

- Windows 使用者環境變數由同使用者程序可讀取；此為依需求捨棄 Credential Manager 的殘餘風險。設定檔、manifest、cache、日誌與錯誤訊息不得含 Key。
- 若輸出檔已刪但 job 目錄刪除失敗，保留 manifest 歷史項目並允許再試；不嘗試回復已刪輸出檔，也不誤報完成。
- TTS 編輯稿重切分後只允許重用 hash 和 TTS 參數均吻合的產物；清除 manifest 引用，不刪共享 cache。
- 不呼叫真實 LLM/Azure、不更改計費方案、不建立資源、不提交或發布。LLM 遠端操作仍需逐次授權與既有 NT$0 policy。
- 設定遷移向後相容限於讀取 schema v1 非機密欄位；舊 Credential Manager secrets 留在 OS 中且不由新版程式管理。

## 5. 驗證計畫

- 單元：設定遷移／時長 parser／環境變數名稱驗證／User scope save-clear／Key 遮罩與不落盤／credential manager 引用移除。
- Stub contract：模型清單與測試 endpoint、voice 清單及 locale 篩選；所有測試使用假 transport，確認 `/models` 測試不發送 generation request。
- Pipeline：故事生成停留 DRAFT_READY、manifest 重開、編輯保存、TTS 使用編輯稿、恢復不呼叫 LLM、修改後失效舊 segment，及生成失敗前後重試行為。
- UI/history：檢查 duration/voice 候選、主題/故事/語音兩階段、DIRECT/TXT rights gate、兩個資料夾按鈕、輸出不存在不 fallback、刪除確認/取消、活躍工作拒刪、路徑安全、部分失敗及共享 cache 保留。
- 全套執行 `scripts/check.ps1`；若 Windows/Tk/FFmpeg 或執行環境阻礙，記錄命令與實際錯誤。禁止用真實 API 作自動化驗證。
- 完成後新增日期化驗證報告，不覆寫現有四份驗證記錄；逐條映射規格 AC，標明未驗證項及限制。

## 6. 執行及回復

先保留目前 `main` 上未追蹤的原始工作樹，不做 reset、clean 或整體重寫。以互不重疊區塊分派設定／安全、故事核心、主畫面／歷史與文件工作；整合者檢查接口、diff、測試證據及所有 AC。必要回復以精確檔案差異為準，不刪除使用者原有未追蹤資料。
