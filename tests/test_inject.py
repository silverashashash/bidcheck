"""合成招投标文件生成与缺陷注入器单元测试。"""

from __future__ import annotations

import json
from pathlib import Path

from bidcheck.gold import load_verified_requirements
from bidcheck.parse import parse_document
from eval.inject import DEFECT_SPECS, generate_benchmark_suite


def test_generate_benchmark_suite_and_manifest_integrity(tmp_path: Path) -> None:
    out_dir = tmp_path / "syn_suite"
    manifest = generate_benchmark_suite(out_dir)

    assert manifest["requirement_count"] == 16
    assert manifest["case_count"] == 1 + len(DEFECT_SPECS) + 1
    assert manifest["total_eval_points"] == manifest["case_count"] * 16
    assert manifest["total_positive_defects"] == len(DEFECT_SPECS) + 3

    # 验证生成的合成真值文件可被 gold.load_verified_requirements 无缝加载
    reqs = load_verified_requirements(out_dir / manifest["gold_file"])
    assert len(reqs) == 16

    # 验证基准文件与缺陷注入变体均存在且每一处注入缺陷都能在解析页码中精确定位
    tender_pages = parse_document(out_dir / manifest["tender_file"], doc_id="T")
    assert len(tender_pages) == 3

    saved_manifest = json.loads((out_dir / "manifest.json").read_text(encoding="utf-8"))
    for case in saved_manifest["cases"]:
        bid_path = out_dir / case["bid_file"]
        assert bid_path.is_file()
        assert case["bid_pages"] >= 10  # 确认包含隔离技术方案正文页，非2页玩具文档
        for d in case["injected_defects"]:
            assert d["actual_pages_in_bid"], f"注入缺陷未能在解析文本中定位: {d}"
            assert case["expected_verdicts"][d["req_id"]] == d["expected_verdict"]

    # 验证跨页隐蔽负偏离变体：第4页偏离表声称无偏离，第10页设备规格表实测 IP65
    hidden = next(c for c in saved_manifest["cases"] if c["case_id"] == "D08_hidden_star_neg")
    hidden_pages = parse_document(out_dir / hidden["bid_file"], doc_id="H")
    p4 = next(pg.text for pg in hidden_pages if pg.page_no == 4)
    p10 = next(pg.text for pg in hidden_pages if pg.page_no == 10)
    assert "无偏离" in p4
    assert "IP65" in p10 and "IP65" not in p4
