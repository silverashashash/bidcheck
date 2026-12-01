"""文档解析子包。"""

from bidcheck.parse.loader import (
    SUPPORTED_SUFFIXES,
    format_pages,
    parse_document,
    parse_docx,
    parse_pdf,
)

__all__ = [
    "SUPPORTED_SUFFIXES",
    "format_pages",
    "parse_document",
    "parse_docx",
    "parse_pdf",
]
