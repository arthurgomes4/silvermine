"""Run-file parsing and validation."""

from dataclasses import dataclass
from pathlib import Path

import jsonc


@dataclass
class Keyword:
    phrase: str
    url_limit: int


@dataclass
class Search:
    engine: str = "google"
    locale: str = "en-US"
    max_pages: int = 10


@dataclass
class RunSpec:
    label: str
    keywords: list[Keyword]
    search: Search


def _positive_int(value: object, where: str) -> int:
    if not isinstance(value, int) or isinstance(value, bool) or value <= 0:
        raise ValueError(f"{where} must be a positive integer, got {value!r}")
    return value


def _nonempty_str(value: object, where: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"{where} must be a non-empty string, got {value!r}")
    return value


def load_run(path: Path) -> RunSpec:
    """Parse and validate a run JSONC file."""
    data = jsonc.loads(Path(path).read_text(encoding="utf-8"))
    if not isinstance(data, dict):
        raise ValueError(f"run file must be a JSONC object: {path}")

    label = _nonempty_str(data.get("label"), "label")

    raw_keywords = data.get("keywords")
    if not isinstance(raw_keywords, list) or not raw_keywords:
        raise ValueError("keywords must be a non-empty list")
    keywords = []
    for i, raw in enumerate(raw_keywords):
        if not isinstance(raw, dict):
            raise ValueError(f"keywords[{i}] must be an object")
        keywords.append(
            Keyword(
                phrase=_nonempty_str(raw.get("phrase"), f"keywords[{i}].phrase"),
                url_limit=_positive_int(raw.get("url_limit"), f"keywords[{i}].url_limit"),
            )
        )
    phrases = [k.phrase.strip() for k in keywords]
    duplicates = {p for p in phrases if phrases.count(p) > 1}
    if duplicates:
        raise ValueError(f"duplicate keyword phrases: {sorted(duplicates)}")

    raw_search = data.get("search", {})
    if not isinstance(raw_search, dict):
        raise ValueError("search must be an object")
    search = Search(
        engine=_nonempty_str(raw_search.get("engine", "google"), "search.engine"),
        locale=_nonempty_str(raw_search.get("locale", "en-US"), "search.locale"),
        max_pages=_positive_int(raw_search.get("max_pages", 10), "search.max_pages"),
    )
    return RunSpec(label=label, keywords=keywords, search=search)
