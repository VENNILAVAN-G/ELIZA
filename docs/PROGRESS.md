# ELIZA — Progress Tracker

Current phase: **3 — Web grounding** (built; mocked gates green in the Linux workspace; the live smoke on Windows is pending, so Phase 3 is NOT yet closed per CLAUDE.md invariant 8). Phase 2 is verified and committed (ab376fa).

| Phase | Deliverable | Status |
|---|---|---|
| 0 | Skeleton, config, audit chain, `eliza doctor`, gates, dependency spike | Done (verified on Windows, commit 11b72dd) |
| 1 | Router + streaming chat + Ollama + PrivacyWall + Reader quarantine | Done (verified on Windows with live Ollama `qwen2.5:3b`, commit 623da64) |
| 2 | Memory v1: SQLite + sqlite-vec + FTS5, provenance, write-gate, hybrid retrieval | Done (verified on Windows with real `bge-small-en-v1.5`, 47/47 smoke, commit ab376fa) |
| 3 | Web grounding (Tanglish-aware query normalizer, dated citations) | Built; ruff + 408 mocked tests green; awaiting BOSS's online `smoke_phase3.py` on Windows |
| 4 | Cockpit PWA, device pairing, Tailscale, approvals | Not started |
| 5 | Fast-path, browser/desktop agent, PAUSED_FOR_HUMAN, kill-switch, undo | Not started |
| 6 | Radar: Android forwarder, Gmail IMAP, Windows notifications | Not started |
| 7 | Threat shield | Not started |
| 8 | Studio: form-filler, PPT replicator, knowledge vault | Not started |
| 9 | Second node, hardening, internal pen-test | Not started |
| 10 | Plugins: voice, vision, daily briefing | Not started |

## Phase 3 gate evidence (Linux workspace, Python 3.13.18; NOT Windows, NO internet)
```
$ uv run ruff check .                 -> All checks passed!
$ uv run ruff format --check .        -> 71 files already formatted
$ uv run pytest -m "not live"         -> 408 passed (252 from Phases 0-2, 156 new)
$ uv run eliza doctor --web           -> 10/10 (new `grounding` check)
$ uv run python scripts/smoke_phase3.py --offline
    18 passed, 2 skipped, 0 failed  (LOCAL + HUB sections: real hub process, real DNS for
    localhost, a real loopback HTTP server that received 0 requests, 403 without private=false)
```
Built: `src/eliza/grounding/` (glossary, normalizer, safe_fetch, search, gemini, extract,
pipeline), `hub/ask_api.py` (`POST /v1/ask/stream`, `POST /v1/normalize`), `GroundingConfig`,
`PrivacyWall.require_internet`, `DataEvent` + custom producers in `StreamManager`, CLI
`eliza ask|normalize`, `eliza doctor --web`, ADR-0003, SSRF section in the security skill.
NOT verified (BOSS must run on Windows with internet): real ddgs search and rate limits, real page
fetch/extraction and dates, end-to-end `/v1/ask/stream` with a live model, Gemini native grounding,
and Tanglish query quality on real questions. Decisions and limitations: `docs/ADR/0003-phase3-web-grounding.md`
(proposed; BOSS has not reviewed it).

## Phase 2 gate evidence (Linux workspace, Python 3.13.18; NOT Windows, NOT the real embedding model)
```
$ uv run ruff check .                 -> All checks passed!
$ uv run ruff format --check .        -> 56 files already formatted
$ uv run pytest -m "not live"         -> 252 passed (141 from Phases 0-1, 111 new), run twice
$ uv run eliza doctor                 -> 9/9 (new default check: sqlite_vec + FTS5)
$ uv run eliza doctor --deep          -> 10/10
$ uv run python scripts/smoke_phase2.py --embedder hash
    40 passed, 5 skipped, 0 failed   (real hub process, real sqlite-vec/FTS5, abrupt kill + restart)
$ uv run python scripts/smoke_phase2.py        (real mode, model not cached)
    fails fast with: Run `eliza memory fetch-model` (and confirms the hub never downloads)
```
What the dry run proves: real sqlite-vec and FTS5, single-writer concurrency (40 parallel HTTP
writes), forget leaves no text in database or WAL files, recovery after an abrupt kill, audit
free of memory text, gate behavior. What it does not prove, and BOSS must run on Windows:
- the real `bge-small-en-v1.5` embedder (this workspace cannot reach Hugging Face), so every
  semantic-retrieval check was SKIPPED here;
- Windows file locking and process kill behavior;
- threshold calibration: the smoke prints the INFO lines used to tune `dedupe_similarity` and
  `min_vector_similarity`.

Doctor check counts changed because `sqlite_vec` is now a default check: default 9, `--deep` 10,
`--providers` 11, `--memory` 10.

Decisions and limitations: `docs/ADR/0002-phase2-memory.md` (approved by BOSS's instruction;
text written after that instruction, so review it).

