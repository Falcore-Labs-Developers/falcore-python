"""The `falcore` command: a thin wrapper over the Python SDK.

falcore login                      save your key (kept in ~/.config/falcore/config.json, mode 600)
falcore usage                      balance and limits
falcore sound "rain on a tin roof" -o rain.wav
falcore compose "calm piano" -d 30 -o piano.mp3
falcore chat "what can you do?"
falcore score clip.mp4 -o sounds/  upload, plan, approve, download every layer
falcore mcp config claude-code     print the setup for an AI tool
"""

from __future__ import annotations

import argparse
import getpass
import json
import os
import sys
import uuid
from collections.abc import Callable, Sequence
from pathlib import Path
from typing import Any, TextIO

from . import Falcore
from ._base_client import mask_key
from ._exceptions import APIStatusError, FalcoreError
from ._version import __version__

MCP_URL = "https://api.falcorelabs.com/mcp"


def config_path() -> Path:
    return Path(os.environ.get("FALCORE_CONFIG", Path.home() / ".config" / "falcore" / "config.json"))


def saved_key() -> str | None:
    try:
        return str(json.loads(config_path().read_text()).get("api_key")) or None
    except (OSError, ValueError):
        return None


def mcp_snippet(client: str) -> str:
    snippets = {
        "claude-code": f'claude mcp add --transport http falcore {MCP_URL} --header "Authorization: Bearer $FALCORE_API_KEY"',
        "claude-desktop": json.dumps(
            {
                "mcpServers": {
                    "falcore": {
                        "command": "npx",
                        "args": ["-y", "@falcore/mcp"],
                        "env": {"FALCORE_API_KEY": "<your key>"},
                    }
                }
            },
            indent=2,
        ),
        "cursor": json.dumps(
            {
                "mcpServers": {
                    "falcore": {"url": MCP_URL, "headers": {"Authorization": "Bearer ${env:FALCORE_API_KEY}"}}
                }
            },
            indent=2,
        ),
        "vscode": json.dumps(
            {
                "servers": {
                    "falcore": {
                        "type": "http",
                        "url": MCP_URL,
                        "headers": {"Authorization": "Bearer ${input:falcore-key}"},
                    }
                },
                "inputs": [
                    {"id": "falcore-key", "type": "promptString", "description": "Falcore API key", "password": True}
                ],
            },
            indent=2,
        ),
        "windsurf": json.dumps(
            {
                "mcpServers": {
                    "falcore": {"serverUrl": MCP_URL, "headers": {"Authorization": "Bearer ${env:FALCORE_API_KEY}"}}
                }
            },
            indent=2,
        ),
        "stdio": "FALCORE_API_KEY=<your key> npx -y @falcore/mcp",
    }
    return snippets[client]


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="falcore", description="Falcore: sound effects, music and sound design for video.")
    p.add_argument("--version", action="version", version=f"falcore {__version__}")
    p.add_argument("--base-url", help="API host (default https://api.falcorelabs.com)")
    p.add_argument("--json", action="store_true", help="print machine-readable JSON")
    sub = p.add_subparsers(dest="cmd", required=True)
    sub.add_parser("login", help="save your API key")
    sub.add_parser("usage", help="balance and limits")
    s = sub.add_parser("sound", help="generate a sound effect")
    s.add_argument("prompt")
    s.add_argument("-o", "--out", default="sound.wav")
    s.add_argument("-d", "--duration", type=float)
    s.add_argument("--session")
    c = sub.add_parser("compose", help="compose music")
    c.add_argument("prompt")
    c.add_argument("-o", "--out", default="music.mp3")
    c.add_argument("-d", "--duration", type=float)
    c.add_argument("--effort", choices=["low", "mid"])
    c.add_argument("--session")
    ch = sub.add_parser("chat", help="talk to the agent (streams the reply)")
    ch.add_argument("message")
    ch.add_argument("--session", default="cli")
    sc = sub.add_parser("score", help="sound-design a video")
    sc.add_argument("video")
    sc.add_argument("-p", "--prompt", default="Add sound design: ambience, foley and effects.")
    sc.add_argument("-o", "--out", default="sounds")
    sc.add_argument("-y", "--yes", action="store_true", help="approve the plan without asking")
    sc.add_argument("--session")
    m = sub.add_parser("mcp", help="MCP setup")
    msub = m.add_subparsers(dest="mcp_cmd", required=True)
    mc = msub.add_parser("config", help="print the setup for an AI tool")
    mc.add_argument("client", choices=["claude-code", "claude-desktop", "cursor", "vscode", "windsurf", "stdio"])
    return p


