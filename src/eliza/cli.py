"""Command-line entry point: ``eliza doctor``, ``eliza serve`` and ``eliza chat``."""

from __future__ import annotations

import argparse
import json
import sys

import httpx

from eliza.core.credentials import load_env
from eliza.core.errors import ElizaError
from eliza.doctor import format_report, run_checks


def _chat(args: argparse.Namespace) -> int:
    body: dict = {"messages": [{"role": "user", "content": args.prompt}], "tier": args.tier}
    body["private"] = not args.cloud
    url = args.url.rstrip("/") + "/v1/chat/stream"
    event = ""
    try:
        with httpx.stream("POST", url, json=body, timeout=httpx.Timeout(10.0, read=300.0)) as resp:
            if resp.status_code != 200:
                resp.read()
                sys.stderr.write(f"error: HTTP {resp.status_code}: {resp.text[:300]}\n")
                return 1
            for line in resp.iter_lines():
                if line.startswith("event:"):
                    event = line[6:].strip()
                elif line.startswith("data:"):
                    data = json.loads(line[5:].strip())
                    if event == "token":
                        sys.stdout.write(data["text"])
                        sys.stdout.flush()
                    elif event == "status":
                        sys.stderr.write(f"\n[{data.get('kind')}: {data}]\n")
                    elif event == "done":
                        sys.stdout.write(
                            f"\n\n[provider={data['provider']} model={data['model']} "
                            f"finish={data['finish_reason']} truncated={data['truncated']}]\n"
                        )
                    elif event == "error":
                        sys.stderr.write(f"\nerror: {data['code']}: {data['message']}\n")
                        return 1
    except httpx.HTTPError as exc:
        sys.stderr.write(f"cannot reach the hub at {args.url}: {type(exc).__name__}\n")
        return 1
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="eliza")
    sub = parser.add_subparsers(dest="command", required=True)
    doctor = sub.add_parser("doctor", help="check the environment and invariants")
    doctor.add_argument("--deep", action="store_true", help="also resolve dependencies for Windows")
    doctor.add_argument("--providers", action="store_true", help="also check Ollama and key slots")
    serve = sub.add_parser("serve", help="run the hub")
    serve.add_argument("--config", default=None)
    chat = sub.add_parser("chat", help="send one prompt to a running hub and stream the reply")
    chat.add_argument("prompt")
    chat.add_argument("--cloud", action="store_true", help="allow cloud providers (default: local)")
    chat.add_argument("--tier", choices=["fast", "deep"], default="fast")
    chat.add_argument("--url", default="http://127.0.0.1:8765")
    args = parser.parse_args(argv)

    load_env()

    if args.command == "doctor":
        checks = run_checks(deep=args.deep, providers=args.providers)
        sys.stdout.write(format_report(checks) + "\n")
        return 0 if all(c.ok for c in checks) else 1

    if args.command == "chat":
        return _chat(args)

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
