# Azure Speech 延後實作契約

正式 TTS Provider：Azure AI Speech。第一階段不得以 edge-tts 取代正式服務，也不得把 Mock 語音視為音質驗收通過。

## Adapter 契約
- request：text、voice_id、locale=zh-TW、rate、pitch、pause_profile、output_format、segment_id。
- result：audio_path、duration_ms、sample_rate、channels、checksum、provider_metadata。
- errors：AUTH_ERROR、QUOTA_EXHAUSTED、RATE_LIMIT、INVALID_SSML、SERVICE_UNAVAILABLE、AUDIO_INVALID。
- 實作須能注入 Mock Adapter，Azure Key 不存在時不影響其餘測試。

## 後續 Azure 驗證門檻
- 使用者完成 Azure 資源建立，確認 F0 或其他不產生額外費用的配置、Region、聲線可用性。
- 實測 SSML 支援、段落長度、語速、停頓與失敗重試；以實際服務限制為準。
- 真實合成音訊須經主觀聽感確認，並檢查總長度、音量、截字與段落銜接。
