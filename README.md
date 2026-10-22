# DreamStory

DreamStory 是依據 SDD v1.0-RC6 建置的 Windows x64 / Python 3.12 繁體中文桌面原型。原始規格 ZIP 已歸檔於 [`archive/specifications/2026-10-22/DreamStory_SDD_v1.0_RC6.zip`](archive/specifications/2026-10-22/DreamStory_SDD_v1.0_RC6.zip)；SHA-256 記錄在同目錄的 `ARCHIVE.md`。

## 目前版本範圍

- A–D 為可離線驗收的 Mock 原型：貼上／UTF-8 TXT 直接朗讀或 Mock 修飾、工作歷史／恢復，以及音訊後製流程。主題故事與語音已拆成兩個明確步驟；主題故事生成使用設定的 LLM，生成後可編輯草稿，再明確開始語音工作。
- Fake LLM 與 Mock TTS 不需 Key、不送出網路請求。Mock MP3 是提示音測試產物，**不含故事朗讀**；本原型不能當成正式有聲故事產品。
- LLM 與 Azure Speech 金鑰只從設定指定的 Windows 使用者環境變數讀取；設定檔只記錄變數名稱。設定頁可遮罩／顯示值、儲存或清除使用者層變數。程式不再讀取或管理 Windows Credential Manager；既有項目不會由程式遷移或刪除。
- Azure Speech REST adapter、聲線清單更新及 TTS 路由只有使用者明確操作時才連線。真實帳務／額度、服務限制與聲線聽感驗收仍屬階段 E；自動測試使用 stub/fake transport，不呼叫真實服務。
- 時長選項由設定中的 `story.duration_options_min` 提供；聲線候選由 `tts.voice_candidates` 提供，設定頁可更新 Azure `zh-TW` 清單或手動新增 ID。輸出預設仍為 `%USERPROFILE%\Music\DreamStory`。
- FFmpeg 與 ffprobe 必須由執行環境自行安裝並加入 `PATH`；為維持來源與授權界線，建置包不包含這兩個外部二進位。

## 本機執行

需要 Windows x64、CPython 3.12、FFmpeg 與 ffprobe。

```powershell
py -3.12 -m venv .venv
.venv\Scripts\python.exe -m pip install --requirement requirements.lock
.venv\Scripts\python.exe -m app
```

設定與工作資料預設存於 `%LOCALAPPDATA%\DreamStory`，MP3 預設輸出至 `%USERPROFILE%\Music\DreamStory`。貼上或匯入他人文字前，使用者必須確認具有適當使用權；原始文字保存在工作目錄，修飾結果另存且不覆寫原文。故事草稿保存在工作 manifest，編輯稿是後續語音生成的依據。

設定檔 v1 會在載入時遷移非機密偏好至 v2；舊 Credential Manager 值保持在作業系統，不會被本程式讀取、寫入、清除或遷移。使用者層環境變數可供同一 Windows 使用者執行的程序讀取。

## 驗證與打包

```powershell
powershell -NoProfile -ExecutionPolicy Bypass -File scripts\check.ps1
powershell -NoProfile -ExecutionPolicy Bypass -File scripts\build.ps1
```

建置腳本會檢查 Python 3.12 x64／Windows、FFmpeg 工具，安裝 `requirements.lock`，執行離線測試，再建立 PyInstaller onedir 目錄並啟動 `--self-check`。封裝完成後需將整個 `dist\DreamStory` 資料夾一起交付；FFmpeg／ffprobe 仍是外部 PATH 依賴。

原始 A–D Mock 驗收記錄（84 項）見 [`docs/validation/2026-10-22-local-mock.md`](docs/validation/2026-10-22-local-mock.md)。2026-10-22 Azure Key 管理追加驗證：Azure 單元測試 53 項通過；7 個 GUI 整合情境逐項通過；PyInstaller onedir、EXE self-check 與 fake-key 封裝掃描通過。全套 pytest 有 106 項通過、11 項 localhost LLM Stub 測試因沙箱 socket PermissionError 失敗，另 1 項因目前 venv Tcl/Tk 資料缺漏而跳過。未呼叫真實 Azure；詳見 [`docs/validation/2026-10-22-azure-key-management.md`](docs/validation/2026-10-22-azure-key-management.md)。

## 授權

本專案採保留所有權利（All Rights Reserved），未授權第三方使用、複製、修改或散布。詳見 [`LICENSE`](LICENSE)。
