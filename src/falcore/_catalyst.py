"""`Catalyst`: the front door of the SDK.

    from falcore import Catalyst

    catalyst = Catalyst(api_key="fal_live_...")          # or set FALCORE_API_KEY and call Catalyst()
    sound = catalyst.wave.generate("rain on a tin roof", duration=4)
    catalyst.download(sound)                              # ./<file_id>.mp3

    song = catalyst.composer.compose("calm piano", effort="low")
    catalyst.download(song.master, "song.mp3")

It sits on top of `Falcore` (which keeps working unchanged) and removes the two things that get in the way of a first call:
the session id (a private one is created for you; pass `session_id=` to share or continue one) and the file-to-session
bookkeeping (a file the SDK returned knows its session, so `catalyst.download(file)` needs nothing else).
"""

from __future__ import annotations

import json
import os
import tempfile
import uuid
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any, cast

import httpx
from pydantic import PrivateAttr

from . import _validate as V
from ._client import AsyncFalcore, Falcore
from ._exceptions import APIStatusError, FalcoreError, InvalidRequestError
from ._models import (
    DownloadLink,
    Envelope,
    File,
    RegisteredTool,
    Timeline,
    ToolCall,
    ToolCapabilities,
    ToolRegistration,
    Track,
)
from .lib.tools import DEFAULT_CLIENT_ID, as_definitions, scope_id
from .resources import account, generate
from .resources._shared import data_of, parse_envelope, plain
from .resources.files import FileInput

DEFAULT_FORMAT = "mp3"
MCP_URL = "https://api.falcorelabs.com/mcp"
MCP_CLIENTS = ("claude-code", "claude-desktop", "cursor", "vscode", "windsurf", "stdio")


def _new_session_id() -> str:
    return f"sdk-{uuid.uuid4().hex[:20]}"


# --------------------------------------------------------------------------------------------------------------------
# Results
# --------------------------------------------------------------------------------------------------------------------


class Generation(Envelope):
    """What `wave.generate`, `composer.compose` and `chat.create` return: the usual envelope, plus shortcuts to the files.

    `.file` is the main file (a composition's master, otherwise the first file). `.master` and `.stems` are for music.
    Every file carries its session id, so `catalyst.download(generation.master)` works as written.
    """

    _client: Any = PrivateAttr(default=None)

    @classmethod
    def _wrap(cls, env: Envelope, client: Any) -> Generation:
        out = cls.model_validate(env.model_dump())
        out._client = client
        for f in out.files:
            f.session_id = out.session_id
            client._remember(f)
        return out

    @property
    def master(self) -> File | None:
        """The finished track of a composition (role `master`); for a sound, its only file."""
        for f in self.files:
            if f.role == "master":
                return f
        return self.files[0] if len(self.files) == 1 else None

    @property
    def file(self) -> File | None:
        return self.master or (self.files[0] if self.files else None)

    @property
    def stems(self) -> list[File]:
        return [f for f in self.files if f.kind == "stem"]

    def stem(self, role: str) -> File:
        """One stem by its instrument name, for example `song.stem("Grand Piano")` (case does not matter)."""
        for f in self.stems:
            if (f.role or "").lower() == role.lower():
                return f
        raise KeyError(f"No stem named {role!r}. Stems: {[f.role for f in self.stems]}")

    def track_id(self, track_id: str) -> File:
        """The file behind a timeline track id (`trk_...`). Reads the session's timeline from the API (a free call)."""
        timeline: Timeline = self._client.sessions.timeline(self.session_id)
        for t in timeline.tracks:
            if t.id == track_id and t.file_id:
                f = File(file_id=t.file_id, kind="audio", session_id=self.session_id)
                self._client._remember(f)
                return f
        raise KeyError(f"No track {track_id!r} in session {self.session_id!r}.")

    def download(self, dest: str | os.PathLike[str] | None = None, **kw: Any) -> Path | bytes:
        """`catalyst.download(self.file, dest, **kw)`."""
        return self._client.download(self.file, dest, **kw)


class AsyncGeneration(Generation):
    """The asyncio twin: `track_id` and `download` are awaited."""

    async def track_id(self, track_id: str) -> File:  # type: ignore[override]
        timeline: Timeline = await self._client.sessions.timeline(self.session_id)
        for t in timeline.tracks:
            if t.id == track_id and t.file_id:
                f = File(file_id=t.file_id, kind="audio", session_id=self.session_id)
                self._client._remember(f)
                return f
        raise KeyError(f"No track {track_id!r} in session {self.session_id!r}.")

    async def download(self, dest: str | os.PathLike[str] | None = None, **kw: Any) -> Path | bytes:  # type: ignore[override]
        return await self._client.download(self.file, dest, **kw)


# --------------------------------------------------------------------------------------------------------------------
# Shared helpers
# --------------------------------------------------------------------------------------------------------------------


