import json
import time
from datetime import UTC, datetime, timedelta
from email.utils import format_datetime

import httpx
import pytest
from fakes import (
    ALPHA,
    BrokenStream,
    Script,
    audit_events,
    make_router,
    ok_ollama,
    ok_sse,
    specs,
)

from eliza.core.errors import (
    AllProvidersFailed,
    ContentBlocked,
    ModelNotFound,
    NoEligibleProvider,
    PrivacyViolation,
    ProviderAuthError,
    ProviderBadRequest,
    ProviderUnavailable,
    RateLimited,
)
from eliza.privacy.wall import EXT_PRIVATE, PrivacyWall, build_client
from eliza.router import DoneEvent, Message, RouterRequest, StatusEvent, TokenEvent
from eliza.router.providers import build_provider, parse_retry_after
from eliza.router.quota import ProviderHealth


def request(private=False, tier="fast", text="hello"):
    return RouterRequest(messages=(Message("user", text),), tier=tier, private=private)


async def run(router, req):
    return [event async for event in router.stream(req)]


def text_of(events):
    return "".join(e.text for e in events if isinstance(e, TokenEvent))


def done_of(events):
    return next(e for e in events if isinstance(e, DoneEvent))


# ---------------------------------------------------------------- provider adapters


async def collect(provider, private=False):
    return [
        c
        async for c in provider.stream(
            [Message("user", "hi")], model="m", max_tokens=16, private=private
        )
    ]


def provider_for(tmp_path, handler, index=0):
    from fakes import KEYS

    spec = specs()[index]
    wall = PrivacyWall()
    client = build_client(wall, transport=httpx.MockTransport(handler))
    key = KEYS.get(spec.api_key_env or "")
    return build_provider(spec, client, key, read_timeout=5.0)


async def test_openai_stream_parses_text_comments_and_done(tmp_path):
    script = Script({ALPHA: [ok_sse(["Hel", "lo"], "stop")]})
    chunks = await collect(provider_for(tmp_path, script))
    assert "".join(c.text for c in chunks) == "Hello"
    assert chunks[-1].finish_reason == "stop"
    sent = script.requests[0]
    assert sent.headers["authorization"] == "Bearer key-a"
    body = json.loads(sent.content)
    assert body["stream"] is True
    assert body["max_tokens"] == 16


async def test_openai_done_without_finish_reason_is_stop(tmp_path):
    script = Script({ALPHA: [ok_sse(["x"], finish=None, done=True)]})
    chunks = await collect(provider_for(tmp_path, script))
    assert chunks[-1].finish_reason == "stop"


async def test_openai_missing_terminal_signal_is_an_error(tmp_path):
    script = Script({ALPHA: [ok_sse(["x"], finish=None, done=False)]})
    with pytest.raises(ProviderUnavailable, match="terminal"):
        await collect(provider_for(tmp_path, script))


async def test_openai_length_and_safety_finish_reasons_are_normalized(tmp_path):
    script = Script({ALPHA: [ok_sse(["x"], "length"), ok_sse(["x"], "SAFETY")]})
    provider = provider_for(tmp_path, script)
    assert (await collect(provider))[-1].finish_reason == "length"
    assert (await collect(provider))[-1].finish_reason == "content_filter"


async def test_openai_ignores_empty_choices(tmp_path):
    real = {"choices": [{"delta": {"content": "a"}, "finish_reason": "stop"}]}
    body = b'data: {"choices": []}\n\ndata: ' + json.dumps(real).encode() + b"\n\n"
    script = Script({ALPHA: [httpx.Response(200, content=body)]})
    chunks = await collect(provider_for(tmp_path, script))
    assert "".join(c.text for c in chunks) == "a"


async def test_openai_in_stream_error_and_malformed_json(tmp_path):
    err = b'data: {"error": {"message": "overloaded"}}\n\n'
    bad = b"data: {not json}\n\n"
    script = Script({ALPHA: [httpx.Response(200, content=err), httpx.Response(200, content=bad)]})
    provider = provider_for(tmp_path, script)
    with pytest.raises(ProviderUnavailable, match="in-stream"):
        await collect(provider)
    with pytest.raises(ProviderUnavailable, match="malformed"):
        await collect(provider)


