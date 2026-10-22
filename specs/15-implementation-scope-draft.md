# DreamStory 實作範圍規格草案（依 SDD v1.0-RC6）

## 工作流程狀態

Specification: APPROVED (依使用者要求以原始 RC6 作為實作基準)  
Plan: APPROVED（使用者已核准 `16-implementation-plan-draft.md`）  
Implementation: A–D 本機 Mock 已實作；本機 onedir 建置與 EXE 啟動驗證完成；乾淨 Windows 部署檢查為發布前選用項目

### 核准後實作紀錄（2026-10-22）

Gate #2 核准後，A–D 離線 Mock 原型及本機 onedir 建置已完成，84 項離線測試通過。本機打包 EXE self-check 與 GUI 啟動探測亦已通過。原型限制、建置資訊、未驗證項目與命令見 `docs/validation/2026-10-22-local-mock.md`。依使用者 2026-10-22 的策略調整，開發、pytest、Mock API 與打包均直接在目前 Windows 環境執行；乾淨 Windows 部署驗證為正式發布前選用項目，不阻擋開發，且不使用 Sandbox、Hyper-V、WSL 或 VM。階段 E 尚未執行；本機 Mock 結果不代表正式 v1 或真實語音驗收通過。

使用者要求「依照規格文件開始實作」，因此以 ZIP 內原始 RC6 `specs/00`–`specs/14` 作為 Gate #1 核准的 WHAT 基準。本文件是衝突盤點與驗收對照，不取代原始規格；第 6 節的處理決策依使用者已核准的 `specs/16-implementation-plan-draft.md` 執行。

## 1. 來源與現況

- 基準文件是 `archive/specifications/2026-10-22/DreamStory_SDD_v1.0_RC6.zip`，SHA-256 記錄在同目錄 `ARCHIVE.md`。
- ZIP 內的 README、設定範例及 `specs/00`–`specs/14` 已保留原樣；根目錄規格是供開發閱讀的副本。
- 檢查時專案目錄沒有既有程式碼、測試、建置腳本或 Git repository，因此目前沒有可確認的產品執行行為或相容性基線。
- 規格包內標為 RC2、RC3、RC5、RC6 的文件並存。文件標示的「已確認」或「USER-CONFIRMED」是文件中的聲明，不視為本對話中新授權的外部呼叫或帳務事實。

## 2. 目標

建立供私人本機使用的 Windows 10/11 x64、Python 3.12、Tkinter 繁體中文應用程式，依 RC6 產生或朗讀故事並輸出可離線播放的 MP3。故事以約 10 歲兒童睡前聆聽為體驗目標，不宣稱醫療或助眠效果。

## 3. 草案範圍

1. 依規格 A–D 建立可離線測試的 Mock 原型：故事資料與品質檢查、工作流程與恢復、Mock TTS 與音訊處理、GUI、打包及原型驗收。
2. 支援主題生成（主題 1–100 字、10/15/20 分鐘）及既有故事貼上/TXT 匯入；既有故事預設直接朗讀，可選 AI 修飾；原文不可覆寫。
3. 既有故事可處理長篇，不以固定字數或分鐘數拒絕；實際上限由磁碟、記憶體及 Provider 限制決定，分段需保持順序與內容完整，並可由有效檢查點恢復。
4. A 階段納入 OpenAI-compatible LLM adapter 與離線 Fake/Stub 測試；執行預設 Mock。真實遠端請求不得由 CI、一般 Mock 驗收、重試或 fallback 自動觸發；只允許使用者明確啟用的連線測試/工作，且須符合 Gate #2 已核准的 NT$0 成本閘門。外部帳務仍須在 E 階段驗證。
5. Azure Speech 真實合成與聲線/音質/帳務驗證屬階段 E，先延期；Mock 原型不代表正式語音品質或正式 v1 驗收通過。A–D 不使用 edge-tts，也不建立 Azure 資源。

## 4. 需求與驗收條件

