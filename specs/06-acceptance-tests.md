# 驗收與測試計畫

## 故事時長估算統一與 TTS 校準補充驗收（2026-11-22）

| Case ID | 前置 | 步驟 | 預期 |
|---|---|---|---|
| PACE-01 | Fake LLM | 原創模式 15 分鐘、rate 1.00 生成 | prompt 目標為 250 cpm 換算值（3750 字），範圍 3188–4313 |
| PACE-02 | Fake LLM | 成語模式同條件生成 | 與 PACE-01 相同的 250 目標與 ±15% 範圍 |
| PACE-03 | 直接呼叫 | rate 0.80／0.90／1.00 × 1／5／15／60 分鐘 | 目標為 `ceil(min*60*250*rate/60)`，上下界向外取整 |
| PACE-04 | 已保存 v2 草稿 | 恢復並重試 | 仍載入 `story_v2.txt` 與 180 目標；不重呼叫 LLM |
| PACE-05 | v3 草稿 | 建立故事快取鍵 | 含 `generation_rate` 與 `pacing_policy=pacing-v2`；與同條件 v2 鍵不同 |
| PACE-06 | v1／v2 舊工作 | 建立故事快取鍵 | 識別 dict 與改版前位元級相同；舊快取仍可命中 |
| PACE-07 | 已生成分鏡 | 編輯草稿 | 分鏡失效；重新產生後版本為 `v2:pacing-v2` 且以新 SHA-256 綁定 |
| PACE-08 | 舊 v1 分鏡 | 以相同故事驗證 | 仍通過（不因版本字串被拒） |
| PACE-09 | 校準樣本 < 10 筆 | 產生報告 | 該組 `INSUFFICIENT_DATA`；`candidate_applied=false` |
| PACE-10 | Mock／重複／雜湊不符樣本 | 產生報告 | 全部列入排除原因，不進入統計；同一成品複製到多個資料夾仍視為重複 |
| PACE-11 | 報告輸出 | 檢查 JSON | 不含故事全文、金鑰或絕對路徑 |
| PACE-12 | 任意有效故事 | 產生語音 | 實際時長仍由 ffprobe 記錄；字數偏差不拒收、不重生 |

## 成語典故故事模式補充驗收（2026-11-22）

| Case ID | 前置 | 步驟 | 預期 |
|---|---|---|---|
| IDIOM-01 | Fake LLM + Stub 來源 | 選擇成語模式，輸入「守株待兔」，按生成 | 先保存 research 快照，再產生草稿，停在 `DRAFT_READY` |
| IDIOM-02 | Stub 來源 | provider 回傳來源且標題相符、無 uncertainties | 查證狀態 `VERIFIED`；審查可為 `PASS` |
| IDIOM-03 | 無來源 provider | 生成成語故事 | 研究 `UNVERIFIED`，審查不得為 `PASS` |
| IDIOM-04 | Fake LLM 回傳含網址／分鏡標籤 | 解析成語故事 | `StoryQualityError`，文字不進入 TTS |
| IDIOM-05 | 成語故事僅 1 段、無 phase、1 位角色 | 解析並審查 | 通過結構驗證，不因睡前節奏被拒 |
| IDIOM-06 | 字數遠低於建議範圍 | 生成並審查 | 仍保存草稿，不觸發字數重生成 |
| IDIOM-07 | 已存草稿 | 編輯文字 | 分鏡與審查狀態清除；舊分鏡不再是最新版本 |
| IDIOM-08 | 已生成分鏡 | 匯出 Markdown | 檔案含場景 ID、順序、文字、畫面、人物、動作、音效、預估時間 |
| IDIOM-09 | 同主題不同 story_kind | 比較故事快取鍵 | 原創與成語不相容，不共用快取 |
| IDIOM-10 | 同一成語不同 research_digest | 比較快取鍵 | 不共用快取 |
| IDIOM-11 | 舊 manifest（無 story_kind） | 讀取 | 視為原創；歷史顯示「原創」 |
| IDIOM-12 | 原創睡前故事 | 生成並驗證 | 四階段節奏與 2–4 角色規則不變 |

## 測試分層
- Unit：Schema、快取鍵、分段、時長判定、狀態轉換、錯誤分類。
- Integration：Fake LLM + Fake TTS + 假音檔 + FFmpeg；完全離線可執行。
- Contract：Adapter 與真實服務之最小測試（需要明確開啟、預算上限）。
- E2E：在目前 Windows 開發環境，以 Mock 驗證一鍵產生及 MP3 輸出；打包 EXE 的啟動驗證也在此環境執行。必要驗收不依賴 Sandbox、Hyper-V、WSL 或虛擬機。

