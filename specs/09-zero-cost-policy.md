# API 成本與額度政策（RC5）

## 目標
- 每篇故事**新增按次付費**上限原則上為 NT$0；既有 LLMShare 月租費不計入此上限。唯一例外是使用者逐次明確確認的 Gemini TTS 付費呼叫（見下「Gemini TTS 使用者確認付費例外」），該例外不適用 NT$0 宣稱，也不擴及其他服務。
- 使用者表示 LLMShare 月租額度耗盡後會拒絕服務，無超額計費；此為使用者提供的計費前提，仍須在整合驗證中確認服務條款與回應行為。
- LLMShare 允許在使用者輸入 API Key、明確啟用 Provider 後呼叫；不得因舊版 RC3 的「未知免費性」規則全面封鎖。
- 任何其他遠端 LLM、備援 TTS 或付費模型都不得自動啟用；Gemini TTS 也不得自動啟用或作為失敗時的自動備援，只能由使用者明確選用並逐次確認費用後呼叫。
- Azure Speech 只在使用者明確測試連線或選擇 Azure TTS 後呼叫；TTS 前逐篇確認 F0 且仍在免費額度，費用未知或可能超出免費額度即停止，維持 F0 零成本。Mock 永遠不呼叫 Azure 或 Gemini。

## 錯誤政策
- 401：AUTH_ERROR，不重試；403：ACCESS_DENIED，不重試。
- 429：可能是速率限制或額度不足，優先解析供應商錯誤碼與 Retry-After；無法分類時回報 UNKNOWN_LIMIT，不得無限重試。Gemini TTS 例外：429 一律不自動重試（見下）。
- 5xx/短暫網路失敗：一般請求最多 3 次、指數退避加抖動；對可能重複計費的請求顯示風險。Gemini TTS 例外：5xx、逾時或斷線皆可能已計費，一律不自動重試，只能由使用者人工重產並重新確認費用。
- 額度耗盡：停止新工作、保留已完成段落，禁止自動切換其他 Provider。

## 安全
- LLM 執行期 Key 從 `llm.api_key_env_var` 指定的 Windows 使用者環境變數讀取，預設 `LLMSHARE_API_KEY`；不查詢 Credential Manager。不得把 Key 寫入設定檔、日誌、例外、測試快照或打包內容。
- API Base URL 預設固定；變更端點必須由使用者操作並明確確認，以防金鑰外洩。
- 模型清單需按使用者操作才呼叫，不在程式啟動時自動連線。

## Azure Speech 執行規則（Gate #1/#2）
- Azure Speech Key 管理與 adapter 的本機實作已獲核准；此核准不代表真實服務、帳務或聲線驗收通過。
- 只在使用者按「測試連線」或明確選 Azure 並開始 TTS 時呼叫固定 Azure Speech endpoint。連線測試使用不合成文字的 voices-list。
- 每篇 TTS 前確認 F0 且使用者仍在免費額度內；方案/剩餘額度未知、拒絕或可能產生費用時 fail closed。
- 開發及自動化測試只用假憑證與 fake transport；不發出真實 Azure 請求。

## Gemini TTS 使用者確認付費例外（2026-12-22，specs/42）

- Gemini 3.8 Flash TTS 是付費 API，不在 NT$0 上限內，不得宣稱零成本或免費。此為本政策唯一付費例外，範圍僅限使用者明確選用 Gemini TTS 的語音合成；不適用於 LLM 故事生成、Azure Speech 或任何其他 Provider，也不是概括性的付費預算開放。
- 付費呼叫前必須跳費用確認框（預設「否」），明示：付費 API、不適用 NT$0、本次實際待呼叫次數（已扣除快取命中）、金額未確定、Cloud 抵免額是否適用或足夠不保證、失敗不自動重試且人工重產會重新確認。使用者未確認或取消即不呼叫（fail closed）。純快取命中為零呼叫，免確認。
- 確認順序：發音校正（overrides）阻擋 → 金鑰驗證 → 實際 cache-miss 計次 → 費用確認 → 呼叫。有啟用中的 overrides 時阻擋 Gemini 並提示改用 Azure，不靜默忽略；Gemini 失敗不自動改走 Azure／Mock。
- 授權上限：確認框的呼叫次數即單次操作授權上限（`gemini_authorized_calls`），新生成／重產／續跑皆同。每一次實際送出（cache miss）扣一額，超過確認次數即停止且不送出額外請求，即使計次後快取失效也不能超額；零授權零呼叫。舊授權不沿用，人工重產必須重新確認。
- 不自動重試：429、逾時、5xx、斷線皆可能已計費，一律不自動重試。
- 抵免額不保證：Cloud 抵免額（2026-12-22 查核時每月 US$10、當月 API 費用已折抵）只是當時查核到的帳務背景，程式不查核餘額，也不保證抵免額適用、足夠或持續存在；實際金額與折抵以供應商帳單為準。
- Azure Speech 維持 F0 零成本：逐篇確認 F0 且仍在免費額度，方案／剩餘額度未知或可能產生費用即停止，不因 Gemini 例外而放寬。
- `BudgetSettings` 保留不刪：`paid_api_budget_twd=0`、`block_unknown_billing=True`、`allow_paid_fallback=False` 仍為一般零成本政策宣告與設定相容的守門（設定載入時拒絕非零預算、未知計費放行與付費備援）。它不構成 Gemini 的概括付費授權，Gemini 例外也不構成放寬或刪除 `BudgetSettings` 的理由；例外授權只來自上述逐次費用確認與授權上限。若日後要改 `BudgetSettings` 語意，另開規格與複審，不在本例外範圍內。

## 2026-10-22 LLM 草稿生成補充

主題生成按鈕是明確的故事生成操作，沿用既有遠端主機確認、每次請求授權及 NT$0 預算／額度政策。僅在使用者核實目標主機及費用額度為零後，才允許 `POST /chat/completions`；未知或不符一律阻擋。單純取得模型清單或執行連線測試只呼叫 `GET /models`，不得轉而生成故事。應用程式不得自動切換 Fake LLM 作為遠端生成失敗的備援。Gemini TTS 付費例外不適用於 LLM 生成。
