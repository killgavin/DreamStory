# 多音字標示與發音校正實作計畫

> 日期：2026-10-22  
> 分類：S2  
> 狀態：APPROVED（Gate #2 已核准）  
> 對應需求：[specs/22-pronunciation-review.md](22-pronunciation-review.md)  
> Workflow State：Specification APPROVED；Plan APPROVED；Implementation IMPLEMENTED（隔離工作區離線驗證完成；待使用者驗收）
> Gate #2 核准日期：2026-10-22（依計畫原文核准；不含真實服務呼叫、費用、commit、push、merge 或發布）

本文件定義 HOW。規格 22 已核准（Gate #1），本計畫已於 2026-10-22 通過 Gate #2；實作已在專用隔離工作樹完成，離線驗證及未驗證範圍見本文件末尾與驗證紀錄。計畫核准不包含真實 LLM/Azure 呼叫、費用、commit、push、merge 或發布。

## 1. 執行摘要

首輪沿用既有 LLM 提供多音字候選，以使用者逐位置確認的注音覆寫為唯一生效設定；不新增字典套件或資料來源。發音覆寫以合成文字 SHA-256 及 Unicode code-point 半開區間 `[start, end)` 定位，透過 Azure zh-TW SAPI 注音標記合成。輸出前分析會綁定已保存的工作草稿；輸出後校正建立獨立子工作，複製原工作不受影響的片段音訊，重新合成受影響片段，再產生新輸出。

主代理先建立共用資料契約，再交由三個不重疊範圍的子代理處理 LLM、TTS 與 UI。主代理保有資料模型、工作生命週期、修正版、跨工作快取、整合、驗收及規格同步責任。自動化驗證只使用 Stub/Fake。

## 2. 決策紀錄

| 決策 | 本計畫選擇 | 理由與限制 |
|---|---|---|
| P-01：LLM 或字典 | 首輪只呼叫既有 LLM；不新增字典 | 專案目前沒有已核可的臺灣注音多音字資料集、授權紀錄、版本更新流程或涵蓋率證據。引入字典前需先驗來源、語境能力、授權與維護成本；首輪由人工搜尋及選取補足模型可能漏找的候選。這不是判定外部字典不存在。 |
| 位置表示 | 合成文字快照 SHA-256 + Python Unicode code-point `[start, end)` | 匹配既有文字切片與 `source_start/source_end` 的索引單位；不得用 UTF-8 byte、UTF-16 code unit 或正規化後字串索引。候選由服務端精確比對原文後才取得位置，模型回傳的偏移不可直接信任。 |
| 合成文字快照 | 直接來源取不可變匯入文字；生成／修飾來源取已保存故事各段依序串接的文字（與現有 `get_draft_text()` 一致） | 快照與實際送入 TTS 的 segment 文字逐字相同；另以段落起訖映射將全文位置轉成段內位置。不得在分析或 SSML 階段改寫正文。 |
| 資料保存 | Job manifest schema v2；v1 載入時補入空覆寫及無 parent 欄位，再以 v2 內部模型處理 | 現有 parser 嚴格拒絕未知 schema 版本。升版可明確保護新欄位契約；v1 fixture 必須驗證載入、恢復及一般重存流程，不重寫或遺失既有原文/音訊。 |
| 工作準備 | 新增可保存的 `DRAFT_READY` 準備流程，涵蓋直接貼上、TXT、AI 修飾及既有主題生成稿 | 分析前需有穩定 job id、不可變文字來源與可保存的覆寫。無分析需求時，使用者仍可從既有合成操作略過分析；已有準備工作時，合成須沿用同一工作。 |
| 覆寫範圍 | 單一明確中文字詞位置，存使用者確認的注音；候選、已採用、手動建立及移除狀態分離 | 不批次套用，不把 AI 建議直接送入試聽或 TTS；同一位置有衝突時拒絕靜默合併。 |
| 試聽 | 對選定句子做明確、一次性的 Azure 試聽；暫存 WAV 與正式合成共用同一 TTS/SSML 建構器 | 使用 Windows `winsound` 播放本機 WAV，提供停止操作，不增加音訊依賴。試聽不建立完成工作、不寫入正式輸出或跨工作快取。沿用目前 Azure 使用者確認與額度閘門。 |
| 修正版 | 建立 parent/child job；每個 child 使用新目錄、新 manifest、新輸出檔 | 原完成工作只讀。未受影響片段複製到 child 目錄並驗證 SHA-256；受影響片段另行合成。若片段 WAV 或位置不足以安全重用，先列出全篇重合成範圍與預計呼叫數，取得明確同意後才執行。 |
| 歷史刪除 | 有子版本的 parent 不可先行刪除；提示先刪除子版本 | 避免既有單筆刪除功能造成版本來源斷鏈；不做未確認的遞迴刪除。 |
| 長篇分析 | 專用 LLM 分析切塊與重疊上下文，不新增全文字數上限 | 每一區塊有明確核心範圍；只接受落在核心範圍的候選，依絕對位置去重，保留完成/失敗區塊及部分結果狀態。 |
| 授權、費用與重試 | 每個分析區塊送出前，由 UI 顯示目標主機、該次文字用途及目前區塊序號，並逐次取得明確授權；每次 POST/重試前重驗遠端啟用、主機、NT$0 額度與取消狀態。未核實為 NT$0 即停止 | 一次性授權只適用於該區塊的一次請求，不可跨區塊/工作重用；拒絕/取消不得送出下一區塊。重試仍依規格 10 最多 2 次、退避 2/5 秒；每次重試前重驗零成本政策。共用 adapter 現況為最多 3 次重試，實作時須同步修正並測試，避免新功能沿用不一致的契約。 |

