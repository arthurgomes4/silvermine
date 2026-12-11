from datetime import datetime, timezone

import pytest

from silvermine.naming import (
    canonicalize_url,
    document_id,
    keyword_id,
    session_id,
    slugify,
)


def test_slugify():
    assert slugify("European energy market 2026") == "european-energy-market-2026"
    assert slugify("  Hello,  World!!  ") == "hello-world"
    assert slugify("Grüße") == "gr-e"
    assert slugify("over  the--line") == "over-the-line"


def test_slugify_truncates_without_trailing_hyphen():
    assert len(slugify("a" * 100)) == 48
    assert slugify("cap " + "x" * 100, 10) == "cap-xxxxxx"
    assert slugify("abcdef", 5) == "abcde"


def test_session_id_format():
    started = datetime(2026, 12, 1, 14, 30, 52, tzinfo=timezone.utc)
    sid = session_id("European energy market", started)
    assert sid.startswith("20261201T143052Z--european-energy-market--")
    suffix = sid.rsplit("--", 1)[1]
    assert len(suffix) == 8
    int(suffix, 16)


def test_session_id_uses_utc():
    started = datetime(2026, 12, 1, 23, 30, 52, tzinfo=timezone(__import__("datetime").timedelta(hours=-10)))
    assert session_id("x", started).startswith("20261202T093052Z--")


def test_keyword_id_is_deterministic_and_hashed_on_trimmed_phrase():
    expected = keyword_id("European energy market 2026")
    assert expected == keyword_id("  European energy market 2026 ")
    slug, digest = expected.rsplit("--", 1)
    assert slug == "european-energy-market-2026"
    assert len(digest) == 16
    int(digest, 16)


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("HTTPS://Example.COM:443/a/./b/../c?q=1#frag", "https://example.com/a/c?q=1"),
        ("http://example.com:80", "http://example.com"),
        ("https://example.com/", "https://example.com/"),
        ("  https://example.com/x  ", "https://example.com/x"),
        ("https://EXAMPLE.com/path/", "https://example.com/path/"),
        ("https://example.com?b=2&a=1&a=1", "https://example.com?b=2&a=1&a=1"),
        ("https://example.com/a//b?q=1", "https://example.com/a//b?q=1"),
        ("https://example.com/a/.", "https://example.com/a/"),
        ("https://example.com/a/b/..", "https://example.com/a/"),
        ("https://example.com/../../etc", "https://example.com/etc"),
        ("https://example.com/..", "https://example.com/"),
        ("https://example.com/../..", "https://example.com/"),
        ("https://example.com/a/../..", "https://example.com/"),
        ("https://[2001:DB8::1]:443/a", "https://[2001:db8::1]/a"),
        ("http://[2001:db8::1]:8080/a", "http://[2001:db8::1]:8080/a"),
        ("https://[2001:db8::1]", "https://[2001:db8::1]"),
    ],
)
def test_canonicalize_url(raw, expected):
    assert canonicalize_url(raw) == expected


def test_canonicalize_url_rejects_non_http():
    with pytest.raises(ValueError):
        canonicalize_url("ftp://example.com/file")
    with pytest.raises(ValueError):
        canonicalize_url("javascript:alert(1)")


def test_canonicalize_url_rejects_credentials():
    with pytest.raises(ValueError, match="URL credentials"):
        canonicalize_url("https://user:pw@example.com/x")
    with pytest.raises(ValueError, match="URL credentials"):
        canonicalize_url("http://user@example.com/x")


def test_document_id_excludes_credentials():
    doc_id = document_id("https://user:pw@example.com/investor/report")
    assert doc_id.startswith("example-com-investor-report--")


def test_document_id_includes_path_extension():
    assert (
        document_id("https://example.com/investor/annual-report-2025.pdf")
        == "example-com-investor-annual-report-2025-pdf--bc6379b010e3c921"
    )
