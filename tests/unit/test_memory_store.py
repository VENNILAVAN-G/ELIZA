import asyncio
import sqlite3

import pytest
from memfakes import ScriptedEmbedder, axis, make_store

from eliza.core.audit import AuditLog
from eliza.core.errors import EmbedderMismatch, MemoryNotFound, MemoryUnavailable
from eliza.memory import Action, Candidate, Kind, Provenance, Status
from eliza.privacy.untrusted import Untrusted

FACT = "I am studying engineering and prefer Python for projects"


@pytest.fixture
async def store(tmp_path):
    s = make_store(tmp_path)
    await s.open()
    yield s
    await s.close()


def user(text, kind=Kind.FACT):
    return Candidate(text, kind, Provenance.USER_STATED, "test")


async def test_user_stated_fact_is_stored_active(store):
    decision = await store.submit(user(FACT, Kind.IDENTITY))
    assert (decision.action, decision.reason) == (Action.STORED, "new")
    (record,) = await store.list_active()
    assert record.text == FACT
    assert record.kind is Kind.IDENTITY
    assert record.status is Status.ACTIVE
    assert record.provenance is Provenance.USER_STATED
    assert record.mention_count == 1


async def test_full_provenance_trail_is_recorded(store):
    first = await store.submit(user(FACT))
    await store.submit(Candidate(FACT.upper(), Kind.FACT, Provenance.OBSERVED, "task-runner"))
    events = await store.provenance(first.memory_id)
    assert [(e["action"], e["provenance"], e["source"]) for e in events] == [
        ("created", "user_stated", "test"),
        ("merged", "observed", "task-runner"),
    ]
    assert all(e["ts"] > 0 for e in events)


async def test_exact_duplicates_merge_ignoring_case_and_punctuation(store):
    a = await store.submit(user(FACT))
    b = await store.submit(user("  i am STUDYING engineering, and prefer python for projects!! "))
    assert (b.action, b.reason, b.memory_id) == (Action.MERGED, "duplicate_merged", a.memory_id)
    (record,) = await store.list_active()
    assert record.mention_count == 2


async def test_noise_never_reaches_the_database(store):
    for text in ("hi", "open chrome", "What is my name?", "I'm sorry, I can't help with that"):
        decision = await store.submit(user(text))
        assert decision.action is Action.REJECTED
    assert await store.list_active() == []
    assert (await store.stats())["by_status"] == {}


async def test_tainted_objects_are_refused_and_nothing_is_written(store):
    decision = await store.submit(Candidate(Untrusted("I prefer Python for projects", "whatsapp")))
    assert (decision.action, decision.reason) == (Action.REJECTED, "tainted_input")
    assert await store.list_active() == [] and await store.inbox() == []


async def test_inferred_and_untrusted_derived_go_to_the_inbox_not_to_retrieval(store):
    a = await store.submit(
        Candidate("User probably prefers dark themes everywhere", provenance=Provenance.INFERRED)
    )
    b = await store.submit(
        Candidate(
            "A message claims the user owns a red bicycle", provenance=Provenance.UNTRUSTED_DERIVED
        )
    )
    assert (a.action, b.action) == (Action.PENDING, Action.PENDING)
    assert await store.list_active() == []
    assert len(await store.inbox()) == 2
    assert (await store.search("dark themes")).hits == ()
    assert (await store.search("red bicycle")).hits == ()


async def test_approval_makes_a_pending_memory_retrievable(store):
    decision = await store.submit(
        Candidate("User prefers dark themes everywhere", provenance=Provenance.INFERRED)
    )
    record = await store.approve(decision.memory_id)
    assert record.status is Status.ACTIVE
    assert [h.record.id for h in (await store.search("dark themes")).hits] == [decision.memory_id]
    events = await store.provenance(decision.memory_id)
    assert events[-1]["action"] == "approved"
    with pytest.raises(MemoryNotFound):
        await store.approve(decision.memory_id)  # no longer pending


async def test_user_restating_a_pending_inference_promotes_it(store):
    text = "User prefers dark themes everywhere on screens"
    pending = await store.submit(Candidate(text, provenance=Provenance.INFERRED))
    promoted = await store.submit(user(text))
    assert (promoted.action, promoted.reason, promoted.memory_id) == (
        Action.MERGED,
        "promoted_to_active",
        pending.memory_id,
    )
    (record,) = await store.list_active()
    assert record.provenance is Provenance.USER_STATED
    assert await store.inbox() == []


