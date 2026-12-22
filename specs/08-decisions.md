# 已確認決策（RC5）

> **現況對齊（2026-12-22，HEAD `b100881`）**：下表 D-01～D-10 為早期決策歷史，多項已被後續決策取代，**以本段與較新 specs 為準**。現行決策：TTS 三 provider，Gemini 為主力（使用者確認付費例外）、Azure 為手動選用的 F0 免費／發音校正後備、mock 離線測試（取代 D-05「正式 TTS 採 Azure」、D-06 與「Azure 預設仍為 Mock」）；GUI 單頁、預設語速 0.8、背景音樂預設開（取代 D-08）；聲線 Azure 三聲線可選、Gemini 預設 Achernar（D-10 已定案方向）；設定時長為參考值；生成流程 `plan-review-v9`（取代 N-10 的 v5）；四階段比例 20/45/25/10 為創作指引。未決事項段多已解決（Azure F0 已建立、真實合成已實測），以 MEMORY／較新 specs 紀錄為準。

| ID | 決策 | 狀態 |
|---|---|---|
| D-01 | Windows x64 / Python 3.12 / Tkinter / 私人使用 / MP3 | CONFIRMED |
| D-02 | LLM 使用 OpenAI-compatible API，Base URL `https://llm-share.duotify.com/v1`，模型 `deepseek-v4.1-flash` | CONFIRMED |
| D-03 | 認證採 Authorization: Bearer API Key，金鑰不得寫入 JSON/日誌 | CONFIRMED |
| D-04 | LLMShare 為既有月租，超額停用；每篇新增按次費用上限 NT$0（不含月租） | USER-CONFIRMED，實際錯誤碼與帳務側硬限制待整合驗證 |
| D-05 | 正式 TTS 採 Azure Speech；帳號申請與真實 TTS 驗證延後 | CONFIRMED |
| D-06 | 第一階段用 Mock TTS，不以 edge-tts 取代正式 Azure 設計 | CONFIRMED |
| D-07 | Ollama 暫不納入 v1 實作 | CONFIRMED |
| D-08 | GUI 預設 15 分鐘、語速 90%、無背景音、無人工中途確認 | PROVISIONAL |
| D-09 | FFmpeg onedir 隨附，須檢查授權與來源 | PROVISIONAL |
| D-10 | Azure 聲線預設 HsiaoChen 候選，需試聽後確認 | PENDING |

**未決事項**：Azure 訂閱/F0 額度/區域、實際聲線及計費；LLMShare API JSON 相容性與額度錯誤回應；FFmpeg 授權；實際 MP3 長度與音質驗收。這些不阻擋 Mock 階段。

## 新增決策：故事來源及長度
既有故事支援貼上及 TXT；預設直接朗讀，可選 AI 修飾；短篇與長篇均支援，不設固定字數或時間上限。實際受磁碟、API 單次限制與訂閱額度制約。

## Azure Speech Key 管理決議（2026-10-22）
- Gate #1 與 Gate #2 已核准本機實作和離線驗證；真實 Azure API、資源建立、commit 與發布不在授權內。
- Azure TTS 預設仍為 Mock。使用者明確觸發連線測試或 Azure TTS 後才允許連線；每篇 TTS 前必須確認 F0 且仍在免費額度，費用未知即停止。
- 舊 Key 來源順序及 Credential Manager 核准紀錄保留於規格 17／18；本次現行決策改為設定指定的使用者環境變數，且不管理既存 Credential Manager 項目。Key 不得寫入明文檔案或打包產物。

## 故事、設定與歷史改版決議（2026-10-22）

- 故事與語音採兩步驟；生成草稿以工作 manifest 為單一來源，使用者可編輯後再產生語音。已保存草稿的恢復不得重呼叫 LLM。
- Credential Manager 方式全面捨棄：程式不讀寫、清除或遷移現有值；金鑰使用可設定名稱的 Windows 使用者環境變數，設定 JSON 只記變數名稱。使用者層值可由同一 Windows 使用者下的程序讀取，是採此方案後的殘餘風險。
- 時長候選預設 10、15、20，允許使用者設定正整數清單；聲線候選預設 `zh-TW-HsiaoChenNeural`，可由 Azure `zh-TW` 清單取得或手動新增。
- 模型清單載入與 LLM 連線測試均僅操作 `/models`；新故事生成仍遵守逐次遠端授權與 NT$0 政策。
- 單筆工作刪除必須經確認，只刪工作資料夾及 manifest 指定輸出檔，保留共享快取；歷史工作與輸出資料夾操作分開。

