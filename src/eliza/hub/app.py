"""Phase 0 hub application: health endpoint, Host/Origin validation, security headers."""

from __future__ import annotations

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from urllib.parse import urlsplit

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse, Response

from eliza import __version__
from eliza.core.audit import AuditLog
from eliza.core.config import ElizaConfig, load_config
from eliza.core.errors import AuditChainError

# Nonce-based script policy is added with the PWA in Phase 4; until then no inline script.
CSP = (
    "default-src 'self'; script-src 'self'; style-src 'self'; img-src 'self' data:; "
    "connect-src 'self'; frame-ancestors 'none'; base-uri 'none'; form-action 'self'"
)
SECURITY_HEADERS = {
    "Content-Security-Policy": CSP,
    "X-Content-Type-Options": "nosniff",
    "X-Frame-Options": "DENY",
    "Referrer-Policy": "no-referrer",
    "Cache-Control": "no-store",
}


def _hostname(host_header: str) -> str:
    return (urlsplit("//" + host_header).hostname or "").lower()


def create_app(config: ElizaConfig, audit: AuditLog | None = None) -> FastAPI:
    audit_log = audit or AuditLog(config.data_dir / "audit.jsonl")
    allowed = config.hub.allowed_hosts()

    @asynccontextmanager
    async def lifespan(_app: FastAPI) -> AsyncIterator[None]:
        result = audit_log.verify()
        if not result.ok:
            raise AuditChainError(result.error or "audit chain invalid")
        audit_log.append("hub.start", {"version": __version__})
        yield
        audit_log.append("hub.stop", {})

    app = FastAPI(title="ELIZA Hub", version=__version__, lifespan=lifespan)

    def _deny(reason: str, request: Request) -> JSONResponse:
        audit_log.append(
            "http.denied",
            {
                "reason": reason,
                "host": request.headers.get("host", "")[:100],
                "origin": request.headers.get("origin", "")[:100],
                "path": request.url.path[:200],
            },
        )
        return JSONResponse(
            {"error": "forbidden", "reason": reason}, status_code=403, headers=SECURITY_HEADERS
        )

    @app.middleware("http")
    async def guard(request: Request, call_next) -> Response:
        if _hostname(request.headers.get("host", "")) not in allowed:
            return _deny("host_not_allowed", request)
        origin = request.headers.get("origin")
        if origin is not None and (urlsplit(origin).hostname or "").lower() not in allowed:
            return _deny("origin_not_allowed", request)
        response = await call_next(request)
        for name, value in SECURITY_HEADERS.items():
            response.headers[name] = value
        return response

    @app.get("/health")
    async def health() -> dict:
        result = audit_log.verify()
        return {
            "status": "ok" if result.ok else "degraded",
            "version": __version__,
            "audit_ok": result.ok,
            "audit_records": result.records,
        }

    return app


def create_default_app() -> FastAPI:
    """Factory for ``uvicorn --factory``; configuration comes from ELIZA_* environment variables."""
    return create_app(load_config())
