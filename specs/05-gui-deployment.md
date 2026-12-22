# GUI、設定、安全與部署

> **現況對齊（2026-12-22，HEAD `b100881`）**：以下舊內容部分過時，**以程式為準**。現況：主介面為單頁版面（無頁籤，左欄建立故事＋工作歷史、右欄編輯器）；設定頁 TTS provider 可選 azure／gemini／mock（非僅 azure），Gemini 聲線獨立下拉（預設 Achernar）、金鑰環境變數 `GEMINI_API_KEY`；背景音樂開關與音量滑桿、句級韻律／contour 開關在設定頁；基準語速預設 0.8；設定時長為參考值，GUI 不再建議補足／刪減字數湊時長。費用政策：Azure F0 NT$0 確認、Gemini 使用者確認付費例外（specs/09、42）。部署與安全段（PyInstaller onedir、環境變數金鑰、不使用 Credential Manager）仍有效。

## GUI 畫面
主視窗：故事主題輸入框、長度 10/15/20 分鐘、聲線下拉、速度 80–100%、產生按鈕、取消按鈕、進度條、狀態/錯誤訊息、輸出路徑、開啟資料夾。
設定視窗（2026-12-19 區域設定修訂）：LLM API Base URL、Model 與單一「連線測試並載入模型清單」按鈕（只呼叫 GET /models）；TTS Provider（僅 azure）與 Azure Region readonly 下拉選單（顯示 `slug｜中文說明` 之 16 項精選地區，實際區域值直接儲存於 settings.json）；「憑證管理」一列式 API Key 管理（環境變數名稱｜值｜☑顯示｜儲存｜清除，LLM／Azure 各一列）；聲線管理（取得 Azure 聲線清單（含連線測試）、候選加入／移除、手動聲線 ID）；故事輸出設定（時長清單、輸出目錄與瀏覽）。設定視窗不再顯示靜態說明文字；Machine scope 限制與 NT$0 政策改以操作後的狀態列訊息與遠端逐次授權對話框傳達。費用限制維持每篇新增 API 上限 NT$0（不可設定，見 09）。

## 狀態與 UI
- 啟動時檢查 ffmpeg/ffprobe、可寫資料夾、API 設定；缺失提供修復說明。
- 工作或發音流程失敗時，除狀態列外必須以 `messagebox.showerror` 彈窗顯示錯誤代碼、繁中說明與已消毒的診斷細節（如 MP3 實測時長與預期時長差距、工具 exit code 與 stderr 尾段）；細節不得包含金鑰或完整服務端回應。
- manifest 的 job／segment／pronunciation chunk 失敗記錄除 `error_code` 外需保存 `error_detail`（schema v2；v1 讀取相容），供歷史工作診斷。
- 產生中禁止重複提交相同工作；進度百分比按階段權重估算並明示非精確 ETA。
- 背景 worker 透過 thread-safe queue 傳送事件，Tkinter 只能由主執行緒更新。
- Cancel 設置 token；進行中的遠端請求可能不能即時取消。

## 設定與安全
- settings.json 只保存非敏感設定；LLM/Azure Speech Key 從設定指定的 Windows 使用者環境變數讀取，預設名稱分別為 `LLMSHARE_API_KEY`、`AZURE_SPEECH_KEY`。Azure Speech Region 是非機密設定，實際區域值直接存於 `tts.region`，不讀取區域環境變數；舊 schema v1/v2 設定會把舊區域環境變數的有效值一次遷移至 settings.json，並保留使用者的環境變數不動。應用程式不使用 Credential Manager。
- log 不得寫入 Key、完整請求標頭、敏感回應；提供「清除金鑰」操作。
- 資料目錄採 `%LOCALAPPDATA%/DreamStory/`；輸出預設 `%USERPROFILE%/Music/DreamStory/`，可設定。
- 不使用 admin 權限；不得自行開放入站網路埠。

## 發行
- 目標 Windows 10/11 x64，Python 3.12 於建置環境；終端使用者不需自行安裝 Python。
- PyInstaller `onedir`，附執行所需 DLL/資源；FFmpeg 可隨附合規二進位，或提供首次設定下載/指定路徑方案（正式決策見 08）。
- `scripts/build.ps1`：檢查環境 → 安裝鎖定版本依賴 → 執行測試 → 建置 → 驗證輸出。
- 對 FFmpeg 及其他第三方元件保留 LICENSE/NOTICE；發行前確認實際取得之 FFmpeg build 授權義務。
- 不承諾可在所有 Windows 裝置免警告執行；SmartScreen/防毒誤判需實機測試。

