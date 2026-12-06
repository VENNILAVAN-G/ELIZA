"""Phase 3 live smoke: Tanglish normalizer, SSRF guard against real sockets, live web grounding.

Run:  uv run python scripts/smoke_phase3.py            (internet needed for the LIVE section)
      uv run python scripts/smoke_phase3.py --offline  (skips every internet check)

Sections:
  LOCAL  no internet: normalizer, SSRF guard against a real loopback server and real DNS answers
  HUB    real hub process: /v1/normalize, private=true refused, grounded ask refused without consent
  LIVE   real ddgs search, real page fetch + extraction, end-to-end /v1/ask/stream, Gemini fallback

SKIP does not fail the run. The LIVE section is what closes Phase 3; run it online.
Exits non-zero if any check FAILS.
"""

from __future__ import annotations

import argparse
import asyncio
import http.server
import json
import os
import socket
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path

import httpx
import psutil
import yaml

from eliza.core.audit import AuditLog
from eliza.core.config import GroundingConfig
from eliza.core.credentials import get_secret, load_env
from eliza.core.errors import FetchBlocked, SearchUnavailable
from eliza.grounding.extract import extract_page
from eliza.grounding.gemini import GeminiGrounding
from eliza.grounding.normalizer import normalize_query
from eliza.grounding.safe_fetch import SafeFetcher, ip_is_public
from eliza.grounding.search import DdgsSearch
from eliza.privacy.wall import PrivacyWall

results: list[tuple[str, str, str]] = []


def record(name: str, ok: bool, detail: str = "", *, skip: bool = False) -> None:
    status = "SKIP" if skip else ("PASS" if ok else "FAIL")
    results.append((name, status, detail))
    print(f"[{status}] {name} {detail}".rstrip(), flush=True)


def info(text: str) -> None:
    print(f"[INFO] {text}", flush=True)


def free_port() -> int:
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


def kill_tree(proc: subprocess.Popen) -> None:
    try:
        parent = psutil.Process(proc.pid)
        children = parent.children(recursive=True)
    except psutil.NoSuchProcess:
        return
    for child in children:
        child.kill()
    parent.kill()
    proc.wait(timeout=15)


def wait_ready(url: str, timeout: float = 60.0) -> bool:
    deadline = time.time() + timeout
    while time.time() < deadline:
        try:
            if httpx.get(url, timeout=2, trust_env=False).status_code == 200:
                return True
        except httpx.HTTPError:
            time.sleep(0.3)
    return False


def internet_available() -> bool:
    try:
        socket.getaddrinfo("duckduckgo.com", 443)
        return httpx.get("https://duckduckgo.com", timeout=8).status_code < 500
    except (OSError, httpx.HTTPError):
        return False


# ------------------------------------------------------------------ LOCAL


class _Secret(http.server.BaseHTTPRequestHandler):
    hits = 0

    def do_GET(self) -> None:  # noqa: N802
        type(self).hits += 1
        self.send_response(200)
        self.send_header("Content-Type", "text/html")
        self.end_headers()
        self.wfile.write(b"<html><body>INTERNAL-SECRET</body></html>")

    def log_message(self, *_args: object) -> None:
        return


async def local_checks(tmp: Path) -> None:
    golden = {
        "chennai la inniku thangam vilai enna": "Chennai today gold price",
        "kadai paneer recipe": "kadai paneer recipe",
        "இன்று தங்கம் விலை என்ன": "today gold price",
    }
    bad = {
        q: normalize_query(q).query
        for q, want in golden.items()
        if normalize_query(q).query != want
    }
    record("normalizer golden samples", not bad, str(bad) if bad else "")

    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), _Secret)
    port = server.server_address[1]
    threading.Thread(target=server.serve_forever, daemon=True).start()
    audit = AuditLog(tmp / "ssrf-audit.jsonl")
    fetcher = SafeFetcher(GroundingConfig(), PrivacyWall(audit), audit)
    try:
        for label, url in [
            ("loopback server by IP", f"http://127.0.0.1:{port}/"),
            ("loopback server by name", f"http://localhost:{port}/"),
            ("loopback on port 80 by name (real DNS)", "http://localhost/"),
            ("cloud metadata address", "http://169.254.169.254/latest/meta-data/"),
            ("private range", "http://192.168.1.1/"),
            ("CGNAT / Tailscale range", "http://100.100.100.100/"),
            ("IPv6 loopback", "http://[::1]/"),
            ("decimal-encoded loopback", "http://2130706433/"),
            ("file scheme", "file:///C:/Windows/win.ini"),
        ]:
            try:
                await fetcher.fetch(url, private=False)
            except FetchBlocked as exc:
                record(f"SSRF blocked: {label}", True, f"({exc})")
            except Exception as exc:  # noqa: BLE001 - smoke harness reports any other failure
                record(f"SSRF blocked: {label}", False, f"unexpected {type(exc).__name__}: {exc}")
            else:
                record(f"SSRF blocked: {label}", False, "fetch succeeded")
        record(
            "internal server never received a request", _Secret.hits == 0, f"hits={_Secret.hits}"
        )
        raw = (tmp / "ssrf-audit.jsonl").read_text(encoding="utf-8")
        record(
            "blocked fetches are audited without content",
            "grounding.blocked" in raw and "INTERNAL-SECRET" not in raw,
        )
        record(
            "ip policy: public 1.1.1.1 allowed, 10.0.0.1 refused",
            ip_is_public("1.1.1.1") and not ip_is_public("10.0.0.1"),
        )
    finally:
        server.shutdown()
        await fetcher.aclose()


