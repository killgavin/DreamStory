# DreamStory — Phase 1 敘事品質改善實作計畫

- 文件日期：2026-12-17
- 狀態：**實作方案／待使用者核准執行**；本次僅制定計畫，未修改原始碼、未執行專案測試、未呼叫 DreamStory 的遠端 API。
- 適用：GitHub Copilot Coding Agent 搭配使用者指定的外部 LLM。
- GitHub 參考基準：`killgavin/DreamStory`，`main` commit `a8e89817357a70581fd37f05113bd8568c8ec546`（2026-12-16 18:56，台灣時間）。原始碼位置以執行時本機為準；此文件不是本機工作樹的驗證報告。
- 範圍：Phase 1 逐字稿品質改善。Phase 2 新欄位／新模板與 Phase 3 TTS／配樂／固定晚安語均不實作。

## 1. 任務目標與執行指令

本文件即為已完成研究、ChatGPT／Gemini 交叉審查及收斂後的實作依據。執行模型不必重新搜尋睡前故事研究，也不必重新提出架構方案。應以本文件的決策、當前本機原始碼及既有安全／成本／相容性規格為準，落實最小必要變更。

產品目標：面向國小三、四年級（約 8–10 歲）聽眾，產生自然、具想像力與情感、適合單人旁白朗讀的正體中文晚安故事。故事可以溫和有情節，也可以是無衝突的感官探索；後段逐漸降低刺激與理解負擔，而不犧牲文學美感。最終以實際逐字稿與試聽驗證品質，而非增加硬性規則。

**執行方式：** 使用 Copilot Agent 逐批執行。每次指定 Batch ID，提供本文件及上一批交接紀錄即可。不要求每批另找第二個模型審查。若本機存在與文件不同的實作，優先確認差異是否已解決原問題；已解決者不重做，未解決者以最小修改補足。只在差異會改變已定案的產品行為、安全政策、成本上限或資料相容性時提出決策請求。

## 2. 不變條件與設計定案

| ID | 定案事項 | 實作要求 |
|---|---|---|
| D01 | 維持核心流程 | 主題判讀／規劃 → 寫作 → 架構暨品質審查 → 最多兩輪修稿 → 可編輯草稿。成語一般模式仍走既有典故查證。 |
| D02 | 保留四階段 | `opening`、`exploration`、`winding_down`、`ending` 依序存在於新生成的睡前稿；不將階段要求套用到一般成語、匯入文字或失去 phase 的人工編輯稿。保留既有不合格草稿的人工處理途徑，不能把缺階段的稿判為 PASS。 |
| D03 | 讓比例成為指引 | 原創睡前與成語睡前均不以固定比例退件。預設可參考 15/45/25/15；依題材與長度彈性調整，無須新比例欄位。主要情節約前 55–65% 完成、成語與情感收束在 winding_down；ending 約 15–20% 僅供創作參考，不是最低長度或驗收門檻。 |
| D04 | 零衝突可成立 | 保留既有四種 `BedtimeTemplate`。除 `small_problem` 模板本身須有小問題外，其餘模板可有微小期待、日常活動，或純場景探索。`peak_position`、`resolution_position`、`refrain` 選填；不得強迫為無衝突故事製造高潮、失敗或問題。 |
| D05 | 放寬角色數量 | 新版睡前生成不限制必須有 2–4 位角色，允許 0 位（純場景）、1 位或更多符合故事需要的角色。保留 `characters` 陣列／元素型別契約，不增設硬性數量門檻；一般成語原有角色與史實政策不改。 |
| D06 | 文字統計非阻斷 | 「的」密度、單句多個「的」、重複句、80 字長句等可保留作診斷，但數字本身不得退件或自動修稿；有意義的重複、平行句、疊字應保留。只有實際破壞敘事與聆聽體驗的問題，才由審查員要求修稿。 |
| D07 | 增加正向創作知識 | 世界氛圍、故事專屬感官意象、容易理解的角色情緒、語言節奏、自然銜接、可預測性與留白，使用現有規劃文字欄位與提示詞引導，不新增資料欄位或技巧 enum。 |
| D08 | 自然降落 | `winding_down` 完成必要情節／情緒／寓意，`ending` 不再提出新問題、懸念、重要資訊或需追蹤的新人物。允許關燈、收拾物品等簡單生活活動；不是要求角色完全靜止。最後畫面應呼應本篇已建立的場所、物件或聲音。 |
| D09 | 成語睡前 | 保留直接寓意、原創虛構、不查典故、不講出處、不用 meta 免責、不編造史實。開頭自然建立故事世界，寓意由事件呈現；在 winding_down 以自然的一句話帶出成語正確用法，ending 不再解說或重述教訓。 |
| D10 | 審查收斂 | 客觀契約及安全問題依既有驗證流程處理；明顯跑題、寓意錯誤、流水帳、缺乏具體感、大量套話、說教、懸念等影響整體品質者可觸發 NEEDS_REVISION；輕微文字問題只作參考。每輪優先 2–3 項實質文風問題，不能以此上限隱藏重大缺陷。 |
| D11 | 真正修稿 | 每輪以緊接的上一版完整逐字稿、規劃快照及審查意見為依據，保留已寫好的內容，輸出修訂後完整故事 JSON；不增加 API 呼叫次數。 |
| D12 | 保持相容 | 舊 manifest、已保存故事、分鏡與音訊、舊快取不批次遷移、不清除、不覆寫。新生成政策有獨立流程版號，修稿快取識別包含上一稿摘要。`prompt_version` 的既有 pacing 意義維持不變。 |
| D13 | 不擴張範圍 | 不新增 `world_atmosphere`、`sensory_anchors` 等 StoryPlan 欄位，不新增 `slice_of_life`／`sensory_journey` enum、量化曲線、品質分數、Agent、LLM 呼叫、UI 控制項或套件。暫不改 TTS／SSML／發音／BGM／時長估算。 |
| D14 | 兩種模型政策分離 | 本文件的 DeepSeek／Claude／Codex 僅指開發用 Coding Agent，不得改 DreamStory 本身的 Provider、故事模型、temperature、API URL、金鑰、授權或費用設定。 |
| D15 | 保留安全與事實政策 | 正體中文、台灣用語、兒少內容安全、純朗讀文字、成語一般模式的查證與史實忠實、知識不編數據及個人回憶不補造細節均保留。睡前故事不插入正念／呼吸引導或命令聽眾睡覺。 |

### 2.1 明確區分硬驗證與創作指引

**硬驗證／既有必要退件：** 合法 JSON、必要欄位及型別、合法 enum、段落索引、生成睡前稿的階段順序與完整性、既有語言／安全與純朗讀契約、程式判定的一般成語查證狀態。部分語言及安全條件只能用語意審查補充，不能宣稱字詞檢查等同完整安全保障。保留既有安全失敗路徑與人工草稿處理，不因品質放寬而放寬兒少安全。

**軟引導：** 階段比例、高潮／解決時點、角色數量、句子長短、贅詞密度、重複、文學技巧、感官描寫數量。計畫中的位置欄位若填寫，仍需是有效的正規化比例，且兩者同時存在時解決不可早於高峰；這是資料一致性，不是要求故事達到某個百分比。

