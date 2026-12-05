"""Provider adapters. Two wire formats: OpenAI-compatible SSE, and Ollama native NDJSON.

Each adapter yields ``StreamChunk`` objects and raises typed ``ProviderError`` subclasses.
A stream that ends without a terminal signal is an error, never a silent truncation.
"""

from __future__ import annotations

import json
from abc import ABC, abstractmethod
from collections.abc import AsyncIterator, Sequence
from datetime import UTC, datetime
from email.utils import parsedate_to_datetime
from typing import Any

import httpx

from eliza.core.config import ProviderSpec
from eliza.core.errors import (
    ModelNotFound,
    ProviderAuthError,
    ProviderBadRequest,
    ProviderError,
    ProviderUnavailable,
    RateLimited,
)
from eliza.privacy.wall import EXT_PRIVATE
from eliza.router.models import Message, StreamChunk

_BODY_LIMIT = 200


def parse_retry_after(value: str | None) -> float | None:
    """Parse a ``Retry-After`` header (delta-seconds or HTTP date) into seconds."""
    if not value:
        return None
    text = value.strip()
    try:
        return max(0.0, float(text))
    except ValueError:
        pass
    try:
        when = parsedate_to_datetime(text)
    except (TypeError, ValueError):
        return None
    if when.tzinfo is None:
        when = when.replace(tzinfo=UTC)
    return max(0.0, (when - datetime.now(UTC)).total_seconds())


def normalize_finish(reason: str | None) -> str | None:
    if reason is None:
        return None
    lowered = reason.lower()
    if lowered in {"length", "max_tokens"}:
        return "length"
    if lowered in {"content_filter", "safety", "blocked"}:
        return "content_filter"
    return "stop"


def error_for_status(
    provider: str, status: int, body: str, headers: httpx.Headers
) -> ProviderError:
    snippet = body.strip().replace("\n", " ")[:_BODY_LIMIT]
    message = f"HTTP {status}: {snippet}" if snippet else f"HTTP {status}"
    if status == 429:
        return RateLimited(provider, message, parse_retry_after(headers.get("retry-after")))
    if status in (401, 403):
        return ProviderAuthError(provider, message)
    if status == 404:
        return ModelNotFound(provider, message)
    if status in (400, 413, 422):
        return ProviderBadRequest(provider, message)
    return ProviderUnavailable(provider, message)


class Provider(ABC):
    def __init__(
        self,
        spec: ProviderSpec,
        client: httpx.AsyncClient,
        api_key: str | None,
        *,
        read_timeout: float,
    ) -> None:
        self.spec = spec
        self._client = client
        self._api_key = api_key
        self._read_timeout = read_timeout

    @abstractmethod
    def stream(
        self, messages: Sequence[Message], *, model: str, max_tokens: int, private: bool
    ) -> AsyncIterator[StreamChunk]: ...

    def _timeout(self) -> httpx.Timeout:
        return httpx.Timeout(connect=5.0, read=self._read_timeout, write=10.0, pool=5.0)

    @staticmethod
    def _wire_messages(messages: Sequence[Message]) -> list[dict[str, str]]:
        return [{"role": m.role, "content": m.content} for m in messages]