class _Mixin:
    """Behaviour `Catalyst` and `AsyncCatalyst` share: the default session and the file-to-session memory."""

    _session_id: str
    _client_id: str
    _file_sessions: dict[str, str]

    def _init_catalyst(self) -> None:
        self._session_id = _new_session_id()
        self._file_sessions = {}
        self._client_id = DEFAULT_CLIENT_ID

    @property
    def session_id(self) -> str:
        """The session used when a call does not pass `session_id=`. Set it to continue earlier work."""
        return self._session_id

    @session_id.setter
    def session_id(self, value: str) -> None:
        self._session_id = value

    def new_session(self) -> str:
        """Start a fresh default session and return its id."""
        self._session_id = _new_session_id()
        return self._session_id

    def update_session_id(self, session_id: str) -> str:
        """Make `session_id` the session every later call uses, and return it. Use it to continue earlier work (the id you saved) or to
        give each of your users or clients their own session. Tools you registered belong to the session they were registered in, so
        register them again after switching if the new session should have them."""
        V.identifier("session_id", session_id)
        if not session_id:
            raise V.bad("session_id", "cannot be empty.")
        self._session_id = session_id
        return session_id

    update_sessionId = update_session_id  # noqa: N815 - the camel-case spelling some callers expect

    @property
    def client_id(self) -> str:
        """The tool-set name `catalyst.tools` uses when you do not pass `client_id=` (default `sdk`)."""
        return self._client_id

    @client_id.setter
    def client_id(self, value: str) -> None:
        V.identifier("client_id", value)
        if not value:
            raise V.bad("client_id", "cannot be empty.")
        self._client_id = value

    def _tool_scope(self, client_id: str | None, session_id: str | None) -> str:
        return scope_id(client_id or self._client_id, self._sid(session_id))

    def _chat_scope(self, client_id: str | None, tools: bool, session_id: str | None) -> str | None:
        """The `client_id` for a chat call: none (no client tools), or this session's tool set."""
        if client_id is None and not tools:
            return None
        return self._tool_scope(client_id, session_id)

    def _sid(self, session_id: str | None) -> str:
        return session_id or self._session_id

    def _remember(self, f: File) -> None:
        if f.session_id:
            self._file_sessions[f.file_id] = f.session_id

    def _resolve(
        self, target: Any, file_id: str | None, session_id: str | None, fmt: str | None
    ) -> tuple[str, str, str, str | None]:
        """-> (session_id, file_id, format, kind)"""
        kind: str | None = None
        file_format: str | None = None
        if isinstance(target, Generation):
            target = target.file
        if isinstance(target, File):
            file_id, kind, file_format = target.file_id, target.kind, target.format
            session_id = session_id or target.session_id
        elif isinstance(target, str):
            file_id = target
        elif target is not None:
            raise TypeError("download() takes a File, a Generation or a file id string.")
        if not file_id:
            raise InvalidRequestError("download() needs a file (or file_id=...).", status=422, code="INVALID_REQUEST")
        session = session_id or self._file_sessions.get(file_id)
        if not session:
            raise V.bad(
                "session_id",
                f"is required to download {file_id!r}: the API finds a file by its session. Pass session_id=..., or download "
                "the File object a call returned (it already knows its session).",
            )
        V.identifier("file_id", file_id)
        V.identifier("session_id", session_id)
        fmt = V.fmt(fmt) or (V.fmt(file_format) if kind == "video" else None) or DEFAULT_FORMAT
        return session, file_id, fmt, kind


def _target_path(dest: str | os.PathLike[str] | None, file_id: str, fmt: str) -> Path:
    if dest is None:
        return Path.cwd() / f"{file_id}.{fmt}"
    p = Path(dest)
    return p / f"{file_id}.{fmt}" if p.is_dir() else p


def _link_checks(expires_in: int | None, disposition: str | None) -> None:
    V.number("expires_in", expires_in, 0, V.MAX_EXPIRES_IN, integer=True, exclusive_low=True)
    V.disposition(disposition)


def _check_dest(path: Path, overwrite: bool) -> Path:
    if not overwrite and path.exists():
        raise FileExistsError(f"{path} already exists. Pass overwrite=True to replace it.")
    return path


def _wrap_result(result: Any, client: Any, cls: type[Generation]) -> Any:
    return cls._wrap(result, client) if isinstance(result, Envelope) else result


# --------------------------------------------------------------------------------------------------------------------
# Sync resources
# --------------------------------------------------------------------------------------------------------------------
def _registration(env: Envelope, scope: str, *, strict: bool) -> ToolRegistration:
    d = data_of(env)
    extra = env.model_extra or {}
    accepted = d.get("accepted", extra.get("accepted"))
    rejected = d.get("rejected", extra.get("rejected"))
    out = ToolRegistration(
        accepted=[str(n) for n in accepted] if isinstance(accepted, list) else [],
        rejected=[r for r in rejected if isinstance(r, dict)] if isinstance(rejected, list) else [],
        client_id=scope,
    )
    if strict and out.rejected:
        why = "; ".join(f"{r.get('name')}: {r.get('reason')}" for r in out.rejected)
        raise InvalidRequestError(
            f"The API refused {len(out.rejected)} tool(s): {why}",
            status=422,
            code="TOOL_REJECTED",
            details=out.rejected,
        )
    return out


def _capabilities(value: ToolCapabilities | Mapping[str, Any] | None) -> dict[str, Any] | None:
    """`capabilities` as the dict the API takes; a bad `max_calls` (not 1 to 64) is a client-side `InvalidRequestError`."""
    if value is None:
        return None
    try:
        caps = value if isinstance(value, ToolCapabilities) else ToolCapabilities.model_validate(dict(value))
    except ValueError as exc:
        raise V.bad("capabilities", f"{exc}") from exc
    return {"multi_call": caps.multi_call, "max_calls": caps.max_calls}


def _call_dest(dest: str | os.PathLike[str] | None) -> Path:
    folder = Path(dest) if dest is not None else Path(tempfile.mkdtemp(prefix="falcore-"))
    folder.mkdir(parents=True, exist_ok=True)
    return folder


def _call_format(f: File) -> str | None:
    """The format a tool call's file should be downloaded in: the one it has, when the API serves it."""
    key = (f.format or "").strip().lower().lstrip(".")
    return key if key in V.DOWNLOAD_FORMATS else None


