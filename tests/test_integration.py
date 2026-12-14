import base64
import json
import os
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import zlib

import pytest

from silvermine.blocks import ImageBlock, TableBlock, TextBlock
from silvermine.extraction.html import extract_html
from silvermine.extraction.pdf import extract_pdf
from silvermine.fetchers import Crawl4AIFetcher
from silvermine.fetchers.base import FetchResult, Fetcher
from silvermine.session import Session
from silvermine import pipeline, store

pytestmark = [
    pytest.mark.integration,
    pytest.mark.skipif(os.environ.get("SILVERMINE_INTEGRATION") != "1", reason="set SILVERMINE_INTEGRATION=1"),
]

PNG = base64.b64decode(
    "iVBORw0KGgoAAAANSUhEUgAAAEAAAABACAIAAAAlC+aJAAAAX0lEQVR4nO3PQQ0AIBDAMMC/50MEj4ZkVbDtWX87OuBVA1oDWgNaA1oDWgNaA1oDWgNaA1oDWgNaA1oDWgNaA1oDWgNaA1oDWgNaA1oDWgNaA1oDWgNaA1oDWgNaA9oFUoUBf3Xr7AgAAAAASUVORK5CYII="
)

HTML = b"""<!doctype html>
<html><body><div id="root"></div><script>
const root = document.getElementById('root');
const title = document.createElement('h1');
title.textContent = 'Rendered fixture title';
root.append(title);
const paragraph = document.createElement('p');
paragraph.textContent = 'Post-JavaScript paragraph.';
root.append(paragraph);
const table = document.createElement('table');
table.innerHTML = '<caption>Capacity (GW)</caption>'
    + '<tr><th>Year</th><th>Capacity</th></tr>'
    + '<tr><td>2026</td><td>120 GW</td></tr>';
root.append(table);
const image = document.createElement('img');
image.src = '/image.png';
image.alt = 'Fixture image';
root.append(image);
</script></body></html>"""


class Handler(BaseHTTPRequestHandler):
    html_hits = 0

    def do_GET(self) -> None:
        if self.path == "/html":
            Handler.html_hits += 1
            self._send(200, "text/html; charset=utf-8", HTML)
        elif self.path == "/image.png":
            self._send(200, "image/png", PNG)
        elif self.path == "/report.pdf":
            self._send(
                200,
                "application/pdf",
                pdf_fixture(),
                headers={"Content-Disposition": 'attachment; filename="fixture.pdf"'},
            )
        elif self.path == "/pdf-viewer":
            self._send(200, "application/pdf", pdf_fixture())
        elif self.path == "/unsupported":
            self._send(200, "application/json", b"{}")
        elif self.path == "/fail":
            self._send(500, "text/plain", b"failure")
        else:
            self.send_error(404)

    def _send(self, status: int, content_type: str, body: bytes, headers: dict | None = None) -> None:
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        for name, value in (headers or {}).items():
            self.send_header(name, value)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *_args) -> None:
        pass


@pytest.fixture()
def local_server():
    Handler.html_hits = 0
    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield f"http://127.0.0.1:{server.server_port}"
    finally:
        server.shutdown()
        server.server_close()
        thread.join()


def test_real_local_fetch_and_html_extraction(local_server, tmp_path):
    fetcher = Crawl4AIFetcher()
    try:
        result = fetcher.fetch(f"{local_server}/html", tmp_path / "doc")
    finally:
        fetcher.close()
    assert result.error is None
    assert (tmp_path / "doc.html").read_bytes().lower().startswith(b"<!doctype html>")
    assert Handler.html_hits == 1

    blocks = extract_html(tmp_path / "doc.html", tmp_path, "ground_truth/pages/doc.html", result.final_url)
    texts = [block.text for block in blocks if isinstance(block, TextBlock)]
    assert "Rendered fixture title" in texts
    assert "Post-JavaScript paragraph." in texts
    table = next(block for block in blocks if isinstance(block, TableBlock))
    assert table.cells == [["Year", "Capacity"], ["2026", "120 GW"]]
    assert table.units == "GW"
    assert table.periods == ["2026"]
    image = next(block for block in blocks if isinstance(block, ImageBlock))
    assert image.asset_path is not None
    assert (tmp_path / image.asset_path).read_bytes() == PNG


def test_real_pdf_viewer_response_is_downloaded(local_server, tmp_path):
    fetcher = Crawl4AIFetcher()
    try:
        result = fetcher.fetch(f"{local_server}/pdf-viewer", tmp_path / "doc")
    finally:
        fetcher.close()
    assert result.error is None
    assert result.content_type == "application/pdf"
    assert (tmp_path / "doc.pdf").read_bytes().startswith(b"%PDF-")


def test_real_docling_pdf_extraction(tmp_path):
    pdf = tmp_path / "fixture.pdf"
    pdf.write_bytes(pdf_fixture())
    blocks = extract_pdf(pdf, tmp_path, "ground_truth/pages/fixture.pdf")

    assert any("Silvermine PDF fixture" in block.text for block in blocks if isinstance(block, TextBlock))
    table = next(block for block in blocks if isinstance(block, TableBlock))
    assert table.units == "GW"
    assert table.periods == ["2026"]
    image = next(block for block in blocks if isinstance(block, ImageBlock))
    assert image.asset_path is not None


