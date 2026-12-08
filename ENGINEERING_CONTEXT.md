# ENGINEERING_CONTEXT.md — `bidcheck` 跨 Agent 协同工程上下文文档

> **文档性质**：面向多 AI Coding Agent（Gemini / Codex / Claude Code 等）及人类开发者的**持续维护型工程真相文档（Living Engineering Context）**。任何新接入本仓库的 Agent 在开展代码审查、架构评估、缺陷排查或功能开发前，必须先阅读本文档及 `AGENTS.md`。
>
> **快照元数据（Snapshot Metadata）**
> - **生成时间**：`2026-12-03T22:30+08:00`
> - **工作区路径**：`/Users/silverashashash/DEV/bidcheck`
> - **当前 Git 分支**：`main`
> - **最新已提交 Commit**：`1657082` (`docs: add AGENTS.md handoff and development guide`)
> - **⚠️ 工作区未提交状态警告（Critical）**：自 `1657082` 之后完成的 W1/W2 核心模块（共 **12 个已跟踪文件修改 + 15 个未跟踪新文件**，含 `taxonomy.py`、`extract/`、`judge/long_context.py`、`gold.py`、`server.py`、`web/compare.html`、`web/categories.html` 及测试集）**均处于未 `git commit` 的工作区状态**。协作 Agent **严禁执行** `git reset --hard`、`git checkout -- .` 或 `git clean -fd`。
>
> **信息可信度标签约定（Epistemic Tags）**
> - `[Confirmed Fact]`：经当前代码库、配置文件或物理文件核实的客观事实
> - `[Verified Result]`：在本工作区实际运行命令/测试/真实标书后观测到的可复现结果
> - `[User Requirement]`：用户明确提出的业务规则、功能要求或红线约束
> - `[Agent Decision]`：主力开发 Agent 自主做出的工程实现决策（含尚未经用户逐行确认的细节）
> - `[Unverified Assumption]`：尚未经端到端数据实证的技术或业务假设
> - `[Recommendation / Plan]`：面向后续迭代的计划或技术建议
> - `[Unknown]`：当前缺失或无法在沙箱/工作区内确认的信息

---

# 1. Project Overview — 项目概述

## 1.1 项目背景、业务目标及目标用户
- **一句话业务目标** `[User Requirement]`：给定一份公开**招标/采购文件**与一份**投标/响应文件**（`.pdf` 或 `.docx`），自动从招标文件中抽取实质性合规要求与否决（废标）条款，逐条核验投标文件的响应情况，输出 `满足 / 不满足 / 无法判断` + **原文页码逐字摘录证据** + 判断理由；并通过**注入已知缺陷的合成投标文件**，对 `long-context / rag / agent` 三种核验架构及多个国产/本地大模型（DeepSeek / 智谱 GLM / Ollama Qwen）开展可复现的定量评测。
- **项目定位与求职战略意图** `[User Requirement]`：本项目是用户的核心求职作品集工程，旨在补齐“**生产级 LLM 应用 + 定量评测闭环 + 领域规则混合架构**”实证作品，同时支撑三个投递方向：
  1. **产业数字化**（央国企招投标、供应链合规审查）；
  2. **文档智能 / LLM 评测工程**（长文档结构化解析、细粒度抽取 F1、RAG vs Agent 评测归因）；
  3. **ToB 解决方案 / FDE（Forward Deployed Engineer）**（规则与大模型边界划分、成本与延迟优化、可追溯人工复核工作台）。
- **目标终端用户画像**：央国企（特别是国家电网体系）采购评审辅助人员、投标单位标前合规自查专员，以及审阅本项目的技术面试官。

## 1.2 核心业务问题与核心工作流
真实招投标评审中最致命的风险是**「漏判废标项（False Negative）」**与**「大模型幻觉误判（False Positive / 算术与日期算错 / 假引用）」**。核心业务流分为两条闭环链路：
1. **在线合规预审工作流（单对或单份文件）** `[Confirmed Fact]`：
   - **单文件抽取与真值复核**：上传招标文件 → 带页码与表格坐标解析 → 抽取 18+1 类核验要求 → 人工在右侧原文面板核对、剔除噪音或补录漏项 → 可选落盘为金标准真值 JSON；
   - **双文件端到端合规核验**：上传招标文件 + 投标文件 → 获取招标核验要求清单（现抽或复用已确认清单）→ 逐条在投标文件中取证并判断 `满足 / 不满足 / 无法判断` → 标红「否决条款不满足」废标预警并支持人工改判与导出。
2. **离线定量评测与横向对比工作流（Benchmarking）** `[User Requirement]`：
   - 基于公开招标文件真值构造「100% 合规基准合成投标文件」→ 通过缺陷注入器定向制造已知废标缺陷变体（数值越界、证照过期、缺审计年份、偏离表“假无偏离真负偏离”等）→ 跑 `方案 × 模型` 矩阵 → 输出废标召回率、误报率、页码引用准确率、单份耗时与人民币成本。

## 1.3 功能需求与非功能需求
- **功能需求** `[User Requirement]`：
  - 支持 `.pdf` 与 `.docx` 解析并保留精确页码（逻辑页码）及表格行结构；
  - 覆盖 15–20 类核心合规核验项，明确每类是否默认废标及走规则引擎（`rule`）还是大模型（`llm`）；
  - 支持 `long-context`、`rag`、`agent` 三种核验方案与 `deepseek`、`zhipu`、`ollama` 多模型切换及网页端横向对比；
  - 提供合成投标文件缺陷注入与自动化评测脚本（`eval/`）。
- **非功能需求** `[User Requirement]`：
  - **可追溯性**：严禁无依据下结论，所有判断必须回溯至页码与原文片段；
  - **诚实模态边界**：纯文本解析无法观测实体红章真伪与手写笔迹，必须显式提示人工复核图像而非臆断；
  - **轻量化与可移植性**：Python 3.12 + `uv` 管理，Web 演示端零前端打包框架（原生 HTML/CSS/JS），后端优先使用标准库以降低部署摩擦。

