import sys
import types
from pathlib import Path

import pytest

from silvermine.blocks import ImageBlock, TableBlock, TextBlock
from silvermine.extraction import ExtractionError
from silvermine.extraction.pdf import extract_pdf


class FakeProv:
    def __init__(self, page_no):
        self.page_no = page_no


class FakeRef:
    def __init__(self, text):
        self._text = text

    def resolve(self, document):
        return types.SimpleNamespace(text=self._text)


class FakeCell:
    def __init__(self, text):
        self.text = text


class FakePilImage:
    def save(self, path):
        Path(path).write_bytes(b"png-bytes")


def install_docling(monkeypatch):
    """Install fake docling/docling_core modules mirroring the real API.
    Returns the fake item classes and the mutable `state` dict the fake
    converter reads from (keys: converted, error, format_options)."""
    docling = types.ModuleType("docling")
    dc_module = types.ModuleType("docling.document_converter")
    dm_module = types.ModuleType("docling.datamodel")
    dm_pipeline = types.ModuleType("docling.datamodel.pipeline_options")
    state = {"converted": None, "error": None, "format_options": None}

    class PdfPipelineOptions:
        def __init__(self):
            self.generate_picture_images = False

    class PdfFormatOption:
        def __init__(self, **kwargs):
            self.pipeline_options = kwargs.get("pipeline_options")

    class DocumentConverter:
        def __init__(self, format_options=None):
            state["format_options"] = format_options

        def convert(self, path):
            if state["error"] is not None:
                raise state["error"]
            return state["converted"]

    dm_pipeline.PdfPipelineOptions = PdfPipelineOptions
    dc_module.DocumentConverter = DocumentConverter
    dc_module.PdfFormatOption = PdfFormatOption
    docling.document_converter = dc_module
    docling.datamodel = dm_module
    dm_module.pipeline_options = dm_pipeline

    core = types.ModuleType("docling_core")
    core_types = types.ModuleType("docling_core.types")
    doc_module = types.ModuleType("docling_core.types.doc")

    class TextItem:
        def __init__(self):
            self.captions = []
            self.footnotes = []

    class TableItem:
        def __init__(self):
            self.captions = []
            self.footnotes = []

    class PictureItem:
        def __init__(self):
            self.captions = []
            self.footnotes = []

    doc_module.TextItem, doc_module.TableItem, doc_module.PictureItem = TextItem, TableItem, PictureItem
    for name, module in [
        ("docling", docling),
        ("docling.document_converter", dc_module),
        ("docling.datamodel", dm_module),
        ("docling.datamodel.pipeline_options", dm_pipeline),
        ("docling_core", core),
        ("docling_core.types", core_types),
        ("docling_core.types.doc", doc_module),
    ]:
        monkeypatch.setitem(sys.modules, name, module)
    return TextItem, TableItem, PictureItem, state


def make_document(items):
    return types.SimpleNamespace(document=types.SimpleNamespace(iterate_items=lambda: [(item, 0) for item in items]))


def test_pdf_blocks_and_figure_export(tmp_path, monkeypatch):
    TextItem, TableItem, PictureItem, state = install_docling(monkeypatch)

    text = TextItem()
    text.text = "Section text."
    text.label = "section-header"
    text.prov = [FakeProv(3)]

    table = TableItem()
    # Real Docling: TableItem.data IS the TableData holding the grid.
    table.data = types.SimpleNamespace(
        grid=[[FakeCell("Year"), FakeCell("Capacity")], [FakeCell("2026"), FakeCell("120 GW")]]
    )
    table.prov = [FakeProv(4)]
    table.captions = [FakeRef("Capacity (GW)")]
    table.footnotes = [FakeRef("Note A")]

    picture = PictureItem()
    picture.get_image = lambda document: FakePilImage()
    picture.self_ref = "#/pictures/0"
    picture.prov = [FakeProv(5)]
    picture.captions = [FakeRef("Figure 2. Installed capacity.")]

    state["converted"] = make_document([text, table, picture])
    blocks = extract_pdf(tmp_path / "doc.pdf", tmp_path, "gt")

    texts = [b for b in blocks if isinstance(b, TextBlock)]
    tables = [b for b in blocks if isinstance(b, TableBlock)]
    images = [b for b in blocks if isinstance(b, ImageBlock)]
    assert [(t.text, t.heading_level, t.provenance.page) for t in texts] == [("Section text.", 2, 3)]
    # Verbatim grid rows: header rows stay rows, nothing merged through pandas.
    assert tables[0].cells == [["Year", "Capacity"], ["2026", "120 GW"]]
    assert tables[0].header_path == ["Capacity (GW)"]
    assert tables[0].units == "GW"
    assert tables[0].periods == ["2026"]
    assert tables[0].footnotes == ["Note A"]
    assert images[0].asset_path.startswith("assets/img-") and images[0].error is None
    assert images[0].caption == "Figure 2. Installed capacity."
    assert (tmp_path / images[0].asset_path).read_bytes() == b"png-bytes"


