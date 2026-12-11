import json
from pathlib import Path

import pytest

from silvermine.config import Keyword, RunSpec, Search
from silvermine.session import Session, utc_now_iso


@pytest.fixture
def run() -> RunSpec:
    return RunSpec(
        label="European energy market",
        keywords=[Keyword(phrase="European energy market 2026", url_limit=2)],
        search=Search(),
    )


def test_create_writes_layout_and_session_json(tmp_path, run):
    session = Session.create(tmp_path, run)
    assert session.root.is_dir()
    assert session.serp_dir.is_dir()
    assert session.pages_dir.is_dir()
    assert session.silver_dir.is_dir()
    data = json.loads(session.session_json.read_text())
    assert data["session_id"] == session.root.name
    assert data["label"] == "European energy market"
    assert data["output_root"] == str(tmp_path)
    assert data["search"] == {"engine": "google", "locale": "en-US", "max_pages": 10}
    assert data["keywords"][0]["phrase"] == "European energy market 2026"
    assert data["keywords"][0]["url_limit"] == 2
    assert data["keywords"][0]["keyword_id"].startswith("european-energy-market-2026--")


def test_resume_roundtrip(tmp_path, run):
    session = Session.create(tmp_path, run)
    resumed = Session.resume(session.root)
    assert resumed.root == session.root
    assert resumed.run == run


def test_create_rejects_existing_session_directory(tmp_path, run, monkeypatch):
    monkeypatch.setattr("silvermine.session.session_id", lambda label, started_at: "fixed--id")
    Session.create(tmp_path, run)
    with pytest.raises(FileExistsError):
        Session.create(tmp_path, run)


def test_resume_missing_session_json(tmp_path):
    with pytest.raises(FileNotFoundError):
        Session.resume(tmp_path)


def test_sources_and_manifest_roundtrip(tmp_path, run):
    session = Session.create(tmp_path, run)
    assert session.read_sources() == []
    assert session.read_manifest() == []
    session.sources_jsonl.write_text(
        '{"document_id":"d1","canonical_url":"https://a","keyword_ids":["k"],'
        '"discoveries":[{"keyword_id":"k","serp_page":1,"position":1}]}\n',
        encoding="utf-8",
    )
    (source,) = session.read_sources()
    assert source.document_id == "d1"
    assert source.discoveries[0]["position"] == 1


def test_path_helpers(tmp_path, run):
    session = Session.create(tmp_path, run)
    assert session.keyword_path("k") == session.serp_dir / "k.json"
    assert session.page_path("d", "pdf") == session.pages_dir / "d.pdf"
    assert session.silver_path("d") == session.silver_dir / "d"


def test_utc_now_iso():
    value = utc_now_iso()
    assert value.endswith("Z") and len(value) == 20
