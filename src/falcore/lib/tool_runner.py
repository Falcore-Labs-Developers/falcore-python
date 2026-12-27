"""Run the agent's calls to tools in YOUR editor or plugin. You register tool definitions; when the agent asks for one, the runner calls
your function and answers with `client_tool_result(s)`, turn after turn, until the agent is done or needs you.

    runner = ClientToolRunner(catalyst, "my-editor", capabilities=EDITOR_CAPABILITIES, editor_context=lambda: ctx)
    runner.add(place_sounds_tool, place_sounds)         # handler(call: ToolCall) -> dict | ToolResult
    reply = runner.run(message="add sound design to my cut")

With `capabilities=ToolCapabilities(multi_call=True)` the agent may send several calls in one turn (a batch). The runner then runs them
in `sequence` order, answers a call whose `depends_on` call failed with `skipped: dependency failed` without running it, and sends every
answer in one `client_tool_results` array (or in chunks of `answer_chunk_size`, the "partial resume" the API allows). One call per turn
still goes out as `client_tool_result`, exactly as before.
"""

from __future__ import annotations

import inspect
from collections.abc import Awaitable, Callable, Sequence
from pathlib import Path
from typing import TYPE_CHECKING, Any, TypeVar

from .._exceptions import FalcoreError
from .._models import Envelope, Frame, ToolCall, ToolCapabilities, ToolResult
from . import _schema_check
from .editor import EditorContext, editor_context_to_wire
from .tools import Tool

if TYPE_CHECKING:
    from .._client import AsyncFalcore, Falcore

F = TypeVar("F", bound=Callable[..., Any])
Handler = Callable[[ToolCall], Any]
ContextSource = Callable[[], "dict[str, Any] | EditorContext | None"]
ResultHook = Callable[[ToolCall, ToolResult], None]


def _definition(
    name: str, fn: Callable[..., Any], description: str | None, input_schema: dict[str, Any] | None
) -> dict[str, Any]:
    return {
        "name": name,
        "description": description or (inspect.getdoc(fn) or name).split("\n\n")[0],
        "input_schema": input_schema or {"type": "object", "properties": {}},
    }


def _result(data: Any) -> dict[str, Any]:
    return {
        "success": True,
        "data": data if isinstance(data, dict) else ({"value": data} if data is not None else None),
    }


def _calls_of(frames: Sequence[Frame]) -> list[ToolCall]:
    return [ToolCall.model_validate(f.data) for f in frames if f.event == "tool_call"]


def _as_result(call: ToolCall, value: Any) -> ToolResult:
    """What a handler returned, as a `ToolResult` for `call`: a `ToolResult` is kept (its id is set to the call's), anything else is a success."""
    if isinstance(value, ToolResult):
        return value.model_copy(update={"tool_call_id": _id_of(call)})
    return ToolResult.ok(_id_of(call), value)


def _id_of(call: ToolCall) -> str:
    if not call.tool_call_id:
        raise FalcoreError(f"The agent's call to {call.tool_name!r} has no tool_call_id, so it cannot be answered.")
    return call.tool_call_id


def _failure(call: ToolCall, exc: BaseException) -> ToolResult:
    return ToolResult.fail(_id_of(call), str(exc) or type(exc).__name__)


