"""A simple sound-design editor driven by Catalyst: the SDK loop, a multi-call turn, a failed dependency, a one-stem redo.

The "editor" is an in-memory timeline (no UI, no video editing: sound design only). It implements the 11 tools of the editor protocol v1
(`editor_get_state`, `editor_place_sounds`, ...) plus a few of its own (`list_tracks`, `add_track`, `rename_track`, `trim_clip`,
`split_clip`, `set_clip_name`, `export_sound_stems`). `ClientToolRunner` registers them, streams the chat, runs every call the agent
sends (several per turn), answers them in one `client_tool_results` array and skips a call whose dependency failed.

    python examples/sound_design_editor.py --demo                  # offline, against a scripted fake Catalyst (no key, no network)
    FALCORE_API_KEY=fal_live_... python examples/sound_design_editor.py --video cut.mp4 "add sound design"   # the real API

Everything below `class SimpleEditor` is what you would write in your own plugin; the parts to copy are `SimpleEditor.handlers()` (tool name
to function), `SimpleEditor.context()` (what the agent sees) and `drive()`.
"""

from __future__ import annotations

import argparse
import copy
import json
import os
import sys
import tempfile
import wave
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parent))

from falcore import Catalyst, ClientToolRunner, Param, Tool, ToolCall, ToolResult
from falcore.lib.editor import (
    EDITOR_CAPABILITIES,
    EditorClip,
    EditorContext,
    Timebase,
    VideoClip,
    facade_tools,
)


@dataclass
class Clip:
    id: int
    trk: str  # the Catalyst track id; it repeats across chunks, so one trk names a lane's clips
    kind: str
    lane: str  # which editor track it sits on
    file_id: str
    path: str
    media_start: float  # where it begins, in seconds of the video
    trim_start: float = 0.0
    trim_end: float = 0.0
    visible: float = 0.0
    gain_db: float = 0.0
    fade_in: float = 0.0
    fade_out: float = 0.0
    muted: bool = False
    name: str = ""
    ducks: list[dict[str, float]] = field(default_factory=list)
    crossfade_with: list[int] = field(default_factory=list)


class EditorError(Exception):
    """A failure to report to the agent (it reads the message and decides what to do)."""


