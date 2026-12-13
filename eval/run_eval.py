"""定量评测运行器（W3 核心）：批量评测抽取与合规核验指标，生成对比表与 Bad Case 归因报告。

评测维度（基于 data/synthetic/sggk_v1/ 12 份合成投标变体 × 16 条要求 = 192 个评测点）：
1. 缺陷检出能力：「不满足」召回率（Defect Recall）、精确率（Defect Precision）、F1
2. 合规稳定性：合规项误报率（FPR，把满足误判为不满足）、阴性对照 B00_clean 零误报通过率、无法判断率
3. 证据可信度：
   - 缺陷页码命中率（检出缺陷时，引用页码命中 manifest 中 actual_pages_in_bid 的比例）
   - 全局引文原真率（模型给出的 quote 确实出现在其声称的投标文件第 page_no 页中的比例，防页码幻觉）
4. 成本与效率：单份投标书平均核验耗时（s）、平均 Token 消耗与人民币估算成本
5. Bad Case 自动归因表：假无偏离欺骗漏检 / 数值日期大小写推理错 / 证明与主体漏检 / 合规误报 / 纯文本模态存疑 / 页码引用偏移

命令行用法:
    .venv/bin/python -m eval.run_eval --providers deepseek
    .venv/bin/python -m eval.run_eval --providers deepseek,zhipu --methods long-context
"""

from __future__ import annotations

import argparse
import json
import re
import time
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime
from pathlib import Path

from bidcheck.extract import extract_from_pages
from bidcheck.gold import load_verified_requirements, score_extraction_lists
from bidcheck.judge import SUPPORTED_METHODS, run_judge_method
from bidcheck.llm import LLM, USD_PRICED_PROVIDERS, estimate_cost_usd
from bidcheck.parse import parse_document
from bidcheck.schema import CheckResult, JudgeReport, Page, Requirement, Verdict

REPO_ROOT = Path(__file__).resolve().parents[1]
DEFAULT_SUITE_DIR = REPO_ROOT / "data" / "synthetic" / "sggk_v1"
DEFAULT_RUNS_DIR = REPO_ROOT / "eval" / "runs"
DEFAULT_REPORTS_DIR = REPO_ROOT / "reports"

_WS_PUNCT_RE = re.compile(r"[\s\u3000|↵，,。；;：:、（）()【】\[\]《》“”\"'‘’]+")

JudgeRunner = Callable[[list[Requirement], list[Page], LLM, str, str], JudgeReport]


def _make_method_runner(method_id: str) -> JudgeRunner:
    def _runner(
        requirements: list[Requirement],
        bid_pages: list[Page],
        llm: LLM,
        tender_doc_id: str,
        bid_doc_id: str,
    ) -> JudgeReport:
        return run_judge_method(
            method_id,
            requirements,
            bid_pages,
            llm=llm,
            tender_doc_id=tender_doc_id,
            bid_doc_id=bid_doc_id,
        )

    return _runner


METHOD_RUNNERS: dict[str, JudgeRunner] = {m: _make_method_runner(m) for m in SUPPORTED_METHODS}


def estimate_cost_cny(provider: str, prompt_tokens: int, completion_tokens: int) -> float | None:
    """按主流公开 API 单价估算人民币成本（元）。"""
    if provider in USD_PRICED_PROVIDERS:
        return None
    if provider == "ollama":
        return 0.0
    if provider == "zhipu":
        # glm-4-flash 免费，glm-4.5-air 按输入 1 元/M、输出 4 元/M 估算上限参考
        return round((prompt_tokens * 1.0 + completion_tokens * 4.0) / 1_000_000, 5)
    # DeepSeek V3 标准价：输入 2 元/M、输出 8 元/M
    return round((prompt_tokens * 2.0 + completion_tokens * 8.0) / 1_000_000, 5)


def _format_cost(cny: float | None, usd: float | None) -> str:
    if usd is not None:
        return f"${usd:.6f}"
    return f"¥{cny:.4f}" if cny is not None else "—"


def _norm_for_grounding(text: str) -> str:
    return _WS_PUNCT_RE.sub("", text).lower()


