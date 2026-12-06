"""``eliza doctor``: environment and invariant checks."""

from __future__ import annotations

import os
import re
import shutil
import subprocess
import sys
from dataclasses import dataclass
from pathlib import Path

import httpx

from eliza.core.audit import AuditLog
from eliza.core.config import ElizaConfig, load_config
from eliza.core.credentials import get_secret
from eliza.core.errors import ConfigError

MIN_NODE = (20, 19, 0)  # Vite requirement


@dataclass(frozen=True)
class Check:
    name: str
    ok: bool
    detail: str


def _version_of(executable: str) -> str | None:
    try:
        out = subprocess.run(  # noqa: S603
            [executable, "--version"], capture_output=True, text=True, timeout=15, check=False
        )
    except (OSError, subprocess.SubprocessError):
        return None
    return out.stdout.strip() or None


def check_python() -> Check:
    major_minor = sys.version_info[:2]
    return Check("python", major_minor == (3, 13), f"running {sys.version.split()[0]}, need 3.13")


def check_uv() -> Check:
    path = shutil.which("uv")
    return Check("uv", path is not None, path or "uv not found on PATH")


def check_utf8() -> Check:
    ok = sys.flags.utf8_mode == 1 or os.environ.get("PYTHONUTF8") == "1"
    return Check("PYTHONUTF8", ok, "UTF-8 mode on" if ok else "set PYTHONUTF8=1")


def check_node() -> Check:
    node = shutil.which("node")
    if not node:
        return Check("node", False, "node not found on PATH (needed for the React PWA)")
    version = _version_of(node) or ""
    match = re.match(r"v(\d+)\.(\d+)\.(\d+)", version)
    if not match:
        return Check("node", False, f"cannot parse node version {version!r}")
    parsed = tuple(int(part) for part in match.groups())
    return Check("node", parsed >= MIN_NODE, f"{version} (need >= v20.19.0)")


def check_npm() -> Check:
    npm = shutil.which("npm")
    version = _version_of(npm) if npm else None
    return Check("npm", version is not None, version or "npm not found on PATH")


def check_data_dir(config: ElizaConfig) -> Check:
    try:
        config.data_dir.mkdir(parents=True, exist_ok=True)
        probe = config.data_dir / ".doctor_probe"
        probe.write_text("ok", encoding="utf-8")
        probe.unlink()
    except OSError as exc:
        return Check("data_dir", False, f"{config.data_dir} not writable: {exc}")
    return Check("data_dir", True, str(config.data_dir))


def check_audit(config: ElizaConfig) -> Check:
    result = AuditLog(config.data_dir / "audit.jsonl").verify()
    detail = f"{result.records} records" if result.ok else (result.error or "invalid")
    return Check("audit_chain", result.ok, detail)


def check_wheels(project_root: Path) -> Check:
    """Resolve the full dependency set for Windows / Python 3.13, wheels only."""
    uv = shutil.which("uv")
    if not uv:
        return Check("wheels", False, "uv not found")
    cmd = [
        uv, "pip", "compile", "pyproject.toml", "--extra", "dev",
        "--python-platform", "windows", "--python-version", "3.13",
        "--only-binary", ":all:", "-q",
    ]  # fmt: skip
    try:
        out = subprocess.run(  # noqa: S603
            cmd, cwd=project_root, capture_output=True, text=True, timeout=300, check=False
        )
    except (OSError, subprocess.SubprocessError) as exc:
        return Check("wheels", False, f"could not run uv: {exc}")
    ok = out.returncode == 0
    return Check("wheels", ok, "all dependencies resolve to wheels" if ok else out.stderr[-300:])


def check_ollama(config: ElizaConfig) -> Check:
    """The local fallback must be reachable and have its model pulled."""
    spec = next((p for p in config.router.providers if p.kind == "ollama"), None)
    if spec is None:
        return Check("ollama", False, "no ollama provider configured")
    model = spec.model_for("fast")
    url = spec.base_url.rstrip("/") + "/api/tags"
    try:
        response = httpx.get(url, timeout=3.0, trust_env=False)  # never via a proxy
        response.raise_for_status()
        names = {m.get("name", "") for m in response.json().get("models", [])}
    except (httpx.HTTPError, ValueError) as exc:
        return Check(
            "ollama", False, f"cannot reach {url}: {type(exc).__name__} (run: ollama serve)"
        )
    present = model in names or f"{model}:latest" in names
    detail = f"{model} available" if present else f"model missing: run `ollama pull {model}`"
    return Check("ollama", present, detail)


