# DreamStory Phase 1 — 交接紀錄

```text
Batch: B4 — 完整回歸、交付文件及成品驗收（Phase 1 結案）
Status: PASS — Technical PASS；Narrative / Listening = PASS（使用者實聽驗收）；A/B 對照 = NOT RUN
Baseline HEAD / current HEAD / worktree state:
  A 版基準 = a8e89817357a70581fd37f05113bd8568c8ec546 (a8e8981, main)
  current HEAD = a8e8981（B1–B4 均未 commit／push／merge，依計畫預設）
  worktree = 19 個已追蹤檔案修改 + 4 個未追蹤文件；未 reset／stash／clean／pull／merge／rebase
Decision IDs implemented: D01–D13 全數落地；D14／D15 維持；Phase 2／3 = NO-GO
Actual changed files and functions: 見「B4-1」
Local-vs-GitHub differences (new findings only): 見「B4-2」
Acceptance results with evidence: B4-AC1..AC5 見「B4-3」
Tests: 見「B4-4」
Prompt/flow/cache version changes:
  GENERATION_FLOW_VERSION = plan-review-v5（B3 已升）
  IDIOM_BEDTIME_PROMPT_VERSION = idiom-bedtime-v2（B3 已升）
  plan_version = plan-v1、prompt_version = v3（皆未變）
Model / reasoning if available / reported token usage: Copilot CLI 現行模型（未切換）；token 用量未取得
Real API calls / actual cost / authorization status: 0 次真實 LLM／Azure 呼叫；NT$0；A/B 尚未授權
Open issues, risk, next Batch start point:
  1) 正式新舊 A/B 對照未執行（使用者已直接實聽驗收新版，無需對照）。
  2) 2 個 GUI 測試在乾淨 HEAD 亦失敗（既有，非本次引入，僅記錄）。
  3) Phase 1 已結案；Phase 2／3 暫緩，不建立額外開發任務。
```

### B4 執行摘要

| 面向 | 結果 |
|---|---|
| Technical Validation | **PASS**（完整離線回歸 567 passed；唯一 2 個失敗在基準版同樣失敗） |
| Narrative Validation | **PASS**（使用者 2026-12-17 實聽驗收） |
| Listening Validation | **PASS**（使用者 2026-12-17 實聽驗收） |
| 真實 API 呼叫 | 0 次；NT$0 |
| Phase 2／3 | NO-GO，無變更 |

新增文件：`specs/35-bedtime-narrative-quality.md`、`docs/validation/2026-12-17-bedtime-narrative-quality.md`、`docs/validation/2026-12-17-bedtime-narrative-ab.md`。同步更新：`specs/08`（N-01..N-12 決策）、`specs/32`、`specs/33`、`specs/06`（BNQ-01..12）、`CHANGELOG.md`。



---

## B4-1. 最終交付清單

### 程式、提示詞與文件（23 檔，累計 +1300／−173；其中程式與提示詞 19 檔 +1241／−167）

| 批次 | 檔案 | 內容 |
|---|---|---|
| B1 | `app/models.py` | `StoryRequest.previous_draft`（執行期專用，不持久化） |
| B1 | `app/story/validation.py` | `previous_draft_payload()`／`previous_draft_block()`；兩條寫作 prompt 附前稿 |
| B1 | `app/core/cache.py` | `revision_story_key()` |
| B1 | `app/gui/job_runner.py` | 逐輪只傳上一稿；修訂鍵含前稿摘要 |
| B2 | `app/models.py` | 位置欄位上限 `(0, 1.0]`＋`isfinite` |
| B2 | `app/story/planning.py` | 睡前必填縮減；文字診斷拆分；`_without_refrain()` |
| B2 | `app/story/validation.py` | 移除 2–4 角色與 `_phase_ratio_error`；schema 放寬 |
| B2 | `app/gui/job_runner.py` | 統計不進修稿理由 |
| B3 | `app/story/planning.py` | 成語寓意位置；`plan-review-v5` |
| B3 | `app/story/prompts.py` | `idiom-bedtime-v2` |
| B3 | `app/llm/fake.py` | 成語睡前 fixture 對齊 |
| B1–B3 | `prompts/`（5 檔） | 正向創作、編輯式審查、寓意位置、比例指引 |
| B1–B3 | `tests/`（6 檔） | 新增／更新回歸 |

### 文件（B4 新增／更新）

| 檔案 | 狀態 |
|---|---|
| `specs/35-bedtime-narrative-quality.md` | **新增**：正式決策、契約矩陣、版本、載入路徑 |
| `docs/validation/2026-12-17-bedtime-narrative-quality.md` | **新增**：工程驗收紀錄（三層驗收狀態分開標示） |
| `docs/validation/2026-12-17-bedtime-narrative-ab.md` | **新增**：A/B 準備、控制變因、記錄表、最少人工操作 |
| `specs/08-decisions.md` | 新增 N-01..N-12 決策表 |
| `specs/32-story-planning-review.md` | 比例指引、統計分工、v5、驗收段落 |
| `specs/33-direct-metaphor-filler-bgm.md` | 寓意位置、統計只作診斷、BGM 比例為獨立預設 |
| `specs/06-acceptance-tests.md` | 新增 BNQ-01..BNQ-12 驗收案例 |
| `CHANGELOG.md` | Unreleased 新增 Changed 段落 |

## B4-2. 本機與 GitHub 差異（B4 新發現）

| 事項 | 說明 | 處理 |
|---|---|---|
| 計畫建議新增 `specs/35`「若編號已占用用下一個」 | 本機 specs 已到 34，35 未被占用 | 使用 35 |
| 計畫建議 `docs/validation/2026-12-17-...md` | 本機 validation 目錄使用 `YYYY-MM-DD-<slug>.md` | 依慣例建立兩份（驗收＋A/B） |
| 計畫未指定 CHANGELOG 慣例 | 本機 `CHANGELOG.md` 為英文、以 `## Unreleased`／`### Changed/Fixed/Added` 分節，單條為長句式 | 依既有風格新增英文 Changed 條目，不重排其他段落 |
| 計畫寫「`specs/33` 標注被取代」 | 33 的 BGM 段落仍有效，只有成語寓意位置與贅詞段被取代 | 只改這兩處並加註 B3 日期，BGM 段落僅補一句說明比例為獨立預設 |
| 計畫要求檢查打包 glob | 本機 `DreamStory.spec` 以目錄整包 `('prompts','prompts')`，非逐檔 | 未新增檔案故無需修改；已列入 BNQ-11 |
| `app/audio/bgm.py` 仍有 20/45/25/10 | 該常數僅為 BGM 相位鋪放預設（`DEFAULT_PHASE_FRACTIONS`），不是故事驗收 | 不改程式；在 `specs/33` 註明其性質，避免誤認為退件門檻 |

## B4-3. 驗收結果

