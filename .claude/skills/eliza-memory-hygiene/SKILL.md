---
name: eliza-memory-hygiene
description: Use when writing or changing the memory schema, memory writes, dedupe, provenance, the knowledge vault index, or any SQLite access.
---

# ELIZA Memory Hygiene

## SQLite
- The hub is the single writer. Nodes and the PWA use the API; nothing else opens the database.
- WAL mode, `busy_timeout`, one async write queue. Never place the database on a synced or network folder.
- Close connections explicitly (Windows file locks).

## Write-gate
Every candidate memory passes: noise filter -> dedupe -> provenance tag -> write.
- Noise (never stored): greetings, duplicate prompts, fast-path OS commands, error and refusal outputs.
- Dedupe by normalized hash, then by embedding similarity; merge instead of duplicating.
- Provenance on every record: `user_stated`, `observed`, `inferred`, or `untrusted_derived`. `untrusted_derived` and `inferred` content requires approval before it becomes long-term memory.
- Personal profile fields and private college notes are local-only and never sent to cloud providers.

## Human-readable memory
- Keep a readable memory file generated from the database, gitignored, with a review inbox for pending items. Support delete and forget by the user; deletion removes derived entries.

## Verification
- Noise corpus stores nothing. Duplicates merge. Untrusted-derived items land in the review inbox, not memory.
- Concurrent write test through the hub API produces no `database is locked` errors.
