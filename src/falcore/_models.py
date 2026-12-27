"""Response models. Unknown fields are kept (`model_extra`), so a newer API never breaks an older SDK."""

from __future__ import annotations

from typing import Any, Generic, Literal, TypeVar

from pydantic import BaseModel, ConfigDict, Field

T = TypeVar("T")

Status = Literal["queued", "running", "needs_input", "completed", "failed", "cancelled"]


class FalcoreModel(BaseModel):
    model_config = ConfigDict(extra="allow", populate_by_name=True)


class File(FalcoreModel):
    """A file the API produced. Download it with `client.files.download(session_id, file.file_id, ...)`."""

    file_id: str
    kind: str
    role: str | None = None
    format: str | None = None
    duration: float | None = None
    size_bytes: int | None = None
    plumes: int = 0
    expires_at: str | None = None
    session_id: str | None = (
        None  # set by the SDK on files it returns, so `catalyst.download(file)` needs no session id
    )


class Usage(FalcoreModel):
    plumes: int = 0
    pricing_version: str | None = None


class ErrorInfo(FalcoreModel):
    code: str
    message: str
    retryable: bool = False
    details: Any = None


class Envelope(FalcoreModel):
    """Every non-stream answer. `data` is route specific; the typed helpers below read the common parts."""

    success: bool = True
    request_id: str
    service: str | None = None
    session_id: str | None = None
    status: Status = "completed"
    data: Any = None
    files: list[File] = Field(default_factory=list)
    usage: Usage = Field(default_factory=Usage)
    error: ErrorInfo | None = None

    @property
    def needs_input(self) -> bool:
        return self.status == "needs_input"

    @property
    def reply(self) -> str | None:
        """The assistant's text for a chat turn, when there is one."""
        if isinstance(self.data, dict):
            for key in ("reply", "message", "text"):
                if isinstance(self.data.get(key), str):
                    return str(self.data[key])
        return None

    @property
    def plan_markdown(self) -> str | None:
        if isinstance(self.data, dict):
            plan = self.data.get("plan")
            if isinstance(plan, dict) and isinstance(plan.get("markdown"), str):
                return str(plan["markdown"])
            if isinstance(self.data.get("plan_markdown"), str):
                return str(self.data["plan_markdown"])
        return None


class Frame(FalcoreModel):
    """One stream event. `event` is one of: started, progress, narration, message, plan, sound, file, tool_call,
    needs_video, usage, done, error, cancelled (and, on a WebSocket, accepted, connected, pong). `data` depends on it."""

    event: str
    service: str | None = None
    session_id: str | None = None
    request_id: str | None = None
    timestamp: str | None = None
    data: Any = Field(default_factory=dict)
    seq: int | None = None
    id: Any = None

    @property
    def text(self) -> str | None:
        if isinstance(self.data, dict) and isinstance(self.data.get("text"), str):
            return str(self.data["text"])
        return None

    @property
    def file(self) -> File | None:
        if self.event == "file" and isinstance(self.data, dict):
            return File.model_validate(self.data)
        if self.event == "sound" and isinstance(self.data, dict) and isinstance(self.data.get("file"), dict):
            return File.model_validate(self.data["file"])
        return None


SKIPPED_ERROR = "skipped: dependency failed"
"""The error a call is answered with when the call it `depends_on` failed (the exact text Catalyst documents)."""


class ToolCall(FalcoreModel):
    """A tool the agent asks your editor to run (a `tool_call` frame).

    `files` are what to download first (see `Catalyst.download_call_files`). In a multi-call turn (you registered
    `capabilities.multi_call`) every call of the turn carries the same `batch_id`, its 1-based `sequence` and the `total`;
    run them in `sequence` order. `depends_on` is the `sequence` of an earlier call that must succeed first: if it failed, answer this
    call `ToolResult.skipped(call)` instead of running it.
    """

    tool_name: str
    tool_call_id: str | None = None
    arguments: dict[str, Any] = Field(default_factory=dict)
    files: list[File] = Field(default_factory=list)
    batch_id: str | None = None
    sequence: int | None = None
    total: int | None = None
    depends_on: int | None = None

    @property
    def in_batch(self) -> bool:
        """True for a call of a multi-call turn."""
        return self.batch_id is not None


class ToolResult(FalcoreModel):
    """Your answer to one `tool_call`. `success` must be a real boolean: the agent never infers success from a result's presence.

    ToolResult.ok(call, {"placed": [...]})
    ToolResult.fail(call, "download expired")
    ToolResult.skipped(call)                  # its dependency failed
    """

    tool_call_id: str
    success: bool
    data: dict[str, Any] | None = None
    error: str | None = None

    @classmethod
    def ok(cls, call: ToolCall | str, data: Any = None) -> ToolResult:
        """A success. `data` is whatever the tool returned; a non-dict value is wrapped as `{"value": ...}`."""
        payload = data if isinstance(data, dict) or data is None else {"value": data}
        return cls(tool_call_id=_call_id(call), success=True, data=payload)

    @classmethod
    def fail(cls, call: ToolCall | str, error: str, data: dict[str, Any] | None = None) -> ToolResult:
        """A failure; `error` is read by the agent (kept to 500 characters)."""
        return cls(tool_call_id=_call_id(call), success=False, error=str(error)[:500], data=data)

    @classmethod
    def skipped(cls, call: ToolCall | str) -> ToolResult:
        """The answer for a call whose `depends_on` call failed: `success: false`, `error: "skipped: dependency failed"`."""
        return cls(tool_call_id=_call_id(call), success=False, error=SKIPPED_ERROR)

    def to_wire(self) -> dict[str, Any]:
        """The `{tool_call_id, result: {success, data?, error?}}` object the API takes."""
        result: dict[str, Any] = {"success": self.success}
        if self.data is not None:
            result["data"] = self.data
        if self.error is not None:
            result["error"] = self.error
        return {"tool_call_id": self.tool_call_id, "result": result}


