import json

import pytest

from silvermine import pipeline
from silvermine.config import RunSpec, Search
from silvermine.fetchers.base import FetchResult
from silvermine.naming import document_id
from silvermine.session import Session, Source


class FakeFetcher:
    name = "t"

    def __init__(self):
        self.calls = []

    def fetch(self, url, body_path):
        self.calls.append(url)
        path = body_path.with_suffix(".html")
        path.write_bytes(b"<html><body><p>x</p></body></html>")
        return FetchResult(url, url, self.name, "t", 200, "text/html", str(path), None)


class FailingFetcher:
    name = "fail"

    def fetch(self, url, body_path):
        return FetchResult(url, url, self.name, "t", None, None, None, "down")


def write_sources(session: Session, sources: list[Source]) -> None:
    session.sources_jsonl.write_text(
        "".join(
            json.dumps(
                {
                    "document_id": s.document_id,
                    "canonical_url": s.canonical_url,
                    "keyword_ids": s.keyword_ids,
                    "discoveries": s.discoveries,
                }
            )
            + "\n"
            for s in sources
        ),
        encoding="utf-8",
    )


def make_source(url: str) -> Source:
    return Source(
        document_id(url),
        url,
        ["k1"],
        [{"keyword_id": "k1", "serp_page": 1, "position": 1}],
    )


def test_resume_processes_sources_in_order(tmp_path, monkeypatch, capsys):
    monkeypatch.setenv("BRIGHTDATA_CDP_URL", "wss://cdp.example")
    session = Session.create(tmp_path, RunSpec(label="L", keywords=[], search=Search()))
    sources = [make_source("https://a.com/1"), make_source("https://a.com/2")]
    write_sources(session, sources)

    fetcher = FakeFetcher()
    monkeypatch.setattr(pipeline, "Crawl4AIFetcher", lambda: fetcher)
    monkeypatch.setattr(pipeline, "BrightDataScrapingBrowserFetcher", lambda cdp_url: fetcher)
    pipeline.resume(session.root)
    manifest = session.read_manifest()
    assert [m["document_id"] for m in manifest] == [s.document_id for s in sources]
    assert all(m["fetch_status"] == "ok" and m["fetcher"] == "t" for m in manifest)
    output = capsys.readouterr().out
    assert "URL discovery already complete; using sources.jsonl" in output
    assert "[1/2] Processing https://a.com/1" in output
    assert "[2/2] Processing https://a.com/2" in output
    assert "Session complete: 2 extracted, 0 fetch failures, 0 extraction failures" in output

    # Already-processed documents are not fetched again.
    fetcher.calls.clear()
    pipeline.resume(session.root)
    assert fetcher.calls == []
    resume_output = capsys.readouterr().out
    assert "Processing documents: 2 queued, 2 already complete" in resume_output
    assert "[1/2] Skipping completed https://a.com/1" in resume_output
    assert "[2/2] Skipping completed https://a.com/2" in resume_output


def test_resume_requires_cdp_url(tmp_path, monkeypatch):
    monkeypatch.delenv("BRIGHTDATA_CDP_URL", raising=False)
    monkeypatch.delenv("BRIGHTDATA_API_KEY", raising=False)
    session = Session.create(tmp_path, RunSpec(label="L", keywords=[], search=Search()))
    write_sources(session, [make_source("https://a.com/1")])
    with pytest.raises(RuntimeError, match="BRIGHTDATA_CDP_URL"):
        pipeline.resume(session.root)


def test_execute_requires_api_key_for_discovery(tmp_path, monkeypatch):
    monkeypatch.setenv("BRIGHTDATA_CDP_URL", "wss://cdp.example")
    monkeypatch.delenv("BRIGHTDATA_API_KEY", raising=False)
    (tmp_path / "run.jsonc").write_text(json.dumps({"label": "L", "keywords": [{"phrase": "k", "url_limit": 1}]}))
    with pytest.raises(RuntimeError, match="BRIGHTDATA_API_KEY"):
        pipeline.run(tmp_path / "run.jsonc", tmp_path)


def test_resume_with_sources_does_not_require_api_key(tmp_path, monkeypatch):
    monkeypatch.setenv("BRIGHTDATA_CDP_URL", "wss://cdp.example")
    monkeypatch.delenv("BRIGHTDATA_API_KEY", raising=False)
    run = RunSpec(label="L", keywords=[], search=Search())
    session = Session.create(tmp_path, run)
    write_sources(session, [make_source("https://a.com/1")])
    monkeypatch.setattr(pipeline, "Crawl4AIFetcher", lambda: FakeFetcher())
    monkeypatch.setattr(pipeline, "BrightDataScrapingBrowserFetcher", lambda cdp_url: FakeFetcher())
    pipeline.resume(session.root)
    assert len(session.read_manifest()) == 1


def test_resume_logs_fetch_failure(tmp_path, monkeypatch, capsys):
    monkeypatch.setenv("BRIGHTDATA_CDP_URL", "wss://cdp.example")
    session = Session.create(tmp_path, RunSpec(label="L", keywords=[], search=Search()))
    write_sources(session, [make_source("https://a.com/1")])

    fetcher = FailingFetcher()
    monkeypatch.setattr(pipeline, "Crawl4AIFetcher", lambda: fetcher)
    monkeypatch.setattr(pipeline, "BrightDataScrapingBrowserFetcher", lambda cdp_url: fetcher)
    pipeline.resume(session.root)
    output = capsys.readouterr().out
    assert "[1/1] Completed: fetch=failed, extraction=skipped; error=down" in output
    assert "Session complete: 0 extracted, 1 fetch failures, 0 extraction failures" in output


def test_run_creates_session_and_completes(tmp_path, monkeypatch, capsys):
    monkeypatch.setenv("BRIGHTDATA_CDP_URL", "wss://cdp.example")
    monkeypatch.setenv("BRIGHTDATA_API_KEY", "secret-api-key")
    run_file = tmp_path / "run.jsonc"
    run_file.write_text(json.dumps({"label": "L", "keywords": [{"phrase": "k", "url_limit": 1}]}))

    class FakeSerp:
        def fetch_page(self, phrase, page):
            return {"organic": [{"link": "https://a.com/1"}]}

        def close(self):
            pass

    monkeypatch.setattr(pipeline, "SerpClient", lambda api_key, engine, locale, zone: FakeSerp())
    monkeypatch.setattr(pipeline, "Crawl4AIFetcher", lambda: FakeFetcher())
    monkeypatch.setattr(pipeline, "BrightDataScrapingBrowserFetcher", lambda cdp_url: FakeFetcher())
    session = pipeline.run(run_file, tmp_path / "sessions")
    assert session.sources_jsonl.is_file()
    assert len(session.read_manifest()) == 1
    assert (session.silver_dir / document_id("https://a.com/1") / "content.md").is_file()
    output = capsys.readouterr().out
    assert f"Starting session: {session.root}" in output
    assert "Starting URL discovery" in output
    assert "Keyword 1/1: 'k'" in output
    assert "Fetching SERP page 1 for 'k'" in output
    assert "SERP page 1: unique URLs=1, limit=1" in output
    assert "URL selection complete: 1 unique documents" in output
    assert "[1/1] Processing https://a.com/1" in output
    assert "[1/1] Completed: fetch=ok, extraction=ok" in output
    assert "Session complete: 1 extracted, 0 fetch failures, 0 extraction failures" in output
    assert f"Output: {session.root}" in output
    assert "secret-api-key" not in output
    assert "wss://cdp.example" not in output
