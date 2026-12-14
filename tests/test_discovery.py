import json

import pytest

from silvermine.config import Keyword, RunSpec, Search
from silvermine.discovery import Discovery
from silvermine.naming import keyword_id
from silvermine.session import Session


class FakeSerp:
    """Returns canned organic results per (phrase, page); exhausted afterwards."""

    def __init__(self, pages: dict[tuple[str, int], list[str]]):
        self.pages = pages
        self.calls: list[tuple[str, int]] = []

    def fetch_page(self, phrase: str, page: int) -> dict:
        self.calls.append((phrase, page))
        links = self.pages.get((phrase, page), [])
        return {"organic": [{"link": link} for link in links]}


def make_session(tmp_path, keywords, max_pages: int = 10) -> Session:
    return Session.create(
        tmp_path,
        RunSpec(label="L", keywords=keywords, search=Search(max_pages=max_pages)),
    )


def run_discovery(session, serp):
    Discovery(session, serp).run()
    return session.read_sources()


def test_limit_reached_stops_fetching(tmp_path, capsys):
    session = make_session(tmp_path, [Keyword(phrase="k", url_limit=1)])
    serp = FakeSerp({("k", 1): ["https://a.com/1", "https://a.com/2"]})
    sources = run_discovery(session, serp)
    assert serp.calls == [("k", 1)]
    assert len(sources) == 1
    source = sources[0]
    assert source.discoveries == [{"keyword_id": source.keyword_ids[0], "serp_page": 1, "position": 1}]
    data = json.loads(session.keyword_path(source.keyword_ids[0]).read_text())
    assert data["status"] == "complete" and len(data["pages"]) == 1
    output = capsys.readouterr().out
    assert "Keyword 1/1: 'k'" in output
    assert "Fetching SERP page 1 for 'k'" in output
    assert "SERP page 1: unique URLs=2, limit=1" in output
    assert "URL selection complete: 1 unique documents" in output


def test_exhaustion_completes_with_fewer_urls(tmp_path):
    session = make_session(tmp_path, [Keyword(phrase="k", url_limit=3)])
    serp = FakeSerp({("k", 1): ["https://a.com/1"], ("k", 2): ["https://a.com/2"]})
    sources = run_discovery(session, serp)
    # Exhaustion is observed by requesting a page that returns no results.
    assert serp.calls == [("k", 1), ("k", 2), ("k", 3)]
    assert [s.canonical_url for s in sources] == ["https://a.com/1", "https://a.com/2"]


def test_max_pages_reached_is_hard_failure(tmp_path):
    session = make_session(tmp_path, [Keyword(phrase="k", url_limit=2)], max_pages=1)
    serp = FakeSerp({("k", 1): ["https://a.com/1"]})
    with pytest.raises(RuntimeError, match="max_pages"):
        Discovery(session, serp).run()
    data = json.loads(session.keyword_path(next(iter(session.serp_dir.iterdir())).stem).read_text())
    assert data["status"] == "in_progress" and len(data["pages"]) == 1


def test_max_pages_duplicate_only_page_is_hard_failure(tmp_path):
    session = make_session(tmp_path, [Keyword(phrase="k", url_limit=2)], max_pages=1)
    serp = FakeSerp({("k", 1): ["https://a.com/1", "HTTPS://A.com/1"]})
    with pytest.raises(RuntimeError, match="max_pages"):
        Discovery(session, serp).run()
    assert serp.calls == [("k", 1)]
    data = json.loads(session.keyword_path(keyword_id("k")).read_text())
    assert data["status"] == "in_progress" and len(data["pages"]) == 1


def test_resume_max_pages_failure_does_not_fetch_past_cap(tmp_path):
    session = make_session(tmp_path, [Keyword(phrase="k", url_limit=2)], max_pages=1)
    session.keyword_path(keyword_id("k")).write_text(
        json.dumps(
            {
                "keyword_id": keyword_id("k"),
                "phrase": "k",
                "url_limit": 2,
                "status": "in_progress",
                "pages": [
                    {
                        "page": 1,
                        "fetched_at": "t",
                        "request": {"query": "k", "page": 1},
                        "response": {"organic": [{"link": "https://a.com/1"}]},
                    }
                ],
            }
        ),
        encoding="utf-8",
    )
    fresh = FakeSerp({})
    with pytest.raises(RuntimeError, match="max_pages"):
        Discovery(session, fresh).run()
    assert fresh.calls == []


def test_duplicate_urls_within_keyword_count_once(tmp_path):
    session = make_session(tmp_path, [Keyword(phrase="k", url_limit=2)])
    serp = FakeSerp({("k", 1): ["https://a.com/1", "HTTPS://A.com/1"]})
    sources = run_discovery(session, serp)
    assert len(sources) == 1  # second page fetched since page 1 yielded one unique URL
    assert serp.calls == [("k", 1), ("k", 2)]


