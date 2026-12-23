# 聲線範例聆聽（獨立小工具）

列出三區聲線並播放範例：Gemini 預建 30 支、Azure 臺灣華語（zh-TW）3 支、
Azure 多語聲線（臺灣腔）4 支。每支範例朗讀同一句：
「夜裡的風輕輕吹過窗邊，小風箏看著月亮，慢慢閉上眼睛，準備聽一個溫柔的故事。」

## 三種用法

1. **DreamStory 設定頁**：Gemini／Azure 聲線欄位旁的「範例聆聽」按鈕開啟
   同一視窗，「選用此聲線」帶回對應 provider 的欄位，儲存設定後生效。
2. **獨立執行**（在 repo 根目錄）：

   ```powershell
   python -m app.voice_samples
   ```

   獨立模式下按鈕是「複製聲線 ID」，把 ID 複製到剪貼簿並顯示。
3. **打包成單一執行檔**（Windows，repo 根目錄）：

   ```powershell
   pyinstaller --onefile --windowed --name VoiceSampler `
       --add-data "app/voice_samples/assets;app/voice_samples/assets" `
       tools/voice_sampler.py
   ```

   產出 `dist\VoiceSampler.exe`。`--add-data` 把音檔放進 exe，
   執行時解壓到 `sys._MEIPASS`；`dialog.voice_samples_dir()` 偵測
   `sys.frozen` 後以相同相對路徑 `app/voice_samples/assets` 解析，
   原始碼執行與打包執行共用同一套路徑邏輯。PyInstaller 只在打包機
   需要（已列在 `requirements-dev.txt`），主程式不新增相依套件；
   播放用標準庫 `winsound`，僅 Windows 可播。

## 範例音檔

放在 `assets/<provider>/<聲線ID>.wav`（ID 中的 `:` 改為 `_`），
16 kHz mono WAV。缺檔的聲線列照常顯示、播放鈕停用，補檔不需改程式：

- `assets/gemini/`：30 支齊全（AI Studio 網站產生）。
- `assets/azure/`：7 支齊全（zh-TW 3 支＋多語 4 支，2026-12-23 以 Speech Studio 網站產生、語速 0.8；多語聲線以 `<lang xml:lang="zh-TW">` 包文字產生臺灣腔，合成時程式自動加同樣的 lang 標籤）。

比較條件提醒：Gemini 範例由 AI Studio 網站以睡前風格指示產生、Azure 範例
語速 0.8，生成條件不完全一致；Azure 的中文形容為主觀聽感、非原廠保證，
Gemini 英文形容為官方標示。
