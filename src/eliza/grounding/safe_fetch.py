"""SSRF-safe page fetcher.

Search results are attacker-influenced, so every URL is treated as hostile:

* only ``http``/``https`` on ports 80/443, no credentials in the URL;
* the host is resolved by us and EVERY returned address must be globally routable (loopback,
  private, link-local, CGNAT/Tailscale, multicast, reserved, and IPv6 forms that embed an IPv4
  address are refused). A hostname that resolves to any non-public address is refused;
* the connection is pinned to the validated address (the URL host is rewritten to the IP and the
  original name is kept for the ``Host`` header and TLS SNI/verification), which closes the
  DNS-rebinding window between check and connect;
* redirects are followed manually and each hop is re-validated, with a hop limit;
* only text content types, a byte cap on the decoded body, bounded time, no cookies.

The request carries the PrivacyWall marker, so a private request is refused at the transport too.
"""

from __future__ import annotations

import asyncio
import ipaddress
import socket
import time
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from urllib.parse import urljoin, urlsplit

import httpx

from eliza import __version__
from eliza.core.audit import AuditLog
from eliza.core.config import GroundingConfig
from eliza.core.errors import FetchBlocked, FetchFailed
from eliza.privacy.wall import EXT_PRIVATE, PrivacyWall, build_client

Resolver = Callable[[str, int], Awaitable[list[str]]]
_ALLOWED_PORTS = {"http": 80, "https": 443}
_TEXT_TYPES = {"text/html", "application/xhtml+xml", "text/plain"}
_NAT64 = ipaddress.ip_network("64:ff9b::/96")
_MAX_URL = 2000


def ip_is_public(address: str) -> bool:
    """True only for globally routable unicast addresses (IPv4-mapped/6to4/Teredo unwrapped)."""
    try:
        ip = ipaddress.ip_address(address.split("%", 1)[0])
    except ValueError:
        return False
    if isinstance(ip, ipaddress.IPv6Address):
        if ip.ipv4_mapped is not None:
            return ip_is_public(str(ip.ipv4_mapped))
        if ip.sixtofour is not None:
            return ip_is_public(str(ip.sixtofour)) and ip.is_global
        if ip.teredo is not None or ip in _NAT64:
            return False
    return ip.is_global and not ip.is_multicast


async def default_resolver(host: str, port: int) -> list[str]:
    loop = asyncio.get_running_loop()
    infos = await loop.getaddrinfo(host, port, type=socket.SOCK_STREAM)
    return list(dict.fromkeys(str(info[4][0]) for info in infos))


@dataclass(frozen=True)
class Target:
    url: httpx.URL  # original URL
    scheme: str
    host: str
    port: int
    address: str  # validated, pinned IP


@dataclass(frozen=True)
class FetchedPage:
    url: str  # final URL after redirects
    status: int
    content_type: str
    html: str  # untrusted; only ever handed to the extractor
    truncated: bool
    size: int


def check_url_syntax(url: str) -> tuple[str, str, int]:
    """Cheap, offline URL policy. Returns (scheme, ascii host, port) or raises FetchBlocked."""
    if len(url) > _MAX_URL or any(ord(c) < 33 or ord(c) == 127 for c in url):
        raise FetchBlocked("url_malformed")
    try:
        parts = urlsplit(url)
        port = parts.port
        host = parts.hostname
    except ValueError as exc:
        raise FetchBlocked("url_malformed") from exc
    scheme = parts.scheme.lower()
    if scheme not in _ALLOWED_PORTS:
        raise FetchBlocked("scheme_not_allowed")
    if parts.username is not None or parts.password is not None:
        raise FetchBlocked("credentials_in_url")
    if not host:
        raise FetchBlocked("no_host")
    if port is not None and port != _ALLOWED_PORTS[scheme]:
        raise FetchBlocked("port_not_allowed")
    try:
        ascii_host = host.encode("idna").decode("ascii").lower()
    except UnicodeError as exc:
        raise FetchBlocked("host_malformed") from exc
    return scheme, ascii_host, _ALLOWED_PORTS[scheme]


async def resolve_target(url: str, resolver: Resolver = default_resolver) -> Target:
    scheme, host, port = check_url_syntax(url)
    try:
        if host.isdigit() and int(host) <= 0xFFFFFFFF:
            addresses = [str(ipaddress.IPv4Address(int(host)))]
        elif (
            host.startswith("0x")
            and len(host) > 2
            and all(c in "0123456789abcdef" for c in host[2:])
            and int(host, 16) <= 0xFFFFFFFF
        ):
            addresses = [str(ipaddress.IPv4Address(int(host, 16)))]
        else:
            ipaddress.ip_address(host)
            addresses = [host]  # IP literal: validated directly, no DNS
    except ValueError:
        try:
            addresses = await resolver(host, port)
        except OSError as exc:
            raise FetchFailed("dns_failure") from exc
    if not addresses:
        raise FetchFailed("dns_failure")
    if not all(ip_is_public(a) for a in addresses):
        raise FetchBlocked("non_public_address")
    return Target(httpx.URL(url), scheme, host, port, addresses[0])


