# ELIZA — Project Rules

Local-first, zero-cost (₹0/$0) autonomous personal AI OS and computer-use agent. Owner: Vennilavan ("BOSS"). Windows 11 laptop is the hub; Android phone is a PWA client plus notification forwarder.

## Communication (permanent)
- Crisp, professional technical English only: chat, docs, commit messages, code comments. No Tanglish, no casual filler, no hype.

## Source of truth
- `docs/ARCHITECTURE.md` is frozen. Changing it requires a new file in `docs/ADR/` and BOSS's approval.
- `docs/PROGRESS.md` is the phase tracker. Read it at session start; update it at session end.
- One phase per session. Do not start work outside the current phase.

## Commands
- Lint: `uv run ruff check .` and `uv run ruff format --check .`
- Mocked tests: `uv run pytest -m "not live"`
- Live smoke: `uv run python scripts/smoke_phase<N>.py`
- Health: `uv run eliza doctor`

## Non-negotiable invariants
1. Single root package `src/eliza/`. Never create a module or directory named `mcp`, `email`, `types`, `platform`, `queue`, `logging`, `code`, or `select`.
2. Fail closed. Bind only `127.0.0.1` or the private mesh interface. Validate `Host` and `Origin`.
3. No bare `except`, no `except Exception: pass`. Every failure becomes a typed error and an audit event.
4. Untrusted text (WhatsApp, SMS, email, web, files, notifications) never reaches a tool-calling context. See `eliza-security-invariants`.
5. Autonomy tiers are enforced in code: A0 read-only auto; A1 reversible local auto with undo journal; A2 external send/submit/install/execute needs payload-bound approval; A3 hard-deny (payments, proctored sessions, deletes outside sandbox).
6. No secrets in code, logs, chat, or git. Secrets live in `.env` or Windows Credential Manager.
7. PrivacyWall is checked before any network call. Personal profile/form data and private college notes are local-only by default.
8. A phase is done only when all three gates pass: ruff, mocked pytest, live smoke. Paste the outputs in `docs/PROGRESS.md`.

## Skills (load on trigger)
- `eliza-phase-verifier`: starting or closing a phase, writing tests, live smoke.
- `eliza-security-invariants`: hub auth/headers, untrusted data, approvals.
- `eliza-llm-router`: providers, failover, streaming, PrivacyWall.
- `eliza-agent-loop`: planner, state machine, autonomy tiers, panic stop, undo journal.
- `eliza-memory-hygiene`: memory schema, write-gate, SQLite single-writer.
