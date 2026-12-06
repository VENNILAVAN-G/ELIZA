"""Tanglish-aware query normalizer: turns a mixed Tamil/English question into a search query.

Deterministic and offline (no model, no network). It is conservative by design:

* A query counts as Tanglish only if it contains at least one *strong* glossary word. Otherwise
  it is returned untouched, so English queries (including ``kadai paneer recipe``) never change.
* Weak words (those that collide with English) are translated only beside a strong word.
* Words not in the glossary (names, brands, English words, numbers) pass through verbatim.
* Tamil script is translated word-by-word from a small glossary; untranslated Tamil is kept and
  reported, because search engines handle Tamil text themselves.
"""

from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass

from eliza.grounding.glossary import (
    LATIN_GLOSSARY,
    MAX_PHRASE,
    NEWS_WORDS,
    PLACE_PARTICLES,
    PLACE_SUFFIXES,
    PLACES,
    PROTECTED_PHRASES,
    TAMIL_GLOSSARY,
    TIME_WORDS,
    Entry,
    canon,
)

_TOKEN = re.compile(
    r"[A-Za-z0-9]+(?:[&/+#.\-][A-Za-z0-9]+)+|[A-Za-z]+(?:['’][A-Za-z]+)*|[஀-௿]+|\d+(?:[.,]\d+)*|[^\s\w]|\w"
)
_TAMIL_RE = re.compile(r"[஀-௿]")
_DROP_PUNCT = frozenset(".,?!;:\"'`’")
_PROTECTED = {tuple(canon(w) for w in phrase.split()) for phrase in PROTECTED_PHRASES}


@dataclass(frozen=True)
class NormalizedQuery:
    original: str
    query: str
    language: str  # "english" | "tanglish" | "tamil"
    time_sensitive: bool
    wants_news: bool
    translated: tuple[tuple[str, str], ...] = ()
    warnings: tuple[str, ...] = ()

    @property
    def changed(self) -> bool:
        return self.query != " ".join(self.original.split())


@dataclass(frozen=True)
class _Tok:
    raw: str
    key: tuple[str, str]  # (kind, comparison form)


def _tokens(text: str) -> list[_Tok]:
    out: list[_Tok] = []
    for raw in _TOKEN.findall(text):
        if _TAMIL_RE.match(raw):
            out.append(_Tok(raw, ("tamil", raw)))
        elif raw.isascii() and raw[0].isalpha():
            out.append(_Tok(raw, ("latin", canon(raw))))
        else:
            out.append(_Tok(raw, ("other", raw)))
    return out


def _strip_place_suffix(token: str) -> str | None:
    """'Chennaila' -> 'Chennai' for known places only; None if the token is not a place form."""
    lowered = token.lower()
    for suffix in sorted(PLACE_SUFFIXES, key=len, reverse=True):
        if lowered.endswith(suffix) and len(lowered) > len(suffix) + 2:
            base = PLACES.get(canon(lowered[: -len(suffix)]))
            if base:
                return base
    return None


def normalize_query(text: str, *, max_chars: int = 500) -> NormalizedQuery:
    original = unicodedata.normalize("NFC", text).strip()[:max_chars]
    flat = " ".join(original.split())
    has_tamil = bool(_TAMIL_RE.search(flat))
    toks = _tokens(flat)

    # Pass 1: find glossary matches (longest phrase first) and protected phrases.
    matches: dict[int, tuple[int, Entry, str]] = {}  # start -> (end, entry, source text)
    protected: set[int] = set()
    i = 0
    while i < len(toks):
        advanced = False
        for length in range(min(MAX_PHRASE, len(toks) - i), 0, -1):
            window = toks[i : i + length]
            kinds = {t.key[0] for t in window}
            if len(kinds) != 1:
                continue
            kind = kinds.pop()
            key = tuple(t.key[1] for t in window)
            if kind == "latin" and key in _PROTECTED:
                protected.update(range(i, i + length))
                i += length
                advanced = True
                break
            table = LATIN_GLOSSARY if kind == "latin" else TAMIL_GLOSSARY if kind == "tamil" else {}
            entry = table.get(key)
            if entry is not None:
                matches[i] = (i + length, entry, " ".join(t.raw for t in window))
                i += length
                advanced = True
                break
        if not advanced:
            i += 1

    strong = any(entry.strong for _, entry, _ in matches.values())
    language = "tamil" if has_tamil else ("tanglish" if strong else "english")
    warnings: list[str] = []
    if not strong:
        if has_tamil:
            warnings.append("untranslated_tamil")
        words = {t.raw.lower() for t in toks}
        return NormalizedQuery(
            original=original,
            query=flat,
            language=language,
            time_sensitive=bool(words & TIME_WORDS),
            wants_news=bool(words & NEWS_WORDS),
            warnings=tuple(warnings),
        )

    # Pass 2: rebuild the query. Weak words are translated here because a strong word is present.
    pieces: list[tuple[str, frozenset[str]]] = []
    translated: list[tuple[str, str]] = []
    previous_was_place = False
    index = 0
    while index < len(toks):
        tok = toks[index]
        if index in matches:
            end, entry, source = matches[index]
            if entry.english:
                pieces.append((entry.english, entry.tags))
                translated.append((source, entry.english))
            else:
                translated.append((source, ""))
            index = end
            previous_was_place = False
            continue
        kind, _ = tok.key
        if tok.raw in _DROP_PUNCT:
            index += 1
            continue
        if index in protected or kind != "latin":
            pieces.append((tok.raw, frozenset()))
            previous_was_place = False
            index += 1
            continue
        lowered = tok.raw.lower()
        if previous_was_place and lowered in PLACE_PARTICLES:
            translated.append((tok.raw, ""))
            previous_was_place = False
            index += 1
            continue
        place = PLACES.get(canon(tok.raw))
        attached = _strip_place_suffix(tok.raw) if place is None else None
        if place is not None or attached is not None:
            name = place or attached or tok.raw
            if attached is not None:
                translated.append((tok.raw, name))
            pieces.append((name, frozenset()))
            previous_was_place = True
        else:
            pieces.append((tok.raw, frozenset()))
            previous_was_place = False
        index += 1

    # Drop interrogative noise ("what", "which") when real content remains.
    content = [p for p in pieces if "stop" not in p[1]]
    if len(content) >= 2:
        pieces = content
    words: list[str] = []
    for word, _tags in pieces:
        if not words or words[-1].lower() != word.lower():
            words.append(word)
    query = " ".join(words).strip()
    if not any(c.isalnum() for c in query):
        warnings.append("empty_after_normalization")
        query = flat
    if has_tamil and _TAMIL_RE.search(query):
        warnings.append("untranslated_tamil")
    lowered_words = {w.lower() for w in query.split()}
    time_tagged = any("time" in entry.tags for _, entry, _ in matches.values())
    return NormalizedQuery(
        original=original,
        query=query,
        language=language,
        time_sensitive=time_tagged or bool(lowered_words & TIME_WORDS),
        wants_news=bool(lowered_words & NEWS_WORDS),
        translated=tuple(translated),
        warnings=tuple(warnings),
    )
