"""Streaming chat: background generation, SSE delivery, heartbeat, and Last-Event-ID resume.

Generation runs in its own task, independent of the HTTP connection. A client that drops can
reconnect to ``GET /v1/chat/stream/{id}`` with ``Last-Event-ID`` and receive every event it
missed. A stream with no subscriber for ``orphan_seconds`` is cancelled so it cannot burn quota
unattended. Prompts and completions are never written to the audit log.
"""

from __future__ import annotations

import asyncio
import json
import re
import secrets
import time
from collections.abc import AsyncIterator, Callable
from dataclasses import dataclass, field
from functools import partial
from typing import Any, Literal, Protocol

from fastapi import APIRouter, Header, HTTPException, Request
from fastapi.responses import JSONResponse, StreamingResponse
from pydantic import BaseModel, ConfigDict, Field, model_validator

from eliza.core.audit import AuditLog
from eliza.core.config import ElizaConfig
from eliza.core.errors import ElizaError
from eliza.router.models import (
    DataEvent,
    DoneEvent,
    Message,
    RouterEvent,
    RouterRequest,
    StatusEvent,
    StreamEvent,
    TokenEvent,
)

_STREAM_ID = re.compile(r"^[A-Za-z0-9_-]{8,32}$")


class RouterLike(Protocol):
    def stream(self, request: RouterRequest) -> AsyncIterator[RouterEvent]: ...

    def status(self) -> dict[str, Any]: ...

    async def aclose(self) -> None: ...


class ChatMessage(BaseModel):
    model_config = ConfigDict(extra="forbid")

    role: Literal["user", "assistant"]
    content: str = Field(min_length=1)


class ChatRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    messages: list[ChatMessage] = Field(min_length=1)
    tier: Literal["fast", "deep"] = "fast"
    private: bool | None = None

    @model_validator(mode="after")
    def _last_is_user(self) -> ChatRequest:
        if self.messages[-1].role != "user":
            raise ValueError("the last message must have role 'user'")
        return self


def sse(event_id: int, event: str, data: str) -> bytes:
    return f"id: {event_id}\nevent: {event}\ndata: {data}\n\n".encode()


@dataclass
class ChatStream:
    stream_id: str
    private: bool
    tier: str
    created: float
    events: list[tuple[int, str, str]] = field(default_factory=list)
    done: bool = False
    subscribers: int = 0
    last_detach: float = 0.0
    chars: int = 0
    task: asyncio.Task[None] | None = None
    cond: asyncio.Condition = field(default_factory=asyncio.Condition)


def _has_new(stream: ChatStream, index: int) -> bool:
    return index < len(stream.events) or stream.done


