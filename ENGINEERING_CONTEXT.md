# ENGINEERING_CONTEXT.md — `bidcheck` 跨 Agent 协同工程上下文文档

> **文档性质**：面向多 AI Coding Agent（Gemini / Codex / Claude Code 等）及人类开发者的**持续维护型工程真相文档（Living Engineering Context）**。新接入本仓库前请先阅读本文档及 `AGENTS.md`。
>
> **快照元数据（Snapshot Metadata）**
> - **更新时间**：`2026-12-13T22:08+08:00`
> - **工作区路径**：`/Users/silverashashash/DEV/bidcheck`
> - **远程公开仓库**：`https://github.com/silverashashash/bidcheck`（`main` 分支跟踪 `origin/main`，**已公开上线，后续任何提交/推送须严守零密钥、零非公开标书红线**）
> - **最近里程碑 Commit**：`df4a817` (`docs(w5): add 8-scene live demo.gif and finalize W5 release`) / `e6c7164` (W4 核心全量提交)
> - **研发里程碑进度**：**`W1 ～ W5` 已 100% 完成**（提前 36 天完成研发与开源交付），当前进入 **`W6`（简历转化、20 道深挖题库与模拟面试）**
> - **自动化测试状态**：`.venv/bin/ruff check src tests eval` 零告警 + `.venv/bin/pytest -q` **`48 passed`**

---

## 1. 项目定位、范围边界与合规红线

1. **一句话目标**：输入公开招标文件 + 单份或**《价格/报价》《商务》《技术》三分册**投标文件（`.pdf` / `.docx`，含扫描件与证照贴图按需离线 OCR），自动抽取 `18+1` 类实质性要求 / 否决条款，逐条输出 `满足 / 不满足 / 无法判断` + 分册原件页码逐字摘录证据 + 判断理由，并通过**合成缺陷注入基准集**对 4 套核验方案 × 5 家模型后端做可复现定量评测。
2. **明确的产品范围边界（Scope Boundary）**：
   - **支持**：招标文件（`.pdf` / `.docx`）与投标三分册（《价格/报价文件》《商务文件》《技术文件》`.pdf` / `.docx`）跨册联合核验与原件页码回溯；
   - **明确排除**：`.zip / .xlsx` 工程量/分项报价清单压缩包（动辄数千行算术勾稽与不平衡报价，行业标准由专用造价清标软件或独立脚本处理，前端上传时自动弹出防呆分流提示）；旧版二进制 `.doc`（提示另存为 `.docx/.pdf`）；综合评分法主观打分；多投标人硬件 MAC/CPU 串标横向比对。
3. **数据合规与密钥红线**：
   - `.gitignore` 已启用严格白名单隔离：完全忽略 `.env*`、`data/raw/*`（仅留 `SOURCES.md`）、`sample_docs/`（本地实测目录）及 `data/labels/*`（仅白名单放行 `.gitkeep` 与已脱敏公开金标准 `T02_gold.json`）；
   - 任何 Agent 或脚本严禁在日志、测试、前端响应或 Commit 中输出 `.env` 明文密钥或将本地实测真实标书加入版本控制。

---

## 2. 技术栈与模块职责清单