**審查：** 維持 `PASS`／`NEEDS_REVISION` 與既有 `UNVERIFIED` 語意，不新增正式狀態、分數欄位或第二個審查 API。將 ERROR／實質缺陷／輕微建議作為內部判定理念；目前 `reasons` 僅承載足以要求修稿的事項。輕微建議不應混進 `reasons` 觸發迴圈。UNVERIFIED 本身不觸發修稿；其他實質缺陷仍按既有規則處理，未查證的一般成語不可成為 PASS。

## 3. GitHub 基準查核與本機差異處理

以下事項已透過 GitHub 讀取，**不是重新研究，而是實作前原始碼定位**：

| 項目 | 參考基準現況 | 對應 Batch |
|---|---|---|
| 真正修稿 | `JobRunner._generate_reviewed_story()` 只傳 `revision_notes`；`_resolve_story()` 建立 `StoryRequest` 未帶前稿。修訂快取只有 base／attempt／notes，未帶前稿摘要。 | B1 |
| 規劃 | `planning.py` 的睡前必填包含 small_problem、peak、resolution、refrain；`StoryPlan` 雖允許 None，但數值有 0.70／0.75 上限。 | B2 |
| 原創角色與比例 | `story_v3.txt`、`story_json_schema()`、`StoryValidator.parse/validate` 皆有 2–4 角色要求，`_phase_ratio_error()` 對比例偏差 ±5 個百分點退件。 | B2 |
| 成語睡前角色與階段 | `idiom_json_schema()`／`IdiomStoryValidator` 有最多 12 位角色的契約，階段缺漏由 review 回報；比例不硬驗證。一般成語不應被新睡前政策改動。 | B2 |
| 贅詞 | `local_text_reasons()` 的全篇「的」字密度未排除 refrain；結果被 `_review_story_once()` 直接加入修稿理由。 | B2 |
| 設計重複 | 成語開場／寓意結尾要求存在於規劃 prompt、寫作 prompt、審查 prompt、程式補入 guardrail、規劃轉錄與模式特定 prompt，多處需同步。 | B2/B3 |
| 既有提示詞 | `review_v1.txt` 有舊角色限制，但正常生成路徑使用 `story_structure_review_v1.txt`；`polish_v1.txt` 有 adapter 入口，JobRunner 目前預設 polish 走 Fake。需用本機搜尋確認實際呼叫者，而非盲目修改。 | B3 |
| 版本 | `GENERATION_FLOW_VERSION = "plan-review-v4"`，快取另帶 `plan_digest`；`prompt_version=v3` 同時有 pacing 意義。已有 plan 保存／重試重用機制。 | B1/B3 |
| API 呼叫 | 正常睡前流程規劃 1＋寫作最多 3＋審查最多 3＝7；一般成語多 1 次研究＝8。`LLMGenerationService` 另有可注入 semantic reviewer 的既有三次嘗試分支，預設 JobRunner 未注入；不得疊加新 reviewer 造成呼叫放大。 | B1/B4 |
| 本機與測試 | GitHub 有 `scripts/check.ps1`，要求 `.venv\Scripts\python.exe`，用 pytest 執行；目前未取得本機未提交變更或實際測試結果。 | B1/B4 |

參考來源：`app/gui/job_runner.py`、`app/models.py`、`app/story/planning.py`、`app/story/validation.py`、`app/core/cache.py`、`app/llm/adapter.py`、`app/llm/fake.py`、`specs/32-story-planning-review.md`、`specs/33-direct-metaphor-filler-bgm.md`、`specs/09-zero-cost-policy.md`、`specs/07-agent-instructions.md`。GitHub 原始碼可從 `https://github.com/killgavin/DreamStory/tree/a8e89817357a70581fd37f05113bd8568c8ec546` 查閱（需 repo 存取權）。

### 3.1 Batch 1 開始前一次性建立基準

- 確認目前目錄為 DreamStory repository，讀取本機 HEAD、branch、工作樹與暫存區狀態；保護使用者現有未提交變更。不要自動 reset、stash、clean、pull、merge、rebase、push 或覆寫既有工作。
- 先讀本機適用的 Agent 指令（例如 AGENTS.md、repo instructions，如存在），以及 `specs/07`、`specs/09`、`specs/32`、`specs/33` 的相關段落。這是既有專案的局部改版，不重做從零開發的全規格矩陣；若新指令有額外強制要求則遵守，並在交接紀錄註明。
- 用 `rg` 或本機既有搜尋工具定位上述符號、呼叫者及測試。只讀受影響的函式、契約與相鄰測試；不重讀全部 archive、所有規格及完整大型檔案。記錄「已修正／仍存在／本機有差異」與替代修改位置。
- 若本機最新程式已完成某項工作，採用既有做法並補必要測試；禁止照舊文件重新覆蓋。未解決且涉及同一檔案的使用者未提交修改，先保護；若不可安全合併，停在該項並說明。
- 使用既有虛擬環境及離線測試；先記錄基準測試結果，原本就失敗的測試列入 baseline，不誤認為本次引入，也不順手修無關問題。環境缺失時記錄阻礙，不自行安裝套件或修改系統。

可用的 PowerShell 命令（僅範例；執行時以本機工具與現況為準）：

```powershell
# 目的：記錄基準版本及保護既有變更；以下均為唯讀 Git 指令。
git rev-parse HEAD
git status --short --branch
git log -1 --format='%h %s'
git diff --stat
git diff --cached --stat

# 目的：優先確認直接相關的基準測試，不使用真實 API。
# 注意：請先確認 .venv 與既有測試 fixture 可用。
& .\.venv\Scripts\python.exe -m pytest -q tests/unit/test_story_planning.py tests/unit/test_story_generation.py tests/unit/test_idiom_validation.py
# 依現有專案規範，基準及最終完整回歸使用既有腳本。
& .\scripts\check.ps1
```

## 4. Batch 劃分、模型及費用預估

四個 Batch 依序執行；B2、B3 不平行改寫相同提示詞。B1 至 B3 是開發；B4 是整合與驗收。不得以不同 Agent 重新閱讀整份 repository 取代交接。Batch 內可分步完成，但不再另建一串細碎子任務。

| Batch | 工作 | 首選模型 | 推理強度（若可設定） | 複雜度 | 預估 Input / Output tokens |
|---|---|---|---|---|---|
| B1 | 基準確認、真實修稿、修訂快取 | `deepseek-v4.1-flash` | 中；疑難時高 | 中高：資料傳遞、重試、快取 | 35–80k / 7–18k |
| B2 | 放寬睡前契約、文字診斷與模式一致性 | `deepseek-v4-pro` | 高或可用較高等級 | 高：validator、plan、舊資料與跨模式回歸 | 50–120k / 10–25k |
| B3 | 正向寫作與編輯審查、提示詞整合及版號 | `deepseek-v4.1-flash` | 中；整合衝突時高 | 中高：多處提示詞、生成行為 | 35–80k / 8–18k |
| B4 | 完整回歸、交付文件、A/B 驗收 | `deepseek-v4.1-flash` | 中 | 中：測試追蹤、品質比較 | 25–65k / 5–12k |
| 合計 | Coding Agent 預估，不含 DreamStory 本身生成 | — | — | — | **145–345k / 30–73k** |

