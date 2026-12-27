"""requests (follow background work), usage, tokens, webhooks, sessions and tools."""

from __future__ import annotations

import hashlib
import hmac
import json
import time
from collections.abc import AsyncIterator, Iterator, Mapping, Sequence
from typing import TYPE_CHECKING, Any

import httpx

from .._base_client import RequestOptions
from .._exceptions import WebhookVerificationError
from .._models import AccountUsage, BrowserToken, Envelope, Page, Timeline
from .._streaming import AsyncStream, Stream
from ._shared import compact, data_of, parse_envelope, plain

if TYPE_CHECKING:
    from .._client import AsyncFalcore, Falcore

Timeout = float | httpx.Timeout | None


def _events_opts(request_id: str, after: int | str | None, timeout: Timeout) -> RequestOptions:
    headers = {"Last-Event-ID": str(after)} if after is not None else {}
    return RequestOptions(
        "GET", f"/requests/{request_id}/events", headers=headers, params={"after": after}, long=True, timeout=timeout
    )


def _get_opts(request_id: str, wait: int | None, timeout: Timeout) -> RequestOptions:
    headers = {"Prefer": f"wait={min(max(int(wait), 1), 25)}"} if wait else {}
    # a long-poll holds the connection for up to `wait` seconds: the read timeout must be longer
    return RequestOptions(
        "GET", f"/requests/{request_id}", headers=headers, timeout=timeout or httpx.Timeout(35.0, connect=5.0)
    )


def _page(env: Envelope) -> Page[dict[str, Any]]:
    d = data_of(env)
    return Page[dict[str, Any]](items=list(d.get("requests") or []), next_cursor=d.get("next_cursor"))


class Requests:
    """Background (`async_=True`) requests. `Job` wraps these calls; use them directly to follow a request by id later."""

    def __init__(self, client: Falcore) -> None:
        self._c = client

    def get(self, request_id: str, *, wait: int | None = None, timeout: Timeout = None) -> Envelope:
        """The request's state: `status`, `data.request.progress`, `files` so far, and the final answer when done. `wait=N` (<= 25)
        holds the call until it changes or N seconds pass."""
        return self._c._call(_get_opts(request_id, wait, timeout), parse_envelope)

    def cancel(self, request_id: str, *, timeout: Timeout = None) -> Envelope:
        return self._c._call(
            plain("POST", f"/requests/{request_id}/cancel", timeout=timeout, retry=True), parse_envelope
        )

    def events(self, request_id: str, *, after: int | str | None = None, timeout: Timeout = None) -> Stream:
        """The request's events as a stream, replayed from the start or after event id `after`."""
        return self._c._stream(_events_opts(request_id, after, timeout))

    def list(
        self,
        *,
        session_id: str | None = None,
        status: str | None = None,
        limit: int | None = None,
        cursor: str | None = None,
    ) -> Page[dict[str, Any]]:
        env: Envelope = self._c._call(
            plain(
                "GET",
                "/requests",
                params=compact({"session_id": session_id, "status": status, "limit": limit, "cursor": cursor}),
            ),
            parse_envelope,
        )
        return _page(env)

    def iter(
        self, *, session_id: str | None = None, status: str | None = None, limit: int | None = None
    ) -> Iterator[dict[str, Any]]:
        """Every request, following the cursor."""
        cursor: str | None = None
        while True:
            page = self.list(session_id=session_id, status=status, limit=limit, cursor=cursor)
            yield from page.items
            cursor = page.next_cursor
            if not cursor:
                return


class AsyncRequests:
    def __init__(self, client: AsyncFalcore) -> None:
        self._c = client

    async def get(self, request_id: str, *, wait: int | None = None, timeout: Timeout = None) -> Envelope:
        return await self._c._call(_get_opts(request_id, wait, timeout), parse_envelope)

    async def cancel(self, request_id: str, *, timeout: Timeout = None) -> Envelope:
        return await self._c._call(
            plain("POST", f"/requests/{request_id}/cancel", timeout=timeout, retry=True), parse_envelope
        )

    async def events(self, request_id: str, *, after: int | str | None = None, timeout: Timeout = None) -> AsyncStream:
        return await self._c._stream(_events_opts(request_id, after, timeout))

    async def list(
        self,
        *,
        session_id: str | None = None,
        status: str | None = None,
        limit: int | None = None,
        cursor: str | None = None,
    ) -> Page[dict[str, Any]]:
        env: Envelope = await self._c._call(
            plain(
                "GET",
                "/requests",
                params=compact({"session_id": session_id, "status": status, "limit": limit, "cursor": cursor}),
            ),
            parse_envelope,
        )
        return _page(env)

    async def iter(
        self, *, session_id: str | None = None, status: str | None = None, limit: int | None = None
    ) -> AsyncIterator[dict[str, Any]]:
        cursor: str | None = None
        while True:
            page = await self.list(session_id=session_id, status=status, limit=limit, cursor=cursor)
            for item in page.items:
                yield item
            cursor = page.next_cursor
            if not cursor:
                return


