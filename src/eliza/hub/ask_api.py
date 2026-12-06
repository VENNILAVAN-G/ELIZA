"""Grounded-question endpoints: ``POST /v1/ask/stream`` (SSE) and ``POST /v1/normalize``."""

from __future__ import annotations

from collections.abc import Callable
from typing import Literal

from fastapi import APIRouter, HTTPException
from fastapi.responses import JSONResponse, StreamingResponse
from pydantic import BaseModel, ConfigDict, Field

from eliza.core.config import ElizaConfig
from eliza.core.errors import PrivacyViolation
from eliza.grounding.normalizer import normalize_query
from eliza.grounding.pipeline import GroundingPipeline
from eliza.hub.chat import StreamManager
from eliza.router.models import RouterRequest


class AskRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    question: str = Field(min_length=1)
    tier: Literal["fast", "deep"] = "fast"
    private: bool = True  # fail closed: a web question must say private=false explicitly


class NormalizeRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    text: str = Field(min_length=1, max_length=4000)


def build_ask_router(
    config: ElizaConfig,
    get_manager: Callable[[], StreamManager],
    get_pipeline: Callable[[], GroundingPipeline | None],
) -> APIRouter:
    api = APIRouter(prefix="/v1")

    @api.post("/normalize")
    async def normalize(body: NormalizeRequest) -> dict:
        n = normalize_query(body.text, max_chars=config.grounding.question_max_chars)
        return {
            "query": n.query,
            "language": n.language,
            "time_sensitive": n.time_sensitive,
            "wants_news": n.wants_news,
            "changed": n.changed,
            "translated": [list(p) for p in n.translated],
            "warnings": list(n.warnings),
        }

    @api.post("/ask/stream", response_model=None)
    async def ask(body: AskRequest) -> StreamingResponse | JSONResponse:
        pipeline = get_pipeline()
        if pipeline is None:
            return JSONResponse({"error": "grounding_disabled"}, status_code=503)
        if len(body.question) > config.grounding.question_max_chars:
            raise HTTPException(status_code=422, detail="question too long")
        try:
            pipeline._wall.require_internet(private=body.private, purpose="grounded question")  # noqa: SLF001
        except PrivacyViolation as exc:
            raise HTTPException(
                status_code=403, detail=f"{exc}; send private=false to allow web access"
            ) from exc
        manager = get_manager()
        request = RouterRequest(messages=(), tier=body.tier, private=False)
        stream = await manager.start(
            request,
            producer=pipeline.run(body.question, tier=body.tier, private=False),
            kind="ask",
        )
        return StreamingResponse(
            manager.subscribe(stream, 0),
            media_type="text/event-stream",
            headers={
                "X-Accel-Buffering": "no",
                "Cache-Control": "no-store",
                "X-Stream-Id": stream.stream_id,
            },
        )

    return api
