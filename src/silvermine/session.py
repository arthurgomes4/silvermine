"""Session directory and session.json lifecycle."""

import json
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path

from silvermine.config import Keyword, RunSpec, Search
from silvermine.naming import keyword_id, session_id
from silvermine.store import write_json


@dataclass
class Source:
    """One line of sources.jsonl."""

    document_id: str
    canonical_url: str
    keyword_ids: list[str]
    discoveries: list[dict]


class Session:
    def __init__(self, root: Path, run: RunSpec) -> None:
        self.root = root
        self._run = run
        self.session_json = root / "session.json"
        self.sources_jsonl = root / "sources.jsonl"
        self.manifest_jsonl = root / "manifest.jsonl"
        self.serp_dir = root / "ground_truth" / "serp"
        self.pages_dir = root / "ground_truth" / "pages"
        self.silver_dir = root / "silver"

    @classmethod
    def create(cls, output_root: Path, run: RunSpec) -> "Session":
        """Create directories, write session.json, fail if the directory exists."""
        started_at = datetime.now(timezone.utc)
        root = output_root / session_id(run.label, started_at)
        if root.exists():
            raise FileExistsError(f"session directory already exists: {root}")
        session = cls(root, run)
        for directory in (session.serp_dir, session.pages_dir, session.silver_dir):
            directory.mkdir(parents=True)
        write_json(
            session.session_json,
            {
                "session_id": root.name,
                "label": run.label,
                "started_at": started_at.strftime("%Y-%m-%dT%H:%M:%SZ"),
                "output_root": str(output_root),
                "search": {"engine": run.search.engine, "locale": run.search.locale, "max_pages": run.search.max_pages},
                "keywords": [
                    {"keyword_id": keyword_id(k.phrase), "phrase": k.phrase, "url_limit": k.url_limit}
                    for k in run.keywords
                ],
            },
        )
        return session

    @classmethod
    def resume(cls, session_dir: Path) -> "Session":
        """Reopen an existing session; read inputs from session.json."""
        session_json = Path(session_dir) / "session.json"
        if not session_json.is_file():
            raise FileNotFoundError(f"no session.json in {session_dir}")
        data = json.loads(session_json.read_text(encoding="utf-8"))
        run = RunSpec(
            label=data["label"],
            keywords=[Keyword(phrase=k["phrase"], url_limit=k["url_limit"]) for k in data["keywords"]],
            search=Search(**data["search"]),
        )
        return cls(Path(session_dir), run)

    @property
    def run(self) -> RunSpec:
        return self._run

    def read_sources(self) -> list[Source]:
        return [
            Source(
                document_id=record["document_id"],
                canonical_url=record["canonical_url"],
                keyword_ids=record["keyword_ids"],
                discoveries=record["discoveries"],
            )
            for record in _read_jsonl(self.sources_jsonl)
        ]

    def read_manifest(self) -> list[dict]:
        return _read_jsonl(self.manifest_jsonl)

    def keyword_path(self, keyword_id_value: str) -> Path:
        return self.serp_dir / f"{keyword_id_value}.json"

    def page_path(self, document_id_value: str, extension: str) -> Path:
        return self.pages_dir / f"{document_id_value}.{extension}"

    def silver_path(self, document_id_value: str) -> Path:
        return self.silver_dir / document_id_value


def _read_jsonl(path: Path) -> list[dict]:
    if not path.is_file():
        return []
    with path.open(encoding="utf-8") as f:
        return [json.loads(line) for line in f if line.strip()]


def utc_now_iso() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