## 3. 資料與介面契約

### 3.1 Manifest 及位置

- `SCHEMA_VERSION` 升至 2。`JobManifest.from_dict()` 接受 v1 與 v2；v1 載入時補入空發音設定、無 parent、revision 0，並將內部 `schema_version` 正規化為 2。其他未知版本仍拒絕。讀取舊工作不得要求原檔先行批次遷移。
- Manifest 新增 `pronunciation_overrides`、`parent_job_id`、`revision_number` 與可追溯的 `source_text_sha256`。parent/child 欄位不得包含密鑰或遠端原文記錄。
- 覆寫紀錄至少包括 `start`、`end`、`matched_text`、`reading_bopomofo`、`source_text_sha256`、建立來源（人工或採用候選）及有效狀態。`start/end` 是 Python Unicode code-point 半開區間；閱讀值限制為臺灣注音符號集合，禁止任意 XML/SSML。
- 候選紀錄與已確認覆寫分開保存。候選包含原文引用、目標字、注音、理由、區塊識別及分析狀態；再次分析只能新增/更新候選，不得覆蓋人工覆寫。
- 每次載入、採用或送入 TTS 前，檢查快照 SHA、位置範圍及 `snapshot[start:end] == matched_text`。不一致即標示失效並要求重新選取；不能把位置自動搬移到相同字詞的另一處。
- 分析 prompt 回傳精確引用文字及目標字，不把模型提供的 offset 當作正確。服務端只有在引用字串與目標字能唯一對應至提交的核心區塊時，才建立可定位候選；零筆或多筆匹配時標示需人工定位。

### 3.2 TTS、SSML 與快取

- `TTSRequest` 增加不可變的有效局部覆寫。`make_tts_request()` 依目前 segment 全文位置映射產生段內位置；跨 segment 的覆寫只可在可證明同一中文字詞完整落入某 segment 時套用。跨界無法安全表示時，標記受影響範圍不安全，走擴大範圍確認流程。
- Azure provider 層是唯一 SSML 編碼位置。以標準 XML builder/escape 建立 `<phoneme alphabet="sapi" ph="...">原字詞</phoneme>`，並在原文字前後保留一般文字；故事文字和注音都不能被當成 markup。Mock provider 保持離線且可驗證覆寫傳遞。
- 同一個 canonical pronunciation digest（排序、規範化後的有效覆寫 + SSML transform version）須進入 `tts_cache_key()`、`JobStore.segment_cache_key()` 及 `CrossJobCache.tts_key()`。只在覆寫變更的片段產生新 key；未改片段可依完全相同的文字/設定重用。
- 試聽使用短句原文與同一 provider builder，不寫正式 segment cache。暫存檔位於當前 job 的 preview 子目錄，操作結束可清理；暫存清理失敗不得損及正式工作資料。

