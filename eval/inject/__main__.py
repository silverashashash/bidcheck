"""命令行生成合成招投标文件与缺陷注入评测套件:
    .venv/bin/python -m eval.inject
    .venv/bin/python -m eval.inject --out data/synthetic/sggk_v1
"""

from __future__ import annotations

import argparse
from pathlib import Path

from eval.inject.generator import generate_benchmark_suite


def main() -> None:
    ap = argparse.ArgumentParser(description="生成带已知缺陷真值的合成招投标文件评测集")
    ap.add_argument(
        "--out",
        type=Path,
        default=Path("data/synthetic/sggk_v1"),
        help="输出目录（默认 data/synthetic/sggk_v1）",
    )
    args = ap.parse_args()

    manifest = generate_benchmark_suite(args.out)
    print(f"✅ 合成评测集生成完毕: {args.out}")
    print(f"📄 合成招标文件: {manifest['tender_file']}（{manifest['requirement_count']} 条真值要求）")
    print(
        f"📦 合成投标变体: {manifest['case_count']} 份 | "
        f"总计核验评测点: {manifest['total_eval_points']} 个 | "
        f"已知注入缺陷: {manifest['total_positive_defects']} 处"
    )
    for c in manifest["cases"]:
        if c["defect_count"] == 0:
            print(f"   - {c['bid_file']} ({c['bid_pages']}页) [全合规对照组]")
        else:
            tags = ", ".join(f"{d['req_id']}:{d['defect_type']}@P{d['actual_pages_in_bid']}" for d in c["injected_defects"])
            print(f"   - {c['bid_file']} ({c['bid_pages']}页) -> {tags}")


if __name__ == "__main__":
    main()
