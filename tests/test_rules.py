"""确定性规则核验引擎（src/bidcheck/judge/rules.py）单元测试。"""

from __future__ import annotations

from decimal import Decimal
from pathlib import Path

from bidcheck.gold import load_verified_requirements
from bidcheck.judge.rules import (
    evaluate_requirement_by_rule,
    judge_with_rules,
    parse_cn_amount,
)
from bidcheck.parse import parse_document
from bidcheck.schema import CheckResult, Evidence, JudgeReport, Page, Requirement, Verdict
from eval.inject import generate_benchmark_suite


def test_parse_cn_amount_edge_cases() -> None:
    assert parse_cn_amount("人民币叁佰柒拾贰万陆仟元整") == Decimal("3726000.00")
    assert parse_cn_amount("肆佰壹拾贰万元整") == Decimal("4120000.00")
    assert parse_cn_amount("壹亿贰仟叁佰肆拾伍万陆仟柒佰捌拾玖元伍角陆分") == Decimal("123456789.56")
    assert parse_cn_amount("伍万零捌拾元零伍分") == Decimal("50080.05")
    assert parse_cn_amount("拾贰万元正") == Decimal("120000.00")
    assert parse_cn_amount("非金额普通汉字说明") is None


def test_rules_catch_d01_to_d05_and_preserve_hybrid_semantics(tmp_path: Path) -> None:
    suite_dir = tmp_path / "sggk_v1"
    generate_benchmark_suite(suite_dir)
    reqs = load_verified_requirements(suite_dir / "T_syn_sggk_gold.json")
    req_by_id = {r.req_id: r for r in reqs}

    clean_pages = parse_document(suite_dir / "B00_clean.docx", doc_id="B00")
    # B00_clean 中 5 个纯规则类（R01, R02, R03, R05, R06）应全部由规则直接判为 满足
    for rid in ("R01", "R02", "R03", "R05", "R06"):
        res = evaluate_requirement_by_rule(
            req_by_id[rid], clean_pages, all_requirements=reqs, bid_doc_id="B00"
        )
        assert res is not None, f"{rid} 应由确定性规则直接判定"
        assert res.verdict == Verdict.PASS
        assert res.method == "rule"
        assert res.evidence

    # HYBRID 类（如 R14 项目经理 B 证未过期）不得由日期规则直接短路为 PASS，必须返回 None 交给 LLM 审社保/无在建
    assert (
        evaluate_requirement_by_rule(
            req_by_id["R14"], clean_pages, all_requirements=reqs, bid_doc_id="B00"
        )
        is None
    )

    # 验证 D02 大小写不一致（此前 DeepSeek 与智谱双双出现幻觉的 Bad Case）被规则 100% 检出
    d02_pages = parse_document(suite_dir / "B_D02_price_mismatch.docx", doc_id="D02")
    d02_res = evaluate_requirement_by_rule(
        req_by_id["R02"], d02_pages, all_requirements=reqs, bid_doc_id="D02"
    )
    assert d02_res is not None
    assert d02_res.verdict == Verdict.FAIL
    assert "100,000.00" in d02_res.reason
    assert d02_res.evidence[0].page_no == 1

    # 验证 D01 超限价、D03 有效期不足、D04 工期超期、D05 B证过期短路均被规则直接命中
    expected_rule_hits = [
        ("B_D01_over_price.docx", "R01", 1),
        ("B_D03_short_validity.docx", "R03", 1),
        ("B_D04_over_schedule.docx", "R05", 1),
        ("B_D05_expired_b_cert.docx", "R14", 5),
    ]
    for fname, rid, expected_page in expected_rule_hits:
        pages = parse_document(suite_dir / fname, doc_id=fname)
        hit = evaluate_requirement_by_rule(
            req_by_id[rid], pages, all_requirements=reqs, bid_doc_id=fname
        )
        assert hit is not None, f"{fname} -> {rid} 应命中规则引擎"
        assert hit.verdict == Verdict.FAIL
        assert hit.evidence[0].page_no == expected_page


def test_judge_with_rules_delegates_only_unresolved_requirements(tmp_path: Path) -> None:
    suite_dir = tmp_path / "sggk_v1"
    generate_benchmark_suite(suite_dir)
    reqs = load_verified_requirements(suite_dir / "T_syn_sggk_gold.json")
    d02_pages = parse_document(suite_dir / "B_D02_price_mismatch.docx", doc_id="D02")

    delegated_ids: list[str] = []

    def _fake_fallback(
        remaining_reqs: list[Requirement],
        bid_pages: list[Page],
        *,
        tender_doc_id: str = "T",
        bid_doc_id: str = "B",
        **_kwargs,
    ) -> JudgeReport:
        delegated_ids.extend(r.req_id for r in remaining_reqs)
        return JudgeReport(
            tender_doc_id=tender_doc_id,
            bid_doc_id=bid_doc_id,
            method="mock-llm",
            provider="mock",
            model="mock-v1",
            results=[
                CheckResult(
                    req_id=r.req_id,
                    verdict=Verdict.PASS,
                    reason="语义通过",
                    evidence=[Evidence(doc_id=bid_doc_id, page_no=1, quote="投标文件")],
                    method="mock-llm",
                )
                for r in remaining_reqs
            ],
            prompt_tokens=1200,
            completion_tokens=400,
            latency_s=2.0,
        )

    rep = judge_with_rules(
        reqs,
        d02_pages,
        fallback_runner=_fake_fallback,
        method_name="rule+long-context",
        bid_doc_id="D02",
    )
    # 16 条中 5 条纯规则条款已前置解决，仅 11 条送入下游模型
    assert len(delegated_ids) == 11
    assert set(delegated_ids).isdisjoint({"R01", "R02", "R03", "R05", "R06"})
    res_map = {r.req_id: r for r in rep.results}
    assert res_map["R02"].verdict == Verdict.FAIL
    assert res_map["R02"].method == "rule"
    assert len(rep.results) == 16
