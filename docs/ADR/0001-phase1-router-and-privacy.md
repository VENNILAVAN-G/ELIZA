# ADR-0001: Phase 1 decisions (router, chat API, PrivacyWall, quarantine)

Status: proposed, awaiting BOSS approval. `ARCHITECTURE.md` is not modified; these refine it.

## Decisions
1. **Private by default.** A chat request without an explicit `private` field is private: only loopback (Ollama) providers are eligible. Config key `privacy.default_private` (default `true`).
2. **Three-layer PrivacyWall.** Router eligibility, router pre-flight `require`, and an `httpx` transport wrapper that refuses non-loopback hosts unless the request is marked non-private. A missing or non-boolean marker is treated as private. Hostname matching is literal (`localhost` or a loopback IP); no DNS resolution, so look-alike names such as `127.0.0.1.evil.example` are refused.
3. **Ollama via native `/api/chat`**, not its OpenAI-compatible route, so `keep_alive` (idle unload) and `num_predict` are honored. Cloud providers use the OpenAI-compatible `/chat/completions` path. Gemini `google_search` grounding is still deferred to Phase 3 with its native adapter, as ARCHITECTURE.md specifies.
4. **Streaming contract.** A stream with no terminal signal (`[DONE]`, finish reason, or Ollama `done`) is an error, never a silent truncation. `finish_reason=length` triggers automatic continuation (default up to 3). If the cap is still hit, the final `done` event reports `truncated=true`.
5. **Mid-stream failover** continues on the next provider from the already-emitted text. A provider can therefore see a partial reply it did not generate; this only happens within the same privacy class.
6. **Chat transport.** Generation runs in a background task. `POST /v1/chat/stream` returns SSE with `id:` per event; `GET /v1/chat/stream/{id}` with `Last-Event-ID` replays missed events; `DELETE` cancels. Heartbeat comments every 15 s. Unattended streams (no subscriber for 60 s) are cancelled. Event buffers are bounded. Streams are held in memory and are lost on hub restart.
7. **Server-side system prompt.** Clients may send only `user` and `assistant` roles. Content types other than `application/json` get 415.
8. **Audit content policy.** Audit events record lifecycle, provider names, reasons and counts. Prompts and completions are never written.
9. **Quarantine primitives.** `Untrusted` (opaque, cannot stringify, bytes or pickle), `TaintedStr` (tripwire), `assert_clean_tool_args`, and a tool-less `Reader` returning a schema-validated `ReaderResult`. Unparseable output becomes a conservative default. These are in-process tripwires, not a data-flow analysis; the real control is that the planner never receives raw untrusted text.
10. **Secrets** resolve from the environment (`.env` loaded at startup), then Windows Credential Manager.

## Known limitations (Phase 1)
- No authentication yet beyond Host/Origin validation. Anyone who can reach the hub port on the machine can use chat and the router status. Device tokens arrive in Phase 4. Do not enable the mesh binding before then.
- Free-tier model names and limits in `default_providers()` were not verified against live provider documentation from this workspace. Verify and override in `config/eliza.yaml`.
- Token budgeting uses a rough four-characters-per-token estimate.
- Quota counters reset when the hub restarts.
- Real cloud calls and real Ollama output have not been exercised by the author; see `docs/PROGRESS.md`.