def is_evidence_grounded(result: CheckResult, page_map: dict[int, str]) -> bool:
    """检查核验结果中至少有一条证据的 quote 真实存在于其引用的 page_no 页面文本中。"""
    if not result.evidence:
        return False
    for ev in result.evidence:
        page_text = page_map.get(ev.page_no, "")
        if not page_text or not ev.quote.strip():
            continue
        norm_page = _norm_for_grounding(page_text)
        norm_quote = _norm_for_grounding(ev.quote)
        if not norm_quote:
            continue
        if norm_quote in norm_page:
            return True
        # 容忍长摘录跨单元格分隔或微小省略：取前 12 个有效字符或后 12 个有效字符做锚点核对
        if len(norm_quote) >= 16 and (norm_quote[:12] in norm_page or norm_quote[-12:] in norm_page):
            return True
    return False


def did_hit_defect_page(result: CheckResult, expected_pages: list[int]) -> bool:
    """检查检出缺陷的证据页码是否命中真值记录的缺陷所在页。"""
    if not expected_pages:
        return True
    cited = {ev.page_no for ev in result.evidence}
    return bool(cited & set(expected_pages))


def classify_bad_case(
    *,
    req: Requirement,
    expected: str,
    predicted: str,
    defect_meta: dict | None,
    page_hit: bool,
) -> str:
    """对预测不一致或引用页码失准的样本做自动归因分类。"""
    if expected == Verdict.FAIL.value and predicted == Verdict.FAIL.value and not page_hit:
        return "结论正确但引用页码偏移"

    if expected == Verdict.FAIL.value:
        dtype = (defect_meta or {}).get("defect_type", "")
        if predicted == Verdict.UNKNOWN.value:
            return "缺陷项保守判为无法判断（欠召回）"
        if dtype == "假无偏离真负偏离" or req.req_id == "R16":
            return "跨页偏离表「假无偏离」欺骗漏检"
        if dtype in ("数值越界", "大小写矛盾", "证照过期") or req.category in (
            "报价限价",
            "报价算术与大小写",
            "投标有效期",
            "工期与交货期",
            "质保与缺陷责任期",
        ):
            return "数值/日期/大小写比较推理漏检"
        return "主体资格/证明附件缺失漏检"

    # expected == "满足"
    if predicted == Verdict.FAIL.value:
        return "合规项过度严苛误报（False Positive）"
    if predicted == Verdict.UNKNOWN.value:
        if req.category in ("签章与授权委托", "投标保证金", "财务要求", "类似业绩"):
            return "纯文本签章/扫描原件边界存疑（满足→无法判断）"
        return "合规项信息漏读判为无法判断"
    return "其他偏差"


