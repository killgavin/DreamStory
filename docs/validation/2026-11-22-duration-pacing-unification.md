# 故事時長估算統一與 TTS 校準：本機離線驗證紀錄（2026-11-22）

> 範圍：規格 29／30。全程使用 Fake LLM、Mock TTS、Stub 與本機 ffmpeg／ffprobe。未呼叫任何真實 LLM 或 Azure Speech 服務，未產生費用。

## 1. 執行環境

- Windows x64、CPython 3.12、Tkinter。
- 依賴：`requirements.lock` 既有套件；本功能未新增第三方套件。
- 音訊：本機 `ffmpeg` 與 `ffprobe`（PATH）。

## 2. 基準（改動前）

| 命令 | 結果 |
|---|---|
| `.venv\Scripts\python.exe -m pytest -q --basetemp=.pytest-tmp` | `377 passed` |

## 3. 執行命令與結果

所有命令均於 `E:\MyProjects\DreamStory` 執行，並使用獨立 `--basetemp` 避免並行測試互鎖。

| 命令 | 結果 |
|---|---|
| `pytest -q tests/unit/test_tts_duration.py tests/unit/test_models.py tests/unit/test_core_cache.py` | `71 passed`（後續 cache 單檔 `15 passed`） |
| `pytest -q tests/unit/test_tts_calibration.py` | `36 passed` |
| `pytest -q tests/unit/test_story_generation.py tests/unit/test_storyboard.py tests/unit/test_idiom_validation.py` | `80 passed`（分鏡版本修正後 storyboard＋idiom workflow `52 passed`） |
| `pytest -q tests/unit` | `378 passed, 2 skipped`（skip：Tk 桌面 session 不可用，屬環境限制） |
| `pytest -q tests/integration` | `66 passed, 1 skipped` |
| `pytest -q tests/e2e` | `10 passed` |
| `pytest -q`（全量，最終） | **`456 passed, 1 skipped`**（skip：該次 session 的 Tk 桌面不可用；先前一次全量為 `457 passed`） |
| `python -m app --self-check` | `SELF_CHECK_OK: Windows x64, Python 3.12, Tkinter, prompts, FFmpeg and ffprobe`（exit 0） |
| `python scripts/calibrate_duration.py --jobs-dir <空目錄>` | `status: INSUFFICIENT_DATA`、`candidate_applied: false`、exit 0 |

註：上表子項計數為各自獨立執行時的數字，與全量結果屬同一批測試的不同切法。全量曾兩次執行：`457 passed`（該次 Tk 可用）與 `456 passed, 1 skipped`（該次 Tk 桌面 session 不可用，屬既有環境限制）。兩次均無失敗。

## 4. 舊快取鍵位元級不變（對照 HEAD）

以 `git show HEAD:app/core/cache.py` 載入為獨立模組，與目前 `CrossJobCache.story_key()` 逐案比對：

| 情境 | 結果 |
|---|---|
| `v1` × rate 0.8／0.9／1.0 | 完全相同（rate 不參與） |
| `v2` × rate 0.8／0.9／1.0 | 完全相同（rate 依歷史方式參與） |
| `idiom-v1` × rate 0.8／1.0 | 完全相同（rate 不參與） |
| `idiom-v1` + `research_digest`（無／有） | 完全相同 |
| PASTE／TXT × POLISH／DIRECT，`prompt_version="v2"` | 完全相同 |
| 新工作 `v3` 與同條件 `v2` | **不同**（另含 `generation_rate` 與 `pacing_policy`） |
| 新 PASTE／DIRECT 預設值與舊預設值 | 相同（匯入工作不受 prompt 升版影響） |

結論：新 250 工作不可能讀到舊 180 草稿；舊快取、舊 prompt 位元組未被改動，也未刪除任何快取。

## 5. 規格驗收對照

