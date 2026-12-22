# 成語睡前直接寓意、贅詞檢查與本機背景音樂

> 分類：S2（生成政策、音訊後製、設定與 manifest 欄位跨模組變更）
> 狀態：已依 2026-12-16 Gavin 聽成品後核准的建議實作並推送（首版 commit `a25eae5`，後續配樂／音量／前提句等修訂見 git log）；實作當時只做本機修改與離線測試、未呼叫真實 API、未新增套件。
> 背景：成品「拾金不昧」查證 UNVERIFIED，`bridge_note` 免責說明整段講進故事造成銜接怪；全篇 2027 字「的」93 次（每百字 4.59）、疊字＋的 30 次。

## 1. 成語睡前直接寓意

- `idiom + bedtime` 不再做研究查證：`JobRunner` 跳過 `_research_idiom_job`，規劃／寫作／架構審查不帶研究證據區塊，舊 manifest 即使有 research 也不使用（仍可載入）。
- 規劃 `topic_type` 強制 `idiom_metaphor`，`bridge_note`／`modern_usage_example` 一律清空，`idiom_handling="bedtime_metaphor"`（程式判定）。
- 寫作：開頭先用一至兩句交代故事前提（時間、地點、主角與日常狀態的安頓開場，如「河邊住著一隻小水獺，每天傍晚都去渡口等船」）再進入故事主體（有小問題時才安排小問題），前提是故事世界內的設定；不要一開頭就跳進動作事件，也不要提編造、虛構、成語或來歷等 meta 說明（2026-12-16 Gavin 聽成品後改定，取代先前「開頭輕標編的故事」，並補充直接進場也怪、要有前提句；審查提示詞檢查前提與 meta，本機檢查把開頭 meta 免責列為修正理由）。2026-12-17 B3 改為：寓意由情節演出，於 winding_down 用一句自然的話帶出成語正確用法，ending 只做安頓、不再解說或重述教訓；不講出處、不編典故、不要橋接段／現代例子段／長篇免責。planner／writer／reviewer／guardrail／formatter 五處同步。
- 成語一般模式行為不變（查證、橋接、未查證不能 PASS）。
- 最多遠端呼叫：原創 7、成語睡前 7、成語一般 8；確認對話框依敘事風格顯示。
- 生成流程版本升為 `plan-review-v2`，避免新舊草稿快取混用；舊 manifest 相容。（2026-12-16 四階段比例改 20/45/25/10 後升為 `plan-review-v3`，開頭不提 meta 後再升為 `plan-review-v4`。）

## 2. 贅詞處理（三模式）

- 寫作提示詞文風規則：「的」每百字約 3 個以內、少用「的」串修飾、不要每句以「的」收尾、疊字形容詞限量、多用動詞與具體動作、保持故事長度。
- 本機檢查 `local_text_reasons`：全篇「的」密度 > 3.0/百字（成品 4.59 會觸發，正常敘事不觸發），或單句 ≥3 個「的」，列修正理由驅動有界修正；refrain 豁免。
- 架構審查提示詞保留文風一項，但明示「的」密度、長句或重複的數字本身不是退件理由（2026-12-17 B3）。

## 3. 本機背景音樂（可開關、依內容配樂）

