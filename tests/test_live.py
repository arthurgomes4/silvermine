import os

import pytest

from silvermine.config import Keyword, RunSpec, Search
from silvermine.documents import process_document
from silvermine.fetchers import BrightDataScrapingBrowserFetcher
from silvermine.fetchers.base import FetchResult, Fetcher
from silvermine.naming import document_id
from silvermine.serp import SerpClient
from silvermine.session import Session, Source

pytestmark = pytest.mark.live


def _live(*variables: str) -> bool:
    return os.environ.get("SILVERMINE_LIVE") == "1" and all(os.environ.get(variable) for variable in variables)


@pytest.mark.skipif(not _live("BRIGHTDATA_API_KEY"), reason="set SILVERMINE_LIVE=1 and BRIGHTDATA_API_KEY")
def test_live_serp():
    client = SerpClient(
        os.environ["BRIGHTDATA_API_KEY"],
        "google",
        "en-US",
        zone=os.environ.get("BRIGHTDATA_SERP_ZONE", "serp"),
    )
    try:
        response = client.fetch_page("example", 1)
    finally:
        client.close()
    assert isinstance(response["organic"], list)


@pytest.mark.skipif(not _live("BRIGHTDATA_CDP_URL"), reason="set SILVERMINE_LIVE=1 and BRIGHTDATA_CDP_URL")
def test_live_scraping_browser_html(tmp_path):
    fetcher = BrightDataScrapingBrowserFetcher(os.environ["BRIGHTDATA_CDP_URL"])
    try:
        first = fetcher.fetch("https://example.com", tmp_path / "one")
        second = fetcher.fetch("https://example.org", tmp_path / "two")
    finally:
        fetcher.close()
    assert first.error is None
    assert (tmp_path / "one.html").read_text(encoding="utf-8").lower().startswith("<!doctype html>")
    assert second.error is None
    assert (tmp_path / "two.html").read_text(encoding="utf-8").lower().startswith("<!doctype html>")


@pytest.mark.skipif(
    not _live("BRIGHTDATA_CDP_URL", "SILVERMINE_LIVE_PDF_URL"),
    reason="set SILVERMINE_LIVE=1, BRIGHTDATA_CDP_URL, and SILVERMINE_LIVE_PDF_URL",
)
def test_live_scraping_browser_direct_download_pdf(tmp_path):
    fetcher = BrightDataScrapingBrowserFetcher(os.environ["BRIGHTDATA_CDP_URL"])
    try:
        result = fetcher.fetch(os.environ["SILVERMINE_LIVE_PDF_URL"], tmp_path / "doc")
    finally:
        fetcher.close()
    assert result.error is None
    assert result.http_status is None
    assert result.content_type == "application/pdf"
    assert (tmp_path / "doc.pdf").read_bytes().startswith(b"%PDF-")


@pytest.mark.skipif(not _live("BRIGHTDATA_CDP_URL"), reason="set SILVERMINE_LIVE=1 and BRIGHTDATA_CDP_URL")
def test_live_fallback_and_secret_exclusion(tmp_path):
    class FailingFetcher(Fetcher):
        name = "forced_local_failure"

        def fetch(self, url, body_path):
            return FetchResult(url, url, self.name, "now", None, None, None, "forced local failure")

    url = "https://example.com"
    source = Source(
        document_id(url),
        url,
        ["live"],
        [{"keyword_id": "live", "serp_page": 1, "position": 1}],
    )
    run = RunSpec(label="Live fallback", keywords=[Keyword(phrase="live", url_limit=1)], search=Search())
    session = Session.create(tmp_path, run)
    remote = BrightDataScrapingBrowserFetcher(os.environ["BRIGHTDATA_CDP_URL"])
    try:
        entry = process_document(source, session, [FailingFetcher(), remote])
    finally:
        remote.close()

    assert entry.fetch_status == "ok"
    assert entry.fetcher == "brightdata_scraping_browser"
    secret = os.environ["BRIGHTDATA_CDP_URL"].encode()
    for path in session.root.rglob("*"):
        if path.is_file():
            assert secret not in path.read_bytes()
