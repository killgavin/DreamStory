# 故事時長估算統一與 TTS 校準實作計畫

> 對應規格：`29-story-duration-pacing-unification.md`  
> 分類：S2  
> 對應需求來源：`docs/plans/duration-calibration/FORMAL_PLAN.md`、`docs/plans/duration-calibration/COPILOT_FLEET_PROMPT.md`  
> Workflow State：Plan DRAFT（依使用者本次整體開發授權執行；本文件不冒充已核准紀錄）

## 1. 技術現況

- 生成鏈：`MainWindow._generate_story()` → `JobRunner.generate_draft()` → `_generate_draft_for_job()` → `_resolve_story()` → `LLMGenerationService.generate()` → `adapter.story_generation_prompt()`。
- `_resolve_story()` 以 `CrossJobCache.story_key_for_manifest(..., processor_version="story-validation-v1")` 做內容定址。
- `story_generation_prompt()` 以固定字典選 prompt 檔；成語版固定 `idiom_story_v1.txt`。
- `storyboard.py` 以 `DEFAULT_CHARS_PER_MINUTE` 硬編碼估時並以故事文字 SHA-256 綁定。
- 工作資料：`<jobs_dir>/<job_id>/manifest.json`、`output/`、`segments/`；`cache-refs.json` 只記 key，不記原文。
- `AudioProcessor` 以 `ffprobe` 取得並保存實測時長。

## 2. 實作方案

### 2.1 共用 pacing policy（主代理）

`app/tts/duration.py` 新增 `PacingPolicy(version, chars_per_minute, char_tolerance)` 與：

- `NEW_WORK_PACING_POLICY`（`pacing-v2`／250）、`LEGACY_PACING_POLICY`（`pacing-v1`／180）
- `NEW_WORK_PROMPT_VERSION="v3"`、`NEW_IDIOM_PROMPT_VERSION="v3"`
- `is_new_work_prompt_version()`、`pacing_policy_for_prompt_version()`
- 既有 `count_speech_chars`／`estimate_speech_seconds`／`chars_for_seconds`／`story_generation_char_targets`／`duration_gap` 簽名與語意不變；`story_generation_char_targets()` 的預設 cpm 改為 250（新工作）。

### 2.2 契約與快取（子代理 A）

- `app/models.py`：`StoryRequest`／`JobRequest` 的 `prompt_version` 預設改 `"v3"`；`JobRequest.from_dict()` 缺欄位仍補 `"v1"`；不新增 manifest 欄位，`SCHEMA_VERSION` 維持 2。
- `app/core/cache.py`：新增政策判定，對 PROMPT/GENERATE 且屬新政策者加入 `generation_rate` 與 `pacing_policy`；舊政策維持位元級相同的識別 dict。匯入文字工作（PASTE／TXT）固定使用歷史 prompt 識別值，避免升版造成快取孤兒。
- `app/gui/job_runner.py`：`_resolve_story()` 的 `processor_version` 改為攜帶 pacing 版本（`story-validation-v1:<policy.version>`），避免跨政策重用草稿；音訊完成後把 processor 的長靜音警告持久化為 `audio-metadata.json`，供離線校準排除使用。

### 2.3 提示詞、GUI 與分鏡（子代理 C）

- `prompts/story_v3.txt`、`prompts/idiom_story_v2.txt` 新增；`story_v1/v2`、`idiom_story_v1` 保留不動。
- `story_generation_prompt()`：v1／v2／v3 對應各自 prompt 檔；長度指引由該版本的 policy 產生（v2 仍為 180，v3 為 250）。
- `idiom_story_generation_prompt()`：`v3` → `idiom_story_v2.txt` + 250；其他（含舊檔）→ `idiom_story_v1.txt` + 180。
- `storyboard.py`：版本為 `v2:<pacing policy>`（如實記錄計時基準）；估時改用 policy；`generate_storyboard()` 接受 policy／prompt_version／story_kind，預設新政策；SHA-256 綁定與失效規則不變。
- `main_window.py`：編輯區預估改以解析後的 `PacingPolicy` 計算，與生成一致；維持 ±15% 建議與可續行確認。
- `app/main.py` self-check 與打包清單加入新 prompt 檔。

### 2.4 離線校準（子代理 B）

- 新增 `app/tts/calibration.py`：只讀掃描工作目錄、可信性篩選、內容去重、依 voice+rate 分組統計、`INSUFFICIENT_DATA` 判定、JSON 報告（不含原文／金鑰／絕對路徑）。
- 新增 `scripts/calibrate_duration.py`：離線 CLI，可注入 jobs 目錄與輸出檔。
- 首版候選係數一律 `candidate_applied: false`。

### 2.5 文件（主代理）

- 新增規格 29／計畫 30；同步 `README.md`、`CHANGELOG.md`、`specs/03-story-generation.md` 的敘述（不覆寫規格 24／25 的歷史紀錄）。
- 新增 `docs/validation/2026-11-22-duration-pacing-unification.md` 記錄實際命令與結果。

## 3. 變更範圍