class SimpleEditor:
    """An in-memory sound-design timeline. `download` is the SDK's `runner.download_files`, set by `drive()`."""

    def __init__(self, video_seconds: float = 60.0, *, video_start: float = 3600.0, sample_rate: int = 48000) -> None:
        self.video_seconds = video_seconds
        self.video_start = video_start  # where the video clip begins on the sequence (01:00:00:00)
        self.sample_rate = sample_rate
        self.playhead = 0.0
        self.tracks: list[dict[str, str]] = []
        self.clips: dict[int, Clip] = {}
        self.markers: list[dict[str, Any]] = []
        self._next_clip = 1
        self._undo: list[tuple[dict[int, Clip], list[dict[str, str]], list[dict[str, Any]]]] = []
        self.download: Any = None  # (call) -> {file_id: Path}

    # ---------------------------------------------------------------- what the agent sees
    def context(self) -> EditorContext:
        """Sent with every chat turn, so the agent sees the editor as it is NOW (including geometry, so sync is exact)."""
        return EditorContext(
            video_seconds=self.video_seconds,
            playhead=self.playhead,
            sample_rate=self.sample_rate,
            timebase=Timebase(fps_num=24000, fps_den=1001),
            video_clip=VideoClip(
                clip_id="v1", sequence_start_seconds=self.video_start, source_in_seconds=0.0, speed=1.0
            ),
            clips=[
                EditorClip(
                    id=c.id,
                    name=c.name,
                    role=c.lane,
                    start=c.media_start,
                    duration=c.visible,
                    volume=c.gain_db,
                    muted=c.muted,
                )
                for c in self.clips.values()
            ],
        )

    def seq_time(self, media_seconds: float) -> float:
        """Media time of the video to sequence time (speed 1, not reversed)."""
        return self.video_start + media_seconds

    # ---------------------------------------------------------------- helpers
    def _snapshot(self) -> None:
        self._undo.append((copy.deepcopy(self.clips), copy.deepcopy(self.tracks), copy.deepcopy(self.markers)))

    def _lane(self, name: str) -> str:
        if not any(t["name"] == name for t in self.tracks):
            self.tracks.append({"name": name, "kind": name.rsplit("_track", 1)[0]})
        return name

    def _of(self, track_ids: list[str]) -> list[Clip]:
        found = [c for c in self.clips.values() if c.trk in track_ids]
        missing = sorted(set(track_ids) - {c.trk for c in found})
        if missing and not found:
            raise EditorError(f"no placed sound for {missing}")
        return found

    @staticmethod
    def _wav_seconds(path: str) -> float:
        with wave.open(path, "rb") as w:
            return w.getnframes() / w.getframerate()

    # ---------------------------------------------------------------- the 11 protocol tools
    def editor_get_state(self, call: ToolCall) -> dict[str, Any]:
        return self.context().to_wire()

    def editor_place_sounds(self, call: ToolCall) -> ToolResult:
        """Download each file, place it at its start time (mapped onto the sequence) with its trim, gain and fades. A sound that fails to
        download goes in `failed`; the call succeeds when at least one sound was placed."""
        items = call.arguments["items"]
        self._snapshot()
        paths: dict[str, Path] = {}
        errors: dict[str, str] = {}
        for ref in call.files:  # one at a time, so one expired link fails one sound, not all of them
            try:
                paths.update(self.download(call.model_copy(update={"files": [ref]})))
            except Exception as exc:
                errors[ref.file_id] = str(exc) or type(exc).__name__
        placed: list[dict[str, Any]] = []
        failed: list[dict[str, str]] = []
        for it in items:
            path = paths.get(it["file_id"])
            if path is None:
                failed.append({"track_id": it["track_id"], "error": errors.get(it["file_id"], "download failed")})
                continue
            lane = self._lane(it.get("lane") or f"{it['kind']}_track_1")
            file_seconds = self._wav_seconds(str(path))
            visible = it.get("visible_seconds") or max(
                0.0, file_seconds - it.get("trim_start_seconds", 0.0) - it.get("trim_end_seconds", 0.0)
            )
            clip = Clip(
                id=self._next_clip,
                trk=it["track_id"],
                kind=it["kind"],
                lane=lane,
                file_id=it["file_id"],
                path=str(path),
                media_start=it["start_seconds"],
                trim_start=it.get("trim_start_seconds", 0.0),
                trim_end=it.get("trim_end_seconds", 0.0),
                visible=visible,
                gain_db=it.get("gain_db", 0.0),
                fade_in=it.get("fade_in_seconds", 0.0),
                fade_out=it.get("fade_out_seconds", 0.0),
                name=f"{it['kind']} [{it['track_id']}]",
            )
            self._next_clip += 1
            self.clips[clip.id] = clip
            placed.append(
                {
                    "track_id": it["track_id"],
                    "clip_id": str(clip.id),
                    "sequence_start_seconds": round(self.seq_time(clip.media_start), 3),
                    "snapped_by_seconds": 0.0,
                }
            )
        if not placed:
            self._undo.pop()
            return ToolResult.fail(
                call, failed[0]["error"] if failed else "nothing to place", {"placed": [], "failed": failed}
            )
        return ToolResult.ok(
            call, {"placed": placed, "failed": failed, "message": f"Placed {len(placed)} of {len(items)} sounds."}
        )

    def editor_set_gain(self, call: ToolCall) -> dict[str, Any]:
        a = call.arguments
        self._snapshot()
        clips = self._of(a["track_ids"])
        for c in clips:
            c.gain_db = max(-96.0, min(24.0, (c.gain_db if a.get("mode") == "adjust" else 0.0) + a["db"]))
        return {"changed": len(clips)}

    def editor_set_fades(self, call: ToolCall) -> dict[str, Any]:
        a = call.arguments
        self._snapshot()
        clips = self._of(a["track_ids"])
        for c in clips:
            c.fade_in = a.get("fade_in_seconds", c.fade_in)
            c.fade_out = a.get("fade_out_seconds", c.fade_out)
        return {"changed": len(clips)}

    def editor_crossfade(self, call: ToolCall) -> dict[str, Any]:
        a = call.arguments
        self._snapshot()
        pool = (
            self._of(a["track_ids"]) if a.get("track_ids") else [c for c in self.clips.values() if c.kind == "ambience"]
        )
        pairs = 0
        for x in pool:
            for y in pool:
                if (
                    x.id < y.id
                    and x.media_start < y.media_start + y.visible
                    and y.media_start < x.media_start + x.visible
                ):
                    x.crossfade_with.append(y.id)
                    pairs += 1
        return {"crossfades": pairs}

    def editor_duck(self, call: ToolCall) -> dict[str, Any]:
        a = call.arguments
        self._snapshot()
        under = "dialogue" if a["under"] == "dialogue" else "hard_sfx"
        triggers = [c for c in self.clips.values() if c.kind == under or c.lane.startswith(under)]
        targets = (
            self._of(a["targets"])
            if a.get("targets")
            else [c for c in self.clips.values() if c.kind in ("music", "ambience")]
        )
        for t in targets:
            for g in triggers:
                t.ducks.append(
                    {
                        "start": g.media_start,
                        "end": g.media_start + g.visible,
                        "reduce_db": a.get("reduce_db", 10.0),
                        "fade": a.get("fade_seconds", 0.5),
                    }
                )
        return {"keyframed": len(targets), "under": len(triggers)}

    def editor_mark_cues(self, call: ToolCall) -> dict[str, Any]:
        self._snapshot()
        for m in call.arguments["markers"]:
            self.markers.append({"seconds": m["seconds"], "name": m["name"], "comment": m.get("comment", "")})
        return {"added": len(call.arguments["markers"])}

    def editor_remove_sounds(self, call: ToolCall) -> dict[str, Any]:
        self._snapshot()
        clips = self._of(call.arguments["track_ids"])
        for c in clips:
            del self.clips[c.id]
        return {"removed": len(clips)}

    def editor_mute_sounds(self, call: ToolCall) -> dict[str, Any]:
        self._snapshot()
        clips = self._of(call.arguments["track_ids"])
        for c in clips:
            c.muted = bool(call.arguments["muted"])
        return {"changed": len(clips)}

    def editor_undo(self, call: ToolCall) -> dict[str, Any]:
        steps = int(call.arguments.get("steps", 1))
        if not self._undo:
            raise EditorError("nothing to undo")
        undone = 0
        for _ in range(min(steps, len(self._undo))):
            self.clips, self.tracks, self.markers = self._undo.pop()
            undone += 1
        return {"undone": undone}

    def editor_set_playhead(self, call: ToolCall) -> dict[str, Any]:
        self.playhead = float(call.arguments["seconds"])
        return {"playhead": self.playhead}

    # ---------------------------------------------------------------- extra tools of this editor (sound design only)
    def list_tracks(self, call: ToolCall) -> dict[str, Any]:
        return {
            "tracks": [{**t, "clips": [c.id for c in self.clips.values() if c.lane == t["name"]]} for t in self.tracks]
        }

    def add_track(self, call: ToolCall) -> dict[str, Any]:
        name = call.arguments["name"]
        if any(t["name"] == name for t in self.tracks):
            raise EditorError(f"track {name!r} exists")
        self._snapshot()
        self.tracks.append({"name": name, "kind": call.arguments.get("kind", "sfx")})
        return {"name": name}

    def rename_track(self, call: ToolCall) -> dict[str, Any]:
        old, new = call.arguments["name"], call.arguments["new_name"]
        track = next((t for t in self.tracks if t["name"] == old), None)
        if track is None:
            raise EditorError(f"no track {old!r}")
        self._snapshot()
        track["name"] = new
        for c in self.clips.values():
            if c.lane == old:
                c.lane = new
        return {"name": new}

    def trim_clip(self, call: ToolCall) -> dict[str, Any]:
        a = call.arguments
        clip = self.clips.get(int(a["clip_id"]))
        if clip is None:
            raise EditorError(f"no clip {a['clip_id']}")
        self._snapshot()
        clip.trim_start += a.get("start_seconds", 0.0)
        clip.visible = max(0.01, clip.visible - a.get("start_seconds", 0.0) - a.get("end_seconds", 0.0))
        clip.media_start += a.get("start_seconds", 0.0)
        return {"clip_id": clip.id, "visible_seconds": clip.visible}

    def split_clip(self, call: ToolCall) -> dict[str, Any]:
        clip = self.clips.get(int(call.arguments["clip_id"]))
        at = float(call.arguments["at_seconds"])
        if clip is None or not clip.media_start < at < clip.media_start + clip.visible:
            raise EditorError("the split point must be inside the clip")
        self._snapshot()
        right = copy.deepcopy(clip)
        right.id, self._next_clip = self._next_clip, self._next_clip + 1
        right.trim_start = clip.trim_start + (at - clip.media_start)
        right.media_start, right.visible = at, clip.media_start + clip.visible - at
        clip.visible = at - clip.media_start
        self.clips[right.id] = right
        return {"left": clip.id, "right": right.id}

    def set_clip_name(self, call: ToolCall) -> dict[str, Any]:
        clip = self.clips.get(int(call.arguments["clip_id"]))
        if clip is None:
            raise EditorError(f"no clip {call.arguments['clip_id']}")
        self._snapshot()
        clip.name = call.arguments["name"]
        return {"clip_id": clip.id}

    def export_sound_stems(self, call: ToolCall) -> dict[str, Any]:
        """A manifest of the stems (one per lane): the file each clip plays, where, and at what level. No audio is rendered."""
        lanes: dict[str, list[dict[str, Any]]] = {}
        for c in sorted(self.clips.values(), key=lambda c: c.media_start):
            lanes.setdefault(c.lane, []).append(
                {
                    "clip_id": c.id,
                    "file_id": c.file_id,
                    "start": c.media_start,
                    "trim_start": c.trim_start,
                    "visible": c.visible,
                    "gain_db": c.gain_db,
                    "muted": c.muted,
                }
            )
        return {"stems": [{"lane": lane, "clips": clips} for lane, clips in lanes.items()], "markers": self.markers}

    # ---------------------------------------------------------------- registration
    def extra_tools(self) -> list[Tool]:
        clip_id = Param("clip_id", "integer", "The clip's id from editor_get_state", required=True)
        return [
            Tool("list_tracks", "List the editor's audio tracks and the clips on each."),
            Tool(
                "add_track",
                "Add an empty audio track.",
                params=[
                    Param("name", "string", "Track name", required=True),
                    Param("kind", "string", "ambience, foley, hard_sfx, music"),
                ],
            ),
            Tool(
                "rename_track",
                "Rename an audio track.",
                params=[Param("name", "string", required=True), Param("new_name", "string", required=True)],
            ),
            Tool(
                "trim_clip",
                "Trim seconds off the start and/or end of a clip.",
                params=[clip_id, Param("start_seconds", "number"), Param("end_seconds", "number")],
            ),
            Tool(
                "split_clip",
                "Split a clip in two at a time (seconds of the video).",
                params=[clip_id, Param("at_seconds", "number", required=True)],
            ),
            Tool("set_clip_name", "Rename a clip.", params=[clip_id, Param("name", "string", required=True)]),
            Tool("export_sound_stems", "Write a manifest of the stems (one per lane) for handoff. Read-only."),
        ]

    def handlers(self) -> dict[str, Any]:
        names = [t["name"] for t in facade_tools()] + [t.name for t in self.extra_tools()]
        return {n: getattr(self, n) for n in names}


