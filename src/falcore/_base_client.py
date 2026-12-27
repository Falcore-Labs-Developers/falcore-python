"""HTTP transport shared by every resource: auth, headers, timeouts, retries with backoff and `Retry-After`, idempotency keys,
error mapping and raw responses. Keys never appear in logs, reprs or errors."""

from __future__ import annotations

import asyncio
import logging
import os
import platform
import random
import sys
import time
import uuid
import warnings
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from typing import Any, Generic, TypeVar

import httpx

from . import _constants as C
from ._exceptions import (
    APIConnectionError,
    APIStatusError,
    APITimeoutError,
    FalcoreError,
    error_from_body,
    parse_retry_after,
)
from ._streaming import AsyncStream, Stream
from ._version import __version__

log = logging.getLogger("falcore")
T = TypeVar("T")

IDEMPOTENT_STATUSES = {408, 409, 429}


def mask_key(key: str | None) -> str:
    if not key:
        return "None"
    head = key.split("_", 2)
    prefix = "_".join(head[:2]) + "_" if len(head) >= 3 else key[:4]
    return f"{prefix}****"


def new_idempotency_key() -> str:
    return f"falcore-{uuid.uuid4().hex}"


@dataclass
class RequestOptions:
    method: str
    path: str
    json: Any = None
    params: dict[str, Any] | None = None
    headers: dict[str, str] = field(default_factory=dict)
    content: bytes | None = None
    data: dict[str, Any] | None = None
    files: dict[str, Any] | None = None
    timeout: float | httpx.Timeout | None = None
    long: bool = False  # generation-class call: default read timeout 10 minutes
    idempotency_key: str | None = None  # sent as `Idempotency-Key`
    retry: bool | None = None  # None: retry GET/DELETE/PUT and any request that carries a key
    auth: bool = True
    max_retries: int | None = None


class RawResponse(Generic[T]):
    """What `client.with_raw_response.<resource>.<method>()` returns: the HTTP response plus `parse()` for the model."""

    def __init__(self, response: httpx.Response, parser: Callable[[httpx.Response], T]) -> None:
        self.http_response = response
        self._parser = parser

    @property
    def status_code(self) -> int:
        return self.http_response.status_code

    @property
    def headers(self) -> httpx.Headers:
        return self.http_response.headers

    @property
    def request_id(self) -> str | None:
        return self.headers.get("x-request-id")

    @property
    def idempotent_replayed(self) -> bool:
        return self.headers.get("idempotent-replayed", "").lower() == "true"

    @property
    def rate_limit(self) -> dict[str, int | None]:
        def num(name: str) -> int | None:
            raw = self.headers.get(name)
            return int(raw) if raw and raw.lstrip("-").isdigit() else None

        return {
            "limit": num("ratelimit-limit"),
            "remaining": num("ratelimit-remaining"),
            "reset": num("ratelimit-reset"),
            "plumes_balance": num("x-plumes-balance"),
            "plumes_charged": num("x-plumes-charged"),
        }

    def parse(self) -> T:
        return self._parser(self.http_response)


def _runtime() -> str:
    return f"{platform.python_implementation()} {platform.python_version()}"


def _default_headers(api_key: str | None) -> dict[str, str]:
    h = {
        "User-Agent": f"falcore-python/{__version__} ({_runtime()})",
        "Falcore-Version": C.API_VERSION,
        "Accept": "application/json",
    }
    if api_key:
        h["Authorization"] = f"Bearer {api_key}"
    return h


def _retry_delay(attempt: int, retry_after: float | None) -> float:
    if retry_after is not None and 0 <= retry_after <= C.MAX_RETRY_AFTER:
        return retry_after
    base = min(C.INITIAL_RETRY_DELAY * (2**attempt), C.MAX_RETRY_DELAY)
    return float(base * (1 - 0.25 * random.random()))


def decide_retry(response: httpx.Response) -> tuple[bool, float | None]:
    """(retry?, wait). Never retries QUOTA_EXCEEDED or other 4xx; honours `error.retryable`, `Retry-After`, `retry-after-ms`."""
    status = response.status_code
    after = parse_retry_after(response.headers)
    code, retryable = None, None
    try:
        body = response.json()
        err = body.get("error") if isinstance(body, dict) else None
        if isinstance(err, dict):
            code, retryable = err.get("code"), err.get("retryable")
    except ValueError:
        pass
    if code == "QUOTA_EXCEEDED" or status == 402:
        return False, None
    if status == 409:
        return bool(retryable), after  # a reused key with another body is final; an in-flight duplicate says retryable
    if status in IDEMPOTENT_STATUSES or status >= 500:
        return (retryable is not False) or status == 429, after
    return False, None


