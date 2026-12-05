"""Per-provider health: rolling quota windows, cooldowns, and a circuit breaker."""

from __future__ import annotations

import time
from collections import deque
from collections.abc import Callable
from typing import Any

WINDOW_SECONDS = 60.0
MAX_COOLDOWN_SECONDS = 3600.0


def estimate_tokens(text: str) -> int:
    """Rough token estimate (about four characters per token). Used only for budgeting."""
    return max(1, len(text) // 4)


class ProviderHealth:
    def __init__(
        self,
        name: str,
        *,
        rpm: int | None = None,
        tpm: int | None = None,
        failure_threshold: int = 3,
        circuit_open_seconds: float = 120.0,
        default_cooldown: float = 60.0,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self.name = name
        self.rpm = rpm
        self.tpm = tpm
        self._threshold = failure_threshold
        self._open_seconds = circuit_open_seconds
        self._default_cooldown = default_cooldown
        self._clock = clock
        self._requests: deque[float] = deque()
        self._tokens: deque[tuple[float, int]] = deque()
        self.cooldown_until = 0.0
        self.circuit_open_until = 0.0
        self.consecutive_failures = 0
        self.auth_disabled = False
        self.attempts = 0
        self.successes = 0
        self.failures = 0
        self.rate_limits = 0
        self.last_error: str | None = None

    def _prune(self, now: float) -> None:
        while self._requests and now - self._requests[0] >= WINDOW_SECONDS:
            self._requests.popleft()
        while self._tokens and now - self._tokens[0][0] >= WINDOW_SECONDS:
            self._tokens.popleft()

    def state(self) -> str:
        now = self._clock()
        if self.auth_disabled:
            return "auth_disabled"
        if now < self.cooldown_until:
            return "cooldown"
        if now < self.circuit_open_until:
            return "circuit_open"
        return "ok"

    def available(self, est_tokens: int = 0) -> tuple[bool, str]:
        state = self.state()
        if state != "ok":
            return False, state
        now = self._clock()
        self._prune(now)
        if self.rpm is not None and len(self._requests) >= self.rpm:
            return False, "quota_rpm"
        if self.tpm is not None and sum(n for _, n in self._tokens) + est_tokens > self.tpm:
            return False, "quota_tpm"
        return True, "ok"

    def record_request(self, est_prompt_tokens: int) -> None:
        now = self._clock()
        self._requests.append(now)
        self._tokens.append((now, est_prompt_tokens))
        self.attempts += 1

    def record_completion(self, est_completion_tokens: int) -> None:
        if est_completion_tokens > 0:
            self._tokens.append((self._clock(), est_completion_tokens))

    def on_success(self) -> None:
        self.consecutive_failures = 0
        self.circuit_open_until = 0.0
        self.successes += 1
        self.last_error = None

    def on_failure(self, code: str) -> bool:
        """Record a failure. Returns True if the circuit is (re)opened by this failure."""
        self.consecutive_failures += 1
        self.failures += 1
        self.last_error = code
        if self.consecutive_failures >= self._threshold:
            self.circuit_open_until = self._clock() + self._open_seconds
            return True
        return False

    def on_rate_limited(self, retry_after: float | None) -> float:
        seconds = retry_after if retry_after and retry_after > 0 else self._default_cooldown
        seconds = min(seconds, MAX_COOLDOWN_SECONDS)
        self.cooldown_until = self._clock() + seconds
        self.rate_limits += 1
        self.last_error = "rate_limited"
        return seconds

    def on_auth_error(self) -> None:
        self.auth_disabled = True
        self.failures += 1
        self.last_error = "auth_error"

    def snapshot(self) -> dict[str, Any]:
        now = self._clock()
        remaining = max(self.cooldown_until, self.circuit_open_until) - now
        return {
            "state": self.state(),
            "wait_seconds": round(max(0.0, remaining), 1),
            "attempts": self.attempts,
            "successes": self.successes,
            "failures": self.failures,
            "rate_limits": self.rate_limits,
            "last_error": self.last_error,
        }
