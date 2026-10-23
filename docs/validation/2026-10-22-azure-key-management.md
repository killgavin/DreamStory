# Azure Speech API Key 管理追加驗證

- 日期：2026-10-22
- 範圍：Gate #1/#2 核准後的本機程式、SDD、單元測試、GUI 整合測試及 PyInstaller onedir。
- 真實 Azure API：未呼叫；所有 Azure 測試使用假憑證與 injected fake transport。
- Azure 帳務、F0 額度、真實認證、聲線可用性與人工音質：未驗證，仍屬階段 E。

## 自動化驗證

- Azure credential resolver、REST adapter、TTS provider/service 與 settings 測試：53 passed。
- Azure GUI 整合測試的 7 個情境逐項執行並通過：環境變數免輸入、GUI 手動 Key 合成、認證替代一次、取消 Key 輸入、拒絕 F0 確認、設定頁遮蔽/顯示與安全儲存、設定頁認證替代。因 venv Tcl/Tk 資料檔不完整，逐項驗證使用本機可用的 Python 3.12/3.13 Tk 測試路徑；完整 pytest 中相應 GUI 測試另有一項因 venv Tcl/Tk 資料缺漏而跳過。
- 全套 pytest：106 passed、11 failed、1 skipped。11 個失敗都在既有 localhost LLM Stub 測試，連線時收到 PermissionError；沙箱不允許這些 localhost socket 測試。1 個跳過案例受目前 venv 的 Tcl/Tk 資料檔缺漏影響。Azure GUI 情境已另行逐項通過。
- 全套 pytest 執行後另新增一個設定頁認證替代 GUI 案例，該案例已獨立通過；沒有在這個追加案例後重跑全套 pytest。

## 封裝驗證

- 以 `DreamStory.spec` 建置 PyInstaller 6.22.3 onedir，build completed successfully。
- `dist/DreamStory/DreamStory.exe --self-check` exit code 0，輸出 `SELF_CHECK_OK: Windows x64, Python 3.12, Tkinter, prompts, FFmpeg and ffprobe`。
- 在 fake `AZURE_SPEECH_KEY` 環境下打包；掃描 build/dist 的 1,026 個檔案，fake sentinel 命中 0 個、`.env`/settings secret config 命中 0 個。
- 打包 EXE 在隔離的暫存使用者目錄啟動後持續執行至少 8 秒；結束時由驗證程序停止。暫存使用者資料中 fake sentinel 命中 0 個。

## 結果界線

Mock provider 維持離線預設；Azure 只由使用者明確觸發連線測試或 Azure TTS。此驗證未證明實際 Azure 資源可用或免費，也未進行任何真實服務呼叫、建資源、提交或發布。
