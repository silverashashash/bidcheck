# AGENTS.md — bidcheck 开发上下文与工作规范

在新会话接手本项目时，请先阅读本文件与 `README.md`；每完成重要架构迭代或跑出评测数字，同步将工程权衡与踩坑沉淀至 `docs/interview-notes.md`。

## 1. 项目定位与目标

- **一句话目标**：给定一份公开招标文件 + 一份投标文件，自动抽取实质性要求 / 废标条款，逐条核验响应情况，输出 `满足 / 不满足 / 无法判断` + 原文页码引用 + 理由；并用**注入已知缺陷的合成投标文件**对 `long-context / rag / agent` 三种方案与多个国产/本地模型做可复现的定量评测。
- **求职角色**：补齐“生产级 LLM 应用 + 定量评测闭环”核心作品集，支撑产业数字化、文档智能 / LLM 评测、ToB 解决方案 / FDE 三个方向。
- **硬性止损线**：**2026-12-31 前必须跑出第一版端到端评测数字**；若届时未出数，立即砍范围，严禁继续扩充外围功能。

## 2. 当前已完成进度（截至 2026-12-01）

- ✅ 工程骨架、`uv` 环境（Python 3.12）、`schema.py` 核心数据结构
- ✅ `src/bidcheck/llm.py`：统一 OpenAI 兼容模型层（DeepSeek / 智谱 / Ollama），默认关思考、带 429/5xx 退避重试、截断告警与 `parse_json_object` 容错解析；`.env` 已配好 `DEEPSEEK_API_KEY`（默认，`deepseek-chat` 已实测连通）与 `ZHIPU_API_KEY`（Coding Plan 接口 `glm-4.5-air` 已实测连通，体验卡 2026-12-08 到期）
- ✅ `src/bidcheck/parse/`：PDF（`pymupdf` 正文块与线框表格按坐标交错）+ Word（`python-docx` 段落与表格原序提取、横向合并单元格去重、单元格内多行条款 `↵` 保留、分页符与字符预算切逻辑页）
- ✅ `src/bidcheck/taxonomy.py` + `docs/categories.md`：定稿四大维度 **18 类核心核验项 + 1 兜底类**分类体系（明确 `default_disqualifying` 与 `rule / llm / rule+llm` 分工，兼容前端简写别名）
- ✅ `src/bidcheck/extract/`：招标文件条款抽取器（嵌入 18+1 类约束 Prompt、剔除主观打分项与程序条文、保留分号不截断与 `↵` 并列拆分规则、分页边界滑窗 + 指纹归一化去重 + CLI）
- ✅ `src/bidcheck/judge/long_context.py`：长上下文基线核验器（分批核验、强制逐字摘录页码引用、未返回项兜底对齐、超长截断标记）
- ✅ `src/bidcheck/server.py` + `web/index.html`：零额外依赖本地 Web 服务（`http://127.0.0.1:8766`），支持网页端拖拽/点击上传 `.pdf / .docx`，既可**单传招标文件抽取条款并导出标注 JSON**，也可**双传招投标文件跑完整端到端核验**；`pytest` 13 项测试全绿

## 3. 本机可复用的历史工程参考（只读借鉴，不直接搬涉密数据）

- `~/DEV/ai-tender-project/`：此前推进到提取与 10 模型评测阶段的工程，可参考：
  - `src/tender_extractor.py`、`src/bid_extractor.py`：招标/投标提取 Prompt 与切分规则（分号不切分、换行并列情形拆分、签章图像边界说明）
  - `tools/score_extraction.py`、`src/evaluation_review.py`：提取打分与争议归因思路
  - `.env` 中另存有智谱通用开放平台标准 Key（`ZHIPUAI_API_KEY`，配 `https://open.bigmodel.cn/api/paas/v4/` + `glm-4-flash` 永久免费可用，12/08 体验卡到期后可切换过去）
- `~/JobHunting/career-workspace/career_forge/2.Areas/bidcheck项目/bidcheck-项目规格与计划.md`：Obsidian 库中的配套规划文档

## 4. 红线与开发规范

1. **数据合规红线**：仓库与评测集**严禁**放入任何非公开真实招投标文件（如历史项目中的内部采购/应答文件）。`data/raw/` 仅放公开平台下载的招标文件（来源记入 `data/raw/SOURCES.md`），投标文件一律使用自行构造/缺陷注入的合成文件。
2. **密钥安全**：绝不在代码、测试、日志或聊天中输出 `.env` 中的明文 API Key。
3. **测试与代码质量**：每完成一个模块同步补 `pytest` 单元测试（用临时合成数据），提交前运行 `uv run ruff check src tests` 与 `uv run pytest`。
4. **当前下一步（W1 收尾 → W2）**：
   - 准备 3–5 份公开招标文件放入 `data/raw/` 并登记 `SOURCES.md`，用 `uv run python -m bidcheck.extract` 跑通并人工复核修正 1 份作为抽取真值（`data/labels/`）
   - 实现 `src/bidcheck/judge/`（`long-context` 基线核验）
   - 实现 `eval/inject/` 合成投标文件与缺陷注入脚本
