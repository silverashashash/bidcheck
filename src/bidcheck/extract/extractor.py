"""招标文件核验要求抽取器（LLM 结构化输出 + 分页滑窗 + 归一化去重）。"""

from __future__ import annotations

import re
from pathlib import Path

from bidcheck.llm import LLM, parse_json_object
from bidcheck.parse import format_pages, parse_document
from bidcheck.schema import ExtractionReport, Page, Requirement, TenderMeta
from bidcheck.taxonomy import format_taxonomy_for_prompt, get_category_spec, normalize_category

_LEADING_MARKER_RE = re.compile(
    r"^[\s★*▲●◆▪•\-—]+|"
    r"^(?:[\(（]\s*\d+\s*[\)）]|\d+[\.、．\)]|[一二三四五六七八九十]+[、．\.]|[①②③④⑤⑥⑦⑧⑨⑩])\s*"
)
_NON_CONTENT_RE = re.compile(r"[\s\W_]+", flags=re.UNICODE)
_INT_RE = re.compile(r"\d+")


def build_extract_system_prompt() -> str:
    taxonomy_block = format_taxonomy_for_prompt()
    return f"""你是一位精通中国央国企（尤其是国家电网标准招标采购文件范本 SGCC 系列及公共资源交易范本）的资深合规审查专家。
你的任务是从带有【第 N 页】标记的招标/采购文件文本中，完整、精准地抽取所有「合规核验要求 / 否决（废标）条款」。

### 一、四大必抽区域（主表 + 散落条款，一处不漏）
1. **核心主表（必全量逐条抽取）**：
   - 公开招标/询比类的《评标办法前附表之二：初步评审标准》，或谈判/单一来源类的《6.5.2 否决情形》汇总表。表内每一条形式评审、资格评审、响应性评审否决事项均须抽取。
2. **第一章 招标/采购公告（及需求一览表）中的专用资格要求**：
   - 公告中列出的「通用资格要求」与「专用资格要求」（具体企业资质等级、类似业绩门槛、项目经理与主要人员资格配置）——它们是主表“不满足专用资格要求”的具体核验依据，必须抽取。
3. **第二章 投标人/应答人/响应供应商须知前附表（含末尾“需要补充的其他内容”）**：
   - 具体参数阈值（最高限价、投标/应答有效期、保证金金额或免收规定、计划工期/服务期、质保期、近年财务状况年份要求如 2022–2024 年审计报告说明）；
   - 前附表末尾“需要补充的其他内容”中规定的否决或终止情形（如《与国家电网公司系统人员关系说明》未提交否决、递交或进入详评仅 1 家时终止采购/否决全部应答、不接受邮寄或网盘递交等）。
4. **散落在「技术规范书 / 供货要求」与「投标/应答文件格式」中的硬性实质规定**：
   - 技术规范书中带 `★` / `*` / `▲` 标记或明示负偏离即否决的实质性条款；
   - **投标/应答文件格式章节中的硬性「注 / 填写说明 / 编制要求」**（仅抽带有明确合规门槛、不一致否决或不予认可后果的规则！例如：*“Excel 版和加盖公章图片版的报价明细表不一致按否决处理”*、*“主要人员证明材料按公告要求提供，未提供按否决处理”*、*“类似业绩须提供合同关键页扫描件，未提供或不全不予认可”*、*“国家企业信用信息公示系统查询日期应在截止日前 7 天内”*）。

### 二、严禁抽取的 4 类噪音（防假阳性误报）
1. **综合评分细则中的主观打分项 / 加分项**（如“施工方案优得 5 分”“每多 1 项业绩加 2 分”，除非同时是最低资格门槛）；
2. **空白格式模板中供投标人抄写的第一人称宣誓正文或空表头**（如投标函/承诺函模板里的 *“我方郑重承诺……”* *“我公司知晓……”*、空白简历表列名——注意区分：模板上方的第一人称套话不抽，但模板下方的「注：未提供××按否决处理」必须抽！）；
3. **仅靠多份标书后台横向比对或平台硬件日志才能认定的围串标细则**（如 `10.2 纪律要求` 中“不同投标人使用同一台电脑制作、网卡 MAC/CPU/硬盘序列号相同、不同投标人报价呈等差数列”——主表已抽串通投标总括条即可，无需把后台硬件比对细则拆成单份文件核验项）；
4. **通用合同条款（履约期权利义务）及约束评标委员会/招标人的内部程序条文**。

### 三、表格单元格切分与原文誊抄铁律（极其关键！）
1. **按「语义事项」智能判断单元格内换行（`↵` 或段落分隔），严禁机械一刀切**：
   - **同事项多情形不拆**：若标准行单元格虽有换行/分号，但全部围绕**同一个评审事项**展开（典型如「投标/应答保证金」条内分述银行汇款、保证保险、银行保函三种形式的要求），必须**完整保留为 1 条长条款**，严禁拆碎！
   - **末尾补充行多事项必拆**：主表最后一行（替换范本 `···` 的项目单位补充格）常在一个单元格内混装多条跨事项补充规定（例如同时塞入：身份证扫描件要求、工作量清单不得删改合并、未提供盖章报价明细表、0% 免税证明、1%/3% 小规模纳税人佐证，或 4 条不同的工程量清单违规报价情形）——必须**按独立核验事项逐条拆成独立条目**，一条不漏！
   - **括号适用尾注不单列**：补充格末尾若附有括号适用说明（如 *“（关于提供纳税证明的表述前后不一致的，以本条款为准）”*），将其并入对应的纳税条款末尾，**严禁把括号注释单独拆成一条**。
   - **正文并列后果句拆分**：若同一段包含两个不同阶段的独立处置后果（如“首次截止仅 1 家时终止采购”与“进入详评仅 1 家时否决整个项目”），各自拆为独立条目。
2. **分号「；」不腰斩**：同一事项内用分号连接的完整约束，必须从头抄到尾，严禁只抄前半句。
3. **忠实原文与主表优先**：`text` 必须逐字还原原文关键表述，不改写缩写；同一要求在主表与格式说明重复出现时，优先保留主表中最完整的原文（若格式说明有额外否决补充如“Excel版与盖章图片版一致”，可合并补充）。
4. **精确页码**：`source_page` 填写该条款所在 `【第 N 页】` 的整数页码 `N`（跨页填起始页码）。

### 四、标准核验项类别（`category` 必须严格从以下 19 个名称中选一）
{taxonomy_block}

### 五、输出 JSON 结构（只输出合法 JSON 对象，不要任何额外解释）
{{
  "meta": {{
    "project_name": "项目名称（未见则留空字符串）",
    "project_code": "招标编号/项目编号（未见则留空字符串）",
    "procurement_type": "工程/货物/服务 及 采购方式（未见则留空字符串）",
    "max_price": "最高投标限价原文表述（未见则留空字符串）",
    "bid_bond": "投标保证金金额与形式原文表述（未见则留空字符串）",
    "bid_validity": "投标有效期原文表述（未见则留空字符串）"
  }},
  "requirements": [
    {{
      "category": "上述 19 个标准类别名之一",
      "text": "条款原文内容",
      "is_disqualifying": true,
      "source_page": 12,
      "section": "章节或条款号（如 评标办法前附表之二 序号7 / 须知前附表 3.5.4）"
    }}
  ]
}}"""


