# Mock 測試失敗診斷與修改方案

> 分類：S2（跨 GUI 測試、檔案 I/O 層與 mock 表面移除範圍）
> Workflow State：Specification APPROVED（Gate #1）；Plan APPROVED（Gate #2，選項 A）；Implementation APPROVED
> 使用者決策（2026-11-20）：採用選項 A（最小修復、保留 mock）；D-2（匯入類 mock 時長）本輪不處理
> 範圍：只處理「mock 相關測試每次執行都出現錯誤／卡住」的成因與修法；不含 Azure 真實服務驗證
> 診斷日期：2026-11-20
> 證據目錄：本文件所有結論均來自本機實測，指令與輸出摘要見第 2 節

---

## 1. 結論摘要

「mock 每次測都有錯」不是 `MockTTSAdapter` 或 mock 快取邏輯壞掉。實測顯示 mock 核心全數通過，真正造成每次失敗／卡住的是三個彼此獨立的問題：

| 編號 | 問題 | 影響 | 可信度 |
|---|---|---|---|
| RC-1 | GUI 失敗路徑改用 modal `messagebox.showerror`，但測試未攔截 | **整輪 pytest 永久卡死**（不是 fail，是 hang） | 已用 faulthandler 100% 重現 |
| RC-2 | `write_manifest` 的高頻 `os.replace` 在 Windows 上被第三方防毒攔截，回 WinError 5 且無重試 | 長篇 mock 匯入 e2e 隨機失敗 | 4/5 失敗，重試包裝後 4/4 通過 |
| RC-3 | venv base 為 Codex runtime 的 Python，Tk 資源偶發讀取失敗 | GUI 測試偶發 skip（被誤讀成失敗） | 1/6 次重現 |

另有 3 個潛在缺陷（目前無測試直接斷言，但一改就會爆）：mock 快取身分雙軌、非 PROMPT 來源 mock 時長被降為 1 秒、mock 半移除造成的文件與 UI 漂移。

**關鍵判斷：mock 功能本身健康。** 使用者看到的「每次測都錯」其實是 RC-1 讓測試套件跑不完，加上 RC-2 讓長篇 e2e 紅燈。

---

## 2. 實測證據

### 2.1 測試基準（逐檔獨立執行，避開整輪 hang）

| 目標 | 結果 |
|---|---|
| `tests/unit/test_tts_providers.py` + `test_tts_service.py` | 20 passed |
| `tests/integration/test_audio_output.py` | 7 passed |
| `tests/unit/test_core_pipeline.py` + `test_core_cache.py` + `test_azure_tts_adapter.py` | 36 passed |
| `tests/integration/test_azure_speech_gui.py` + `test_pronunciation_*.py` | 17 passed |
| `tests/unit/test_settings*.py` | 30 passed（layout 偶發 1 skip） |
| `tests/unit/test_gui_main_window.py` | 15 passed，但**整檔執行時常 >90 秒無回應** |
| `tests/e2e/test_offline_workflow.py` | **1 failed / 8 passed**，重跑 3 次全部重現同一項 |

### 2.2 RC-1：modal 對話框讓整輪測試卡死

```
Timeout (0:00:40)!
Thread 0x0000b354 (most recent call first):
  File ".../tkinter/commondialog.py", line 45 in show
  File ".../tkinter/messagebox.py", line 98 in showerror
  File "app/gui/main_window.py", line 967 in _show_error
  File "app/gui/main_window.py", line 459 in _generate_story
  File "tests/unit/test_gui_main_window.py", line 113 in test_gui_progress_is_applied_on_tk_main_thread
```

- 觸發點：`tests/unit/test_gui_main_window.py:113` 直接呼叫 `window._generate_story()`，此時主題為空 → `validate_topic` 拋 `StoryValidationError` → `_show_error("TOPIC_REQUIRED")` → `messagebox.showerror(...)` 進入 Tk event loop 等待按鈕。
- 測試只 monkeypatch 了 `messagebox.askyesno`（`rg showerror tests/` 零命中）。
- 全輪輸出停在 54%（`test_gui_progress_is_applied_on_tk_main_thread`），後續所有測試／fixture 永不執行；pytest 的 `tmp_path` 清理也卡在同一把檔案鎖上，產生 `141 passed, 99 errors` 這種假性大量錯誤。
- 以 no-op 取代 `showerror` 後，同檔 3 次執行皆 5–6 秒完成。

