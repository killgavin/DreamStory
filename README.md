# DreamStory

DreamStory 是依據 SDD v1.0-RC6 建置的 Windows x64 / Python 3.12 繁體中文桌面原型。原始規格 ZIP 已歸檔於 [`archive/specifications/2026-10-22/DreamStory_SDD_v1.0_RC6.zip`](archive/specifications/2026-10-22/DreamStory_SDD_v1.0_RC6.zip)；SHA-256 記錄在同目錄的 `ARCHIVE.md`。

## 目前版本範圍

- A–D 為可離線驗收的 Mock 原型：貼上／UTF-8 TXT 直接朗讀或 Mock 修飾、工作歷史／恢復，以及音訊後製流程。主題故事與語音已拆成兩個明確步驟；主題故事生成使用設定的 LLM，生成後可編輯草稿，再明確開始語音工作。
- 主畫面為單頁版面（無頁籤切換）：左欄「建立故事」設定與「工作歷史」，右欄大編輯器與操作按鈕；視窗預設 1280x900、最小 1000x700，可拉大或最大化，編輯器與歷史列表隨視窗伸展。
- Fake LLM 與 Mock TTS 不需 Key、不送出網路請求。Mock MP3 是提示音測試產物，**不含故事朗讀**；本原型不能當成正式有聲故事產品。
- LLM 與 Azure Speech 金鑰只從設定指定的 Windows 使用者環境變數讀取；設定檔只記錄變數名稱。設定頁可遮罩／顯示值、儲存或清除使用者層變數。程式不再讀取或管理 Windows Credential Manager；既有項目不會由程式遷移或刪除。
- Azure Speech REST adapter、聲線清單更新及 TTS 路由只有使用者明確操作時才連線。真實帳務／額度、服務限制與聲線聽感驗收仍屬階段 E；自動測試使用 stub/fake transport，不呼叫真實服務。
- Gemini 3.8 Flash TTS（`specs/42-gemini-tts-integration-plan.md`）：設定 Provider 新增 `gemini`（預設仍 `azure`，既有設定不改寫）；標準庫 urllib 直連 `generativelanguage.googleapis.com/v1beta/models/gemini-3.8-flash-tts:generateContent`，金鑰只讀環境變數 `GEMINI_API_KEY`（設定可改變數名、不存 settings.json），聲線獨立 `gemini_voice_id`（預設 Achernar）；設定頁依 Provider 隱藏無關欄位，Gemini Key 可唯讀查模型清單驗證（不合成、不付費；只證明 Key 可認證與模型是否列出，不保證額度／帳務或實際合成成功），主畫面聲線下拉依 Provider 顯示（Gemini 預建聲線／Azure 候選；歷史 Gemini 工作記錄的自訂聲線會顯示並沿用，舊 Azure 聲線改用 Gemini 時會在警告與費用確認明示回退聲線，不無聲回落）。整篇一次生成（超 6,000 字才依段落邊界切大段，不切 500 字小段），固定短 style 版本化重用；付費 API，產生語音前跳費用確認（明示抵免額折抵與預計呼叫次數，fail closed）；有啟用中的發音校正時阻擋並提示改用 Azure，不靜默忽略。自動測試全 mock transport，不呼叫付費 API；真實試聽待 Windows 實機驗證。
- 長片段語音合成會依句子切成約 500 字一段逐段送出（超長單句先依標點、最後才硬切；發音設定位置會正確平移到各段、不會被切斷），每段獨立重試與快取、完成後接回整段，進度會顯示第幾段；Azure HTTP 逾時 120 秒、每段總上限 150 秒，避免整篇一次送出因合成加下載太久而逾時。
- Azure Speech 失敗時，錯誤詳細會區分本機網路問題與 Azure 伺服器問題：網路層只記錄安全類別（`Azure Speech network error (timeout/dns/connection/ssl/network)`），HTTP 回應只記錄狀態碼（如 `Azure Speech server error (HTTP 503)`，認證／額度／拒絕請求亦同）；例外原文、URL、金鑰與回應內容都不會寫入 manifest 或顯示在畫面上。錯誤代碼與重試行為不變。工作失敗對話框會顯示這段詳細（有 LLM 診斷時接在其後），不會只剩通用說明。
- 時長選項由設定中的 `story.duration_options_min` 提供；聲線候選由 `tts.voice_candidates` 提供，設定頁可更新 Azure `zh-TW` 清單或手動新增 ID。輸出預設仍為 `%USERPROFILE%\Music\DreamStory`。
- FFmpeg 與 ffprobe 必須由執行環境自行安裝並加入 `PATH`；為維持來源與授權界線，建置包不包含這兩個外部二進位。

