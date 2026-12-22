# DreamStory 已核准實作計畫（依 SDD v1.0-RC6）

## 工作流程狀態

Specification: APPROVED（原始 RC6 WHAT 依使用者要求）  
Plan: APPROVED（使用者已於 2026-10-22 核准 Gate #2）  
Implementation: A–D 本機 Mock 已實作；M5 本機建置及 AT-15 EXE 啟動驗證通過；乾淨 Windows 部署驗證為發布前選用項目

### 核准後實作進度（2026-10-22）

- A–D 本機 Mock 原型實作完成；擴充驗收後全套離線測試 84 項通過。
- M5 本機 Windows x64 / CPython 3.12 onedir 封裝與 self-check 通過，產物為 `dist/DreamStory/`。AT-15 已在目前 Windows 開發環境確認封裝 self-check exit code 0，且 GUI 程序存活至少 8 秒；單元、整合及 Mock E2E 由本機測試套件驗證。依使用者 2026-10-22 明確調整策略，乾淨 Windows 部署驗證只列為正式發布前選用項目，不阻擋開發；不得自行啟用 Windows Sandbox、Hyper-V、WSL 或建立其他 VM。
- AT-14、Azure、Live API、真實帳務/額度與聲線聽感未執行；沒有外部 API 呼叫、費用/額度消耗或 Azure 資源建立。
- 驗證命令、執行環境與限制見 `docs/validation/2026-10-22-local-mock.md`。

本文件定義已由使用者核准的 HOW 計畫；Gate #2 已通過，實作依本計畫進行。Live API 呼叫、費用/額度消耗、Azure 資源建立與 E 階段測試仍未獲授權。

## 1. 現況與交付邊界

- 專案目錄目前只有 RC6 文件副本、歸檔快照及規格盤點，沒有既有程式、測試、Git repository、Python 套件鎖檔或 build script；無既有 runtime 相容性可回歸。
- 以 `specs/12-phased-delivery.md` 的 A–E 作產品交付階段；`specs/07-agent-instructions.md` 的 M0–M5 是工程里程碑，映射於第 3 節，不改動產品階段定義。
- A–D 產出可驗收的 Mock 原型。E 為 Azure Speech 真實驗證，依 `specs/13-azure-deferred.md` 延後；不得將 A–D 宣稱為正式有聲故事產品。
- 所有測試、一般執行及 CI 預設離線。真實 LLM / TTS 呼叫須由使用者明確啟用；不得由啟動、重試、fallback、模型清單載入或 CI 自動觸發。

## 2. 已核准技術決策

1. 使用 Python 3.12、Tkinter、`dataclasses` 與標準庫 JSON/檔案/執行緒元件；以明確驗證器檢查 LLM JSON，不在模型層同時混用 dataclass 與 Pydantic。
2. OpenAI-compatible HTTP adapter 使用 Python 標準庫 `urllib`，便於控制 TLS、timeout、redirect 及日誌遮罩；只傳送規格必要欄位，不預設 `response_format`、`seed` 或 `max_tokens`。用本機 stub server 測契約。
3. 持久化憑證透過 `keyring` 存 Windows Credential Manager；LLM 執行期另優先讀取非空 `LLMSHARE_API_KEY`，再 fallback 到 Credential Manager，設定頁 LLM 欄位只供單次測試。Credential Manager 不可用時明確失敗，不回退到明文檔案。Key 不進設定、例外、日誌、快照或打包內容。
4. A–D 的 TTS provider 是可注入的 Mock adapter；以標準庫 `wave` 產生可解碼、時間可控的 WAV。提供 Azure adapter/SSML 結構與單元測試，但 A–D 不送出 Azure 請求；不實作 edge-tts 或 Ollama 專用支援。
5. FFmpeg/ffprobe 由 audio adapter 以 argv（不經 shell）呼叫，設定單次逾時；以暫存輸出、格式/時長驗證、同磁碟 `os.replace()` 完成原子輸出。先支援使用者指定/建置環境提供的二進位；onedir 隨附版要在確認來源與授權後才封裝。
6. 採用 Gate #2 已核准的狀態流程：依 `specs/12-phased-delivery.md` 使用 `CREATED → GENERATING → VALIDATING → SEGMENTING → SYNTHESIZING → POSTPROCESSING → VERIFYING → COMPLETED`，另有 `FAILED`、`CANCEL_REQUESTED`、`CANCELLED`；取代 `specs/02-architecture.md` 的 `NEW → GENERATING → VALIDATING → SYNTHESIZING → PROCESSING → VERIFYING → COMPLETED` 圖。segment 使用 `pending|running|done|failed`。manifest 版本化，舊/損毀資料不得假定可復用。
7. 使用 `pytest`；依賴版本待於 M0 以官方套件文件/來源確認 Python 3.12 與 Windows 支援後精確釘選。執行/開發/建置依賴分開記錄，避免把未使用 SDK 加進套件。

### 2.1 來源規格衝突的處理提案

