"""Command-line entry point: ``eliza doctor | serve | chat | memory``."""

from __future__ import annotations

import argparse
import asyncio
import json
import sys
from typing import Any

import httpx

from eliza.core.credentials import load_env
from eliza.core.errors import ElizaError
from eliza.doctor import format_report, run_checks


def _chat(args: argparse.Namespace) -> int:
    body: dict = {"messages": [{"role": "user", "content": args.prompt}], "tier": args.tier}
    body["private"] = not args.cloud
    return _stream(args, "/v1/chat/stream", body)


def _ask(args: argparse.Namespace) -> int:
    body: dict = {"question": args.question, "tier": args.tier, "private": False}
    return _stream(args, "/v1/ask/stream", body)


def _normalize(args: argparse.Namespace) -> int:
    from eliza.grounding.normalizer import normalize_query

    n = normalize_query(args.text)
    sys.stdout.write(
        json.dumps(
            {
                "query": n.query,
                "language": n.language,
                "time_sensitive": n.time_sensitive,
                "translated": [list(p) for p in n.translated],
                "warnings": list(n.warnings),
            },
            ensure_ascii=False,
            indent=2,
        )
        + "\n"
    )
    return 0


def _stream(args: argparse.Namespace, path: str, body: dict) -> int:
    url = args.url.rstrip("/") + path
    event = ""
    try:
        with httpx.stream(
            "POST", url, json=body, timeout=httpx.Timeout(10.0, read=300.0), trust_env=False
        ) as resp:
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
                    elif event == "normalized":
                        sys.stderr.write(
                            f"[query: {data['query']!r} language={data['language']} "
                            f"time_sensitive={data['time_sensitive']}]\n"
                        )
                    elif event == "sources":
                        for s in data["sources"]:
                            sys.stderr.write(
                                f"[{s['n']}] {s['title'] or s['host']} ({s['host']}) "
                                f"published={s['published'] or 'undated'} {s['mode']} {s['url']}\n"
                            )
                    elif event == "warning":
                        sys.stderr.write(f"WARNING {data['code']}: {data['message']}\n")
                    elif event == "grounding":
                        sys.stderr.write(f"[grounding: {data}]\n")
                    elif event == "error":
                        sys.stderr.write(f"\nerror: {data['code']}: {data['message']}\n")
                        return 1
    except httpx.HTTPError as exc:
        sys.stderr.write(f"cannot reach the hub at {args.url}: {type(exc).__name__}\n")
        return 1
    return 0


def _call(args: argparse.Namespace, method: str, path: str, body: dict | None = None) -> Any:
    url = args.url.rstrip("/") + path
    try:
        response = httpx.request(
            method, url, json=body if body is not None else {}, timeout=60.0, trust_env=False
        )
    except httpx.HTTPError as exc:
        sys.stderr.write(f"cannot reach the hub at {args.url}: {type(exc).__name__}\n")
        return None
    if response.status_code >= 400:
        sys.stderr.write(f"error: HTTP {response.status_code}: {response.text[:300]}\n")
        return None
    return response.json()


def _print_records(records: list[dict]) -> None:
    for r in records:
        sys.stdout.write(
            f"[{r['id']}] ({r['kind']}, {r['provenance']}, x{r['mention_count']}) {r['text']}\n"
        )
    if not records:
        sys.stdout.write("(none)\n")


def _memory_hub_command(args: argparse.Namespace) -> int:
    cmd = args.memory_command
    result: Any
    if cmd == "remember":
        result = _call(args, "POST", "/v1/memory/remember", {"text": args.text, "kind": args.kind})
        if result is not None:
            suffix = f" id={result['id']}" if result["id"] is not None else ""
            sys.stdout.write(f"{result['action']}: {result['reason']}{suffix}\n")
    elif cmd == "search":
        result = _call(args, "POST", "/v1/memory/search", {"query": args.query, "k": args.k})
        if result is not None:
            for h in result["hits"]:
                sys.stdout.write(
                    f"[{h['id']}] score={h['score']} via={','.join(h['matched_by'])} "
                    f"sim={h['similarity']} {h['text']}\n"
                )
            if not result["hits"]:
                sys.stdout.write("(no matches)\n")
            if result["degraded"]:
                sys.stdout.write(f"WARNING: lexical-only results: {result['degraded_reason']}\n")
    elif cmd == "list":
        result = _call(args, "GET", "/v1/memory")
        if result is not None:
            _print_records(result["memories"])
    elif cmd == "inbox":
        result = _call(args, "GET", "/v1/memory/inbox")
        if result is not None:
            _print_records(result["pending"])
    elif cmd == "approve":
        result = _call(args, "POST", f"/v1/memory/inbox/{args.id}/approve")
        if result is not None:
            sys.stdout.write(f"approved {args.id}\n")
    elif cmd == "reject":
        result = _call(args, "POST", f"/v1/memory/inbox/{args.id}/reject")
        if result is not None:
            sys.stdout.write(f"rejected {args.id}\n")
    elif cmd == "forget":
        result = _call(args, "DELETE", f"/v1/memory/{args.id}")
        if result is not None:
            sys.stdout.write(f"forgotten {args.id}\n")
    elif cmd == "stats":
        result = _call(args, "GET", "/v1/memory/stats")
        if result is not None:
            sys.stdout.write(json.dumps(result, indent=2) + "\n")
    else:  # export
        result = _call(args, "POST", "/v1/memory/export")
        if result is not None:
            sys.stdout.write(f"wrote {result['path']}\n")
    return 0 if result is not None else 1