## 1.4 用户明确提出的业务规则、红线约束与范围边界
1. **硬性时间止损线** `[User Requirement]`：**`2026-12-31` 前必须跑出第一版端到端定量评测数字**（对应进度表 `W3-1`）。若届时未出数，立即砍掉外围扩展，严禁功能蔓延。
2. **数据合规死红线** `[User Requirement]`：仓库与公开评测集**严禁**包含任何非公开内部真实招投标业务文件（如历史项目中的内部采购或供应商应答原件）。`data/raw/` 已被 `.gitignore` 排除，仅放公开平台下载的招标文件及标准空白范本；投标文件一律采用自行合成数据；提交入库的 `data/labels/*.json` 若涉及非公开测试文件必须脱敏或替换为公开标书真值。
3. **密钥安全红线** `[User Requirement]`：绝不在代码、日志、测试、前端响应或文档中泄露 `.env` 中的 API Key。
4. **明确不做的范围（Out of Scope for v1）** `[User Requirement]`：
   - **不做扫描件图片 OCR**（纯图片型 PDF 直接报错拦截）；
   - **不做旧版二进制 `.doc` 解析**（提示另存为 `.docx` 或 `.pdf`）；
   - **不做综合评分法的打分计算**（主观技术加分项、商务加分业绩在抽取阶段显式剔除，只做合规性 Pass/Fail 边界审查）；
   - **不做多投标人后台硬件围串标比对**（如不同投标人同一电脑 MAC/CPU 序列号比对，单份投标文件无法核验）；
   - **不做重型前端工程化重构**（不引入 React/Next.js 构建链）。

## 1.5 历史遗产与需求演变脉络（仅读代码无法获知的上下文）
用户在启动 `bidcheck` 前曾探索过三个本地前身目录 `[Confirmed Fact]`：
1. `~/DEV/投标文件合规性预审`（2026-06）：早期单文件 Claude 原型，仅将招标文件粗分为 `项目基本信息 / 资格要求 / 废标条款 / 评分标准` 四块。
2. `~/DEV/ai-tender-project`（2026-07 ～ 2026-10）：推进到 8～10 个模型批量提取对比（`tools/compare_web.py`），并由用户人工逐条核对了 `12E202采购文件`（实为国网 `SGCC-02-FWGK(2025)` 服务竞争性谈判采购文件）的 `废标条款.json`（87 个聚类簇，定稿采纳 48 条）和 `资格要求.json`（47 个聚类簇，定稿采纳 3 条），沉淀了 `score_extraction.py`（v2 模糊+截断匹配口径）。
3. `~/DEV/文件审查平台`（2026-09）：仅存放国网内部策略手册参考文档，无代码（受合规红线保护，不引入本项目）。

**从旧项目到 `bidcheck` 的关键需求演变**：
- **从「只抽不审」升级为「抽取 → 核验 → 合成缺陷评测」完整闭环**：旧项目停留在招标/投标各自独立抽取，未实现交叉合规判定与缺陷召回评测；
- **消除「资格要求 vs 废标条款」跨桶双杀痛点** `[Confirmed Fact]`：在旧项目的 `资格要求.json` 中，用户曾对大量条款写下备注 *“是废标条款不是资格要求”*（因资格不符本身即导致废标，不同模型放入不同数组导致一边算漏报、一边算误报）。`bidcheck` 将其统一合并为单一 `Requirement` 列表（通过 `category` 细分 18+1 类 + `is_disqualifying: bool` 标记是否废标）；
- **融入国网标准范本结构认知** `[User Requirement]`：在 2026-12-02 的讨论中，用户指出国网标书绝大部分废标条款集中在《评标办法前附表之二：初步评审标准》（公开招标系）或《第二章 6.5.2 否决情形表》（谈判系），且表格最后一行 `···` 会被项目单位填入多条换行分隔的补充废标项；同时第一章公告（专用资格）、第二章前附表（阈值与补充项）及第五/六章投标文件格式的硬性「注/编制说明」散落着关键落地指标。抽取规则已据此完成针对性演进。

---

# 2. Technical Architecture — 技术架构

## 2.1 技术栈及关键依赖 `[Confirmed Fact]`
| 层级 | 选型与版本（见 `pyproject.toml`） | 用途与选型理由 |
|---|---|---|
| 语言与包管理 | Python `>=3.12`（实测 `3.12.13`）+ `uv` + `hatchling` | 环境隔离快，锁文件 `uv.lock` 可复现 |
| 核心数据校验 | `pydantic>=2.7` | 统一定义内部领域模型与 JSON 序列化契约 |
| 大模型调用层 | `openai>=1.40` + `python-dotenv>=1.0` | DeepSeek、智谱 GLM、本地 Ollama 均兼容 OpenAI Chat Completions 协议，单 SDK 统一接入 |
| PDF 解析 | `pymupdf>=1.24` | 支持 `find_tables()` 线框表格识别与文本块 bbox 坐标混排，速度远快于 `pdfplumber` |
| Word 解析 | `python-docx>=1.1` | 支持 `iter_inner_content()` 段落与表格原序遍历及底层 XML `_tc` 合并单元格去重 |
| Web 服务端 | Python 标准库 `http.server.ThreadingHTTPServer` + `email.parser.BytesParser` | 零额外 Web 框架依赖，单命令同时托管静态页与 `multipart/form-data` 上传 API |
| 前端界面 | 原生 HTML5 + CSS3 + Vanilla JS（`web/*.html`） | 零构建步骤，支持离线打开演示模式与在线连接后端双态运行 |
| 质量工具 | `pytest>=8`（实测 `9.2.0`）、`ruff>=0.5` | 代码规范（行宽 100）与合成数据单元测试 |
| 数据库 | **无数据库（No DB）** | 状态与产物均以本地结构化 JSON 文件（`data/labels/`、`reports/`）及浏览器 `localStorage`（仅进度表）持久化 |

## 2.2 整体系统架构与数据流
```
                      ┌──────────────────────────────────────────────────┐
                      │            Web UI (http://127.0.0.1:8766)        │
                      │  index.html | compare.html | categories | progress│
                      └───────────────┬──────────────────┬───────────────┘
                   POST /api/extract  │  POST /api/check │  POST /api/compare
                                      ▼                  ▼
┌────────────────────────────────────────────────────────────────────────────────────┐
│                         src/bidcheck/server.py (HTTP Layer)                        │
└──────┬──────────────────────────────┬──────────────────────────────────┬───────────┘
       ▼                              ▼                                  ▼
┌──────────────────┐       ┌────────────────────────┐         ┌──────────────────────┐
│  bidcheck.parse  │──────►│    bidcheck.extract    │────────►│    bidcheck.judge    │
│  PDF / DOCX 解析  │ Page  │ 16k滑窗+二分防截断+去重 │ Req[]   │  long_context.py ✅  │
│  带页码与表格还原  │ 列表   │ 绑定 taxonomy 18+1 类   │         │  rule / rag / agent🚧│
└──────────────────┘       └──────────┬─────────────┘         └──────────┬───────────┘
                                      │                                  │
                                      ▼                                  ▼
                           ┌────────────────────┐             ┌──────────────────────┐
                           │   bidcheck.gold    │             │     bidcheck.llm     │
                           │ 历史真值迁移/v2打分 │             │ DeepSeek/智谱/Ollama │
                           └────────────────────┘             └──────────────────────┘
```