### 3.3 修正版與音訊

- 新增 `create_pronunciation_revision(parent_job_id, confirmed_overrides)` 與 `list_revisions(parent_job_id)` 等價 API。建立前驗證 parent 是可讀取的完成工作、原音訊輸出有效、快照一致、覆寫位置有效及 Azure/LLM 使用設定可取得。
- child 保存 parent id、版本序號、原合成文字 SHA、聲線/語速/provider/格式與覆寫快照。不得重新生成、潤飾或改寫故事。
- child 的 segment manifest 只記錄 child 目錄內音訊路徑。未變片段複製並重驗 parent 的 WAV SHA；變更片段走一般 TTS service。完成所有 WAV 驗證後才合成 child MP3，再原子更新 child 完成狀態。
- 任何取消、逾時、失敗、重試或 MP3 合併錯誤只影響 child。parent manifest、segment 檔、輸出檔與 hash 必須在測試前後完全相同。
- 舊工作沒有可用 segment WAV 但仍有文字與輸出時，先產出 full-revision 預覽：重合成段數、預計 Azure 呼叫數及可得的費用估計。只有 NT$0 條件可核實且使用者確認後才能開始；估價/額度未知則停止，提供原因。舊工作缺文字或必要設定時不允許修正。

## 4. 6-Luna 執行與子代理分工

### 4.1 主代理職責及執行順序

6-Luna 為主代理，負責依本計畫實作與驗收，不把產品決策或 Gate 責任轉交子代理。

1. **Gate #2 前置檢查（唯讀）：**確認規格 22、目前 repository 規則、實際分支/工作樹、`specs/10-llm-api-contract.md` 重試落差及現有測試入口。核對本計畫與使用者最終核准一致。
2. **隔離工作區：**Gate #2 核准後才開始程式修改。使用專用 feature branch/worktree；目前 `main` 有與此功能無關的修改及未追蹤文件，須保留原樣。將已核准的 22/23 規格作為工作區輸入，不把其他 dirty 檔案帶入功能提交。只用一個功能分支，子代理以不重疊檔案工作，不另開平行分支。
3. **先行共用契約：**主代理先完成 `app/models.py` 的 schema v2 與 candidate/override contract、`app/core/pipeline.py` 的快照及 revision API 定義、TTSRequest pronunciation 欄位介面文件/測試 fixture。此階段完成前不得讓子代理改寫該介面。
4. **平行模組工作：**契約定稿後分派以下三個子代理；每個代理只改列出檔案並附上測試結果、變更摘要及未決依賴，不可改主代理或其他代理的檔案。
5. **整合及回歸：**主代理整合工作生命週期、狀態機、segment mapping、跨工作快取、history lineage、刪除保護與 end-to-end 工作流程。檢查所有 diff；自行核對每個 AC，不以子代理 PASS 代替驗收。
6. **文件與交付：**同步規格/驗證報告，執行第 6 節命令，檢查工作目錄與 diff。只交付未提交的 feature branch/worktree 並等待使用者驗收；不 commit、push、merge 或發布。

### 4.2 子代理責任矩陣

