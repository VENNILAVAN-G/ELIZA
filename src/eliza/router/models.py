"""Router request and event types."""

from __future__ import annotations

import re
import uuid
from dataclasses import dataclass, field
from typing import Any, Literal


@dataclass(frozen=True)
class Message:
    role: Literal["system", "user", "assistant"]
    content: str


@dataclass(frozen=True)
class RouterRequest:
    messages: tuple[Message, ...]
    tier: str = "fast"
    private: bool = True  # fail closed: local-only unless the caller says otherwise
    request_id: str = field(default_factory=lambda: uuid.uuid4().hex[:12])


@dataclass(frozen=True)
class TokenEvent:
    text: str


@dataclass(frozen=True)
class StatusEvent:
    kind: str  # "failover" | "continuing"
    detail: dict[str, Any] = field(default_factory=dict)


@dataclass(frozen=True)
class DoneEvent:
    provider: str
    model: str
    finish_reason: str
    truncated: bool
    continuations: int
    failovers: int


RouterEvent = TokenEvent | StatusEvent | DoneEvent


@dataclass(frozen=True)
class DataEvent:
    """A named structured event from a non-router producer (e.g. grounding sources)."""

    name: str
    data: dict[str, Any] = field(default_factory=dict)

    def __post_init__(self) -> None:
        if not re.fullmatch(r"[a-z][a-z_]{1,31}", self.name) or self.name in _RESERVED:
            raise ValueError(f"invalid data event name {self.name!r}")


_RESERVED = frozenset({"meta", "token", "status", "done", "error"})
StreamEvent = RouterEvent | DataEvent


@dataclass(frozen=True)
class StreamChunk:
    """One decoded piece of a provider stream."""

    text: str = ""
    finish_reason: str | None = None  # "stop" | "length" | "content_filter"
