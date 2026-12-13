# OpenAI Provider 接入与小样本对照

2026-12-09 实测（台北时间）。

## 环境和调用链

- `bidcheck.llm` 导入时执行 `load_dotenv()`。项目目录可找到 `.env`，已存在的进程环境变量优先。显式传入 `provider` 优先于 `BIDCHECK_PROVIDER`。本机配置的全局默认是 `deepseek`，智谱使用通用端点和 `glm-4-flash`。
- `OPENAI_API_KEY` 和官方 `OPENAI_BASE_URL` 已配置。`OPENAI_MODEL` 未单独配置时使用 `gpt-6-luna`。OpenAI 与智谱共用 SDK、抽取 Prompt 和后处理。OpenAI 使用 `max_completion_tokens`、JSON 模式和 `store=false`，Luna 使用 `reasoning_effort=none`，Sol 使用 `low`。智谱请求沿用 `max_tokens`、`temperature=0` 和 `thinking.type=disabled`。
- 本地 PDF/Word 解析先生成带页码的文本，Word 单元格内换行保留为 `↵`。抽取器将页面按 16,000 字符预算切窗，默认重叠一页。Prompt 覆盖初审主表、公告资格、须知前附表和技术／格式硬条款，排除加分项、模板套话等噪音，要求按独立事项拆分、逐字保留条件和页码，并输出 `meta` 与 18+1 类 `requirements`。
- JSON 模式约束对象格式。后处理提取 JSON、归一化类别与页码、用条款指纹去重。多页输出截断时按页二分重抽，单页可抢救完整的数组元素。越界页码回填窗口首页，因此评测额外核对返回页码及原文。扫描件 OCR 与后续投标核验不在此次抽取样本内。

## 同样本实测

三个模型均使用同一份分页文本和抽取 Prompt。每个成功结果来自一次单窗请求，输出上限 3,200 Token，测试时关闭了 SDK 自动重试。耗时为 `LLM.chat` 记录的请求往返时间，含服务端处理。 [3 页全合成招标文件](../data/synthetic/sggk_v1/T_syn_sggk.docx) · [16 条金标准](../data/synthetic/sggk_v1/T_syn_sggk_gold.json)

| 实际返回模型 | 命中 / 真值 | P / R / F1 | 条款与真值逐字一致 | 页码 / 类别 / 否决标记 | 输入 / 输出 Token | 成功耗时 | 估算费用 |
|---|---:|---:|---:|---:|---:|---:|---:|
| `glm-4-flash` | 16 / 16 | 1.000 / 1.000 / 1.000 | 14 / 16 | 各 16 / 16 | 3,767 / 1,643 | 73.170 秒 | ¥0（免费档） |
| `gpt-6-luna` | 16 / 16 | 1.000 / 1.000 / 1.000 | 16 / 16 | 各 16 / 16 | 4,335 / 1,947 | 17.605 秒 | $0.001407 |
| `gpt-6.2-sol` | 16 / 16 | 1.000 / 1.000 / 1.000 | 16 / 16 | 各 16 / 16 | 4,335 / 1,951 | 27.202 秒 | $0.028180 |

