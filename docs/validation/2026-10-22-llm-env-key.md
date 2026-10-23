# LLM 執行期環境 Key 與設定儲存驗證

日期：2026-10-22  
範圍：`LLMSHARE_API_KEY` 執行期來源、Credential Manager fallback、單次測試欄位及一般設定儲存  
類型：本機自動化驗證；不是 Live API 驗收

## 驗證命令

```powershell
.\.venv\Scripts\python.exe -m pytest -q tests/unit/test_llm_credentials.py tests/unit/test_settings_dialog_llm_connection.py tests/unit/test_settings_dialog_save.py --basetemp .pytest-tmp
.\.venv\Scripts\python.exe -m pytest -q tests/integration/test_llm_adapter.py --basetemp .pytest-tmp
.\.venv\Scripts\python.exe -m pytest -q --basetemp .pytest-tmp
.\.venv\Scripts\python.exe -m compileall -q app tests
```

## 結果

- Resolver 與 GUI 定向測試：17 passed。
- LLM adapter loopback Stub 測試：18 passed。
- 完整測試套件：143 passed、2 skipped（111.16 秒）。兩個 skip 是執行環境缺少可用 Tcl/Tk，無法啟動 Azure Speech GUI 測試。
- Python 編譯檢查：exit code 0。
- 首次預設沙箱執行無法建立系統暫存目錄，且 loopback socket 被沙箱拒絕；改用工作區 pytest 暫存目錄，並在核准的本機 Stub 測試範圍內重跑後通過。

## 覆蓋範圍與限制

- 驗證環境 Key 優先、空白環境值 fallback、Credential Manager fallback/不可用、錯誤/repr 遮罩，以及 `generate`、`polish_text`、`list_models` 使用同一解析規則。
- 驗證欄位 Key 僅供單次 `/models` 測試、一般設定在 Credential Manager 不可用時仍可保存、欄位 Key 不寫入 JSON，並驗證清除 Credential Manager Key 時環境變數仍優先。
- 自動化只用假 Key、假環境、假 Credential Manager、假 adapter 及 loopback Stub；沒有送出真實服務請求，也未驗證外部帳務或額度。
- `docs/validation/2026-10-22-llm-one-shot-key.md` 是前次修訂的歷史證據，未改寫。
