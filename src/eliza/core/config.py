"""Configuration loading. Fail closed: unsafe bind addresses are rejected at load time."""

from __future__ import annotations

import ipaddress
import os
from collections.abc import Mapping
from pathlib import Path

import yaml
from pydantic import BaseModel, Field, ValidationError, field_validator

from eliza.core.errors import ConfigError

# Tailscale assigns addresses from the CGNAT range 100.64.0.0/10.
_MESH_NETWORK = ipaddress.ip_network("100.64.0.0/10")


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


class ElizaConfig(BaseModel):
    hub: HubConfig = Field(default_factory=HubConfig)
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
