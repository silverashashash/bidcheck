"""合规核验判断子包：统一暴露四套核验架构与路由入口。"""

from __future__ import annotations

from bidcheck.judge.agent import build_bid_outline, judge_agent
from bidcheck.judge.long_context import judge_long_context
from bidcheck.judge.rag import judge_rag
from bidcheck.judge.rules import (
    evaluate_requirement_by_rule,
    extract_bid_total_prices,
    judge_with_rules,
    parse_cn_amount,
)
from bidcheck.llm import LLM
from bidcheck.schema import JudgeReport, Page, Requirement

SUPPORTED_METHODS = ("long-context", "rule+long-context", "rag", "agent")


def run_judge_method(
    method: str,
    requirements: list[Requirement],
    bid_pages: list[Page],
    *,
    llm: LLM | None = None,
    provider: str | None = None,
    tender_doc_id: str = "T",
    bid_doc_id: str = "B",
) -> JudgeReport:
    """按方案标识路由执行核验：long-context / rule+long-context / rag / agent。"""
    m = method.strip().lower()
    if m == "long-context":
        return judge_long_context(
            requirements,
            bid_pages,
            llm=llm,
            provider=provider,
            batch_size=16,
            tender_doc_id=tender_doc_id,
            bid_doc_id=bid_doc_id,
        )
    if m == "rule+long-context":
        return judge_with_rules(
            requirements,
            bid_pages,
            fallback_runner=judge_long_context,
            llm=llm,
            provider=provider,
            method_name="rule+long-context",
            tender_doc_id=tender_doc_id,
            bid_doc_id=bid_doc_id,
            batch_size=16,
        )
    if m == "rag":
        return judge_rag(
            requirements,
            bid_pages,
            llm=llm,
            provider=provider,
            tender_doc_id=tender_doc_id,
            bid_doc_id=bid_doc_id,
        )
    if m == "agent":
        return judge_agent(
            requirements,
            bid_pages,
            llm=llm,
            provider=provider,
            tender_doc_id=tender_doc_id,
            bid_doc_id=bid_doc_id,
        )
    raise ValueError(f"不支持的核验方案 {method!r}，可选: {SUPPORTED_METHODS}")


__all__ = [
    "SUPPORTED_METHODS",
    "build_bid_outline",
    "evaluate_requirement_by_rule",
    "extract_bid_total_prices",
    "judge_agent",
    "judge_long_context",
    "judge_rag",
    "judge_with_rules",
    "parse_cn_amount",
    "run_judge_method",
]
