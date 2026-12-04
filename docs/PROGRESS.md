# ELIZA — Progress Tracker

Current phase: **0 — Skeleton and gates** (implemented and verified in a Linux cloud workspace; Windows laptop verification pending, see below)

| Phase | Deliverable | Status |
|---|---|---|
| 0 | Skeleton, config, audit chain, `eliza doctor`, gates, dependency spike | Built; awaiting Windows run by BOSS |
| 1 | Router + streaming chat + Ollama + PrivacyWall | Not started |
| 2 | Memory v1 with write-gate | Not started |
| 3 | Web grounding (Tanglish-aware query normalizer, dated citations) | Not started |
| 4 | Cockpit PWA, device pairing, Tailscale, approvals | Not started |
| 5 | Fast-path, browser/desktop agent, PAUSED_FOR_HUMAN, kill-switch, undo | Not started |
| 6 | Radar: Android forwarder, Gmail IMAP, Windows notifications | Not started |
| 7 | Threat shield | Not started |
| 8 | Studio: form-filler, PPT replicator, knowledge vault | Not started |
| 9 | Second node, hardening, internal pen-test | Not started |
| 10 | Plugins: voice, vision, daily briefing | Not started |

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
