# DreamStory 本機 Mock 原型驗證紀錄

日期：2026-10-22  
範圍：Gate #2 核准的 A–D 離線 Mock 原型與本機 M5 onedir 建置。  
原始規格：`archive/specifications/2026-10-22/DreamStory_SDD_v1.0_RC6.zip`  
計畫：`specs/archive/16-implementation-plan-draft.md`

## 環境

- Windows 11 x64（build host 回報 Windows-11-10.0.26300），CPython 3.12.14 x64。
- PyInstaller 6.22.3；依賴由 `requirements.lock` 精確釘選。
- FFmpeg / ffprobe 由 host `PATH` 提供（`D:\Chocolatey\bin`）；未複製到程式封裝。
- 原始工作區沒有 Git repository metadata，因此沒有 branch、commit 或 Git diff 可供核對。

## 驗證結果

| 檢查 | 結果 | 證據／界線 |
|---|---|---|
| `python -m compileall -q app tests` | 通過 | CPython 3.12，exit code 0。 |
| `scripts/check.ps1` | 通過 | 離線 unit、integration、Tkinter UI 與 E2E：**84 passed**；LLM HTTP contract 只綁定 `127.0.0.1` Stub。 |
| AT-01 15 分鐘生成流程 | 通過 | 產生完整 manifest 與 MP3；ffprobe 驗證 MP3、mono、44.1 kHz、128 kbps，時長在 ±15% 範圍內。音軌為 Mock 提示音，沒有朗讀。 |
| AT-13 10/15/20 分鐘 Mock 時長 | 通過 | 三種設定各完成工作流程並以 ffprobe 驗證輸出 MP3 時長在目標 ±15% 範圍內；此 Mock 測試音不代表真實語速。 |
| IMPORT-03 102,000 字長篇完整流程 | 通過 | 以 102,000 字直接匯入，產生超過 100 個片段並走分批音訊合併；逐字重組來源、SHA-256、DONE 狀態及最終 MP3/ffprobe 驗證通過。 |
| direct 匯入與取消後恢復 | 通過 | direct 不呼叫 Fake LLM；取消保留已完成片段，resume 僅合成未完成片段。另測試匯入文字修飾另存且原文 hash/內容保持不變。 |
| Tkinter 主窗 UI 測試 | 通過 | 隱藏 Tk root 測試錯誤碼可見、無背景自然聲控制、工作由 worker 執行、progress event 只在 Tk 主執行緒套用，且關閉視窗會等 worker 收尾後才摧毀 Tk root。未做人工視覺版面檢查；若 FFmpeg 正在執行，關閉會等待其安全結束，最長受音訊處理逾時設定限制。 |
| PyInstaller onedir | 通過 | `scripts/build.ps1` 建置 `dist\DreamStory\DreamStory.exe`，檢查 `python312.dll`、Tkinter/Tcl/Tk runtime、prompt 資源及 `_internal`。建置輸出約 35.3 MB；FFmpeg/ffprobe 外部提供。 |
| 封裝 `--self-check` | 通過 | 對封裝執行檔以受控 subprocess 執行，exit code 0；檢查 Windows x64、Python 3.12、Tkinter import、prompt 資源、FFmpeg/ffprobe。 |
| AT-15 本機 Windows EXE 啟動 | **通過** | 目前 Windows 11 x64 開發環境對 `dist\DreamStory\DreamStory.exe --self-check` 執行 exit code 0，回報 Windows x64、Python 3.12、Tkinter、prompt、FFmpeg/ffprobe 正常；直接啟動 GUI 後程序存活 8 秒，再由驗證程序關閉。單元、整合與 Mock E2E 由本機 `scripts/check.ps1` 的 84 項測試覆蓋。 |
| AT-14 / 階段 E / Live API、Azure、實際帳務與聲線聽感 | **未執行** | 依 Gate #2 核准界線，沒有遠端 API 呼叫、費用/額度消耗或 Azure 資源建立。 |

完整測試命令：

```powershell
powershell -NoProfile -ExecutionPolicy Bypass -File scripts\check.ps1
```

封裝命令：

```powershell
powershell -NoProfile -ExecutionPolicy Bypass -File scripts\build.ps1
```

## 使用與限制

- A–D 的 Fake LLM/Mock TTS 工作路徑預設離線，不需 Key；Stub 連線測試只允許 loopback。
- Mock 音檔是可解碼的提示音 fixture，不能代表自然語音、正式聲線、故事語速或助眠效果。
- 繁體、台灣用語、內容安全與語意品質有本地 heuristic 和人工審閱標記；不宣稱能完全自動保證。
- Azure 真實合成、三聲線同稿、服務限制/成本驗證及人工聽感仍是正式 v1 驗收工作。乾淨 Windows 部署驗證是發布前選用測試，不阻擋本機開發。
- 歷史附加探測（非必要驗收）：較早前曾在 Windows Sandbox 做無 Python 啟動探測，確認封裝 self-check 與 GUI 程序可啟動；UI Automation 未能操作 Tk topic 輸入控制項，沒有建立 Mock 工作。此記錄僅保留為歷史證據，不構成目前策略、開發依賴或 AT-15 門檻；後續不需啟用 Sandbox、Hyper-V、WSL 或 VM。
- 歷史 Sandbox 原始記錄：[self-check.log](../../.at15-probe/self-check.log)、[gui-process.log](../../.at15-probe/gui-process.log)、[gui-stop.log](../../.at15-probe/gui-stop.log)。
- 歷史 UI Automation 嘗試記錄：[automation.log](../../.at15-probe/e2e/automation.log)；當時只讀列舉未能操作 Tk 輸入控制項，沒有產生 Mock 工作。
