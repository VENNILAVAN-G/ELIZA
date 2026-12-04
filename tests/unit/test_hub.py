import pytest
from fastapi.testclient import TestClient

from eliza.core.audit import AuditLog
from eliza.core.config import ElizaConfig
from eliza.core.errors import AuditChainError
from eliza.hub.app import create_app

BASE = "http://127.0.0.1:8765"


@pytest.fixture
def audit(tmp_path):
    return AuditLog(tmp_path / "audit.jsonl")


@pytest.fixture
def client(tmp_path, audit):
    app = create_app(ElizaConfig(data_dir=tmp_path), audit)
    with TestClient(app, base_url=BASE) as test_client:
        yield test_client


def test_health_ok_with_security_headers(client):
    response = client.get("/health")
    assert response.status_code == 200
    assert response.json()["status"] == "ok"
    assert "frame-ancestors 'none'" in response.headers["content-security-policy"]
    assert response.headers["x-content-type-options"] == "nosniff"
    assert response.headers["cache-control"] == "no-store"


def test_bad_host_rejected_and_audited(client, audit):
    response = client.get("/health", headers={"Host": "evil.example"})
    assert response.status_code == 403
    assert response.json()["reason"] == "host_not_allowed"
    assert "content-security-policy" in response.headers
    assert audit.verify().ok


def test_bad_origin_rejected(client):
    response = client.get("/health", headers={"Origin": "https://evil.example"})
    assert response.status_code == 403
    assert response.json()["reason"] == "origin_not_allowed"


def test_null_origin_rejected(client):
    assert client.get("/health", headers={"Origin": "null"}).status_code == 403


def test_good_origin_accepted(client):
    assert client.get("/health", headers={"Origin": BASE}).status_code == 200


def test_host_with_port_and_case(client):
    assert client.get("/health", headers={"Host": "LOCALHOST:8765"}).status_code == 200


def test_startup_refuses_tampered_audit(tmp_path):
    audit = AuditLog(tmp_path / "audit.jsonl")
    audit.append("seed")
    path = tmp_path / "audit.jsonl"
    path.write_text(path.read_text(encoding="utf-8").replace("seed", "evil"), encoding="utf-8")
    app = create_app(ElizaConfig(data_dir=tmp_path), audit)
    with pytest.raises(AuditChainError), TestClient(app, base_url=BASE):
        pass