## 故事規劃與架構審查

三種生成模式共用同一副骨架：「（成語一般先查證）→ 主題判讀＋規劃 → 寫作 → 架構審查 → 最多兩輪有界修正 → 可編輯草稿」。規劃階段自動判讀主題類型（意象／人物場景／情節前提／情緒品格／成語寓意／知識問題／個人回憶），不新增 UI 類別；成語丟進原創睡前走純寓意虛構，開頭先交代故事前提再進小問題、不提編造或成語、不講出處，結尾一句帶出用法，知識主題不編未查證數據，個人回憶不補造細節。

- 睡前模式（原創睡前、成語睡前）規劃選模板（出門回家／小問題／晚安巡禮／圓形重複），並定下小問題、最刺激時刻（不晚於全篇 70%）、解決位置（75% 前，之後不新增情節或人物）、重複安頓句、降落畫面與感官漸弱；四階段比例 20/45/25/10（結尾只占最後一成）。成語一般模式不套睡前約束。
- 成語睡前走直接寓意（2026-12-16 聽成品後改定）：不查證、不講出處，開頭先用一至兩句交代故事前提（時間、地點、主角與日常狀態）再進小問題，不跳進動作事件、不提編造、虛構、成語或來歷，寓意由情節演出，結尾一句話自然帶出成語正確用法；成語典故模式維持查證與橋接，未查證的研究仍不可能得到 `PASS`。
- 規劃快照存進 manifest 的可選欄位 `plan`，舊 manifest 照常載入；`prompt_version="v3"` 的 pacing 語意不變，生成流程版本與規劃摘要另外加入故事快取鍵，舊快取鍵形狀不變。
- 本機自動檢查分 ERROR／HINT／METRIC 三級（見下），規劃的 refrain 重複豁免。每次生成操作最多遠端呼叫：原創 8 次、成語睡前 8 次、成語一般 9 次（含查證與定稿後句級韻律標註 1 次；設定關閉句級韻律或 TTS 選 Gemini 時為 7/7/8，Gemini 不吃 SSML 韻律標註故跳過該次呼叫），確認對話框會如實寫明；授權與 NT$0 政策不變。句級朗讀韻律：定稿後 LLM 標註句子/子句（柔和優先、稀疏標註）意圖與節奏，程式映射稍快 ×1.06／稍慢 ×0.94（夾擠 0.75–1.05、結尾不加速）與語意停頓，contour 音高輪廓為實驗開關預設關；標註綁定文字 hash，編輯後自動失效。詳見 [`specs/40-sentence-prosody.md`](specs/40-sentence-prosody.md)。詳見 [`specs/32-story-planning-review.md`](specs/32-story-planning-review.md) 與 [`specs/33-direct-metaphor-filler-bgm.md`](specs/33-direct-metaphor-filler-bgm.md)。
- 睡前配音 A+（2026-12-20 試聽）：新設定預設語速 **0.80**（既有已存設定不改寫，請在介面自行選 0.80）；階段 factor 0.96／1.00／0.96／0.94、硬下限 0.75，收束／結尾句停 700／900 ms 靠停頓放慢；音高依聲線分流，女聲全程 0%、男聲 YunJhe 尾端 -1／-2%（女聲降音高會像男生）；階段增益 0／0／-0.6／-1.2 dB 加結尾 12 秒漸弱 -1.8 dB，尾端總降幅 -3 dB。詳見 [`specs/37-bedtime-audio-profile.md`](specs/37-bedtime-audio-profile.md)。
- 背景音樂依內容配樂：規劃階段同一次呼叫順便產出配樂提示（氛圍、場景質地如海浪呼吸／細雨沙沙／森林微風／夜晚蟲鳴、速度、明亮度、旋律密度、四階段強度），本機程式據此合成一首主題曲：每篇故事由內容種子決定 3–5 音主旋律動機（開頭出現、結尾回返，同一篇重混音主題不變），無震音柔和鋼琴和弦式伴奏（低音根音＋三和弦同時下鍵、延音重疊，探索段半小節換和弦）全程連續（對白停頓不留空檔），四階段編曲密度與色彩跟著情節走（小問題段轉暗加密、降落段稀疏放慢），場景質地墊底；前奏 6 秒／尾奏 15 秒在旁白時段之外，不擠壓四階段邊界。舊故事與匯入文字無規劃時以關鍵字判斷氛圍／場景，走同一引擎。標準函式庫、確定性種子、無費用、無新增呼叫；混在旁白下方並淡入淡出，音量預設 -15 dB、可調 -24～-6 dB（既有設定保留原值）；主畫面右下「設定…」→「故事輸出設定」可開關與調音量，預設開，開啟時輸出檔名加 `-bgm`。
- 「產生語音」可重複按：故事完成後按鈕與編輯器保持可用，切換人聲或速度（或編輯文字）再按，會以目前 UI 選擇建立修正版子工作（檔名加 `-rN`，歷史列表掛在原工作下），舊 MP3 與原工作保留不覆寫；同文字／人聲／速度重按走 TTS 快取不重複呼叫。詳見 [`specs/34-resynthesize-revision.md`](specs/34-resynthesize-revision.md)。
- 故事文字格式契約：一個 segment 是一個自然段落、段內不含換行，段間空行由程式統一加入（新產出 `text_format_version=2`）；舊工作維持原串接方式，發音位置與快取不受影響。詳見 [`specs/36-text-format-contract.md`](specs/36-text-format-contract.md)。
- 聽覺敘事提示詞：現行寫作路徑（原創／成語睡前／成語一般／匯入修飾）加入「為耳朵寫」規則——數字時間單位寫念法、長句拆解可省略主詞、逗號只放換氣點、不全面禁短句、不過度口語化（允許自然口語句型）／不主持人口吻／不向聽眾提問／不刻意製造維持注意力的懸念（情節自然未知可保留）；衝突優先順序依模式區分，睡前模式才套睡前氛圍與能量往下，成語一般以史實與寓意理解優先，匯入修飾保留原文情緒與能量走向。架構審查新增次要的聽感快篩（最多 3 點依嚴重排序合併同類、輕微問題不單獨退件、數字縮寫僅可預期明顯誤讀才退件、多音字僅正確發音仍誤解才退件、純 TTS 誤讀不逼改文字、自然朗讀的必要助詞允許），修稿只做最小局部修改。生成流程版本 `plan-review-v9`（v9：設定時長改參考值、Gemini 跳過句級韻律標註）、polish 提示詞版本 `polish-v3`。詳見 [`specs/38-listening-narrative-prompts.md`](specs/38-listening-narrative-prompts.md)。
- 本機查核分級：確定缺陷（開頭 meta、segment 段內換行）為 ERROR 可驅動修正；未轉寫數字／時間／單位縮寫、驚嘆號、標點堆疊為 HINT，同類合併限量併入審查輸入供判斷、不得僅因提示退件；「的」密度與單句數量、長句、重複句為 METRIC 統計記錄，不退件、不送審查者，審查改以語意判斷過度修飾且明文不得以「的」數量退件。不新增呼叫，上限維持 7／7／8。詳見 [`specs/39-local-check-levels.md`](specs/39-local-check-levels.md)。