def _regen_args(
    track: Track | str, chunk_id: str | None, session_id: str | None, client_id: str | None, tools: bool, client: Any
) -> tuple[str, str, str | None, str | None]:
    track_id = track.id if isinstance(track, Track) else track
    if not track_id:
        raise V.bad("track", "needs a track id (trk_...) or a Track from catalyst.sessions.timeline().")
    chunk = chunk_id or (track.chunk_id if isinstance(track, Track) else None)
    return client._sid(session_id), track_id, chunk, client._chat_scope(client_id, tools, session_id)


ToolList = list[RegisteredTool]


def _listing(env: Envelope) -> ToolList:
    return [RegisteredTool.model_validate(t) for t in (data_of(env).get("tools") or []) if isinstance(t, dict)]


def _list_unsupported(exc: APIStatusError) -> FalcoreError | None:
    if exc.status in (404, 405):
        return FalcoreError(
            "This server cannot list registered tools (GET /v1/tools answered "
            f"{exc.status}). Listing needs a gateway that keeps a copy of registrations; register again through a current gateway first."
        )
    return None


class _Tools:
    """Client tools: what your editor can run for the agent. Tools belong to a session (and a tool-set name, `client_id`).

        catalyst.tools.register([Tool(name="place_clip", description="...", params=[Param("start", "number", required=True)])])
        catalyst.tools.list()                      # this session's tools
        catalyst.chat.create("add a whoosh", tools=True)

    The old call `catalyst.tools.register("client-id", [{...}])` still works and is not tied to a session.
    """

    def __init__(self, client: Catalyst) -> None:
        self._c = client
        self._raw = account.Tools(client)

    def scope_id(self, client_id: str | None = None, session_id: str | None = None) -> str:
        """The `client_id` sent to the API for this tool set."""
        return self._c._tool_scope(client_id, session_id)

    def register(
        self,
        tools: Any,
        legacy_tools: Any = None,
        /,
        *,
        client_id: str | None = None,
        session_id: str | None = None,
        mode: str = "upsert",
        strict: bool = True,
        capabilities: ToolCapabilities | Mapping[str, Any] | None = None,
        timeout: float | httpx.Timeout | None = None,
    ) -> Any:
        """Register one tool or a list (`Tool` objects and/or dicts) for a session. `mode`: `upsert` adds or updates the tools you pass,
        `replace` makes them the whole set, `delete` removes the named ones. With `strict=True` (default) a tool the API refuses raises
        `InvalidRequestError`; with `strict=False` look at `result.rejected`. Returns a `ToolRegistration` (`accepted`, `rejected`).

        `capabilities` (`ToolCapabilities(multi_call=True, max_calls=16)` or the same as a dict) asks to be given several tool calls in one
        turn; answer them with `ClientToolRunner`, which handles the batch. Without it the agent sends one call per turn."""
        if isinstance(tools, str):  # old form: register("client-id", [dicts], mode=...)
            return self._raw.register(
                tools, legacy_tools or [], mode=mode, capabilities=_capabilities(capabilities), timeout=timeout
            )
        scope = self._c._tool_scope(client_id, session_id)
        env = self._raw.register(
            scope, as_definitions(tools), mode=mode, capabilities=_capabilities(capabilities), timeout=timeout
        )
        return _registration(env, scope, strict=strict)

    def list(
        self,
        *,
        client_id: str | None = None,
        session_id: str | None = None,
        all: bool = False,  # noqa: A002 - reads naturally as list(all=True)
        timeout: float | httpx.Timeout | None = None,
    ) -> ToolList:
        """The tools registered for this session (or for `client_id` / `session_id` if given). `all=True` lists every tool the account
        has registered, across all sessions and clients. Each result has `name`, `description`, `input_schema` and `client_id`."""
        params = {} if all else {"client_id": self._c._tool_scope(client_id, session_id)}
        try:
            env = self._c._call(plain("GET", "/tools", params=params, timeout=timeout), parse_envelope)
        except APIStatusError as exc:
            raise (_list_unsupported(exc) or exc) from exc
        return _listing(env)

    def delete(
        self,
        names: str | Sequence[str],
        *,
        client_id: str | None = None,
        session_id: str | None = None,
        timeout: float | httpx.Timeout | None = None,
    ) -> ToolRegistration:
        """Remove tools by name from a session's set."""
        listed = [names] if isinstance(names, str) else list(names)
        return self.register(
            [{"name": n} for n in listed], client_id=client_id, session_id=session_id, mode="delete", timeout=timeout
        )