# -------------------------------------------------------------------- HUB


def start_hub(tmp: Path, config_path: Path, data_dir: Path, port: int) -> subprocess.Popen:
    env = {
        **os.environ,
        "ELIZA_CONFIG": str(config_path),
        "ELIZA_PORT": str(port),
        "ELIZA_DATA_DIR": str(data_dir),
        "PYTHONUTF8": "1",
    }
    cmd = [
        sys.executable, "-m", "uvicorn", "eliza.hub.app:create_default_app",
        "--factory", "--host", "127.0.0.1", "--port", str(port), "--log-level", "warning",
    ]  # fmt: skip
    log = (tmp / "hub.log").open("w", encoding="utf-8")
    return subprocess.Popen(cmd, env=env, stdout=log, stderr=subprocess.STDOUT)  # noqa: S603


def sse(base: str, body: dict, timeout: float = 240.0) -> tuple[int, list[tuple[str, dict]]]:
    events: list[tuple[str, dict]] = []
    name = ""
    with httpx.stream(
        "POST", base + "/v1/ask/stream", json=body, timeout=timeout, trust_env=False
    ) as r:
        if r.status_code != 200:
            r.read()
            return r.status_code, events
        for line in r.iter_lines():
            if line.startswith("event:"):
                name = line[6:].strip()
            elif line.startswith("data:"):
                events.append((name, json.loads(line[5:].strip())))
    return 200, events


def hub_checks(tmp: Path, online: bool) -> None:
    data_dir = tmp / "data"
    config_path = tmp / "smoke.yaml"
    config_path.write_text(
        yaml.safe_dump({"data_dir": str(data_dir), "memory": {"enabled": False}}), encoding="utf-8"
    )
    port = free_port()
    base = f"http://127.0.0.1:{port}"
    proc = start_hub(tmp, config_path, data_dir, port)
    try:
        if not wait_ready(base + "/health"):
            record("hub starts", False, (tmp / "hub.log").read_text(encoding="utf-8")[-400:])
            return
        record("hub starts", True)
        r = httpx.post(
            base + "/v1/normalize", json={"text": "inniku thangam vilai enna"}, trust_env=False
        )
        record(
            "/v1/normalize",
            r.status_code == 200 and r.json()["query"] == "today gold price",
            r.text[:120],
        )
        r = httpx.post(base + "/v1/ask/stream", json={"question": "gold price"}, trust_env=False)
        record(
            "ask refused without private=false (403)", r.status_code == 403, f"HTTP {r.status_code}"
        )
        r = httpx.post(
            base + "/v1/ask/stream", json={"question": "x", "private": True}, trust_env=False
        )
        record("ask refused with private=true (403)", r.status_code == 403, f"HTTP {r.status_code}")
        audit = (data_dir / "audit.jsonl").read_text(encoding="utf-8")
        record("refusals are audited", "privacy.blocked" in audit)
        if not online:
            record("live: end-to-end /v1/ask/stream", False, "offline", skip=True)
            return
        for question in ("what is the python programming language", "inniku thangam vilai enna"):
            status, events = sse(base, {"question": question, "private": False})
            names = [n for n, _ in events]
            norm = next((d for n, d in events if n == "normalized"), {})
            info(f"query {question!r} -> {norm.get('query')!r} ({norm.get('language')})")
            sources = next((d["sources"] for n, d in events if n == "sources"), [])
            for s in sources:
                info(
                    f"  [{s['n']}] {s['host']} published={s['published'] or 'undated'} {s['mode']}"
                )
            for n, d in events:
                if n == "warning":
                    info(f"  warning {d['code']}: {d['message']}")
            if not sources:
                err = next((d for n, d in events if n == "error"), {})
                record(f"live ask: {question!r}", False, f"no sources; error={err}")
                continue
            pages = sum(1 for s in sources if s["mode"] == "page")
            record(
                f"live ask sources: {question!r}", True, f"{len(sources)} sources, {pages} pages"
            )
            if "done" in names:
                text = "".join(d["text"] for n, d in events if n == "token")
                grounding = next((d for n, d in events if n == "grounding"), {})
                info(f"  answer: {text[:300]!r}")
                record(
                    f"live ask answer + citations: {question!r}",
                    bool(text),
                    f"grounding={grounding}",
                )
            else:
                err = next((d for n, d in events if n == "error"), {})
                record(
                    f"live ask answer: {question!r}",
                    False,
                    f"synthesis unavailable ({err.get('code')}): start Ollama or set a key",
                    skip=True,
                )
    finally:
        kill_tree(proc)


