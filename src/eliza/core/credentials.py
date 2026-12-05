"""Secret lookup. Secrets never live in code, config files, logs, or git.

Order: process environment (``.env`` is loaded into it), then Windows Credential Manager via
``keyring`` under the service name ``eliza``.
"""

from __future__ import annotations

import os
from collections.abc import Mapping

import keyring
from dotenv import find_dotenv, load_dotenv
from keyring.errors import KeyringError

KEYRING_SERVICE = "eliza"


def load_env() -> None:
    """Load ``.env`` from the working directory upward into ``os.environ`` (never overriding)."""
    load_dotenv(find_dotenv(usecwd=True), override=False)


def get_secret(name: str, env: Mapping[str, str] | None = None) -> str | None:
    source = os.environ if env is None else env
    value = (source.get(name) or "").strip()
    if value:
        return value
    try:
        stored = keyring.get_password(KEYRING_SERVICE, name)
    except KeyringError:
        return None
    return stored.strip() if stored and stored.strip() else None