| ID | 條件 | 結果 | 證據 |
|---|---|---|---|
| B4-AC1 | 局部與完整 pytest 有記錄；無本次新增未處理失敗，baseline／環境阻礙明確區分 | **PASS** | 基準 `534 passed, 2 failed`；新版 `567 passed, 2 failed`；失敗集合完全相同（見 B4-4） |
| B4-AC2 | B1–B3 AC 可追溯；原創／成語睡前／成語一般／舊資料／快取／編輯／匯入／離線音訊不退步；無新增 API 上限或未授權費用 | **PASS** | `specs/35` §2 矩陣＋`docs/validation/...quality.md` §3；`tests/e2e` 10 passed；`tests/integration` 含 idiom workflow；呼叫上限斷言 7/8/7 未變 |
| B4-AC3 | 有效 prompt、流程版號、specs、CHANGELOG、測試一致；無被取代卻仍生效的矛盾硬限制 | **PASS** | 5 個有效 prompt 中舊硬句 0 命中；`plan-review-v5`／`idiom-bedtime-v2` 同步於程式、`specs/08/32/33/35`、`CHANGELOG`、測試 |
| B4-AC4 | 三題 A/B 已準備；未執行清楚標示 | **N/A（以實聽結案）** | 使用者 2026-12-17 實聽新版並確認品質符合期待，直接完成驗收；正式 A/B 對照 = **NOT RUN**，未宣稱完成 |
| B4-AC5 | 交付含版本基準、Diff、測試命令與結果、成本狀態、未解問題；Phase 2/3 無變更 | **PASS** | 見 B4-1／B4-4／B4-5；`git diff --stat -- app/tts app/audio app/config app/gui/main_window.py app/gui/settings_dialog.py app/llm/adapter.py` 為空 |

## B4-4. 測試證據

| 命令 | 結果 | exit |
|---|---|---|
| `pytest -q --basetemp=<clean-HEAD-isolated>`（基準） | `534 passed, 2 failed` | 1 |
| `pytest -q --basetemp=.pytest-tmp-b4`（新版） | `567 passed, 2 failed` | 1 |
| `pytest -q tests/unit/test_story_planning.py tests/unit/test_story_generation.py tests/unit/test_idiom_validation.py tests/unit/test_core_cache.py tests/integration/test_llm_adapter.py` | `136 passed` | 0 |
| 上述 ＋ `tests/integration/test_idiom_workflow.py` | `145 passed` | 0 |
| `pytest -q tests/e2e` | `10 passed` | 0 |
| `pytest -q tests/e2e tests/integration` | `84 passed, 1 skipped` | 0 |
| `python -m app --self-check` | `SELF_CHECK_OK: Windows x64, Python 3.12, Tkinter, prompts, FFmpeg and ffprobe` | 0 |
| `git diff --check` | 無空白錯誤（僅 LF→CRLF 提示） | 0 |

既有失敗（兩版相同，非本次引入）：

1. `tests/unit/test_gui_main_window.py::test_prompt_gui_separates_story_generation_from_voice_and_uses_saved_edits` — 無桌面焦點時 `root.focus_get()` 回傳 `<tkinter.Tk object .>`。
2. `tests/unit/test_gui_main_window.py::test_generate_clears_editor_and_restores_backup_on_failure_or_cancel` — generation 起跑時 editor 清空／還原的 Tk 事件時序。

## B4-5. 三層驗收狀態

| 層 | 狀態 | 依據 |
|---|---|---|
| Technical Validation | **PASS** | 完整離線回歸、契約／快取／版號／白名單／self-check 全部有證據；無本次新增失敗 |
| Narrative Validation | **PASS** | 使用者 2026-12-17 實際聆聽新版故事，確認品質符合期待（主觀品質驗收，非自動化推論） |
| Listening Validation | **PASS** | 同上；使用者已實際聆聽並確認可接受 |

正式新舊 A/B 對照**未執行**（NOT RUN）：使用者已直接以實聽驗收新版，無需再跑對照程序，因此不宣稱「B 優於 A」。Fake fixture 仍只證明控制流，不構成文學品質證據。

## B4-6. 已知問題與未解決風險

1. 兩個 GUI 測試在乾淨 HEAD 亦失敗（環境／時序）。
2. `_without_refrain()` 為完全字串比對，標點變體仍計入密度（已決定不加模糊比對）。
3. 位置欄位可填至 `1.0`，收尾空間僅靠提示詞與語意審查。
4. `review_v1.txt`／`idiom_review_v1.txt` 仍含舊 `2–4 位角色` 字樣，但不在正常生成流程生效。
5. `story_v3` 與 `story_writing` 的世界／感官指引重疊，若實稿前段過度鋪陳需收斂一份而非加規則。
6. 審查收斂程度取決於模型對長篇指示的遵循度，未經真實資料調校。
7. 真實 Azure TTS、GUI 實機操作、PyInstaller 打包發行皆未驗證。

## B4-7. 驗收方式（已結案）

使用者已於 2026-12-17 實際聆聽 B1–B4 完成後的新版故事，確認敘事品質符合期待，**不需要再進行敘事品質修改**，因此不再執行正式新舊 A/B 對照程序。

- Narrative Validation：**PASS**（使用者實聽）
- Listening Validation：**PASS**（使用者實聽）
- 正式三題 A/B 對照：**NOT RUN**（未執行，不宣稱完成）

若日後仍想做正式對照，現成程序保留在 `docs/validation/2026-12-17-bedtime-narrative-ab.md`（樣本設計、控制變因、記錄表），不需要重新設計。

## B4-8. 邊界宣告

- Phase 1 已結案；**Phase 2／3 暫緩**，未建立額外開發任務，未新增欄位、模板 enum、品質分數、SSML、語速曲線、固定晚安語或 BGM 變更。
- 本機 commit 與 annotated tag 已建立；未 push、未 merge、未發布。
- 未呼叫真實 DreamStory LLM／Azure Speech；未產生費用。
- 未切換 Coding Agent 模型。
- 兩個既有 GUI 測試失敗僅保留紀錄，未修改。

---

## B3 歷史紀錄（已完成，勿重做）

## B3-1. 實際修改清單（B3）