class _AsyncTools:
    def __init__(self, client: AsyncCatalyst) -> None:
        self._c = client
        self._raw = account.AsyncTools(client)

    def scope_id(self, client_id: str | None = None, session_id: str | None = None) -> str:
        return self._c._tool_scope(client_id, session_id)

    async def register(
        self,
        tools: Any,
        legacy_tools: Any = None,
        /,
        *,
        client_id: str | None = None,
        session_id: str | None = None,
        mode: str = "upsert",
        strict: bool = True,
        capabilities: ToolCapabilities | Mapping[str, Any] | None = None,
        timeout: float | httpx.Timeout | None = None,
    ) -> Any:
        if isinstance(tools, str):
            return await self._raw.register(
                tools, legacy_tools or [], mode=mode, capabilities=_capabilities(capabilities), timeout=timeout
            )
        scope = self._c._tool_scope(client_id, session_id)
        env = await self._raw.register(
            scope, as_definitions(tools), mode=mode, capabilities=_capabilities(capabilities), timeout=timeout
        )
        return _registration(env, scope, strict=strict)

    async def list(
        self,
        *,
        client_id: str | None = None,
        session_id: str | None = None,
        all: bool = False,  # noqa: A002
        timeout: float | httpx.Timeout | None = None,
    ) -> ToolList:
        params = {} if all else {"client_id": self._c._tool_scope(client_id, session_id)}
        try:
            env = await self._c._call(plain("GET", "/tools", params=params, timeout=timeout), parse_envelope)
        except APIStatusError as exc:
            raise (_list_unsupported(exc) or exc) from exc
        return _listing(env)

    async def delete(
        self,
        names: str | Sequence[str],
        *,
        client_id: str | None = None,
        session_id: str | None = None,
        timeout: float | httpx.Timeout | None = None,
    ) -> ToolRegistration:
        listed = [names] if isinstance(names, str) else list(names)
        return await self.register(
            [{"name": n} for n in listed], client_id=client_id, session_id=session_id, mode="delete", timeout=timeout
        )


class _Wave:
    """Sound effects and ambience from text."""

    def __init__(self, client: Catalyst) -> None:
        self._c = client
        self._r = generate.Wave(client)

    def generate(
        self,
        prompt: str | None = None,
        *,
        model: str = "wave-apex-v1",
        steps: int | None = None,
        guidance_scale: float | None = None,
        duration: float | None = None,
        prompts: list[str] | None = None,
        session_id: str | None = None,
        **options: Any,
    ) -> Any:
        """Generate sound. `steps` 10-50, `guidance_scale` 1-10, `duration` up to 300 seconds. Returns a `Generation`;
        with `async_=True` a `Job`; with `stream=True` a `Stream`. Other keyword options: `metadata`, `webhook_url`,
        `webhook_secret`, `idempotency_key`, `timeout`, `extra_headers`."""
        model, session = V.check_wave(prompt, prompts, model, steps, guidance_scale, duration, session_id, self._c)
        result = self._r.generate(
            session,
            prompt,
            prompts=prompts,
            model=model,
            duration=duration,
            steps=steps,
            guidance_scale=guidance_scale,
            **options,
        )
        return _wrap_result(result, self._c, Generation)


class _Composer:
    """Music from text."""

    def __init__(self, client: Catalyst) -> None:
        self._c = client
        self._r = generate.Composer(client)

    def compose(
        self,
        prompt: str,
        *,
        model: str = "composer-omni-2.5",
        effort: str | None = None,
        duration: float | None = None,
        session_id: str | None = None,
        **options: Any,
    ) -> Any:
        """Compose music. The result's `.master` is the finished track and `.stems` are the instrument parts."""
        model, effort, session = V.check_compose(prompt, model, effort, duration, session_id, self._c)
        result = self._r.compose(session, prompt, model=model, effort=effort, duration=duration, **options)
        return _wrap_result(result, self._c, Generation)


class _Chat:
    """The agent: describe what you want in words (and optionally a video) and it plans and generates."""

    def __init__(self, client: Catalyst) -> None:
        self._c = client
        self._r = generate.Chat(client)

    def create(
        self,
        message: str | None = None,
        *,
        video_id: str | None = None,
        session_id: str | None = None,
        client_id: str | None = None,
        tools: bool = False,
        **options: Any,
    ) -> Any:
        """Ask the agent. To let it use the tools you registered for this session pass `tools=True` (the default tool set,
        `catalyst.client_id`) or `client_id="name"` (a named tool set)."""
        wire = self._c._chat_scope(client_id, tools, session_id)
        result = self._r.create(self._c._sid(session_id), message, video_id=video_id, client_id=wire, **options)
        return _wrap_result(result, self._c, Generation)

    def stream(
        self,
        message: str | None = None,
        *,
        video_id: str | None = None,
        session_id: str | None = None,
        client_id: str | None = None,
        tools: bool = False,
        **options: Any,
    ) -> Any:
        wire = self._c._chat_scope(client_id, tools, session_id)
        return self._r.stream(self._c._sid(session_id), message, video_id=video_id, client_id=wire, **options)


