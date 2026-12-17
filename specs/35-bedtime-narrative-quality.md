# 睡前敘事品質（Phase 1）

- 決策日期：2026-12-17
- 狀態：工程實作與離線驗收完成；敘事／聆聽品質待真實稿件 A/B
- 前身：`specs/32-story-planning-review.md`（規劃—寫作—審查骨架）、`specs/33-direct-metaphor-filler-bgm.md`（成語直接寓意）
- 取代關係：本規格對「睡前契約與審查分工」取代 32／33 的相關段落；32／33 的歷史敘述保留，但舊的硬性比例、2–4 角色、贅詞退件已不再生效。

## 1. 目標與範圍

讓 DreamStory 產生的正體中文睡前故事自然、具體、有情感、適合同一聲音朗讀，而不是只符合規則的文字。對象為國小三、四年級（約 8–10 歲）。

範圍僅限 Phase 1：

- 放寬使故事制式化的硬性條件。
- 讓修稿真正依上一版草稿進行。
- 以正向創作知識取代禁令堆疊。
- 把審查定位為故事編輯。

不在範圍（NO-GO）：新 StoryPlan 欄位、新模板 enum、品質分數 schema、額外 LLM 呼叫、Agent、TTS／SSML／BGM／語速曲線／固定晚安語、Provider 或 UI 變更。

## 2. 三模式的契約矩陣

| 項目 | 原創睡前 | 成語睡前 | 成語一般 |
|---|---|---|---|
| 研究查證 | 不需要 | 不需要（`bedtime_metaphor`） | 需要；未查證不得 PASS |
| `bedtime_template` | 必填（四模板） | 必填 | 程式清空 |
| `bedtime_adaptation` | 必填 | 必填 | 清空 |
| `landing_image`／`sensory_dimming` | 必填 | 必填 | 清空 |
| `small_problem` | 僅 `small_problem` 模板必填 | 同左 | 清空 |
| `peak_position`／`resolution_position` | 選填，`0 < v ≤ 1`，解決不早於高峰 | 同左 | 清空 |
| `refrain` | 選填 | 選填 | 清空 |
| `characters` | 0／1／多位，元素非空 | 0–12，元素非空 | 0–12（既有上限） |
| 四階段 | 順序與完整性必需 | 順序與完整性必需 | schema 可選 `phase` |
| 比例 15/45/25/15 | 僅指引 | 僅指引 | 不適用 |
| 文字統計 | 僅診斷 | 僅診斷 | 僅診斷 |
| 寓意位置 | 不適用 | `winding_down` 一句帶出；`ending` 只安頓 | 橋接段＋現代例子（既有） |
| 匯入／編輯文字 | 不套用任何睡前契約，允許無 `phase` | | |

## 3. 真正修稿（B1）

- `StoryRequest` 新增執行期欄位 `previous_draft: StoryResult | None`；**不寫入 manifest、不持久化**。
- `JobRunner._generate_reviewed_story()` 每輪只傳「緊接的上一版完整稿」：第 2 輪收到 A、第 3 輪收到 B，不重送更早的稿。
- 提示詞以 `<上一版草稿>` 明確界定為資料，並要求保留不需修改的段落、輸出完整故事 JSON。
- 修訂快取鍵 = `canonical_hash({base, attempt, notes, previous_draft?})`；`previous_draft` 為實際送入提示詞表示（`previous_draft_payload()`）的雜湊。無前稿時與舊鍵逐位元相同。
- 上限仍為兩輪；提早 PASS 即停止；達到上限保存草稿與實際理由，不假 PASS。

## 4. 放寬契約與移除機械退件（B2）

- `StoryPlan.__post_init__`：位置欄位上限由 0.70／0.75 改為 `(0, 1.0]`，新增 `math.isfinite`；保留 bool 排除與先後一致性。
- `parse_story_plan()`：睡前必填縮為 `bedtime_template`、`bedtime_adaptation`、`landing_image`、`sensory_dimming`；`small_problem` 只在對應模板要求。
- `StoryValidator`：移除 2–4 角色契約與 `_phase_ratio_error()`；schema 移除 `minItems`／`maxItems`。階段順序與完整性仍由 `validate_generated_phases()` 強制。
- 文字診斷拆分：
  - `opening_meta_reasons()` — 開頭 meta 免責，**實質缺陷**。
  - `text_statistics_reasons()` — 「的」密度、長句、重複句，**僅診斷**。
  - `substantive_text_reasons()` — 審查迴圈唯一採用的文字理由。
  - `local_text_reasons()` — 前兩者合併，供人工／除錯檢視。
- 密度計算以規劃 `refrain` 的實際字串從分子與分母同步扣除（`_without_refrain()`）；採完全字串比對，近似變體仍計入（已接受的殘餘限制）。

## 5. 正向創作與編輯式審查（B3）

### 5.1 寫作指引