| 檔案 | 位置 | 修改 |
|---|---|---|
| `prompts/story_writing_v1.txt` | 全文重寫 | 改為正向創作指引：讓故事屬於這一篇（具體世界、專屬物件／聲音、ending 換到別篇是否仍成立）、故事性（允許零衝突）、情感以動作呈現、朗讀韻律（長短句、平行、刻意重複、禁作文腔／套話）、節奏參考 15/45/25/15、成語睡前寓意位置、成語一般與知識／回憶護欄、修稿要求。移除逐條硬性禁令與「的」密度指標。 |
| `prompts/story_v3.txt` | 全文重寫 | 模式基礎提示詞改為：世界與角色（可 0／1／多位）、故事性、感官與情感、朗讀、結構（15/45/25/15 為參考、ending 只安頓並回到本篇畫面）。移除 2–4 角色與 20/45/25/10 硬性句。 |
| `prompts/story_structure_review_v1.txt` | 全文重寫 | 定位改為「故事編輯（架構審查員）」（保留 `架構審查員` 以免 Fake 路由失效）：整體判斷五問、必須退件的實質缺陷、明確列出不單獨退件項目、每輪 2–3 項優先、重大缺陷不受上限、各模式重點。JSON 合約不變。 |
| `prompts/idiom_bedtime_story_v1.txt` | 全文重寫 | 寓意改在 winding_down 以一句自然的話帶出、ending 只安頓；保留開頭前提、無 meta、不講出處、不編典故；加入故事專屬性與朗讀指引；比例改 15/45/25/15 參考。 |
| `prompts/story_plan_v1.txt` | 4 處 | 四階段比例改 15/45/25/15 並註明不是門檻；must_not_do 與成語睡前段的「結尾只用一句話」改為「winding_down 帶出、ending 只安頓」。 |
| `app/story/planning.py` | `_GUARDRAILS[IDIOM_METAPHOR]` | 護欄同步：再進入故事主體（不再強制小問題）、winding_down 帶出成語、ending 只安頓。 |
| `app/story/planning.py` | `planning_user_prompt` | 成語睡前段同步寓意位置與 ending 職責。 |
| `app/story/planning.py` | `plan_prompt_block` | `bedtime_metaphor` 條目同步為 winding_down 帶出、ending 不再解說。 |
| `app/story/planning.py` | `GENERATION_FLOW_VERSION` | `plan-review-v4` → `plan-review-v5`。 |
| `app/story/prompts.py` | `IDIOM_BEDTIME_PROMPT_VERSION` | `idiom-bedtime-v1` → `idiom-bedtime-v2`（成語睡前稿快取身分改版）。白名單未新增檔案。 |
| `app/llm/fake.py` | `_idiom_fixture`（bedtime 分支） | Fixture 對齊新政策：成語放在 winding_down 段，ending 只安頓；供離線流程驗證。 |
| `specs/32-story-planning-review.md` | §2／§6 | 成語寓意位置改 winding_down／ending 安頓；流程版本改 `plan-review-v5` 並補 v5 說明。 |
| `tests/unit/test_idiom_validation.py` | 1 個 assertion | 比例字串由 `20%／45%／25%／10%` 改為 `15/45/25/15`。 |
| `tests/unit/test_story_planning.py` | 更新 2 處、新增 10 個測試 | 版號斷言改 v5；review 措辭斷言改「不是退件理由」；新增正向指引、故事專屬性、成語五層一致性、一般成語不受污染、編輯審查收斂、真修稿、v5 快取、舊稿不重用、舊 plan 重試、白名單／打包、呼叫上限與 JSON 合約。 |

未修改：TTS／SSML／BGM、Provider、pacing policy、UI、`max_remote_llm_calls`、`plan_version`、`prompt_version`、StoryPlan 欄位、模板 enum、評分 schema。`review_v1.txt`、`polish_v1.txt`、`story_v1/v2.txt`、`idiom_story_v1/v2.txt` 皆保留原樣。

### B3-1a. 新版提示詞的主要改善摘要

| 面向 | 舊版（B2 結束） | B3 新版 |
|---|---|---|
| 開場 | 要求交代前提，但仍混雜多條禁令 | 以「一兩句安頓出具體世界」正面描述；純場景不強造角色 |
| 故事專屬性 | 無此概念 | 明示判斷法「ending 換到另一篇是否仍成立」，並允許月光／微風等通用詞，只要語境屬於本篇 |
| 感官 | 只在 negative 清單中提「不要堆形容詞」 | 要求挑少數專屬物件／光線／聲音／溫度，融入情節並被用到 |
| 情感 | 「不反覆解釋安心」 | 加上「用停下聽、放回原位、多看一眼等動作呈現」 |
| 朗讀韻律 | 只列「避免重複、過長」 | 長短句交錯、語氣呼吸、自然承接、允許疊字／平行／刻意重複、禁作文腔與套話 |
| 節奏 | 20/45/25/10 硬數字（B2 已軟化） | 15/45/25/15 明示為參考，不為湊比例重複空話 |
| 審查定位 | 12 項檢查清單 | 故事編輯五問＋實質缺陷清單＋明確「不單獨退件」＋2–3 項優先 |
| 成語睡前 | 結尾一句帶出成語（可能在 ending） | winding_down 帶出、ending 只安頓，五個層面一致 |

### B3-2. 有效提示詞載入路徑與舊提示詞處理

| 提示詞 | 載入路徑 | 狀態 |
|---|---|---|
| `story_v3.txt` | `story_generation_prompt()` → `load_prompt()` | **新版政策**（原創睡前 v3 基準稿） |
| `story_writing_v1.txt` | `writing_guidance_prompt()` → `plan_prompt_block` 前的 `plan_block` | **新版政策**（所有有 plan 的生成） |
| `story_plan_v1.txt` | `planning_system_prompt()` | **新版政策** |
| `story_structure_review_v1.txt` | `structure_review_system_prompt()` | **新版政策**（審查） |
| `idiom_bedtime_story_v1.txt` | `idiom_story_generation_prompt()`（bedtime 分支） | **新版政策** |
| `story_v1.txt`／`story_v2.txt` | `story_generation_prompt()`（v1／v2 分支） | **legacy 保留**：舊 pacing 契約，未修改 |
| `idiom_story_v1.txt`／`idiom_story_v2.txt` | `idiom_story_generation_prompt()`（standard 分支） | **legacy 保留**：一般成語，未修改 |
| `review_v1.txt` | `semantic_review_prompt()`；`JobRunner` 未注入 semantic reviewer（預設 None） | **legacy／未在正常流程生效**，保留並記錄 |
| `idiom_review_v1.txt` | 僅 `main.self_check()` 載入檢查 | **legacy**，未在正常流程生效 |
| `polish_v1.txt` | `OpenAICompatibleAdapter.polish_text()`，僅匯入文字的 POLISH 模式 | **維持原文修飾職責**，未改為創作流程 |

`DreamStory.spec` 以目錄 `('...\prompts', 'prompts')` 整包打包，非逐檔白名單；本批未新增檔案，故無打包設定變更。

### B3-3. 驗收結果

| ID | 條件 | 結果 | 證據 |
|---|---|---|---|
| B3-AC1 | 新原創與成語睡前的實際組裝 prompt 含正向創作、故事專屬性、自然朗讀、晚安降落；無舊硬性角色／比例／贅詞／強制小問題矛盾句 | PASS | `test_effective_bedtime_prompts_carry_positive_craft_guidance`、`test_writing_prompt_has_story_specificity_and_anti_generic_guidance`；另以 grep 驗證 5 個有效 prompt 中 `20/45/25/10`、`2–4 位角色`、`不得晚於 0.70/0.75`、`每百字控制在約 3`、`再進小問題` 皆 0 命中 |
| B3-AC2 | 成語睡前 planner／writer／reviewer／guardrail／formatter 一致指向 winding_down 帶出、ending 安頓；開場無 meta；一般成語政策保留 | PASS | `test_idiom_bedtime_places_meaning_in_winding_down_across_all_layers`（五層同時斷言 `winding_down`／`ending`／`安頓`，且 planner／guardrail／formatter／writer 皆有「故事前提」與 meta）、`test_standard_idiom_prompt_is_untouched_by_bedtime_craft_guidance`、`test_fake_idiom_bedtime_opening_is_premise_without_meta`（成語在第 3 段、ending 不含成語） |
| B3-AC3 | Fake PASS 不額外修稿；流水帳／套話／寓意錯誤可進 B1 真修稿；純統計不觸發 | PASS | `test_review_reasons_still_drive_true_revision_while_statistics_do_not`（統計稿 1 次 writing call；編輯理由稿 2 次，且第 2 輪 `previous_draft` 非 None）、`test_statistics_never_trigger_revision_while_meta_defect_still_does` |
| B3-AC4 | 流程版號更新、v5 與 v4／legacy key 不同；舊 manifest／legacy identity 不變；舊 plan 重試不重規劃；修訂快取仍含前稿摘要 | PASS | `test_flow_version_v5_changes_new_keys_but_keeps_legacy_contracts`（v5≠v4≠legacy，無 flow／plan 時逐位元相同）、`test_new_flow_version_does_not_reuse_a_stored_draft`（寫入 v4 舊稿仍重新生成）、`test_old_plan_retry_reuses_snapshot_without_replanning`（`plan_calls == 0` 且舊 peak 0.9 原樣保留）、B1 的 `test_revision_story_key_...` 與 `test_revision_cache_never_reuses_another_previous_draft` 仍通過 |
| B3-AC5 | 審查 JSON 與 7／8 呼叫上限不變；Fake／adapter fixture、prompt 白名單與打包引用一致 | PASS | `test_review_contract_and_call_budget_are_unchanged`、`test_prompt_whitelist_and_packaging_cover_every_active_file`（磁碟 14 檔 == 白名單 14 檔、spec 含 `'prompts'`）；`tests/integration/test_llm_adapter.py` 全部通過 |