## 2.3 核心目录与模块职责清单 `[Confirmed Fact]`
- `src/bidcheck/schema.py`（94 行）：全局 Pydantic 数据契约（`Verdict`, `CheckMode`, `Page`, `TenderMeta`, `Requirement`, `ExtractionReport`, `Evidence`, `CheckResult`, `JudgeReport`）。
- `src/bidcheck/taxonomy.py`（299 行）：四大维度 **18 类核心核验项 + 1 兜底类**分类表定义（`CategorySpec`, `CATEGORIES`, `ALL_CATEGORIES`）、同义词/前端简写归一化（`normalize_category`）及抽取 Prompt 注入片段生成（`format_taxonomy_for_prompt`）。
- `src/bidcheck/llm.py`（181 行）：统一 OpenAI 兼容客户端 `LLM` 类。封装默认关闭 `thinking` 模式、`429/500/502/503/504` 指数退避重试、`finish_reason == "length"` 截断告警，以及 `parse_json_object()`（含 Markdown 代码块剥离与 `_salvage_truncated_array_json()` 截断数组回退闭合抢救）。
- `src/bidcheck/parse/loader.py`（209 行）与 `__main__.py`（34 行）：
  - `parse_pdf()`：用 `pymupdf` 识别表格 bbox，剔除落在表格内的重复普通文本块，按 `(y0, x0)` 阅读顺序交错重排正文与 `[表格]`，并通过 `_clean_cell(..., merge_soft_wraps=True)` 缝合 PDF 窄列视觉断行；
  - `parse_docx()`：用 `doc.iter_inner_content()` 按真实文档顺序交错读取段落与表格，通过 `id(cell._tc)` 对横向合并单元格去重，保留单元格内换行为 ` ↵ `，识别 XML 分页符（`w:type="page"` / `lastRenderedPageBreak`）并按 `target_page_chars=1800` 切分逻辑页；
  - `format_pages()`：拼接为 `【第 N 页】\n...` 文本。
- `src/bidcheck/extract/extractor.py`（352 行）与 `__main__.py`（78 行）：
  - `build_extract_system_prompt()`：融合国网/公共采购四大必抽区、四类严禁抽取噪音、表格同事项不拆 vs 末尾补充格跨事项必拆规则；
  - `build_page_windows()`：按 `max_window_chars=16000`、`overlap_pages=1` 切分页面窗口（跳过空白页但保留真实页码）；
  - `extract_from_pages()` / `extract_from_file()`：逐窗调用 LLM，遇 `res.truncated` 且窗口多于 1 页时**自动将窗口对半二分重抽**，最后经 `deduplicate_requirements()` 指纹归一化去重并按 `source_page` 编号 `R01..Rnn`。
- `src/bidcheck/judge/long_context.py`（198 行）：
  - `judge_long_context()`：将投标文件全文（上限 `max_bid_chars=90000`，超出置 `truncated_bid=True`）连同每批 `batch_size=15` 条 `Requirement` 送入模型逐批核验，强制要求 `page_no` + 逐字 `quote`，并对模型漏返回的 `req_id` 自动填充 `Verdict.UNKNOWN` 保证 1:1 对齐。
- `src/bidcheck/gold.py`（677 行）：
  - `normalize_clause()` / `match_clause()` / `score_extraction_lists()`：实现 v2 抽取评测口径（`exact` + `fuzzy>=0.85` + `contain>=15字` 分号截断单列统计），支持「应答人 / 响应供应商 / 投标人」跨范本术语等价映射；
  - `align_legacy_gold_to_pages()` / `build_gold_candidate()`：将旧工程金标准无损对齐到新标书原文页码，并与新模型抽取结果聚类合并；
  - `load_verified_requirements()`：读取 `adopted=True` 的真值条款转为 `list[Requirement]`。
- `src/bidcheck/server.py`（659 行）：本地多线程 HTTP 服务（默认 `127.0.0.1:8766`），托管 `web/` 并提供 `/api/health`、`/api/gold_list`、`/api/extract`、`/api/check`、`/api/save_gold`、`/api/compare` 六个接口。
- `src/bidcheck/retrieve/`、`eval/inject/`、`configs/`、`reports/`：当前仅保留空包或 `.gitkeep` 占位，尚未实现代码。

## 2.4 模块依赖关系与接口边界
- 底层依赖单向无环：`schema` ← `taxonomy` ← `parse` / `llm` ← `extract` / `judge` ← `gold` ← `server`。
- 各核心模块均支持依赖注入 `llm: LLM | None`（测试时传入内存桩对象 `_StubLLM` / `_SequenceLLM`，完全解耦网络调用）。

---

# 3. Implementation Status — 实现状态

## 3.1 功能成熟度矩阵（严格区分：已实现 / 已测试 / 已验收）

| 模块 / 功能 | 已实现 (Implemented) | 已测试 (Tested) | 已验收 (Accepted) | 真实状态说明 |
|---|:---:|:---:|:---:|---|
| `llm.py` 多后端调用与容错解析 | ✅ | ✅ 单元测试 + DeepSeek/智谱连通实测 | ✅ | Ollama 分支仅完成代码实现，尚未在本机启动 Ollama 实测 |
| `parse/` PDF & DOCX 带页码表格解析 | ✅ | ✅ 合成单测 + 17 份真实 PDF/DOCX 实测 | ✅ | 已修复 PDF 窄列软折行缝合 |
| `taxonomy.py` 18+1 类核验分类表 | ✅ | ✅ 单元测试（含别名归一化） | ✅ | 已同步生成 `docs/categories.md` 与 `web/categories.html` |
| `extract/` 招标条款抽取器与 CLI | ✅ | ✅ 桩单测 + `T01`(25页)/`T02`(46页) 真标书实测 | ⏳ 待最终验收 | `T02` 冷启动实测主表 48 行 100% 命中，待用户完成首份真值人工签收 |
| `gold.py` 历史金标准迁移与 v2 打分 | ✅ | ✅ 单元测试 + `T01` 实测（48/48 双命中） | ⏳ 待最终验收 | 已生成 `T01_candidate.json`，尚未由用户拍板定稿为 `*_gold.json` |
| `judge/long_context.py` 长上下文核验 | ✅ | ✅ 桩单测通过（**尚未用真实/合成投标文件做端到端 LLM 实测**） | ❌ 未验收 | 因尚无合成投标文件，仅验证了逻辑链路与桩测试 |
| `server.py` + `web/index.html` 上传抽取/核验/存真值 | ✅ | ✅ Handler 集成单测 + 用户网页端单传抽取实测 | ⏳ 部分验收 | 用户已在网页实测单传招标文件抽取；双传核验与「存为真值库」待用户实操验收 |
| `web/compare.html` + `/api/compare` 横向对比 | ✅ | ✅ Handler 单测通过（**尚未在浏览器跑真实双模型对比**） | ❌ 未验收 | 刚完成开发，需重启 `bidcheck.server` 后实测 DeepSeek vs 智谱 |
| `web/progress.html` 6 周进度追踪看板 | ✅ | ✅ 用户浏览器实测验证 | ✅ | 已修复时间轴比例尺与分屏拖拽 `ResizeObserver` 自适应 |
| `eval/inject/` 合成投标文件与缺陷注入 | ❌ 未实现 | ❌ | ❌ | W2 核心待办（目录为空） |
| `eval/run_eval.py` 批量评测与错误归因 | ❌ 未实现 | ❌ | ❌ | W3 止损线核心待办 |
| `judge/` 规则引擎（金额/日期/算术） | ❌ 未实现 | ❌ | ❌ | 排期 W4（目前 `taxonomy.py` 已定义 `CheckMode.RULE`，但核验全部走 `long_context.py` LLM） |
| `retrieve/` + `judge/` RAG 与 Agent 方案 | ❌ 未实现 | ❌ | ❌ | 排期 W4 |
| `extract/` 范本编号识别与 `template-diff` 快通道 | ❌ 未实现 | ❌ | ❌ | 已完成方案论证并记入 `docs/interview-notes.md`，暂未编码 |