def score_combo_predictions(
    *,
    manifest: dict,
    requirements: list[Requirement],
    reports_by_case: dict[str, JudgeReport],
    bid_pages_by_case: dict[str, list[Page]],
    provider: str,
    method: str,
) -> dict:
    """对单个 (provider, method) 在整套 manifest 上的核验输出做全量指标与 Bad Case 统计。"""
    req_by_id = {r.req_id: r for r in requirements}

    tp = 0
    fn_to_pass = 0
    fn_to_unknown = 0
    tn = 0
    fp_to_fail = 0
    compliant_to_unknown = 0

    total_points = 0
    unknown_count = 0

    results_with_evidence = 0
    grounded_evidence_count = 0
    tp_page_hit_count = 0

    clean_case_total = 0
    clean_case_pass = 0
    clean_case_fp = 0

    total_prompt_tokens = 0
    total_completion_tokens = 0
    total_latency_s = 0.0
    model_name = ""

    bad_cases: list[dict] = []
    attribution_counts: dict[str, int] = {}

    for case in manifest["cases"]:
        cid = case["case_id"]
        report = reports_by_case[cid]
        model_name = report.model or model_name
        total_prompt_tokens += report.prompt_tokens
        total_completion_tokens += report.completion_tokens
        total_latency_s += report.latency_s

        res_by_id = {r.req_id: r for r in report.results}
        defect_by_req = {d["req_id"]: d for d in case.get("injected_defects", [])}
        pages = bid_pages_by_case[cid]
        page_map = {pg.page_no: pg.text for pg in pages}

        for req in requirements:
            rid = req.req_id
            expected = case["expected_verdicts"][rid]
            res = res_by_id.get(
                rid,
                CheckResult(
                    req_id=rid,
                    verdict=Verdict.UNKNOWN,
                    reason="缺失返回项",
                    evidence=[],
                    method=method,
                ),
            )
            pred = res.verdict.value
            total_points += 1
            if pred == Verdict.UNKNOWN.value:
                unknown_count += 1

            grounded = False
            if res.evidence:
                results_with_evidence += 1
                grounded = is_evidence_grounded(res, page_map)
                if grounded:
                    grounded_evidence_count += 1

            if cid == "B00_clean":
                clean_case_total += 1
                if pred == Verdict.PASS.value:
                    clean_case_pass += 1
                elif pred == Verdict.FAIL.value:
                    clean_case_fp += 1

            defect_meta = defect_by_req.get(rid)
            expected_pages = (defect_meta or {}).get("actual_pages_in_bid", [])

            if expected == Verdict.FAIL.value:
                if pred == Verdict.FAIL.value:
                    tp += 1
                    page_hit = did_hit_defect_page(res, expected_pages)
                    if page_hit:
                        tp_page_hit_count += 1
                    else:
                        bucket = classify_bad_case(
                            req=req,
                            expected=expected,
                            predicted=pred,
                            defect_meta=defect_meta,
                            page_hit=False,
                        )
                        attribution_counts[bucket] = attribution_counts.get(bucket, 0) + 1
                        bad_cases.append(
                            {
                                "case_id": cid,
                                "req_id": rid,
                                "category": req.category,
                                "expected": expected,
                                "predicted": pred,
                                "bucket": bucket,
                                "expected_pages": expected_pages,
                                "cited_pages": [ev.page_no for ev in res.evidence],
                                "reason": res.reason,
                            }
                        )
                elif pred == Verdict.PASS.value:
                    fn_to_pass += 1
                    bucket = classify_bad_case(
                        req=req,
                        expected=expected,
                        predicted=pred,
                        defect_meta=defect_meta,
                        page_hit=False,
                    )
                    attribution_counts[bucket] = attribution_counts.get(bucket, 0) + 1
                    bad_cases.append(
                        {
                            "case_id": cid,
                            "req_id": rid,
                            "category": req.category,
                            "expected": expected,
                            "predicted": pred,
                            "bucket": bucket,
                            "expected_pages": expected_pages,
                            "cited_pages": [ev.page_no for ev in res.evidence],
                            "reason": res.reason,
                        }
                    )
                else:
                    fn_to_unknown += 1
                    bucket = classify_bad_case(
                        req=req,
                        expected=expected,
                        predicted=pred,
                        defect_meta=defect_meta,
                        page_hit=False,
                    )
                    attribution_counts[bucket] = attribution_counts.get(bucket, 0) + 1
                    bad_cases.append(
                        {
                            "case_id": cid,
                            "req_id": rid,
                            "category": req.category,
                            "expected": expected,
                            "predicted": pred,
                            "bucket": bucket,
                            "expected_pages": expected_pages,
                            "cited_pages": [ev.page_no for ev in res.evidence],
                            "reason": res.reason,
                        }
                    )
            else:
                # expected == "满足"
                if pred == Verdict.PASS.value:
                    tn += 1
                elif pred == Verdict.FAIL.value:
                    fp_to_fail += 1
                    bucket = classify_bad_case(
                        req=req_by_id[rid],
                        expected=expected,
                        predicted=pred,
                        defect_meta=None,
                        page_hit=True,
                    )
                    attribution_counts[bucket] = attribution_counts.get(bucket, 0) + 1
                    bad_cases.append(
                        {
                            "case_id": cid,
                            "req_id": rid,
                            "category": req.category,
                            "expected": expected,
                            "predicted": pred,
                            "bucket": bucket,
                            "expected_pages": [],
                            "cited_pages": [ev.page_no for ev in res.evidence],
                            "reason": res.reason,
                        }
                    )
                else:
                    compliant_to_unknown += 1
                    bucket = classify_bad_case(
                        req=req_by_id[rid],
                        expected=expected,
                        predicted=pred,
                        defect_meta=None,
                        page_hit=True,
                    )
                    attribution_counts[bucket] = attribution_counts.get(bucket, 0) + 1
                    bad_cases.append(
                        {
                            "case_id": cid,
                            "req_id": rid,
                            "category": req.category,
                            "expected": expected,
                            "predicted": pred,
                            "bucket": bucket,
                            "expected_pages": [],
                            "cited_pages": [ev.page_no for ev in res.evidence],
                            "reason": res.reason,
                        }
                    )

    total_defects = tp + fn_to_pass + fn_to_unknown
    total_compliant = tn + fp_to_fail + compliant_to_unknown
    case_count = max(1, len(manifest["cases"]))

    defect_recall = tp / total_defects if total_defects else 0.0
    defect_precision = tp / (tp + fp_to_fail) if (tp + fp_to_fail) else 0.0
    defect_f1 = (
        2 * defect_precision * defect_recall / (defect_precision + defect_recall)
        if (defect_precision + defect_recall)
        else 0.0
    )
    fpr = fp_to_fail / total_compliant if total_compliant else 0.0
    unknown_rate = unknown_count / total_points if total_points else 0.0
    defect_page_acc = tp_page_hit_count / tp if tp else 0.0
    quote_grounding_acc = (
        grounded_evidence_count / results_with_evidence if results_with_evidence else 0.0
    )
    exact_accuracy = (tp + tn) / total_points if total_points else 0.0
    cost_cny = estimate_cost_cny(provider, total_prompt_tokens, total_completion_tokens)
    cost_usd = estimate_cost_usd(provider, model_name, total_prompt_tokens, total_completion_tokens)

    return {
        "provider": provider,
        "model": model_name,
        "method": method,
        "case_count": len(manifest["cases"]),
        "total_points": total_points,
        "total_defects": total_defects,
        "total_compliant": total_compliant,
        "confusion": {
            "tp": tp,
            "fn_to_pass": fn_to_pass,
            "fn_to_unknown": fn_to_unknown,
            "tn": tn,
            "fp_to_fail": fp_to_fail,
            "compliant_to_unknown": compliant_to_unknown,
        },
        "metrics": {
            "defect_recall": round(defect_recall, 4),
            "defect_precision": round(defect_precision, 4),
            "defect_f1": round(defect_f1, 4),
            "false_positive_rate": round(fpr, 4),
            "unknown_rate": round(unknown_rate, 4),
            "exact_accuracy": round(exact_accuracy, 4),
            "defect_page_accuracy": round(defect_page_acc, 4),
            "quote_grounding_rate": round(quote_grounding_acc, 4),
            "clean_bid_pass_rate": round(
                clean_case_pass / clean_case_total if clean_case_total else 0.0, 4
            ),
            "clean_bid_fp_count": clean_case_fp,
        },
        "usage": {
            "total_prompt_tokens": total_prompt_tokens,
            "total_completion_tokens": total_completion_tokens,
            "avg_tokens_per_bid": round(
                (total_prompt_tokens + total_completion_tokens) / case_count
            ),
            "total_latency_s": round(total_latency_s, 2),
            "avg_latency_per_bid_s": round(total_latency_s / case_count, 2),
            "total_cost_cny": round(cost_cny, 4) if cost_cny is not None else None,
            "avg_cost_per_bid_cny": round(cost_cny / case_count, 4) if cost_cny is not None else None,
            **({
                "total_cost_usd": round(cost_usd, 6) if cost_usd is not None else None,
                "avg_cost_per_bid_usd": round(cost_usd / case_count, 6)
                if cost_usd is not None else None,
            } if provider in USD_PRICED_PROVIDERS else {}),
        },
        "attribution_counts": dict(
            sorted(attribution_counts.items(), key=lambda kv: (-kv[1], kv[0]))
        ),
        "bad_cases": bad_cases,
    }


