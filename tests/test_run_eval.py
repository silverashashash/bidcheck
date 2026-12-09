"""定量评测运行器（eval/run_eval.py）单元测试。"""

from __future__ import annotations

import json
from pathlib import Path

from bidcheck.llm import LLMResult
from bidcheck.schema import CheckResult, Evidence, JudgeReport, Page, Requirement, Verdict
from eval.inject import generate_benchmark_suite
from eval.run_eval import (
    METHOD_RUNNERS,
    classify_bad_case,
    is_evidence_grounded,
    run_benchmark,
)


class _DummyLLM:
    def __init__(self, provider: str) -> None:
        self.provider = provider
        self.model = f"mock-{provider}"

    def chat(self, messages, **_kwargs) -> LLMResult:
        payload = {
            "meta": {"project_name": "合成测试标"},
            "requirements": [
                {
                    "category": "报价限价",
                    "text": "最高投标限价为人民币 3,860,000.00 元（含税），投标总报价超过最高投标限价的，其投标将被否决。",
                    "is_disqualifying": True,
                    "source_page": 1,
                }
            ],
        }
        return LLMResult(
            text=json.dumps(payload, ensure_ascii=False),
            model=self.model,
            prompt_tokens=1000,
            completion_tokens=300,
            latency_s=0.5,
        )


def test_evidence_grounding_and_bad_case_classification() -> None:
    page_map = {
        1: "投标总报价：大写人民币叁佰柒拾贰万陆仟元整，小写 ¥3,726,000.00 元。",
        4: "技术响应及偏离表：外壳防护等级 完全响应（≥ IP66），无偏离。",
    }
    ok_res = CheckResult(
        req_id="R01",
        verdict=Verdict.PASS,
        reason="未超限价",
        evidence=[Evidence(doc_id="B", page_no=1, quote="小写 ¥3,726,000.00 元")],
    )
    wrong_page_res = CheckResult(
        req_id="R01",
        verdict=Verdict.PASS,
        reason="页码幻觉",
        evidence=[Evidence(doc_id="B", page_no=4, quote="小写 ¥3,726,000.00 元")],
    )
    assert is_evidence_grounded(ok_res, page_map) is True
    assert is_evidence_grounded(wrong_page_res, page_map) is False

    r16 = Requirement(
        req_id="R16",
        category="关键技术参数(★/▲)",
        text="★外壳防护等级 ≥ IP66",
        is_disqualifying=True,
        source_page=3,
    )
    bucket = classify_bad_case(
        req=r16,
        expected="不满足",
        predicted="满足",
        defect_meta={"defect_type": "假无偏离真负偏离"},
        page_hit=False,
    )
    assert "假无偏离" in bucket


