# 已確認決策（RC5）

| ID | 決策 | 狀態 |
|---|---|---|
| D-01 | Windows x64 / Python 3.12 / Tkinter / 私人使用 / MP3 | CONFIRMED |
| D-02 | LLM 使用 OpenAI-compatible API，Base URL `https://llm-share.duotify.com/v1`，模型 `deepseek-v4.1-flash` | CONFIRMED |
| D-03 | 認證採 Authorization: Bearer API Key，金鑰不得寫入 JSON/日誌 | CONFIRMED |
| D-04 | LLMShare 為既有月租，超額停用；每篇新增按次費用上限 NT$0（不含月租） | USER-CONFIRMED，實際錯誤碼與帳務側硬限制待整合驗證 |
| D-05 | 正式 TTS 採 Azure Speech；帳號申請與真實 TTS 驗證延後 | CONFIRMED |
| D-06 | 第一階段用 Mock TTS，不以 edge-tts 取代正式 Azure 設計 | CONFIRMED |
| D-07 | Ollama 暫不納入 v1 實作 | CONFIRMED |
| D-08 | GUI 預設 15 分鐘、語速 90%、無背景音、無人工中途確認 | PROVISIONAL |
| D-09 | FFmpeg onedir 隨附，須檢查授權與來源 | PROVISIONAL |
| D-10 | Azure 聲線預設 HsiaoChen 候選，需試聽後確認 | PENDING |

**未決事項**：Azure 訂閱/F0 額度/區域、實際聲線及計費；LLMShare API JSON 相容性與額度錯誤回應；FFmpeg 授權；實際 MP3 長度與音質驗收。這些不阻擋 Mock 階段。

## 新增決策：故事來源及長度
既有故事支援貼上及 TXT；預設直接朗讀，可選 AI 修飾；短篇與長篇均支援，不設固定字數或時間上限。實際受磁碟、API 單次限制與訂閱額度制約。

## Azure Speech Key 管理決議（2026-10-22）
- Gate #1 與 Gate #2 已核准本機實作和離線驗證；真實 Azure API、資源建立、commit 與發布不在授權內。
- Azure TTS 預設仍為 Mock。使用者明確觸發連線測試或 Azure TTS 後才允許連線；每篇 TTS 前必須確認 F0 且仍在免費額度，費用未知即停止。
- 舊 Key 來源順序及 Credential Manager 核准紀錄保留於規格 17／18；本次現行決策改為設定指定的使用者環境變數，且不管理既存 Credential Manager 項目。Key 不得寫入明文檔案或打包產物。

## 故事、設定與歷史改版決議（2026-10-22）

- 故事與語音採兩步驟；生成草稿以工作 manifest 為單一來源，使用者可編輯後再產生語音。已保存草稿的恢復不得重呼叫 LLM。
- Credential Manager 方式全面捨棄：程式不讀寫、清除或遷移現有值；金鑰使用可設定名稱的 Windows 使用者環境變數，設定 JSON 只記變數名稱。使用者層值可由同一 Windows 使用者下的程序讀取，是採此方案後的殘餘風險。
- 時長候選預設 10、15、20，允許使用者設定正整數清單；聲線候選預設 `zh-TW-HsiaoChenNeural`，可由 Azure `zh-TW` 清單取得或手動新增。
- 模型清單載入與 LLM 連線測試均僅操作 `/models`；新故事生成仍遵守逐次遠端授權與 NT$0 政策。
- 單筆工作刪除必須經確認，只刪工作資料夾及 manifest 指定輸出檔，保留共享快取；歷史工作與輸出資料夾操作分開。

## 發音覆寫決策（2026-10-22）

- 首輪候選由既有 OpenAI-compatible LLM 提供，不新增字典依賴；候選只供人工確認。模型不提供可信 offset，服務端只在核心文字區間內唯一比對引用與目標字後保存位置。
- Job manifest schema v2 使用 source-text SHA-256 及 Python code-point `[start, end)`；v1 工作載入時補空發音欄位，不作批次遷移。
- TTS 只使用明確確認的注音覆寫。Azure 使用 SAPI 注音 phoneme；provider、segment 與 cross-job cache 共用有效覆寫 digest 及 transform version。
- 長篇分析採有 context/core 邊界的專用 chunk；每個區塊與每次重試均重驗一次性主機與 NT$0 授權，拒絕或取消後不送下一區塊。
- 完成工作校正以獨立 parent/child job 保存；只重合成受影響片段，若來源 WAV 不足以安全重用則先確認完整範圍。真實 API 與聽感驗收仍須另外明確核准。