| 子代理 | 唯一寫入範圍 | 任務 | 不可修改 |
|---|---|---|---|
| A：LLM 分析 | `app/llm/adapter.py`、`app/story/prompts.py`、`prompts/pronunciation_review_v1.txt`、`tests/integration/test_llm_adapter.py` | 新增版本化分析 prompt、輸出 schema 驗證、精確 quote/target 回傳、空內容/取消/錯誤處理、analysis 呼叫介面、逐次授權與零成本閘門測試、按規格 10 修正共用 retry 次數/退避。不得保存 AI 候選為人工設定。 | `app/models.py`、`app/core/**`、`app/gui/**`、`app/tts/**`、其他測試。 |
| B：TTS/SSML | `app/tts/providers.py`、`app/tts/service.py`、`tests/unit/test_tts_providers.py`、`tests/unit/test_azure_tts_adapter.py`、`tests/unit/test_tts_service.py` | 傳遞有效覆寫、生成安全 Azure SAPI phoneme SSML、加入規則摘要/transform version 至 provider cache key、可注入 fake transport、確認 Mock 不呼叫外部服務。 | `app/models.py`、`app/core/**`、`app/gui/**`、`tests/integration/**`、其他測試。 |
| C：GUI | `app/gui/main_window.py`、新增 `app/gui/pronunciation_review_dialog.py`、`tests/unit/test_gui_main_window.py`、新增 `tests/unit/test_pronunciation_review_dialog.py` | 輸出前/後兩入口、候選與手動單位置編輯、上下文定位、採用/忽略/移除、預聽/停止、過期結果丟棄、worker/queue/cancel 與費用確認 UI。Tk 元件只能由 UI thread 操作。 | `app/models.py`、`app/core/**`、`app/gui/job_runner.py`、`app/llm/**`、`app/tts/**`、其他測試。 |

主代理唯一寫入：`app/models.py`、`app/core/pipeline.py`、`app/core/state.py`、`app/core/cache.py`、`app/gui/job_runner.py`、必要時 `app/audio/processor.py`、`tests/unit/test_models.py`、`tests/unit/test_core_pipeline.py`、`tests/unit/test_core_state.py`、`tests/unit/test_core_cache.py`、`tests/e2e/test_offline_workflow.py`、`tests/integration/test_pronunciation_revision.py`、相關規格與驗證報告。若分工檔案需擴大，先停下並由主代理重新切分，禁止兩人同時寫同一檔案。

## 5. 分階段實作工作包

### WP-0：工作區與契約

- Gate #2 核准後記錄基準 `git status`、分支與 HEAD；建立單一專用 worktree/branch，保留目前 dirty `main`。
- 先實作 schema v2 遷移、候選/覆寫型別、快照及 segment mapping 公用方法；加舊 v1 fixture。
- 凍結子代理介面：`PronunciationCandidate`、`PronunciationOverride`、analysis chunk/result、`TTSRequest` 覆寫欄位、preview/revision request/response，以及由 UI thread 提供的逐 chunk authorization callback（worker 在每次 POST 前等待該次核准；UI 可拒絕並安全停止後續區塊）。
- 完成以上最小單元測試後才分派 WP-1 至 WP-3。

### WP-1：文字來源準備、分析與位置校驗

- 對 prompt 工作沿用現有 `DRAFT_READY`；貼上/TXT 分析時保存不可變來源並準備 reviewable job；POLISH 先保存修飾稿，原文仍由 source file 保留。直接合成略過分析時仍可走原入口；已準備工作合成時不可另建副本。
- 新增專用長篇分析 chunker，含 overlap/context 和 core range。不得更改通用匯入 `segment_text()` 的切段契約，也不得設故事總長度上限。
- 僅接受精確引用字串唯一匹配的可定位候選；其他候選明確標示需人工定位。分析結果攜 source hash、chunk id、partial 狀態。
- UI 工作開始前凍結 source snapshot/hash；文字修改、切換 job、取消或新分析開始後，舊結果事件必須丟棄。

### WP-2：人工覆寫、TTS 與快取

- 候選點選採用、輸入注音、移除覆寫皆是逐位置操作；覆寫前呈現目標字、完整局部上下文、位置及讀音。
- provider 以有效覆寫生成 SSML；用標準 XML escape 及注音白名單，對原字詞保留原文；非法或重疊規則拒絕合成並說明位置。
- preview 接口在 TTS provider 上重用正式請求/SSML 建構器，輸出暫存 WAV；UI 明確點選後開始，Azure 操作前沿用既有授權與用量閘門。
- 所有 TTS key 入口含 canonical overrides 和版本；確認空覆寫仍能正確相容舊快取，非空覆寫不會命中發音不同的舊音訊。

### WP-3：輸出後修正版與歷史

