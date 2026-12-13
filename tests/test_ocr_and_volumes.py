"""离线扫描件/贴图按需 OCR 与三分册 PDF（报价函 + 商务 + 技术）联合核验单元测试。"""

from __future__ import annotations

import json
from pathlib import Path

import pymupdf
from docx import Document

from bidcheck.judge.agent import build_bid_outline
from bidcheck.llm import LLMResult
from bidcheck.parse import is_ocr_available, merge_bid_volumes, parse_pdf, volume_sort_bucket
from bidcheck.server import (
    UploadedFile,
    handle_check_request,
    handle_extract_request,
    handle_health,
    handle_job_status,
    parse_multipart_form_multi,
)


class _StubLLM:
    provider = "deepseek"
    model = "stub-v3"

    def __init__(self, payloads: list[dict]) -> None:
        self._payloads = list(payloads)
        self._idx = 0

    def chat(self, messages: list[dict], **kwargs) -> LLMResult:
        payload = self._payloads[min(self._idx, len(self._payloads) - 1)]
        self._idx += 1
        return LLMResult(
            text=json.dumps(payload, ensure_ascii=False),
            model=self.model,
            prompt_tokens=500,
            completion_tokens=160,
            latency_s=0.2,
            finish_reason="stop",
        )


def _render_lines_to_png(lines: list[str], *, width: int = 520, height: int = 260) -> bytes:
    """用 PyMuPDF CJK 字体将文本渲染成纯光栅 PNG 图像（模拟盖章扫描件或证照贴图）。"""
    doc = pymupdf.open()
    page = doc.new_page(width=width, height=height)
    font = pymupdf.Font("cjk")
    tw = pymupdf.TextWriter(page.rect)
    y = 48
    for line in lines:
        tw.append((32, y), line, font=font, fontsize=15)
        y += 34
    tw.write_text(page)
    pix = page.get_pixmap(dpi=200, alpha=False)
    png_bytes = pix.tobytes("png")
    doc.close()
    return png_bytes


def _make_scanned_pdf_bytes(lines: list[str]) -> bytes:
    """生成零文字层的 100% 纯图片扫描版 PDF。"""
    png = _render_lines_to_png(lines, width=595, height=420)
    pdf = pymupdf.open()
    page = pdf.new_page(width=595, height=842)
    page.insert_image(pymupdf.Rect(20, 40, 575, 460), stream=png)
    out = pdf.tobytes()
    pdf.close()
    return out


def _make_text_pdf_bytes(pages_lines: list[list[str]]) -> bytes:
    """生成带原生电子文字层的常规 PDF。"""
    pdf = pymupdf.open()
    font = pymupdf.Font("cjk")
    for lines in pages_lines:
        page = pdf.new_page(width=595, height=842)
        tw = pymupdf.TextWriter(page.rect)
        y = 60
        for line in lines:
            tw.append((45, y), line, font=font, fontsize=12)
            y += 26
        tw.write_text(page)
    out = pdf.tobytes()
    pdf.close()
    return out


def test_scanned_pdf_full_page_ocr(tmp_path: Path) -> None:
    assert is_ocr_available() is True
    assert handle_health()["ocr_available"] is True

    scan_pdf = tmp_path / "报价函_扫描件.pdf"
    scan_pdf.write_bytes(
        _make_scanned_pdf_bytes(
            [
                "一、投标函及开标一览表",
                "投标总报价：人民币 3726000 元",
                "投标有效期：自投标截止之日起 60 日历天",
            ]
        )
    )

    pages = parse_pdf(scan_pdf, doc_id="B")
    assert len(pages) == 1
    assert pages[0].ocr_used is True
    assert "[扫描页OCR]" in pages[0].text
    assert "3726000" in pages[0].text
    assert "60" in pages[0].text