| 模块路径 | 核心职责与关键实现 |
|---|---|
| `src/bidcheck/schema.py` | Pydantic v2 核心契约：`Page`（含 `source_file`, `file_page_no`, `ocr_used`）、`Requirement`、`Evidence`、`CheckResult`、`ExtractionReport`、`JudgeReport`。 |
| `src/bidcheck/taxonomy.py` | 四大维度 **18 类核心核验项 + 1 兜底类**定义，显式标注 `default_disqualifying` 与核验路由（`5` 类 `rule`、`7` 类 `rule+llm`、`6` 类 `llm`），支持别名归一化。 |
| `src/bidcheck/llm.py` | 统一 OpenAI 兼容多厂商层（`deepseek`, `zhipu`, `openai`, `gemini`, `ollama`）：默认关闭发散思考或采用最低思考档、适配 OpenAI `max_completion_tokens`、保留并回传 Gemini 工具调用 `extra_content` 思考签名、429/5xx 指数退避重试，以及 `_salvage_truncated_array_json()` 截断 JSON 数组抢救。 |
| `src/bidcheck/parse/ocr.py` | 离线 `RapidOCR`（`PP-OCRv4` ONNX 懒加载单例，锁死 `intra_op_num_threads=2, inter_op_num_threads=1` 防止多核抢占风扇狂转，输入大图 `<=1600px` 降采样，`Tesseract` 兜底）+ 基于文本框 Y 轴聚类与 X 轴间距的 ` \| ` 表格同行重组。 |
| `src/bidcheck/parse/loader.py` | PDF 坐标表格交错解析（`>600` 矢量线段 CAD 图纸页自动跳过 `find_tables` 几何聚类）+ 两级按需 OCR（`ocr_mode="auto" \| "scan_only" \| "off"` + `max_ocr_pages` 预算控制）；Word 段落/表格原序遍历与 `_tc` 横向合并格去重；`volume_sort_bucket` & `merge_bid_volumes`（按 `价格/报价 → 商务 → 技术` 稳定归并并生成 `page_labels` 双轨溯源标签）。 |
| `src/bidcheck/extract/extractor.py` | 国网/公共采购四大必抽区与四类禁抽噪音 Prompt、`16,000` 字符分页滑窗（`overlap_pages=1`）、`finish_reason=="length"` 自动对半二分重抽、条款指纹去重。 |
| `src/bidcheck/retrieve/hybrid.py` | 零外部向量库依赖的轻量混合检索器：中文 2/3-gram + 字母数字前缀词根（`IP66 → ip`, `B证` 归一化）Okapi BM25 + L2 归一化 N-gram TF-IDF 余弦相似度 + RRF（`k=60`）倒数秩融合。 |
| `src/bidcheck/judge/rules.py` | 确定性规则引擎：状态机解析中文财务大写金额转精确 `Decimal`（`parse_cn_amount`），覆盖最高限价、大小写一致性、投标有效期、工期、质保期 5 类纯算术裁决，以及 `CheckMode.HYBRID` 证照到期日早于开标基准日的布尔短路否决。 |
| `src/bidcheck/judge/{long_context,rag,agent}.py` | 四套统一签名核验器（`SUPPORTED_METHODS = ("long-context", "rule+long-context", "rag", "agent")`）：`rag.py` 含同批次 `chunk_id` 去重（省 ~60% 输入 Token）；`agent.py` 含多页同章自动折叠的分册目录大纲、`search_bid / read_bid_page / verify_amount_or_date` 三工具、「偏离表二次核实规程」及小模型漏返回 `req_id` 自动追问守卫。 |
| `src/bidcheck/server.py` + `web/*.html` | 标准库 `ThreadingHTTPServer` + 多文件 `parse_multipart_form_multi`（`160MB` 上限），支持按 `报价→商务→技术` 优先级分配单次极速 OCR 预算（默认 `25` 页，可通过 `BIDCHECK_MAX_OCR_PAGES` 调整）、`/api/job_status` 实时阶段轮询、独立滚动分歧对比面板及报告 JSON 离线导入/导出。 |
| `eval/inject/` + `eval/run_eval.py` | 合成招投标文档与 `D01~D10` 十类已知废标注入器（支持 `--filler-pages` 构造百页高压集）；多线程评测引擎（缓存断点续跑、混淆矩阵、页码/引文原真率与 6 类错误自动归因）。 |
| `docs/{categories,interview-notes,blog-post}.md` + `docs/demo.gif` | 18+1 分类字典、10 组核心工程权衡与面试踩坑实录、知乎/掘金可直发技术复盘长文，以及 8 幕 `1280px` 真实后端实操演示动图。 |

---

## 3. 核心实测基准数据摘要 `[Verified Result]`

1. **真实公开标书抽取基线（`T02_gold.json`，46 页施工公开招标，79 条采纳真值）**：
   - 零样本冷启动 `Recall = 96.2% (76/79)`、`Precision = 79.2%`、`F1 = 0.869`，《初步评审标准》主表 48 行文字 **100% 命中**。
2. **10 页标准合成集（`sggk_v1`，12 份变体 × 16 条 = 192 点，见 `reports/eval_sggk_v1_latest.md`）**：
   - `long-context`（DeepSeek / 智谱）：均为 `Recall = 92.3% (12/13)`、`FPR = 0.00% (0/179)`、`F1 = 0.960`，唯一漏检均为 `D02` 中文财务大写金额不一致；
   - `rule+long-context` / `rag` / `agent`（DeepSeek）：**全部达成 `Recall = 100.0% (13/13)`、`FPR = 0.00%`、`F1 = 1.000`、页码与引文原真率 `100.0%`**。
