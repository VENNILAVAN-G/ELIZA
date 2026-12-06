import json

import httpx
import pytest

from eliza.core.audit import AuditLog
from eliza.core.config import GroundingConfig
from eliza.core.errors import FetchBlocked, FetchFailed, PrivacyViolation
from eliza.grounding.safe_fetch import (
    SafeFetcher,
    check_url_syntax,
    ip_is_public,
    resolve_target,
)
from eliza.privacy.wall import PrivacyWall

PUBLIC = "93.184.216.34"


def records(audit):
    return [json.loads(line) for line in audit.path.read_text(encoding="utf-8").splitlines()]


@pytest.mark.parametrize(
    "address",
    [
        "127.0.0.1",
        "127.1.2.3",
        "0.0.0.0",
        "10.0.0.5",
        "172.16.0.1",
        "172.31.255.255",
        "192.168.1.1",
        "169.254.169.254",
        "169.254.170.2",
        "100.64.1.1",
        "100.100.100.200",
        "192.0.2.1",
        "198.18.0.1",
        "224.0.0.1",
        "240.0.0.1",
        "255.255.255.255",
        "::1",
        "::",
        "fe80::1",
        "fc00::1",
        "fd00:ec2::254",
        "::ffff:127.0.0.1",
        "::ffff:10.0.0.1",
        "::ffff:169.254.169.254",
        "64:ff9b::7f00:1",
        "2002:7f00:1::",
        "2001:0:4136:e378:8000:63bf:3fff:fdd2",
        "not-an-ip",
        "",
    ],
)
def test_non_public_addresses_are_refused(address):
    assert not ip_is_public(address)


@pytest.mark.parametrize("address", [PUBLIC, "8.8.8.8", "1.1.1.1", "2606:4700:4700::1111"])
def test_public_addresses_are_allowed(address):
    assert ip_is_public(address)


@pytest.mark.parametrize(
    ("url", "reason"),
    [
        ("file:///etc/passwd", "scheme_not_allowed"),
        ("ftp://example.com/x", "scheme_not_allowed"),
        ("gopher://example.com/", "scheme_not_allowed"),
        ("javascript:alert(1)", "scheme_not_allowed"),
        ("data:text/html,hi", "scheme_not_allowed"),
        ("http://user:pw@example.com/", "credentials_in_url"),
        ("http://user@example.com/", "credentials_in_url"),
        ("http://example.com:8080/", "port_not_allowed"),
        ("https://example.com:80/", "port_not_allowed"),
        ("http://127.0.0.1:11434/", "port_not_allowed"),
        ("http:///nohost", "no_host"),
        ("http://exa mple.com/", "url_malformed"),
        ("http://example.com/\r\nHost: evil", "url_malformed"),
        ("http://[::1", "url_malformed"),
        ("http://example.com/" + "a" * 3000, "url_malformed"),
    ],
)
def test_url_syntax_policy(url, reason):
    with pytest.raises(FetchBlocked, match=reason):
        check_url_syntax(url)


def test_valid_urls_pass_and_idna_is_ascii():
    assert check_url_syntax("https://Example.com/a?b=1") == ("https", "example.com", 443)
    assert check_url_syntax("http://example.com:80/") == ("http", "example.com", 80)
    assert check_url_syntax("https://bücher.example/")[1] == "xn--bcher-kva.example"


def resolver_for(mapping):
    async def resolve(host, port):
        if host not in mapping:
            raise OSError("nxdomain")
        return mapping[host]

    return resolve


