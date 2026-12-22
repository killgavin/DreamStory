# 成語典故故事模式實作計畫

> 對應規格：`27-idiom-story-mode.md`  
> 分類：S2  
> Workflow State：Plan DRAFT（依使用者本次整體開發授權執行；本文件不冒充已核准紀錄）

## 1. 技術現況

- 故事生成鏈：`MainWindow._generate_story()` → `JobRunner.generate_draft()` → `_generate_draft_for_job()` → `_resolve_story()` → `LLMGenerationService.generate()` → provider。
- `_resolve_story()` 以 `CrossJobCache.story_key_for_manifest()` 做內容定址；命中時直接反序列化，仍會重跑驗證。
- 編輯稿：`update_draft()` 重新分段並以 `StoryValidator` 驗證，再 `save_edited_draft()`（清空輸出與失效發音覆寫）。
- manifest 讀寫集中在 `app/core/manifest.py`，欄位缺省由 `JobManifest.from_dict()` 補齊。
- 提示詞由 `app/story/prompts.py::load_prompt()` 白名單載入；打包由 `scripts/build.ps1` 與 `DreamStory.spec` 的 `prompts` 資料夾處理。

## 2. 實作方案

1. **契約（`app/models.py`）**
   - `StoryKind`、`ResearchVerificationStatus`、`ReviewStatus`。
   - `ResearchSource`（title／locator／publisher／retrieved_via）。
   - `IdiomResearch`：必要文字欄位 + 來源／人物／史實／未確認清單；`VERIFIED` 且無來源直接 `ContractError`。
   - `StoryboardShot`／`Storyboard`：連續順序、必要欄位、story hash 格式。
   - `JobRequest.story_kind`（idiom 僅允許 PROMPT/GENERATE）；`StoryRequest.story_kind`／`research`。
   - `JobManifest` 新增 `research`、`storyboard`、`review_status`、`review_reasons`；`from_dict` 全部採 `.get()` 保持舊檔可讀；storyboard 與目前故事 hash 不符即拒絕。
2. **研究層（`app/story/idiom_research.py`）**
   - `ResearchSourceProvider` 介面 + `StaticSourceProvider` 離線實作；來源只能由此取得。
   - `IdiomResearchService`：有 provider 時呼叫 `research()` 或 `complete_json()`；無 provider 時回傳明確 UNVERIFIED 佔位，不捏造事實。
   - `parse_idiom_research()` 白名單欄位、忽略模型自帶 `sources`、以 `decide_verification_status()` 由程式判定狀態；成語不符回 `IDIOM_RESEARCH_MISMATCH`。
3. **創作與審查（`app/story/validation.py` + prompts）**
   - `idiom_json_schema()`：`phase` 選填、`characters` 可為空且上限 12、段數下限 1。
   - `IdiomStoryValidator`：共用語言／簡體／台灣用語／不當字詞檢查 + 朗讀純度（網址、分鏡、括號標籤）+ 成語與已查證人物比對；`review()` 回傳 PASS／NEEDS_REVISION／UNVERIFIED。
   - `idiom_story_generation_prompt()`：沿用 `story_generation_char_targets()`（180 cpm、rate、±15%），附研究證據區塊與「史實優先於字數」規則。
   - `prompts/idiom_story_v1.txt`、`idiom_review_v1.txt`、`idiom_research_v1.txt` 併入 `load_prompt()` 白名單與打包清單。
4. **快取（`app/core/cache.py`）**
   - 只對 `StoryKind.IDIOM` 加入 `story_kind` 與 `research_digest`；原創鍵保持位元級不變，既有快取仍可命中。
5. **持久化（`app/core/pipeline.py`）**
   - `save_research()`、`save_storyboard()`（驗證版本綁定）、`save_review()`。
   - `save_generated_story()` 與 `save_edited_draft()` 清除分鏡與審查狀態，避免混用版本。
6. **流程（`app/gui/job_runner.py`）**
   - `generate_draft(..., research=None)`：idiom 工作先 `_research_idiom_job()` 存研究，再生成故事，再 `_review_idiom_story()` 存審查狀態，最後 `DRAFT_READY`。
   - `_resolve_story()` 依 `story_kind` 選 `IdiomStoryValidator`／`StoryValidator`，並在 cache key 傳入 `research_digest`。
   - `update_draft()` 對 idiom 使用寬鬆驗證（編輯後無 phase）。
   - `generate_storyboard()`／`get_storyboard()`／`export_storyboard_markdown()`。
7. **分鏡（`app/story/storyboard.py`）**
   - 決定性切鏡（句界優先、字元不遺漏）、人物只取自 metadata 且需在文中出現、關鍵字音效、250 cpm 估算時間、Markdown 匯出。
8. **UI（`app/gui/main_window.py`）**
   - 故事類型下拉、成語標籤、分鏡與審查狀態列、產生／匯出分鏡按鈕、歷史類型欄位與還原。
