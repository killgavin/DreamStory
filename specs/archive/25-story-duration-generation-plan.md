# 故事時長換算字數實作計畫

> 對應規格：`24-story-duration-generation.md`  
> 分類：S2  
> Workflow State：Specification APPROVED；Plan APPROVED；Implementation APPROVED  
> 範圍：既有主題故事的目標字數提示及相容性驗證，不含成語故事

## 1. 技術現況

- `app/tts/duration.py` 已提供 `chars_for_seconds(seconds, rate, chars_per_minute)`，可直接用 180 字/分鐘基準、請求時長及所選 TTS rate 計算目標字數；不需新增第二套時長轉換公式。
- `JobRequest` 已保存 `duration_min`、`rate`、`prompt_version`；`JobRunner._resolve_story()` 建立 `StoryRequest` 時目前未傳 rate。補上 StoryRequest 的相容性預設欄位後，可把現有選擇帶入提示，無須新增設定或 manifest 欄位。
- `story_generation_prompt()` 目前固定載入 `story_v1.txt`，只含主題、時長及語言。`prompts.py` 僅允許已列入的版本檔，應新增 story v2 並按 request prompt version 選取。
- 故事快取鍵已包含 prompt version，但刻意排除 voice/rate。因本功能的生成目標會依 rate 改變，需只對 PROMPT/GENERATE 工作將 rate（或等價的已計算字數參數）加入故事快取鍵；voice 仍不影響故事快取。
- 工作 manifest 保存的 `duration_sec` 已來自 ffprobe。實測偏差提示已依規格 24 移除；不需改 TTS/音訊處理架構。

## 2. 實作方案（HOW）

1. **共用字數換算**：以 `chars_for_seconds(duration_min * 60, rate, chars_per_minute=180)` 計算目標字數；封裝函式接受可替換的 `chars_per_minute`，目前預設 180，不新增設定介面。±15% 提示範圍以目標字數為中心；整數下界向下取整、上界向上取整，讓建議範圍不因取整而縮窄。允許所有現有正整數分鐘值，不加入總字數上限。
2. **把 rate 傳至生成請求**：在 `StoryRequest` 加入向後相容的 rate 欄位（預設 1.0，並沿用既有 0.80–1.00 合法範圍）；`JobRunner` 建立該請求時傳入 manifest 中已保存的 rate。
3. **版本化提示詞**：新增 `prompts/story_v2.txt`，保留既有內容規則，清楚描述總目標及 ±15% 建議範圍只供生成參考，不得要求通過字數驗收。`story_generation_prompt()` 依 `StoryRequest.prompt_version` 載入相應版本並附上計算值；不新增字數驗證器，也不改 JSON 輸出 schema。
4. **新舊 prompt 相容**：新主題生成工作使用 v2；舊 manifest 若有 v1，恢復或明確重試時仍可解析 v1。缺少 `prompt_version` 的歷史 manifest 讀取預設維持 v1，避免改變舊工作的重試語意。新工作透過 prompt version 造成 cache miss，不刪除舊快取。
5. **快取正確性**：在 PROMPT/GENERATE 故事快取識別中加入 rate（不加入 voice）；同時保留既有 duration、model、locale 及 prompt version。非故事生成工作維持原快取語意。這可避免不同生成目標共用不相符的故事稿。
6. **輸出與重生**：不新增時長／字數偏差拒收條件，不因偏離 ±15% 重生成。既有 JSON/內容品質檢查及最多兩次品質重生維持原樣；TTS 仍以 ffprobe 測量並記錄實際時長，不產生實測偏差提示。

## 3. 預計變更範圍

### 程式與資源

- `app/tts/duration.py`：如需封裝範圍取整，新增小型純函式並直接使用既有 `chars_for_seconds`；不調整現有 250 字/分鐘預估、rate 計算或 TTS 前提醒。
- `app/models.py`：為 `StoryRequest` 加入 rate；`StoryRequest` 及新建 `JobRequest` 預設採用最新 prompt version v2，歷史 manifest 缺省載入仍視為 v1。
- `app/gui/job_runner.py`：將已保存 rate 傳給生成請求；故事 cache key 將 rate 納入 PROMPT/GENERATE。
- `app/core/cache.py`：只在 prompt 故事生成的 key 中加入 rate 或等價 generation target 欄位；保留 voice 排除規則及其他工作快取相容性。
- `app/story/prompts.py`、`app/story/validation.py`、`prompts/story_v2.txt`：支援 story v1/v2 載入，將目標與建議上下界放入 v2 prompt。
- `app/main.py`、`scripts/build.ps1`：更新 packaged prompt self-check/資源清單，使 v2 prompt 隨應用程式打包。

### 測試與文件

- `tests/unit/test_tts_duration.py`：目標及區間公式、rate 邊界、取整、正整數時長與較大時長，確認無新增固定上限。
- `tests/unit/test_models.py`：StoryRequest rate 預設／範圍、JobRequest 新舊 prompt version 讀取相容性。
- `tests/unit/test_story_generation.py`：Fake LLM prompt 文字、目標及上下界、v1/v2 選取；有效故事偏離提示區間不因字數被拒收；品質重生上限不變。
- `tests/unit/test_core_cache.py`：不同 rate 的生成故事不共用錯誤 cache；相同 rate 下 voice 仍不改變故事 cache；prompt version 變動會 miss。
- `tests/unit/test_gui_main_window.py` 或 `tests/e2e/test_offline_workflow.py`：UI 生成請求帶入所選 rate；草稿保存、重開、編輯、TTS 使用編輯稿及恢復不重呼叫 LLM。
- `tests/integration/test_audio_output.py`：實測時長仍由 ffprobe 取得並保存；時長落在目標 ±15% 外仍可輸出且不增加偏差提示。
- 規格 24、規格 03 與驗收表 06 維持同步；不把已移除的實測 ±15% 提示加回文件。

