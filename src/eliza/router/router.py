"""The LLM router: eligibility, failover, cooldowns, and automatic continuation.

Guarantees:
- A private request only ever reaches local providers (see ``eliza.privacy.wall``).
- Every failover, cooldown, circuit opening, and exhaustion is written to the audit log.
  Prompts and completions are never audited.
- A reply cut off by a token cap (``finish_reason == "length"``) or a mid-stream failure is
  continued, on the same provider or the next one, up to ``max_continuations``. If the cap is
  still hit, the final event reports ``truncated=True`` instead of pretending the reply is whole.
"""

from __future__ import annotations

import asyncio
import time
from collections.abc import AsyncIterator, Callable, Sequence
from typing import Any

import httpx

from eliza.core.audit import AuditLog
from eliza.core.config import RouterConfig
from eliza.core.credentials import get_secret
from eliza.core.errors import (
    AllProvidersFailed,
    ContentBlocked,
    NoEligibleProvider,
    ProviderAuthError,
    ProviderError,
    RateLimited,
)
from eliza.privacy.wall import PrivacyWall, build_client
from eliza.router.models import (
    DoneEvent,
    Message,
    RouterEvent,
    RouterRequest,
    StatusEvent,
    TokenEvent,
)
from eliza.router.providers import Provider, build_provider
from eliza.router.quota import ProviderHealth, estimate_tokens

CONTINUE_PROMPT = (
    "Continue your previous reply from exactly where it stopped. "
    "Do not repeat or summarize earlier text."
)


