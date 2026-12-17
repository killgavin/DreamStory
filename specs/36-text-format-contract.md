# 35 — 故事文字格式契約（段落斷行）

2026-12-17 Gavin 核准，晴空／ChatGPT／Gemini 三方共識最小版。

## 問題

產出文字有時段落間有空行、有時全部擠在一起。量測兩份 manifest：
樣本 A 20 個 segment、段內無換行；樣本 B 7 個 segment、段內約 34 處
空行。提示詞未定義 segment 粒度，程式以無分隔串接，LLM 兩種理解
都合規，顯示結果卻不一致。

## 契約

- 一個 segment = 一個自然段落，段內不得有換行或空行。
- 段間空行由程式統一處理，模型不自行加入。
- 每段建議 2–5 句、不硬性限字數；對話可獨立成段；index 連續。

## 版本分流

manifest 新增 `text_format_version`：

- 舊檔無此欄位 = 1，維持無分隔串接，發音 offset 與快取 hash 零影響。
- 新產出 = 2，段間以空行（`\n\n`）串接。

所有全文取得（編輯器、TTS 快照、發音 offset、快取／分鏡 hash、
背景音樂關鍵字判斷、校準）統一走
`app/story/text_format.py:canonical_story_text(story, version)`，
segment 在全文中的範圍由 `segment_text_ranges` 計算（v2 跳過分隔符）。

路徑歸屬：

- 新生成／修飾（polish）／手動編輯儲存：正規化後存 v2。
- 未編輯重產（revision）：繼承父版格式，offset 與段快取不變。
- 編輯後重產：v2；發音設定以新 canonical 文字重新綁定，對不上停用。
- 發音修正版：繼承父版；需重新切段時子工作以 v1 記錄（切段精確
  平鋪原 canonical 文字，offset 不動）。
- 匯入 TXT／貼上直接合成：原文不可變、無 story，維持原樣（版本 1）。

## 正規化

LLM 輸出解析後、寫入 manifest 前執行（`normalize_story`，冪等）：
`\r\n`／`\r` 統一 `\n`；段首尾空白去除；段內任何換行串（含單一
換行，視為段落／對話邊界）拆成多個 segment，繼承 phase、重編
index、`estimated_sec` 按字數比例分配；空白段移除，phase 不得因此
消失。審查／修稿輸出走同一正規化。

## 簡體字檢查

`_SIMPLIFIED_ONLY` 原僅約 30 字，「石头」的「头」不在表內而漏檢。
擴充為約 270 個常見簡體專用字（與繁體寫法不同者），繁體常用字
不誤殺，並加回歸測試。

## 不做

舊 manifest 批次遷移、TTS 停頓改造（空行停頓長度無保證，之後
再議）、發音定位重構。生成流程版本升 `plan-review-v6`（與 Phase 1 睡前敘事品質合併時，`plan-review-v5` 已被該批正向創作指引使用，合併後提示詞集合以 v6 作為新快取識別）。
