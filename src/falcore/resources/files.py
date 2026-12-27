"""files (links and downloads) and uploads (one request, or resumable parts above ~90 MB)."""

from __future__ import annotations

import asyncio
import hashlib
import os
from collections.abc import Mapping
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import TYPE_CHECKING, Any, BinaryIO

import httpx

from .. import _constants as C
from .._base_client import RequestOptions
from .._exceptions import APIConnectionError
from .._models import DownloadLink, Envelope, UploadPlan
from ._shared import ProgressCallback, ProgressReader, Source, compact, data_of, parse_envelope, plain

if TYPE_CHECKING:
    from .._client import AsyncFalcore, Falcore

Timeout = float | httpx.Timeout | None
FileInput = str | os.PathLike[str] | bytes | BinaryIO


def _link(env: Envelope) -> DownloadLink:
    return DownloadLink.model_validate(data_of(env))


def _download_body(
    session_id: str,
    file_id: str,
    expires_in: int | None,
    format: str | None,
    disposition: str | None,
    expiry_date: str | None = None,
) -> dict[str, Any]:
    return compact(
        {
            "session_id": session_id,
            "file_id": file_id,
            "expires_in": expires_in,
            "expiry_date": expiry_date,
            "format": format,
            "disposition": disposition,
        }
    )


def _link_opts(url: str, timeout: Timeout) -> RequestOptions:
    # The link's token is the credential: no key is sent with it.
    return RequestOptions("GET", url, auth=False, long=True, timeout=timeout, headers={"Accept": "*/*"})


def _target(dest: str | os.PathLike[str] | None, file_id: str, fmt: str | None) -> Path | None:
    if dest is None:
        return None
    p = Path(dest)
    return p / f"{file_id}.{fmt or 'bin'}" if p.is_dir() else p


class Files:
    def __init__(self, client: Falcore) -> None:
        self._c = client

    def url(
        self,
        session_id: str,
        file_id: str,
        *,
        expires_in: int | None = None,
        format: str | None = None,
        disposition: str | None = None,
        expiry_date: str | None = None,
        timeout: Timeout = None,
    ) -> DownloadLink:
        """A signed link (`https://api.falcorelabs.com/v1/files/<token>`) for a file. The link needs no key; treat it as a secret until it expires."""
        env: Envelope = self._c._call(
            plain(
                "POST",
                "/download",
                json=_download_body(session_id, file_id, expires_in, format, disposition, expiry_date),
                timeout=timeout,
                retry=True,
            ),
            parse_envelope,
        )
        return _link(env)

    def download(
        self,
        session_id: str,
        file_id: str,
        dest: str | os.PathLike[str] | None = None,
        *,
        expires_in: int | None = None,
        format: str | None = None,
        on_progress: ProgressCallback | None = None,
        timeout: Timeout = None,
    ) -> Path | bytes:
        """Download a file. With `dest` (a file path or a directory) it is written there atomically and the `Path` returned; without,
        the bytes are returned. `on_progress(done, total)` is called as data arrives (`total` is 0 when unknown)."""
        link = self.url(session_id, file_id, expires_in=expires_in, format=format)
        return self.download_url(link.url, _target(dest, file_id, format), on_progress=on_progress, timeout=timeout)

    def download_url(
        self,
        url: str,
        dest: str | os.PathLike[str] | None = None,
        *,
        on_progress: ProgressCallback | None = None,
        timeout: Timeout = None,
    ) -> Path | bytes:
        response = self._c._send(_link_opts(url, timeout), stream=True)
        try:
            total = int(response.headers.get("content-length") or 0)
            done = 0
            target = Path(dest) if dest is not None else None
            chunks: list[bytes] = []
            tmp = target.with_name(target.name + ".part") if target else None
            handle = tmp.open("wb") if tmp else None
            try:
                for chunk in response.iter_bytes(64 * 1024):
                    done += len(chunk)
                    (handle.write(chunk) if handle else chunks.append(chunk))
                    if on_progress:
                        on_progress(done, total)
            except httpx.TransportError as exc:
                raise APIConnectionError(
                    str(exc) or "Connection error while downloading.", request=response.request
                ) from exc
            finally:
                if handle:
                    handle.close()
            if tmp and target:
                os.replace(tmp, target)
                return target
            return b"".join(chunks)
        except BaseException:
            if dest is not None:
                Path(str(dest) + ".part").unlink(missing_ok=True)
            raise
        finally:
            response.close()