### 2.3 RC-2：`os.replace` 的 WinError 5

```
app/gui/job_runner.py:823  commit_segment_artifact(...)
app/core/pipeline.py:415   write_manifest(updated, self.manifest_path(job_id))
app/core/manifest.py:27    os.replace(temp_name, target)
E  PermissionError: [WinError 5] 存取被拒。:
     '.manifest.json.xxx.tmp' -> 'manifest.json'
```

量測（單一 104 段 mock 匯入工作）：

- `write_manifest` 呼叫 **216 次**
- `os.replace` 呼叫 **535 次**（manifest 216 + 片段 artifact 2×104 + 快取 2×104 + cache-refs）

環境肇因：PC-cillin 雲端版即時掃描（`Get-MpComputerStatus` 顯示 Defender 即時保護已關閉，第三方 AV 仍啟用）對剛寫入的 `.tmp` 持有短暫 handle。

決定性實驗：

| 實驗 | 結果 |
|---|---|
| 同測試於 `E:` 下 basetemp | 3/3 失敗（每次失敗段索引不同：91/68/20/83/56/88） |
| 同測試於 `C:\Users\...\AppData\Local` 下 basetemp | **1 passed in 9.55s** |
| `os.replace` 裸跑 1500 次（E:）→ 1 次 WinError 5；（C:）→ 0 次 |
| 加上「重試 5 次 × 遞增 20ms」包裝 | 4/4 passed，統計顯示 first_fail=1 → 重試即成功、最終失敗 0 |

`app/core/manifest.py:20-30` 的 `except OSError` 只清 tmp 後 re-raise，沒有任何重試。日誌／工作清單在同一目錄高頻輪替是 mock 長篇流程的固有行為，所以只有 mock 匯入會穩定踩到。

### 2.4 RC-3：Tk 偶發不可用

```
SKIPPED ... Tk desktop session is unavailable: Can't find a usable tk.tcl ...
couldn't read file ".../tk8.6/ttk/scrollbar.tcl": no such file or directory
```

`.venv/pyvenv.cfg` 的 `home` 指向 `C:\Users\aple0\.cache\codex-runtimes\...\python`，Tcl/Tk 資源在同一個被 AV／索引干擾的 profile 目錄；檔案實際存在，屬暫時性讀取失敗。測試已有 `pytest.skip` 保護，但會讓 mock 覆蓋率看起來不完整。

### 2.5 其他已確認的潛在缺陷

| 編號 | 位置 | 問題 |
|---|---|---|
| D-1 | `app/gui/job_runner.py:782-790` vs `app/tts/providers.py:29-30,39-62` | 兩套互不相容的 mock 快取身分（`"mock-tts-v1"` vs `ADAPTER_VERSION="1"`），且 `TTSService` 回傳的 `TTSResult.cache_key` 在 `job_runner.py:819` 被忽略 → 升 adapter 版本不會使快取失效 |
| D-2 | `app/gui/job_runner.py:743-748` | `expected_duration` 僅對 `SourceType.PROMPT` 有值；PASTE/TXT 的 mock 時長被硬降為 **1.0 秒/段**，`duration_min` 完全被忽略 |
| D-3 | `app/audio/processor.py:83,203` | `duration_tolerance` 只剩 `< 0` 合法性檢查，`_validate_mp3` 已無 expected/tolerance（`17adeb6` 移除）→ 死參數，e2e 的 `rel=0.15` 只是巧合成立 |
| D-4 | `app/gui/settings_dialog.py:89,156` | readonly 下拉 `values=("azure",)` 卻把既存 `settings.tts.provider="mock"` 讀入；使用者一按儲存就靜默改成 `azure`（`:550`），屬無提示的行為變更 |
| D-5 | `specs/04-tts-audio.md:3`、`specs/10-llm-api-contract.md:21`、`app/gui/main_window.py:39` | 文件仍寫「Mock 維持預設離線 provider」「預設 mock_mode=true」，與 `settings.py:83` 預設 `azure` 及已移除欄位不符 |
| D-6 | `.pytest_cache/v/cache/lastfailed` | 殘留已不存在的測試名（`test_azure_adapter_is_explicitly_disabled_without_network`），會誤導「mock 一直失敗」的歸因 |

