"""Extraction by content type: HTML and PDF to ordered blocks."""

from silvermine.blocks import Block
from silvermine.extraction.errors import ExtractionError
from silvermine.extraction.html import extract_html
from silvermine.extraction.pdf import extract_pdf

_HTML = ("text/html", "application/xhtml+xml")


def extract(content_type: str, body_path, silver_dir, page_path: str, base_url: str) -> tuple[list[Block], str]:
    """Dispatch on content type; raise ExtractionError for unsupported types.
    Returns the ordered blocks and the parser name for document.json."""
    media = (content_type or "").split(";", 1)[0].strip().lower()
    if media in _HTML:
        return extract_html(body_path, silver_dir, page_path, base_url), "crawl4ai"
    if media == "application/pdf":
        return extract_pdf(body_path, silver_dir, page_path), "docling"
    raise ExtractionError(f"unsupported content type: {content_type!r}")
