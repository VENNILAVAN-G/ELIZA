"""SQLite memory store: sqlite-vec (vectors) + FTS5 (lexical) + provenance, single writer.

Concurrency model: one connection, owned by one dedicated thread. Every database operation runs
on that thread, so writes are serialized and ``database is locked`` cannot arise from this
process. The hub is the only process that opens the database. Embedding runs on a separate
worker so a slow model never blocks reads.

Audit policy: events carry ids, reasons, kinds and counts. Memory text is never written to the
audit log.
"""

from __future__ import annotations

import asyncio
import contextlib
import os
import sqlite3
import time
from collections.abc import Callable, Iterator, Sequence
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any, TypeVar

import sqlite_vec

from eliza.core.audit import AuditLog
from eliza.core.config import ElizaConfig, MemoryConfig
from eliza.core.errors import (
    EmbedderMismatch,
    EmbedderUnavailable,
    MemoryNotFound,
    MemoryUnavailable,
)
from eliza.memory.embedding import Embedder, build_embedder
from eliza.memory.gate import WriteGate, norm_hash, normalize
from eliza.memory.models import (
    Action,
    Candidate,
    GateDecision,
    Kind,
    MemoryRecord,
    Provenance,
    SearchHit,
    SearchResult,
    Status,
)

SCHEMA_VERSION = "1"
T = TypeVar("T")

_TABLES = """
CREATE TABLE IF NOT EXISTS meta(key TEXT PRIMARY KEY, value TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS memories(
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  text TEXT NOT NULL,
  kind TEXT NOT NULL CHECK (kind IN ('identity','preference','project','study','fact','other')),
  status TEXT NOT NULL CHECK (status IN ('active','pending')),
  provenance TEXT NOT NULL CHECK (
    provenance IN ('user_stated','observed','inferred','untrusted_derived')),
  norm_hash TEXT NOT NULL UNIQUE,
  mention_count INTEGER NOT NULL DEFAULT 1,
  created_at REAL NOT NULL,
  updated_at REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS provenance_events(
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  memory_id INTEGER NOT NULL REFERENCES memories(id) ON DELETE CASCADE,
  ts REAL NOT NULL,
  action TEXT NOT NULL,
  provenance TEXT NOT NULL,
  source TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_prov_memory ON provenance_events(memory_id);
CREATE INDEX IF NOT EXISTS idx_memories_status ON memories(status);
CREATE VIRTUAL TABLE IF NOT EXISTS memories_fts USING fts5(
  text, content='memories', content_rowid='id', tokenize='unicode61 remove_diacritics 2');
CREATE TRIGGER IF NOT EXISTS memories_ai AFTER INSERT ON memories BEGIN
  INSERT INTO memories_fts(rowid, text) VALUES (new.id, new.text);
END;
CREATE TRIGGER IF NOT EXISTS memories_ad AFTER DELETE ON memories BEGIN
  INSERT INTO memories_fts(memories_fts, rowid, text) VALUES ('delete', old.id, old.text);
END;
CREATE TRIGGER IF NOT EXISTS memories_au AFTER UPDATE OF text ON memories BEGIN
  INSERT INTO memories_fts(memories_fts, rowid, text) VALUES ('delete', old.id, old.text);
  INSERT INTO memories_fts(rowid, text) VALUES (new.id, new.text);
END;
"""

_COLUMNS = "id, text, kind, provenance, status, mention_count, created_at, updated_at"


def _record(row: Sequence[Any]) -> MemoryRecord:
    return MemoryRecord(
        id=row[0],
        text=row[1],
        kind=Kind(row[2]),
        provenance=Provenance(row[3]),
        status=Status(row[4]),
        mention_count=row[5],
        created_at=row[6],
        updated_at=row[7],
    )


def fts_query(text: str) -> str | None:
    """Build a safe FTS5 query: every token quoted, joined with OR. No user syntax reaches FTS5."""
    tokens = [t for t in normalize(text).split() if t][:16]
    if not tokens:
        return None
    return " OR ".join('"' + t.replace('"', '""') + '"' for t in tokens)