@pytest.mark.parametrize(
    ("status", "exc"),
    [
        (429, RateLimited),
        (401, ProviderAuthError),
        (403, ProviderAuthError),
        (404, ModelNotFound),
        (400, ProviderBadRequest),
        (500, ProviderUnavailable),
        (503, ProviderUnavailable),
    ],
)
async def test_openai_http_status_mapping(tmp_path, status, exc):
    script = Script({ALPHA: [httpx.Response(status, text="nope")]})
    with pytest.raises(exc):
        await collect(provider_for(tmp_path, script))


async def test_rate_limit_carries_retry_after(tmp_path):
    script = Script({ALPHA: [httpx.Response(429, headers={"Retry-After": "17"})]})
    with pytest.raises(RateLimited) as info:
        await collect(provider_for(tmp_path, script))
    assert info.value.retry_after == 17.0


def test_parse_retry_after_forms():
    assert parse_retry_after("12") == 12.0
    assert parse_retry_after(None) is None
    assert parse_retry_after("garbage") is None
    future = format_datetime(datetime.now(UTC) + timedelta(seconds=90), usegmt=True)
    assert 60 < parse_retry_after(future) <= 90


async def test_timeout_and_dropped_connection_map_to_unavailable(tmp_path):
    script = Script({ALPHA: [httpx.ReadTimeout("slow")]})
    with pytest.raises(ProviderUnavailable, match="timed out"):
        await collect(provider_for(tmp_path, script))
    script = Script({ALPHA: [httpx.Response(200, stream=BrokenStream(b"data: {}\n\n"))]})
    with pytest.raises(ProviderUnavailable, match="transport"):
        await collect(provider_for(tmp_path, script))


async def test_error_text_never_contains_the_api_key(tmp_path):
    script = Script({ALPHA: [httpx.Response(401, text="bad key")]})
    with pytest.raises(ProviderAuthError) as info:
        await collect(provider_for(tmp_path, script))
    assert "key-a" not in str(info.value)


async def test_ollama_stream_and_keep_alive(tmp_path):
    script = Script({"127.0.0.1": [ok_ollama(["Hi", " there"])]})
    chunks = await collect(provider_for(tmp_path, script, index=2), private=True)
    assert "".join(c.text for c in chunks) == "Hi there"
    assert chunks[-1].finish_reason == "stop"
    body = script.bodies("127.0.0.1")[0]
    assert body["keep_alive"] == "2m"
    assert body["options"]["num_predict"] == 16
    assert "authorization" not in script.requests[0].headers


async def test_ollama_length_is_reported(tmp_path):
    script = Script({"127.0.0.1": [ok_ollama(["x"], "length")]})
    chunks = await collect(provider_for(tmp_path, script, index=2), private=True)
    assert chunks[-1].finish_reason == "length"


async def test_ollama_errors(tmp_path):
    script = Script(
        {
            "127.0.0.1": [
                httpx.Response(404, text="model not found"),
                httpx.ConnectError("refused"),
                httpx.Response(200, content=b'{"error": "model \\"x\\" not found"}\n'),
                httpx.Response(200, content=b'{"message": {"content": "a"}, "done": false}\n'),
            ]
        }
    )
    provider = provider_for(tmp_path, script, index=2)
    with pytest.raises(ModelNotFound, match="ollama pull"):
        await collect(provider, private=True)
    with pytest.raises(ProviderUnavailable, match="is it running"):
        await collect(provider, private=True)
    with pytest.raises(ModelNotFound):
        await collect(provider, private=True)
    with pytest.raises(ProviderUnavailable, match="terminal"):
        await collect(provider, private=True)


# ---------------------------------------------------------------- privacy wall


async def test_transport_blocks_non_loopback_when_private(tmp_path):
    called = []

    def handler(req):
        called.append(req)
        return httpx.Response(200)

    client = build_client(PrivacyWall(), transport=httpx.MockTransport(handler))
    with pytest.raises(PrivacyViolation):
        await client.get("https://example.com", extensions={EXT_PRIVATE: True})
    with pytest.raises(PrivacyViolation):  # no marker at all: fail closed
        await client.get("https://example.com")
    with pytest.raises(PrivacyViolation):  # non-bool marker: fail closed
        await client.get("https://example.com", extensions={EXT_PRIVATE: "no"})
    assert called == []
    assert (
        await client.get("http://127.0.0.1:11434/", extensions={EXT_PRIVATE: True})
    ).status_code == 200
    assert (
        await client.get("http://localhost:11434/", extensions={EXT_PRIVATE: True})
    ).status_code == 200
    assert (
        await client.get("https://example.com", extensions={EXT_PRIVATE: False})
    ).status_code == 200