- history 可展開 parent/child lineage；child 清楚標示來源工作、revision 序號與目前狀態。
- 建立 child 前做 plan-only 預檢：驗證來源文字、segment mapping、parent WAV hashes、覆寫位置、provider/auth/費用條件，回報重合成片段與呼叫數。
- 安全定位時僅重合成受影響的 segment；不安全或缺少 reusable WAV 時，顯示 full-revision 計畫並由使用者明確同意後再執行。
- parent 具 child 時拒絕先刪 parent，提示先逐一刪除 child；不做 cascade。
- 取消/錯誤/重試皆在 child 內恢復，不重用錯誤 parent artifacts，不覆蓋原 MP3。

### WP-4：驗收與規格同步

- 完成第 6 節測試與手動離線檢查，保存新日期驗證紀錄；不覆寫或搬移其他驗證檔。
- 更新 `specs/04-tts-audio.md`、`specs/08-decisions.md`、`specs/10-llm-api-contract.md`、`specs/14-existing-story-longform.md`、`specs/19-main-workflow-settings-history.md` 與 `specs/22-pronunciation-review.md` 的實際決定/狀態。
- 驗證報告明確區分 Stub/Fake 測試、靜態檢查與尚未進行的真實服務/聽感驗收；更新 23 狀態為實際驗收狀態。

## 6. 驗收與可重複命令

所有命令均在 Windows 專用 feature worktree、Python 3.12 環境執行。以下是計畫命令，本文件建立時未執行任何測試。

```powershell
py -3.12 -m pytest tests/unit/test_models.py tests/unit/test_core_state.py tests/unit/test_core_pipeline.py tests/unit/test_core_cache.py
py -3.12 -m pytest tests/unit/test_tts_providers.py tests/unit/test_azure_tts_adapter.py tests/unit/test_tts_service.py
py -3.12 -m pytest tests/integration/test_llm_adapter.py tests/unit/test_gui_main_window.py tests/unit/test_pronunciation_review_dialog.py tests/integration/test_pronunciation_revision.py tests/e2e/test_offline_workflow.py
py -3.12 -m pytest
git diff --check
```

| AC | 驗證證據 |
|---|---|
| AC-PR-01 | GUI/runner 測試涵蓋 prompt、貼上、TXT、POLISH 實際 TTS 文字；空文零請求；分析不改正文、不開始 TTS。 |
| AC-PR-02 | v1/v2 history fixture 載入、原工作文字/設定快照顯示及缺資料時禁用校正的 UI 測試。 |
| AC-PR-03 | Stub 回傳「銀行」、「長大」、「長度」、「小米長不出來」候選；測試原文位置、上下文及理由，不聲稱音檔錯音。 |
| AC-PR-04–06 | dialog/manifest 測試驗證建議與覆寫分離、逐位置採用/手動修改/移除、同位置衝突處理及重新開啟恢復。 |
| AC-PR-07 | fake worker 讓文字 hash/job 在分析途中變更，確認舊候選不會套用；取消及切工作同樣覆蓋。 |
| AC-PR-08 | TTS、segment 與跨工作 cache tests 證明覆寫變更造成 miss、設定相同才可命中。 |
| AC-PR-09 | revision integration/e2e 測試驗證 child lineage、只重做受影響段、無安全定位時先確認、parent 音檔/manifest/hash 前後一致，child 取消/失敗可恢復。 |
| AC-PR-10 | v1 manifest 缺新增欄位可讀、可恢復；無文字/必要輸出時有原因且不從 MP3 重建。 |
| AC-PR-11 | 位置測試涵蓋重複句、重複詞、跨 analysis chunk overlap、TTS segment 邊界、繁中標點、emoji、combining marks 與長篇至少 100k code points。 |
| AC-PR-12 | 所有測試注入 LLM/Azure Stub/Fake；斷言未授權、未知/非零費用、主機不符及取消均為零外部 POST。 |
| AC-PR-13 | fake Azure + fake WAV 播放端測試證明明確啟動/停止、聲線語速和覆寫一致、preview 不寫正式輸出/cache，且有費用閘門。 |

驗收不得把單元測試或 Stub SSML 驗證描述成 Azure 真實聲線的正確發音證明。實際 Azure endpoint/聲線聽感需獨立、逐次明確核准後才可進行。

