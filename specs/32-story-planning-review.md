# 故事規劃與架構審查流程

> 分類：S2（生成政策、資料契約、快取、GUI 確認文字與驗證流程跨模組變更）
> 狀態：已依 2026-12-15 定案規格實作；成語睡前部分已由 `specs/33-direct-metaphor-filler-bgm.md`（2026-12-16 直接寓意）取代，其餘維持。
> 相關文件：`specs/27-idiom-story-mode.md`、`specs/29-story-duration-pacing-unification.md`、`specs/archive/31-idiom-bedtime-story-plan.md`

## 1. 目的

三種生成模式（原創睡前、成語典故、成語睡前）共用同一副骨架：

```
（成語先查證）→ 主題判讀＋規劃 → 寫作 → 架構審查 → 最多兩輪有界修正 → 可編輯草稿
```

規劃階段自動判讀主題，不新增 UI 類別；寫作與審查共用同一份規劃快照，草稿可追溯。

## 2. 主題判讀與規劃（`app/story/planning.py`、`prompts/story_plan_v1.txt`）

- `topic_type`：意象／人物場景／情節前提／情緒品格／成語寓意／知識問題／個人回憶（程式碼值見 `TopicType`）。
- 欄位：`interpretation`、`must_preserve`、`must_not_do`、`bedtime_adaptation`。
- 成語丟進原創睡前：純寓意虛構，開頭先用一至兩句交代故事前提（時間、地點、主角與日常狀態）再進入故事主體，不跳進動作事件、不提編造、虛構、成語或來歷等 meta 說明，不講出處、不編典故；寓意由情節演出，於 winding_down 用一句自然的話帶出成語用法，ending 只做安頓、不再解說。（2026-12-16 Gavin 聽成品後改定，取代先前「開頭輕標編的故事」；生成流程版本升為 `plan-review-v5`。）
- 知識主題：不編未查證數據。個人回憶：不補造細節。三者的護欄由程式在解析時確定性補上，規劃模型忘記也不會遺失。
- 主題太刺激或太大時，`bedtime_adaptation` 先縮小成睡前小問題。

## 3. 睡前架構（原創睡前、成語睡前）

- 模板：出門回家／小問題／晚安巡禮／圓形重複（`BedtimeTemplate`）。
- 欄位：`small_problem`、`peak_position`、`resolution_position`、`refrain`、`landing_image`、`sensory_dimming`。
- `small_problem` 只在模板為 `small_problem` 時必填；其餘模板可空，允許零衝突／純場景探索。`peak_position`／`resolution_position` 可個別或同時為 null，填寫時只驗證合法數值（0 < v ≤ 1）與「解決不可早於高峰」，不再有 70%／75% 上限。`refrain` 可空。
- 四階段比例 20/45/25/10 僅為節奏指引，不是退件門檻；程式只驗證階段順序與完整性。架構審查另查能量往下走、降落段乾淨、結尾安頓。
- 角色數量不是驗收項目：新生成睡前稿可為 0 位（純場景）、1 位或多位；一般成語保留原有上限與史實政策。
- 成語一般模式不套睡前約束：規劃解析時睡前欄位一律清空，即使模型填了也不生效。

## 4. 成語模式

- 成語典故：查證來源、忠實優先；史實審查＋架構審查；未查證不能 PASS（維持既有規則）。
- 成語睡前「典故加寓意橋接」：查證典故核心 → 寓意橋接（`bridge_note`）→ 短的現代用法例子（`modern_usage_example`）→ 晚安降落。降落段不能改典故結局。出處／意思／用法須分清楚，讓自學的孩子在睡前故事中補充成語學習而不混淆。
- 查證不到出處：退純寓意虛構，故事明說是編的故事、不是成語由來。`idiom_handling` 由程式依查證狀態判定（`verified_core_bridge`／`partial_core_bridge`／`unverified_fictional_fallback`），不信任模型自述。

## 5. 寫作與審查

- 寫作提示詞 `prompts/story_writing_v1.txt` 附在既有版本提示詞之後，舊提示詞全部保留；`StoryRequest.plan` 為可選欄位，舊資料預設無規劃、行為不變。
- 架構審查提示詞 `prompts/story_structure_review_v1.txt` 輸出 PASS／NEEDS_REVISION 與具體理由；審查回傳格式無效視為需修正，不會默默通過。
- 本機自動檢查分三級（`specs/39-local-check-levels.md`）：ERROR（開頭 meta、segment 段內換行）驅動有界修正；HINT（未轉寫數字／時間／單位縮寫、驚嘆號、標點堆疊）同類合併限量併入審查輸入供判斷、不得僅因提示退件；METRIC（「的」密度與單句數量、長句、重複句）只記錄，不退件、不送審查者。密度計算以規劃的 refrain 實際文字為排除範圍（分子與分母都扣除）。
- 修正上限兩輪；達到上限保留草稿與完整理由清單供人工判斷。UNVERIFIED 不觸發修正迴圈，也永遠不能變成 PASS。
- 原創模式現在也會保存審查狀態（PASS／NEEDS_REVISION）；舊工作無審查狀態時，GUI 維持歷史文字。

## 6. 資料與快取相容

- 規劃快照存進 manifest 的可選欄位 `plan`（`JobStore.save_plan`）；舊 manifest 無此欄位照常載入。編輯草稿保留規劃快照作為歷史，只失效審查狀態與分鏡。
- `prompt_version="v3"` 的 pacing 語意不變。生成流程版本（現行 `plan-review-v9`；v2 為直接寓意、v3 為四階段比例調整、v4 為開頭不提 meta、v5 為正向創作指引與編輯式審查、v6 為段落格式契約與 Phase 1 合併、v7 為聽覺敘事寫作與聽感快篩審查、v8 為本機查核分級與「的」密度退場、v9 為設定時長改參考值（不灌水不截短）與 Gemini 跳過句級韻律標註，見 `specs/38-listening-narrative-prompts.md` 與 `specs/39-local-check-levels.md`，避免新舊草稿快取混用） 與規劃摘要另外加入故事快取鍵；未帶流程版本／規劃摘要時，快取鍵與舊版逐位元相同，舊快取不清除、不失效。
- 規劃已保存的工作在明確重試時沿用原規劃，不重複付規劃呼叫。

## 7. 遠端呼叫次數與零成本政策

- 每次生成操作最多邏輯呼叫：原創 7 次（規劃 1、寫作最多 3、架構審查最多 3）；成語 8 次（另加查證 1）。提早通過或命中快取更少。
- 操作確認文字如實寫明最多次數與分項，並註明每次呼叫遇暫時性錯誤最多再重試 2 次（既有 adapter 契約）。
- 不放寬授權或零成本政策：仍須使用者明確操作、逐次授權與 NT$0 核實；測試只用 Fake／stub，不呼叫真實 API；不新增套件或元件。

## 8. 驗收

- `tests/unit/test_story_planning.py`：規劃解析／模式驗證／護欄、本機檢查、呼叫次數、manifest 相容、快取鍵、三種模式離線流程與修正迴圈上限，以及 2026-12-17 新增的正向創作指引、編輯式審查、B1 真修稿、`plan-review-v5` 快取識別。
- 2026-12-17 睡前政策（B1–B3）：四階段比例 15/45/25/15 僅為指引、角色數量不限、位置欄位可空、文字統計不驅動修稿、成語寓意落於 winding_down。詳見 `specs/35-bedtime-narrative-quality.md`。
- 既有成語／原創／GUI／e2e 測試維持通過（原創審查標籤與 provider fixture 依新骨架更新）。
