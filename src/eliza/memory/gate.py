"""The deterministic write-gate. Pure functions: no model, no network, no randomness.

Order of checks is fixed, and the first match wins, so a rejection reason is reproducible.
These are heuristics tuned for precision on obvious noise; they are not a classifier, and they
do not (and cannot) detect text that was laundered through ``str()`` from untrusted data.
"""

from __future__ import annotations

import hashlib
import re
import unicodedata

from eliza.core.config import MemoryConfig
from eliza.memory.models import Candidate, Provenance, Status
from eliza.privacy.reader import ReaderResult
from eliza.privacy.untrusted import TaintedStr, Untrusted

_SMALLTALK = frozenset(
    [
        "hi",
        "hello",
        "there",
        "hey",
        "yo",
        "sup",
        "thanks",
        "thank",
        "thx",
        "you",
        "ok",
        "okay",
        "k",
        "yes",
        "no",
        "yeah",
        "yep",
        "nope",
        "bye",
        "goodbye",
        "good",
        "morning",
        "afternoon",
        "evening",
        "night",
        "please",
        "sure",
        "cool",
        "nice",
        "great",
        "hmm",
        "hmmm",
        "lol",
        "haha",
        "welcome",
        "so",
        "much",
        "very",
        "is",
        "that",
        "all",
        "right",
        "fine",
        "alright",
    ]
)
_FAST_PATH = re.compile(
    r"^(open|launch|start|close|quit|exit|kill|run|play|pause|resume|stop|mute|unmute|lock|"
    r"shutdown|shut down|restart|reboot|sleep|hibernate|screenshot|take a screenshot|volume|"
    r"set volume|increase|decrease|turn on|turn off|switch to|go to|search for|google|show me)\b",
    re.IGNORECASE,
)
_REFUSAL = re.compile(
    r"^(i['’]?m sorry|i am sorry|sorry,|i can['’]?t (help|assist|do)|i cannot|i['’]?m unable|"
    r"i am unable|as an ai\b|unfortunately,? i|error[:\s]|traceback \(most recent call last\))"
    r"|\b(provider_error|rate_limited|all_providers_failed|no_eligible_provider|internal_error|"
    r"privacy_violation|content_blocked)\b",
    re.IGNORECASE,
)
_SECRET_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("api_key", re.compile(r"\b(?:sk|gsk|pk|rk)[-_][A-Za-z0-9_-]{16,}")),
    ("api_key", re.compile(r"\bAIza[0-9A-Za-z_-]{20,}")),
    ("api_key", re.compile(r"\b(?:ghp|gho|ghs|github_pat)_[A-Za-z0-9_]{20,}")),
    ("api_key", re.compile(r"\bxox[abprs]-[A-Za-z0-9-]{10,}")),
    ("private_key", re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----")),
    (
        "credential",
        re.compile(
            r"\b(password|passwd|pwd|passcode|otp|pin|cvv|secret)\s*(?:is|[:=])\s*\S+", re.I
        ),
    ),
    ("id_number", re.compile(r"(?<!\d)(?<!\d[ -])\d{4}[ -]?\d{4}[ -]?\d{4}(?![ -]?\d)")),
)
_LONG_TOKEN = re.compile(r"(?<![A-Za-z0-9+/_=-])[A-Za-z0-9+/_=-]{32,}(?![A-Za-z0-9+/_=-])")
_DIGIT_RUN = re.compile(r"(?<!\d)(?:\d[ -]?){13,19}(?!\d)")
_NEGATION = re.compile(
    r"\b(not|no|never|cannot|nothing|none|without|dont|doesnt|didnt|wont|isnt|arent|cant)\b|n['’]t\b",
    re.IGNORECASE,
)
_NUMBER = re.compile(r"\d+(?:[.,]\d+)?")


def normalize(text: str) -> str:
    """NFKC + casefold, then keep letters, numbers and combining marks (so Tamil stays intact)."""
    folded = unicodedata.normalize("NFKC", text).casefold()
    kept = "".join(c if unicodedata.category(c)[0] in "LNM" else " " for c in folded)
    return " ".join(kept.split())


def norm_hash(text: str) -> str:
    return hashlib.sha256(normalize(text).encode("utf-8")).hexdigest()


def has_negation(text: str) -> bool:
    return bool(_NEGATION.search(unicodedata.normalize("NFKC", text)))


def numbers_in(text: str) -> frozenset[str]:
    return frozenset(_NUMBER.findall(unicodedata.normalize("NFKC", text)))


def _luhn_ok(digits: str) -> bool:
    total, flip = 0, False
    for ch in reversed(digits):
        d = int(ch)
        if flip:
            d *= 2
            if d > 9:
                d -= 9
        total += d
        flip = not flip
    return total % 10 == 0


def find_secret(text: str) -> str | None:
    """Return a category name if the text looks like a secret or an ID number, else None."""
    for category, pattern in _SECRET_PATTERNS:
        if pattern.search(text):
            return category
    for match in _DIGIT_RUN.finditer(text):
        digits = re.sub(r"\D", "", match.group())
        if 13 <= len(digits) <= 19 and _luhn_ok(digits):
            return "card_number"
    for match in _LONG_TOKEN.finditer(text):
        token = match.group()
        if any(c.isdigit() for c in token) and any(c.isalpha() for c in token):
            return "token"
    return None


class WriteGate:
    def __init__(self, config: MemoryConfig) -> None:
        self._config = config

    def screen(self, candidate: Candidate) -> str | None:
        """Return a rejection reason, or None if the candidate may proceed."""
        text = candidate.text
        if isinstance(text, Untrusted | TaintedStr | ReaderResult):
            return "tainted_input"
        if not isinstance(text, str):
            return "not_text"
        cleaned = " ".join(text.split())
        if not cleaned:
            return "empty"
        if len(cleaned) > self._config.max_text_chars:
            return "too_long"
        secret = find_secret(cleaned)
        if secret is not None:
            return f"sensitive_{secret}"
        if _REFUSAL.search(cleaned):
            return "error_or_refusal"
        words = normalize(cleaned).split()
        if cleaned.endswith("?"):
            return "question"
        if _FAST_PATH.match(cleaned) and len(words) <= 6:
            return "fast_path_command"
        if words and all(w in _SMALLTALK for w in words):
            return "smalltalk"
        if len(cleaned.split()) < self._config.min_words:
            return "too_short"
        return None

    @staticmethod
    def clean(text: str) -> str:
        return " ".join(text.split())

    @staticmethod
    def status_for(provenance: Provenance) -> Status:
        if provenance in (Provenance.USER_STATED, Provenance.OBSERVED):
            return Status.ACTIVE
        return Status.PENDING

    @staticmethod
    def may_merge(a: str, b: str) -> bool:
        """Guard for semantic merges: similar-looking texts that differ in polarity or numbers
        are different facts ("I like X" vs "I do not like X", "16 GB" vs "32 GB")."""
        return has_negation(a) == has_negation(b) and numbers_in(a) == numbers_in(b)
