import json
from pathlib import Path

import pytest

from silvermine.config import load_run


def write(tmp_path: Path, data) -> Path:
    path = tmp_path / "run.jsonc"
    path.write_text(json.dumps(data))
    return path


def test_minimal_run_uses_defaults(tmp_path):
    run = load_run(write(tmp_path, {"label": "L", "keywords": [{"phrase": "p", "url_limit": 2}]}))
    assert run.label == "L"
    assert run.keywords[0].phrase == "p"
    assert run.keywords[0].url_limit == 2
    assert run.search.engine == "google"
    assert run.search.locale == "en-US"
    assert run.search.max_pages == 10


def test_full_run(tmp_path):
    run = load_run(
        write(
            tmp_path,
            {
                "label": "European energy market",
                "keywords": [{"phrase": "k1", "url_limit": 3}],
                "search": {"engine": "bing", "locale": "de-DE", "max_pages": 4},
            },
        )
    )
    assert run.search.engine == "bing"
    assert run.search.locale == "de-DE"
    assert run.search.max_pages == 4


def test_jsonc_comments_and_trailing_commas(tmp_path):
    path = tmp_path / "run.jsonc"
    path.write_text(
        """{
          // Used in the session ID and output directory name.
          "label": "L",
          "keywords": [
            {
              "phrase": "energy // report",
              "url_limit": 2,
            }, /* Comment markers inside strings stay part of the value. */
          ],
          "search": {
            "engine": "google",
            "locale": "en-GB",
          },
        }"""
    )

    run = load_run(path)

    assert run.keywords[0].phrase == "energy // report"
    assert run.search.engine == "google"
    assert run.search.locale == "en-GB"
    assert run.search.max_pages == 10


@pytest.mark.parametrize(
    "patch",
    [
        {"label": ""},
        {"label": 5},
        {"keywords": []},
        {"keywords": "nope"},
        {"keywords": [{"phrase": "", "url_limit": 1}]},
        {"keywords": [{"phrase": "p", "url_limit": 0}]},
        {"keywords": [{"phrase": "p", "url_limit": True}]},
        {"keywords": [{"phrase": "p", "url_limit": "2"}]},
        {"keywords": [{"phrase": "a", "url_limit": 1}, {"phrase": " a ", "url_limit": 2}]},
        {"search": {"max_pages": 0}},
    ],
)
def test_invalid_runs_fail(tmp_path, patch):
    data = {"label": "L", "keywords": [{"phrase": "p", "url_limit": 1}]}
    data.update(patch)
    with pytest.raises(ValueError):
        load_run(write(tmp_path, data))


def test_missing_run_file(tmp_path):
    with pytest.raises(FileNotFoundError):
        load_run(tmp_path / "absent.jsonc")