class _Base:
    def __init__(
        self,
        client_id: str,
        editor_context: ContextSource | None,
        max_turns: int,
        capabilities: ToolCapabilities | dict[str, Any] | None = None,
        validate_arguments: bool = False,
        answer_chunk_size: int | None = None,
        timeout: float | None = None,
        on_result: ResultHook | None = None,
    ) -> None:
        if answer_chunk_size is not None and answer_chunk_size < 1:
            raise FalcoreError("answer_chunk_size must be at least 1.")
        self.client_id = client_id
        self.editor_context = editor_context
        self.max_turns = max_turns
        self.capabilities = (
            ToolCapabilities.model_validate(capabilities) if isinstance(capabilities, dict) else capabilities
        )
        self.validate_arguments = validate_arguments
        self.answer_chunk_size = answer_chunk_size
        self.timeout = timeout
        self.on_result = on_result
        self._handlers: dict[str, Handler] = {}
        self._defs: list[dict[str, Any]] = []
        self._registered: set[str] = set()
        self._session_id: str | None = None

    def tool(
        self, name: str | None = None, *, description: str | None = None, input_schema: dict[str, Any] | None = None
    ) -> Callable[[F], F]:
        """Decorator: `@runner.tool(description="Place a clip", input_schema={...})` on a function that takes the `ToolCall` and returns a dict
        (or a `ToolResult`, to report a failure with data)."""

        def wrap(fn: F) -> F:
            tool_name = name or fn.__name__
            self._handlers[tool_name] = fn
            self._defs = [d for d in self._defs if d["name"] != tool_name] + [
                _definition(tool_name, fn, description, input_schema)
            ]
            return fn

        return wrap

    def add(self, tool: Tool | dict[str, Any], handler: Handler) -> None:
        """Register a tool you described with `Tool(...)` (or a dict) together with the function that runs it."""
        definition = tool.to_definition() if isinstance(tool, Tool) else dict(tool)
        name = str(definition["name"])
        self._handlers[name] = handler
        self._defs = [d for d in self._defs if d["name"] != name] + [definition]

    def add_all(self, tools: Sequence[Tool | dict[str, Any]], handlers: dict[str, Handler]) -> None:
        """Register several tools at once; `handlers` maps tool name to function. Every tool needs a handler (a missing one raises)."""
        for tool in tools:
            definition = tool.to_definition() if isinstance(tool, Tool) else dict(tool)
            name = str(definition["name"])
            if name not in handlers:
                raise FalcoreError(f"No handler given for tool {name!r}.")
            self.add(definition, handlers[name])

    @property
    def definitions(self) -> list[dict[str, Any]]:
        return list(self._defs)

    def _caps(self) -> dict[str, Any] | None:
        c = self.capabilities
        return {"multi_call": c.multi_call, "max_calls": c.max_calls} if c is not None else None

    def _session(self, client: Any, session_id: str | None) -> str:
        """The session a run belongs to: the one you pass, else a `Catalyst` client's own session."""
        sid = session_id or getattr(client, "session_id", None)
        if not sid:
            raise FalcoreError("run() needs a session id; pass session_id=... (a Catalyst client supplies its own).")
        return str(sid)

    @staticmethod
    def _is_catalyst(client: Any) -> bool:
        return hasattr(client, "_tool_scope")

    def _chat_args(
        self,
        client: Any,
        session: str,
        message: str | None,
        video_id: str | None,
        answers: list[ToolResult],
        single: bool,
    ) -> tuple[tuple[Any, ...], dict[str, Any]]:
        """Arguments for `chat.stream` on either client. A `Catalyst` takes the message first and scopes `client_id` to the session.
        One answer to a plain call goes as `client_tool_result`; several, or any answer to a batch call, as `client_tool_results`."""
        kw: dict[str, Any] = {
            "video_id": video_id,
            "client_id": self.client_id,
            "editor_context": self._context(),
        }
        if self.timeout is not None:
            kw["timeout"] = self.timeout
        if answers:
            wire = [a.to_wire() for a in answers]
            if single and len(wire) == 1:
                kw["client_tool_result"] = wire[0]
            else:
                kw["client_tool_results"] = wire
        if self._is_catalyst(client):
            return (None if answers else message,), {**kw, "session_id": session}
        return (session, None if answers else message), kw

    def _context(self) -> dict[str, Any] | None:
        return editor_context_to_wire(self.editor_context()) if self.editor_context else None

    @staticmethod
    def _order(calls: list[ToolCall]) -> list[ToolCall]:
        """Run order: by `sequence` (a batch), else as they arrived."""
        return sorted(calls, key=lambda c: c.sequence if c.sequence is not None else 0)

    def _gate(self, call: ToolCall, failed: set[int]) -> tuple[ToolResult | None, Handler | None]:
        """Decide what happens to a call before running it: an immediate answer (skipped, unknown tool, bad arguments) or its handler."""
        if call.depends_on is not None and call.depends_on in failed:
            return ToolResult.skipped(_id_of(call)), None
        handler = self._handlers.get(call.tool_name)
        if handler is None:
            return ToolResult.fail(_id_of(call), f"No handler registered for tool {call.tool_name!r}."), None
        if self.validate_arguments:
            schema = next((d["input_schema"] for d in self._defs if d["name"] == call.tool_name), None)
            problems = _schema_check.check(call.arguments, schema) if isinstance(schema, dict) else []
            if problems:
                return ToolResult.fail(_id_of(call), "invalid arguments: " + "; ".join(problems[:3])), None
        return None, handler

    def _settle(self, call: ToolCall, outcome: ToolResult, failed: set[int]) -> ToolResult:
        if not outcome.success and call.sequence is not None:
            failed.add(call.sequence)
        if self.on_result:
            self.on_result(call, outcome)
        return outcome

    def _next_chunk(self, outbox: list[ToolResult]) -> tuple[list[ToolResult], list[ToolResult]]:
        n = self.answer_chunk_size or len(outbox)
        return outbox[:n], outbox[n:]

    def _seed(self, results: Sequence[ToolResult | dict[str, Any]] | None) -> list[ToolResult]:
        out: list[ToolResult] = []
        for r in results or []:
            if isinstance(r, ToolResult):
                out.append(r)
            else:
                res = r.get("result", {})
                out.append(
                    ToolResult(
                        tool_call_id=str(r["tool_call_id"]),
                        success=bool(res.get("success")),
                        data=res.get("data"),
                        error=res.get("error"),
                    )
                )
        return out