async def test_lookalike_hosts_are_not_loopback():
    client = build_client(
        PrivacyWall(), transport=httpx.MockTransport(lambda r: httpx.Response(200))
    )
    for url in (
        "http://127.0.0.1.evil.example/",
        "http://localhost.evil.example/",
        "http://0.0.0.0/",
    ):
        with pytest.raises(PrivacyViolation):
            await client.get(url, extensions={EXT_PRIVATE: True})


# ---------------------------------------------------------------- router behavior


async def test_happy_path_uses_first_provider(tmp_path):
    script = Script({ALPHA: [ok_sse(["Hello", " world"])]})
    router, _ = make_router(tmp_path, script)
    events = await run(router, request())
    assert text_of(events) == "Hello world"
    done = done_of(events)
    assert (done.provider, done.model, done.finish_reason) == ("alpha", "a-fast", "stop")
    assert (done.truncated, done.continuations, done.failovers) == (False, 0, 0)


async def test_deep_tier_selects_deep_model_and_falls_back_to_fast(tmp_path):
    script = Script({ALPHA: [ok_sse(["a"])], "beta.example": [ok_sse(["b"])]})
    router, _ = make_router(tmp_path, script, chain=["alpha"])
    assert done_of(await run(router, request(tier="deep"))).model == "a-deep"
    router, _ = make_router(tmp_path, script, chain=["beta"])
    assert done_of(await run(router, request(tier="deep"))).model == "b-fast"


async def test_rate_limit_triggers_failover_cooldown_and_skip(tmp_path):
    script = Script(
        {
            ALPHA: [httpx.Response(429, headers={"Retry-After": "30"})],
            "beta.example": [ok_sse(["one"]), ok_sse(["two"])],
        }
    )
    router, audit = make_router(tmp_path, script)
    events = await run(router, request())
    assert text_of(events) == "one"
    assert any(isinstance(e, StatusEvent) and e.kind == "failover" for e in events)
    assert done_of(events).failovers == 1
    names = audit_events(audit)
    assert "router.failover" in names
    assert "router.cooldown" in names
    # alpha is now cooling down: the second request must not touch it (Script would raise).
    second = await run(router, request())
    assert text_of(second) == "two"
    status = router.status()
    alpha = next(p for p in status["providers"] if p["name"] == "alpha")
    assert alpha["state"] == "cooldown"
    assert status["degraded"] is True


async def test_cooldown_expires_with_clock(tmp_path):
    now = [1000.0]
    script = Script(
        {
            ALPHA: [httpx.Response(429, headers={"Retry-After": "30"}), ok_sse(["back"])],
            "beta.example": [ok_sse(["b"])],
        }
    )
    router, _ = make_router(tmp_path, script, clock=lambda: now[0])
    await run(router, request())
    now[0] += 31
    assert text_of(await run(router, request())) == "back"


async def test_private_request_only_reaches_local_provider(tmp_path):
    script = Script({"127.0.0.1": [ok_ollama(["local", " answer"])]})
    router, audit = make_router(tmp_path, script)
    events = await run(router, request(private=True))
    assert text_of(events) == "local answer"
    assert done_of(events).provider == "local"
    assert set(script.hosts()) == {"127.0.0.1"}
    assert "router.privacy_filter" in audit_events(audit)


async def test_private_request_with_no_local_provider_fails_closed(tmp_path):
    script = Script({})
    router, _ = make_router(tmp_path, script, chain=["alpha", "beta"])
    with pytest.raises(NoEligibleProvider) as info:
        await run(router, request(private=True))
    assert info.value.reasons == {"alpha": "privacy_wall", "beta": "privacy_wall"}
    assert script.requests == []


