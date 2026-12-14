import base64
import types
from pathlib import Path

import pytest

from silvermine.fetchers import BrightDataScrapingBrowserFetcher, Crawl4AIFetcher, FetcherConfigurationError
from silvermine.fetchers.crawl4ai import _PDF_DOWNLOAD_JS, is_challenge

CDP_URL = "wss://brd-cdp.example.secret:9222"


def fetch_once(fetcher, url: str, body_path: Path):
    try:
        return fetcher.fetch(url, body_path)
    finally:
        fetcher.close()


def install_crawl4ai(monkeypatch, result):
    module = types.ModuleType("crawl4ai")
    seen = {"browser": None, "run": None}
    crawler = FakeCrawler(result)
    seen["crawler"] = crawler

    class BrowserConfig:
        def __init__(self, **kwargs):
            seen["browser"] = kwargs

    class CrawlerRunConfig:
        def __init__(self, **kwargs):
            seen["run"] = kwargs

    module.AsyncWebCrawler = lambda config=None: crawler
    module.BrowserConfig = BrowserConfig
    module.CrawlerRunConfig = CrawlerRunConfig
    monkeypatch.setitem(__import__("sys").modules, "crawl4ai", module)
    return seen


def crawl_result(**kwargs):
    defaults = {
        "url": "https://target.com/final",
        "html": "",
        "success": True,
        "status_code": 200,
        "redirected_status_code": None,
        "response_headers": {},
        "downloaded_files": [],
        "error_message": None,
    }
    return types.SimpleNamespace(**{**defaults, **kwargs})


class FakeCrawler:
    def __init__(self, result):
        self._result = result
        self.starts = 0
        self.closes = 0
        self.runs = []

    async def start(self):
        self.starts += 1
        return self

    async def close(self):
        self.closes += 1

    async def arun(self, url, config):
        self.runs.append(url)
        if isinstance(self._result, Exception):
            raise self._result
        return self._result


class FakeDownload:
    def __init__(self, url: str, body: bytes, failure: str | None = None):
        self.url = url
        self._body = body
        self._failure = failure

    async def save_as(self, path):
        Path(path).write_bytes(self._body)

    async def failure(self):
        return self._failure


class FakeResponse:
    def __init__(self, url: str, status: int = 200, content_type: str = "binary/octet-stream"):
        self.url = url
        self.status = status
        self.headers = {"content-type": content_type}
        self.request = types.SimpleNamespace(is_navigation_request=lambda: True)


class FakeDownloadInfo:
    def __init__(self, download):
        self._download = download

    async def __aenter__(self):
        return self

    async def __aexit__(self, *args):
        return False

    @property
    def value(self):
        return self._resolve()

    async def _resolve(self):
        return self._download


class FakePage:
    def __init__(self, download: FakeDownload, response: FakeResponse):
        self._download = download
        self._response = response
        self._response_handler = None

    def on(self, event, handler):
        assert event == "response"
        self._response_handler = handler

    def expect_download(self):
        return FakeDownloadInfo(self._download)

    async def goto(self, url, wait_until):
        self._response_handler(self._response)
        raise RuntimeError("Page.goto: Download is starting")


class FakeContext:
    def __init__(self, page, cdp_session=None):
        self._page = page
        self._cdp_session = cdp_session

    async def new_page(self):
        return self._page

    async def new_cdp_session(self, page):
        return self._cdp_session


class FakeCarrierPage:
    def __init__(self):
        self.carrier_url = None
        self.clicked_url = None
        self.on_evaluate = None

    async def goto(self, url, wait_until):
        self.carrier_url = url

    async def evaluate(self, script, url):
        self.clicked_url = url
        if self.on_evaluate is not None:
            self.on_evaluate()