## 7. 主要風險與處理

| 風險 | 控制方式 |
|---|---|
| 模型候選位置錯誤或漏找 | 不採信模型偏移；精確引用唯一匹配，其他需人工定位；候選需人確認，UI 明示可能漏找。 |
| Unicode 顯示索引與 Python 索引不一致 | 內部只用 code point，Tk text index 只在 UI adapter 轉換；以 emoji/組合符號手動與自動測試。 |
| 跨切段覆寫未進 SSML 或影響錯段 | 以全文到 segment 映射及原字 hash 預檢；無法證明位置歸屬則擴大重合成並先確認。 |
| cache 誤用舊讀音 | provider、job segment、cross-job 三層 key 使用同一 canonical digest 和 transform version。 |
| child 與 parent 混用音訊 | child 獨立目錄/manifest/output；只複製經 hash 驗證的 parent WAV；失敗僅污染 child。 |
| 長篇分析成本或部分失敗 | 顯示區塊數、目標 host 與用途；每個 chunk 有結果狀態、明確取消及零成本重驗；不得對失敗區塊宣稱完成。 |
| 舊完成工作沒有 segment WAV | 禁止假裝只改局部；預覽全篇段數/呼叫數，NT$0 不明即停止，核准後才重合成。 |
| UI 阻塞或過期事件 | 沿用 worker/Queue/cancel pattern；所有 Tk 更新只在 UI thread；事件帶 job id + text SHA + operation id。 |
| 舊 manifest 與現行 parser | v1/v2 fixture、讀取不破壞來源、僅在一般保存時轉寫新格式；未知 schema 版本仍 fail closed。 |
| 共用 LLM retry 與文件落差 | 將 adapter 收斂至規格 10 的 2 次重試、2/5 秒退避，測試 attempts/取消/費用政策重驗。 |

## 8. 回復策略與交付邊界

- 新資料只寫入新 manifest 欄位及新的 revision job 目錄。v1 工作不作批次改寫；若 v2 功能遇錯，舊工作仍以無覆寫讀取。
- 不遞迴刪除工作、音訊、共享快取或原始來源。失敗 child 留在歷史中，可依既有單筆刪除操作處理，但 parent 有 child 時必須先處理 child。
- 發現資料契約或 TTS key 不相容時，停止新增輸出，保留 parent；修正後只重跑離線 Stub/Fake 驗證。
- 交付前列出實際 branch/worktree、工作樹狀態、變更檔、各測試結果及未驗證項目；等待使用者驗收。未收到明確後續授權不得 commit、push、merge、發布或呼叫真實服務。

## 9. Gate #2 核准項目

核准本計畫即同意以下實作方法：

1. 首輪採既有 LLM、暫不新增字典；保留人工定位與手動注音。
2. 使用 manifest schema v2、v1 相容讀取、全文 SHA + code-point span 及 per-segment mapping。
3. 讓所有來源都能先保存為 reviewable `DRAFT_READY` 工作，並以原文版本作為分析/覆寫/試聽/合成依據。
4. 採 Azure SAPI 注音 phoneme、三處 cache identity 同步、暫存句子試聽及獨立 child revision。
5. 以 6-Luna 為主代理，契約先行，再按 4.2 矩陣派三個非重疊子代理；只用一個功能 branch/worktree。
6. 自動化測試只用 Stub/Fake；本 Gate 不授權真實 API、費用、commit、push、merge 或發布。

Gate #2 已於 2026-10-22 核准。Implementation 已在 `codex/pronunciation-review` 隔離工作樹完成，Python 3.12 完整測試為 195 passed、1 skipped；完整執行期間 GUI 初始化因 Tcl/Tk runtime 錯誤而有一個測試跳過。Azure region GUI 回歸案例另行單獨執行為 1 passed。驗證細節見 [`docs/validation/2026-10-23-pronunciation-review-implementation.md`](../docs/validation/2026-10-23-pronunciation-review-implementation.md)。目前待使用者驗收；未授權真實服務呼叫、費用、commit、push、merge 或發布。
