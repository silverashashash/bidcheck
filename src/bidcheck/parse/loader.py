"""文档解析模块：将 PDF / Word (.docx) 统一解析为带页码与分册溯源的 Page 列表（含按需离线 OCR）。

核心能力：
1. Word 按正文真实阅读顺序交错提取段落、表格与大幅扫描附件贴图，
   对横向合并单元格去重、保留单元格内多行并列条款的换行标记（↵）。
2. PDF 使用 pymupdf 按页面坐标交错提取普通文本块与结构化表格，并具备两级按需离线 OCR：
   - 整页扫描件（如打印签字盖红章后整页扫描的《报价函.pdf》，原生文字稀疏）：自动渲染整页执行离线 OCR；
   - 图文混排页（如《商务文件.pdf》有电子小标题、下方粘贴营业执照/B证/合同扫描大图）：仅裁剪无文字覆盖的大幅内嵌图执行 OCR，不拖慢普通电子文字页。
3. 多分册联合归并（`merge_bid_volumes`）：支持将《报价函 PDF》+《商务文件 PDF》+《技术文件 PDF》按标准审标顺序合并为连续页空间，
   同时完整保留每个分册原件文件名与分册内物理页码（`source_file` + `file_page_no`）。
"""

from __future__ import annotations

import re
from collections.abc import Callable
from pathlib import Path

from bidcheck.parse.ocr import ocr_image_bytes
from bidcheck.schema import Page

SUPPORTED_SUFFIXES = (".pdf", ".docx")

_CLAUSE_END_CHARS = ("。", "；", ";", "！", "？", "：", ":")
_DOCX_BLIP_RID_RE = re.compile(r'r:embed="([^"]+)"')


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


def _rect_contains_center(
    outer: tuple[float, float, float, float], inner: tuple[float, float, float, float]
) -> bool:
    cx = (inner[0] + inner[2]) / 2.0
    cy = (inner[1] + inner[3]) / 2.0
    return outer[0] <= cx <= outer[2] and outer[1] <= cy <= outer[3]


def _rect_overlap_chars(
    target_bbox: tuple[float, float, float, float],
    text_blocks: list[tuple[tuple[float, float, float, float], str]],
) -> int:
    """计算一个图像区域内部已覆盖的原生文本字符数，用于排除背景底纹水印图。"""
    total = 0
    for tb, txt in text_blocks:
        if _rect_contains_center(target_bbox, tb):
            total += len(txt.strip())
    return total