class Catalyst(_Mixin, Falcore):
    """The Falcore client. Only the API key is needed; the address is built in.

    `api_key` defaults to `$FALCORE_API_KEY`. `base_url` exists for staging and self-hosting (default
    `https://api.falcorelabs.com`; a trailing `/v1` is accepted)."""

    wave: _Wave  # type: ignore[assignment]
    composer: _Composer  # type: ignore[assignment]
    chat: _Chat  # type: ignore[assignment]
    tools: _Tools  # type: ignore[assignment]

    def __init__(self, api_key: str | None = None, *, client_id: str | None = None, **kw: Any) -> None:
        super().__init__(api_key=api_key, **kw)
        if client_id is not None:
            self.client_id = client_id

    def _mount(self) -> None:
        super()._mount()
        self._init_catalyst()
        self.wave = _Wave(self)
        self.composer = _Composer(self)
        self.chat = _Chat(self)
        self.tools = _Tools(self)

    def copy(self, **overrides: Any) -> Any:
        clone = super().copy(**overrides)
        clone._session_id = self._session_id
        clone._client_id = self._client_id
        clone._file_sessions = self._file_sessions
        return clone

    def url(
        self,
        target: File | Generation | str | None = None,
        *,
        file_id: str | None = None,
        session_id: str | None = None,
        format: str | None = None,
        expires_in: int | None = None,
        expiry_date: str | None = None,
        disposition: str | None = None,
        timeout: float | httpx.Timeout | None = None,
    ) -> DownloadLink:
        """A signed link to a file, without downloading it. Anyone holding the link can fetch the file until it expires, and
        it needs no key, so treat it like a password. Takes the same selection arguments as `download`."""
        session, fid, fmt, _ = self._resolve(target, file_id, session_id, format)
        _link_checks(expires_in, disposition)
        return self.files.url(
            session,
            fid,
            expires_in=expires_in,
            format=fmt,
            disposition=disposition,
            expiry_date=expiry_date,
            timeout=timeout,
        )

    def download(
        self,
        target: File | Generation | str | None = None,
        dest: str | os.PathLike[str] | None = None,
        *,
        file_id: str | None = None,
        session_id: str | None = None,
        format: str | None = None,
        to_bytes: bool = False,
        overwrite: bool = True,
        expires_in: int | None = None,
        expiry_date: str | None = None,
        disposition: str | None = None,
        on_progress: Any = None,
        timeout: float | httpx.Timeout | None = None,
    ) -> Path | bytes:
        """Download a file. Returns the `Path` it was saved to, or the bytes with `to_bytes=True`.

        What to download: `target` (a file the SDK returned, a `Generation` for its main file, or a file id string), or
        `file_id=`. Which session: `session_id=`, else the one the file came from, else this client's own session.
        Where to put it: `dest` (a file path, or a folder that keeps the name `<file_id>.<format>`; none means the current
        folder). Format: `mp3` (default), `wav`, `flac`, `ogg`, `mid`/`midi` (stems), `mp4` (videos). `overwrite=False`
        raises `FileExistsError` instead of replacing a file. `expires_in` (seconds, up to a year) and `expiry_date` (ISO 8601)
        set how long the link lives, `disposition` is `attachment` or `inline`, `on_progress(done, total)` reports bytes (total
        is 0 when unknown), and `timeout` is in seconds."""
        session, fid, fmt, _ = self._resolve(target, file_id, session_id, format)
        _link_checks(expires_in, disposition)
        path = None if to_bytes else _check_dest(_target_path(dest, fid, fmt), overwrite)
        link = self.files.url(
            session,
            fid,
            expires_in=expires_in,
            format=fmt,
            disposition=disposition,
            expiry_date=expiry_date,
            timeout=timeout,
        )
        return self.files.download_url(link.url, path, on_progress=on_progress, timeout=timeout)

    def download_all(
        self,
        generation: Generation,
        dest: str | os.PathLike[str] = ".",
        *,
        stems: bool = True,
        format: str | None = None,
        stem_format: str | None = None,
        overwrite: bool = True,
        **options: Any,
    ) -> dict[str, Path]:
        """Download everything a generation produced into the folder `dest` and return `{name: Path}` (`master`, then each
        stem by instrument name). `stems=False` takes only the main file; `format` applies to the master, `stem_format` to
        stems (default `mid`, the notes; pass `mp3` or `wav` for rendered audio)."""
        folder = Path(dest)
        folder.mkdir(parents=True, exist_ok=True)
        out: dict[str, Any] = {}
        main = generation.file
        if main is not None:
            out["master" if main.role == "master" else (main.role or main.file_id)] = self.download(
                main, folder / f"{main.file_id}.{V.fmt(format) or DEFAULT_FORMAT}", overwrite=overwrite, **options
            )
        if stems:
            for f in generation.stems:
                sf = V.fmt(stem_format) or "mid"
                out[f.role or f.file_id] = self.download(
                    f, folder / f"{f.file_id}.{sf}", format=sf, overwrite=overwrite, **options
                )
        return cast("dict[str, Path]", out)

    def upload(
        self,
        file: FileInput,
        *,
        session_id: str | None = None,
        filename: str | None = None,
        **options: Any,
    ) -> Any:
        """Upload a video (MP4) to a session. Big files go up in resumable parts on their own. `data.video_id` is what
        `catalyst.chat.create(..., video_id=...)` takes."""
        return self.uploads.create(self._sid(session_id), file, filename=filename, **options)

    def download_call_files(
        self,
        call: ToolCall,
        dest: str | os.PathLike[str] | None = None,
        *,
        session_id: str | None = None,
        **options: Any,
    ) -> dict[str, Path]:
        """Download every file a `tool_call` lists (`call.files`: ids and metadata, no link) and return `{file_id: Path}`.

        Each is fetched through `POST /v1/download` and saved as `<dest>/<file_id>.<format>` in the format the file has (wav, mp3, ...).
        `dest` defaults to a new temporary folder. `session_id` defaults to this client's session. Do it before placing the sounds:
        links are short-lived, so a handler that waits long should call this again (a fresh link) rather than reuse a path forever.
        Extra keyword options go to `download` (`overwrite`, `timeout`, `on_progress`...)."""
        folder = _call_dest(dest)
        sid = self._sid(session_id)
        out: dict[str, Path] = {}
        for f in call.files:
            out[f.file_id] = cast(
                "Path",
                self.download(
                    f,
                    folder / f"{f.file_id}.{_call_format(f) or DEFAULT_FORMAT}",
                    session_id=sid,
                    format=_call_format(f),
                    **options,
                ),
            )
        return out

    def regenerate(
        self,
        track: Track | str,
        *,
        prompt: str | None = None,
        mode: str | None = None,
        chunk_id: str | None = None,
        session_id: str | None = None,
        client_id: str | None = None,
        tools: bool = False,
        **options: Any,
    ) -> Any:
        """Redo ONE sound of the session and leave every other one alone. `track` is a `Track` from `catalyst.sessions.timeline(...)`
        (its `chunk_id` is used) or a `trk_...` id. A `trk_` id repeats across chunks (it names a lane), so pass `chunk_id=` to pick
        one clip. `mode`: `improve_prompt` (default), `vary_params`, or `custom_prompt` (the default when you give `prompt`).

        Returns a `Generation` whose `.file` is the new sound; place it in your editor (download it, then replace the old clip of that
        track). The API does not ask your editor to do it, see `ClientToolRunner.regenerate`. To have the agent do the swap with your
        tools instead, send a chat message such as "redo only the foley stem" through `ClientToolRunner.run`."""
        sid, track_id, chunk, wire = _regen_args(track, chunk_id, session_id, client_id, tools, self)
        result = self.assets.regenerate(
            sid, track_id, chunk_id=chunk, mode=mode, prompt=prompt, client_id=wire, **options
        )
        return _wrap_result(result, self, Generation)