- README 所寫「RC5 優先於 RC3/RC4」是文件優先序的解讀依據；Gate #2 已核准按此套用 `specs/09-zero-cost-policy.md` 的明確啟用方式，但不能把此解讀或 RC5 的 `USER-CONFIRMED` 標記當作目前外部帳務已驗證。本次核准只涵蓋本機程式如何顯示/阻擋成本及測試隔離，不是對任何 Live API 實際呼叫、消費額度或付費的授權。
- 每次真實 API 呼叫前顯示可取得的用量/費用估算；RC5 提案的預設每篇新增按次費用上限為 NT$0。操作確認只可確認「估價可核實且仍在 NT$0 上限內」的請求（例如估價明確為 NT$0），不可用確認按鈕突破上限。任何正值或未知/無法核實的估價、剩餘額度或零額外按次費條件均阻擋，不得聲稱零成本；若未來要允許正值，須另行修訂規格/預算並重新通過 Gate。Live 連線/合約測試必須由使用者另行操作；不得以 CI 旗標、保存的 Key 或本計畫核准自動授權。
- 依 Gate #2 已核准的文件優先序，RC5 的 LLMShare 規則作為產品實作的成本政策輸入（每篇新增按次費用上限 NT$0，既有月租另計）；正式帳務/額度行為仍須在 Live 驗收時由使用者確認。`specs/10` 的 RC3 規則僅在不衝突處沿用。
- 重試次數依 Gate #2 已核准的 HOW 精確化：將 RC5「最多 3 次」解讀為初次呼叫後最多再重試 3 次，即最多 4 次總呼叫；來源文件對總呼叫數/重試數未明確區分，不宣稱規格本身無歧義。暫時性 5xx/網路錯誤採指數退避加 jitter；429 依錯誤碼與 `Retry-After` 分類/等待，額度或未知限制停止工作，401/403 不重試。`specs/10` 的 RC3「2 次、固定 2/5 秒」只在不與 RC5 衝突處沿用。TTS 每段最多 3 次總嘗試，額度/認證/無效 SSML 不重試。測試以呼叫計數、退避時鐘及每個 error class 驗證。
- `settings.example.json` 的 `tts.provider=edge` 視為與 RC5/RC6 不一致的範例值；運行預設採 Mock，Azure 延至 E，edge 不納入 v1。
- LLM 預設 timeout 依 Gate #2 核准採 NFR 較嚴格值 120 秒，且可由使用者調整；連線 timeout 10 秒沿用 API 契約。若未來提出改為 180 秒，須先更新規格副本及設定範例並重新核准。
- A–D 原型 DoD 包含 P0 單元／整合／E2E、Mock、長篇 Mock、本機 EXE self-check 與 GUI 啟動驗證；不要求乾淨 Windows/VM。正式 v1 DoD 另含 Azure、三聲線、聽感與費用驗證；乾淨 Windows 部署檢查僅為發布前選用項目。A–E 作產品標示，M0–M5 作工程節點。
- 故事品質驗證：request/prompt 要求 2–4 個角色及 opening/exploration/winding_down/ending 順序；依 Gate #2 已核准的 HOW 容許每階段 `estimated_sec` 佔比相對 20/40/25/15 目標偏差 ±5 個百分點，並檢查繁體中文/TW 用語與不當詞規則；避免直接命令孩子睡著；不得要求或複製已知著作完整內容。以既有作品摘要與標題 hash 作為減少重複的訊號，但 V1 不保證完全不重複。使用者匯入故事前須確認具適當使用權；產品只記錄確認，不代替法律判斷。語意評估最多觸發 2 次重生。語意安全與自然度是機率/人工判斷，無法宣稱自動完全保證，需保留 reviewer 結果與人工抽查清單。

## 3. 分期與工作項目

| 工程節點 | 產品階段 | 任務與交付 | 主要驗收/測試映射 | 前置 |
|---|---|---|---|---|
| M0 | 準備 | 建立 Python package、測試骨架、共用資料契約、設定/路徑策略、依賴鎖定與本機 build/check 腳本 | 型別/序列化、Windows 路徑、設定預設；可重現安裝與 `pytest` | Gate #2 已通過 |
| M1 | A | LLM Fake/Stub、LLMShare adapter、prompt 版本、StoryResult 驗證、內容規則、Tw 繁體檢查與語意評估（最多兩次重生）；將輸入/LLM 錯誤映射為 UI 可用的錯誤代碼 | AT-02/06/09/10/11；LLM-01–08；FR-01/05/10（核心驗證由 Worker A） | M0 契約 |
| M2 | B | `request_router.py` 貼上/TXT/topic 與 direct/polish/generate 路由；job 狀態機、manifest、片段索引/hash、過去作品摘要/標題 hash、cache/recovery、長篇動態分段、匯入者使用權確認記錄及資源檢查 | AT-03/04/05/07/12；IMPORT-01–07；FR-02/06/09 | M0 契約；可與 M1 平行但只在凍結契約後 |
| M3 | C | Mock TTS、Azure adapter 介面/SSML builder（不連線）、voice/rate 傳遞、每段逾時、WAV 驗證、FFmpeg loudnorm/fade/靜音警告、ffprobe、長篇串流/分批合併 | AT-01/03/05/07/08/13；IMPORT-03/06/08；FR-03/04/06/07 | M0 契約；依賴 M2 manifest/segment contract |
| M4 | D | Tkinter 主窗/設定窗、queue/worker、進度/取消/重試/歷史/開資料夾、keyring、連線測試視窗與錯誤呈現；主代理負責將 Worker A 錯誤代碼顯示為明確 UI 提示及匯入使用權確認 | AT-01/02/07/09；FR-01（UI提示）、FR-08/09/10；NFR-01/07/08 | M1–M3 service contracts |
| M5 | D | 在目前 Windows x64/Python 3.12 開發環境建置 PyInstaller onedir（建置 OS/Python/位元數與產物綁定）；build script 必須檢查環境、安裝鎖定依賴、執行測試、建置並驗證產物；記錄 FFmpeg 來源/授權清單 | AT-08/15；單元、整合與離線 Mock E2E；本機 EXE self-check/GUI 啟動；NFR-06 | M4；已確認第三方授權 |
| E | E | 使用者具備 Azure 帳號/金鑰/區域及費用條件後，進行 Azure 合約測試、三聲線同稿、服務限制/成本/音質人工驗收；長篇依實際限制分段，必要時評估 batch synthesis | AT-14、I-01–I-06、`13-azure-deferred.md` E 完成條件 | A–D 完成與使用者另行提供測試前置條件 |

### 3.1 建議模組/檔案