class AsyncFiles:
    def __init__(self, client: AsyncFalcore) -> None:
        self._c = client

    async def url(
        self,
        session_id: str,
        file_id: str,
        *,
        expires_in: int | None = None,
        format: str | None = None,
        disposition: str | None = None,
        expiry_date: str | None = None,
        timeout: Timeout = None,
    ) -> DownloadLink:
        env: Envelope = await self._c._call(
            plain(
                "POST",
                "/download",
                json=_download_body(session_id, file_id, expires_in, format, disposition, expiry_date),
                timeout=timeout,
                retry=True,
            ),
            parse_envelope,
        )
        return _link(env)

    async def download(
        self,
        session_id: str,
        file_id: str,
        dest: str | os.PathLike[str] | None = None,
        *,
        expires_in: int | None = None,
        format: str | None = None,
        on_progress: ProgressCallback | None = None,
        timeout: Timeout = None,
    ) -> Path | bytes:
        link = await self.url(session_id, file_id, expires_in=expires_in, format=format)
        return await self.download_url(
            link.url, _target(dest, file_id, format), on_progress=on_progress, timeout=timeout
        )

    async def download_url(
        self,
        url: str,
        dest: str | os.PathLike[str] | None = None,
        *,
        on_progress: ProgressCallback | None = None,
        timeout: Timeout = None,
    ) -> Path | bytes:
        response = await self._c._send(_link_opts(url, timeout), stream=True)
        try:
            total = int(response.headers.get("content-length") or 0)
            done = 0
            target = Path(dest) if dest is not None else None
            chunks: list[bytes] = []
            tmp = target.with_name(target.name + ".part") if target else None
            handle = tmp.open("wb") if tmp else None
            try:
                async for chunk in response.aiter_bytes(64 * 1024):
                    done += len(chunk)
                    (handle.write(chunk) if handle else chunks.append(chunk))
                    if on_progress:
                        on_progress(done, total)
            except httpx.TransportError as exc:
                raise APIConnectionError(
                    str(exc) or "Connection error while downloading.", request=response.request
                ) from exc
            finally:
                if handle:
                    handle.close()
            if tmp and target:
                os.replace(tmp, target)
                return target
            return b"".join(chunks)
        except BaseException:
            if dest is not None:
                Path(str(dest) + ".part").unlink(missing_ok=True)
            raise
        finally:
            await response.aclose()


# ----------------------------------------------------------------------------------------------------- uploads
def _plan(env: Envelope) -> UploadPlan:
    return UploadPlan.model_validate(data_of(env))


def _create_body(session_id: str, src: Source, content_type: str, auto_delete_days: int | None) -> dict[str, Any]:
    return compact(
        {
            "session_id": session_id,
            "filename": src.filename,
            "size_bytes": src.size,
            "content_type": content_type,
            "auto_delete_days": auto_delete_days,
        }
    )


def _part_opts(upload_id: str, n: int, data: bytes, timeout: Timeout) -> RequestOptions:
    return RequestOptions(
        "PUT",
        f"/uploads/{upload_id}/parts/{n}",
        content=data,
        long=True,
        timeout=timeout,
        headers={"Content-Type": "application/octet-stream", "X-Content-SHA256": hashlib.sha256(data).hexdigest()},
    )


