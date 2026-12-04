"""Typed errors. Every failure in ELIZA surfaces as one of these and becomes an audit event."""


class ElizaError(Exception):
    """Base class for all ELIZA errors."""


class ConfigError(ElizaError):
    """Configuration is missing, malformed, or violates a security rule."""


class AuditChainError(ElizaError):
    """The audit log is corrupt or has been tampered with."""


class SecurityError(ElizaError):
    """A request or action was rejected by a security control."""
