"""Command-line entry point."""

import argparse
import sys
from pathlib import Path

from dotenv import load_dotenv


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="silvermine")
    sub = parser.add_subparsers(dest="command", required=True)

    run_p = sub.add_parser("run", help="Start a new session from a JSONC run file.")
    run_p.add_argument("run_file", type=Path)
    run_p.add_argument("--output-root", type=Path, default=Path("sessions"))

    resume_p = sub.add_parser("resume", help="Resume an existing session directory.")
    resume_p.add_argument("session_dir", type=Path)

    args = parser.parse_args(argv)

    load_dotenv(Path(".env"))

    # Deferred import so that: 
    # (1) .env is loaded before pipeline reads env vars at import time, 
    # (2) CLI startup stays fast / --help works without heavy deps,
    # (3) errors inside pipeline surface only when a command actually runs.
    from silvermine import pipeline

    if args.command == "run":
        pipeline.run(args.run_file, args.output_root)
    else:
        pipeline.resume(args.session_dir)
    return 0

if __name__ == "__main__":
    sys.exit(main())