def test_hybrid_pdf_on_demand_ocr_skips_pure_electronic_pages(tmp_path: Path) -> None:
    pdf_path = tmp_path / "商务文件_混合贴图.pdf"
    font = pymupdf.Font("cjk")
    pdf = pymupdf.open()

    # 第 1 页：纯原生电子文字页（>40 字，无扫描大图），不应触发 OCR
    p1 = pdf.new_page(width=595, height=842)
    tw1 = pymupdf.TextWriter(p1.rect)
    tw1.append(
        (45, 65),
        "一、投标承诺书：我方完全响应招标文件的全部商务与合规要求，严格履行合同义务与安全生产责任。",
        font=font,
        fontsize=12,
    )
    tw1.write_text(p1)

    # 第 2 页：上方原生电子标题 + 下方粘贴一张大幅证书扫描 PNG（占页面 >20% 且图区无原生文字）
    p2 = pdf.new_page(width=595, height=842)
    tw2 = pymupdf.TextWriter(p2.rect)
    tw2.append(
        (45, 60),
        "二、项目经理安全生产考核合格证书（B证）原件彩色扫描件如下，供评标委员会审查核验：",
        font=font,
        fontsize=12,
    )
    tw2.write_text(p2)
    cert_png = _render_lines_to_png(
        [
            "安全生产考核合格证书 B证",
            "姓名：王建国",
            "有效期至：2026年08月15日",
        ],
        width=500,
        height=240,
    )
    p2.insert_image(pymupdf.Rect(45, 110, 545, 380), stream=cert_png)
    pdf.save(str(pdf_path))
    pdf.close()

    pages = parse_pdf(pdf_path, doc_id="B")
    assert len(pages) == 2
    assert pages[0].ocr_used is False
    assert pages[1].ocr_used is True
    assert "[内嵌扫描图OCR]" in pages[1].text
    assert "2026" in pages[1].text and "15" in pages[1].text