def _ocr_pdf_page_if_needed(
    page,
    native_text: str,
    text_blocks: list[tuple[tuple[float, float, float, float], str]],
    *,
    ocr_mode: str = "auto",
    ocr_budget: list[int] | None = None,
) -> tuple[str, bool, bool]:
    """对纯图扫描页或嵌有大幅证照扫描图的 PDF 页面按需执行离线 OCR（带预算控制与 CAD 矢量过滤）。

    返回: `(page_text, ocr_used, skipped_due_to_budget)`
    """
    import pymupdf

    stripped = native_text.strip()
    if ocr_mode == "off":
        return stripped, False, False

    images = page.get_images(full=False)
    if not images:
        return stripped, False, False

    page_area = max(1.0, float(page.rect.width * page.rect.height))
    try:
        img_infos = page.get_image_info()
    except Exception:  # noqa: BLE001
        img_infos = []

    def _has_budget() -> bool:
        return ocr_budget is None or ocr_budget[0] > 0

    def _consume_budget() -> None:
        if ocr_budget is not None and ocr_budget[0] > 0:
            ocr_budget[0] -= 1

    # 情形 A：原生文字极少（< 40 字）且页面存在占比较大的栅格扫描图像（排除单纯矢量 CAD/页眉小图标）
    if len(stripped) < 40:
        has_large_raster = not img_infos
        for info in img_infos:
            bbox = info.get("bbox")
            if not bbox or len(bbox) != 4:
                continue
            w_pt = max(0.0, float(bbox[2]) - float(bbox[0]))
            h_pt = max(0.0, float(bbox[3]) - float(bbox[1]))
            if (w_pt * h_pt) / page_area >= 0.18:
                has_large_raster = True
                break
        if not has_large_raster:
            return stripped, False, False
        if not _has_budget():
            tip = "[扫描页：已达本次极速离线 OCR 上限，未继续识别此纯图页]"
            combined = f"{stripped}\n{tip}".strip() if stripped else tip
            return combined, False, True
        pix = page.get_pixmap(dpi=140, alpha=False)
        _consume_budget()
        ocr_txt = ocr_image_bytes(pix.tobytes("png")).strip()
        if ocr_txt:
            combined = f"{stripped}\n[扫描页OCR]\n{ocr_txt}".strip() if stripped else f"[扫描页OCR]\n{ocr_txt}"
            return combined, True, False
        return stripped, False, False

    # 情形 B：图文混排页（仅 auto 模式开启；电子正文 >= 450 字说明已是常规文字页，不再盲目 OCR 插图）
    if ocr_mode != "auto" or len(stripped) >= 450:
        return stripped, False, False

    seen_rects: list[tuple[int, int, int, int]] = []
    candidate_bboxes: list[tuple[float, float, float, float]] = []

    for info in img_infos:
        bbox = info.get("bbox")
        if not bbox or len(bbox) != 4:
            continue
        x0, y0, x1, y1 = (float(bbox[0]), float(bbox[1]), float(bbox[2]), float(bbox[3]))
        w_pt, h_pt = x1 - x0, y1 - y0
        px_w = int(info.get("width") or 0)
        px_h = int(info.get("height") or 0)
        if w_pt < 150 or h_pt < 100:
            continue
        if (w_pt * h_pt) / page_area < 0.14:
            continue
        if px_w < 240 or px_h < 160:
            continue
        rounded = (round(x0), round(y0), round(x1), round(y1))
        if rounded in seen_rects:
            continue
        # 若该图片框内部已存在大量原生文字，说明只是页面背景水印底图，跳过 OCR
        if _rect_overlap_chars((x0, y0, x1, y1), text_blocks) >= 25:
            continue
        seen_rects.append(rounded)
        candidate_bboxes.append((x0, y0, x1, y1))

    if not candidate_bboxes:
        return stripped, False, False

    if not _has_budget():
        return stripped, False, True

    candidate_bboxes.sort(key=lambda b: (b[1], b[0]))
    ocr_snippets: list[str] = []
    _consume_budget()
    for bbox in candidate_bboxes[:2]:
        clip_rect = pymupdf.Rect(*bbox) & page.rect
        if clip_rect.is_empty:
            continue
        pix = page.get_pixmap(clip=clip_rect, dpi=144, alpha=False)
        ocr_txt = ocr_image_bytes(pix.tobytes("png")).strip()
        if ocr_txt:
            ocr_snippets.append(f"[内嵌扫描图OCR]\n{ocr_txt}")

    if not ocr_snippets:
        return stripped, False, False

    merged = (stripped + "\n\n" + "\n\n".join(ocr_snippets)).strip()
    return merged, True, False


def parse_pdf(
    path: str | Path,
    *,
    doc_id: str | None = None,
    enable_ocr: bool = True,
    ocr_mode: str = "auto",
    max_ocr_pages: int | None = None,
    progress_cb: Callable[[int, int, int], None] | None = None,
) -> list[Page]:
    """逐页解析 PDF，按纵向阅读顺序合并正文块、表格与按需扫描件 OCR，页码从 1 开始。"""
    import pymupdf

    p = Path(path)
    did = doc_id or p.stem
    pages: list[Page] = []
    effective_mode = "off" if not enable_ocr else ocr_mode
    ocr_budget = [max_ocr_pages] if (max_ocr_pages is not None and max_ocr_pages >= 0) else None
    ocr_done_count = 0

    with pymupdf.open(p) as pdf:
        total_pages = len(pdf)
        for idx, page in enumerate(pdf, start=1):
            # 高密度矢量路径页（>600 条 CAD/流程图线段）跳过 find_tables 几何聚类，避免百页技术标耗时飙升
            drawings = page.get_drawings()
            found_tables = []
            if len(drawings) <= 600:
                tables = page.find_tables()
                found_tables = list(tables.tables) if tables else []

            raw_blocks = page.get_text("blocks")
            text_blocks: list[tuple[tuple[float, float, float, float], str]] = []
            for b in raw_blocks:
                if len(b) >= 7 and b[6] != 0:
                    continue
                bbox = (float(b[0]), float(b[1]), float(b[2]), float(b[3]))
                blk_text = str(b[4]).strip()
                if blk_text:
                    text_blocks.append((bbox, blk_text))

            if not found_tables:
                page_text = page.get_text("text").strip()
            else:
                items: list[tuple[float, float, str]] = []
                table_bboxes = [tuple(t.bbox) for t in found_tables]

                for bbox, blk_text in text_blocks:
                    if any(_rect_contains_center(tb, bbox) for tb in table_bboxes):
                        continue
                    items.append((bbox[1], bbox[0], blk_text))

                for t in found_tables:
                    rows = [[c or "" for c in row] for row in t.extract()]
                    tbl_text = _format_table_rows(rows, merge_soft_wraps=True)
                    if tbl_text:
                        items.append((float(t.bbox[1]), float(t.bbox[0]), f"[表格]\n{tbl_text}"))

                items.sort(key=lambda x: (round(x[0], 1), round(x[1], 1)))
                page_text = "\n\n".join(x[2] for x in items).strip()

            ocr_triggered = False
            if effective_mode != "off":
                page_text, ocr_triggered, _ = _ocr_pdf_page_if_needed(
                    page,
                    page_text,
                    text_blocks,
                    ocr_mode=effective_mode,
                    ocr_budget=ocr_budget,
                )
                if ocr_triggered:
                    ocr_done_count += 1

            if progress_cb and (idx == 1 or idx % 10 == 0 or idx == total_pages or ocr_triggered):
                progress_cb(idx, total_pages, ocr_done_count)

            pages.append(
                Page(
                    doc_id=did,
                    page_no=idx,
                    text=page_text,
                    source_file=p.name,
                    file_page_no=idx,
                    ocr_used=ocr_triggered,
                )
            )

    return pages


