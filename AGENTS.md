# AGENTS.md — bidcheck 开发上下文与工作规范

在新会话接手本项目时，请先阅读本文件、`README.md` 与 `ENGINEERING_CONTEXT.md`；每完成重要架构迭代或跑出评测数字，同步将工程权衡与踩坑沉淀至 `docs/interview-notes.md`。

## 1. 项目定位与目标

- **一句话目标**：给定一份公开招标文件 + 单份或**《价格/报价》《商务》《技术》三分册**投标文件（`.pdf` / `.docx`，支持扫描件与证照贴图按需离线 OCR），自动抽取实质性要求 / 废标条款，逐条核验响应情况，输出 `满足 / 不满足 / 无法判断` + 分册原件页码逐字引用 + 理由；并用**注入已知缺陷的合成投标文件**对 `long-context / rule+long-context / rag / agent` 四套方案与五大模型后端（`DeepSeek / 智谱 / OpenAI / Gemini / Ollama`）做可复现的定量评测。
- **求职角色**：补齐“生产级 LLM 应用 + 定量评测闭环”核心作品集，支撑产业数字化、文档智能 / LLM 评测、ToB 解决方案 / FDE 三个方向。
- **硬性止损线**：**2026-12-31 前必须跑出第一版端到端评测数字**（已于 `2026-12-09` 提前 22 天达成，并于 `2026-12-13` 完成 W1～W5 全量开源交付）。

## 2. 当前已完成进度（截至 2026-12-13，W1～W5 已全部收官并开源上线）

- ✅ 工程骨架、`uv` 环境（Python 3.12）、`schema.py` 核心数据结构
- ✅ `src/bidcheck/llm.py`：统一 OpenAI 兼容多厂商层（`DeepSeek / 智谱 / OpenAI / Google Gemini / Ollama`），默认关思考或最低思考档、兼容 `max_completion_tokens` 与 Gemini 工具调用 `extra_content` 思考签名回传、带 429/5xx 退避重试、截断告警与 `parse_json_object`（含截断数组抢救）容错解析
- ✅ `src/bidcheck/parse/`：PDF（`pymupdf` 正文块与线框表格按坐标交错 + 窄列软折行缝合）+ Word（`python-docx` 段落与表格原序提取、横向合并单元格去重、单元格内多行条款 `↵` 保留、分页符与字符预算切逻辑页）
- ✅ `src/bidcheck/taxonomy.py` + `docs/categories.md`：定稿四大维度 **18 类核心核验项 + 1 兜底类**分类体系（明确 `default_disqualifying` 与 `rule / llm / rule+llm` 分工，兼容前端简写别名）
- ✅ `src/bidcheck/extract/`：招标文件条款抽取器（18+1 类约束与四大必抽区 Prompt、16k 分页滑窗 + 截断二分重试 + 指纹去重 + CLI），已在 `T02` 实测冷启动召回 `96.2%` / `F1=0.869`
- ✅ `src/bidcheck/gold.py` + `data/labels/T02_gold.json`：历史金标准迁移与 v2 打分器，并完成 `T02` 公开施工标书真值定稿（79 条采纳 / 20 条剔除附备注）
- ✅ `src/bidcheck/judge/long_context.py`：长上下文基线核验器（分批核验、强制逐字摘录页码引用、未返回项兜底对齐、超长截断标记）
- ✅ `src/bidcheck/server.py` + `web/`（`index.html`、`compare.html`、`categories.html`、`labels.html`、`progress.html`）：支持真实文件上传抽取/核验、多模型横向对比、真值查看与落盘
- ✅ `eval/inject/` + `data/synthetic/sggk_v1/`：合成招投标文件与 10 类已知缺陷注入器（生成 12 份多页合成投标变体 + `manifest.json`，共 192 个带真值评测点），并在 `B99_multi_hard.docx` 实测跑通端到端抽取+核验（`TP=3/3, FP=0, FN=0`）
- ✅ `eval/run_eval.py` + `reports/eval_sggk_v1_latest.md`（**提前 22 天达成 12/31 止损线目标**）：跑通 `deepseek` 与 `zhipu` 双模型 192 点基线对比（抽取 `F1=1.000`；`long-context` 核验均为 **缺陷召回率 `92.3% (12/13)`、合规误报率 `0.00% (0/179)`、缺陷 `F1=0.960`、页码与引文原真率 `100%`**），抓获双模型中文大写金额 `D02` 共性幻觉
- ✅ **W4 核心工程升级已全部落地并通过评测**（`pytest` 27 项测试全绿）：
  - `src/bidcheck/judge/rules.py`：确定性规则引擎（中文财务大写转 `Decimal`、限价、有效期、工期、质保期比较与证照过期布尔短路），100% 根除 `D02` 大小写幻觉
  - `src/bidcheck/retrieve/hybrid.py` + `src/bidcheck/judge/rag.py`：BM25 + N-gram TF-IDF 余弦 + RRF 混合检索器与同批次块去重 RAG 核验器
  - `src/bidcheck/judge/agent.py`：折叠目录大纲 + 多步工具调用（`search_bid` / `read_bid_page` / `verify_amount_or_date`）+ 小模型缺失项追问守卫
  - `reports/eval_sggk_v1_latest.md` & `reports/eval_sggk_long95_v1_latest.md`：跑完 10 页标准集（192 点）与 **95 页长标书高压集（64 点）** 四方案 × 双模型对比矩阵（`RAG` 与 `Agent` 均达 `100.0%` 召回 / `F1=1.000`；95 页下 `long-context` 召回跌至 `40.0%`，而 `RAG` 保持 `100.0%` 且节省 `89.1%` 输入 Token / `79.4%` 成本）
