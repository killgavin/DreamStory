# 多音字標示與發音校正實作驗證紀錄

- 日期：2026-10-23
- 規格：[22-pronunciation-review.md](../../specs/22-pronunciation-review.md)
- 實作計畫：[23-pronunciation-review-implementation-plan.md](../../specs/archive/23-pronunciation-review-implementation-plan.md)
- 分支：`codex/pronunciation-review`
- 工作區：`E:\CodexWorktrees\pronunciation-review\DreamStory`
- Gate：Gate #2 已於 2026-10-22 核准；目前等待使用者驗收。

## 驗證結果

| 檢查 | 結果 | 證據與界線 |
|---|---|---|
| 完整 pytest | **195 passed、1 skipped**，114.67 秒 | 使用 Python 3.12.14、pytest 9.1.1：`& 'E:\我做的程式\DreamStory\.venv\Scripts\python.exe' -m pytest -q`，工作目錄為隔離 feature worktree。唯一 skip 為 `tests/integration/test_azure_speech_gui.py` 的 Tk 啟動案例；完整執行期間 Tcl/Tk runtime 回報 `invalid command name "tcl_findLibrary"`。另有一個 Tk `Variable.__del__` 非主執行緒警告，未造成測試失敗。 |
| Azure region GUI 回歸 | **1 passed**，0.90 秒 | 以 Python 3.12 單獨執行 `tests/integration/test_azure_speech_gui.py::test_gui_azure_uses_configured_environment_key_without_persisting_it`。Stub transport 驗證有效環境 region `eastus` 寫入 manifest，且請求目標為預期 regional endpoint；使用 fake key 與 fake WAV，沒有連接 Azure。 |
| 發音校正、修訂與 POLISH runner | 通過 | 聚焦測試涵蓋確認覆寫、修訂時本機候選/覆寫編輯、移除覆寫後的受影響片段計畫、拒絕無變更修訂、parent manifest 保持不變，以及 POLISH 子版本仍可恢復原始來源與合成文字。 |
| 差異空白檢查 | 通過 | `git diff --check` exit code 0；Git 僅提示數個 LF 工作檔下次經 Git 處理時會轉為 CRLF，沒有 whitespace error。 |

自動測試使用 Stub/Fake，沒有呼叫真實 LLM 或 Azure Speech 服務，沒有花費 API 額度。完整測試期間 GUI runtime 初始化受 Tcl/Tk 限制；Azure GUI 回歸案例在單獨執行時通過，本紀錄不把完整測試中被跳過的案例描述為通過。

## 尚未驗證

- 真實 LLM 建議品質、真實 Azure SSML/聲線聽感與費用/額度；依 Gate #2 授權範圍未執行。
- 需要穩定啟動 Tk/Tcl runtime 的互動式人工 GUI 驗收。
- 使用者最終驗收、commit、push、merge 與發布。