def _para_has_page_break(para) -> bool:
    """检查段落 XML 中是否包含显式分页符或 Word 缓存的渲染分页符。"""
    xml = para._element.xml
    return 'w:type="page"' in xml or "lastRenderedPageBreak" in xml


def _extract_docx_para_images_ocr(
    para,
    related_parts: dict,
    seen_rids: set[str],
    *,
    ocr_budget: list[int] | None = None,
) -> list[str]:
    """提取 Word 段落中内嵌的大幅扫描贴图（跳过 <25KB 小图标）并按预算执行离线 OCR。"""
    xml = para._element.xml
    if "blip" not in xml:
        return []
    snippets: list[str] = []
    for rid in _DOCX_BLIP_RID_RE.findall(xml):
        if rid in seen_rids:
            continue
        if ocr_budget is not None and ocr_budget[0] <= 0:
            break
        part = related_parts.get(rid)
        if part is None:
            continue
        ctype = str(getattr(part, "content_type", "") or "").lower()
        blob = getattr(part, "blob", b"") or b""
        # 过滤小于 25KB 的页眉小 Logo、签名图或装饰图标
        if not ctype.startswith("image/") or len(blob) < 25_000:
            continue
        seen_rids.add(rid)
        if ocr_budget is not None:
            ocr_budget[0] -= 1
        ocr_txt = ocr_image_bytes(blob).strip()
        if ocr_txt:
            snippets.append(f"[内嵌扫描图OCR]\n{ocr_txt}")
    return snippets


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
    enable_ocr: bool = True,
    max_ocr_pages: int | None = None,
) -> list[Page]:
    """按文档顺序解析 .docx（段落 + 表格 + 可选扫描贴图 OCR），按显式分页符或字符预算切分为逻辑页。"""
    from docx import Document
    from docx.table import Table
    from docx.text.paragraph import Paragraph

    p = Path(path)
    if p.suffix.lower() == ".doc":
        raise ValueError(f"暂不支持旧版二进制 .doc 文件（{p.name}），请先另存为 .docx 或 .pdf")

    did = doc_id or p.stem
    doc = Document(str(p))
    related_parts = getattr(doc.part, "related_parts", {}) or {}
    seen_rids: set[str] = set()
    ocr_budget = [max_ocr_pages] if (max_ocr_pages is not None and max_ocr_pages >= 0) else None

    pages: list[Page] = []
    buf: list[str] = []
    buf_chars = 0
    buf_ocr = False

    def flush() -> None:
        nonlocal buf, buf_chars, buf_ocr
        text = "\n".join(buf).strip()
        if text:
            pno = len(pages) + 1
            pages.append(
                Page(
                    doc_id=did,
                    page_no=pno,
                    text=text,
                    source_file=p.name,
                    file_page_no=pno,
                    ocr_used=buf_ocr,
                )
            )
        buf = []
        buf_chars = 0
        buf_ocr = False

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
            if enable_ocr and (ocr_budget is None or ocr_budget[0] > 0):
                ocr_snips = _extract_docx_para_images_ocr(
                    item, related_parts, seen_rids, ocr_budget=ocr_budget
                )
                for snip in ocr_snips:
                    if buf and buf_chars + len(snip) > target_page_chars:
                        flush()
                    buf.append(snip)
                    buf_chars += len(snip) + 1
                    buf_ocr = True
        elif isinstance(item, Table):
            tbl_txt = _extract_docx_table(item)
            if tbl_txt:
                if buf and buf_chars + len(tbl_txt) > target_page_chars:
                    flush()
                buf.append(tbl_txt)
                buf_chars += len(tbl_txt) + 1

    flush()
    if not pages:
        pages.append(
            Page(doc_id=did, page_no=1, text="", source_file=p.name, file_page_no=1, ocr_used=False)
        )
    return pages