### B3-4. 測試證據

計畫指定局部清單：

```text
.\.venv\Scripts\python.exe -m pytest -q tests/unit/test_story_planning.py tests/unit/test_story_generation.py tests/unit/test_idiom_validation.py tests/unit/test_core_cache.py tests/integration/test_llm_adapter.py
136 passed in 25.17s   (exit 0)      # B2 結束時同清單為 125
```

含成語流程整合：

```text
同上再加 tests/integration/test_idiom_workflow.py
145 passed in 39.71s   (exit 0)
```

端到端：

```text
.\.venv\Scripts\python.exe -m pytest -q tests/e2e
10 passed in 233.24s   (exit 0)
```

完整離線回歸：

```text
.\.venv\Scripts\python.exe -m pytest -q --basetemp=.pytest-tmp-b3
2 failed, 567 passed in 331.57s   (exit 1)
```

僅有的 2 個失敗與 B1／B2 完全相同（`test_gui_main_window.py` 的 Tk 焦點與 editor 還原時序），已在乾淨 HEAD 重現，依指示不納入本批。新增測試全數通過，無新增失敗。

版號與快取實測：

```text
v5 != v4                True
legacy key stable       True
v5 41a3eaa8eacf980e / v4 c1b94df4b408d20d
prompt whitelist 14 == disk 14   True
IDIOM_BEDTIME_PROMPT_VERSION     idiom-bedtime-v2
```

### B3-5. Git Diff 摘要（B1＋B2＋B3 累計，未提交）

```text
 app/core/cache.py                     |  21 +
 app/gui/job_runner.py                 |  36 +-
 app/llm/fake.py                       |   4 +-
 app/models.py                         |  11 +-
 app/story/planning.py                 | 127 ++++--
 app/story/prompts.py                  |   5 +-
 app/story/validation.py               |  76 ++--
 prompts/idiom_bedtime_story_v1.txt    |  23 +-
 prompts/story_plan_v1.txt             |  14 +-
 prompts/story_structure_review_v1.txt |  62 ++-
 prompts/story_v3.txt                  |  30 +-
 prompts/story_writing_v1.txt          |  63 +-
 specs/32-story-planning-review.md     |   8 +-
 tests/integration/test_llm_adapter.py |  40 ++
 tests/unit/test_core_cache.py         |  17 +-
 tests/unit/test_idiom_validation.py   |   2 +-
 tests/unit/test_models.py             |  21 +
 tests/unit/test_story_generation.py   |  37 +-
 tests/unit/test_story_planning.py     | 811 ++++++++++++++++++++++++++++++++-
 19 files changed, 1241 insertions(+), 167 deletions(-)
```

未追蹤：`docs/plans/bedtime-narrative-quality/`。未 stage、未 commit、未 push、未 merge。

### B3-6. 與計畫的差異

| 計畫敘述 | 本機實作 | 理由 |
|---|---|---|
| 可新增 prompt 檔案並更新白名單／PyInstaller | 未新增檔案，5 個既有檔就地改寫 | 減少打包與白名單風險；B2 已把舊硬句移除，改寫成本低於新增版本檔 |
| 計畫建議 `plan_version` 可選 `plan-v2` | 維持 `plan-v1` | 欄位集合與語意未變，只有措辭與必填規則調整；版本隔離改由 `GENERATION_FLOW_VERSION` 與 `IDIOM_BEDTIME_PROMPT_VERSION` 承擔 |
| `review_v1.txt` 若在流程生效需一致性修正 | 確認 `JobRunner` 未注入 semantic reviewer，僅 `self_check()` 載入 | 保留為 legacy，未改寫；已記錄 |
| `idiom_review_v1.txt` 未特別提及 | 同樣僅 `self_check()` 載入 | 保留 legacy |
| 計畫寫「若使用新版 prompt 檔案，更新載入允許清單」 | 沿用原檔名，白名單不變 | 14 檔白名單與磁碟一致（已測） |
| `IDIOM_BEDTIME_PROMPT_VERSION` 計畫未要求升級 | 升為 `idiom-bedtime-v2` | 成語睡前 prompt 與 fixture 政策改變，需獨立快取身分，避免命中 B2 前的成語睡前稿 |

### B3-7. 尚未解決的風險

1. **文學品質未經真實稿件驗證。** Fake 僅證明控制流與 prompt 組裝；故事是否真的更有畫面、更自然，必須由 B4 的三題 A/B 與使用者試聽判定（G3）。
2. 審查員仍是同一個 `complete_json` 呼叫、同一份 system prompt；「編輯式判斷」寫在提示詞裡，實際收斂程度取決於模型對長篇指示的遵循度，未經真實資料調校。
3. `story_v3.txt` 與 `story_writing_v1.txt` 對「世界／感官」的指引有重疊；若模型傾向重複鋪陳，可能出現前段描寫過多。B4 需觀察是否需要收斂其中一份。
4. 15/45/25/15 只是參考值，未與 pacing policy 綁定；若模型仍寫成前重後輕，程式不會退件（符合設計），但可能影響實際聽感。
5. 成語睡前的寓意若被模型寫在 exploration 尾端（而非 winding_down），目前只有審查員能發現，程式不做位置檢查（維持 D03 不以比例退件）。
6. 兩個 GUI 測試仍失敗，B4 前需另案處理或標記為環境限制。
7. 舊 `review_v1.txt`／`polish_v1.txt` 保留舊字樣（含 `2–4 位角色`）；若未來把 semantic reviewer 接回正常流程，需同步修正。

### B3-8. B4 交接資訊

