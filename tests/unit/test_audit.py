import json

import pytest

from eliza.core.audit import AuditLog
from eliza.core.errors import AuditChainError


def test_append_and_verify(tmp_path):
    log = AuditLog(tmp_path / "audit.jsonl")
    log.append("a", {"x": 1})
    log.append("b")
    result = log.verify()
    assert result.ok
    assert result.records == 2


def test_empty_log_is_valid(tmp_path):
    assert AuditLog(tmp_path / "missing.jsonl").verify().ok


def test_edit_detected(tmp_path):
    path = tmp_path / "audit.jsonl"
    log = AuditLog(path)
    log.append("a", {"amount": 1})
    log.append("b")
    text = path.read_text(encoding="utf-8").replace('"amount": 1', '"amount": 2')
    path.write_text(text, encoding="utf-8")
    result = log.verify()
    assert not result.ok
    assert "hash mismatch" in (result.error or "")


def test_deleted_record_detected(tmp_path):
    path = tmp_path / "audit.jsonl"
    log = AuditLog(path)
    for name in ("a", "b", "c"):
        log.append(name)
    lines = path.read_text(encoding="utf-8").splitlines()
    path.write_text("\n".join([lines[0], lines[2]]) + "\n", encoding="utf-8")
    assert not log.verify().ok


def test_malformed_line_detected(tmp_path):
    path = tmp_path / "audit.jsonl"
    log = AuditLog(path)
    log.append("a")
    with path.open("a", encoding="utf-8") as handle:
        handle.write("not json\n")
    assert not log.verify().ok


def test_append_refuses_on_broken_chain(tmp_path):
    path = tmp_path / "audit.jsonl"
    log = AuditLog(path)
    log.append("a")
    record = json.loads(path.read_text(encoding="utf-8"))
    record["event"] = "tampered"
    path.write_text(json.dumps(record) + "\n", encoding="utf-8")
    with pytest.raises(AuditChainError):
        log.append("b")


def test_unicode_payload_roundtrip(tmp_path):
    log = AuditLog(tmp_path / "audit.jsonl")
    log.append("tamil", {"text": "வணக்கம் ELIZA"})
    assert log.verify().ok