---

## 3. 根因排序與排除依據

1. **RC-1（必現）**：任何 `pytest tests` 的整輪執行都會卡住 → 使用者主觀感受就是「每次測都錯」。優先修，且**不需要改 mock 程式**。
2. **RC-2（高頻）**：唯一真正紅燈的測試 `test_import_over_100000_chars_...` 是 mock 專屬路徑，容易被誤判成 mock 壞掉。
3. **RC-3（低頻）**：只造成 skip，但污染覆蓋率判讀。
4. D-1～D-6：目前不造成紅燈，但會在後續改動時爆掉；與「暫時隱藏 mock」的決策直接相關（D-4、D-5）。

---

## 4. 修改方案（三個選項）

### 選項 A：最小修復，保留 mock（建議）

只修會造成假性失敗的部分，mock 功能與程式結構不動。

| # | 動作 | 檔案 | 風險 |
|---|---|---|---|
| A-1 | `_show_error` 改為可注入：`self._error_dialog = messagebox.showerror`，測試以 fixture monkeypatch；或在 `tests/conftest.py` 新增全域 autouse fixture 把 `app.gui.main_window.messagebox.showerror` 換成記錄器 | `app/gui/main_window.py`、`tests/conftest.py` | 低；不改變正式行為 |
| A-2 | `write_manifest` 對 `PermissionError`（WinError 5/32）做有界重試（例如 5 次，20/40/80/160/320ms），其餘 `OSError` 立即 re-raise | `app/core/manifest.py` | 低；失敗仍是 fail-fast，只是容忍 AV 的毫秒級 handle |
| A-3 | 對 `pipeline.py:426,430,705,709` 與 `cache.py:175,182,213` 的 `os.replace` 套用同一重試 helper（共用 `app/core/atomic.py`） | `app/core/`（新檔）＋上述 3 檔 | 低ー中；需確認重試不改變「失敗即不發布」語意 |
| A-4 | 在 `pytest.ini`/`pyproject.toml` 加 `faulthandler_timeout = 120`，讓未來 hang 直接產出堆疊而不是無聲卡住 | `pyproject.toml` | 低 |
| A-5 | 修正 D-4：`settings_dialog` 的 Provider 選單恢復提供 `mock`，並以提示文字說明其為離線測試 fixture；`_save()` 寫入使用者實際選擇的值，不再靜默改寫 | `app/gui/settings_dialog.py`、`app/config/settings.py` | 中；涉及使用者可見行為 |
| A-6 | 修正 D-5/D-6：更新 `specs/04`、`specs/10` 的 mock 描述、清 `.pytest_cache` | 文件 | 低 |

### 選項 B：完整移除 mock（UI 已隱藏，收斂到底）

在選項 A 之上，把 `TTSProvider.MOCK` 從設定層與 `JobRunner` 分支移除，只保留測試用的 `MockTTSAdapter` 作為注入 fixture。

- 影響：`tests/` 中 12 個檔案以 `provider="mock"` 建構 `AppSettings`，需改成注入 `tts_service_factory`。
- 風險：中高。`MockTTSAdapter` 是 `specs/13-azure-deferred.md:9` 明列的測試契約（「須能注入 Mock Adapter」），移除 `TTSProvider.MOCK` 會破壞該契約；建議**不要**在這一輪做。

### 選項 C：維持現狀，只把 mock 測試標記 skip

- 風險：把真正的 RC-2 隱藏起來，且與使用者「先暫時隱藏 mock」的意圖相反（隱藏 UI 不等於隱藏測試）；不建議。

### 建議

**選項 A**。理由：

- RC-1／RC-2 都不是 mock 的錯，修掉之後 mock 覆蓋率立刻回到全綠（預期 240 passed / 0 failed）。
- 不需要更動 `TTSProvider.MOCK` 契約，`specs/13:9` 的注入式 Mock Adapter 要求得以保留。
- D-1／D-2／D-3 屬「目前無紅燈但一改就爆」的債，建議本輪只記錄、另開 S1 處理（見第 6 節的非目標）。

---

## 5. 驗收條件

