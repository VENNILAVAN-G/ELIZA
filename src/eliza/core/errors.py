"""Typed errors. Every failure in ELIZA surfaces as one of these and becomes an audit event."""


class ElizaError(Exception):
    """Base class for all ELIZA errors. ``code`` is a stable, machine-readable identifier."""

    code = "error"


class ConfigError(ElizaError):
    """Configuration is missing, malformed, or violates a security rule."""

    code = "config_error"


class AuditChainError(ElizaError):
    """The audit log is corrupt or has been tampered with."""

    code = "audit_chain_error"


class SecurityError(ElizaError):
    """A request or action was rejected by a security control."""

    code = "security_error"


class PrivacyViolation(SecurityError):
    """An operation would move private data outside the local machine."""

    code = "privacy_violation"


class ProviderError(ElizaError):
    """A single LLM provider failed. The router decides whether to fail over."""

    code = "provider_error"

    def __init__(self, provider: str, message: str) -> None:
        super().__init__(f"{provider}: {message}")
        self.provider = provider
        self.message = message


class RateLimited(ProviderError):
    code = "rate_limited"

    def __init__(self, provider: str, message: str, retry_after: float | None = None) -> None:
        super().__init__(provider, message)
        self.retry_after = retry_after


class ProviderUnavailable(ProviderError):
    """Timeout, connection failure, 5xx, malformed or incomplete stream."""

    code = "unavailable"


class ProviderAuthError(ProviderError):
    code = "auth_error"


class ModelNotFound(ProviderError):
    code = "model_not_found"


class ProviderBadRequest(ProviderError):
    code = "bad_request"


class ContentBlocked(ProviderError):
    """The provider refused to continue (safety / content filter). Terminal; no failover."""

    code = "content_blocked"


class NoEligibleProvider(ElizaError):
    code = "no_eligible_provider"

    def __init__(self, reasons: dict[str, str]) -> None:
        detail = ", ".join(f"{name}={reason}" for name, reason in reasons.items()) or "none"
        super().__init__(f"no eligible provider ({detail})")
        self.reasons = reasons


class AllProvidersFailed(ElizaError):
    code = "all_providers_failed"

    def __init__(self, errors: dict[str, str]) -> None:
        detail = ", ".join(f"{name}={code}" for name, code in errors.items()) or "none"
        super().__init__(f"all providers failed ({detail})")
        self.errors = errors


class MemoryStoreError(ElizaError):
    """Base class for memory-store failures (named to avoid the builtin ``MemoryError``)."""

    code = "memory_error"


class MemoryUnavailable(MemoryStoreError):
    """The memory database cannot be opened (for example sqlite-vec cannot be loaded)."""

    code = "memory_unavailable"


class EmbedderUnavailable(MemoryStoreError):
    """The local embedding model is missing or failed. Never replaced silently by another one."""

    code = "embedder_unavailable"


class EmbedderMismatch(MemoryStoreError):
    """The database was built with a different embedder. Run ``eliza memory reindex``."""

    code = "embedder_mismatch"


class MemoryNotFound(MemoryStoreError):
    code = "memory_not_found"


class GroundingError(ElizaError):
    """Web grounding failed (search, fetch, extraction or synthesis)."""

    code = "grounding_error"


class SearchUnavailable(GroundingError):
    """No search backend could return results (rate limited, offline, or not configured)."""

    code = "search_unavailable"


class FetchBlocked(SecurityError):
    """A URL was refused by the fetch guard (SSRF policy, content type, size, redirect rules)."""

    code = "fetch_blocked"


class FetchFailed(GroundingError):
    """A permitted fetch failed (HTTP error, timeout, transport error)."""

    code = "fetch_failed"


class NoSources(GroundingError):
    """Search and fetch produced nothing usable to ground an answer."""

    code = "no_sources"
