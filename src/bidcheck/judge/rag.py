"""混合检索增强（RAG + 确定性规则）核验器（W4-1）。

工作流：
1. 前置确定性规则层（默认开启 use_rules=True）：
   对 5 类纯量化条款（报价限价、大小写算术、有效期、工期、质保期）及证照过期短路直接走 `rules.py` 0 Token 裁决。
2. 混合检索层（BM25 + N-gram TF-IDF 向量余弦 + RRF）：
   对剩余语义/复合条款，逐条从投标文件全量页块中检索 Top-K（默认 K=4）最相关原文块（严格保留物理页码 `page_no`）。
3. 局部上下文精读裁决：
   按小批次（默认每批 4 条要求）将「条款要求 + 该条款专属 Top-K 证据块」送入 LLM 裁决，
   使百页长标书的单次输入体积恒定在 2k~4k Tokens，消除长文本截断与中段注意力衰减。
"""

from __future__ import annotations

import json
import time

from bidcheck.judge.long_context import _coerce_verdict, _parse_page_no
from bidcheck.judge.rules import evaluate_requirement_by_rule
from bidcheck.llm import LLM, parse_json_object
from bidcheck.retrieve import HybridRetriever
from bidcheck.schema import CheckResult, Evidence, JudgeReport, Page, Requirement, Verdict

RAG_SYSTEM_PROMPT = """你是一位严谨的中国招投标评标合规审查专家。
系统已通过「BM25 关键词 + 向量语义」混合检索器，针对每一条招标核验要求，从整本投标文件中召回了最相关的 Top-K 原文片段（每个片段均标有【第 N 页 | 片段编号】）。
请严格依据召回的原文片段逐条核验，并以 JSON 格式输出结果。

### 审查铁律
1. **严格基于召回片段与精确页码**：
   - `evidence` 中的 `page_no` 必须取自所引用片段标注的【第 N 页】整数页码，`quote` 必须是该片段中的**逐字原文短句**（20~80 字），严禁编造片段之外的文字。
2. **警惕「假无偏离、真负偏离」**：
   - 若召回片段同时包含靠前页的《偏离表》（自称“无偏离/完全响应”）和后文《技术参数/规格表/检测报告》的具体实测值，**必须以后文具体实测参数为准**！一旦实测参数低于 ★ 要求，立即判为 `不满足` 并引用实测参数所在页。
3. **缺失与纯文本边界**：
   - 若召回的相关响应章节中明确缺少招标强制要求的证明附件、年份、授权人姓名或主体不符（如拿总公司业绩代替分公司），判为 `不满足`；
   - 实体印章图像真伪或手写笔迹无法仅凭文本确认，文本要素齐全时判为 `满足`（可在理由注明人工复核印章图像）；若召回片段完全不含相关主题线索无法下结论，判为 `无法判断`。
4. **逐条对齐**：输入的每一条 `req_id` 都必须输出一条对应的核验结果。

### 输出 JSON 结构（只输出合法 JSON 对象）
{
  "results": [
    {
      "req_id": "R04",
      "verdict": "满足 | 不满足 | 无法判断",
      "reason": "简洁清晰的判断依据（指出具体数值/主体/附件核对情况）",
      "evidence": [
        {
          "page_no": 3,
          "quote": "片段中的逐字原文短句"
        }
      ]
    }
  ]
}"""


