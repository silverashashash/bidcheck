"""文档解析与 JSON 容错解析单元测试（使用临时合成文件，不依赖外部真实标书）。"""

from __future__ import annotations

from pathlib import Path

import pymupdf
import pytest
from docx import Document

from bidcheck.llm import parse_json_object
from bidcheck.parse import format_pages, parse_document, parse_docx, parse_pdf
from bidcheck.parse.loader import _clean_cell


def test_docx_preserves_reading_order_and_dedups_merged_cells(tmp_path: Path) -> None:
    doc = Document()
    doc.add_paragraph("第一章 招标公告")

    table = doc.add_table(rows=3, cols=2)
    # 第一行横向合并两个单元格，验证不会重复输出两次标题
    merged = table.cell(0, 0).merge(table.cell(0, 1))
    merged.text = "投标人须知前附表"
    table.cell(1, 0).text = "投标有效期"
    table.cell(1, 1).text = "90日历天"
    table.cell(2, 0).text = "补充否决情形"
    table.cell(2, 1).text = "未按要求提供保证金\n报价超过最高投标限价"

    doc.add_paragraph("第二章 评标办法")

    docx_path = tmp_path / "sample_tender.docx"
    doc.save(str(docx_path))

    pages = parse_docx(docx_path, doc_id="T01")
    assert len(pages) == 1
    text = pages[0].text

    # 1. 阅读顺序：表格必须位于第一章与第二章之间，不能被堆到文末
    pos_ch1 = text.index("第一章 招标公告")
    pos_tbl = text.index("[表格]")
    pos_ch2 = text.index("第二章 评标办法")
    assert pos_ch1 < pos_tbl < pos_ch2

    # 2. 合并单元格只出现一次
    assert text.count("投标人须知前附表") == 1

    # 3. 单元格内的换行并列情形被保留为 ↵ 标记
    assert "未按要求提供保证金 ↵ 报价超过最高投标限价" in text


def test_docx_explicit_page_break_and_char_budget(tmp_path: Path) -> None:
    doc = Document()
    doc.add_paragraph("第一页正文内容")
    doc.add_page_break()
    doc.add_paragraph("第二页第一段" * 20)
    doc.add_paragraph("第三页长段落" * 20)

    docx_path = tmp_path / "paged.docx"
    doc.save(str(docx_path))

    pages = parse_document(docx_path, doc_id="T02", docx_page_chars=180)
    assert [pg.page_no for pg in pages] == [1, 2, 3]
    assert "第一页正文内容" in pages[0].text
    assert "第二页第一段" in pages[1].text
    assert "第三页长段落" in pages[2].text

    marked = format_pages(pages)
    assert "【第 1 页】" in marked and "【第 3 页】" in marked


def test_pdf_multi_page_and_table_extraction(tmp_path: Path) -> None:
    pdf_path = tmp_path / "sample_bid.pdf"
    font = pymupdf.Font("cjk")

    pdf = pymupdf.open()
    p1 = pdf.new_page(width=595, height=842)
    tw1 = pymupdf.TextWriter(p1.rect)
    tw1.append((50, 70), "投标函：我方承诺投标有效期为 60 日历天。", font=font, fontsize=12)
    tw1.write_text(p1)

    p2 = pdf.new_page(width=595, height=842)
    tw2 = pymupdf.TextWriter(p2.rect)
    tw2.append((50, 60), "报价汇总如下：", font=font, fontsize=12)
    # 画一个 2x2 线框表格供 find_tables 识别
    x0, y0, col_w, row_h = 50, 100, 180, 32
    shape = p2.new_shape()
    for r in range(3):
        shape.draw_line((x0, y0 + r * row_h), (x0 + 2 * col_w, y0 + r * row_h))
    for c in range(3):
        shape.draw_line((x0 + c * col_w, y0), (x0 + c * col_w, y0 + 2 * row_h))
    shape.finish(color=(0, 0, 0), width=1)
    shape.commit()

    tw2.append((x0 + 10, y0 + 20), "项目", font=font, fontsize=11)
    tw2.append((x0 + col_w + 10, y0 + 20), "金额", font=font, fontsize=11)
    tw2.append((x0 + 10, y0 + row_h + 20), "投标总报价", font=font, fontsize=11)
    tw2.append((x0 + col_w + 10, y0 + row_h + 20), "3726000元", font=font, fontsize=11)
    tw2.write_text(p2)

    pdf.save(str(pdf_path))
    pdf.close()

    pages = parse_pdf(pdf_path, doc_id="B01")
    assert len(pages) == 2
    assert pages[0].page_no == 1 and "60 日历天" in pages[0].text
    assert pages[1].page_no == 2
    assert "报价汇总如下" in pages[1].text
    assert "投标总报价" in pages[1].text and "3726000元" in pages[1].text


def test_unsupported_suffix_raises(tmp_path: Path) -> None:
    bad = tmp_path / "legacy.doc"
    bad.write_bytes(b"fake binary doc")
    with pytest.raises(ValueError, match="暂不支持旧版二进制 .doc"):
        parse_document(bad)


def test_parse_json_object_defensive() -> None:
    fenced = '好的，输出如下：\n```json\n{"verdict": "不满足", "reason": "超限价"}\n```\n请查收'
    assert parse_json_object(fenced) == {"verdict": "不满足", "reason": "超限价"}

    # 验证输出在数组第二个元素中途截断时，能自动抢救前一个完整元素
    truncated = '{"meta": {}, "requirements": [{"text": "完整条款1"}, {"text": "被截断的一半'
    salvaged = parse_json_object(truncated)
    assert len(salvaged["requirements"]) == 1
    assert salvaged["requirements"][0]["text"] == "完整条款1"


def test_pdf_cell_soft_wrap_healing_preserves_clause_breaks() -> None:
    raw_pdf_cell = "内容不全或者关键\n字迹模糊无法辨认的。\n未提供加盖公章的\n报价明细表。"
    healed = _clean_cell(raw_pdf_cell, merge_soft_wraps=True)
    assert healed == "内容不全或者关键字迹模糊无法辨认的。 ↵ 未提供加盖公章的报价明细表。"