class Uploads:
    def __init__(self, client: Falcore) -> None:
        self._c = client

    def create(
        self,
        session_id: str,
        file: FileInput,
        *,
        filename: str | None = None,
        content_type: str = "video/mp4",
        auto_delete_days: int | None = None,
        on_progress: ProgressCallback | None = None,
        multipart: bool | None = None,
        concurrency: int = 3,
        timeout: Timeout = None,
    ) -> Envelope:
        """Upload a video (MP4) to a session and return the answer (`data.video_id`, `data.file_id`). A file over ~90 MB goes up in
        16 MiB parts, `concurrency` at a time, each checked by SHA-256; `multipart=True/False` forces either way. If a multipart upload
        is interrupted, `uploads.resume(upload_id, file)` sends only what is missing."""
        src = Source(file, filename)
        use_parts = multipart if multipart is not None else src.size > C.SINGLE_UPLOAD_LIMIT
        if not use_parts:
            return self._single(session_id, src, auto_delete_days, on_progress, timeout)
        env: Envelope = self._c._call(
            plain(
                "POST",
                "/uploads",
                json=_create_body(session_id, src, content_type, auto_delete_days),
                timeout=timeout,
                retry=True,
            ),
            parse_envelope,
        )
        return self.resume(
            _plan(env).upload_id,
            file,
            filename=filename,
            on_progress=on_progress,
            concurrency=concurrency,
            timeout=timeout,
        )

    def _single(
        self,
        session_id: str,
        src: Source,
        auto_delete_days: int | None,
        on_progress: ProgressCallback | None,
        timeout: Timeout,
    ) -> Envelope:
        handle = src.open()
        try:
            reader: Any = ProgressReader(handle, src.size, on_progress) if on_progress else handle
            data = compact({"session_id": session_id, "auto_delete_days": auto_delete_days})
            opts = RequestOptions(
                "POST",
                "/upload",
                data=data,
                files={"file": (src.filename, reader, "video/mp4")},
                long=True,
                timeout=timeout,
                retry=True,
            )
            return self._c._call(opts, parse_envelope)
        finally:
            if src.data is not None or src.path is not None:
                handle.close()

    def get(self, upload_id: str, *, timeout: Timeout = None) -> UploadPlan:
        env: Envelope = self._c._call(plain("GET", f"/uploads/{upload_id}", timeout=timeout), parse_envelope)
        return _plan(env)

    def resume(
        self,
        upload_id: str,
        file: FileInput,
        *,
        filename: str | None = None,
        on_progress: ProgressCallback | None = None,
        concurrency: int = 3,
        timeout: Timeout = None,
    ) -> Envelope:
        """Send the parts the server does not have yet, then complete the upload. Safe to call again after any failure."""
        src = Source(file, filename)
        plan = self.get(upload_id, timeout=timeout)
        sent = src.size - sum(
            min(plan.part_size_bytes, src.size - (n - 1) * plan.part_size_bytes) for n in plan.parts_missing
        )
        progress = {"done": max(0, sent)}

        def send(n: int) -> None:
            chunk = src.read_part(n, plan.part_size_bytes)
            self._c._call(_part_opts(upload_id, n, chunk, timeout), parse_envelope)
            progress["done"] += len(chunk)
            if on_progress:
                on_progress(progress["done"], src.size)

        if plan.parts_missing:
            with ThreadPoolExecutor(max_workers=max(1, concurrency)) as pool:
                for fut in [pool.submit(send, n) for n in plan.parts_missing]:
                    fut.result()
        return self.complete(upload_id, timeout=timeout)

    def complete(self, upload_id: str, *, timeout: Timeout = None) -> Envelope:
        return self._c._call(
            plain("POST", f"/uploads/{upload_id}/complete", timeout=timeout, retry=True, long=True), parse_envelope
        )

    def abort(self, upload_id: str, *, timeout: Timeout = None) -> Envelope:
        return self._c._call(plain("DELETE", f"/uploads/{upload_id}", timeout=timeout), parse_envelope)