def parse_document(
    path: str | Path,
    *,
    doc_id: str | None = None,
    docx_page_chars: int = 1800,
    enable_ocr: bool = True,
    ocr_mode: str = "auto",
    max_ocr_pages: int | None = None,
    progress_cb: Callable[[int, int, int], None] | None = None,
) -> list[Page]:
    """统一入口：根据后缀解析 .pdf 或 .docx，返回 Page 列表。"""
    p = Path(path)
    if not p.exists():
        raise FileNotFoundError(f"文件不存在: {p}")
    suffix = p.suffix.lower()
    if suffix == ".pdf":
        return parse_pdf(
            p,
            doc_id=doc_id,
            enable_ocr=enable_ocr,
            ocr_mode=ocr_mode,
            max_ocr_pages=max_ocr_pages,
            progress_cb=progress_cb,
        )
    if suffix in (".docx", ".doc"):
        return parse_docx(
            p,
            doc_id=doc_id,
            target_page_chars=docx_page_chars,
            enable_ocr=enable_ocr and ocr_mode != "off",
            max_ocr_pages=max_ocr_pages,
        )
    raise ValueError(f"不支持的文件类型: {suffix}（仅支持 {SUPPORTED_SUFFIXES}）")


def volume_sort_bucket(filename: str) -> int:
    """对多分册投标文件按行业习惯排序：报价/价格分册 -> 商务分册 -> 技术分册 -> 其他附件。"""
    name = filename.lower()
    if any(k in name for k in ("报价", "价格", "一览表", "投标函", "开标", "price", "quote")):
        return 0
    if any(k in name for k in ("商务", "资格", "资质", "commercial", "business")):
        return 1
    if any(k in name for k in ("技术", "施工", "方案", "tech")):
        return 2
    return 3


_volume_sort_bucket = volume_sort_bucket


def merge_bid_volumes(
    volumes: list[tuple[str, list[Page]]],
    *,
    doc_id: str = "B",
) -> tuple[list[Page], dict[str, str]]:
    """将单份或多份投标分册（如报价函 PDF + 商务 PDF + 技术 PDF）合并为统一页空间并返回页码溯源标签表。"""
    if not volumes:
        return [], {}

    if len(volumes) == 1:
        fname, pgs = volumes[0]
        out_single: list[Page] = []
        labels_single: dict[str, str] = {}
        for idx, pg in enumerate(pgs, start=1):
            orig_p = pg.file_page_no or pg.page_no
            out_single.append(
                pg.model_copy(
                    update={
                        "doc_id": doc_id,
                        "page_no": idx,
                        "source_file": fname,
                        "file_page_no": orig_p,
                    }
                )
            )
            ocr_tag = " · 含OCR" if pg.ocr_used else ""
            labels_single[f"{doc_id}-{idx}"] = f"{fname} · 第 {orig_p} 页{ocr_tag}"
        return out_single, labels_single

    # 多分册模式：按 报价 -> 商务 -> 技术 标准顺序稳定排列
    indexed = list(enumerate(volumes))
    indexed.sort(key=lambda item: (_volume_sort_bucket(item[1][0]), item[0]))

    merged_pages: list[Page] = []
    page_labels: dict[str, str] = {}
    global_pno = 0

    for _, (fname, pgs) in indexed:
        vol_total = len(pgs)
        for pg in pgs:
            global_pno += 1
            orig_p = pg.file_page_no or pg.page_no
            ocr_tag = " · 扫描OCR" if pg.ocr_used else ""
            vol_banner = f"【分册：{fname} · 原件第 {orig_p}/{vol_total} 页{ocr_tag}】"
            body = pg.text.strip()
            tagged_text = f"{vol_banner}\n{body}" if body else vol_banner
            merged_pages.append(
                Page(
                    doc_id=doc_id,
                    page_no=global_pno,
                    text=tagged_text,
                    source_file=fname,
                    file_page_no=orig_p,
                    ocr_used=pg.ocr_used,
                )
            )
            page_labels[f"{doc_id}-{global_pno}"] = (
                f"{fname} · 原件第 {orig_p} 页{ocr_tag}（总第 {global_pno} 页）"
            )

    return merged_pages, page_labels


def format_pages(pages: list[Page]) -> str:
    """将 Page 列表拼成带【第 N 页】标记的完整文本，供长上下文提取直接送入模型。"""
    return "\n\n".join(f"【第 {pg.page_no} 页】\n{pg.text}" for pg in pages)