9. **LLM adapter**
   - 新增 `complete_json()` 與 `research()`；`generate()` 依 `story_kind` 選驗證器。遠端請求仍受既有逐次授權與 NT$0 檢查。

## 3. 變更範圍

| 檔案 | 變更 |
|---|---|
| `app/models.py` | 新契約與 manifest 欄位 |
| `app/story/idiom_research.py`（新） | 來源注入介面、研究服務、狀態判定 |
| `app/story/storyboard.py`（新） | 分鏡生成／驗證／匯出 |
| `app/story/validation.py` | idiom schema、validator、prompt |
| `app/story/prompts.py` | 提示詞白名單 |
| `app/core/cache.py` | idiom 快取識別 |
| `app/core/pipeline.py` | research／storyboard／review 保存與失效 |
| `app/gui/job_runner.py` | 成語生成／審查／分鏡流程 |
| `app/gui/main_window.py` | 類型選擇、狀態顯示、分鏡操作、歷史還原 |
| `app/llm/adapter.py`、`app/llm/fake.py` | 通用 JSON 完成、研究介面、離線 fixture |
| `prompts/idiom_*_v1.txt`（新） | 版本化提示詞 |
| `scripts/build.ps1`、`DreamStory.spec` | 打包資源清單 |
| `tests/**`（新／追加） | 契約、研究、驗證、快取、流程、GUI、E2E |
| `specs/27`、`specs/28`、`README.md`、`CHANGELOG.md` | 文件同步 |

## 4. 範圍界線

- 不改 Azure Speech adapter、FFmpeg 後製、音訊驗證門檻、發音 overlay 機制。
- 不改原創提示詞內容與四階段驗證。
- 不新增資料庫、搜尋引擎、佇列或多代理框架。
- 不自動產生圖像／影片，不自動發布。
- 不呼叫真實 API 進行驗證。

## 5. 相容性風險與對策

| 風險 | 對策 |
|---|---|
| 舊 manifest 因新必填欄位無法讀取 | 所有新欄位皆為選填並以 `.get()` 讀取；缺 `story_kind` → ORIGINAL。 |
| 原創故事快取被無意失效 | idiom 欄位只在 `StoryKind.IDIOM` 時加入；有專測試比對原創鍵。 |
| 成語故事被睡前節奏規則拒絕 | idiom 使用獨立 schema／validator；`validate_generated_phases()` 不再套用。 |
| 編輯稿破壞分鏡一致性 | 編輯即清除 storyboard／review；`get_storyboard()` 再驗 hash。 |
| 模型自證來源 | payload `sources` 一律忽略；VERIFIED 需 provider 來源。 |
| 非朗讀內容進入 TTS | validator 拒絕網址／分鏡／括號標籤；TTS 仍只讀 segment.text。 |

## 6. 測試計畫

- 單元：`test_idiom_research.py`、`test_storyboard.py`、`test_idiom_validation.py`、既有 `test_models.py`／`test_core_cache.py` 追加。
- 整合：`tests/integration/test_idiom_workflow.py`（草稿、研究保存、審查、快取隔離、編輯失效、分鏡匯出、原創回歸）。
- E2E：`tests/e2e/test_idiom_offline_workflow.py`（Mock TTS 全流程）。
- GUI：`tests/unit/test_gui_idiom_mode.py` 與既有 `test_gui_main_window.py`。
- 全套：`.venv\Scripts\python.exe -m pytest -q`。

## 7. 回復策略

還原 `app/models.py`、新模組、prompt 檔與 GUI 差異即可回到原有行為；新增 manifest 欄位為選填，不需要資料遷移。舊快取不需清除。

## 8. 核准狀態

本次實作依使用者 2026-11-22 的整體開發授權進行，屬「允許本機實作與離線測試」範圍。文件狀態維持 DRAFT，未標記 APPROVED；真實 LLM／Azure 呼叫、commit、push、merge、release 仍不在授權內。

## 9. 實作決策紀錄

| 決策 | 理由 |
|---|---|
| 成語審查採決定性判定加上限 2 輪的自動修正迴圈 | 規格要求「最多兩輪自動修正」且不得無限重生成；`NEEDS_REVISION` 的問題會回饋到下一輪提示詞，達上限後保留草稿與完整問題清單。不額外呼叫付費 LLM，符合 NT$0 政策與逐次授權。 |
| 來源取得與模型判斷完全分離 | 避免模型自證；`sources` 只接受 `ResearchSourceProvider` 回傳值。 |
| 分鏡採決定性規則而非 LLM | 分鏡必須與故事文字逐字對應且可重現，規則式切鏡可保證字元不遺漏、版本可比對，且不增加費用。 |
| 分鏡與審查狀態在編輯後直接清除 | 避免舊分鏡被當成最新版本，也避免沿用舊版本審查結果。 |

