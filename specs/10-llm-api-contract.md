# LLM API 契約（RC3）

## 已確認
- Protocol: OpenAI-compatible HTTP JSON。Base URL：`https://llm-share.duotify.com/v1`。
- `GET /models`：列出模型；`POST /chat/completions`：生成故事。
- 測試 Model ID：`deepseek-v4.1-flash`。
- 認證：`Authorization: Bearer <API_KEY>`；金鑰不放在 JSON、原始碼、EXE 或記錄中。
- LLM 執行期 Key 從 `llm.api_key_env_var` 指定的 Windows 使用者環境變數讀取，預設 `LLMSHARE_API_KEY`。設定頁可明確儲存／清除該變數；值預設遮罩、不進設定檔或日誌，且不查詢 Credential Manager。

## 呼叫契約
- HTTP timeout：TCP/TLS 連線階段使用 `connect_timeout_sec`（預設 10 秒）；連線後的 socket 讀取上限及每次請求整體 deadline 使用 `timeout_sec`（可設定）；取消為合作式。回應生成超過連線 timeout、但仍在整體 deadline 內時，請求應繼續等待。
- 請求 Headers：`Authorization`、`Content-Type: application/json`。不得記錄 Headers 原文。
- POST Body 最低欄位：`model`、`messages`、`temperature`；`response_format`、`seed`、`max_tokens` 均屬待能力探測功能，**不可預設支援**。
- 回應從 `choices[0].message.content` 讀取；檢查空值、JSON/文字型態、`finish_reason`，記錄 `usage`（若存在）。
- 先嘗試結構化 JSON 提示詞；若服務不支援 JSON mode，採文字輸出解析與 Schema 驗證，禁止靜默接受無效故事。
- 429/502/503/504、網路暫時故障：最多 2 次重試，指數退避 2 秒與 5 秒；401/403/400 不重試；每次重試前重查零成本政策。
- 使用固定請求識別碼供本機追蹤；不要假設服務支援冪等鍵，請求逾時後重試可能重複計算。
- 模型清單載入失敗不阻止手動輸入 Model ID。

## 零成本閘門（強制）
1. 預設 `allow_remote=false`，不可自動送出任何 LLM 遠端請求。舊版 `llm.mock_mode` 欄位已移除；載入含該欄位的舊設定時直接丟棄，LLM provider 只支援 `openai-compatible`（舊值 `mock` 於載入時正規化）。
2. 僅在使用者啟用遠端模式、核准目標主機，並有可核實的零費用條件時才允許呼叫。
3. 未知帳務政策、需綁付費帳戶且無硬限制，回傳 `COST_POLICY_BLOCKED`。
4. API Key 存在不代表允許計費；禁止自動切換到其他模型或供應商。

## 安全邊界
- HTTPS 必須驗證 TLS 憑證；不得關閉憑證驗證。
- Base URL 僅可使用使用者明確設定的 HTTPS 主機，避免任意重新導向時轉送 Bearer Key；跨主機 redirect 應阻擋。
- 設定頁「LLM 連線測試」只在使用者明確操作時對目前 Base URL 呼叫 `GET /models`。遠端 HTTPS 每次測試前須顯示目標主機及 Key 傳送提示，並由使用者確認已核實該請求符合 NT$0 費用與額度政策。取消、未知或不符時不得送出請求。
- 連線測試不呼叫 `POST /chat/completions`，欄位 Key 與其一次性授權均不會啟用故事生成的遠端呼叫；遠端 HTTP、URL 內嵌帳密及 fragment 均拒絕。
- 故事 Prompt 及回應可能傳送到第三方服務，首次啟用前提示隱私與供應商條款。

## Mock / 整合驗收
- LLM-01：Mock 產出符合 StoryResult Schema 的原創故事。
- LLM-02：驗證 Bearer Header 正確注入，但測試記錄不得包含金鑰。
- LLM-03：401 直接回報 `AUTH_FAILED`，不重試。
- LLM-04：429 可重試，超限回報 `RATE_LIMITED`。
- LLM-05：無效 JSON/空 content 回報 `INVALID_LLM_OUTPUT`。
- LLM-06：未核實免費條件時，不得發出任何網路請求。
- LLM-07：模型清單失敗後仍可手動設定 Model ID。
- LLM-08：自動化 contract/UI 測試只使用 stub 或假 adapter，禁止 CI 呼叫真實服務；遠端 GUI 測試路徑須以假 adapter 驗證使用者確認與拒絕流程。
- LLM-09：連線測試只供 `GET /models`，採用指定使用者環境變數中的 Key；不使用 Credential Manager。