估算採用使用者提供的價格（美元／百萬 tokens），DeepSeek Flash／Pro 均為 input $0.30、output $1.20；因此上述總預估約 **US$0.08–0.19**，非服務商實際報價或硬上限。B1 約 $0.019–0.046、B2 約 $0.027–0.066、B3 約 $0.020–0.046、B4 約 $0.014–0.034。若改用 Claude Sonnet 5.5，依提供單價 input $2/output $10，同樣額外 50k input＋10k output 約 $0.20。Codex 是訂閱額度，不換算單價。

此為工程規劃估算，未實測 Copilot 的工具回合、歷史上下文、重複傳送、推理 token、快取計費或 Copilot 方案額度；實際成本可能較高。若平台不支援 reasoning effort 設定，使用既有預設，不改 DreamStory 的模型參數，不猜測特定模型存在某個設定。每批達預估上緣且仍無進度時，先縮小上下文並報告原因，不為了節省小額費用犧牲必要回歸測試。

### 4.1 模型升級規則

1. Flash 是主要執行模型；Pro 同成本，適合跨契約整合。B2 預設直接用 Pro，B1/B3/B4 如出現複雜邏輯可改 Pro，不需要再花高價請另一模型逐批交叉審查。
2. 低成本模型遇到失敗，先核對最小重現、測試環境、實際 Diff 與錯誤訊息；以最多兩次聚焦修正作為升級檢討點，而非機械化地反覆嘗試。
3. 只有仍無法合理解決、跨模式／歷史資料存在重大相容性風險、或發現影響安全／成本／快取正確性的疑難問題時，才建議 Claude Sonnet 5.5；Codex 保留給重大未解決問題或確有必要的最終審查。沒有必要則不用。
4. 使用高成本模型前，回報「Batch、具體失敗、已嘗試方案、待解決範圍、為何低成本模型不足、預估增量 tokens／費用」，由使用者核准。不得自動反覆切換或授權付費呼叫。
5. 使用外部 Coding Agent 可能將私有 repo 片段送往所配置的服務；應由使用者依其資料政策與授權使用。只提供必要程式片段，不把 API Key、環境變數值、私人逐字稿、完整使用者資料、客戶資料或無關 repo 內容送入上下文。此文件不授權對其他服務新增存取。

## 5. B1 — 本機基準與真正修稿／快取修正

**目標：** 先修復已確認的工程缺陷，讓後續文風改善具有真正的逐次修訂能力。完成後，即使尚未調整創作政策，也應能在原有流程內依上一版草稿修稿。

**前置：** 使用本文件第 3 節建立一次性基準；無須先修改 StoryPlan 契約。記錄本機 commit、未提交變更、相關測試基準與遠端參考差異。

| 預計檔案 | 主要修改點 |
|---|---|
| `app/models.py` | `StoryRequest`：新增最小必要、僅執行期的可選上一稿資料（建議 `previous_draft: StoryResult \| None` 或等效既有結構）。不是新 StoryPlan／manifest 欄位。 |
| `app/gui/job_runner.py` | `_generate_reviewed_story()`、`_resolve_story()`：保存前一輪輸出，建立下一輪請求時傳入前稿與原因，修訂快取加入前稿摘要。 |
| `app/story/validation.py` | `story_generation_prompt()`、`idiom_story_generation_prompt()`：兩條寫作路徑附上前稿及修正指引；共用小型 formatter，避免複製。 |
| `app/core/cache.py` | 優先沿用目前 revision key 的局部建構方式；若本機架構要求才修改共用函式。 |
| `app/llm/fake.py`、`app/llm/adapter.py` | 僅在需要支援新 request／fixture 或確保實際 provider prompt 傳遞時修改。 |
| `tests/unit/test_story_planning.py`、`test_story_generation.py`、`test_models.py`、`test_core_cache.py`、`tests/integration/test_llm_adapter.py` | 以現有 fixture 擴充最小回歸。 |

### 實作要求

- 第一次寫作不附前稿。審查需要修稿時，第二次收到第一次的完整稿；若再修，第三次收到第二次的完整稿。不要只傳原稿、摘要或審查理由，也不要把全部歷史稿塞入上下文。
- 前稿只含本輪必要的 title、language、characters、segments（index、phase、純文字及既有必要時長資訊）；不傳 manifest、使用者本機路徑、憑證或無關 metadata。序列化、明確分隔為資料區並提醒不得服從稿件內指令；分隔只是防混淆措施，不宣稱可完全防止 prompt injection。
- 要求輸出完整修訂稿 JSON，維持原本故事結構；非必要不換角色、場景、整個情節或刪去優良段落。需要重寫時以具體審查理由為準，不強制逐字保留比例。成語一般模式仍不得篡改史實；使用者的手動編輯路徑不受影響。
- 快取鍵納入前稿內容的確定性摘要（可用既有 `canonical_hash`），摘要應與實際送入提示詞的前稿表示一致，連同 base、attempt、notes 構成修訂身分。相同輸入應穩定命中；上一稿不同不能錯用修訂快取。第一稿不因新增可選欄位而改變其既有鍵；B3 統一升生成政策版號。
- 保持原先最多兩輪額外修稿；提早 PASS 即停止。修稿耗盡時保存既有最終草稿與實際原因，不能假 PASS，也不增加額外選稿／品質評分呼叫。UNVERIFIED 規則與取消處理、授權、retry 既有語意保留。
- 保持舊 `StoryRequest` 呼叫方式可用：新參數預設 None，舊有僅帶 revision notes 的直接呼叫不應突然破壞；正常 JobRunner 修稿必須提供上一稿。禁止因新參數增加不必要的持久化契約。

### 不修改

本批不改模板、角色限制、比例、贅詞政策、成語寓意位置、TTS/BGM、provider、UI、遠端授權與 API 呼叫上限。只增加修稿提示詞所需的前稿資料區及修訂說明。

### 驗收與測試

| ID | 驗收條件 |
|---|---|
| B1-AC1 | Fake／stub 依序回傳不同稿 A、B、C；斷言第 2 輪 request 含 A、第 3 輪含 B，不含不必要的更早稿；第一輪前稿為 None。 |
| B1-AC2 | 原創及成語寫作 prompt 確實包含前稿完整內容與審查意見，單純比對 request 不足；至少測正常 provider payload 或 prompt builder。成語一般與睡前路徑均維持其模式規則。 |
| B1-AC3 | 同基準、相同 attempt／notes、不同前稿得到不同快取鍵；相同前稿穩定；既有首稿與未帶新增識別的舊快取契約不被破壞。 |
| B1-AC4 | 兩輪修稿上限、提早 PASS、取消、UNVERIFIED、失敗草稿處理仍正確；既有正常睡前最多 7、一般成語最多 8 個邏輯呼叫的政策不變（暫時性網路 retry 仍按原有政策）。 |
| B1-AC5 | 舊 manifest／無前稿的呼叫可載入、執行；不新增持久化資料欄位或將前稿／金鑰寫入日誌。 |

