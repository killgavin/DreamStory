# LLM API 契約（RC3）

## 已確認
- Protocol: OpenAI-compatible HTTP JSON。Base URL：`https://llm-share.duotify.com/v1`。
- `GET /models`：列出模型；`POST /chat/completions`：生成故事。
- 測試 Model ID：`deepseek-v4.1-flash`。
- 認證：`Authorization: Bearer <API_KEY>`；金鑰不放在 JSON、原始碼、EXE 或記錄中。
- Windows Credential Manager 儲存機密；UI 只顯示「已設定／未設定」，不可回顯明文。

## 呼叫契約
- HTTP timeout：連線 10 秒、整體請求 180 秒（可設定）；取消為合作式。
- 請求 Headers：`Authorization`、`Content-Type: application/json`。不得記錄 Headers 原文。
- POST Body 最低欄位：`model`、`messages`、`temperature`；`response_format`、`seed`、`max_tokens` 均屬待能力探測功能，**不可預設支援**。
- 回應從 `choices[0].message.content` 讀取；檢查空值、JSON/文字型態、`finish_reason`，記錄 `usage`（若存在）。
- 先嘗試結構化 JSON 提示詞；若服務不支援 JSON mode，採文字輸出解析與 Schema 驗證，禁止靜默接受無效故事。
- 429/502/503/504、網路暫時故障：最多 2 次重試，指數退避 2 秒與 5 秒；401/403/400 不重試；每次重試前重查零成本政策。
- 使用固定請求識別碼供本機追蹤；不要假設服務支援冪等鍵，請求逾時後重試可能重複計算。
- 模型清單載入失敗不阻止手動輸入 Model ID。

## 零成本閘門（強制）
1. 預設 `mock_mode=true`、`allow_remote=false`，不可自動送出任何 LLM 遠端請求。
2. 僅在使用者啟用遠端模式、核准目標主機，並有可核實的零費用條件時才允許呼叫。
3. 未知帳務政策、需綁付費帳戶且無硬限制，回傳 `COST_POLICY_BLOCKED`。
4. API Key 存在不代表允許計費；禁止自動切換到其他模型或供應商。

## 安全邊界
- HTTPS 必須驗證 TLS 憑證；不得關閉憑證驗證。
- Base URL 僅可使用使用者明確設定的 HTTPS 主機，避免任意重新導向時轉送 Bearer Key；跨主機 redirect 應阻擋。
- 故事 Prompt 及回應可能傳送到第三方服務，首次啟用前提示隱私與供應商條款。

## Mock / 整合驗收
- LLM-01：Mock 產出符合 StoryResult Schema 的原創故事。
- LLM-02：驗證 Bearer Header 正確注入，但測試記錄不得包含金鑰。
- LLM-03：401 直接回報 `AUTH_FAILED`，不重試。
- LLM-04：429 可重試，超限回報 `RATE_LIMITED`。
- LLM-05：無效 JSON/空 content 回報 `INVALID_LLM_OUTPUT`。
- LLM-06：未核實免費條件時，不得發出任何網路請求。
- LLM-07：模型清單失敗後仍可手動設定 Model ID。
- LLM-08：測試使用 stub server，禁止 CI 呼叫真實服務。

## 待外部驗證
- `GET /models` 是否回傳標準 `data[].id`。
- `POST /chat/completions` 是否接受指定模型、temperature 與 token 限制。
- 是否支援 `response_format`、串流、`usage`，及其回應欄位。
- 費率、免費額度、計費封頂與資料留存政策。
