from pathlib import Path

import httpx
import pytest

from silvermine.blocks import ImageBlock, TableBlock, TextBlock
from silvermine.extraction import ExtractionError, extract
from silvermine.extraction.html import extract_html


def fake_image_response(url, timeout, follow_redirects, headers=None):
    return httpx.Response(
        200, headers={"content-type": "image/png"}, content=b"x", request=httpx.Request("GET", url)
    )


def test_extract_dispatches_and_reports_parser(tmp_path):
    body = tmp_path / "p.html"
    body.write_text("<p>hello</p>")
    blocks, parser = extract("text/html; charset=utf-8", body, tmp_path, "gt", "https://a.com")
    assert parser == "crawl4ai" and [b.text for b in blocks] == ["hello"]


def test_extract_rejects_unsupported(tmp_path):
    with pytest.raises(ExtractionError, match="application/json"):
        extract("application/json", tmp_path / "x", tmp_path, "gt", "https://a.com")


def test_html_order_tables_and_nested_dedup(tmp_path):
    body = tmp_path / "p.html"
    body.write_text(
        "<h1>Head</h1>"
        "<li>item with <p>nested paragraph</p></li>"
        "<table><tr><th>A</th></tr><tr><td>1</td></tr></table>"
        "<script>alert(1)</script>"
    )
    blocks = extract_html(body, tmp_path, "gt", "https://a.com")
    assert [b.text for b in blocks if isinstance(b, TextBlock)] == ["Head", "item with nested paragraph"]
    table = next(b for b in blocks if isinstance(b, TableBlock))
    assert table.cells == [["A"], ["1"]]


def test_html_image_without_source_is_not_a_candidate(tmp_path):
    body = tmp_path / "p.html"
    body.write_text('<img alt="x">')
    assert extract_html(body, tmp_path, "gt", "https://a.com") == []


def test_html_excluded_image_produces_no_block(tmp_path):
    body = tmp_path / "p.html"
    body.write_text('<img src="/site-logo.png"><p>text</p>')
    blocks = extract_html(body, tmp_path, "gt", "https://a.com")
    assert [type(b).__name__ for b in blocks] == ["TextBlock"]
    assert blocks[0].text == "text"


def test_html_persistence_failure(tmp_path, monkeypatch):
    body = tmp_path / "p.html"
    body.write_text('<img src="/ok.png">')

    def fake_get(url, timeout, follow_redirects, headers=None):
        return httpx.Response(
            200, headers={"content-type": "image/png"}, content=b"x", request=httpx.Request("GET", url)
        )

    def boom(self, data):
        raise OSError("disk full")

    monkeypatch.setattr(httpx, "get", fake_get)
    monkeypatch.setattr(Path, "write_bytes", boom)
    (image,) = extract_html(body, tmp_path, "gt", "https://a.com")
    assert image.asset_path is None and "asset persistence failed" in image.error


def test_html_loose_text_preserved(tmp_path):
    body = tmp_path / "p.html"
    body.write_text("<body>loose<div>division</div><p>paragraph</p></body>")
    blocks = extract_html(body, tmp_path, "gt", "https://a.com")
    assert [b.text for b in blocks if isinstance(b, TextBlock)] == ["loose", "division", "paragraph"]


def test_html_image_download_and_failure(tmp_path, monkeypatch):
    body = tmp_path / "p.html"
    body.write_text('<img src="/ok.png" alt="an ok image"><img src="/bad.png">')

    def fake_get(url, timeout, follow_redirects, headers=None):
        if url.endswith("ok.png"):
            return httpx.Response(
                200,
                headers={"content-type": "image/png"},
                content=b"png-bytes",
                request=httpx.Request("GET", url),
            )
        raise httpx.ConnectError("nope")

    monkeypatch.setattr(httpx, "get", fake_get)
    blocks = extract_html(body, tmp_path, "gt", "https://a.com/page")
    ok, bad = blocks
    assert ok.asset_path.startswith("assets/img-") and ok.asset_path.endswith(".png")
    assert (tmp_path / "assets" / Path(ok.asset_path).name).read_bytes() == b"png-bytes"
    assert ok.alt_text == "an ok image" and ok.error is None
    assert bad.asset_path is None and "download failed" in bad.error
    assert bad.provenance.ground_truth == "gt"


def test_html_inline_image_order_preserved(tmp_path, monkeypatch):
    body = tmp_path / "p.html"
    body.write_text('<p>before<img src="/ok.png">after</p>')
    monkeypatch.setattr(httpx, "get", fake_image_response)
    blocks = extract_html(body, tmp_path, "gt", "https://a.com")
    assert [(getattr(b, "text", None), type(b).__name__) for b in blocks] == [
        ("before", "TextBlock"),
        (None, "ImageBlock"),
        ("after", "TextBlock"),
    ]


def test_html_table_inside_blockquote(tmp_path):
    body = tmp_path / "p.html"
    body.write_text("<blockquote>before<table><tr><td>1</td></tr></table>after</blockquote>")
    blocks = extract_html(body, tmp_path, "gt", "https://a.com")
    assert [(b.text if isinstance(b, TextBlock) else b.cells, type(b).__name__) for b in blocks] == [
        ("before", "TextBlock"),
        ([["1"]], "TableBlock"),
        ("after", "TextBlock"),
    ]


def test_html_inline_markup_does_not_fragment(tmp_path):
    body = tmp_path / "p.html"
    body.write_text("<div>Hello <strong>world</strong>!</div><p>Next</p>")
    blocks = extract_html(body, tmp_path, "gt", "https://a.com")
    assert [b.text for b in blocks if isinstance(b, TextBlock)] == ["Hello world!", "Next"]


def test_html_image_caption_and_table_metadata(tmp_path, monkeypatch):
    body = tmp_path / "p.html"
    body.write_text(
        "<figure><img src=\"/c.png\" alt=\"alt text\"><figcaption>Fig 1</figcaption></figure>"
        "<table><caption>Capacity (GW)</caption><tr><th>Year</th><th>Capacity</th></tr>"
        "<tr><td>2026</td><td>120 GW</td></tr></table>"
    )
    monkeypatch.setattr(httpx, "get", fake_image_response)
    image, caption, table = extract_html(body, tmp_path, "gt", "https://a.com")
    assert isinstance(image, ImageBlock)
    assert image.caption == "Fig 1" and image.alt_text == "alt text"
    assert image.asset_path.startswith("assets/img-")
    assert caption.text == "Fig 1"
    assert isinstance(table, TableBlock)
    assert table.cells == [["Year", "Capacity"], ["2026", "120 GW"]]
    assert table.header_path == ["Capacity (GW)"]
    assert table.units == "GW"
    assert table.periods == ["2026"]
    assert table.footnotes == []


def test_html_headerless_table_rows_verbatim(tmp_path):
    body = tmp_path / "p.html"
    body.write_text("<table><tr><td>x</td></tr><tr><td>y</td></tr></table>")
    (table,) = extract_html(body, tmp_path, "gt", "https://a.com")
    assert isinstance(table, TableBlock)
    assert table.cells == [["x"], ["y"]]