```text
app/
  __main__.py
  models.py                 # dataclass contracts, schema_version
  config/settings.py        # non-secret configuration and validation
  security/credentials.py   # Credential Manager facade
  story/generator.py        # topic generation orchestration
  story/validator.py        # schema, phase, language/risk rules
  story/prompts.py          # versioned prompt loading
  llm/base.py               # provider protocol
  llm/openai_compatible.py  # HTTP/redirect/timeout/error mapping
  imports/text_source.py    # UTF-8/BOM, immutable source hash
  core/request_router.py   # paste/TXT/topic and direct/polish/generate routing
  core/pipeline.py          # job orchestration and cancellation
  core/state.py             # job/segment transitions
  core/manifest.py          # atomic versioned manifest
  core/cache.py             # canonical-hash, checksum validation
  tts/base.py               # provider contract/capabilities
  tts/mock.py               # deterministic valid WAV
  tts/azure.py              # interface/SSML only during A–D
  audio/processor.py        # ffmpeg/ffprobe wrapper and atomic output
  gui/                       # Tkinter main/settings/history views
tests/unit/                  # schema, split, state, cache, errors
tests/integration/           # stub LLM, Mock TTS, FFmpeg, recovery
tests/e2e/                   # offline application flow
prompts/story_v1.txt
prompts/review_v1.txt
scripts/build.ps1
docs/validation/              # commands, outputs, known limits by phase
```

檔名/結構是計畫提案；若 M0 發現需調整，只能在不更動 contracts 的前提下做局部修正並回報。

## 4. 子代理分工與整合順序

Gate #2 已核准；M0 contracts 凍結後，使用最多三位設定為 GPT-6-Luna 的 worker，各自只寫以下目錄，互不覆蓋：

1. **Worker A — Topic/Story/LLM（M1）**：`app/story/`、`app/llm/`、`prompts/`、`tests/unit/test_story_*.py`、`tests/integration/test_llm_*.py`。只負責主題生成、prompt、StoryResult/內容驗證、LLM adapter；不負責貼上/TXT source 或處理模式路由，不擁有共用 models、core、GUI 或設定檔。
2. **Worker B — Import/Request Router/Core（M2）**：`app/imports/`、`app/core/`（含唯一的 `app/core/request_router.py`）、`tests/unit/test_core_*.py`、`tests/integration/test_import_*.py`。獨占 paste/TXT/topic 三種 source 與 direct/polish/generate 分流，以及 manifest/cache/recovery；不擁有 story/LLM/TTS/audio/GUI。
3. **Worker C — TTS/Audio（M3）**：`app/tts/`、`app/audio/`、`tests/unit/test_tts_*.py`、`tests/integration/test_audio_*.py`。依據已凍結的 `app/models.py`，不修改 core/GUI。

主代理獨占 `app/models.py`、`app/config/`、`app/security/`、`app/gui/`、`tests/e2e/`、`scripts/`、`docs/validation/`；先完成 M0 contracts，再按 M1/M2/M3 依賴整合。各 worker 交付 diff、對應 AC、測試輸出與未解問題；主代理獨立檢查所有檔案/diff及執行結果。M4 GUI 必須等 service contracts 再由主代理或空出的 worker 接手，禁止同時改共用介面。

## 5. 驗證策略與可重現命令

核准後在 Windows Python 3.12 建立隔離環境；實際執行前先將已驗證版本寫入鎖檔：

```powershell
py -3.12 -m venv .venv
.venv\Scripts\python.exe -m pip install --requirement requirements.txt --requirement requirements-dev.txt
.venv\Scripts\python.exe -m pytest -q
powershell -NoProfile -ExecutionPolicy Bypass -File scripts\build.ps1
```

- `pytest` unit/integration 預設無網路；LLM 使用 loopback stub，測試檢查 request、Bearer 注入與 log/key redaction、redirect、LLM 連線 timeout 10 秒/總 timeout 120 秒、401/403/429/5xx、`Retry-After`、額度/UNKNOWN_LIMIT、錯誤 JSON及重試計數。
- Import 測試含 UTF-8/BOM、錯誤編碼不替換、原文 hash 不變、500 字 direct 不呼叫 LLM、100,000+ 字片段索引連續/無遺失無重複、重啟只補失敗片段、磁碟不足/FFmpeg 失敗不留下成功輸出。
- Mock TTS 使用可控 sample WAV；測試 voice_id/rate 傳遞與每段 90 秒 timeout。FFmpeg 測試須確認可解碼、單聲道/44.1 kHz/128 kbps、loudnorm 目標 -19 LUFS/峰值不高於 -2 dBTP、4 秒尾端 fade（不截字）、靜音超過 8 秒只警告不刪停頓、ffprobe 時長與中文字/空白路徑。AT-13 使用可控假時長，不當作真實語速證據。
- GUI 測試確認耗時工作不在 Tk 主執行緒、UI event 僅由主執行緒消費、取消保留已完成片段、輸出資料夾及錯誤提示正確；對主題長度錯誤與 LLM invalid JSON/重試耗盡，主代理的 Tkinter 測試須斷言使用者可見且對應錯誤代碼的提示。
- Story 測試驗證 1/100 字界線、時長預設 15 分鐘及 manifest 一致、voice/rate 設定傳遞；phase 次序及 20/40/25/15 時長佔比目標、2–4 角色 prompt/人工抽查清單、正體中文/TW 用語規則、敏感情節 reviewer 最多重生 2 次後停止。
- GUI/本機功能測試驗證歷史清單與開啟輸出資料夾、API 連線測試面板（本機 Stub 可測；遠端 HTTPS 只測 `/models`，逐次確認主機及已核實的 NT$0 費用/額度，取消或未知時零請求）、成本估算顯示與 NT$0 政策（估價明確為 0 時確認，正值/未知時阻擋且無繼續按鈕）、匯入前使用權確認步驟、既有 MP3 離線重新播放；不得以確認按鈕突破上限或宣稱未知費用為零。
- Live contract/聲線測試只能由使用者另行操作與授權；Gate #2 不是該測試授權。不將 credentials 放 CI，不計入離線通過率。AT-14 要求三個聲線以相同 2 分鐘內容合成，保存試聽音檔、記錄實際時長/成本並由使用者聽感確認。
- M5 build script 順序必須為檢查環境 → 安裝鎖定依賴 → 執行測試 → 建置 onedir → 驗證目錄/DLL/資源/啟動入口；任一步失敗即非通過。所有步驟直接在目前 Windows x64 開發環境執行；以 `DreamStory.exe --self-check` 驗證封裝，並啟動 GUI 至少 8 秒確認程序存活。無 Key Mock E2E、重啟恢復與含中文/空白路徑由本機測試套件及本機 GUI 驗收覆蓋。乾淨 Windows 部署驗證是正式發布前選用測試，未執行不得阻擋開發或宣稱為必備缺項。不得自行啟用 Sandbox、Hyper-V、WSL 或建立 VM。