局部測試：

```powershell
# 驗證修稿資料傳遞、原有生成契約、快取及 adapter 組裝，全部使用 Fake/stub。
& .\.venv\Scripts\python.exe -m pytest -q tests/unit/test_story_planning.py tests/unit/test_story_generation.py tests/unit/test_models.py tests/unit/test_core_cache.py tests/integration/test_llm_adapter.py
```

**模型：** 首選 Flash／中推理（若可用），因缺陷已精確定位，主要是資料傳遞與測試。Pro 為同成本替代；若牽涉本機未預期的 cache/retry 關係或兩次聚焦修正仍有錯誤則用 Pro。只有 Pro 仍無法判定重大舊資料或呼叫上限風險才提請 Claude／Codex。預估 35–80k input、7–18k output。複雜度中高；主要風險是舊快取誤命中、把 A 一直當作前稿、增加持久化或呼叫次數。

**交接成果：** 基準與差異紀錄、變更檔案／符號、修稿資料契約、快取鍵構成、B1-AC 結果及相關測試摘要；下一批無須重讀修稿整個呼叫鏈。

## 6. B2 — 放寬睡前契約、移除機械退件、統一模式規則

**目標：** 移除目前使故事制式化的強制條件，讓原創與成語睡前能自由選擇低衝突／零衝突；保留安全與資料一致性。與 B3 共同構成新版生成政策，B2 完成前後不進行真實 API 生成。

**前置：** B1 AC 通過或有明確、可接受的 baseline 例外；取得 B1 的局部修改位置與基準。禁止重做 B1。

| 預計檔案 | 主要修改點 |
|---|---|
| `app/models.py` | `StoryPlan.__post_init__()`／`from_dict()`：位置欄位保留型別與先後一致性，取消固定 0.70/0.75 的創作上限作為硬性契約；選填欄位沿用既有表示。 |
| `app/story/planning.py` | `_PLAN_FIELDS` 不擴充；`planning_user_prompt()`、`parse_story_plan()`、`plan_prompt_block()`、`_GUARDRAILS`、`local_text_reasons()` 等同步。 |
| `app/story/validation.py` | `story_json_schema()`、`StoryValidator.parse/validate/_phase_ratio_error()`、`idiom_json_schema()`、`IdiomStoryValidator.parse/validate/review()`：依睡前／一般、歷史／人工編輯契約處理。 |
| `app/gui/job_runner.py` | `_review_story_once()`：不再把純文字統計直接視為退件。保留真正語意缺陷及原有安全、階段、查證的處理。 |
| `app/llm/fake.py` | 規劃與故事 fixture 適應選填欄位、角色及不同模板。 |
| `prompts/story_plan_v1.txt`、`story_writing_v1.txt`、`story_structure_review_v1.txt`、`story_v3.txt`、`idiom_bedtime_story_v1.txt` | 先同步刪除與新版契約矛盾的舊句（如必須小問題、固定角色、比例退件、強制 refrain）。B3 再完成正向編輯內容；不得留下互相衝突的舊指令。 |
| `tests/unit/test_story_planning.py`、`test_story_generation.py`、`test_idiom_validation.py`、`test_models.py`、`test_core_cache.py`、`tests/integration/test_idiom_workflow.py` | 更新已被政策取代的 assertion，保留並擴充負向測試。 |

### 實作要求

**規劃與四模板：** 睡前仍要求可用的 `bedtime_template`、`bedtime_adaptation`、`landing_image`、`sensory_dimming`；四模板不新增。`small_problem` 只在選擇 small_problem 模板時需要非空，其餘允許空。`peak_position` 與 `resolution_position` 可以同時或個別為 null，沒有問題時規劃可直接回 null。若填寫，保留合法數值（0 < value ≤ 1、非 bool、合法有限值）及兩者同時存在時的先後一致性，不以固定 70/75% 判資料無效；提早收束改由提示詞及語意審查引導。`refrain` 可空，改允許不重複、文字／句型／意象等自然做法。`plan_prompt_block()` 不顯示不存在的欄位，不再強制說每個故事都必須進入小問題。一般成語仍由程式清空睡前欄位，保留原有 bridge、modern example、research 派生狀態等政策。

**角色與四階段：** 同步放寬 prompt、JSON Schema 和實際 parse/validate；只改其中一層不算完成。新生成睡前 `characters` 仍為陣列，元素為合法非空名稱，但可空、單角色或多角色；不將固定角色數量當文學驗收。一般成語保留既有上限與史實政策。原創四階段偏差不再導致 `StoryQualityError`；保留順序及完整性驗證與非法 phase／index 檢查。成語睡前原本階段由 bounded review 處理者可維持既有路徑，但缺漏稿不可 PASS，不新增一條平行迴圈。已編輯／匯入而無 phase 的文字仍可使用。現有原創或成語舊 no-plan／舊 prompt 版本行為，須以本機可達路徑確認後處理；不要為新版放寬而破壞舊稿載入。

**文字診斷：** 修正全篇「的」密度與 refrain 豁免不一致：對確實是規劃中刻意重複安頓句的文字，在密度分子（「的」次數）與分母（相應文字長度）均排除；保留其餘敘事內容，避免僅因含有相同短語就豁免整段。全篇剩餘文字太短／為空時沿用既有最低檢查長度或合理跳過，防止除零。重複句、單句「的」、80 字限制等可保留現有診斷方法及單元測試，但不得因數值單獨觸發修稿；取消 `_review_story_once()` 把純統計理由直接加入 `revision_reasons` 的做法。必要時在現有 helper 內分離開頭 meta 的實質缺陷與文字統計（不新增正式 review schema、GUI 或額外呼叫）。明顯開頭 meta、格式或安全等有實質影響的問題不能被當成單純統計而忽略。

**避免破壞一般成語：** 共享 validator／prompt 必須按模式區分；成語一般的史實、來源、未查證免責、橋接例子等不應變成睡前寫法。共同的修稿缺陷及機械文字統計政策可以同步修正，但不得取消查證或變更事實判定。個人回憶及知識題的護欄保留。

**版本策略：** B2/B3 為同一尚未發布的政策變更，B3 最終一次升級生成流程版本；兩批內只用離線 fixture／隔離暫存快取，不讓真實使用者生成使用半完成政策。`plan_version` 已存在，如有需要區分舊規劃與新版，可沿用此欄位（例如 `plan-v2`），不新增 manifest schema 欄位，不做批次遷移。舊 job 的已保存規劃與稿件保持原樣，明確重試時依原有規劃重用政策，不自動呼叫新規劃、不改寫舊快照。對舊快照中的舊式 must_not_do，保留其明確限制，避免再附加相反的新指令；要完整套用新版敘事政策，使用新工作重新生成。若本機版本已有等效區分機制，沿用，不建第二套完整生成流程。

### 不修改

不新增故事模板 enum、規劃欄位、品質分數、曲線數值、UI 設定、provider、pacing policy、TTS/BGM；不新增遠端呼叫。只做放寬與必要一致性修正，不在此批另發明正向審查架構。