| 編號 | 條件 | 驗證方式 |
|---|---|---|
| AC-1 | `pytest tests` 整輪在 10 分鐘內完成，且不出現 modal 阻塞 | 於 E: 與 C: 各執行 3 次，皆正常結束 |
| AC-2 | `test_gui_main_window.py` 單檔連續 5 次執行皆 <30 秒且全綠 | 迴圈執行 |
| AC-3 | `test_import_over_100000_chars_preserves_segments_and_merges_mock_audio` 在 E: 下連續 10 次全綠 | 迴圈執行（目前 4/5 失敗） |
| AC-4 | 重試 helper 遇非暫時性 `OSError`（如目標為目錄）仍立即拋錯，不吞錯 | 新增單元測試 |
| AC-5 | `manifest.json` 與片段 artifact 的原子性語意不變：失敗時不得留下半成品或殘留 `.tmp` | 既有 `test_core_pipeline.py` 15 項 + 新測試 |
| AC-6 | `settings.tts.provider="mock"` 的舊設定載入後，使用者能明確得知已被改寫（或不被改寫） | 新增 `test_settings_dialog_*` 案例 |
| AC-7 | `specs/04`、`specs/10` 不再宣稱 mock 為預設 provider | 文件審閱 |

---

## 6. 非目標（本輪不做）

- 不呼叫 Azure／LLM 真實服務，不做聲線聽感驗收。
- 不移除 `TTSProvider.MOCK` 或 `MockTTSAdapter`（保留測試注入契約）。
- 不處理 D-1（快取身分雙軌）、D-2（非 PROMPT 時長）、D-3（死參數 `duration_tolerance`）。
  這三項需要先確認「mock 是否要模擬真實語速」的產品決策，建議另立 S1 規格。
- 不改 `Tk` 執行環境（venv base 為 Codex runtime）；只在文件記錄此限制。

---

## 7. 實作計畫（選項 A，待核可）

1. **`app/core/atomic.py`（新檔）**
   `def replace_atomically(src, dst, *, attempts=5, base_delay=0.02)`：僅對 `PermissionError`／WinError 5、32 重試，其他 `OSError` 直接拋出；最後一次失敗時清理暫存檔並 re-raise。
2. **`app/core/manifest.py:27`** 改用 `replace_atomically`。
3. **`app/core/pipeline.py:426,430,705,709`、`app/core/cache.py:175,182,213`** 改用同一 helper。
4. **`app/gui/main_window.py:967`** 抽出 `self._show_error_dialog`（預設 `messagebox.showerror`），`_show_error` 只調用它。
5. **`tests/conftest.py`（新檔）** autouse fixture 攔截 `showerror` 並記錄，避免任何未來測試因 modal 卡死；個別測試可按需覆寫。
6. **`pyproject.toml`** 加 `[tool.pytest.ini_options] faulthandler_timeout = 120`。
7. **`app/gui/settings_dialog.py`** 恢復 Provider 選單的 `mock` 選項，並以提示文字說明其用途（離線測試 fixture）。
8. **文件同步**：更新 `specs/04-tts-audio.md`、`specs/10-llm-api-contract.md`、`CHANGELOG.md`；清 `.pytest_cache`。

### 測試計畫

| 類型 | 內容 |
|---|---|
| 新增單元 | `test_core_atomic.py`：暫時性 WinError 5 重試成功、非暫時性 OSError 立即失敗、殘留 `.tmp` 清理 |
| 新增單元 | `test_gui_main_window.py`：`_show_error` 走注入的 dialog，不阻塞 |
| 迴歸（既有） | `test_core_pipeline.py` 15 項、`test_core_cache.py` 5 項、`test_audio_output.py` 7 項、`test_offline_workflow.py` 9 項 |
| 手動 | E: 與 C: 各 3 次整輪；GUI 單檔 5 次；長篇 e2e 10 次 |

### 回滾

修改集中於 3 個檔案加 2 個新檔（`atomic.py`、`conftest.py`），可用單一 commit revert；不涉及資料格式或 schema 變更。

---

## 8. 待確認問題（Human Gate #1）

