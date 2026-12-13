"""工具调用智能体（Tool-Calling Agent + 确定性规则）核验器（W4-2）。

核心设计（对比静态 RAG 与整本硬塞 Long-Context）：
1. 前置确定性规则层：
   5 类纯量化条款（限价、大小写算术、有效期、工期、质保）与明确证照过期直接由 `rules.py` 0 Token 秒级裁决。
2. 目录全局视野 + 多步按图索骥（模拟人类评标专家翻书）：
   - 初始仅向 Agent 提供整本投标书的「折叠目录大纲」（连续几十页施工组织设计自动折叠为 1 行区间，仅占百余 Token）与当前批次待审条款；
   - Agent 自主调用 `search_bid`（混合检索）、`read_bid_page`（翻阅指定页全文）、`verify_amount_or_date`（调用 Python 精确核算金额/日期）；
   - **二次查证防欺骗规程**：当核验 `★` 号技术参数或资质业绩时，若首轮仅看到靠前页《偏离表》自称“无偏离/完全响应”，Agent 必须根据目录或关键词二次翻阅后段《技术参数规格表/检测报告》所在页核实真实数值，从机制上克服静态 Top-K RAG 易被前段偏离表刷屏欺骗的短板。
"""

from __future__ import annotations

import json
import re
import time
from decimal import Decimal

from bidcheck.judge.long_context import _coerce_verdict, _parse_page_no
from bidcheck.judge.rules import (
    evaluate_requirement_by_rule,
    parse_cn_amount,
    parse_dates_in_text,
    parse_number_money_yuan,
)
from bidcheck.llm import LLM, parse_json_object
from bidcheck.retrieve import HybridRetriever
from bidcheck.schema import CheckResult, Evidence, JudgeReport, Page, Requirement, Verdict

_HEADING_LINE_RE = re.compile(
    r"^([一二三四五六七八九十]+、|第[一二三四五六七八九十\d]+[章节篇]|\d+\.\s*\S)"
)
_TRAILING_SUB_INDEX_RE = re.compile(r"[（(][一二三四五六七八九十\d]+[)）]$")

