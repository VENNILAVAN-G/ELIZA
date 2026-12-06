"""Gemini native search grounding (``google_search`` tool) over the native REST endpoint.

The OpenAI-compatible layer does not expose grounding cleanly, so this is a dedicated adapter with
its own in-process daily counter (the ``grounded_search`` capability). Notes on the response:
source URIs are ``vertexaisearch.cloud.google.com`` redirect links, not the publisher URLs, and no
publication dates are provided. ELIZA never fetches these URIs; they are shown as citations only.
"""

from __future__ import annotations

import time
from datetime import UTC, datetime
from urllib.parse import urlsplit

import httpx

from eliza.core.config import GroundingConfig
from eliza.core.credentials import get_secret
from eliza.core.errors import GroundingError, SearchUnavailable
from eliza.grounding.models import GroundedAnswer, Source
from eliza.privacy.untrusted import TaintedStr
from eliza.privacy.wall import EXT_PRIVATE, PrivacyWall, build_client

BASE_URL = "https://generativelanguage.googleapis.com/v1beta"
_PROMPT = (
    "Answer the question using Google Search. Be concise and factual, state dates for "
    "time-sensitive facts, and say so if you cannot find reliable current information.\n\n"
    "Question: {question}"
)


class GeminiGrounding:
    name = "gemini_grounding"

    def __init__(
        self,
        config: GroundingConfig,
        wall: PrivacyWall,
        *,
        transport: httpx.AsyncBaseTransport | None = None,
        api_key: str | None = None,
        clock=time.time,
    ) -> None:
        self._config = config
        self._wall = wall
        self._key = api_key
        self._clock = clock
        self._day = ""
        self._used = 0
        self._client = build_client(
            wall, transport=transport, connect_timeout=config.connect_timeout, read_timeout=30.0
        )

    @property
    def model(self) -> str:
        return self._config.gemini_model

    def available(self) -> bool:
        return bool(self._key or get_secret(self._config.gemini_api_key_env))

    def _count(self) -> None:
        day = datetime.fromtimestamp(self._clock(), UTC).strftime("%Y-%m-%d")
        if day != self._day:
            self._day, self._used = day, 0
        if self._used >= self._config.gemini_max_per_day:
            raise SearchUnavailable("gemini grounding daily cap reached")
        self._used += 1

    async def aclose(self) -> None:
        await self._client.aclose()

    async def answer(self, question: str, *, private: bool) -> GroundedAnswer:
        self._wall.require_internet(private=private, purpose="gemini grounding")
        key = self._key or get_secret(self._config.gemini_api_key_env)
        if not key:
            raise SearchUnavailable("gemini api key not set")
        self._count()
        body = {
            "contents": [{"role": "user", "parts": [{"text": _PROMPT.format(question=question)}]}],
            "tools": [{"google_search": {}}],
            "generationConfig": {"maxOutputTokens": 1024, "temperature": 0.2},
        }
        url = f"{BASE_URL}/models/{self._config.gemini_model}:generateContent"
        try:
            response = await self._client.post(
                url,
                json=body,
                headers={"x-goog-api-key": key},
                extensions={EXT_PRIVATE: private},
            )
        except httpx.TimeoutException as exc:
            raise SearchUnavailable("gemini grounding timed out") from exc
        except httpx.HTTPError as exc:
            raise SearchUnavailable(f"gemini transport error: {type(exc).__name__}") from exc
        if response.status_code in (429, 500, 502, 503, 504):
            raise SearchUnavailable(f"gemini grounding http {response.status_code}")
        if response.status_code != 200:
            raise GroundingError(
                f"gemini grounding rejected the request: http {response.status_code}"
            )
        return self._parse(response)

    def _parse(self, response: httpx.Response) -> GroundedAnswer:
        try:
            data = response.json()
            candidate = data["candidates"][0]
            parts = candidate.get("content", {}).get("parts", [])
            text = "".join(p.get("text", "") for p in parts if isinstance(p, dict)).strip()
            meta = candidate.get("groundingMetadata") or {}
            chunks = meta.get("groundingChunks") or []
        except (ValueError, KeyError, IndexError, TypeError, AttributeError) as exc:
            raise GroundingError("gemini grounding returned an unexpected response") from exc
        if not text:
            raise GroundingError("gemini grounding returned no text")
        retrieved = datetime.fromtimestamp(self._clock(), UTC).isoformat(timespec="seconds")
        sources: list[Source] = []
        for chunk in chunks:
            web = chunk.get("web") if isinstance(chunk, dict) else None
            uri = web.get("uri") if isinstance(web, dict) else None
            if not isinstance(uri, str) or urlsplit(uri).scheme not in ("http", "https"):
                continue
            title = web.get("title") if isinstance(web.get("title"), str) else ""
            sources.append(
                Source(
                    n=len(sources) + 1,
                    title=TaintedStr(title[:200]),
                    url=uri[:2000],
                    host=(urlsplit(uri).hostname or "")[:100],
                    text=TaintedStr(""),
                    mode="provider",
                    published=None,
                    retrieved_at=retrieved,
                )
            )
        queries = tuple(str(q)[:200] for q in (meta.get("webSearchQueries") or [])[:5])
        return GroundedAnswer(TaintedStr(text), tuple(sources), queries)