- **AC-01 主題故事：** 空主題及超過 100 字須拒絕並提示；有效主題可選 10/15/20 分鐘，預設 15 分鐘。
- **AC-02 既有故事：** 可貼上或匯入 UTF-8/UTF-8 BOM TXT；直接朗讀不呼叫 LLM；可選修飾但能還原原文。
- **AC-03 長篇完整性：** 100,000 字以上 Mock 測試可分段、恢復與合併，段落順序及文字覆蓋率 100%；沒有規格外固定故事長度上限。
- **AC-04 工作恢復：** manifest/片段狀態可恢復；只重做無效或失敗片段；不完整音訊不得標為成功或覆蓋既有輸出。
- **AC-05 音訊：** Mock 產物可驗證；FFmpeg/ffprobe 後製得到規格指定格式，輸出 MP3 可解碼、時長符合可判定的 Mock 驗收界線。
- **AC-06 UI：** 耗時工作不阻塞 Tkinter；可看到進度、取消、錯誤與輸出路徑；主執行緒負責 UI 更新。
- **AC-07 機密：** Key 不寫入設定 JSON、日誌、例外或測試快照；沒有 Key 時仍可跑 Mock。
- **AC-08 隔離：** 離線測試與 CI 只使用 Fake/Stub；真實 API 測試預設關閉，不能由重試或 Provider fallback 自動觸發。
- **AC-09 原型與正式版本區分：** A–D 驗收只可標示 Mock 原型；正式 v1 尚須完成階段 E 的 Azure、聲線、費用與聽感驗收。
- **AC-10 規格測試對應：** 核准後的計畫需將 `06-acceptance-tests.md` AT-01–AT-15 及 `14-existing-story-longform.md` IMPORT-01–IMPORT-08 映射到可重現測試；真實服務證據與本機 Mock 測試分開報告。乾淨 Windows 部署驗證僅為發布前選用測試，不得成為目前開發門檻。

## 5. 約束與非目標

- 採用規格指定的本機 Tkinter 架構；不新增帳號、雲端同步、服務端、Docker、資料庫、Podcast、背景音樂、手機 App、聲音複製或自動付費備援。
- 預設 Mock；不得把未核實的第三方免費/零額外費用宣稱為保證。
- 使用 Credential Manager 或經核准的 Windows 機密保護機制；TLS 憑證驗證不可停用，跨主機 redirect 不得轉送 Bearer Key。
- 長篇限制以可用資源和實際 Provider 限制回報；不可靜默截斷或覆寫使用者原文。
- FFmpeg 隨附方式及實際 build 授權須在發行計畫中確認；此草案不授權下載或散布外部二進位。

## 6. 規格衝突與草案處理建議

以下項目須在批准 WHAT 前確認；不得將建議視為已決定：

1. **LLM 成本閘門：** `08`/`09` 記載 LLMShare 既有月租、每篇無額外按次費，允許使用者輸入 Key 後啟用；`10` 要求可核實零費條件，否則阻擋。建議：A–D 預設 Mock；adapter 可用離線 Stub 驗證；真實請求只由使用者明確啟用，且在帳務條件未核實前阻擋。
2. **TTS provider：** README/`04`/`08`/`12`/`13` 指定 A–D Mock、正式 Azure 延期且不納入 edge-tts；`config/settings.example.json` 卻寫 `provider=edge`。建議以 Mock 作為 A–D 執行設定，Azure 留待 E，edge 不屬 v1。
3. **重試數：** `01` 通用最多 3 次、`10` LLM 最多 2 次重試、`04` TTS 每段最多 3 次，未統一「次數」是總嘗試或額外重試。Gate #2 已核准 `specs/16` 對 LLM 的解讀：最多 3 次額外重試、總計最多 4 次呼叫；TTS 每段最多 3 次總嘗試。
4. **狀態名稱：** `02` 的工作狀態、`12` 階段 B 狀態及 `14` 片段狀態命名不同。需明確區分 job 與 segment 狀態及恢復條件。
5. **分階段與 DoD：** `12` 的 A–D/E 與 `07` 的 M0–M5 順序不完全一致；`06` DoD 同時涉及 Mock 與真實 TTS 聽感。依核准計畫以 `12` 的 A–D/E 作產品驗收階段，並將原型 DoD 與正式 v1 DoD 分開。使用者後續明確調整部署策略：乾淨 Windows 部署驗證為發布前選用項目，不再列入原型或開發必要條件。
6. **LLM timeout：** `01` 提到預設 120 秒，設定範例及 `10` 為 180 秒。需於計畫中指定單一預設與可設定範圍。

## 7. Gate #1 基準與後續核准

Gate #1 的核准範圍是原始 RC6 WHAT：A–D Mock 原型、既有故事/長篇支援，以及 Azure 階段 E 延期等文件明訂內容。Gate #2 已於 2026-10-22 核准 `specs/16-implementation-plan-draft.md` 的 HOW 決策。本核准不授權真實 API 請求、費用/額度消耗、建立 Azure 資源或 E 階段測試。

