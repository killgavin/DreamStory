# DreamStory — 正式專案總覽

- 文件版本：SDD 1.0-RC2（成本決策已確認，部分產品選項待確認）
- 日期：2026-10-22
- 狀態：可進行 Mock 開發；正式雲端整合須完成聲線與帳務驗證
- 平台：Windows 10/11 x64；Python 3.12；繁體中文（台灣）

## 1. 目的與成功定義
為約 10 歲兒童製作安靜、溫和、適合睡前收聽的原創中文故事，輸出可離線播放的 MP3。私人用途；不提供帳號、雲端同步、Podcast 發布、服務端部署。

成功標準：首次設定後輸入主題，單擊「產生故事」即可完成；10/15/20 分鐘可選；以實際音檔時長驗收；支援失敗重試與段落快取；Windows EXE 可啟動並顯示明確錯誤。

## 2. 固定決策
- GUI：Tkinter（含背景工作執行緒與主執行緒 UI 更新）
- LLM：OpenAI-compatible Chat Completions adapter，Base URL/Model 可設定；支援 Ollama OpenAI-compatible endpoint；預設僅允許本機端點
- TTS：Azure Speech 為正式 TTS，Mock TTS 為開發測試預設零 API 收費試用 adapter；Azure AI Speech 保留但預設停用，需另行驗證帳務與聲線，絕不保證服務可用性
- 音訊：FFmpeg/ffprobe；MP3 CBR 128 kbps、44.1 kHz、單聲道（V1 預設）
- 快取/工作紀錄：本機 JSON manifest + 檔案快取；原子寫入，不引入 DB
- 密鑰：Windows Credential Manager 或 DPAPI 保護，禁止明文寫入 settings.json
- 發行：PyInstaller onedir 優先，附 FFmpeg 授權/來源說明；可另行評估 onefile

- 成本政策：每篇付費 API 預算 NT$0；禁止自動使用需付費或費率未知的遠端 API，禁止自動付費備援。程式無法保證第三方免費服務永久免費。

## 3. 版本邊界
V1 必須：原創故事、單一旁白、三聲線候選、段落 TTS、快取、音檔後製、錯誤恢復、GUI、打包、Mock 測試。
V1 不包含：角色配音、雲端帳號、背景音樂、手機 APP、Docker、定時任務、多代理、聲音複製、Podcast 發布。

## 4. 待確認事項
見 `08-decisions.md`；未決項不得由 Agent 偷偷視為已經獲得使用者同意。可以先使用標記為「暫定」的值開發 Mock 模式。