# ------------------------------------------------------------------------------------------------------- usage
class Usage:
    def __init__(self, client: Falcore) -> None:
        self._c = client

    def get(self, *, timeout: Timeout = None) -> AccountUsage:
        """Plumes remaining and used this month, requests by route, limits, the key in use. Free; works at a zero balance."""
        env: Envelope = self._c._call(plain("GET", "/usage", timeout=timeout), parse_envelope)
        return AccountUsage.model_validate(data_of(env))


class AsyncUsage:
    def __init__(self, client: AsyncFalcore) -> None:
        self._c = client

    async def get(self, *, timeout: Timeout = None) -> AccountUsage:
        env: Envelope = await self._c._call(plain("GET", "/usage", timeout=timeout), parse_envelope)
        return AccountUsage.model_validate(data_of(env))


# ------------------------------------------------------------------------------------------------------ tokens
class Tokens:
    def __init__(self, client: Falcore) -> None:
        self._c = client

    def create(
        self,
        *,
        ttl_seconds: int = 300,
        scopes: Sequence[str] | None = None,
        origin: str | None = None,
        timeout: Timeout = None,
    ) -> BrowserToken:
        """A short-lived (30 to 600 s) token for a browser. Call this on your server and hand the page `token.token`."""
        body = compact({"ttl_seconds": ttl_seconds, "scopes": list(scopes) if scopes else None, "origin": origin})
        env: Envelope = self._c._call(plain("POST", "/tokens", json=body, timeout=timeout, retry=True), parse_envelope)
        return BrowserToken.model_validate(data_of(env))


class AsyncTokens:
    def __init__(self, client: AsyncFalcore) -> None:
        self._c = client

    async def create(
        self,
        *,
        ttl_seconds: int = 300,
        scopes: Sequence[str] | None = None,
        origin: str | None = None,
        timeout: Timeout = None,
    ) -> BrowserToken:
        body = compact({"ttl_seconds": ttl_seconds, "scopes": list(scopes) if scopes else None, "origin": origin})
        env: Envelope = await self._c._call(
            plain("POST", "/tokens", json=body, timeout=timeout, retry=True), parse_envelope
        )
        return BrowserToken.model_validate(data_of(env))


# --------------------------------------------------------------------------------------------------- webhooks
def verify_webhook(
    payload: bytes | str, signature: str, secret: str, *, tolerance: int = 300, now: float | None = None
) -> dict[str, Any]:
    """Check a `Falcore-Signature: t=<unix>,v1=<hex>` header against the raw request body and return the decoded event.
    Works for per-request webhooks and the account webhook (same scheme). Raises `WebhookVerificationError` when the header is
    malformed, the timestamp is older than `tolerance` seconds (default 5 minutes) or the signature does not match."""
    body = payload.encode("utf-8") if isinstance(payload, str) else payload
    parts: dict[str, list[str]] = {}
    for piece in (signature or "").split(","):
        k, _, v = piece.strip().partition("=")
        if k and v:
            parts.setdefault(k, []).append(v)
    try:
        t = int(parts["t"][0])
    except (KeyError, ValueError):
        raise WebhookVerificationError("The signature header has no valid timestamp (t=).") from None
    if "v1" not in parts:
        raise WebhookVerificationError("The signature header has no v1 signature.")
    expected = hmac.new(secret.encode("utf-8"), f"{t}.".encode() + body, hashlib.sha256).hexdigest()
    if not any(hmac.compare_digest(expected, candidate) for candidate in parts["v1"]):
        raise WebhookVerificationError("The signature does not match.")
    if abs((time.time() if now is None else now) - t) > tolerance:
        raise WebhookVerificationError("The timestamp is outside the tolerance window.")
    try:
        event = json.loads(body)
    except ValueError:
        raise WebhookVerificationError("The body is not JSON.") from None
    return event if isinstance(event, dict) else {"data": event}


