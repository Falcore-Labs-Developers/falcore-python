from __future__ import annotations

import io
import os
from collections.abc import Callable, Mapping
from pathlib import Path
from typing import Any, BinaryIO

import httpx

from .._base_client import RequestOptions, new_idempotency_key
from .._exceptions import APIConnectionError
from .._models import Envelope

ProgressCallback = Callable[[int, int], None]  # (bytes_done, bytes_total)


def parse_envelope(response: httpx.Response) -> Envelope:
    try:
        body = response.json()
    except ValueError as exc:
        raise APIConnectionError(
            f"The server answered {response.status_code} with a body that is not JSON.", request=response.request
        ) from exc
    if not isinstance(body, dict):
        raise APIConnectionError("The server answered with an unexpected body.", request=response.request)
    body.setdefault("request_id", response.headers.get("x-request-id") or "")
    env = Envelope.model_validate(body)
    for f in env.files:  # a file always knows its session, so it can be downloaded without bookkeeping
        if f.session_id is None:
            f.session_id = env.session_id
    return env


def data_of(env: Envelope) -> dict[str, Any]:
    return env.data if isinstance(env.data, dict) else {}


def compact(d: Mapping[str, Any]) -> dict[str, Any]:
    """Drop None values (the API treats a missing field as 'use the default')."""
    return {k: v for k, v in d.items() if v is not None}


def job_options(
    *, stream: bool | None, async_: bool, webhook_url: str | None, webhook_secret: str | None, **extra: Any
) -> dict[str, Any]:
    opts = compact({**extra, "webhook_url": webhook_url, "webhook_secret": webhook_secret})
    opts["stream"] = bool(stream)
    if async_:
        opts["async"] = True
    return opts


def generation(
    path: str,
    body: dict[str, Any],
    *,
    idempotency_key: str | None,
    timeout: float | httpx.Timeout | None,
    extra_headers: Mapping[str, str] | None,
    long: bool = True,
) -> RequestOptions:
    return RequestOptions(
        "POST",
        path,
        json=body,
        long=long,
        timeout=timeout,
        headers=dict(extra_headers or {}),
        idempotency_key=idempotency_key or new_idempotency_key(),
    )


def plain(
    method: str,
    path: str,
    *,
    json: Any = None,
    params: dict[str, Any] | None = None,
    timeout: float | httpx.Timeout | None = None,
    extra_headers: Mapping[str, str] | None = None,
    retry: bool | None = None,
    long: bool = False,
) -> RequestOptions:
    return RequestOptions(
        method,
        path,
        json=json,
        params=params,
        timeout=timeout,
        headers=dict(extra_headers or {}),
        retry=retry,
        long=long,
    )


class ProgressReader(io.RawIOBase):
    """A file wrapper that reports bytes read; httpx streams it into the multipart body."""

    def __init__(self, handle: BinaryIO, total: int, callback: ProgressCallback | None) -> None:
        self._h, self._total, self._cb, self._done = handle, total, callback, 0

    def readable(self) -> bool:
        return True

    def read(self, size: int = -1) -> bytes:
        chunk = self._h.read(size)
        self._done += len(chunk)
        if self._cb and chunk:
            self._cb(self._done, self._total)
        return chunk

    def readinto(self, b: Any) -> int:
        data = self.read(len(b))
        b[: len(data)] = data
        return len(data)

    def seek(self, offset: int, whence: int = 0) -> int:
        pos = self._h.seek(offset, whence)
        if (offset, whence) == (0, 0):
            self._done = 0
        return pos

    def tell(self) -> int:
        return self._h.tell()

    def seekable(self) -> bool:
        return True


class Source:
    """A file to upload: a path, bytes or an open binary file, normalised."""

    def __init__(self, file: str | os.PathLike[str] | bytes | BinaryIO, filename: str | None) -> None:
        self.path: Path | None = None
        self.data: bytes | None = None
        self.handle: BinaryIO | None = None
        if isinstance(file, (bytes, bytearray)):
            self.data = bytes(file)
            self.size = len(self.data)
            self.filename = filename or "video.mp4"
        elif isinstance(file, (str, os.PathLike)):
            self.path = Path(file)
            self.size = self.path.stat().st_size
            self.filename = filename or self.path.name
        else:
            self.handle = file
            pos = file.tell()
            self.size = file.seek(0, 2) - pos
            file.seek(pos)
            self.filename = filename or os.path.basename(getattr(file, "name", "") or "") or "video.mp4"

    def read_part(self, index: int, size: int) -> bytes:
        """Part `index` (1-based) of `size` bytes, read fresh each time so a retry can re-send it."""
        start = (index - 1) * size
        if self.data is not None:
            return self.data[start : start + size]
        if self.path is not None:
            with self.path.open("rb") as fh:
                fh.seek(start)
                return fh.read(size)
        assert self.handle is not None
        self.handle.seek(start)
        return self.handle.read(size)

    def open(self) -> BinaryIO:
        if self.data is not None:
            return io.BytesIO(self.data)
        if self.path is not None:
            return self.path.open("rb")
        assert self.handle is not None
        self.handle.seek(0)
        return self.handle