class BaseClient:
    _raw: bool = False
    _origin: BaseClient | None = None

    def __init__(
        self,
        *,
        api_key: str | None,
        base_url: str | None,
        timeout: float | httpx.Timeout | None,
        max_retries: int,
        default_headers: Mapping[str, str] | None,
    ) -> None:
        key = api_key if api_key is not None else os.environ.get("FALCORE_API_KEY")
        if not key:
            raise FalcoreError("No API key. Pass api_key=... or set the FALCORE_API_KEY environment variable.")
        self._api_key = key
        url = (base_url or os.environ.get("FALCORE_BASE_URL") or C.DEFAULT_BASE_URL).rstrip("/")
        self.base_url = (
            url[:-3].rstrip("/") if url.endswith("/v1") else url
        )  # "https://host/v1/" and "https://host" are the same
        self.timeout = timeout
        self.max_retries = max_retries
        self._default_headers = dict(default_headers or {})
        if key.startswith("fal_live_") and sys.platform == "emscripten":
            warnings.warn(
                "A live API key is running in a browser runtime. Mint a short-lived token on your server instead (client.tokens.create).",
                stacklevel=3,
            )

    @property
    def _plain(self) -> Any:
        """This client without `with_raw_response` (jobs must always parse their own calls)."""
        return self._origin or self

    @property
    def api_key(self) -> str:
        return self._api_key

    def __repr__(self) -> str:
        return f"{type(self).__name__}(base_url={self.base_url!r}, api_key={mask_key(self._api_key)!r})"

    # -- shared pieces -------------------------------------------------------------------------------------------
    _client: Any = None

    def _url(self, path: str) -> str:
        return path if path.startswith("http") else f"{self.base_url}/v1{path}"

    def _timeout_for(self, opts: RequestOptions) -> float | httpx.Timeout:
        if opts.timeout is not None:
            return opts.timeout
        if self.timeout is not None:
            return self.timeout
        return httpx.Timeout(C.GENERATION_TIMEOUT if opts.long else C.READ_TIMEOUT, connect=C.CONNECT_TIMEOUT)

    def _headers_for(self, opts: RequestOptions) -> dict[str, str]:
        h = _default_headers(self._api_key if opts.auth else None)
        h.update(self._default_headers)
        h.update(opts.headers)
        if opts.idempotency_key:
            h["Idempotency-Key"] = opts.idempotency_key
        if opts.json is not None:
            h["Content-Type"] = "application/json"
        return h

    def _may_retry(self, opts: RequestOptions) -> bool:
        if opts.retry is not None:
            return opts.retry
        return opts.method in ("GET", "HEAD", "PUT", "DELETE", "OPTIONS") or bool(opts.idempotency_key)

    def _build(self, opts: RequestOptions) -> httpx.Request:
        assert self._client is not None  # set by the sync/async subclass
        return self._client.build_request(
            opts.method,
            self._url(opts.path),
            headers=self._headers_for(opts),
            params={k: v for k, v in (opts.params or {}).items() if v is not None} or None,
            json=opts.json,
            content=opts.content,
            data=opts.data,
            files=opts.files,
            timeout=self._timeout_for(opts),
        )

    def _status_error(self, response: httpx.Response) -> APIStatusError:
        try:
            body: Any = response.json()
        except ValueError:
            body = None
        err = error_from_body(
            body,
            status=response.status_code,
            response=response,
            request_id=response.headers.get("x-request-id"),
            retry_after=parse_retry_after(response.headers),
        )
        if body is None:  # the edge's HTML 413 and other non-JSON answers
            err.message = {
                413: "The request body is too large for one request. Upload big files with client.uploads.create()."
            }.get(response.status_code, err.message)
        return err


