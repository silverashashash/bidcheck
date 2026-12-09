"""合成投标文件与已知缺陷注入子包。"""

from eval.inject.generator import (
    DEFECT_SPECS,
    DefectSpec,
    build_baseline_context,
    generate_benchmark_suite,
    render_bid_docx,
    render_tender_docx,
)

__all__ = [
    "DEFECT_SPECS",
    "DefectSpec",
    "build_baseline_context",
    "generate_benchmark_suite",
    "render_bid_docx",
    "render_tender_docx",
]
