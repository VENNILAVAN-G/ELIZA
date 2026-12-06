# ADR-0002: Phase 2 decisions (memory store, write-gate, hybrid retrieval)

Status: approved by BOSS's instruction on 2026-12-05. Note: this document was written after that
instruction, so BOSS has not yet reviewed its text; review it before relying on it.
ADR-0001 (Phase 1) is treated as accepted following BOSS's verified Phase 1 run (commit 623da64).
`ARCHITECTURE.md` is not modified; these decisions refine it.

## Decisions
1. **Storage.** One SQLite file (`data/memory.db`), WAL, `secure_delete=ON`, foreign keys on.
   Tables: `memories` (text, kind, status, provenance, normalized hash, mention count,
   timestamps), `provenance_events` (every creation, merge, promotion, approval with source and
   time), `memories_fts` (FTS5, external content, kept in sync by triggers), `memories_vec`
   (`sqlite-vec` `vec0`, cosine). CHECK constraints restrict `kind`, `status` and `provenance`.
2. **Single writer.** One connection owned by one dedicated thread; every operation (reads
   included) runs on it, so this process cannot produce `database is locked`. Embedding runs on a
   separate worker. Only the hub opens the database. `eliza memory reindex` is the sole direct
   opener and refuses to run while the hub answers on its port.
3. **Local embeddings only.** `fastembed` (ONNX, no PyTorch), default `BAAI/bge-small-en-v1.5`
   (384-d). The hub loads the model with `local_files_only=True`; it never downloads. The only
   network egress memory ever has is `eliza memory fetch-model`, run by BOSS on request.
   A missing model produces a typed 503 with the fix command; reads degrade to lexical-only and
   say so (`degraded: true`). There is no silent fallback to another embedder: vectors are tagged
   with the embedder id, and a mismatch refuses to open until `eliza memory reindex`.
   `embedder: hash` is a deterministic lexical stand-in for tests and offline use; it does not
   capture meaning.
4. **Write-gate (deterministic, first match wins).** Refuses: tainted inputs (`Untrusted`,
   `TaintedStr`, `ReaderResult`) and non-text; empty; over-length; secrets and ID numbers (API
   key shapes, private keys, `password/otp/pin = ...`, Luhn-valid card numbers, 12-digit
   ID-number shapes, long mixed alphanumeric tokens); errors and refusals; questions; fast-path
   commands (short imperatives such as "open chrome"); smalltalk; fewer than `min_words` words.
   Then: exact dedupe on a normalized hash; semantic dedupe at cosine >= 0.92, blocked when
   polarity (negation) or the set of numbers differs.
5. **Provenance routing.** `user_stated` and `observed` become active. `inferred` and
   `untrusted_derived` go to a review inbox (capped at `max_pending`) and are never retrieved
   until a human approves. A user restating a pending item promotes it. The HTTP API accepts
   only `user_stated`; inferred and untrusted-derived proposals can only come from trusted
   in-process code. Tainted typed objects are refused outright rather than inboxed.
6. **Hybrid retrieval.** FTS5 `bm25` list and cosine-KNN list over active memories, fused with
   Reciprocal Rank Fusion (k=60). Query text is tokenized and every token quoted, so no FTS5
   syntax from the user reaches the engine. Hits report which signal matched and the vector
   similarity.
7. **Forget is a hard delete**: row, vector, FTS entry and provenance events, followed by an FTS
   `optimize` and `wal_checkpoint(TRUNCATE)`. Tests and the live smoke confirm the text is absent
   from the database and WAL files.
8. **Human-readable memory.** `MEMORY.md` is generated on demand into `data/memory/` (gitignored),
   from active memories only. It is an export, not a source of truth.
9. **Audit.** Memory events record ids, reasons, kinds, provenance labels and counts. Memory text
   is never written to the audit log.
10. **Failure isolation.** If memory cannot start (missing extension, damaged file, embedder
    mismatch) the hub still serves chat and reports `memory unavailable` on memory routes.

## Deliberately not done in Phase 2
- **Memory is not injected into chat prompts.** Doing so adds a prompt-injection surface and
  would send personal text to cloud providers. It needs its own ADR: retrieved memory must be
  limited to local providers by default (PrivacyWall) and treated as data, not instructions.
- **Nothing proposes `inferred` memories yet.** The inbox, approval and provenance machinery
  exist and are tested; no component generates proposals until a later phase.

## Known limitations
- `dedupe_similarity` (0.92) is a heuristic. On BOSS's Windows machine a close paraphrase of an
  existing memory scored 0.994 and merged; paraphrases in the 0.8-0.92 band would be kept separate.
- `min_vector_similarity` is 0.60, set by BOSS from the verified Phase 2 run (commit ab376fa,
  bge-small-en-v1.5): the unrelated-query ceiling over six queries is 0.554, the weakest expected
  semantic match is 0.732, so the margin above the ceiling is +0.046 with 0 stray vector hits.
  (An earlier 0.54 setting sat only 0.03 above a one-query ceiling; one vague natural-language
  query scored 0.54 and 0.50 against its target, so a legitimate but loosely worded match can fall
  below any floor.) The floor trades recall for precision and applies to the vector side only
  (lexical matches are unaffected). It is specific to this model and this machine's measurements;
  `smoke_phase2.py` measures the ceiling and the weakest expected match, and fails if the floor is
  not above the ceiling.
- `bge-small-en` is English-focused. Quality on Tanglish or Tamil script is unverified. FTS5's
  `unicode61` tokenizer splits Tamil words at combining vowel signs, so Tamil lexical matching is
  fragment-level; Tamil retrieval relies on the vector side. A multilingual model is a config
  change plus `eliza memory reindex`.
- The gate's secret and noise rules are heuristics, tuned for precision. They cannot detect text
  that was converted to a plain string from untrusted data elsewhere.
- No authentication on `/v1/memory` until Phase 4 device tokens; the hub is loopback-only.
- `memory.db` and `MEMORY.md` are plaintext at rest. Use BitLocker for the drive.
- `forget` cannot erase copies outside the database (backups, shadow copies, SSD wear levelling).
- Audit appends still re-verify the whole chain each time; memory adds events, so the planned
  incremental verifier becomes more important.
- POST routes require `Content-Type: application/json` even without a body, so the CLI sends `{}`.
- Quota and stream state from Phase 1 and the memory store are in-process; a hub crash loses
  in-flight streams but not committed memories (WAL recovery is exercised by the smoke).
