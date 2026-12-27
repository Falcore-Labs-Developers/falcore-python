from __future__ import annotations

import logging

import httpx
import pytest

import falcore
from conftest import KEY, fixture, fixture_text, jr, make, make_async
from falcore import (
    APIConnectionError,
    APITimeoutError,
    AuthenticationError,
    ConflictError,
    Falcore,
    FalcoreError,
    InternalServerError,
    InvalidRequestError,
    NotFoundError,
    PayloadTooLargeError,
    PermissionDeniedError,
    QuotaExceededError,
    RateLimitError,
    UpstreamError,
)

CASES = [
    ("gateway.401.invalid-key.json", 401, AuthenticationError, "UNAUTHORIZED"),
    ("gateway.401.key-expired.json", 401, AuthenticationError, "KEY_EXPIRED"),
    ("gateway.401.missing-key.json", 401, AuthenticationError, "UNAUTHORIZED"),
    ("gateway.402.quota-exceeded.json", 402, QuotaExceededError, "QUOTA_EXCEEDED"),
    ("gateway.403.account-pending.json", 403, PermissionDeniedError, "ACCOUNT_PENDING"),
    ("gateway.404.route.json", 404, NotFoundError, "NOT_FOUND"),
    ("gateway.429.concurrency.json", 429, RateLimitError, "CONCURRENCY_LIMIT"),
    ("gateway.429.rate-limit.json", 429, RateLimitError, "RATE_LIMITED"),
    ("gateway.502.upstream.json", 502, UpstreamError, None),
    ("catalyst.404.file.json", 404, NotFoundError, "NOT_FOUND"),
    ("catalyst.415.media-type.json", 415, falcore.APIStatusError, "UNSUPPORTED_MEDIA_TYPE"),
    ("catalyst.422.invalid-request.json", 422, InvalidRequestError, "INVALID_REQUEST"),
]


@pytest.mark.parametrize(("name", "status", "cls", "code"), CASES)
def test_every_recorded_error_becomes_the_right_class(name, status, cls, code, sleeps):
    body = fixture("errors/" + name)
    client, rec = make(lambda r: jr(body, status), max_retries=0)
    with pytest.raises(cls) as caught:
        client.usage.get()
    err = caught.value
    assert err.status == status and err.request_id == body["request_id"] and err.message
    assert code is None or err.code == code
    assert err.retryable == body["error"]["retryable"]
    assert type(err) is cls or issubclass(type(err), cls)


def test_the_html_413_from_the_edge_is_payload_too_large():
    client, _ = make(
        lambda r: httpx.Response(
            413, text=fixture_text("errors/edge.413.payload-too-large.html"), headers={"content-type": "text/html"}
        ),
        max_retries=0,
    )
    with pytest.raises(PayloadTooLargeError) as caught:
        client.usage.get()
    assert "uploads.create" in caught.value.message


def test_the_older_gateway_shape_still_parses():
    client, _ = make(lambda r: jr({"error": "unauthorized", "message": "Bad key."}, 401), max_retries=0)
    with pytest.raises(AuthenticationError) as caught:
        client.usage.get()
    assert caught.value.message == "Bad key."


def test_details_survive():
    client, _ = make(lambda r: jr(fixture("errors/gateway.402.quota-exceeded.json"), 402), max_retries=0)
    with pytest.raises(QuotaExceededError) as caught:
        client.usage.get()
    assert caught.value.details == {"balance": 0, "required": 1, "unit": "PLUMES"}


def test_429_waits_exactly_retry_after_then_succeeds(sleeps):
    calls = []

    def handler(r):
        calls.append(1)
        if len(calls) < 3:
            return jr(fixture("errors/gateway.429.rate-limit.json"), 429, {"retry-after": "5"})
        return jr(fixture("requests/list.200.json"))

    client, _ = make(handler)
    client.requests.list()
    assert len(calls) == 3 and sleeps == [5.0, 5.0]


def test_backoff_doubles_with_jitter_and_stops_at_max_retries(sleeps):
    client, rec = make(lambda r: jr(fixture("errors/gateway.502.upstream.json"), 502), max_retries=3)
    with pytest.raises(UpstreamError):
        client.usage.get()
    assert len(rec.requests) == 4 and len(sleeps) == 3
    for i, s in enumerate(sleeps):
        assert 0.75 * 0.5 * 2**i <= s <= 0.5 * 2**i


def test_a_retry_after_over_two_minutes_is_not_waited_for(sleeps):
    client, rec = make(
        lambda r: jr(fixture("errors/gateway.429.rate-limit.json"), 429, {"retry-after": "500"}), max_retries=1
    )
    with pytest.raises(RateLimitError):
        client.usage.get()
    assert sleeps and sleeps[0] <= 8.0  # fell back to ordinary backoff, never 500 s


def test_quota_exceeded_is_never_retried(sleeps):
    client, rec = make(lambda r: jr(fixture("errors/gateway.402.quota-exceeded.json"), 402), max_retries=5)
    with pytest.raises(QuotaExceededError):
        client.wave.generate("s", "x")
    assert len(rec.requests) == 1 and sleeps == []


