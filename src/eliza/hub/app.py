"""Hub application: health, chat streaming, router status, Host/Origin validation, headers."""

from __future__ import annotations

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from urllib.parse import urlsplit

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse, Response

from eliza import __version__
from eliza.core.audit import AuditLog
from eliza.core.config import ElizaConfig, load_config
from eliza.core.errors import AuditChainError, ElizaError, MemoryStoreError
from eliza.grounding import build_pipeline
from eliza.grounding.pipeline import GroundingPipeline
from eliza.hub.ask_api import build_ask_router
from eliza.hub.chat import RouterLike, StreamManager, build_chat_router
from eliza.hub.memory_api import build_memory_router
from eliza.memory import MemoryStore
from eliza.privacy.wall import PrivacyWall
from eliza.router.router import Router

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
_BODY_METHODS = {"POST", "PUT", "PATCH"}


def _hostname(host_header: str) -> str:
    return (urlsplit("//" + host_header).hostname or "").lower()


def create_app(
    config: ElizaConfig,
    audit: AuditLog | None = None,
    *,
    router: RouterLike | None = None,
    memory: MemoryStore | None = None,
    grounding: GroundingPipeline | None = None,
) -> FastAPI:
    audit_log = audit or AuditLog(config.data_dir / "audit.jsonl")
    allowed = config.hub.allowed_hosts()
    owned_router = router is None
    wall = PrivacyWall(audit_log)
    active_router: RouterLike = router or Router(config.router, wall, audit_log)
    pipeline = grounding
    if pipeline is None and config.grounding.enabled:
        pipeline = build_pipeline(config, wall, audit_log, active_router)
    manager = StreamManager(config, active_router, audit_log)
    owned_memory = memory is None and config.memory.enabled

    @asynccontextmanager
    async def lifespan(_app: FastAPI) -> AsyncIterator[None]:
        result = audit_log.verify()
        if not result.ok:
            raise AuditChainError(result.error or "audit chain invalid")
        audit_log.append("hub.start", {"version": __version__})
        await _start_memory(app)
        yield
        await manager.shutdown()
        store = getattr(app.state, "memory", None)
        if store is not None and (owned_memory or memory is not None):
            await store.close()
        if pipeline is not None:
            await pipeline.aclose()
        if owned_router:
            await active_router.aclose()
        audit_log.append("hub.stop", {})

    async def _start_memory(application: FastAPI) -> None:
        """Memory failing to start must not take chat down: degrade loudly and keep serving."""
        application.state.memory = None
        application.state.memory_error = "memory is disabled"
        store = memory
        try:
            if store is None and config.memory.enabled:
                store = MemoryStore.create(config, audit_log)
            if store is not None:
                await store.open()
                application.state.memory = store
        except ElizaError as exc:
            application.state.memory_error = f"{exc.code}: {str(exc)[:200]}"
            audit_log.append("memory.unavailable", {"code": exc.code})
            if store is not None:
                await store.close()

    app = FastAPI(title="ELIZA Hub", version=__version__, lifespan=lifespan)
    app.state.router = active_router
    app.state.streams = manager
    app.state.memory = None
    app.state.memory_error = "memory not started"
    app.include_router(build_chat_router(config, lambda: manager))
    app.include_router(build_memory_router())
    app.state.grounding = pipeline
    app.include_router(build_ask_router(config, lambda: manager, lambda: pipeline))

    @app.exception_handler(MemoryStoreError)
    async def _memory_error(_request: Request, exc: MemoryStoreError) -> JSONResponse:
        return JSONResponse(
            {"error": exc.code, "message": str(exc)[:300]},
            status_code=503,
            headers=SECURITY_HEADERS,
        )

    def _deny(reason: str, request: Request, status: int = 403) -> JSONResponse:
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
            {"error": "forbidden" if status == 403 else reason, "reason": reason},
            status_code=status,
            headers=SECURITY_HEADERS,
        )

    @app.middleware("http")
    async def guard(request: Request, call_next) -> Response:
        if _hostname(request.headers.get("host", "")) not in allowed:
            return _deny("host_not_allowed", request)
        origin = request.headers.get("origin")
        if origin is not None and (urlsplit(origin).hostname or "").lower() not in allowed:
            return _deny("origin_not_allowed", request)
        if request.method in _BODY_METHODS:
            content_type = request.headers.get("content-type", "").split(";")[0].strip().lower()
            if content_type != "application/json":
                return _deny("unsupported_content_type", request, status=415)
        response = await call_next(request)
        for name, value in SECURITY_HEADERS.items():
            response.headers.setdefault(name, value)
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
    from eliza.core.credentials import load_env

    load_env()
    return create_app(load_config())
