"""Phase 0 live smoke: real uvicorn process, real sockets, real files, real doctor run.

Run: ``uv run python scripts/smoke_phase0.py``. Exits non-zero on any failure.
"""

from __future__ import annotations

import os
import socket
import subprocess
import sys
import tempfile
import time
from pathlib import Path

import httpx
import psutil

from eliza.core.audit import AuditLog
from eliza.core.config import load_config
from eliza.core.errors import ConfigError
from eliza.doctor import format_report, run_checks

results: list[tuple[str, bool, str]] = []


def record(name: str, ok: bool, detail: str = "") -> None:
    results.append((name, ok, detail))
    print(f"[{'PASS' if ok else 'FAIL'}] {name} {detail}".rstrip())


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


def wait_ready(url: str, timeout: float = 30.0) -> bool:
    deadline = time.time() + timeout
    while time.time() < deadline:
        try:
            if httpx.get(url, timeout=2).status_code == 200:
                return True
        except httpx.HTTPError:
            time.sleep(0.3)
    return False


def main() -> int:
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
        data_dir = Path(tmp) / "data"
        port = free_port()
        env = {
            **os.environ,
            "ELIZA_HOST": "127.0.0.1",
            "ELIZA_PORT": str(port),
            "ELIZA_DATA_DIR": str(data_dir),
            "PYTHONUTF8": "1",
        }
        cmd = [
            sys.executable, "-m", "uvicorn", "eliza.hub.app:create_default_app",
            "--factory", "--host", "127.0.0.1", "--port", str(port), "--log-level", "warning",
        ]  # fmt: skip
        proc = subprocess.Popen(cmd, env=env)  # noqa: S603
        base = f"http://127.0.0.1:{port}"
        try:
            up = wait_ready(f"{base}/health")
            record("hub starts and /health answers", up)
            if up:
                body = httpx.get(f"{base}/health", timeout=5).json()
                record("health reports audit chain ok", body.get("audit_ok") is True, str(body))
                bad_host = httpx.get(f"{base}/health", headers={"Host": "evil.example"}, timeout=5)
                record("bad Host rejected with 403", bad_host.status_code == 403)
                bad_origin = httpx.get(
                    f"{base}/health", headers={"Origin": "https://evil.example"}, timeout=5
                )
                record("bad Origin rejected with 403", bad_origin.status_code == 403)
                ok_head = httpx.get(f"{base}/health", timeout=5).headers
                record(
                    "security headers present",
                    "frame-ancestors 'none'" in ok_head.get("content-security-policy", ""),
                )
                lan_ip = _lan_ip()
                if lan_ip:
                    try:
                        httpx.get(f"http://{lan_ip}:{port}/health", timeout=3)
                        record("hub not reachable on non-loopback interface", False, lan_ip)
                    except httpx.HTTPError:
                        record("hub not reachable on non-loopback interface", True, lan_ip)
                else:
                    record("hub not reachable on non-loopback interface", True, "no LAN IP found")
        finally:
            kill_tree(proc)

        audit = AuditLog(data_dir / "audit.jsonl")
        verified = audit.verify()
        record("audit chain valid after real run", verified.ok, f"{verified.records} records")
        events = [line for line in (data_dir / "audit.jsonl").read_text("utf-8").splitlines()]
        record("denials were audited", sum('"http.denied"' in line for line in events) >= 2)

        path = data_dir / "audit.jsonl"
        path.write_text(path.read_text("utf-8").replace("hub.start", "hub.evil"), "utf-8")
        record("tampering detected", not audit.verify().ok)

        try:
            load_config(env={"ELIZA_HOST": "0.0.0.0"})  # noqa: S104
            record("0.0.0.0 bind refused", False)
        except ConfigError:
            record("0.0.0.0 bind refused", True)

        if psutil.virtual_memory().available < 256 * 1024 * 1024:
            record("memory headroom", False, "less than 256 MB available")

    print("\n--- eliza doctor ---")
    checks = run_checks(deep=False)
    print(format_report(checks))
    record("doctor passes", all(c.ok for c in checks))

    failed = [name for name, ok, _ in results if not ok]
    print(f"\n{len(results) - len(failed)}/{len(results)} smoke checks passed")
    return 1 if failed else 0


def _lan_ip() -> str | None:
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sock:
            sock.connect(("10.255.255.255", 1))
            ip = sock.getsockname()[0]
    except OSError:
        return None
    return None if ip.startswith("127.") else ip


if __name__ == "__main__":
    raise SystemExit(main())
