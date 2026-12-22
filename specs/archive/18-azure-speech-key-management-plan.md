# Azure Speech API Key 管理與執行階段支援實作計畫

> **後續狀態修訂（2026-10-22）：** 本文件記載 Credential Manager 方案的歷史實作計畫與核准證據。新核准的 `20-main-workflow-settings-history-plan.md` 已取代其中所有 Credential Manager 讀取／寫入／清除工作項目。現行實作須使用設定指定的 Windows 使用者環境變數，且不得讀取、寫入、清除或遷移既有 Credential Manager 項目。本文其餘內容保留作為先前決策與驗證歷史，不代表新需求驗證已完成。

> 狀態：Human Gate #2（HOW）已核准；本機實作完成，驗證結果與界線記錄於 `docs/validation/2026-10-22-azure-key-management.md`。\
> 日期：2026-10-22\
> 對應規格：`specs/17-azure-speech-key-management.md`（Gate #1 已核准）\
> 分類：S2（憑證安全、GUI/執行緒整合、外部 Azure Speech 整合與計費界線）

## 1. 分析就緒

### 現況與證據

- `app/security/credentials.py` 已有 fail-closed Windows Credential Manager facade，使用既有 `keyring==25.7.0`；不得另造明文儲存機制。
- `app/gui/settings_dialog.py` 已有遮蔽 Key 欄位、Region 欄位與 Stub 測試執行緒，但目前任何輸入都會自動寫入 Credential Manager，Azure 提示明確寫著不會連線。
- `app/config/settings.py` 已禁止 secret 寫進 JSON；TTS provider 可設 `mock`/`azure`，預設 Mock；Azure region 是非機密設定。
- `app/tts/providers.py` 已有 `build_azure_ssml` 與 `AzureTTSAdapter` seam，但後者固定丟出 `TTSNotEnabledError`。
- `app/gui/job_runner.py` 固定建立 Mock TTS、用 Mock cache key 並回報 Mock 完成；`app/gui/main_window.py` 將整體 UI 標示為離線 Mock 原型。
- `app/tts/service.py` 已有每段 90 秒 timeout、最多 3 次短暫錯誤嘗試；認證錯誤不可重試。
- 單元測試已有憑證 backend、settings secret rejection、Mock TTS、SSML、TTS 錯誤分類；沒有 Azure credentials resolver、Azure REST adapter、Azure 設定頁行為或真實 Provider 路由整合測試。
- 目前根目錄 `main` 尚無 commit，專案檔案均為未追蹤基線；本工作留在 `main`，不建立無法與空歷史基線隔離的分支。

### 目標行為與驗收

依規格 17 的 AC-01–AC-10；特別驗證環境變數、可選 Credential Manager、手動輸入/取消、一次認證替代、Region 缺漏、安全顯示/儲存、只向 Azure Speech 傳 Key、Mock 保持離線、及 NT$0 費用政策。

### 介面、資料與相容性影響

- Key 僅存在於 process memory、`WindowsCredentialStore` 或環境變數；不新增可序列化 Key 欄位，不改 manifest/job/cache JSON 結構。
- 將在設定頁加入 TTS provider 選擇（Mock/Azure），保留預設 Mock；僅選擇 Azure 並按下開始後才可發出 Speech 請求。
- Azure job 需要把短暫憑證與 region 注入 TTS runtime adapter，絕不放入 `TTSRequest`、`JobRequest`、settings JSON 或 callback/error payload。
- Azure 成功結果使用可驗證 WAV，沿用現有 TTS segment、cache、音訊後製及原子輸出流程；cache provider/參數必須包含 Azure 與聲線/語速，但不得含 Key。
- 所有 UI 元件操作維持 Tk 主執行緒；HTTP/語音合成維持背景執行緒。認證錯誤時以主執行緒 GUI 輸入取得一次替代 Key，再只重試目前失敗工作單位。
- 不新增第三方 runtime dependency：使用 Python 標準庫 HTTPS transport，注入 transport 以測試；禁止自動跟隨跨 host redirect，限制 Region 只能構成預期 Azure Speech host。

### 主要風險、未知與控制

- Azure Key 無效可安全分類為 auth failure，但不得透出 HTTP body/header/exception text；只送固定 Azure Speech host，禁止 redirect 轉送 Key。
- Azure TTS 按字元計費，中文字符的計費量與可用免費額度可能受資源方案及帳戶用量影響；程式無法從 Speech Key 推斷 F0/S0 或剩餘額度。依 Gate #1，連線測試只用不含文字合成的 voices-list 查詢；每次 Azure TTS 工作前要求使用者確認其資源為 F0 且仍在免費額度，否則停止，不以 Mock 結果冒充 Azure。
- 官方文件目前列出 F0 Neural TTS 每月 500,000 字元免費額度，並指出中文字符以兩個字元計費；此為變動服務條件，UI 說明需附官方定價/額度連結，不得宣稱保證免費。
- 若 TTS 工作中途取消或 auth retry 取消，保留既有已完成段落並回報明確狀態；既有 Mock/離線路徑不得因此建立網路呼叫。
- 不執行真實 Azure API 測試，不使用真實 Key，不建立 Azure 資源，不宣稱已完成階段 E 的帳務/聲線/音質人工驗收。

