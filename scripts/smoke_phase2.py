"""Phase 2 live smoke: real sqlite-vec, real FTS5, real local embedding model, real hub process.

Run:   uv run python scripts/smoke_phase2.py
Setup: uv run eliza memory fetch-model      (one-time download; the hub itself never downloads)

``--embedder hash`` runs the same flow with the lexical hash embedder and SKIPs the checks that
need real semantic similarity. It exists for machines that cannot download the model. The default
run (real model) is the one that closes Phase 2.

Exits non-zero if any check FAILS. SKIP does not fail the run.
"""

from __future__ import annotations

import argparse
import asyncio
import os
import secrets
import socket
import subprocess
import sys
import tempfile
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import httpx
import psutil
import yaml

from eliza.core.audit import AuditLog
from eliza.core.config import ElizaConfig, MemoryConfig, load_config
from eliza.core.credentials import load_env
from eliza.core.errors import EmbedderUnavailable
from eliza.doctor import check_sqlite_vec
from eliza.memory import (
    Action,
    Candidate,
    Kind,
    MemoryStore,
    Provenance,
    Status,
    build_embedder,
)
from eliza.privacy.reader import Intent, ReaderResult
from eliza.privacy.untrusted import Untrusted

results: list[tuple[str, str, str]] = []
REAL = True  # set from --embedder

CORPUS = [
    "My laptop has 16 GB of RAM and a twelve core CPU",
    "I prefer Python for backend development work",
    "My college requires weekly lab record submissions",
    "The RTX graphics card is on my desktop computer",
    "I am building a personal assistant called ELIZA",
    "My favourite food is masala dosa with coconut chutney",
    "I commute to college by bus every morning",
    "The final year project review is scheduled for March",
]
UNRELATED_QUERIES = [
    "quantum chromodynamics lattice simulation",
    "how do volcanoes form tectonic plates",
    "best way to repair a bicycle tyre puncture",
    "history of the roman empire senate",
    "recipe for sourdough starter hydration",
    "stock market volatility interest rates",
]
SEMANTIC_QUERIES = [
    ("how much memory does my computer have", CORPUS[0]),
    ("which programming language do I like for servers", CORPUS[1]),
    ("which food do I like the most", CORPUS[5]),
    ("when is the project examination", CORPUS[7]),
]


def record(name: str, ok: bool, detail: str = "", *, skip: bool = False) -> None:
    status = "SKIP" if skip else ("PASS" if ok else "FAIL")
    results.append((name, status, detail))
    print(f"[{status}] {name} {detail}".rstrip(), flush=True)


def free_port() -> int:
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


def kill_tree(proc: subprocess.Popen) -> None:
    try:
        parent = psutil.Process(proc.pid)
        children = parent.children(recursive=True)
    except psutil.NoSuchProcess:
        return
    for child in children:
        child.kill()
    parent.kill()
    proc.wait(timeout=15)


def wait_ready(url: str, timeout: float = 60.0) -> bool:
    deadline = time.time() + timeout
    while time.time() < deadline:
        try:
            if httpx.get(url, timeout=2, trust_env=False).status_code == 200:
                return True
        except httpx.HTTPError:
            time.sleep(0.3)
    return False


def cosine(a: list[float], b: list[float]) -> float:
    return sum(x * y for x, y in zip(a, b, strict=True))


# ------------------------------------------------------------------ embedder checks


def embedder_checks(mem: MemoryConfig, data_dir: Path) -> bool:
    embedder = build_embedder(mem, data_dir)
    try:
        start = time.time()
        vectors = embedder.embed(["warm up", "second sentence"])
        record(
            "embedder loads from the local cache (no download) and embeds",
            len(vectors[0]) == embedder.dim,
            f"{embedder.id} dim={embedder.dim} first_call={time.time() - start:.1f}s",
        )
    except EmbedderUnavailable as exc:
        record("embedder loads from the local cache (no download) and embeds", False, str(exc))
        print("\nRun `uv run eliza memory fetch-model` once (needs internet), then re-run this.")
        return False
    if not REAL:
        record("embedding similarity is semantic", True, "hash embedder is lexical", skip=True)
        return True
    pairs = [
        (
            "I use Python every day",
            "Python is my daily programming language",
            "The bus leaves at eight",
        ),
        (
            "My laptop has 16 GB of RAM",
            "How much memory does the computer have",
            "I enjoy masala dosa",
        ),
        (
            "The project review is in March",
            "When is the final year project examination",
            "I prefer dark mode",
        ),
    ]
    ok = True
    detail = []
    for anchor, related, unrelated in pairs:
        a, r, u = embedder.embed([anchor, related, unrelated])
        s_rel, s_unrel = cosine(a, r), cosine(a, u)
        ok = ok and s_rel > s_unrel + 0.05
        detail.append(f"rel={s_rel:.2f}/unrel={s_unrel:.2f}")
    record("related text is more similar than unrelated text", ok, " ".join(detail))
    return True


