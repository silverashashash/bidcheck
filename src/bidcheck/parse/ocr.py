"""轻量离线按需 OCR 模块（支持 RapidOCR PP-OCRv4 主引擎 + Tesseract 兜底）。

工程设计要点：
1. 懒加载单例：仅在遇到真正缺失文字层或含大幅扫描贴图的页面时才初始化 ONNX 引擎，纯电子标书零启动开销。
2. 表格行坐标重组（Y 轴同行聚类 + X 轴从左到右排序）：
   扫描版《报价函.pdf》与《商务文件.pdf》证照表经 OCR 输出的是离散文本框坐标；
   若直接按换行拼接会打碎「字段名 — 字段值」同行关系，导致下游 `rules.py` 与检索切片失效。
   本模块按文本框纵向中心聚类同行并以 ` | ` 连接跨列文本，还原与原生表格一致的行结构。
"""

from __future__ import annotations

import logging
import shutil
import subprocess
import tempfile
from pathlib import Path

logger = logging.getLogger(__name__)
_RAPID_ENGINE = None
_RAPID_UNAVAILABLE = False


def _get_rapidocr_engine():
    global _RAPID_ENGINE, _RAPID_UNAVAILABLE
    if _RAPID_UNAVAILABLE:
        return None
    if _RAPID_ENGINE is not None:
        return _RAPID_ENGINE
    try:
        from rapidocr_onnxruntime import RapidOCR

        # 限制 ONNX intra/inter 线程数，避免默认抢占全部 CPU 核心导致电脑风扇狂转；
        # 标书扫描件均为正向排版，关闭 cls 方向分类器并限制检测长边显著降低 CPU 占用。
        _RAPID_ENGINE = RapidOCR(
            use_cls=False,
            intra_op_num_threads=2,
            inter_op_num_threads=1,
            det_intra_op_num_threads=2,
            det_inter_op_num_threads=1,
            rec_intra_op_num_threads=2,
            rec_inter_op_num_threads=1,
            max_side_len=1400,
        )
        return _RAPID_ENGINE
    except Exception:  # noqa: BLE001
        _RAPID_UNAVAILABLE = True
        return None


def _downscale_image_bytes(image_bytes: bytes, max_dim: int = 1600) -> bytes:
    """将超大分辨率相机拍照/高DPI贴图等比缩放至 max_dim 以内，避免 ONNX 文本检测内存与 CPU 暴涨。"""
    try:
        import io

        from PIL import Image

        with Image.open(io.BytesIO(image_bytes)) as img:
            if max(img.size) <= max_dim:
                return image_bytes
            resized = img.convert("RGB")
            resized.thumbnail((max_dim, max_dim))
            buf = io.BytesIO()
            resized.save(buf, format="PNG")
            return buf.getvalue()
    except Exception:  # noqa: BLE001
        return image_bytes


def _reconstruct_lines_from_boxes(ocr_items: list) -> str:
    """按文本框坐标将同行元素按 X 从左到右合并为 ` | ` 分隔行，还原扫描表格同行关系。"""
    parsed: list[tuple[float, float, float, float, str]] = []
    for item in ocr_items:
        if not isinstance(item, (list, tuple)) or len(item) < 2:
            continue
        box, raw_txt = item[0], str(item[1] or "").strip()
        score = float(item[2]) if len(item) >= 3 and item[2] is not None else 1.0
        if not raw_txt or score < 0.35:
            continue
        try:
            xs = [float(pt[0]) for pt in box]
            ys = [float(pt[1]) for pt in box]
        except (TypeError, ValueError, IndexError):
            parsed.append((0.0, 0.0, 20.0, 0.0, raw_txt))
            continue
        x0, x1 = min(xs), max(xs)
        y0, y1 = min(ys), max(ys)
        cy = (y0 + y1) / 2.0
        h = max(6.0, y1 - y0)
        parsed.append((cy, x0, h, x1, raw_txt))

    if not parsed:
        return ""

    parsed.sort(key=lambda t: (t[0], t[1]))
    rows: list[list[tuple[float, float, float, float, str]]] = []
    for elem in parsed:
        cy, _, h, _, _ = elem
        if not rows:
            rows.append([elem])
            continue
        prev_row = rows[-1]
        avg_cy = sum(x[0] for x in prev_row) / len(prev_row)
        avg_h = sum(x[2] for x in prev_row) / len(prev_row)
        if abs(cy - avg_cy) <= 0.6 * max(h, avg_h):
            prev_row.append(elem)
        else:
            rows.append([elem])

    lines_out: list[str] = []
    for row in rows:
        row.sort(key=lambda t: t[1])
        parts: list[str] = [row[0][4]]
        prev_x1 = row[0][3]
        avg_h = sum(x[2] for x in row) / len(row)
        for _, x0, _, x1, txt in row[1:]:
            gap = x0 - prev_x1
            # 间距超过约 1.2 个字高时视为跨表格列，用 ' | ' 连接；紧邻碎块直接拼接
            sep = " | " if gap > avg_h * 1.2 else " "
            parts.append(f"{sep}{txt}")
            prev_x1 = max(prev_x1, x1)
        lines_out.append("".join(parts).strip())

    return "\n".join(ln for ln in lines_out if ln)


def _fallback_tesseract_ocr(image_bytes: bytes) -> str:
    tess_bin = shutil.which("tesseract") or (
        "/opt/homebrew/bin/tesseract" if Path("/opt/homebrew/bin/tesseract").is_file() else None
    )
    if not tess_bin:
        return ""
    with tempfile.NamedTemporaryFile(suffix=".png", delete=True) as tmp:
        tmp.write(image_bytes)
        tmp.flush()
        proc = subprocess.run(
            [tess_bin, tmp.name, "stdout", "-l", "chi_sim+eng", "--psm", "6"],
            capture_output=True,
            text=True,
            check=False,
            timeout=30,
        )
        if proc.returncode == 0:
            lines = [" ".join(ln.split()) for ln in proc.stdout.splitlines()]
            return "\n".join(ln for ln in lines if ln)
    return ""


def ocr_image_bytes(image_bytes: bytes) -> str:
    """对单张 PNG/JPEG 字节流执行离线中文+英文 OCR，返回按阅读行重组后的文本。"""
    if not image_bytes:
        return ""
    bounded_bytes = _downscale_image_bytes(image_bytes)
    engine = _get_rapidocr_engine()
    if engine is not None:
        try:
            result, _ = engine(bounded_bytes)
            if result:
                return _reconstruct_lines_from_boxes(result)
            return ""
        except Exception as exc:  # noqa: BLE001
            logger.debug("RapidOCR failed on image, falling back to tesseract: %s", exc)
    return _fallback_tesseract_ocr(bounded_bytes)


def is_ocr_available() -> bool:
    """检查当前运行环境是否具备可用的离线 OCR 引擎。"""
    if _get_rapidocr_engine() is not None:
        return True
    return bool(
        shutil.which("tesseract") or Path("/opt/homebrew/bin/tesseract").is_file()
    )
