# TTS 與音訊規格（RC5）

> **現況對齊（2026-12-22，HEAD `b100881`）**：以下舊內容為 Azure 單一 provider 時期歷史，**以程式與 specs/37、40、42 為準**。現況：provider 三選一 `azure`（預設，F0 免費／發音校正後備，SSML 含 mstts:silence、phoneme、句級韻律，約 500 字切段）、`gemini`（主力，整篇一次生成、≤6,000 字大段、使用者確認付費、429/逾時不自動重試、有發音校正時阻擋改 Azure）、`mock`（離線）。睡前模式 -24 LUFS／TP ≤-3 dBTP、四階段韻律與頭尾音樂（specs/37）；標準模式 -19 LUFS。背景音樂本機合成混音（specs/33）。快取鍵實際組成以 `app/core/cache.py` 與 job_runner 為準（含 provider/model/voice/style/韻律版本等）。

正式 TTS Provider 為 Azure Speech，也是 `settings.tts.provider` 的預設值；Azure Speech 只能由使用者明確觸發，真實服務、帳務與聲線驗收仍依 13-azure-deferred.md 留在階段 E。

設定畫面的 Provider 欄位同時提供 `mock`，作為**離線測試用 fixture**（`MockTTSAdapter` + `TTSService` 注入）：輸出可解碼的提示音 WAV，不含故事朗讀，不需要 Azure Key／Region，也不會呼叫任何遠端服務。它用於驗證完整工作流程（分段、快取、合併、MP3 輸出），不構成語音品質或聲線驗收，也不得取代 Azure 的真實合成驗證。設定為 `mock` 時畫面會顯示對應說明。

## 快取
- 故事快取鍵：SHA256(canonical JSON(topic, duration, locale, model, endpoint_identifier, prompt_version, schema_version, generation_parameters))。
- TTS 快取鍵：SHA256(canonical JSON(provider, adapter_version, voice, text, rate, pitch, ssml_version, output_format))。
- 快取產物須記錄 checksum、duration、created_at；驗證失敗即視為 miss，不可重用。

## 音訊 Pipeline
1. 將文字依句界與服務限制分段；禁止切斷字詞。
2. 每段輸出 PCM/WAV，先驗證可解碼、長度、聲道與取樣率。
3. FFmpeg 統一格式後合併，預設單聲道、44.1 kHz；以 loudnorm 處理音量，目標暫定 -19 LUFS、峰值不高於 -2 dBTP。
4. 尾端淡出 4 秒（不得截字）；輸出 MP3 CBR 128 kbps；ffprobe 驗證格式、正值實測時長與非空。目標時長只供估算提示，不得因實際時長與目標不符而阻止有效音檔輸出。
5. 長靜音超過 8 秒標記警告，不得未經確認刪除故事停頓。

## 重試與成本
- 單段失敗只重做該段；最多 3 次，遇認證/額度/無效 SSML 不重試。
- 供應商已收到請求但本機失去回應時，不能保證不重複消耗額度。

## Azure Speech 執行期契約
- Azure TTS 透過固定的 region.tts.speech.microsoft.com HTTPS endpoint；Key 僅放在 Speech request 的 Ocp-Apim-Subscription-Key header，連線測試只呼叫 voices/list。
- Azure 和 Mock 使用不同的 TTS cache identity；Key 不參與 cache key。Azure WAV 繼續走既有音訊後製及輸出流程。
- 只有使用者明確選擇 Azure 並開始工作，且確認 F0 資源仍在免費額度時才合成；不確定或拒絕即停止。測試一律使用 fake transport。

## 本次流程修訂（2026-10-22）

主題故事需先保存於 `DRAFT_READY`，再由使用者另行明確觸發 TTS。編輯草稿後需重新切分，為每段建立新的文字雜湊及 cache identity；不得重用內容不符的段落音訊。重試和恢復從已保存草稿繼續，不回呼故事生成。時長候選由設定清單提供，工作契約接受正整數分鐘。

## 發音覆寫與試聽（2026-10-22）

- 確認的注音覆寫綁定來源文字 SHA-256 與 Python code-point 半開區間；Azure provider 以 SAPI `phoneme` 節點呈現，原文與屬性均經 XML escaping。
- 有效覆寫摘要及 SSML transform version 納入 provider、segment 與跨工作 TTS cache identity；空覆寫保留既有快取鍵格式。
- 句子試聽沿用正式 TTS request/SSML builder，輸出至目前工作 `previews` 暫存目錄，不寫正式輸出或共用 TTS cache。Mock 測試只驗 request/SSML 契約，不代表 Azure 聲線聽感已驗證。
- 輸出後校正另建 child job；只複製經 checksum 驗證且不受影響的 WAV。來源輸出、segment 與 manifest 不由 child 合成流程覆寫；缺少安全重用素材時先要求確認全篇重合成。
