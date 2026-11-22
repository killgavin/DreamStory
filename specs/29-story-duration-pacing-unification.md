# 故事時長估算統一與 TTS 校準規格

> 分類：S2（跨資料契約、快取識別、生成提示、GUI 與分鏡）  
> 範圍：既有 DreamStory 的時長估算統一與離線 TTS 校準觀測  
> 對應需求來源：`docs/plans/duration-calibration/FORMAL_PLAN.md`、`docs/plans/duration-calibration/COPILOT_FLEET_PROMPT.md`  
> Workflow State：Specification DRAFT（使用者以本次整體開發授權要求立即實作；本文件不冒充已核准紀錄）

## 1. 背景

DreamStory 目前混用兩個語速基準：故事生成提示採 180 字／分鐘（`STORY_GENERATION_CHARS_PER_MINUTE`），草稿朗讀預估與成語分鏡估時採 250 字／分鐘（`DEFAULT_CHARS_PER_MINUTE`）。同一部作品在「指定時長 → 生成目標字數 → 草稿預估 → 分鏡估時」之間因此出現系統性落差。

規格 24／25 核准的 180／250 並存是歷史決策，已記錄且不得覆寫。本次以**後續規格**記錄變更，並明確區分「暫定 fallback」與「已實測校準」。

## 2. 目標

1. 新工作的原創故事生成、成語故事生成、草稿朗讀預估與成語分鏡估時，共用同一個可替換的 pacing policy，暫定 fallback 為 250 字／分鐘（rate=1.0）。
2. 舊工作（v1／v2 原創、舊成語）維持 180 生成基準與既有 manifest／prompt／cache／草稿／音訊語意。
3. 新增本機離線、觀測優先的 TTS 校準能力，可產生可重現的中位數／離散度／誤差報告；首版不啟用候選係數。
4. 不新增雲端服務、資料庫、Agent 框架、付費 API、自動重生或自動重合成。

## 3. 現況（實作前已驗證）

- `app/tts/duration.py` 提供 `count_speech_chars`（非空白字元）、`estimate_speech_seconds`、`chars_for_seconds`、`duration_gap`、`story_generation_char_targets`。
- `story_generation_char_targets()` 預設 `chars_per_minute=180`；`DEFAULT_CHARS_PER_MINUTE=250` 用於草稿預估與分鏡。
- `app/story/validation.py` 的 `story_generation_prompt()` 只支援 v1／v2；`idiom_story_generation_prompt()` 固定載入 `idiom_story_v1.txt` 且共用 180 基準。
- `CrossJobCache.story_key()` 僅在 PROMPT/GENERATE 且 `prompt_version == "v2"` 時加入 `generation_rate`；`processor_version` 固定 `story-validation-v1`。
- `app/story/storyboard.py` 以 `DEFAULT_CHARS_PER_MINUTE` 硬編碼估時，`STORYBOARD_VERSION="v1"`，以故事朗讀文字 SHA-256 綁定。
- 工作 manifest 為 schema v2；`JobRequest.from_dict()` 對缺少 `prompt_version` 的舊檔補 `"v1"`。
- `app/audio/processor.py` 以 `ffprobe` 量測實際音訊時長，是唯一權威來源。

## 4. 功能需求

| ID | 需求 |
|---|---|
| REQ-001 | 建立單一 pacing policy 介面，攜帶版本識別與基準 cpm；所有新工作的生成目標、草稿預估、分鏡估時必須透過它取得，不得另建相同公式。 |
| REQ-002 | 新工作的暫定 fallback 為 250 cpm（rate=1.0）；不得對外宣稱已實測校準或最佳化。 |
| REQ-003 | 舊版 v1／v2 原創與舊成語（`idiom-v1`）工作維持 180 生成基準；新工作使用新的 prompt／policy 版本識別，使其不命中舊 180 故事快取。 |
| REQ-004 | 不得清除舊快取、不得批次改寫舊 manifest／prompt／草稿／音訊，不得重新生成已保存草稿（恢復草稿不呼叫 LLM）。 |
| REQ-005 | 保留 `count_speech_chars` 的非空白字元計數、0.80～1.00 rate 範圍、正整數分鐘、不設固定總字數上限，以及生成字數 ±15% 的**軟性**範圍。 |
| REQ-006 | 字數或時長偏差不得拒收故事、阻擋有效輸出或觸發自動重生；實際播放時間仍以 `ffprobe` 為準。 |
| REQ-007 | 成語分鏡繼續與故事朗讀文字 SHA-256 綁定；草稿修改必須使分鏡失效；新舊分鏡的時間版本必須可區分或安全重建。 |
| REQ-008 | 提供離線、只讀的校準樣本抽取：可驗證 `voice_id`／`rate`／`text_sha256`／`char_count`／`audio_duration_sec` 配對，依 voice+rate 分組統計。 |
| REQ-009 | 每組至少 10 筆獨立可信樣本且涵蓋至少兩個時長區間，才可提出候選係數；不足時回報 `INSUFFICIENT_DATA`，新工作仍使用 250。 |
| REQ-010 | 首版不啟用候選係數；即使樣本足夠也只輸出可重現報告與固定 250 的比較。不同 rate 不得逕自混算；回推 rate=1.0 僅標示線性近似。 |
| REQ-011 | 校準排除 Mock 提示音、無可驗證全文、失敗或不完整音訊、背景音／長靜音影響、不可追溯局部修音與重複樣本。重複判定必須以文字 SHA-256＋音訊 SHA-256＋voice／rate／prompt 版本為準，不得以工作資料夾數量計數；長靜音必須來自實際偵測並持久化的觀測記錄。 |
| REQ-012 | 校準報告不得輸出故事全文、金鑰、秘密或私人絕對路徑；不得新增資料庫、雲端服務或大型監控框架。 |