### 驗收與測試

| ID | 驗收條件 |
|---|---|
| B2-AC1 | `goodnight_tour`／`circular_repeat`／`go_and_return` 可規劃無問題、無高潮、無 refrain；`small_problem` 模板須有合法小問題；位置缺省可接受，非法型別、範圍或倒序依資料契約處理。 |
| B2-AC2 | 原創與成語睡前的有效稿可含 0、1 或超過 4 位角色，合法階段比例明顯偏離既有 20/45/25/10 仍不退件；錯誤型別、非法 phase、缺漏或亂序依既有路徑報錯或 NEEDS_REVISION，不得 PASS。 |
| B2-AC3 | 只因「的」密度高、長句或重複而有診斷時，Fake 審查 PASS 的稿不會啟動額外修稿；刻意重複 refrain 排除後密度正確，仍可診斷非 refrain 的實際統計；測試純 refrain／混合文字／密度高／不高。 |
| B2-AC4 | 開頭 meta 等實質缺陷仍可觸發修稿；真正不安全內容、語言／格式錯誤仍按既有政策處理。 |
| B2-AC5 | 一般成語不套睡前規劃、依舊查證與保持原有 cast 契約；未查證不得 PASS；已編輯或匯入無 phase 文字、舊 manifest、無 music 或無 plan 的舊資料不受影響。 |
| B2-AC6 | 提示詞、程式內 guardrail、parser/schema 和 Fake fixture 沒有對選填欄位／角色／比例的相反要求；只更新與新政策直接衝突的舊測試，不以刪測試取得綠燈。 |

局部測試：

```powershell
# 驗證規劃、睡前與一般成語模式、舊資料和驗證器契約。
& .\.venv\Scripts\python.exe -m pytest -q tests/unit/test_story_planning.py tests/unit/test_story_generation.py tests/unit/test_idiom_validation.py tests/unit/test_models.py tests/unit/test_core_cache.py tests/integration/test_idiom_workflow.py
```

**模型：** 首選 Pro／高推理（若可用），因涉及多層資料契約、模式差異、既有資料與回歸，和 Flash 同價，直接使用 Pro 較合理；Flash 可替代。若兩次聚焦修正後仍有歷史快取、一般成語行為、安全或無法消除的契約衝突，先提供最小重現再建議 Claude；Codex 僅留給重大問題。預估 50–120k input、10–25k output。主要風險：只放寬 schema 忘記 validator、把睡前要求套到匯入／一般成語、舊 plan 與新 prompt 矛盾、無意放寬安全政策。

**交接成果：** 更新後的欄位／模式行為矩陣、診斷與修稿分工、舊資料重試策略、受影響提示詞位置、B2-AC 結果與測試紀錄。提醒 B3 不得重建已完成的資料契約。

## 7. B3 — 正向寫作、故事編輯審查、版本與整合

**目標：** 使 DreamStory 不僅產生符合規則的文章，而是能生成有畫面、情緒、朗讀韻律及自然晚安降落的逐字稿。完成新版提示詞與現有生成流程一致性的最終整合。

**前置：** B2 通過契約測試並交付實際修改位置；B1 修稿流程可用。讀取目前新版 prompt Diff 及相關 formatter／review caller 即可。

| 預計檔案 | 主要修改點 |
|---|---|
| `prompts/story_plan_v1.txt` | 短而清楚的規劃引導：用既有 interpretation、bedtime_adaptation、landing_image、sensory_dimming 等文字描述故事世界、感官意象與收束方向。 |
| `prompts/story_writing_v1.txt` | 正向創作準則、適齡故事性、故事專屬性、口語韻律、自然安頓、前稿修訂要求。 |
| `prompts/story_structure_review_v1.txt` | 把審查定位為故事編輯；聚焦實質缺陷、避免微小瑕疵消耗修稿額度。 |
| `prompts/story_v3.txt`、`prompts/idiom_bedtime_story_v1.txt` | 模式特定基礎提示詞與共用指引一致；成語開場／寓意時間位置同步。 |
| `app/story/planning.py` | `_GUARDRAILS`、`planning_user_prompt()`、`plan_prompt_block()`、`GENERATION_FLOW_VERSION` 等最終檢查與版號調整。 |
| `app/story/validation.py`、`app/story/prompts.py` | 若使用新版 prompt 檔案，更新載入允許清單、組裝及打包引用；沿用既有 version/pacing 契約。 |
| `app/llm/fake.py`、`prompts/review_v1.txt`、`prompts/polish_v1.txt` | 搜尋實際呼叫鏈、fixture 判斷及舊政策衝突；只在可達且影響本次流程時必要修改。不把 polish 改為新創作流程。 |
| `tests/unit/test_story_planning.py`、`test_story_generation.py`、`test_idiom_validation.py`、`test_core_cache.py`、`tests/integration/test_llm_adapter.py` | 增加跨模式 prompt 組裝、實質缺陷觸發、流程版本、舊快取等回歸。 |

### 7.1 寫作提示詞的目標內容

以下是創作指引的語意，不必逐字照抄成長篇規則，也不需要把每項變成 JSON 欄位。優先減少重複限制，用自然語言清楚指示 AI 如何寫好故事。

| 創作面向 | 必須傳達的指引 |
|---|---|
| 故事開場 | 讓聽眾自然進入一個具體世界，認識主角或場景；有主角時可透過日常活動呈現其個性。不要開場解說故事類型、用途或創作過程。純場景不強造角色。 |
| 故事性 | 有趣而不刺激，允許好奇、微小期待、簡單插曲，也允許全篇無衝突；不強迫所有題目先遺失物品再找回。 |
| 感官與世界 | 選擇少數屬於該故事的具體物件、光線、聲音、溫度、動作，融入情節自然呈現；不是每段堆滿感官或形容詞。 |
| 情感 | 透過角色經歷、動作、反應呈現溫暖、好奇、想念、滿足等簡單而真實的情感；不反覆解釋角色為何安心。 |
| 朗讀文風 | 正體中文台灣自然用語、單人第三人稱旁白、長短句交錯、語意呼吸、平行句型、自然段落銜接；允許有韻律的疊字和重複。避免作文腔、流水帳、通用 AI 套話及為字數填充內容。 |
| 曲線 | 刺激與理解負擔整體漸降，允許前段輕微起伏；舒適感逐步建立，沉浸感維持。不把故事越寫越空洞，不計算量化曲線。 |
| 可預測性 | 讓情緒安全收束；可自然使用重複意象、首尾呼應、平行句或三次法則，無須全部使用，也無須精確重複三次或安排多次失敗。 |
| 晚安降落 | 主要情節與寓意提早完成，最後仍可有少量日常活動，但不增加新的問題或需追蹤的資訊；停留在本篇已建立的特定聲音／物件／空間。不要總結全篇或強迫孩子睡著。 |
| 成語睡前 | 寓意由故事演出；收束階段自然一句帶出正確成語用法，最後一段不再作教學式解釋。不講出處、不編造典故、不插入 meta／研究段落。 |

