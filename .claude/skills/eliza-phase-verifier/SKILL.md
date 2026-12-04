---
name: eliza-phase-verifier
description: Use when starting or closing an ELIZA phase, writing tests, handling Windows test hygiene, or writing live smoke scripts. Enforces the three-gate rule.
---

# ELIZA Phase Verifier

## Start of a phase
1. Read `docs/ARCHITECTURE.md` and `docs/PROGRESS.md`. Confirm the current phase.
2. Refuse scope outside the current phase; record deferred ideas in PROGRESS.md.

## Invariants
- A phase is done only when all three gates pass: `uv run ruff check .` plus `uv run ruff format --check .`; `uv run pytest -m "not live"`; `uv run python scripts/smoke_phase<N>.py`.
- Mocks alone never close a phase. The smoke script must hit real services or the real OS and print an explicit PASS/FAIL report.
- Live tests carry `@pytest.mark.live` and are excluded from the mocked run.

## Windows test hygiene
- Use `tmp_path`; close SQLite connections, sockets and file handles explicitly in fixtures.
- Kill spawned process trees with `psutil` in teardown; leave no orphan `chrome.exe` or `ollama`.
- Read and write files with explicit `encoding="utf-8"`; assume `PYTHONUTF8=1`.
- The full suite must pass twice in a row without `PermissionError`.

## Verification before closing
- Paste ruff, pytest and smoke output into `docs/PROGRESS.md`.
- Update the phase status table. State what is unverified and why.
