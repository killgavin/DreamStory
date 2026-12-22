# 40 句級朗讀韻律（Sentence Prosody）

狀態：2026-12-18 Gavin 核准實作（紙鳶 Azure TTS 研究 V2 + 三方討論），
已推送（句級韻律 commit `1b39cd0`、柔和優先修訂 `9b95cca`）。
未真實 API 驗證；聽感待 Windows 實機 A/B 試聽。

## 問題

四階段各一 rate/pitch，段內每句同速，聽起來是「四段不同速度」而非
「一句話裡有心情」。

## 設計

- 定稿後（審查/修稿結束、草稿保存後）一次獨立 LLM 標註呼叫。
  程式分句並給句子與完整子句（逗號/分號/冒號邊界、相鄰子句各至少 4 字、頓號不切；連續句末標點合併不拆句）穩定 ID
  （`s{段}-{句}`、`c{段}-{句}-{子句}`）；LLM 只回稀疏語意標註
  （intent/pace/pause_after），不改文字、不輸出 SSML 或數字。
- 解析驗證：schema_version 須為 1（否則整份回落）；未知/重複/非字串 ID、壞 enum 個別丟棄；子句只允許 intent/pace，停頓僅句級；整份壞 JSON 或呼叫失敗
  回落階段韻律，不阻止草稿產出。取消（LLM CANCELLED 或 cancel event 已設定）
  一律傳播為 JobCancelled，工作結束於 CANCELLED，不吞成回落。
- 映射（Python，`app/story/prosody.py`，`sentence-prosody-v3`）：
  稍快 ×1.06（子句敘述連讀）、稍慢 ×0.94（情緒落點），相對階段基準相乘，絕對 rate 夾擠
  [0.75, 1.05]；winding_down/ending 程式端禁加速、不加正 pitch，降溫階段不套上揚 contour；
  intent pitch 微調 ±0.5～1.5%。子句標註覆蓋句標註的對應範圍。
- 停頓統一管理：有句級 span 時 Sentenceboundary-exact 明確輸出 0ms（統一停頓契約，不靠省略推定），句停改由
  span 的明確 `<break>` 承擔（階段句停 + brief 150ms / reveal 400ms）；
  段末由 paragraph trailing 承擔；chunk 邊界上的句停改走 trailing
  （取 max，不疊加）。Comma-exact 維持。
- SSML：扁平 sibling `<prosody>` 絕對 rate/pitch（不用巢狀相對值），
  phoneme 發音標記在 span 內正確保留；發音標註跨越 span 邊界時合併衝突
  範圍的相鄰 piece（保留首段 rate/pitch 與末段停頓、丟棄 contour），
  發音修正永不被裁切或丟棄。contour 為獨立開關、預設關，
  只套完整句（≥8 字）的 discovery/curious/reassuring/ending。
- 功能開關：設定「句級朗讀韻律」預設開、「音高輪廓 contour」預設關。
  關閉時不呼叫標註、合成回原流程。
- 呼叫上限：開啟時原創 8、成語睡前 8、成語一般 9（確認對話框呈現
  「句級韻律標註 1 次」）；關閉時維持 7/7/8。
- 相容性：標註存 manifest 可選欄位 `prosody`，綁定故事 snapshot hash；
  編輯後 hash 不符自動失效（save_edited_draft 直接清除），未編輯重產
  revision 繼承且不增加標註呼叫，舊 manifest 無欄位照舊；
  `prosody.version` 與現行版本不符時回落階段韻律，不把舊 unit ID
  依新分句規則重新綁定到別的句子。匯入/直接朗讀無標註。
  快取 key 納入 prosody 版本與 span 清單；無 span 時 key 形狀不變。
- Mock：Fake 標註 fixture（每段首句 slower/reassuring/brief）；
  mock 時長依 span 加權 rate 與 break 停頓鏡射。

## 未驗證

真實 Azure 聽感（2026-12-19 試聽後轉柔和優先：取消 ×1.12/×0.88 放大與強制快慢對比，改 ×1.06/×0.94；子句切割拼接感、contour 是否傷聲調）、
標註品質與稀疏程度，待實機 A/B：基準版 vs 句級版同篇試聽。

- 一般（非睡前）模式使用區分版韻律 prompt，不套睡前降溫約束。

- 2026-12-19 柔和優先（Gavin 核准前三名，取代當時未推送的放大版）：稍快
  ×1.06／稍慢 ×0.94（夾擠 [0.75, 1.05] 不變），prompt 稀疏標註、不強制
  快慢對比，子句敘述連讀稍快、落點稍慢；`PROSODY_VERSION` 升
  `sentence-prosody-v3`，舊標註回落階段韻律、快取以版本隔離。相鄰同參數
  span／SSML piece 合併（帶停頓者不向前合併，break 不遺失），減少切分
  破壞詞組連讀。Dragon 聲線警告保留（只警告不阻擋）；三種 zh-TW 聲線
  預設可選供咬字 A/B。
