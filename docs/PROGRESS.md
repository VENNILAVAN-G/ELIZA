# ELIZA — Progress Tracker

Current phase: **1 — Router + streaming chat** (built and verified offline in a Linux cloud workspace; BOSS's Windows run with real Ollama pending)

| Phase | Deliverable | Status |
|---|---|---|
| 0 | Skeleton, config, audit chain, `eliza doctor`, gates, dependency spike | Done (verified on Windows, commit 11b72dd) |
| 1 | Router + streaming chat + Ollama + PrivacyWall + Reader quarantine | Built; awaiting Windows + real Ollama run |
| 2 | Memory v1 with write-gate | Not started |
| 3 | Web grounding (Tanglish-aware query normalizer, dated citations) | Not started |
| 4 | Cockpit PWA, device pairing, Tailscale, approvals | Not started |
| 5 | Fast-path, browser/desktop agent, PAUSED_FOR_HUMAN, kill-switch, undo | Not started |
| 6 | Radar: Android forwarder, Gmail IMAP, Windows notifications | Not started |
| 7 | Threat shield | Not started |
| 8 | Studio: form-filler, PPT replicator, knowledge vault | Not started |
| 9 | Second node, hardening, internal pen-test | Not started |
| 10 | Plugins: voice, vision, daily briefing | Not started |

## Phase 1 gate evidence (Linux workspace, Python 3.13.18; NOT Windows, NOT real Ollama)
```
$ uv run ruff check .                 -> All checks passed!
$ uv run ruff format --check .        -> 42 files already formatted
$ uv run pytest -m "not live"         -> 141 passed (run twice, same result)
$ uv run python scripts/smoke_phase1.py
    dry run against a scripted stand-in for Ollama on 127.0.0.1:11434:
    22 passed, 4 skipped (no cloud keys), 0 failed
    cloud branch dry-run against a mocked HTTPS transport: pass
```
What the dry run proves: real hub process, real sockets, SSE streaming, auto-continuation,
Last-Event-ID resume, wall behavior, audit content. What it does not prove: behavior of the real
`qwen2.5:3b`, real provider APIs, Ollama `keep_alive` on your install, or Windows specifics.
The smoke script must be run by BOSS on the laptop with real Ollama; paste that output here.

Decisions and limitations: `docs/ADR/0001-phase1-router-and-privacy.md` (awaiting approval).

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