- 配樂提示：規劃階段同一次呼叫順便產出 `music` 物件（不新增 LLM 呼叫、不影響故事文字）：`mood`（warm 溫暖／calm 寧靜／curious 好奇／gentle_tension 微微緊張）、`texture`（none／ocean_breath 海浪呼吸／rain_soft 細雨沙沙／forest_breeze 森林微風／night_crickets 夜晚蟲鳴，皆為程式可合成質地）、`tempo_bpm` 32–52、`brightness`／`melody_density` 0–1、`phase_intensity` 四個 0–1（opening／exploration／winding_down／ending）。`StoryPlan.music`（`MusicCue`）由程式正規化：中文標籤對應、數值 clamp、壞值退預設不使規劃失敗；舊 plan／manifest 缺欄位用預設 cue。
- `app/audio/bgm.py`（`BGM_VERSION=local-bgm-content-v2`）：Python 標準函式庫確定性合成。不再是單一 24 秒循環平鋪：四階段各渲染一段床（exploration 48 秒、其餘 24 秒，短故事依階段長度截短），依實際階段比例（estimated_sec 或字數，預設 20/45/25/10，僅為 BGM 相位鋪放預設，與故事品質驗收無關）鋪放並在邊界 8 秒 smoothstep 交叉淡化，無接縫爆音。參數隨情節：開場較明亮、小問題（exploration）段和弦轉暗（強度高時小三度）且密度提高、解決（winding_down）回暖、降落（ending）旋律稀疏且速度放慢（tempo factor 1.0／1.05／0.92／0.80）。場景質地以濾波噪聲／門控高音合成（海浪慢湧、細雨沙沙、微風起伏、蟲鳴脈衝），音量克制不蓋旁白。
- 律動漸慢（睡前節奏設計）：振幅調變頻率隨階段由開場約 10 Hz（alpha）→探索約 8 Hz→降落約 6 Hz→結尾約 4 Hz（theta 下緣），在階段中心之間線性漸變；深度同步變淺（0.06→0.045→0.03→0.018），避免低頻脈動感。僅為風格／節奏設計，不宣稱助眠或醫療療效。維持 mono，不做需耳機的雙耳節拍，種子為 job id，同故事同音樂；無網路、無費用、無新元件。
- 備援：舊故事／匯入文字無 plan cue 時，以文字關鍵字判斷場景與氛圍（如海／雨／森林／夜、緊張／好奇／安靜），判斷不到維持原 alpha 版預設 cue。
- `AudioProcessor` 以 FFmpeg 混音：音樂依設定音量（預設 -12 dB，可調 -24～-6 dB）墊在旁白下方、淡入淡出，再走既有 loudnorm（-19 LUFS、TP -2）與 mono 44.1 kHz 128 kbps；音樂失敗時自動退回無音樂輸出並附警告，不破壞原輸出。
- 設定 `audio.background_music_enabled` 預設開，`audio.background_music_volume_db` 預設 -12 dB（Gavin 試聽覺得 -15 dB 仍太小而提高一階），可調範圍 -24～-6 dB，超出範圍或非數值在設定驗證時擋下。設定頁（主畫面右下「設定…」）「故事輸出設定」區有勾選框與其下方的音量滑桿（整數 dB、顯示「-12 dB（旁白下方，數字越大背景音越明顯）」），關閉背景音樂時滑桿停用。舊設定檔無此欄位時預設開、-12 dB。改音量後重按「產生語音」走既有 revision 新版本（-rN）不覆寫舊檔，TTS 快取不受影響、只重新混音。
- manifest 新增可選欄位 `background_music_enabled`／`background_music_version`／`background_music_volume_db`／`background_music_cue`（記錄實際混音音量與配樂參數摘要含來源 plan／keyword／default，關閉時為 null），舊 manifest 可載入；開啟時輸出檔名加 `-bgm` 後綴區分輸出身分。

## 4. 驗收

- `tests/unit/test_story_planning.py`：直接寓意規劃／呼叫次數／「的」密度檢查／成語睡前跳過查證可 PASS。
- `tests/unit/test_bgm.py`：合成確定性（同 cue 同種子一致、不同 cue 不同）、WAV 格式、律動漸變（10→8→6→4 Hz、深度遞減、中心間漸變）、階段參數曲線（轉暗／回暖／降落稀疏放慢）、關鍵字備援與 plan 優先、設定與 manifest 相容。`tests/unit/test_story_planning.py`：music 解析／clamp／舊 plan 預設。
- 既有成語／音訊／GUI 測試維持通過；真實 LLM 品質、Windows GUI 與打包待實機驗證。