class SafeFetcher:
    def __init__(
        self,
        config: GroundingConfig,
        wall: PrivacyWall,
        audit: AuditLog | None = None,
        *,
        transport: httpx.AsyncBaseTransport | None = None,
        resolver: Resolver = default_resolver,
    ) -> None:
        self._config = config
        self._wall = wall
        self._audit = audit
        self._resolver = resolver
        self._client = build_client(
            wall,
            transport=transport,
            connect_timeout=config.connect_timeout,
            read_timeout=config.fetch_timeout,
        )

    async def aclose(self) -> None:
        await self._client.aclose()

    async def _note(self, event: str, data: dict[str, object]) -> None:
        if self._audit is not None:
            await asyncio.to_thread(self._audit.append, event, data)

    async def fetch(self, url: str, *, private: bool) -> FetchedPage:
        self._wall.require_internet(private=private, purpose="web fetch")
        current = url
        started = time.monotonic()
        host_label = ""
        too_many = False
        try:
            for _hop in range(self._config.max_redirects + 1):
                target = await resolve_target(current, self._resolver)
                host_label = target.host
                response_or_page = await self._once(target, private=private)
                if isinstance(response_or_page, FetchedPage):
                    await self._note(
                        "grounding.fetch",
                        {
                            "host": target.host,
                            "status": response_or_page.status,
                            "bytes": response_or_page.size,
                            "truncated": response_or_page.truncated,
                            "ms": int((time.monotonic() - started) * 1000),
                        },
                    )
                    return response_or_page
                current = urljoin(current, response_or_page)
            too_many = True
        except FetchBlocked as exc:
            await self._note("grounding.blocked", {"reason": str(exc), "host": host_label[:100]})
            raise
        except FetchFailed as exc:
            await self._note(
                "grounding.fetch_failed", {"reason": str(exc), "host": host_label[:100]}
            )
            raise
        if too_many:
            await self._note(
                "grounding.blocked", {"reason": "too_many_redirects", "host": host_label[:100]}
            )
        raise FetchBlocked("too_many_redirects")

    async def _once(self, target: Target, *, private: bool) -> FetchedPage | str:
        """One pinned request. Returns the page, or the Location of a redirect."""
        pinned = target.url.copy_with(host=target.address)
        default_port = _ALLOWED_PORTS[target.scheme]
        host_header = target.host if target.port == default_port else f"{target.host}:{target.port}"
        request = self._client.build_request(
            "GET",
            pinned,
            headers={
                "Host": host_header,
                "User-Agent": f"ELIZA/{__version__} (personal research agent)",
                "Accept": "text/html,application/xhtml+xml,text/plain;q=0.9",
                "Accept-Language": "en,ta;q=0.8",
            },
            extensions={EXT_PRIVATE: private, "sni_hostname": target.host},
        )
        self._client.cookies.clear()
        try:
            response = await self._client.send(request, stream=True)
        except httpx.TimeoutException as exc:
            raise FetchFailed("timeout") from exc
        except httpx.HTTPError as exc:
            raise FetchFailed(f"transport_error:{type(exc).__name__}") from exc
        try:
            if response.is_redirect:
                location = response.headers.get("location")
                if not location:
                    raise FetchFailed("redirect_without_location")
                return location
            if response.status_code != 200:
                raise FetchFailed(f"http_{response.status_code}")
            ctype = response.headers.get("content-type", "").split(";")[0].strip().lower()
            if ctype not in _TEXT_TYPES:
                raise FetchBlocked("content_type_not_allowed")
            declared = response.headers.get("content-length", "")
            if declared.isdigit() and int(declared) > self._config.max_page_bytes * 8:
                raise FetchBlocked("declared_size_too_large")
            body = bytearray()
            truncated = False
            try:
                async for chunk in response.aiter_bytes():
                    body.extend(chunk)
                    if len(body) > self._config.max_page_bytes:
                        del body[self._config.max_page_bytes :]
                        truncated = True
                        break
            except httpx.TimeoutException as exc:
                raise FetchFailed("timeout") from exc
            except httpx.HTTPError as exc:
                raise FetchFailed(f"transport_error:{type(exc).__name__}") from exc
            html = bytes(body).decode(response.encoding or "utf-8", errors="replace")
            return FetchedPage(str(target.url), 200, ctype, html, truncated, len(body))
        finally:
            await response.aclose()
