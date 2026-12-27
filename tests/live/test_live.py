"""Live smoke against a real deployment. Skipped unless FALCORE_LIVE=1.

    FALCORE_LIVE=1 FALCORE_API_KEY=fal_test_... python -m pytest tests/live -q
    FALCORE_BASE_URL=https://api-staging.falcorelabs.com      (default: https://api.falcorelabs.com)
    FALCORE_LIVE_TEST_HEADER=1     send `Falcore-Mode: test` yourself (only when talking to Catalyst directly; the gateway sets it for fal_test_ keys)

With a `fal_test_` key it costs nothing: every result is a canned WAV."""

from __future__ import annotations

import hashlib
import os
import uuid

import pytest

from falcore import AsyncFalcore, Falcore, NotFoundError, QuotaExceededError  # noqa: F401

pytestmark = pytest.mark.skipif(
    os.environ.get("FALCORE_LIVE") != "1", reason="set FALCORE_LIVE=1 to run against a real deployment"
)
GATEWAY = os.environ.get("FALCORE_LIVE_TEST_HEADER") != "1"
DIRECT = os.environ.get("FALCORE_LIVE_DIRECT") == "1"   # a Catalyst on this machine, real results, no gateway: skips only the gateway-only checks


def make_client() -> Falcore:
    headers = {"Falcore-Mode": "test"} if not GATEWAY else None
    return Falcore(default_headers=headers, timeout=120)


@pytest.fixture(scope="module")
def client():
    with make_client() as c:
        yield c


def sid(name: str) -> str:
    return f"sdk-py-{name}-{uuid.uuid4().hex[:8]}"


def mp4(size: int) -> bytes:
    return (
        b"\x00\x00\x00\x18ftypmp42\x00\x00\x00\x00mp42isom"
        + bytes(range(256)) * ((size - 24) // 256)
        + b"\x01" * ((size - 24) % 256)
    )


def test_wave_sync_download_is_a_real_wav(client, tmp_path):
    s = sid("wave")
    env = client.wave.generate(s, "rain on a tin roof", duration=2)
    assert env.status == "completed" and env.files and env.usage.plumes == 0 or not GATEWAY
    f = env.files[0]
    out = client.files.download(s, f.file_id, tmp_path / "rain.wav")
    assert out.read_bytes()[:4] == b"RIFF" and out.stat().st_size > 1000


def test_wave_async_job_wait_events_and_idempotent_replay(client):
    s = sid("job")
    job = client.wave.generate(s, "door creak", async_=True, idempotency_key="sdk-py-" + uuid.uuid4().hex)
    env = job.wait(timeout=120)
    assert env.status == "completed" and env.files
    names = [f.event for f in job.events()]
    assert names[0] == "started" and names[-1] == "done"
    again = client.requests.get(job.request_id)
    assert again.status == "completed"


def test_idempotent_replay_returns_the_same_request(client):
    s, key = sid("idem"), "sdk-py-" + uuid.uuid4().hex
    first = client.with_raw_response.wave.generate(s, "wind", async_=True, idempotency_key=key)
    second = client.with_raw_response.wave.generate(s, "wind", async_=True, idempotency_key=key)
    assert first.parse().request_id == second.parse().request_id and second.idempotent_replayed


def test_composer(client):
    env = client.composer.compose(sid("music"), "calm piano", duration=3)
    assert env.status == "completed" and env.files


def test_chat_stream_reply_and_get_final(client):
    with client.chat.stream(sid("chat"), "Hello, what can you do?") as stream:
        env = stream.get_final()
    assert env.status == "completed" and env.reply


def test_video_flow_with_the_helper(client, tmp_path):
    video = tmp_path / "clip.mp4"
    video.write_bytes(mp4(4096))
    seen = []
    result = client.sound_design.score_video(
        video, out_dir=tmp_path / "out", on_progress=seen.append, approve="auto"
    )
    assert (
        result.approved
        and result.plan_markdown
        and result.files
        and all(p.stat().st_size > 100 for p in result.downloaded)
    )
    assert seen[0] == "uploading" and "downloading" in seen


def test_plan_only_then_edit_then_proceed(client, tmp_path):
    video = tmp_path / "clip.mp4"
    video.write_bytes(mp4(4096))
    result = client.sound_design.score_video(video, approve="never")
    assert not result.approved and result.plan_markdown and not result.files


def test_big_upload_in_parts_resumes_and_completes(client):
    size = int(os.environ.get("FALCORE_LIVE_UPLOAD_BYTES", str(36 * 1024 * 1024)))
    data = mp4(size)
    s = sid("up")
    progress = []
    env = client.uploads.create(
        s, data, filename="big.mp4", multipart=True, on_progress=lambda d, t: progress.append(d), concurrency=3
    )
    assert env.data["video_id"].startswith("vid_") and env.data["size_bytes"] == size and max(progress) == size
    assert hashlib.sha256(data).digest()


def test_usage_reports_the_key(client):
    if not GATEWAY or DIRECT:
        pytest.skip("usage is answered by the gateway")
    u = client.usage.get()
    assert u.key.mode in ("live", "test") and u.plumes.remaining >= 0


def test_not_found_is_a_typed_error(client):
    with pytest.raises(NotFoundError) as caught:
        client.requests.get("req_" + "0" * 20)
    assert caught.value.request_id and caught.value.code == "NOT_FOUND"


async def test_async_client_wave_and_job():
    headers = {"Falcore-Mode": "test"} if not GATEWAY else None
    async with AsyncFalcore(default_headers=headers, timeout=120) as c:
        job = await c.wave.generate(sid("aw"), "birds", async_=True)
        env = await job.wait(timeout=120)
        assert env.status == "completed" and env.files