### 5.1 需求追溯矩陣

每個 P0 FR 均須至少一個自動化測試；端到端/manual 項目不能替代 unit/integration coverage。所有開發、pytest、Mock API、建置及必要 EXE 啟動驗證均在目前 Windows 主機執行。Live、Azure、聲線聽感、費用/帳務證據須分開記錄，不能由 Mock 測試推論已通過。乾淨 Windows 部署驗證是發布前選用項目，並非開發依賴。

#### 功能需求（FR）

| ID | 節點/Owner | 可判定驗收 |
|---|---|---|
| FR-01 | M1/M4 / Worker A + 主代理 | Worker A 驗證空白/0 字拒絕、1/100 字通過、101 字拒絕並回傳錯誤代碼；主代理負責 UI 提示並以 Tkinter 自動測試驗證其清楚可見。 |
| FR-02 | M2 / Worker B | 預設 15 分鐘；可選值僅 10/15/20；建立工作時所選值與 manifest 一致。 |
| FR-03 | M3 + M4 / Worker C + 主代理 | 預設 voice ID 為候選 HsiaoChen；GUI 選取 ID 原樣傳至 `TTSRequest`/adapter，Mock 可斷言值相等。正式聲線仍待 E 試聽。 |
| FR-04 | M3 + M4 / Worker C + 主代理 | rate 預設 0.90；0.80、1.00 邊界可用，低於/高於邊界拒絕；所選值與 manifest/TTS adapter request 一致。 |
| FR-05 | M1 / Worker A | JSON/StoryResult schema、index 連續、4 個 phase 順序、phase 估算時長比例、2–4 角色、繁體/TW 用語、不直接命令孩子睡著、不要求複製已知著作全文、既有摘要/標題 hash 降低重複規則；無效輸出有限次重生後回報，語意品質保留人工審查。 |
| FR-06 | M2/M3 / Worker B+C | 片段成功後保存；模擬第三段失敗再執行，只合成第三段；cache key 改變時只使相依產物失效。 |
| FR-07 | M3 / Worker C | 可解碼、非空 MP3；ffprobe 顯示 mono/44.1 kHz/128 kbps 且實測時長為正；目標時長 ±15% 僅供提示，不得阻擋輸出；確認 loudnorm、4 秒 fade 及原檔不被失敗結果覆蓋。 |
| FR-08 | M4 / 主代理 | UI integration 測試顯示進度/取消/錯誤/重試；工作期間 UI event 可處理，取消後狀態與已完成片段正確。 |
| FR-09 (P1) | M2/M4 / Worker B + 主代理 | 歷史只列出 manifest 對應工作與正確狀態；輸出存在時開啟正確資料夾，不存在時顯示錯誤而不假稱成功；匯入流程需記錄使用者已確認適當使用權。 |
| FR-10 | M1/M4 / Worker A + 主代理 | 無 Key 可完整執行 Mock；Key 儲存/清除不回顯、不入 JSON/log；連線測試對 Stub 可成功；遠端 HTTPS 僅在使用者明確操作並逐次確認已核實 NT$0 費用/額度後查詢 `/models`，不呼叫故事生成。 |
| FR-11 (V1不做) | 排除 | 不建立背景自然聲控制項或播放混音；GUI測試斷言此開關未出現。 |

#### 非功能需求（NFR）

| ID | 節點/Owner | 可判定驗收 |
|---|---|---|
| NFR-01 | M3/M4 / Worker C + 主代理 | 阻塞測試確認 Tk 主執行緒不執行 API/FFmpeg；worker event 僅由主執行緒套用至 UI。 |
| NFR-02 | M1/M3 / Worker A+C | 錯誤矩陣斷言暫時性錯誤重試上限、指數退避/jitter、429 Retry-After；401/403/驗證/額度錯誤無重試或自動 fallback。 |
| NFR-03 | M1/M3 / Worker A+C | LLM connect timeout 預設 10 秒、整體 timeout 預設 120 秒且可設定；TTS 每段 90 秒；stub/假時鐘測超時分類。 |
| NFR-04 | M0/M2 / 主代理+Worker B | 每 job 有可解析 uuid `job_id`；捕捉 logs/exceptions 不含測試 Key、Authorization header 或敏感回應。 |
| NFR-05 | M1/M4 / Worker A+主代理 | 呼叫前顯示可得用量/成本估算；確認只可繼續可核實且仍在 NT$0 上限內的請求；任何正值或未知估價/額度均阻擋，不可由確認按鈕突破 RC5 上限或標示零成本。自動測試分別驗證 0 元估價可確認、正值與未知值無可繼續操作。 |
| NFR-06 | M2/M3 / Worker B+C | 故障注入於寫檔/轉檔時，既有最終 MP3 hash 不變；只有驗證後原子 replace，manifest完成狀態與檔案存在一致。 |
| NFR-07 | M1/M4 / Worker A+主代理 | prompt/output 驗證維持 zh-TW/繁體與台灣用語，不做簡轉繁；fixture 檢查繁體字/不當詞，人工抽查記錄自然度。 |
| NFR-08 | M3/M4 / Worker C+主代理 | 已產生 MP3 可在完全斷網條件下重播；新故事在 Mock 下離線成功，Live provider 未啟用時明確提示。 |

