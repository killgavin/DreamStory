# 「產生語音」可重複按：切換人聲／速度建立修正版

> 分類：S2（GUI 狀態、revision 子工作與輸出身分跨模組變更）
> 狀態：已依 2026-12-16 Gavin 要求實作並推送（commit `b764045`）；實作當時只做本機修改與離線測試、未呼叫真實 API、未新增套件。

## 1. 行為

- 主題生成模式故事完成後，「產生語音」按鈕保持可按（工作執行中才停用），編輯器保持可編輯。
- 切換人聲（voice_combo）或速度（rate_combo）後再按，用目前 UI 選的值重新合成；首次合成同樣套用 UI 當下選擇，不再用草稿建立時的舊值。
- 每次重產建立新的 revision 子工作：`parent_job_id` 指向原工作（從修正版再按也掛回原工作，不巢狀），`revision_number` 與發音修正版共用同一遞增序號。舊 MP3 與舊 manifest 保留不覆寫。
- 輸出檔名：修正版在既有 `<標題>-<job_id 前 8 碼>` 後加 `-rN`（背景音樂開啟時再加 `-bgm`），例如 `星光小徑-abcd1234-r1-bgm.mp3`。原版命名不變。
- 歷史列表沿用既有修正版呈現（「修正版 #N｜標題」掛在原工作下），可選取播放／開啟；完成後 UI 切到新版本，按鈕可再按。
- Azure 免費額度確認對話框每次照常跳（`_prepare_azure_operation` 行為不變）。

## 2. 快取

- 同文字、同人聲、同速度重按：走既有跨工作 TTS 快取（cache key 已含 text/voice/rate/provider/發音 digest），不重複呼叫 TTS，只重新混音輸出新檔。
- 換人聲或速度自然產生新 cache key 與新音訊。

## 3. 文字編輯與發音設定

- 完成後編輯文字再按：用編輯後文字（沿用 `update_draft` 的驗證規則），原工作文字不變；「儲存草稿」不會覆寫已完成工作。
- 尚未產生語音的編輯只存在編輯器；切換工作／來源／關閉視窗時會先確認是否捨棄，不默默遺失。
- 發音 overrides：文字未改或編輯後原位置文字仍相同者，重新綁定到新文字 hash 後帶入子工作；位置已移位者保留為停用紀錄並在完成訊息警告，不默默套用到錯誤位置、也不刪除紀錄。
- 文字有改時，子工作不帶舊 storyboard／review／發音分析候選（已失效）；plan／research 快照保留為歷史。文字未改時全部帶入。

## 4. 實作要點

- `JobStore.create_resynthesis_revision_job`：建立子工作（SEGMENTING 起步）、序號遞增、原工作不動。
- `JobStore.update_request_voice_rate`：未完成工作套用 UI 人聲／速度。
- `JobRunner.synthesize_draft(..., voice_id=, rate=)`：完成狀態走子工作，其餘維持原地合成；發音檢查 prepared 路徑僅在人聲／速度未變且未完成時使用，否則走 synthesize_draft 套用新值（overrides 保留）。

## 5. 驗收

- `tests/integration/test_resynthesis_revision.py`：同值重按命中快取且舊檔保留、換人聲／速度套用新值、序號遞增且掛回原工作、編輯文字重產、override 重綁與移位停用警告（Fake/Mock TTS，不呼叫真實 API）。
- `tests/unit/test_gui_main_window.py`：完成後按鈕可按、執行中停用、儲存不覆寫完成版。
- Windows GUI 實機（按鈕狀態、歷史選取、確認對話框）待 Gavin 驗證。
