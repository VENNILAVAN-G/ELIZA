"""Page text and date extraction (trafilatura). Output is tainted web text."""

from __future__ import annotations

import asyncio
from dataclasses import dataclass
from datetime import UTC, date, datetime

import trafilatura

from eliza.privacy.untrusted import TaintedStr

_MIN_DATE = date(1995, 1, 1)


@dataclass(frozen=True)
class Extracted:
    title: TaintedStr
    text: TaintedStr
    published: date | None
    date_rejected: bool = False


def sane_date(value: str | None, *, today: date | None = None) -> tuple[date | None, bool]:
    """Parse an ISO date. Returns (date, rejected). Future or pre-1995 dates are rejected."""
    if not value:
        return None, False
    try:
        parsed = date.fromisoformat(value[:10])
    except ValueError:
        return None, True
    now = today or datetime.now(UTC).date()
    if parsed < _MIN_DATE or (parsed - now).days > 1:
        return None, True
    return parsed, False


def extract_page(html: str, *, max_chars: int, today: date | None = None) -> Extracted | None:
    text = trafilatura.extract(html, favor_precision=True)
    if not text or not text.strip():
        return None
    meta = trafilatura.extract_metadata(html)
    published, rejected = sane_date(getattr(meta, "date", None), today=today)
    title = (getattr(meta, "title", None) or "").strip()
    return Extracted(
        title=TaintedStr(title[:200]),
        text=TaintedStr(" ".join(text.split())[:max_chars]),
        published=published,
        date_rejected=rejected,
    )


async def extract_page_async(
    html: str, *, max_chars: int, today: date | None = None
) -> Extracted | None:
    return await asyncio.to_thread(extract_page, html, max_chars=max_chars, today=today)
