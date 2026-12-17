# 睡前敘事品質 Phase 1：驗收紀錄（2026-12-17）

> 範圍：規格 35（B1–B3 累計成果）。全程使用 Fake LLM、Mock TTS、Stub 與本機 ffmpeg／ffprobe。
> **未呼叫任何真實 DreamStory LLM 或 Azure Speech 服務，未產生任何費用。**
> 2026-12-17 使用者已實際聆聽新版並確認品質符合期待，Phase 1 以實聽驗收結案。
> 正式的新舊三題 A/B 對照**未執行**，如實標示 NOT RUN；本文件不宣稱已完成 A/B。

## 1. 版本基準

| 項目 | 值 |
|---|---|
| 基準（舊版 A） | `a8e89817357a70581fd37f05113bd8568c8ec546`（`a8e8981`，`main`） |
| 新版（B） | 同 HEAD 加上 B1–B3 工作樹修改（未 commit） |
| 分支 | `main`（`origin/main` 同步，無 ahead/behind） |
| 流程版本（B） | `GENERATION_FLOW_VERSION = plan-review-v5`、`IDIOM_BEDTIME_PROMPT_VERSION = idiom-bedtime-v2` |
| 流程版本（A） | `plan-review-v4`、`idiom-bedtime-v1` |
| `prompt_version` | 兩版皆 `v3`（pacing 語意未變） |

## 2. 累計修改範圍（19 檔，+1241／−167）

| 檔案 | 批次 | 內容 |
|---|---|---|
| `app/models.py` | B1・B2 | `StoryRequest.previous_draft`（執行期）；位置欄位上限 `(0, 1.0]`＋`isfinite` |
| `app/story/validation.py` | B1・B2 | 前稿 payload／block；移除 2–4 角色與 `_phase_ratio_error`；schema 放寬 |
| `app/story/planning.py` | B2・B3 | 睡前必填縮減；文字診斷拆分；成語寓意位置；`plan-review-v5` |
| `app/core/cache.py` | B1 | `revision_story_key()` |
| `app/gui/job_runner.py` | B1・B2 | 逐輪前稿傳遞與修訂鍵；統計不進修稿理由 |
| `app/llm/fake.py` | B3 | 成語睡前 fixture 寓意移至 winding_down |
| `app/story/prompts.py` | B3 | `idiom-bedtime-v2` |
| `prompts/*`（5 檔） | B2・B3 | 正向創作指引、編輯式審查、寓意位置、比例指引 |
| `specs/32`、`specs/33`、`specs/08`、`specs/35` | B2–B4 | 規格同步 |
| `tests/*`（6 檔） | B1–B3 | 新增／更新回歸 |

**範圍確認**：`app/tts`、`app/audio`、`app/config`、`app/gui/main_window.py`、`app/gui/settings_dialog.py`、`app/llm/adapter.py` 皆 **0 變更**（`git diff --stat` 為空）。Phase 2／3 未實作。

## 3. Technical Validation

### 3.1 完整離線回歸

| 執行 | 命令 | 結果 |
|---|---|---|
| 基準（乾淨 HEAD 匯出） | `pytest -q --basetemp=<isolated>` | `534 passed, 2 failed` |
| 新版（目前工作樹） | `pytest -q --basetemp=.pytest-tmp-b4` | `567 passed, 2 failed` |
| 淨變化 | — | **+33 個通過測試，失敗集合完全相同** |

2 個失敗在兩版皆相同，屬既有環境／時序問題：

- `tests/unit/test_gui_main_window.py::test_prompt_gui_separates_story_generation_from_voice_and_uses_saved_edits`
  — `root.focus_get()` 在無桌面焦點環境取得 `<tkinter.Tk object .>`。
- `tests/unit/test_gui_main_window.py::test_generate_clears_editor_and_restores_backup_on_failure_or_cancel`
  — generation 起跑時 editor 清空／還原的 Tk 事件時序。

兩者皆在乾淨 HEAD 重現，**非本次引入**，依指示不納入修正範圍。

### 3.2 分層結果

| 命令 | 結果 |
|---|---|
| `pytest -q tests/unit/test_story_planning.py tests/unit/test_story_generation.py tests/unit/test_idiom_validation.py tests/unit/test_core_cache.py tests/integration/test_llm_adapter.py` | `136 passed` |
| 上述 ＋ `tests/integration/test_idiom_workflow.py` | `145 passed` |
| `pytest -q tests/e2e` | `10 passed` |
| `pytest -q tests/e2e tests/integration`（B2 時點） | `84 passed, 1 skipped` |
| `python -m app --self-check` | `SELF_CHECK_OK`（prompt 白名單 14 檔全數載入） |

### 3.3 契約與快取證據