# --------------------------------------------------------------------------------------------------------------------
# Async resources
# --------------------------------------------------------------------------------------------------------------------


class _AsyncWave:
    def __init__(self, client: AsyncCatalyst) -> None:
        self._c = client
        self._r = generate.AsyncWave(client)

    async def generate(
        self,
        prompt: str | None = None,
        *,
        model: str = "wave-apex-v1",
        steps: int | None = None,
        guidance_scale: float | None = None,
        duration: float | None = None,
        prompts: list[str] | None = None,
        session_id: str | None = None,
        **options: Any,
    ) -> Any:
        model, session = V.check_wave(prompt, prompts, model, steps, guidance_scale, duration, session_id, self._c)
        result = await self._r.generate(
            session,
            prompt,
            prompts=prompts,
            model=model,
            duration=duration,
            steps=steps,
            guidance_scale=guidance_scale,
            **options,
        )
        return _wrap_result(result, self._c, AsyncGeneration)


class _AsyncComposer:
    def __init__(self, client: AsyncCatalyst) -> None:
        self._c = client
        self._r = generate.AsyncComposer(client)

    async def compose(
        self,
        prompt: str,
        *,
        model: str = "composer-omni-2.5",
        effort: str | None = None,
        duration: float | None = None,
        session_id: str | None = None,
        **options: Any,
    ) -> Any:
        model, effort, session = V.check_compose(prompt, model, effort, duration, session_id, self._c)
        result = await self._r.compose(session, prompt, model=model, effort=effort, duration=duration, **options)
        return _wrap_result(result, self._c, AsyncGeneration)


class _AsyncChat:
    def __init__(self, client: AsyncCatalyst) -> None:
        self._c = client
        self._r = generate.AsyncChat(client)

    async def create(
        self,
        message: str | None = None,
        *,
        video_id: str | None = None,
        session_id: str | None = None,
        client_id: str | None = None,
        tools: bool = False,
        **options: Any,
    ) -> Any:
        wire = self._c._chat_scope(client_id, tools, session_id)
        result = await self._r.create(self._c._sid(session_id), message, video_id=video_id, client_id=wire, **options)
        return _wrap_result(result, self._c, AsyncGeneration)

    async def stream(
        self,
        message: str | None = None,
        *,
        video_id: str | None = None,
        session_id: str | None = None,
        client_id: str | None = None,
        tools: bool = False,
        **options: Any,
    ) -> Any:
        wire = self._c._chat_scope(client_id, tools, session_id)
        return await self._r.stream(self._c._sid(session_id), message, video_id=video_id, client_id=wire, **options)