def test_multi_volume_bid_merge_and_end_to_end_check() -> None:
    # 故意以乱序（技术 -> 商务 -> 扫描版报价函）构造 multipart 上传请求
    tech_pdf = _make_text_pdf_bytes(
        [
            ["一、技术规格响应表", "室外防水箱体实测防护等级：IP65。"],
            ["十、施工组织设计（一）", "常规沟槽开挖与电缆敷设工艺流程说明。"],
            ["十、施工组织设计（二）", "雨季施工安全保障措施说明。"],
        ]
    )
    comm_pdf = _make_text_pdf_bytes(
        [
            ["一、法定代表人身份证明及资质文件", "电力工程施工总承包三级，有效期至 2028年12月31日。"],
        ]
    )
    quote_scan_pdf = _make_scanned_pdf_bytes(
        [
            "一、投标函",
            "我方承诺投标有效期为 60 日历天。",
        ]
    )
    tender_pdf = _make_text_pdf_bytes(
        [
            [
                "投标人须知前附表：",
                "1. 投标有效期不少于 90 日历天。",
                "2. ★ 灯具与箱体防护等级不低于 IP66。",
            ]
        ]
    )

    boundary = "----BidCheckMultiVolBoundary"
    parts: list[bytes] = []
    for field_name, val in [("provider", "deepseek"), ("method", "rag")]:
        parts.append(
            f'--{boundary}\r\nContent-Disposition: form-data; name="{field_name}"\r\n\r\n{val}\r\n'.encode()
        )
    file_entries = [
        ("tender", "招标文件.pdf", tender_pdf),
        ("bid", "3_技术文件.pdf", tech_pdf),
        ("bid", "2_商务文件.pdf", comm_pdf),
        ("bid", "1_报价函_扫描件.pdf", quote_scan_pdf),
    ]
    for fname_key, filename, raw in file_entries:
        header = (
            f"--{boundary}\r\n"
            f'Content-Disposition: form-data; name="{fname_key}"; filename="{filename}"\r\n'
            "Content-Type: application/pdf\r\n\r\n"
        ).encode()
        parts.append(header + raw + b"\r\n")
    parts.append(f"--{boundary}--\r\n".encode())
    body = b"".join(parts)

    fields, multi_files = parse_multipart_form_multi(
        f"multipart/form-data; boundary={boundary}", body
    )
    assert len(multi_files["bid"]) == 3

    stub = _StubLLM(
        [
            {
                "meta": {"project_name": "三分册联合测试项目"},
                "requirements": [
                    {
                        "category": "投标有效期",
                        "text": "投标有效期不少于 90 日历天。",
                        "is_disqualifying": True,
                        "source_page": 1,
                    },
                    {
                        "category": "★号实质性技术条款",
                        "text": "★ 灯具与箱体防护等级不低于 IP66。",
                        "is_disqualifying": True,
                        "source_page": 1,
                    },
                ],
            },
            {
                "results": [
                    {
                        "req_id": "R02",
                        "verdict": "不满足",
                        "reason": "技术文件实测防护等级为 IP65，低于 IP66",
                        "evidence": [{"page_no": 3, "quote": "室外防水箱体实测防护等级：IP65"}],
                    }
                ]
            },
        ]
    )

    single_files = {k: v[-1] for k, v in multi_files.items() if v}
    resp = handle_check_request(
        fields,
        single_files,
        bid_files=multi_files["bid"],
        llm=stub,
    )

    meta = resp["meta"]
    # 1. 自动按「报价 -> 商务 -> 技术」标准顺序排列合并（共 1 + 1 + 3 = 5 页）
    assert [v["name"] for v in meta["bid_volumes"]] == [
        "1_报价函_扫描件.pdf",
        "2_商务文件.pdf",
        "3_技术文件.pdf",
    ]
    assert meta["bid_pages"] == 5
    assert meta["ocr_pages"] == 1
    assert "已按标准顺序联合解析 3 份投标分册" in meta["notice"]
    assert "离线 OCR" in meta["notice"]

    # 2. 分册原件页码溯源映射准确
    assert resp["page_labels"]["B-1"] == "1_报价函_扫描件.pdf · 原件第 1 页 · 扫描OCR（总第 1 页）"
    assert resp["page_labels"]["B-2"] == "2_商务文件.pdf · 原件第 1 页（总第 2 页）"
    assert resp["page_labels"]["B-3"] == "3_技术文件.pdf · 原件第 1 页（总第 3 页）"

    # 3. 扫描版报价函上的有效期缺陷被确定性规则引擎直接命中，技术文件上的参数缺陷被 RAG 跨册命中
    by_id = {r["req_id"]: r for r in resp["results"]}
    assert by_id["R01"]["verdict"] == "不满足"
    assert by_id["R01"]["method"] == "rule"
    assert by_id["R01"]["evidence"][0]["page_no"] == 1
    assert by_id["R02"]["verdict"] == "不满足"
    assert by_id["R02"]["evidence"][0]["page_no"] == 3

    # 4. 验证 Agent 折叠目录在多分册模式下保留分册名前缀且同册折叠
    merged_pages, _ = merge_bid_volumes(
        [
            ("1_报价函_扫描件.pdf", parse_pdf(Path("/dev/null")) if False else []),
        ]
    )
    assert merged_pages == []
    # 直接用 resp["pages"] 还原 Page 对象校验 build_bid_outline
    from bidcheck.schema import Page

    restored_pages = [
        Page(
            doc_id="B",
            page_no=i,
            text=resp["pages"][f"B-{i}"],
            source_file=(
                "1_报价函_扫描件.pdf"
                if i == 1
                else "2_商务文件.pdf"
                if i == 2
                else "3_技术文件.pdf"
            ),
        )
        for i in range(1, 6)
    ]
    outline = build_bid_outline(restored_pages)
    assert "[1_报价函_扫描件.pdf]" in outline
    assert "[2_商务文件.pdf]" in outline
    assert "第 4~5 页（共 2 页）：[3_技术文件.pdf] 十、施工组织设计 等章节" in outline