#### AT 驗收案例

| ID | 節點/Owner | 可判定驗收 |
|---|---|---|
| AT-01 | M4 E2E / 主代理 | Mock 輸入狐狸故事、15 分鐘；產生完整 manifest 及 ffprobe 可解碼 MP3。 |
| AT-02 | M1/M4 / Worker A + 主代理 | Worker A 將 invalid JSON/重試耗盡映射為明確錯誤代碼並有限重試；主代理 Tkinter 測試確認錯誤提示使用者可見且與代碼相符。 |
| AT-03 | M2/M3 / Worker B+C | 第 3 段 TTS 失敗；前 2 段保留，重試只重做第 3 段。 |
| AT-04 | M2 / Worker B | 相同輸入/版本重跑，故事/TTS cache hit，Fake 外部呼叫數為 0。 |
| AT-05 | M2/M3 / Worker B+C | 只改聲線時故事 cache hit、TTS cache miss；斷言 cache keys。 |
| AT-06 | M1/M2 / Worker A+B | 改 `prompt_version` 後故事 cache miss，舊版本產物仍可追溯。 |
| AT-07 | M2/M3/M4 / Worker B+C+主代理 | 合成中取消進入 `CANCELLED`；完成片段保留、未完成不記 done。 |
| AT-08 | M3/M5 / Worker C+主代理 | 中文及空格輸出路徑轉檔成功，MP3 可解碼。 |
| AT-09 | M1/M4 / Worker A+主代理 | 明確儲存的 Key 存入 Credential Manager；測試欄位 Key 僅用於單次 `/models`、不讀寫 Credential Manager；設定檔、日誌、異常及測試快照均無 Key 明文。 |
| AT-10 | M1 / Worker A | Stub 401 對應 AUTH_ERROR/AUTH_FAILED；呼叫一次，不重試。 |
| AT-11 | M1 / Worker A | Stub 429：解析 Retry-After/供應商碼；Gate #2 已核准本計畫 HOW 定義「3 次重試」為初次請求後最多再試 3 次（最多 4 次總呼叫），以計數器斷言；辨識額度不足/未知限制後立即停止。來源措辭未明確區分重試與總呼叫數。 |
| AT-12 | M2 / Worker B | 強制程序中斷後重啟，hash/檔案驗證通過片段不重做，失敗/缺少片段才補做。 |
| AT-13 | M3 / Worker C | Mock 驗證實際時長分別短於及長於目標 ±15% 時均可輸出有效 MP3，並以 ffprobe 記錄實測時長；假語音時長不是實際語速證據。 |
| AT-14 (Live) | E / 使用者另行操作 | 三個聲線各用相同 2 分鐘內容合成；保存試聽檔，逐項記錄真實時長、費用與人工聽感；缺 Key/資源/Live授權即標未執行。 |
| AT-15 (Local Windows EXE) | M5 / 主代理 | 目前 Windows x64 開發環境的打包 EXE `--self-check` exit code 0，GUI 程序存活至少 8 秒；Mock E2E 與單元／整合測試在本機測試套件通過。 |

#### LLM contract

| ID | 節點/Owner | 可判定驗收 |
|---|---|---|
| LLM-01 | M1 / Worker A | Fake provider 產生符合 StoryResult/schema 的原創 fixture。 |
| LLM-02 | M1 / Worker A | Stub 收到正確 Bearer header；捕捉全部測試輸出皆無 Key。 |
| LLM-03 | M1 / Worker A | 401 轉 AUTH_FAILED，不重試。 |
| LLM-04 | M1 / Worker A | 429 按 RC5 分類 Retry-After；有限呼叫後回 RATE_LIMITED 或 QUOTA_EXHAUSTED/UNKNOWN_LIMIT。 |
| LLM-05 | M1 / Worker A | 空 content/invalid JSON/缺欄位轉 INVALID_LLM_OUTPUT，不能靜默接受。 |
| LLM-06 | M1 / Worker A | remote 未明確啟用或成本/額度未知時，stub 收到 0 個請求。 |
| LLM-07 | M1 / Worker A | `/models` stub 失敗後可手動輸入 model ID 並用 stub chat completion。 |
| LLM-08 | M0/M1 / 主代理+Worker A | contract 測試只連 loopback stub；CI 網路隔離且不呼叫真實服務。 |
| LLM-09 | M1/M4 / Worker A+主代理 | 連線測試欄位 Key 只供一次 `/models` 且不讀寫 Credential Manager；欄位空白才回退已儲存 Key。 |

#### 既有故事匯入/長篇

| ID | 節點/Owner | 可判定驗收 |
|---|---|---|
| IMPORT-01 | M2 / Worker B | 500 字貼上 direct；原文 SHA-256 不變且 LLM fake call 數為 0。 |
| IMPORT-02 | M2 / Worker B | UTF-8/BOM 正確讀入；非法序列顯示錯誤，不以 replacement 靜默改字。 |
| IMPORT-03 | M2/M3 / Worker B+C | 100,000+ 字 Mock 分段/合併，索引連續、原文區間逐字覆蓋100%、無遺漏/重排/重複。 |
| IMPORT-04 | M2 / Worker B | 模擬中斷/重啟後只補未完成片段，不重做有效段。 |
| IMPORT-05 | M1/M2/M4 / Worker A+B+主代理 | Polish 產生衍生版本；取消/還原後原文內容與 hash 不變；匯入者確認適當使用權後才可建立工作，確認狀態可追溯。 |
| IMPORT-06 | M2/M3 / Worker B+C | 注入磁碟不足/TTS/MP3 合併失敗；manifest保留錯誤狀態、不產生誤判完成檔。 |
| IMPORT-07 | M1/M2 / Worker A+B | 既有作品摘要與標題 hash 被納入重複性提示/檢查輸入；相同作品可被辨識為可能重複但不宣稱絕對去重。 |
| IMPORT-08 | M3 / Worker C | 無 Azure credential 的 Mock TTS E2E 可成功；不得將其報成 Azure 音質驗收。 |

