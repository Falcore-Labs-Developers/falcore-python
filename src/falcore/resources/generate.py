"""chat, wave, composer and assets.regenerate: the routes that generate. Each takes the same job options:
`stream=True` (server-sent events), `async_=True` (returns a `Job`), `webhook_url` + `webhook_secret` (with `async_`),
`idempotency_key` (generated for you and reused across retries), `timeout`, `extra_headers`."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import TYPE_CHECKING, Any, Literal, overload

import httpx

from .._exceptions import InvalidRequestError
from .._jobs import AsyncJob, Job
from .._models import Envelope
from .._streaming import AsyncStream, Stream
from ._shared import compact, generation, job_options, parse_envelope

if TYPE_CHECKING:
    from .._client import AsyncFalcore, Falcore

Timeout = float | httpx.Timeout | None
Headers = Mapping[str, str] | None


def _check(stream: bool, async_: bool, webhook_url: str | None) -> None:
    if stream and async_:
        raise InvalidRequestError(
            "stream=True and async_=True cannot be combined. Follow a background request with job.events().",
            status=422,
            code="INVALID_REQUEST",
        )
    if webhook_url and not async_:
        raise InvalidRequestError("webhook_url needs async_=True.", status=422, code="INVALID_REQUEST")


def _chat_body(
    session_id: str,
    message: str | None,
    video_id: str | None,
    plan_markdown: str | None,
    client_id: str | None,
    client_tool_result: Mapping[str, Any] | None,
    client_tool_results: Sequence[Mapping[str, Any]] | None,
    editor_context: Mapping[str, Any] | None,
    metadata: Mapping[str, Any] | None,
    options: dict[str, Any],
) -> dict[str, Any]:
    return compact(
        {
            "session_id": session_id,
            "input": compact({"prompt": message, "video_id": video_id}),
            "plan_markdown": plan_markdown,
            "client_id": client_id,
            "client_tool_result": dict(client_tool_result) if client_tool_result else None,
            "client_tool_results": [dict(r) for r in client_tool_results] if client_tool_results else None,
            "editor_context": dict(editor_context) if editor_context else None,
            "metadata": dict(metadata) if metadata else None,
            "options": options,
        }
    )


def _wave_body(
    session_id: str,
    prompt: str | None,
    prompts: list[str] | None,
    model: str,
    duration: float | None,
    steps: int | None,
    guidance_scale: float | None,
    options: dict[str, Any],
    metadata: Mapping[str, Any] | None,
) -> dict[str, Any]:
    options = {**options, **compact({"duration": duration, "steps": steps, "guidance_scale": guidance_scale})}
    return compact(
        {
            "session_id": session_id,
            "model": model,
            "input": compact({"prompt": prompt, "prompts": prompts}),
            "options": options,
            "metadata": dict(metadata) if metadata else None,
        }
    )


def _composer_body(
    session_id: str,
    prompt: str,
    model: str,
    effort: str | None,
    duration: float | None,
    options: dict[str, Any],
    metadata: Mapping[str, Any] | None,
) -> dict[str, Any]:
    options = {**options, **compact({"effort": effort, "duration": duration})}
    return compact(
        {
            "session_id": session_id,
            "model": model,
            "input": {"prompt": prompt},
            "options": options,
            "metadata": dict(metadata) if metadata else None,
        }
    )


class _Sync:
    def __init__(self, client: Falcore) -> None:
        self._c = client

    def _job_or_envelope(self, response: httpx.Response) -> Envelope | Job:
        env = parse_envelope(response)
        return Job(self._c, env) if response.status_code == 202 else env

    def _run(
        self,
        path: str,
        body: dict[str, Any],
        *,
        stream: bool,
        async_: bool,
        idempotency_key: str | None,
        timeout: Timeout,
        extra_headers: Headers,
    ) -> Any:
        opts = generation(path, body, idempotency_key=idempotency_key, timeout=timeout, extra_headers=extra_headers)
        if stream:
            return self._c._stream(opts)
        return self._c._call(opts, self._job_or_envelope if async_ else parse_envelope)


class _Async:
    def __init__(self, client: AsyncFalcore) -> None:
        self._c = client

    def _job_or_envelope(self, response: httpx.Response) -> Envelope | AsyncJob:
        env = parse_envelope(response)
        return AsyncJob(self._c, env) if response.status_code == 202 else env

    async def _run(
        self,
        path: str,
        body: dict[str, Any],
        *,
        stream: bool,
        async_: bool,
        idempotency_key: str | None,
        timeout: Timeout,
        extra_headers: Headers,
    ) -> Any:
        opts = generation(path, body, idempotency_key=idempotency_key, timeout=timeout, extra_headers=extra_headers)
        if stream:
            return await self._c._stream(opts)
        return await self._c._call(opts, self._job_or_envelope if async_ else parse_envelope)


# --------------------------------------------------------------------------------------------------------- chat
class Chat(_Sync):
    """The agent. One `session_id` is one conversation; with `video_id` it starts the video sound-design flow."""

    @overload
    def create(
        self,
        session_id: str,
        message: str | None = ...,
        *,
        stream: Literal[True],
        video_id: str | None = ...,
        plan_markdown: str | None = ...,
        client_id: str | None = ...,
        client_tool_result: Mapping[str, Any] | None = ...,
        client_tool_results: Sequence[Mapping[str, Any]] | None = ...,
        editor_context: Mapping[str, Any] | None = ...,
        metadata: Mapping[str, Any] | None = ...,
        idempotency_key: str | None = ...,
        timeout: Timeout = ...,
        extra_headers: Headers = ...,
    ) -> Stream: ...
    @overload
    def create(
        self,
        session_id: str,
        message: str | None = ...,
        *,
        async_: Literal[True],
        video_id: str | None = ...,
        plan_markdown: str | None = ...,
        client_id: str | None = ...,
        client_tool_result: Mapping[str, Any] | None = ...,
        client_tool_results: Sequence[Mapping[str, Any]] | None = ...,
        editor_context: Mapping[str, Any] | None = ...,
        metadata: Mapping[str, Any] | None = ...,
        webhook_url: str | None = ...,
        webhook_secret: str | None = ...,
        idempotency_key: str | None = ...,
        timeout: Timeout = ...,
        extra_headers: Headers = ...,
    ) -> Job: ...
    @overload
    def create(
        self,
        session_id: str,
        message: str | None = ...,
        *,
        video_id: str | None = ...,
        plan_markdown: str | None = ...,
        client_id: str | None = ...,
        client_tool_result: Mapping[str, Any] | None = ...,
        client_tool_results: Sequence[Mapping[str, Any]] | None = ...,
        editor_context: Mapping[str, Any] | None = ...,
        metadata: Mapping[str, Any] | None = ...,
        idempotency_key: str | None = ...,
        timeout: Timeout = ...,
        extra_headers: Headers = ...,
    ) -> Envelope: ...
    def create(
        self,
        session_id: str,
        message: str | None = None,
        *,
        video_id: str | None = None,
        plan_markdown: str | None = None,
        client_id: str | None = None,
        client_tool_result: Mapping[str, Any] | None = None,
        client_tool_results: Sequence[Mapping[str, Any]] | None = None,
        editor_context: Mapping[str, Any] | None = None,
        metadata: Mapping[str, Any] | None = None,
        stream: bool = False,
        async_: bool = False,
        webhook_url: str | None = None,
        webhook_secret: str | None = None,
        idempotency_key: str | None = None,
        timeout: Timeout = None,
        extra_headers: Headers = None,
    ) -> Envelope | Job | Stream:
        _check(stream, async_, webhook_url)
        body = _chat_body(
            session_id,
            message,
            video_id,
            plan_markdown,
            client_id,
            client_tool_result,
            client_tool_results,
            editor_context,
            metadata,
            job_options(stream=stream, async_=async_, webhook_url=webhook_url, webhook_secret=webhook_secret),
        )
        return self._run(
            "/chat",
            body,
            stream=stream,
            async_=async_,
            idempotency_key=idempotency_key,
            timeout=timeout,
            extra_headers=extra_headers,
        )

    def stream(self, session_id: str, message: str | None = None, **kw: Any) -> Stream:
        """`create(..., stream=True)`: iterate the frames, or `get_final()` for the answer. Use it in a `with` block."""
        s: Stream = self.create(session_id, message, stream=True, **kw)
        return s


class AsyncChat(_Async):
    @overload
    async def create(
        self,
        session_id: str,
        message: str | None = ...,
        *,
        stream: Literal[True],
        video_id: str | None = ...,
        plan_markdown: str | None = ...,
        client_id: str | None = ...,
        client_tool_result: Mapping[str, Any] | None = ...,
        client_tool_results: Sequence[Mapping[str, Any]] | None = ...,
        editor_context: Mapping[str, Any] | None = ...,
        metadata: Mapping[str, Any] | None = ...,
        idempotency_key: str | None = ...,
        timeout: Timeout = ...,
        extra_headers: Headers = ...,
    ) -> AsyncStream: ...
    @overload
    async def create(
        self,
        session_id: str,
        message: str | None = ...,
        *,
        async_: Literal[True],
        video_id: str | None = ...,
        plan_markdown: str | None = ...,
        client_id: str | None = ...,
        client_tool_result: Mapping[str, Any] | None = ...,
        client_tool_results: Sequence[Mapping[str, Any]] | None = ...,
        editor_context: Mapping[str, Any] | None = ...,
        metadata: Mapping[str, Any] | None = ...,
        webhook_url: str | None = ...,
        webhook_secret: str | None = ...,
        idempotency_key: str | None = ...,
        timeout: Timeout = ...,
        extra_headers: Headers = ...,
    ) -> AsyncJob: ...
    @overload
    async def create(
        self,
        session_id: str,
        message: str | None = ...,
        *,
        video_id: str | None = ...,
        plan_markdown: str | None = ...,
        client_id: str | None = ...,
        client_tool_result: Mapping[str, Any] | None = ...,
        client_tool_results: Sequence[Mapping[str, Any]] | None = ...,
        editor_context: Mapping[str, Any] | None = ...,
        metadata: Mapping[str, Any] | None = ...,
        idempotency_key: str | None = ...,
        timeout: Timeout = ...,
        extra_headers: Headers = ...,
    ) -> Envelope: ...
    async def create(
        self,
        session_id: str,
        message: str | None = None,
        *,
        video_id: str | None = None,
        plan_markdown: str | None = None,
        client_id: str | None = None,
        client_tool_result: Mapping[str, Any] | None = None,
        client_tool_results: Sequence[Mapping[str, Any]] | None = None,
        editor_context: Mapping[str, Any] | None = None,
        metadata: Mapping[str, Any] | None = None,
        stream: bool = False,
        async_: bool = False,
        webhook_url: str | None = None,
        webhook_secret: str | None = None,
        idempotency_key: str | None = None,
        timeout: Timeout = None,
        extra_headers: Headers = None,
    ) -> Envelope | AsyncJob | AsyncStream:
        _check(stream, async_, webhook_url)
        body = _chat_body(
            session_id,
            message,
            video_id,
            plan_markdown,
            client_id,
            client_tool_result,
            client_tool_results,
            editor_context,
            metadata,
            job_options(stream=stream, async_=async_, webhook_url=webhook_url, webhook_secret=webhook_secret),
        )
        return await self._run(
            "/chat",
            body,
            stream=stream,
            async_=async_,
            idempotency_key=idempotency_key,
            timeout=timeout,
            extra_headers=extra_headers,
        )

    async def stream(self, session_id: str, message: str | None = None, **kw: Any) -> AsyncStream:
        s: AsyncStream = await self.create(session_id, message, stream=True, **kw)
        return s


# --------------------------------------------------------------------------------------------------------- wave
class Wave(_Sync):
    """Sound effects and ambience from text."""

    @overload
    def generate(
        self,
        session_id: str,
        prompt: str | None = ...,
        *,
        stream: Literal[True],
        prompts: list[str] | None = ...,
        model: str = ...,
        duration: float | None = ...,
        steps: int | None = ...,
        guidance_scale: float | None = ...,
        metadata: Mapping[str, Any] | None = ...,
        idempotency_key: str | None = ...,
        timeout: Timeout = ...,
        extra_headers: Headers = ...,
    ) -> Stream: ...
    @overload
    def generate(
        self,
        session_id: str,
        prompt: str | None = ...,
        *,
        async_: Literal[True],
        prompts: list[str] | None = ...,
        model: str = ...,
        duration: float | None = ...,
        steps: int | None = ...,
        guidance_scale: float | None = ...,
        metadata: Mapping[str, Any] | None = ...,
        webhook_url: str | None = ...,
        webhook_secret: str | None = ...,
        idempotency_key: str | None = ...,
        timeout: Timeout = ...,
        extra_headers: Headers = ...,
    ) -> Job: ...
    @overload
    def generate(
        self,
        session_id: str,
        prompt: str | None = ...,
        *,
        prompts: list[str] | None = ...,
        model: str = ...,
        duration: float | None = ...,
        steps: int | None = ...,
        guidance_scale: float | None = ...,
        metadata: Mapping[str, Any] | None = ...,
        idempotency_key: str | None = ...,
        timeout: Timeout = ...,
        extra_headers: Headers = ...,
    ) -> Envelope: ...
    def generate(
        self,
        session_id: str,
        prompt: str | None = None,
        *,
        prompts: list[str] | None = None,
        model: str = "wave-apex-v1",
        duration: float | None = None,
        steps: int | None = None,
        guidance_scale: float | None = None,
        metadata: Mapping[str, Any] | None = None,
        stream: bool = False,
        async_: bool = False,
        webhook_url: str | None = None,
        webhook_secret: str | None = None,
        idempotency_key: str | None = None,
        timeout: Timeout = None,
        extra_headers: Headers = None,
    ) -> Envelope | Job | Stream:
        _check(stream, async_, webhook_url)
        body = _wave_body(
            session_id,
            prompt,
            prompts,
            model,
            duration,
            steps,
            guidance_scale,
            job_options(stream=stream, async_=async_, webhook_url=webhook_url, webhook_secret=webhook_secret),
            metadata,
        )
        return self._run(
            "/wave",
            body,
            stream=stream,
            async_=async_,
            idempotency_key=idempotency_key,
            timeout=timeout,
            extra_headers=extra_headers,
        )


class AsyncWave(_Async):
    @overload
    async def generate(
        self,
        session_id: str,
        prompt: str | None = ...,
        *,
        stream: Literal[True],
        prompts: list[str] | None = ...,
        model: str = ...,
        duration: float | None = ...,
        steps: int | None = ...,
        guidance_scale: float | None = ...,
        metadata: Mapping[str, Any] | None = ...,
        idempotency_key: str | None = ...,
        timeout: Timeout = ...,
        extra_headers: Headers = ...,
    ) -> AsyncStream: ...
    @overload
    async def generate(
        self,
        session_id: str,
        prompt: str | None = ...,
        *,
        async_: Literal[True],
        prompts: list[str] | None = ...,
        model: str = ...,
        duration: float | None = ...,
        steps: int | None = ...,
        guidance_scale: float | None = ...,
        metadata: Mapping[str, Any] | None = ...,
        webhook_url: str | None = ...,
        webhook_secret: str | None = ...,
        idempotency_key: str | None = ...,
        timeout: Timeout = ...,
        extra_headers: Headers = ...,
    ) -> AsyncJob: ...
    @overload
    async def generate(
        self,
        session_id: str,
        prompt: str | None = ...,
        *,
        prompts: list[str] | None = ...,
        model: str = ...,
        duration: float | None = ...,
        steps: int | None = ...,
        guidance_scale: float | None = ...,
        metadata: Mapping[str, Any] | None = ...,
        idempotency_key: str | None = ...,
        timeout: Timeout = ...,
        extra_headers: Headers = ...,
    ) -> Envelope: ...
    async def generate(
        self,
        session_id: str,
        prompt: str | None = None,
        *,
        prompts: list[str] | None = None,
        model: str = "wave-apex-v1",
        duration: float | None = None,
        steps: int | None = None,
        guidance_scale: float | None = None,
        metadata: Mapping[str, Any] | None = None,
        stream: bool = False,
        async_: bool = False,
        webhook_url: str | None = None,
        webhook_secret: str | None = None,
        idempotency_key: str | None = None,
        timeout: Timeout = None,
        extra_headers: Headers = None,
    ) -> Envelope | AsyncJob | AsyncStream:
        _check(stream, async_, webhook_url)
        body = _wave_body(
            session_id,
            prompt,
            prompts,
            model,
            duration,
            steps,
            guidance_scale,
            job_options(stream=stream, async_=async_, webhook_url=webhook_url, webhook_secret=webhook_secret),
            metadata,
        )
        return await self._run(
            "/wave",
            body,
            stream=stream,
            async_=async_,
            idempotency_key=idempotency_key,
            timeout=timeout,
            extra_headers=extra_headers,
        )


# ----------------------------------------------------------------------------------------------------- composer
class Composer(_Sync):
    """Music from text."""

    @overload
    def compose(
        self,
        session_id: str,
        prompt: str,
        *,
        stream: Literal[True],
        model: str = ...,
        effort: str | None = ...,
        duration: float | None = ...,
        metadata: Mapping[str, Any] | None = ...,
        idempotency_key: str | None = ...,
        timeout: Timeout = ...,
        extra_headers: Headers = ...,
    ) -> Stream: ...
    @overload
    def compose(
        self,
        session_id: str,
        prompt: str,
        *,
        async_: Literal[True],
        model: str = ...,
        effort: str | None = ...,
        duration: float | None = ...,
        metadata: Mapping[str, Any] | None = ...,
        webhook_url: str | None = ...,
        webhook_secret: str | None = ...,
        idempotency_key: str | None = ...,
        timeout: Timeout = ...,
        extra_headers: Headers = ...,
    ) -> Job: ...
    @overload
    def compose(
        self,
        session_id: str,
        prompt: str,
        *,
        model: str = ...,
        effort: str | None = ...,
        duration: float | None = ...,
        metadata: Mapping[str, Any] | None = ...,
        idempotency_key: str | None = ...,
        timeout: Timeout = ...,
        extra_headers: Headers = ...,
    ) -> Envelope: ...
    def compose(
        self,
        session_id: str,
        prompt: str,
        *,
        model: str = "composer-omni-2.5",
        effort: str | None = None,
        duration: float | None = None,
        metadata: Mapping[str, Any] | None = None,
        stream: bool = False,
        async_: bool = False,
        webhook_url: str | None = None,
        webhook_secret: str | None = None,
        idempotency_key: str | None = None,
        timeout: Timeout = None,
        extra_headers: Headers = None,
    ) -> Envelope | Job | Stream:
        _check(stream, async_, webhook_url)
        body = _composer_body(
            session_id,
            prompt,
            model,
            effort,
            duration,
            job_options(stream=stream, async_=async_, webhook_url=webhook_url, webhook_secret=webhook_secret),
            metadata,
        )
        return self._run(
            "/composer/compose",
            body,
            stream=stream,
            async_=async_,
            idempotency_key=idempotency_key,
            timeout=timeout,
            extra_headers=extra_headers,
        )


class AsyncComposer(_Async):
    @overload
    async def compose(
        self,
        session_id: str,
        prompt: str,
        *,
        stream: Literal[True],
        model: str = ...,
        effort: str | None = ...,
        duration: float | None = ...,
        metadata: Mapping[str, Any] | None = ...,
        idempotency_key: str | None = ...,
        timeout: Timeout = ...,
        extra_headers: Headers = ...,
    ) -> AsyncStream: ...
    @overload
    async def compose(
        self,
        session_id: str,
        prompt: str,
        *,
        async_: Literal[True],
        model: str = ...,
        effort: str | None = ...,
        duration: float | None = ...,
        metadata: Mapping[str, Any] | None = ...,
        webhook_url: str | None = ...,
        webhook_secret: str | None = ...,
        idempotency_key: str | None = ...,
        timeout: Timeout = ...,
        extra_headers: Headers = ...,
    ) -> AsyncJob: ...
    @overload
    async def compose(
        self,
        session_id: str,
        prompt: str,
        *,
        model: str = ...,
        effort: str | None = ...,
        duration: float | None = ...,
        metadata: Mapping[str, Any] | None = ...,
        idempotency_key: str | None = ...,
        timeout: Timeout = ...,
        extra_headers: Headers = ...,
    ) -> Envelope: ...
    async def compose(
        self,
        session_id: str,
        prompt: str,
        *,
        model: str = "composer-omni-2.5",
        effort: str | None = None,
        duration: float | None = None,
        metadata: Mapping[str, Any] | None = None,
        stream: bool = False,
        async_: bool = False,
        webhook_url: str | None = None,
        webhook_secret: str | None = None,
        idempotency_key: str | None = None,
        timeout: Timeout = None,
        extra_headers: Headers = None,
    ) -> Envelope | AsyncJob | AsyncStream:
        _check(stream, async_, webhook_url)
        body = _composer_body(
            session_id,
            prompt,
            model,
            effort,
            duration,
            job_options(stream=stream, async_=async_, webhook_url=webhook_url, webhook_secret=webhook_secret),
            metadata,
        )
        return await self._run(
            "/composer/compose",
            body,
            stream=stream,
            async_=async_,
            idempotency_key=idempotency_key,
            timeout=timeout,
            extra_headers=extra_headers,
        )


# ------------------------------------------------------------------------------------------------------ assets
def _regen_body(
    session_id: str,
    track_id: str,
    chunk_id: str | None,
    mode: str | None,
    prompt: str | None,
    client_id: str | None,
    options: dict[str, Any],
) -> dict[str, Any]:
    options.pop("stream", None)
    options["stream"] = False   # this route streams by default (SSE); the plain call needs the JSON envelope, and a bare request got SSE as soon as an Idempotency-Key header was present
    return compact(
        {
            "session_id": session_id,
            "track_id": track_id,
            "chunk_id": chunk_id,
            "mode": mode,
            "prompt": prompt,
            "client_id": client_id,
            "options": options or None,
        }
    )


class Assets(_Sync):
    @overload
    def regenerate(
        self,
        session_id: str,
        track_id: str,
        *,
        async_: Literal[True],
        chunk_id: str | None = ...,
        mode: str | None = ...,
        prompt: str | None = ...,
        client_id: str | None = ...,
        webhook_url: str | None = ...,
        webhook_secret: str | None = ...,
        idempotency_key: str | None = ...,
        timeout: Timeout = ...,
        extra_headers: Headers = ...,
    ) -> Job: ...
    @overload
    def regenerate(
        self,
        session_id: str,
        track_id: str,
        *,
        chunk_id: str | None = ...,
        mode: str | None = ...,
        prompt: str | None = ...,
        client_id: str | None = ...,
        idempotency_key: str | None = ...,
        timeout: Timeout = ...,
        extra_headers: Headers = ...,
    ) -> Envelope: ...
    def regenerate(
        self,
        session_id: str,
        track_id: str,
        *,
        chunk_id: str | None = None,
        mode: str | None = None,
        prompt: str | None = None,
        client_id: str | None = None,
        async_: bool = False,
        webhook_url: str | None = None,
        webhook_secret: str | None = None,
        idempotency_key: str | None = None,
        timeout: Timeout = None,
        extra_headers: Headers = None,
    ) -> Envelope | Job:
        """Redo one sound. `track_id` / `chunk_id` come from `client.sessions.timeline(session_id)`. `mode`: improve_prompt, vary_params, custom_prompt."""
        _check(False, async_, webhook_url)
        body = _regen_body(
            session_id,
            track_id,
            chunk_id,
            mode,
            prompt,
            client_id,
            job_options(stream=False, async_=async_, webhook_url=webhook_url, webhook_secret=webhook_secret),
        )
        return self._run(
            "/assets/regenerate",
            body,
            stream=False,
            async_=async_,
            idempotency_key=idempotency_key,
            timeout=timeout,
            extra_headers=extra_headers,
        )


class AsyncAssets(_Async):
    @overload
    async def regenerate(
        self,
        session_id: str,
        track_id: str,
        *,
        async_: Literal[True],
        chunk_id: str | None = ...,
        mode: str | None = ...,
        prompt: str | None = ...,
        client_id: str | None = ...,
        webhook_url: str | None = ...,
        webhook_secret: str | None = ...,
        idempotency_key: str | None = ...,
        timeout: Timeout = ...,
        extra_headers: Headers = ...,
    ) -> AsyncJob: ...
    @overload
    async def regenerate(
        self,
        session_id: str,
        track_id: str,
        *,
        chunk_id: str | None = ...,
        mode: str | None = ...,
        prompt: str | None = ...,
        client_id: str | None = ...,
        idempotency_key: str | None = ...,
        timeout: Timeout = ...,
        extra_headers: Headers = ...,
    ) -> Envelope: ...
    async def regenerate(
        self,
        session_id: str,
        track_id: str,
        *,
        chunk_id: str | None = None,
        mode: str | None = None,
        prompt: str | None = None,
        client_id: str | None = None,
        async_: bool = False,
        webhook_url: str | None = None,
        webhook_secret: str | None = None,
        idempotency_key: str | None = None,
        timeout: Timeout = None,
        extra_headers: Headers = None,
    ) -> Envelope | AsyncJob:
        _check(False, async_, webhook_url)
        body = _regen_body(
            session_id,
            track_id,
            chunk_id,
            mode,
            prompt,
            client_id,
            job_options(stream=False, async_=async_, webhook_url=webhook_url, webhook_secret=webhook_secret),
        )
        return await self._run(
            "/assets/regenerate",
            body,
            stream=False,
            async_=async_,
            idempotency_key=idempotency_key,
            timeout=timeout,
            extra_headers=extra_headers,
        )
