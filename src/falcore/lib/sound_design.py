"""`client.sound_design.score_video(...)`: upload a video, get the plan, optionally edit and approve it, download every layer, optionally mix."""

from __future__ import annotations

import uuid
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING, Any

from .._exceptions import FalcoreError
from .._models import Envelope, File, Timeline

if TYPE_CHECKING:
    from .._client import AsyncFalcore, Falcore

Approve = str | bool | Callable[[str], "bool | str | None"]
AsyncApprove = str | bool | Callable[[str], "bool | str | None | Awaitable[bool | str | None]"]


@dataclass
class ScoreResult:
    session_id: str
    video_id: str
    plan_markdown: str | None
    files: list[File] = field(default_factory=list)
    downloaded: list[Path] = field(default_factory=list)
    mixed: Path | None = None
    envelope: Envelope | None = None
    approved: bool = False


def _decide(approve: Any, plan: str) -> tuple[bool, str | None]:
    """(proceed?, replacement plan). `approve` is "auto"/True, "never"/False/None, or a function(plan) -> bool | edited markdown."""
    if approve in ("auto", True):
        return True, None
    if approve in ("never", False, None):
        return False, None
    verdict = approve(plan)
    if isinstance(verdict, str):
        return True, verdict
    return bool(verdict), None


def _name(f: File, i: int) -> str:
    return f"{i:02d}-{f.role or f.kind}-{f.file_id}.{f.format or 'wav'}"


class SoundDesign:
    def __init__(self, client: Falcore) -> None:
        self._c = client

    def score_video(
        self,
        path: str | Path,
        prompt: str = "Add sound design: ambience, foley and effects.",
        *,
        session_id: str | None = None,
        approve: Approve = "auto",
        edit: Callable[[str], str] | None = None,
        out_dir: str | Path | None = None,
        mix: bool = False,
        timeout: float = 1800.0,
        on_progress: Callable[[str], None] | None = None,
    ) -> ScoreResult:
        """upload -> chat(video) -> plan -> optional `edit(plan)` -> `approve` -> PROCEED -> download every layer -> optional mix.

        `approve`: "auto" proceeds at once; "never" stops at the plan; a function gets the plan markdown and returns True, False or an
        edited markdown. The result's `files` are the layers; `downloaded` their paths when `out_dir` is given."""
        say = on_progress or (lambda _m: None)
        sid = session_id or f"sd-{uuid.uuid4().hex[:16]}"
        say("uploading")
        up = self._c.uploads.create(sid, path)
        video_id = str(up.data["video_id"])
        say("planning")
        env = self._c.chat.create(sid, prompt, video_id=video_id, async_=True).wait(timeout)
        result = ScoreResult(sid, video_id, env.plan_markdown, envelope=env)
        if env.status == "needs_input" and env.plan_markdown is not None:
            plan = env.plan_markdown
            if edit is not None:
                new = edit(plan)
                if new != plan:
                    env = self._c.chat.create(sid, plan_markdown=new)
                    plan = env.plan_markdown or new
            go, replacement = _decide(approve, plan)
            if replacement is not None and replacement != plan:
                env = self._c.chat.create(sid, plan_markdown=replacement)
                plan = env.plan_markdown or replacement
            result.plan_markdown = plan
            if not go:
                result.envelope = env
                return result
            say("generating")
            env = self._c.chat.create(sid, "PROCEED", async_=True).wait(timeout)
            result.approved = True
        result.envelope, result.files = env, list(env.files)
        if out_dir is not None:
            say("downloading")
            target = Path(out_dir)
            target.mkdir(parents=True, exist_ok=True)
            for i, f in enumerate(result.files, start=1):
                saved = self._c.files.download(sid, f.file_id, target / _name(f, i))
                assert isinstance(saved, Path)
                result.downloaded.append(saved)
            if mix:
                from .mix import mix_onto_video

                say("mixing")
                timeline: Timeline = self._c.sessions.timeline(sid)
                layers = {f.file_id: p for f, p in zip(result.files, result.downloaded, strict=False)}
                result.mixed = mix_onto_video(path, timeline, layers, target / "mixed.mp4")
        elif mix:
            raise FalcoreError("mix=True needs out_dir.")
        return result


class AsyncSoundDesign:
    def __init__(self, client: AsyncFalcore) -> None:
        self._c = client

    async def score_video(
        self,
        path: str | Path,
        prompt: str = "Add sound design: ambience, foley and effects.",
        *,
        session_id: str | None = None,
        approve: AsyncApprove = "auto",
        edit: Callable[[str], str] | None = None,
        out_dir: str | Path | None = None,
        mix: bool = False,
        timeout: float = 1800.0,
        on_progress: Callable[[str], None] | None = None,
    ) -> ScoreResult:
        import asyncio
        import inspect

        say = on_progress or (lambda _m: None)
        sid = session_id or f"sd-{uuid.uuid4().hex[:16]}"
        say("uploading")
        up = await self._c.uploads.create(sid, path)
        video_id = str(up.data["video_id"])
        say("planning")
        env = await (await self._c.chat.create(sid, prompt, video_id=video_id, async_=True)).wait(timeout)
        result = ScoreResult(sid, video_id, env.plan_markdown, envelope=env)
        if env.status == "needs_input" and env.plan_markdown is not None:
            plan = env.plan_markdown
            if edit is not None:
                new = edit(plan)
                if new != plan:
                    env = await self._c.chat.create(sid, plan_markdown=new)
                    plan = env.plan_markdown or new
            if callable(approve):
                verdict = approve(plan)
                if inspect.isawaitable(verdict):
                    verdict = await verdict
                go, replacement = (True, verdict) if isinstance(verdict, str) else (bool(verdict), None)
            else:
                go, replacement = _decide(approve, plan)
            if replacement is not None and replacement != plan:
                env = await self._c.chat.create(sid, plan_markdown=replacement)
                plan = env.plan_markdown or replacement
            result.plan_markdown = plan
            if not go:
                result.envelope = env
                return result
            say("generating")
            env = await (await self._c.chat.create(sid, "PROCEED", async_=True)).wait(timeout)
            result.approved = True
        result.envelope, result.files = env, list(env.files)
        if out_dir is not None:
            say("downloading")
            target = Path(out_dir)
            target.mkdir(parents=True, exist_ok=True)
            for i, f in enumerate(result.files, start=1):
                saved = await self._c.files.download(sid, f.file_id, target / _name(f, i))
                assert isinstance(saved, Path)
                result.downloaded.append(saved)
            if mix:
                from .mix import mix_onto_video

                say("mixing")
                timeline = await self._c.sessions.timeline(sid)
                layers = {f.file_id: p for f, p in zip(result.files, result.downloaded, strict=False)}
                result.mixed = await asyncio.to_thread(mix_onto_video, path, timeline, layers, target / "mixed.mp4")
        elif mix:
            raise FalcoreError("mix=True needs out_dir.")
        return result