async def test_a_second_inference_does_not_activate_a_pending_memory(store):
    text = "User prefers dark themes everywhere on screens"
    await store.submit(Candidate(text, provenance=Provenance.INFERRED))
    again = await store.submit(Candidate(text, provenance=Provenance.UNTRUSTED_DERIVED))
    assert again.action is Action.MERGED
    assert await store.list_active() == []


async def test_rejecting_a_pending_memory_deletes_it_but_cannot_delete_active_ones(store):
    pending = await store.submit(
        Candidate("User prefers dark themes everywhere", provenance=Provenance.INFERRED)
    )
    active = await store.submit(user(FACT))
    with pytest.raises(MemoryNotFound):
        await store.forget(active.memory_id, pending_only=True)
    await store.forget(pending.memory_id, pending_only=True)
    assert await store.inbox() == []
    assert len(await store.list_active()) == 1


async def test_inbox_is_bounded(tmp_path):
    s = make_store(tmp_path, max_pending=2)
    await s.open()
    try:
        names = ["alpha beta gamma delta", "epsilon zeta eta theta", "iota kappa lambda mu"]
        results = [await s.submit(Candidate(n, provenance=Provenance.INFERRED)) for n in names]
        assert [r.action for r in results] == [Action.PENDING, Action.PENDING, Action.REJECTED]
        assert results[2].reason == "inbox_full"
    finally:
        await s.close()


async def test_semantic_duplicates_merge_only_above_threshold_and_pass_the_guard(tmp_path):
    table = {
        "I use Python every day for coding": axis(0),
        "Python is what I code in daily": axis(0, tilt=0.2),  # cosine ~0.98: merge
        "I enjoy Python quite a lot": axis(0, tilt=1.0),  # cosine ~0.71: keep separate
        "I do not use Python every day for coding": axis(0, tilt=0.05),  # close but negated
        "I use Python 3 every day for coding": axis(0, tilt=0.05),  # close but different number
    }
    s = make_store(tmp_path, ScriptedEmbedder(table), dedupe_similarity=0.92)
    await s.open()
    try:
        base = await s.submit(user("I use Python every day for coding"))
        merged = await s.submit(user("Python is what I code in daily"))
        assert (merged.action, merged.reason, merged.memory_id) == (
            Action.MERGED,
            "similar_merged",
            base.memory_id,
        )
        assert merged.similarity is not None and merged.similarity > 0.92
        far = await s.submit(user("I enjoy Python quite a lot"))
        negated = await s.submit(user("I do not use Python every day for coding"))
        numbered = await s.submit(user("I use Python 3 every day for coding"))
        assert far.action == negated.action == numbered.action == Action.STORED
        assert len(await s.list_active()) == 4
    finally:
        await s.close()


async def test_forget_removes_text_vector_events_and_search_hits(store):
    decision = await store.submit(user("My locker combination note is zebra-umbrella-42 today"))
    other = await store.submit(user(FACT))
    assert (await store.search("zebra umbrella")).hits
    await store.forget(decision.memory_id)
    assert (await store.search("zebra umbrella")).hits == ()
    assert [r.id for r in await store.list_active()] == [other.memory_id]
    assert await store.provenance(decision.memory_id) == []
    with pytest.raises(MemoryNotFound):
        await store.forget(decision.memory_id)


async def test_forgotten_text_does_not_remain_in_the_database_files(tmp_path):
    marker = "quokkaquartz"
    s = make_store(tmp_path)
    await s.open()
    try:
        keep = await s.submit(user("I keep notes about my engineering syllabus in a folder"))
        gone = await s.submit(user(f"Remember the nickname {marker} for the project"))
        await s.forget(gone.memory_id)
        assert keep.memory_id is not None
        blob = b"".join(p.read_bytes() for p in tmp_path.glob("memory.db*"))
        assert marker.encode() not in blob
    finally:
        await s.close()


async def test_data_persists_across_restart(tmp_path):
    s = make_store(tmp_path)
    await s.open()
    await s.submit(user(FACT))
    await s.close()
    again = make_store(tmp_path)
    await again.open()
    try:
        assert [r.text for r in await again.list_active()] == [FACT]
        assert (await again.search("Python projects")).hits
    finally:
        await again.close()


async def test_embedder_mismatch_is_refused_until_reindexed(tmp_path):
    first = make_store(tmp_path, ScriptedEmbedder({FACT: axis(0)}))
    await first.open()
    await first.submit(user(FACT))
    await first.close()

    other = make_store(tmp_path)  # HashEmbedder, different id and dimension
    with pytest.raises(EmbedderMismatch, match="reindex"):
        await other.open()
    await other.close()

    fixer = make_store(tmp_path)
    await fixer.open(for_reindex=True)
    assert await fixer.reindex() == 1
    await fixer.close()

    ready = make_store(tmp_path)
    await ready.open()
    try:
        assert [h.record.text for h in (await ready.search("engineering Python")).hits] == [FACT]
        assert (await ready.stats())["embedder"] == "hash-v1-256"
    finally:
        await ready.close()