## 部署驗收

必要驗收直接在目前 Windows x64 開發環境執行：建置 onedir 後執行 `DreamStory.exe --self-check` 並確認 GUI 可啟動；使用無 API Key 的 Mock 模式驗證一鍵產生、輸出、關閉重開後恢復，以及含中文與空白的輸出路徑。金鑰儲存流程以測試資料驗證，不把真實 Key 寫入文件或日誌。

乾淨 Windows、無 Python 環境的部署驗證為正式發布前選用測試，不是目前開發、測試、建置或階段完成的門檻。不得為此專案自行啟用 Windows Sandbox、Hyper-V、WSL 或建立虛擬機。真實 API 單篇輸出仍屬階段 E，須由使用者另行提供前置條件並明確授權。

## Azure Speech 設定與安全
- TTS Provider 預設 azure（設定視窗只提供 azure；舊設定值 mock 照舊可載入，其去留列為後續重新評估項目）。選擇 azure 不會自動連線；使用者按下連線測試或開始 Azure 工作才發出請求。
- API Key 預設遮蔽，每組 Key 以「名稱｜值｜☑顯示｜儲存｜清除」一列管理。清除只操作 Windows 使用者層與目前程序；Machine scope 不由應用程式處理。設定檔不存 Key。
- Azure Region 以 readonly 下拉選單選取（16 項精選地區，顯示 `slug｜中文說明`；legacy slug 顯示 `slug（未在精選清單）` 並可改選），一般設定儲存時直接寫入 settings.json。區域環境變數僅於一次性舊設定遷移時讀取；不提供區域環境變數編輯、儲存或清除操作。
- Key 和認證錯誤文字不得進入 log、例外訊息、錯誤回報、JSON、manifest、cache、音檔或 EXE；不使用明文檔案回退。
- Tk widget 操作只在 UI thread；連線測試、TTS HTTP 請求在背景執行。認證替代透過 UI thread 收集一次輸入。

## 2026-10-22 核准 GUI 與憑證修訂

- 建立故事頁提供獨立主題輸入、故事文字生成按鈕、可編輯草稿區與產生語音按鈕。時長和聲線下拉選項由設定清單載入；貼上／TXT 匯入保留直接朗讀及權利確認流程。
- 故事編輯區下方即時顯示「字數｜預估朗讀時長」（估算式：非空白字數 × 60 ÷ (250 × 語速)，隨文字、語速、時長變動即時重算；主題生成、貼上故事、匯入 TXT 皆適用）。預估與目標時長比較使用 ±15% 提醒範圍：超出時以警示色顯示差距秒數與建議增刪字數，且按下「產生語音／開始工作」時彈出確認框（偏短提示補足字數、偏長提示刪減字數；提醒不阻擋有效音檔輸出，選擇取消時不建立工作、不呼叫 TTS/LLM）。估算僅供警示；MP3 以實測格式、正值時長及非空進行驗證，不與目標時長比較。
- 設定頁可編輯 LLM/Azure 環境變數名稱、以遮罩顯示目前值並用 ☑顯示 切換，提供分開的環境變數儲存／清除按鈕。清除只操作 Windows 使用者層與目前程序；Machine scope 不由應用程式處理。設定檔不存 Key。
- LLM 區塊提供單一「連線測試並載入模型清單」按鈕（只查 `/models`，成功同時更新模型選項與回報連線結果，失敗保留原選擇）；TTS 設定提供「取得 Azure 聲線清單（含連線測試）」，篩選 `zh-TW` 並讓使用者加入候選，亦可手動輸入聲線 ID。
- 歷史清單分開提供「開啟工作資料夾」及「開啟輸出資料夾」，另有刪除按鈕。輸出不存在時不得 fallback 至工作資料夾；工作進行中禁刪，刪除前顯示標題及路徑並要求確認。
- 任何耗時 API、檔案刪除及資料夾開啟操作仍遵守 Tk 主執行緒與背景工作邊界；錯誤訊息不得包含金鑰值。