#### 真實服務整合項（E，需另行 Live 授權）

| ID | 節點/Owner | 可判定驗收 |
|---|---|---|
| I-01 | E / 使用者另行操作 | 使用者在本機安全輸入 Key 後收到服務 200；回報 endpoint/model，不留存明文 Key。 |
| I-02 | E / 使用者另行操作 | 手動取得 `/models` 並解析 model ID；失敗仍保留手動 model 選項。 |
| I-03 | E / 使用者另行操作 | 手動發送 Chat Completions 並取得合格完整故事；記錄回應欄位/使用量。 |
| I-04 | E / 使用者另行確認 | 留存 LLMShare 條款/額度上限/額外費用證據；確認每篇 NT$0 按次費及超額拒絕。無證據不得標通過或宣稱免費。 |
| I-05 | E / 使用者另行操作 | 三聲線相同文本試聽；列出 voice IDs、區域、錯誤/429及使用者選擇。 |
| I-06 | E / 使用者另行操作 | 10/15分鐘音訊以 ffprobe 記錄時長、格式、截字/音量/停頓及實際成本；人工聽感表完成。 |
| I-07 | 發布前選用 / 主代理 | 可選擇記錄乾淨 Windows x64 環境的安裝前提、首次啟動/Key/輸出與重啟流程；不阻擋開發。不得為此自行啟用 Sandbox、Hyper-V、WSL 或建立 VM。 |

#### P0 自動化測試責任

Worker A/B/C 的測試合併後必須覆蓋每項 P0 驗收；每位 worker 需為自己 ownership 內的 P0 驗收提供至少一個自動測試。跨模組 P0 由列出的 worker 提供模組測試，再由主代理於 `tests/e2e/` 組合驗收。建議明確測試對應如下：

| P0 驗收 | 負責者 | 最少自動測試及結果 |
|---|---|---|
| FR-01 主題 1–100 字與 UI 提示 | Worker A + 主代理 | `test_story_topic_length_boundaries`：1、100 通過；0/空白、101 拒絕並產生可辨識錯誤代碼。主代理另以 `test_gui_topic_validation_message` 驗證 UI 明確顯示錯誤。 |
| FR-02 時長選項/預設與 manifest | 主代理 + Worker B | `test_request_duration_manifest`：預設 15，僅 10/15/20 可接受，工作與 manifest 值一致。 |
| FR-03 voice 傳遞 | Worker C + 主代理 | `test_tts_voice_id_propagation`：設定 ID 原樣到 adapter request。 |
| FR-04 rate 傳遞/邊界 | Worker C + 主代理 | `test_tts_rate_propagation_and_bounds`：0.80/1.00 通過、範圍外拒絕，值傳到 request/manifest。 |
| FR-05 故事 schema/phase/內容品質 | Worker A | `test_story_contract_and_quality_rules`：schema、phase 次序與比例、2–4 角色欄位/提示、繁體與內容規則、不直接命令孩子睡著、不要求複製已知著作全文、摘要/標題 hash 作重複性提示；語意審查達上限兩次重生即停止並保留人工複核欄位。 |
| FR-06 分段重試/cache | Worker B + Worker C | `test_resume_failed_segment_only`：前兩段完成、第三段失敗後只補第三段；cache 參數變更只失效相依項。 |
| FR-07 音訊合併/驗證 | Worker C | `test_audio_output_contract`：驗證可解碼、mono/44.1 kHz/128 kbps、時長、-19 LUFS/-2 dBTP、4 秒 fade；失敗不覆蓋既有檔。 |
| FR-08 UI 進度/取消/失敗重試 | 主代理 | `test_gui_job_lifecycle`：UI 可回應，取消狀態及已完成片段正確，失敗原因可見且可重試。 |
| FR-10 金鑰/LLM 連線測試/Mock | Worker A + 主代理 | `test_credentials_redaction_and_stub_connection`：欄位 Key 單次使用且不寫入 Credential Manager；欄位空白時依序用非空環境 Key、儲存 Key；一般設定保存不寫入 LLM Key；無 Key 可跑 Mock；loopback Stub 可測；遠端 HTTPS 經確認後僅查詢 `/models`，取消或未知政策時零請求；Key 不回顯/落盤/入 log，redirect 不轉送 Key。 |

AT-02 的錯誤提示責任明確分開：Worker A 交付輸入/LLM 驗證、錯誤分類及可測 error code；主代理持有 GUI，負責 Tkinter 呈現與 UI 自動測試。跨模組錯誤提示不可只由 Worker A 的 core 測試代替。

匯入使用權確認是產品流程記錄，不是權利判定；Worker B 保存確認狀態，主代理在匯入 UI 呈現確認步驟並測試未確認時不可啟動匯入工作。

FR-09 為 P1，FR-11 明確排除 V1。上表測試名稱是待實作命名提案；任何測試未在 Gate #2 後實際執行前只標為計畫，不得標 PASS。

## 6. 風險、回復與待確認項

