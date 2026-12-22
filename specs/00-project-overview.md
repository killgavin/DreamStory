# DreamStory — 正式專案總覽

> **現況對齊（2026-12-22，HEAD `b100881`）**：本文件以下舊內容為早期 SDD 歷史，與現行程式衝突時**以程式與較新 specs 為準**。現況：三種模式（原創睡前、成語典故、成語睡前直接寓意）；TTS provider 為 `azure`（預設、F0 免費／發音校正後備）、`gemini`（主力、使用者確認付費例外，見 specs/09、42）、`mock`（離線測試）；背景音樂已實作（本機合成、可開關與調音量，見 specs/33）；睡前配音 profile（-24 LUFS、四階段韻律、頭尾音樂，specs/37）、句級韻律（specs/40，Gemini 時跳過標註）；設定時長為參考值、不灌水不截短；生成流程版本 `plan-review-v9`。V1 不包含清單中的「背景音樂」已失效；角色配音、雲端帳號、手機 APP、聲音複製仍不包含。

- 文件版本：SDD 1.0-RC2（成本決策已確認，部分產品選項待確認）
- 日期：2026-10-22
- 狀態：Azure Speech Key 管理與本機 adapter 實作完成；真實服務、帳務/額度與聲線驗收仍未完成
- 平台：Windows 10/11 x64；Python 3.12；繁體中文（台灣）

## 1. 目的與成功定義
為約 10 歲兒童製作安靜、溫和、適合睡前收聽的原創中文故事，輸出可離線播放的 MP3。私人用途；不提供帳號、雲端同步、Podcast 發布、服務端部署。

成功標準：首次設定後輸入主題，單擊「產生故事」即可完成；10/15/20 分鐘可選；以實際音檔時長驗收；支援失敗重試與段落快取；Windows EXE 可啟動並顯示明確錯誤。

## 2. 固定決策
- GUI：Tkinter（含背景工作執行緒與主執行緒 UI 更新）
- LLM：OpenAI-compatible Chat Completions adapter，Base URL/Model 可設定；支援 Ollama OpenAI-compatible endpoint；預設僅允許本機端點
- TTS：正式 Provider 為 Azure Speech；Mock TTS 維持預設且離線。Azure REST adapter 與 GUI 流程已依 Gate #2 授權實作；真實服務驗證、帳務/額度與聲線驗收仍待階段 E。
- 音訊：FFmpeg/ffprobe；MP3 CBR 128 kbps、44.1 kHz、單聲道（V1 預設）
- 快取/工作紀錄：本機 JSON manifest + 檔案快取；原子寫入，不引入 DB
- 密鑰：使用設定指定的環境變數名稱，預設 `LLMSHARE_API_KEY`、`AZURE_SPEECH_KEY`；只保存於 Windows 使用者環境變數及目前程序，不得寫入設定 JSON；程式不使用 Credential Manager
- 發行：PyInstaller onedir 優先，附 FFmpeg 授權/來源說明；可另行評估 onefile

- 成本政策：每篇付費 API 預算 NT$0；禁止自動使用需付費或費率未知的遠端 API，禁止自動付費備援。程式無法保證第三方免費服務永久免費。

## 3. 版本邊界
V1 必須：原創故事、單一旁白、三聲線候選、段落 TTS、快取、音檔後製、錯誤恢復、GUI、打包、Mock 測試。
V1 不包含：角色配音、雲端帳號、背景音樂、手機 APP、Docker、定時任務、多代理、聲音複製、Podcast 發布。

## 4. 待確認事項
見 `08-decisions.md`；未決項不得由 Agent 偷偷視為已經獲得使用者同意。可以先使用標記為「暫定」的值開發 Mock 模式。

## 5. 2026-10-22 核准修訂：故事流程、設定與工作歷史

本節依 `19-main-workflow-settings-history.md` 取代本文件中與本次需求相衝突的舊決策：主題故事文字與語音分兩步驟；草稿可編輯並保存於 manifest，只有明確開始語音時才進入 TTS。時長清單由設定提供（預設 10、15、20 分鐘），聲線候選可由 Azure `zh-TW` 清單更新或手動新增。

LLM/Azure Key 僅使用設定指定的 Windows 使用者環境變數；設定檔只存變數名稱。程式完全不讀寫、清除或遷移 Windows Credential Manager 項目。LLM 模型清單與連線測試分開操作，兩者只呼叫 `/models`；測試不生成故事。保留既有遠端呼叫確認及每篇新增費用 NT$0 的 fail-closed 政策。

工作歷史支援分別開啟工作與輸出資料夾，以及經確認後刪除單一工作資料夾與 manifest 指定輸出檔。共用快取不隨單筆工作刪除。新驗收與實作細節見規格 19、計畫 20。
