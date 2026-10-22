# 系統架構與工作狀態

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
