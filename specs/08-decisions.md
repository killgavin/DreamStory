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
