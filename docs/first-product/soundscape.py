#!/usr/bin/env python3
"""Soundscape Studio: turn a scene description into a small sound kit (three ambience layers and a music bed).

    python soundscape.py "rainy night street" --mood calm --out kit/
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from falcore import (
    APIConnectionError,
    APIStatusError,
    AuthenticationError,
    Catalyst,
    FalcoreError,
    InvalidRequestError,
    QuotaExceededError,
    RateLimitError,
)


def ambience_prompts(scene: str, mood: str) -> list[str]:
    """Three layers that sit together: a bed, close detail and distant depth."""
    return [
        f"{scene}, steady ambient bed, {mood} mood",
        f"{scene}, close detail sounds, {mood} mood",
        f"{scene}, distant background layers, {mood} mood",
    ]


def build_kit(catalyst: Catalyst, scene: str, mood: str, out: Path, music_seconds: int, background: bool) -> dict:
    out.mkdir(parents=True, exist_ok=True)
    spent = 0

    # 1. Check the balance first (free, and works at a zero balance).
    balance = catalyst.usage.get().plumes.remaining
    print(f"Balance: {balance} plumes")
    if balance <= 0:
        raise SystemExit("No plumes left. Ask your administrator to top up, or use a fal_test_ key.")

    # 2. Three ambience layers in one call.
    prompts = ambience_prompts(scene, mood)
    print(f"Generating {len(prompts)} ambience layers...")
    sounds = catalyst.wave.generate(prompts=prompts, duration=8)
    spent += sounds.usage.plumes
    files = []
    for i, (prompt, f) in enumerate(zip(prompts, sounds.files), start=1):
        path = catalyst.download(f, out / f"ambience-{i}.mp3")
        files.append({"name": path.name, "role": "ambience", "prompt": prompt, "file_id": f.file_id})
        print(f"  saved {path}")

    # 3. A music bed. Short tracks can be waited for; long ones run in the background.
    music_prompt = f"{mood} underscore for: {scene}"
    print(f"Composing {music_seconds}s of music{' in the background' if background else ''}...")
    if background:
        job = catalyst.composer.compose(music_prompt, effort="low", duration=music_seconds, async_=True)
        env = job.wait(timeout=600, on_progress=lambda e: print(f"  music is {e.status}"))
        master = next(f for f in env.files if f.role == "master")
        spent += env.usage.plumes
    else:
        song = catalyst.composer.compose(music_prompt, effort="low", duration=music_seconds)
        master = song.master
        spent += song.usage.plumes
    path = catalyst.download(master, out / "music.mp3")
    files.append({"name": path.name, "role": "music", "prompt": music_prompt, "file_id": master.file_id})
    print(f"  saved {path}")

    # 4. Write down what was made.
    manifest = {"scene": scene, "mood": mood, "session_id": catalyst.session_id, "plumes_spent": spent, "files": files}
    (out / "manifest.json").write_text(json.dumps(manifest, indent=2))
    print(f"Done. {spent} plumes spent. Manifest: {out / 'manifest.json'}")
    return manifest


def main() -> int:
    ap = argparse.ArgumentParser(description="Build a sound kit from a scene description.")
    ap.add_argument("scene", help='for example "rainy night street"')
    ap.add_argument("--mood", default="calm")
    ap.add_argument("--out", type=Path, default=Path("kit"))
    ap.add_argument("--music-seconds", type=int, default=30)
    ap.add_argument("--background", action="store_true", help="run the music as a background job")
    args = ap.parse_args()

    try:
        catalyst = Catalyst()  # reads FALCORE_API_KEY (and FALCORE_BASE_URL when you point it at the mock)
    except FalcoreError as e:  # for example: no key is set
        print(e, file=sys.stderr)
        return 1
    try:
        build_kit(catalyst, args.scene, args.mood, args.out, args.music_seconds, args.background)
    except InvalidRequestError as e:
        print(f"Check your input: {e.message}", file=sys.stderr)
    except AuthenticationError as e:
        print(f"Your key was refused ({e.code}). Check FALCORE_API_KEY.", file=sys.stderr)
    except QuotaExceededError as e:
        print(f"Out of plumes: {e.details}. Nothing was charged for the failed call.", file=sys.stderr)
    except RateLimitError as e:
        print(f"Slow down: try again in {e.retry_after or 'a few'} seconds.", file=sys.stderr)
    except APIConnectionError:
        print("Could not reach the API. Check your network and try again.", file=sys.stderr)
    except APIStatusError as e:
        print(f"The API said {e.status} {e.code}. Quote request {e.request_id} to support.", file=sys.stderr)
    else:
        return 0
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