| 項目 | 內容 |
|---|---|
| 流程版本 | `GENERATION_FLOW_VERSION = plan-review-v5`；`IDIOM_BEDTIME_PROMPT_VERSION = idiom-bedtime-v2`；`prompt_version = v3`（pacing 未動） |
| 有效提示詞 | `story_v3.txt`、`story_plan_v1.txt`、`story_writing_v1.txt`、`story_structure_review_v1.txt`、`idiom_bedtime_story_v1.txt` |
| Legacy 提示詞 | `story_v1/v2.txt`、`idiom_story_v1/v2.txt`（舊 pacing／一般成語）、`review_v1.txt`、`idiom_review_v1.txt`（未在流程生效）、`polish_v1.txt`（原文修飾） |
| 未改的契約 | JSON 審查合約、7／8 邏輯呼叫上限、`max_remote_llm_calls`、StoryPlan 欄位、模板 enum、pacing policy、TTS／BGM／Provider／UI |
| 已知失敗 | `test_prompt_gui_separates_story_generation_from_voice_and_uses_saved_edits`、`test_generate_clears_editor_and_restores_backup_on_failure_or_cancel`（環境／時序，乾淨 HEAD 亦失敗） |
| 回歸指令 | `.\.venv\Scripts\python.exe -m pytest -q --basetemp=.pytest-tmp-b4` |
| A/B 準備 | 三題需涵蓋：①有情節但低衝突 ②完全零衝突（純場景或日常）③成語睡前；每題比較 B2 前舊稿與 B3 新稿的開場具體度、感官專屬性、情感可理解性、朗讀韻律、ending 是否屬於本篇 |
| A/B 授權 | 需使用者依既有應用程式政策核准真實 API 與額度；未核准則 B4 只做離線工程回歸，G3 標為 NOT RUN |
| 待觀察 | 審查員是否仍過度退件、15/45/25/15 實際落點、世界／感官指引是否造成前段過度描寫 |

---

## B2 歷史紀錄（已完成，勿重做）

```text
Batch: B2 — 放寬睡前契約、移除機械退件、統一模式規則
Status: PASS（工程驗收）；G3 敘事品質未執行
Baseline HEAD / current HEAD / worktree state:
  baseline HEAD = a8e89817357a70581fd37f05113bd8568c8ec546 (a8e8981, main)
  current HEAD  = a8e8981（B1、B2 均未建立 commit；依計畫預設不 commit／不 push）
  worktree      = 含 B1（8 檔）與 B2（16 檔）的未提交修改；未 reset／stash／clean／pull／merge／rebase
Decision IDs implemented（B2）: D02／D03／D04／D05／D06／D07（僅契約與診斷層面）／D12，並保留 D09／D15
Actual changed files and functions（B2）: 見「B2-1」
Local-vs-GitHub differences (new findings only): 見「B2-2」
Acceptance results with evidence: B2-AC1..AC6 全數通過，見「B2-3」
Tests: 見「B2-4」
Prompt/flow/cache version changes: 無版號變更（GENERATION_FLOW_VERSION 維持 plan-review-v4；
  plan_version 維持 plan-v1；prompt_version 仍為 v3）。依計畫由 B3 統一升級流程版本。
Model / reasoning if available / reported token usage: Copilot CLI 現行模型（未自行切換）；token 用量未取得
Real API calls / actual cost / authorization status: 0 次真實 DreamStory API 呼叫；成本 NT$0；無需授權
Open issues, risk, next Batch start point:
  1) 2 個 GUI 測試在本機乾淨 HEAD 上同樣失敗（既有問題，B1/B2 均未引入，依指示不納入修正範圍）。
  2) 文字統計已與修稿脫鉤，但審查員仍可能基於文風提出理由；是否調整審查收斂屬 B3。
  3) 下一批自 B3 開始：正向寫作與編輯審查、提示詞整合及一次版本升級。
```

## B2-1. 實際修改清單（B2 歷史）

| 檔案 | 位置 | 修改 |
|---|---|---|
| `app/models.py` | `StoryPlan.__post_init__` | 位置欄位上限由 0.70／0.75 改為 `(0, 1.0]`，新增 `math.isfinite` 檢查；保留 bool 排除、正數與「解決不可早於高峰」一致性。`from_dict()` 未改（沿用既有選填表示）。 |
| `app/story/planning.py` | `planning_user_prompt` | 睡前必填改為 `bedtime_template`／`landing_image`／`sensory_dimming`／`bedtime_adaptation`；`small_problem` 僅 small_problem 模板必填；`peak_position`／`resolution_position`／`refrain` 明示選填。移除 ≤0.70／≤0.75。 |
| `app/story/planning.py` | `parse_story_plan` | 必填清單移除 `small_problem`／`refrain`／兩個位置欄位；`small_problem` 只在 `BedtimeTemplate.SMALL_PROBLEM` 時要求非空。一般成語仍清空全部睡前欄位。 |
| `app/story/planning.py` | `plan_prompt_block` | 空欄位本就不輸出；把位置措辭改為「參考：約全篇 N% 附近」，不再寫成「不晚於」。 |
| `app/story/planning.py` | `local_text_reasons` 及新 helpers | 拆成 `opening_meta_reasons`（實質缺陷）／`text_statistics_reasons`（文風診斷）／`substantive_text_reasons`（審查迴圈用）；`local_text_reasons` 保留為兩者合併的診斷入口。密度改以 `_without_refrain()` 從分子與分母同步扣除 refrain 文字。診斷措辭改為「偏高／偏多／偏長…僅供參考」。 |
| `app/story/validation.py` | `story_json_schema` | `characters` 移除 `minItems: 2`／`maxItems: 4`，保留非空字串元素。 |
| `app/story/validation.py` | `StoryValidator.parse` | 角色改為「陣列＋元素非空字串」，不再限定 2–4 位。 |
| `app/story/validation.py` | `StoryValidator.validate` | 移除 `_phase_ratio_error` 退件與 2–4 角色檢查；改驗角色型別與元素非空。刪除 `_PHASE_RATIOS` 與 `_phase_ratio_error`，改留註解說明比例僅為指引。 |
| `app/gui/job_runner.py` | `_review_story_once` | 不再把 `local_text_reasons()` 全部結果丟進 `revision_reasons`；改用 `substantive_text_reasons()`，統計數字不再啟動修稿。移除已不再使用的 `refrain` 區域變數與 import。 |
| `prompts/story_v3.txt` | — | 角色 2–4 位改為「零位／一位／多位自由」；四階段比例加註「僅為節奏參考，不是驗收門檻」。 |
| `prompts/story_plan_v1.txt` | — | `small_problem` 條件式必填、位置欄位可 null、`refrain` 可空、比例改指引；成語睡前「再進小問題」改為「再進入故事主體」。 |
| `prompts/story_writing_v1.txt` | — | 睡前段落改條件式（有小問題／有位置／有 refrain 才依循）；成語睡前同步措辭；「的」密度加註「不是必須達到的數字」。 |
| `prompts/story_structure_review_v1.txt` | — | 第 5／6／7 項改為「規劃有填才檢查」「比例僅指引、明顯偏離不退件」；第 12 項加註文風數字不是退件理由。 |
| `prompts/idiom_bedtime_story_v1.txt` | — | 優先順序 1 的「再進小問題」改為「再進入故事主體（有小問題時才安排小問題）」。 |
| `specs/32-story-planning-review.md` | §3／§5 | 同步更新欄位必填規則、比例指引與文字診斷分工（文件同步，非新設計）。 |
| `tests/unit/test_story_generation.py` | — | 原 `test_story_requires_two_to_four_characters_and_target_phase_ratios` 改寫為 `test_story_accepts_any_cast_size_and_is_not_rejected_by_phase_ratios`（0／1／7 位角色、80/10/5/5 比例皆可；空字串角色與亂序階段仍報錯）。 |
| `tests/unit/test_story_planning.py` | — | 更新被政策取代的 3 個 assertion；新增 11 個 B2 測試（模板、位置、prompt 區塊、統計不觸發修稿、meta 仍觸發、角色與比例放寬、一般成語契約、舊 plan 載入）。 |

