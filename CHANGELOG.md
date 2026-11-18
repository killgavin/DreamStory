# Changelog

## Unreleased

### Added

- Added source-bound pronunciation candidates and manually confirmed Bopomofo overrides, with manifest schema v2 and v1 read compatibility.
- Added chunked, per-request-authorized LLM pronunciation analysis, Azure SAPI phoneme SSML, disposable sentence previews, and child-job pronunciation revisions.
- Added pronunciation-aware provider, segment, and cross-job cache identities while retaining the prior cache key for empty overrides.

### Changed

- Reorganized the settings dialog: removed the three static notes (LLM/TTS grey key notes and the NT$0 red note), merged the duplicate LLM and Azure connection-test buttons into one request button per service (`連線測試並載入模型清單`, `取得 Azure 聲線清單（含連線測試）`), collapsed each API key into a single `名稱｜值｜☑顯示｜儲存｜清除` row with an independent show checkbox, and limited the TTS Provider dropdown to `azure`.
- Removed the retired `llm.mock_mode` settings field and the hidden `_save` behaviour that force-wrote it; remote authorization keeps its per-call NT$0 gate. Legacy settings files that contain `mock_mode` or an LLM `provider: "mock"` are loaded with those fields dropped/normalized, and the TTS provider default is now `azure` (legacy `mock` values still load unchanged pending Phase 2 evaluation).
- Aligned transient LLM request retries with the API contract: two retries after the initial attempt, with 2-second and 5-second waits.