## Phase 2 final verification by BOSS (Windows 11, commit ab376fa, pushed to VENNILAVAN-G/ELIZA)
```
$ uv run ruff check .                   -> All checks passed!
$ uv run ruff format --check .          -> 56 files already formatted
$ uv run pytest -m "not live"           -> 252 passed
$ uv run eliza doctor --deep            -> 10/10 (sqlite-vec v0.1.9, FTS5 available)
$ uv run eliza doctor --memory          -> 10/10 (fastembed:BAAI/bge-small-en-v1.5 dim=384)
$ uv run python scripts\smoke_phase2.py -> 47 passed, 0 skipped, 0 failed
    calibration: unrelated-query ceiling 0.554, weakest expected match 0.732,
    margin +0.046, 0 stray vector hits
```
Tuning decision (BOSS): `min_vector_similarity` 0.54 -> 0.60, synced in `core/config.py`,
`config/eliza.example.yaml` and the tests. Margin above the ceiling is +0.046 and the weakest
expected match sits 0.132 above the floor. Still a single-machine calibration.

## Phase 2 first Windows run by BOSS (real `fastembed:BAAI/bge-small-en-v1.5`, dim=384)
```
$ uv run eliza doctor --deep          -> 10/10 (sqlite-vec v0.1.9, FTS5 available)
$ uv run eliza doctor --memory        -> 10/10 (embedder dim=384)
$ uv run pytest -m "not live"         -> 252 passed
$ uv run python scripts\smoke_phase2.py -> 44 passed, 0 skipped, 1 failed
    FAIL: semantic query 'what dish do I enjoy eating' (expected memory not in top 2; sims 0.497, 0.540)
    related/unrelated similarity: 0.93/0.42, 0.79/0.44, 0.68/0.41
    semantic hits: 0.646-0.796; unrelated-query ceiling 0.509 (one query)
    paraphrase dedupe: merged, similarity 0.9937 (threshold 0.92)
```
Follow-up (superseded by the final run above): `min_vector_similarity` 0.0 -> 0.54; the food query reworded to
`which food do I like the most`; the smoke now also reports each expected memory's similarity,
requires it to arrive via the vector signal, and measures the unrelated-query ceiling over six
queries (two new checks, so a clean run is 47/47). The reworded query could not be measured in
the Linux workspace (no model). If it fails again the printed `expected_sim` shows why.

## Phase 1 gate evidence (verified by BOSS on Windows 11, Python 3.13.18, uv 0.13.12, commit 623da64)
```
$ uv run ruff check .                 -> All checks passed!
$ uv run ruff format --check .        -> 42 files already formatted
$ uv run pytest -m "not live"         -> 141/141 passed
$ uv run eliza doctor --deep          -> 9/9 passed
$ uv run eliza doctor --providers     -> 10/10 passed
$ uv run python scripts\smoke_phase1.py -> 22 passed, 4 skipped (cloud keys not set), 0 failed
    continuation smoke prompt bounded to 4 sentences / ~70 words; real qwen2.5:3b triggered
    auto-continuation: continuations=1, chars=441, truncated=False
```
Decisions and limitations: `docs/ADR/0001-phase1-router-and-privacy.md`.
Not yet exercised live: real cloud providers (no keys set).

## Phase 0 gate evidence
Environment: Linux x86_64, Python 3.13.18, uv 0.11.32, Node v22.23.5. Not Windows.

```
$ uv run ruff check .
All checks passed!
$ uv run ruff format --check .
22 files already formatted
$ uv run pytest -m "not live"      (run twice, same result)
32 passed
$ uv run python scripts/smoke_phase0.py
11/11 smoke checks passed
  (real uvicorn process: /health, bad Host 403, bad Origin 403, security headers,
   not reachable on non-loopback interface, audit chain valid, denials audited,
   tampering detected, 0.0.0.0 bind refused, doctor 8/8)
$ uv run eliza doctor --deep
9/9 checks passed (includes Windows cp313 wheel resolution)
```

## Open items before Phase 0 is closed
1. Run all four commands above on the Windows 11 laptop and paste the output here. Windows-specific behavior (file locks, process-tree kill, UTF-8 console, `sqlite-vec` loading) is untested.
2. Run `uv lock` on the laptop and commit `uv.lock`.
3. Initialize git and install a secret-scanning pre-commit hook (`gitleaks` or `detect-secrets`).
4. Copy `.env.example` to `.env` and `config/eliza.example.yaml` to `config/eliza.yaml`; fill key slots locally.

## Known limitations of Phase 0
- Audit verification reads the whole file on each append: fine now, needs an incremental tail verifier and rotation before Phase 2 write volumes.
- CSP is nonce-free (no inline scripts); the nonce mechanism arrives with the PWA in Phase 4.
- No authentication yet beyond Host/Origin validation; device tokens arrive in Phase 4.
- The "not reachable on non-loopback interface" smoke check is only meaningful when the machine has a LAN IP.