- **費用/外送**：RC5 D-04/09 說明 LLMShare 月租額度與每篇新增按次費用；此為規格前提，不是本輪外部實測。所有網路動作需使用者操作並提示故事會送往第三方；403/額度耗盡停止新工作，禁止 provider fallback。Azure E 完全禁用直到使用者另行提供資源/帳務條件。
- **長篇資源**：不設故事固定上限，但啟動前檢查磁碟、按段流式處理、避免一次載入全部音訊；資源不足保留 manifest 並回報，不得刪改來源。
- **授權**：FFmpeg 實際 Windows build 的授權可能隨 build flags 而異。依 [FFmpeg 官方 legal checklist](https://ffmpeg.org/legal.html) 對選定的實際 binaries/source build 判斷；M5 前記錄來源 URL、版本/hash、LICENSE/NOTICE 及再散布條款。未確認前只允許使用者自行提供的二進位，不將其包入發行物。
- **封裝平台**：依 [PyInstaller 官方 operating modes 文件](https://pyinstaller.org/en/stable/operating-mode.html)，onedir 產物綁定建置 OS、Python 及位元數；因此須在目前 Windows x64/Python 3.12 開發環境建置，並於同一環境完成 self-check 與 GUI 啟動驗證。乾淨 Windows x64 部署驗證為正式發布前選用測試；本專案不要求、不自行啟用 Sandbox/Hyper-V/WSL 或建立 VM。
- **Azure 長篇/額度**：目前 [Microsoft 官方 quotas and limits](https://learn.microsoft.com/en-us/azure/ai-services/speech-service/speech-services-quotas-and-limits) 與 [Text to speech 文件](https://learn.microsoft.com/en-us/azure/ai-services/speech-service/text-to-speech) 說明 real-time TTS 單次音訊上限、F0 配額與 batch synthesis 路徑。文件現況指出即時請求最多約 10 分鐘音訊、F0 配額不可調整，語音/區域可能影響 429；E 階段須重新核對最新文件與實際資源，不把目前文件結果當成未來保證。10/15/20 分鐘及長篇須以多段或適用的 batch 流程驗收，不可將整篇假設為單一 Azure TTS 請求。
- **聲線候選**：RC6 只給出 HsiaoChen 候選 ID，未列出其餘兩個聲線；A–D 可測試設定值傳遞，但不得捏造 Azure voice ID 或宣稱已完成三聲線試聽。E 階段由使用者確認實際三個可用 zh-TW voice IDs。
- **第三方依賴**：M0 核實 Python 3.12/Windows 相容性與維護來源後再鎖 `keyring`、`pytest`、`PyInstaller` 等實際需要項；不得把未使用 SDK 或未驗證版本寫入鎖檔。
- **回復策略**：無 schema migration 或外部部署；每階段保留可檢視 diff/測試輸出。回退程式碼時保留使用者 `data/jobs`、快取及原文，不以清除資料當回復方式；manifest 無法讀取時隔離該 job 並提供明確錯誤，不覆寫原始來源/完成 MP3。
- **Gate #2 核准記錄**：使用者已於 2026-10-22 明確核准本計畫，包含 RC5/RC3 文件解讀、以 `specs/12` state flow 取代 `specs/02` 狀態圖、RC5「最多 3 次」解讀為初次呼叫後最多再試 3 次（最多 4 次總呼叫）、120 秒 timeout、NT$0 成本上限與確認不可突破、scope/files、三個 worker 的目錄 ownership、故事內容/使用權確認與摘要/標題 hash 降重複方案、測試/建置命令、FFmpeg 授權邊界及 Azure E 前置條件。此核准只涵蓋本機程式行為與離線驗證方式，不授權 Live API 呼叫、費用/額度消耗、帳號資源建立或 E 階段測試；Live 測試仍須使用者另行操作與授權。

## 7. 回復/完成判定

- 每個 A–D milestone 達成相應測試及變更清單後，主代理審閱 diff，更新 `docs/validation/` 及本規格對照矩陣，再進下一階段。
- A–D 完成可標示 Mock 原型；正式 v1 仍待 E 的 Azure/聲線/費用/聽感證據。未執行的 VM 或 live 驗收不得標為通過。
- Gate #2 已通過；本計畫授權依核准範圍進行本機實作、安裝依賴與離線驗證。Live API、付費/額度消耗、Azure 資源建立、E 階段測試及發行仍不在本次核准內。

## 8. 2026-10-22 S2 修訂案：LLM 測試採用欄位 Key

**修訂狀態：Specification 與本修訂 Plan 均已核准；使用者於 2026-10-22 明確核准 Gate #2。** 原 Gate #2 與既有日期的驗證紀錄保留原狀；本修訂僅授權下列本機實作與離線驗證。

**後續修訂：** 第 9 節取代本節在 Key 來源及「儲存」行為上的描述；本節其餘內容與既有驗證結果保留作前次修訂紀錄。

### 已核准需求（WHAT）

- 使用者在設定頁「LLM API Key」欄位輸入或貼上的非空值，可作為當次連線測試憑證，只用於該次 `GET /models`，測試流程不得呼叫 `set_secret` 或寫入設定檔。
- 欄位為空時沿用 Windows Credential Manager 已儲存的 Key；Credential Manager 無法使用時維持明確失敗。
- 程式不自動讀取 `LLMSHARE_API_KEY`；故事生成憑證來源、設定欄位、公開 API、遠端授權範圍與成本政策不變。

### Gate #2 實作計畫草案（HOW）

- 修改 `app/gui/settings_dialog.py`：測試開始時擷取欄位值；非空則直接傳遞至這次模型清單測試，空白才讀取 Credential Manager。遠端確認提示依實際來源描述 Key 將送往哪個主機，不顯示 Key 值；欄位附近說明測試使用及明確儲存的差異；拒絕確認時不建立請求。維持 Tk 主執行緒不執行網路工作。
- 修改 `app/llm/adapter.py`：為 `list_models` 提供僅限該方法的可選 Key 輸入，供一次性 `GET /models` 使用；未提供時維持 Credential Manager 讀取。不得將此輸入接到故事生成或 `POST /chat/completions`。
- 更新 `tests/unit/test_settings_dialog_llm_connection.py` 與 `tests/integration/test_llm_adapter.py`：驗證欄位 Key 優先且不觸碰/寫入 Credential Manager、空欄位使用儲存 Key、Credential Manager 不可用時的行為、Key 不出現在 UI 狀態/錯誤/日誌、確認取消零請求、僅一筆 `/models`、redirect 不轉送 Bearer Key，以及測試維持背景執行緒。所有網路測試使用 Stub 或假 adapter，不呼叫真實服務。
- 驗證：執行相關 unit/integration 測試與完整 `pytest` 套件；再執行 Python compile check。不得把此驗證記為 Live 服務驗證。
- 風險控制：欄位 Key 在該次操作期間只存在程序記憶體；網路仍受既有 HTTPS/TLS、禁止 redirect、逐次遠端主機與 NT$0 確認保護。明確的「儲存」操作既有 Credential Manager 流程不變。
- 回復：只回退本修訂涉及的 adapter、設定頁、對應測試與規格差異；無資料遷移或外部副作用。
- 實作與驗證：已完成；`tests/unit/test_settings_dialog_llm_connection.py` 8 passed、`tests/integration/test_llm_adapter.py` 15 passed、完整 `pytest -q` 為 131 passed / 2 skipped，`compileall -q app tests` exit code 0。紀錄見 `docs/validation/2026-10-22-llm-one-shot-key.md`；略過項目為執行環境缺少 Tcl/Tk 的 Azure Speech GUI 測試。

## 9. S2 修訂案：LLM 執行期環境 Key 與設定儲存

**修訂狀態：Specification 已於 2026-10-22 通過 Gate #1；使用者已核准本修訂的 Plan Gate #2，依核准範圍實作與離線驗證。** 本節修訂 `specs/09`、`specs/10` 的 Key 來源契約，並明確更新第 8 節中與本修訂衝突的既有 HOW 描述；第 8 節歷史核准與驗證紀錄保留原文。

### 已核准需求（WHAT）

- LLM 執行期 Key 來源依序為非空的 `LLMSHARE_API_KEY`、Windows Credential Manager。環境變數只讀取，不由程式建立或修改。
- 設定頁 Key 欄位仍只供該次連線測試；該值覆蓋本次來源解析，僅傳給一次 `GET /models`，不由「儲存」流程寫入 Credential Manager 或設定檔。
- 設定頁「儲存」保存一般設定時，不因 LLM Key 的 Credential Manager 寫入失敗而回報整體設定未完成；它不保存欄位 Key。沒有可用執行期 Key 時仍明確回報未設定/不可用。
- 不新增設定欄位、公開 HTTP API，不開啟故事生成的遠端呼叫。GUI `JobRunner` 維持目前 Fake LLM 預設。

### 已核准實作計畫（HOW）

- 新增 `app/security/llm_credentials.py`，提供可注入環境映射的 LLM Key resolver，回傳來源狀態但 repr/錯誤不含 Key。環境變數每次解析時讀取；空白環境值採 Credential Manager fallback。Credential Manager 在無環境值時不可用，仍回報安全且不含 Key 的錯誤。
- 修改 `app/llm/adapter.py` 讓 `_read_key()` 使用共用 resolver；涵蓋 `generate`、`polish_text` 及未傳單次 override 的 `list_models`。保持 `RemoteAuthorization`、HTTP/TLS、redirect 及 Mock/`JobRunner` 路由不變。
- 修改 `app/gui/settings_dialog.py`：連線測試解析順序為欄位目前輸入值、環境變數、Credential Manager；確認提示說明 Key 來源但不顯示值。一般設定儲存完全不呼叫 LLM `set_secret`，欄位值維持測試用途；來源狀態標示環境變數、Credential Manager 或未設定。清除按鈕只清除 Credential Manager，環境變數仍會生效且須在畫面說明。
- 新增 resolver 單元測試，涵蓋 env 優先、空白 env fallback、Credential Manager fallback/不可用與 repr 遮罩；更新 adapter Stub 測試，驗證 `generate`/`polish_text`/`list_models` 一致使用 env Key；更新 GUI 測試，驗證 env 可在 Credential Manager 不可用時測試、一般設定可保存且欄位 Key 不持久化、來源提示及清除語意正確。另檢查所有 LLM Key 讀取/寫入與呼叫入口，確認 GUI 故事工作仍使用 Fake adapter。所有測試使用假環境/假 adapter/loopback Stub，不呼叫真實服務。
- 驗證：執行相關 unit/integration 測試、完整 `pytest` 與 `compileall -q app tests`。另外檢查設定檔快照、GUI 狀態、錯誤及日誌無 Key；不得把 Mock 驗證稱為 Live 驗收。
- 回復：回退 resolver、adapter、設定頁、對應測試及本節規格差異；無資料遷移或外部副作用。原有 Credential Manager Key 保持可讀，不清除或搬移既有值。

### 實作與離線驗證（2026-10-22）

- 已新增 `app/security/llm_credentials.py`，讓 LLM adapter 的 `generate`、`polish_text` 與未帶單次 override 的 `list_models` 使用非空 `LLMSHARE_API_KEY` 優先、Credential Manager fallback；來源物件 repr 與錯誤文字不含 Key。
- 設定頁欄位 Key 只作單次連線測試；一般設定儲存不再呼叫 LLM `set_secret`。來源標籤顯示環境變數、Credential Manager、未設定或 Credential Manager 不可用；清除提示保留環境變數優先的說明。GUI 故事工作仍由 `FakeLLMAdapter` 執行。
- 新增 resolver、設定儲存測試並擴充 Stub adapter/GUI 測試。定向 resolver/GUI 測試為 17 passed，adapter Stub 測試為 18 passed；完整 `.venv` pytest 為 143 passed、2 skipped；`compileall -q app tests` 成功。兩個 skip 是執行環境缺少可用 Tcl/Tk 的 Azure GUI 測試。
- 測試只使用假 Key、假環境、假 Credential Manager、假 adapter 及 loopback Stub；沒有呼叫真實 LLM 服務。測試紀錄見 `docs/validation/2026-10-22-llm-env-key.md`。既有 `2026-10-22-llm-one-shot-key.md` 保持原狀。