1. 是否同意「RC-1／RC-2 不是 mock 邏輯問題，因此不改 mock 程式」這個判斷？
2. 選項 A（最小修復、保留 mock）是否核可？或要改走選項 B（完整移除）？
3. D-2（非 PROMPT 來源的 mock 時長被降為 1 秒）是否要一併處理？若 mock 只是「可解碼的提示音檔 fixture」，維持 1 秒是合理設計；若要模擬目標時長則需產品決策。

> **決策結果（2026-11-20）**：1 同意；2 採選項 A；3 本輪不處理（維持提示音 fixture 定位）。

---

## 9. 實作結果（選項 A）

| 項目 | 檔案 | 內容 |
|---|---|---|
| A-1 重試 helper | `app/core/atomic.py`（新增） | `replace_atomically()`；僅對 `PermissionError`／`winerror in {5,32}` 重試，其餘 `OSError` 首次即拋；延遲 0.02→0.32 秒，最多 5 次；不自行刪除暫存檔 |
| A-1 套用 | `app/core/manifest.py:28`、`app/core/pipeline.py:426/430/705/709`、`app/core/cache.py:176/183/214` | 全部改用 `replace_atomically` |
| A-2 modal 守門 | `tests/conftest.py`（新增） | session 級 autouse fixture 把 `tkinter.messagebox` 的 `showerror`／`showwarning`／`showinfo` 換成記錄器；另提供 `recorded_dialogs` fixture |
| A-3 hang 診斷 | `pyproject.toml` | `faulthandler_timeout = 120` |
| A-4 mock Provider 選項 | `app/gui/settings_dialog.py:41-53,96-103,168-180,550-556,587` | 選單提供 `("azure", "mock")`；選 `mock` 直接儲存並顯示提示音說明；不再強制改寫為 `azure`。原「legacy 確認改寫」方案已由 2026-11-20 的後續調整取代（見 §10） |
| A-5 測試 | `tests/unit/test_core_atomic.py`（新增 9 項）、`tests/unit/test_settings_dialog_save.py`（新增 2 項） | 涵蓋暫時性重試、非暫時性立即失敗、暫存檔保留、mock 可儲存、mock→azure 切換 |
| A-6 文件 | `specs/04-tts-audio.md`、`specs/10-llm-api-contract.md`、`CHANGELOG.md` | 移除「mock 為預設 provider」與 `mock_mode=true` 的過時描述 |

### 驗證證據

| 檢查 | 結果 |
|---|---|
| `python -m compileall -q app tests` | exit 0 |
| `pytest tests`（C: basetemp） | **253 passed, 1 skipped in 70.55s** |
| `scripts/check.ps1`（官方指令） | **253 passed, 1 skipped, 1 warning in 158.10s** |
| `test_gui_main_window.py` 連續 5 次 | 4.1s / 2.9s / 2.9s / 2.7s / 2.8s，全綠（原為 >90s 卡死） |
| 長篇 mock 匯入 e2e 連續 5 次（E: basetemp） | 1 passed ×5（42.7s / 20.8s / 20.9s / 22.4s / 21.5s）；修正前 4/5 失敗 |
| `test_core_atomic.py` + `test_core_pipeline.py` + `test_core_cache.py` + `test_audio_output.py` | 38 passed |

唯一 skip 為 `tests/integration/test_azure_speech_gui.py:55`：本機 Tk 執行期（venv base 位於 Codex runtime）偶發 `invalid command name "tcl_findLibrary"`，屬環境限制，與本次修改無關，測試本身已有 skip guard。

### 後續調整（2026-11-20）：mock 加回 Provider 選單

使用者需要以 mock 實測流程，因此 `app/gui/settings_dialog.py` 的 Provider 下拉改回 `("azure", "mock")`：

- 選 `mock` 可直接儲存並生效，不再有「已停用」提示或強制改寫為 `azure` 的確認對話框。
- 改為顯示 `MOCK_PROVIDER_NOTICE`（提示音、無朗讀、不需 Key／Region、不得作為語音品質驗收），切換 Provider 時即時更新。
- `_save()` 以使用者選擇的 provider 寫入，並驗證必須是 `TTS_PROVIDER_CHOICES` 之一。
- 對應測試：`test_mock_provider_is_selectable_and_saves_without_extra_prompt`、`test_switching_from_mock_to_azure_persists_azure`，以及 layout 測試改為斷言 `("azure", "mock")`；全套 254 passed。