| 面向 | 要求 |
|---|---|
| 開場 | 一兩句安頓出具體世界（時間、地點、光線、聲音、主角的日常動作）；純場景不強造角色；不解說故事類型或創作過程 |
| 故事性 | 有趣而不刺激；允許好奇、微小期待、簡單插曲，也允許全篇無衝突 |
| 感官與世界 | 挑少數屬於本篇的物件、光線、聲音、溫度與動作，融入情節；不逐段堆疊 |
| 情感 | 以經歷、動作、反應呈現；不反覆解釋角色為何安心 |
| 朗讀 | 長短句交錯、自然承接、允許疊字與刻意重複；避免作文腔、流水帳、通用套話 |
| 故事專屬性 | 判斷法：把 ending 換到另一篇故事是否幾乎不用改；若是，往本篇細節靠近。不禁用月光／微風／星星，只看語境是否屬於本篇 |
| 晚安降落 | 主要情節與寓意在 winding_down 完成；ending 不新增問題、懸念、重要資訊或需追蹤的人物 |
| 成語睡前 | 寓意由情節演出，winding_down 一句帶出正確用法，ending 只安頓 |

四階段時間比例 15/45/25/15 為預設參考，非驗收門檻；不為湊比例重複空話。字數仍只作參考，pacing policy 未變。

### 5.2 審查

- 合約不變：`{"status":"PASS|NEEDS_REVISION","reasons":[...]}`，正常一次審查呼叫。
- 實質缺陷才 NEEDS_REVISION：跑題、寓意錯誤、顯著流水帳、通用套話或空泛場景、敘事銜接嚴重不順、後段新增問題／懸念／說教、不適齡刺激、故事未完成、史實不符、非朗讀內容。
- 不單獨退件：個別字詞可更優美、句子稍長、「的」偏多、無三次法則／refrain／高峰／小問題、比例與 15/45/25/15 不同、角色數量差異。
- 每輪優先 2–3 項文學品質問題；安全、史實、資料契約缺陷不受此上限。
- 不新增 SUGGESTION 狀態、分數欄位、第二套 reviewer 或額外呼叫。

## 6. 版本與快取

| 識別 | 值 | 說明 |
|---|---|---|
| `GENERATION_FLOW_VERSION` | `plan-review-v5` | 規劃—寫作—審查流程；v5 = 正向創作指引與編輯式審查 |
| `IDIOM_BEDTIME_PROMPT_VERSION` | `idiom-bedtime-v2` | 成語睡前寓意位置改動 |
| `prompt_version` | `v3`（未變） | pacing 語意維持 250 字／分基線 |
| `plan_version` | `plan-v1`（未變） | 欄位集合與語意未變 |

- 新舊生成快取鍵不同：帶 `generation_flow_version` 的請求不會命中 v4 之前的稿。
- 未帶流程版本／規劃摘要時，鍵與舊版逐位元相同（legacy 相容）。
- 修訂鍵仍含上一稿摘要。
- 舊 manifest、舊 plan、舊快取、舊音訊保留，不批次遷移、不刪除。
- 明確重試既有 plan 沿用原快照，不重新規劃、不額外付費。

## 7. 提示詞載入路徑

| 提示詞 | 載入者 | 狀態 |
|---|---|---|
| `story_v3.txt` | `story_generation_prompt()` | 有效（原創睡前） |
| `story_plan_v1.txt` | `planning_system_prompt()` | 有效 |
| `story_writing_v1.txt` | `writing_guidance_prompt()` | 有效 |
| `story_structure_review_v1.txt` | `structure_review_system_prompt()` | 有效 |
| `idiom_bedtime_story_v1.txt` | `idiom_story_generation_prompt()`（bedtime） | 有效 |
| `story_v1.txt`／`story_v2.txt` | 同上（v1／v2） | legacy，pacing 契約保留 |
| `idiom_story_v1.txt`／`idiom_story_v2.txt` | 同上（standard） | legacy，一般成語保留 |
| `review_v1.txt` | `semantic_review_prompt()` | legacy；`JobRunner` 未注入 semantic reviewer，不在正常流程生效 |
| `idiom_review_v1.txt` | 僅 `app.main.self_check()` | legacy |
| `polish_v1.txt` | `OpenAICompatibleAdapter.polish_text()` | 有效但僅匯入文字的原文修飾 |

`DreamStory.spec` 以整包目錄方式打包 `prompts/`，本規格未新增檔案，無打包設定變更。

## 8. 遠端呼叫與成本

- 邏輯呼叫上限不變：原創 7、成語睡前 7、成語一般 8。修稿不增加呼叫，只改變第二次起的輸入內容。
- 每次呼叫仍受逐次授權與 NT$0 政策約束；暫時性錯誤重試依既有 adapter 契約。
- 測試全程 Fake／stub，不呼叫真實 LLM 或 Azure Speech。

## 9. 驗收

工程驗收詳見 `docs/validation/2026-12-17-bedtime-narrative-quality.md`。

- Technical Validation：完整離線 pytest，無本次新增失敗。
- Narrative Validation：**PASS**（使用者 2026-12-17 實聽驗收）。
- Listening Validation：**PASS**（使用者 2026-12-17 實聽驗收）。

Fake 產出的故事只證明控制流程，不作為文學品質證據；品質結論來自使用者實聽。新舊 A/B 對照未執行。