- 使用项目一对一评分器，文本相似度阈值为 0.85，并额外逐字对齐金标准。智谱省略了 R10 的财务条款前缀和 R16 的开头 `★`，两条仍被评分器匹配。三个模型的 16 条摘录均可在各自标注页找到。项目级 `meta` 字段未计分。
- 智谱首试在 45.091 秒发生读取超时，未返回用量，随后用同样设置将超时上限放宽至 150 秒并成功。OpenAI 共发起两次推理，均正常结束且未截断。
- OpenAI 合计估算 **$0.029587**，按短上下文 Standard 未缓存单价和接口返回的 Token 数计算，未核对额度实际扣减。智谱按官方列出的免费档计。 [OpenAI 定价](https://developers.openai.com/api/docs/pricing) · [智谱 GLM-4 文档](https://docs.bigmodel.cn/cn/guide/models/text/glm-4)

## 模型选型

| 模型 | 标准输入 / 输出价（美元 / 百万 Token） | 适用范围 |
|---|---:|---|
| `gpt-6-luna` | $0.10 / $0.50 | OpenAI 常规抽取首选。支持现有分页 JSON 链路，`none` 模式可使用 Chat Completions 函数调用。 |
| `gpt-5.4-mini` | $0.75 / $4.50 | 400k 上下文与日期快照可用于固定版本对照。本轮未做推理实测。 |
| `gpt-6.2-sol` | $2.00 / $10.00 | 候选复核模型，适用于跨页约束、条件组合与语义拆分疑难项。现有 Chat Completions 可做无工具抽取和核验，函数工具调用需要 Responses API。 |

样本只有一份短标书。Luna 在该样本的条款抽取上达到 16/16 逐字匹配，成本约为 Sol 的 1/20；Sol 对复杂条款的增益仍需单独验证。金额和日期比较继续由项目的确定性规则处理。 [GPT-6 Luna](https://developers.openai.com/api/docs/models/gpt-6-luna) · [GPT-5.4 mini](https://developers.openai.com/api/docs/models/gpt-5.4-mini) · [GPT-6.2 Sol 接入说明](https://developers.openai.com/api/docs/guides/latest-model)

## 模型目录和凭据检查

`uv run python -m bidcheck.llm openai --list-models` 通过当前凭据成功获得 100 个模型 ID。目录包含快照、语音、图像、嵌入等不同用途，文本生成实测通过的型号是 `gpt-6-luna` 和 `gpt-6.2-sol`。 [List models 接口](https://developers.openai.com/api/reference/resources/models/methods/list)

现有 `.env` 已被 Git 忽略，本次补齐 `.env.local`、`.env.production`、`*.env`、`*.env.*` 和 `.envrc`，继续跟踪空密钥模板 `.env.example`。本机 `.env` 权限收紧为 `600`。对本地可达 Git 对象、当前索引和非忽略工作区文件扫描后，未发现现用 Key 或匹配 OpenAI Key 格式的字符串。

<details>
<summary>当前凭据返回的全部 100 个模型 ID</summary>

```text
chat-latest
gpt-4.1
gpt-4.1-2025-04-14
gpt-4.1-mini
gpt-4.1-mini-2025-04-14
gpt-4o
gpt-4o-2024-08-06
gpt-4o-2024-11-20
gpt-4o-mini
gpt-4o-mini-2024-07-18
gpt-4o-mini-transcribe
gpt-4o-mini-transcribe-2025-03-20
gpt-4o-mini-transcribe-2025-12-15
gpt-4o-mini-tts
gpt-4o-mini-tts-2025-03-20
gpt-4o-mini-tts-2025-12-15
gpt-4o-transcribe
gpt-4o-transcribe-diarize
gpt-5
gpt-5-2025-08-07
gpt-5-mini
gpt-5-mini-2025-08-07
gpt-5-nano
gpt-5-nano-2025-08-07
gpt-5-pro
gpt-5-pro-2025-10-06
gpt-5-search-api
gpt-5-search-api-2025-10-14
gpt-5.1
gpt-5.1-2025-11-13
gpt-5.2
gpt-5.2-2025-12-11
gpt-5.2-pro
gpt-5.2-pro-2025-12-11
gpt-5.3-codex
gpt-5.4
gpt-5.4-2026-03-05
gpt-5.4-mini
gpt-5.4-mini-2026-03-17
gpt-5.4-nano
gpt-5.4-nano-2026-03-17
gpt-5.4-pro
gpt-5.4-pro-2026-03-05
gpt-5.5
gpt-5.5-2026-04-23
gpt-5.5-pro
gpt-5.5-pro-2026-04-23
gpt-5.6-luna
gpt-5.6-sol
gpt-5.6-terra
gpt-6-astra
gpt-6-astra-healthcare
gpt-6-luna
gpt-6-sol
gpt-6.1-sol
gpt-6.1-sol-healthcare
gpt-6.1-terra
gpt-6.2-astra
gpt-6.2-astra-healthcare
gpt-6.2-sol
gpt-6.2-sol-healthcare
gpt-audio
gpt-audio-1.5
gpt-audio-2025-08-28
gpt-audio-mini
gpt-audio-mini-2025-12-15
gpt-image-2
gpt-image-2-2026-04-21
gpt-image-2.5-flare
gpt-image-2.5-flare-2026-09-08
gpt-image-2.5-sunburst
gpt-image-2.5-sunburst-2026-09-08
gpt-image-2.6-flare
gpt-image-2.6-sunburst
gpt-live-1
gpt-live-1.1
gpt-live-transcribe
gpt-realtime
gpt-realtime-1.5
gpt-realtime-2
gpt-realtime-2.1
gpt-realtime-2.1-mini
gpt-realtime-2025-08-28
gpt-realtime-mini
gpt-realtime-mini-2025-12-15
gpt-realtime-translate
gpt-realtime-whisper
gpt-transcribe
o3
o3-2025-04-16
omni-moderation-2024-09-26
omni-moderation-latest
text-embedding-3-large
text-embedding-3-small
text-embedding-ada-002
tts-1
tts-1-1106
tts-1-hd
tts-1-hd-1106
whisper-1
```

</details>