class FakeCdpSession:
    def __init__(
        self,
        completed: dict,
        body: bytes,
        chunk_size: int | None = None,
        emit: bool = True,
    ):
        self._completed = completed
        self._body = body
        self._chunk_size = chunk_size if chunk_size is not None else max(len(body), 1)
        self._emit = emit
        self._handlers = {}
        self.enabled = None

    def on(self, event, handler):
        self._handlers[event] = handler

    def emit_download_request(self):
        handler = self._handlers.get("Download.downloadRequest")
        if self._emit and handler is not None:
            handler({})

    async def send(self, method, params=None):
        if method == "Download.enable":
            self.enabled = params
            return {}
        if method == "Download.getLastCompleted":
            return self._completed
        if method == "Download.getDownloadedBody":
            chunk = self._body[params["offset"] : params["offset"] + self._chunk_size]
            return {
                "body": base64.b64encode(chunk).decode(),
                "base64Encoded": True,
                "eof": params["offset"] + len(chunk) >= len(self._body),
            }
        raise AssertionError(f"unexpected CDP method {method}")


class FakeBrowser:
    def __init__(self, context):
        self.contexts = [context]
        self._context = context

    async def new_context(self, accept_downloads):
        assert accept_downloads is True
        return self._context

    async def close(self):
        pass


class FakeChromium:
    def __init__(self, browser):
        self._browser = browser
        self.launched = False
        self.cdp = None

    async def launch(self, headless):
        self.launched = True
        return self._browser

    async def connect_over_cdp(self, cdp_url):
        self.cdp = cdp_url
        return self._browser


class FakePlaywright:
    def __init__(self, chromium):
        self.chromium = chromium

    async def __aenter__(self):
        return self

    async def __aexit__(self, *args):
        return False


def install_playwright(monkeypatch, context) -> FakeChromium:
    chromium = FakeChromium(FakeBrowser(context))
    monkeypatch.setattr("playwright.async_api.async_playwright", lambda: FakePlaywright(chromium))
    return chromium


def install_cdp_playwright(monkeypatch, cdp_session) -> FakeChromium:
    page = FakeCarrierPage()
    page.on_evaluate = cdp_session.emit_download_request
    return install_playwright(monkeypatch, FakeContext(page, cdp_session))


def direct_download_page(body=b"%PDF-1.4 original bytes", status=200, content_type="binary/octet-stream"):
    return FakeContext(
        FakePage(
            FakeDownload("https://target.com/final", body),
            FakeResponse("https://target.com/final", status, content_type),
        )
    )


def test_local_fetch_preserves_rendered_html(tmp_path, monkeypatch):
    html = '<html><body data-live="yes"><p>Rendered post-JS.</p></body></html>'
    install_crawl4ai(
        monkeypatch,
        crawl_result(html=html, response_headers={"content-type": "text/html; charset=utf-8"}),
    )
    result = fetch_once(Crawl4AIFetcher(), "https://target.com/p", tmp_path / "doc")
    assert result.error is None
    assert result.fetcher == "crawl4ai"
    assert result.final_url == "https://target.com/final"
    assert result.content_type == "text/html; charset=utf-8"
    assert result.body_path == str(tmp_path / "doc.html")
    assert (tmp_path / "doc.html").read_bytes() == html.encode("utf-8")


def test_scraping_browser_uses_cdp_and_records_path(tmp_path, monkeypatch):
    seen = install_crawl4ai(monkeypatch, crawl_result(html="<p>fallback</p>"))
    fetcher = BrightDataScrapingBrowserFetcher(CDP_URL)
    try:
        result = fetcher.fetch("https://target.com/p", tmp_path / "doc")
    finally:
        fetcher.close()
    assert result.error is None
    assert result.fetcher == "brightdata_scraping_browser"
    assert seen["browser"]["cdp_url"] == CDP_URL
    assert seen["browser"]["user_agent"] == ""
    assert seen["browser"]["cdp_cleanup_on_close"] is True
    assert (tmp_path / "doc.html").read_text() == "<p>fallback</p>"


def test_pdf_download_preserves_original_bytes(tmp_path, monkeypatch):
    pdf = tmp_path / "download.bin"
    pdf.write_bytes(b"%PDF-1.4 original bytes")
    install_crawl4ai(
        monkeypatch,
        crawl_result(
            success=False,
            response_headers={"content-type": "application/pdf"},
            downloaded_files=[str(pdf)],
        ),
    )
    result = fetch_once(Crawl4AIFetcher(), "https://target.com/p", tmp_path / "doc")
    assert result.error is None
    assert result.content_type == "application/pdf"
    assert result.body_path == str(tmp_path / "doc.pdf")
    assert (tmp_path / "doc.pdf").read_bytes() == b"%PDF-1.4 original bytes"