def test_pdf_picture_generation_enabled(tmp_path, monkeypatch):
    TextItem, TableItem, PictureItem, state = install_docling(monkeypatch)
    state["converted"] = make_document([])
    extract_pdf(tmp_path / "doc.pdf", tmp_path, "gt")
    options = state["format_options"]["pdf"].pipeline_options
    assert options.generate_picture_images is True


def test_pdf_page_crop_fallback(tmp_path, monkeypatch):
    TextItem, TableItem, PictureItem, state = install_docling(monkeypatch)
    picture = PictureItem()
    picture.get_image = lambda document: FakePilImage()  # page-crop fallback
    picture.self_ref = "#/pictures/2"
    picture.prov = None
    state["converted"] = make_document([picture])

    (image,) = extract_pdf(tmp_path / "doc.pdf", tmp_path, "gt")
    assert image.asset_path is not None and image.error is None


def test_pdf_figure_without_raster(tmp_path, monkeypatch):
    TextItem, TableItem, PictureItem, state = install_docling(monkeypatch)
    picture = PictureItem()
    picture.get_image = lambda document: None
    picture.self_ref = "#/pictures/1"
    picture.prov = None
    state["converted"] = make_document([picture])

    (image,) = extract_pdf(tmp_path / "doc.pdf", tmp_path, "gt")
    assert image.asset_path is None and "no raster image" in image.error


def test_pdf_figure_export_failure(tmp_path, monkeypatch):
    TextItem, TableItem, PictureItem, state = install_docling(monkeypatch)

    def broken(document):
        raise RuntimeError("no renderer")

    picture = PictureItem()
    picture.get_image = broken
    picture.self_ref = "#/pictures/3"
    picture.prov = None
    state["converted"] = make_document([picture])

    (image,) = extract_pdf(tmp_path / "doc.pdf", tmp_path, "gt")
    assert image.asset_path is None and "figure export failed" in image.error


def test_pdf_conversion_failure_recorded(tmp_path, monkeypatch):
    TextItem, TableItem, PictureItem, state = install_docling(monkeypatch)
    state["error"] = RuntimeError("bad pdf")
    with pytest.raises(ExtractionError, match="bad pdf"):
        extract_pdf(tmp_path / "doc.pdf", tmp_path, "gt")


def test_pdf_iteration_failure_recorded(tmp_path, monkeypatch):
    TextItem, TableItem, PictureItem, state = install_docling(monkeypatch)

    def broken_iterate():
        raise RuntimeError("boom")

    state["converted"] = types.SimpleNamespace(document=types.SimpleNamespace(iterate_items=broken_iterate))
    with pytest.raises(ExtractionError, match="boom"):
        extract_pdf(tmp_path / "doc.pdf", tmp_path, "gt")


def test_pdf_table_access_failure_recorded(tmp_path, monkeypatch):
    TextItem, TableItem, PictureItem, state = install_docling(monkeypatch)
    table = TableItem()
    table.data = types.SimpleNamespace()  # no grid attribute
    table.prov = None
    state["converted"] = make_document([table])

    with pytest.raises(ExtractionError, match="table extraction failed"):
        extract_pdf(tmp_path / "doc.pdf", tmp_path, "gt")


def test_pdf_programming_errors_stay_loud(tmp_path, monkeypatch):
    TextItem, TableItem, PictureItem, state = install_docling(monkeypatch)
    text = TextItem()
    text.text = "ok"
    text.label = "section-header"
    text.prov = [FakeProv(1)]
    state["converted"] = make_document([text])
    # A bug in our own block construction must abort the session, not be
    # recorded as an extraction failure.
    original = TextBlock.__init__

    def broken_init(self, *args):
        raise TypeError("bug in block construction")

    monkeypatch.setattr(TextBlock, "__init__", broken_init)
    with pytest.raises(TypeError, match="bug in block construction"):
        extract_pdf(tmp_path / "doc.pdf", tmp_path, "gt")