class AsyncCatalyst(_Mixin, AsyncFalcore):
    """The asyncio `Catalyst`; every call is awaited."""

    wave: _AsyncWave  # type: ignore[assignment]
    composer: _AsyncComposer  # type: ignore[assignment]
    chat: _AsyncChat  # type: ignore[assignment]
    tools: _AsyncTools  # type: ignore[assignment]

    def __init__(self, api_key: str | None = None, *, client_id: str | None = None, **kw: Any) -> None:
        super().__init__(api_key=api_key, **kw)
        if client_id is not None:
            self.client_id = client_id

    def _mount(self) -> None:
        super()._mount()
        self._init_catalyst()
        self.wave = _AsyncWave(self)
        self.composer = _AsyncComposer(self)
        self.chat = _AsyncChat(self)
        self.tools = _AsyncTools(self)

    def copy(self, **overrides: Any) -> Any:
        clone = super().copy(**overrides)
        clone._session_id = self._session_id
        clone._client_id = self._client_id
        clone._file_sessions = self._file_sessions
        return clone

    async def url(
        self,
        target: File | Generation | str | None = None,
        *,
        file_id: str | None = None,
        session_id: str | None = None,
        format: str | None = None,
        expires_in: int | None = None,
        expiry_date: str | None = None,
        disposition: str | None = None,
        timeout: float | httpx.Timeout | None = None,
    ) -> DownloadLink:
        """A signed link to a file, without downloading it. Anyone holding the link can fetch the file until it expires, and
        it needs no key, so treat it like a password. Takes the same selection arguments as `download`."""
        session, fid, fmt, _ = self._resolve(target, file_id, session_id, format)
        _link_checks(expires_in, disposition)
        return await self.files.url(
            session,
            fid,
            expires_in=expires_in,
            format=fmt,
            disposition=disposition,
            expiry_date=expiry_date,
            timeout=timeout,
        )

    async def download(
        self,
        target: File | Generation | str | None = None,
        dest: str | os.PathLike[str] | None = None,
        *,
        file_id: str | None = None,
        session_id: str | None = None,
        format: str | None = None,
        to_bytes: bool = False,
        overwrite: bool = True,
        expires_in: int | None = None,
        expiry_date: str | None = None,
        disposition: str | None = None,
        on_progress: Any = None,
        timeout: float | httpx.Timeout | None = None,
    ) -> Path | bytes:
        """Download a file. Returns the `Path` it was saved to, or the bytes with `to_bytes=True`.

        What to download: `target` (a file the SDK returned, a `Generation` for its main file, or a file id string), or
        `file_id=`. Which session: `session_id=`, else the one the file came from, else this client's own session.
        Where to put it: `dest` (a file path, or a folder that keeps the name `<file_id>.<format>`; none means the current
        folder). Format: `mp3` (default), `wav`, `flac`, `ogg`, `mid`/`midi` (stems), `mp4` (videos). `overwrite=False`
        raises `FileExistsError` instead of replacing a file. `expires_in` (seconds, up to a year) and `expiry_date` (ISO 8601)
        set how long the link lives, `disposition` is `attachment` or `inline`, `on_progress(done, total)` reports bytes (total
        is 0 when unknown), and `timeout` is in seconds."""
        session, fid, fmt, _ = self._resolve(target, file_id, session_id, format)
        _link_checks(expires_in, disposition)
        path = None if to_bytes else _check_dest(_target_path(dest, fid, fmt), overwrite)
        link = await self.files.url(
            session,
            fid,
            expires_in=expires_in,
            format=fmt,
            disposition=disposition,
            expiry_date=expiry_date,
            timeout=timeout,
        )
        return await self.files.download_url(link.url, path, on_progress=on_progress, timeout=timeout)

    async def download_all(
        self,
        generation: Generation,
        dest: str | os.PathLike[str] = ".",
        *,
        stems: bool = True,
        format: str | None = None,
        stem_format: str | None = None,
        overwrite: bool = True,
        **options: Any,
    ) -> dict[str, Path]:
        """Download everything a generation produced into the folder `dest` and return `{name: Path}` (`master`, then each
        stem by instrument name). `stems=False` takes only the main file; `format` applies to the master, `stem_format` to
        stems (default `mid`, the notes; pass `mp3` or `wav` for rendered audio)."""
        folder = Path(dest)
        folder.mkdir(parents=True, exist_ok=True)
        out: dict[str, Any] = {}
        main = generation.file
        if main is not None:
            out["master" if main.role == "master" else (main.role or main.file_id)] = await self.download(
                main, folder / f"{main.file_id}.{V.fmt(format) or DEFAULT_FORMAT}", overwrite=overwrite, **options
            )
        if stems:
            for f in generation.stems:
                sf = V.fmt(stem_format) or "mid"
                out[f.role or f.file_id] = await self.download(
                    f, folder / f"{f.file_id}.{sf}", format=sf, overwrite=overwrite, **options
                )
        return cast("dict[str, Path]", out)

    async def upload(
        self, file: FileInput, *, session_id: str | None = None, filename: str | None = None, **options: Any
    ) -> Any:
        return await self.uploads.create(self._sid(session_id), file, filename=filename, **options)

    async def download_call_files(
        self,
        call: ToolCall,
        dest: str | os.PathLike[str] | None = None,
        *,
        session_id: str | None = None,
        **options: Any,
    ) -> dict[str, Path]:
        """Download every file a `tool_call` lists (`call.files`: ids and metadata, no link) and return `{file_id: Path}`.

        Each is fetched through `POST /v1/download` and saved as `<dest>/<file_id>.<format>` in the format the file has (wav, mp3, ...).
        `dest` defaults to a new temporary folder. `session_id` defaults to this client's session. Do it before placing the sounds:
        links are short-lived, so a handler that waits long should call this again (a fresh link) rather than reuse a path forever.
        Extra keyword options go to `download` (`overwrite`, `timeout`, `on_progress`...)."""
        folder = _call_dest(dest)
        sid = self._sid(session_id)
        out: dict[str, Path] = {}
        for f in call.files:
            out[f.file_id] = cast(
                "Path",
                await self.download(
                    f,
                    folder / f"{f.file_id}.{_call_format(f) or DEFAULT_FORMAT}",
                    session_id=sid,
                    format=_call_format(f),
                    **options,
                ),
            )
        return out

    async def regenerate(
        self,
        track: Track | str,
        *,
        prompt: str | None = None,
        mode: str | None = None,
        chunk_id: str | None = None,
        session_id: str | None = None,
        client_id: str | None = None,
        tools: bool = False,
        **options: Any,
    ) -> Any:
        """Redo ONE sound of the session and leave every other one alone. `track` is a `Track` from `catalyst.sessions.timeline(...)`
        (its `chunk_id` is used) or a `trk_...` id. A `trk_` id repeats across chunks (it names a lane), so pass `chunk_id=` to pick
        one clip. `mode`: `improve_prompt` (default), `vary_params`, or `custom_prompt` (the default when you give `prompt`).

        Returns a `Generation` whose `.file` is the new sound; place it in your editor (download it, then replace the old clip of that
        track). The API does not ask your editor to do it, see `ClientToolRunner.regenerate`. To have the agent do the swap with your
        tools instead, send a chat message such as "redo only the foley stem" through `ClientToolRunner.run`."""
        sid, track_id, chunk, wire = _regen_args(track, chunk_id, session_id, client_id, tools, self)
        result = await self.assets.regenerate(
            sid, track_id, chunk_id=chunk, mode=mode, prompt=prompt, client_id=wire, **options
        )
        return _wrap_result(result, self, AsyncGeneration)