def test_generic_binary_pdf_download_is_normalized(tmp_path, monkeypatch):
    pdf = tmp_path / "download.bin"
    pdf.write_bytes(b"%PDF-1.4 original bytes")
    install_crawl4ai(
        monkeypatch,
        crawl_result(
            success=False,
            response_headers={"content-type": "binary/octet-stream"},
            downloaded_files=[str(pdf)],
        ),
    )
    result = fetch_once(Crawl4AIFetcher(), "https://target.com/p", tmp_path / "doc")
    assert result.error is None
    assert result.content_type == "application/pdf"
    assert result.body_path == str(tmp_path / "doc.pdf")


@pytest.mark.parametrize(
    ("body", "content_type"),
    [
        (b"", "application/pdf"),
        (b"JFIF image bytes", "binary/octet-stream"),
        (b"%PDF-1.4 body", "text/html"),
    ],
)
def test_invalid_crawl4ai_download_is_not_stored_as_html(tmp_path, monkeypatch, body, content_type):
    download = tmp_path / "download.bin"
    download.write_bytes(body)
    install_crawl4ai(
        monkeypatch,
        crawl_result(
            success=True,
            html="<html><body>rendered</body></html>",
            response_headers={"content-type": content_type},
            downloaded_files=[str(download)],
        ),
    )
    result = fetch_once(Crawl4AIFetcher(), "https://target.com/p", tmp_path / "doc")
    assert result.error == "download did not produce a valid PDF"
    assert result.body_path is None
    assert not list(tmp_path.glob("doc.*"))


def test_browser_pdf_viewer_is_refused(tmp_path, monkeypatch):
    install_crawl4ai(
        monkeypatch,
        crawl_result(
            html='<embed type="application/pdf" src="https://target.com/p">',
            response_headers={"content-type": "application/pdf"},
        ),
    )
    result = fetch_once(Crawl4AIFetcher(), "https://target.com/p", tmp_path / "doc")
    assert result.error is not None
    assert "PDF-viewer" in result.error
    assert result.body_path is None
    assert not list(tmp_path.iterdir())


def test_direct_download_pdf_is_recovered_locally(tmp_path, monkeypatch):
    install_crawl4ai(
        monkeypatch,
        crawl_result(success=False, error_message="Page.goto: Download is starting"),
    )
    chromium = install_playwright(monkeypatch, direct_download_page())
    result = fetch_once(Crawl4AIFetcher(), "https://target.com/p", tmp_path / "doc")
    assert result.error is None
    assert result.fetcher == "crawl4ai"
    assert result.final_url == "https://target.com/final"
    assert result.http_status == 200
    assert result.content_type == "application/pdf"
    assert result.body_path == str(tmp_path / "doc.pdf")
    assert (tmp_path / "doc.pdf").read_bytes() == b"%PDF-1.4 original bytes"
    assert chromium.launched and chromium.cdp is None


def completed_download(content_type="application/pdf"):
    return {
        "id": "DL_1",
        "url": "https://target.com/final",
        "contentType": content_type,
        "state": "completed",
    }


def test_scraping_browser_direct_download_uses_cdp_capture(tmp_path, monkeypatch):
    install_crawl4ai(
        monkeypatch,
        crawl_result(success=False, error_message="Page.goto: Download is starting"),
    )
    session = FakeCdpSession(completed_download(), b"%PDF-1.4 original bytes")
    chromium = install_cdp_playwright(monkeypatch, session)
    result = fetch_once(BrightDataScrapingBrowserFetcher(CDP_URL), "https://target.com/p", tmp_path / "doc")
    assert result.error is None
    assert result.fetcher == "brightdata_scraping_browser"
    assert result.final_url == "https://target.com/final"
    assert result.http_status is None
    assert result.content_type == "application/pdf"
    assert (tmp_path / "doc.pdf").read_bytes() == b"%PDF-1.4 original bytes"
    assert chromium.cdp == CDP_URL and not chromium.launched
    assert session.enabled == {
        "allowedContentTypes": ["application/octet-stream", "application/pdf", "binary/octet-stream"]
    }