## 成語典故故事模式

建立故事畫面可切換「原創睡前故事」、「成語典故故事」與「成語睡前故事」。內容類型（原創／成語）與敘事風格（睡前／一般）分開保存；舊工作缺少風格欄位時，原創仍視為睡前，既有成語仍視為一般敘事。

成語一般模式的流程是「查證 → 創作 → 獨立審查 → 可編輯草稿 → 分鏡」；成語睡前跳過查證直接創作：

- 先在 manifest 保存典故研究快照（成語、解釋、原出處、來源、人物、核心事件、因果、結果、寓意、不可改動史實、未確認事項），再生成故事。研究與故事分開保存，可追溯。
- 查證狀態由程式判定：`VERIFIED`／`PARTIAL`／`UNVERIFIED`。沒有外部取得的來源時一律 `UNVERIFIED`；模型自己寫出的網址不會被當成已查證來源，也無法把工作標成已查證。
- 一般成語故事使用原有提示詞與驗證政策：不要求四階段、不限制 2–4 位角色。成語睡前故事不做研究查證，直接以寓意發想，要求四階段依序出現；20/45/25/10 比例與字數範圍均為軟性指引。
- 純朗讀文字才會送進 TTS；角色標籤、分鏡說明、來源網址與製作備註會被驗證器擋下。生成後停在 `DRAFT_READY`，不自動合成語音。
- 審查狀態以 `PASS`／`NEEDS_REVISION`／`UNVERIFIED` 保存；成語一般模式未查證的研究不可能得到 `PASS`，成語睡前無查證狀態、乾淨草稿可 `PASS`。
- 可依目前保存的故事產生動畫分鏡並匯出 Markdown。故事一旦編輯，舊分鏡與審查狀態即失效，必須重新產生，避免混用不同版本。

