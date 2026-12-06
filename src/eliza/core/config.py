"""Configuration loading. Fail closed: unsafe bind addresses and provider URLs are rejected."""

from __future__ import annotations

import ipaddress
import os
from collections.abc import Mapping
from pathlib import Path
from typing import Literal, Self
from urllib.parse import urlsplit

import yaml
from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    ValidationError,
    field_validator,
    model_validator,
)

from eliza.core.errors import ConfigError
from eliza.core.net import is_loopback_host

# Tailscale assigns addresses from the CGNAT range 100.64.0.0/10.
_MESH_NETWORK = ipaddress.ip_network("100.64.0.0/10")

DEFAULT_SYSTEM_PROMPT = (
    "You are ELIZA, a careful personal assistant. Answer accurately and concisely in clear, "
    "professional English. If you are unsure, say so instead of guessing."
)


class HubConfig(BaseModel):
    host: str = "127.0.0.1"
    port: int = Field(default=8765, ge=1, le=65535)
    extra_allowed_hosts: list[str] = Field(default_factory=list)

    @field_validator("host")
    @classmethod
    def _host_must_be_private(cls, value: str) -> str:
        try:
            addr = ipaddress.ip_address(value)
        except ValueError as exc:
            raise ValueError(f"hub.host must be an IP address, got {value!r}") from exc
        if addr.is_loopback or addr in _MESH_NETWORK:
            return value
        raise ValueError(
            f"hub.host {value!r} is not loopback or a private-mesh address; refusing to bind"
        )

    def allowed_hosts(self) -> set[str]:
        hosts = {self.host.lower(), "127.0.0.1", "localhost", "::1"}
        hosts.update(h.lower() for h in self.extra_allowed_hosts)
        return hosts


class ProviderSpec(BaseModel):
    """One LLM endpoint. ``local`` providers must be loopback; cloud providers must be HTTPS."""

    model_config = ConfigDict(extra="forbid")

    name: str = Field(pattern=r"^[a-z0-9_-]{1,32}$")
    kind: Literal["openai_compat", "ollama"]
    base_url: str
    api_key_env: str | None = None
    local: bool = False
    models: dict[str, str]
    enabled: bool = True
    rpm: int | None = Field(default=None, ge=1)
    tpm: int | None = Field(default=None, ge=1)
    keep_alive: str = "2m"  # Ollama only: how long the model stays loaded after a request

    @model_validator(mode="after")
    def _check(self) -> Self:
        if "fast" not in self.models:
            raise ValueError(f"provider {self.name!r}: models must define a 'fast' tier")
        parts = urlsplit(self.base_url)
        host = parts.hostname or ""
        if self.local:
            if not is_loopback_host(host):
                raise ValueError(f"provider {self.name!r}: local providers must use a loopback URL")
            if parts.scheme not in ("http", "https"):
                raise ValueError(f"provider {self.name!r}: base_url must be http(s)")
        else:
            if parts.scheme != "https" or not host:
                raise ValueError(f"provider {self.name!r}: cloud providers must use https")
            if not self.api_key_env:
                raise ValueError(f"provider {self.name!r}: cloud providers need api_key_env")
        if self.kind == "ollama" and not self.local:
            raise ValueError(f"provider {self.name!r}: ollama providers must be local")
        return self

    def model_for(self, tier: str) -> str:
        return self.models.get(tier) or self.models["fast"]


def default_providers() -> list[ProviderSpec]:
    # Model names and free-tier limits change often. Verify them against each provider's
    # current documentation and override in config/eliza.yaml.
    return [
        ProviderSpec(
            name="groq",
            kind="openai_compat",
            base_url="https://api.groq.com/openai/v1",
            api_key_env="GROQ_API_KEY",
            models={"fast": "llama-3.1-8b-instant", "deep": "llama-3.3-70b-versatile"},
            rpm=30,
        ),
        ProviderSpec(
            name="gemini",
            kind="openai_compat",
            base_url="https://generativelanguage.googleapis.com/v1beta/openai",
            api_key_env="GEMINI_API_KEY",
            models={"fast": "gemini-2.5-flash-lite", "deep": "gemini-2.5-flash"},
            rpm=10,
        ),
        ProviderSpec(
            name="openrouter",
            kind="openai_compat",
            base_url="https://openrouter.ai/api/v1",
            api_key_env="OPENROUTER_API_KEY",
            models={"fast": "meta-llama/llama-3.3-70b-instruct:free"},
            rpm=20,
        ),
        ProviderSpec(
            name="ollama",
            kind="ollama",
            base_url="http://127.0.0.1:11434",
            local=True,
            models={"fast": "qwen2.5:3b"},
        ),
    ]


class RouterConfig(BaseModel):
    model_config = ConfigDict(extra="forbid")

    chain: list[str] = Field(default_factory=lambda: ["groq", "gemini", "openrouter", "ollama"])
    providers: list[ProviderSpec] = Field(default_factory=default_providers)
    max_tokens_per_call: int = Field(default=2048, ge=16)
    max_continuations: int = Field(default=3, ge=0, le=10)
    default_cooldown_seconds: float = Field(default=60.0, gt=0)
    circuit_failure_threshold: int = Field(default=3, ge=1)
    circuit_open_seconds: float = Field(default=120.0, gt=0)
    connect_timeout: float = Field(default=5.0, gt=0)
    read_timeout: float = Field(default=60.0, gt=0)
    local_read_timeout: float = Field(default=180.0, gt=0)

    @model_validator(mode="after")
    def _check_chain(self) -> Self:
        names = [p.name for p in self.providers]
        if len(set(names)) != len(names):
            raise ValueError("router.providers contains duplicate names")
        unknown = [n for n in self.chain if n not in names]
        if unknown:
            raise ValueError(f"router.chain references unknown providers: {unknown}")
        return self

    def spec(self, name: str) -> ProviderSpec:
        return next(p for p in self.providers if p.name == name)