def test_scraping_browser_download_body_is_read_in_chunks(tmp_path, monkeypatch):
    install_crawl4ai(
        monkeypatch,
        crawl_result(success=False, error_message="Page.goto: Download is starting"),
    )
    body = b"%PDF-1.4 " + b"x" * 30
    session = FakeCdpSession(completed_download("binary/octet-stream"), body, chunk_size=8)
    install_cdp_playwright(monkeypatch, session)
    result = fetch_once(BrightDataScrapingBrowserFetcher(CDP_URL), "https://target.com/p", tmp_path / "doc")
    assert result.error is None
    assert result.content_type == "application/pdf"
    assert (tmp_path / "doc.pdf").read_bytes() == body


@pytest.mark.parametrize(
    ("body", "content_type", "expected"),
    [
        (b"<html>not a pdf</html>", "binary/octet-stream", "not a PDF"),
        (b"%PDF-1.4 body", "text/html", "unsupported download content type"),
    ],
)
def test_scraping_browser_recovered_download_validation_rejects_bad_responses(
    tmp_path, monkeypatch, body, content_type, expected
):
    install_crawl4ai(
        monkeypatch,
        crawl_result(success=False, error_message="Page.goto: Download is starting"),
    )
    session = FakeCdpSession(completed_download(content_type), body)
    install_cdp_playwright(monkeypatch, session)
    result = fetch_once(BrightDataScrapingBrowserFetcher(CDP_URL), "https://target.com/p", tmp_path / "doc")
    assert result.error is not None and expected in result.error
    assert result.body_path is None
    assert not list(tmp_path.iterdir())


def test_scraping_browser_download_timeout_is_a_failure(tmp_path, monkeypatch):
    install_crawl4ai(
        monkeypatch,
        crawl_result(success=False, error_message="Page.goto: Download is starting"),
    )
    monkeypatch.setattr("silvermine.fetchers.crawl4ai._DOWNLOAD_WAIT_SECONDS", 0.2)
    monkeypatch.setattr("silvermine.fetchers.crawl4ai._DOWNLOAD_POLL_SECONDS", 0.05)
    install_cdp_playwright(monkeypatch, FakeCdpSession({}, b""))
    result = fetch_once(BrightDataScrapingBrowserFetcher(CDP_URL), "https://target.com/p", tmp_path / "doc")
    assert result.error is not None and "did not complete" in result.error
    assert result.body_path is None
    assert not list(tmp_path.iterdir())


def test_scraping_browser_download_start_timeout_is_a_failure(tmp_path, monkeypatch):
    install_crawl4ai(
        monkeypatch,
        crawl_result(success=False, error_message="Page.goto: Download is starting"),
    )
    monkeypatch.setattr("silvermine.fetchers.crawl4ai._DOWNLOAD_WAIT_SECONDS", 0.2)
    install_cdp_playwright(monkeypatch, FakeCdpSession({}, b"", emit=False))
    result = fetch_once(BrightDataScrapingBrowserFetcher(CDP_URL), "https://target.com/p", tmp_path / "doc")
    assert result.error is not None and "did not start" in result.error
    assert result.body_path is None
    assert not list(tmp_path.iterdir())


@pytest.mark.parametrize(
    ("body", "status", "content_type", "expected"),
    [
        (b"<html>not a pdf</html>", 200, "text/html", "not a PDF"),
        (b"JFIF image bytes", 200, "binary/octet-stream", "not a PDF"),
        (b"%PDF-1.4 body", 403, "application/pdf", "HTTP 403"),
        (b"%PDF-1.4 body", 200, "text/html", "unsupported download content type"),
    ],
)
def test_recovered_download_validation_rejects_bad_responses(
    tmp_path, monkeypatch, body, status, content_type, expected
):
    install_crawl4ai(
        monkeypatch,
        crawl_result(success=False, error_message="Page.goto: Download is starting"),
    )
    install_playwright(
        monkeypatch, direct_download_page(body=body, status=status, content_type=content_type)
    )
    result = fetch_once(Crawl4AIFetcher(), "https://target.com/p", tmp_path / "doc")
    assert result.error is not None and expected in result.error
    assert result.body_path is None
    assert not list(tmp_path.iterdir())