## 3.2 Mock、Hardcode、临时方案及前后端真实集成状态 `[Confirmed Fact]`
1. **前后端真实连接状态**：
   - 通过 `.venv/bin/python -m bidcheck.server` 访问 `http://127.0.0.1:8766` 时，`index.html` 与 `compare.html` 均通过 `fetch('/api/...')` **真实上传文件并调用后端 Python 解析、抽取与核验逻辑**；
   - 当不启动后端直接双击打开 HTML（或点击页面上的「加载示例数据 / 加载对比示例」按钮）时，前端使用内置常量 `MOCK`（`web/index.html:198`）与 `SAMPLE_CHECK_CMP`（`web/compare.html:201`）展示静态演示数据，右上角 `#modeTag` 会明确区分 `🟢 在线模式` 与 `🟡 静态演示模式`。
2. **核验方案回退占位（Fallback）**：
   - 在 `index.html` 中若用户下拉选择 `rag` 或 `agent` 并提交 `/api/check`，`server.py:317` 会执行已实现的 `judge_long_context()`，并在响应 `meta.notice` 中显式返回提示：*“所选「rag/agent」方案排期在 W4 实现，本次已自动使用 long-context 基线完成真实核验。”*；
   - 在 `compare.html` 中，`rag` 与 `agent` 复选框当前显式设为 `disabled` 并标注 `(W4)`。
3. **成本估算硬编码**：
   - `server.py:_estimate_cost_cny()` 按硬编码公开单价粗算成本（DeepSeek 按输入 ¥2/M、输出 ¥8/M；智谱按输入 ¥1/M、输出 ¥4/M；Ollama 为 ¥0），未区分缓存命中（Cache Hit）折扣价。

## 3.3 当前 Git 状态与工作区特别注意事项 `[Confirmed Fact]`
- **分支与 HEAD**：`main` @ `1657082`（共 6 个历史提交：`a5e8943` → `6b0a933` → `b908d12` → `2f3fd57` → `260f6c6` → `1657082`）。
- **未提交变更清单**：
  - **已修改（12 个）**：`AGENTS.md`, `README.md`, `data/raw/SOURCES.md`, `src/bidcheck/extract/__init__.py`, `src/bidcheck/judge/__init__.py`, `src/bidcheck/llm.py`, `src/bidcheck/parse/loader.py`, `src/bidcheck/schema.py`, `tests/test_parse.py`, `web/index.html`, `web/progress.html`, `web/bidcheck-进度表.html`。
  - **未跟踪新增（15 个）**：`src/bidcheck/taxonomy.py`, `src/bidcheck/extract/extractor.py`, `src/bidcheck/extract/__main__.py`, `src/bidcheck/judge/long_context.py`, `src/bidcheck/gold.py`, `src/bidcheck/server.py`, `web/categories.html`, `web/compare.html`, `docs/categories.md`, `docs/interview-notes.md`, `tests/test_extract.py`, `tests/test_gold.py`, `tests/test_server_and_judge.py`, `data/labels/T01_candidate.json`, `data/labels/T02_施工公开_draft.json`。
- **与 `AGENTS.md` 文档的微小滞后差异**：`AGENTS.md` 第 2 节记录的是 `pytest 13 项测试全绿`，尚未写入随后新增的 `gold.py`、`categories.html`、`compare.html` 及新增后达到的 **18 项测试全绿**状态。

---

# 4. Technical Decision Log — 技术决策记录

## 4.1 统一 `Requirement` 清单 + 18+1 分类路由（放弃旧版「资格/废标」双数组）
- **决策来源**：`[Agent Decision]`（经用户审阅确认 `[User Requirement]`）
- **原因与背景**：旧工程将提取结果拆成 `资格要求` 和 `废标条款` 两个平行列表，导致同一条实质性资格要求（如营业执照、审计财报）因不同模型归类偏好不同而在评测时产生跨桶误判（双杀扣分），且无法指导下游哪条该调算术规则引擎。
- **当前方案**：统一为 `Requirement(req_id, category, text, is_disqualifying, source_page, section)`，通过 `taxonomy.py` 映射到 18 个核心类（5 类 `rule`、7 类 `rule+llm`、6 类 `llm`）+ 1 个兜底类 `其他实质性条款`。

## 4.2 抽取窗口收紧至 `16,000` 字符 + 输出截断自动二分重试 + 截断 JSON 抢救
- **决策来源**：`[Verified Result]` 驱动的 `[Agent Decision]`
- **失败经验记录**：初版将 `max_window_chars` 设为 `36,000` 字符。在首次实测 25 页真实国网标书 `T01` 时，因第二章否决情形表极其密集（单窗含 60+ 条完整长条款），模型输出在约第 609 行（`19,436` 字符）撞上 DeepSeek `max_tokens=8192` 硬上限，直接抛出 `JSONDecodeError` 崩溃。
- **解决方案**：
  1. 将默认窗口收紧至 `16,000` 字符（保留 `overlap_pages=1` 防跨页断表）；
  2. 在 `extractor.py` 中检测 `res.truncated`（`finish_reason == "length"`）：若当前窗口页数 `> 1`，自动按页数对半拆分为两个子窗口放回队列重抽；
  3. 在 `llm.py:parse_json_object()` 中增加 `_salvage_truncated_array_json()`，万一单页极端超长仍截断，自动回退至最后一个完整闭合的 `}` 补齐 `]}`，避免整窗丢失。

