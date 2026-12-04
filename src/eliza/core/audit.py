"""Tamper-evident, hash-chained, append-only audit log (JSON Lines).

Each record stores the hash of the previous record. Editing, deleting, or reordering any
record breaks the chain and is detected by ``AuditLog.verify``.
"""

from __future__ import annotations

import hashlib
import json
import os
import threading
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from eliza.core.errors import AuditChainError

GENESIS_HASH = "0" * 64


def _digest(prev_hash: str, seq: int, ts: float, event: str, data: dict[str, Any]) -> str:
    body = json.dumps(
        {"seq": seq, "ts": ts, "event": event, "data": data},
        sort_keys=True,
        separators=(",", ":"),
        ensure_ascii=False,
    )
    return hashlib.sha256((prev_hash + body).encode("utf-8")).hexdigest()


@dataclass(frozen=True)
class VerifyResult:
    ok: bool
    records: int
    error: str | None = None


class AuditLog:
    """Append-only audit log. The file is opened and closed per write (Windows-safe)."""

    def __init__(self, path: Path) -> None:
        self.path = Path(path)
        self._lock = threading.Lock()

    def _read_lines(self) -> list[str]:
        if not self.path.exists():
            return []
        with self.path.open("r", encoding="utf-8", newline="\n") as handle:
            return [line for line in handle.read().split("\n") if line.strip()]

    def verify(self) -> VerifyResult:
        prev = GENESIS_HASH
        count = 0
        for index, line in enumerate(self._read_lines(), start=1):
            try:
                rec = json.loads(line)
                seq, ts, event, data = rec["seq"], rec["ts"], rec["event"], rec["data"]
                rec_prev, rec_hash = rec["prev_hash"], rec["hash"]
            except (json.JSONDecodeError, KeyError, TypeError) as exc:
                return VerifyResult(False, count, f"record {index}: malformed ({exc!r})")
            if seq != index:
                return VerifyResult(False, count, f"record {index}: sequence {seq} out of order")
            if rec_prev != prev:
                return VerifyResult(False, count, f"record {index}: previous hash mismatch")
            if _digest(prev, seq, ts, event, data) != rec_hash:
                return VerifyResult(False, count, f"record {index}: hash mismatch")
            prev = rec_hash
            count += 1
        return VerifyResult(True, count)

    def append(self, event: str, data: dict[str, Any] | None = None) -> dict[str, Any]:
        payload = data or {}
        with self._lock:
            result = self.verify()
            if not result.ok:
                raise AuditChainError(result.error or "audit chain invalid")
            lines = self._read_lines()
            if lines:
                last = json.loads(lines[-1])
                prev_hash, seq = last["hash"], last["seq"] + 1
            else:
                prev_hash, seq = GENESIS_HASH, 1
            ts = time.time()
            record = {
                "seq": seq,
                "ts": ts,
                "event": event,
                "data": payload,
                "prev_hash": prev_hash,
                "hash": _digest(prev_hash, seq, ts, event, payload),
            }
            self.path.parent.mkdir(parents=True, exist_ok=True)
            with self.path.open("a", encoding="utf-8", newline="\n") as handle:
                handle.write(json.dumps(record, sort_keys=True, ensure_ascii=False) + "\n")
                handle.flush()
                os.fsync(handle.fileno())
            return record
