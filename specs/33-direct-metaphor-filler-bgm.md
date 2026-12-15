# 成語睡前直接寓意、贅詞檢查與本機背景音樂

> 分類：S2（生成政策、音訊後製、設定與 manifest 欄位跨模組變更）
> 狀態：已依 2026-12-16 Gavin 聽成品後核准的建議實作；只做本機修改與離線測試，未推送、未呼叫真實 API、未新增套件。
> 背景：成品「拾金不昧」查證 UNVERIFIED，`bridge_note` 免責說明整段講進故事造成銜接怪；全篇 2027 字「的」93 次（每百字 4.59）、疊字＋的 30 次。

## 1. 成語睡前直接寓意

- `idiom + bedtime` 不再做研究查證：`JobRunner` 跳過 `_research_idiom_job`，規劃／寫作／架構審查不帶研究證據區塊，舊 manifest 即使有 research 也不使用（仍可載入）。
- 規劃 `topic_type` 強制 `idiom_metaphor`，`bridge_note`／`modern_usage_example` 一律清空，`idiom_handling="bedtime_metaphor"`（程式判定）。
- 寫作：開頭輕輕標明是編的故事，寓意由情節演出，結尾只用一句話自然帶出成語正確用法；不講出處、不編典故、不要橋接段／現代例子段／長篇免責。
- 成語一般模式行為不變（查證、橋接、未查證不能 PASS）。
- 最多遠端呼叫：原創 7、成語睡前 7、成語一般 8；確認對話框依敘事風格顯示。
- 生成流程版本升為 `plan-review-v2`，避免新舊草稿快取混用；舊 manifest 相容。

## 2. 贅詞處理（三模式）

- 寫作提示詞文風規則：「的」每百字約 3 個以內、少用「的」串修飾、不要每句以「的」收尾、疊字形容詞限量、多用動詞與具體動作、保持故事長度。
- 本機檢查 `local_text_reasons`：全篇「的」密度 > 3.0/百字（成品 4.59 會觸發，正常敘事不觸發），或單句 ≥3 個「的」，列修正理由驅動有界修正；refrain 豁免。
- 架構審查提示詞新增贅詞／朗讀順暢一項。

## 3. 本機背景音樂（可開關）

- `app/audio/bgm.py`：Python 標準函式庫確定性合成 alpha 風格輕音樂循環：緩慢和弦 pad（每 6 秒一和弦、約 40 BPM 感覺、慢起音慢釋放、無明顯節拍）＋每小節 1–2 個輕柔低音域旋律音，全床帶約 10 Hz、深度 0.06（約 ±0.5 dB）的極淺振幅調變作為 alpha 律動；僅為音樂風格描述，不宣稱醫療或助眠療效。維持 mono，不做需耳機的雙耳節拍（binaural），避免破壞現有 mono 規格，種子為 job id，同故事同音樂；無網路、無費用、無新元件。
- `AudioProcessor` 以 FFmpeg 混音：音樂依設定音量（預設 -12 dB，可調 -24～-6 dB）墊在旁白下方、淡入淡出，再走既有 loudnorm（-19 LUFS、TP -2）與 mono 44.1 kHz 128 kbps；音樂失敗時自動退回無音樂輸出並附警告，不破壞原輸出。
- 設定 `audio.background_music_enabled` 預設開，`audio.background_music_volume_db` 預設 -12 dB（Gavin 試聽覺得 -15 dB 仍太小而提高一階），可調範圍 -24～-6 dB，超出範圍或非數值在設定驗證時擋下。設定頁（主畫面右下「設定…」）「故事輸出設定」區有勾選框與其下方的音量滑桿（整數 dB、顯示「-12 dB（旁白下方，數字越大背景音越明顯）」），關閉背景音樂時滑桿停用。舊設定檔無此欄位時預設開、-12 dB。改音量後重按「產生語音」走既有 revision 新版本（-rN）不覆寫舊檔，TTS 快取不受影響、只重新混音。
- manifest 新增可選欄位 `background_music_enabled`／`background_music_version`／`background_music_volume_db`（記錄實際混音音量，關閉時為 null），舊 manifest 可載入；開啟時輸出檔名加 `-bgm` 後綴區分輸出身分。

## 4. 驗收

- `tests/unit/test_story_planning.py`：直接寓意規劃／呼叫次數／「的」密度檢查／成語睡前跳過查證可 PASS。
- `tests/unit/test_bgm.py`：合成確定性、WAV 格式、alpha 參數（10 Hz／深度 ≤0.10／≤50 BPM）與調變週期、設定與 manifest 相容。
- 既有成語／音訊／GUI 測試維持通過；真實 LLM 品質、Windows GUI 與打包待實機驗證。
