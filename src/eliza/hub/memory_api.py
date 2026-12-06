"""Memory HTTP API. Memory is personal data: this API is loopback-only and unauthenticated until
Phase 4 device tokens exist. Memory text is returned to the caller but never written to audit.

Callers may only add memories as ``user_stated``. Inferred and untrusted-derived proposals are
made in-process by trusted code and land in the review inbox; they are not exposed here.
"""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel, ConfigDict, Field

from eliza.core.errors import MemoryNotFound
from eliza.memory import Candidate, Kind, MemoryRecord, MemoryStore, Provenance, SearchHit


class RememberBody(BaseModel):
    model_config = ConfigDict(extra="forbid")

    text: str = Field(min_length=1, max_length=20000)
    kind: Kind = Kind.FACT


class SearchBody(BaseModel):
    model_config = ConfigDict(extra="forbid")

    query: str = Field(min_length=1, max_length=500)
    k: int | None = Field(default=None, ge=1, le=200)


def record_json(r: MemoryRecord) -> dict[str, Any]:
    return {
        "id": r.id,
        "text": r.text,
        "kind": r.kind.value,
        "provenance": r.provenance.value,
        "status": r.status.value,
        "mention_count": r.mention_count,
        "created_at": r.created_at,
        "updated_at": r.updated_at,
    }


def hit_json(h: SearchHit) -> dict[str, Any]:
    return {
        **record_json(h.record),
        "score": round(h.score, 6),
        "matched_by": list(h.matched_by),
        "lexical_rank": h.lexical_rank,
        "vector_rank": h.vector_rank,
        "similarity": None if h.similarity is None else round(h.similarity, 4),
    }


def build_memory_router() -> APIRouter:
    api = APIRouter(prefix="/v1/memory")

    def store_of(request: Request) -> MemoryStore:
        store = getattr(request.app.state, "memory", None)
        if store is None:
            reason = getattr(request.app.state, "memory_error", "memory is disabled")
            raise HTTPException(status_code=503, detail=f"memory unavailable: {reason}")
        return store

    @api.post("/remember")
    async def remember(request: Request, body: RememberBody) -> dict[str, Any]:
        decision = await store_of(request).submit(
            Candidate(body.text, body.kind, Provenance.USER_STATED, "api")
        )
        return {
            "action": decision.action.value,
            "reason": decision.reason,
            "id": decision.memory_id,
            "similarity": decision.similarity,
        }

    @api.post("/search")
    async def search(request: Request, body: SearchBody) -> dict[str, Any]:
        result = await store_of(request).search(body.query, body.k)
        return {
            "hits": [hit_json(h) for h in result.hits],
            "degraded": result.degraded,
            "degraded_reason": result.degraded_reason,
        }

    @api.get("")
    async def list_active(request: Request, limit: int = 100, offset: int = 0) -> dict[str, Any]:
        records = await store_of(request).list_active(limit, offset)
        return {"memories": [record_json(r) for r in records]}

    @api.get("/inbox")
    async def inbox(request: Request) -> dict[str, Any]:
        return {"pending": [record_json(r) for r in await store_of(request).inbox()]}

    @api.post("/inbox/{memory_id}/approve")
    async def approve(request: Request, memory_id: int) -> dict[str, Any]:
        try:
            return record_json(await store_of(request).approve(memory_id))
        except MemoryNotFound as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc

    @api.post("/inbox/{memory_id}/reject")
    async def reject(request: Request, memory_id: int) -> dict[str, Any]:
        try:
            await store_of(request).forget(memory_id, pending_only=True)
        except MemoryNotFound as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        return {"rejected": memory_id}

    @api.delete("/{memory_id}")
    async def forget(request: Request, memory_id: int) -> dict[str, Any]:
        try:
            await store_of(request).forget(memory_id)
        except MemoryNotFound as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        return {"forgotten": memory_id}

    @api.get("/{memory_id}/provenance")
    async def provenance(request: Request, memory_id: int) -> dict[str, Any]:
        return {"events": await store_of(request).provenance(memory_id)}

    @api.get("/stats")
    async def stats(request: Request) -> dict[str, Any]:
        return await store_of(request).stats()

    @api.post("/export")
    async def export(request: Request) -> dict[str, Any]:
        path = await store_of(request).export_markdown()
        return {"path": str(path)}

    return api