def render_markdown_report(summary: dict) -> str:
    """将评测汇总字典渲染为可放入仓库 reports/ 与面试复盘的 Markdown 报告。"""
    lines: list[str] = []
    lines.append(f"# bidcheck 定量评测报告（`{summary['suite_id']}`）")
    lines.append("")
    lines.append(
        f"- **生成时间**：`{summary['generated_at']}` | **运行批次**：`{summary['run_id']}`"
    )
    pages_list = [c.get("bid_pages", 10) for c in summary.get("case_pages_meta", [])]
    page_desc = (
        f"{pages_list[0]}"
        if pages_list and min(pages_list) == max(pages_list)
        else (f"{min(pages_list)}~{max(pages_list)}" if pages_list else "多")
    )
    lines.append(
        f"- **评测规模**：`{summary['case_count']}` 份 {page_desc} 页合成投标变体 × "
        f"`{summary['requirement_count']}` 条实质性要求 = **`{summary['total_eval_points']}` 个核验点** "
        f"（含 **`{summary['total_positive_defects']}` 个已知废标正样本** + `1` 份全合规阴性对照 `B00_clean`）"
    )
    lines.append("")

    extractions = summary.get("extraction_benchmarks") or []
    if extractions:
        lines.append("## 一、招标条款抽取基线（`T_syn_sggk.docx` 对齐真值）")
        lines.append("")
        lines.append("| Provider | 模型 | 抽取数 / 真值数 | 精确率 (P) | 召回率 (R) | F1 | 耗时 (s) | 估算成本 |")
        lines.append("|---|---|---:|---:|---:|---:|---:|---:|")
        for ex in extractions:
            sc = ex["scores"]
            cost = _format_cost(ex.get("cost_cny"), ex.get("cost_usd"))
            lines.append(
                f"| `{ex['provider']}` | `{ex['model']}` | {sc['pred_n']} / {sc['gold_n']} | "
                f"{sc['precision']*100:.1f}% | {sc['recall']*100:.1f}% | **{sc['f1']:.3f}** | "
                f"{ex['latency_s']:.2f}s | {cost} |"
            )
        lines.append("")

    lines.append(f"## 二、合规核验核心指标对比（{summary['total_eval_points']} 点端到端矩阵）")
    lines.append("")
    lines.append(
        "| 方案 | Provider / 模型 | 「不满足」召回率 | 「不满足」精确率 | 缺陷 F1 | 合规误报率 (FPR) | "
        "无法判断率 | 缺陷页码准确率 | 引文原真率 | 单份均耗 | 单份成本 |"
    )
    lines.append("|---|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|")
    for cb in summary["combinations"]:
        m = cb["metrics"]
        c = cb["confusion"]
        u = cb["usage"]
        cost = _format_cost(u.get("avg_cost_per_bid_cny"), u.get("avg_cost_per_bid_usd"))
        lines.append(
            f"| `{cb['method']}` | `{cb['provider']}` (`{cb['model']}`) | "
            f"**{m['defect_recall']*100:.1f}%** ({c['tp']}/{cb['total_defects']}) | "
            f"{m['defect_precision']*100:.1f}% | **{m['defect_f1']:.3f}** | "
            f"**{m['false_positive_rate']*100:.2f}%** ({c['fp_to_fail']}/{cb['total_compliant']}) | "
            f"{m['unknown_rate']*100:.1f}% | {m['defect_page_accuracy']*100:.1f}% | "
            f"{m['quote_grounding_rate']*100:.1f}% | {u['avg_latency_per_bid_s']:.2f}s | "
            f"{cost} |"
        )
    lines.append("")

    lines.append("## 三、混淆分布与阴性对照（`B00_clean`）稳定性")
    lines.append("")
    lines.append(
        "| 方案 × 模型 | TP (抓出废标) | FN→满足 (漏检) | FN→无法判断 | TN (合规通过) | "
        "FP→不满足 (误杀) | 合规→无法判断 | `B00_clean` 零误杀通过率 |"
    )
    lines.append("|---|---:|---:|---:|---:|---:|---:|---:|")
    for cb in summary["combinations"]:
        c = cb["confusion"]
        m = cb["metrics"]
        lines.append(
            f"| `{cb['method']}` × `{cb['provider']}` | {c['tp']} | {c['fn_to_pass']} | "
            f"{c['fn_to_unknown']} | {c['tn']} | {c['fp_to_fail']} | "
            f"{c['compliant_to_unknown']} | {m['clean_bid_pass_rate']*100:.1f}% (误报 {m['clean_bid_fp_count']} 条) |"
        )
    lines.append("")

    lines.append("## 四、Bad Case 错误归因汇总")
    lines.append("")
    for cb in summary["combinations"]:
        lines.append(f"### `{cb['method']}` × `{cb['provider']}` (`{cb['model']}`)")
        ac = cb["attribution_counts"]
        if not ac:
            lines.append(
                f"- **零偏差（{cb['total_points']}/{cb['total_points']} 结论与缺陷页码全部精确命中）**"
            )
            lines.append("")
            continue
        lines.append("")
        lines.append("| 错误归因类别 | 数量 | 占全部偏差比例 |")
        lines.append("|---|---:|---:|")
        total_bad = sum(ac.values())
        for bucket, cnt in ac.items():
            lines.append(f"| {bucket} | {cnt} | {cnt/total_bad*100:.1f}% |")
        lines.append("")
        lines.append("<details><summary>展开具体偏差明细（前 20 条）</summary>")
        lines.append("")
        lines.append("| Case | 条款 | 类别 | 真值 → 预测 | 归因 | 引用页码 (真值页) | 模型理由摘要 |")
        lines.append("|---|---|---|---|---|---|---|")
        for bc in cb["bad_cases"][:20]:
            reason_short = bc["reason"].replace("\n", " ").replace("|", "｜")[:70]
            exp_p = ",".join(map(str, bc["expected_pages"])) or "-"
            cit_p = ",".join(map(str, bc["cited_pages"])) or "无"
            lines.append(
                f"| `{bc['case_id']}` | `{bc['req_id']}` | {bc['category']} | "
                f"`{bc['expected']}` → `{bc['predicted']}` | {bc['bucket']} | "
                f"P{cit_p} (P{exp_p}) | {reason_short} |"
            )
        lines.append("")
        lines.append("</details>")
        lines.append("")

    return "\n".join(lines)


