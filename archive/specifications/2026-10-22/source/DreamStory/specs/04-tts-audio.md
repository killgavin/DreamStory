# TTS 與音訊規格（RC5）

正式 TTS Provider 為 Azure Speech，但帳號申請及真實合成延後至階段 E；A～D 一律使用 Mock TTS。詳見 `13-azure-deferred.md`。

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
