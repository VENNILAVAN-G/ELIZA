"""UNTRUSTED_DATA primitives.

Untrusted text (WhatsApp, SMS, email, web pages, files, notifications, forwarder payloads) is
wrapped in ``Untrusted``. It cannot be turned into a string by accident. Only the Reader (a
tool-less model call) can open it, and the Reader returns a typed result.

Important limits, stated honestly: these types are tripwires against accidental leaks inside
this codebase. They are not a data-flow analysis and do not stop hostile code running in the
same process. The real protection is structural: the planner and every tool-calling context
receive only the typed Reader output, never raw untrusted text.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any, NoReturn

from eliza.core.errors import SecurityError

_TOKEN = object()


class ReaderCapability:
    """Proof that the caller is the Reader. Constructed only inside ``eliza.privacy.reader``."""

    __slots__ = ()

    def __init__(self, token: object) -> None:
        if token is not _TOKEN:
            raise SecurityError("ReaderCapability may only be created by the Reader")


class Untrusted:
    """Opaque container for text that must never reach a tool-calling context."""

    __slots__ = ("_text", "source")

    def __init__(self, text: str, source: str) -> None:
        self._text = text
        self.source = source

    def __repr__(self) -> str:
        return f"Untrusted(source={self.source!r}, chars={len(self._text)})"

    def __str__(self) -> str:
        return f"[UNTRUSTED:{self.source}]"

    def __format__(self, format_spec: str) -> str:
        return str(self)

    def __bytes__(self) -> bytes:
        raise TypeError("Untrusted data cannot be converted to bytes")

    def __reduce__(self) -> NoReturn:
        raise TypeError("Untrusted data cannot be pickled")

    def __len__(self) -> int:
        return len(self._text)

    def reveal(self, capability: ReaderCapability) -> str:
        if not isinstance(capability, ReaderCapability):
            raise SecurityError("untrusted text may only be opened by the Reader")
        return self._text


class TaintedStr(str):
    """A string derived from untrusted data. Tool arguments must never contain one.

    A tripwire for direct pass-through: common str operations keep the taint, but arbitrary
    formatting can still produce a plain ``str``.
    """

    __slots__ = ()

    def __add__(self, other: str) -> TaintedStr:
        return TaintedStr(str.__add__(self, other))

    def __radd__(self, other: str) -> TaintedStr:
        return TaintedStr(other + str(self))

    def __getitem__(self, key: Any) -> TaintedStr:
        return TaintedStr(str.__getitem__(self, key))

    def strip(self, chars: str | None = None) -> TaintedStr:
        return TaintedStr(str.strip(self, chars))

    def lower(self) -> TaintedStr:
        return TaintedStr(str.lower(self))

    def upper(self) -> TaintedStr:
        return TaintedStr(str.upper(self))

    def replace(self, old: str, new: str, count: int = -1) -> TaintedStr:
        return TaintedStr(str.replace(self, old, new, count))


def contains_taint(value: object) -> bool:
    if isinstance(value, Untrusted | TaintedStr):
        return True
    if isinstance(value, Mapping):
        return any(contains_taint(k) or contains_taint(v) for k, v in value.items())
    if isinstance(value, list | tuple | set | frozenset):
        return any(contains_taint(item) for item in value)
    return False


def assert_clean_tool_args(args: Mapping[str, object]) -> None:
    """Refuse tool arguments that carry untrusted or tainted data."""
    if contains_taint(args):
        raise SecurityError("tool arguments contain data derived from untrusted input")
