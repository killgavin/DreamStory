# 成語典故故事模式規格

> 分類：S2（跨資料契約、快取、LLM 提示、TTS 與 GUI）  
> 範圍：在既有 DreamStory 新增「成語典故故事」模式，與原創睡前故事共存  
> Workflow State：Specification DRAFT（本次由使用者以整體開發授權要求立即實作；本文件不冒充已核准紀錄）

## 1. 背景

DreamStory 目前只有「原創睡前故事」一種 LLM 生成政策：固定 20/40/25/15 節奏、2–4 位角色、低衝突探索式敘事。成語典故故事需要相反的約束：核心史實不可改動、人物與因果必須忠於原典、可容許更多角色、且不適用睡前節奏。若沿用同一驗證器，正確的成語故事會被節奏規則錯誤拒絕；若放寬共用驗證器，又會使睡前故事失去既有保護。

## 2. 目標

1. 使用者可在建立故事畫面選擇「原創睡前故事」或「成語典故故事」，只需輸入成語、時長與既有語音選項。
2. 成語模式先取得可追溯來源，再依來源創作兒童故事，並以獨立審查區分 PASS／NEEDS_REVISION／UNVERIFIED。
3. 重用既有時長換算、草稿編輯、TTS、發音校正、音訊驗證、工作歷史與快取機制。
4. 可依已保存故事版本產生、檢視與匯出動畫分鏡。
5. 原創睡前故事行為與舊 manifest 完全相容。

## 3. 現況（實作前已驗證）

- `StoryRequest`／`JobRequest` 已有 `duration_min`、`rate`、`prompt_version`；`app/tts/duration.py::story_generation_char_targets()` 已提供 180 字/分鐘、依 rate 調整、±15% 的目標字數。
- `StoryValidator.story_json_schema()` 要求四階段、2–4 角色；`StoryResult.validate_generated_phases()` 強制四階段順序。
- `CrossJobCache.story_key()` 已含 prompt version、duration、model、generator processor version；PROMPT/GENERATE + v2 另含 rate。
- `JobRunner.generate_draft()` 完成 LLM 生成後存 `DRAFT_READY`，不自動 TTS；`synthesize_draft()` 以編輯稿重新分段並合成。
- 工作 manifest 為 schema v2，`from_dict()` 接受 v1 缺欄位。

## 4. 功能需求

| ID | 需求 |
|---|---|
| REQ-001 | 建立故事畫面提供故事類型選擇；新建工作保存故事類型；缺欄位的舊工作視為原創睡前故事。 |
| REQ-002 | 成語模式重用主題輸入欄位，僅改變標籤與說明，不新增視窗或設定頁。 |
| REQ-003 | 生成前必須先產生並保存典故研究快照：成語、解釋、原始出處、來源、人物、核心事件、因果、結果、寓意、不可改動史實、未確認事項。 |
| REQ-004 | 來源只能由外部取得管道（provider）提供；模型輸出的網址不得作為已驗證來源。 |
| REQ-005 | 查證狀態由程式決定：VERIFIED／PARTIAL／UNVERIFIED；無來源一律 UNVERIFIED。 |
| REQ-006 | 成語故事使用獨立提示詞與獨立驗證政策：不要求四階段節奏、不限制 2–4 角色、不因字數偏差拒絕。 |
| REQ-007 | 純朗讀文字不得含角色標籤、分鏡說明、來源網址或製作備註；只有朗讀文字進入 TTS。 |
| REQ-008 | 生成後停在可編輯草稿；不自動開始語音；語音一律使用目前保存版本。 |
| REQ-009 | 獨立品質審查輸出 PASS／NEEDS_REVISION／UNVERIFIED，未查證不得 PASS；最多兩輪自動修正，超過則保留成果與問題清單。 |
| REQ-010 | 可依已保存故事產生分鏡，至少含場景 ID、順序、對應文字、畫面、人物、動作、音效、預估時間；分鏡與故事版本綁定。 |
| REQ-011 | 故事被編輯後，舊分鏡不得視為最新版本；不得混用不同版本的配音與分鏡。 |
| REQ-012 | 分鏡可檢視與匯出（首版不做影像生成、剪輯或自動發布）。 |
| REQ-013 | 快取需隔離不同故事類型、不同查證基礎與不同 prompt／模型版本；TTS 與發音校正快取維持既有正確性。 |
| REQ-014 | 沿用 180 字/分鐘、rate 調整與 ±15% 軟性字數；不新增固定字數上限；不修改草稿朗讀估算的 250 字/分鐘。 |
| REQ-015 | 保留 ffprobe 實測音訊時長；不以時長偏差阻擋輸出。 |

## 5. 非功能需求

- 語言：正體中文、台灣用語；預設國小三至四年級可理解。
- 安全：不得有驚嚇、暴力、死亡細節或不適齡內容；沿用既有不當字詞檢查。
- 可替換性：來源取得與模型判斷分開；搜尋能力以注入式 provider 實作，離線測試使用 Stub。
- 可追溯性：研究、故事、分鏡分開保存；manifest 保留審查狀態與理由。
- 零成本：不新增付費服務；不呼叫未授權 API。

## 6. 非目標