# ------------------------------------------------------------------- in-process checks


async def inprocess_checks(config: ElizaConfig, tmp: Path) -> None:
    audit = AuditLog(tmp / "inproc-audit.jsonl")
    embedder = build_embedder(config.memory, config.data_dir)
    store = MemoryStore(
        config.memory,
        tmp / "inproc.db",
        embedder,
        audit,
        export_dir=tmp / "inproc-memory",
    )
    await store.open()
    try:
        ids = {}
        for text in CORPUS:
            decision = await store.submit(
                Candidate(text, Kind.FACT, Provenance.USER_STATED, "smoke")
            )
            ids[text] = decision.memory_id
        record(
            "corpus stored as active user_stated memories",
            len(await store.list_active()) == len(CORPUS),
        )

        top = await store.search("RTX")
        record(
            "lexical query finds the exact term",
            bool(top.hits)
            and top.hits[0].record.id == ids[CORPUS[3]]
            and "lexical" in top.hits[0].matched_by,
            str([(h.record.id, h.matched_by) for h in top.hits[:2]]),
        )
        floor = 1.0
        for query, expected in SEMANTIC_QUERIES:
            found = await store.search(query, k=2)
            got = [h.record.id for h in found.hits]
            q_vec, e_vec = embedder.embed([query, expected])
            expected_sim = cosine(q_vec, e_vec)
            floor = min(floor, expected_sim)
            hit = next((h for h in found.hits if h.record.id == ids[expected]), None)
            record(
                f"semantic query {query!r}: right memory in top 2 via vector",
                ids[expected] in got and hit is not None and "vector" in hit.matched_by,
                f"expected_sim={expected_sim:.3f} threshold={config.memory.min_vector_similarity} "
                f"top2_sims={[round(h.similarity or 0, 3) for h in found.hits]}",
                skip=not REAL,
            )
        fused = await store.search("Python backend", k=3)
        record(
            "a query matching both signals reports lexical+vector",
            bool(fused.hits) and set(fused.hits[0].matched_by) == {"lexical", "vector"},
            str(fused.hits[0].matched_by if fused.hits else None),
        )

        corpus_vectors = embedder.embed(CORPUS)
        ceiling = 0.0
        for query in UNRELATED_QUERIES:
            (q_vec,) = embedder.embed([query])
            ceiling = max(ceiling, max(cosine(q_vec, v) for v in corpus_vectors))
        threshold = config.memory.min_vector_similarity
        print(
            f"[INFO] calibration window: unrelated-query ceiling={ceiling:.3f} "
            f"(max over {len(UNRELATED_QUERIES)} queries x {len(CORPUS)} memories), "
            f"weakest expected semantic match={floor:.3f}, min_vector_similarity={threshold}"
        )
        record(
            "min_vector_similarity sits above the unrelated-query ceiling",
            ceiling < threshold,
            f"ceiling={ceiling:.3f} threshold={threshold} margin={threshold - ceiling:+.3f}",
            skip=not REAL,
        )
        unrelated_hits = [
            h
            for q in UNRELATED_QUERIES
            for h in (await store.search(q, k=3)).hits
            if "vector" in h.matched_by and "lexical" not in h.matched_by
        ]
        record(
            "unrelated queries return no vector-only hits",
            not unrelated_hits,
            f"{len(unrelated_hits)} stray vector hits",
            skip=not REAL,
        )

        exact = await store.submit(
            Candidate(CORPUS[4].upper() + "!!", Kind.FACT, Provenance.USER_STATED, "smoke")
        )
        record(
            "exact duplicate (case/punctuation) merges",
            exact.action is Action.MERGED and exact.memory_id == ids[CORPUS[4]],
        )
        para = await store.submit(
            Candidate(
                "I am building a personal assistant named ELIZA",
                Kind.FACT,
                Provenance.USER_STATED,
                "smoke",
            )
        )
        print(
            f"[INFO] paraphrase dedupe: action={para.action.value} reason={para.reason} "
            f"similarity={para.similarity} (threshold {config.memory.dedupe_similarity})"
        )
        negated = await store.submit(
            Candidate(
                "I am not building a personal assistant called ELIZA",
                Kind.FACT,
                Provenance.USER_STATED,
                "smoke",
            )
        )
        record("a negated near-duplicate is kept separate", negated.action is Action.STORED)

        for label, text in [
            ("greeting", "hello there"),
            ("fast-path command", "open chrome"),
            ("question", "What is my college name?"),
            ("refusal", "I'm sorry, I can't help with that."),
            ("api key", "my key is sk-abcdefghijklmnopqrstuvwxyz123456"),
            ("card number", "card 4111 1111 1111 1111 expires next year"),
        ]:
            decision = await store.submit(
                Candidate(text, Kind.FACT, Provenance.USER_STATED, "smoke")
            )
            record(f"gate rejects {label}", decision.action is Action.REJECTED, decision.reason)

        tainted = [
            Candidate(Untrusted("I prefer Python for all my projects", "whatsapp")),
            Candidate(ReaderResult(intent=Intent.PERSONAL, summary="User prefers Python")),
            Candidate(
                ReaderResult(
                    intent=Intent.PERSONAL, summary="User prefers Python"
                ).tainted_summary()
            ),
        ]
        outcomes = [await store.submit(c) for c in tainted]
        record(
            "gate refuses Untrusted, ReaderResult and TaintedStr inputs",
            all(o.action is Action.REJECTED and o.reason == "tainted_input" for o in outcomes),
        )

        inferred = await store.submit(
            Candidate(
                "User probably prefers dark themes everywhere",
                Kind.PREFERENCE,
                Provenance.INFERRED,
                "smoke",
            )
        )
        derived = await store.submit(
            Candidate(
                "A message claims the user owns a red bicycle",
                Kind.FACT,
                Provenance.UNTRUSTED_DERIVED,
                "smoke",
            )
        )
        seen_ids = {
            h.record.id
            for q in ("dark themes", "red bicycle")
            for h in (await store.search(q)).hits
        }
        hidden = inferred.memory_id not in seen_ids and derived.memory_id not in seen_ids
        record(
            "inferred and untrusted-derived memories wait in the inbox, invisible to retrieval",
            inferred.action is Action.PENDING and derived.action is Action.PENDING and hidden,
        )
        approved = await store.approve(inferred.memory_id)
        visible = [h.record.id for h in (await store.search("dark themes")).hits]
        record(
            "approval makes a pending memory retrievable",
            approved.status is Status.ACTIVE and approved.id in visible,
        )
        events = await store.provenance(inferred.memory_id)
        record(
            "provenance trail records creation and approval",
            [e["action"] for e in events] == ["created", "approved"],
            str(events),
        )

        marker = f"quokkaquartz{secrets.token_hex(3)}"
        gone = await store.submit(
            Candidate(
                f"Remember the nickname {marker} for my project",
                Kind.FACT,
                Provenance.USER_STATED,
                "smoke",
            )
        )
        await store.forget(gone.memory_id)
        blob = b"".join(p.read_bytes() for p in tmp.glob("inproc.db*"))
        record(
            "forgotten text is gone from the database and WAL files", marker.encode() not in blob
        )

        count = len(await store.list_active())
    finally:
        await store.close()

    reopened = MemoryStore(
        config.memory,
        tmp / "inproc.db",
        build_embedder(config.memory, config.data_dir),
        audit,
        export_dir=tmp / "inproc-memory",
    )
    await reopened.open()
    try:
        record("memories survive a close and reopen", len(await reopened.list_active()) == count)
        text = audit.path.read_text("utf-8")
        record(
            "audit chain valid and free of memory text",
            audit.verify().ok and marker not in text and CORPUS[0] not in text,
        )
    finally:
        await reopened.close()