# --------------------------------------------------------------------------------------------------------------------
# Wave and Composer on their own
# --------------------------------------------------------------------------------------------------------------------


class Wave:
    """Only sound generation: `from falcore import Wave`.

    wave = Wave(api_key="fal_live_...")
    sound = wave.generate("rain on a tin roof", duration=4)
    wave.download(sound)
    """

    def __init__(self, api_key: str | None = None, **kw: Any) -> None:
        self._catalyst = Catalyst(api_key, **kw)
        self.generate = self._catalyst.wave.generate
        self.download = self._catalyst.download
        self.upload = self._catalyst.upload

    @property
    def session_id(self) -> str:
        return self._catalyst.session_id

    def __repr__(self) -> str:
        return f"Wave({self._catalyst!r})"


class Composer:
    """Only music composition: `from falcore import Composer`.

    composer = Composer(api_key="fal_live_...")
    song = composer.compose("calm piano", effort="low")
    composer.download(song.master)
    """

    def __init__(self, api_key: str | None = None, **kw: Any) -> None:
        self._catalyst = Catalyst(api_key, **kw)
        self.compose = self._catalyst.composer.compose
        self.download = self._catalyst.download

    @property
    def session_id(self) -> str:
        return self._catalyst.session_id

    def __repr__(self) -> str:
        return f"Composer({self._catalyst!r})"


class AsyncWave:
    def __init__(self, api_key: str | None = None, **kw: Any) -> None:
        self._catalyst = AsyncCatalyst(api_key, **kw)
        self.generate = self._catalyst.wave.generate
        self.download = self._catalyst.download
        self.upload = self._catalyst.upload

    @property
    def session_id(self) -> str:
        return self._catalyst.session_id


class AsyncComposer:
    def __init__(self, api_key: str | None = None, **kw: Any) -> None:
        self._catalyst = AsyncCatalyst(api_key, **kw)
        self.compose = self._catalyst.composer.compose
        self.download = self._catalyst.download

    @property
    def session_id(self) -> str:
        return self._catalyst.session_id


# --------------------------------------------------------------------------------------------------------------------
# MCP
# --------------------------------------------------------------------------------------------------------------------


class CatalystMCP:
    """The Falcore MCP server, from code: `from falcore import CatalystMCP` (it is not called `mcp`, so it never
    collides with the `mcp` package).

        mcp = CatalystMCP(api_key="fal_live_...")
        print(mcp.config("claude-code"))     # the setup for an AI tool
        [t["name"] for t in mcp.tools()]     # what the server offers
        mcp.call("get_usage", {})            # run a tool by hand
    """

    def __init__(self, api_key: str | None = None, *, url: str = MCP_URL, timeout: float = 60.0) -> None:
        key = api_key if api_key is not None else os.environ.get("FALCORE_API_KEY")
        if not key:
            raise FalcoreError("No API key. Pass api_key=... or set the FALCORE_API_KEY environment variable.")
        self._key = key
        self.url = url
        self._timeout = timeout
        self._id = 0
        self._session: str | None = None

    def __repr__(self) -> str:
        return f"CatalystMCP(url={self.url!r}, api_key='{self._key[:9]}****')"

    @staticmethod
    def config(client: str = "claude-code") -> str:
        """Setup text for an AI tool: one of `claude-code`, `claude-desktop`, `cursor`, `vscode`, `windsurf`, `stdio`.
        It never contains your key (it refers to `$FALCORE_API_KEY`)."""
        from .cli import mcp_snippet

        if client not in MCP_CLIENTS:
            raise InvalidRequestError(
                f"Unknown client {client!r}. Use one of {', '.join(MCP_CLIENTS)}.", status=422, code="INVALID_REQUEST"
            )
        return mcp_snippet(client)

    def _rpc(self, method: str, params: Mapping[str, Any] | None = None) -> Any:
        self._id += 1
        headers = {
            "Authorization": f"Bearer {self._key}",
            "Content-Type": "application/json",
            "Accept": "application/json, text/event-stream",
        }
        if self._session:
            headers["Mcp-Session-Id"] = self._session
        body = {"jsonrpc": "2.0", "id": self._id, "method": method, "params": dict(params or {})}
        r = httpx.post(self.url, headers=headers, json=body, timeout=self._timeout)
        self._session = r.headers.get("mcp-session-id", self._session)
        if r.status_code >= 400:
            raise FalcoreError(f"The MCP server answered HTTP {r.status_code}.")
        text = r.text
        if "text/event-stream" in r.headers.get("content-type", ""):
            data = [ln[5:].lstrip() for ln in text.splitlines() if ln.startswith("data:")]
            text = data[-1] if data else "{}"
        msg = json.loads(text)
        if "error" in msg:
            raise FalcoreError(str(msg["error"].get("message", "MCP error")))
        return msg.get("result")

    def tools(self) -> list[dict[str, Any]]:
        """The tools the server offers (`name`, `description`, `inputSchema`)."""
        return list((self._rpc("tools/list") or {}).get("tools", []))

    def call(self, name: str, arguments: Mapping[str, Any] | None = None) -> Any:
        """Run one tool and return its MCP result (`content`, `isError`)."""
        return self._rpc("tools/call", {"name": name, "arguments": dict(arguments or {})})


__all__ = [
    "AsyncCatalyst",
    "AsyncComposer",
    "AsyncGeneration",
    "AsyncWave",
    "Catalyst",
    "CatalystMCP",
    "Composer",
    "Generation",
    "Wave",
]