class AsyncUploads:
    def __init__(self, client: AsyncFalcore) -> None:
        self._c = client

    async def create(
        self,
        session_id: str,
        file: FileInput,
        *,
        filename: str | None = None,
        content_type: str = "video/mp4",
        auto_delete_days: int | None = None,
        on_progress: ProgressCallback | None = None,
        multipart: bool | None = None,
        concurrency: int = 3,
        timeout: Timeout = None,
    ) -> Envelope:
        src = Source(file, filename)
        use_parts = multipart if multipart is not None else src.size > C.SINGLE_UPLOAD_LIMIT
        if not use_parts:
            return await self._single(session_id, src, auto_delete_days, on_progress, timeout)
        env: Envelope = await self._c._call(
            plain(
                "POST",
                "/uploads",
                json=_create_body(session_id, src, content_type, auto_delete_days),
                timeout=timeout,
                retry=True,
            ),
            parse_envelope,
        )
        return await self.resume(
            _plan(env).upload_id,
            file,
            filename=filename,
            on_progress=on_progress,
            concurrency=concurrency,
            timeout=timeout,
        )

    async def _single(
        self,
        session_id: str,
        src: Source,
        auto_delete_days: int | None,
        on_progress: ProgressCallback | None,
        timeout: Timeout,
    ) -> Envelope:
        # httpx's async client needs the body as bytes or an async stream; a single upload is capped near 90 MB, so read it once.
        content = src.data if src.data is not None else await asyncio.to_thread(lambda: _read_all(src))
        data = compact({"session_id": session_id, "auto_delete_days": auto_delete_days})
        opts = RequestOptions(
            "POST",
            "/upload",
            data=data,
            files={"file": (src.filename, content, "video/mp4")},
            long=True,
            timeout=timeout,
            retry=True,
        )
        env: Envelope = await self._c._call(opts, parse_envelope)
        if on_progress:
            on_progress(src.size, src.size)
        return env

    async def get(self, upload_id: str, *, timeout: Timeout = None) -> UploadPlan:
        env: Envelope = await self._c._call(plain("GET", f"/uploads/{upload_id}", timeout=timeout), parse_envelope)
        return _plan(env)

    async def resume(
        self,
        upload_id: str,
        file: FileInput,
        *,
        filename: str | None = None,
        on_progress: ProgressCallback | None = None,
        concurrency: int = 3,
        timeout: Timeout = None,
    ) -> Envelope:
        src = Source(file, filename)
        plan = await self.get(upload_id, timeout=timeout)
        sent = src.size - sum(
            min(plan.part_size_bytes, src.size - (n - 1) * plan.part_size_bytes) for n in plan.parts_missing
        )
        progress = {"done": max(0, sent)}
        gate = asyncio.Semaphore(max(1, concurrency))

        async def send(n: int) -> None:
            async with gate:
                chunk = await asyncio.to_thread(src.read_part, n, plan.part_size_bytes)
                await self._c._call(_part_opts(upload_id, n, chunk, timeout), parse_envelope)
                progress["done"] += len(chunk)
                if on_progress:
                    on_progress(progress["done"], src.size)

        if plan.parts_missing:
            await asyncio.gather(*(send(n) for n in plan.parts_missing))
        return await self.complete(upload_id, timeout=timeout)

    async def complete(self, upload_id: str, *, timeout: Timeout = None) -> Envelope:
        return await self._c._call(
            plain("POST", f"/uploads/{upload_id}/complete", timeout=timeout, retry=True, long=True), parse_envelope
        )

    async def abort(self, upload_id: str, *, timeout: Timeout = None) -> Envelope:
        return await self._c._call(plain("DELETE", f"/uploads/{upload_id}", timeout=timeout), parse_envelope)


def _read_all(src: Source) -> bytes:
    handle = src.open()
    try:
        return handle.read()
    finally:
        if src.path is not None:
            handle.close()


__all__ = ["AsyncFiles", "AsyncUploads", "Files", "Mapping", "Uploads"]