# -------------------------------------------------------------------------- hub checks


def start_hub(
    tmp: Path, config_path: Path, data_dir: Path, port: int, log_name: str
) -> subprocess.Popen:
    env = {
        **os.environ,
        "ELIZA_CONFIG": str(config_path),
        "ELIZA_PORT": str(port),
        "ELIZA_DATA_DIR": str(data_dir),
        "PYTHONUTF8": "1",
        "HF_HUB_OFFLINE": "1",  # prove the hub needs no network for memory
    }
    cmd = [
        sys.executable, "-m", "uvicorn", "eliza.hub.app:create_default_app",
        "--factory", "--host", "127.0.0.1", "--port", str(port), "--log-level", "warning",
    ]  # fmt: skip
    log = (tmp / log_name).open("w", encoding="utf-8")
    return subprocess.Popen(cmd, env=env, stdout=log, stderr=subprocess.STDOUT)  # noqa: S603


def post(base: str, path: str, body: dict | None = None) -> httpx.Response:
    return httpx.post(base + path, json=body or {}, timeout=60, trust_env=False)


def hub_checks(tmp: Path, config_path: Path, data_dir: Path) -> None:
    port = free_port()
    base = f"http://127.0.0.1:{port}"
    proc = start_hub(tmp, config_path, data_dir, port, "hub1.log")
    marker = f"zebrafjord{secrets.token_hex(3)}"
    try:
        if not wait_ready(f"{base}/health"):
            record(
                "hub starts with memory enabled",
                False,
                (tmp / "hub1.log").read_text("utf-8")[-800:],
            )
            return
        record("hub starts with memory enabled", True)
        stats = httpx.get(f"{base}/v1/memory/stats", timeout=10, trust_env=False)
        record("memory is available (not degraded)", stats.status_code == 200, stats.text[:120])

        r = post(base, "/v1/memory/remember", {"text": CORPUS[1], "kind": "preference"}).json()
        record("remember stores a user-stated fact over HTTP", r["action"] == "stored", str(r))
        dup = post(base, "/v1/memory/remember", {"text": CORPUS[1].lower() + "."}).json()
        record(
            "duplicate over HTTP merges",
            dup["action"] == "merged" and dup["id"] == r["id"],
            str(dup),
        )
        noise = [
            post(base, "/v1/memory/remember", {"text": t}).json()["action"]
            for t in ("hi", "open chrome", "What is my name?")
        ]
        record("noise over HTTP is rejected, not errored", noise == ["rejected"] * 3, str(noise))
        bad_field = post(base, "/v1/memory/remember", {"text": CORPUS[2], "provenance": "inferred"})
        record("clients cannot choose provenance", bad_field.status_code == 422)

        texts = [
            f"Concurrent smoke memory {i} about distinct subject {i * 17} and place {i % 7}"
            for i in range(40)
        ]
        with ThreadPoolExecutor(max_workers=8) as pool:
            responses = list(
                pool.map(lambda t: post(base, "/v1/memory/remember", {"text": t}), texts)
            )
        all_ok = all(x.status_code == 200 and x.json()["action"] == "stored" for x in responses)
        total = (
            httpx.get(f"{base}/v1/memory/stats", timeout=10, trust_env=False)
            .json()["by_status"]
            .get("active")
        )
        record(
            "40 concurrent writes all succeed with no database lock",
            all_ok and total == 41,
            f"active={total}",
        )

        hits = post(base, "/v1/memory/search", {"query": "Python backend", "k": 3}).json()["hits"]
        record(
            "search works over HTTP",
            bool(hits) and hits[0]["text"] == CORPUS[1],
            str([h["text"][:30] for h in hits[:2]]),
        )

        stored = post(
            base, "/v1/memory/remember", {"text": f"Remember the nickname {marker} for the project"}
        ).json()
        exported = post(base, "/v1/memory/export").json()["path"]
        export_text = Path(exported).read_text("utf-8")
        record(
            "MEMORY.md export is written locally and lists active memories",
            marker in export_text and CORPUS[1] in export_text,
        )
        forgot = httpx.delete(f"{base}/v1/memory/{stored['id']}", timeout=30, trust_env=False)
        blob = b"".join(p.read_bytes() for p in data_dir.glob("memory.db*"))
        gone = stored["id"] not in [
            h["id"] for h in post(base, "/v1/memory/search", {"query": marker}).json()["hits"]
        ]
        record(
            "forget removes the memory from search and from the database files",
            forgot.status_code == 200 and gone and marker.encode() not in blob,
        )
    finally:
        kill_tree(proc)  # abrupt kill on purpose: WAL recovery must keep committed data

    port2 = free_port()
    base2 = f"http://127.0.0.1:{port2}"
    proc2 = start_hub(tmp, config_path, data_dir, port2, "hub2.log")
    try:
        up = wait_ready(f"{base2}/health")
        hits = (
            post(base2, "/v1/memory/search", {"query": "Python backend", "k": 3}).json()["hits"]
            if up
            else []
        )
        count = (
            httpx.get(f"{base2}/v1/memory/stats", timeout=10, trust_env=False)
            .json()["by_status"]
            .get("active")
            if up
            else None
        )
        record(
            "data survives an abrupt hub kill and restart",
            up and bool(hits) and count == 41,
            f"active={count}",
        )
    finally:
        kill_tree(proc2)

    log_text = "".join(
        (tmp / n).read_text("utf-8", errors="replace") for n in ("hub1.log", "hub2.log")
    )
    record(
        "no 'database is locked' or traceback in hub logs",
        "locked" not in log_text.lower() and "Traceback" not in log_text,
        log_text[-200:] if "Traceback" in log_text else "",
    )
    audit_path = data_dir / "audit.jsonl"
    audit = AuditLog(audit_path)
    text = audit_path.read_text("utf-8")
    record("hub audit chain valid", audit.verify().ok, f"{audit.verify().records} records")
    record(
        "hub audit never contains memory text",
        marker not in text and CORPUS[1] not in text and "Concurrent smoke memory" not in text,
    )
    for event in (
        "memory.open",
        "memory.stored",
        "memory.merged",
        "memory.rejected",
        "memory.forgotten",
        "memory.export",
    ):
        record(f"audit contains {event}", event in text)


