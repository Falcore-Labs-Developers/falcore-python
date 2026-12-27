"""WebSocket chat (`pip install falcore[ws]`). One socket carries many requests; every message from the server is a stream frame with
`seq`. Browsers never hold the key: the ticket comes from a server-side `client.realtime` call or a token."""

from __future__ import annotations

import asyncio
import json
import uuid
from collections.abc import AsyncIterator, Iterator
from types import TracebackType
from typing import TYPE_CHECKING, Any

from .._exceptions import APIConnectionError, FalcoreError
from .._models import Frame

if TYPE_CHECKING:
    from .._client import AsyncFalcore, Falcore


def _need_ws() -> Any:
    try:
        import websockets
    except ImportError:
        raise FalcoreError("WebSocket support needs the extra: pip install 'falcore[ws]'.") from None
    return websockets


def _url(base_url: str, session_id: str, ticket: str) -> str:
    host = base_url.replace("https://", "wss://", 1).replace("http://", "ws://", 1)
    return f"{host}/v1/ws/chat/{session_id}?ticket={ticket}"


def _frame(raw: str | bytes) -> Frame:
    data = json.loads(raw)
    return Frame.model_validate(data if isinstance(data, dict) else {"event": "message", "data": data})


class Connection:
    """A synchronous socket. `send_chat()` returns the message id; read frames with `for frame in conn.frames():`."""

    def __init__(self, ws: Any) -> None:
        self._ws = ws
        self.last_seq = 0

    def _send(self, payload: dict[str, Any]) -> str:
        payload.setdefault("id", uuid.uuid4().hex[:12])
        self._ws.send(json.dumps(payload))
        return str(payload["id"])

    def send_chat(self, message: str, **body: Any) -> str:
        return self._send({"type": "chat", "body": {"input": {"prompt": message, **body.pop("input", {})}, **body}})

    def resume(self, request_id: str, after: int | None = None) -> str:
        return self._send(
            {"type": "resume", "request_id": request_id, "after": self.last_seq if after is None else after}
        )

    def cancel(self, request_id: str) -> str:
        return self._send({"type": "cancel", "request_id": request_id})

    def ping(self) -> str:
        return self._send({"type": "ping"})

    def recv(self, timeout: float | None = None) -> Frame:
        try:
            frame = _frame(self._ws.recv(timeout=timeout))
        except TimeoutError:
            raise
        except Exception as exc:
            raise APIConnectionError(f"WebSocket closed: {exc}") from exc
        if frame.seq is not None:
            self.last_seq = frame.seq
        return frame

    def frames(self) -> Iterator[Frame]:
        while True:
            try:
                yield self.recv()
            except APIConnectionError:
                return

    def close(self) -> None:
        self._ws.__exit__(None, None, None)

    def __enter__(self) -> Connection:
        return self

    def __exit__(self, et: type[BaseException] | None, ev: BaseException | None, tb: TracebackType | None) -> None:
        self.close()


class AsyncConnection:
    def __init__(self, ws: Any) -> None:
        self._ws = ws
        self.last_seq = 0

    async def _send(self, payload: dict[str, Any]) -> str:
        payload.setdefault("id", uuid.uuid4().hex[:12])
        await self._ws.send(json.dumps(payload))
        return str(payload["id"])

    async def send_chat(self, message: str, **body: Any) -> str:
        return await self._send(
            {"type": "chat", "body": {"input": {"prompt": message, **body.pop("input", {})}, **body}}
        )

    async def resume(self, request_id: str, after: int | None = None) -> str:
        return await self._send(
            {"type": "resume", "request_id": request_id, "after": self.last_seq if after is None else after}
        )

    async def cancel(self, request_id: str) -> str:
        return await self._send({"type": "cancel", "request_id": request_id})

    async def ping(self) -> str:
        return await self._send({"type": "ping"})

    async def recv(self, timeout: float | None = None) -> Frame:
        try:
            raw = await asyncio.wait_for(self._ws.recv(), timeout)
        except (TimeoutError, asyncio.TimeoutError):
            raise
        except Exception as exc:
            raise APIConnectionError(f"WebSocket closed: {exc}") from exc
        frame = _frame(raw)
        if frame.seq is not None:
            self.last_seq = frame.seq
        return frame

    async def frames(self) -> AsyncIterator[Frame]:
        while True:
            try:
                yield await self.recv()
            except APIConnectionError:
                return

    async def close(self) -> None:
        await self._ws.close()

    async def __aenter__(self) -> AsyncConnection:
        return self

    async def __aexit__(
        self, et: type[BaseException] | None, ev: BaseException | None, tb: TracebackType | None
    ) -> None:
        await self.close()


class Realtime:
    def __init__(self, client: Falcore) -> None:
        self._c = client

    def connect(self, session_id: str, *, open_timeout: float = 30.0) -> Connection:
        """Get a one-use ticket and open the socket. The first frame is `connected`."""
        from ..resources._shared import data_of, parse_envelope, plain

        websockets = _need_ws()
        from websockets.sync.client import connect

        env = self._c._call(plain("POST", "/ws/ticket", json={}), parse_envelope)
        ticket = str(data_of(env)["ticket"])
        del websockets
        ws = connect(_url(self._c.base_url, session_id, ticket), open_timeout=open_timeout)
        ws.__enter__()  # newer websockets releases warn when a sync connection is not entered as a context manager
        return Connection(ws)


class AsyncRealtime:
    def __init__(self, client: AsyncFalcore) -> None:
        self._c = client

    async def connect(self, session_id: str, *, open_timeout: float = 30.0) -> AsyncConnection:
        from ..resources._shared import data_of, parse_envelope, plain

        websockets = _need_ws()
        env = await self._c._call(plain("POST", "/ws/ticket", json={}), parse_envelope)
        ticket = str(data_of(env)["ticket"])
        return AsyncConnection(
            await websockets.connect(_url(self._c.base_url, session_id, ticket), open_timeout=open_timeout)
        )
