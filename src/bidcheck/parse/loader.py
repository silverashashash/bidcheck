"""文档解析模块：将 PDF / Word (.docx) 统一解析为带页码的 Page 列表。

相比旧工程 bidding_common.py 的三点改进：
1. Word 按正文真实阅读顺序交错提取段落与表格（不再把所有表格堆到文末），
   并对横向合并单元格去重、保留单元格内多行并列条款的换行标记（↵）。
2. Word 识别显式分页符，并在超长无分页文档中按段落/表格边界切分为逻辑页，
   使下游 RAG / Agent / 前端证据面板能统一按 page_no 定位。
3. PDF 使用 pymupdf 按页面坐标交错提取普通文本块与结构化表格，避免表格列错位与重复提取。

命令行快速检查:
    uv run python -m bidcheck.parse path/to/file.pdf
    uv run python -m bidcheck.parse path/to/file.docx
"""

from __future__ import annotations

from pathlib import Path

from bidcheck.schema import Page

SUPPORTED_SUFFIXES = (".pdf", ".docx")


_CLAUSE_END_CHARS = ("。", "；", ";", "！", "？", "：", ":")


def _clean_cell(value: str | None, *, merge_soft_wraps: bool = False) -> str:
    """清理单元格文本：保留内部并列换行（' ↵ '），PDF 模式下自动缝合窄列排版折行。"""
    if not value:
        return ""
    lines = [" ".join(line.split()) for line in value.splitlines()]
    lines = [line for line in lines if line]
    if not lines:
        return ""
    if not merge_soft_wraps or len(lines) == 1:
        return " ↵ ".join(lines)

    merged: list[str] = [lines[0]]
    for nxt in lines[1:]:
        prev = merged[-1]
        # 若上一行以句号/分号等条款边界结尾，保留 ↵ 标记；否则属于 PDF 窄列排版折行，直接拼接
        if prev.endswith(_CLAUSE_END_CHARS):
            merged.append(nxt)
        else:
            sep = " " if (prev[-1].isascii() and nxt[0].isascii()) else ""
            merged[-1] = f"{prev}{sep}{nxt}"
    return " ↵ ".join(merged)


def _format_table_rows(rows: list[list[str]], *, merge_soft_wraps: bool = False) -> str:
    """将二维字符串表格格式化为竖线分隔文本，跳过全空行。"""
    out: list[str] = []
    for row in rows:
        cleaned = [_clean_cell(c, merge_soft_wraps=merge_soft_wraps) for c in row]
        if any(cleaned):
            out.append(" | ".join(cleaned))
    return "\n".join(out)


def _rect_contains_center(outer: tuple[float, float, float, float], inner: tuple[float, float, float, float]) -> bool:
    cx = (inner[0] + inner[2]) / 2.0
    cy = (inner[1] + inner[3]) / 2.0
    return outer[0] <= cx <= outer[2] and outer[1] <= cy <= outer[3]


def parse_pdf(path: str | Path, *, doc_id: str | None = None) -> list[Page]:
    """逐页解析 PDF，按纵向阅读顺序合并正文块与表格，页码从 1 开始。"""
    import pymupdf

    p = Path(path)
    did = doc_id or p.stem
    pages: list[Page] = []

    with pymupdf.open(p) as pdf:
        for idx, page in enumerate(pdf, start=1):
            tables = page.find_tables()
            found_tables = list(tables.tables) if tables else []

            if not found_tables:
                text = page.get_text("text").strip()
                pages.append(Page(doc_id=did, page_no=idx, text=text))
                continue

            items: list[tuple[float, float, str]] = []
            table_bboxes = [tuple(t.bbox) for t in found_tables]

            for b in page.get_text("blocks"):
                # b = (x0, y0, x1, y1, text, block_no, block_type)
                if len(b) >= 7 and b[6] != 0:
                    continue
                bbox = (float(b[0]), float(b[1]), float(b[2]), float(b[3]))
                if any(_rect_contains_center(tb, bbox) for tb in table_bboxes):
                    continue
                blk_text = str(b[4]).strip()
                if blk_text:
                    items.append((bbox[1], bbox[0], blk_text))

            for t in found_tables:
                rows = [[c or "" for c in row] for row in t.extract()]
                tbl_text = _format_table_rows(rows, merge_soft_wraps=True)
                if tbl_text:
                    items.append((float(t.bbox[1]), float(t.bbox[0]), f"[表格]\n{tbl_text}"))

            items.sort(key=lambda x: (round(x[0], 1), round(x[1], 1)))
            page_text = "\n\n".join(x[2] for x in items).strip()
            pages.append(Page(doc_id=did, page_no=idx, text=page_text))

    return pages


