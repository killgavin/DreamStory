# Azure Speech API Key 管理與執行階段使用規格

> **後續狀態修訂（2026-10-22）：** 本文件記載 Credential Manager 方案的歷史規格與核准證據。新核准的 `19-main-workflow-settings-history.md` 已取代其中所有 Credential Manager 讀取／寫入／清除規範。現行產品要求使用設定指定的 Windows 使用者環境變數；程式不得讀取、寫入、清除或遷移 Credential Manager 項目。本文以下內容保留為歷史紀錄，不再作為現行實作要求。

> 狀態：Human Gate #1（WHAT）與 Human Gate #2（HOW）均已核准；本機實作完成，離線驗證結果記錄於 `docs/validation/2026-10-22-azure-key-management.md`。\
> 日期：2026-10-22\
> 適用專案：DreamStory

## 1. 目的與 Gate #1 前現況快照（2026-10-22）

本規格調整 Azure Speech 憑證取得、設定 GUI 與執行階段使用方式，並讓使用者能以有效憑證完成 Azure TTS。不得重做已存在的能力。

目前已有：

- `app/security/credentials.py`：只接受 Windows Credential Manager backend 的憑證封裝。
- `app/gui/settings_dialog.py`：Azure Region 與遮蔽的 Key 欄位、Credential Manager 儲存/清除入口；目前輸入後儲存會自動持久化。
- `app/config/settings.py`：TTS provider/region 設定；設定 JSON 拒絕儲存 secret。
- `app/tts/providers.py`：Azure SSML builder 與停用的 Azure adapter；目前不會送出 Azure 請求。
- Mock TTS 與去敏錯誤處理測試。

本次應重用上述憑證儲存、設定及測試架構；只補齊缺少的來源解析、暫存/選擇性儲存、Azure 連線與合成路徑、GUI 狀態及回歸覆蓋。

## 2. 規格變更範圍

- 正式環境變數為 `AZURE_SPEECH_KEY`，優先於其他憑證來源；空白值視為未設定。
- Region 可使用 `AZURE_SPEECH_REGION`；未設定時可由 GUI 輸入或選擇。Region 是非機密設定，可沿用既有 settings.json。
- 在明確使用 Azure Speech 的操作中，若沒有可用憑證，顯示 GUI Key 輸入介面。取消時停止該操作，不呼叫 Azure，顯示明確提示。
- 手動輸入的 Key 可供目前執行階段使用，不得因未勾選安全儲存而遺失當次 TTS 所需憑證。
- 只有勾選「安全儲存 API Key」才寫入既有 Windows Credential Manager；不得寫到 JSON、日誌、manifest、快取、輸出音檔或 EXE。
- 只在使用者明確觸發「測試連線」或選擇 Azure 並開始 TTS 工作時連線；啟動程式、開啟設定頁、讀取 Key 或選擇 Region 均不得自行觸發網路呼叫。
- API Key 只可送至對應 Azure Speech 服務端點。不得傳至 LLM、其他 TTS、遙測或錯誤回報服務。

## 3. API Key 來源與失敗處理

1. 優先使用非空 `AZURE_SPEECH_KEY`。
2. 環境變數不存在或空白時，可使用使用者明確勾選儲存的 Windows Credential Manager 憑證；若沒有已儲存憑證，顯示 GUI 輸入介面。Credential Manager 不可用時仍可用 GUI 手動輸入完成目前執行階段；不得回退到明文檔案儲存，安全儲存功能須明確提示不可用。
3. 手動輸入值預設只存於目前執行階段；勾選安全儲存後才可持久化。
4. Key 來源狀態顯示「環境變數」、「手動輸入」或「未設定」。經 Credential Manager 讀取的 Key 標示為「手動輸入（安全儲存）」，不得誤標成環境變數。
5. 認證失敗時顯示明確但不含 Key 的訊息，允許使用者提供一組替代 Key。替代值僅覆蓋目前工作/連線測試，不修改環境變數；每個明確操作至多進行一次替代憑證嘗試。替代值再度失敗即停止，不得無限重試。
6. 取消輸入、空白輸入或 Region 缺漏時，在發出 Azure 請求前停止並顯示原因。輸入取消不得使程式崩潰。
7. 「清除本次手動輸入」會清除目前執行階段暫存值及來源狀態；不隱式刪除使用者已持久儲存的憑證。使用者取消安全儲存勾選時，刪除既存 Credential Manager 值。

## 4. GUI 要求

Azure Speech 設定區提供：

