# Changelog

## Unreleased

### Added

- Added source-bound pronunciation candidates and manually confirmed Bopomofo overrides, with manifest schema v2 and v1 read compatibility.
- Added chunked, per-request-authorized LLM pronunciation analysis, Azure SAPI phoneme SSML, disposable sentence previews, and child-job pronunciation revisions.
- Added pronunciation-aware provider, segment, and cross-job cache identities while retaining the prior cache key for empty overrides.

### Changed

- Aligned transient LLM request retries with the API contract: two retries after the initial attempt, with 2-second and 5-second waits.