EXTRACT_USER_TEMPLATE = """以下是招标文件第 {start_page} 页至第 {end_page} 页的解析文本：

<招标文件片段>
{window_text}
</招标文件片段>

请严格按 JSON schema 抽取该片段内的合规核验要求。"""


def build_page_windows(
    pages: list[Page],
    *,
    max_window_chars: int = 16000,
    overlap_pages: int = 1,
) -> list[list[Page]]:
    """按页面边界切分长文档滑窗，保留页间重叠以防跨页表格/条款被腰斩。"""
    if max_window_chars <= 0:
        raise ValueError("max_window_chars 必须大于 0")
    if overlap_pages < 0:
        raise ValueError("overlap_pages 不能为负数")

    non_empty = [pg for pg in pages if pg.text.strip()]
    if not non_empty:
        return []

    windows: list[list[Page]] = []
    n = len(non_empty)
    idx = 0

    while idx < n:
        win: list[Page] = []
        chars = 0
        end = idx
        while end < n:
            pg = non_empty[end]
            # 估算带【第 N 页】标记后的长度
            pg_len = len(pg.text) + 16
            if win and chars + pg_len > max_window_chars:
                break
            win.append(pg)
            chars += pg_len
            end += 1

        windows.append(win)
        if end >= n:
            break
        # 回退 overlap_pages 页，但保证窗口起点严格递增防止死循环
        next_idx = max(idx + 1, end - overlap_pages)
        idx = next_idx

    return windows


