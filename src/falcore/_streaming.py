"""Server-sent events. The decoder works on bytes so a frame split across network chunks, CRLF line ends and `: keepalive`
comments all behave; `Stream` / `AsyncStream` turn the decoded events into typed `Frame`s."""

from __future__ import annotations

import json
from collections.abc import AsyncIterator, Iterator
from dataclasses import dataclass
from types import TracebackType
from typing import Any

import httpx

from ._exceptions import APIConnectionError, APIStatusError, error_from_body
from ._models import Envelope, File, Frame, Usage

TERMINAL = {"done", "error", "cancelled"}


@dataclass
class SSEEvent:
    event: str | None = None
    data: str = ""
    id: str | None = None
    retry: int | None = None


class SSEDecoder:
    """Incremental parser for the text/event-stream format (WHATWG). Feed bytes, get complete events."""

    def __init__(self) -> None:
        self._buf = b""
        self._event: str | None = None
        self._data: list[str] = []
        self._id: str | None = None
        self._retry: int | None = None
        self.last_event_id: str | None = None

    def feed(self, chunk: bytes) -> list[SSEEvent]:
        self._buf += chunk
        out: list[SSEEvent] = []
        while True:
            nl = _first_break(self._buf)
            if nl is None:
                break
            index, width = nl
            line, self._buf = self._buf[:index], self._buf[index + width :]
            ev = self._line(line.decode("utf-8", errors="replace"))
            if ev is not None:
                out.append(ev)
        return out

    def finish(self) -> list[SSEEvent]:
        """The connection ended: a final line without a newline still counts, a half-built event does not."""
        out: list[SSEEvent] = []
        if self._buf:
            ev = self._line(self._buf.decode("utf-8", errors="replace"))
            self._buf = b""
            if ev is not None:
                out.append(ev)
        return out

    def _line(self, line: str) -> SSEEvent | None:
        if line == "":
            if not self._data and self._event is None:
                self._id = None
                return None
            ev = SSEEvent(self._event, "\n".join(self._data), self._id, self._retry)
            if self._id is not None:
                self.last_event_id = self._id
            self._event, self._data, self._id, self._retry = None, [], None, None
            return ev
        if line.startswith(":"):
            return None
        name, _, value = line.partition(":")
        if value.startswith(" "):
            value = value[1:]
        if name == "event":
            self._event = value
        elif name == "data":
            self._data.append(value)
        elif name == "id":
            if "\x00" not in value:
                self._id = value
        elif name == "retry" and value.isdigit():
            self._retry = int(value)
        return None


def _first_break(buf: bytes) -> tuple[int, int] | None:
    """Position and width of the first line break (\\n, \\r\\n or a lone \\r that is not the last byte)."""
    n = buf.find(b"\n")
    r = buf.find(b"\r")
    if r != -1 and (n == -1 or r < n):
        if r + 1 < len(buf):
            return (r, 2) if buf[r + 1 : r + 2] == b"\n" else (r, 1)
        return None  # a trailing \r may be the first half of \r\n; wait for more
    if n != -1:
        return n, 1
    return None


def frame_from_event(ev: SSEEvent) -> Frame | None:
    """Turn a decoded event into a Frame. Events that are not JSON objects are ignored (forward compatible)."""
    if not ev.data:
        return None
    try:
        raw = json.loads(ev.data)
    except ValueError:
        return None
    if not isinstance(raw, dict):
        return None
    raw.setdefault("event", ev.event or "message")
    if ev.id is not None and raw.get("id") is None:
        raw["id"] = ev.id
    return Frame.model_validate(raw)


def final_from_frames(frames: list[Frame]) -> Envelope:
    """Rebuild the envelope a non-streaming call would have returned. Raises the stream's `error` frame as an exception."""
    if not frames:
        raise APIConnectionError("The stream ended without any event.")
    last = frames[-1]
    first = frames[0]
    for f in frames:
        if f.event == "error":
            raise error_from_body(f.data, status=None, request_id=f.request_id)
    plan: dict[str, Any] | None = None
    texts: list[str] = []
    for f in frames:
        if f.event == "plan" and isinstance(f.data, dict):
            plan = f.data
        elif f.event == "message" and f.text:
            texts.append(f.text)
    if last.event == "cancelled":
        return Envelope(
            success=False,
            request_id=last.request_id or "",
            session_id=last.session_id,
            status="cancelled",
            data=last.data,
        )
    if last.event != "done":
        raise APIConnectionError("The stream ended before it finished (no `done` event).")
    data = last.data if isinstance(last.data, dict) else {}
    summary = dict(data.get("summary") or {})
    status = summary.get("status") if summary.get("status") in ("needs_input", "completed") else "completed"
    out: dict[str, Any] = dict(summary)
    if plan is not None:
        out["plan"] = plan
    if "reply" not in out and texts:
        out["reply"] = "".join(texts)
    return Envelope(
        request_id=last.request_id or first.request_id or "",
        service=last.service,
        session_id=last.session_id,
        status=status,
        data=out,
        files=[File.model_validate(x) for x in data.get("files") or []],
        usage=Usage.model_validate(data.get("usage") or {}),
    )


