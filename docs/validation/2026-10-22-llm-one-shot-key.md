# LLM 連線測試欄位 Key 單次使用修訂驗證

日期：2026-10-22  
規格：`specs/09-zero-cost-policy.md`、`specs/10-llm-api-contract.md`  
計畫：`specs/archive/16-implementation-plan-draft.md` 第 8 節

## 變更範圍

- 設定頁 Key 欄位非空時，連線測試將此值只用於該次 `GET /models`；測試流程不讀寫 Windows Credential Manager。
- Key 欄位為空時，沿用 Credential Manager 中已儲存的 Key。
- 故事生成仍由原 Credential Manager 路徑取 Key；遠端測試仍需逐次確認主機與 NT$0 條件。
- `LLMSHARE_API_KEY` 不會由程式自動讀取；本次沒有連到真實 LLM 服務。

## 驗證結果

| 檢查 | 結果 | 證據／界線 |
|---|---|---|
| `pytest -q tests/unit/test_settings_dialog_llm_connection.py` | 通過 | 8 passed；覆蓋欄位 Key 單次使用、Credential Manager fallback/失敗、取消零請求、遮罩及背景工作執行緒。 |
| `pytest tests/integration/test_llm_adapter.py` | 通過 | 15 passed；只使用 loopback Stub，驗證 GET `/models` Bearer Key 與跨主機 redirect 不轉送。因 sandbox 初次 socket 呼叫回報 `PermissionError`，重跑時允許本機 loopback；沒有連到外部服務。 |
| `pytest -q` | 通過 | 131 passed、2 skipped，86.72 秒。略過項目為 Azure Speech GUI 測試，執行環境缺少可用 Tcl/Tk runtime，與本次改動無關。 |
| `python -m compileall -q app tests` | 通過 | CPython 3.12.14，exit code 0。 |

## 未涵蓋項目

- 沒有呼叫真實 LLM、消耗服務額度或執行遠端帳務驗證。
- 沒有做設定頁人工視覺版面檢查或重新建置 EXE。
- 明確按「儲存」仍使用既有 Credential Manager 保存流程；本修訂只讓「LLM 連線測試」可直接使用欄位值。
