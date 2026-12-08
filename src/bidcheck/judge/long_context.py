"""长上下文（long-context）基线核验器：将投标文件全文带页码送入模型，按批次逐条核验。"""

from __future__ import annotations

import json
import re

from bidcheck.llm import LLM, parse_json_object
from bidcheck.parse import format_pages
from bidcheck.schema import CheckResult, Evidence, JudgeReport, Page, Requirement, Verdict

_INT_RE = re.compile(r"\d+")

JUDGE_SYSTEM_PROMPT = """你是一位严谨的中国招投标评标合规审查专家。
现在给你一份带有【第 N 页】标记的「投标文件」全文，以及一组从招标文件中抽取出的「核验要求清单」。
请逐条审查投标文件是否满足每一条招标要求，并严格以 JSON 格式输出结果。

### 审查铁律
1. **严格基于原文证据，严禁臆造**：
   - 判为 `满足` 或 `不满足` 时，必须在 `evidence` 中给出投标文件对应的整数页码 `page_no` 和**逐字原文摘录** `quote`（摘录关键短句即可，20~80 字，必须与投标文件原文一致以便高亮定位）。
   - 如果投标文件全文未提及相关信息导致无法确认，或缺少关键证明信息：若招标要求明确规定“未提供即不满足/废标”且全文确实缺失，可判为 `不满足` 并在 `reason` 中说明全文未见该材料；若属于纯文本无法判断的情形，判为 `无法判断`。
2. **纯文本边界（签章与原件图像）**：
   - 实体公章真伪、手写签名笔迹等图像信息无法仅凭解析文本确认。若文本中落款姓名、授权委托链条或委托期限存在明显缺失/矛盾，判为 `不满足` 或 `无法判断`；若文本要素齐全但涉及印章图像核验，可在判为 `满足` 或 `无法判断` 时于 `reason` 注明“需人工复核印章/签字图像”。
3. **警惕「假无偏离、真负偏离」**：
   - 不能轻信偏离表自称的“无偏离”，必须核对投标文件技术/商务正文中承诺的具体参数、天数、金额、证书有效期是否真正达到招标阈值。
4. **逐条对齐**：输入的每一条 `req_id` 都必须输出一条对应的核验结果，不得遗漏。

### 输出 JSON 结构（只输出合法 JSON 对象）
{
  "results": [
    {
      "req_id": "R01",
      "verdict": "满足 | 不满足 | 无法判断",
      "reason": "简洁清晰的判断依据（含数值对比或缺失项说明）",
      "evidence": [
        {
          "page_no": 3,
          "quote": "投标文件中的逐字原文短句"
        }
      ]
    }
  ]
}"""

JUDGE_USER_TEMPLATE = """<投标文件>
{bid_text}
</投标文件>

<待核验要求清单>
{reqs_json}
</待核验要求清单>

请针对上述 {req_count} 条核验要求逐一输出核验结论 JSON。"""


def _coerce_verdict(raw: object) -> Verdict:
    s = str(raw or "").strip()
    if s in ("满足", "PASS", "pass", "符合", "通过"):
        return Verdict.PASS
    if s in ("不满足", "FAIL", "fail", "不符合", "否决", "废标"):
        return Verdict.FAIL
    return Verdict.UNKNOWN


def _parse_page_no(raw_page: object, *, valid_pages: set[int]) -> int:
    val: int | None = None
    if isinstance(raw_page, int) and not isinstance(raw_page, bool):
        val = raw_page
    elif isinstance(raw_page, str):
        m = _INT_RE.search(raw_page)
        if m:
            val = int(m.group(0))
    if val is not None and (not valid_pages or val in valid_pages):
        return val
    if val is not None and valid_pages:
        lo, hi = min(valid_pages), max(valid_pages)
        if lo <= val <= hi:
            return val
    return min(valid_pages) if valid_pages else 1


def judge_long_context(
    requirements: list[Requirement],
    bid_pages: list[Page],
    *,
    llm: LLM | None = None,
    provider: str | None = None,
    batch_size: int = 15,
    max_bid_chars: int = 90000,
    tender_doc_id: str = "T",
    bid_doc_id: str = "B",
) -> JudgeReport:
    """使用长上下文基线方案逐批核验招标要求。"""
    if not requirements:
        return JudgeReport(tender_doc_id=tender_doc_id, bid_doc_id=bid_doc_id)

    non_empty_bid = [pg for pg in bid_pages if pg.text.strip()]
    valid_pages = {pg.page_no for pg in bid_pages} or {1}
    full_bid_text = format_pages(non_empty_bid) if non_empty_bid else "（投标文件解析文本为空）"
    truncated_bid = False
    if len(full_bid_text) > max_bid_chars:
        full_bid_text = full_bid_text[:max_bid_chars] + "\n\n【⚠️ 超出长上下文上限，后续页面已截断】"
        truncated_bid = True

    client = llm or LLM(provider)
    result_by_id: dict[str, CheckResult] = {}
    prompt_tokens = 0
    completion_tokens = 0
    total_latency = 0.0
    model_name = client.model

    for start in range(0, len(requirements), max(1, batch_size)):
        batch = requirements[start : start + max(1, batch_size)]
        reqs_payload = [
            {
                "req_id": r.req_id,
                "category": r.category,
                "is_disqualifying": r.is_disqualifying,
                "text": r.text,
            }
            for r in batch
        ]
        user_msg = JUDGE_USER_TEMPLATE.format(
            bid_text=full_bid_text,
            reqs_json=json.dumps(reqs_payload, ensure_ascii=False, indent=2),
            req_count=len(batch),
        )
        res = client.chat(
            [
                {"role": "system", "content": JUDGE_SYSTEM_PROMPT},
                {"role": "user", "content": user_msg},
            ],
            json_mode=True,
            temperature=0.0,
        )
        model_name = res.model or model_name
        prompt_tokens += res.prompt_tokens
        completion_tokens += res.completion_tokens
        total_latency += res.latency_s

        payload = parse_json_object(res.text)
        raw_items = payload.get("results") or []
        if not isinstance(raw_items, list):
            continue

        for item in raw_items:
            if not isinstance(item, dict):
                continue
            rid = str(item.get("req_id") or "").strip()
            if not rid:
                continue
            verdict = _coerce_verdict(item.get("verdict"))
            reason = str(item.get("reason") or "").strip() or "模型未提供详细理由"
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
                method="long-context",
            )

    ordered_results: list[CheckResult] = []
    for req in requirements:
        if req.req_id in result_by_id:
            ordered_results.append(result_by_id[req.req_id])
        else:
            ordered_results.append(
                CheckResult(
                    req_id=req.req_id,
                    verdict=Verdict.UNKNOWN,
                    reason="模型未返回该条款核验结果，请人工复核。",
                    evidence=[],
                    method="long-context",
                )
            )

    return JudgeReport(
        tender_doc_id=tender_doc_id,
        bid_doc_id=bid_doc_id,
        method="long-context",
        provider=client.provider,
        model=model_name,
        results=ordered_results,
        prompt_tokens=prompt_tokens,
        completion_tokens=completion_tokens,
        latency_s=round(total_latency, 3),
        truncated_bid=truncated_bid,
    )
