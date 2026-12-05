"""Small networking helpers shared by config validation and the PrivacyWall."""

from __future__ import annotations

import ipaddress


def is_loopback_host(host: str) -> bool:
    """True only for ``localhost`` or a loopback IP literal. No DNS resolution (fail closed)."""
    candidate = host.strip().strip("[]").lower()
    if candidate == "localhost":
        return True
    try:
        return ipaddress.ip_address(candidate).is_loopback
    except ValueError:
        return False