class OpenAICompatProvider(Provider):
    """Groq, OpenRouter and Gemini's OpenAI-compatible endpoint."""

    async def stream(
        self, messages: Sequence[Message], *, model: str, max_tokens: int, private: bool
    ) -> AsyncIterator[StreamChunk]:
        name = self.spec.name
        url = self.spec.base_url.rstrip("/") + "/chat/completions"
        payload = {
            "model": model,
            "messages": self._wire_messages(messages),
            "stream": True,
            "max_tokens": max_tokens,
        }
        headers = {"Content-Type": "application/json", "Accept": "text/event-stream"}
        if self._api_key:
            headers["Authorization"] = f"Bearer {self._api_key}"
        finished = False
        try:
            async with self._client.stream(
                "POST",
                url,
                json=payload,
                headers=headers,
                timeout=self._timeout(),
                extensions={EXT_PRIVATE: private},
            ) as response:
                if response.status_code != 200:
                    body = (await response.aread()).decode("utf-8", errors="replace")
                    raise error_for_status(name, response.status_code, body, response.headers)
                async for line in response.aiter_lines():
                    chunk = self._decode_line(name, line)
                    if chunk is None:
                        continue
                    if chunk == "DONE":
                        if not finished:
                            yield StreamChunk(finish_reason="stop")
                        finished = True
                        break
                    if chunk.finish_reason:
                        finished = True
                    yield chunk
        except httpx.TimeoutException as exc:
            raise ProviderUnavailable(name, "request timed out") from exc
        except httpx.HTTPError as exc:
            raise ProviderUnavailable(name, f"transport error: {type(exc).__name__}") from exc
        if not finished:
            raise ProviderUnavailable(name, "stream ended without a terminal signal")

    @staticmethod
    def _decode_line(provider: str, line: str) -> StreamChunk | str | None:
        text = line.strip()
        if not text or text.startswith(":") or not text.startswith("data:"):
            return None
        data = text[5:].strip()
        if data == "[DONE]":
            return "DONE"
        try:
            obj: Any = json.loads(data)
        except json.JSONDecodeError as exc:
            raise ProviderUnavailable(provider, "malformed stream chunk") from exc
        if not isinstance(obj, dict):
            raise ProviderUnavailable(provider, "unexpected stream chunk shape")
        if "error" in obj:
            raise ProviderUnavailable(
                provider, f"in-stream error: {str(obj['error'])[:_BODY_LIMIT]}"
            )
        choices = obj.get("choices") or []
        if not choices:
            return None
        choice = choices[0] or {}
        delta = choice.get("delta") or {}
        content = delta.get("content") or ""
        finish = normalize_finish(choice.get("finish_reason"))
        if not content and finish is None:
            return None
        return StreamChunk(text=content, finish_reason=finish)


class OllamaProvider(Provider):
    """Ollama native ``/api/chat`` (NDJSON); ``keep_alive`` lets the model unload on idle."""

    async def stream(
        self, messages: Sequence[Message], *, model: str, max_tokens: int, private: bool
    ) -> AsyncIterator[StreamChunk]:
        name = self.spec.name
        url = self.spec.base_url.rstrip("/") + "/api/chat"
        payload = {
            "model": model,
            "messages": self._wire_messages(messages),
            "stream": True,
            "keep_alive": self.spec.keep_alive,
            "options": {"num_predict": max_tokens},
        }
        finished = False
        try:
            async with self._client.stream(
                "POST",
                url,
                json=payload,
                timeout=self._timeout(),
                extensions={EXT_PRIVATE: private},
            ) as response:
                if response.status_code != 200:
                    body = (await response.aread()).decode("utf-8", errors="replace")
                    if response.status_code == 404:
                        raise ModelNotFound(
                            name, f"model {model!r} not pulled: ollama pull {model}"
                        )
                    raise error_for_status(name, response.status_code, body, response.headers)
                async for line in response.aiter_lines():
                    if not line.strip():
                        continue
                    try:
                        obj: Any = json.loads(line)
                    except json.JSONDecodeError as exc:
                        raise ProviderUnavailable(name, "malformed stream chunk") from exc
                    if not isinstance(obj, dict):
                        raise ProviderUnavailable(name, "unexpected stream chunk shape")
                    if "error" in obj:
                        err = str(obj["error"])[:_BODY_LIMIT]
                        if "not found" in err.lower():
                            raise ModelNotFound(name, f"{err} (ollama pull {model})")
                        raise ProviderUnavailable(name, f"in-stream error: {err}")
                    text = (obj.get("message") or {}).get("content") or ""
                    if obj.get("done"):
                        reason = normalize_finish(obj.get("done_reason") or "stop")
                        finished = True
                        yield StreamChunk(text=text, finish_reason=reason)
                        break
                    if text:
                        yield StreamChunk(text=text)
        except httpx.ConnectError as exc:
            raise ProviderUnavailable(
                name, f"cannot connect to Ollama at {self.spec.base_url} (is it running?)"
            ) from exc
        except httpx.TimeoutException as exc:
            raise ProviderUnavailable(name, "request timed out") from exc
        except httpx.HTTPError as exc:
            raise ProviderUnavailable(name, f"transport error: {type(exc).__name__}") from exc
        if not finished:
            raise ProviderUnavailable(name, "stream ended without a terminal signal")


def build_provider(
    spec: ProviderSpec,
    client: httpx.AsyncClient,
    api_key: str | None,
    *,
    read_timeout: float,
) -> Provider:
    cls = OllamaProvider if spec.kind == "ollama" else OpenAICompatProvider
    return cls(spec, client, api_key, read_timeout=read_timeout)
