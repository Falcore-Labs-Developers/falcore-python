"""Optional ffmpeg mix of the layers onto the video (`falcore[mix]` installs a bundled ffmpeg; a system ffmpeg works too)."""

from __future__ import annotations

import shutil
import subprocess
from pathlib import Path

from .._exceptions import FalcoreError
from .._models import Timeline


def ffmpeg_path() -> str:
    try:
        import imageio_ffmpeg

        return str(imageio_ffmpeg.get_ffmpeg_exe())
    except ImportError:
        found = shutil.which("ffmpeg")
        if not found:
            raise FalcoreError("Mixing needs ffmpeg: `pip install falcore[mix]` or install ffmpeg.") from None
        return found


def mix_onto_video(
    video: str | Path, timeline: Timeline, layers: dict[str, Path], out: str | Path, *, keep_original_audio: bool = True
) -> Path:
    """Place every downloaded layer on the video at its start time (trims applied) and write `out`. `layers` maps file_id to path."""
    placed = [t for t in timeline.tracks if t.file_id in layers]
    if not placed:
        raise FalcoreError("There are no downloaded layers to mix.")
    cmd = [ffmpeg_path(), "-y", "-i", str(video)]
    parts: list[str] = []
    labels: list[str] = []
    for i, t in enumerate(placed, start=1):
        cmd += ["-i", str(layers[t.file_id or ""])]
        length = max(0.05, t.end_seconds - t.start_seconds)
        delay = int(round(t.start_seconds * 1000))
        parts.append(
            f"[{i}:a]atrim=start={t.trim_start_seconds}:duration={length},asetpts=PTS-STARTPTS,adelay={delay}|{delay}[a{i}]"
        )
        labels.append(f"[a{i}]")
    if keep_original_audio:
        labels.insert(0, "[0:a]")
    # `duration=longest` plus `apad`: the mix never ends before the last layer, and `-shortest` below then cuts it at the end of the video, whether or not the original
    # audio is part of the mix (with `duration=first` and no original audio the output ended with the first layer).
    graph = ";".join(parts) + f";{''.join(labels)}amix=inputs={len(labels)}:normalize=0:duration=longest,apad[mix]"
    cmd += [
        "-filter_complex",
        graph,
        "-map",
        "0:v:0",
        "-map",
        "[mix]",
        "-c:v",
        "copy",
        "-c:a",
        "aac",
        "-shortest",
        str(out),
    ]
    proc = subprocess.run(cmd, capture_output=True, text=True, check=False)  # noqa: S603
    if proc.returncode != 0:
        raise FalcoreError(
            f"ffmpeg failed: {proc.stderr.strip().splitlines()[-1] if proc.stderr.strip() else proc.returncode}"
        )
    return Path(out)
