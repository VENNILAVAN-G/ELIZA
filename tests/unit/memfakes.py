"""Shared memory test doubles."""

from __future__ import annotations

import math
from collections.abc import Sequence
from pathlib import Path

from eliza.core.audit import AuditLog
from eliza.core.config import MemoryConfig
from eliza.memory import HashEmbedder, MemoryStore
from eliza.memory.gate import normalize


class ScriptedEmbedder:
    """Maps normalized text to a chosen unit vector (dim 8) so similarity is exactly controlled.
    Unmapped texts get a vector derived from their hash, which is near-orthogonal to the rest."""

    id = "scripted-8"
    dim = 8

    def __init__(self, table: dict[str, list[float]] | None = None) -> None:
        self.table = {normalize(k): v for k, v in (table or {}).items()}
        self.fail = False
        self.calls = 0

    def embed(self, texts: Sequence[str]) -> list[list[float]]:
        from eliza.core.errors import EmbedderUnavailable

        if self.fail:
            raise EmbedderUnavailable("scripted failure")
        self.calls += 1
        return [self._one(t) for t in texts]

    def _one(self, text: str) -> list[float]:
        key = normalize(text)
        if key in self.table:
            vec = list(self.table[key])
        else:
            seed = sum(ord(c) * (i + 3) for i, c in enumerate(key))
            vec = [math.sin(seed * (j + 1) * 0.7311) for j in range(self.dim)]
        norm = math.sqrt(sum(v * v for v in vec))
        return [v / norm for v in vec]


def axis(i: int, tilt: float = 0.0, j: int | None = None) -> list[float]:
    """Unit-ish vector along axis ``i`` with an optional tilt toward axis ``j``."""
    vec = [0.0] * 8
    vec[i] = 1.0
    vec[(i + 1) % 8 if j is None else j] = tilt
    return vec


def make_store(tmp_path: Path, embedder=None, audit: AuditLog | None = None, **cfg) -> MemoryStore:
    audit = audit or AuditLog(tmp_path / "audit.jsonl")
    # The production default (0.60) is calibrated for bge-small; test embedders use other scales.
    cfg.setdefault("min_vector_similarity", 0.0)
    return MemoryStore(
        MemoryConfig(**cfg),
        tmp_path / "memory.db",
        embedder or HashEmbedder(),
        audit,
        export_dir=tmp_path / "memory",
    )
