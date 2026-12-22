# 42 Gemini 3.8 Flash TTS 接入最小計劃（計劃先審）

狀態：2026-12-22 已實作最小接入並經 Gavin 核准推送（commit `36360a1`）；
自動測試全 mock transport，未呼叫付費 API，真實試聽待 Gavin 在 Windows 執行。
費用政策以 specs/09「Gemini TTS 使用者確認付費例外」為準。
依據：specs/41 A/B 已勝出（Achernar 整篇 B 版最佳，Gavin 試聽）、
`~/workspace/gemini-tts-test/Gemini-3.8-TTS-參數盤點.md`（官方文件盤點）。

## 為什麼計劃先審

新 provider 同時碰金鑰、費用政策（specs/09 NT$0）、發音校正取捨、
整篇生成與現行分段管線的接縫，屬架構決策，先審計劃再寫碼，
避免實作後推翻。

## 最小範圍（做什麼）

1. `TTSProvider.GEMINI = "gemini"`；設定 provider 新增 `gemini`，
   預設仍 `azure`，既有設定不改寫。
2. 新 adapter `GeminiTTSAdapter`（`app/tts/providers.py` 或新檔
   `app/tts/gemini.py`）：標準庫 `urllib` HTTPS 直連
   `generativelanguage.googleapis.com/v1beta/models/gemini-3.8-flash-tts:generateContent`，
   header `x-goog-api-key`；不新增套件（Google 美國公司，非紅供應鏈）。
   transport 可注入，測試全 mock，不呼叫付費 API。
3. 金鑰：環境變數 `GEMINI_API_KEY`（設定可改 env 名），不存
   settings.json、不經對話；沿用 environment_variables 機制。
   設定頁比照 Azure 區塊加 Gemini key 欄位（儲存/清除/顯示切換）。
4. 聲線：獨立 `gemini_voice_id` 設定，預設 `Achernar`，
   不污染 Azure `voice_id`／候選清單；設定頁可選 30 預建聲線
   （至少 Achernar／Despina，完整清單下拉）。
5. style：固定短字串常數（版本化，如 `gemini-style-v1`），
   睡前柔和、詞組連讀、不逐字朗誦；同一基準重用同一字串
   （官方建議，長 persona 是漂移主因）。不做句級 style 分 turn。
6. 整篇生成：Gemini 路徑不走 500 字 chunking；以 segment 為
   最小單位但 segment 本身不切小段。若整篇文字在輸入上限內
   （8,192 tokens），優先整篇一次呼叫；超限才切少數大段
   （段落邊界）並逐段響度對齊。實作取捨待複審確認（見下）。
7. 回傳 WAV（base64 inlineData）解碼寫檔，走既有 `_validate_wav`
   與後製管線（BGM、-24 LUFS、EQ、結尾漸弱照舊）。
   真峰值可能 >0 dBTP，後製限幅已存在（TP 閉環），需驗證。
8. 快取 key 納入 provider／model／voice／style 版本／整篇文字；
   舊 Azure 快取不誤用。
9. 錯誤分類沿用既有 TTSError 體系（401/403 auth、429 quota、
   400 invalid、5xx unavailable、網路類別），detail 不含金鑰/回應原文。

## 明確不做

- 不做多角色、voice design/remixing/replication、延伸聲線庫。
- 不做串流、不做句級韻律轉 style、不新增 LLM 呼叫。
- 不改 Azure 路徑行為、不改預設 provider。
- 實作當時不 commit、不 push（等 Gavin 核准）；已於核准後推送 `36360a1`（見狀態欄）。

## 費用與確認

- Gemini TTS 付費層，為 specs/09 明定的使用者確認付費例外。
  Gavin 每月 US$10 Cloud 抵免額為 2026-12-22 查核到的帳務背景
  （當月 API 費用已全額折抵），但抵免額是否適用或足夠不保證，
  實際金額與折抵以供應商帳單為準。
- 選 Gemini 時，產生語音前跳費用確認對話框（預設「否」），
  明示「付費 API、不適用 NT$0、實際 cache-miss 呼叫次數、
  金額未確定、抵免額不保證、失敗不自動重試」，
  未確認不呼叫（fail closed）；確認次數即單次操作授權上限，
  超過即停止、不送出額外請求。不宣稱 NT$0。
- 第一輪複審定案：Gemini 不自動重試（429/timeout/5xx/斷線皆可能已計費），人工重產重新確認。

## 發音校正（overrides）取捨——不可靜默忽略

