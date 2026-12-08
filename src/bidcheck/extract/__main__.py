"""命令行抽取招标文件核验条款清单:
    uv run python -m bidcheck.extract path/to/tender.pdf
    uv run python -m bidcheck.extract path/to/tender.docx --provider zhipu --out data/labels/T01.json
"""

from __future__ import annotations

import argparse
from collections import Counter
from pathlib import Path

from bidcheck.extract.extractor import extract_from_file
from bidcheck.llm import PROVIDERS


def main() -> None:
    ap = argparse.ArgumentParser(description="从招标文件（PDF/DOCX）抽取结构化合规核验条款")
    ap.add_argument("input", type=Path, help="招标文件路径 (.pdf / .docx)")
    ap.add_argument("--doc-id", default=None, help="文档编号（默认取文件名去后缀，如 T01）")
    ap.add_argument("--provider", default=None, choices=PROVIDERS, help="模型后端（默认读 .env）")
    ap.add_argument(
        "--window-chars",
        type=int,
        default=16000,
        help="单次送入模型的最大窗口字符数（默认 16000，防密集否决表超输出上限）",
    )
    ap.add_argument(
        "--out",
        type=Path,
        default=None,
        help="输出 JSON 路径（默认不落盘仅打印摘要；指定路径则保存完整 ExtractionReport）",
    )
    args = ap.parse_args()

    print(f"📄 正在解析并抽取招标文件: {args.input}")
    report = extract_from_file(
        args.input,
        doc_id=args.doc_id,
        provider=args.provider,
        max_window_chars=args.window_chars,
    )

    dq_count = sum(1 for r in report.requirements if r.is_disqualifying)
    print(
        f"✅ 抽取完成 | 模型: {report.provider}/{report.model} | "
        f"页数: {report.total_pages}（{report.windows} 个窗口）"
    )
    print(
        f"📊 共 {len(report.requirements)} 条核验要求（其中废标/否决项 {dq_count} 条） | "
        f"Tokens: {report.prompt_tokens}+{report.completion_tokens} | 耗时: {report.latency_s:.2f}s"
    )
    if report.meta.project_name:
        print(f"📌 项目名称: {report.meta.project_name}")
    if report.meta.max_price:
        print(f"💰 最高限价: {report.meta.max_price}")

    if report.requirements:
        counts = Counter(r.category for r in report.requirements)
        summary = " · ".join(f"{cat}({cnt})" for cat, cnt in counts.most_common())
        print(f"🗂️  类别分布: {summary}\n")
        for r in report.requirements[:10]:
            tag = "[废标]" if r.is_disqualifying else "[一般]"
            snippet = r.text if len(r.text) <= 72 else r.text[:72] + "…"
            print(f"  {r.req_id} {tag} [{r.category}] (P{r.source_page}) {snippet}")
        if len(report.requirements) > 10:
            print(f"  … 其余 {len(report.requirements) - 10} 条省略")

    if args.out:
        args.out.parent.mkdir(parents=True, exist_ok=True)
        args.out.write_text(
            report.model_dump_json(indent=2),
            encoding="utf-8",
        )
        print(f"\n💾 已保存抽取结果至: {args.out}")


if __name__ == "__main__":
    main()
