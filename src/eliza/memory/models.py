"""Memory data types."""

from __future__ import annotations

from dataclasses import dataclass
from enum import StrEnum
from typing import Any


class Provenance(StrEnum):
    USER_STATED = "user_stated"  # the user said it directly
    OBSERVED = "observed"  # ELIZA saw it happen (for example a completed task)
    INFERRED = "inferred"  # a model concluded it; needs human approval
    UNTRUSTED_DERIVED = "untrusted_derived"  # came from untrusted text; needs human approval


class Kind(StrEnum):
    IDENTITY = "identity"
    PREFERENCE = "preference"
    PROJECT = "project"
    STUDY = "study"
    FACT = "fact"
    OTHER = "other"


class Status(StrEnum):
    ACTIVE = "active"
    PENDING = "pending"  # review inbox: never retrieved until a human approves


class Action(StrEnum):
    STORED = "stored"
    MERGED = "merged"
    PENDING = "pending"
    REJECTED = "rejected"


@dataclass(frozen=True)
class Candidate:
    """A proposed memory. ``text`` is typed ``Any`` on purpose: the gate must be able to refuse
    ``Untrusted``, ``TaintedStr`` and ``ReaderResult`` objects instead of crashing on them."""

    text: Any
    kind: Kind = Kind.FACT
    provenance: Provenance = Provenance.USER_STATED
    source: str = "unknown"


@dataclass(frozen=True)
class GateDecision:
    action: Action
    reason: str
    memory_id: int | None = None
    similarity: float | None = None


@dataclass(frozen=True)
class MemoryRecord:
    id: int
    text: str
    kind: Kind
    provenance: Provenance
    status: Status
    mention_count: int
    created_at: float
    updated_at: float


@dataclass(frozen=True)
class SearchHit:
    record: MemoryRecord
    score: float
    matched_by: tuple[str, ...]
    lexical_rank: int | None = None
    vector_rank: int | None = None
    similarity: float | None = None


@dataclass(frozen=True)
class SearchResult:
    hits: tuple[SearchHit, ...]
    degraded: bool = False
    degraded_reason: str | None = None