3. **95 页长标书高压集（`sggk_long95_v1`，中间注入 85 页施工方案，~5.8 万 Token，64 点，见 `reports/eval_sggk_long95_v1_latest.md`）**：
   - `long-context × deepseek`：因超窗截断与中段注意力稀释，召回率跌至 **`40.0% (2/5)`**（`F1 = 0.571`，单份 `¥0.1334`）；
   - `rag × deepseek`：保持 **`100.0% (5/5)` 召回（`F1 = 1.000`）**，单份成本仅 **`¥0.0275`**（节省 **`89.1%` 输入 Token / `79.4%` 成本**）；
   - `agent × deepseek`：折叠目录将 84 页施工组织设计压缩为 1 行区间，主动跨页翻查第 95 页规格表识破第 4 页偏离表“假无偏离”，达成 **`100.0%` 召回（`F1 = 1.000`）**。
4. **四厂商 × 三方案 12 组同台横评（`DeepSeek / 智谱 / OpenAI / Google Gemini`）**：
   - 4 家模型在纯 `long-context` 下对 `D02` 大写金额幻觉 **`0/4` 全漏**；接入规则前置的 `rag` 与 `agent` **`8/8` 全中**；其中 `rag · gemini`（`gemini-3.1-flash-lite`）以 **`6.14s`** 夺得速度冠军，`rag · deepseek` 以 **`¥0.0270`** 及零省略号逐字引文成为国产高性价比主力。

---

## 4. HTTP API 接口契约（`src/bidcheck/server.py`）

| 路由 | 方法 | 用途与关键字段 |
|---|---|---|
| `/api/health` | `GET` | 返回在线状态、`providers`、`configured_providers`、`ocr_available`、`multi_bid_supported`、4 种 `methods` 及 19 个标准分类。 |
| `/api/job_status?id=<job_id>` | `GET` | 轮询长耗时上传任务的分页解析、离线 OCR 页数及多模型对比阶段进度文本。 |
| `/api/gold_list` & `/api/gold_detail` | `GET` | 列出并查看本地 `data/labels/*.json` 真值条目及对应源文档分页文本。 |
| `/api/progress` | `GET / POST` | 读写 `data/progress.json`，保证项目进度表跨浏览器窗口/隐身模式一致性。 |
| `/api/extract` | `POST` | 上传单份 `tender`（电子 `.docx` 自动跳过插图 OCR），抽取 `18+1` 类条款清单。 |
| `/api/save_gold` | `POST` | 将人工核对/剔除后的条款落盘为 `data/labels/<doc_id>_gold.json`。 |
| `/api/check` | `POST` | 上传 `tender` + 1 份或多份 `bid` 分册，支持 `preset_requirements` 复用已确认条款，返回核验结果、`bid_volumes`、`ocr_pages`、`ocr_skipped` 及 `page_labels` 双轨页码映射。 |
| `/api/compare` | `POST` | 文档仅解析 1 次，执行多模型抽取对比（单传 `tender`）或 `方案 × 模型` 核验分歧矩阵（传 `tender` + 单/多份 `bid`）。 |

---

## 5. 已知工程权衡与后续可选扩展

1. **单次极速离线 OCR 页数上限（默认 `25` 页）**：面对含上百页高清扫描件的超大型标书，为防止本地 CPU 长时间阻塞，服务端按 `价格/报价 → 商务 → 技术` 优先级默认最多执行 `25` 页离线 OCR，超出部分记入 `ocr_skipped` 并在前端横幅提示；全量批处理场景可通过环境变量 `BIDCHECK_MAX_OCR_PAGES=200` 放开。
2. **多模型对比页的考题复用**：当前在 `index.html` 先抽取并保存为真值库后，可在 `compare.html`「关联真值文件」下拉框直接选用以跳过重复抽取；若未关联真值，每次点击横向对比会由首个勾选模型重新抽取一次公共考题。
3. **可选演进方向**：① 本机启动 `Ollama`（如 `qwen2.5:7b/14b`）补跑一组纯内网离线定量评测数据；② 基于国网空白标准范本实现 `template-diff` 增量快通道消融实验。
