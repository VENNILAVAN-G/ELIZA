"""PrivacyWall: private chats never leave the local machine.

Enforcement has three independent layers:
1. Router eligibility: non-local providers are not candidates for a private request.
2. Router pre-flight: ``require`` re-checks before any provider is called.
3. Transport: ``WallTransport`` sits under every provider HTTP call and refuses any non-loopback
   destination unless the request is explicitly marked non-private. A request that carries no
   privacy marker is treated as private (fail closed).
"""

from __future__ import annotations

import httpx

from eliza.core.audit import AuditLog
from eliza.core.config import ProviderSpec
from eliza.core.errors import PrivacyViolation
from eliza.core.net import is_loopback_host

EXT_PRIVATE = "eliza_private"


class PrivacyWall:
    def __init__(self, audit: AuditLog | None = None) -> None:
        self._audit = audit

    @staticmethod
    def permits(spec: ProviderSpec, *, private: bool) -> bool:
        return spec.local or not private

    def require(self, spec: ProviderSpec, *, private: bool) -> None:
        if not self.permits(spec, private=private):
            self._record("provider", spec.name)
            raise PrivacyViolation(f"private request may not use non-local provider {spec.name!r}")

    def require_internet(self, *, private: bool, purpose: str) -> None:
        """Call-boundary check for code that owns its own sockets (search libraries, fetchers)."""
        if private:
            self._record("internet", purpose[:100])
            raise PrivacyViolation(f"private request may not use the internet ({purpose})")

    def authorize_host(self, host: str, *, private: bool) -> None:
        if private and not is_loopback_host(host):
            self._record("host", host[:100])
            raise PrivacyViolation("private request may not contact a non-loopback host")

    def _record(self, kind: str, target: str) -> None:
        if self._audit is not None:
            self._audit.append("privacy.blocked", {"kind": kind, "target": target})


class WallTransport(httpx.AsyncBaseTransport):
    """Wraps a transport and enforces the wall on every outgoing request."""

    def __init__(self, inner: httpx.AsyncBaseTransport, wall: PrivacyWall) -> None:
        self._inner = inner
        self._wall = wall

    async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
        marker = request.extensions.get(EXT_PRIVATE, True)
        private = marker if isinstance(marker, bool) else True
        self._wall.authorize_host(request.url.host, private=private)
        return await self._inner.handle_async_request(request)

    async def aclose(self) -> None:
        await self._inner.aclose()


def build_client(
    wall: PrivacyWall,
    *,
    transport: httpx.AsyncBaseTransport | None = None,
    connect_timeout: float = 5.0,
    read_timeout: float = 60.0,
) -> httpx.AsyncClient:
    inner = transport or httpx.AsyncHTTPTransport()
    return httpx.AsyncClient(
        transport=WallTransport(inner, wall),
        timeout=httpx.Timeout(connect=connect_timeout, read=read_timeout, write=10.0, pool=5.0),
    )
