"""命令行快速检查文档解析效果:
    uv run python -m bidcheck.parse path/to/file.pdf
"""

from __future__ import annotations

import argparse
from pathlib import Path

from bidcheck.parse.loader import parse_document


def main() -> None:
    ap = argparse.ArgumentParser(description="解析 PDF / DOCX 并查看分页与表格提取预览")
    ap.add_argument("input", type=Path, help="输入文件路径 (.pdf / .docx)")
    ap.add_argument("--preview-pages", type=int, default=2, help="预览前几页（默认 2）")
    args = ap.parse_args()

    pages = parse_document(args.input)
    total_chars = sum(len(pg.text) for pg in pages)
    non_empty = sum(1 for pg in pages if pg.text.strip())
    print(f"文件: {args.input.name}")
    print(f"总页数: {len(pages)}（非空页 {non_empty}） · 总字符数: {total_chars:,}")
    if non_empty == 0:
        print("⚠️ 所有页面提取文本为空，可能是扫描图片型 PDF（v1 不含 OCR）。")
        return

    for pg in pages[: args.preview_pages]:
        snippet = pg.text[:400] + ("…" if len(pg.text) > 400 else "")
        print(f"\n--- 第 {pg.page_no} 页 ({len(pg.text)} chars) ---\n{snippet}")


if __name__ == "__main__":
    main()