class Webhooks:
    """The account webhook (`quota.exhausted`) and signature checking for every webhook the API sends."""

    def __init__(self, client: Falcore) -> None:
        self._c = client

    verify = staticmethod(verify_webhook)

    def get(self, *, timeout: Timeout = None) -> dict[str, Any]:
        env: Envelope = self._c._call(plain("GET", "/webhook", timeout=timeout), parse_envelope)
        return data_of(env)

    def set(self, url: str, *, timeout: Timeout = None) -> dict[str, Any]:
        """Register an https URL. The answer carries the signing `secret` ONCE; store it."""
        env: Envelope = self._c._call(plain("PUT", "/webhook", json={"url": url}, timeout=timeout), parse_envelope)
        return data_of(env)

    def delete(self, *, timeout: Timeout = None) -> dict[str, Any]:
        env: Envelope = self._c._call(plain("DELETE", "/webhook", timeout=timeout), parse_envelope)
        return data_of(env)


class AsyncWebhooks:
    def __init__(self, client: AsyncFalcore) -> None:
        self._c = client

    verify = staticmethod(verify_webhook)

    async def get(self, *, timeout: Timeout = None) -> dict[str, Any]:
        env: Envelope = await self._c._call(plain("GET", "/webhook", timeout=timeout), parse_envelope)
        return data_of(env)

    async def set(self, url: str, *, timeout: Timeout = None) -> dict[str, Any]:
        env: Envelope = await self._c._call(
            plain("PUT", "/webhook", json={"url": url}, timeout=timeout), parse_envelope
        )
        return data_of(env)

    async def delete(self, *, timeout: Timeout = None) -> dict[str, Any]:
        env: Envelope = await self._c._call(plain("DELETE", "/webhook", timeout=timeout), parse_envelope)
        return data_of(env)


# -------------------------------------------------------------------------------------------- sessions, tools
def _timeline(env: Envelope) -> Timeline:
    d = data_of(env)
    return Timeline.model_validate(d.get("timeline") or {})


class Sessions:
    def __init__(self, client: Falcore) -> None:
        self._c = client

    def fetch(
        self, session_id: str, *, file_id: str | None = None, video_id: str | None = None, timeout: Timeout = None
    ) -> Envelope:
        """The session: its timeline, files and videos (`data`). With `file_id` / `video_id`, just that one."""
        params = compact({"file_id": file_id, "video_id": video_id})
        return self._c._call(plain("GET", f"/fetch/{session_id}", params=params, timeout=timeout), parse_envelope)

    def timeline(self, session_id: str, *, timeout: Timeout = None) -> Timeline:
        """The sounds on the session's timeline with stable public ids (`trk_…`, `chk_…`) for `assets.regenerate`."""
        return _timeline(self.fetch(session_id, timeout=timeout))


class AsyncSessions:
    def __init__(self, client: AsyncFalcore) -> None:
        self._c = client

    async def fetch(
        self, session_id: str, *, file_id: str | None = None, video_id: str | None = None, timeout: Timeout = None
    ) -> Envelope:
        params = compact({"file_id": file_id, "video_id": video_id})
        return await self._c._call(plain("GET", f"/fetch/{session_id}", params=params, timeout=timeout), parse_envelope)

    async def timeline(self, session_id: str, *, timeout: Timeout = None) -> Timeline:
        return _timeline(await self.fetch(session_id, timeout=timeout))


def _tools_body(
    client_id: str, tools: Sequence[Mapping[str, Any]], mode: str, capabilities: Mapping[str, Any] | None = None
) -> dict[str, Any]:
    body: dict[str, Any] = {"client_id": client_id, "tools": [dict(t) for t in tools], "mode": mode}
    if capabilities:
        body["capabilities"] = dict(capabilities)
    return body


class Tools:
    def __init__(self, client: Falcore) -> None:
        self._c = client

    def register(
        self,
        client_id: str,
        tools: Sequence[Mapping[str, Any]],
        *,
        mode: str = "upsert",
        capabilities: Mapping[str, Any] | None = None,
        timeout: Timeout = None,
    ) -> Envelope:
        """Tell the agent which tools your editor can run. `tools` are `{name, description, input_schema}`; `mode` is
        `upsert`, `replace` or `delete`. `capabilities` is `{"multi_call": true, "max_calls": 16}` to be given several calls in one
        turn. See `falcore.ClientToolRunner` to run the calls the agent then makes."""
        return self._c._call(
            plain(
                "POST", "/tools", json=_tools_body(client_id, tools, mode, capabilities), timeout=timeout, retry=True
            ),
            parse_envelope,
        )


class AsyncTools:
    def __init__(self, client: AsyncFalcore) -> None:
        self._c = client

    async def register(
        self,
        client_id: str,
        tools: Sequence[Mapping[str, Any]],
        *,
        mode: str = "upsert",
        capabilities: Mapping[str, Any] | None = None,
        timeout: Timeout = None,
    ) -> Envelope:
        return await self._c._call(
            plain(
                "POST", "/tools", json=_tools_body(client_id, tools, mode, capabilities), timeout=timeout, retry=True
            ),
            parse_envelope,
        )