def check_provider_keys(config: ElizaConfig) -> Check:
    """Informational: cloud providers without a key are skipped by the router, not an error."""
    parts = []
    for spec in config.router.providers:
        if spec.local or not spec.enabled:
            continue
        has = bool(spec.api_key_env and get_secret(spec.api_key_env))
        parts.append(f"{spec.name}={'set' if has else 'not set (skipped)'}")
    return Check("provider_keys", True, ", ".join(parts) or "no cloud providers")


def check_sqlite_vec() -> Check:
    """sqlite-vec must load into this Python's sqlite3, and FTS5 must be compiled in."""
    import sqlite3

    import sqlite_vec

    conn = sqlite3.connect(":memory:")
    try:
        try:
            conn.enable_load_extension(True)
            sqlite_vec.load(conn)
            conn.enable_load_extension(False)
        except (AttributeError, sqlite3.Error) as exc:
            return Check("sqlite_vec", False, f"cannot load sqlite-vec: {exc}")
        version = conn.execute("SELECT vec_version()").fetchone()[0]
        try:
            conn.execute("CREATE VIRTUAL TABLE t USING fts5(x)")
        except sqlite3.Error:
            return Check("sqlite_vec", False, f"sqlite-vec {version} loaded but FTS5 is missing")
        return Check("sqlite_vec", True, f"sqlite-vec {version}, FTS5 available")
    finally:
        conn.close()


def check_embedder(config: ElizaConfig) -> Check:
    """Loads the local embedding model from cache (never downloads) and embeds one sentence."""
    from eliza.core.errors import EmbedderUnavailable
    from eliza.memory.embedding import build_embedder

    try:
        embedder = build_embedder(config.memory, config.data_dir)
        vector = embedder.embed(["doctor check sentence"])[0]
    except EmbedderUnavailable as exc:
        return Check("embedder", False, str(exc)[:300])
    return Check("embedder", len(vector) == embedder.dim, f"{embedder.id} dim={embedder.dim}")


def check_grounding() -> Check:
    """Web-grounding dependencies import, the SSRF guard blocks a canary set, normalizer works."""
    import trafilatura  # noqa: F401
    from ddgs import DDGS  # noqa: F401

    from eliza.core.errors import FetchBlocked
    from eliza.grounding.normalizer import normalize_query
    from eliza.grounding.safe_fetch import check_url_syntax, ip_is_public

    for url in ("file:///etc/passwd", "http://user:pw@example.com/", "http://example.com:8080/"):
        try:
            check_url_syntax(url)
        except FetchBlocked:
            continue
        return Check("grounding", False, f"fetch guard accepted {url}")
    if any(ip_is_public(a) for a in ("127.0.0.1", "10.0.0.1", "169.254.169.254", "100.64.0.1")):
        return Check("grounding", False, "ip policy accepted a non-public address")
    if normalize_query("inniku thangam vilai enna").query != "today gold price":
        return Check("grounding", False, "normalizer self-test failed")
    return Check(
        "grounding", True, "ddgs + trafilatura import; fetch guard and normalizer self-test ok"
    )


def run_checks(
    config: ElizaConfig | None = None,
    *,
    deep: bool = False,
    providers: bool = False,
    memory: bool = False,
    web: bool = False,
    project_root: Path | None = None,
) -> list[Check]:
    results: list[Check] = []
    try:
        cfg = config or load_config()
        results.append(Check("config", True, "loaded"))
    except ConfigError as exc:
        return [Check("config", False, str(exc)[:300])]
    results += [check_python(), check_uv(), check_utf8(), check_node(), check_npm()]
    results += [check_data_dir(cfg), check_audit(cfg), check_sqlite_vec()]
    if deep:
        results.append(check_wheels(project_root or Path.cwd()))
    if providers:
        results += [check_ollama(cfg), check_provider_keys(cfg)]
    if memory:
        results.append(check_embedder(cfg))
    if web:
        results.append(check_grounding())
    return results


def format_report(checks: list[Check]) -> str:
    lines = [f"[{'PASS' if c.ok else 'FAIL'}] {c.name}: {c.detail}" for c in checks]
    failed = sum(1 for c in checks if not c.ok)
    lines.append(f"{len(checks) - failed}/{len(checks)} checks passed")
    return "\n".join(lines)
