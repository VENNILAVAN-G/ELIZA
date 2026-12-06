# ADR-0003: Phase 3 decisions (web grounding, Tanglish normalizer, SSRF-safe fetch)

Status: proposed; implemented following BOSS's instruction to begin Phase 3. `ARCHITECTURE.md` is
not modified; these decisions refine its "Web search" row and the Gemini grounding note.

## Decisions
1. **Consent.** A grounded question always sends text off the machine, so `POST /v1/ask/stream`
   refuses (403) unless the body says `"private": false`. The default is refusal, regardless of
   `privacy.default_private`. `PrivacyWall.require_internet` is the call-boundary check for code
   that owns its sockets (`ddgs`), and is also applied in the fetcher and Gemini adapter.
2. **Search.** `ddgs` behind a `SearchBackend` interface (text or news, `timelimit=w` for
   time-sensitive questions). Gemini native `google_search` is the fallback when search fails or
   returns nothing, via the native REST endpoint with its own in-process daily cap.
3. **SSRF-safe fetch.** We resolve DNS ourselves, require every answer to be globally routable,
   pin the connection to the validated IP, and re-validate each redirect. Only 80/443, no URL
   credentials, text content types, byte cap, no cookies. We fetch HTML ourselves and hand it to
   `trafilatura`; `trafilatura` never opens a socket.
4. **Trust model.** Titles, snippets, pages and Gemini text are `TaintedStr`. They are only given to
   a tool-less synthesis call, wrapped in `<source>` blocks with the closing tag neutralised and a
   system rule to treat them as data. Phase 3 has no tool-calling context, so injected text cannot
   trigger an action. Output is display-only.
5. **Dated citations.** Each source carries host, URL, publication date (trafilatura metadata or
   search date; future/pre-1995 dates rejected), and retrieval time. Time-sensitive questions get a
   `stale_or_undated` warning when no source is within `stale_days`. The answer's `[n]` references are
   validated against the source list and reported (`invalid_citations`, `uncited`).
6. **Tanglish normalizer.** Deterministic glossary (about 200 forms) with spelling canonicalisation
   (case, th/dh, doubled letters), phrase matching, known-place suffix handling ("Chennaila") and
   Tamil-script words. Strong/weak words and protected phrases prevent false positives on English
   (`kadai paneer recipe` is untouched). Unknown words pass through verbatim.
7. **Audit.** `grounding.search` (backend, count), `grounding.fetch` (host, status, bytes),
   `grounding.blocked` (reason, host), fallback events. Never queries, paths or page text.
8. **Streams.** `StreamManager` accepts a custom producer; `DataEvent` carries named events
   (`normalized`, `phase`, `sources`, `warning`, `grounding`).

## Known limitations
- Live behaviour of `ddgs` (rate limits, result quality) and Gemini grounding (quota, response
  shape, redirect URIs, `gemini-2.5-flash` availability) is unverified until BOSS runs the live smoke.
  The Gemini daily cap of 20 is a conservative guess, not the real quota.
- The normalizer is a glossary, not a translator: coverage is limited, unknown Tanglish verbs pass
  through, Tamil agglutinative suffixes are not stripped, and spelling variants beyond the
  canonicalisation rules need glossary entries. Tamil-script queries get word-level translation only.
- Pinning uses the validated first address; there is no per-address retry across A records.
- `ddgs` timeouts cannot cancel the worker thread; a stuck call keeps its thread until it returns.
- Synthesis uses the router with `private=false`, so page text may go to a cloud provider. A
  local-only synthesis option is not implemented.
- A model can still cite wrongly or paraphrase a source inaccurately; citations are validated only
  for range, not for support.
- Sites that block bots, need JavaScript, or serve PDFs are skipped or fall back to snippets.