def _format_rag_batch_prompt(
    batch: list[Requirement],
    retriever: HybridRetriever,
    *,
    top_k: int,
) -> str:
    unique_chunks: dict[str, tuple[int, str, str]] = {}
    req_sections: list[str] = []

    for req in batch:
        hits = retriever.search_for_requirement(req, top_k=top_k)
        hits_sorted = sorted(hits, key=lambda h: (h.chunk.page_no, h.chunk.chunk_id))
        refs: list[str] = []
        for h in hits_sorted:
            ch = h.chunk
            refs.append(f"{ch.chunk_id}(第{ch.page_no}页)")
            if ch.chunk_id not in unique_chunks:
                unique_chunks[ch.chunk_id] = (ch.page_no, ch.heading, ch.text)

        req_header = {
            "req_id": req.req_id,
            "category": req.category,
            "is_disqualifying": req.is_disqualifying,
            "text": req.text,
            "retrieved_chunks": refs,
        }
        req_sections.append(
            f"=== 待核验要求 {req.req_id} ===\n"
            f"{json.dumps(req_header, ensure_ascii=False)}"
        )

    ordered_pool = sorted(unique_chunks.items(), key=lambda kv: (kv[1][0], kv[0]))
    pool_lines: list[str] = []
    if not ordered_pool:
        pool_lines.append("（未检索到相关文本片段）")
    else:
        for cid, (pno, heading, text) in ordered_pool:
            head = f" · {heading}" if heading else ""
            pool_lines.append(f"【第 {pno} 页 | {cid}{head}】\n{text}")

    return (
        "<本批召回的去重投标原文片段库>\n"
        + "\n\n".join(pool_lines)
        + "\n</本批召回的去重投标原文片段库>\n\n"
        + "\n\n".join(req_sections)
        + f"\n\n请严格依据上方召回片段（注意对照各要求关联的片段编号及前后页实测参数），针对上述 {len(batch)} 条核验要求逐一输出核验结论 JSON。"
    )


def judge_rag(
    requirements: list[Requirement],
    bid_pages: list[Page],
    *,
    llm: LLM | None = None,
    provider: str | None = None,
    top_k: int = 4,
    batch_size: int = 6,
    use_rules: bool = True,
    retriever: HybridRetriever | None = None,
    tender_doc_id: str = "T",
    bid_doc_id: str = "B",
) -> JudgeReport:
    """使用「确定性规则前置 + BM25/向量混合检索 RAG」逐批核验招标要求。"""
    if not requirements:
        return JudgeReport(tender_doc_id=tender_doc_id, bid_doc_id=bid_doc_id, method="rag")

    t0 = time.perf_counter()
    valid_pages = {pg.page_no for pg in bid_pages} or {1}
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

    rule_elapsed = time.perf_counter() - t0
    if not remaining:
        return JudgeReport(
            tender_doc_id=tender_doc_id,
            bid_doc_id=bid_doc_id,
            method="rag",
            provider=provider or (llm.provider if llm else "rule"),
            model=llm.model if llm else "deterministic-rule",
            results=[result_by_id[r.req_id] for r in requirements],
            prompt_tokens=0,
            completion_tokens=0,
            latency_s=round(rule_elapsed, 3),
            truncated_bid=False,
        )

    t_idx0 = time.perf_counter()
    index = retriever or HybridRetriever(bid_pages)
    index_elapsed = time.perf_counter() - t_idx0

    client = llm or LLM(provider)
    prompt_tokens = 0
    completion_tokens = 0
    llm_latency = 0.0
    model_name = client.model

    step = max(1, batch_size)
    for start in range(0, len(remaining), step):
        batch = remaining[start : start + step]
        user_msg = _format_rag_batch_prompt(batch, index, top_k=top_k)
        res = client.chat(
            [
                {"role": "system", "content": RAG_SYSTEM_PROMPT},
                {"role": "user", "content": user_msg},
            ],
            json_mode=True,
            temperature=0.0,
        )
        model_name = res.model or model_name
        prompt_tokens += res.prompt_tokens
        completion_tokens += res.completion_tokens
        llm_latency += res.latency_s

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
                method="rag",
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
                    reason="RAG 核验未返回该条款结果，请人工复核。",
                    evidence=[],
                    method="rag",
                )
            )

    return JudgeReport(
        tender_doc_id=tender_doc_id,
        bid_doc_id=bid_doc_id,
        method="rag",
        provider=client.provider,
        model=model_name,
        results=ordered,
        prompt_tokens=prompt_tokens,
        completion_tokens=completion_tokens,
        latency_s=round(rule_elapsed + index_elapsed + llm_latency, 3),
        truncated_bid=False,
    )