## 待外部驗證
- `GET /models` 是否回傳標準 `data[].id`。
- `POST /chat/completions` 是否接受指定模型、temperature 與 token 限制。
- 是否支援 `response_format`、串流、`usage`，及其回應欄位。
- 費率、免費額度、計費封頂與資料留存政策。

## 2026-10-22 草稿流程與設定修訂

- `GET /models` 只由使用者明確按下「取得模型清單」或「LLM 連線測試」觸發。取得清單更新模型選擇器；連線測試只回報連線狀態，不呼叫 `POST /chat/completions`。
- `POST /chat/completions` 僅由「生成故事文字」明確觸發。其結果保存為 `DRAFT_READY` 工作的可編輯 manifest 草稿；TTS 使用使用者保存的編輯稿，恢復工作時不重呼叫 LLM。
- LLM Key 從 `llm.api_key_env_var` 指定的環境變數讀取；設定檔僅保存該環境變數名稱。不得再查詢或回退至 Windows Credential Manager。預設名稱為 `LLMSHARE_API_KEY`。
- 每次遠端請求均保留目前逐次授權與 NT$0 閘門；測試與自動化流程僅用 stub，不呼叫真實服務。

## 發音分析請求（2026-10-22）

- 發音分析使用版控 prompt `pronunciation_review_v1.txt`，提交一個帶有 context 與 core 範圍的文字區塊；回應只接受嚴格 schema 的原文引用、目標中文字、建議注音與理由，不接受模型 offset。
- 服務端只在 core 內唯一找到引用及目標字時建立可定位候選；零筆或多筆對應須保留為人工定位候選。分析文字不改寫，也不開始 TTS。
- 每個區塊 POST 前由 UI 重新取得一次性授權，明示主機、用途與區塊序號；HTTP 重試最多 2 次，等待 2 秒及 5 秒，且每次 POST 前重驗目標主機、NT$0 條件與取消狀態。拒絕、取消或失敗後不自動送出下一區塊。
- 區塊狀態及部分候選綁定原文 SHA-256 保存；所有自動化仍使用本機 HTTP stub/Fake，不呼叫真實服務。

## LLM 失敗診斷（2026-11-19；Gate #1/#2 核准）

- 故事生成失敗的 UI 與工作 manifest 提供設定模型名稱、本機追蹤 UUID、可用 HTTP 狀態與安全供應商錯誤碼、每次嘗試結果/耗時及總耗時。只讀取 allowlist response request-ID header，與本機 UUID 分欄；不傳送本機 request ID 作冪等或重試鍵。
- 診斷只保存有界純量資料，最多三次嘗試；不保存完整 response/header、prompt、使用者故事文字或 API Key。供應商原始 message 預設省略，`safe_error_detail` 不視為秘密遮罩器。供應商錯誤碼只保存明確 allowlist 值。
- HTTP 401/403、429 速率/額度、5xx、網路/TLS、模型不支援、回應格式錯誤與內容拒絕使用可辨識分類；保留原重試上限與費用/授權閘門。模型不支援只依狀態及允許的供應商錯誤碼分類；拒絕只依明確 refusal 欄位或 finish reason 分類。
- 逾時分為 adapter socket/連線階段 timeout 與整體 wall-clock deadline timeout。預設 urllib transport 在 TCP/TLS 連線後改用 `timeout_sec` 限制 socket 讀取；外層 wall-clock deadline 仍限制整次請求。診斷不可宣稱比實際 transport 能辨識的階段更細。
- 新 manifest 診斷欄位可省略；schema v1/v2 既有工作仍載入且維持舊錯誤顯示。診斷欄位採 UUID、模型識別字元、狀態碼、允許錯誤碼及限長 request ID 驗證。
- 明確重試失敗且尚未保存故事的工作時，先清除前次錯誤/診斷；新失敗保存最新診斷，成功保存草稿後不保留過期失敗資訊。
- 單元/整合/UI 自動化只用假 transport、本機 loopback stub 與假憑證，不呼叫真實 LLM/Azure。驗證包含敏感 sentinel 不進 manifest、UI 或 exception 字串。
- 使用者於 2026-11-19 核准 WHAT（Gate #1）及 HOW（Gate #2）；實作僅限本機診斷、相容性、mock-only 驗證和本文件/驗收表同步，不含真實服務呼叫、commit 或 push。