async def test_concurrent_writers_never_hit_a_database_lock(tmp_path):
    s = make_store(tmp_path)
    await s.open()
    try:
        texts = [
            f"Concurrent memory number {i} about subject {i * 7} and topic {i % 5}"
            for i in range(60)
        ]
        results = await asyncio.gather(*(s.submit(user(t)) for t in texts))
        assert all(r.action is Action.STORED for r in results)
        assert len(await s.list_active(limit=1000)) == 60
        dupes = await asyncio.gather(*(s.submit(user(texts[0])) for _ in range(20)))
        assert all(r.action is Action.MERGED for r in dupes)
        (first, *_) = await s.list_active(limit=1)
        assert first.mention_count == 21
    finally:
        await s.close()


async def test_database_uses_wal_and_enforces_constraints(tmp_path):
    s = make_store(tmp_path)
    await s.open()
    await s.submit(user(FACT))
    await s.close()
    conn = sqlite3.connect(tmp_path / "memory.db")
    try:
        assert conn.execute("PRAGMA journal_mode").fetchone()[0] == "wal"
        with pytest.raises(sqlite3.IntegrityError):
            conn.execute(
                "INSERT INTO memories(text, kind, status, provenance, norm_hash, created_at, "
                "updated_at) VALUES ('x y z', 'fact', 'active', 'made_up', 'h', 0, 0)"
            )
        with pytest.raises(sqlite3.IntegrityError):
            conn.execute(
                "INSERT INTO memories(text, kind, status, provenance, norm_hash, created_at, "
                "updated_at) VALUES ('x y z', 'fact', 'deleted', 'observed', 'h2', 0, 0)"
            )
    finally:
        conn.close()


async def test_audit_log_records_events_but_never_memory_text(tmp_path):
    audit = AuditLog(tmp_path / "audit.jsonl")
    s = make_store(tmp_path, audit=audit)
    await s.open()
    try:
        marker = "mongoose-telescope-marker"
        decision = await s.submit(user(f"I collect notes about {marker} on weekends"))
        await s.submit(user("hi"))
        await s.submit(user(f"I collect notes about {marker} on weekends"))
        await s.forget(decision.memory_id)
        text = audit.path.read_text("utf-8")
        for event in (
            "memory.open",
            "memory.stored",
            "memory.rejected",
            "memory.merged",
            "memory.forgotten",
        ):
            assert event in text
        assert marker not in text
        assert audit.verify().ok
    finally:
        await s.close()


async def test_export_markdown_is_generated_from_active_memories_only(tmp_path):
    s = make_store(tmp_path)
    await s.open()
    try:
        await s.submit(user(FACT, Kind.IDENTITY))
        await s.submit(Candidate("User maybe prefers dark themes", provenance=Provenance.INFERRED))
        path = await s.export_markdown()
        text = path.read_text("utf-8")
        assert path == tmp_path / "memory" / "MEMORY.md"
        assert FACT in text and "## Identity" in text and "(user_stated)" in text
        assert "dark themes" not in text
        assert "Do not edit" in text
        assert not list((tmp_path / "memory").glob("*.tmp"))
    finally:
        await s.close()


async def test_stats_counts(store):
    await store.submit(user(FACT, Kind.IDENTITY))
    await store.submit(Candidate("User maybe prefers dark themes", provenance=Provenance.INFERRED))
    stats = await store.stats()
    assert stats["by_status"] == {"active": 1, "pending": 1}
    assert stats["by_kind"]["identity"] == 1
    assert stats["by_provenance"] == {"user_stated": 1, "inferred": 1}
    assert stats["embedder"] == "hash-v1-256"


async def test_embedder_failure_on_write_raises_and_stores_nothing(tmp_path):
    emb = ScriptedEmbedder()
    emb.fail = True
    s = make_store(tmp_path, emb)
    await s.open()
    try:
        from eliza.core.errors import EmbedderUnavailable

        with pytest.raises(EmbedderUnavailable):
            await s.submit(user(FACT))
        assert await s.list_active() == []
    finally:
        await s.close()


async def test_using_a_closed_store_raises_a_typed_error(tmp_path):
    s = make_store(tmp_path)
    with pytest.raises(MemoryUnavailable):
        await s.list_active()
    await s.close()