## 4.3 按「语义事项」智能切分单元格（放弃按 `\n` 正则硬切与按章节号硬跳过）
- **决策来源**：`[User Requirement]` + `[Verified Result]`
- **放弃的替代方案 1（正则按 `\n` 切分表格单元格）**：实查 4 份真实国网 `.docx` 标书发现：① 标准行如「投标保证金（目号 29 / 序号 7）」内部有 3 个回车分述电汇/保险/保函，但同属单一保证金事项，不能拆碎；② 表格最后一行替换 `···` 的项目补充格（如第 43/45/48 行）用换行混装了 4～5 个跨领域独立废标点，必须拆开，但末尾括号适用说明 *“（关于提供纳税证明…以本条款为准）”* 又必须并入前款不能单列。故无法靠正则硬切，必须在 Prompt 中定义「同事项不拆、跨事项补充格必拆、括号尾注并入前款」交由 LLM 语义切分。
- **放弃的替代方案 2（直接跳过第五/六章以省 Token）**：实查目录发现施工、服务公开、物资公开、服务谈判四类标书的章号完全不同（如第五章在施工标是工程量清单、在服务公开标是技术委托人要求、在物资标是供货要求、在谈判标才是应答文件格式），且格式章节内部的「注 / 编制说明」含有关键否决规则（如 *“Excel 版和盖章图片版报价明细表不一致按否决处理”*、*“分公司业绩不能用总公司业绩代替”*）。因此改为全书扫描 + Prompt 精准过滤「第一人称空白宣誓套话」与「`10.2` 后台硬件 MAC/CPU 横向串标日志细则」，在 `T01` 上实测将冗余候选从 93 条压降至 47 条且保持 48 簇历史真值 100% 召回。

## 4.4 关闭推理模型 `thinking` 模式作为抽取与基线核验默认配置
- **决策来源**：继承旧工程实证经验 `[Confirmed Fact]`
- **原因**：在 `llm.py:129` 对 `deepseek` 与 `zhipu` 默认传 `extra_body={"thinking": {"type": "disabled"}}`。条款抽取要求逐字忠实誊抄原文而非发散推理，开启思考模式不仅延迟翻倍，还会挤占 `max_tokens` 配额并增加改写原文的风险。
- **可重新评估空间**：后续在 W4 实现复杂 `agent` 多跳核验或疑难语义冲突判断时，可评估对 `judge` 阶段选择性开启 `thinking=True` 的收益成本比。

## 4.5 零外部 Web 框架依赖（标准库 `http.server` + `email.parser`）
- **决策来源**：`[Agent Decision]`
- **原因与临时妥协**：为了不改动 `pyproject.toml` 依赖锁、不引入 FastAPI/Uvicorn/python-multipart 额外安装步骤，直接用 Python 3.12 标准库实现了静态托管与 `multipart/form-data` 解析（注：Python 3.13 已移除旧 `cgi` 模块，故采用标准 `email.parser.BytesParser`）。
- **局限性**：上传请求体一次性读入内存（设了 `80MB` 上限），且长耗时 LLM 请求采用同步 HTTP 等待而非 SSE 流式推送进度。本地单人评测完全够用，若未来多并发部署可平滑替换为 FastAPI + SSE。

## 4.6 「范本 Diff 快通道 + 通用盲抽兜底」双路架构定位
- **决策来源**：`[User Requirement]` 启发 + `[Recommendation / Plan]`（已写入 `docs/interview-notes.md`，暂缓编码）
- **设计结论**：针对央国企标书首页带 `范本编号：SGCC-xx-xxxx(202x)` 且 `data/raw/招标文件/` 已备齐 13 套 2026 版 `.docx` 空白范本的特点，规划在主线评测跑通后增加 `template-diff` 模式（只将相对空白范本修改/标黄的区域送入 LLM），在评测中与 `general` 盲抽模式公开并列做消融实验（Ablation Study），避免测试集作弊嫌疑。

---

# 5. Data and Integration — 数据与系统集成

## 5.1 核心数据模型与业务含义（`src/bidcheck/schema.py`）`[Confirmed Fact]`
本项目无关系型数据库，所有核心实体由 Pydantic 模型约束并以 UTF-8 JSON 文件流转：
- `Page`: `{doc_id: str, page_no: int (>=1), text: str}` —— PDF 物理页或 DOCX 切分后的逻辑页，表格在 `text` 内以 `[表格]\n列1 | 列2` 表示，单元格内并列换行以 ` ↵ ` 表示。
- `Requirement`: `{req_id: str ("R01"..), category: str (19个标准中文类之一), text: str, is_disqualifying: bool, source_page: int, section: str}` —— 从招标文件抽出的单条可核验要求。
- `Evidence`: `{doc_id: str, page_no: int, quote: str}` —— 投标文件中的逐字摘录片段，前端用字符串匹配在对应页文本中 `<mark>` 高亮。
- `CheckResult`: `{req_id: str, verdict: "满足"|"不满足"|"无法判断", reason: str, evidence: list[Evidence], method: str}`。

## 5.2 本地 JSON 文件格式契约（注意当前存在的三种形态差异！）`[Confirmed Fact]`
`data/labels/` 下目前或即将存在三种略有不同的 JSON 顶层结构，协作开发时务必注意兼容：
1. **CLI 抽取初稿（`ExtractionReport`）** —— 如 `data/labels/T02_施工公开_draft.json`：
   - 顶层含 `doc_id, source_file, total_pages, meta, requirements, provider, model, windows, prompt_tokens, completion_tokens, latency_s`；
   - 其 `requirements` 元素**不含** `adopted` 字段。
2. **多源合并候选集（`gold.py` 输出）** —— 如 `data/labels/T01_candidate.json`：
   - 顶层含 `doc_id, source_file, total_pages, summary, model_runs, requirements`；
   - 其 `requirements` 元素含 `adopted: bool`, `sources: list[str]`, `review_hint: str`, `note: str`。
3. **网页端人工定稿真值（`/api/save_gold` 输出）** —— 命名规范 `<doc_id>_gold.json`：
   - 顶层含 `doc_id, source_file, verified_at, total_items, adopted_count, rejected_count, requirements`；
   - 其 `requirements` 元素含 `adopted: bool` 与 `note: str`。
   - `bidcheck.gold.load_verified_requirements()` 对上述三种结构均做了兼容读取（`r.get("adopted", True)`），但需注意：若直接对未人工筛查的 `*_draft.json` 调用该函数，所有初稿项都会被默认当作 `adopted=True` 读取。