def _parse_page_no(raw_page: object, *, valid_pages: set[int], fallback_page: int) -> int:
    """稳健解析模型返回的页码（兼容整数、'12'、'第12页' 等格式），越界时回退到窗口首页。"""
    page_no: int | None = None
    if isinstance(raw_page, int) and not isinstance(raw_page, bool):
        page_no = raw_page
    elif isinstance(raw_page, str):
        m = _INT_RE.search(raw_page)
        if m:
            page_no = int(m.group(0))
    if page_no is not None and page_no in valid_pages:
        return page_no
    if page_no is not None and valid_pages:
        lo, hi = min(valid_pages), max(valid_pages)
        if lo <= page_no <= hi:
            return page_no
    return fallback_page


def _parse_bool(raw: object, *, default: bool) -> bool:
    if isinstance(raw, bool):
        return raw
    if isinstance(raw, str):
        val = raw.strip().lower()
        if val in ("true", "1", "是", "废标", "否决", "强制"):
            return True
        if val in ("false", "0", "否", "非强制", "一般"):
            return False
    return default


def _fingerprint_clause(text: str) -> str:
    """生成用于去重的条款指纹：剥离首部序号/星号与全部空白标点。"""
    s = text.strip()
    # 连续剥离可能嵌套的前缀，如 "★ (1) "
    for _ in range(3):
        nxt = _LEADING_MARKER_RE.sub("", s)
        if nxt == s:
            break
        s = nxt
    return _NON_CONTENT_RE.sub("", s).lower()


def deduplicate_requirements(items: list[Requirement]) -> list[Requirement]:
    """合并滑窗重叠页或跨章节逐字重复的条款，并按页码重排编号 R01..Rnn。"""
    merged_by_fp: dict[str, Requirement] = {}
    order: list[str] = []

    for item in items:
        fp = _fingerprint_clause(item.text)
        if not fp:
            continue
        existing = merged_by_fp.get(fp)
        if existing is None:
            merged_by_fp[fp] = item
            order.append(fp)
            continue

        # 合并策略：任一标为废标则保留废标；优先保留更完整的原文和更早出现的页码
        better_text = item.text if len(item.text) > len(existing.text) else existing.text
        better_sec = existing.section or item.section
        merged_by_fp[fp] = Requirement(
            req_id=existing.req_id,
            category=existing.category,
            text=better_text,
            is_disqualifying=existing.is_disqualifying or item.is_disqualifying,
            source_page=min(existing.source_page, item.source_page),
            section=better_sec,
        )

    deduped = [merged_by_fp[fp] for fp in order]
    deduped.sort(key=lambda r: r.source_page)

    width = max(2, len(str(len(deduped))))
    return [
        r.model_copy(update={"req_id": f"R{idx:0{width}d}"})
        for idx, r in enumerate(deduped, start=1)
    ]


def _merge_meta(base: TenderMeta, incoming: dict) -> TenderMeta:
    if not isinstance(incoming, dict):
        return base
    updates: dict[str, str] = {}
    for field in TenderMeta.model_fields:
        cur = getattr(base, field)
        cand = str(incoming.get(field) or "").strip()
        if not cur and cand:
            updates[field] = cand
    return base.model_copy(update=updates) if updates else base