## 4. 驗收對照

| 規格 AC | HOW 與證據 |
| --- | --- |
| AC-01 | duration helper 對任意正整數分鐘、rate 與 180 基準計算目標／界限；單元測試涵蓋取整及大值，沒有自訂總字數 cap。 |
| AC-02 | Fake/Mock provider 捕捉 v2 prompt，核對時長、目標、上下界及軟性指引；字數超界的結構／內容有效稿仍能保存。 |
| AC-03 | 計算透過共用 duration helper；rate 可由 StoryRequest 輸入；Story cache key 將影響 prompt 的 rate 納入。 |
| AC-04 | 離線 workflow 測試草稿保存／編輯／恢復；LLM 呼叫計數確認恢復已保存稿不呼叫 LLM，TTS 使用編輯稿。 |
| AC-05 | 單元、整合及 E2E 僅使用 Fake/Mock/Stub；不連線或消耗真實 LLM/Azure 額度。 |
| AC-06 | AudioProcessor/JobRunner 現有 ffprobe 路徑保存實測時長；±15% 外案例仍成功且沒有新增實測偏差提示。 |

## 5. 相容性、風險與回復

- `StoryRequest.rate` 為新增、具預設值的欄位；`JobRequest` 與 manifest 不新增欄位，沿用已保存的 rate。歷史 manifest 缺少 prompt version 時仍讀作 v1。
- 故事 prompt v2 及生成 rate 會造成預期 cache miss；不清除任何舊快取。不同 voice、相同 rate 仍沿用原故事快取。
- 供應商可能無法穩定精確達成目標字數；此差異不觸發 validator rejection、輸出阻擋或以時長為條件的重生。
- 使用者偏好變更時，精確回復只需還原此次程式、prompt、建置清單及規格差異；既有 v1 prompt 與 cache 保留。
- 不修改 Azure/LLM 授權、費用閘門、TTS provider、FFmpeg/ffprobe 驗證條件、草稿歷史格式或既有 250 字/分鐘校準。

## 6. Gate #2 核准紀錄

使用者於 2026-11-19 明確同意本計畫並要求啟動子代理實作。授權範圍為本計畫列出的本機程式、Fake/Mock 測試及文件同步；不包含真實 LLM/Azure 請求、額外費用、commit、push、merge 或發布。

## 7. 執行任務清單與規格追溯

| Task | 範圍 | 對應 AC | 主要驗證 |
| --- | --- | --- | --- |
| TASK-001 換算與 rate 傳遞 | 共用 duration helper、StoryRequest.rate、JobRunner 將 manifest rate 傳入生成請求 | AC-01、AC-03 | duration/model 單元測試涵蓋公式、速率、取整及任意正整數時長 |
| TASK-002 Prompt v2 與快取 | 版本化故事 prompt、插入目標及 ±15% 軟性範圍；新舊 prompt 讀取；生成快取加入 rate | AC-02、AC-03 | Fake/Stub prompt 測試、prompt version 與 rate/voice 快取契約測試 |
| TASK-003 草稿／TTS 相容性 | 驗證 DRAFT_READY 編輯、恢復不重呼叫 LLM、TTS 採用編輯稿、ffprobe 時長記錄且無實測偏差提示 | AC-04、AC-06 | 離線 GUI/E2E、音訊整合測試；不使用真實服務 |
| TASK-004 Mock 回歸與文件同步 | 跑相關 Fake/Mock/Stub 測試；同步 specs 03/06、prompt 資源打包檢查及本計畫證據 | AC-05、全部 | 聚焦測試及依專案規則執行的完整 pytest；更新日期化驗證紀錄 |

### 追溯矩陣

| 需求 | 實作責任 | 驗證證據 |
| --- | --- | --- |
| 只設定時長、自動換算目標及容許範圍；不加總字數上限 | `app/tts/duration.py`、`app/models.py`、`app/story/validation.py` | AC-01、Fake prompt 中的目標／上下界；大時長換算測試 |
| 以 180 字/分鐘 rate=1.0，依選定 rate 調整；沿用非空白字元計數 | `app/tts/duration.py`、`app/models.py`、`app/gui/job_runner.py` | AC-03、公式與字數計數邊界測試 |
| LLM 只把 ±15% 當軟性提示，不拒收、不因時長重生 | `app/story/validation.py`、`prompts/story_v2.txt` | AC-02、偏離範圍仍保存有效草稿，品質重生次數不變 |
| 新 prompt 不誤用舊故事快取，聲線仍可共用同 rate 故事稿 | `app/core/cache.py`、`app/models.py` | AC-03、cache key 對 prompt version/rate/voice 的測試 |
| 保留可編輯草稿、工作恢復、歷史、TTS 與實際時長記錄；不提示實測 ±15% | `app/gui/job_runner.py`、現有 UI/音訊流程 | AC-04、AC-06、離線 workflow 與 ffprobe/mock audio 證據 |
| 不呼叫真實 LLM/Azure；prompt 資源可封裝 | `app/main.py`、`scripts/build.ps1` 及測試 | AC-05、offline 測試紀錄與 self-check/packaging resource list |