## 5.3 HTTP API 接口契约（`src/bidcheck/server.py`）`[Confirmed Fact]`
| 方法与路径 | 请求格式 | 核心参数 | 响应结构摘要 |
|---|---|---|---|
| `GET /api/health` | 无请求体 | — | `{ok, default_provider, providers, configured_providers, methods, categories}` |
| `GET /api/gold_list` | 无请求体 | — | `{files: [{name, count}]}`（扫描 `data/labels/*.json`） |
| `POST /api/extract` | `multipart/form-data` | `tender`(文件), `provider` | `{meta(mode="extract_only",...), pages:{"T-1":...}, requirements:[...], results:[]}` |
| `POST /api/check` | `multipart/form-data` | `tender`(文件), `bid`(文件), `provider`, `method`, 可选 `preset_requirements`(JSON字符串) | `{meta(mode="check",...), pages:{"T-1":...,"B-1":...}, requirements:[...], results:[...]}` |
| `POST /api/save_gold` | `application/json` | `{doc_id, source_file, requirements}` | `{ok, saved_path, adopted_count, rejected_count}` |
| `POST /api/compare` | `multipart/form-data` | `tender`(必选), `bid`(可选), `providers`(逗号分隔), `methods`, `gold_file`(可选) | 无 `bid` 返回 `{mode:"extract_compare", runs, clusters, pages}`；有 `bid` 返回 `{mode:"check_compare", runs, items(含 disagree), pages}` |

## 5.4 外部服务与环境变量配置 `[Confirmed Fact]`
`.env`（不入库，模板见 `.env.example`）当前在本地已配置项（脱敏核实）：
- `DEEPSEEK_API_KEY`（已设置）、`DEEPSEEK_BASE_URL=https://api.deepseek.com`、`DEEPSEEK_MODEL=deepseek-chat`
  - **实测细节** `[Verified Result]`：2026-12 调用 `api.deepseek.com` 的 `deepseek-chat` 时，响应体 `resp.model` 实际返回字符串为 `"deepseek-flash"`（服务端模型路由别名，属正常现象）。
- `ZHIPU_API_KEY`（已设置）、`ZHIPU_BASE_URL=https://open.bigmodel.cn/api/coding/paas/v4/`、`ZHIPU_MODEL=glm-4.5-air`
  - **⚠️ 时效预警** `[Confirmed Fact]`：该 Coding Plan 套餐体验卡将于 **`2026-12-08`** 到期！到期后需将 `ZHIPU_BASE_URL` 切换为通用接口 `https://open.bigmodel.cn/api/paas/v4/`、`ZHIPU_MODEL=glm-4-flash` 并换填通用开放平台 Key（见 `AGENTS.md` 第 3 节）。
- `OLLAMA_BASE_URL=http://localhost:11434/v1`、`OLLAMA_MODEL=qwen2.5:7b`（无需 Key，需本机启动 Ollama 服务）。
- `BIDCHECK_PROVIDER=deepseek`（默认后端）。

## 5.5 本地原始数据集现状（`data/raw/招标文件/`，不入 Git）`[Confirmed Fact]`
当前共存放 **30 个文件**：
- **4 份真实采购文件 `.docx`**（已在 `data/raw/SOURCES.md` 编号为 `T01`～`T04`）：
  - `T01`：服务 / 竞争性谈判（25 页，`SGCC-02-FWGK(2025)`，即旧项目金标准同源标书）
  - `T02`：工程施工 / 公开招标（46 页，`SGCC-01-SGGK(2025)`，已完成冷启动抽取初稿）
  - `T03`：货物物资 / 公开招标（47 页，`SGCC-01-HWGK(2025)`，**特殊点**：该文件从「第二章 投标人须知」开始，不含第一章招标公告）
  - `T04`：`CY1226J017（服务部分）招标文件.docx`（33 页，`SGCC-01-FWGK(2025)`，**合规注意**：公开仓库引用前需确认公开挂网链接或脱敏项目编号）
- **13 套国家电网 2026 版标准采购文件空白范本**（每套均含 `.docx` + `.pdf` 共 26 个文件，覆盖 `SGCC-01` 至 `SGCC-06` 公开招标、谈判、询比、竞价、单一来源、资格预审全系；其中 2026 谈判范本将旧版「应答人」统一改称「响应供应商」）。

---

# 6. Testing and Verification — 测试与验证

## 6.1 自动化单元测试覆盖范围 `[Verified Result]`
最新执行命令与结果（`2026-12-03T21:54` 实测执行）：
- `.venv/bin/ruff check src tests` → **`All checks passed!`**（0 错误 0 告警）
- `.venv/bin/pytest -v` → **`18 passed in 0.96s`**

4 个测试文件覆盖明细（全部使用临时合成 `.docx`/`.pdf` 与内存桩 LLM，零外部网络与真实标书依赖）：
1. `tests/test_parse.py`（6 项）：Word 段落与表格原序保留、横向合并单元格 `_tc` 去重、单元格内换行 `↵` 保留、显式分页符与字符预算切页、PDF 多页线框表格提取、PDF 窄列软折行缝合（`_clean_cell`）、`.doc` 拦截、`parse_json_object` 代码块剥离与截断 JSON 数组抢救。
2. `tests/test_extract.py`（5 项）：18+1 分类表唯一性与前端简写别名映射、空白页跳过与超长单页防死循环滑窗、指纹归一化跨窗去重与页码重排、多窗口端到端抽取、空文档短路跳过 LLM。
3. `tests/test_gold.py`（2 项）：v2 抽取打分（`exact` / `fuzzy` / `contain` 分号截断统计与严格模式切换、「应答人↔投标人」术语等价匹配）、历史金标准跨标书原文替换迁移与非目标标书专属项自动剔除。
4. `tests/test_server_and_judge.py`（5 项）：`judge_long_context` 漏返回项 `UNKNOWN` 兜底对齐与 `truncated_bid` 截断标记、UTF-8 中文文件名 `multipart/form-data` 解析、`/api/extract` 与 `/api/check` 端到端处理、`/api/save_gold` 落盘校验、`/api/compare` 多模型抽取 F1 计算与双模型核验分歧（`disagree`）检测。

## 6.2 已执行的真实标书验证 `[Verified Result]`
1. **解析全量体检**：对 `data/raw/招标文件/` 下 4 份真实 `.docx` + 13 份 2026 版 `.pdf` 共 17 份标书执行 `parse_document()`，全部 0 异常解析通过，无空白页。
2. **`T01`（25 页服务谈判标书）抽取与历史金标准对齐实测**：
   - 升级四大区域 Prompt 后，对 48 簇历史人工金标准实现 **100%（48/48）召回命中**，模型额外新抽散落候选从升级前的 93 条降至 47 条（彻底清除了第五章第一人称宣誓套话与 `10.2` 硬件串标细则）。
