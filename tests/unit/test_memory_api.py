import json

import pytest
from fastapi.testclient import TestClient
from memfakes import make_store

from eliza.core.audit import AuditLog
from eliza.core.config import ElizaConfig, MemoryConfig
from eliza.hub.app import create_app

BASE = "http://127.0.0.1:8765"
FACT = "I am studying engineering and prefer Python for projects"


class NoChatRouter:
    async def stream(self, request):  # pragma: no cover - not used
        if False:
            yield None

    def status(self):
        return {"degraded": False, "providers": []}

    async def aclose(self):
        return None


@pytest.fixture
def api(tmp_path):
    audit = AuditLog(tmp_path / "audit.jsonl")
    store = make_store(tmp_path, audit=audit)
    app = create_app(ElizaConfig(data_dir=tmp_path), audit, router=NoChatRouter(), memory=store)
    with TestClient(app, base_url=BASE) as client:
        yield client, audit, tmp_path


def remember(client, text, **extra):
    return client.post("/v1/memory/remember", json={"text": text, **extra})


def test_remember_search_forget_round_trip(api):
    client, _, _ = api
    stored = remember(client, FACT, kind="identity").json()
    assert (stored["action"], stored["reason"]) == ("stored", "new")
    hit = client.post("/v1/memory/search", json={"query": "Python projects"}).json()["hits"][0]
    assert hit["text"] == FACT and hit["kind"] == "identity" and hit["provenance"] == "user_stated"
    assert hit["matched_by"]
    assert client.delete(f"/v1/memory/{stored['id']}").json() == {"forgotten": stored["id"]}
    assert client.post("/v1/memory/search", json={"query": "Python projects"}).json()["hits"] == []
    assert client.delete(f"/v1/memory/{stored['id']}").status_code == 404


def test_rejections_are_normal_responses_not_errors(api):
    client, _, _ = api
    for text, reason in (("hi", "smalltalk"), ("open chrome", "fast_path_command")):
        body = remember(client, text)
        assert body.status_code == 200
        assert body.json()["action"] == "rejected" and body.json()["reason"] == reason


def test_api_cannot_set_provenance_or_unknown_fields(api):
    client, _, _ = api
    assert remember(client, FACT, provenance="inferred").status_code == 422
    assert remember(client, FACT, kind="secret").status_code == 422
    assert client.post("/v1/memory/remember", json={"text": ""}).status_code == 422
    assert client.get("/v1/memory/inbox").json() == {"pending": []}
    stored = remember(client, FACT).json()
    assert (
        client.get(f"/v1/memory/{stored['id']}/provenance").json()["events"][0]["provenance"]
        == "user_stated"
    )


def test_inbox_approve_and_reject_over_http(api):
    client, _, _ = api
    store = client.app.state.memory
    import asyncio

    from eliza.memory import Candidate, Provenance

    async def seed():
        a = await store.submit(
            Candidate("User maybe prefers dark themes", provenance=Provenance.INFERRED)
        )
        b = await store.submit(
            Candidate(
                "Message says user owns a red bicycle", provenance=Provenance.UNTRUSTED_DERIVED
            )
        )
        return a.memory_id, b.memory_id

    portal = client.portal
    a, b = portal.call(seed)
    assert [m["id"] for m in client.get("/v1/memory/inbox").json()["pending"]] == [a, b]
    assert client.post(f"/v1/memory/inbox/{a}/approve", json={}).json()["status"] == "active"
    assert client.post(f"/v1/memory/inbox/{b}/reject", json={}).json() == {"rejected": b}
    assert client.post(f"/v1/memory/inbox/{a}/approve", json={}).status_code == 404
    assert client.post("/v1/memory/inbox/9999/reject", json={}).status_code == 404
    assert [m["id"] for m in client.get("/v1/memory").json()["memories"]] == [a]
    assert asyncio  # keep import used


def test_stats_and_export(api):
    client, audit, tmp_path = api
    remember(client, FACT)
    assert client.get("/v1/memory/stats").json()["by_status"] == {"active": 1}
    path = client.post("/v1/memory/export", json={}).json()["path"]
    assert FACT in (tmp_path / "memory" / "MEMORY.md").read_text("utf-8")
    assert path.endswith("MEMORY.md")


def test_host_origin_and_content_type_guards_apply_to_memory(api):
    client, _, _ = api
    assert (
        remember(
            client,
            FACT,
        ).status_code
        == 200
    )
    bad_host = client.post(
        "/v1/memory/remember", json={"text": FACT}, headers={"Host": "evil.example"}
    )
    assert bad_host.status_code == 403
    bad_origin = client.post(
        "/v1/memory/remember", json={"text": FACT}, headers={"Origin": "https://evil.example"}
    )
    assert bad_origin.status_code == 403
    plain = client.post(
        "/v1/memory/remember",
        content=json.dumps({"text": FACT}),
        headers={"Content-Type": "text/plain"},
    )
    assert plain.status_code == 415
    assert "content-security-policy" in bad_host.headers


def test_concurrent_http_writes_all_succeed(api):
    from concurrent.futures import ThreadPoolExecutor

    client, _, _ = api
    texts = [f"Concurrent http memory {i} about unique subject {i * 13} here" for i in range(30)]
    with ThreadPoolExecutor(max_workers=8) as pool:
        results = list(pool.map(lambda t: remember(client, t), texts))
    assert all(r.status_code == 200 and r.json()["action"] == "stored" for r in results)
    assert client.get("/v1/memory/stats").json()["by_status"] == {"active": 30}


def test_memory_text_never_appears_in_the_audit_log(api):
    client, audit, _ = api
    marker = "flamingo-sextant-marker"
    remember(client, f"I keep a note about {marker} in my notebook")
    client.post("/v1/memory/search", json={"query": marker})
    assert marker not in audit.path.read_text("utf-8")
    assert audit.verify().ok


def test_disabled_memory_returns_503_and_chat_hub_still_runs(tmp_path):
    config = ElizaConfig(data_dir=tmp_path, memory=MemoryConfig(enabled=False))
    app = create_app(config, AuditLog(tmp_path / "audit.jsonl"), router=NoChatRouter())
    with TestClient(app, base_url=BASE) as client:
        assert client.get("/health").status_code == 200
        response = remember(client, FACT)
        assert response.status_code == 503 and "memory unavailable" in response.json()["detail"]


def test_memory_failing_to_open_degrades_instead_of_crashing_the_hub(tmp_path):
    config = ElizaConfig(data_dir=tmp_path)
    (tmp_path / "memory.db").write_bytes(b"this is not a sqlite database at all" * 20)
    audit = AuditLog(tmp_path / "audit.jsonl")
    app = create_app(config, audit, router=NoChatRouter())
    with TestClient(app, base_url=BASE) as client:
        assert client.get("/health").json()["status"] == "ok"
        assert remember(client, FACT).status_code == 503
    assert "memory.unavailable" in audit.path.read_text("utf-8")


def test_missing_embedding_model_is_a_clear_503_not_a_crash(tmp_path):
    config = ElizaConfig(data_dir=tmp_path)  # default: fastembed, local files only, empty cache
    app = create_app(config, AuditLog(tmp_path / "audit.jsonl"), router=NoChatRouter())
    with TestClient(app, base_url=BASE) as client:
        response = remember(client, FACT)
        assert response.status_code == 503
        assert response.json()["error"] == "embedder_unavailable"
        assert "eliza memory fetch-model" in response.json()["message"]
        search = client.post("/v1/memory/search", json={"query": "anything here"}).json()
        assert search["degraded"] is True and search["hits"] == []