@pytest.mark.parametrize(
    "url",
    [
        "http://127.0.0.1/",
        "http://localhost/",
        "http://10.1.2.3/",
        "http://[::1]/",
        "http://169.254.169.254/latest/meta-data/",
        "http://100.64.0.1/",
        "http://0.0.0.0/",
        "http://[::ffff:7f00:1]/",
        "http://2130706433/",
        "http://0x7f.0.0.1/",
        "http://metadata.google.internal/",
    ],
)
async def test_internal_targets_are_blocked(url):
    mapping = {
        "localhost": ["127.0.0.1", "::1"],
        "2130706433": ["127.0.0.1"],
        "0x7f.0.0.1": ["127.0.0.1"],
        "metadata.google.internal": ["169.254.169.254"],
    }
    with pytest.raises(FetchBlocked, match="non_public_address"):
        await resolve_target(url, resolver_for(mapping))


@pytest.mark.parametrize("url", ["http://2130706433/", "http://0x7f000001/", "http://0x0a000001/"])
async def test_numeric_ipv4_literals_blocked_without_dns(url):
    with pytest.raises(FetchBlocked, match="non_public_address"):
        await resolve_target(url, resolver_for({}))


async def test_dns_rebinding_mixed_answers_are_blocked():
    # One public and one private A record: refuse, do not pick the "good" one.
    with pytest.raises(FetchBlocked, match="non_public_address"):
        await resolve_target(
            "https://rebind.example/", resolver_for({"rebind.example": [PUBLIC, "127.0.0.1"]})
        )


async def test_dns_failure_is_a_typed_fetch_failure():
    with pytest.raises(FetchFailed, match="dns_failure"):
        await resolve_target("https://nx.example/", resolver_for({}))


async def test_public_target_is_pinned_to_the_validated_address():
    target = await resolve_target("https://ok.example/p", resolver_for({"ok.example": [PUBLIC]}))
    assert target.address == PUBLIC and target.host == "ok.example" and target.port == 443


# ----------------------------------------------------------------- fetcher


def make_fetcher(tmp_path, handler, mapping=None, **cfg):
    audit = AuditLog(tmp_path / "audit.jsonl")
    mapping = mapping or {"ok.example": [PUBLIC], "other.example": [PUBLIC]}
    fetcher = SafeFetcher(
        GroundingConfig(**cfg),
        PrivacyWall(audit),
        audit,
        transport=httpx.MockTransport(handler),
        resolver=resolver_for(mapping),
    )
    return fetcher, audit


def html_response(body="<html><body>hi</body></html>", **kw):
    return httpx.Response(
        200, headers={"content-type": "text/html; charset=utf-8"}, content=body.encode(), **kw
    )


async def test_fetch_connects_to_pinned_ip_with_original_host_header(tmp_path):
    seen = {}

    def handler(request):
        seen.update(
            host=request.url.host,
            header=request.headers["host"],
            sni=request.extensions.get("sni_hostname"),
            cookie=request.headers.get("cookie"),
        )
        return html_response()

    fetcher, _ = make_fetcher(tmp_path, handler)
    page = await fetcher.fetch("https://ok.example/a", private=False)
    assert seen == {"host": PUBLIC, "header": "ok.example", "sni": "ok.example", "cookie": None}
    assert page.status == 200 and "hi" in page.html and not page.truncated
    await fetcher.aclose()


async def test_private_request_is_refused_and_audited(tmp_path):
    fetcher, audit = make_fetcher(tmp_path, lambda r: html_response())
    with pytest.raises(PrivacyViolation):
        await fetcher.fetch("https://ok.example/", private=True)
    assert any(r["event"] == "privacy.blocked" for r in records(audit))
    await fetcher.aclose()


async def test_redirect_to_internal_address_is_blocked_at_the_hop(tmp_path):
    calls = []

    def handler(request):
        calls.append(request.url.host)
        return httpx.Response(302, headers={"location": "http://169.254.169.254/latest/"})

    fetcher, audit = make_fetcher(tmp_path, handler)
    with pytest.raises(FetchBlocked, match="port_not_allowed|non_public"):
        await fetcher.fetch("https://ok.example/", private=False)
    assert calls == [PUBLIC]  # the internal hop was never requested
    assert any(r["event"] == "grounding.blocked" for r in records(audit))
    await fetcher.aclose()