| Case ID | 前置 | 步驟 | 預期 |
|---|---|---|---|
| AT-01 | Mock | 輸入「森林裡的小狐狸」，15 分鐘，按產生 | 產生完整 manifest 與可解碼 MP3 |
| AT-02 | Mock | LLM 回傳無效 JSON | 驗證失敗、有限重試、顯示錯誤 |
| AT-02b | Mock | 音訊輸出時長／格式驗證失敗 | manifest 保存 error_code + error_detail，GUI 彈窗顯示錯誤代碼、說明與實測／預期數據 |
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
| AT-13 | Mock | 實際音檔時長分別短於及長於目標 15% | 兩種情況均可產生有效 MP3，manifest 記錄 ffprobe 實測時長；不因時長偏差顯示提示或阻擋輸出 |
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

## Azure Speech Key 管理補充驗收
| Case ID | 情境 | 輸入/操作 | 預期 |
|---|---|---|---|
| AZ-01 | 使用者環境變數憑證 | 設定環境變數名稱並載入 | Key 僅由指定環境變數取得；設定檔只保存名稱，不讀寫、清除或遷移 Credential Manager |
| AZ-02 | Key 管理 | 設定頁儲存／清除 Key | 儲存只寫 Windows User scope 並立即更新程序；清除只處理 User scope 與程序環境 |
| AZ-03 | 缺少 Key | 指定環境變數未設定或清除後執行 Azure 工作 | UI 提示缺少指定變數並停止；不顯示手動 Key 輸入，不送出 Azure request |
| AZ-04 | 驗證失敗 | Azure stub 回 401/403 | 產生安全錯誤，不提示或重試替換 Key，也不重複送出合成 request |
| AZ-05 | GUI 金鑰保護 | 檢查遮罩、顯示、儲存及清除 | 預設遮罩；可切換顯示；設定 JSON、manifest、日誌與錯誤文字不含 Key |
| AZ-06 | Secret containment | fake sentinel 掃描 log、例外、JSON、manifest、cache、WAV/MP3 與封裝輸入 | sentinel 只出現在 fake transport 的 Azure Speech header |
| AZ-07 | No live call | 全單元與 GUI 整合測試 | fake credentials/transport；不連線 Azure；Mock provider 零網路請求 |

## 主題、設定、歷史改版補充驗收（2026-10-22）

| Case ID | 情境 | 預期 |
|---|---|---|
| DS-01 | 設定 v1 載入為 v2 | 載入舊版設定 | 保留非機密設定並移除 Credential Manager selector 語意；不讀取舊 Key 或寫入新 Key |
| DS-02 | 設定變數名稱與儲存 Key | 輸入合法名稱及 Key 並儲存 | 名稱通過驗證；Key 寫入 Windows User scope 並立即生效於目前程序；設定檔只存名稱 |
| DS-03 | 清除已儲存 Key | 執行清除 | 只清除 Windows User scope 與目前程序值；不觸碰 Machine scope 或 Credential Manager；提示同名 Machine 值於重啟後可能再次取得 |
| DS-04 | 取得模型清單／連線測試 | 兩者僅請求 `/models`；清單載入成功更新選項，失敗保留原選項；連線測試不呼叫故事生成 |
| DS-05 | 自訂時長清單 | `10| 15 |20` 解析為有序不重複正整數；空清單、非整數、零或負數拒絕儲存 |
| DS-06 | 更新聲線候選 | Azure 清單只列 `zh-TW`；手動聲線 ID 可加入候選；測試使用 fake transport |
| DS-07 | 生成故事文字 | LLM 被明確呼叫一次，寫入工作 manifest 並停在 `DRAFT_READY`；尚無 TTS 或輸出音檔 |
| DS-08 | 編輯草稿後產生語音 | manifest 保存編輯稿；TTS 不再呼叫 LLM，使用編輯後分段及文字雜湊 |
| DS-09 | 失敗／恢復及編輯後重試 | 已保存草稿的恢復不呼叫 LLM；變更草稿不重用不匹配的段落音訊 |
| DS-10 | 貼上與 TXT 匯入回歸 | rights gate、原始來源保存、DIRECT/POLISH 行為維持，且不走主題生成流程 |
| DS-11 | 歷史工作／輸出資料夾按鈕 | 各自開啟預期位置；輸出缺失時不改開工作資料夾 |
| DS-12 | 刪除工作 | 取消確認不變更資料；確認後只移除 job 目錄和 manifest 指定輸出檔；活躍工作拒刪、共用 cache 保留 |
| DS-13 | 刪除安全與部分失敗 | 注入路徑外、symlink/reparse、共享快取及刪除失敗 | 不刪不安全目標或共用快取；部分失敗顯示失敗路徑並保留可重試的歷史 manifest |

