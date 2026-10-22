# 開發階段與交付門檻（RC5）

## A — LLM 與故事品質（無 Azure）
- 實作 OpenAI-compatible Adapter、Bearer 認證、手動取得模型清單、Chat Completions、timeout、回應解析、可測試錯誤類別。
- 故事產生須有版本化 Prompt、結構化故事資料、年齡適切與節奏檢查、有限次重寫；不得聲稱模型檢查可百分百保證安全。
- 使用 Mock HTTP 測試 200、401、403、429、5xx、逾時、無效 JSON、回應缺欄位與額度錯誤。
- 真實 LLMShare 呼叫須由使用者輸入 Key 並主動執行；沒有 Key 也要能跑 Mock 測試。

## B — Pipeline 與恢復（無 Azure）
- 工作狀態：CREATED → GENERATING → VALIDATING → SEGMENTING → SYNTHESIZING → POSTPROCESSING → VERIFYING → COMPLETED；每階段可進 FAILED/CANCELLED。
- 每次階段成功原子寫入 manifest，紀錄輸入雜湊、版本、已完成片段、輸出路徑與校驗值；重啟後只復用有效快取。
- 相同請求不得並行覆寫；暫存檔寫入完成後原子替換；取消與中斷時保留有效中間產物。

## C — Mock TTS 預設與音訊流程（Azure 僅明確觸發）
- 定義 TTSAdapter.synthesize() 與 capabilities；Mock TTS 以固定可解碼 WAV 產物模擬時長、停頓、錯誤與取消。
- FFmpeg 合併、音量處理、淡出、MP3 轉檔與 ffprobe 驗證；測試無截字、空檔、異常靜音與時長偏差。
- Azure Adapter、SSML 與 fake transport 契約可由本次核准計畫離線實作及測試；自動化測試不得連線真實 Azure。

## D — GUI、封裝與 Mock 驗收（Azure 僅明確觸發）
- Tkinter：主題、時長、聲線候選、語速、生成按鈕、進度、取消、重試、輸出資料夾、錯誤提示、設定頁。
- 在目前 Windows x64 開發環境以 PyInstaller 建置 onedir + FFmpeg，執行測試套件、EXE self-check、GUI 啟動與 Mock 端對端驗收。
- 乾淨 Windows 部署驗證列為正式發布前選用測試；不使用 Sandbox、Hyper-V、WSL 或虛擬機，也不阻擋 A–D 開發進度。
- A～D 驗收完成代表「可開發原型」，**不代表可輸出真實語音睡前故事**。

## E — Azure Speech 真實服務驗收（仍待完成）
- 完成帳號/F0 與 Region、Key 設定；三個 zh-TW 聲線同稿試聽；真實 SSML/段落限制驗證。
- 確認實際額度、計費與帳務保護，避免自動轉付費層；實際 10/15/20 分鐘音訊與主觀聽感驗收。
- E 通過後才可宣告 DreamStory v1 正式可用。

## Agent 交付規則
- 每階段提交原始碼、pytest 結果、變更摘要、已知限制與重現步驟。
- 不得為了通過測試改寫需求；無金鑰時以 Mock 完成測試；禁止自動建立 Azure 付費資源。

## 既有故事新增工作
階段 A：貼上/TXT 匯入、原文保存與直接朗讀分流；階段 B：長篇分段 manifest、快取及中斷恢復；階段 C：Mock TTS 長篇合併；階段 D：GUI 來源與處理模式選擇。Azure 真實驗證仍在階段 E。

## 2026-10-22 核准改版交付

新增 S2 工作包：兩步驟主題草稿／語音流程、設定 schema v2 與環境變數金鑰管理、模型／聲線候選設定，以及工作歷史開啟與刪除。實作與離線測試屬本機改版，不代表真實服務帳務、Azure 音質或發行驗收完成。規格與 HOW 見文件 19、20；測試需 stub/fake，並另建日期化驗證報告。

## 舊版 Gate #2 範圍紀錄（由本次規格取代）
此段的 Credential Manager 儲存內容屬歷史核准方向；現行金鑰方案改用設定指定的 Windows 使用者環境變數，詳見規格 19、20。原有 Azure adapter 核准、真實服務呼叫、F0/帳務與額度確認、聲線可用性及人工音質驗收狀態仍分別依其驗收紀錄處理。