def extract_from_pages(
    pages: list[Page],
    *,
    llm: LLM | None = None,
    provider: str | None = None,
    max_window_chars: int = 16000,
    overlap_pages: int = 1,
    source_file: str = "",
) -> ExtractionReport:
    """从已解析的 Page 列表抽取结构化核验要求清单（遇 max_tokens 截断自动二分窗口重试）。"""
    doc_id = pages[0].doc_id if pages else "T00"
    initial_windows = build_page_windows(
        pages, max_window_chars=max_window_chars, overlap_pages=overlap_pages
    )
    if not initial_windows:
        return ExtractionReport(
            doc_id=doc_id,
            source_file=source_file,
            total_pages=len(pages),
            windows=0,
        )

    client = llm or LLM(provider)
    sys_prompt = build_extract_system_prompt()

    meta = TenderMeta()
    raw_reqs: list[Requirement] = []
    total_prompt_tokens = 0
    total_completion_tokens = 0
    total_latency = 0.0
    actual_windows = 0
    model_name = client.model

    queue: list[list[Page]] = list(initial_windows)
    while queue:
        win = queue.pop(0)
        win_pages = {pg.page_no for pg in win}
        start_p, end_p = win[0].page_no, win[-1].page_no
        user_msg = EXTRACT_USER_TEMPLATE.format(
            start_page=start_p,
            end_page=end_p,
            window_text=format_pages(win),
        )
        res = client.chat(
            [
                {"role": "system", "content": sys_prompt},
                {"role": "user", "content": user_msg},
            ],
            json_mode=True,
            temperature=0.0,
        )
        model_name = res.model or model_name
        total_prompt_tokens += res.prompt_tokens
        total_completion_tokens += res.completion_tokens
        total_latency += res.latency_s
        actual_windows += 1

        # 若该窗口因条款极密集触发输出 token 截断且含多页，自动对半拆分子窗口重抽，确保不丢条款
        if res.truncated and len(win) > 1:
            mid = len(win) // 2
            queue = [win[:mid], win[mid:], *queue]
            continue

        payload = parse_json_object(res.text)
        meta = _merge_meta(meta, payload.get("meta") or {})

        items = payload.get("requirements") or []
        if not isinstance(items, list):
            continue

        for raw in items:
            if not isinstance(raw, dict):
                continue
            text = str(raw.get("text") or "").strip()
            if not text:
                continue
            cat = normalize_category(str(raw.get("category") or ""))
            spec = get_category_spec(cat)
            is_dq = _parse_bool(raw.get("is_disqualifying"), default=spec.default_disqualifying)
            page_no = _parse_page_no(
                raw.get("source_page"), valid_pages=win_pages, fallback_page=start_p
            )
            section = str(raw.get("section") or "").strip()
            raw_reqs.append(
                Requirement(
                    req_id="R00",
                    category=cat,
                    text=text,
                    is_disqualifying=is_dq,
                    source_page=page_no,
                    section=section,
                )
            )

    final_reqs = deduplicate_requirements(raw_reqs)
    return ExtractionReport(
        doc_id=doc_id,
        source_file=source_file,
        total_pages=len(pages),
        meta=meta,
        requirements=final_reqs,
        provider=client.provider,
        model=model_name,
        windows=actual_windows,
        prompt_tokens=total_prompt_tokens,
        completion_tokens=total_completion_tokens,
        latency_s=round(total_latency, 3),
    )


def extract_from_file(
    path: str | Path,
    *,
    doc_id: str | None = None,
    llm: LLM | None = None,
    provider: str | None = None,
    max_window_chars: int = 16000,
    overlap_pages: int = 1,
) -> ExtractionReport:
    """一步完成招标文件解析与核验条款抽取。"""
    p = Path(path)
    pages = parse_document(p, doc_id=doc_id)
    return extract_from_pages(
        pages,
        llm=llm,
        provider=provider,
        max_window_chars=max_window_chars,
        overlap_pages=overlap_pages,
        source_file=p.name,
    )