class StreamManager:
    def __init__(
        self,
        config: ElizaConfig,
        router: RouterLike,
        audit: AuditLog,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self._config = config
        self._router = router
        self._audit = audit
        self._clock = clock
        self._streams: dict[str, ChatStream] = {}
        self._background: set[asyncio.Task[None]] = set()

    # ----------------------------------------------------------------- lifecycle

    def active_count(self) -> int:
        return sum(1 for s in self._streams.values() if not s.done)

    def _sweep(self) -> None:
        now = self._clock()
        ttl = self._config.chat.stream_ttl_seconds
        stale = [sid for sid, s in self._streams.items() if s.done and now - s.last_detach > ttl]
        for sid in stale:
            del self._streams[sid]

    def get(self, stream_id: str) -> ChatStream | None:
        self._sweep()
        return self._streams.get(stream_id)

    async def start(
        self,
        request: RouterRequest,
        *,
        producer: AsyncIterator[StreamEvent] | None = None,
        kind: str = "chat",
    ) -> ChatStream:
        self._sweep()
        if self.active_count() >= self._config.chat.max_active_streams:
            raise HTTPException(status_code=429, detail="too many active streams")
        now = self._clock()
        stream = ChatStream(
            stream_id=secrets.token_urlsafe(12),
            private=request.private,
            tier=request.tier,
            created=now,
            last_detach=now,
        )
        self._streams[stream.stream_id] = stream
        await self._publish(
            stream,
            "meta",
            {"stream_id": stream.stream_id, "private": request.private, "tier": request.tier},
        )
        await asyncio.to_thread(
            self._audit.append,
            "chat.start",
            {
                "stream_id": stream.stream_id,
                "private": request.private,
                "tier": request.tier,
                "messages": len(request.messages),
                "kind": kind,
            },
        )
        stream.task = asyncio.create_task(self._run(stream, request, producer))
        stream.task.add_done_callback(partial(self._on_task_done, stream))
        return stream

    def _on_task_done(self, stream: ChatStream, _task: asyncio.Task[None]) -> None:
        """Guarantee finalization even if the task was cancelled before its first step."""
        if stream.done:
            return
        abort = asyncio.get_running_loop().create_task(self._abort(stream))
        self._background.add(abort)
        abort.add_done_callback(self._background.discard)

    async def _abort(self, stream: ChatStream) -> None:
        await self._publish(stream, "error", {"code": "cancelled", "message": "cancelled"})
        await asyncio.to_thread(
            self._audit.append,
            "chat.end",
            {"status": "cancelled", "stream_id": stream.stream_id, "chars": stream.chars},
        )
        await self._finish(stream)

    async def cancel(self, stream_id: str) -> bool:
        stream = self._streams.get(stream_id)
        if stream is None or stream.done or stream.task is None:
            return False
        stream.task.cancel()
        return True

    async def shutdown(self) -> None:
        tasks = [s.task for s in self._streams.values() if s.task and not s.task.done()]
        for task in tasks:
            task.cancel()
        if tasks:
            await asyncio.gather(*tasks, return_exceptions=True)
        if self._background:
            await asyncio.gather(*self._background, return_exceptions=True)

    # ------------------------------------------------------------------ producer

    async def _publish(self, stream: ChatStream, event: str, data: dict[str, Any]) -> None:
        async with stream.cond:
            if len(stream.events) >= self._config.chat.max_events:
                return
            stream.events.append(
                (len(stream.events) + 1, event, json.dumps(data, ensure_ascii=False))
            )
            stream.cond.notify_all()

    async def _finish(self, stream: ChatStream) -> None:
        stream.last_detach = max(stream.last_detach, self._clock())
        async with stream.cond:
            stream.done = True
            stream.cond.notify_all()

    async def _run(
        self,
        stream: ChatStream,
        request: RouterRequest,
        producer: AsyncIterator[StreamEvent] | None = None,
    ) -> None:
        outcome: dict[str, Any] = {"status": "ok"}
        agen = producer if producer is not None else self._router.stream(request)
        try:
            async for event in agen:
                if isinstance(event, TokenEvent):
                    stream.chars += len(event.text)
                    await self._publish(stream, "token", {"text": event.text})
                elif isinstance(event, StatusEvent):
                    await self._publish(stream, "status", {"kind": event.kind, **event.detail})
                elif isinstance(event, DataEvent):
                    await self._publish(stream, event.name, event.data)
                elif isinstance(event, DoneEvent):
                    outcome.update(
                        provider=event.provider,
                        model=event.model,
                        finish_reason=event.finish_reason,
                        truncated=event.truncated,
                        continuations=event.continuations,
                        failovers=event.failovers,
                    )
                    await self._publish(
                        stream,
                        "done",
                        {
                            "provider": event.provider,
                            "model": event.model,
                            "finish_reason": event.finish_reason,
                            "truncated": event.truncated,
                            "continuations": event.continuations,
                            "failovers": event.failovers,
                        },
                    )
                if (
                    stream.subscribers == 0
                    and self._clock() - stream.last_detach > self._config.chat.orphan_seconds
                ):
                    outcome["status"] = "orphaned"
                    await self._publish(
                        stream, "error", {"code": "orphaned", "message": "no client attached"}
                    )
                    break
        except asyncio.CancelledError:
            outcome["status"] = "cancelled"
            await self._publish(stream, "error", {"code": "cancelled", "message": "cancelled"})
            raise
        except ElizaError as exc:
            outcome["status"] = exc.code
            await self._publish(stream, "error", {"code": exc.code, "message": str(exc)[:300]})
        except Exception as exc:  # noqa: BLE001 - task boundary: surface as a typed error event
            outcome["status"] = "internal_error"
            outcome["exception"] = type(exc).__name__
            await self._publish(
                stream, "error", {"code": "internal_error", "message": "internal error"}
            )
        finally:
            close = getattr(agen, "aclose", None)
            if close is not None:
                await close()
            outcome["chars"] = stream.chars
            outcome["stream_id"] = stream.stream_id
            await asyncio.to_thread(self._audit.append, "chat.end", outcome)
            await self._finish(stream)

    # ---------------------------------------------------------------- subscriber

    async def subscribe(self, stream: ChatStream, after: int = 0) -> AsyncIterator[bytes]:
        heartbeat = self._config.chat.heartbeat_seconds
        index = max(0, after)
        stream.subscribers += 1
        try:
            while True:
                while index < len(stream.events):
                    event_id, event, data = stream.events[index]
                    index += 1
                    yield sse(event_id, event, data)
                if stream.done:
                    return
                has_new = partial(_has_new, stream, index)
                try:
                    async with stream.cond:
                        await asyncio.wait_for(stream.cond.wait_for(has_new), timeout=heartbeat)
                except TimeoutError:
                    yield b": ping\n\n"
        finally:
            stream.subscribers -= 1
            stream.last_detach = self._clock()


def build_chat_router(config: ElizaConfig, get_manager: Callable[[], StreamManager]) -> APIRouter:
    api = APIRouter(prefix="/v1")
    headers = {"X-Accel-Buffering": "no", "Cache-Control": "no-store"}

    def _response(manager: StreamManager, stream: ChatStream, after: int) -> StreamingResponse:
        return StreamingResponse(
            manager.subscribe(stream, after),
            media_type="text/event-stream",
            headers={**headers, "X-Stream-Id": stream.stream_id},
        )

    @api.post("/chat/stream")
    async def chat_stream(body: ChatRequest) -> StreamingResponse:
        limits = config.chat
        if len(body.messages) > limits.max_messages:
            raise HTTPException(status_code=422, detail="too many messages")
        if any(len(m.content) > limits.max_message_chars for m in body.messages):
            raise HTTPException(status_code=422, detail="message too long")
        private = body.private if body.private is not None else config.privacy.default_private
        messages = (
            Message("system", limits.system_prompt),
            *(Message(m.role, m.content) for m in body.messages),
        )
        manager = get_manager()
        stream = await manager.start(
            RouterRequest(messages=messages, tier=body.tier, private=private)
        )
        return _response(manager, stream, 0)

    @api.get("/chat/stream/{stream_id}")
    async def resume(
        stream_id: str,
        last_event_id: str | None = Header(default=None, alias="Last-Event-ID"),
    ) -> StreamingResponse:
        if not _STREAM_ID.match(stream_id):
            raise HTTPException(status_code=404, detail="unknown stream")
        manager = get_manager()
        stream = manager.get(stream_id)
        if stream is None:
            raise HTTPException(status_code=404, detail="unknown stream")
        try:
            after = int(last_event_id) if last_event_id else 0
        except ValueError as exc:
            raise HTTPException(status_code=400, detail="invalid Last-Event-ID") from exc
        return _response(manager, stream, after)

    @api.delete("/chat/stream/{stream_id}")
    async def cancel(stream_id: str) -> JSONResponse:
        if not _STREAM_ID.match(stream_id):
            raise HTTPException(status_code=404, detail="unknown stream")
        cancelled = await get_manager().cancel(stream_id)
        return JSONResponse({"cancelled": cancelled})

    @api.get("/router/status")
    async def router_status(request: Request) -> dict[str, Any]:
        return request.app.state.router.status()

    return api