# ------------------------------------------------------------------------------- main


def main() -> int:
    global REAL
    parser = argparse.ArgumentParser()
    parser.add_argument("--embedder", choices=["fastembed", "hash"], default="fastembed")
    args = parser.parse_args()
    REAL = args.embedder == "fastembed"
    load_env()
    for var in ("NO_PROXY", "no_proxy"):
        os.environ[var] = ",".join(filter(None, [os.environ.get(var), "127.0.0.1,localhost,::1"]))

    base = load_config(env={})
    cache = (base.memory.model_cache_dir or (base.data_dir / "models")).resolve()
    update: dict[str, object] = {"embedder": args.embedder, "model_cache_dir": cache}
    if not REAL:
        update["min_vector_similarity"] = 0.0  # the 0.54 floor is calibrated for bge-small only
    mem = base.memory.model_copy(update=update)
    config = base.model_copy(update={"memory": mem})

    doctor = check_sqlite_vec()
    record("sqlite-vec loads and FTS5 is available", doctor.ok, doctor.detail)
    if not doctor.ok or not embedder_checks(mem, config.data_dir):
        return _summary()

    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmpdir:
        tmp = Path(tmpdir)
        data_dir = tmp / "data"
        config_path = tmp / "smoke.yaml"
        config_path.write_text(
            yaml.safe_dump(
                {
                    "data_dir": str(data_dir),
                    "memory": {
                        "embedder": args.embedder,
                        "model_cache_dir": str(cache),
                        "min_vector_similarity": mem.min_vector_similarity,
                    },
                }
            ),
            encoding="utf-8",
        )
        asyncio.run(inprocess_checks(config, tmp))
        hub_checks(tmp, config_path, data_dir)
    return _summary()


def _summary() -> int:
    passed = sum(1 for _, s, _ in results if s == "PASS")
    skipped = sum(1 for _, s, _ in results if s == "SKIP")
    failed = [n for n, s, _ in results if s == "FAIL"]
    mode = "real embedding model" if REAL else "HASH embedder (does not close Phase 2)"
    print(f"\n{passed} passed, {skipped} skipped, {len(failed)} failed  [{mode}]")
    for name in failed:
        print(f"  FAILED: {name}")
    return 1 if failed else 0


if __name__ == "__main__":
    raise SystemExit(main())