def test_non_http_results_ignored(tmp_path):
    session = make_session(tmp_path, [Keyword(phrase="k", url_limit=1)])
    serp = FakeSerp({("k", 1): ["ftp://a.com/x", "https://a.com/1"]})
    sources = run_discovery(session, serp)
    assert [s.canonical_url for s in sources] == ["https://a.com/1"]


def test_global_dedup_keeps_all_discoveries(tmp_path):
    session = make_session(
        tmp_path,
        [Keyword(phrase="k1", url_limit=2), Keyword(phrase="k2", url_limit=1)],
    )
    serp = FakeSerp(
        {
            ("k1", 1): ["https://a.com/1", "https://a.com/2"],
            ("k2", 1): ["https://a.com/1"],
        }
    )
    sources = run_discovery(session, serp)
    assert len(sources) == 2
    shared = next(s for s in sources if s.canonical_url == "https://a.com/1")
    assert len(shared.keyword_ids) == 2
    assert [d["serp_page"] for d in shared.discoveries] == [1, 1]


def test_resume_skips_complete_keywords(tmp_path, capsys):
    session = make_session(tmp_path, [Keyword(phrase="k", url_limit=1)])
    serp = FakeSerp({("k", 1): ["https://a.com/1"]})
    Discovery(session, serp).run()
    capsys.readouterr()
    # Simulate a crash after the keyword checkpoint but before sources.jsonl.
    session.sources_jsonl.unlink()
    fresh = FakeSerp({})
    Discovery(session, fresh).run()  # resuming: complete keyword not refetched
    assert fresh.calls == []
    assert len(session.read_sources()) == 1
    assert "Keyword 'k' already complete; skipping" in capsys.readouterr().out


def test_resume_continues_incomplete_keyword_at_next_page(tmp_path):
    # Crash after the first page checkpoint but before completion: resume
    # recomputes unique URLs from stored responses and continues at page 2.
    session = make_session(tmp_path, [Keyword(phrase="k", url_limit=2)])
    session.keyword_path(keyword_id("k")).write_text(
        json.dumps(
            {
                "keyword_id": keyword_id("k"),
                "phrase": "k",
                "url_limit": 2,
                "status": "in_progress",
                "pages": [
                    {
                        "page": 1,
                        "fetched_at": "t",
                        "request": {"query": "k", "page": 1},
                        "response": {"organic": [{"link": "https://a.com/1"}]},
                    }
                ],
            }
        ),
        encoding="utf-8",
    )
    serp = FakeSerp({("k", 2): ["https://b.com/1"]})
    sources = run_discovery(session, serp)
    assert serp.calls == [("k", 2)]  # page 1 is never refetched
    assert [s.canonical_url for s in sources] == ["https://a.com/1", "https://b.com/1"]
    data = json.loads(session.keyword_path(keyword_id("k")).read_text())
    assert data["status"] == "complete" and [p["page"] for p in data["pages"]] == [1, 2]


def test_sources_jsonl_is_write_once(tmp_path):
    session = make_session(tmp_path, [Keyword(phrase="k", url_limit=1)])
    session.sources_jsonl.write_text('{"existing": true}\n', encoding="utf-8")
    before = session.sources_jsonl.read_bytes()

    class Boom:
        def fetch_page(self, phrase, page):
            raise AssertionError("SERP must not be called when sources.jsonl exists")

    Discovery(session, Boom()).run()
    assert session.sources_jsonl.read_bytes() == before


def test_resume_after_interrupted_exhaustion_marker(tmp_path):
    # Crash between the empty-page checkpoint and the complete marker:
    # resume must recognize exhaustion instead of refetching or failing.
    session = make_session(tmp_path, [Keyword(phrase="k", url_limit=2)], max_pages=1)
    session.keyword_path(keyword_id("k")).write_text(
        json.dumps(
            {
                "keyword_id": keyword_id("k"),
                "phrase": "k",
                "url_limit": 2,
                "status": "in_progress",
                "pages": [
                    {
                        "page": 1,
                        "fetched_at": "t",
                        "request": {"query": "k", "page": 1},
                        "response": {"organic": [{"link": "https://a.com/1"}]},
                    },
                    {
                        "page": 2,
                        "fetched_at": "t",
                        "request": {"query": "k", "page": 2},
                        "response": {"organic": []},
                    },
                ],
            }
        ),
        encoding="utf-8",
    )
    serp = FakeSerp({})
    sources = run_discovery(session, serp)
    assert serp.calls == []  # no fetch past the empty page, no max_pages failure
    assert [s.canonical_url for s in sources] == ["https://a.com/1"]
    data = json.loads(session.keyword_path(keyword_id("k")).read_text())
    assert data["status"] == "complete"
