# bidcheck · 招投标文件 AI 合规核验与定量评测系统

> **生产级「确定性规则 + 混合检索 RAG + 多步工具调用 Agent」合规审查工作台，附带基于缺陷注入的可复现定量评测集**
>
> 输入一份公开**招标/采购文件**与一份（或**《价格》《商务》《技术》三分册**）**投标/响应文件**（`.pdf` / `.docx`，支持盖章扫描件与证照贴图**按需离线 OCR**），自动抽取 **18+1 类**实质性要求与否决（废标）条款，逐条输出 `满足 / 不满足 / 无法判断` + **分册原件页码逐字引文溯源** + 判断依据。

![Web Workbench Demo](docs/demo-screenshot.png)

---

## 核心工程亮点与实测结论

1. **攻克跨国四厂商共性「中文财务大写金额锚定幻觉」**：
   在合成缺陷集 `D02`（大写 `叁佰柒拾贰万陆仟元整` = 372.6 万 vs 小写 `¥3,626,000.00` = 362.6 万）同台实测中，**DeepSeek、智谱 GLM、OpenAI、Google Gemini 四家模型在纯 `long-context` 下 `4/4` 全军覆没**（全部声称“大小写完全一致”）。项目前置确定性规则引擎（`rules.py`：财务大写转精确 `Decimal`、限价/工期/有效期/质保比较及证照过期布尔短路），以 **0 Token、亚毫秒级** 将此类算术/日期废标项召回率拉升至 **`100%`**。
2. **百页长标书抗截断与降本实证（`95` 页 / `5.8 万` Token 高压集）**：
   当投标文件扩展至 95 页（前段第 4 页《技术偏离表》自称“无偏离”，真实负偏离 `IP65 < ★IP66` 藏于第 95 页规格附表）时，纯 `long-context` 废标召回率从 10 页标准集的 `92.3%` 暴跌至 **`40.0%`**（`F1 = 0.571`）；而 **同批去重混合检索 `RAG`（Okapi BM25 + 2/3-gram TF-IDF 余弦 + RRF）** 保持 **`100.0%` 召回（`F1 = 1.000`、`0.00%` 误报）**，同时单份输入减少 **`89.1%`**、单份核验成本降低 **`79.4%`**（`¥0.1334 → ¥0.0275`）。
3. **防「偏离表欺骗」的折叠目录多步取证 Agent**：
   `agent.py` 将连续数十页常规施工方案自动折叠为百余 Token 的页码区间大纲，配备 `search_bid`、`read_bid_page`、`verify_amount_or_date` 三项工具与「偏离表强制二次查证规程」，并兼容 Gemini 思考签名回传（`extra_content`）与轻量模型漏项追问守卫，在 10 页与 95 页评测集均取得 **`F1 = 1.000`**。
4. **贴合政企/国网真实电子招投标现场的「三分册联合核验 + 两级按需离线 OCR」**：
   - **三分册归并**：支持同时或依次上传《价格/报价文件 PDF》+《商务文件 PDF》+《技术文件 PDF》，自动按 `报价 → 商务 → 技术` 评标顺序联合建库，证据卡片精确回溯至**各分册原件页码**（如 `商务文件.pdf · 原件第 18 页 · 扫描OCR（总第 22 页）`）；明确将万行级 `.xlsx/.zip` 工程量报价清单划归专业造价清标工具，保持清晰的产品边界。
   - **零冗余按需离线 OCR**：内置 `RapidOCR`（`PP-OCRv4` 离线 ONNX 限线程推理 + `Tesseract` 兜底 + 文本框纵横坐标重建 ` | ` 表格列），仅在纯图扫描页或无文字覆盖的大幅证照贴图区域触发，自动跳过纯电子文字页与高密度矢量 CAD 图纸页。
5. **无隐私泄露的定量评测闭环**：
   通过可编程缺陷注入引擎（`eval/inject/`）自动生成 **10 类典型中国招投标隐蔽废标变体**（共 192 个标准核验点 + 64 个百页高压核验点），配套 `48` 项离线 `pytest` 单元测试全绿。