def test_other_navigation_errors_do_not_trigger_recovery(tmp_path, monkeypatch):
    install_crawl4ai(
        monkeypatch,
        crawl_result(success=False, error_message="net::ERR_CONNECTION_RESET"),
    )

    def explode():
        raise AssertionError("direct-download recovery must not run")

    monkeypatch.setattr("playwright.async_api.async_playwright", explode)
    result = fetch_once(Crawl4AIFetcher(), "https://target.com/p", tmp_path / "doc")
    assert result.error is not None and "net::ERR_CONNECTION_RESET" in result.error
    assert result.body_path is None


@pytest.mark.parametrize(
    ("crawl", "expected"),
    [
        (crawl_result(success=False, status_code=503), "HTTP 503"),
        (crawl_result(html="  "), "empty body"),
        (crawl_result(html='<div id="cf-challenge">Checking</div>'), "anti-bot challenge"),
        (RuntimeError("boom"), "boom"),
    ],
)
def test_local_failures_do_not_persist(tmp_path, monkeypatch, crawl, expected):
    install_crawl4ai(monkeypatch, crawl)
    result = fetch_once(Crawl4AIFetcher(), "https://target.com/p", tmp_path / "doc")
    assert result.error is not None and expected in result.error
    assert result.body_path is None
    assert not list(tmp_path.iterdir())


def test_challenge_detection_ignores_text_mentions():
    assert is_challenge('<iframe src="https://challenges.cloudflare.com/v0/check"></iframe>')
    assert is_challenge('<div class="px-captcha"></div>')
    assert not is_challenge("<p>Cloudflare, PerimeterX, DataDome, and CAPTCHA are mentioned.</p>")
    assert not is_challenge('<a href="/articles/cloudflare">Cloudflare article</a>')


def test_challenge_detection_ignores_provider_links_and_embedded_widgets():
    article = (
        "<html><body><article>"
        + "<p>Photovoltaic soiling losses reduce generated power.</p>" * 40
        + "</article><form><div class='g-recaptcha'></div>"
        + "<script src='https://www.google.com/recaptcha/api.js'></script></form></body></html>"
    )
    assert not is_challenge(article)
    assert is_challenge('<div class="g-recaptcha"></div>')
    assert is_challenge('<div id="cf-challenge-running"></div>')
    assert not is_challenge('<a href="https://datadome.co">DataDome</a>')
    assert not is_challenge('<a href="/articles/perimeterx">PerimeterX</a>')
    assert not is_challenge('<div data-provider="cf-challenge">article metadata</div>')


def test_structural_block_is_reported_as_unusable_html(tmp_path, monkeypatch):
    install_crawl4ai(
        monkeypatch,
        crawl_result(
            success=False,
            error_message="Blocked by anti-bot protection: Structural: no <body> tag (15249 bytes)",
        ),
    )
    result = fetch_once(Crawl4AIFetcher(), "https://target.com/p", tmp_path / "doc")
    assert result.error == "unusable rendered HTML: no <body> tag (15249 bytes)"
    assert result.http_status == 200
    assert result.final_url == "https://target.com/final"
    assert result.body_path is None


def test_failure_preserves_response_metadata(tmp_path, monkeypatch):
    install_crawl4ai(
        monkeypatch,
        crawl_result(
            success=False,
            status_code=503,
            response_headers={"content-type": "text/html; charset=utf-8"},
        ),
    )
    result = fetch_once(Crawl4AIFetcher(), "https://target.com/p", tmp_path / "doc")
    assert result.error == "HTTP 503"
    assert result.http_status == 503
    assert result.final_url == "https://target.com/final"
    assert result.content_type == "text/html; charset=utf-8"
    assert result.body_path is None


