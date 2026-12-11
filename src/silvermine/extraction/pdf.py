"""PDF extraction via Docling: structure, tables, figures."""

from pathlib import Path

from silvermine.blocks import ImageBlock, Provenance, TableBlock, TextBlock
from silvermine.extraction.errors import ExtractionError
from silvermine.extraction.metadata import derive_table_metadata
from silvermine.util import content_hash

_HEADING_LEVELS = {"title": 1, "section-header": 2}


def extract_pdf(body_path: Path, silver_dir: Path, page_path: str) -> list:
    try:
        from docling.document_converter import DocumentConverter, PdfFormatOption
        from docling.datamodel.pipeline_options import PdfPipelineOptions
        from docling_core.types.doc import PictureItem, TableItem, TextItem
    except ImportError as e:
        raise ExtractionError(f"docling unavailable: {e}") from e
    options = PdfPipelineOptions()
    options.generate_picture_images = True
    converter = DocumentConverter(format_options={"pdf": PdfFormatOption(pipeline_options=options)})
    try:
        converted = converter.convert(str(body_path))
    except Exception as e:
        raise ExtractionError(f"docling conversion failed: {type(e).__name__}: {e}") from e
    return _build_blocks(converted.document, silver_dir / "assets", page_path)


def _build_blocks(document, assets_dir, page_path: str) -> list:
    from docling_core.types.doc import PictureItem, TableItem, TextItem

    try:
        items = list(document.iterate_items())
    except Exception as e:
        raise ExtractionError(f"docling iteration failed: {type(e).__name__}: {e}") from e

    blocks = []
    for index, (item, _level) in enumerate(items):
        block_id = f"b{index:04d}"
        page_no = item.prov[0].page_no if getattr(item, "prov", None) else None
        provenance = Provenance(ground_truth=page_path, page=page_no)
        if isinstance(item, TextItem):
            text = (item.text or "").strip()
            if text:
                blocks.append(TextBlock(block_id, text, _HEADING_LEVELS.get(_label(item)), provenance))
        elif isinstance(item, TableItem):
            try:
                cells = _table_cells(item)
            except Exception as e:
                raise ExtractionError(f"table extraction failed: {type(e).__name__}: {e}") from e
            header_path = _ref_texts(document, item.captions)
            units, periods = derive_table_metadata(cells, header_path)
            blocks.append(
                TableBlock(
                    block_id,
                    cells,
                    provenance,
                    header_path=header_path,
                    units=units,
                    periods=periods,
                    footnotes=_ref_texts(document, item.footnotes),
                )
            )
        elif isinstance(item, PictureItem):
            asset_path, error = _picture(document, item, assets_dir)
            captions = _ref_texts(document, item.captions)
            blocks.append(
                ImageBlock(block_id, provenance, asset_path=asset_path, caption=captions[0] if captions else None, error=error)
            )
    return blocks


def _ref_texts(document, refs) -> list[str]:
    """Resolve caption/footnote references to their text items."""
    texts = []
    for ref in refs or []:
        text = getattr(ref.resolve(document), "text", None)
        if text and text.strip():
            texts.append(text.strip())
    return texts


def _label(item) -> str:
    return getattr(item.label, "value", str(item.label)) if getattr(item, "label", None) else ""


def _table_cells(item) -> list[list[str]]:
    """Verbatim cell text from the Docling grid; headers stay rows like any other."""
    return [[(cell.text or "") for cell in row] for row in item.data.grid]


def _picture(document, item, assets_dir) -> tuple[str | None, str | None]:
    """Persist one figure; failures become block errors, never extraction failures."""
    try:
        image = item.get_image(document)
        if image is None:
            return None, "figure has no raster image"
        assets_dir.mkdir(parents=True, exist_ok=True)
        name = f"img-{content_hash(item.self_ref)}.png"
        image.save(str(assets_dir / name))
        return f"assets/{name}", None
    except Exception as e:
        return None, f"figure export failed: {e}"
