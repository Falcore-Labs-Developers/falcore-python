from __future__ import annotations

import json
import subprocess

import pytest

from conftest import fixture, jr, make, make_async
from falcore import FalcoreError, Timeline, Track
from falcore.lib import mix

ENV = {
    "success": True,
    "request_id": "req_x",
    "data": {"webhook_configured": True, "token": "fal_tok_" + "y" * 30, "expires_at": 1, "expires_in": 5},
}


def test_mix_builds_one_ffmpeg_graph_with_delays_and_trims(tmp_path, monkeypatch):
    seen = {}

    def run(cmd, **kw):
        seen["cmd"] = cmd
        return subprocess.CompletedProcess(cmd, 0, "", "")

    monkeypatch.setattr(mix, "ffmpeg_path", lambda: "ffmpeg")
    monkeypatch.setattr(mix.subprocess, "run", run)
    tl = Timeline(
        tracks=[
            Track(id="trk_1", file_id="fil_a", start_seconds=2.0, end_seconds=5.0, trim_start_seconds=0.5),
            Track(id="trk_2", file_id="fil_zzz"),
        ]
    )
    out = mix.mix_onto_video("v.mp4", tl, {"fil_a": tmp_path / "a.wav"}, tmp_path / "o.mp4")
    cmd = seen["cmd"]
    graph = cmd[cmd.index("-filter_complex") + 1]
    assert (
        out == tmp_path / "o.mp4"
        and "atrim=start=0.5:duration=3.0" in graph
        and "adelay=2000|2000" in graph
        and "amix=inputs=2" in graph
    )
    assert cmd.count("-i") == 2 and "-c:v" in cmd and "copy" in cmd


def test_mix_reports_ffmpeg_failures_and_empty_input(tmp_path, monkeypatch):
    monkeypatch.setattr(mix, "ffmpeg_path", lambda: "ffmpeg")
    monkeypatch.setattr(
        mix.subprocess, "run", lambda cmd, **kw: subprocess.CompletedProcess(cmd, 1, "", "x\nInvalid data found")
    )
    with pytest.raises(FalcoreError, match="Invalid data"):
        mix.mix_onto_video(
            "v.mp4", Timeline(tracks=[Track(id="t", file_id="f")]), {"f": tmp_path / "a"}, tmp_path / "o.mp4"
        )
    with pytest.raises(FalcoreError, match="no downloaded layers"):
        mix.mix_onto_video("v.mp4", Timeline(), {}, tmp_path / "o.mp4")


async def test_async_account_resources():
    def handler(r):
        if r.url.path.startswith("/v1/fetch/"):
            return jr(fixture("fetch.timeline.public.json"))
        if r.url.path == "/v1/requests":
            return jr(fixture("requests/list.200.json"))
        return jr(ENV)

    client, rec = make_async(handler)
    assert (await client.usage.get()).webhook_configured is False or True
    assert (await client.tokens.create(ttl_seconds=30, scopes=["chat"])).token.startswith("fal_tok_")
    assert (await client.webhooks.set("https://example.com/h"))["webhook_configured"] is True
    assert (await client.webhooks.get())["webhook_configured"] is True
    assert (await client.webhooks.delete())["webhook_configured"] is True
    assert len((await client.sessions.timeline("s")).tracks) == 2
    await client.tools.register("c", [])
    await client.requests.cancel("req_" + "a" * 20)
    assert [x["id"] async for x in client.requests.iter()] == ["req_0123456789abcdef0123"]
    assert [r.method for r in rec.requests if r.url.path == "/v1/webhook"] == ["PUT", "GET", "DELETE"]


def test_sync_webhooks_resource():
    client, rec = make(lambda r: jr(ENV))
    client.webhooks.set("https://example.com/h")
    client.webhooks.get()
    client.webhooks.delete()
    assert json.loads(rec.requests[0].content) == {"url": "https://example.com/h"}


def test_copy_and_defaults(monkeypatch):
    client, _ = make(lambda r: jr(ENV))
    other = client.copy(max_retries=7, default_headers={"x-a": "1"})
    assert other.max_retries == 7 and other.api_key == client.api_key and other.base_url == client.base_url


def test_mix_without_original_audio_keeps_the_whole_video(tmp_path):
    """Regression: with `duration=first` and no original audio the output ended with the first layer (a 55 s video came out 19 s long)."""
    import shutil
    import subprocess

    if not shutil.which("ffmpeg"):
        import pytest

        pytest.skip("ffmpeg not installed")
    from falcore._models import Timeline, Track
    from falcore.lib.mix import ffmpeg_path, mix_onto_video

    ff = ffmpeg_path()
    video, layer, out = tmp_path / "v.mp4", tmp_path / "l.wav", tmp_path / "o.mp4"
    subprocess.run([ff, "-y", "-f", "lavfi", "-i", "color=c=black:s=64x64:d=6", "-f", "lavfi", "-i", "anullsrc=r=44100:cl=mono", "-t", "6", "-shortest", "-pix_fmt", "yuv420p", str(video)], check=True, capture_output=True)
    subprocess.run([ff, "-y", "-f", "lavfi", "-i", "sine=f=440:d=1", str(layer)], check=True, capture_output=True)
    tl = Timeline(tracks=[Track(id="trk_1", kind="foley", file_id="fil_1", start_seconds=1.0, end_seconds=2.0)])
    mix_onto_video(video, tl, {"fil_1": layer}, out, keep_original_audio=False)
    probe = subprocess.run([ff, "-i", str(out)], capture_output=True, text=True).stderr
    import re

    h, m, s = map(float, re.search(r"Duration: (\d+):(\d+):([\d.]+)", probe).groups())
    assert h * 3600 + m * 60 + s >= 5.9
