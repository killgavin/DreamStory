# Coding Agent 開發規則

## 目標
依 specs/00–08 實作 DreamStory。先讀完全部文件，產生任務清單與規格對應矩陣，再寫程式。

## 強制規則
1. 先實作 Fake LLM / Fake TTS 與完整離線 E2E，再接正式 API。
2. 每個 P0 需求至少一個自動測試；每次提交執行 pytest。
3. 不得新增 Docker、資料庫、雲端伺服器、多代理框架、聲音複製或付費服務。
4. 不得將 Key 放入程式碼、設定檔、測試快照或日誌。
5. 外部 API 一律設 timeout、有限重試、錯誤分類；不可無限迴圈。
6. 依模組介面實作，UI 不得直接操作 TTS/LLM SDK。
7. 每次重大修改更新 docs/specs 對應段落、測試與 CHANGELOG。
8. 所有 Python 程式碼需完整註解：目的、核心邏輯、關鍵風險；函式附 docstring 與型別註記。
9. 禁止未授權的真實付費 API 測試；預設全程 Mock。
10. 規格衝突或待決項不得自行視為最終決定；以 08-decisions.md 暫定值做可替換實作並列出待確認事項。

## 建議開發順序
M0：repo、環境、資料模型、pytest、CI 本地腳本。
M1：Mock story + validator + manifest + state machine。
M2：Mock TTS + cache + FFmpeg + E2E。
M3：Azure adapter、LLM adapter、成本與錯誤處理。
M4：Tkinter GUI、設定與密鑰。
M5：在目前 Windows x64 開發環境執行 PyInstaller、測試套件、EXE self-check 與 GUI 啟動驗證。乾淨 Windows 部署驗證為正式發布前選用項目；三聲線試聽屬階段 E 正式驗收。不得自行啟用 Sandbox、Hyper-V、WSL 或建立虛擬機。

## 每階段交付
變更清單、對應需求 ID、執行測試命令與結果、尚未解決問題、是否使用真實 API 與實際花費。不得只宣稱 PASS 而不提供測試輸出。