AGENT_TOOLS: list[dict] = [
    {
        "type": "function",
        "function": {
            "name": "search_bid",
            "description": "在投标文件全文中执行 BM25+向量混合检索，返回最相关的 Top-K 原文片段及精确页码。",
            "parameters": {
                "type": "object",
                "properties": {
                    "query": {
                        "type": "string",
                        "description": "检索关键词或短语，如 '基本存款账户 投标保证金'、'实测 外壳防护等级 检测报告'、'小规模纳税人 增值税率'",
                    },
                    "top_k": {
                        "type": "integer",
                        "description": "返回片段数量（1~5，默认 3）",
                        "default": 3,
                    },
                },
                "required": ["query"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "read_bid_page",
            "description": "翻阅并读取投标文件指定物理页码（page_no）的完整原文内容。",
            "parameters": {
                "type": "object",
                "properties": {
                    "page_no": {
                        "type": "integer",
                        "description": "要读取的整数页码（从 1 开始）",
                    }
                },
                "required": ["page_no"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "verify_amount_or_date",
            "description": "调用确定性 Python 核算器校验中文大写与小写金额是否相等，或校验证书到期日是否早于参考截止日。",
            "parameters": {
                "type": "object",
                "properties": {
                    "cn_upper": {
                        "type": "string",
                        "description": "中文大写金额原文（可选），如 '人民币叁佰柒拾贰万陆仟元整'",
                    },
                    "lower_num": {
                        "type": "string",
                        "description": "阿拉伯数字金额原文（可选），如 '3,626,000.00' 或 '268.00万元'",
                    },
                    "cert_expiry": {
                        "type": "string",
                        "description": "证书有效期日期（可选），如 '2026年10月15日'",
                    },
                    "deadline": {
                        "type": "string",
                        "description": "参考截止日期（可选），如 '2026年12月20日'",
                    },
                },
            },
        },
    },
]

AGENT_SYSTEM_PROMPT = """你是一位配备检索与翻页工具的中国招投标评标合规审查专家（Agent）。
你手头没有整本投标书全文，但已获得投标书的「章节页码目录」，并可随时调用工具查阅证据。

### 审查与工具使用规程
1. **按需并发查证**：首轮可针对本批待核验条款一次性并行发出多个 `search_bid` 或 `read_bid_page` 工具调用，高效收集证据。
2. **强制二次核实（防「假无偏离、真负偏离」陷阱）**：
   - 在核验 `★` 号技术参数、设备规格或检测报告条款时，如果你在靠前页的《偏离表》里看到“完全响应 / 无偏离”，**绝不能就此轻信停步**！
   - 你必须查看目录中后段是否有《设备技术参数/规格书/检测报告》相关页，主动调用 `read_bid_page` 或 `search_bid` 查验后文具体实测数值；一旦后文实测参数低于招标要求，判为 `不满足` 并引用后文实测页！
3. **证据逐字可溯源**：
   - 最终输出的每条结论，`evidence` 中的 `page_no` 必须来自工具返回的真实页码，`quote` 必须是工具返回原文中的**逐字短句**（20~80 字）。
4. **纯文本边界**：实体红章真伪与手写笔迹无法仅凭文本确认；若文本签署人、授权链、证明附件说明齐全可判 `满足`；若明确缺失强制附件、年份不足、总公司顶替分公司业绩或授权空白，判为 `不满足`。

当你已收集到足以判定本批所有条款的原文证据后，停止调用工具，直接输出如下合法 JSON 对象（不要包裹多余解释）：
{
  "results": [
    {
      "req_id": "R04",
      "verdict": "满足 | 不满足 | 无法判断",
      "reason": "清晰的判断依据（说明核查了哪些页码与具体数值/附件）",
      "evidence": [
        {
          "page_no": 3,
          "quote": "投标文件中的逐字原文短句"
        }
      ]
    }
  ]
}"""


def build_bid_outline(bid_pages: list[Page]) -> str:
    """提取紧凑的投标书页码大纲，将连续重复的常规施工方案章节自动折叠为页码区间。"""
    distinct_vols = {pg.source_file for pg in bid_pages if pg.source_file}
    multi_vol = len(distinct_vols) > 1

    raw_entries: list[tuple[int, str, str]] = []
    for pg in bid_pages:
        lines = [ln.strip() for ln in pg.text.splitlines() if ln.strip()]
        if not lines:
            continue
        content_lines = lines[1:] if lines[0].startswith("【分册：") else lines
        if not content_lines:
            content_lines = lines
        chosen = ""
        for ln in content_lines[:6]:
            if len(ln) <= 55 and _HEADING_LINE_RE.search(ln):
                chosen = ln
                break
        if not chosen:
            chosen = content_lines[0][:45]
        vol_prefix = f"[{pg.source_file}] " if (multi_vol and pg.source_file) else ""
        full_title = f"{vol_prefix}{chosen}"
        # 折叠键：剥离末尾“（一）（二）”子序号，便于将 80 页施工组织设计合并为一行区间（同分册内折叠）
        fold_key = f"{vol_prefix}{_TRAILING_SUB_INDEX_RE.sub('', chosen).strip()}"
        raw_entries.append((pg.page_no, full_title, fold_key))

    if not raw_entries:
        return "（投标文件目录为空）"

    folded: list[tuple[int, int, str, str]] = []
    for pno, title, fkey in raw_entries:
        if folded and folded[-1][3] == fkey:
            start_p, _, first_title, prev_key = folded[-1]
            folded[-1] = (start_p, pno, first_title, prev_key)
        else:
            folded.append((pno, pno, title, fkey))

    lines_out: list[str] = []
    for sp, ep, title, _ in folded:
        if sp == ep:
            lines_out.append(f"- 第 {sp} 页：{title}")
        else:
            clean_t = _TRAILING_SUB_INDEX_RE.sub("", title).strip()
            lines_out.append(f"- 第 {sp}~{ep} 页（共 {ep - sp + 1} 页）：{clean_t} 等章节")
    return "\n".join(lines_out)


def _execute_agent_tool(
    name: str,
    raw_args: str,
    *,
    retriever: HybridRetriever,
    page_map: dict[int, str],
    max_page_no: int,
) -> str:
    try:
        args = json.loads(raw_args) if raw_args.strip() else {}
    except json.JSONDecodeError:
        return "工具参数 JSON 解析失败，请传入合法 JSON 参数。"

    if name == "search_bid":
        query = str(args.get("query") or "").strip()
        if not query:
            return "query 不能为空。"
        top_k = max(1, min(5, int(args.get("top_k") or 3)))
        hits = retriever.search(query, top_k=top_k)
        if not hits:
            return f"未检索到与「{query}」匹配的片段。"
        blocks = []
        for h in hits:
            ch = h.chunk
            head = f" · {ch.heading}" if ch.heading else ""
            blocks.append(f"【第 {ch.page_no} 页 | {ch.chunk_id}{head}】\n{ch.text}")
        return "\n\n".join(blocks)

    if name == "read_bid_page":
        try:
            pno = int(args.get("page_no"))
        except (TypeError, ValueError):
            return "page_no 必须为整数。"
        if pno not in page_map:
            return f"页码 {pno} 超出范围（有效页码 1~{max_page_no}）。"
        txt = page_map[pno].strip()
        if len(txt) > 3500:
            txt = txt[:3500] + "\n…（本页剩余内容省略）"
        return f"【第 {pno} 页全文】\n{txt}"

    if name == "verify_amount_or_date":
        notes: list[str] = []
        cn_up = str(args.get("cn_upper") or "").strip()
        lo_num = str(args.get("lower_num") or "").strip()
        if cn_up:
            up_val = parse_cn_amount(cn_up)
            notes.append(
                f"大写「{cn_up}」解析值 = {up_val:,.2f} 元"
                if up_val is not None
                else f"大写「{cn_up}」无法解析为标准金额"
            )
        else:
            up_val = None

        lo_val: Decimal | None = None
        if lo_num:
            m = re.search(r"([0-9]{1,3}(?:,[0-9]{3})+|[0-9]+)(?:\.([0-9]+))?\s*(万元|亿元|元)?", lo_num)
            if m:
                lo_val = parse_number_money_yuan(m.group(1), m.group(2), m.group(3))
            notes.append(
                f"小写「{lo_num}」解析值 = {lo_val:,.2f} 元"
                if lo_val is not None
                else f"小写「{lo_num}」无法解析"
            )

        if up_val is not None and lo_val is not None:
            if up_val == lo_val:
                notes.append("结论：大小写金额完全一致。")
            else:
                notes.append(f"结论：大小写不一致！相差 {abs(up_val - lo_val):,.2f} 元。")

        ce = str(args.get("cert_expiry") or "").strip()
        dl = str(args.get("deadline") or "").strip()
        if ce and dl:
            ce_ds = parse_dates_in_text(ce)
            dl_ds = parse_dates_in_text(dl)
            if ce_ds and dl_ds:
                expired = ce_ds[0] < dl_ds[0]
                notes.append(
                    f"日期核对：到期日 {ce_ds[0].isoformat()} {'<' if expired else '>='} "
                    f"基准日 {dl_ds[0].isoformat()} -> {'已过期（不满足）' if expired else '在有效期内'}。"
                )
        return " | ".join(notes) if notes else "未提供待核算的金额或日期参数。"

    return f"未知工具 {name!r}。"


def judge_agent(
    requirements: list[Requirement],
    bid_pages: list[Page],
    *,
    llm: LLM | None = None,
    provider: str | None = None,
    batch_size: int = 6,
    max_turns: int = 4,
    use_rules: bool = True,
    retriever: HybridRetriever | None = None,
    tender_doc_id: str = "T",
    bid_doc_id: str = "B",
) -> JudgeReport:
    """使用「确定性规则前置 + 工具调用多步核验 Agent」审查投标文件。"""
    if not requirements:
        return JudgeReport(tender_doc_id=tender_doc_id, bid_doc_id=bid_doc_id, method="agent")

    t0 = time.perf_counter()
    valid_pages = {pg.page_no for pg in bid_pages} or {1}
    max_page_no = max(valid_pages)
    page_map = {pg.page_no: pg.text for pg in bid_pages}

    result_by_id: dict[str, CheckResult] = {}
    remaining: list[Requirement] = []

    if use_rules:
        for req in requirements:
            r_res = evaluate_requirement_by_rule(
                req,
                bid_pages,
                all_requirements=requirements,
                bid_doc_id=bid_doc_id,
            )
            if r_res is not None:
                result_by_id[req.req_id] = r_res
            else:
                remaining.append(req)
    else:
        remaining = list(requirements)

    pre_elapsed = time.perf_counter() - t0
    if not remaining:
        return JudgeReport(
            tender_doc_id=tender_doc_id,
            bid_doc_id=bid_doc_id,
            method="agent",
            provider=provider or (llm.provider if llm else "rule"),
            model=llm.model if llm else "deterministic-rule",
            results=[result_by_id[r.req_id] for r in requirements],
            prompt_tokens=0,
            completion_tokens=0,
            latency_s=round(pre_elapsed, 3),
            truncated_bid=False,
        )

    t_idx0 = time.perf_counter()
    index = retriever or HybridRetriever(bid_pages)
    outline = build_bid_outline(bid_pages)
    idx_elapsed = time.perf_counter() - t_idx0

    client = llm or LLM(provider)
    prompt_tokens = 0
    completion_tokens = 0
    llm_latency = 0.0
    model_name = client.model

    step = max(1, batch_size)
    for start in range(0, len(remaining), step):
        batch = remaining[start : start + step]
        reqs_payload = [
            {
                "req_id": r.req_id,
                "category": r.category,
                "is_disqualifying": r.is_disqualifying,
                "text": r.text,
            }
            for r in batch
        ]
        user_init = (
            f"<投标文件页码目录（共 {len(bid_pages)} 页）>\n{outline}\n</投标文件页码目录>\n\n"
            f"<本批待核验要求（共 {len(batch)} 条）>\n"
            f"{json.dumps(reqs_payload, ensure_ascii=False, indent=2)}\n"
            f"</本批待核验要求>\n\n"
            "请调用工具查阅原文证据（注意：若涉及 ★ 技术条款，看到偏离表声称无偏离后必须继续查阅目录后段的设备规格/参数页核实实测值），"
            "查证完毕后输出最终 JSON 结果。"
        )
        messages: list[dict] = [
            {"role": "system", "content": AGENT_SYSTEM_PROMPT},
            {"role": "user", "content": user_init},
        ]

        batch_ids = [r.req_id for r in batch]
        batch_collected: dict[str, dict] = {}

        def _harvest_payload(raw_text: str, _store: dict[str, dict] = batch_collected) -> None:
            if not raw_text.strip():
                return
            try:
                obj = parse_json_object(raw_text)
            except ValueError:
                return
            items = obj.get("results")
            if not isinstance(items, list) and "req_id" in obj and "verdict" in obj:
                items = [obj]
            if isinstance(items, list):
                for it in items:
                    if isinstance(it, dict) and str(it.get("req_id") or "").strip():
                        _store[str(it["req_id"]).strip()] = it

        max_t = max(1, max_turns)
        for turn_idx in range(max_t):
            res = client.chat(
                messages,
                tools=AGENT_TOOLS,
                temperature=0.0,
            )
            model_name = res.model or model_name
            prompt_tokens += res.prompt_tokens
            completion_tokens += res.completion_tokens
            llm_latency += res.latency_s

            if not res.tool_calls:
                _harvest_payload(res.text)
                missing_ids = [rid for rid in batch_ids if rid not in batch_collected]
                if not missing_ids or turn_idx >= max_t - 1:
                    break
                # 轻量小模型常在单次工具查询后提前收口，显式追问未完成的 req_id
                messages.append({"role": "assistant", "content": res.text or ""})
                messages.append(
                    {
                        "role": "user",
                        "content": (
                            f"你尚未返回以下条款的核验结论：{', '.join(missing_ids)}。"
                            "请继续调用工具查阅原文并输出这些剩余条款的 JSON 结果。"
                        ),
                    }
                )
                continue

            assistant_msg: dict = {
                "role": "assistant",
                "content": res.text or "",
                "tool_calls": [
                    {
                        "id": tc.id,
                        "type": "function",
                        "function": {"name": tc.name, "arguments": tc.arguments},
                        # Gemini 在 extra_content 中返回后续轮次需原样回传的思考签名。
                        **({"extra_content": tc.extra_content} if tc.extra_content else {}),
                    }
                    for tc in res.tool_calls
                ],
            }
            messages.append(assistant_msg)

            for tc in res.tool_calls:
                tool_out = _execute_agent_tool(
                    tc.name,
                    tc.arguments,
                    retriever=index,
                    page_map=page_map,
                    max_page_no=max_page_no,
                )
                messages.append(
                    {
                        "role": "tool",
                        "tool_call_id": tc.id,
                        "content": tool_out,
                    }
                )

        missing_after_loop = [rid for rid in batch_ids if rid not in batch_collected]
        if missing_after_loop:
            messages.append(
                {
                    "role": "user",
                    "content": (
                        f"工具查证阶段结束。请立即基于上方已获取的全部原文证据，补全并输出以下条款的核验结论 JSON 对象：{', '.join(missing_after_loop)}。"
                    ),
                }
            )
            wrap_res = client.chat(messages, json_mode=True, temperature=0.0)
            model_name = wrap_res.model or model_name
            prompt_tokens += wrap_res.prompt_tokens
            completion_tokens += wrap_res.completion_tokens
            llm_latency += wrap_res.latency_s
            _harvest_payload(wrap_res.text)

        for item in batch_collected.values():
            rid = str(item.get("req_id") or "").strip()
            if not rid:
                continue
            verdict = _coerce_verdict(item.get("verdict"))
            reason = str(item.get("reason") or "").strip() or "Agent 未提供详细理由"
            ev_list: list[Evidence] = []
            for raw_ev in item.get("evidence") or []:
                if not isinstance(raw_ev, dict):
                    continue
                quote = str(raw_ev.get("quote") or "").strip()
                if not quote:
                    continue
                pno = _parse_page_no(raw_ev.get("page_no"), valid_pages=valid_pages)
                ev_list.append(Evidence(doc_id=bid_doc_id, page_no=pno, quote=quote))

            result_by_id[rid] = CheckResult(
                req_id=rid,
                verdict=verdict,
                reason=reason,
                evidence=ev_list,
                method="agent",
            )

    ordered: list[CheckResult] = []
    for req in requirements:
        if req.req_id in result_by_id:
            ordered.append(result_by_id[req.req_id])
        else:
            ordered.append(
                CheckResult(
                    req_id=req.req_id,
                    verdict=Verdict.UNKNOWN,
                    reason="Agent 核验未返回该条款结果，请人工复核。",
                    evidence=[],
                    method="agent",
                )
            )

    return JudgeReport(
        tender_doc_id=tender_doc_id,
        bid_doc_id=bid_doc_id,
        method="agent",
        provider=client.provider,
        model=model_name,
        results=ordered,
        prompt_tokens=prompt_tokens,
        completion_tokens=completion_tokens,
        latency_s=round(pre_elapsed + idx_elapsed + llm_latency, 3),
        truncated_bid=False,
    )