離線測試與目前的預設執行環境不提供真實搜尋服務：`IdiomResearchService` 接受注入式 `ResearchSourceProvider`，未設定時只會產生明確標示 `UNVERIFIED` 的研究快照，不會捏造出處。

## 故事時長估算統一與 TTS 校準

- 新工作的原創生成、成語生成、草稿朗讀預估與分鏡估時，共用 `app/tts/duration.py` 的 `PacingPolicy`；暫定 fallback 為 **250 字/分鐘（rate=1.0）**。250 是暫定值，**不是**已實測證明的最佳語速，也不宣稱已校準。
- 舊工作維持原語意：`v1`／`v2` 原創與舊成語（`idiom-v1`）仍使用 180 字/分鐘生成基準。新工作以 `prompt_version="v3"` 作為政策與快取識別，舊快取鍵與舊 prompt 位元級不變，不清除任何既有資料。
- 字數只是 ±15% **軟性**建議：偏離不拒收、不阻擋輸出、不自動重生；實際播放時間一律以 `ffprobe` 量測為準。
- 分鏡版本為 `v2:<pacing policy>`（`v2:pacing-v2` 為新工作 250、`v2:pacing-v1` 為 180 基準），如實記錄計時基準。舊 `v1` 分鏡仍可依故事 SHA-256 驗證，不會只因版本字串失效；草稿修改仍使分鏡失效。
- 離線 TTS 校準已於 2026-12-22 退役（時長為參考值）；新工作不再寫 `audio-metadata.json`／`cache-refs.json`／`story-identity.json` sidecar，舊工作目錄的既有檔案保留不動、讀取相容層仍在。

## 本機執行

需要 Windows x64、CPython 3.12、FFmpeg 與 ffprobe。

```powershell
py -3.12 -m venv .venv
.venv\Scripts\python.exe -m pip install --requirement requirements.lock
.venv\Scripts\python.exe -m app
```

設定與工作資料預設存於 `%LOCALAPPDATA%\DreamStory`，MP3 預設輸出至 `%USERPROFILE%\Music\DreamStory`。貼上或匯入他人文字前，使用者必須確認具有適當使用權；原始文字保存在工作目錄，修飾結果另存且不覆寫原文。故事草稿保存在工作 manifest，編輯稿是後續語音生成的依據。