## 發音覆寫決策（2026-10-22）

- 首輪候選由既有 OpenAI-compatible LLM 提供，不新增字典依賴；候選只供人工確認。模型不提供可信 offset，服務端只在核心文字區間內唯一比對引用與目標字後保存位置。
- Job manifest schema v2 使用 source-text SHA-256 及 Python code-point `[start, end)`；v1 工作載入時補空發音欄位，不作批次遷移。
- TTS 只使用明確確認的注音覆寫。Azure 使用 SAPI 注音 phoneme；provider、segment 與 cross-job cache 共用有效覆寫 digest 及 transform version。
- 長篇分析採有 context/core 邊界的專用 chunk；每個區塊與每次重試均重驗一次性主機與 NT$0 授權，拒絕或取消後不送下一區塊。
- 完成工作校正以獨立 parent/child job 保存；只重合成受影響片段，若來源 WAV 不足以安全重用則先確認完整範圍。真實 API 與聽感驗收仍須另外明確核准。

## 睡前敘事品質決策（2026-12-17，Phase 1）

| ID | 決策 | 狀態 |
|---|---|---|
| N-01 | 維持既有核心流程（規劃 → 寫作 → 架構審查 → 最多兩輪修稿 → 可編輯草稿）；成語一般模式仍查證典故 | CONFIRMED |
| N-02 | 修稿必須收到「緊接的上一版完整稿」與審查理由，不再只傳理由；修訂快取鍵含該前稿的確定性摘要 | CONFIRMED（B1） |
| N-03 | 四階段比例 15/45/25/15 僅為創作指引；程式只驗證階段順序與完整性，不以百分比退件 | CONFIRMED（B2） |
| N-04 | `small_problem` 僅在 small_problem 模板必填；`peak_position`／`resolution_position`／`refrain` 可空，位置只驗 `0 < v ≤ 1` 與「解決不早於高峰」 | CONFIRMED（B2） |
| N-05 | 睡前角色數量不限（0／1／多位）；一般成語保留既有上限與史實政策 | CONFIRMED（B2） |
| N-06 | 「的」密度、長句、重複句只作診斷，不進入修稿理由、不單獨退件；開頭 meta 免責仍屬實質缺陷 | CONFIRMED（B2） |
| N-07 | 成語睡前寓意在 winding_down 以一句自然的話帶出，ending 只做安頓；planner／writer／reviewer／guardrail／formatter 五處一致 | CONFIRMED（B3） |
| N-08 | 寫作提示詞改為正向創作知識（世界、專屬感官、情感以動作呈現、朗讀韻律、故事專屬性），不再堆疊禁令 | CONFIRMED（B3） |
| N-09 | 審查定位為故事編輯：實質缺陷才 NEEDS_REVISION，每輪優先 2–3 項；重大安全／史實／契約缺陷不受數量上限；不新增 SUGGESTION 狀態 | CONFIRMED（B3） |
| N-10 | `GENERATION_FLOW_VERSION = plan-review-v5`、`IDIOM_BEDTIME_PROMPT_VERSION = idiom-bedtime-v2`；`prompt_version=v3` 的 pacing 語意不變 | CONFIRMED（B3） |
| N-11 | 舊 manifest／舊 plan／舊快取／舊音訊保留不遷移；重試既有 plan 不重新規劃、不額外付費 | CONFIRMED（B1–B3） |
| N-12 | 敘事品質與聆聽品質以真實稿件判定；2026-12-17 使用者實聽新版後確認符合期待（A/B 對照未執行） | CONFIRMED（使用者實聽） |

範圍界線：不新增 StoryPlan 欄位、模板 enum、品質評分 schema、Agent 或 LLM 呼叫；不改 TTS／SSML／BGM／Provider／pacing policy／UI。Phase 2（新欄位與模板）與 Phase 3（TTS、配樂、固定晚安語）維持 NO-GO。
