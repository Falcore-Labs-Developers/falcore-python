"""Asynchronous requests (`async_=True`): a `Job` follows one request by id. Following is free at the gateway but counts toward
the per-minute limit, so `wait()` long-polls (`Prefer: wait=25`) instead of polling tightly."""

from __future__ import annotations

import asyncio
import time
from collections.abc import AsyncIterator, Callable, Iterator
from typing import TYPE_CHECKING, Any

from . import _constants as C
from ._exceptions import (
    APIConnectionError,
    APIStatusError,
    JobCancelledError,
    JobFailedError,
    JobTimeoutError,
    error_from_body,
)
from ._models import Envelope, Frame

if TYPE_CHECKING:
    from ._client import AsyncFalcore, Falcore

DEFAULT_WAIT_TIMEOUT = 900.0
MAX_EVENT_RECONNECTS = 3


def request_state(env: Envelope) -> dict[str, Any]:
    data = env.data if isinstance(env.data, dict) else {}
    req = data.get("request")
    return req if isinstance(req, dict) else {}


def finished(env: Envelope, request_id: str) -> Envelope:
    """Turn a settled request into its answer or its error."""
    if env.status == "failed":
        err = env.error
        payload = (
            {"code": err.code, "message": err.message, "retryable": err.retryable, "details": err.details}
            if err
            else {"code": "INTERNAL", "message": "The request failed."}
        )
        exc = error_from_body(payload, status=None, request_id=request_id)
        if type(exc) is APIStatusError:
            exc = JobFailedError(
                exc.message,
                status=None,
                code=exc.code,
                retryable=exc.retryable,
                request_id=request_id,
                details=exc.details,
            )
        raise exc
    if env.status == "cancelled":
        raise JobCancelledError(request_id)
    data = env.data
    if isinstance(data, dict) and "request" in data and "result" in data:
        # `GET /v1/requests/{id}` wraps the answer as {request, result}; hand back the same shape the synchronous call has.
        env = env.model_copy(update={"data": data["result"] if data["result"] is not None else {}})
    return env


class Job:
    """A request running in the background. `wait()` returns the same `Envelope` a synchronous call would have."""

    def __init__(self, client: Falcore, accepted: Envelope) -> None:
        self._client = client._plain
        self.request_id = accepted.request_id
        self.session_id = accepted.session_id
        self.accepted = accepted
        self.latest = accepted

    def __repr__(self) -> str:
        return f"Job(request_id={self.request_id!r}, status={self.latest.status!r})"

    @property
    def status(self) -> str:
        return self.latest.status

    def get(self, *, wait: int | None = None) -> Envelope:
        self.latest = self._client.requests.get(self.request_id, wait=wait)
        return self.latest

    def wait(
        self, timeout: float | None = DEFAULT_WAIT_TIMEOUT, *, on_progress: Callable[[Envelope], None] | None = None
    ) -> Envelope:
        """Block until the request is `completed` or `needs_input` and return it. A `failed` request raises its own error
        (`QuotaExceededError`, `JobFailedError`, ...); a `cancelled` one raises `JobCancelledError`."""
        deadline = None if timeout is None else time.monotonic() + timeout
        env = self.latest
        while env.status in ("queued", "running"):
            left = None if deadline is None else deadline - time.monotonic()
            if left is not None and left <= 0:
                raise JobTimeoutError(self.request_id, float(timeout or 0))
            seconds = C.LONG_POLL_SECONDS if left is None else max(1, min(C.LONG_POLL_SECONDS, int(left)))
            env = self.get(wait=seconds)
            if on_progress is not None:
                on_progress(env)
        return finished(env, self.request_id)

    result = wait

    def cancel(self) -> Envelope:
        self.latest = self._client.requests.cancel(self.request_id)
        return self.latest

    def events(self, *, after: int | str | None = None) -> Iterator[Frame]:
        """The request's events from the start (or after `after`). A dropped connection is resumed from the last event seen:
        replaying events is free and never repeats the work."""
        cursor = after
        tries = 0
        while True:
            stream = self._client.requests.events(self.request_id, after=cursor)
            try:
                for frame in stream:
                    if frame.id is not None:
                        cursor = frame.id
                    yield frame
                return
            except APIConnectionError:
                tries += 1
                if tries > MAX_EVENT_RECONNECTS:
                    raise
                time.sleep(min(0.5 * tries, 2.0))
            finally:
                stream.close()


class AsyncJob:
    def __init__(self, client: AsyncFalcore, accepted: Envelope) -> None:
        self._client = client._plain
        self.request_id = accepted.request_id
        self.session_id = accepted.session_id
        self.accepted = accepted
        self.latest = accepted

    def __repr__(self) -> str:
        return f"AsyncJob(request_id={self.request_id!r}, status={self.latest.status!r})"

    @property
    def status(self) -> str:
        return self.latest.status

    async def get(self, *, wait: int | None = None) -> Envelope:
        self.latest = await self._client.requests.get(self.request_id, wait=wait)
        return self.latest

    async def wait(
        self, timeout: float | None = DEFAULT_WAIT_TIMEOUT, *, on_progress: Callable[[Envelope], None] | None = None
    ) -> Envelope:
        deadline = None if timeout is None else time.monotonic() + timeout
        env = self.latest
        while env.status in ("queued", "running"):
            left = None if deadline is None else deadline - time.monotonic()
            if left is not None and left <= 0:
                raise JobTimeoutError(self.request_id, float(timeout or 0))
            seconds = C.LONG_POLL_SECONDS if left is None else max(1, min(C.LONG_POLL_SECONDS, int(left)))
            env = await self.get(wait=seconds)
            if on_progress is not None:
                on_progress(env)
        return finished(env, self.request_id)

    result = wait

    async def cancel(self) -> Envelope:
        self.latest = await self._client.requests.cancel(self.request_id)
        return self.latest

    async def events(self, *, after: int | str | None = None) -> AsyncIterator[Frame]:
        cursor = after
        tries = 0
        while True:
            stream = await self._client.requests.events(self.request_id, after=cursor)
            try:
                async for frame in stream:
                    if frame.id is not None:
                        cursor = frame.id
                    yield frame
                return
            except APIConnectionError:
                tries += 1
                if tries > MAX_EVENT_RECONNECTS:
                    raise
                await asyncio.sleep(min(0.5 * tries, 2.0))
            finally:
                await stream.close()
