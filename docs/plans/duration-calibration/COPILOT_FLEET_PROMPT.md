# Copilot CLI Fleet 任務：DreamStory 時長估算統一與 TTS 校準

## 任務執行

在目前 DreamStory 專案工作樹中，依同目錄的 [FORMAL_PLAN.md](FORMAL_PLAN.md) 執行「故事時長估算統一與 TTS 校準」。**可使用 Copilot CLI Fleet，最多 4 個子代理，平行處理互不衝突的工作。** 本任務為既有程式的最小增量修改，禁止另建新專案或重新實作成語故事模式。

目標是：讓**新工作**的原創／成語故事生成、草稿估算與成語分鏡，使用同一個 **250 字／分鐘（rate=1.0）暫定 fallback**；保留日後利用真實 Azure TTS 成品校準的能力，但首版只做離線觀測與候選係數報告。250 並未被實測證明最佳，不得宣稱已校準。

## 先完成 Repo 檢查

先完整閱讀：
- \`README.md\`、\`CHANGELOG.md\`、目前工作樹 Git 狀態。
- \`specs/07-agent-instructions.md\`、\`specs/08-decisions.md\`、\`specs/24-story-duration-generation.md\`、\`specs/25-story-duration-generation-plan.md\`、\`specs/27-idiom-story-mode.md\`、\`specs/28-idiom-story-mode-plan.md\`。
- \`app/tts/duration.py\`、\`app/story/validation.py\`、\`app/story/prompts.py\`、\`app/story/storyboard.py\`。
- \`app/gui/main_window.py\`、\`app/gui/job_runner.py\`、\`app/core/cache.py\`、\`app/core/manifest.py\`、\`app/models.py\`、\`app/audio/processor.py\`。
- \`prompts/story_v1.txt\`、\`prompts/story_v2.txt\`、\`prompts/idiom_story_v1.txt\`、相關 \`tests/\`、\`scripts/check.ps1\`、打包／self-check 設定。

以**當下工作樹**為準，尊重未提交的修改；若與方案描述不同，調整實作細節，但不可擴大產品需求。若已具備某項功能，測試確認即可，不重複開發。

## 正式技術決策

1. 保留 \`count_speech_chars()\` 原有非空白字元計數、既有 0.80～1.00 rate、正整數分鐘、不設固定總字數上限，以及生成字數 ±15% **軟性**範圍。
2. 統一 \`story_generation_char_targets()\`、\`estimate_speech_seconds()\`、\`chars_for_seconds()\` 與成語分鏡估時的**新工作 pacing-policy 來源**；不要建立另一套相同公式。
3. 新工作 fallback 從生成原本的 180 改為 250 cpm；實際播放時間仍以 \`ffprobe\` 為準。不因字數或時長偏差自動重生、拒收故事或重合成。
4. **版本相容是 BLOCKER：** 必須辨識 180 舊生成政策及 250 新政策，更新新工作的 prompt／policy 版本或等價 cache identity；不能只改全域常數而命中舊快取。保留舊 v1/v2 與成語工作的 manifest、prompt、cache、編輯稿及音訊的還原語意；不得清除舊快取、重新生成已保存草稿。
5. 檢查 \`app/story/storyboard.py\` 的 250 cpm 估算與故事 SHA-256 綁定；修改草稿仍必須使分鏡失效；勿讓新舊估時版本混淆。
6. 只建立**本機離線、觀測優先**的 TTS 校準能力：可驗證的 \`voice_id/rate/text_sha256/char_count/audio_duration_sec\` 配對，依 voice+rate 分組統計實際 effective CPM、資料量、中位數、離散度及相對估時誤差。
7. 每組至少 10 筆**獨立、可信**工作且涵蓋兩種時長區間，才可提出候選係數；不足時回報 \`INSUFFICIENT_DATA\`，所有新工作仍使用 250 fallback。
8. **首版不啟用候選係數**；即使樣本足夠也只輸出可重現報告與固定 250 的比較。未來要啟用需新的正式決策與驗證。不同 rate 不直接混為同一實測語速，回推 rate=1.0 只能標示線性近似。
9. 排除 Mock 提示音、無可驗證全文的成品、失敗或不完整音訊、背景音／長靜音影響者、不完整局部修音、重複樣本；不得用 Mock 測試資料聲稱真實 TTS 已校準。
10. 校準報告不輸出故事全文、金鑰、私人絕對路徑；不批次覆寫使用者舊 manifest／檔案，也不新增資料庫、雲端服務或大型監控／Agent 框架。

## Copilot Fleet 平行分工

**主代理（負責整合）：** 先確立共用 pacing-policy 介面、資料契約、檔案 ownership、SDD Gate；組織平行作業及最後驗收。所有子代理都不能自行推進不被允許的 Gate。

- **子代理 A／計算契約：** 主責 duration policy、生成提示版本／快取隔離、模型相容與公式測試；主要擁有 \`duration.py\` 及其相關契約。
- **子代理 B／校準資料：** 主責獨立只讀樣本抽取、可信性篩選、去重、分組統計、報告及其測試；優先新增獨立模組，不碰 A 的檔案。
- **子代理 C／GUI＋分鏡：** 主責 GUI 朗讀預估、TTS 前提示與成語分鏡估時／版本一致性；使用主代理已確立的公共介面。
- **子代理 D／獨立審查：** 主責 SDD 追溯、舊版工作／快取／安全回歸、全套測試及驗收缺口；不搶寫 A/B/C 文件。

唯讀盤點、獨立模組與測試可平行；涉及公共接口需先確認後寫入。Fleet 無法隔離時改串行，不可兩個代理覆寫同一檔案、無限循環修改或大量建立無關 Issue。

## SDD 與授權（嚴格遵守）

規格 24／25 已核准的歷史紀錄不可覆寫；新建後續「故事時長估算統一與校準」規格和實作計畫，依 Repo 現行 SDD/Gate 流程處理。**本文件是一份執行方案，不是假造的 Gate 核准紀錄。**

使用者希望一般技術選擇由 Fleet 自行處理且不中途詢問；如現行規則**明確要求另一個人工核准 Gate**，只能做到該 Gate 允許的最高進度，集中列出阻塞，不得自行繞過、宣稱已核准或無限等待。

允許在現行 Gate 授權範圍內本機編輯、Fake／Mock／Stub 測試、文件同步。**禁止未另行授權的真實 Azure/LLM 呼叫、額外費用、Push、Merge、正式發布與雲端帳戶操作。** 本次已由 ChatGPT 上傳這兩份計畫文件到 GitHub，不代表 Fleet 獲得推送未來程式碼的權限。

## 實作流程

Phase 0. 唯讀盤點公式、依賴、真實與 Mock 音訊資料差異，以及 Git 未提交內容。  
Phase 1. 建立新 SDD 規格／計畫、需求追溯與 Gate 紀錄；不變更舊 APPROVED 文件。  
Phase 2. 完成合法範圍內的 250 fallback policy、生成 prompt／cache 新舊區隔及 GUI／分鏡相容。  
Phase 3. 完成離線校準讀取、篩選、分組統計及使用說明；沒有真實資料時回 \`INSUFFICIENT_DATA\`。  
Phase 4. 依 Gate 允許範圍執行 Fake／Mock／Stub 單元、整合、E2E、self-check 與必要建置檢查。  
Phase 5. 整理實際變更、測試紀錄、剩餘風險與可追溯報告。

## 必做驗收

- 原創／成語兩模式以相同時長、rate 使用 250 fallback，維持 ±15% 軟性建議，不新增任何字數上限。
- 0.80、0.90、1.00 rate；1、5、15、60 分鐘；取整與較大整數時長有單元測試。
- 草稿估算、分鏡估時與生成政策一致；TTS 實際時長仍由 ffprobe 測量。
- 新 250 生成不錯誤命中舊 180 cache；舊 manifest、prompt、草稿、音訊及分鏡可恢復，已保存草稿不再呼叫 LLM。
- 真實樣本篩選拒絕 Mock、重複、未知文字版本、不可證明音訊配對及不完整素材。
- 依聲線／rate 獨立統計；不足 10 筆顯示 \`INSUFFICIENT_DATA\`；不把模擬資料的統計當真實校準。
- FFprobe 與現有音訊、逐次遠端授權、NT$0 政策不退化；不得為時長偏差增加自動重生。
- 每項測試報告實際命令與 PASS／FAIL／SKIP／NOT RUN；記錄環境限制，不得虛報執行。

## 最終輸出

1. 檔案變更清單、規格與 AC 追溯。
2. 公式／基準／版本／快取差異與回退方式。
3. 可信樣本選取規則、校準報告使用方法和實際資料充足狀態。
4. pytest／self-check／建置命令及實際結果。
5. 舊版工作／快取／分鏡／安全相容性證據。
6. 未完成項目、被 Gate 阻塞的工作、是否有真實 API 或費用。

禁止以未執行或模擬的測試結果宣稱真實 TTS 精準度已改善。以可離線驗證、低風險且可回退的實作為優先。