def _call_id(call: ToolCall | str) -> str:
    cid = call if isinstance(call, str) else call.tool_call_id
    if not cid:
        raise ValueError("This tool call has no tool_call_id, so it cannot be answered.")
    return cid


class ToolCapabilities(FalcoreModel):
    """What your host can do beyond one tool call per turn, sent with the tool registration.

    `multi_call=True` asks for several calls in one turn (the server honours it only where it is switched on); `max_calls` (1 to 64,
    default 16) is the most you will run from one turn."""

    multi_call: bool = False
    max_calls: int = Field(default=16, ge=1, le=64)


class Chunk(FalcoreModel):
    id: str
    index: int
    start_seconds: float
    end_seconds: float
    context: str | None = None


class Track(FalcoreModel):
    """One sound on the timeline. `start_seconds` / `end_seconds` is where the (trimmed) clip sits on the video's time; `trim_start_seconds`
    is how much of the start of the file is skipped and `trim_end_seconds` how much of its end is dropped."""

    id: str
    kind: str | None = None
    layer: int | None = None
    chunk_id: str | None = None
    file_id: str | None = None
    start_seconds: float = 0.0
    end_seconds: float = 0.0
    trim_start_seconds: float = 0.0
    trim_end_seconds: float = 0.0
    prompt: str | None = None

    @property
    def length_seconds(self) -> float:
        """How long the clip plays on the timeline (never negative)."""
        return max(0.0, self.end_seconds - self.start_seconds)

    @property
    def source_in_seconds(self) -> float:
        """Where in the downloaded file playback starts (the trim at the front). Apply it when placing or mixing the file."""
        return self.trim_start_seconds


class Timeline(FalcoreModel):
    chunks: list[Chunk] = Field(default_factory=list)
    tracks: list[Track] = Field(default_factory=list)

    def track(self, track_id: str) -> Track:
        """The first track with this `trk_...` id (the id repeats across chunks, see `tracks_named`). Raises `KeyError`."""
        for t in self.tracks:
            if t.id == track_id:
                return t
        raise KeyError(f"No track {track_id!r} on this timeline.")

    def tracks_named(self, track_id: str) -> list[Track]:
        """Every clip of a lane: one `trk_...` id names the lane across all chunks."""
        return [t for t in self.tracks if t.id == track_id]

    def by_kind(self, kind: str) -> list[Track]:
        """The tracks of one kind (`ambience`, `foley`, `hard_sfx`, `transition`, `music`), in timeline order."""
        return sorted((t for t in self.tracks if t.kind == kind), key=lambda t: t.start_seconds)


class DownloadLink(FalcoreModel):
    url: str
    expires_at: str | None = None
    file_id: str | None = None


class PlumeBalance(FalcoreModel):
    remaining: int = 0
    used: int = 0
    exhausted: bool = False
    exhausted_at: int | None = None


class UsageKey(FalcoreModel):
    id: str | None = None
    prefix: str | None = None
    mode: str | None = None
    via: str | None = None


class AccountUsage(FalcoreModel):
    """`GET /v1/usage`: balance, this month's use and the limits. Free; works at a zero balance."""

    key: UsageKey = Field(default_factory=UsageKey)
    period: str | None = None
    plumes: PlumeBalance = Field(default_factory=PlumeBalance)
    requests: int = 0
    by_route: dict[str, Any] = Field(default_factory=dict)
    limits: dict[str, Any] = Field(default_factory=dict)
    prices: dict[str, int] = Field(default_factory=dict)
    webhook_configured: bool = False


class RegisteredTool(FalcoreModel):
    """One registered client tool, as `catalyst.tools.list()` returns it. `client_id` is the tool set it belongs to (for tools the SDK
    registered for a session this is `<client>:<session>`, see `falcore.lib.tools.scope_id`)."""

    client_id: str
    name: str
    description: str = ""
    input_schema: dict[str, Any] = Field(default_factory=dict)
    updated_at: int = 0


class ToolRegistration(FalcoreModel):
    """The answer to a registration: which tools were `accepted` and which `rejected` (each `{name, reason}`)."""

    accepted: list[str] = Field(default_factory=list)
    rejected: list[dict[str, Any]] = Field(default_factory=list)
    client_id: str | None = None  # the tool set the SDK registered into (set by the SDK)

    @property
    def ok(self) -> bool:
        return not self.rejected


class BrowserToken(FalcoreModel):
    token: str
    expires_at: int
    expires_in: int
    scopes: list[str] = Field(default_factory=list)
    origin: str | None = None
    mode: str = "live"

    def __repr__(self) -> str:  # the token is a credential
        return f"BrowserToken(token='{self.token[:12]}****', expires_in={self.expires_in}, scopes={self.scopes})"

    __str__ = __repr__


class Page(FalcoreModel, Generic[T]):
    """One page of a list. `next_cursor` is None on the last page."""

    items: list[T] = Field(default_factory=list)
    next_cursor: str | None = None


class UploadPlan(FalcoreModel):
    upload_id: str
    part_size_bytes: int
    part_count: int
    parts_received: list[int] = Field(default_factory=list)
    parts_missing: list[int] = Field(default_factory=list)