| 檢查 | 結果 |
|---|---|
| v5 與 v4 生成鍵不同 | `True`（`41a3eaa8…` vs `c1b94df4…`） |
| 無 flow／plan 識別時與舊鍵逐位元相同 | `True` |
| 磁碟 prompt 檔 == 白名單 | `14 == 14` |
| `DreamStory.spec` 含 `('prompts','prompts')` | 是（整包目錄） |
| 寫入 v4 舊稿後以 v5 解析 | 重新生成，未命中舊稿 |
| 舊 plan 重試 | `plan_calls == 0`，原 `peak_position=0.9` 原樣保留 |
| 修訂鍵含前稿摘要 | `revision_story_key` 測試：不同前稿 → 不同鍵；同前稿 → 穩定命中 |
| 審查 JSON 合約 | 未變；無 SUGGESTION |
| 邏輯呼叫上限 | 原創 7、成語睡前 7、成語一般 8（未變） |
| 有效 prompt 內舊硬句 | `20/45/25/10`、`2–4 位角色`、`不得晚於 0.70/0.75`、`每百字控制在約 3`、`再進小問題` 皆 0 命中 |

### 3.4 未驗證的技術項目

| 項目 | 狀態 | 原因 |
|---|---|---|
| 真實 Azure Speech TTS | NOT VALIDATED | 未授權、未呼叫 |
| Windows GUI 實際操作 | PARTIAL | 2 個 Tk 測試受環境限制；其餘 21 個 GUI 測試通過 |
| PyInstaller 打包發行 | NOT VALIDATED | 未執行打包 |
| 真實 LLM provider 相容性 | NOT VALIDATED | 未呼叫；僅以本機 HTTP stub 驗證 payload 形狀 |

## 4. Narrative Validation

**狀態：PASS（使用者實聽驗收）**

2026-12-17，使用者實際聆聽 B1–B4 完成後的新版故事，確認敘事品質符合期待，不需要再進行敘事品質修改。

這項判定是**主觀品質驗收**，由實際聽眾做出，不是自動化測試的推論。離線測試另證明：

- 兩條寫作路徑的實際組裝 prompt 含正向創作、故事專屬性、朗讀與降落原則。
- 成語睡前在 planner／writer／reviewer／guardrail／formatter 五處一致指向 winding_down 寓意、ending 安頓。
- 修稿會收到上一版完整稿；統計數字不啟動修稿；審查理由會啟動修稿。
- 版本與快取識別正確。

範圍限制：使用者驗收的是**新版（B）本身**。新舊對照的三題 A/B 程序**未執行**（見第 5 節），因此本節不宣稱「B 優於 A」，只宣稱 B 符合使用者期待。

## 5. Listening Validation

**狀態：PASS（使用者實聽驗收）**

使用者已實際聆聽新版故事並確認品質符合期待。

未執行的部分：正式的 A/B 盲測（打亂命名、逐題五問對照、逐字稿與試聽交叉比對）未進行。因此：

- 「新版可接受」= 已驗證。
- 「新版相對舊版改善幅度的量化或對照結論」= NOT VALIDATED。

未試聽任何 A 版（`a8e8981`）稿件；未以同一 TTS 條件做新舊對照試聽。助眠效果不在驗收範圍（非臨床研究）。

## 6. 真實 A/B 執行狀態

**狀態：NOT RUN（Phase 1 已以使用者實聽驗收結案，A/B 對照未執行）**

使用者已實際聆聽新版故事並確認品質符合期待，因此不需要再跑新舊對照程序。以下資訊保留作為日後若要做正式對照時的參考：

- 6 篇全新睡前工作的最大邏輯呼叫為 42 次（每篇最多 7 次）；提早 PASS 或已有可比基準稿會更少。
- 執行前須核實：LLMShare 額度、每篇 NT$0 新增費用、Azure F0 剩餘額度。
- 額度不足、費用未知或未取得授權 → 立即停止，不呼叫。
- 若日後執行，操作步驟與記錄表見 `docs/validation/2026-12-17-bedtime-narrative-ab.md`。

**不得**將本節的 NOT RUN 解讀為品質未通過；品質已由使用者實聽確認，只是未做 A/B 對照。

## 7. 實際成本與授權

| 項目 | 狀態 |
|---|---|
| 真實 DreamStory LLM 呼叫 | 0 次 |
| 真實 Azure Speech 呼叫 | 0 次 |
| 應用程式新增費用 | NT$0 |
| 使用者授權 | 尚未針對 A/B 授權 |
| Coding Agent token 用量 | 未取得 |

## 8. 已知問題（非本批引入）

1. 兩個 GUI 測試在無桌面焦點環境失敗（乾淨 HEAD 亦失敗）。
2. `_without_refrain()` 採完全字串比對，模型若以標點變體書寫安頓句仍會計入密度；已決定不加入模糊比對。
3. 位置欄位允許到 `1.0`，資料合法但無收尾空間；僅由提示詞與語意審查引導。
4. `review_v1.txt`、`idiom_review_v1.txt` 仍含舊 `2–4 位角色` 字樣；兩者不在正常生成流程生效（僅 `self_check()` 載入）。若未來接回 semantic reviewer 需同步修正。
5. `story_v3.txt` 與 `story_writing_v1.txt` 的「世界／感官」指引刻意重疊；若實稿出現前段過度鋪陳，應收斂其中一份而非新增規則。

## 9. Phase 2／3

維持 NO-GO。未新增欄位、模板 enum、品質分數、SSML、語速曲線、固定晚安語或 BGM 變更。
