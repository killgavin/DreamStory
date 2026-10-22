# DreamStory SDD v1.0-RC6（整合版）

本套文件以 Windows x64 / Python 3.12 / Tkinter / 台灣中文 10 歲兒童睡前故事 / MP3 為目標。

## 已確認
- LLM：OpenAI-compatible API `https://llm-share.duotify.com/v1`；測試模型 `deepseek-v4.1-flash`；Bearer API Key。
- LLMShare 為既有月租，額度耗盡後不可使用；每篇額外按次 API 費用 NT$0（不含既有月租）。
- 正式 TTS：Azure Speech，但帳號申請與真實整合延後；A～D 使用 Mock TTS。
- Ollama 與 edge-tts 不列入 v1 實作。

## 閱讀順序
先讀 `specs/08-decisions.md`、`specs/12-phased-delivery.md`、`specs/09-zero-cost-policy.md`、`specs/10-llm-api-contract.md`、`specs/13-azure-deferred.md`；其餘規格為背景與驗收依據。**RC5 文件優先於 RC3/RC4 的衝突描述。**

## 交付界線
A～D 完成僅代表 Mock 原型與部署可驗收；正式 MP3 語音品質驗收需階段 E 的 Azure 實測。

## RC6 新增
`specs/14-existing-story-longform.md`：貼上/TXT、直接朗讀／AI 修飾、長篇分段與恢復；以 RC6 決策為準。