- ✅ **真实电子招投标实战拼图已补齐**（`pytest` 48 项测试全绿）：
  - `src/bidcheck/parse/ocr.py` + `loader.py`：接入限线程离线 `RapidOCR`（`intra_op_num_threads=2` + `<=1600px` 降采样 + 文本框同行表格列重组 + `Tesseract` 兜底），支持**纯图片扫描 PDF（如盖章版报价函）**与**证照扫描贴图混合页**两级按需离线 OCR；自动跳过电子招标 `.docx` 插图与高密度矢量 CAD 图纸页，并按 `价格/报价→商务→技术` 优先级分配极速 OCR 预算（`BIDCHECK_MAX_OCR_PAGES`）
  - `merge_bid_volumes` + `server.py` + `web/{index,compare}.html`：支持同时或依次上传**《价格/报价 PDF》+《商务 PDF》+《技术 PDF》三分册**，自动联合建库核验并精确回溯至各分册原件页码；支持 `/api/job_status` 实时进度轮询、右侧分歧栏独立滚动、`.zip/.xlsx` 报价清单边界防呆提示、省略号引文分段高亮与报告 JSON 离线导入/导出
  - 已完成 `DeepSeek / 智谱 / OpenAI / Google Gemini` 四厂商 × 三方案 12 组同台实测横评
- ✅ **W5 开源交付已全部完成**（`pytest` 48 项测试全绿，公开仓库 `https://github.com/silverashashash/bidcheck`）：
  - 完成门面级 `README.md`（含 Mermaid 全链路架构图、三组核心定量评测表与 8 幕高清实操动图 `docs/demo.gif`）
  - 完成技术复盘长文 `docs/blog-post.md` 与跨 Agent 工程真相档案 `ENGINEERING_CONTEXT.md` 同步
  - `.gitignore` 白名单隔离 `sample_docs/` 与非公开 `data/labels/*`，全历史密钥与敏感路径扫描 0 命中

## 3. 仓库核心工程文档导航

- `ENGINEERING_CONTEXT.md`：跨 AI Agent 协同的完整模块职责、HTTP API 契约与技术选型档案
- `docs/categories.md`：四大维度 18+1 类合规核验项定义、否决判定准则与 `rule / rule+llm / llm` 路由字典
- `docs/interview-notes.md`：10 组核心架构权衡、Bad Case 归因与真实标书踩坑修复实录
- `docs/blog-post.md`：技术复盘长文（可直接发布至技术社区或附入作品集）

## 4. 红线与开发规范

1. **数据合规红线（公开仓库最高优先级）**：本仓库已公开托管于 `https://github.com/silverashashash/bidcheck`，仓库与评测集**严禁**放入任何非公开真实招投标文件。`data/raw/*`、`sample_docs/`（本地实测目录）及非白名单 `data/labels/*`（仅放行公开脱敏金标准 `T02_gold.json`）均已通过 `.gitignore` 隔离，**严禁使用 `git add -f` 强行提交本地实测文件**。
2. **密钥安全**：绝不在代码、测试、日志、前端响应或聊天中输出 `.env` 中的明文 API Key。
3. **测试与代码质量**：每完成一个模块同步补 `pytest` 单元测试（用临时合成数据），提交前运行 `uv run ruff check src tests eval` 与 `uv run pytest -q`。
4. **当前下一步（W6：求职材料转化与面试冲刺）**：
   - 将 `bidcheck` 提炼为中英文简历置顶核心项目经历（针对产业数字化 / 文档智能与 LLM 评测 / ToB FDE 三方向适配）
   - 基于 `docs/interview-notes.md` 整理 20 道项目深挖面试题库并开展 2 轮模拟面试
   - （可选技术加分项）本机安装 Ollama 补跑一组纯内网离线模型对照，或将 `docs/blog-post.md` 发布至知乎/掘金