def _hub_is_running(url: str) -> bool:
    try:
        return (
            httpx.get(url.rstrip("/") + "/health", timeout=2.0, trust_env=False).status_code == 200
        )
    except httpx.HTTPError:
        return False


def _fetch_model() -> int:
    """The only command that downloads the embedding model; the hub never downloads."""
    from eliza.core.config import load_config
    from eliza.memory.embedding import FastEmbedEmbedder

    config = load_config()
    mem = config.memory
    if mem.embedder != "fastembed":
        sys.stdout.write("memory.embedder is not 'fastembed'; nothing to download.\n")
        return 0
    cache = mem.model_cache_dir or (config.data_dir / "models")
    sys.stdout.write(
        f"downloading {mem.fastembed_model} to {cache} (one-time, needs internet)...\n"
    )
    try:
        embedder = FastEmbedEmbedder(mem.fastembed_model, cache, allow_download=True)
        embedder.embed(["warm-up"])
    except ElizaError as exc:
        sys.stderr.write(f"failed: {exc}\n")
        return 1
    sys.stdout.write(f"ready: {embedder.id} dim={embedder.dim}\n")
    return 0


def _reindex(args: argparse.Namespace) -> int:
    from eliza.core.audit import AuditLog
    from eliza.core.config import load_config
    from eliza.memory import MemoryStore

    if _hub_is_running(args.url):
        sys.stderr.write(
            "the hub is running; stop it first (the hub is the only database writer).\n"
        )
        return 1
    config = load_config()

    async def run() -> int:
        store = MemoryStore.create(config, AuditLog(config.data_dir / "audit.jsonl"))
        await store.open(for_reindex=True)
        try:
            return await store.reindex()
        finally:
            await store.close()

    try:
        count = asyncio.run(run())
    except ElizaError as exc:
        sys.stderr.write(f"reindex failed: {exc}\n")
        return 1
    sys.stdout.write(f"reindexed {count} memories with {config.memory.embedder}\n")
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="eliza")
    sub = parser.add_subparsers(dest="command", required=True)
    doctor = sub.add_parser("doctor", help="check the environment and invariants")
    doctor.add_argument("--deep", action="store_true", help="also resolve dependencies for Windows")
    doctor.add_argument("--providers", action="store_true", help="also check Ollama and key slots")
    doctor.add_argument("--memory", action="store_true", help="also load the local embedding model")
    doctor.add_argument("--web", action="store_true", help="also check web-grounding dependencies")
    serve = sub.add_parser("serve", help="run the hub")
    serve.add_argument("--config", default=None)
    chat = sub.add_parser("chat", help="send one prompt to a running hub and stream the reply")
    chat.add_argument("prompt")
    chat.add_argument("--cloud", action="store_true", help="allow cloud providers (default: local)")
    chat.add_argument("--tier", choices=["fast", "deep"], default="fast")
    chat.add_argument("--url", default="http://127.0.0.1:8765")

    ask = sub.add_parser("ask", help="answer a question from the web with dated citations")
    ask.add_argument("question")
    ask.add_argument("--tier", choices=["fast", "deep"], default="fast")
    ask.add_argument("--url", default="http://127.0.0.1:8765")
    norm = sub.add_parser("normalize", help="show the search query for a Tanglish/English question")
    norm.add_argument("text")

    memory = sub.add_parser("memory", help="manage ELIZA's memory (talks to the running hub)")
    memory.add_argument("--url", default="http://127.0.0.1:8765")
    msub = memory.add_subparsers(dest="memory_command", required=True)
    remember = msub.add_parser("remember", help="add a memory as user-stated")
    remember.add_argument("text")
    remember.add_argument(
        "--kind",
        default="fact",
        choices=["identity", "preference", "project", "study", "fact", "other"],
    )
    search = msub.add_parser("search", help="hybrid (lexical + vector) search")
    search.add_argument("query")
    search.add_argument("-k", type=int, default=None)
    msub.add_parser("list", help="list active memories")
    msub.add_parser("inbox", help="list pending memories awaiting review")
    for name in ("approve", "reject", "forget"):
        item = msub.add_parser(name, help=f"{name} a memory by id")
        item.add_argument("id", type=int)
    msub.add_parser("stats", help="counts by status, kind and provenance")
    msub.add_parser("export", help="write the human-readable MEMORY.md")
    msub.add_parser("fetch-model", help="download the embedding model (one-time, needs internet)")
    msub.add_parser("reindex", help="re-embed everything (hub must be stopped)")
    args = parser.parse_args(argv)

    load_env()

    if args.command == "doctor":
        checks = run_checks(
            deep=args.deep, providers=args.providers, memory=args.memory, web=args.web
        )
        sys.stdout.write(format_report(checks) + "\n")
        return 0 if all(c.ok for c in checks) else 1

    if args.command == "chat":
        return _chat(args)
    if args.command == "ask":
        return _ask(args)
    if args.command == "normalize":
        return _normalize(args)

    if args.command == "memory":
        if args.memory_command == "fetch-model":
            return _fetch_model()
        if args.memory_command == "reindex":
            return _reindex(args)
        return _memory_hub_command(args)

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