| AC | 驗證證據 |
|---|---|
| AC-01 原創／成語同為 250 目標與 ±15% | `test_story_generation.py`（v3 15 分鐘 @1.0 → 3750／3188–4313）、`test_idiom_validation.py`（v3 成語同基準）、`test_tts_duration.py`（policy 參數化） |
| AC-02 草稿預估與分鏡同一 policy；SHA-256／失效正確 | `test_gui_main_window.py::test_estimate_follows_the_loaded_drafts_pacing_policy`、`test_storyboard.py`（版本、綁定、編輯失效、v1 相容）、`test_idiom_workflow.py::test_storyboard_timing_follows_the_job_pacing_policy` |
| AC-03 rate 0.80／0.90／1.00 × 1／5／15／60 分鐘與取整 | `test_tts_duration.py::test_pacing_policy_generation_targets_follow_the_formula`（12 組合）＋ `test_story_generation_rounding_boundaries_are_outward` |
| AC-04 歷史相容、草稿恢復不呼叫 LLM、快取不互相污染 | 第 4 節對照表、`test_core_cache.py`（舊 v1／v2／idiom／匯入識別）、`test_offline_workflow.py`／`test_idiom_offline_workflow.py`（resume 後 `fake.calls == 1`） |
| AC-05 Mock／重複／缺件樣本被排除；不足 10 筆 `INSUFFICIENT_DATA` | `test_tts_calibration.py`（排除原因碼、9／10 邊界、單一成品複製 10 份仍不足） |
| AC-06 voice+rate 不混算；足量樣本可重現統計 | `test_tts_calibration.py::test_two_voices_and_two_rates_form_four_separate_groups`、`test_group_statistics_match_hand_checked_values` |
| AC-07 偏差不拒收、不重生；ffprobe 仍為實測來源 | `test_story_generation.py`（短稿仍有效、`len(fake.calls) == 1`）、`app/audio/processor.py` 未修改、`test_audio_output.py` |
| AC-08 離線、無真實 API、無費用 | 全部測試使用 Fake／Mock／Stub；`--self-check` 無網路；未設定任何真實金鑰 |
| AC-09 未宣稱實際 TTS 已校準 | CLI 報告 `baseline.status = provisional_fallback_not_measured`、`candidate_applied: false`；文件明示 250 非最佳值 |

## 6. 獨立審查與修正

獨立審查（唯讀）提出 4 項 should-fix，均已修正並補回歸測試：

| 發現 | 處置 | 測試 |
|---|---|---|
| 去重鍵含 `job_id`，複製同一成品到多個資料夾即可湊滿 10 筆 | 改以文字 SHA-256＋音訊 SHA-256＋voice／rate／prompt 版本去重 | `test_duplicate_content_across_many_job_ids_cannot_reach_the_threshold` |
| `audio-metadata.json` 從未被寫入，長靜音排除形同虛設 | `JobRunner` 將 processor 的靜音警告持久化；無警告時不寫檔 | `test_audio_probe_silence_warning_is_persisted_for_calibration` |
| `prompt_version` 預設升版使 PASTE／TXT 舊快取無法命中 | 匯入工作固定歷史 prompt 識別值 | `test_imported_job_identity_ignores_the_story_prompt_version`、第 4 節對照 |
| 分鏡 `v2` 會標在 180 基準的分鏡上 | 版本改為 `v2:<pacing policy>` | `test_storyboard_version_records_the_baseline_that_timed_it` |

另移除死碼 `CalibrationScan.to_dict()`、還原與本功能無關的 `app/main.py` 變更、整理未使用的版本常數，並以 `LEGACY_STORY_GENERATION_CHARS_PER_MINUTE` 明確標示歷史基準。

## 7. 未驗證項目與限制

- **無真實 Azure TTS 樣本**：僅驗證 `INSUFFICIENT_DATA` 路徑與合成樣本統計；未宣稱任何實際語速已被校準或精準度已改善。
- **未啟用候選係數**：`candidate_applied` 恆為 `false`；啟用需新的正式決策與可重現驗證。
- **未以真實工作音訊執行 ffprobe**：測試以注入的 duration reader 與 Mock／Stub 音訊驗證邏輯；`test_audio_output.py` 的 ffmpeg／ffprobe 路徑為既有覆蓋。
- **未執行 PyInstaller 打包**：僅更新打包清單並以 `--self-check` 驗證執行期資源；EXE 建置與 GUI 啟動探測未在本次執行。
- **Tk 互動行為**：無桌面 session 時相關測試 skip；未驗證快速切換歷史時的競態。
- **Git**：未 commit、未 push、未 merge、未發布。工作樹變更等待使用者驗收。
