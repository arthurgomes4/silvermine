import json
import time
from pathlib import Path

import httpx
import pytest

from silvermine.serp import SerpClient, SerpError


def client(handler) -> SerpClient:
    transport = httpx.MockTransport(handler)
    client = SerpClient("key", "google", "en-US")
    client._client = httpx.Client(transport=transport, headers={"Authorization": "Bearer key"})
    return client


def test_fetch_page_returns_provider_payload_and_sends_request():
    seen = {}

    def handler(request: httpx.Request) -> httpx.Response:
        seen["url"] = request.url
        seen["body"] = json.loads(request.content)
        return httpx.Response(200, json={"organic": [{"link": "https://example.com"}]})

    data = client(handler).fetch_page("energy market", 2)
    assert data == {"organic": [{"link": "https://example.com"}]}
    assert seen["url"] == "https://ub.api.brightdata.com/request"
    assert seen["body"]["zone"] == "serp"
    assert seen["body"]["format"] == "raw"
    assert seen["body"]["data_format"] == "parsed_light"
    assert "q=energy+market" in seen["body"]["url"]
    assert "start=10" in seen["body"]["url"]
    assert "hl=en" in seen["body"]["url"]
    assert "gl=us" in seen["body"]["url"]


def test_fetch_page_first_page_has_no_start_offset():
    seen = {}

    def handler(request: httpx.Request) -> httpx.Response:
        seen["body"] = json.loads(request.content)
        return httpx.Response(200, json={"organic": []})

    client(handler).fetch_page("q", 1)
    assert "start=0" in seen["body"]["url"]


def test_retries_transport_errors_then_succeeds(capsys):
    calls = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(1)
        if len(calls) < 3:
            raise httpx.ConnectError("boom", request=request)
        return httpx.Response(200, json={"organic": []})

    assert client(handler).fetch_page("q", 1) == {"organic": []}
    assert len(calls) == 3
    output = capsys.readouterr().out
    assert "SERP attempt 1/3 failed for 'q', page 1; retrying" in output
    assert "SERP attempt 2/3 failed for 'q', page 1; retrying" in output


def test_transport_error_after_retries_raises_serp_error():
    def handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("boom", request=request)

    with pytest.raises(SerpError):
        client(handler).fetch_page("q", 1)


def test_http_error_is_not_retried():
    calls = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(1)
        return httpx.Response(401)

    with pytest.raises(SerpError, match="401"):
        client(handler).fetch_page("q", 1)
    assert len(calls) == 1


@pytest.mark.parametrize(
    "respond",
    [
        lambda: httpx.Response(200, content=b""),
        lambda: httpx.Response(200, content=b"not json"),
        lambda: httpx.Response(200, json=[1, 2]),
        lambda: httpx.Response(200, json={"no_organic": []}),
    ],
)
def test_malformed_payloads_raise(respond):
    with pytest.raises(SerpError):
        client(lambda request: respond()).fetch_page("q", 1)


@pytest.mark.parametrize(
    "organic",
    [
        ["not-a-dict"],
        [{"no_link": "x"}],
        [{"link": ""}],
        [{"link": 7}],
        [{"link": "https://user:pw@example.com"}],
        [{"link": "https://a.com", "position": 0}],
        [{"link": "https://a.com", "position": "1"}],
    ],
)
def test_malformed_organic_entries_raise(organic):
    with pytest.raises(SerpError):
        client(lambda request: httpx.Response(200, json={"organic": organic})).fetch_page("q", 1)


def test_credentialed_result_is_rejected_with_sanitized_error():
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={"organic": [{"link": "https://user:secret@example.com"}]})

    with pytest.raises(SerpError, match="URL credentials") as exc_info:
        client(handler).fetch_page("q", 1)
    assert "user:secret" not in str(exc_info.value)
    assert "example.com" not in str(exc_info.value)


def test_transient_provider_failure_is_retried_with_backoff(monkeypatch, capsys):
    sleeps: list[float] = []
    monkeypatch.setattr(time, "sleep", sleeps.append)
    calls = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(1)
        if len(calls) < 3:
            return httpx.Response(
                200,
                content=b"",
                headers={
                    "x-brd-status-code": "502",
                    "x-brd-error-code": "verifying",
                    "x-brd-error": "challenge page detected",
                },
            )
        return httpx.Response(200, json={"organic": []})

    assert client(handler).fetch_page("q", 1) == {"organic": []}
    assert len(calls) == 3
    assert sleeps == [15.0, 15.0]
    output = capsys.readouterr().out
    assert "SERP attempt 1/3 failed for 'q', page 1; retrying in 15s: HTTP 502" in output
    assert "SERP attempt 2/3 failed for 'q', page 1; retrying in 15s: HTTP 502" in output


def test_transient_provider_failure_exhausts_retries(monkeypatch):
    monkeypatch.setattr(time, "sleep", lambda seconds: None)
    calls = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(1)
        return httpx.Response(
            200,
            content=b"",
            headers={"x-brd-status-code": "429", "x-brd-error-code": "sr_rate_limit"},
        )

    with pytest.raises(SerpError, match="sr_rate_limit"):
        client(handler).fetch_page("q", 1)
    assert len(calls) == 3


def test_permanent_provider_failure_is_not_retried():
    calls = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(1)
        return httpx.Response(
            200,
            content=b"",
            headers={"x-brd-status-code": "403", "x-brd-error-code": "reject_block", "x-brd-error": "blocked"},
        )

    with pytest.raises(SerpError, match="reject_block"):
        client(handler).fetch_page("q", 1)
    assert len(calls) == 1


def test_pacing_sleeps_between_page_requests_but_not_retries(monkeypatch):
    sleeps: list[float] = []
    monkeypatch.setattr(time, "sleep", sleeps.append)
    calls = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(1)
        if len(calls) == 2:
            return httpx.Response(429, headers={"x-brd-error-code": "sr_rate_limit"})
        return httpx.Response(200, json={"organic": []})

    serp = client(handler)
    assert serp.fetch_page("q", 1) == {"organic": []}
    assert serp.fetch_page("q", 2) == {"organic": []}
    assert sleeps == [2.0, 15.0]


def test_transient_outer_http_status_is_retried(monkeypatch):
    monkeypatch.setattr(time, "sleep", lambda seconds: None)
    calls = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(1)
        if len(calls) < 2:
            return httpx.Response(429, headers={"x-brd-error-code": "sr_rate_limit"})
        return httpx.Response(200, json={"organic": []})

    assert client(handler).fetch_page("q", 1) == {"organic": []}
    assert len(calls) == 2


@pytest.mark.parametrize("inner", ["200", "204"])
def test_successful_inner_status_headers_are_not_failures(inner):
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={"organic": []}, headers={"x-brd-status-code": inner})

    assert client(handler).fetch_page("q", 1) == {"organic": []}


def test_position_defaults_are_not_required():
    data = client(
        lambda request: httpx.Response(200, json={"organic": [{"link": "https://example.com"}]})
    ).fetch_page("q", 1)
    assert data == {"organic": [{"link": "https://example.com"}]}


def test_unsupported_engine_fails_loudly():
    with pytest.raises(ValueError, match="bing"):
        SerpClient("key", "bing", "en-US")