未修改：`app/llm/*`、provider 設定、TTS／BGM、UI、`max_remote_llm_calls`、`GENERATION_FLOW_VERSION`、`plan_version`、`prompt_version`。

## B2-2. 本機與計畫的差異（新發現）

| 計畫敘述 | 本機實況 | 處理 |
|---|---|---|
| 預計修改 `app/llm/fake.py`（fixture 適應選填欄位） | 既有 `_plan_fixture` 只在小問題模板時填 `small_problem` 等欄位，且 Fake 故事 fixture 從未提供 2–4 位以外的角色，皆已可通過新契約 | **未修改**；以測試證明 Fixture 無相反要求 |
| 計畫列出 `prompts/story_v3.txt` 需刪除「固定角色」 | `story_v3.txt` 的 2–4 位角色句與 20/45/25/10 是硬性語句 | 已改為自由人數與節奏參考 |
| 計畫要求 `idiom_json_schema()`／`IdiomStoryValidator` 調整 | 本機成語 schema／validator 本來就允許 0–12 位角色，且睡前階段由 bounded review 處理 | **未修改**，僅確認既有行為符合 B2-AC2／AC5 |
| 計畫提到 `refrain` 全篇密度未排除 | 本機 `local_text_reasons()` 只在單句層級排除 refrain，全篇密度未排除 | 已改為分子與分母同步扣除，並保留其餘敘事診斷 |
| 計畫寫 `story_structure_review_v1.txt` 需刪「比例退件」 | 本機該檔第 7 項確實要求「時長比例是否約 20/45/25/10」 | 已改為指引並明示明顯偏離不退件 |
| 計畫未提 `specs/32` | 文件仍寫 70%／75% 上限與「本機檢查驅動修稿」 | 已同步 4 處敘述（文件層面） |

## B2-3. 驗收結果

| ID | 條件 | 結果 | 證據 |
|---|---|---|---|
| B2-AC1 | `goodnight_tour`／`circular_repeat`／`go_and_return` 可無問題、無高潮、無 refrain；`small_problem` 仍須有合法小問題；位置缺省可接受，非法型別／範圍／倒序照契約處理 | PASS | `test_zero_conflict_templates_need_no_problem_peak_or_refrain`（3 模板）、`test_small_problem_template_still_requires_a_problem`、`test_peak_and_resolution_may_be_partial_but_order_stays_consistent`（含 inf、0、負值、倒序） |
| B2-AC2 | 0／1／>4 位角色與明顯偏離 20/45/25/10 不退件；錯誤型別、非法 phase、缺漏或亂序仍報錯，不得 PASS | PASS | `test_bedtime_cast_and_phase_skew_pass_validation`（原創＋成語睡前，80/10/5/5 與空 characters）、`test_story_accepts_any_cast_size_and_is_not_rejected_by_phase_ratios`（亂序仍拋錯） |
| B2-AC3 | 純文字統計不啟動修稿；refrain 排除後密度正確；純 refrain／混合／高密度／正常四種情境 | PASS | `test_statistics_never_trigger_revision_while_meta_defect_still_does`（PASS 且 writing call = 1）、`test_refrain_is_excluded_from_density_numerator_and_denominator`、`test_local_text_checks_flag_de_density_but_not_normal_text` |
| B2-AC4 | 開頭 meta 等實質缺陷仍觸發修稿；不安全內容、語言／格式錯誤照既有政策 | PASS | 同上測試（meta 稿 writing call = 2 且 reasons 含 meta）；既有 `test_invalid_json_schema_and_unsafe_content_are_rejected`、`test_local_opening_meta_check_triggers_only_at_opening` 全通過 |
| B2-AC5 | 一般成語不套睡前規劃、仍查證、保留 cast 契約；未查證不得 PASS；已編輯／匯入無 phase、舊 manifest、無 music／無 plan 不受影響 | PASS | `test_standard_idiom_keeps_its_own_contract`、`test_legacy_plan_without_optional_fields_still_loads`；既有 `test_standard_idiom_plan_strips_bedtime_and_derives_handling`、`test_unverified_research_is_never_reported_as_pass`、`tests/integration/test_idiom_workflow.py` 全通過 |
| B2-AC6 | 提示詞、程式 guardrail、parser／schema、Fake fixture 無相反要求；只更新衝突測試，未刪測試 | PASS | `test_planning_prompt_makes_optional_fields_optional`（逐檔比對 0.70／0.75／2–4 位角色皆不存在）、`test_plan_block_omits_absent_optional_fields`；測試淨增（B1 108 → 現行 125，指定清單） |

## B2-4. 測試證據

計畫指定局部清單：

```text
.\.venv\Scripts\python.exe -m pytest -q tests/unit/test_story_planning.py tests/unit/test_story_generation.py tests/unit/test_idiom_validation.py tests/unit/test_models.py tests/unit/test_core_cache.py tests/integration/test_idiom_workflow.py
125 passed in 20.14s   (exit 0)      # B1 結束時為 104 passed（同清單去掉 workflow 前的規模）
```

端到端與整合：

```text
.\.venv\Scripts\python.exe -m pytest -q tests/e2e tests/integration
84 passed, 1 skipped in 251.18s   (exit 0)
```

完整離線回歸：

```text
.\.venv\Scripts\python.exe -m pytest -q --basetemp=.pytest-tmp-b2
2 failed, 555 passed, 1 skipped in 271.78s   (exit 1)
```

僅有的 2 個失敗與 B1 完全相同，皆為 `tests/unit/test_gui_main_window.py` 既有環境／時序問題（`root.focus_get()` 焦點、editor 還原時序），已在乾淨 HEAD 重現；依指示不納入 B2 修正範圍。新增測試全數通過，無新增失敗。

## B2-5. Git Diff 摘要（B1＋B2 累計，未提交）

```text
 app/core/cache.py                     |  21 ++        (B1)
 app/gui/job_runner.py                 |  36 ++-       (B1+B2)
 app/models.py                         |  11 +-        (B1+B2)
 app/story/planning.py                 | 116 ++++---    (B2)
 app/story/validation.py               |  71 +++--      (B1+B2)
 prompts/idiom_bedtime_story_v1.txt    |   2 +-        (B2)
 prompts/story_plan_v1.txt             |  14 +-        (B2)
 prompts/story_structure_review_v1.txt |  12 +-        (B2)
 prompts/story_v3.txt                  |   4 +-        (B2)
 prompts/story_writing_v1.txt          |   6 +-        (B2)
 specs/32-story-planning-review.md     |   8 +-        (B2)
 tests/integration/test_llm_adapter.py |  40 ++        (B1)
 tests/unit/test_core_cache.py         |  17 +-        (B1)
 tests/unit/test_models.py             |  21 ++        (B1)
 tests/unit/test_story_generation.py   |  37 ++-       (B2)
 tests/unit/test_story_planning.py     | 482 +++++++-   (B1+B2)
 16 files changed, 786 insertions(+), 112 deletions(-)
```

