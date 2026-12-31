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

> 2027-01-01 重新設計（Gavin 拍板、三方圓桌討論與複審）：放棄 Alpha 波／律動調變概念；音樂與內容有關聯（像編曲跟歌詞）、對白空檔不留無聲、不使用震音與金屬泛音。現行版本 `local-bgm-chord-piano-v5`。

- 配樂提示：規劃階段同一次呼叫順便產出 `music` 物件（不新增 LLM 呼叫、不影響故事文字）：`mood`（warm／calm／curious／gentle_tension）、`texture`（none／ocean_breath／rain_soft／forest_breeze／night_crickets）、`tempo_bpm` 32–52、`brightness`／`melody_density` 0–1、`phase_intensity` 四個 0–1。`StoryPlan.music`（`MusicCue`）由程式正規化；舊 plan／manifest 缺欄位用預設 cue。
- `app/audio/bgm.py`：標準函式庫確定性合成，一首主題曲——每篇由故事內容雜湊種子生成 3–5 音五聲音階主旋律動機與相對節奏（同篇重混音主題不變、不同故事不撞同；無可讀文字時改用既存內容雜湊或修訂根工作識別，不用空字串種子），開頭陳述、結尾回返落主音。伴奏為無震音柔和鋼琴和弦塊（低音根音＋三和弦同時下鍵、延音重疊、低音續奏填補，對白停頓不留空檔），四階段編曲（開場簡單溫暖、探索半小節換和弦且小問題段借用小調轉暗、緩降回暖、結尾稀疏放慢但不中斷）；段落落差收斂，避免探索段蓋旁白、結尾段消失。場景質地以濾波噪聲／門控音合成墊底。
- 時間軸：前奏 6 秒／尾奏 15 秒在旁白時段之外，四階段比例只算旁白段；段界一次性互補 smoothstep 交叉淡化（權重和為 1），前後奏一次性播放不回捲。
- 備援：舊故事／匯入文字無 plan cue 時，以文字關鍵字判斷場景與氛圍，判斷不到用預設 cue，走同一引擎。
- `AudioProcessor` 以 FFmpeg 混音：音樂依設定音量（預設 -15 dB、可調 -24～-6 dB）墊在旁白下方，混音前量測已處理旁白／音樂雙軌，以單一全篇靜態補償衰減（只降不升、非 ducking）保證音樂不蓋旁白（整段至少低 8 dB、p95 秒窗至少低 6 dB、最差秒窗不高于旁白）；量測失敗或旁白無聲時退回無音樂輸出並附警告。成品走既有響度鏈（睡前 -24 LUFS、TP ≤ -3 dBTP）。
- 設定 `audio.background_music_enabled` 預設開，`audio.background_music_volume_db` 預設 -15 dB、可調 -24～-6 dB。manifest 記錄 `background_music_enabled`／`background_music_version`／`background_music_volume_db`／`background_music_cue`，舊 manifest 可載入；開啟時輸出檔名加 `-bgm` 後綴。

## 4. 驗收

- `tests/unit/test_story_planning.py`：直接寓意規劃／呼叫次數／「的」密度檢查／成語睡前跳過查證可 PASS。
- `tests/unit/test_bgm.py`：合成確定性、主題多樣性（100 則故事事件簽名）、段界拼接不變量與尾奏不回捲、600 秒無低能量空檔、階段參數曲線、關鍵字備援與 plan 優先、設定與 manifest 相容；`bgm_compensation_db` 靜態電平保護門檻。`tests/unit/test_story_planning.py`：music 解析／clamp／舊 plan 預設。
- 既有成語／音訊／GUI 測試維持通過；真實 LLM 品質、Windows GUI 與打包待實機驗證。
