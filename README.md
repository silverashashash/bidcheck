# bidcheck

招投标文件 AI 合规核验与评测框架（LLM + 规则混合，带可复现评测集）

> 给定一份招标文件和一份投标文件，自动抽取废标条款 / 实质性要求，逐条核验投标文件的响应情况，输出 `满足 / 不满足 / 无法判断` + 原文页码引用 + 判断理由；并用带已知缺陷的合成数据集对不同方案、不同模型做定量评测。

## 状态

🚧 开发中（2026-12 启动）

## 架构

```
招标文件 ─┐
          ├─► 解析(带页码) ─► 条款抽取(LLM 结构化输出) ─► 证据检索(BM25+向量) ─► 判断(规则 + LLM) ─► 核验报告
投标文件 ─┘                                                                      │
                                                                                  └─► 评测(召回/误报/引用准确率/成本)
```

三种核验方案对比：

1. **long-context**：整份文件塞进上下文直接判断（基线）
2. **rag**：检索相关段落后判断
3. **agent**：LLM 通过工具（search_doc / read_page / compute / check_date）自主取证

## 目录

```
src/bidcheck/
  parse/       文档解析（PDF/Word → 带页码结构化文本）
  extract/     条款抽取
  retrieve/    证据检索
  judge/       规则引擎 + LLM 判断
  llm.py       模型调用抽象层（DeepSeek / 智谱 / Ollama / OpenAI / Gemini）
  schema.py    数据结构
eval/
  inject/      缺陷注入（生成带已知真值的合成投标文件）
  run_eval.py  评测入口
data/
  raw/         公开招标文件原件（不入 git）
  synthetic/   合成投标文件
  labels/      人工标注 / 真值
configs/       模型与实验配置
reports/       评测报告输出
```

## 快速开始

```bash
uv sync
cp .env.example .env   # 填入 API key
uv run python -m bidcheck.llm                                     # 测试模型连通性
uv run python -m bidcheck.parse data/raw/T01.pdf                  # 预览文档分页与表格解析
uv run python -m bidcheck.extract data/raw/T01.pdf --out T01.json # 抽取核验要求清单
uv run python -m bidcheck.server                                  # 启动网页端文件上传与实时核验 (http://127.0.0.1:8766)
```

### 切换到 OpenAI

在本地 `.env` 填写 `OPENAI_API_KEY`。省略 `OPENAI_BASE_URL` 和 `OPENAI_MODEL` 时，
使用官方 `https://api.openai.com/v1` 和 `gpt-6-luna`。可在网页模型选择器切换、用
`--provider openai` 单次指定，或在 `.env` 设置 `BIDCHECK_PROVIDER=openai` 更改默认供应商。
显式参数优先于默认供应商，已有进程环境变量优先于 `.env`。

```bash
uv run python -m bidcheck.llm openai --list-models
uv run python -m bidcheck.extract data/synthetic/sggk_v1/T_syn_sggk.docx --provider openai
uv run python -m bidcheck.extract data/synthetic/sggk_v1/T_syn_sggk.docx --provider zhipu
```

`gpt-6-luna` 可用于现有 Chat Completions 的条款抽取和 Agent 工具调用。
`gpt-6.2-sol` 可用于疑难条款抽取与无工具的核验方案，函数工具调用需要 Responses API。
参见 [OpenAI 接入与小样本对照](reports/openai_provider_smoke_2026-12-09.md)。

### 切换到 Google Gemini

在本地 `.env` 填写 `GEMINI_API_KEY`。省略 `GEMINI_MODEL` 时使用 `gemini-3.1-flash-lite`，
省略 `GEMINI_BASE_URL` 时使用 Google 官方 OpenAI 兼容端点。
可在网页选择 Google Gemini、在 CLI 加 `--provider gemini`，或用
`BIDCHECK_PROVIDER=gemini` 设置默认供应商。

```bash
uv run python -m bidcheck.llm gemini --list-models
uv run python -m bidcheck.extract data/synthetic/sggk_v1/T_syn_sggk.docx --provider gemini
GEMINI_MODEL=gemini-3.5-flash-lite uv run python -m bidcheck.extract data/synthetic/sggk_v1/T_syn_sggk.docx --provider gemini
```

参见 [Gemini 接入、模型目录与小样本对照](reports/gemini_provider_smoke_2026-12-09.md)。

## 数据合规

仅使用**公开**招标文件（公共资源交易平台等）与**自行合成**的投标文件，不包含任何非公开业务资料。