設定檔 v1/v2 會在載入時遷移非機密偏好至 v3；舊 Azure Region 環境變數的有效值會一次遷移至設定檔中的 `tts.region`，但環境變數本身不會被刪除。舊 Credential Manager 值保持在作業系統，不會被本程式讀取、寫入、清除或遷移。使用者層環境變數可供同一 Windows 使用者執行的程序讀取。

## CLI 模式（不開 GUI）

臨時需要故事＋配音時可用命令列，流程與 GUI 相同（規劃→寫作→審查修正→配音含背景音樂），設定讀同一份設定檔（provider、聲線、金鑰環境變數、背景音樂），不另存一份。

不加參數逐一詢問（Oracle imp/exp 風格，每題 Enter 用預設值）：

```powershell
.venv\Scripts\python.exe -m app.cli
```

加參數一行跑完（批次檔可用；缺的值在終端會再詢問，無終端時只有 `--topic` 必填）：

```powershell
.venv\Scripts\python.exe -m app.cli --mode idiom-bedtime --topic 刻舟求劍 --minutes 10 --tts
.venv\Scripts\python.exe -m app.cli --topic 狐狸和月亮 --no-tts
.venv\Scripts\python.exe -m app.cli --topic 狐狸和月亮 --provider azure --voice zh-TW-YunJheNeural --yes
```

- `--mode`：`original`（原創睡前故事）／`idiom`（成語典故故事）／`idiom-bedtime`（成語睡前故事）。
- `--provider`／`--voice`／`--rate`／`--output-dir` 只覆蓋本次執行，不寫回設定檔。
- 費用確認與 GUI 相同：遠端 LLM 與 Azure F0 先確認，Gemini 付費在草稿完成後以實際快取未命中次數確認；`--yes` 跳過全部確認供批次使用。取消語音時故事文字仍會保存。
- 完成後印出故事文字（`.txt`，與音檔同資料夾）與 MP3 路徑；`--print-story` 另印全文。錯誤訊息印到 stderr，exit code 非零（Ctrl+C 為 130）。
- 也可以 `pip install -e .` 後用 `dreamstory-cli` 指令；要打包成 exe 用 `tools/dreamstory_cli.py`（console 版，指令見該檔開頭），GUI 的 `DreamStory.spec` 不受影響。

## 驗證與打包

```powershell
powershell -NoProfile -ExecutionPolicy Bypass -File scripts\check.ps1
powershell -NoProfile -ExecutionPolicy Bypass -File scripts\build.ps1
```

建置腳本會檢查 Python 3.12 x64／Windows、FFmpeg 工具，安裝 `requirements.lock`，執行離線測試，再建立 PyInstaller onedir 目錄並啟動 `--self-check`。封裝完成後需將整個 `dist\DreamStory` 資料夾一起交付；FFmpeg／ffprobe 仍是外部 PATH 依賴。

原始 A–D Mock 驗收記錄（84 項）見 [`docs/validation/2026-10-22-local-mock.md`](docs/validation/2026-10-22-local-mock.md)。2026-10-22 Azure Key 管理追加驗證：Azure 單元測試 53 項通過；7 個 GUI 整合情境逐項通過；PyInstaller onedir、EXE self-check 與 fake-key 封裝掃描通過。全套 pytest 有 106 項通過、11 項 localhost LLM Stub 測試因沙箱 socket PermissionError 失敗，另 1 項因目前 venv Tcl/Tk 資料缺漏而跳過。未呼叫真實 Azure；詳見 [`docs/validation/2026-10-22-azure-key-management.md`](docs/validation/2026-10-22-azure-key-management.md)。

## 授權

本專案採保留所有權利（All Rights Reserved），未授權第三方使用、複製、修改或散布。詳見 [`LICENSE`](LICENSE)。
