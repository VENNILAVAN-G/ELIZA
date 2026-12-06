"""Search backend interface and the ddgs implementation.

``ddgs`` owns its own sockets, so the transport-level PrivacyWall cannot see its traffic. The wall
is therefore enforced at the call boundary (``require_internet``) before any search call. Result
titles, snippets and URLs are attacker-influenced: text is tainted and URLs are validated before
any fetch.
"""

from __future__ import annotations

import asyncio
from collections.abc import Callable
from datetime import date
from typing import Any, Protocol

from eliza.core.config import GroundingConfig
from eliza.core.errors import FetchBlocked, SearchUnavailable
from eliza.grounding.extract import sane_date
from eliza.grounding.models import SearchHit
from eliza.grounding.safe_fetch import check_url_syntax
from eliza.privacy.untrusted import TaintedStr
from eliza.privacy.wall import PrivacyWall


class SearchBackend(Protocol):
    name: str

    async def search(
        self, query: str, *, news: bool, timelimit: str | None, private: bool
    ) -> list[SearchHit]: ...


def _clean(value: Any, limit: int) -> str:
    text = value if isinstance(value, str) else ""
    return " ".join("".join(c for c in text if c.isprintable() or c.isspace()).split())[:limit]


def parse_hits(rows: list[dict[str, Any]], *, today: date | None = None) -> list[SearchHit]:
    """Validate and normalize raw ddgs rows. Unusable or unsafe-looking rows are dropped."""
    hits: list[SearchHit] = []
    seen: set[str] = set()
    for row in rows:
        if not isinstance(row, dict):
            continue
        url = row.get("href") or row.get("url")
        if not isinstance(url, str):
            continue
        try:
            check_url_syntax(url)
        except FetchBlocked:
            continue
        if url in seen:
            continue
        seen.add(url)
        published, _ = sane_date(
            row.get("date") if isinstance(row.get("date"), str) else None, today=today
        )
        hits.append(
            SearchHit(
                title=TaintedStr(_clean(row.get("title"), 200)),
                url=url,
                snippet=TaintedStr(_clean(row.get("body"), 500)),
                published=published,
            )
        )
    return hits


class DdgsSearch:
    name = "ddgs"

    def __init__(
        self,
        config: GroundingConfig,
        wall: PrivacyWall,
        *,
        factory: Callable[[], Any] | None = None,
    ) -> None:
        self._config = config
        self._wall = wall
        self._factory = factory

    def _blocking_search(self, query: str, news: bool, timelimit: str | None) -> list[dict]:
        from ddgs import DDGS
        from ddgs.exceptions import DDGSException, RatelimitException, TimeoutException

        client = (
            self._factory() if self._factory else DDGS(timeout=int(self._config.search_timeout))
        )
        kwargs: dict[str, Any] = {
            "region": self._config.region,
            "safesearch": "moderate",
            "max_results": self._config.max_results,
        }
        if timelimit:
            kwargs["timelimit"] = timelimit
        try:
            return list(client.news(query, **kwargs) if news else client.text(query, **kwargs))
        except RatelimitException as exc:
            raise SearchUnavailable("ddgs rate limited") from exc
        except TimeoutException as exc:
            raise SearchUnavailable("ddgs timed out") from exc
        except DDGSException as exc:
            if "no results" in str(exc).lower():
                return []
            raise SearchUnavailable(f"ddgs failed: {str(exc)[:120]}") from exc
        except (OSError, ValueError) as exc:
            raise SearchUnavailable(f"ddgs transport error: {type(exc).__name__}") from exc

    async def search(
        self, query: str, *, news: bool, timelimit: str | None, private: bool
    ) -> list[SearchHit]:
        self._wall.require_internet(private=private, purpose="web search")
        try:
            rows = await asyncio.wait_for(
                asyncio.to_thread(self._blocking_search, query, news, timelimit),
                timeout=self._config.search_timeout + 5,
            )
        except TimeoutError as exc:
            raise SearchUnavailable("ddgs timed out") from exc
        return parse_hits(rows)
