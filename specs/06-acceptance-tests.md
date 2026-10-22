# 驗收與測試計畫

## 測試分層
- Unit：Schema、快取鍵、分段、時長判定、狀態轉換、錯誤分類。
- Integration：Fake LLM + Fake TTS + 假音檔 + FFmpeg；完全離線可執行。
- Contract：Adapter 與真實服務之最小測試（需要明確開啟、預算上限）。
- E2E：在目前 Windows 開發環境，以 Mock 驗證一鍵產生及 MP3 輸出；打包 EXE 的啟動驗證也在此環境執行。必要驗收不依賴 Sandbox、Hyper-V、WSL 或虛擬機。

| Case ID | 前置 | 步驟 | 預期 |
|---|---|---|---|
| AT-01 | Mock | 輸入「森林裡的小狐狸」，15 分鐘，按產生 | 產生完整 manifest 與可解碼 MP3 |
| AT-02 | Mock | LLM 回傳無效 JSON | 驗證失敗、有限重試、顯示錯誤 |
| AT-03 | Mock | 第 3 段 TTS 模擬失敗 | 前 2 段保留，重試只合成失敗段 |
| AT-04 | Mock | 重跑相同輸入與相同版本 | 命中故事及 TTS 快取，外部呼叫數為 0 |
| AT-05 | Mock | 變更聲線 | 故事快取可命中；TTS 快取失效 |
| AT-06 | Mock | 變更 prompt_version | 故事快取失效 |
| AT-07 | Mock | 合成時按取消 | 進入 CANCELLED，已完成段保留 |
| AT-08 | Mock | 輸出路徑含中文與空格 | FFmpeg 成功、MP3 可解碼 |
| AT-09 | Mock | 設定 API Key | settings.json/log 不出現 Key |
| AT-10 | Mock | 模擬 401 | 不重試，顯示金鑰錯誤 |
| AT-11 | Mock | 模擬 429 | 尊重退避、最多 3 次 |
| AT-12 | Mock | 模擬程序意外終止後重啟 | 從最後有效 checkpoint 恢復 |
| AT-13 | Mock | 10/15/20 分鐘各一次 | 時長在目標 ±15% 或依校正上限明確回報未達標 |
| AT-14 | Live | 三聲線各合成相同 2 分鐘內容 | 保存試聽檔、紀錄真實時長與成本 |
| AT-15 | 目前 Windows 開發環境；PyInstaller onedir | 執行 `DreamStory.exe --self-check` 並啟動 GUI；Mock 端到端由本機自動化測試套件驗證 | self-check exit code 0、GUI 程序存活至少 8 秒；Mock E2E、單元與整合測試通過，且無外部 API 呼叫 |

## 測試可判定性
- AT-13 Mock 應使用可控假語音時長，避免將模擬結果當真實語速證據。
- 故事「柔和、適合入睡」為人工聽感驗收：同一段由實際使用者評估舒適度、自然度、停頓、刺激程度；自動檢查不能替代。
- 真實 API 測試預設關閉，只有設定 `RUN_LIVE_TESTS=1` 且有金鑰才可執行。

## Definition of Done
**A–D 原型 DoD：** P0 單元／整合／E2E 測試通過、無明文金鑰、Mock E2E 成功，且本機打包 EXE self-check 與 GUI 啟動驗證通過。乾淨 Windows 部署驗證為正式發布前選用測試，不阻擋目前開發。**正式 v1 DoD** 另須完成真實 TTS 試聽核准、已知限制與實際費用記錄；不得以 Mock 結果代替階段 E 證據。

## 長篇與匯入驗收
必須通過 `14-existing-story-longform.md` 中 IMPORT-01 至 IMPORT-08 的 Mock 驗收案例。