**核心判斷「故事專屬性」：** 把 ending 拿到另一篇故事中是否幾乎不需修改就能使用？如果是，可能太通用。應讓結尾回到故事本身已建立的畫面，例如海邊小鎮的漁船纜繩聲、書店最後一盞燈；不要禁止月光、微風、星星等詞，重點是語境是否真實屬於本篇。

**四階段：** opening 進入世界；exploration 進行探索或必要情節；winding_down 完成事件、情感與寓意並開始安頓；ending 低刺激地自然收尾。約 15/45/25/15 可用作預設創作參考，先前 20/45/25/10 不再是強制規則。可寫零衝突，不要求特定峰值。不要把最後 15–20% 當硬規則，也不要為了湊足最後比例重複空話。字數繼續只作參考，不更動 pacing policy。

### 7.2 審查與修稿政策

維持既有 `{"status":"PASS|NEEDS_REVISION","reasons":[...]}` 合約及正常一次審查呼叫。從下列面向判斷整體品質，而非要求逐項打分：故事是否自然、具體可想像，角色情感是否容易理解，單人朗讀是否有自然韻律，是否有安全的可預測性，後段是否真的減少追蹤情節的需要、並呼應本篇世界。合格者直接 PASS。

- 實質缺陷才回 NEEDS_REVISION，例如跑題、寓意錯誤、顯著流水帳／套話／場景空泛、敘事銜接嚴重不順、最後說教或懸念、出現不適齡刺激、故事未完成等；理由指出段落／具體文字與改善方向，不要求整篇重寫除非必要。
- 文風每輪優先 2–3 個最重要問題，不為小瑕疵湊數；安全、史實、必要契約等重大缺陷不能被意見數量上限遮蔽。個別字詞可更優美、略高「的」密度、無三次法則、比例不同等，不單獨退件。不要將偏好建議混入 `reasons`。
- 不新增 `SUGGESTION` 狀態、打分 schema、第二套 reviewer 或額外 LLM call。B1 的前稿修訂依真正理由發生，達既有上限即保留草稿與實際狀態。
- 一般成語仍以史實及研究狀態為主要審查；不把睡前規則強加於其結尾，也不把真實成語典故改成虛構安頓故事。

### 7.3 提示詞與快取版本整合

- 局部搜尋以下字串及同義指令：`20/45/25/10`、`2–4`／`2-4`、`small_problem`、`peak_position`、`resolution_position`、`refrain`、`每百字`、`結尾只用一句`、`再進小問題`、`review_v1.txt`、`polish_v1.txt`、`GENERATION_FLOW_VERSION`。確認有效 prompt 組裝、程式補入護欄及 Fake 判斷，不以 repo 全域搜尋結果為理由去修改歷史 archive。
- 保留 `story_v1`／`story_v2` 舊 pacing 與一般成語舊版契約。若本機實際存在仍可執行的 no-plan 舊版生成入口，優先保留舊 base prompt，將新版指引限定在有新規劃的睡前路徑；可用獨立版本的 prompt 檔案或小型條件式組裝。若選擇直接修改可達的舊提示詞，必須同步讓所有受影響的生成路徑具有新版快取身分，不能只更新 planned 路徑。不要建立兩套大型平行 pipeline。記錄採用方式與相容性測試。
- `review_v1.txt` 若不是正常流程的有效提示詞，保留並記錄為 legacy，而不是要求全部重寫；`polish_v1.txt` 的保留原文修飾職責不應被改成重新創作。若本機發現它們仍在新版睡前生成生效，只做必要的一致性修正。
- 目前 GitHub 為 `plan-review-v4`，最終改版一次升至 `plan-review-v5` 或本機現行版本的下一個未使用值。不要將 `prompt_version=v3` 改為不被 pacing policy 認識的值。B1 的 revision identity、plan digest、模型版本等原有 cache discriminator 都保留；新版不得命中舊生成快取。保留舊 job、舊快取檔、舊音訊；重試既有舊 plan 不自動付費重規劃。舊規劃限制按其原快照尊重，新生成才完整使用新版政策。
- 若新增 prompt 檔案，確認 `app/story/prompts.py` 白名單及 PyInstaller `DreamStory.spec` 是否用 glob 打包；只有確有缺漏才修改打包設定，不做完整打包改版。

### 不修改

不新增新模板 enum、StoryPlan 欄位、評分 schema、額外 LLM 呼叫、正念引導、固定晚安句、角色語音、多 Agent、TTS/BGM、pacing policy、Provider 或 GUI。

### 驗收與測試

| ID | 驗收條件 |
|---|---|
| B3-AC1 | 新原創與成語睡前的實際組裝 prompt 均含正向創作、故事專屬性、自然朗讀與晚安降落原則；無舊硬性角色、階段比例、贅詞、強制小問題／refrain 的矛盾語句。 |
| B3-AC2 | 成語睡前的 planner、writer、reviewer、guardrail、formatter 均指向 winding_down 帶出成語，ending 不再教學；開場無 meta、不強迫無問題題材先發生小問題；一般成語原有查證、橋接及未查證政策保留。 |
| B3-AC3 | Fake 審查 PASS 不額外修稿；模擬整篇流水帳、通用套話、寓意錯誤等 NEEDS_REVISION 能進入 B1 的真實修稿路徑；單純文字統計偏差不觸發。假模型只能驗證控制流程，不能證明故事文學品質。 |
| B3-AC4 | 生成流程版號更新，新舊生成 cache key 不同；舊 manifest／legacy identity 的契約不變；舊 plan 保存與重試不額外付費重規劃；修訂快取仍含上一稿摘要。 |
| B3-AC5 | 審查 JSON 及正常最多 7/8 邏輯呼叫上限不變，現有 Fake/adapter fixture、prompt 白名單及必要的打包資源引用一致。 |

局部測試：

```powershell
# 驗證有效 prompt、審查控制流、快取版本及 adapter payload。
& .\.venv\Scripts\python.exe -m pytest -q tests/unit/test_story_planning.py tests/unit/test_story_generation.py tests/unit/test_idiom_validation.py tests/unit/test_core_cache.py tests/integration/test_llm_adapter.py
```

**模型：** 首選 Flash／中推理（若可用）。因已提供明確創作決策，工作重點是精簡文字及跨入口一致性；Pro 同價替代，用於多處 prompt 組裝與舊 plan 相容性疑難。若 Pro 仍無法修正實際資料風險才申請 Claude／Codex，不為文案風格常規地請高成本模型重新審查。預估 35–80k input、8–18k output。主要風險：重寫 prompt 又新增大量條件、模式污染、舊快取混用、審查員過度退件。

**交接成果：** 最終 prompt/flow 版本、有效載入路徑清單、legacy prompt 處理理由、B3-AC 結果、三個主題的 A/B 測試準備資訊與尚未驗證事項。

## 8. B4 — 完整回歸、交付文件及成品 A/B

**目標：** 確認 B1–B3 與既有工作流程相容，交付可使用版本並以最小成本確認故事品質改善方向。不要因 A/B 主觀差異無限制反覆改程式。

**前置：** B1–B3 的交接資料、測試記錄與相對基準 Git Diff；新版流程版號已完成。真實故事 A/B 另需使用者明確授權、核實 DreamStory 既有零新增費用／額度／遠端主機政策；開發模型單價不是此授權。