# ------------------------------------------------------------------- LIVE


async def live_checks(tmp: Path) -> None:
    audit = AuditLog(tmp / "live-audit.jsonl")
    wall = PrivacyWall(audit)
    cfg = GroundingConfig()
    search = DdgsSearch(cfg, wall)
    try:
        hits = await search.search(
            "python programming language", news=False, timelimit=None, private=False
        )
    except SearchUnavailable as exc:
        record("live ddgs search", False, f"{exc} (ddgs can rate-limit; retry later)")
        hits = []
    else:
        record("live ddgs search", bool(hits), f"{len(hits)} hits")
    fetcher = SafeFetcher(cfg, wall, audit)
    try:
        fetched = 0
        for hit in hits[:3]:
            try:
                page = await fetcher.fetch(hit.url, private=False)
            except Exception as exc:  # noqa: BLE001 - report and continue with the next hit
                info(f"fetch {hit.url[:60]} failed: {type(exc).__name__}: {exc}")
                continue
            extracted = extract_page(page.html, max_chars=cfg.max_excerpt_chars)
            date = extracted.published if extracted else None
            info(f"{hit.url[:60]} -> {len(page.html)} bytes, text={bool(extracted)}, date={date}")
            fetched += 1 if extracted else 0
        record(
            "live fetch + extraction through the SSRF guard",
            fetched >= 1,
            f"{fetched}/3 pages extracted",
        )
        try:
            await fetcher.fetch("https://example.com/", private=True)
        except Exception as exc:  # noqa: BLE001
            record(
                "private fetch refused by PrivacyWall",
                type(exc).__name__ == "PrivacyViolation",
                type(exc).__name__,
            )
        else:
            record("private fetch refused by PrivacyWall", False, "fetched")
    finally:
        await fetcher.aclose()
    if get_secret(cfg.gemini_api_key_env):
        gem = GeminiGrounding(cfg, wall)
        try:
            answer = await gem.answer("What is the latest stable version of Python?", private=False)
            info(f"gemini: {str(answer.text)[:200]!r}; sources={[s.host for s in answer.sources]}")
            record(
                "live Gemini native grounding",
                bool(answer.text),
                f"{len(answer.sources)} sources (redirect URIs, undated)",
            )
        except Exception as exc:  # noqa: BLE001
            record("live Gemini native grounding", False, f"{type(exc).__name__}: {exc}")
        finally:
            await gem.aclose()
    else:
        record("live Gemini native grounding", False, "GEMINI_API_KEY not set", skip=True)


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--offline", action="store_true")
    args = parser.parse_args()
    load_env()
    for var in ("NO_PROXY", "no_proxy"):
        os.environ[var] = ",".join(filter(None, [os.environ.get(var), "127.0.0.1,localhost,::1"]))
    online = not args.offline and internet_available()
    if not online:
        info("internet checks will be SKIPPED (offline flag or no connectivity)")
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmpdir:
        tmp = Path(tmpdir)
        asyncio.run(local_checks(tmp))
        hub_checks(tmp, online)
        if online:
            asyncio.run(live_checks(tmp))
        else:
            record("live search/fetch/Gemini", False, "offline", skip=True)
    passed = sum(1 for _, s, _ in results if s == "PASS")
    skipped = sum(1 for _, s, _ in results if s == "SKIP")
    failed = [n for n, s, _ in results if s == "FAIL"]
    print(
        f"\n{passed} passed, {skipped} skipped, {len(failed)} failed"
        + ("" if online else "  [OFFLINE: does not close Phase 3]")
    )
    for name in failed:
        print(f"  FAILED: {name}")
    return 1 if failed else 0


if __name__ == "__main__":
    raise SystemExit(main())
