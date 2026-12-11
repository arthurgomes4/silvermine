import json
from pathlib import Path

from silvermine.store import append_jsonl, write_json, write_jsonl


def test_write_json_atomic_and_readable(tmp_path):
    path = tmp_path / "out" / "data.json"
    path.parent.mkdir()
    write_json(path, {"a": 1})
    assert json.loads(path.read_text()) == {"a": 1}
    assert list(path.parent.iterdir()) == [path]


def test_write_json_overwrites(tmp_path):
    path = tmp_path / "data.json"
    write_json(path, {"a": 1})
    write_json(path, {"a": 2})
    assert json.loads(path.read_text()) == {"a": 2}


def test_write_jsonl(tmp_path):
    path = tmp_path / "lines.jsonl"
    write_jsonl(path, [{"n": 1}, {"n": 2}])
    assert path.read_text() == '{"n": 1}\n{"n": 2}\n'


def test_append_jsonl(tmp_path):
    path = tmp_path / "manifest.jsonl"
    write_jsonl(path, [{"n": 1}])
    append_jsonl(path, {"n": 2})
    assert path.read_text() == '{"n": 1}\n{"n": 2}\n'
