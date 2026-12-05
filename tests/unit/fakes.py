"""Shared test doubles: scripted HTTP transport, SSE/NDJSON builders, router factory."""

from __future__ import annotations

import json
from collections.abc import Callable
from pathlib import Path
from typing import Any

import httpx

from eliza.core.audit import AuditLog
from eliza.core.config import ProviderSpec, RouterConfig
from eliza.privacy.wall import PrivacyWall, build_client
from eliza.router import Router

ALPHA = "alpha.example"
BETA = "beta.example"
LOCAL = "127.0.0.1"


def specs() -> list[ProviderSpec]:
    return [
        ProviderSpec(
            name="alpha",
            kind="openai_compat",
            base_url=f"https://{ALPHA}/v1",
            api_key_env="ALPHA_KEY",
            models={"fast": "a-fast", "deep": "a-deep"},
        ),
        ProviderSpec(
            name="beta",
            kind="openai_compat",
            base_url=f"https://{BETA}/v1",
            api_key_env="BETA_KEY",
            models={"fast": "b-fast"},
        ),
        ProviderSpec(
            name="local",
            kind="ollama",
            base_url=f"http://{LOCAL}:11434",
            local=True,
            models={"fast": "q-local"},
        ),
    ]


def sse_body(pieces: list[str], finish: str | None = "stop", done: bool = True) -> bytes:
    lines = [": keepalive comment"]
    for piece in pieces:
        chunk = {"choices": [{"delta": {"content": piece}, "finish_reason": None}]}
        lines.append("data: " + json.dumps(chunk))
        lines.append("")
    if finish is not None:
        lines.append("data: " + json.dumps({"choices": [{"delta": {}, "finish_reason": finish}]}))
        lines.append("")
    if done:
        lines.append("data: [DONE]")
        lines.append("")
    return "\n".join(lines).encode()


def ollama_body(pieces: list[str], done_reason: str | None = "stop") -> bytes:
    lines = [
        json.dumps({"message": {"role": "assistant", "content": p}, "done": False}) for p in pieces
    ]
    if done_reason is not None:
        lines.append(
            json.dumps({"message": {"content": ""}, "done": True, "done_reason": done_reason})
        )
    return ("\n".join(lines) + "\n").encode()


def ok_sse(pieces: list[str], finish: str | None = "stop", done: bool = True) -> httpx.Response:
    return httpx.Response(200, content=sse_body(pieces, finish, done))


def ok_ollama(pieces: list[str], done_reason: str | None = "stop") -> httpx.Response:
    return httpx.Response(200, content=ollama_body(pieces, done_reason))


class BrokenStream(httpx.AsyncByteStream):
    """Yields some bytes, then fails like a dropped connection."""

    def __init__(self, first: bytes) -> None:
        self._first = first

    async def __aiter__(self):
        yield self._first
        raise httpx.ReadError("connection dropped")


class Script:
    """A scripted transport: one queue of responses per host. Unexpected requests fail loudly."""

    def __init__(self, queues: dict[str, list[Any]]) -> None:
        self.queues = {host: list(items) for host, items in queues.items()}
        self.requests: list[httpx.Request] = []

    async def __call__(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        queue = self.queues.get(request.url.host, [])
        if not queue:
            raise AssertionError(f"unexpected request to {request.url.host}")
        item = queue.pop(0)
        if isinstance(item, Exception):
            raise item
        return item(request) if callable(item) else item

    def hosts(self) -> list[str]:
        return [r.url.host for r in self.requests]

    def bodies(self, host: str) -> list[dict[str, Any]]:
        return [json.loads(r.content) for r in self.requests if r.url.host == host]


KEYS = {"ALPHA_KEY": "key-a", "BETA_KEY": "key-b"}


def make_router(
    tmp_path: Path,
    script: Script,
    *,
    chain: list[str] | None = None,
    keys: dict[str, str] | None = None,
    clock: Callable[[], float] | None = None,
    **router_kwargs: Any,
) -> tuple[Router, AuditLog]:
    audit = AuditLog(tmp_path / "audit.jsonl")
    config = RouterConfig(
        chain=chain or ["alpha", "beta", "local"],
        providers=specs(),
        **router_kwargs,
    )
    wall = PrivacyWall(audit)
    client = build_client(wall, transport=httpx.MockTransport(script))
    kwargs: dict[str, Any] = {
        "client": client,
        "secret_getter": (keys if keys is not None else KEYS).get,
    }
    if clock is not None:
        kwargs["clock"] = clock
    return Router(config, wall, audit, **kwargs), audit


def audit_events(audit: AuditLog) -> list[str]:
    return [json.loads(line)["event"] for line in audit.path.read_text("utf-8").splitlines()]