class MemoryStore:
    def __init__(
        self,
        config: MemoryConfig,
        db_path: Path,
        embedder: Embedder,
        audit: AuditLog,
        *,
        export_dir: Path | None = None,
        clock: Callable[[], float] = time.time,
    ) -> None:
        self.config = config
        self.db_path = Path(db_path)
        self.embedder = embedder
        self._audit = audit
        self._export_dir = export_dir or self.db_path.parent / "memory"
        self._clock = clock
        self._gate = WriteGate(config)
        self._pool = ThreadPoolExecutor(max_workers=1, thread_name_prefix="eliza-memdb")
        self._embed_pool = ThreadPoolExecutor(max_workers=1, thread_name_prefix="eliza-embed")
        self._conn: sqlite3.Connection | None = None
        self._opened = False

    @classmethod
    def create(cls, config: ElizaConfig, audit: AuditLog) -> MemoryStore:
        mem = config.memory
        embedder = build_embedder(mem, config.data_dir)
        return cls(
            mem,
            config.data_dir / mem.db_file,
            embedder,
            audit,
            export_dir=config.data_dir / "memory",
        )

    # ---------------------------------------------------------------- plumbing

    async def _db(self, fn: Callable[..., T], *args: Any) -> T:
        return await asyncio.get_running_loop().run_in_executor(self._pool, fn, *args)

    async def _embed(self, texts: Sequence[str]) -> list[list[float]]:
        return await asyncio.get_running_loop().run_in_executor(
            self._embed_pool, self.embedder.embed, list(texts)
        )

    async def _audit_event(self, event: str, data: dict[str, Any]) -> None:
        await asyncio.to_thread(self._audit.append, event, data)

    @property
    def is_open(self) -> bool:
        return self._opened

    @contextlib.contextmanager
    def _tx(self) -> Iterator[sqlite3.Connection]:
        conn = self._need()
        conn.execute("BEGIN IMMEDIATE")
        try:
            yield conn
        except BaseException:
            conn.execute("ROLLBACK")
            raise
        else:
            conn.execute("COMMIT")

    def _need(self) -> sqlite3.Connection:
        if self._conn is None:
            raise MemoryUnavailable("memory store is not open")
        return self._conn

    # -------------------------------------------------------------- open/close

    async def open(self, *, for_reindex: bool = False) -> None:
        """Open the database. ``for_reindex`` skips the embedder check; used only by reindex."""
        if self._opened:
            return
        await self._db(self._open_sync, for_reindex)
        self._opened = True
        await self._audit_event(
            "memory.open",
            {"embedder": self.embedder.id, "dim": self.embedder.dim, "reindex_mode": for_reindex},
        )

    def _open_sync(self, for_reindex: bool) -> None:
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        conn = sqlite3.connect(self.db_path, check_same_thread=False, isolation_level=None)
        try:
            try:
                conn.enable_load_extension(True)
                sqlite_vec.load(conn)
                conn.enable_load_extension(False)
            except (AttributeError, sqlite3.Error) as exc:
                raise MemoryUnavailable(
                    "sqlite-vec cannot be loaded: this Python's sqlite3 was built without "
                    f"loadable-extension support or the extension is missing ({exc})"
                ) from exc
            conn.execute("PRAGMA journal_mode=WAL")
            conn.execute("PRAGMA busy_timeout=5000")
            conn.execute("PRAGMA foreign_keys=ON")
            conn.execute("PRAGMA synchronous=NORMAL")
            conn.execute("PRAGMA secure_delete=ON")
            self._conn = conn
            self._init_schema(conn, for_reindex)
        except sqlite3.Error as exc:
            self._conn = None
            conn.close()
            raise MemoryUnavailable(
                f"cannot open memory database {self.db_path.name}: {exc} "
                "(if the file is damaged, restore a backup or move it aside)"
            ) from exc
        except BaseException:
            self._conn = None
            conn.close()
            raise

    def _init_schema(self, conn: sqlite3.Connection, for_reindex: bool) -> None:
        conn.executescript(_TABLES)
        stored = dict(conn.execute("SELECT key, value FROM meta").fetchall())
        if for_reindex and stored:
            return
        if not stored:
            with self._tx():
                conn.executemany(
                    "INSERT INTO meta(key, value) VALUES (?, ?)",
                    [
                        ("schema_version", SCHEMA_VERSION),
                        ("embedder_id", self.embedder.id),
                        ("dim", str(self.embedder.dim)),
                    ],
                )
                self._create_vec_table(conn, self.embedder.dim)
            return
        if stored.get("schema_version") != SCHEMA_VERSION:
            raise MemoryUnavailable(
                f"unsupported memory schema version {stored.get('schema_version')}"
            )
        if stored.get("embedder_id") != self.embedder.id or stored.get("dim") != str(
            self.embedder.dim
        ):
            raise EmbedderMismatch(
                f"database was built with {stored.get('embedder_id')!r} "
                f"(dim {stored.get('dim')}), configured embedder is {self.embedder.id!r} "
                f"(dim {self.embedder.dim}). Stop the hub and run: eliza memory reindex"
            )
        self._create_vec_table(conn, self.embedder.dim)

    @staticmethod
    def _create_vec_table(conn: sqlite3.Connection, dim: int) -> None:
        conn.execute(
            f"CREATE VIRTUAL TABLE IF NOT EXISTS memories_vec USING vec0("
            f"embedding float[{int(dim)}] distance_metric=cosine)"
        )

    async def close(self) -> None:
        if self._opened or self._conn is not None:
            await self._db(self._close_sync)
        self._opened = False
        self._pool.shutdown(wait=True)
        self._embed_pool.shutdown(wait=True)

    def _close_sync(self) -> None:
        if self._conn is not None:
            with contextlib.suppress(sqlite3.Error):
                self._conn.execute("PRAGMA wal_checkpoint(TRUNCATE)")
            self._conn.close()
            self._conn = None

    # ------------------------------------------------------------------ writes

    async def submit(self, candidate: Candidate) -> GateDecision:
        reason = self._gate.screen(candidate)
        if reason is not None:
            await self._audit_event(
                "memory.rejected",
                {
                    "reason": reason,
                    "kind": str(candidate.kind),
                    "source": str(candidate.source)[:60],
                },
            )
            return GateDecision(Action.REJECTED, reason)
        text = self._gate.clean(candidate.text)
        (vector,) = await self._embed([text])
        decision = await self._db(self._write_sync, candidate, text, vector)
        await self._audit_event(
            f"memory.{decision.action.value}",
            {
                "id": decision.memory_id,
                "reason": decision.reason,
                "kind": str(candidate.kind),
                "provenance": str(candidate.provenance),
                "source": str(candidate.source)[:60],
            },
        )
        return decision

    def _nearest(
        self, conn: sqlite3.Connection, vector: list[float], k: int
    ) -> list[tuple[int, float]]:
        rows = conn.execute(
            "SELECT rowid, distance FROM memories_vec WHERE embedding MATCH ? AND k = ?",
            (sqlite_vec.serialize_float32(vector), k),
        ).fetchall()
        return [(int(r[0]), 1.0 - float(r[1])) for r in rows]

    def _write_sync(self, candidate: Candidate, text: str, vector: list[float]) -> GateDecision:
        conn = self._need()
        now = self._clock()
        provenance = Provenance(candidate.provenance)
        status = self._gate.status_for(provenance)
        source = str(candidate.source)[:60]
        with self._tx():
            row = conn.execute(
                "SELECT id, status FROM memories WHERE norm_hash = ?", (norm_hash(text),)
            ).fetchone()
            if row is not None:
                return self._merge(conn, row[0], row[1], provenance, source, now, "duplicate", None)
            for neighbour_id, similarity in self._nearest(conn, vector, 3):
                if similarity < self.config.dedupe_similarity:
                    continue
                other = conn.execute(
                    "SELECT text, status FROM memories WHERE id = ?", (neighbour_id,)
                ).fetchone()
                if other is not None and self._gate.may_merge(text, other[0]):
                    return self._merge(
                        conn, neighbour_id, other[1], provenance, source, now, "similar", similarity
                    )
            if status is Status.PENDING:
                (pending,) = conn.execute(
                    "SELECT COUNT(*) FROM memories WHERE status = 'pending'"
                ).fetchone()
                if pending >= self.config.max_pending:
                    return GateDecision(Action.REJECTED, "inbox_full")
            cursor = conn.execute(
                "INSERT INTO memories(text, kind, status, provenance, norm_hash, created_at, "
                "updated_at) VALUES (?, ?, ?, ?, ?, ?, ?)",
                (
                    text,
                    str(Kind(candidate.kind)),
                    str(status),
                    str(provenance),
                    norm_hash(text),
                    now,
                    now,
                ),
            )
            memory_id = int(cursor.lastrowid or 0)
            conn.execute(
                "INSERT INTO memories_vec(rowid, embedding) VALUES (?, ?)",
                (memory_id, sqlite_vec.serialize_float32(vector)),
            )
            self._event(conn, memory_id, "created", provenance, source, now)
        action = Action.STORED if status is Status.ACTIVE else Action.PENDING
        return GateDecision(action, "new", memory_id)

    def _merge(
        self,
        conn: sqlite3.Connection,
        memory_id: int,
        status: str,
        provenance: Provenance,
        source: str,
        now: float,
        why: str,
        similarity: float | None,
    ) -> GateDecision:
        reason = f"{why}_merged"
        promote = status == Status.PENDING and self._gate.status_for(provenance) is Status.ACTIVE
        if promote:
            conn.execute(
                "UPDATE memories SET status = 'active', provenance = ?, "
                "mention_count = mention_count + 1, updated_at = ? WHERE id = ?",
                (str(provenance), now, memory_id),
            )
            self._event(conn, memory_id, "promoted", provenance, source, now)
            reason = "promoted_to_active"
        else:
            conn.execute(
                "UPDATE memories SET mention_count = mention_count + 1, updated_at = ? "
                "WHERE id = ?",
                (now, memory_id),
            )
            self._event(conn, memory_id, "merged", provenance, source, now)
        return GateDecision(Action.MERGED, reason, memory_id, similarity)

    @staticmethod
    def _event(
        conn: sqlite3.Connection,
        memory_id: int,
        action: str,
        provenance: Provenance,
        source: str,
        now: float,
    ) -> None:
        conn.execute(
            "INSERT INTO provenance_events(memory_id, ts, action, provenance, source) "
            "VALUES (?, ?, ?, ?, ?)",
            (memory_id, now, action, str(provenance), source),
        )

    # ------------------------------------------------------------ inbox / forget

    async def inbox(self) -> list[MemoryRecord]:
        return await self._db(self._list_sync, Status.PENDING, 1000, 0)

    async def list_active(self, limit: int = 100, offset: int = 0) -> list[MemoryRecord]:
        return await self._db(
            self._list_sync, Status.ACTIVE, max(1, min(limit, 1000)), max(0, offset)
        )

    def _list_sync(self, status: Status, limit: int, offset: int) -> list[MemoryRecord]:
        rows = (
            self._need()
            .execute(
                f"SELECT {_COLUMNS} FROM memories WHERE status = ? ORDER BY id LIMIT ? OFFSET ?",
                (str(status), limit, offset),
            )
            .fetchall()
        )
        return [_record(r) for r in rows]

    async def approve(self, memory_id: int) -> MemoryRecord:
        record = await self._db(self._approve_sync, memory_id)
        await self._audit_event("memory.approved", {"id": memory_id})
        return record

    def _approve_sync(self, memory_id: int) -> MemoryRecord:
        conn = self._need()
        now = self._clock()
        with self._tx():
            row = conn.execute(
                f"SELECT {_COLUMNS} FROM memories WHERE id = ? AND status = 'pending'", (memory_id,)
            ).fetchone()
            if row is None:
                raise MemoryNotFound(f"no pending memory with id {memory_id}")
            conn.execute(
                "UPDATE memories SET status = 'active', updated_at = ? WHERE id = ?",
                (now, memory_id),
            )
            self._event(conn, memory_id, "approved", Provenance.USER_STATED, "human_review", now)
        refreshed = conn.execute(
            f"SELECT {_COLUMNS} FROM memories WHERE id = ?", (memory_id,)
        ).fetchone()
        return _record(refreshed)

    async def forget(self, memory_id: int, *, pending_only: bool = False) -> None:
        await self._db(self._forget_sync, memory_id, pending_only)
        await self._audit_event(
            "memory.rejected_by_human" if pending_only else "memory.forgotten", {"id": memory_id}
        )

    def _forget_sync(self, memory_id: int, pending_only: bool) -> None:
        conn = self._need()
        with self._tx():
            sql = "SELECT 1 FROM memories WHERE id = ?" + (
                " AND status = 'pending'" if pending_only else ""
            )
            if conn.execute(sql, (memory_id,)).fetchone() is None:
                raise MemoryNotFound(f"no such memory id {memory_id}")
            conn.execute("DELETE FROM memories_vec WHERE rowid = ?", (memory_id,))
            conn.execute("DELETE FROM memories WHERE id = ?", (memory_id,))  # cascades events, fts
        # Push the deletion through the FTS index and the WAL so the text does not linger.
        conn.execute("INSERT INTO memories_fts(memories_fts) VALUES ('optimize')")
        conn.execute("PRAGMA wal_checkpoint(TRUNCATE)")

    # --------------------------------------------------------------- retrieval

    async def search(self, query: str, k: int | None = None) -> SearchResult:
        limit = max(1, min(k or self.config.default_k, self.config.max_k))
        if not normalize(query):
            return SearchResult(())
        vector: list[float] | None = None
        degraded_reason: str | None = None
        try:
            (vector,) = await self._embed([query])
        except EmbedderUnavailable as exc:
            degraded_reason = str(exc)[:200]
        hits = await self._db(self._search_sync, query, vector, limit)
        return SearchResult(tuple(hits), degraded_reason is not None, degraded_reason)

    def _search_sync(self, query: str, vector: list[float] | None, limit: int) -> list[SearchHit]:
        conn = self._need()
        pool = max(limit * 4, 20)
        lexical: list[int] = []
        match = fts_query(query)
        if match is not None:
            rows = conn.execute(
                "SELECT m.id FROM memories_fts JOIN memories m ON m.id = memories_fts.rowid "
                "WHERE memories_fts MATCH ? AND m.status = 'active' "
                "ORDER BY bm25(memories_fts) LIMIT ?",
                (match, pool),
            ).fetchall()
            lexical = [int(r[0]) for r in rows]
        vec_ranked: list[tuple[int, float]] = []
        if vector is not None:
            neighbours = self._nearest(conn, vector, max(pool * 3, 60))
            ids = [i for i, _ in neighbours]
            if ids:
                marks = ",".join("?" * len(ids))
                active = {
                    int(r[0])
                    for r in conn.execute(
                        f"SELECT id FROM memories WHERE status = 'active' AND id IN ({marks})", ids
                    )
                }
                vec_ranked = [
                    (i, s)
                    for i, s in neighbours
                    if i in active and s >= self.config.min_vector_similarity
                ][:pool]
        rrf_k = self.config.rrf_k
        scores: dict[int, float] = {}
        lex_rank = {mid: rank for rank, mid in enumerate(lexical, start=1)}
        vec_rank = {mid: rank for rank, (mid, _) in enumerate(vec_ranked, start=1)}
        sims = dict(vec_ranked)
        for mapping in (lex_rank, vec_rank):
            for mid, rank in mapping.items():
                scores[mid] = scores.get(mid, 0.0) + 1.0 / (rrf_k + rank)
        top = sorted(scores, key=lambda m: (-scores[m], m))[:limit]
        if not top:
            return []
        marks = ",".join("?" * len(top))
        records = {
            r[0]: _record(r)
            for r in conn.execute(f"SELECT {_COLUMNS} FROM memories WHERE id IN ({marks})", top)
        }
        hits = []
        for mid in top:
            by = tuple(n for n, m in (("lexical", lex_rank), ("vector", vec_rank)) if mid in m)
            hits.append(
                SearchHit(
                    record=records[mid],
                    score=scores[mid],
                    matched_by=by,
                    lexical_rank=lex_rank.get(mid),
                    vector_rank=vec_rank.get(mid),
                    similarity=sims.get(mid),
                )
            )
        return hits

    # ------------------------------------------------------------------ extras

    async def stats(self) -> dict[str, Any]:
        return await self._db(self._stats_sync)

    def _stats_sync(self) -> dict[str, Any]:
        conn = self._need()

        def grouped(column: str) -> dict[str, int]:
            rows = conn.execute(f"SELECT {column}, COUNT(*) FROM memories GROUP BY {column}")
            return {str(k): int(v) for k, v in rows}

        return {
            "by_status": grouped("status"),
            "by_kind": grouped("kind"),
            "by_provenance": grouped("provenance"),
            "embedder": self.embedder.id,
            "dim": self.embedder.dim,
            "db_bytes": self.db_path.stat().st_size if self.db_path.exists() else 0,
        }

    async def provenance(self, memory_id: int) -> list[dict[str, Any]]:
        return await self._db(self._provenance_sync, memory_id)

    def _provenance_sync(self, memory_id: int) -> list[dict[str, Any]]:
        rows = (
            self._need()
            .execute(
                "SELECT ts, action, provenance, source FROM provenance_events "
                "WHERE memory_id = ? ORDER BY id",
                (memory_id,),
            )
            .fetchall()
        )
        return [{"ts": r[0], "action": r[1], "provenance": r[2], "source": r[3]} for r in rows]

    async def export_markdown(self) -> Path:
        records = await self._db(self._list_sync, Status.ACTIVE, 100000, 0)
        path = self._export_dir / "MEMORY.md"
        await asyncio.to_thread(self._write_markdown, path, records)
        await self._audit_event("memory.export", {"count": len(records)})
        return path

    @staticmethod
    def _write_markdown(path: Path, records: list[MemoryRecord]) -> None:
        lines = [
            "# ELIZA memory",
            "",
            "Generated from the memory database. Do not edit: changes are overwritten.",
            "Edit or remove entries through ELIZA (`eliza memory forget <id>`). Local only.",
            "",
        ]
        for kind in Kind:
            group = [r for r in records if r.kind is kind]
            if not group:
                continue
            lines += [f"## {kind.value.title()}", ""]
            for r in group:
                lines.append(f"- [{r.id}] {r.text} _({r.provenance.value})_")
            lines.append("")
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_suffix(".md.tmp")
        tmp.write_text("\n".join(lines), encoding="utf-8", newline="\n")
        os.replace(tmp, path)

    async def reindex(self) -> int:
        """Re-embed every memory with the configured embedder. Use only with the hub stopped."""
        texts = await self._db(self._all_texts_sync)
        vectors: list[list[float]] = []
        for start in range(0, len(texts), 32):
            vectors += await self._embed([t for _, t in texts[start : start + 32]])
        await self._db(self._reindex_sync, [i for i, _ in texts], vectors)
        await self._audit_event(
            "memory.reindex", {"count": len(texts), "embedder": self.embedder.id}
        )
        return len(texts)

    def _all_texts_sync(self) -> list[tuple[int, str]]:
        rows = self._need().execute("SELECT id, text FROM memories ORDER BY id").fetchall()
        return [(int(r[0]), str(r[1])) for r in rows]

    def _reindex_sync(self, ids: list[int], vectors: list[list[float]]) -> None:
        conn = self._need()
        with self._tx():
            conn.execute("DROP TABLE IF EXISTS memories_vec")
            self._create_vec_table(conn, self.embedder.dim)
            for memory_id, vector in zip(ids, vectors, strict=True):
                conn.execute(
                    "INSERT INTO memories_vec(rowid, embedding) VALUES (?, ?)",
                    (memory_id, sqlite_vec.serialize_float32(vector)),
                )
            conn.execute(
                "INSERT OR REPLACE INTO meta(key, value) VALUES ('embedder_id', ?)",
                (self.embedder.id,),
            )
            conn.execute(
                "INSERT OR REPLACE INTO meta(key, value) VALUES ('dim', ?)",
                (str(self.embedder.dim),),
            )