def run(
    argv: Sequence[str] | None = None,
    *,
    make_client: Callable[[str | None, str | None], Falcore] | None = None,
    out: TextIO | None = None,
    err: TextIO | None = None,
    ask: Callable[[str], str] = input,
    secret: Callable[[str], str] = getpass.getpass,
) -> int:
    out, err = out or sys.stdout, err or sys.stderr
    args = build_parser().parse_args(argv)

    def say(text: str = "") -> None:
        print(text, file=out)

    if args.cmd == "mcp":
        say(mcp_snippet(args.client))
        return 0
    if args.cmd == "login":
        key = secret("Falcore API key: ").strip()
        if not key.startswith("fal_"):
            print("That does not look like a Falcore key (it starts with fal_live_ or fal_test_).", file=err)
            return 2
        path = config_path()
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps({"api_key": key}))
        path.chmod(0o600)
        say(f"Saved {mask_key(key)} to {path}")
        return 0

    found = os.environ.get("FALCORE_API_KEY") or saved_key()
    client = (make_client or (lambda k, b: Falcore(api_key=k, base_url=b, timeout=None)))(found, args.base_url)
    try:
        return _dispatch(args, client, say, ask, err, out)
    except APIStatusError as exc:
        print(f"Error: {exc}", file=err)
        if exc.code == "QUOTA_EXCEEDED":
            print("You are out of plumes. Check `falcore usage`.", file=err)
        return 1
    except FalcoreError as exc:
        print(f"Error: {exc}", file=err)
        return 1


def _dispatch(
    args: argparse.Namespace,
    client: Falcore,
    say: Callable[..., None],
    ask: Callable[[str], str],
    err: TextIO,
    out: TextIO,
) -> int:
    def sid(given: str | None) -> str:
        return given or f"cli-{uuid.uuid4().hex[:10]}"

    def show(obj: Any) -> None:
        say(json.dumps(obj, indent=2, default=str))

    if args.cmd == "usage":
        u = client.usage.get()
        if args.json:
            show(u.model_dump())
        else:
            say(
                f"{u.plumes.remaining} plumes left ({u.plumes.used} used this month, {u.requests} requests); key {u.key.prefix or ''} ({u.key.mode})"
            )
            if u.plumes.exhausted:
                say("The balance has run out: new generation requests are refused until you add plumes.")
        return 0
    if args.cmd == "sound":
        s = sid(args.session)
        env = client.wave.generate(s, args.prompt, duration=args.duration)
        path = client.files.download(s, env.files[0].file_id, args.out)
        assert isinstance(path, Path)
        say(json.dumps({"file": str(path), "request_id": env.request_id}) if args.json else f"Saved {path}")
        return 0
    if args.cmd == "compose":
        s = sid(args.session)
        job = client.composer.compose(s, args.prompt, effort=args.effort, duration=args.duration, async_=True)
        env = job.wait(on_progress=lambda e: print(f"  {e.status}", file=err))
        fmt = Path(args.out).suffix.lstrip(".") or None
        path = client.files.download(s, env.files[0].file_id, args.out, format=fmt)
        assert isinstance(path, Path)
        say(json.dumps({"file": str(path), "request_id": env.request_id}) if args.json else f"Saved {path}")
        return 0
    if args.cmd == "chat":
        with client.chat.stream(args.session, args.message) as stream:
            for text in stream.text():
                out.write(text)
                out.flush()
            say()
            stream.get_final()
        return 0
    if args.cmd == "score":

        def approve(plan: str) -> bool:
            if args.yes:
                return True
            say(plan[:2000] + ("\n..." if len(plan) > 2000 else ""))
            return ask("\nProceed with this plan? [y/N] ").strip().lower() in ("y", "yes")

        result = client.sound_design.score_video(
            args.video,
            args.prompt,
            session_id=args.session,
            approve=approve,
            out_dir=args.out,
            on_progress=lambda m: print(f"  {m}", file=err),
        )
        if args.json:
            show(
                {
                    "session_id": result.session_id,
                    "approved": result.approved,
                    "files": [str(p) for p in result.downloaded],
                }
            )
        elif result.approved:
            say(f"{len(result.downloaded)} layers saved to {args.out}/")
        else:
            say("Plan not approved; nothing was generated.")
        return 0
    return 2


def main() -> None:
    sys.exit(run())