3. **`T02`（46 页工程施工公开招标标书）纯冷启动抽取实测**：
   - 不加载任何历史金标准，耗时 `37.42s`（6 个窗口，Tokens `49,072 + 10,948`），抽出 96 条核验要求；
   - 编写脚本与原文件第三章《初步评审标准》48 行逐行比对，**表内文字内容 100% 命中**（第 48 行补充格的 4 句工程量清单违规情形被合为单条 `R25`），散落于 P3 前附表、P29 清单双份上传一致性要求、P39 分公司业绩限制均被准确捕获。

## 6.3 尚未验证的功能与当前测试盲区 `[Unverified Assumption]`
1. **端到端双文件真实 LLM 核验尚未实测**：由于目前尚无真实或合成投标文件（`data/synthetic/` 为空），`judge_long_context()` 尚未在真实 LLM（DeepSeek / 智谱）上跑过完整的一对招投标文件，其在长投标文件上的证据摘录逐字精确度（能否稳定命中前端 `<mark>` 字符串高亮）属于**尚未实证项**。
2. **浏览器端 UI 交互自动化测试缺失**：`web/index.html`、`web/compare.html`、`web/categories.html`、`web/progress.html` 目前无 Playwright / 浏览器端自动化测试，`compare.html` 的在线多模型真实请求尚待首次人工点击验证。
3. **本地 Ollama 模型实测未执行**：本机是否已安装并拉取 `qwen2.5:7b` 处于 `[Unknown]` 状态，`ollama` 分支（无 `response_format={"type": "json_object"}` 约束时的 JSON 稳定性）尚未实测。

---

# 7. Known Issues and Technical Debt — 已知问题与技术债务

1. **`data/labels/` 中「初稿 / 候选 / 定稿真值」未做文件命名隔离** `[Confirmed Fact]`：
   - `server.py:handle_gold_list()` 当前扫描 `data/labels/*.json` 下的所有文件（包括未人工审核完的 `T01_candidate.json` 和 `T02_施工公开_draft.json`），而 `load_verified_requirements()` 对缺少 `adopted` 字段的初稿项默认视为 `adopted=True`。若用户在 `compare.html` 误选 `*_draft.json` 作为真值文件，算出的 F1 并非基于人工金标准。
   - **修复方向**：仅将 `*_gold.json`（含 `"verified_at"` 标记）列为正式真值，或对候选稿显式加 `[未定稿候选]` 标识。
2. **表格补充格「同领域多句并列」的切分粒度偶有合并** `[Verified Result]`：
   - 在 `T02` 实测中，第 48 行补充格内 4 句均关于工程量清单的独立违规情形被 DeepSeek 合并为了 1 条 `R25`（因模型将其视为“同事项多情形”）。虽然在核验阶段合为 1 条不影响查错，但在抽取粒度一致性上仍有歧义，后续可通过 Few-shot 示例进一步校准切分边界。
3. **前端证据高亮依赖精确子串匹配** `[Confirmed Fact]`：
   - `web/index.html:588` 使用 `txt.split(esc(qt)).join('<mark>...')` 做原文高亮。若 LLM 返回的 `evidence.quote` 跨了段落换行、增删了一个标点或压缩了空格，页面虽能展示该页全文，但 `<mark>` 高亮会静默失效。后续应改为忽略空白/标点的模糊区间定位高亮。
4. **遗留重复静态文件 `web/bidcheck-进度表.html`** `[Confirmed Fact]`：
   - 该文件是早期中文命名副本，当前与 `web/progress.html` 内容完全一致，但每次修改 `progress.html` 都需手动 `cp` 同步，存在维护漂移债务，建议确认无人收藏旧 URL 后删除。
5. **`server.py` 长请求同步阻塞与无超时心跳** `[Confirmed Fact]`：
   - `/api/compare` 顺序串行调用多个模型时，若同时勾选 2～3 个模型跑 50 页标书，单次 HTTP POST 可能耗时 80～150 秒；期间无 SSE 流式进度帧，且若笔记本中途合盖休眠会导致底层 `httpx` TCP 连接挂起直至超时（已在 CLI 实测中遇到过一次休眠挂起）。
6. **`parse_pdf` 触发 `onnxruntime` / SWIG 控制台告警** `[Verified Result]`：
   - 运行 `pymupdf` 表格识别时，macOS 终端会打印无害的 `DeprecationWarning: builtin type SwigPyPacked` 与 `onnxruntime telemetry` 警告日志，不影响解析结果但污染 CLI 标准错误输出。

---

# 8. Development and Deployment — 开发与部署

## 8.1 本地环境要求与初始化 `[Confirmed Fact]`
- **操作系统**：macOS（当前开发机）或 Linux，Python `3.12.x`（虚拟环境位于项目根 `.venv/`）。
- **注意 Shell PATH 细节** `[Verified Result]`：在某些非交互式子 Shell 或服务重启后的沙箱会话中，`uv` 二进制所在目录（如 `~/.local/bin`）可能不在默认 `PATH` 中。此时直接调用项目内虚拟环境二进制（`.venv/bin/python`、`.venv/bin/pytest`、`.venv/bin/ruff`）可 100% 稳定运行。

## 8.2 常用命令速查
```bash
# 1. 环境同步（交互式终端）
uv sync
cp .env.example .env   # 填入 DEEPSEEK_API_KEY / ZHIPU_API_KEY

# 2. 代码规范与单元测试（提交前必跑）
.venv/bin/ruff check src tests
.venv/bin/pytest -v

# 3. 模型连通性冒烟测试
.venv/bin/python -m bidcheck.llm           # 测试默认 provider (deepseek)
.venv/bin/python -m bidcheck.llm zhipu     # 测试智谱

# 4. 单文件解析预览 / 条款抽取 / 历史真值对齐
.venv/bin/python -m bidcheck.parse path/to/file.pdf
.venv/bin/python -m bidcheck.extract path/to/tender.docx --doc-id T02 --out data/labels/T02_draft.json
.venv/bin/python -m bidcheck.gold path/to/tender.docx --doc-id T01 --legacy-dir /path/to/old_gold --providers deepseek --out data/labels/T01_candidate.json

# 5. 启动本地 Web 服务（托管 web/ 四大页面 + 上传/核验/横向对比 API）
.venv/bin/python -m bidcheck.server --port 8766
# 浏览器访问: http://127.0.0.1:8766
```

