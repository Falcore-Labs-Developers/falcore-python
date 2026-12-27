"""Everything an editor plugin needs to be driven by Catalyst's sound-design agent, besides the loop itself (`ClientToolRunner`).

    from falcore.lib.editor import EditorContext, Timebase, VideoClip, facade_tools

    ctx = EditorContext(video_seconds=60, playhead=12.0, sample_rate=48000,
                        timebase=Timebase(fps_num=24000, fps_den=1001),
                        video_clip=VideoClip(clip_id="v1", sequence_start_seconds=3600.0))
    runner = ClientToolRunner(catalyst, "my-editor", editor_context=lambda: ctx,
                              capabilities=EDITOR_CAPABILITIES)
    for definition in facade_tools():          # the 11 sound-design tools of editor protocol v1
        runner.add(definition, handlers[definition["name"]])

The façade (`editor_get_state`, `editor_place_sounds`, `editor_set_gain`, `editor_set_fades`, `editor_crossfade`, `editor_duck`,
`editor_mark_cues`, `editor_remove_sounds`, `editor_mute_sounds`, `editor_undo`, `editor_set_playhead`) is sound design only. A host may
register extra tools of its own next to it (never for video editing; Catalyst rejects tools that imitate generation).
"""

from __future__ import annotations

import copy
import json
from typing import Any

from pydantic import Field

from .. import _validate as V
from .._models import FalcoreModel, ToolCapabilities
from ._facade_schema import FACADE

FACADE_TOOL_NAMES: tuple[str, ...] = tuple(t["name"] for t in FACADE["tools"])
"""The names of the 11 façade tools, in protocol order."""

EDITOR_CAPABILITIES = ToolCapabilities(**FACADE["capabilities"])
"""The capabilities the protocol file registers with: `multi_call=True`, `max_calls=16`."""

PLACE_SOUNDS = "editor_place_sounds"
"""The façade tool whose `items` Catalyst can fill in code; its schema carries `x-falcore-role: place_sounds`."""


def facade_tools(*, only: list[str] | tuple[str, ...] | None = None) -> list[dict[str, Any]]:
    """The façade tool definitions (`{name, description, input_schema}`), as Catalyst expects them. A fresh copy each call.
    `only` keeps just those names (a host that implements a subset must still answer the others with a failure, so prefer all 11)."""
    tools = copy.deepcopy(FACADE["tools"])
    if only is not None:
        unknown = sorted(set(only) - set(FACADE_TOOL_NAMES))
        if unknown:
            raise ValueError(f"Not façade tools: {unknown}. Known: {list(FACADE_TOOL_NAMES)}")
        tools = [t for t in tools if t["name"] in only]
    return tools


class Timebase(FalcoreModel):
    """The sequence's frame rate, so the host can place sounds on frame boundaries. 23.976 fps is `fps_num=24000, fps_den=1001`."""

    fps_num: int = Field(gt=0)
    fps_den: int = Field(default=1, gt=0)
    drop_frame: bool = False

    @property
    def fps(self) -> float:
        return self.fps_num / self.fps_den


class VideoClip(FalcoreModel):
    """Where the analysed video sits on the sequence, so media time maps to sequence time:
    `sequence_time = sequence_start_seconds + (media_time - source_in_seconds) / speed` (mirrored when `reverse`)."""

    clip_id: str | int | None = None
    sequence_start_seconds: float = 0.0
    source_in_seconds: float = 0.0
    speed: float = Field(default=1.0, gt=0)
    reverse: bool = False


class MarkedArea(FalcoreModel):
    """The in/out marks, in seconds of the video. "the marked area" in a prompt means this window."""

    start_seconds: float
    end_seconds: float


class EditorClip(FalcoreModel):
    """One clip as the editor shows it: `id`, `name`, `role` (the lane or kind), `start`, `duration` (seconds), `volume` (dB), `muted`."""

    id: str | int
    name: str | None = None
    role: str | None = None
    start: float | None = None
    duration: float | None = None
    volume: float | None = None
    muted: bool | None = None


class EditorContext(FalcoreModel):
    """What your editor shows right now, sent with every chat turn (`editor_context`). The agent reads it to answer "lower the music" or
    "mark from 12 to 40", and to place sounds in sequence time. It is data to the agent, never instructions.

    Only set what you know. Geometry (`timebase`, `sample_rate`, `video_clip`, `sequence_start_timecode`) is optional but makes sync
    exact: Catalyst checks it and drops a malformed field. The whole context must stay under 24,000 bytes when serialised (Catalyst answers 422 above that); send fewer `clips` if needed.
    """

    video_seconds: float | None = None
    marked_area: MarkedArea | None = None
    playhead: float | None = None
    clips: list[EditorClip] | None = None
    timebase: Timebase | None = None
    sample_rate: int | None = None
    sequence_start_timecode: str | None = None
    video_clip: VideoClip | None = None

    def to_wire(self) -> dict[str, Any]:
        """The JSON-ready dict: unset fields are left out, extra fields you added are kept."""
        return self.model_dump(mode="json", exclude_none=True)


EDITOR_CONTEXT_MAX_BYTES = 24_000
"""The largest `editor_context` Catalyst accepts (serialised JSON)."""


def editor_context_to_wire(value: Any) -> dict[str, Any] | None:
    """An `EditorContext` or a plain dict as the dict that goes on the wire (None stays None). Raises `InvalidRequestError`
    before sending when it is larger than `EDITOR_CONTEXT_MAX_BYTES`, so you get the cause instead of a 422 mid-turn."""
    if value is None:
        return None
    wire = value.to_wire() if isinstance(value, EditorContext) else dict(value)
    size = len(json.dumps(wire, default=str))
    if size > EDITOR_CONTEXT_MAX_BYTES:
        raise V.bad("editor_context", f"is {size} bytes; the limit is {EDITOR_CONTEXT_MAX_BYTES}. Send fewer clips.")
    return wire