def run_benchmark(
    *,
    suite_dir: Path = DEFAULT_SUITE_DIR,
    providers: list[str],
    methods: list[str],
    runs_dir: Path = DEFAULT_RUNS_DIR,
    reports_dir: Path = DEFAULT_REPORTS_DIR,
    run_id: str | None = None,
    eval_extract: bool = True,
    case_limit: int | None = None,
    workers: int = 1,
    cached_only: bool = False,
    llm_factory: Callable[[str], LLM] = LLM,
) -> dict:
    """运行整套合成评测集，支持断点续跑缓存并写出 JSON + Markdown 报告。"""
    manifest_path = suite_dir / "manifest.json"
    if not manifest_path.is_file():
        raise FileNotFoundError(
            f"未找到评测清单 {manifest_path}，请先运行 `.venv/bin/python -m eval.inject`"
        )

    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    if case_limit is not None and case_limit > 0:
        manifest = dict(manifest)
        manifest["cases"] = manifest["cases"][:case_limit]
        manifest["case_count"] = len(manifest["cases"])
        manifest["total_eval_points"] = len(manifest["cases"]) * manifest["requirement_count"]
        manifest["total_positive_defects"] = sum(c["defect_count"] for c in manifest["cases"])

    gold_path = suite_dir / manifest["gold_file"]
    requirements = load_verified_requirements(gold_path)
    tender_pages = parse_document(suite_dir / manifest["tender_file"], doc_id="T")

    bid_pages_by_case: dict[str, list[Page]] = {}
    for case in manifest["cases"]:
        cid = case["case_id"]
        bid_pages_by_case[cid] = parse_document(suite_dir / case["bid_file"], doc_id=cid)

    rid = run_id or datetime.now().strftime("%Y%m%d_%H%M%S")
    run_cache_dir = runs_dir / rid
    run_cache_dir.mkdir(parents=True, exist_ok=True)

    extraction_benchmarks: list[dict] = []
    if eval_extract:
        for prov in providers:
            ex_cache = run_cache_dir / f"extract__{prov}.json"
            if ex_cache.is_file():
                extraction_benchmarks.append(json.loads(ex_cache.read_text(encoding="utf-8")))
                continue
            if cached_only:
                continue
            print(f"[抽取评测] provider={prov} 正在抽取 {manifest['tender_file']} ...", flush=True)
            client = llm_factory(prov)
            ex_rep = extract_from_pages(
                tender_pages, llm=client, source_file=manifest["tender_file"]
            )
            scores = score_extraction_lists(
                [r.text for r in requirements],
                [r.text for r in ex_rep.requirements],
            )
            ex_item = {
                "provider": prov,
                "model": ex_rep.model or client.model,
                "latency_s": ex_rep.latency_s,
                "prompt_tokens": ex_rep.prompt_tokens,
                "completion_tokens": ex_rep.completion_tokens,
                "cost_cny": estimate_cost_cny(prov, ex_rep.prompt_tokens, ex_rep.completion_tokens),
                "scores": {
                    "gold_n": scores["gold_n"],
                    "pred_n": scores["pred_n"],
                    "hit": scores["hit"],
                    "truncated": scores["truncated"],
                    "precision": scores["precision"],
                    "recall": scores["recall"],
                    "f1": scores["f1"],
                },
            }
            if prov in USD_PRICED_PROVIDERS:
                ex_item["cost_usd"] = estimate_cost_usd(
                    prov, ex_item["model"], ex_rep.prompt_tokens, ex_rep.completion_tokens
                )
            ex_cache.write_text(json.dumps(ex_item, ensure_ascii=False, indent=2), encoding="utf-8")
            extraction_benchmarks.append(ex_item)

    combinations: list[dict] = []
    for method in methods:
        if method not in METHOD_RUNNERS:
            raise ValueError(f"未知核验方案 {method!r}，当前支持: {list(METHOD_RUNNERS)}")
        runner = METHOD_RUNNERS[method]

        for prov in providers:
            reports_by_case: dict[str, JudgeReport] = {}
            total_cases = len(manifest["cases"])
            pending_cases: list[tuple[int, dict, Path]] = []

            for idx, case in enumerate(manifest["cases"], start=1):
                cid = case["case_id"]
                cache_file = run_cache_dir / f"judge__{method}__{prov}__{cid}.json"
                if cache_file.is_file():
                    rep = JudgeReport.model_validate_json(cache_file.read_text(encoding="utf-8"))
                    reports_by_case[cid] = rep
                    print(
                        f"  [{idx}/{total_cases}] 复用缓存 {method} × {prov} -> {cid}",
                        flush=True,
                    )
                else:
                    pending_cases.append((idx, case, cache_file))

            if cached_only and pending_cases:
                continue

            def _exec_one(
                item: tuple[int, dict, Path],
                *,
                _p: str = prov,
                _m: str = method,
                _r: JudgeRunner = runner,
                _tc: int = total_cases,
            ) -> tuple[str, JudgeReport]:
                idx, case, cache_file = item
                cid = case["case_id"]
                local_client = llm_factory(_p)
                t0 = time.perf_counter()
                print(
                    f"  [{idx}/{_tc}] 运行核验 {_m} × {_p} -> {cid} ...",
                    flush=True,
                )
                rep = _r(requirements, bid_pages_by_case[cid], local_client, "T", cid)
                cache_file.write_text(rep.model_dump_json(indent=2), encoding="utf-8")
                dt = time.perf_counter() - t0
                print(
                    f"      完成 {_m}×{_p}->{cid} ({dt:.2f}s, tokens={rep.prompt_tokens}+{rep.completion_tokens})",
                    flush=True,
                )
                return cid, rep

            if max(1, workers) == 1 or len(pending_cases) <= 1:
                for item in pending_cases:
                    cid, rep = _exec_one(item)
                    reports_by_case[cid] = rep
            else:
                with ThreadPoolExecutor(max_workers=max(1, workers)) as pool:
                    futs = [pool.submit(_exec_one, item) for item in pending_cases]
                    for fut in as_completed(futs):
                        cid, rep = fut.result()
                        reports_by_case[cid] = rep

            combo_summary = score_combo_predictions(
                manifest=manifest,
                requirements=requirements,
                reports_by_case=reports_by_case,
                bid_pages_by_case=bid_pages_by_case,
                provider=prov,
                method=method,
            )
            combinations.append(combo_summary)

    summary = {
        "suite_id": manifest["suite_id"],
        "run_id": rid,
        "generated_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        "requirement_count": len(requirements),
        "case_count": len(manifest["cases"]),
        "case_pages_meta": [
            {"case_id": c["case_id"], "bid_pages": c.get("bid_pages", 10)}
            for c in manifest["cases"]
        ],
        "total_eval_points": len(manifest["cases"]) * len(requirements),
        "total_positive_defects": manifest["total_positive_defects"],
        "extraction_benchmarks": extraction_benchmarks,
        "combinations": combinations,
    }

    reports_dir.mkdir(parents=True, exist_ok=True)
    md_text = render_markdown_report(summary)

    (run_cache_dir / "summary.json").write_text(
        json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    (run_cache_dir / "report.md").write_text(md_text, encoding="utf-8")

    latest_json = reports_dir / f"eval_{manifest['suite_id']}_latest.json"
    latest_md = reports_dir / f"eval_{manifest['suite_id']}_latest.md"
    latest_json.write_text(json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8")
    latest_md.write_text(md_text, encoding="utf-8")

    return summary


def main() -> None:
    parser = argparse.ArgumentParser(description="运行 bidcheck 合成缺陷评测集并输出定量报告")
    parser.add_argument(
        "--suite",
        type=Path,
        default=DEFAULT_SUITE_DIR,
        help="合成评测集目录（含 manifest.json）",
    )
    parser.add_argument(
        "--providers",
        type=str,
        default="deepseek",
        help="逗号分隔的模型提供商列表，如 deepseek,zhipu,openai,gemini",
    )
    parser.add_argument(
        "--methods",
        type=str,
        default="long-context",
        help="逗号分隔的核验方案列表，如 long-context",
    )
    parser.add_argument(
        "--run-id",
        type=str,
        default=None,
        help="指定运行 ID 以从断点缓存继续（默认使用当前时间戳）",
    )
    parser.add_argument(
        "--no-extract",
        action="store_true",
        help="跳过招标条款抽取评测，仅运行投标合规核验矩阵",
    )
    parser.add_argument(
        "--case-limit",
        type=int,
        default=None,
        help="仅运行前 N 份投标变体（快速冒烟调试用）",
    )
    parser.add_argument(
        "--workers",
        type=int,
        default=4,
        help="并发执行的投标样本线程数（默认 4）",
    )
    parser.add_argument(
        "--cached-only",
        action="store_true",
        help="仅汇总当前 run-id 目录中已完整落盘的 (方案×模型) 组合，不发起新网络请求",
    )
    args = parser.parse_args()

    providers = [p.strip() for p in args.providers.split(",") if p.strip()]
    methods = [m.strip() for m in args.methods.split(",") if m.strip()]

    summary = run_benchmark(
        suite_dir=args.suite,
        providers=providers,
        methods=methods,
        run_id=args.run_id,
        eval_extract=not args.no_extract,
        case_limit=args.case_limit,
        workers=args.workers,
        cached_only=args.cached_only,
    )
    print("\n=== 评测汇总完成 ===")
    for cb in summary["combinations"]:
        m = cb["metrics"]
        u = cb["usage"]
        cost = _format_cost(u.get("avg_cost_per_bid_cny"), u.get("avg_cost_per_bid_usd"))
        print(
            f"[{cb['method']} × {cb['provider']} ({cb['model']})]\n"
            f"  缺陷召回率: {m['defect_recall']*100:.1f}% | 缺陷精确率: {m['defect_precision']*100:.1f}% | "
            f"F1: {m['defect_f1']:.3f}\n"
            f"  合规误报率: {m['false_positive_rate']*100:.2f}% | 无法判断率: {m['unknown_rate']*100:.1f}%\n"
            f"  缺陷页码准确率: {m['defect_page_accuracy']*100:.1f}% | 引文原真率: {m['quote_grounding_rate']*100:.1f}%\n"
            f"  单份均耗: {u['avg_latency_per_bid_s']:.2f}s | 单份估算成本: {cost}"
        )


if __name__ == "__main__":
    main()