---

## 系统架构

```mermaid
flowchart LR
    subgraph Input["多源标书输入 (PDF / DOCX)"]
        T["公开招标文件"]
        B["投标三分册 (报价 + 商务 + 技术)"]
    end

    subgraph Parse["解析与按需离线 OCR (bidcheck.parse)"]
        P1["坐标交错正文与表格还原"]
        P2["两级按需 RapidOCR (整页扫描 + 证照贴图)"]
        P3["三分册排序合并与原件页码双轨映射"]
        P1 --> P2 --> P3
    end

    subgraph Extract["招标条款抽取 (bidcheck.extract)"]
        E1["18+1 类核验分类体系 (taxonomy)"]
        E2["16k 分页滑窗 + 截断自动二分重试 + 指纹去重"]
        E1 --> E2
    end

    subgraph Judge["四套核验方案 (bidcheck.judge)"]
        R["确定性规则前置 (rules.py: 大写金额 Decimal / 限价 / 工期 / 证照效期)"]
        M1["1. long-context (全文硬塞基线)"]
        M2["2. rule + long-context"]
        M3["3. Hybrid RAG (BM25 + N-gram TF-IDF + RRF + 同批块去重)"]
        M4["4. Tool Agent (折叠目录 + search/read_page/verify 二次核实)"]
        R --> M2 & M3 & M4
    end

    subgraph Output["可追溯输出与评测闭环"]
        O1["Web 工作台 (单页预审 / 多模型横评 / 页码分段标黄 / JSON 导入导出)"]
        O2["合成缺陷注入评测 (eval/inject + run_eval.py -> F1 / FPR / 归因表)"]
    end

    T --> Parse --> Extract --> Judge
    B --> Parse --> Judge
    Judge --> O1 & O2
```

---

## 定量评测结果（均可一键复现）

### 1. 标准合成集端到端对比（`sggk_v1`：12 份 10 页投标变体 × 16 条要求 = 192 核验点）

> 含 **13 个已知废标正样本** + `1` 份全合规阴性对照 `B00_clean`（检验零误杀能力）。完整明细见 [reports/eval_sggk_v1_latest.md](reports/eval_sggk_v1_latest.md)。

| 核验方案 | 模型后端 | 废标召回率 (Recall) | 废标精确率 (P) | 缺陷 F1 | 合规误报率 (FPR) | 页码准确率 | 引文原真率 | 单份均耗 | 单份成本 |
|---|---|---:|---:|---:|---:|---:|---:|---:|---:|
| `long-context` | `deepseek-chat` | 92.3% (12/13) | 100.0% | 0.960 | **0.00%** (0/179) | 100.0% | 100.0% | 7.81s | ¥0.0298 |
| `long-context` | `glm-5.3-flash` | 92.3% (12/13) | 100.0% | 0.960 | **0.00%** (0/179) | 100.0% | 100.0% | 14.51s | ¥0.0132 |
| `rule+long-context` | `deepseek-chat` | **100.0%** (13/13) | 100.0% | **1.000** | **0.00%** (0/179) | 100.0% | 100.0% | **5.69s** | **¥0.0259** |
| **`rag`（混合检索+规则）** | `deepseek-chat` | **100.0%** (13/13) | 100.0% | **1.000** | **0.00%** (0/179) | 100.0% | 100.0% | 7.38s | ¥0.0279 |
| **`agent`（工具调用+规则）** | `deepseek-chat` | **100.0%** (13/13) | 100.0% | **1.000** | **0.00%** (0/179) | 100.0% | 100.0% | 14.54s | ¥0.1035 |

---

### 2. 95 页长标书高压集对比（`sggk_long95_v1`：中间注入 85 页施工组织设计噪声，单份 ~5.8 万 Token）

> 验证长文档「超窗截断」与「中段注意力衰减（Lost-in-the-Middle）」下的真实鲁棒性。完整明细见 [reports/eval_sggk_long95_v1_latest.md](reports/eval_sggk_long95_v1_latest.md)。