def test_vector_cad_page_skips_ocr_and_tender_docx_skips_image_ocr(tmp_path: Path, monkeypatch) -> None:
    # 1. 纯矢量 CAD/框线页（有大量 drawings 但无 raster image）绝不能触发 OCR
    cad_pdf = tmp_path / "vector_cad.pdf"
    pdf = pymupdf.open()
    p = pdf.new_page(width=595, height=842)
    shape = p.new_shape()
    for i in range(40):
        shape.draw_line((40, 60 + i * 15), (520, 60 + i * 15))
    shape.finish(width=0.5)
    shape.commit()
    pdf.save(str(cad_pdf))
    pdf.close()

    pages = parse_pdf(cad_pdf, doc_id="B")
    assert len(pages) == 1
    assert pages[0].ocr_used is False

    # 2. 招标文件 .docx 内嵌大图默认跳过 OCR，避免 10MB+ 电子招标书内嵌插图拖慢 CPU
    png_path = tmp_path / "diagram.png"
    png_path.write_bytes(_render_lines_to_png(["装饰封面图或施工拓扑图"], width=600, height=300))
    # 确保测试图片 >= 25KB 或验证 _extract_docx_para_images_ocr 根本不被调用
    doc = Document()
    doc.add_paragraph("招标文件：投标有效期不少于 90 日历天。")
    doc.add_picture(str(png_path))
    tender_docx = tmp_path / "tender.docx"
    doc.save(str(tender_docx))

    called = {"n": 0}
    monkeypatch.setattr(
        "bidcheck.parse.loader._extract_docx_para_images_ocr",
        lambda *a, **kw: called.__setitem__("n", called["n"] + 1) or [],
    )
    stub = _StubLLM([{"meta": {}, "requirements": []}])
    resp = handle_extract_request(
        {"provider": "deepseek", "job_id": "job_test_1"},
        {"tender": UploadedFile("tender.docx", tender_docx.read_bytes())},
        llm=stub,
    )
    assert called["n"] == 0
    assert resp["meta"]["ocr_pages"] == 0
    assert "抽取" in handle_job_status("job_test_1")["stage"]


def test_bid_ocr_budget_caps_scans_and_surfaces_notice(monkeypatch) -> None:
    monkeypatch.setenv("BIDCHECK_MAX_OCR_PAGES", "1")
    tender_pdf = _make_text_pdf_bytes([["1. 投标有效期不少于 90 日历天。"]])

    # 构造 2 页纯图扫描 PDF，预算限制为 1 时第 1 页执行 OCR、第 2 页优雅跳过
    png1 = _render_lines_to_png(["投标函", "有效期 60 日历天"], width=595, height=420)
    png2 = _render_lines_to_png(["附件二：其余财务报表扫描页"], width=595, height=420)
    doc = pymupdf.open()
    for pg_png in (png1, png2):
        page = doc.new_page(width=595, height=842)
        page.insert_image(pymupdf.Rect(20, 40, 575, 460), stream=pg_png)
    bid_scan = doc.tobytes()
    doc.close()

    stub = _StubLLM(
        [
            {
                "meta": {},
                "requirements": [
                    {
                        "category": "投标有效期",
                        "text": "投标有效期不少于 90 日历天。",
                        "is_disqualifying": True,
                        "source_page": 1,
                    }
                ],
            }
        ]
    )
    resp = handle_check_request(
        {"provider": "deepseek", "method": "rag"},
        {
            "tender": UploadedFile("tender.pdf", tender_pdf),
            "bid": UploadedFile("2_商务文件_扫描.pdf", bid_scan),
        },
        llm=stub,
    )
    assert resp["meta"]["ocr_pages"] == 1
    assert resp["meta"]["ocr_skipped"] == 1
    assert "极速 OCR 上限" in resp["meta"]["notice"]
    assert "已达本次极速离线 OCR 上限" in resp["pages"]["B-2"]


def test_state_grid_price_volume_sorts_first() -> None:
    assert volume_sort_bucket("电网工程服务_包1_价格投标文件_xx.pdf") == 0
    assert volume_sort_bucket("电网工程服务_包1_商务投标文件_xx.pdf") == 1
    assert volume_sort_bucket("电网工程服务_包1_技术投标文件_xx.pdf") == 2