## 2. 技術方案

### 憑證與 Region

- 新增非序列化的 Azure Speech credential resolver/session provider：`AZURE_SPEECH_KEY` 非空時優先；否則讀取使用者先前明確安全儲存的 `azure-speech` Credential Manager 值；都沒有時由 Tk GUI 要求輸入。使用者在目前執行階段輸入的新值覆蓋該操作，只有勾選安全儲存才呼叫既有 Credential Manager `set_secret`。
- Credential Manager backend 不可用時仍允許使用者輸入並在目前執行階段合成；安全儲存選項停用並說明原因，不得降級到檔案儲存。
- 取消「安全儲存」時呼叫既有 Credential Manager `clear_secret("azure-speech")`；「清除本次手動輸入」清除 session 值，不隱式刪除儲存值。來源狀態只有環境變數／手動輸入／未設定三種，從 Credential Manager 讀取也標記為手動輸入。
- Region 優先順序：非空 `AZURE_SPEECH_REGION`、GUI/既有非機密設定、GUI 即時輸入；Region 缺漏或格式不能安全構成 public Azure Speech host 時，在網路呼叫前停止。
- GUI 的 key input 預設遮蔽；「顯示/隱藏」只切換目前 GUI 欄位，環境變數/Keyring 的來源標示不回顯完整 Key。

### Azure REST adapter 與連線測試

- 沿用 `AzureTTSAdapter` 及 `build_azure_ssml`；以 Python 標準庫 HTTPS 向 `{region}.tts.speech.microsoft.com` 發送請求。傳 Key 使用 `Ocp-Apim-Subscription-Key` header，合成 SSML 使用 `Content-Type: application/ssml+xml` 及 `X-Microsoft-OutputFormat: riff-24khz-16bit-mono-pcm`，回應仍通過 `_validate_wav`。
- 測試連線呼叫 `GET /cognitiveservices/voices/list`，只讀取該 Azure Speech resource/region 的可用 voice 清單，不送文字合成；HTTP/認證錯誤轉成穩定的 TTS error code，絕不保留 response body。
- 對 401/403 不自動重試：GUI 顯示認證失敗，允許輸入一組替代 Key；每次測試/每個 TTS job 僅一次替代憑證嘗試。替代失敗或取消即停止。
- 暫時性網路/429/5xx 只沿用既有有限重試與 timeout；不可將 auth error 分類成 retryable。
- User-Agent 固定為產品名；網址 scheme/host/path 固定、Region 僅接受合法 slug；自訂端點、Azure Government/21Vianet、Private Link 不在本次支援範圍。

### 費用與使用者啟動

- 設定頁顯示 Azure TTS 使用者明確啟用狀態；預設仍是離線 Mock。
- 按下 Azure TTS 開始工作時，於任何文字合成請求前顯示「確認此 Speech resource 為 F0 且仍在免費額度」確認；使用者拒絕/不確定即 fail closed。此確認每次工作一次、不寫入設定檔。
- `voices/list` 連線測試不送 TTS 文字，仍只由使用者明確按鈕觸發；不在啟動時或設定頁開啟時自動執行。
- Azure adapter 按照當前指定 provider 建立；Mock provider 和 Fake LLM 維持原預設，不做 provider fallback。

## 3. 工作項目與檔案範圍

