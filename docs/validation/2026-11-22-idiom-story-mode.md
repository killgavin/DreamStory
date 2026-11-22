# 成語典故故事模式：本機離線驗證紀錄（2026-11-22）

> 範圍：成語典故故事模式（規格 27／28）。全程使用 Fake LLM、Mock TTS、Stub 來源與本機 ffmpeg／ffprobe。未呼叫任何真實 LLM 或 Azure Speech 服務，未產生費用。

## 1. 執行環境

- Windows x64、CPython 3.12、Tkinter。
- 依賴：`requirements.lock` 既有套件；未新增第三方套件。
- 音訊：本機 `ffmpeg` 與 `ffprobe`（PATH）。

## 2. 執行命令與結果

| 命令 | 結果 |
|---|---|
| `.venv\Scripts\python.exe -m pytest tests -q` | `375 passed, 1 skipped`（skip：Tk/Tcl 桌面 session 不可用，屬環境限制） |
| `.venv\Scripts\python.exe -m app --self-check` | `SELF_CHECK_OK: Windows x64, Python 3.12, Tkinter, prompts, FFmpeg and ffprobe` |
| `.venv\Scripts\python.exe -m pytest tests/unit/test_idiom_research.py -q` | `30 passed` |
| `.venv\Scripts\python.exe -m pytest tests/unit/test_storyboard.py -q` | `41 passed` |
| `.venv\Scripts\python.exe -m pytest tests/unit/test_idiom_validation.py -q` | `22 passed` |
| `.venv\Scripts\python.exe -m pytest tests/unit/test_gui_idiom_mode.py tests/unit/test_gui_main_window.py -q` | `26 passed`（連跑多次穩定；Tk 不可用時該項乾淨 skip） |
| `.venv\Scripts\python.exe -m pytest tests/integration/test_idiom_workflow.py -q` | `6 passed` |
| `.venv\Scripts\python.exe -m pytest tests/e2e/test_idiom_offline_workflow.py -q` | `1 passed`（含 ffmpeg 實際合成與 ffprobe 量測） |

註：上表子項測試數為各自獨立執行時的計數；全量 `375 passed` 為同一批測試的彙總。

## 3. 規格驗收對照

| AC | 驗證證據 |
|---|---|
| AC-01 可選成語模式、輸入成語、保存故事類型 | `test_gui_idiom_mode.py`（類型下拉、標籤、請求帶入 `story_kind`）、`test_models.py`（manifest 往返）、`test_gui_main_window.py`（歷史還原） |
| AC-02 查證狀態可區分、無來源不可 VERIFIED | `test_idiom_research.py`（payload 自帶來源被忽略、無來源一律 UNVERIFIED、狀態矩陣） |
| AC-03 不受睡前節奏／人數限制，睡前行為不變 | `test_idiom_validation.py`（1 段、無 phase、空角色可通過）、`test_idiom_workflow.py`（原創仍四階段） |
| AC-04 字數為軟性指引 | `test_idiom_validation.py`（提示含目標與 ±15%、極短極長仍有效且不降級） |
| AC-05 草稿保存／重開／編輯、TTS 用編輯稿、恢復不重呼叫 LLM | `test_idiom_workflow.py`（`update_draft`、`synthesize_draft` 朗讀文字等於編輯內容、call counter） |
| AC-06 分鏡產生／檢視／匯出、編輯後失效 | `test_storyboard.py`、`test_idiom_workflow.py`（版本重綁、Markdown UTF-8、匯出失敗） |
| AC-07 舊 manifest／prompt／快取／歷史相容 | `test_models.py`（缺 `story_kind` → ORIGINAL）、`test_core_cache.py`（原創鍵與 idiom 鍵分離、不同 research_digest 不共用） |
| AC-08 全程離線 | 所有測試使用 Fake／Mock／Stub；未執行任何真實 API 請求 |

## 4. 未驗證項目與限制

1. **互動式 GUI 目視驗收**：本執行環境的 Tk/Tcl 資源不完整，`test_gui_main_window.py` 中的 widget 級測試在無桌面 session 時會 skip（1 項）。GUI 邏輯改以純函式與程式化 widget 檢查驗證，未做人眼版面確認。
2. **真實《成語典》查詢**：未實作可連線的來源 provider，僅提供注入介面與離線 Stub；因此本次沒有任何真實來源取得紀錄，介面會明確標示 UNVERIFIED。若需實際查證，須另行核准網路存取。
3. **真實 LLM／Azure 行為**：`complete_json()`／`research()` 的遠端路徑僅以 stub transport 驗證請求組裝與授權檢查，未實際連線。
4. **PyInstaller 打包**：`scripts/build.ps1` 與 `app/main.py --self-check` 的提示詞清單已更新；本次未執行完整 `build.ps1`（會重新安裝依賴並打包），僅以 `python -m app --self-check` 驗證提示詞可載入。

## 5. 費用與授權

- 真實 API 呼叫：0 次。
- 產生費用：NT$0。
- 未執行 git commit／push／merge／release。
