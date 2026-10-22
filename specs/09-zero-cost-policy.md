# API 成本與額度政策（RC5）

## 目標
- 每篇故事**新增按次付費**上限 NT$0；既有 LLMShare 月租費不計入此上限。
- 使用者表示 LLMShare 月租額度耗盡後會拒絕服務，無超額計費；此為使用者提供的計費前提，仍須在整合驗證中確認服務條款與回應行為。
- LLMShare 允許在使用者輸入 API Key、明確啟用 Provider 後呼叫；不得因舊版 RC3 的「未知免費性」規則全面封鎖。
- 任何其他遠端 LLM、備援 TTS 或付費模型都不得自動啟用。
- Azure Speech 只在使用者明確測試連線或選擇 Azure TTS 後呼叫；TTS 前逐篇確認 F0 且仍在免費額度，費用未知或可能超出免費額度即停止。Mock 永遠不呼叫 Azure。

## 錯誤政策
- 401：AUTH_ERROR，不重試；403：ACCESS_DENIED，不重試。
- 429：可能是速率限制或額度不足，優先解析供應商錯誤碼與 Retry-After；無法分類時回報 UNKNOWN_LIMIT，不得無限重試。
- 5xx/短暫網路失敗：最多 3 次、指數退避加抖動；對可能重複計費的請求顯示風險。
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

## 2026-10-22 LLM 草稿生成補充

主題生成按鈕是明確的故事生成操作，沿用既有遠端主機確認、每次請求授權及 NT$0 預算／額度政策。僅在使用者核實目標主機及費用額度為零後，才允許 `POST /chat/completions`；未知或不符一律阻擋。單純取得模型清單或執行連線測試只呼叫 `GET /models`，不得轉而生成故事。應用程式不得自動切換 Fake LLM 作為遠端生成失敗的備援。