## 5. 非功能需求

- 可回復性：只還原本次程式、prompt、建置清單與文件即可回退；舊快取與舊 prompt 保留。
- 可測試性：全部以 Fake／Mock／Stub 與臨時目錄驗證，測試不得清空或改寫使用者既有工作資料。
- 決定性：校準統計與分鏡輸出必須可重現（無隨機、無時鐘依賴於輸出內容）。
- 零成本：不得因本功能產生任何真實 Azure／LLM 呼叫或費用。

## 6. 版本與快取契約

| prompt_version | 故事類型 | pacing policy | 生成基準 | 分鏡版本 |
|---|---|---|---|---|
| `v1` | 原創 | `pacing-v1` | 180 | `v2:pacing-v1` |
| `v2` | 原創 | `pacing-v1` | 180 | `v2:pacing-v1` |
| `v3`（新工作預設） | 原創 | `pacing-v2` | 250 | `v2:pacing-v2` |
| `idiom-v1`（或舊檔缺省／`v1`／`v2`） | 成語 | `pacing-v1` | 180 | `v2:pacing-v1` |
| `v3` | 成語 | `pacing-v2` | 250 | `v2:pacing-v2` |

- 新工作由 `prompt_version="v3"` 作為快取識別區隔；PROMPT/GENERATE 且屬新政策時，故事快取另含 `generation_rate` 與 `pacing_policy`。
- 舊政策工作的快取識別與現行完全相同（位元級不變），確保舊快取仍命中。匯入文字工作（PASTE／TXT）不受故事 prompt 版本影響，其識別固定使用歷史預設值，避免升版後無法命中舊的匯入結果。
- 分鏡版本由 `v1` 升為 `v2:<pacing policy>`，如實記錄實際計時基準；舊 `v1` 分鏡仍可依故事 SHA-256 驗證，不因版本字串被誤判失效。

## 7. 校準樣本契約

每筆可用樣本必須能證明：工作／音訊唯一識別、`voice_id`、原始 `rate`、生成器／Provider 類型、實際送入 TTS 的完整文字與其 SHA-256 及字元數、對應最終音訊與 `ffprobe` 秒數、完成狀態與版本資訊，且文字與音訊同版完整。

統計：`effective_cpm = count_speech_chars(text) * 60 / actual_duration_sec`。輸出樣本量、獨立工作數、中位數、離散度、相對 250 的誤差中位數與 P90、偏差方向，以及分組狀態（`OK`／`INSUFFICIENT_DATA`）。候選係數一律 `candidate_applied: false`。

## 8. 非目標

- 不改寫已封存規格、歷史 APPROVED 紀錄或既有工作資料。
- 不新增 GUI 設定頁以手動覆寫 pacing，不新增跨聲線自動校準套用。
- 不改 Azure／LLM 授權、費用閘門、TTS provider、FFmpeg／ffprobe 驗證條件。
- 不以 Mock 資料聲稱真實 TTS 已校準。

## 9. 驗收條件

- AC-01：新原創／成語故事在相同時長與 rate 下產生同一套 250 fallback 字數與 ±15% 範圍。
- AC-02：草稿預估與分鏡時間依同一 pace policy；分鏡 SHA-256／失效規則維持正確。
- AC-03：rate 0.80／0.90／1.00、時長 1／5／15／60 分鐘與取整邊界測試通過。
- AC-04：歷史 v1／v2／成語工作可讀；保存草稿不重呼叫 LLM；新舊生成快取不互相污染，舊快取鍵位元級不變。
- AC-05：Mock、重複、缺失或無可靠文字／音訊配對樣本被排除；不足 10 筆回 `INSUFFICIENT_DATA`。
- AC-06：聲線與 rate 不混算；有足量可靠合成樣本時報告可重現中位數與誤差。
- AC-07：字數偏差不拒收、不額外重生；音訊時長仍由 `ffprobe` 紀錄。
- AC-08：離線測試無真實 API、無新增費用，列出 PASS／FAIL／SKIP 及執行證據。
- AC-09：沒有真實樣本時，不宣稱完成實際 TTS 校準或精準度改善。

## 10. 測試需求

- 單元：pacing policy 解析與公式、rate／時長／取整／大值、prompt 版本選擇、cache 識別、分鏡版本與失效、校準篩選與統計。
- 整合：離線工作流程（原創／成語）、草稿恢復不呼叫 LLM、音訊仍由 ffprobe 量測。
- 回歸：舊 v1／v2 manifest 讀取、舊快取鍵不變、舊分鏡仍可驗證。

## 11. 待決事項

- 是否在未來啟用校準候選係數：需新的正式決策與可重現驗證，不在本規格範圍。
- 真實 Azure TTS 樣本採集：需另外授權與費用確認，本次僅完成離線能力與 `INSUFFICIENT_DATA` 路徑。

## Workflow State

Specification: DRAFT
Plan: DRAFT
Implementation: IMPLEMENTED（依使用者本次整體開發授權；未冒充 Gate 核准紀錄；待使用者驗收）