## 8.3 部署状态与协作注意事项
- **当前部署状态** `[Confirmed Fact]`：纯本地回环（`127.0.0.1:8766`）开发态，尚未推送远程 GitHub 仓库（`git branch -vv` 无远程跟踪分支）。
- **协作 Agent 操作守则**：
  1. 修改 `server.py` 后，需提醒用户重启正在终端运行的 `bidcheck.server` 进程方可加载新 Python 路由（仅修改 `web/*.html` 则无需重启，因已设置 `Cache-Control: no-cache`）；
  2. 严禁读取或打印 `.env` 中的密钥明文；
  3. 新增任何业务模块必须同步补充合成数据 `pytest` 用例并保持 `ruff check` 零告警。

---

# 9. Recommended Next Steps — 后续开发计划

## 9.1 已与用户达成一致的主线计划（对照 6 周路线图与 12/31 止损线）`[User Requirement]`
按先后依赖顺序排列：
1. **【P0 · W1 收尾】人工完成首份招标文件抽取真值定稿（`data/labels/T02_gold.json` 或 `T01_gold.json`）**
   - *前置依赖*：已就绪（用户可在 `index.html` 单传抽取界面或直接基于 `T02_施工公开_draft.json` / `T01_candidate.json` 剔除少量非真值项后保存）。
   - *验收标准*：产出至少 1 份人工确认的 `*_gold.json`，将 W1 进度表 5 项全部清零。
2. **【P0 · W2 核心】实现合成投标文件生成器与已知缺陷注入器（`eval/inject/`）**
   - *前置依赖*：依赖至少 1 份定稿的招标要求真值（如 `T02_gold.json`）。
   - *内容*：针对真实公开招标文件（如 `T01`/`T02`，必要时为范本或标书补充明确限价/工期参数），生成 1 份 100% 合规的基准合成投标文件 `.docx`（虚构企业、资质、人员、报价、偏离表、授权链），再通过可编程变异算子批量生成带 Ground Truth 标签（哪条 `req_id` 应判 `不满足`、缺陷落在第几页）的缺陷变体集存入 `data/synthetic/`。
   - *验收标准*：至少覆盖数值越界（超限价/有效期不足）、证照/年份缺失（B证过期/缺一年审计）、授权链断裂、隐蔽负偏离（偏离表写无偏离但正文参数不达标）四大类共 30+ 个有真值核验点，并用 `long-context` 跑通首对文件端到端核验（完成 W2 全部目标）。
3. **【P0 · W3 止损线里程碑】实现批量评测入口 `eval/run_eval.py` 并产出第一版评测数字**
   - *硬性截止日*：**`2026-12-31` 前必出**。
   - *验收标准*：一键运行输出「不满足」召回率（Recall）、误报率（FPR）、页码引用准确率、无法判断率、单份耗时与成本，以及首版 Bad Case 错误归因表；趁 `2026-12-08` 前可先留存一组 `glm-4.5-air` vs `deepseek-chat` 对比基线。
4. **【P1 · W4 架构进阶】实现确定性规则引擎（`rule`）+ `rag` 检索核验 + `agent` 工具调用核验**
   - *验收标准*：在 `compare.html` 与 `eval/run_eval.py` 中解锁完整 `3 方案 × 3 模型` 对比矩阵，实证展示规则混合与 Agent 多跳追查相对 `long-context` 在召回率、长文档抗截断与成本上的定量收益。

## 9.2 主力 Agent 建议协作 Agent（如 Codex）优先审查与评估的重点 `[Recommendation / Plan]`
欢迎独立协作 Agent 优先对以下模块开展批判性审查与技术讨论：
1. **审查 `src/bidcheck/extract/extractor.py` 与 `src/bidcheck/gold.py` 的去重与匹配边界**：
   - 检查 `_fingerprint_clause()` 在去重时是否可能误合并两条结构相似但数字不同的条款（如不同分包的限价或不同电压等级的指标）；
   - 评估 `score_extraction_lists()` 的一对一贪心匹配在“1 条长真值 vs 模型拆出的 4 条短子句”（如 `T02` 第 48 行补充格）场景下的打分公平性（当前 1:1 匹配最多只算命中其中 1 条，其余 3 条会被计为误报或漏报）。
2. **参与设计 `eval/inject/` 合成投标文件的真实感与难度梯度**：
   - 如何让合成投标文件既有足够的篇幅与干扰噪声（避免变成一眼看穿的 3 页玩具文档，使 `long-context` 与 `rag`/`agent` 拉不开差距），又能 100% 精确追踪每个注入缺陷的页码与期望 `Verdict` 真值？
3. **审查 `src/bidcheck/server.py` 与前端契约健壮性**：
   - 审查文件上传边界、异常分支、前端 `<mark>` 模糊高亮改进方案，以及 `data/labels/` 下 `draft / candidate / gold` 三态文件的规范化收敛。

---

# 10. Open Questions — 待确认事项

1. **评测集招标文件的具体限价与专用资格参数来源** `[Need User Decision]`：
   - 实查国网集中采购公开招标文件（如 `T02` 施工公开招标）发现，其前附表中的最高投标限价与具体项目规模常写为 *“详见投标人须知前附表之附表一 / 采购公告附件（另册 Excel）”*，正文中并未直接写出具体阿拉伯数字金额。
   - **待决策**：在构造 `eval/inject/` 合成评测对时，是① 将公开公告附件一并合入招标文件，还是② 基于 `SGCC (2026)` `.docx` 范本标黄槽位填入明确的合成数值参数（如最高限价 `386 万元`、计划工期 `120 日历天`、机电二级建造师）以构造自包含的数值规则测试标书？
2. **补充格多句同主题条款的标准粒度约定** `[Need User Decision]`：
   - 如 `T02` 初步评审标准第 48 行同一单元格内关于“工程量清单”的 4 句独立违规情形，人工金标准倾向于保留为 1 条汇总项（当前模型默认倾向）还是强制拆成 4 条独立 `Requirement`？这直接决定抽取 F1 评测与核验粒度的统一口径。
3. **`T04`（`CY1226J017`）的公开属性确认** `[Unknown]`：
   - 该文件是否来自免登录公开挂网渠道？若属于非公开项目文件，在未来推送 GitHub 公开仓库前，需确保不提交任何基于 `T04` 未脱敏原文生成的 `data/labels/T04*.json`。
4. **本地 Ollama 环境状态与选型** `[Unknown]`：
   - 本机是否已安装 Ollama 及目标模型（`qwen2.5:7b` 或 `qwen2.5:14b`）？需在 W4 开展私有化本地模型对照前确认硬件显存/内存预算与目标参数规模。
5. **当前未提交代码的阶段性 Git Commit 时机** `[Need User Decision]`：
   - 工作区已积累约 2,500+ 行经测试通过的核心代码与前端页面未提交，建议在多 Agent 协同修改代码前先做一次干净的阶段性 `git commit`（不推送远程），建立安全的版本回滚锚点。