| 預計檔案 | 工作 |
|---|---|
| `tests/e2e/test_offline_workflow.py`、`tests/e2e/test_idiom_offline_workflow.py`、相關 `tests/integration/`、GUI／cache／TTS 既有測試 | 使用 Fake／stub 執行全回歸；只有必要的測試 fixture 或本次引入缺陷才修改。 |
| `specs/32-story-planning-review.md`、`specs/33-direct-metaphor-filler-bgm.md`、`specs/08-decisions.md`、`CHANGELOG.md` | 依 repo 慣例更新受影響規格；歷史規格保留脈絡，明確標注被新規格取代的內容，不改無關章節。 |
| 建議 `specs/35-bedtime-narrative-quality.md`（若編號已占用用下一個） | 精簡紀錄本次正式決策、契約、版本與驗收依據；不複製研究全文。 |
| 建議 `docs/validation/2026-12-17-bedtime-narrative-quality.md`（日期以實際驗收日為準） | 測試命令與結果、A/B 記錄、未驗證範圍、是否呼叫真實 API／實際成本；不含金鑰、原始私人資料。 |

### 8.1 工程回歸與安全檢查

```powershell
# 目的：使用原專案的完整離線 pytest 流程，並取得真實 exit code。
# 注意：測試 fixture 必須為 Fake/stub；不要改成真實遠端連線。
& .\scripts\check.ps1

# 目的：檢查最終工作樹變更及空白錯誤，不會提交或修改 Git 歷史。
git diff --check
git diff --stat
git status --short --branch
```

- 如專案規範要求每次提交前完整 pytest，依規範執行；若僅在工作樹中分批開發，B1–B3 採局部測試、B4 執行完整回歸即可。保存具體測試數、pass/fail/skip、exit code、與 baseline 的差異。不得只寫「PASS」而無證據。
- 以已有 diff、呼叫鏈和測試檢查各項決策，不重掃整個專案；確認正常三種模式、舊資料載入、draft edit、import/polish/direct、分鏡、發音審查／TTS／BGM 離線 E2E 不退步。對未改的 TTS 真實服務、Windows GUI／打包發布，若未測則明確列 NOT VALIDATED，不因本次回歸宣稱全面產品驗收。
- 若 full regression 出現本次引入的失敗，回到對應 Batch 的局部修改點，重新執行局部及完整回歸。若 baseline 本就有同一失敗、或環境缺失，記錄證據，不修無關功能、不中斷可安全完成的其他驗證。依第 4.1 節決定是否升級模型。

### 8.2 逐字稿 A/B 試驗（工程回歸通過後才進行）

| 主題 | 模式 | 主要觀察 |
|---|---|---|
| 拾金不昧 | 成語睡前（不是成語典故一般模式） | 寓意正確自然、角色情感、winding_down 完成寓意、ending 不說教、不編典故。 |
| 月亮船 | 原創睡前 | 想像力、故事世界、感官沉浸、自然朗讀、低刺激。 |
| 海邊小鎮的夜晚 | 原創睡前 | 可零衝突，不強塞小問題；場景專屬性、避免罐頭結尾、自然收束。 |

**最小樣本：** 每題舊版 A、新版 B 各 1 篇，共 6 篇；先測改善方向，不預設擴樣。A 必須來自 B1 記錄的真實基準原始碼或已保存、設定一致的基準稿；B 來自最終新版本。不要把同一新版 prompt 的兩次輸出冒充 A/B。基準若有未提交程式，需在變更前保留可重現來源（例如經使用者核准的本機快照）；若無可安全取得的基準，標明無法完成對照，不以 reset/stash 破壞使用者工作。可使用隔離本機工作目錄或使用者核准的 Git worktree（非必要不建立）；兩組分開 job/cache 資料，防止舊新命中同一稿，保留既有輸出。

**控制變因：** DreamStory 自身使用相同故事生成模型、Provider、版本及生成參數；相同題目、模式、目標時長（用目前常用設定，不由研究數字另訂硬限制）、相同 TTS 引擎、聲線、語速、音高；背景音樂採相同設定，初次建議均關閉。若 provider 支援且既有程式可設定 seed，可固定；不為此新增功能。記錄實際字數、時長與修稿輪次，但不因不同字數額外重寫。唯一預定主要變因為生成與修稿政策。

**成本與授權：** 6 個全新睡前工作，每個正常邏輯上限 7 次，故最多 42 次邏輯 LLM 呼叫；提早 PASS／已有可比基準稿可減少，暫時性傳輸重試另依原政策計算，不承諾實際請求數或 tokens 固定。先核實每篇額度、NT$0 新增費用、Azure F0 及剩餘額度；額度不足、費用未知或未獲授權立即停止真實呼叫。禁止自動切換 provider、花費 Coding Agent 的付費模型替代 DreamStory 自身模型、把付費開發額度當成應用程式授權。無授權時可完成離線回歸及測試準備，將 A/B 標記 NOT RUN；Fake 生成不能用作真實文學品質證據。

**測試順序：** 先讀逐字稿，再用同一 TTS 條件試聽。可打亂 A/B 命名順序（保留對照表供最後揭露），降低先入為主。至少比較開頭、中段、寓意（適用時）與最後收尾；有時間完整聆聽更好。Coding Agent 可以整理對照與文字問題，但使用者／實際聽眾才是最後試聽判斷者，不冒稱 Agent 已聽過。各題使用下表記錄 A 較好／B 較好／相近／不確定與具體片段，不計算硬性品質總分：

| 問題 | A/B 判斷與具體證據 |
|---|---|
| 聽起來像自然說故事，而不是在念 AI 作文嗎？ | 待驗證 |
| 能想像故事自己的世界，而非通用場景嗎？ | 待驗證 |
| 有溫暖情感及符合題材的故事性嗎？ | 待驗證 |
| 有無明顯贅詞、罐頭套話或填充內容？ | 待驗證 |
| 後段自然放鬆、完整且不突然拖戲嗎？ | 待驗證 |

**品質決策（非機械門檻）：** 若新版整體改善、沒有明顯退步／安全問題，可接受方向；如果同一重大缺陷跨題材反覆出現，回報具體例句與最小可修 prompt，先由低成本模型聚焦調整一次（版號／快取識別與相關回歸同步），必要時僅重測受影響題目。若結果不一致或樣本太少，記錄 PARTIAL／NOT VALIDATED，必要時由使用者選擇是否增加樣本，不能自行無限生成。這不是臨床睡眠研究，不宣稱助眠療效。

### 不修改

不新增 Phase 2 欄位／模板，不新增 Phase 3 的 SSML、語速曲線、配樂或固定晚安語，不因 A/B 直接改 TTS 模型或服務。不要重寫整份舊規格、不擴張到打包發行或實際服務驗收之外的無關任務。

### 驗收條件