以上測試以 stub、假環境變數及 fake HTTP transport 執行，不呼叫真實 LLM/Azure API；完整驗證需另新增日期化報告，不覆寫既有報告。

## LLM 失敗診斷補充驗收（2026-11-19）

| Case ID | 情境 | 預期 |
|---|---|---|
| LDIAG-01 | 模擬 401/403、429 速率/額度、5xx、模型不支援 | UI/manifest 保存安全分類、模型、狀態/允許錯誤碼、request ID、逐次結果與耗時；重試行為維持既有契約 |
| LDIAG-02 | 模擬網路/TLS、socket/連線階段 timeout、整體 deadline timeout；stub 回應延遲超過 connect timeout 但仍在整體 deadline 內 | 分類可辨識且不包含 host、例外原文、憑證內容；不把 socket timeout 宣稱為純 TCP connect timeout；延遲回應仍可成功完成；HTTPS handler 保留標準憑證與主機名稱驗證 |
| LDIAG-03 | 模擬格式錯誤、finish_reason refusal/content_filter、message.refusal | 分別呈現 INVALID_LLM_OUTPUT 與 CONTENT_REJECTED；不保存回應本文 |
| LDIAG-04 | provider message/header 注入 fake API Key、prompt、故事文字 sentinel | 原始 message/body/headers 不進 manifest、UI 或 exception；僅 allowlist provider code/request ID 可保存 |
| LDIAG-05 | 載入 schema v1/v2 舊 manifest 及新診斷 manifest round-trip | 舊工作 diagnostics 缺省且照常讀取；新診斷欄位受 schema 驗證 |
| LDIAG-06 | UI 顯示有/無診斷的工作錯誤 | 有診斷顯示安全純量；舊 manifest 沿用既有錯誤文案，不顯示 provider 原始訊息 |
| LDIAG-07 | 失敗生成工作重試成功 | 重試前清除舊錯誤診斷；成功草稿不殘留前次失敗資訊 |

以上案例只使用 loopback stub、假 opener 與 fake credentials，不呼叫真實 LLM/Azure API。

## 睡前敘事品質補充驗收（2026-12-17）

範圍與決策見 `specs/35-bedtime-narrative-quality.md`；測試證據見 `docs/validation/2026-12-17-bedtime-narrative-quality.md`。

| Case ID | 情境 | 預期 |
|---|---|---|
| BNQ-01 | 連續三輪修稿，Fake 依序回傳 A、B、C | 第 1 輪 `previous_draft` 為 None；第 2 輪只含 A、第 3 輪只含 B；不重送更早稿 |
| BNQ-02 | 原創與成語寫作 prompt 組裝 | 兩者皆含完整前稿與審查理由；成語一般／睡前各維持自己的模式規則；首稿不含前稿區塊 |
| BNQ-03 | 修訂快取識別 | 同 base／attempt／notes、不同前稿 → 不同鍵；相同前稿穩定命中；無前稿時與舊鍵逐位元相同 |
| BNQ-04 | 零衝突模板（goodnight_tour／circular_repeat／go_and_return） | 可無 `small_problem`、無位置、無 `refrain` 仍為合法規劃；`small_problem` 模板仍必須有小問題 |
| BNQ-05 | 0／1／7 位角色與 80/10/5/5 階段比例 | 不退件；非法角色元素、亂序或缺漏階段仍報錯，不得 PASS |
| BNQ-06 | 純文字統計（的密度／長句／重複句）與開頭 meta | 統計不進入修稿理由、不單獨退件；開頭 meta 仍觸發修稿 |
| BNQ-07 | 成語睡前五層一致性 | planner／writer／reviewer／guardrail／formatter 皆指向 `winding_down` 帶出、`ending` 安頓 |
| BNQ-08 | 一般成語隔離 | 不套睡前規劃、仍查證、未查證不得 PASS；bridge 與現代例子保留 |
| BNQ-09 | 舊資料 | 舊 manifest、舊 plan（含 0.9 位置）、無 music、匯入／編輯無 `phase` 文字皆可載入並執行 |
| BNQ-10 | 版本與快取 | `plan-review-v5` 與 v4 鍵不同；舊 job 重試沿用原 plan、`plan_calls` 為 0 |
| BNQ-11 | prompt 白名單與打包 | 磁碟 prompt 檔與白名單一致；`DreamStory.spec` 以目錄整包帶入 |
| BNQ-12 | 審查合約與呼叫上限 | JSON 合約不變、無 SUGGESTION；原創 7／成語睡前 7／成語一般 8 不變 |

以上全部使用 Fake／stub 與本機 HTTP stub，不呼叫真實 LLM／Azure API。Narrative 與 Listening Validation 已由使用者於 2026-12-17 實聽新版驗收通過；正式新舊 A/B 對照未執行（NOT RUN），不得宣稱完成。