"""HTML extraction: Crawl4AI normalization mapped to canonical blocks."""

import asyncio
from urllib.parse import urljoin

import httpx
import lxml.html as lhtml

from silvermine.blocks import Block, ImageBlock, Provenance, TableBlock, TextBlock
from silvermine.extraction.errors import ExtractionError
from silvermine.extraction.metadata import derive_table_metadata
from silvermine.util import content_hash, extension_for

_TEXT_TAGS = ("h1", "h2", "h3", "h4", "h5", "h6", "p", "li", "pre", "blockquote")
# Text inside inline elements joins the current text buffer instead of
# becoming its own block.
_INLINE_TAGS = (
    "a", "abbr", "b", "bdi", "bdo", "cite", "code", "del", "em", "font", "i",
    "ins", "kbd", "mark", "q", "s", "samp", "small", "span", "strike", "strong",
    "sub", "sup", "time", "tt", "u", "var", "wbr",
)
_HEADING_LEVELS = {"h1": 1, "h2": 2, "h3": 3, "h4": 4, "h5": 5, "h6": 6}


def extract_html(body_path, silver_dir, page_path: str, base_url: str) -> list[Block]:
    """Normalize stored rendered HTML with Crawl4AI (cleanup, Markdown
    generation, table extraction, media discovery), then map the normalized
    output into blocks in source order. Images excluded by media discovery
    produce no block; an image that cannot be persisted still yields an
    ImageBlock with asset_path None and a non-null error."""
    normalized = _normalize(body_path.read_text(encoding="utf-8"), base_url)
    if not (normalized.cleaned_html or "").strip():
        raise ExtractionError("crawl4ai normalization produced empty html")
    root = lhtml.document_fromstring(normalized.cleaned_html)
    body = root.find("body")
    mapper = _Mapper(
        page_path,
        base_url,
        silver_dir / "assets",
        _image_variants(normalized),
        {element: ordinal for ordinal, element in enumerate(root.iter("img"))},
    )
    blocks: list[Block] = []
    buffer: list[str] = []
    mapper.walk(body if body is not None else root, blocks, buffer, None)
    mapper.flush(buffer, blocks, None)
    return blocks


def _normalize(html: str, url: str):
    """Run Crawl4AI normalization on a stored HTML string: no browser, no
    network. Produces cleaned HTML, Markdown, tables, and media candidates."""
    from crawl4ai import AsyncWebCrawler, BrowserConfig, CrawlerRunConfig

    async def process():
        crawler = AsyncWebCrawler(config=BrowserConfig(verbose=False))
        return await crawler.aprocess_html(
            url=url,
            html=html,
            extracted_content=None,
            # Keep media discovery's icon/logo/hidden exclusion but drop its
            # default quality-score gate, which discards ordinary content
            # images without alt text or dimensions.
            config=CrawlerRunConfig(image_score_threshold=0),
            screenshot_data=None,
            pdf_data=None,
            verbose=False,
        )

    try:
        return asyncio.run(process())
    except Exception as e:
        raise ExtractionError(f"crawl4ai html normalization failed: {e}") from e


def _image_variants(normalized) -> dict[int, dict]:
    """First media-discovered variant per image, keyed by the image's
    document-order group id."""
    variants: dict[int, dict] = {}
    for image in normalized.media.get("images", []):
        variants.setdefault(image["group_id"], image)
    return variants