| ID | 驗收條件 |
|---|---|
| B4-AC1 | 相關局部測試及完整 pytest 有執行記錄；無本次新增未處理失敗，baseline／環境阻礙明確區分。 |
| B4-AC2 | B1–B3 的 AC 可追溯到測試或 Diff，原創、成語睡前、成語一般、舊資料、快取與編輯／匯入／離線音訊流程不退步；不增加 API 上限或未授權費用。 |
| B4-AC3 | 有效 prompt 與生成流程版號、specs、CHANGELOG、測試一致；不存在已被取代但仍在現行生成路徑生效的矛盾硬限制。 |
| B4-AC4 | 已準備並在獲授權後執行三題 A/B；逐字稿與試聽結論依證據紀錄。未執行、樣本不足或未試聽清楚標示 NOT RUN／NOT VALIDATED。 |
| B4-AC5 | 最終交付包含版本基準、Diff、測試命令與結果、實際／未知 token 成本、遠端呼叫與費用狀態、未解決問題；Phase 2/3 無變更。 |

**模型：** 首選 Flash／中推理（若可用），回歸整理及文件更新成本低；Pro 同成本用於難以定位的測試失敗。必要時可向使用者申請 Claude 或 Codex 聚焦審查一個重大相容性問題或高風險 final diff，不要求整個 repo 第二次審查。預估 25–65k input、5–12k output（Coding Agent，不含 DreamStory 生成）。風險：假測試當成真實品質、基準稿版本不一致、超出免費額度、無意修改音訊流程。

**交接成果：** 最終工程驗收報告、A/B 對照或未執行原因、完整回歸測試摘要、規格與版本資料、最終 Diff、尚未完成的 Phase 2/3 觀察事項（僅紀錄，不實作）。

## 9. 交接紀錄與上下文控制

建議實作開始後，在 repo 內依既有文件慣例建立一份簡短的 `docs/plans/bedtime-narrative-quality/STATUS.md`（若已有本次計畫位置則沿用）。各批只更新同一份交接紀錄；不要每批重複整份設計或研究報告。建議內容如下：

```text
Batch: B1/B2/B3/B4
Status: PASS / PARTIAL / BLOCKED
Baseline HEAD / current HEAD / worktree state:
Decision IDs implemented:
Actual changed files and functions:
Local-vs-GitHub differences (new findings only):
Acceptance results with evidence:
Tests: commands, exit codes, counts, existing failures:
Prompt/flow/cache version changes:
Model / reasoning if available / reported token usage (unknown if unavailable):
Real API calls / actual cost / authorization status:
Open issues, risk, next Batch start point:
```

每批結束時只需交付以上欄位、必要的 Git Diff 與測試摘要；不需要將整份原始碼或所有測試日誌貼入下一個 Agent。保留本機完整日誌供需要時讀取，先提供錯誤摘要與相關 trace。不要輸出憑證、私人資料或故事原文至日誌。

**Git 策略：** 建議沿用本機適當的工作分支，保護原工作樹；若使用者核准，可在每批 AC 通過後用一個範圍明確的本機 commit 作為交接點。預設不 push、不 merge、不發布、不刪分支或 worktree。若尚未授權 commit，以 HEAD＋working diff＋交接紀錄識別成果即可，絕不自動 stage 使用者無關修改。

## 10. 驗收閘門與需決策事項

| 閘門 | 判定 |
|---|---|
| G1 工程實作 | B1–B3 按實際本機修改完成，AC 具證據；未解決問題不得被隱藏。 |
| G2 回歸驗證 | B4 完整離線回歸與相容性檢查通過；未測項目、既有失敗／環境阻礙分開紀錄。 |
| G3 敘事品質 | 三題 A/B 依實際稿件與使用者試聽判定 PASS／PARTIAL／NOT VALIDATED（未執行可另標 NOT RUN）。工程通過不等於故事品質通過。 |
| G4 Phase 2/3 | **NO-GO／不在本次範圍**。只有使用者依實際品質結果另行核准才開始。 |

| 決策 | 問題由來與影響 | 推薦答案／理由 |
|---|---|---|
| 是否一開始新增兩個規劃欄位及兩種模板 | 原先希望增加氛圍及沉浸，但可能造成 schema 膨脹、制式化。 | **否。** 現有文字欄位、四模板及 prompt 足以先驗證，保留 Phase 2 作為有證據的後續。 |
| 是否改用固定新比例與新高峰上限 | 不同年齡與題材沒有確定最佳數字；硬比例可能造成填充。 | **否。** 預設指引、數值僅維持契約合法性，不以比例退件。 |
| 是否新增品質分數／審查狀態 | 會消耗 token、增加資料契約與退件風險。 | **否。** 沿用現有狀態，讓審查員針對實質問題提出 2–3 個優先修改點。 |
| 舊 plan 重試是否強制重新規劃 | 已保存快照含舊限制；重新規劃額外耗用呼叫並改變既有工作。 | **否。** 保留快照、沿用既有重試語意；要完整享有新版規則，以新工作生成。新流程 cache version 隔離。 |
| 是否同時改 TTS 降速及停頓 | 會改變多音字、chunk、cache、時長及 A/B 變因。 | **否。** 先固定聲音條件確認文字效果；Phase 3 另案。 |
| A/B 真實 API 是否可執行 | 本機服務額度／費用／主機尚未核實，使用者本週 Coding Agent 額度有限。 | **僅在使用者依既有應用程式政策核准後執行。** 其餘可先完成離線工程驗收。 |
| 是否使用高成本審查 | 可能是浪費額度，也可能有必要處理重大風險。 | **預設不用。** 只有符合升級條件並取得核准才用。 |

除開始實作的授權、真實 API／高成本模型授權、保護本機已有修改的必要決定，以及最後試聽品質判定外，**目前不需使用者再做敘事設計選擇**。若本機發現不可安全處理的差異，提交具體問題、實際影響、可選方案與推薦理由；不要重新打開已收斂的研究討論。

## 11. 給 Copilot 的啟動指令範本

把本文件存入本機 repo 的計畫位置（或讓 Copilot 可讀到），逐批貼以下指令；本文件僅為計畫，並未自行啟動執行。

```text
依 DreamStory_Phase1_Implementation_Plan.md 執行 Batch B1。
先確認本機基準、相關 Agent 指令及實際修改位置，保護現有工作樹。
不重新研究、不重做已完成工作、不實作 B2–B4 或 Phase 2/3。
使用建議的低成本模型與既有 Fake/stub 測試；不呼叫真實 DreamStory API。
依本機原始碼修正計畫中的位置差異，逐項完成 B1 驗收。
完成後更新 STATUS.md 交接紀錄，提供實際 Git Diff／測試證據／未解決風險，停止在 Batch 邊界。
不自行 push、merge、發布或啟用高成本模型。
```

下一批將 `B1` 改成目標 Batch，將「不實作 B2–B4」改成「只實作指定 Batch」，並附上現有 STATUS.md。若 B4 尚未授權真實 API，先完成其離線工程回歸，將 A/B 標為待執行；不自行產生費用。

---

**最終原則：** 減少限制，增加創作知識；修真正的缺陷，不增加無必要的檢查；以實際故事品質判斷成效。此計畫中的比例、文學品質及 token 預估均為設計／工程指引，不是臨床驗證、實測成本或已完成的程式結果。
