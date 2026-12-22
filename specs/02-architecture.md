# 系統架構與工作狀態

> **現況對齊（2026-12-22，HEAD `b100881`）**：以下舊內容為早期架構歷史，模組清單與狀態圖已過時，**以程式為準**。現行模組：`app/story/`（planning、validation、idiom_research、text_format、prosody、storyboard、dedup、prompts）、`app/tts/`（providers、service、chunking、duration、errors、calibration）、`app/audio/`（processor、bgm、profile）、`app/gui/`（main_window 單頁、settings_dialog、job_runner、pronunciation_review_dialog）、`app/core/`（pipeline、cache、manifest、state、atomic、request_router）、`app/models.py`、`app/config/`、`app/security/`、`app/llm/`、`app/imports/`。舊文中 `story/generator.py`、`validator.py`、`tts/base.py`、`azure.py`、`edge.py` 皆不存在。工作狀態以 `app/models.py` 的 `JobState`（含 CREATED、DRAFT_READY、COMPLETED、FAILED、CANCELLED 等）與 manifest 實際欄位為準；介面契約以 dataclass 定義為準，`StoryRequest.seed` 已移除。文字 canonical 來源為 `app/story/text_format.py`（text_format_version v1/v2）。

## 模組與責任
- `app/gui/`：輸入與進度呈現，不直接呼叫外部 API。
- `app/core/pipeline.py`：協調階段、取消旗標、重試、工作狀態轉換。
- `app/story/generator.py`：LLM adapter 與故事輸出驗證。
- `app/story/validator.py`：Schema、字數、內容風險與節奏檢查。
- `app/tts/base.py`：Protocol / ABC；`azure.py` 與 `edge.py` 各自實作。
- `app/audio/processor.py`：ffmpeg/ffprobe 呼叫、合併、正規化、淡出、驗證。
- `app/core/cache.py`：內容定址快取、manifest 原子寫入與一致性檢查。

## Pipeline
`NEW → GENERATING → VALIDATING → SYNTHESIZING → PROCESSING → VERIFYING → COMPLETED`

任何階段可轉 `FAILED`、`CANCEL_REQUESTED → CANCELLED`；重試從最後可驗證的完整產物繼續。取消為合作式：不保證立即終止已送出的雲端請求，且可能已產生費用。

## manifest JSON 最低欄位
```json
{
  "schema_version": 1,
  "job_id": "uuid-v4",
  "state": "NEW",
  "created_at": "ISO-8601 UTC",
  "updated_at": "ISO-8601 UTC",
  "request": {"topic": "星空散步", "duration_min": 15, "voice_id": "zh-TW-HsiaoChenNeural", "rate": 0.9},
  "story": {"content_hash": null, "prompt_version": "v1", "segments": []},
  "tts": {"provider": "edge", "completed_segment_keys": []},
  "output": {"mp3_path": null, "duration_sec": null},
  "error": null
}
```

## 工作資料目錄
`data/jobs/<job_id>/manifest.json`、`story.json`、`segments/*.wav`、`render.tmp.mp3`；`data/cache/story/` 與 `data/cache/tts/`；`output/<安全檔名>_<job_id前8碼>.mp3`。

## 原子性與鎖定
- manifest 寫入先建立同磁碟暫存檔、flush/fsync 後 `os.replace()`；單程序同一 job 加鎖。
- 檔案命中快取時仍需核對 hash 與可讀性；損毀視為 miss。
- 對同一 job 重複點擊產生須防止並行；跨 job 允許重用內容快取。
- `COMPLETED` 僅在 MP3 通過驗證且最終路徑存在後寫入。

## 介面資料契約
- `StoryRequest(topic, duration_min, locale, prompt_version, seed?)`
- `StoryResult(title, language, segments[{index,text,estimated_sec}], metadata)`
- `TTSRequest(text, voice_id, rate, pitch, output_format, provider_options)`
- `TTSResult(path, duration_sec, provider_request_id?, cache_key)`
- `PipelineResult(job_id, state, output_path?, error_code?)`

所有模型資料結構應以 dataclass/Pydantic 擇一統一，序列化需包含 schema_version；不得在 adapter 內自行改寫業務規則。

## 2026-10-22 核准流程與設定修訂

- 主題工作分為 `GENERATING → VALIDATING → DRAFT_READY` 與後續 `SEGMENTING → SYNTHESIZING → POSTPROCESSING → VERIFYING → COMPLETED`。`DRAFT_READY` 是可保存、可編輯且尚未合成語音的工作狀態；恢復時不可重呼叫 LLM。匯入來源的 DIRECT/POLISH 路徑維持既有語意。
- manifest 中的 `story` 是生成／編輯後草稿的唯一內容來源。編輯時重建文字雜湊與分段紀錄，舊段落快取只有在新文字雜湊及 TTS 參數皆符合時才可重用。
- 設定 schema 升為 v3。v1/v2 載入時保留非機密偏好，舊 Azure Region 環境變數的有效值一次遷移至 `tts.region`；之後 Region 直接保存於 settings.json。`llm.api_key_env_var`、`tts.api_key_env_var` 只保存變數名稱，`story.duration_options_min` 及 `tts.voice_candidates` 保存使用者選項。所有金鑰值只存在環境變數及執行中程序，不序列化到 manifest 或 cache。
- 工作刪除需將工作目錄限制在設定的 `jobs` 根目錄，並只刪 manifest 指定的輸出檔；共享的 `data/cache` 不屬單筆工作，必須保留。