class Router:
    def __init__(
        self,
        config: RouterConfig,
        wall: PrivacyWall,
        audit: AuditLog,
        *,
        client: httpx.AsyncClient | None = None,
        secret_getter: Callable[[str], str | None] = get_secret,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self.config = config
        self.wall = wall
        self.audit = audit
        self._owns_client = client is None
        self._client = client or build_client(
            wall, connect_timeout=config.connect_timeout, read_timeout=config.read_timeout
        )
        self._providers: dict[str, Provider] = {}
        self._health: dict[str, ProviderHealth] = {}
        self._has_key: dict[str, bool] = {}
        for spec in config.providers:
            key = secret_getter(spec.api_key_env) if spec.api_key_env else None
            read_timeout = config.local_read_timeout if spec.local else config.read_timeout
            self._providers[spec.name] = build_provider(
                spec, self._client, key, read_timeout=read_timeout
            )
            self._has_key[spec.name] = spec.local or bool(key)
            self._health[spec.name] = ProviderHealth(
                spec.name,
                rpm=spec.rpm,
                tpm=spec.tpm,
                failure_threshold=config.circuit_failure_threshold,
                circuit_open_seconds=config.circuit_open_seconds,
                default_cooldown=config.default_cooldown_seconds,
                clock=clock,
            )

    async def aclose(self) -> None:
        if self._owns_client:
            await self._client.aclose()

    # ------------------------------------------------------------------ status

    def status(self) -> dict[str, Any]:
        providers = []
        degraded = False
        for name in self.config.chain:
            spec = self.config.spec(name)
            snap = self._health[name].snapshot()
            usable = spec.enabled and self._has_key[name]
            if usable and snap["state"] != "ok":
                degraded = True
            providers.append(
                {
                    "name": name,
                    "local": spec.local,
                    "enabled": spec.enabled,
                    "has_key": self._has_key[name],
                    **snap,
                }
            )
        return {"degraded": degraded, "providers": providers}

    # --------------------------------------------------------------- internals

    async def _audit(self, event: str, data: dict[str, Any]) -> None:
        await asyncio.to_thread(self.audit.append, event, data)

    def _eligible(self, request: RouterRequest) -> tuple[list[str], dict[str, str]]:
        names: list[str] = []
        reasons: dict[str, str] = {}
        prompt_tokens = estimate_tokens("".join(m.content for m in request.messages))
        for name in self.config.chain:
            spec = self.config.spec(name)
            if not spec.enabled:
                reasons[name] = "disabled"
            elif not self.wall.permits(spec, private=request.private):
                reasons[name] = "privacy_wall"
            elif not self._has_key[name]:
                reasons[name] = "no_key"
            else:
                ok, why = self._health[name].available(prompt_tokens)
                if ok:
                    names.append(name)
                else:
                    reasons[name] = why
        return names, reasons

    @staticmethod
    def _compose(messages: Sequence[Message], emitted: str) -> list[Message]:
        if not emitted:
            return list(messages)
        return [*messages, Message("assistant", emitted), Message("user", CONTINUE_PROMPT)]

    async def _record_failure(self, name: str, failure: ProviderError, request_id: str) -> None:
        health = self._health[name]
        if isinstance(failure, RateLimited):
            seconds = health.on_rate_limited(failure.retry_after)
            await self._audit("router.cooldown", {"provider": name, "seconds": round(seconds, 1)})
        elif isinstance(failure, ProviderAuthError):
            health.on_auth_error()
            await self._audit("router.auth_disabled", {"provider": name})
        elif health.on_failure(failure.code):
            await self._audit("router.circuit_open", {"provider": name, "reason": failure.code})
        _ = request_id

    # ------------------------------------------------------------------ stream

    async def stream(self, request: RouterRequest) -> AsyncIterator[RouterEvent]:
        names, reasons = self._eligible(request)
        blocked = [n for n, why in reasons.items() if why == "privacy_wall"]
        if blocked:
            await self._audit(
                "router.privacy_filter", {"request_id": request.request_id, "blocked": blocked}
            )
        if not names:
            await self._audit(
                "router.no_eligible", {"request_id": request.request_id, "reasons": reasons}
            )
            raise NoEligibleProvider(reasons)

        emitted = ""
        continuations = 0
        failovers = 0
        errors: dict[str, str] = {}

        for name in names:
            provider = self._providers[name]
            health = self._health[name]
            spec = provider.spec
            self.wall.require(spec, private=request.private)
            model = spec.model_for(request.tier)

            while True:
                messages = self._compose(request.messages, emitted)
                health.record_request(estimate_tokens("".join(m.content for m in messages)))
                piece = ""
                finish: str | None = None
                failure: ProviderError | None = None
                try:
                    async for chunk in provider.stream(
                        messages,
                        model=model,
                        max_tokens=self.config.max_tokens_per_call,
                        private=request.private,
                    ):
                        if chunk.text:
                            piece += chunk.text
                            emitted += chunk.text
                            yield TokenEvent(chunk.text)
                        if chunk.finish_reason:
                            finish = chunk.finish_reason
                except ProviderError as exc:
                    failure = exc
                health.record_completion(estimate_tokens(piece) if piece else 0)

                if failure is not None:
                    await self._record_failure(name, failure, request.request_id)
                    await self._audit(
                        "router.failover",
                        {
                            "request_id": request.request_id,
                            "provider": name,
                            "reason": failure.code,
                            "partial_chars": len(emitted),
                        },
                    )
                    failovers += 1
                    errors[name] = failure.code
                    yield StatusEvent("failover", {"provider": name, "reason": failure.code})
                    break

                if finish == "content_filter":
                    raise ContentBlocked(name, "provider stopped the reply (content filter)")

                health.on_success()
                if finish == "length" and continuations < self.config.max_continuations:
                    continuations += 1
                    await self._audit(
                        "router.continue",
                        {"request_id": request.request_id, "provider": name, "n": continuations},
                    )
                    yield StatusEvent("continuing", {"provider": name, "n": continuations})
                    continue

                yield DoneEvent(
                    provider=name,
                    model=model,
                    finish_reason=finish or "stop",
                    truncated=finish == "length",
                    continuations=continuations,
                    failovers=failovers,
                )
                return

        await self._audit(
            "router.exhausted",
            {"request_id": request.request_id, "errors": errors, "partial_chars": len(emitted)},
        )
        raise AllProvidersFailed(errors)