async def test_private_failure_never_falls_back_to_cloud(tmp_path):
    script = Script({"127.0.0.1": [httpx.ConnectError("refused")]})
    router, _ = make_router(tmp_path, script)
    with pytest.raises(AllProvidersFailed):
        await run(router, request(private=True))
    assert set(script.hosts()) == {"127.0.0.1"}


async def test_cloud_failures_fall_back_to_local(tmp_path):
    script = Script(
        {
            ALPHA: [httpx.Response(500)],
            "beta.example": [httpx.Response(503)],
            "127.0.0.1": [ok_ollama(["fallback"])],
        }
    )
    router, _ = make_router(tmp_path, script)
    events = await run(router, request())
    done = done_of(events)
    assert (done.provider, done.failovers) == ("local", 2)
    assert text_of(events) == "fallback"


async def test_truncation_is_auto_continued(tmp_path):
    script = Script({ALPHA: [ok_sse(["Hello wor"], "length"), ok_sse(["ld"], "stop")]})
    router, audit = make_router(tmp_path, script)
    events = await run(router, request())
    assert text_of(events) == "Hello world"
    done = done_of(events)
    assert (done.continuations, done.truncated, done.finish_reason) == (1, False, "stop")
    second = script.bodies(ALPHA)[1]["messages"]
    assert second[-2] == {"role": "assistant", "content": "Hello wor"}
    assert second[-1]["role"] == "user"
    assert "Continue" in second[-1]["content"]
    assert "router.continue" in audit_events(audit)


async def test_truncation_beyond_limit_is_reported_not_hidden(tmp_path):
    script = Script({ALPHA: [ok_sse(["a"], "length"), ok_sse(["b"], "length")]})
    router, _ = make_router(tmp_path, script, max_continuations=1)
    events = await run(router, request())
    done = done_of(events)
    assert text_of(events) == "ab"
    assert (done.truncated, done.finish_reason, done.continuations) == (True, "length", 1)


async def test_zero_continuations_reports_truncation_immediately(tmp_path):
    script = Script({ALPHA: [ok_sse(["a"], "length")]})
    router, _ = make_router(tmp_path, script, max_continuations=0)
    assert done_of(await run(router, request())).truncated is True


async def test_mid_stream_failure_continues_on_next_provider(tmp_path):
    first = b'data: {"choices":[{"delta":{"content":"abc"},"finish_reason":null}]}\n\n'
    script = Script(
        {
            ALPHA: [httpx.Response(200, stream=BrokenStream(first))],
            "beta.example": [ok_sse(["def"])],
        }
    )
    router, audit = make_router(tmp_path, script)
    events = await run(router, request())
    assert text_of(events) == "abcdef"
    assert done_of(events).provider == "beta"
    beta_messages = script.bodies("beta.example")[0]["messages"]
    assert beta_messages[-2] == {"role": "assistant", "content": "abc"}
    assert "router.failover" in audit_events(audit)


async def test_stream_without_terminal_signal_fails_over(tmp_path):
    script = Script(
        {ALPHA: [ok_sse(["partial"], finish=None, done=False)], "beta.example": [ok_sse(["ok"])]}
    )
    router, _ = make_router(tmp_path, script)
    events = await run(router, request())
    assert text_of(events) == "partialok"
    assert done_of(events).failovers == 1


async def test_auth_error_disables_provider_for_the_session(tmp_path):
    script = Script({ALPHA: [httpx.Response(401)], "beta.example": [ok_sse(["1"]), ok_sse(["2"])]})
    router, audit = make_router(tmp_path, script)
    await run(router, request())
    await run(router, request())  # alpha must not be retried
    alpha = next(p for p in router.status()["providers"] if p["name"] == "alpha")
    assert alpha["state"] == "auth_disabled"
    assert "router.auth_disabled" in audit_events(audit)


async def test_missing_key_skips_provider(tmp_path):
    script = Script({"beta.example": [ok_sse(["b"])]})
    router, _ = make_router(tmp_path, script, keys={"BETA_KEY": "kb"})
    assert done_of(await run(router, request())).provider == "beta"
    assert script.hosts() == ["beta.example"]


