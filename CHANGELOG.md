# Changelog

## Unreleased

### Added

- Added a live speech-length estimate under the story editor (`app/tts/duration.py`): character count and estimated reading time (chars × 60 ÷ (250 × rate)) update as text, rate or target duration change, for prompt, paste and TXT sources. When the estimate leaves the target's ±15% advisory band the label turns red with the gap and suggested character count to add or cut, and pressing 產生語音／開始工作 shows a confirmation dialog (warning but user-continuable; declining creates no job and calls no TTS/LLM). This warning does not block valid MP3 output; MP3 validation checks the actual file, not its difference from the target.
- Added source-bound pronunciation candidates and manually confirmed Bopomofo overrides, with manifest schema v2 and v1 read compatibility.
- Added chunked, per-request-authorized LLM pronunciation analysis, Azure SAPI phoneme SSML, disposable sentence previews, and child-job pronunciation revisions.
- Added pronunciation-aware provider, segment, and cross-job cache identities while retaining the prior cache key for empty overrides.

### Changed

- Replaced the Azure Speech Region free-text field with a read-only dropdown of 16 curated regions (displayed as `slug｜中文說明`; a legacy slug outside the list shows as `slug（未在精選清單）`), and gave the region an environment-variable column modelled on the API key rows: editable variable name (default `AZURE_SPEECH_REGION`), plain-text current value display (no masking — region is not a secret), and separate `儲存環境變數` / `清除環境變數` buttons operating on the Windows user scope plus the current process. Resolution order stays env-first with `settings.json` `tts.region` demoted to a fallback value edited by the dropdown (Plan A). New settings field `tts.region_env_var` (legacy files load the default automatically), `resolve_azure_region` gains a backward-compatible `variable_name` parameter, and `AzureTTSAdapter` now validates the region slug without re-reading the environment (prevents a custom env-var name being silently overridden by the default `AZURE_SPEECH_REGION`).
- Reorganized the settings dialog: removed the three static notes (LLM/TTS grey key notes and the NT$0 red note), merged the duplicate LLM and Azure connection-test buttons into one request button per service (`連線測試並載入模型清單`, `取得 Azure 聲線清單（含連線測試）`), collapsed each API key into a single `名稱｜值｜☑顯示｜儲存｜清除` row with an independent show checkbox, and limited the TTS Provider dropdown to `azure`.
- Removed the retired `llm.mock_mode` settings field and the hidden `_save` behaviour that force-wrote it; remote authorization keeps its per-call NT$0 gate. Legacy settings files that contain `mock_mode` or an LLM `provider: "mock"` are loaded with those fields dropped/normalized, and the TTS provider default is now `azure` (legacy `mock` values still load unchanged pending Phase 2 evaluation).
- Aligned transient LLM request retries with the API contract: two retries after the initial attempt, with 2-second and 5-second waits.
