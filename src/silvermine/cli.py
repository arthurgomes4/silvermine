"""Command-line entry point."""

import argparse
import os
import sys
from pathlib import Path


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="silvermine")
    sub = parser.add_subparsers(dest="command", required=True)

    run_p = sub.add_parser("run", help="Start a new session from a run file.")
    run_p.add_argument("run_file", type=Path)
    run_p.add_argument("--output-root", type=Path, default=Path("sessions"))

    resume_p = sub.add_parser("resume", help="Resume an existing session directory.")
    resume_p.add_argument("session_dir", type=Path)

    args = parser.parse_args(argv)

    _load_env()

    from silvermine import pipeline

    if args.command == "run":
        pipeline.run(args.run_file, args.output_root)
    else:
        pipeline.resume(args.session_dir)
    return 0


def _load_env() -> None:
    """Read KEY=VALUE lines from ./.env; the real environment wins."""
    path = Path(".env")
    if not path.is_file():
        return
    for line in path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, _, value = line.partition("=")
        os.environ.setdefault(key.strip(), value.strip().strip('"').strip("'"))


if __name__ == "__main__":
    sys.exit(main())