async def test_all_providers_failing_raises_with_codes(tmp_path):
    script = Script(
        {
            ALPHA: [httpx.Response(500)],
            "beta.example": [httpx.Response(429)],
            "127.0.0.1": [httpx.ConnectError("refused")],
        }
    )
    router, audit = make_router(tmp_path, script)
    with pytest.raises(AllProvidersFailed) as info:
        await run(router, request())
    assert info.value.errors == {
        "alpha": "unavailable",
        "beta": "rate_limited",
        "local": "unavailable",
    }
    assert "router.exhausted" in audit_events(audit)


async def test_content_filter_is_terminal(tmp_path):
    script = Script({ALPHA: [ok_sse(["x"], "content_filter")]})
    router, _ = make_router(tmp_path, script)
    with pytest.raises(ContentBlocked):
        await run(router, request())
    assert script.hosts() == [ALPHA]


async def test_circuit_opens_after_repeated_failures_and_is_audited(tmp_path):
    script = Script(
        {
            ALPHA: [httpx.Response(500)] * 3,
            "beta.example": [ok_sse(["1"]), ok_sse(["2"]), ok_sse(["3"]), ok_sse(["4"])],
        }
    )
    router, audit = make_router(
        tmp_path, script, chain=["alpha", "beta"], circuit_failure_threshold=3
    )
    for _ in range(3):
        await run(router, request())
    assert "router.circuit_open" in audit_events(audit)
    await run(router, request())  # alpha skipped: queue is empty and would raise
    assert script.hosts().count(ALPHA) == 3


async def test_audit_never_contains_prompt_or_completion_text(tmp_path):
    marker = "UNIQUE-SECRET-MARKER-9f3a"
    script = Script({ALPHA: [httpx.Response(429)], "beta.example": [ok_sse([marker])]})
    router, audit = make_router(tmp_path, script)
    await run(router, request(text=marker))
    assert marker not in audit.path.read_text("utf-8")
    assert audit.verify().ok


async def test_requests_carry_the_privacy_marker(tmp_path):
    script = Script({ALPHA: [ok_sse(["x"])]})
    router, _ = make_router(tmp_path, script, chain=["alpha"])
    await run(router, request(private=False))
    assert script.requests[0].extensions[EXT_PRIVATE] is False


# ---------------------------------------------------------------- quota and health


class Clock:
    def __init__(self):
        self.now = 100.0

    def __call__(self):
        return self.now


def test_rpm_window_slides():
    clock = Clock()
    health = ProviderHealth("p", rpm=2, clock=clock)
    assert health.available()[0]
    health.record_request(10)
    health.record_request(10)
    assert health.available() == (False, "quota_rpm")
    clock.now += 61
    assert health.available()[0]


def test_tpm_budget_blocks_large_requests():
    clock = Clock()
    health = ProviderHealth("p", tpm=100, clock=clock)
    health.record_request(60)
    assert health.available(est_tokens=30)[0]
    assert health.available(est_tokens=50) == (False, "quota_tpm")


def test_rate_limit_cooldown_honors_retry_after_with_cap_and_default():
    clock = Clock()
    health = ProviderHealth("p", default_cooldown=45.0, clock=clock)
    assert health.on_rate_limited(10) == 10
    assert health.state() == "cooldown"
    clock.now += 11
    assert health.state() == "ok"
    assert health.on_rate_limited(None) == 45.0
    assert health.on_rate_limited(10**9) == 3600.0


def test_circuit_breaker_half_open_reopens_on_one_failure():
    clock = Clock()
    health = ProviderHealth("p", failure_threshold=2, circuit_open_seconds=30, clock=clock)
    assert health.on_failure("unavailable") is False
    assert health.on_failure("unavailable") is True
    assert health.state() == "circuit_open"
    clock.now += 31
    assert health.state() == "ok"  # half-open: one trial allowed
    assert health.on_failure("unavailable") is True
    assert health.state() == "circuit_open"
    clock.now += 31
    health.on_success()
    assert health.consecutive_failures == 0


def test_snapshot_reports_counters_without_secrets():
    health = ProviderHealth("p", clock=time.monotonic)
    health.record_request(5)
    health.on_failure("unavailable")
    snap = health.snapshot()
    assert snap["attempts"] == 1
    assert snap["failures"] == 1
    assert snap["last_error"] == "unavailable"
