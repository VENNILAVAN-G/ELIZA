"""Grounding data types. Everything derived from the web is a ``TaintedStr``."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date
from typing import Literal

from eliza.privacy.untrusted import TaintedStr

SourceMode = Literal["page", "snippet", "provider"]


@dataclass(frozen=True)
class SearchHit:
    title: TaintedStr
    url: str
    snippet: TaintedStr
    published: date | None = None


@dataclass(frozen=True)
class Source:
    """One citable source. ``mode``: page = fetched and extracted, snippet = search snippet only,
    provider = reported by a grounding provider (never fetched by ELIZA)."""

    n: int
    title: TaintedStr
    url: str
    host: str
    text: TaintedStr
    mode: SourceMode
    published: date | None
    retrieved_at: str  # ISO 8601, UTC


@dataclass(frozen=True)
class GroundedAnswer:
    text: TaintedStr
    sources: tuple[Source, ...]
    queries: tuple[str, ...] = ()