Gemini 無 phoneme 標音。選項：
A. 有 active overrides 時阻擋 Gemini 合成並明確提示改走 Azure
   （最安全，零靜默錯誤）。
B. 同音字替代文字後合成（改變文字、快取與 manifest 需記錄，
   且替代字本身可能念錯）。
C. 靜默忽略（**否決**：使用者以為校正生效）。
建議 A（最小、安全）；B 留待日後有需求再設計。待複審確認。

## 整篇 vs segment 接縫（待複審）

現行管線以 segment（自然段）逐段合成、逐段快取、階段增益
逐段套用。整篇一次呼叫需在 job_runner 開 Gemini 專用路徑：
整篇文字一次合成 → 單一 staged segment → 後製（階段增益改
時間比例包絡或取消逐段增益）。改動較大但聽感最佳（實測分段
拼接怪）。折衷：segment 不切小段（每段一次呼叫、同一 style），
改動最小，但段間音色/響度漂移風險（實測 7.6 dB）。
建議：整篇優先，超限（>約 6,000 字）才依段落切大段；
階段增益在整篇路徑停用（style 與結尾漸弱已處理），
BGM phase fractions 照舊。待複審挑毛病。

## 驗收

- mock transport 單元測試：payload 形狀（model/voice/style/整篇文字）、
  base64 WAV 解碼、錯誤分類、overrides 阻擋、快取 key 隔離、
  設定預設與既有設定相容。
- 離線 e2e mock 流程不迴歸；Azure 路徑測試全過。
- 真實 API 試聽由 Gavin 在 Windows 執行（金鑰在他那邊），
  本機不呼叫付費 API。


## 實作紀錄（2026-12-22）

- 整篇路徑已實作（非 segment 折衷）：`job_runner._synthesize_gemini_groups`
  以段落邊界分組，≤6,000 字整篇一次呼叫，超限切少數大段；單一 segment
  超限才以同樣 6,000 字上限句界切分。群組 WAV 提交到群組第一個 segment
  紀錄、涵蓋的紀錄共用群組 cache key，staged 清單只帶一份群組音檔，
  resume／recovery／跨工作快取保持一致，不逐段複製音檔。階段增益在此
  路徑停用（固定 style＋結尾漸弱承擔收束），BGM phase fractions、
  LUFS／EQ／限幅後製照舊。UI 的 Azure 聲線／語速不適用於 Gemini
  （聲線走 `gemini_voice_id`、rate 固定 1.0，改語速不重複計費）。
- overrides 採選項 A：整篇合成、試聽、發音修正版三處都在付費呼叫前
  阻擋並明示改用 Azure；adapter 層另有防禦檢查。不可靜默降級：
  Gemini 失敗不自動改走 Azure／Mock。
- 費用確認：主畫面依有效 provider（工作已釘選的 provider 優先，
  已完成工作重按走設定 provider）跳確認對話框，明示付費 API、
  實際 cache-miss 呼叫次數、金額與抵免適用未確定、不自動重試，預設「否」；
  順序為 overrides 阻擋→金鑰驗證→cache-miss 計次→確認→呼叫，純 cache hit 零呼叫免確認。
- payload 依官方文件：`contents[].parts[].text`＋
  `speech_metadata.style`（固定短字串 `gemini-style-v1`）、
  `generationConfig.speechConfig.voiceConfig.voice`、
  `responseModalities=["AUDIO"]`，回傳 base64 `inlineData` WAV 解碼
  走既有 `_validate_wav` 與後製。端點為
  `generativelanguage.googleapis.com/v1beta/models/gemini-3.8-flash-tts:generateContent`，
  header `x-goog-api-key`。
- 未驗證：真實 API 回應形狀與聽感、generativelanguage 端點是否接受
  與 Vertex 相同的 payload 欄位、整篇長故事的實際延遲與逾時
  （HTTP 上限設 300 秒）、真峰值限幅效果、抵免額實際折抵。

- 單次操作授權上限：費用確認的次數以 `gemini_authorized_calls` 傳入 runner 共用入口（新生成／重產／續跑皆同）；每次實際 dispatch（cache miss）扣一額，超過確認次數即停止且不送出額外請求，計次後 cache 失效也不能超額。零授權零呼叫。
- WAV 結構驗證：除 MIME／base64／finishReason 外，宣告 frame 數須與實際資料長度相符，截斷／零 frame／非 WAV 一律拒絕且不入 cache、不覆寫既有成品。
