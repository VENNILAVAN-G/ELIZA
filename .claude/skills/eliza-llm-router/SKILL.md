---
name: eliza-llm-router
description: Use when writing or changing LLM providers, failover, cooldowns, token streaming, quota tracking, Gemini grounding, Ollama fallback, or the PrivacyWall.
---

# ELIZA LLM Router

## Design
- Thin `httpx` router using OpenAI-compatible endpoints for Groq, OpenRouter and Gemini; Ollama for local.
- Gemini live search grounding (`google_search`) uses Gemini's native REST endpoint through a separate adapter and quota counter.
- Tiers: T0 deterministic (no LLM), T1 fast, T2 planning, T3 local.

## Invariants
- PrivacyWall is evaluated before any network call. A private chat never reaches a cloud provider or the internet. Personal profile/form data and private college notes default to local-only.
- Rotate across providers only. Never rotate multiple accounts or keys of one provider to evade quotas.
- Failover, cooldown and circuit-breaker events are always written to the audit log. No silent fallback.
- Streaming: check `finish_reason` (`length`, `MAX_TOKENS`); auto-continue on truncation; send heartbeat comments; support `Last-Event-ID` resume; persist partial output.
- Honor `Retry-After`; track per-provider rolling RPM/TPM; expose `DEGRADED` state.
- Secrets come from `.env` or Credential Manager; never log keys or prompts containing profile data.

## Verification
- Mocked: 429 with and without `Retry-After`, truncation, mid-stream disconnect, provider timeout.
- Live: a real provider call and a real Ollama call; a private-mode run with outbound sockets denied that still answers locally.