class ClientToolRunner(_Base):
    """Drive a chat turn by turn: send, run the tools the agent asks for, answer, repeat. `client` is a `Catalyst` (or `Falcore`).

    `capabilities` is sent with the registration (`ToolCapabilities(multi_call=True, max_calls=16)`; `EDITOR_CAPABILITIES` is the editor
    protocol's). `editor_context` is called before EVERY request so the agent always sees the editor as it is now; return a dict or an
    `EditorContext`. `validate_arguments=True` checks each call's arguments against its tool's `input_schema` and answers a bad call with
    a failure instead of running it. `answer_chunk_size=n` sends answers n at a time (partial resume). `timeout` is the per-request
    timeout in seconds. `on_result(call, result)` is called after each call (progress UI).
    """

    def __init__(
        self,
        client: Falcore,
        client_id: str,
        *,
        editor_context: ContextSource | None = None,
        max_turns: int = 25,
        capabilities: ToolCapabilities | dict[str, Any] | None = None,
        validate_arguments: bool = False,
        answer_chunk_size: int | None = None,
        timeout: float | None = None,
        on_result: ResultHook | None = None,
    ) -> None:
        super().__init__(
            client_id,
            editor_context,
            max_turns,
            capabilities,
            validate_arguments,
            answer_chunk_size,
            timeout,
            on_result,
        )
        self._c: Any = client

    def register(self, *, mode: str = "replace", session_id: str | None = None) -> Any:
        """Tell the API which tools you can run (and `capabilities`, when set). On a `Catalyst` client they are registered for the
        session (its own, or `session_id`)."""
        if self._is_catalyst(self._c):
            return self._c.tools.register(
                self._defs,
                client_id=self.client_id,
                session_id=session_id,
                mode=mode,
                strict=False,
                capabilities=self._caps(),
            )
        return self._c.tools.register(self.client_id, self._defs, mode=mode, capabilities=self._caps())

    def download_files(
        self, call: ToolCall, dest: str | Path | None = None, *, session_id: str | None = None
    ) -> dict[str, Path]:
        """Download the files a call lists (`call.files`) and return `{file_id: Path}`. Call it from a handler, before placing sounds."""
        sid = session_id or self._session_id
        if hasattr(self._c, "download_call_files"):
            return self._c.download_call_files(call, dest, session_id=sid)
        if not sid:
            raise FalcoreError("download_files needs a session id (pass session_id=... or call it during run()).")
        folder = Path(dest) if dest is not None else Path.cwd()
        folder.mkdir(parents=True, exist_ok=True)
        return {
            f.file_id: Path(self._c.files.download(sid, f.file_id, folder / f"{f.file_id}.{f.format or 'mp3'}"))
            for f in call.files
        }

    def regenerate(
        self,
        track: Any,
        *,
        prompt: str | None = None,
        mode: str | None = None,
        chunk_id: str | None = None,
        session_id: str | None = None,
    ) -> Any:
        """Redo ONE sound (a `Track` from the timeline, or a `trk_...` id) and leave the others as they are. Returns the API answer; its
        `.files[0]` is the new sound, which you place in the editor yourself (the API does not call your tools for this)."""
        sid = self._session(self._c, session_id or self._session_id)
        if hasattr(self._c, "regenerate"):
            return self._c.regenerate(track, prompt=prompt, mode=mode, chunk_id=chunk_id, session_id=sid)
        track_id = getattr(track, "id", track)
        chunk = chunk_id or getattr(track, "chunk_id", None)
        return self._c.assets.regenerate(sid, track_id, chunk_id=chunk, mode=mode, prompt=prompt)

    def run(
        self,
        session_id: str | None = None,
        message: str | None = None,
        *,
        video_id: str | None = None,
        on_frame: Callable[[Frame], None] | None = None,
        upload_video: Callable[[], str] | None = None,
        results: Sequence[ToolResult | dict[str, Any]] | None = None,
    ) -> Envelope:
        """Send `message`, run every tool the agent asks for, and return the final answer. If the agent says it needs a video,
        `upload_video()` (returning a path) is called once and the message repeated with it.

        `results` resumes a turn: answers (`ToolResult`s, or the `{tool_call_id, result}` dicts) to calls the agent already made, for
        example after your plugin restarted. They are sent first, in place of `message`."""
        session_id = self._session(self._c, session_id)
        self._session_id = session_id
        if self._is_catalyst(self._c) and session_id not in self._registered:
            self.register(session_id=session_id)
            self._registered.add(session_id)
        outbox = self._seed(results)
        single = False
        for _ in range(self.max_turns):
            chunk, outbox = self._next_chunk(outbox)
            args, kw = self._chat_args(self._c, session_id, message, video_id, chunk, single)
            with self._c.chat.stream(*args, **kw) as stream:
                frames: list[Frame] = []
                needs_video = False
                for frame in stream:
                    frames.append(frame)
                    if on_frame:
                        on_frame(frame)
                    if frame.event == "needs_video":
                        needs_video = True
                calls = _calls_of(frames)
                if not calls and not needs_video and not outbox:
                    return stream.get_final()
                if not calls and not needs_video:
                    stream.get_final()  # raises the stream's error, if it had one
            if needs_video:
                if upload_video is None:
                    raise FalcoreError("The agent needs a video; pass upload_video=lambda: 'path.mp4'.")
                video_id = str(self._c.uploads.create(session_id, upload_video()).data["video_id"])
                outbox = []
                continue
            if not calls:
                continue  # a partial answer was accepted; send the rest
            outbox = self._run_calls(calls)
            single = not any(c.in_batch for c in calls)
        raise FalcoreError(f"The agent was still asking for tools after {self.max_turns} turns.")

    def _run_calls(self, calls: list[ToolCall]) -> list[ToolResult]:
        failed: set[int] = set()
        out: list[ToolResult] = []
        for call in self._order(calls):
            early, handler = self._gate(call, failed)
            if early is None and handler is not None:
                try:
                    outcome = _as_result(call, handler(call))
                except Exception as exc:  # the agent is told, and decides what to do
                    outcome = _failure(call, exc)
            else:
                outcome = early  # type: ignore[assignment]
            out.append(self._settle(call, outcome, failed))
        return out