def _para_has_page_break(para) -> bool:
    """检查段落 XML 中是否包含显式分页符或 Word 缓存的渲染分页符。"""
    xml = para._element.xml
    return 'w:type="page"' in xml or "lastRenderedPageBreak" in xml


def _extract_docx_table(table) -> str:
    """提取 Word 表格，按底层 XML 单元格对象 (_tc) 对横向合并单元格去重。"""
    rows: list[list[str]] = []
    for row in table.rows:
        seen_tc: set[int] = set()
        cells: list[str] = []
        for cell in row.cells:
            tc_id = id(cell._tc)
            if tc_id in seen_tc:
                continue
            seen_tc.add(tc_id)
            cells.append(cell.text)
        rows.append(cells)
    formatted = _format_table_rows(rows)
    return f"[表格]\n{formatted}" if formatted else ""


def parse_docx(
    path: str | Path,
    *,
    doc_id: str | None = None,
    target_page_chars: int = 1800,
) -> list[Page]:
    """按文档顺序解析 .docx（段落 + 表格），按显式分页符或字符预算切分为逻辑页。"""
    from docx import Document
    from docx.table import Table
    from docx.text.paragraph import Paragraph

    p = Path(path)
    if p.suffix.lower() == ".doc":
        raise ValueError(f"暂不支持旧版二进制 .doc 文件（{p.name}），请先另存为 .docx 或 .pdf")

    did = doc_id or p.stem
    doc = Document(str(p))

    pages: list[Page] = []
    buf: list[str] = []
    buf_chars = 0

    def flush() -> None:
        nonlocal buf, buf_chars
        text = "\n".join(buf).strip()
        if text:
            pages.append(Page(doc_id=did, page_no=len(pages) + 1, text=text))
        buf = []
        buf_chars = 0

    for item in doc.iter_inner_content():
        if isinstance(item, Paragraph):
            has_break = _para_has_page_break(item)
            txt = item.text.strip()
            if has_break and buf:
                flush()
            if txt:
                if buf and buf_chars + len(txt) > target_page_chars:
                    flush()
                buf.append(txt)
                buf_chars += len(txt) + 1
        elif isinstance(item, Table):
            tbl_txt = _extract_docx_table(item)
            if tbl_txt:
                if buf and buf_chars + len(tbl_txt) > target_page_chars:
                    flush()
                buf.append(tbl_txt)
                buf_chars += len(tbl_txt) + 1

    flush()
    if not pages:
        pages.append(Page(doc_id=did, page_no=1, text=""))
    return pages


def parse_document(
    path: str | Path,
    *,
    doc_id: str | None = None,
    docx_page_chars: int = 1800,
) -> list[Page]:
    """统一入口：根据后缀解析 .pdf 或 .docx，返回 Page 列表。"""
    p = Path(path)
    if not p.exists():
        raise FileNotFoundError(f"文件不存在: {p}")
    suffix = p.suffix.lower()
    if suffix == ".pdf":
        return parse_pdf(p, doc_id=doc_id)
    if suffix in (".docx", ".doc"):
        return parse_docx(p, doc_id=doc_id, target_page_chars=docx_page_chars)
    raise ValueError(f"不支持的文件类型: {suffix}（仅支持 {SUPPORTED_SUFFIXES}）")


def format_pages(pages: list[Page]) -> str:
    """将 Page 列表拼成带【第 N 页】标记的完整文本，供长上下文提取直接送入模型。"""
    return "\n\n".join(f"【第 {pg.page_no} 页】\n{pg.text}" for pg in pages)