def test_real_pipeline_resume_and_manifest(local_server, tmp_path, monkeypatch):
    paths = ["/html", "/report.pdf", "/unsupported", "/fail"]
    urls = [f"{local_server}{path}" for path in paths]

    class FakeSerp:
        def fetch_page(self, phrase, page):
            return {"organic": [{"link": url} for url in urls]}

        def close(self):
            pass

    class ForcedFailure(Fetcher):
        name = "forced_local_failure"

        def fetch(self, url, body_path):
            return FetchResult(url, url, self.name, "now", None, None, None, "forced local failure")

    monkeypatch.setenv("BRIGHTDATA_CDP_URL", "wss://unused.example")
    monkeypatch.setenv("BRIGHTDATA_API_KEY", "unused")
    monkeypatch.setattr(pipeline, "SerpClient", lambda api_key, engine, locale, zone: FakeSerp())
    monkeypatch.setattr(pipeline, "Crawl4AIFetcher", lambda: ForcedFailure())
    monkeypatch.setattr(pipeline, "BrightDataScrapingBrowserFetcher", lambda cdp_url: Crawl4AIFetcher())

    original_append = store.append_jsonl
    interrupt = {"active": True, "appended": 0}

    def append_once(path, record):
        original_append(path, record)
        interrupt["appended"] += 1
        if interrupt["active"] and interrupt["appended"] == 1:
            raise RuntimeError("interrupt after first document")

    monkeypatch.setattr(store, "append_jsonl", append_once)

    run_file = tmp_path / "run.jsonc"
    run_file.write_text(json.dumps({"label": "Integration", "keywords": [{"phrase": "fixture", "url_limit": 4}]}))
    with pytest.raises(RuntimeError, match="interrupt after first document"):
        pipeline.run(run_file, tmp_path / "sessions")

    session_dir = next((tmp_path / "sessions").iterdir())
    partial = Session.resume(session_dir)
    assert len(partial.read_manifest()) == 1
    first_id = partial.read_manifest()[0]["document_id"]
    first_page = partial.root / "ground_truth" / "pages" / f"{first_id}.html"
    first_page_bytes = first_page.read_bytes()

    interrupt["active"] = False
    session = pipeline.resume(session_dir)
    manifest = session.read_manifest()
    assert [(entry["fetch_status"], entry["extraction_status"]) for entry in manifest] == [
        ("ok", "ok"),
        ("ok", "ok"),
        ("ok", "failed"),
        ("failed", "skipped"),
    ]
    assert len({entry["document_id"] for entry in manifest}) == 4
    assert first_page.read_bytes() == first_page_bytes

    html_entry = next(entry for entry in manifest if entry["canonical_url"] == urls[0])
    assert "Rendered fixture title" in (session.root / html_entry["silver_path"] / "content.md").read_text()
    pdf_entry = next(entry for entry in manifest if entry["canonical_url"] == urls[1])
    pdf_path = session.root / "ground_truth" / "pages" / f"{pdf_entry['document_id']}.pdf"
    assert pdf_path.read_bytes().startswith(b"%PDF-")


def pdf_fixture() -> bytes:
    image = zlib.compress(b"\xff\x00\x00")
    content = b"""BT /F1 16 Tf 72 720 Td (Silvermine PDF fixture) Tj ET
0.5 w
72 660 m 288 660 l S
72 630 m 288 630 l S
72 600 m 288 600 l S
72 660 m 72 600 l S
180 660 m 180 600 l S
288 660 m 288 600 l S
BT /F1 10 Tf 80 635 Td (Year) Tj ET
BT /F1 10 Tf 190 635 Td (Capacity) Tj ET
BT /F1 10 Tf 80 605 Td (2026) Tj ET
BT /F1 10 Tf 190 605 Td (120 GW) Tj ET
q 72 0 0 72 72 450 cm /Im1 Do Q"""
    objects = [
        b"<< /Type /Catalog /Pages 2 0 R >>",
        b"<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
        b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] "
        b"/Resources << /Font << /F1 5 0 R >> /XObject << /Im1 6 0 R >> >> /Contents 4 0 R >>",
        _stream(b"<< /Length " + str(len(content)).encode() + b" >>", content),
        b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>",
        _stream(
            b"<< /Type /XObject /Subtype /Image /Width 1 /Height 1 /ColorSpace /DeviceRGB "
            b"/BitsPerComponent 8 /Filter /FlateDecode /Length " + str(len(image)).encode() + b" >>",
            image,
        ),
    ]
    pdf = b"%PDF-1.4\n"
    offsets = []
    for number, body in enumerate(objects, 1):
        offsets.append(len(pdf))
        pdf += f"{number} 0 obj\n".encode() + body + b"\nendobj\n"
    xref = len(pdf)
    pdf += f"xref\n0 {len(objects) + 1}\n".encode()
    pdf += b"0000000000 65535 f \n"
    pdf += b"".join(f"{offset:010d} 00000 n \n".encode() for offset in offsets)
    pdf += f"trailer << /Size {len(objects) + 1} /Root 1 0 R >>\nstartxref\n{xref}\n%%EOF\n".encode()
    return pdf


def _stream(dictionary: bytes, body: bytes) -> bytes:
    return dictionary + b"\nstream\n" + body + b"\nendstream"