- Key 欄位預設遮蔽；使用者按下「顯示」後才顯示完整值，再按一次恢復遮蔽。
- Azure Speech 連線測試按鈕；結果以非機密狀態訊息顯示，不阻塞 Tk 主執行緒。
- Key 來源狀態：「環境變數」、「手動輸入」或「未設定」；安全儲存讀回值須註明為手動輸入來源。
- 清除本次手動輸入按鈕。
- 新 Key 的「安全儲存 API Key」選項預設不勾選；若已有 Credential Manager Key，勾選狀態反映目前已儲存狀態。儲存後只能使用 Windows Credential Manager。
- Region 欄位使用 `AZURE_SPEECH_REGION` 作為優先來源；未設定時允許輸入或選擇。
- 認證錯誤、取消、缺 Region、連線成功與連線失敗等清楚且不含秘密的提示。

## 5. 安全與相容性

- Key 不得寫入 Log、例外訊息、錯誤報告、JSON、job manifest、story/cache metadata、輸出檔或 EXE。
- GUI 除非使用者主動按下顯示，否則不得顯示完整 Key。
- 既有 Mock TTS、離線測試、故事流程、快取、恢復及音訊後製行為維持原狀；未選擇 Azure 時不得呼叫 Azure。
- 既有 Azure 服務/區域/聲線限制及真實音質驗收不因憑證 GUI 完成而視為通過。
- 新增/調整 Azure 連線與合成不得在單元或 GUI 整合測試中使用真實憑證或呼叫 Azure；採 fake credential、可攔截 transport 與本機假回應測試。

## 6. 驗收條件

- AC-01：非空 `AZURE_SPEECH_KEY` 優先使用，且不要求輸入；Key 不出現在 GUI 明文欄位、日誌或檔案。
- AC-02：環境變數不存在/空白且未有安全儲存值時，Azure 操作顯示 GUI 輸入；輸入後可在同一執行階段完成 Azure TTS 工作。
- AC-03：未勾安全儲存的手動 Key 可用於當次工作；程式重啟後不保留。
- AC-04：勾選安全儲存後，憑證只存在 Windows Credential Manager，重啟後可讀取；JSON 不含 Key。
- AC-05：無效 Key 顯示認證失敗並允許一次替代輸入；再失敗即停止，沒有無限重試。
- AC-06：使用者取消或輸入空白時不崩潰、不再嘗試 Azure，顯示明確提示。
- AC-07：Region 使用環境變數或 GUI 值；兩者缺漏時，在發出請求前提示並停止。
- AC-08：設定頁可遮蔽/主動顯示 Key、顯示來源狀態、清除本次手動輸入及測試連線。
- AC-09：測試以假憑證和假傳輸證明 Key 僅傳給 Azure Speech，且不進 log、例外、JSON、manifest、快取或輸出檔。
- AC-10：離線 Mock TTS、現有工作流程及既有測試維持通過；Azure 單元/GUI 整合測試不連線、不產生費用。

## 7. 對既有 SDD 的影響與核准界線

本規格已通過 Gate #1，實作計畫亦已通過 Gate #2；本次本機實作已完成，取代既有 SDD 中「Azure adapter 永遠停用/目前階段禁止任何 Azure 呼叫」對本功能的限制。其他階段 E 完成條件（實際帳務/額度、服務限制、三聲線與音質聽感）仍保持未驗收。`specs/16-implementation-plan-draft.md` 中先前未授權 Live API 的 Gate #2 記錄仍是歷史核准狀態，不會由本規格自行追溯改寫；本次新授權不包含真實 Azure API 呼叫、費用/額度消耗、Azure 資源建立、commit 或發布。

### Gate #1 核准紀錄

使用者於 2026-10-22 核准本規格草案的建議界線：只允許使用者明確觸發 Azure 連線測試或 TTS；本次開發驗證不進行真實 Azure 呼叫；維持每篇 NT$0 上限且費用未知即阻擋；Key 來源依序為環境變數、先前明確安全儲存的 Credential Manager、GUI 輸入；取消安全儲存時刪除既存 Credential Manager Key。Gate #1 WHAT 已決議。

### Gate #2 核准紀錄

使用者於 2026-10-22 核准 `specs/18-azure-speech-key-management-plan.md` 所列建議實作計畫：僅在使用者明確選擇 Azure/按連線測試時連線；開發驗證採 Mock/fake transport、不呼叫真實 Azure；每篇 Azure TTS 前確認 F0 且仍在免費額度、NT$0 上限與費用未知即阻擋；以標準庫 HTTPS、單次認證替代、單元及 GUI 整合測試補齊功能並同步 SDD；執行 PyInstaller secret 檢查。本核准只授權本機實作與離線驗證，不授權真實 Azure、建資源、提交或發布。

## 8. 明確不在本次範圍

- 建立 Azure 資源、修改訂閱/計費方案、調整 Key/Region 以外服務設定。
- 三聲線比較、實際費用/額度測量、音質與人工聽感驗收；這些仍須依階段 E 獨立完成。
- LLM Key 流程、LLM 連線測試、其他 TTS provider 或整體故事生成架構重做。
- 將真實 Azure 憑證加入測試、打包或 Repository。
