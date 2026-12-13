# Gemini Provider 接入与小样本对照

2026-12-09 实测（台北时间）。

## 连通性与选型

Google 原生 `/v1beta/models` 返回 HTTP 200，使用新接入的 `bidcheck.llm gemini --list-models` 查询兼容端点，返回了相同的 68 个模型 ID。其中 54 个以 `gemini-` 开头，50 个目录条目声明支持 `generateContent`，包括部分音频、图片和预览模型。已在 BidCheck 付费层项目实测两款 Flash-Lite 的文本生成。 [模型目录接口](https://aistudio.google.com/api-reference/models)

Gemini 复用现有 `openai` SDK 和 Google 官方兼容端点。抽取沿用带页码文本、同一 Prompt、JSON 模式及后处理。两款 Flash-Lite 的低成本模式都显式传 `reasoning_effort=minimal`。本地已配置的 `gemini-3.1-flash-lite` 同时作为代码默认，`GEMINI_MODEL` 可切换至其他文本生成型号。 [Google 兼容协议](https://aistudio.google.com/docs/openai)

| 候选模型 | 标准文本输入 / 输出（美元 / 百万 Token） | 选型依据 |
|---|---:|---|
| `gemini-3.1-flash-lite` | $0.25 / $1.50 | 常规分页抽取首选。本次与 3.5 的条款完整性和字段准确率相同，单份约省 35%。 |
| `gemini-3.5-flash-lite` | $0.30 / $2.50 | 可作延迟敏感场景的对照。单次快约 0.64 秒，样本规模不足以估计稳定延迟或长文档质量差异。 |

价格采用 Gemini Developer API 的 Standard 档。 [Google 官方定价](https://aistudio.google.com/docs/pricing)

## 同样本实测

复用上一轮的 3 页全合成标书和 16 条人工真值。样本与标签 SHA-256 均与上一轮测量一致。每款 Gemini 仅发起一次抽取请求，单窗、输出上限 3,200 Token、关闭自动重试。 [合成标书](../data/synthetic/sggk_v1/T_syn_sggk.docx) · [金标准](../data/synthetic/sggk_v1/T_syn_sggk_gold.json) · [上一轮结果](openai_provider_smoke_2026-12-09.md)

| 实际返回模型 | 命中 / 真值 | P / R / F1 | 与真值逐字一致 | 页码 / 类别 / 否决标记 | 输入 / 输出 / 合计 Token | 请求耗时 | 按用量计价 |
|---|---:|---:|---:|---:|---:|---:|---:|
| `gemini-3.1-flash-lite` | 16 / 16 | 1.000 / 1.000 / 1.000 | 15 / 16 | 各 16 / 16 | 4,013 / 1,949 / 5,962 | 5.794 秒 | $0.00392675 |
| `gemini-3.5-flash-lite` | 16 / 16 | 1.000 / 1.000 / 1.000 | 15 / 16 | 各 16 / 16 | 4,013 / 1,942 / 5,955 | 5.152 秒 | $0.00605890 |

- 两款模型均省略 R16 原文开头的 `★`，保留条款正文和否决标记。项目评分器会归一化首部标记，因此两款仍获 16/16 命中。16 条返回文本都能在各自的标注页定位。
- 两个响应均正常结束，响应使用量未给出缓存 Token 或思考 Token 明细。按返回的输入和输出 Token、公开未缓存单价核算，两次抽取合计 **$0.00998565**。
- 另用一条合成要求验证现有 Agent。初次协议检查未回传工具调用签名，后续请求返回 HTTP 400。透传 Gemini 的 `extra_content` 后，真实 Agent 两轮成功找到第 1 页的 IP65 原文，判定低于 IP66。协议检查成功响应按用量合计 $0.00085400，本轮全部成功响应合计 **$0.01083965**。 [思考签名文档](https://aistudio.google.com/docs/thought-signatures?generate-content=true#openai) · [失败请求的计费规则](https://aistudio.google.com/docs/billing#am-i-charged-for-failed-requests)

## 入账核对

Google AI Studio 的 BidCheck 项目显示 **Tier 1**，用量页已出现两款 Flash-Lite。Billing 页显示 **$60.09 eligible GCP credits**。核对时 BidCheck 的 Spend 页尚未显示本轮费用明细，页面提示费用可能延迟超过 24 小时。表格按本轮请求的实测用量核算，最终账单入账金额及额度抵扣来源待 Google 更新。 [AI Studio Spend](https://aistudio.google.com/spend) · [Google 账单处理时间](https://aistudio.google.com/docs/billing#processing-times)

## 当前凭据返回的全部模型

<details>
<summary>展开 68 个模型 ID</summary>

```text
antigravity-preview-05-2026
antigravity-preview-09-2026
antigravity-preview-latest
aqa
deep-research-max-preview-04-2026
deep-research-preview-04-2026
gemini-2.5-computer-use-preview-10-2025
gemini-2.5-flash
gemini-2.5-flash-image
gemini-2.5-flash-lite
gemini-2.5-flash-native-audio-latest
gemini-2.5-flash-native-audio-preview-09-2025
gemini-2.5-flash-native-audio-preview-12-2025
gemini-2.5-flash-preview-tts
gemini-2.5-pro
gemini-2.5-pro-preview-tts
gemini-3-flash-preview
gemini-3-pro-image
gemini-3-pro-image-preview
gemini-3.1-flash-image
gemini-3.1-flash-image-preview
gemini-3.1-flash-lite
gemini-3.1-flash-lite-image
gemini-3.1-flash-lite-preview
gemini-3.1-flash-live-preview
gemini-3.1-flash-tts-preview
gemini-3.1-pro-preview
gemini-3.1-pro-preview-customtools
gemini-3.5-flash
gemini-3.5-flash-lite
gemini-3.5-live-translate-preview
gemini-3.5-transcribe
gemini-3.5-transcribe-live
gemini-3.6-flash
gemini-3.7-flash
gemini-3.8-flash
gemini-3.8-flash-lite-tts
gemini-3.8-flash-tts
gemini-3.8-live
gemini-3.8-live-extended-thinking
gemini-4-argon
gemini-4-carbon
gemini-4-hydrogen
gemini-4-live
gemini-4-live-translate
gemini-4-neon
gemini-decision-1
gemini-embedding-001
gemini-embedding-2
gemini-embedding-2-preview
gemini-flash-latest
gemini-flash-lite-latest
gemini-nano-banana-2.1
gemini-nano-banana-3
gemini-omni-1.1-flash
gemini-omni-1.2-flash
gemini-omni-flash-preview
gemini-pro-latest
gemini-robotics-er-2-preview
gemini-robotics-er-2-streaming-preview
gemma-4-26b-a4b-it
gemma-4-31b-it
genie-4
lyria-3-clip-preview
lyria-3-pro-preview
lyria-3.5
lyria-realtime-exp
nano-banana-pro-preview
```

</details>