| 核验方案 | 模型后端 | 废标召回率 | 缺陷 F1 | 合规误报率 | 无法判断率 | 缺陷页码准确率 | 单份均耗 | 单份成本 | 相对长上下文成本变化 |
|---|---|---:|---:|---:|---:|---:|---:|---:|---:|
| `long-context` | `deepseek-chat` | **40.0%** (2/5) | 0.571 | 0.00% | 6.2% | 100.0% | 7.55s | ¥0.1334 | 基线 |
| `rule+long-context` | `deepseek-chat` | 80.0% (4/5) | 0.889 | 0.00% | 4.7% | 75.0% | 6.69s | ¥0.1301 | -2.5% |
| **`rag`（推荐主力）** | **`deepseek-chat`** | **100.0%** (5/5) | **1.000** | **0.00%** | **0.0%** | **100.0%** | **8.59s** | **¥0.0275** | **-79.4%（省 89.1% 输入 Token）** |
| **`agent`（深度查证）** | **`deepseek-chat`** | **100.0%** (5/5) | **1.000** | **0.00%** | **0.0%** | **100.0%** | 13.76s | ¥0.1054 | -21.0% |
| `rag`（免费轻量对照） | `glm-4-flash` | 80.0% (4/5) | 0.889 | 0.00% | 0.0% | 100.0% | 138.88s | 免费 (参考 ¥0.0164) | 轻量模型更适配喂饭式 RAG |
| `agent`（免费轻量对照） | `glm-4-flash` | 40.0% (2/5) | 0.571 | 0.00% | 31.2% | 100.0% | 63.24s | 免费 (参考 ¥0.0232) | 轻量模型多步工具规划易早停 |

> **真实公开标书冷启动抽取基线**：在 46 页国家电网公开施工招标文件（人工逐条核定金标准 [data/labels/T02_gold.json](data/labels/T02_gold.json)，共 79 条采纳真值 / 20 条剔除附备注）上，零样本冷启动抽取达 **`Recall = 96.2%`（76/79）、`F1 = 0.869`**，其中《初步评审标准》主表 48 行文字 **100% 命中**。

---

### 3. 中美四大模型厂商 × 三套架构 12 组同台实测（`D02` 大小写金额不一致废标卷）

| 表现梯队 | 方案 × 厂商 | 实际模型 | 唯一真废标 (`D02`) | 16 题总准确率 | 耗时 | Tokens | 估算成本 | 工程行为画像 |
|---|---|---|:---:|---:|---:|---:|---:|---|
| 🥇 极速全对 | **`rag · gemini`** | `gemini-3.1-flash-lite` | ✅ 命中 | **16/16 (100%)** | **6.14s** | 9,337 | $0.0046 | 全场速度最快且零误报 |
| 🥇 Agent 效率王 | **`agent · gemini`** | `gemini-3.1-flash-lite` | ✅ 命中 | **16/16 (100%)** | **8.89s** | **14,109** | $0.0059 | 工具规划最精炼，主动翻第 10 页查实 `IP66` |
| 🥇 国产性价比王 | **`rag · deepseek`** | `deepseek-chat` | ✅ 命中 | **16/16 (100%)** | 9.99s | **8,298** | **¥0.0270** | 人民币成本最低，逐字引文最规范（无省略号） |
| 🥇 证据链最严密 | **`agent · deepseek`** | `deepseek-chat` | ✅ 命中 | **16/16 (100%)** | 14.53s | 34,249 | ¥0.0883 | 跨页交叉引证最详实（同时列偏离表与规格书页码） |
| 🥈 免费可用 | `rag / agent · zhipu` | `glm-4-flash` | ✅ 命中 | 16/16 (100%) | 94.6s / 124.1s | 8.4k / 31.8k | 免费 | 免费队列延迟高；Agent 易仅看偏离表即提前收工 |
| 🥉 严苛法务风 | `rag / agent · openai` | `gpt-6-luna` | ✅ 命中 | 15/16 (93.8%) | 13.7s / 29.0s | 9.9k / 109.0k | $0.0019 / $0.0120 | 严格追究表格“写了 B 证效期但未单列已附扫描件字样” |
| ❌ 集体幻觉漏检 | **`long-context` × 四厂商** | `deepseek / zhipu / openai / gemini` | ❌ **0/4 全漏** | 15/16（漏废标） | 6.4s ~ 94.9s | 7.7k ~ 9.1k | — | **四家模型异口同声错判 `叁佰柒拾贰万陆仟 == ¥3,626,000`** |

