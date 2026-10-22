# DreamStory

DreamStory 是依據 SDD v1.0-RC6 建置的 Windows x64 / Python 3.12 繁體中文桌面原型。原始規格 ZIP 已歸檔於 [`archive/specifications/2026-10-22/DreamStory_SDD_v1.0_RC6.zip`](archive/specifications/2026-10-22/DreamStory_SDD_v1.0_RC6.zip)；SHA-256 記錄在同目錄的 `ARCHIVE.md`。

## 目前版本範圍

- A–D 為可離線驗收的 Mock 原型：主題生成、貼上／UTF-8 TXT 直接朗讀或 Mock 修飾、工作歷史／恢復，以及音訊後製流程。
- Fake LLM 與 Mock TTS 不需 Key、不送出網路請求。Mock MP3 是提示音測試產物，**不含故事朗讀**；本原型不能當成正式有聲故事產品。
- OpenAI-compatible adapter 只供明確的 localhost Stub 連線測試；一般工作不會使用它。Azure Speech、Live API、帳務／額度與真實聲線測試屬階段 E，尚未啟用。
- FFmpeg 與 ffprobe 必須由執行環境自行安裝並加入 `PATH`；為維持來源與授權界線，建置包不包含這兩個外部二進位。

## 本機執行

需要 Windows x64、CPython 3.12、FFmpeg 與 ffprobe。

```powershell
py -3.12 -m venv .venv
.venv\Scripts\python.exe -m pip install --requirement requirements.lock
.venv\Scripts\python.exe -m app
```

設定與工作資料預設存於 `%LOCALAPPDATA%\DreamStory`，MP3 預設輸出至 `%USERPROFILE%\Music\DreamStory`。貼上或匯入他人文字前，使用者必須確認具有適當使用權；原始文字保存在工作目錄，修飾結果另存且不覆寫原文。

## 驗證與打包

```powershell
powershell -NoProfile -ExecutionPolicy Bypass -File scripts\check.ps1
powershell -NoProfile -ExecutionPolicy Bypass -File scripts\build.ps1
```

建置腳本會檢查 Python 3.12 x64／Windows、FFmpeg 工具，安裝 `requirements.lock`，執行離線測試，再建立 PyInstaller onedir 目錄並啟動 `--self-check`。封裝完成後需將整個 `dist\DreamStory` 資料夾一起交付；FFmpeg／ffprobe 仍是外部 PATH 依賴。

截至 2026-10-22，本機全套測試（84 項）及 onedir 封裝自檢已通過；本機打包 EXE 的 GUI 啟動探測亦通過。開發、pytest、Mock API、建置與必要驗收均在目前 Windows 開發環境執行；不使用 Windows Sandbox、Hyper-V、WSL 或其他虛擬機。乾淨 Windows 部署驗證僅為正式發布前選用測試，不阻擋開發。階段 E 尚未執行，細節見 [`docs/validation/2026-10-22-local-mock.md`](docs/validation/2026-10-22-local-mock.md)。

## 授權

本專案採保留所有權利（All Rights Reserved），未授權第三方使用、複製、修改或散布。詳見 [`LICENSE`](LICENSE)。