未追蹤：`docs/plans/bedtime-narrative-quality/`。未 stage、未 commit、未 push、未 merge。

## B2-6. 欄位／模式行為矩陣（交接 B3 用）

| 欄位 | 原創睡前 | 成語睡前 | 成語一般 | 匯入／編輯文字 |
|---|---|---|---|---|
| `bedtime_template` | 必填（四模板） | 必填 | 程式清空 | 不適用 |
| `bedtime_adaptation` | 必填 | 必填 | 清空 | 不適用 |
| `landing_image`／`sensory_dimming` | 必填 | 必填 | 清空 | 不適用 |
| `small_problem` | 僅 small_problem 模板必填 | 僅 small_problem 模板必填 | 清空 | 不適用 |
| `peak_position`／`resolution_position` | 選填，0<v≤1，解決≥高峰 | 選填，同左 | 清空 | 不適用 |
| `refrain` | 選填 | 選填 | 清空 | 不適用 |
| `characters` | 0／1／多，元素非空 | 0–12，元素非空 | 0–12，既有上限 | 不套用 |
| 四階段 | 順序與完整性必要 | 順序與完整性必要（review 路徑） | schema 可選 phase | 允許無 phase |
| 比例 20/45/25/10 | 指引 | 指引 | 不適用 | 不適用 |
| 文字統計 | 僅診斷 | 僅診斷 | 僅診斷 | 不套用 |
| 開頭 meta | 實質缺陷→修稿 | 實質缺陷→修稿 | 免責句仍要求 | 不檢查 |

## B2-7. 未解決風險

1. 位置欄位上限放寬到 `(0, 1.0]` 後，規劃模型理論上可填 `1.0`。這是合法資料但缺乏收尾空間；目前僅由提示詞與語意審查引導，未加硬性上限（符合計畫「不以固定 70/75% 判資料無效」）。
2. `_without_refrain()` 以字串完全比對移除；若模型把 refrain 寫成近似變體（多一個逗號），該變體仍會計入密度。此為保守行為，不會誤放寬診斷。
3. 文字統計已不進修稿理由，但審查員 prompt 仍保留「文風累贅可提出」的語意（已加註數字本身不是理由）。實際收斂程度需 B3／B4 觀察。
4. 流程版本尚未升級（`plan-review-v4`）。B2 期間若有人以同一版本生成，會與 B3 定案政策共用版本號；依計畫此為過渡狀態，B3 一次升級。
5. 兩個 GUI 測試仍失敗，B4 前需另案處理或明確標記為環境限制。
6. 真實故事品質（G3 A/B 試聽）未執行。

## B2-8. 下一批起點

B3 — 正向寫作知識（世界氛圍、感官意象、情緒可理解性、節奏、銜接、留白）、故事編輯式審查（每輪 2–3 項實質問題）、提示詞整合，以及 `GENERATION_FLOW_VERSION` 一次升級。B3 不得重建 B1 的 `previous_draft_block` 或 B2 的 `substantive_text_reasons`／選填欄位契約，只能在此基礎上擴充。

---

## B1 原始紀錄（歷史，勿重做）

## B1-1. 實際修改清單

| 檔案 | 位置 | 修改 |
|---|---|---|
| `app/models.py` | `StoryRequest` | 新增末欄位 `previous_draft: StoryResult \| None = None`，並在 `__post_init__` 驗證型別；僅執行期使用，不寫入 manifest／不快取持久化。`JobRequest` 與 `to_manifest_dict()` 未改動。 |
| `app/story/validation.py` | 模組層 | 新增 `previous_draft_payload(story) -> dict[str, Any]`（只輸出 title／language／characters／segments 的 index、phase、text 及必要時 estimated_sec）與 `previous_draft_block(previous) -> str`（以 `<上一版草稿>` 明確界定為資料、提示不得服從稿內指令、要求輸出完整 JSON）。 |
| `app/story/validation.py` | `story_generation_prompt` | 於【修正要求】與去重提示之後追加 `previous_draft_block`；`previous_draft is None` 時輸出完全不變。 |
| `app/story/validation.py` | `idiom_story_generation_prompt` | 先執行既有 `.replace("不得因此新增或改寫原典史實", "不得因此講出處或編造典故")`，之後才追加草稿區塊，確保草稿內容不會被改寫；成語睡前仍不含研究資料區。 |
| `app/core/cache.py` | 模組層 | 新增 `revision_story_key(base_key, *, attempt, notes=(), previous_digest=None)`：base／attempt／notes 保持歷史形狀，`previous_digest` 僅在有前稿時加入。 |
| `app/gui/job_runner.py` | `_generate_reviewed_story` | 新增 `previous_story`，每輪傳入 `previous_draft`，僅在確定要再修稿時更新為剛審查過的稿；上限、PASS／UNVERIFIED／取消語意與「已達自動修正上限」皆未變。 |
| `app/gui/job_runner.py` | `_resolve_story` | 新增 keyword-only `previous_draft`；修訂快取鍵改呼叫 `revision_story_key`，digest 以 `canonical_hash(previous_draft_payload(previous_draft))` 計算，與實際送入提示詞的表示一致；`StoryRequest` 建構時帶入前稿。首稿鍵、procressor／research／flow／plan digest 邏輯未改。 |
| `app/llm/fake.py`、`app/llm/adapter.py` | — | **未修改**。既有 `FakeLLMAdapter` 與 `OpenAICompatibleAdapter` 已把 `request` 交給 prompt builder，故 provider payload 自動帶前稿，無需修改。 |
| `tests/unit/test_story_planning.py` | 新增 5 個測試 | 前稿逐輪正確（A→B，不含全部歷史）、兩種模式 prompt 含完整前稿與理由、首稿 prompt 不變、payload 僅含資料、跨前稿不共用修訂快取。 |
| `tests/unit/test_core_cache.py` | 新增 1 個測試 | `revision_story_key` 在無 digest 時與舊鍵完全相同；不同前稿／不同 attempt 產生不同鍵。 |
| `tests/unit/test_models.py` | 新增 1 個測試 | `previous_draft` 型別驗證、首稿為 `None`、manifest 序列化不含該欄位。 |
| `tests/integration/test_llm_adapter.py` | 新增 2 個測試 | 以本機 HTTP stub 檢查實際 provider payload（system message）含前稿全文與理由；無前稿時不新增區塊。 |

`.venv`、`app/llm/*`、`prompts/*.txt`、provider 設定、TTS／BGM、UI、API 呼叫上限皆未變更。

## B1-2. 本機與計畫的差異（新發現）

