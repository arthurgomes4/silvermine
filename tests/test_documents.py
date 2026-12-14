import json
from dataclasses import asdict
from pathlib import Path

import pytest

from silvermine import store
from silvermine.config import RunSpec, Search
from silvermine.documents import process_document
from silvermine.fetchers import FetchResult, Fetcher
from silvermine.naming import document_id
from silvermine.session import Session

HTML = "<html><body><h1>Title</h1><p>Body text.</p></body></html>"


class FakeFetcher(Fetcher):
    """Fails for urls in `failures`; otherwise stores `body` with content type."""

    def __init__(
        self,
        name: str,
        bodies: dict[str, tuple[str, str]],
        failures: set[str] = frozenset(),
        failure_error: str = "down",
    ):
        self.name = name
        self.bodies = bodies
        self.failures = set(failures)
        self.failure_error = failure_error
        self.attempts: list[str] = []

    def fetch(self, url: str, body_path: Path) -> FetchResult:
        self.attempts.append(url)
        if url in self.failures:
            return FetchResult(url, url, self.name, "t", None, None, None, self.failure_error)
        content_type, body = self.bodies[url]
        path = body_path.with_suffix(f".{content_type.split('/')[1]}")
        path.write_bytes(body.encode("utf-8"))
        return FetchResult(url, url, self.name, "t", 200, content_type, str(path), None)


@pytest.fixture
def session(tmp_path) -> Session:
    return Session.create(tmp_path, RunSpec(label="L", keywords=[], search=Search()))


def make_source(url="https://example.com/report", keyword_ids=None):
    from silvermine.session import Source

    doc_id = document_id(url)
    return Source(doc_id, url, keyword_ids or ["k1"], [{"keyword_id": "k1", "serp_page": 1, "position": 1}])


def test_success_writes_silver_bundle(session):
    source = make_source()
    entry = process_document(source, session, [FakeFetcher("t", {source.canonical_url: ("text/html", HTML)})])
    assert (entry.fetch_status, entry.extraction_status, entry.fetcher) == ("ok", "ok", "t")
    doc_dir = session.silver_path(source.document_id)
    blocks = [json.loads(line) for line in (doc_dir / "blocks.jsonl").read_text().splitlines()]
    assert [b["type"] for b in blocks] == ["text", "text"]
    assert blocks[0]["heading_level"] == 1
    assert "# Title" in (doc_dir / "content.md").read_text()
    doc = json.loads((doc_dir / "document.json").read_text())
    assert doc["extraction"] == {"status": "ok", "parser": "crawl4ai", "error": None}
    assert doc["ground_truth"]["page"] == f"ground_truth/pages/{source.document_id}.html"
    assert doc["discoveries"] == source.discoveries


def test_fallback_to_second_fetcher(session, capsys):
    source = make_source()
    failing = FakeFetcher("f1", {}, failures={source.canonical_url})
    ok = FakeFetcher("f2", {source.canonical_url: ("application/pdf", "%PDF-")})
    entry = process_document(source, session, [failing, ok])
    assert [f.attempts for f in (failing, ok)] == [[source.canonical_url], [source.canonical_url]]
    assert entry.fetcher == "f2"
    assert entry.extraction_status == "failed"  # pdf given to extractor without docling -> ExtractionError
    output = capsys.readouterr().out
    assert "Fetching with f1" in output
    assert "f1 failed after " in output
    assert ": down; trying f2" in output
    assert "Fetching with f2" in output
    assert "f2 succeeded in " in output
    assert "Extracting application/pdf" in output


def test_both_fetchers_fail(session):
    source = make_source()
    local = FakeFetcher("f1", {}, failures={source.canonical_url}, failure_error="local blocked")
    remote = FakeFetcher("f2", {}, failures={source.canonical_url}, failure_error="remote down")
    entry = process_document(source, session, [local, remote])
    assert entry.fetch_status == "failed"
    assert entry.extraction_status == "skipped"
    assert entry.fetcher == "f2"  # last attempted
    assert entry.error == "f1: local blocked | f2: remote down"
    doc_dir = session.silver_path(source.document_id)
    assert not (doc_dir / "blocks.jsonl").exists()
    assert not (doc_dir / "content.md").exists()
    doc = json.loads((doc_dir / "document.json").read_text())
    assert doc["ground_truth"]["page"] is None
    assert doc["fetch"]["error"] == "f1: local blocked | f2: remote down"
    assert doc["extraction"]["status"] == "skipped"


def test_unsupported_content_type_is_recorded(session):
    source = make_source()
    fetcher = FakeFetcher("t", {source.canonical_url: ("application/json", "{}")})
    entry = process_document(source, session, [fetcher])
    assert (entry.fetch_status, entry.extraction_status) == ("ok", "failed")
    assert "unsupported content type" in entry.error


def test_failed_extraction_removes_stale_silver_artifacts(session):
    source = make_source()
    doc_dir = session.silver_path(source.document_id)
    doc_dir.mkdir(parents=True)
    (doc_dir / "blocks.jsonl").write_text("{}\n")
    (doc_dir / "content.md").write_text("stale")
    (doc_dir / "assets").mkdir()
    (doc_dir / "assets" / "img-x.png").write_bytes(b"x")
    fetcher = FakeFetcher("t", {source.canonical_url: ("application/json", "{}")})
    entry = process_document(source, session, [fetcher])
    assert entry.extraction_status == "failed"
    assert not (doc_dir / "blocks.jsonl").exists()
    assert not (doc_dir / "content.md").exists()
    assert not (doc_dir / "assets").exists()
    assert (doc_dir / "document.json").is_file()


def test_resume_reuses_recorded_fetch(session, capsys):
    source = make_source()
    # First pass succeeds.
    process_document(source, session, [FakeFetcher("t", {source.canonical_url: ("text/html", HTML)})])
    capsys.readouterr()
    # Second pass would fail if it fetched again.
    entry = process_document(source, session, [FakeFetcher("again", {}, failures={source.canonical_url})])
    assert (entry.fetch_status, entry.extraction_status) == ("ok", "ok")
    doc = json.loads((session.silver_path(source.document_id) / "document.json").read_text())
    assert doc["fetch"]["fetcher"] == "t"  # original fetch metadata preserved
    output = capsys.readouterr().out
    assert f"Reusing stored fetch for {source.canonical_url}" in output
    assert "Fetching with again" not in output


def test_orphan_raw_page_is_hard_failure(session):
    source = make_source()
    (session.pages_dir / f"{source.document_id}.html").write_text("leftover")
    with pytest.raises(RuntimeError, match="without a successful fetch record"):
        process_document(source, session, [FakeFetcher("t", {source.canonical_url: ("text/html", HTML)})])


def test_cdp_endpoint_is_excluded_from_artifacts(session, capsys):
    source = make_source()
    endpoint = "wss://brd-cdp.example.secret:9222"
    failing = FakeFetcher(
        "brightdata_scraping_browser",
        {},
        failures={source.canonical_url},
        failure_error="cannot connect to <cdp-endpoint>",
    )
    entry = process_document(source, session, [failing])
    store.append_jsonl(session.manifest_jsonl, asdict(entry))
    document_text = (session.silver_path(source.document_id) / "document.json").read_text()
    manifest_text = session.manifest_jsonl.read_text()
    assert entry.fetcher == "brightdata_scraping_browser"
    assert endpoint not in document_text
    assert endpoint not in manifest_text
    assert "<cdp-endpoint>" in document_text
    assert "<cdp-endpoint>" in manifest_text
    assert endpoint not in capsys.readouterr().out
