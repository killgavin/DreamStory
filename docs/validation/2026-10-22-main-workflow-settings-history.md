# 主題生成、設定與工作歷史改版驗證紀錄

- 日期：2026-10-22
- 規格：[`19-main-workflow-settings-history.md`](../../specs/19-main-workflow-settings-history.md)
- 實作計畫：[`20-main-workflow-settings-history-plan.md`](../../specs/archive/20-main-workflow-settings-history-plan.md)
- 驗證狀態：程式碼與可在目前沙盒執行的自動測試通過；LLM localhost HTTP 整合及 Azure GUI 整合仍受執行環境限制。

## 已完成驗證

| 範圍 | 命令／方法 | 結果 |
|---|---|---|
| 可執行的完整測試集 | `.venv\Scripts\python.exe -m pytest -q --ignore=tests/integration/test_llm_adapter.py --basetemp=.pytest-final-acceptance-20261022` | 138 passed、1 skipped，88.83 秒 |
| 未過濾測試集初次執行 | `.venv\Scripts\python.exe -m pytest -q --basetemp=.pytest-final-check-20261022` | 137 passed、17 failed、1 skipped；17 個失敗皆在 `tests/integration/test_llm_adapter.py` 本機 HTTP stub 請求時遇到 `PermissionError`，未能在此沙盒使用 localhost socket |
| 主畫面與 Azure GUI 測試 | `tests/unit/test_gui_main_window.py tests/integration/test_azure_speech_gui.py` | 8 passed、2 skipped；跳過項目因 Tk/Tcl 執行檔缺少標準腳本 |
| 主題生成兩階段 UI | `tests/unit/test_gui_main_window.py::test_prompt_gui_separates_story_generation_from_voice_and_uses_saved_edits` | 1 passed；涵蓋草稿生成、編輯儲存、語音合成及不重複呼叫 LLM |
| 設定對話框 | `tests/unit/test_settings_dialog_save.py` | 4 passed；包含環境變數名稱變更時重新讀值及未設定時清空欄位 |
| 語法編譯 | `.venv\Scripts\python.exe -m compileall -q app tests` | 通過 |
| Credential Manager 舊路徑掃描 | 搜尋 `app`、`tests`、依賴檔與設定範例 | 未發現 keyring、Credential Manager store、手動 Key 替換或 auth replacement API；僅保留 v1 設定遷移的歷史說明註解 |

自動測試使用 Fake／stub transport，沒有呼叫真實 LLM 或 Azure Speech 服務。Azure GUI 整合案例因目前 Python 執行環境缺少 Tk/Tcl 腳本而跳過；設定與 TTS adapter 的 stub 單元測試在上述完整測試集中通過。

## 指定檢查腳本

嘗試執行 `scripts/check.ps1 -SkipTests`，但 PowerShell 在載入 `Microsoft.PowerShell.Management` 模組時失敗，無法解析腳本第 6 行的 `Split-Path`。完整測試已另外以專案虛擬環境執行；本紀錄不將上述 PowerShell 啟動錯誤視為程式驗證通過。

## 未完成的環境驗證

- `tests/integration/test_llm_adapter.py` 需要本機 HTTP listener；sandbox 對 localhost socket 回報 `PermissionError`，目前無法驗證該檔的網路邊界案例。
- `tests/integration/test_azure_speech_gui.py` 需要可用的 Tk/Tcl 執行環境，目前缺少所需 Tcl/Tk 腳本。
- `scripts/check.ps1` 需要可載入 PowerShell 管理模組的執行環境。
- 未使用真實 LLM/Azure Key，未執行服務端整合、音質人工驗收或打包驗證。

## Computer-use GUI smoke test

- 方法：2026-10-22 啟動 DreamStory、開啟設定視窗並向下捲動；確認內容移動、底部「儲存設定」與「關閉」保持可見，並點擊「關閉」收回設定視窗。測試期間未輸入或儲存設定及金鑰。
- 結果：通過此畫面操作檢查。當前程序由 Python 3.13 執行，而專案目標為 Python 3.12；此結果只代表本次 GUI 版面 smoke test，不代表 Python 3.12 相容性驗證。