---

## 快速开始

### 1. 环境安装与密钥配置

需要 **Python 3.12+** 与 [`uv`](https://docs.astral.sh/uv/)：

```bash
uv sync
cp .env.example .env
# 在 .env 中填入至少一个厂商的 API Key（DEEPSEEK_API_KEY / ZHIPU_API_KEY / OPENAI_API_KEY / GEMINI_API_KEY），或配置本地 Ollama
```

测试模型连通性：

```bash
uv run python -m bidcheck.llm             # 测试默认 provider (deepseek)
uv run python -m bidcheck.llm gemini      # 测试 Google Gemini (默认 gemini-3.1-flash-lite)
uv run python -m bidcheck.llm openai      # 测试 OpenAI (默认 gpt-6-luna)
uv run python -m bidcheck.llm zhipu       # 测试智谱 GLM
```

### 2. 启动本地 Web 交互工作台（零前端构建依赖）

```bash
uv run python -m bidcheck.server --port 8766
```

浏览器打开 `http://127.0.0.1:8766`，内置 5 个功能页：
- **核验演示（`index.html`）**：支持单传招标文件抽取并人工修订落盘真值库，或同时拖入**《价格》《商务》《技术》三分册 PDF/DOCX**（含扫描件离线 OCR）进行端到端核验、分册原件页码标黄回溯、人工复核改判及 JSON 报告导入/导出；
- **横向对比（`compare.html`）**：文档仅解析 1 次，一键跑通 `M 种方案 × N 家模型` 对比矩阵，支持「⚡ 仅看分歧项」定位模型幻觉差异与对比 JSON 导入/导出；
- **核验分类表（`categories.html`）**：展示四大维度 `18+1` 类核验规则路由（`rule` / `rule+llm` / `llm`）与默认否决属性；
- **真值查看器（`labels.html`）**：对照源文档分页原文审阅 `data/labels/*_gold.json` 采纳/剔除明细；
- **项目进度表（`progress.html`）**：里程碑看板（与 `data/progress.json` 跨窗口实时同步）。

### 3. CLI 命令行与一键复现定量评测

```bash
# 1) 预览 PDF / DOCX 分页、表格还原与按需离线 OCR 效果
uv run python -m bidcheck.parse data/synthetic/sggk_v1/T_syn_sggk.docx

# 2) 从招标文件抽取 18+1 类实质性要求清单
uv run python -m bidcheck.extract data/synthetic/sggk_v1/T_syn_sggk.docx --provider deepseek --out /tmp/reqs.json

# 3) 重新生成 10 页标准合成集（12 份变体 / 192 点）或 95 页高压长标书集（64 点）
uv run python -m eval.inject --out data/synthetic/sggk_v1
uv run python -m eval.inject --out /tmp/sggk_long95_v1 --filler-pages 85 --only-cases B00_clean,D02_price_mismatch,D08_hidden_star_neg,B99_multi_hard

# 4) 运行多方案 × 多模型批量评测并自动输出 Markdown 报告与 Bad Case 错误归因表
uv run python eval/run_eval.py \
  --dataset data/synthetic/sggk_v1 \
  --providers deepseek \
  --methods long-context,rule+long-context,rag,agent \
  --workers 4 \
  --report-out reports/eval_sggk_v1_latest.md

# 5) 代码规范与全套离线单元测试（48 项合成数据 + 桩模型测试，无需联网）
uv run ruff check src tests eval
uv run pytest -q
```

---

## 目录结构

```text
bidcheck/
├── src/bidcheck/
│   ├── schema.py            # 核心 Pydantic 数据契约 (Page / Requirement / Evidence / CheckResult)
│   ├── taxonomy.py          # 四大维度 18+1 类核验分类体系与 rule / llm 路由定义
│   ├── llm.py               # 统一多厂商客户端 (DeepSeek / 智谱 / OpenAI / Gemini / Ollama + 截断 JSON 抢救)
│   ├── gold.py              # 抽取评测 v2 打分器 (精确 / 模糊 / 分号截断统计) 与金标准加载
│   ├── server.py            # 零框架本地多线程 Web 服务 (支持三分册上传、按需 OCR 预算与实时进度轮询)
│   ├── parse/
│   │   ├── loader.py        # PDF 坐标表格交错解析、Word 合并格去重、三分册排序归并 (merge_bid_volumes)
│   │   └── ocr.py           # 限线程离线 RapidOCR + Tesseract 兜底 + 文本框同行表格列重组
│   ├── extract/
│   │   └── extractor.py     # 四大必抽区 Prompt、16k 分页滑窗、输出截断自动二分重试、指纹去重
│   ├── retrieve/
│   │   └── hybrid.py        # Okapi BM25 + 2/3-gram TF-IDF 余弦 + RRF 混合检索器
│   └── judge/
│       ├── rules.py         # 中文财务大写转 Decimal、限价/工期/有效期/质保及证照效期确定性规则引擎
│       ├── long_context.py  # 长上下文全文基线核验器
│       ├── rag.py           # 规则前置 + 同批次块去重混合 RAG 核验器
│       └── agent.py         # 规则前置 + 折叠目录大纲 + 多步工具调用二次查证 Agent
├── eval/
│   ├── inject/              # 合成招投标生成器与 D01~D10 十类已知废标变异算子
│   └── run_eval.py          # 并发评测引擎（缓存断点续跑、混淆统计、6 类错误自动归因）
├── web/                     # 零构建双态前端工作台 (index / compare / categories / labels / progress)
├── data/
│   ├── raw/                 # 公开招标原件目录（已 gitignore，仅保留 SOURCES.md 来源清单）
│   ├── labels/              # 人工核定公开招标抽取金标准（白名单仅入库 T02_gold.json）
│   └── synthetic/sggk_v1/   # 12 份带 Ground Truth 的合成招投标评测基准集
├── reports/                 # 标准集、95 页高压集与各厂商接入实测评测报告
├── docs/                    # 18+1 分类字典、架构权衡与工程踩坑实录 (interview-notes.md / blog-post.md)
└── tests/                   # 48 项离线自动化单元测试
```

---

## 延伸阅读

- [docs/categories.md](docs/categories.md)：18+1 类招投标合规核验项定义、废标判定准则与 `rule / llm` 分工字典
- [docs/interview-notes.md](docs/interview-notes.md)：完整工程权衡、真实踩坑修复与架构演进实录（16k 滑窗二分防截断、四厂商大写金额幻觉分析、95 页长文降本实验、两级按需 OCR CPU 调优）
- [docs/blog-post.md](docs/blog-post.md)：技术复盘长文——《别再把百页标书硬塞进长上下文：招投标合规核验中的规则引擎、混合 RAG 与多步 Agent 定量实测》
- [ENGINEERING_CONTEXT.md](ENGINEERING_CONTEXT.md)：跨 Agent 协同开发的完整模块契约与技术决策档案

## 数据合规声明

本仓库严格遵守企业数据合规红线：**不包含任何非公开真实商业招投标文件或敏感业务数据**。仓库内所有用于回归与基准评测的投标文件均由 `eval/inject` 合成生成（虚构企业主体与项目参数），公开招标真值标注仅基于依法公开挂网的通用范本文件。若在本地用于审阅未公开业务标书，请使用脱敏副本或将后端切换至本地离线模型（`RapidOCR + Ollama` 全链路本机离线运行）。