def drive(editor: SimpleEditor, catalyst: Catalyst, *, validate: bool = True) -> ClientToolRunner:
    """Wire the editor to the SDK: the 11 façade tools and the extras, multi-call on, the editor's state sent every turn."""
    runner = ClientToolRunner(
        catalyst,
        "simple-editor",
        editor_context=editor.context,
        capabilities=EDITOR_CAPABILITIES,
        validate_arguments=validate,
    )
    runner.add_all(facade_tools() + editor.extra_tools(), editor.handlers())
    editor.download = runner.download_files
    return runner


def regenerate_stem(
    editor: SimpleEditor, catalyst: Catalyst, runner: ClientToolRunner, kind: str, *, prompt: str | None = None
) -> int:
    """Redo ONLY one stem: ask for a new sound for that lane's track, download it and swap just those clips. Returns how many were swapped."""
    timeline = catalyst.sessions.timeline(catalyst.session_id)
    track = timeline.by_kind(kind)[0]
    result = runner.regenerate(track, prompt=prompt)
    new = result.files[0]
    path = catalyst.download(new, Path(tempfile.mkdtemp(prefix="falcore-")), format=new.format or "wav")
    swapped = 0
    for clip in editor.clips.values():
        if clip.trk == track.id:
            clip.file_id, clip.path = new.file_id, str(path)
            swapped += 1
    return swapped


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("message", nargs="?", default="Add sound design to my cut")
    ap.add_argument("--demo", action="store_true", help="run against a scripted fake Catalyst: offline, no key")
    ap.add_argument("--video", help="a video (MP4) to score, for the real API")
    ap.add_argument(
        "--redo", metavar="KIND", help="after the first turn, regenerate only this stem (foley, ambience, hard_sfx)"
    )
    args = ap.parse_args(argv)
    editor = SimpleEditor()
    if args.demo:
        import httpx
        from fake_catalyst import FakeCatalyst

        fake = FakeCatalyst()
        catalyst = Catalyst(
            "fal_test_demo", base_url="https://fake.catalyst.test", http_client=httpx.Client(transport=fake.transport())
        )
        catalyst.update_session_id("sdk-demo")
    else:
        if not os.environ.get("FALCORE_API_KEY"):
            ap.error("set FALCORE_API_KEY (or use --demo)")
        catalyst = Catalyst()
    runner = drive(editor, catalyst)
    narrate = lambda f: print(f"  [{f.event}] {f.text}") if f.event in ("narration", "message") and f.text else None  # noqa: E731
    env = runner.run(
        message=args.message, on_frame=narrate, upload_video=(lambda: args.video) if args.video else None, video_id=None
    )
    print("Agent:", env.reply)
    if args.redo:
        swapped = regenerate_stem(editor, catalyst, runner, args.redo)
        print(f"Regenerated {args.redo}: swapped {swapped} clip(s), others untouched.")
    print(json.dumps(editor.export_sound_stems(ToolCall(tool_name="export_sound_stems")), indent=1))
    return 0


if __name__ == "__main__":
    sys.exit(main())