def test_run_benchmark_end_to_end_with_mock_runner(tmp_path: Path) -> None:
    suite_dir = tmp_path / "sggk_v1"
    manifest = generate_benchmark_suite(suite_dir)
    expected_by_case = {c["case_id"]: c["expected_verdicts"] for c in manifest["cases"]}
    defects_by_case = {
        c["case_id"]: {d["req_id"]: d for d in c["injected_defects"]}
        for c in manifest["cases"]
    }

    call_counter = {"count": 0}

    def _mock_runner(
        requirements: list[Requirement],
        bid_pages: list[Page],
        llm,
        tender_doc_id: str,
        bid_doc_id: str,
    ) -> JudgeReport:
        call_counter["count"] += 1
        exp = expected_by_case[bid_doc_id]
        defects = defects_by_case[bid_doc_id]
        results: list[CheckResult] = []
        for r in requirements:
            # 故意制造 1 处漏检（D08 R16 判满足）和 1 处误报（B00_clean R02 判不满足）以验证指标计算
            if bid_doc_id == "D08_hidden_star_neg" and r.req_id == "R16":
                results.append(
                    CheckResult(
                        req_id=r.req_id,
                        verdict=Verdict.PASS,
                        reason="轻信偏离表无偏离",
                        evidence=[Evidence(doc_id=bid_doc_id, page_no=4, quote="无偏离")],
                        method="mock-judge",
                    )
                )
                continue
            if bid_doc_id == "B00_clean" and r.req_id == "R02":
                results.append(
                    CheckResult(
                        req_id=r.req_id,
                        verdict=Verdict.FAIL,
                        reason="模拟误报",
                        evidence=[Evidence(doc_id=bid_doc_id, page_no=1, quote="¥3,726,000.00")],
                        method="mock-judge",
                    )
                )
                continue

            verdict_str = exp[r.req_id]
            verdict = Verdict.FAIL if verdict_str == "不满足" else Verdict.PASS
            if r.req_id in defects:
                d = defects[r.req_id]
                pno = d["actual_pages_in_bid"][0]
                quote = d["expected_quote_hint"]
            else:
                pno = 1
                quote = bid_pages[0].text.splitlines()[0][:25]
            results.append(
                CheckResult(
                    req_id=r.req_id,
                    verdict=verdict,
                    reason="模拟核验",
                    evidence=[Evidence(doc_id=bid_doc_id, page_no=pno, quote=quote)],
                    method="mock-judge",
                )
            )
        return JudgeReport(
            tender_doc_id=tender_doc_id,
            bid_doc_id=bid_doc_id,
            method="mock-judge",
            provider=llm.provider,
            model=llm.model,
            results=results,
            prompt_tokens=2000,
            completion_tokens=500,
            latency_s=1.2,
        )

    METHOD_RUNNERS["mock-judge"] = _mock_runner
    try:
        runs_dir = tmp_path / "runs"
        reports_dir = tmp_path / "reports"
        summary = run_benchmark(
            suite_dir=suite_dir,
            providers=["deepseek"],
            methods=["mock-judge"],
            runs_dir=runs_dir,
            reports_dir=reports_dir,
            run_id="unit_test_run",
            eval_extract=True,
            llm_factory=_DummyLLM,
        )
        assert call_counter["count"] == 12
        assert len(summary["extraction_benchmarks"]) == 1
        assert summary["extraction_benchmarks"][0]["scores"]["hit"] == 1
        cb = summary["combinations"][0]
        assert cb["total_points"] == 192
        assert cb["confusion"]["tp"] == 12
        assert cb["confusion"]["fn_to_pass"] == 1
        assert cb["confusion"]["fp_to_fail"] == 1
        assert cb["metrics"]["defect_page_accuracy"] == 1.0
        assert cb["metrics"]["clean_bid_fp_count"] == 1
        assert "跨页偏离表「假无偏离」欺骗漏检" in cb["attribution_counts"]
        assert "合规项过度严苛误报（False Positive）" in cb["attribution_counts"]

        # 再次以相同 run_id 调用时应 100% 命中断点缓存，不重复触发模型调用
        summary_cached = run_benchmark(
            suite_dir=suite_dir,
            providers=["deepseek"],
            methods=["mock-judge"],
            runs_dir=runs_dir,
            reports_dir=reports_dir,
            run_id="unit_test_run",
            eval_extract=True,
            llm_factory=_DummyLLM,
        )
        assert call_counter["count"] == 12
        assert len(summary["extraction_benchmarks"]) == 1
        assert summary["extraction_benchmarks"][0]["scores"]["hit"] == 1
        assert summary_cached["combinations"][0]["metrics"] == cb["metrics"]

        md_report = (reports_dir / "eval_sggk_v1_latest.md").read_text(encoding="utf-8")
        assert "`192` 个核验点" in md_report
        assert "Bad Case 错误归因汇总" in md_report
        saved_json = json.loads(
            (reports_dir / "eval_sggk_v1_latest.json").read_text(encoding="utf-8")
        )
        assert saved_json["run_id"] == "unit_test_run"
    finally:
        METHOD_RUNNERS.pop("mock-judge", None)