class Stream:
    """Iterate `Frame`s; use as a context manager (or call `close()`) to stop early. Nothing reconnects by itself: a billed
    stream is never silently repeated. To resume, use `client.requests.events(request_id, after=...)` with the request id."""

    def __init__(self, response: httpx.Response) -> None:
        self.response = response
        self.request_id = response.headers.get("x-request-id")
        self._decoder = SSEDecoder()
        self._frames: list[Frame] = []
        self._iter = self._generate()
        self._done = False

    @property
    def last_event_id(self) -> str | None:
        return self._decoder.last_event_id

    def _generate(self) -> Iterator[Frame]:
        try:
            for chunk in self.response.iter_bytes():
                for ev in self._decoder.feed(chunk):
                    f = frame_from_event(ev)
                    if f is not None:
                        self._frames.append(f)
                        yield f
                        if f.event in TERMINAL:
                            return
            for ev in self._decoder.finish():
                f = frame_from_event(ev)
                if f is not None:
                    self._frames.append(f)
                    yield f
        except httpx.TimeoutException as exc:
            from ._exceptions import APITimeoutError

            raise APITimeoutError(self.response.request) from exc
        except httpx.TransportError as exc:
            raise APIConnectionError(str(exc) or "Connection error.", request=self.response.request) from exc
        finally:
            self.close()

    def __iter__(self) -> Iterator[Frame]:
        return self

    def __next__(self) -> Frame:
        return next(self._iter)

    def __enter__(self) -> Stream:
        return self

    def __exit__(self, et: type[BaseException] | None, ev: BaseException | None, tb: TracebackType | None) -> None:
        self.close()

    def close(self) -> None:
        self.response.close()

    def text(self) -> Iterator[str]:
        """Only the assistant's reply text, piece by piece."""
        for f in self:
            if f.event == "message" and f.text:
                yield f.text

    def get_final(self) -> Envelope:
        """Read to the end (if not already) and return the final answer. Raises the stream's error, if it had one."""
        for _ in self:
            pass
        return final_from_frames(self._frames)


class AsyncStream:
    def __init__(self, response: httpx.Response) -> None:
        self.response = response
        self.request_id = response.headers.get("x-request-id")
        self._decoder = SSEDecoder()
        self._frames: list[Frame] = []
        self._iter = self._generate()

    @property
    def last_event_id(self) -> str | None:
        return self._decoder.last_event_id

    async def _generate(self) -> AsyncIterator[Frame]:
        try:
            async for chunk in self.response.aiter_bytes():
                for ev in self._decoder.feed(chunk):
                    f = frame_from_event(ev)
                    if f is not None:
                        self._frames.append(f)
                        yield f
                        if f.event in TERMINAL:
                            return
            for ev in self._decoder.finish():
                f = frame_from_event(ev)
                if f is not None:
                    self._frames.append(f)
                    yield f
        except httpx.TimeoutException as exc:
            from ._exceptions import APITimeoutError

            raise APITimeoutError(self.response.request) from exc
        except httpx.TransportError as exc:
            raise APIConnectionError(str(exc) or "Connection error.", request=self.response.request) from exc
        finally:
            await self.close()

    def __aiter__(self) -> AsyncIterator[Frame]:
        return self

    async def __anext__(self) -> Frame:
        return await self._iter.__anext__()

    async def __aenter__(self) -> AsyncStream:
        return self

    async def __aexit__(
        self, et: type[BaseException] | None, ev: BaseException | None, tb: TracebackType | None
    ) -> None:
        await self.close()

    async def close(self) -> None:
        await self.response.aclose()

    async def text(self) -> AsyncIterator[str]:
        async for f in self:
            if f.event == "message" and f.text:
                yield f.text

    async def get_final(self) -> Envelope:
        async for _ in self:
            pass
        return final_from_frames(self._frames)


__all__ = ["APIStatusError", "AsyncStream", "SSEDecoder", "SSEEvent", "Stream", "final_from_frames", "frame_from_event"]
