# GUI、設定、安全與部署

## GUI 畫面
主視窗：故事主題輸入框、長度 10/15/20 分鐘、聲線下拉、速度 80–100%、產生按鈕、取消按鈕、進度條、狀態/錯誤訊息、輸出路徑、開啟資料夾。
設定視窗：LLM API Base URL、Model、Key 設定、Azure Region、Azure Key、連線測試、輸出目錄、成本限制。進階設定隱藏不必要參數。

## 狀態與 UI
- 啟動時檢查 ffmpeg/ffprobe、可寫資料夾、API 設定；缺失提供修復說明。
- 產生中禁止重複提交相同工作；進度百分比按階段權重估算並明示非精確 ETA。
- 背景 worker 透過 thread-safe queue 傳送事件，Tkinter 只能由主執行緒更新。
- Cancel 設置 token；進行中的遠端請求可能不能即時取消。

## 設定與安全
- `settings.json` 只保存非敏感設定；金鑰使用 Windows Credential Manager（例如 keyring）或 DPAPI。
- log 不得寫入 Key、完整請求標頭、敏感回應；提供「清除金鑰」操作。
- 資料目錄採 `%LOCALAPPDATA%/DreamStory/`；輸出預設 `%USERPROFILE%/Music/DreamStory/`，可設定。
- 不使用 admin 權限；不得自行開放入站網路埠。

## 發行
- 目標 Windows 10/11 x64，Python 3.12 於建置環境；終端使用者不需自行安裝 Python。
- PyInstaller `onedir`，附執行所需 DLL/資源；FFmpeg 可隨附合規二進位，或提供首次設定下載/指定路徑方案（正式決策見 08）。
- `scripts/build.ps1`：檢查環境 → 安裝鎖定版本依賴 → 執行測試 → 建置 → 驗證輸出。
- 對 FFmpeg 及其他第三方元件保留 LICENSE/NOTICE；發行前確認實際取得之 FFmpeg build 授權義務。
- 不承諾可在所有 Windows 裝置免警告執行；SmartScreen/防毒誤判需實機測試。

## 部署驗收

必要驗收直接在目前 Windows x64 開發環境執行：建置 onedir 後執行 `DreamStory.exe --self-check` 並確認 GUI 可啟動；使用無 API Key 的 Mock 模式驗證一鍵產生、輸出、關閉重開後恢復，以及含中文與空白的輸出路徑。金鑰儲存流程以測試資料驗證，不把真實 Key 寫入文件或日誌。

乾淨 Windows、無 Python 環境的部署驗證為正式發布前選用測試，不是目前開發、測試、建置或階段完成的門檻。不得為此專案自行啟用 Windows Sandbox、Hyper-V、WSL 或建立虛擬機。真實 API 單篇輸出仍屬階段 E，須由使用者另行提供前置條件並明確授權。