| 檔案 | 變更 |
|---|---|
| `app/tts/duration.py` | pacing policy 介面、新舊政策常數 |
| `app/models.py` | 新工作 prompt_version 預設 |
| `app/core/cache.py` | 政策感知的故事快取識別 |
| `app/gui/job_runner.py` | processor_version 攜帶政策版本 |
| `app/story/prompts.py` | 新 prompt 檔白名單 |
| `app/story/validation.py` | 版本→prompt 檔→policy 對應 |
| `app/story/storyboard.py` | 分鏡 `v2:<policy>` 與 policy 估時 |
| `app/gui/main_window.py` | 預估改走 policy |
| `app/main.py`、`scripts/build.ps1`、`DreamStory.spec` | 打包／self-check 清單 |
| `prompts/story_v3.txt`、`prompts/idiom_story_v2.txt` | 新增 |
| `app/tts/calibration.py`、`scripts/calibrate_duration.py` | 新增離線校準 |
| `app/gui/job_runner.py` | processor_version 政策版本、`audio-metadata.json` 觀測紀錄 |
| `tests/**` | 對應單元／整合／E2E |
| `specs/29`、`specs/30`、`README.md`、`CHANGELOG.md`、`docs/validation/**` | 文件同步 |

## 4. 範圍界線

- 不刪除或批次改寫舊快取、manifest、prompt、草稿與音訊。
- 不新增 GUI 設定頁、資料庫、雲端服務或 Agent 框架。
- 不改 Azure／LLM 授權、費用閘門、TTS provider、FFmpeg／ffprobe 驗證。
- 不自動套用校準候選係數，不因時長偏差自動重生。

## 5. 相容性風險

| 風險 | 處置 |
|---|---|
| 只改全域常數導致新工作命中舊 180 草稿 | 以 `prompt_version="v3"` + `pacing_policy` + `processor_version` 三重識別；測試驗證 v2 與 v3 的 key 不同 |
| 改動快取識別使舊快取失效 | 舊政策路徑的 identity dict 保持位元級不變，測試比對；匯入文字工作固定歷史 prompt 識別值；以 HEAD 對照實驗證明 key 相同 |
| 舊成語工作被新 prompt 誤導 | `prompt_version != "v3"` 一律走 `idiom_story_v1.txt` + 180 |
| 舊分鏡因版本升版被判失效 | `validate_storyboard()` 只依 SHA-256／連續性／文字一致性判定，不看版本字串 |
| 分鏡版本謊報計時基準 | 版本改為 `v2:<pacing policy>`，由實際使用的 policy 決定 |
| 校準模組誤用 Mock 資料 | 排除規則含 provider 與版本檢查，並以測試證明 |
| 校準以資料夾數量湊滿門檻 | 去重鍵改為文字＋音訊 SHA-256＋voice／rate／prompt 版本 |
| 長靜音／背景音排除形同虛設 | `JobRunner` 把 processor 的靜音警告持久化為 `audio-metadata.json`，校準讀取該檔 |
| 報告洩漏原文或路徑 | 報告只輸出 job id／雜湊／統計；測試斷言臨時路徑與長句不出現 |

## 6. 測試計畫

| 層級 | 內容 |
|---|---|
| 單元 | policy 解析與公式（0.80／0.90／1.00 × 1／5／15／60 分鐘、取整、大值）、prompt 版本選擇、cache 識別、分鏡 v2 與失效、校準篩選與統計 |
| 整合 | 離線原創／成語工作流程、草稿恢復不呼叫 LLM、`ffprobe` 實測時長保存 |
| 回歸 | 舊 v1／v2 manifest 讀取、舊快取識別不變、舊分鏡仍可驗證 |
| 靜態／建置 | `pytest`（全量）、`python -m app.main --self-check` |

命令（PowerShell）：

```powershell
$env:TEMP="E:\MyProjects\DreamStory\.pytest-tmp"; $env:TMP=$env:TEMP
.\.venv\Scripts\python.exe -m pytest -q "--basetemp=$env:TEMP"
.\.venv\Scripts\python.exe -m app.main --self-check
```

## 7. 回復方式

本次為新增模組與版本化常數；回退只需還原本節第 3 節列出的檔案，並刪除新增的 `story_v3.txt`／`idiom_story_v2.txt`／`calibration.py`／`calibrate_duration.py`。舊 prompt、舊快取與既有工作資料不受影響，因為全程未刪除或改寫。

## 8. 驗收對照

| AC | 實作 | 證據 |
|---|---|---|
| AC-01 | pacing policy + 版本化 prompt | 單元測試比對原創／成語同為 250 目標與 ±15% |
| AC-02 | storyboard policy 估時 | 分鏡測試、SHA-256 失效測試 |
| AC-03 | rate／時長參數化測試 | `test_tts_duration.py` 參數化案例 |
| AC-04 | v3 快取識別、v1/v2 位元級不變、草稿恢復 | `test_core_cache.py`、E2E 草稿恢復 |
| AC-05 | 校準篩選與 10 筆門檻 | `test_tts_calibration.py` |
| AC-06 | voice+rate 分組統計 | `test_tts_calibration.py` |
| AC-07 | 不拒收／不重生、ffprobe 為準 | story generation 與 audio integration 測試 |
| AC-08 | 無真實 API 的離線執行 | 全部測試與 self-check 輸出 |
| AC-09 | 未宣稱已校準 | 報告與文件明示 `INSUFFICIENT_DATA` 與 `candidate_applied: false` |

## 9. Gate 與授權說明

本計畫依使用者本次明確的整體開發授權執行本機程式、Fake／Mock／Stub 測試與文件同步。未進行真實 LLM／Azure 呼叫、未產生費用、未 Push／Merge／發布。若後續要求啟用校準候選係數或採集真實 Azure 樣本，需另行取得明確核准。

## Workflow State

Specification: DRAFT
Plan: DRAFT
Implementation: IMPLEMENTED（待使用者驗收；未進行真實 API、費用、commit、push、merge 或發布）
