# TTS 與音訊規格（RC5）

正式 TTS Provider 為 Azure Speech。Mock TTS 維持預設離線 provider；Azure Speech 可由使用者明確選擇及觸發，真實服務、帳務與聲線驗收仍依 13-azure-deferred.md 留在階段 E。

## 快取
- 故事快取鍵：SHA256(canonical JSON(topic, duration, locale, model, endpoint_identifier, prompt_version, schema_version, generation_parameters))。
- TTS 快取鍵：SHA256(canonical JSON(provider, adapter_version, voice, text, rate, pitch, ssml_version, output_format))。
- 快取產物須記錄 checksum、duration、created_at；驗證失敗即視為 miss，不可重用。

## 音訊 Pipeline
1. 將文字依句界與服務限制分段；禁止切斷字詞。
2. 每段輸出 PCM/WAV，先驗證可解碼、長度、聲道與取樣率。
3. FFmpeg 統一格式後合併，預設單聲道、44.1 kHz；以 loudnorm 處理音量，目標暫定 -19 LUFS、峰值不高於 -2 dBTP。
4. 尾端淡出 4 秒（不得截字）；輸出 MP3 CBR 128 kbps；ffprobe 驗證格式、時長與非空。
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