| 計畫敘述 | 本機實況 | 處理 |
|---|---|---|
| 預計修改 `app/llm/fake.py`、`app/llm/adapter.py` | 兩者皆把 `StoryRequest` 直接交給 `story_generation_prompt` / `idiom_story_generation_prompt`，因此 prompt 只要讀 `request.previous_draft` 即自動送達 provider 與 fake | 未修改，改以 adapter 整合測試鎖住 payload 行為 |
| 計畫提到 `_resolve_story()` 未帶前稿 | 與本機相符（修訂鍵只有 base／attempt／notes） | 依計畫修正，抽出 `revision_story_key` 保持舊鍵形狀 |
| 計畫假設可直接在 `_resolve_story` 內改鍵 | 本機 `canonical_hash` 已存在且鍵為 dict 形式 | 新增具名函式以避免重複建構邏輯，並讓 legacy 形狀可被單獨測試 |
| 計畫要求 `_phase_ratio_error` 等 B2 項目 | 本機仍保留 20/45/25/10 ±5pp 退件與 2–4 角色限制 | **本批未改**，屬 B2 範圍 |
| 計畫稱 `tests/unit/test_story_generation.py` 需擴充 | 本機該檔已涵蓋長度指引與驗證器契約 | 未改；改在 `test_story_planning.py`／`test_core_cache.py`／`test_models.py`／`test_llm_adapter.py` 擴充 |

## B1-3. 驗收結果

| ID | 條件 | 結果 | 證據 |
|---|---|---|---|
| B1-AC1 | Fake 依序回傳 A、B、C；第 2 輪含 A、第 3 輪含 B、不含更早稿；第 1 輪為 `None` | PASS | `test_revision_rounds_receive_only_the_immediately_previous_draft`（3 次 writing call，`previous_draft` 依序 `None` / A / B） |
| B1-AC2 | 原創與成語 prompt 皆含前稿完整內容與審查意見；成語一般／睡前維持各自模式規則 | PASS | `test_revision_prompt_carries_previous_text_and_reasons_for_both_modes`、`test_revision_request_sends_the_previous_draft_in_the_provider_payload`（實測 system message） |
| B1-AC3 | 同 base／attempt／notes、不同前稿 → 不同鍵；相同前稿穩定；首稿與舊快取契約不破 | PASS | `test_revision_story_key_keeps_legacy_shape_and_adds_previous_digest`、`test_revision_cache_never_reuses_another_previous_draft`（第二次相同前稿為快取命中，writing call 不再增加） |
| B1-AC4 | 兩輪上限、提早 PASS、取消、UNVERIFIED、失敗草稿處理仍正確；呼叫上限不變 | PASS | 既有 `test_revision_loop_is_bounded_at_two_rounds`、`test_revision_loop_feeds_reasons_and_stops_at_pass`、`test_idiom_bedtime_skips_research_and_can_pass`、`test_structure_review_parse_and_call_counts` 全數通過；`max_remote_llm_calls` 斷言（7／8／7）未變 |
| B1-AC5 | 舊 manifest／無前稿呼叫可載入執行；不新增持久化欄位；不記錄前稿或金鑰 | PASS | `test_story_request_previous_draft_is_runtime_only`（manifest JSON 不含 `previous_draft`）、`test_first_draft_prompt_is_unchanged_without_a_previous_draft`、`test_revision_payload_does_not_leak_when_no_previous_draft`；本批未新增任何 logging |

## B1-4. 測試證據

基準（修改前，HEAD a8e8981）：

```text
.\.venv\Scripts\python.exe -m pytest -q tests/unit/test_story_planning.py tests/unit/test_story_generation.py tests/unit/test_models.py tests/unit/test_core_cache.py tests/integration/test_llm_adapter.py
99 passed in 21.73s   (exit 0)
```

修改後（B1 局部，計畫指定清單）：

```text
同上一行指令
108 passed in 21.57s  (exit 0)   # 99 個既有 + 9 個新增 B1 測試
```

修改後（含全部 B1 新測試）：

```text
.\.venv\Scripts\python.exe -m pytest -q tests/unit/test_story_planning.py
24 passed in 3.84s    (exit 0)   # 原 19 + 新增 5
```

模式整合與端到端：

```text
.\.venv\Scripts\python.exe -m pytest -q tests/integration/test_idiom_workflow.py tests/e2e
19 passed in 329.51s  (exit 0)
```

完整離線回歸（`scripts/check.ps1` 等價指令、離線、無真實 API）：

```text
.\.venv\Scripts\python.exe -m pytest -q --basetemp=.pytest-tmp-b1
2 failed, 541 passed, 2 skipped in 483.08s   (exit 1)
```

既有失敗（baseline，非本批引入）：兩個 `tests/unit/test_gui_main_window.py` 測試在**乾淨 HEAD 匯出**上以相同原因失敗或呈現不穩定：

- `test_prompt_gui_separates_story_generation_from_voice_and_uses_saved_edits`：`root.focus_get()` 焦點斷言在無桌面焦點的環境取得 `<tkinter.Tk object .>`。
- `test_generate_clears_editor_and_restores_backup_on_failure_or_cancel`：generation 起跑時 editor 清空／還原的 Tk 事件時序；單獨重跑亦失敗。

另 2 個 skip 為既有 Tk 桌面不可用（`tk.tcl` 缺失）導致，與本批無關。B1 未修改 `app/gui/main_window.py` 或任何 UI 行為。

## B1-5. Git Diff 摘要

```text
 app/core/cache.py                     |  21 +
 app/gui/job_runner.py                 |  20 + 3 -
 app/models.py                         |   6 +
 app/story/validation.py               |  39 +
 tests/integration/test_llm_adapter.py |  40 +
 tests/unit/test_core_cache.py         |  16 + 1 -
 tests/unit/test_models.py             |  21 +
 tests/unit/test_story_planning.py     | 157 + 1 -
 8 files changed, 320 insertions(+), 5 deletions(-)
```

未追蹤：`docs/plans/bedtime-narrative-quality/`（本次計畫與本交接紀錄）。未 stage、未 commit、未 push、未 merge。

## B1-6. 未解決風險

1. 修稿提示詞只傳「上一版完整稿＋當輪審查理由」。若審查員某輪理由過短，模型仍可能只做局部潤飾——此屬 B3（審查／修稿政策）範圍，B1 不處理。
2. `previous_draft_payload` 未限制長度。v3 目標字數下單篇約 3,000–4,000 字，最多 2 輪修稿，尚在既有 7 次呼叫上限內；若 B3 之後再放寬長度，需重新評估 token 成本。
3. 修訂快取鍵加入前稿 digest 後，**舊的已存在「修稿」快取項目不會再被命中**（首稿快取不受影響）。這正是計畫 D12 要求的正確性修正，但會使既有修稿快取成為孤兒（不刪除、不遷移）。
4. 兩個 GUI 測試在乾淨 HEAD 已失敗，無法用它們作為本批回歸訊號；建議 B4 前另案處理或明確標記為環境限制。
5. 真實故事品質（G3 A/B 試聽）尚未執行，需使用者依既有應用程式政策授權後才能進行。

## B1-7. 下一批起點（已由 B2 完成）

B2 — 放寬睡前契約（`planning.py` 睡前必填欄位、`story_v3.txt`／schema、`StoryValidator` 2–4 角色與 `_phase_ratio_error`）、`local_text_reasons()` 的「的」密度不進修稿理由、成語睡前角色與階段契約一致性。B2 不可平行改寫與 B1 相同的 `app/story/validation.py` 提示詞區段，須先確認本批已落地的 `previous_draft_block` 位置。
