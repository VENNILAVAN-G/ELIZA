import pytest
from memfakes import ScriptedEmbedder, axis, make_store

from eliza.memory import Candidate, Kind, Provenance
from eliza.memory.store import fts_query

FACTS = {
    "My laptop has 16 GB of RAM and a twelve core CPU": axis(0),
    "I prefer Python for backend development work": axis(1),
    "My college requires weekly lab record submissions": axis(2),
    "The RTX graphics card is on my desktop computer": axis(3),
    "I am building a personal assistant called ELIZA": axis(4),
}


def user(text, kind=Kind.FACT):
    return Candidate(text, kind, Provenance.USER_STATED, "test")


@pytest.fixture
async def loaded(tmp_path):
    table = dict(FACTS)
    table["how much memory does my computer have"] = axis(0, tilt=0.3, j=5)  # semantic only
    table["which language do I like for servers"] = axis(1, tilt=0.2, j=5)
    table["xyzzy"] = axis(6)  # matches nothing stored
    table["Python backend"] = axis(1, tilt=0.1, j=5)  # lexical AND semantic match
    store = make_store(tmp_path, ScriptedEmbedder(table), min_vector_similarity=0.5)
    await store.open()
    ids = {text: (await store.submit(user(text))).memory_id for text in FACTS}
    yield store, ids
    await store.close()


async def test_lexical_only_match_is_found_and_labelled(loaded):
    store, ids = loaded
    result = await store.search("RTX")
    assert [h.record.id for h in result.hits] == [
        ids["The RTX graphics card is on my desktop computer"]
    ]
    (hit,) = result.hits
    assert "lexical" in hit.matched_by and hit.lexical_rank == 1


async def test_semantic_only_match_with_no_shared_words(loaded):
    store, ids = loaded
    result = await store.search("how much memory does my computer have")
    top = result.hits[0]
    assert top.record.id == ids["My laptop has 16 GB of RAM and a twelve core CPU"]
    assert "vector" in top.matched_by
    assert top.similarity is not None and top.similarity > 0.9
    assert (await store.search("which language do I like for servers")).hits[0].record.id == ids[
        "I prefer Python for backend development work"
    ]


async def test_both_signals_fuse_and_outrank_single_signal_hits(loaded):
    store, ids = loaded
    result = await store.search("Python backend")
    top = result.hits[0]
    assert top.record.id == ids["I prefer Python for backend development work"]
    assert set(top.matched_by) == {"lexical", "vector"}
    assert (top.lexical_rank, top.vector_rank) == (1, 1)
    assert top.score == pytest.approx(2 / (store.config.rrf_k + 1))
    assert all(h.score < top.score for h in result.hits[1:])
    scores = [h.score for h in result.hits]
    assert scores == sorted(scores, reverse=True)


async def test_vector_similarity_floor_removes_unrelated_neighbours(loaded):
    store, _ = loaded
    assert (await store.search("xyzzy")).hits == ()


async def test_fts_syntax_in_queries_is_neutralised(loaded):
    store, ids = loaded
    for query in (
        '"unbalanced',
        "RAM AND",
        "NEAR(RAM CPU)",
        "RAM*",
        "col:RAM",
        "a OR b OR",
        "-RAM",
        "RAM)",
    ):
        result = await store.search(query)
        assert result.degraded is False  # never an FTS5 syntax error
    assert (await store.search('RAM" OR "x')).hits[0].record.id == ids[
        "My laptop has 16 GB of RAM and a twelve core CPU"
    ]


def test_fts_query_builder():
    assert fts_query("") is None
    assert fts_query("!!! ???") is None
    assert fts_query('He said "hi"') == '"he" OR "said" OR "hi"'
    assert len(fts_query(" ".join(f"w{i}" for i in range(40))).split(" OR ")) == 16


async def test_empty_and_symbol_only_queries_return_nothing(loaded):
    store, _ = loaded
    assert (await store.search("   ")).hits == ()
    assert (await store.search("?!?")).hits == ()


async def test_k_is_respected_and_bounded(tmp_path):
    store = make_store(tmp_path, max_k=3, default_k=2)
    await store.open()
    try:
        for i in range(8):
            await store.submit(user(f"I enjoy topic {i} about Python programming at home"))
        assert len((await store.search("Python programming")).hits) == 2
        assert len((await store.search("Python programming", k=100)).hits) == 3
        assert len((await store.search("Python programming", k=1)).hits) == 1
    finally:
        await store.close()


async def test_pending_memories_are_never_retrieved(tmp_path):
    store = make_store(tmp_path)
    await store.open()
    try:
        await store.submit(
            Candidate("User maybe prefers kayaking on weekends", provenance=Provenance.INFERRED)
        )
        assert (await store.search("kayaking weekends")).hits == ()
        await store.submit(user("User also likes kayaking on weekends"))
        texts = [h.record.text for h in (await store.search("kayaking")).hits]
        assert texts == ["User also likes kayaking on weekends"]
    finally:
        await store.close()


async def test_embedder_outage_degrades_to_lexical_and_says_so(loaded):
    store, ids = loaded
    store.embedder.fail = True
    result = await store.search("RTX graphics")
    assert result.degraded is True
    assert "scripted failure" in (result.degraded_reason or "")
    assert [h.record.id for h in result.hits] == [
        ids["The RTX graphics card is on my desktop computer"]
    ]
    assert all(h.matched_by == ("lexical",) for h in result.hits)


async def test_hash_embedder_end_to_end_retrieval(tmp_path):
    store = make_store(tmp_path)  # HashEmbedder: lexical-overlap vectors, real sqlite-vec
    await store.open()
    try:
        await store.submit(user("I prefer Python for backend development work"))
        await store.submit(user("My college requires weekly lab record submissions"))
        hit = (await store.search("python backend developer")).hits[0]
        assert hit.record.text.startswith("I prefer Python")
        assert hit.similarity is not None
    finally:
        await store.close()


async def test_tamil_script_round_trips_through_the_store(tmp_path):
    store = make_store(tmp_path)
    await store.open()
    try:
        text = "எனக்கு பைதான் நிரலாக்கம் மிகவும் பிடிக்கும்"
        decision = await store.submit(user(text))
        assert decision.memory_id is not None
        hit = (await store.search("பைதான் நிரலாக்கம்")).hits[0]
        assert hit.record.text == text
    finally:
        await store.close()