def test_crawler_is_reused_across_documents(tmp_path, monkeypatch):
    seen = install_crawl4ai(monkeypatch, crawl_result(html="<p>page</p>"))
    fetcher = Crawl4AIFetcher()
    try:
        assert fetcher.fetch("https://target.com/1", tmp_path / "one").error is None
        assert fetcher.fetch("https://target.com/2", tmp_path / "two").error is None
    finally:
        fetcher.close()
    crawler = seen["crawler"]
    assert crawler.starts == 1
    assert crawler.runs == ["https://target.com/1", "https://target.com/2"]
    assert crawler.closes == 1
    assert seen["browser"]["verbose"] is False
    assert seen["run"]["verbose"] is False


def test_scraping_browser_opens_one_session_per_document(tmp_path, monkeypatch):
    seen = install_crawl4ai(monkeypatch, crawl_result(html="<p>page</p>"))
    fetcher = BrightDataScrapingBrowserFetcher(CDP_URL)
    try:
        assert fetcher.fetch("https://one.example/a", tmp_path / "one").error is None
        assert fetcher.fetch("https://two.example/b", tmp_path / "two").error is None
    finally:
        fetcher.close()
    crawler = seen["crawler"]
    assert crawler.starts == 2
    assert crawler.runs == ["https://one.example/a", "https://two.example/b"]
    assert crawler.closes == 2
    assert seen["browser"]["cdp_cleanup_on_close"] is True


def test_multiline_navigation_error_keeps_only_the_provider_reason(tmp_path, monkeypatch):
    install_crawl4ai(
        monkeypatch,
        crawl_result(
            success=False,
            error_message=(
                "Unexpected error in _crawl_web at line 799:\n"
                "Error: Failed on navigating ACS-GOTO:\n"
                "Page.goto: Protocol error (Page.navigate): "
                "Page.navigate domain limit reached (navigate_domains_limit)\n"
                "Call log:\n- navigating to https://target.com/p\n\n"
                "Code context:\n799 → raise RuntimeError(...)"
            ),
        ),
    )
    result = fetch_once(Crawl4AIFetcher(), "https://target.com/p", tmp_path / "doc")
    assert result.error == (
        "Page.goto: Protocol error (Page.navigate): "
        "Page.navigate domain limit reached (navigate_domains_limit)"
    )
    assert "Call log" not in result.error
    assert "Code context" not in result.error


def test_pdf_check_skips_refetch_for_html_pages():
    assert _PDF_DOWNLOAD_JS.index("document.contentType") < _PDF_DOWNLOAD_JS.index("await fetch")


def test_provider_call_log_is_collapsed_to_one_line(tmp_path, monkeypatch):
    install_crawl4ai(monkeypatch, RuntimeError("first failure line\nCall log:\n- repeated state"))
    result = fetch_once(Crawl4AIFetcher(), "https://target.com/p", tmp_path / "doc")
    assert result.error == "RuntimeError: first failure line"


def test_cdp_endpoint_is_redacted_from_errors(tmp_path, monkeypatch):
    install_crawl4ai(monkeypatch, RuntimeError(f"cannot connect to {CDP_URL}"))
    result = fetch_once(BrightDataScrapingBrowserFetcher(CDP_URL), "https://target.com/p", tmp_path / "doc")
    assert result.error is not None
    assert CDP_URL not in result.error
    assert "<cdp-endpoint>" in result.error


def test_cdp_authentication_failure_is_fatal(tmp_path, monkeypatch):
    install_crawl4ai(
        monkeypatch,
        RuntimeError(
            "BrowserType.connect_over_cdp: WebSocket error: "
            f"{CDP_URL}/ 407 Auth Failed (ip_forbidden)"
        ),
    )
    fetcher = BrightDataScrapingBrowserFetcher(CDP_URL)
    with pytest.raises(FetcherConfigurationError, match="allow this machine's IP") as caught:
        fetcher.fetch("https://target.com/p", tmp_path / "doc")
    fetcher.close()
    assert CDP_URL not in str(caught.value)
