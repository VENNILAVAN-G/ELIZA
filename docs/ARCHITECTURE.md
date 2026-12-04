# ELIZA — Architecture (FROZEN)

Status: frozen at Phase 0. Changes require an ADR in `docs/ADR/` approved by BOSS.
Owner: Vennilavan ("BOSS"). Language of all docs, comments and commits: professional technical English.

## 1. Goals and non-goals
ELIZA is a local-first, zero-cost (₹0/$0) personal AI operating system and computer-use agent. A Windows 11 laptop is the hub. An Android phone is a PWA client and notification forwarder. A second Windows PC may join later as a node.

Non-goals: public internet exposure, paid APIs or VMs, iOS support, automated WhatsApp sending (opt-in later only), operating inside proctored sessions, solving CAPTCHAs, payments.

## 2. Locked decisions
| Area | Decision |
|---|---|
| Hub | Windows laptop, FastAPI + uvicorn (asyncio). Hub/node boundary kept clean so the hub can move to an always-on host later |
| Phone | Android: installed PWA cockpit + notification forwarder (Termux:API, MacroDroid or Tasker) posting to a hub webhook |
| Frontend | React + Vite + TypeScript + Tailwind PWA, served same-origin by the hub. No Electron or Tauri |
| Mesh | Tailscale (free personal plan) with `tailscale serve` for HTTPS. No public ports |
| Radar order | 1) Android forwarder, 2) Gmail IMAP + App Password, 3) Windows notifications |
| Autonomy | A0 read-only auto; A1 reversible local auto with undo journal; A2 external send/submit/install/execute needs payload-bound approval; A3 hard-deny (payments, proctored sessions, deletes outside sandbox) |
| WhatsApp | Draft + prefilled `wa.me` link; the user presses send. Automated send is opt-in, later |
| Privacy | Per-chat PrivacyWall toggle. Personal profile/form data and private college notes are local-only by default |
| Slide previews | PowerPoint automation/export (Office installed). LibreOffice optional |
| Phase 1 | Router + streaming chat |

## 3. Repository layout
Single root package `src/eliza/`. No module or directory may be named `mcp`, `email`, `types`, `platform`, `queue`, `logging`, `code` or `select`.

```
eliza/
├─ CLAUDE.md
├─ .claude/skills/{eliza-phase-verifier,eliza-security-invariants,eliza-llm-router,eliza-agent-loop,eliza-memory-hygiene}/SKILL.md
├─ pyproject.toml  .gitignore  .env.example
├─ config/eliza.example.yaml
├─ docs/{ARCHITECTURE.md,PROGRESS.md,PHASE0_SPIKE.md,ADR/}
├─ src/eliza/
│  ├─ core/      contracts, errors, config, audit
│  ├─ hub/       FastAPI app, auth, SSE/WebSocket
│  ├─ router/    providers, tiering, quota
│  ├─ privacy/   PrivacyWall, UNTRUSTED_DATA boundary
│  ├─ memory/
│  ├─ agent/     planner, state machine, tool registry
│  ├─ tools/     browser/, desktop/, files/
│  ├─ radar/     android, gmail, windows
│  ├─ shield/
│  ├─ studio/    forms, pptx, vault
│  └─ node/      device agent
├─ web/          React PWA
├─ tests/{unit,integration,live}/
├─ scripts/      smoke_phase<N>.py
└─ data/         gitignored runtime state
```

## 4. Stack (one choice per layer)
| Layer | Choice |
|---|---|
| LLM router | Own thin router on `httpx`, OpenAI-compatible endpoints for Groq, OpenRouter, Gemini |
| Local LLM | Ollama `qwen2.5:3b`, short `keep_alive` |
| Database | SQLite (WAL) + FTS5 + `sqlite-vec`; the hub is the only writer |
| Embeddings | `fastembed` (ONNX), lazy-loaded; no PyTorch |
| Browser | Playwright Chromium, dedicated persistent profile directory |
| Desktop | `uiautomation` (UI Automation) |
| Web search | `ddgs` behind an interface, Gemini grounding as fallback, `trafilatura` for extraction |
| Threat intel | Google Safe Browsing + VirusTotal hash/URL lookup only + local heuristics + Defender `MpCmdRun` scan |
| Documents | `python-pptx`, `python-docx`, `pypdf`, `openpyxl`, `matplotlib`, Graphviz; PowerPoint export for previews |
| Secrets | `.env` (gitignored) + Windows Credential Manager via `keyring` |
| Quality | `ruff`, `pytest`, `pytest-asyncio`, `uv` |

### Gemini grounding adapter note
Standard chat uses the thin OpenAI-compatible `httpx` path for all providers. Gemini live search grounding (`google_search` tool) must call Gemini's native REST endpoint through a dedicated adapter, because the OpenAI-compatible layer does not expose it cleanly. The router treats it as a separate capability (`grounded_search`) with its own quota counter.

## 5. Hub, nodes and reachability
- The hub is the single owner of SQLite, the audit log, approvals and the router. Nodes never open the database; they call the hub API.
- The laptop will sleep. Required behavior: nodes and the PWA reconnect with backoff; approvals requested while the hub is unreachable are queued on the requesting side and expire by their own TTL; the hub reconciles on reconnect.
- `eliza doctor` reports hub reachability, mesh status, and queued approvals.
- Migration to an always-on host must require configuration changes only, not code changes.

## 6. Security model (summary; detail in the `eliza-security-invariants` skill)
- Bind to `127.0.0.1` or the mesh interface only. Validate `Host` and `Origin` on every request (DNS-rebinding defense).
- Per-device revocable bearer tokens; only SHA-256 hashes stored. Browser sessions use an httpOnly SameSite=Strict cookie; WebSocket uses a one-time short-lived ticket.
- Approvals bind SHA-256 of the canonical payload + device + nonce, expire within about two minutes, and are single-use.
- Audit log is hash-chained and verified at startup.
- Strict CSP with nonces; the PWA is same-origin, so no CORS.
- UNTRUSTED_DATA: untrusted text is read only by a tool-less Reader that emits a typed schema. The planner never receives raw untrusted text. Tainted values cannot populate send, execute or URL-open arguments.
- Android forwarder authenticates with its own revocable token and a rate limit; its payloads are untrusted data.

## 7. Resource policy (16 GB)
A resource manager enforces mutual exclusion among heavy components (Ollama, Playwright, Whisper) and refuses to start one when free RAM is below a configured threshold. Heavy components load on demand and unload after idle (Ollama about 2 minutes, Playwright about 5 minutes).

## 8. Quota policy
Tiers: T0 deterministic fast-path; T1 fast model for classification and extraction; T2 stronger model for one plan per goal; T3 local model for private mode and failover. Per-goal token budgets; per-provider rolling counters; honor `Retry-After`; cooldowns and circuit breaker; every failover is audited; a `DEGRADED` state is shown in the cockpit. Rotate across providers, never across multiple accounts of one provider.

## 9. Doctor checks (Phase 0)
Python version (3.13), `uv` present, `PYTHONUTF8=1`, Node.js and npm present (React PWA), dependency dry-run status, writable `data/`, config loadable, audit chain valid. Later phases add hub reachability, mesh, Ollama and provider key slots.

## 10. Roadmap
Phases 0–10 as listed in `docs/PROGRESS.md`. Each phase ends with ruff, mocked pytest and a live smoke script, all pasted into PROGRESS.md.