- 多角色語音引擎、新 TTS provider、Azure／FFmpeg 架構變更。
- AI 圖像生成、動畫影片、剪輯引擎、YouTube 自動發布。
- 大型搜尋引擎、知識圖譜或爬蟲基礎設施。
- 自動修改既有已封存歷史紀錄或批次遷移舊 manifest。

## 7. 資料與介面影響

- `StoryKind`（original／idiom）進入 `JobRequest`、`StoryRequest` 與 manifest。
- 新增 `ResearchSource`、`IdiomResearch`、`StoryboardShot`、`Storyboard`、`ReviewStatus`、`ResearchVerificationStatus` 契約。
- `JobManifest` 新增 `research`、`storyboard`、`review_status`、`review_reasons`；皆為選填，缺省不影響舊檔讀取。
- 故事快取鍵只對 idiom 加入 `story_kind`／`research_digest`；原創鍵保持不變。

## 8. 相容性

- 缺 `story_kind` 的舊 manifest 讀為 ORIGINAL，行為與介面顯示不變。
- 原創 prompt v1／v2、四階段驗證、品質重生上限、草稿編輯與 TTS 流程不變。
- 既有 TTS／發音覆寫快取鍵與 transform version 不變。
- idiom 為新增 prompt 檔（`idiom_story_v1.txt`、`idiom_review_v1.txt`、`idiom_research_v1.txt`），不改寫既有提示詞。

## 9. 錯誤處理

| 情境 | 行為 |
|---|---|
| 成語輸入空白或超過 100 字 | 沿用 `TOPIC_REQUIRED`／`TOPIC_TOO_LONG`，不建立工作。 |
| 無查證來源 | 產生 UNVERIFIED 研究快照，故事仍可生成，但審查標為 UNVERIFIED，不得顯示已查證。 |
| 模型輸出無法解析 | `IDIOM_RESEARCH_INVALID`／`IDIOM_RESEARCH_MISMATCH`／`INVALID_LLM_OUTPUT`，不寫入假來源。 |
| 故事未提及成語或缺少已查證人物 | 審查 NEEDS_REVISION 並保留理由；最多兩輪修正。 |
| 故事被編輯 | 清除分鏡與審查狀態，需重新產生分鏡。 |
| 分鏡與故事版本不符 | `STORYBOARD_INVALID`，拒絕保存。 |

## 10. 驗收條件

- AC-01：可選擇成語模式、輸入成語並啟動查證；工作保存故事類型。
- AC-02：查證結果可區分已查證／部分查證／未查證；無來源不可能得到 VERIFIED。
- AC-03：成語故事不受四階段節奏與 2–4 角色規則限制；睡前故事規則不變。
- AC-04：生成提示含依時長與 rate 計算的軟性字數，字數偏差不拒絕、不重生。
- AC-05：草稿可保存、重開、編輯；TTS 使用編輯稿；恢復已存草稿不重呼叫 LLM。
- AC-06：可依保存故事產生分鏡、檢視與匯出；編輯後舊分鏡失效。
- AC-07：舊 manifest、prompt v1／v2、TTS 與發音校正快取、歷史與恢復流程保持相容。
- AC-08：全部自動測試使用 Fake／Mock／Stub，不呼叫真實 LLM／Azure。

## 11. 測試需求

- Unit：契約驗證、研究狀態判定、成語驗證政策、字數提示、分鏡決定性與版本綁定、快取隔離、manifest 相容性。
- Integration：JobRunner 成語草稿流程、編輯後分鏡失效、審查狀態保存、原創回歸。
- E2E：離線成語工作由草稿到 MP3（或無 ffmpeg 時於合成前停止）並產生最終分鏡。
- GUI：故事類型選擇、輸入標籤、歷史還原、分鏡與審查狀態顯示。

## 12. Open Questions

- 是否要在未來加入可實際連線的《成語典》查詢 provider（本次僅提供注入介面與離線 Stub）。

## 13. 已定案實作說明（2026-11-22）

- 品質審查採「決定性規則 + 可注入 reviewer」：不額外呼叫付費 LLM。`NEEDS_REVISION` 會驅動一個**最多 2 輪**的自動修正迴圈（`JobRunner.MAX_IDIOM_REVISIONS = 2`），修正要求會寫入下一輪提示詞。達到上限後保留目前草稿、保存完整問題清單，並在理由中標註「已達自動修正上限」。`UNVERIFIED` 與 `PASS` 不觸發迴圈。

## 14. 睡前敘事風格補充（2026-12-04）

- `StoryKind` 仍只表達內容來源政策（`original`／`idiom`）；`NarrativeStyle` 獨立表達一般或睡前敘事。
- 一般成語故事維持 phase 選填；成語睡前故事沿用相同研究、史實審查與兒童安全檢查，另要求 opening、exploration、winding_down、ending 依序出現。
- 20/45/25/10 比例是提示中的軟性節奏指引，不是驗證拒絕條件；史實與研究不確定性優先，角色數不受 2–4 限制。
- 舊 manifest 缺少 `narrative_style` 時，`original` 推導為 `bedtime`、`idiom` 推導為 `standard`；讀取時不改寫舊欄位或快取識別。