@pytest.mark.parametrize(
    "location", ["http://127.0.0.1/", "http://internal.example/", "file:///etc/passwd"]
)
async def test_redirects_are_revalidated(tmp_path, location):
    def handler(request):
        return httpx.Response(301, headers={"location": location})

    fetcher, _ = make_fetcher(
        tmp_path, handler, mapping={"ok.example": [PUBLIC], "internal.example": ["10.0.0.9"]}
    )
    with pytest.raises(FetchBlocked):
        await fetcher.fetch("https://ok.example/", private=False)
    await fetcher.aclose()


async def test_relative_redirect_is_followed_and_limited(tmp_path):
    hits = []

    def handler(request):
        hits.append(request.url.path)
        if request.url.path == "/a":
            return httpx.Response(302, headers={"location": "/b"})
        return html_response()

    fetcher, _ = make_fetcher(tmp_path, handler)
    page = await fetcher.fetch("https://ok.example/a", private=False)
    assert hits == ["/a", "/b"] and page.status == 200
    await fetcher.aclose()

    loop, _ = make_fetcher(
        tmp_path, lambda r: httpx.Response(302, headers={"location": "/x"}), max_redirects=2
    )
    with pytest.raises(FetchBlocked, match="too_many_redirects"):
        await loop.fetch("https://ok.example/", private=False)
    await loop.aclose()


async def test_non_text_content_type_and_http_errors(tmp_path):
    pdf = httpx.Response(200, headers={"content-type": "application/pdf"}, content=b"%PDF")
    fetcher, _ = make_fetcher(tmp_path, lambda r: pdf)
    with pytest.raises(FetchBlocked, match="content_type_not_allowed"):
        await fetcher.fetch("https://ok.example/", private=False)
    await fetcher.aclose()
    err, _ = make_fetcher(tmp_path, lambda r: httpx.Response(503))
    with pytest.raises(FetchFailed, match="http_503"):
        await err.fetch("https://ok.example/", private=False)
    await err.aclose()


async def test_body_is_capped_while_streaming(tmp_path):
    big = "x" * 50_000
    fetcher, _ = make_fetcher(tmp_path, lambda r: html_response(big), max_page_bytes=10_000)
    page = await fetcher.fetch("https://ok.example/", private=False)
    assert page.truncated and page.size == 10_000
    await fetcher.aclose()


async def test_transport_errors_and_timeouts_are_typed(tmp_path):
    def boom(request):
        raise httpx.ConnectError("down")

    def slow(request):
        raise httpx.ReadTimeout("slow")

    f1, _ = make_fetcher(tmp_path, boom)
    with pytest.raises(FetchFailed, match="transport_error"):
        await f1.fetch("https://ok.example/", private=False)
    f2, _ = make_fetcher(tmp_path, slow)
    with pytest.raises(FetchFailed, match="timeout"):
        await f2.fetch("https://ok.example/", private=False)
    await f1.aclose()
    await f2.aclose()


async def test_audit_records_hosts_but_never_paths_or_content(tmp_path):
    fetcher, audit = make_fetcher(tmp_path, lambda r: html_response("<p>SECRET-PAGE-TEXT</p>"))
    await fetcher.fetch("https://ok.example/private/path?token=abc", private=False)
    raw = (tmp_path / "audit.jsonl").read_text(encoding="utf-8")
    assert "ok.example" in raw and "token=abc" not in raw and "SECRET-PAGE-TEXT" not in raw
    await fetcher.aclose()


async def test_absurd_declared_size_is_refused_without_reading(tmp_path):
    fetcher, _ = make_fetcher(
        tmp_path, lambda r: html_response("x" * 200_000), max_page_bytes=10_000
    )
    with pytest.raises(FetchBlocked, match="declared_size_too_large"):
        await fetcher.fetch("https://ok.example/", private=False)
    await fetcher.aclose()