class _Mapper:
    """Maps Crawl4AI normalized HTML to blocks, preserving source order.

    Text blocks come from the cleaned HTML walk. Table cells come from
    Crawl4AI table extraction at the table's source position. Image blocks
    come from media-discovered candidates, matched to <img> elements by
    document order.
    """

    def __init__(self, page_path, base_url, assets_dir, variants, img_index) -> None:
        from crawl4ai.table_extraction import DefaultTableExtraction

        self._page_path = page_path
        self._base_url = base_url
        self._assets_dir = assets_dir
        self._variants = variants
        self._img_index = img_index
        self._tables = DefaultTableExtraction()

    def walk(self, node, blocks: list, buffer: list, heading: int | None) -> None:
        if node.text:
            buffer.append(node.text)
        for child in node:
            if not isinstance(child.tag, str):
                continue  # comment or processing instruction
            if child.tag == "table":
                self.flush(buffer, blocks, heading)
                self.append_table(blocks, child)
            elif child.tag == "img":
                if self._img_index[child] in self._variants:
                    self.flush(buffer, blocks, heading)
                    self.append_image(blocks, child)
                # An excluded image contributes nothing and leaves the buffer
                # intact so surrounding text stays one block.
            elif child.tag in _TEXT_TAGS and self._has_media(child):
                # Interleave text and assets in source order.
                self.flush(buffer, blocks, heading)
                inner: list[str] = []
                self.walk(child, blocks, inner, _HEADING_LEVELS.get(child.tag))
                self.flush(inner, blocks, _HEADING_LEVELS.get(child.tag))
            elif child.tag in _TEXT_TAGS:
                self.flush(buffer, blocks, heading)
                self.append_text(blocks, " ".join(child.text_content().split()), _HEADING_LEVELS.get(child.tag))
            elif child.tag in _INLINE_TAGS:
                self.walk(child, blocks, buffer, heading)
            else:
                # Block container (div, section, figure, ul, ...): its content
                # starts a new block scope.
                self.flush(buffer, blocks, heading)
                self.walk(child, blocks, buffer, heading)
                self.flush(buffer, blocks, heading)
            if child.tail:
                buffer.append(child.tail)

    def _has_media(self, element) -> bool:
        if element.find(".//table") is not None:
            return True
        return any(self._img_index[img] in self._variants for img in element.iter("img"))

    def flush(self, buffer: list, blocks: list, heading: int | None) -> None:
        text = " ".join("".join(buffer).split())
        buffer.clear()
        if text:
            self.append_text(blocks, text, heading)

    def append_text(self, blocks: list, text: str, heading: int | None) -> None:
        if not text:
            return
        blocks.append(TextBlock(f"b{len(blocks):04d}", text, heading, Provenance(ground_truth=self._page_path)))

    def append_table(self, blocks: list, element) -> None:
        try:
            data = self._tables.extract_table_data(element)
        except Exception as e:
            raise ExtractionError(f"crawl4ai table extraction failed: {e}") from e
        # extract_table_data consumes the first row into headers only when it
        # is an all-<th> row (or lives in <thead>); prepend headers only then,
        # so cells stay verbatim and synthetic "Column N" headers are dropped.
        first_row = element.xpath(".//tr[1]")
        header_consumed = bool(element.xpath(".//thead")) or (
            bool(first_row) and first_row[0].xpath("./th") and not first_row[0].xpath("./td")
        )
        cells = data["rows"]
        if header_consumed and data["headers"]:
            cells = [data["headers"]] + data["rows"]
        if not cells:
            return
        header_path = [data["caption"]] if data["caption"] else []
        units, periods = derive_table_metadata(cells, header_path)
        blocks.append(
            TableBlock(
                f"b{len(blocks):04d}",
                cells,
                Provenance(ground_truth=self._page_path),
                header_path=header_path,
                units=units,
                periods=periods,
            )
        )

    def append_image(self, blocks: list, element) -> None:
        variant = self._variants[self._img_index[element]]
        asset_path, error = _download(urljoin(self._base_url, variant["src"]), self._assets_dir)
        figure = next(element.iterancestors("figure"), None)
        figcaption = figure.find("figcaption") if figure is not None else None
        blocks.append(
            ImageBlock(
                block_id=f"b{len(blocks):04d}",
                provenance=Provenance(ground_truth=self._page_path),
                asset_path=asset_path,
                caption=" ".join(figcaption.text_content().split()) if figcaption is not None else None,
                alt_text=element.get("alt"),
                nearby_text=variant.get("desc"),
                error=error,
            )
        )


def _download(url: str, assets_dir) -> tuple[str | None, str | None]:
    if not url.startswith(("http://", "https://")):
        return None, "unsupported image source"
    # CDNs commonly reject default library User-Agents with 403.
    try:
        response = httpx.get(
            url,
            headers={
                "User-Agent": (
                    "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 "
                    "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
                )
            },
            timeout=30.0,
            follow_redirects=True,
        )
        response.raise_for_status()
    except httpx.HTTPError as e:
        return None, f"download failed: {e}"
    content_type = response.headers.get("content-type", "")
    if not content_type.startswith("image/"):
        return None, f"unsupported image content type: {content_type!r}"
    name = f"img-{content_hash(url)}.{extension_for(content_type, url)}"
    try:
        assets_dir.mkdir(parents=True, exist_ok=True)
        (assets_dir / name).write_bytes(response.content)
    except OSError as e:
        return None, f"asset persistence failed: {e}"
    return f"assets/{name}", None
