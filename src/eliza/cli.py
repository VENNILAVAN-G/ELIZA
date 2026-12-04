"""Command-line entry point: ``eliza doctor`` and ``eliza serve``."""

from __future__ import annotations

import argparse
import sys

from eliza.core.errors import ElizaError
from eliza.doctor import format_report, run_checks


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="eliza")
    sub = parser.add_subparsers(dest="command", required=True)
    doctor = sub.add_parser("doctor", help="check the environment and invariants")
    doctor.add_argument("--deep", action="store_true", help="also resolve dependencies for Windows")
    serve = sub.add_parser("serve", help="run the hub")
    serve.add_argument("--config", default=None)
    args = parser.parse_args(argv)

    if args.command == "doctor":
        checks = run_checks(deep=args.deep)
        sys.stdout.write(format_report(checks) + "\n")
        return 0 if all(c.ok for c in checks) else 1

    import uvicorn

    from eliza.core.config import load_config
    from eliza.hub.app import create_app

    try:
        config = load_config(args.config)
    except ElizaError as exc:
        sys.stderr.write(f"configuration error: {exc}\n")
        return 2
    uvicorn.run(create_app(config), host=config.hub.host, port=config.hub.port)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