class AsyncClientToolRunner(_Base):
    """The asyncio `ClientToolRunner`: `register`, `run`, `regenerate` and `download_files` are awaited; handlers may be `async def`."""

    def __init__(
        self,
        client: AsyncFalcore,
        client_id: str,
        *,
        editor_context: ContextSource | None = None,
        max_turns: int = 25,
        capabilities: ToolCapabilities | dict[str, Any] | None = None,
        validate_arguments: bool = False,
        answer_chunk_size: int | None = None,
        timeout: float | None = None,
        on_result: ResultHook | None = None,
        handler_timeout: float | None = None,
    ) -> None:
        super().__init__(
            client_id,
            editor_context,
            max_turns,
            capabilities,
            validate_arguments,
            answer_chunk_size,
            timeout,
            on_result,
        )
        self.handler_timeout = handler_timeout
        self._c: Any = client

    async def register(self, *, mode: str = "replace", session_id: str | None = None) -> Any:
        if self._is_catalyst(self._c):
            return await self._c.tools.register(
                self._defs,
                client_id=self.client_id,
                session_id=session_id,
                mode=mode,
                strict=False,
                capabilities=self._caps(),
            )
        return await self._c.tools.register(self.client_id, self._defs, mode=mode, capabilities=self._caps())

    async def download_files(
        self, call: ToolCall, dest: str | Path | None = None, *, session_id: str | None = None
    ) -> dict[str, Path]:
        sid = session_id or self._session_id
        if hasattr(self._c, "download_call_files"):
            return await self._c.download_call_files(call, dest, session_id=sid)
        if not sid:
            raise FalcoreError("download_files needs a session id (pass session_id=... or call it during run()).")
        folder = Path(dest) if dest is not None else Path.cwd()
        folder.mkdir(parents=True, exist_ok=True)
        return {
            f.file_id: Path(await self._c.files.download(sid, f.file_id, folder / f"{f.file_id}.{f.format or 'mp3'}"))
            for f in call.files
        }

    async def regenerate(
        self,
        track: Any,
        *,
        prompt: str | None = None,
        mode: str | None = None,
        chunk_id: str | None = None,
        session_id: str | None = None,
    ) -> Any:
        sid = self._session(self._c, session_id or self._session_id)
        if hasattr(self._c, "regenerate"):
            return await self._c.regenerate(track, prompt=prompt, mode=mode, chunk_id=chunk_id, session_id=sid)
        track_id = getattr(track, "id", track)
        chunk = chunk_id or getattr(track, "chunk_id", None)
        return await self._c.assets.regenerate(sid, track_id, chunk_id=chunk, mode=mode, prompt=prompt)

    async def run(
        self,
        session_id: str | None = None,
        message: str | None = None,
        *,
        video_id: str | None = None,
        on_frame: Callable[[Frame], None] | None = None,
        upload_video: Callable[[], str] | None = None,
        results: Sequence[ToolResult | dict[str, Any]] | None = None,
    ) -> Envelope:
        session_id = self._session(self._c, session_id)
        self._session_id = session_id
        if self._is_catalyst(self._c) and session_id not in self._registered:
            await self.register(session_id=session_id)
            self._registered.add(session_id)
        outbox = self._seed(results)
        single = False
        for _ in range(self.max_turns):
            chunk, outbox = self._next_chunk(outbox)
            args, kw = self._chat_args(self._c, session_id, message, video_id, chunk, single)
            stream = await self._c.chat.stream(*args, **kw)
            async with stream:
                frames: list[Frame] = []
                needs_video = False
                async for frame in stream:
                    frames.append(frame)
                    if on_frame:
                        on_frame(frame)
                    if frame.event == "needs_video":
                        needs_video = True
                calls = _calls_of(frames)
                if not calls and not needs_video and not outbox:
                    return await stream.get_final()
                if not calls and not needs_video:
                    await stream.get_final()
            if needs_video:
                if upload_video is None:
                    raise FalcoreError("The agent needs a video; pass upload_video=lambda: 'path.mp4'.")
                video_id = str((await self._c.uploads.create(session_id, upload_video())).data["video_id"])
                outbox = []
                continue
            if not calls:
                continue
            outbox = await self._run_calls(calls)
            single = not any(c.in_batch for c in calls)
        raise FalcoreError(f"The agent was still asking for tools after {self.max_turns} turns.")

    async def _run_calls(self, calls: list[ToolCall]) -> list[ToolResult]:
        import asyncio

        failed: set[int] = set()
        out: list[ToolResult] = []
        for call in self._order(calls):
            early, handler = self._gate(call, failed)
            if early is None and handler is not None:
                try:
                    value = handler(call)
                    if isinstance(value, Awaitable):
                        value = await (asyncio.wait_for(value, self.handler_timeout) if self.handler_timeout else value)
                    outcome = _as_result(call, value)
                except TimeoutError:
                    outcome = ToolResult.fail(_id_of(call), f"timed out after {self.handler_timeout} s")
                except Exception as exc:
                    outcome = _failure(call, exc)
            else:
                outcome = early  # type: ignore[assignment]
            out.append(self._settle(call, outcome, failed))
        return out