class SyncAPIClient(BaseClient):
    def __init__(self, *, http_client: httpx.Client | None = None, **kw: Any) -> None:
        super().__init__(**kw)
        self._owns_client = http_client is None
        self._client = http_client or httpx.Client(
            timeout=httpx.Timeout(C.READ_TIMEOUT, connect=C.CONNECT_TIMEOUT), follow_redirects=False
        )

    def close(self) -> None:
        if self._owns_client:
            self._client.close()

    def __enter__(self) -> Any:
        return self

    def __exit__(self, *exc: object) -> None:
        self.close()

    def _send(self, opts: RequestOptions, *, stream: bool = False) -> httpx.Response:
        retries = self.max_retries if opts.max_retries is None else opts.max_retries
        attempt = 0
        while True:
            self._rewind(opts)
            request = self._build(opts)
            log.debug("falcore: %s %s", request.method, request.url)
            try:
                response = self._client.send(request, stream=stream)
            except httpx.TimeoutException as exc:
                if attempt < retries and self._may_retry(opts):
                    time.sleep(_retry_delay(attempt, None))
                    attempt += 1
                    continue
                raise APITimeoutError(request) from exc
            except httpx.TransportError as exc:
                if attempt < retries and self._may_retry(opts):
                    time.sleep(_retry_delay(attempt, None))
                    attempt += 1
                    continue
                raise APIConnectionError(_safe(exc), request=request) from exc
            log.debug("falcore: -> %s", response.status_code)
            if response.status_code < 400:
                return response
            if stream:
                response.read()
            retry, wait = decide_retry(response)
            if retry and attempt < retries and self._may_retry(opts):
                response.close()
                time.sleep(_retry_delay(attempt, wait))
                attempt += 1
                continue
            err = self._status_error(response)
            response.close()
            raise err

    @staticmethod
    def _rewind(opts: RequestOptions) -> None:
        for value in (opts.files or {}).values():
            handle = value[1] if isinstance(value, tuple) and len(value) > 1 else value
            if hasattr(handle, "seek"):
                handle.seek(0)

    def _call(self, opts: RequestOptions, parse: Callable[[httpx.Response], T]) -> Any:
        response = self._send(opts)
        return RawResponse(response, parse) if self._raw else parse(response)

    def _stream(self, opts: RequestOptions) -> Stream:
        opts.headers.setdefault("Accept", "text/event-stream")
        return Stream(self._send(opts, stream=True))


class AsyncAPIClient(BaseClient):
    def __init__(self, *, http_client: httpx.AsyncClient | None = None, **kw: Any) -> None:
        super().__init__(**kw)
        self._owns_client = http_client is None
        self._client = http_client or httpx.AsyncClient(
            timeout=httpx.Timeout(C.READ_TIMEOUT, connect=C.CONNECT_TIMEOUT), follow_redirects=False
        )

    async def close(self) -> None:
        if self._owns_client:
            await self._client.aclose()

    async def __aenter__(self) -> Any:
        return self

    async def __aexit__(self, *exc: object) -> None:
        await self.close()

    _rewind = staticmethod(SyncAPIClient._rewind)

    async def _send(self, opts: RequestOptions, *, stream: bool = False) -> httpx.Response:
        retries = self.max_retries if opts.max_retries is None else opts.max_retries
        attempt = 0
        while True:
            self._rewind(opts)
            request = self._build(opts)
            log.debug("falcore: %s %s", request.method, request.url)
            try:
                response = await self._client.send(request, stream=stream)
            except httpx.TimeoutException as exc:
                if attempt < retries and self._may_retry(opts):
                    await asyncio.sleep(_retry_delay(attempt, None))
                    attempt += 1
                    continue
                raise APITimeoutError(request) from exc
            except httpx.TransportError as exc:
                if attempt < retries and self._may_retry(opts):
                    await asyncio.sleep(_retry_delay(attempt, None))
                    attempt += 1
                    continue
                raise APIConnectionError(_safe(exc), request=request) from exc
            log.debug("falcore: -> %s", response.status_code)
            if response.status_code < 400:
                return response
            if stream:
                await response.aread()
            retry, wait = decide_retry(response)
            if retry and attempt < retries and self._may_retry(opts):
                await response.aclose()
                await asyncio.sleep(_retry_delay(attempt, wait))
                attempt += 1
                continue
            err = self._status_error(response)
            await response.aclose()
            raise err

    async def _call(self, opts: RequestOptions, parse: Callable[[httpx.Response], T]) -> Any:
        response = await self._send(opts)
        return RawResponse(response, parse) if self._raw else parse(response)

    async def _stream(self, opts: RequestOptions) -> AsyncStream:
        opts.headers.setdefault("Accept", "text/event-stream")
        return AsyncStream(await self._send(opts, stream=True))


def _safe(exc: Exception) -> str:
    """An error text that cannot contain the key (httpx messages never include headers, but be sure)."""
    return str(exc) or exc.__class__.__name__