1. **SDD 同步**：正式化 `specs/17-azure-speech-key-management.md`；依規格同步 `specs/00-project-overview.md`、`01-requirements.md`、`04-tts-audio.md`、`05-gui-deployment.md`、`06-acceptance-tests.md`、`08-decisions.md`、`09-zero-cost-policy.md`、`12-phased-delivery.md`、`13-azure-deferred.md`。保留 `specs/16-implementation-plan-draft.md` 作既有 Gate #2 的歷史證據，不回寫其已核准範圍。
2. **Credential resolver**：新增 `app/security/azure_speech_credentials.py`；重用 `WindowsCredentialStore`，處理 ENV/Keyring/manual/session/clear 與來源 enum；Key 不可序列化或 repr 回顯。
3. **Azure adapter**：修改 `app/tts/providers.py` 實作 injected REST transport、voices-list test、SSML WAV synthesis、安全 region/host/redirect 限制與 HTTP error mapping。
4. **TTS runtime routing**：修改 `app/gui/job_runner.py` 依 `TTSSettings.provider` 建立 Mock/Azure adapter，保留 provider-specific cache key、segment recovery 及 error code；必要時修改 `app/tts/service.py` 支援一次 GUI broker 認證替代而不改變暫時性 retry 上限。
5. **GUI 與執行緒**：修改 `app/gui/settings_dialog.py` 加入 provider、Key 顯示切換、來源、測試連線、清除 session、選擇性安全儲存；修改 `app/gui/main_window.py` 加入 Azure 開始/費用確認、沒有 Key/Region 時的 GUI 輸入，以及主執行緒與 worker 間的安全一次性 credential prompt。設定測試和 TTS worker 任何 slow operation 不可阻塞 Tk。
6. **測試**：新增 resolver/adapter unit tests；在既有 TTS service 與 settings tests 補 retry/JSON/region/provider contract；新增 GUI + fake transport integration 測試，驗證 manual key 進 adapter、合成工作完成、取消/無效/重試、Credential Manager 儲存開關及無秘密殘留。所有測試 fake transport/credentials，絕不連線 Azure。
7. **安全與打包驗證**：用唯一 fake secret sentinel 搜尋日誌、例外文字、JSON、manifest、cache、MP3/相關音檔與打包 input；檢查 PyInstaller spec 未收集 secrets/`.env` 且 build 不嵌入環境值。不得輸出或記錄真實 Key。

## 4. 驗證策略

- 先以單元測試驗證 resolver precedence、空白環境變數、keyring fallback、取消/clear、Region validation、HTTP header/host/redirect、401/403 單次 reentry、429/5xx/timeout、有 WAV 輸出及 no-key JSON serialization。
- GUI integration 使用 mock Credential Manager 與 fake HTTP transport；Tk dialog 控制由假輸入回應；檢查 MainWindow/SettingsDialog 僅在 UI thread 修改 widgets，worker 在背景執行。涵蓋 provider=Mock 不發請求、Azure user-confirmation=false 不發 synthesis 請求、true 在 fake Azure 下完成工作。
- 執行完整 `pytest`（專案使用 `pyproject.toml` 的設定）；如有 Tk session 缺失，必須在 Windows 桌面 session 執行 GUI integration，不能將 skip 算通過。
- 執行 Windows PyInstaller onedir build/self-check 和 mock-only GUI 啟動驗證，確認 binary/打包輸入沒有 fake secret sentinel；不執行 Live Azure call。
- 檢查 Git diff/status，確認沒有 `.env`、憑證檔、真實 Key、額外未授權資源建立或不相關改寫。此 repository 目前無初始 commit、全檔未追蹤；完成後不自動 commit/push/merge。

## 5. 變更界線與 Human Gate #2

實作/測試範圍限於本計畫列出的 Azure Speech credential、TTS adapter/runtime route、GUI、測試、受影響 SDD 與 packaging checks。維持 Mock 預設、NT$0 費用上限、未知費用阻擋、固定 Azure public Speech hosts、無其他 provider fallback；不改 Azure resource、計費、帳號、voice acceptance 或正式 v1 聲音驗收。

此計畫已細化 SDD Gate #1 已核准的 WHAT。使用者於 2026-10-22 核准本計畫的建議界線，授權本機原始碼/測試實作與離線驗證。Gate #2 不授權真實 API 呼叫、費用/額度消耗、Azure 資源建立、commit 或發布。實際 Azure 認證、服務限制、帳務/額度及音質驗收仍未完成。

## 6. 官方技術參考

- [Microsoft Learn：Speech text-to-speech REST API](https://learn.microsoft.com/en-us/azure/ai-services/speech-service/rest-text-to-speech)：Azure TTS 的 region endpoint、SSML、認證 header 與輸出格式。
- [Microsoft Learn：Speech text-to-speech quickstart](https://learn.microsoft.com/en-us/azure/ai-services/speech-service/get-started-text-to-speech)：POST `{region}.tts.speech.microsoft.com/cognitiveservices/v1` 及 `Ocp-Apim-Subscription-Key` 範例。
- [Microsoft Learn：Private link 的 Speech endpoint/voices list 範例](https://learn.microsoft.com/en-us/azure/ai-services/speech-service/speech-services-private-link)：voices-list endpoint 用來確認 Speech endpoint 能回應 voice 清單；本計畫僅採 public regional endpoint。
- [Microsoft Learn：Azure Speech quotas and limits](https://learn.microsoft.com/en-us/azure/ai-services/speech-service/speech-services-quotas-and-limits)：F0/S0 TTS 限制及免費層限制。
- [Microsoft Azure：Speech pricing](https://azure.microsoft.com/en-us/pricing/details/speech/) 與 [Microsoft Learn：TTS billable characters](https://learn.microsoft.com/en-us/azure/ai-services/speech-service/text-to-speech)：定價及中文字符計費規則，實際使用前須重新核對。