def test_a_key_reused_with_another_body_is_not_retried(sleeps):
    client, rec = make(lambda r: jr(fixture("requests/errors.409.key-reused.json"), 409), max_retries=5)
    with pytest.raises(ConflictError):
        client.wave.generate("s", "x")
    assert len(rec.requests) == 1


@pytest.mark.parametrize("status", [400, 401, 403, 404, 422])
def test_other_4xx_are_not_retried(status, sleeps):
    client, rec = make(
        lambda r: jr(
            {"success": False, "request_id": "req_x", "error": {"code": "X", "message": "m", "retryable": False}},
            status,
        ),
        max_retries=5,
    )
    with pytest.raises(falcore.APIStatusError):
        client.usage.get()
    assert len(rec.requests) == 1


def test_post_retries_reuse_one_idempotency_key(sleeps):
    n = []

    def handler(r):
        n.append(1)
        return (
            jr(fixture("errors/gateway.502.upstream.json"), 502)
            if len(n) < 3
            else jr(fixture("wave.generate.200.json"))
        )

    client, rec = make(handler)
    client.wave.generate("s", "rain")
    keys = {r.headers["idempotency-key"] for r in rec.requests}
    assert len(rec.requests) == 3 and len(keys) == 1
    assert 8 <= len(keys.pop()) <= 128


def test_each_call_gets_a_new_key_and_a_given_key_is_used():
    client, rec = make(lambda r: jr(fixture("wave.generate.200.json")))
    client.wave.generate("s", "a")
    client.wave.generate("s", "a")
    client.wave.generate("s", "a", idempotency_key="my-own-key-123")
    ks = [r.headers["idempotency-key"] for r in rec.requests]
    assert ks[0] != ks[1] and ks[2] == "my-own-key-123"


def test_connection_error_retries_then_raises(sleeps):
    def handler(r):
        raise httpx.ConnectError("boom", request=r)

    client, rec = make(handler, max_retries=2)
    with pytest.raises(APIConnectionError):
        client.usage.get()
    assert len(rec.requests) == 3


def test_timeout_raises_api_timeout_error(sleeps):
    def handler(r):
        raise httpx.ReadTimeout("slow", request=r)

    client, _ = make(handler, max_retries=0)
    with pytest.raises(APITimeoutError):
        client.usage.get()


def test_a_post_without_a_key_is_not_retried_unless_marked_safe(sleeps):
    # uploads.complete and tools.register are naturally repeatable and marked so; a bare unknown POST is not retried
    client, rec = make(lambda r: jr(fixture("errors/gateway.502.upstream.json"), 502), max_retries=2)
    with pytest.raises(InternalServerError):
        client.tools.register("c", [])
    assert len(rec.requests) == 3


async def test_async_client_retries_the_same_way(sleeps):
    n = []

    def handler(r):
        n.append(1)
        return (
            jr(fixture("errors/gateway.429.rate-limit.json"), 429, {"retry-after": "2"})
            if len(n) == 1
            else jr(fixture("requests/list.200.json"))
        )

    client, _ = make_async(handler)
    page = await client.requests.list()
    assert len(page.items) == 1 and sleeps == [2.0]


# ------------------------------------------------------------------------------------------------ the key
def test_a_missing_key_is_a_clear_error(monkeypatch):
    monkeypatch.delenv("FALCORE_API_KEY", raising=False)
    with pytest.raises(FalcoreError, match="FALCORE_API_KEY"):
        Falcore()


def test_the_key_comes_from_the_environment(monkeypatch):
    monkeypatch.setenv("FALCORE_API_KEY", KEY)
    assert Falcore().api_key == KEY


def test_the_key_never_appears_in_repr_errors_or_logs(caplog, sleeps):
    caplog.set_level(logging.DEBUG)
    client, rec = make(lambda r: jr(fixture("errors/gateway.401.invalid-key.json"), 401), max_retries=1)
    assert KEY not in repr(client) and "fal_live_****" in repr(client)
    with pytest.raises(AuthenticationError) as caught:
        client.usage.get()
    assert KEY not in str(caught.value) and KEY not in repr(caught.value) and KEY not in str(caught.value.body)
    assert KEY not in caplog.text
    assert rec.requests[0].headers["authorization"] == f"Bearer {KEY}"  # sent, never printed


def test_headers():
    client, rec = make(lambda r: jr(fixture("requests/list.200.json")))
    client.requests.list()
    h = rec.requests[0].headers
    assert (
        h["user-agent"].startswith("falcore-python/")
        and h["falcore-version"]
        and rec.requests[0].url.path == "/v1/requests"
    )


def test_default_headers_and_extra_headers_merge():
    client, rec = make(lambda r: jr(fixture("wave.generate.200.json")), default_headers={"x-team": "a"})
    client.wave.generate("s", "x", extra_headers={"x-trace": "1"})
    h = rec.requests[0].headers
    assert h["x-team"] == "a" and h["x-trace"] == "1"


def test_a_download_link_is_fetched_without_the_key():
    client, rec = make(lambda r: httpx.Response(200, content=b"abc"))
    assert client.files.download_url("https://api.test/v1/files/tok") == b"abc"
    assert "authorization" not in rec.requests[0].headers