class PrivacyConfig(BaseModel):
    # Fail closed: a chat that does not say otherwise is private (local model only).
    default_private: bool = True


class ChatConfig(BaseModel):
    model_config = ConfigDict(extra="forbid")

    system_prompt: str = DEFAULT_SYSTEM_PROMPT
    heartbeat_seconds: float = Field(default=15.0, gt=0)
    max_messages: int = Field(default=50, ge=1)
    max_message_chars: int = Field(default=32000, ge=1)
    stream_ttl_seconds: float = Field(default=600.0, gt=0)
    orphan_seconds: float = Field(default=60.0, gt=0)
    max_active_streams: int = Field(default=4, ge=1)
    max_events: int = Field(default=50000, ge=100)


class MemoryConfig(BaseModel):
    model_config = ConfigDict(extra="forbid")

    enabled: bool = True
    db_file: str = Field(default="memory.db", pattern=r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,63}$")
    embedder: Literal["fastembed", "hash"] = "fastembed"
    fastembed_model: str = "BAAI/bge-small-en-v1.5"
    # Fail closed: the hub never downloads a model. ``eliza memory fetch-model`` does, on request.
    allow_model_download: bool = False
    model_cache_dir: Path | None = None  # default: <data_dir>/models
    dedupe_similarity: float = Field(default=0.92, ge=0.5, le=1.0)
    min_words: int = Field(default=3, ge=1, le=20)
    max_text_chars: int = Field(default=1000, ge=20, le=10000)
    default_k: int = Field(default=8, ge=1)
    max_k: int = Field(default=50, ge=1)
    rrf_k: int = Field(default=60, ge=1)
    # Drops vector hits below this cosine similarity. 0.60 is calibrated for the default
    # BAAI/bge-small-en-v1.5 only (smoke-measured on BOSS's machine: unrelated-query
    # ceiling 0.554, weakest expected match 0.732). Recalibrate with scripts/smoke_phase2.py
    # after changing the model.
    min_vector_similarity: float = Field(default=0.60, ge=-1.0, le=1.0)
    max_pending: int = Field(default=200, ge=1)

    @model_validator(mode="after")
    def _check_k(self) -> Self:
        if self.default_k > self.max_k:
            raise ValueError("memory.default_k must not exceed memory.max_k")
        return self


class GroundingConfig(BaseModel):
    """Web grounding. A grounded question always leaves the machine, so it needs private=false."""

    model_config = ConfigDict(extra="forbid")

    enabled: bool = True
    region: str = Field(default="in-en", pattern=r"^[a-z]{2}-[a-z]{2}$")
    max_results: int = Field(default=6, ge=1, le=20)
    fetch_top: int = Field(default=3, ge=0, le=8)
    max_per_host: int = Field(default=2, ge=1, le=8)
    search_timeout: float = Field(default=15.0, gt=0)
    connect_timeout: float = Field(default=5.0, gt=0)
    fetch_timeout: float = Field(default=10.0, gt=0)
    max_page_bytes: int = Field(default=1_500_000, ge=10_000, le=10_000_000)
    max_redirects: int = Field(default=3, ge=0, le=5)
    max_excerpt_chars: int = Field(default=2500, ge=200, le=20000)
    max_evidence_chars: int = Field(default=9000, ge=500, le=60000)
    question_max_chars: int = Field(default=500, ge=10, le=4000)
    stale_days: int = Field(default=14, ge=1, le=3650)
    # Gemini native search grounding is the fallback when the primary search backend fails.
    gemini_fallback: bool = True
    gemini_model: str = Field(default="gemini-2.5-flash", pattern=r"^[A-Za-z0-9._-]{1,64}$")
    gemini_api_key_env: str = "GEMINI_API_KEY"
    # Conservative in-process daily cap. The real free-tier grounding quota is unverified.
    gemini_max_per_day: int = Field(default=20, ge=1)


class ElizaConfig(BaseModel):
    hub: HubConfig = Field(default_factory=HubConfig)
    router: RouterConfig = Field(default_factory=RouterConfig)
    privacy: PrivacyConfig = Field(default_factory=PrivacyConfig)
    chat: ChatConfig = Field(default_factory=ChatConfig)
    memory: MemoryConfig = Field(default_factory=MemoryConfig)
    grounding: GroundingConfig = Field(default_factory=GroundingConfig)
    data_dir: Path = Path("data")


def load_config(
    path: str | Path | None = None, env: Mapping[str, str] | None = None
) -> ElizaConfig:
    """Load configuration from YAML (optional) with ``ELIZA_*`` environment overrides."""
    env = os.environ if env is None else env
    raw: dict = {}
    source = path or env.get("ELIZA_CONFIG")
    if source:
        try:
            text = Path(source).read_text(encoding="utf-8")
            loaded = yaml.safe_load(text) or {}
        except (OSError, yaml.YAMLError) as exc:
            raise ConfigError(f"cannot read config {source!r}: {exc}") from exc
        if not isinstance(loaded, dict):
            raise ConfigError("config root must be a mapping")
        raw = loaded
    hub = dict(raw.get("hub") or {})
    if "ELIZA_HOST" in env:
        hub["host"] = env["ELIZA_HOST"]
    if "ELIZA_PORT" in env:
        hub["port"] = env["ELIZA_PORT"]
    raw["hub"] = hub
    if "ELIZA_DATA_DIR" in env:
        raw["data_dir"] = env["ELIZA_DATA_DIR"]
    try:
        return ElizaConfig.model_validate(raw)
    except ValidationError as exc:
        raise ConfigError(str(exc)) from exc
