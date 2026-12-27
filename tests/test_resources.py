from __future__ import annotations

import hashlib
import hmac
import io
import json
import time

import httpx
import pytest

from conftest import fixture, fixture_text, jr, make, make_async, sse
from falcore import (
    JobCancelledError,
    JobFailedError,
    JobTimeoutError,
    QuotaExceededError,
    WebhookVerificationError,
    verify_webhook,
)

ACCEPTED = fixture("requests/async.202.queued.json")


def state(name):
    return fixture(f"requests/get.{name}.json")


# ------------------------------------------------------------------------------------------ request bodies
def test_wave_request_shape():
    client, rec = make(lambda r: jr(fixture("wave.generate.200.json")))
    env = client.wave.generate("sess", "rain", duration=3, steps=20, guidance_scale=4)
    assert rec.requests[0].method == "POST" and rec.requests[0].url.path == "/v1/wave"
    assert rec.json() == {
        "session_id": "sess",
        "model": "wave-apex-v1",
        "input": {"prompt": "rain"},
        "options": {"stream": False, "duration": 3, "steps": 20, "guidance_scale": 4},
    }
    assert env.request_id and env.files and env.files[0].file_id.startswith("fil_")


def test_composer_and_regenerate_and_chat_bodies():
    client, rec = make(lambda r: jr(fixture("composer.compose.200.json")))
    client.composer.compose("s", "calm piano", effort="low", duration=20)
    assert rec.requests[-1].url.path == "/v1/composer/compose"
    assert rec.json() == {
        "session_id": "s",
        "model": "composer-omni-2.5",
        "input": {"prompt": "calm piano"},
        "options": {"stream": False, "effort": "low", "duration": 20},
    }
    client.assets.regenerate("s", "trk_" + "a" * 20, chunk_id="chk_" + "b" * 20, mode="custom_prompt", prompt="softer")
    assert rec.json() == {
        "session_id": "s",
        "track_id": "trk_" + "a" * 20,
        "chunk_id": "chk_" + "b" * 20,
        "mode": "custom_prompt",
        "prompt": "softer",
        "options": {"stream": False},   # the route streams by default; without this the plain call got SSE and failed to parse
    }
    client.chat.create("s", "hello", client_id="c1", editor_context={"fps": 24})
    assert rec.json() == {
        "session_id": "s",
        "input": {"prompt": "hello"},
        "client_id": "c1",
        "editor_context": {"fps": 24},
        "options": {"stream": False},
    }


def test_webhook_needs_async():
    from falcore import InvalidRequestError

    client, _ = make(lambda r: jr(ACCEPTED, 202))
    with pytest.raises(InvalidRequestError):
        client.wave.generate("s", "x", webhook_url="https://example.com/h")


def test_async_returns_a_job_and_sends_the_options():
    client, rec = make(lambda r: jr(ACCEPTED, 202, {"location": "/v1/requests/req_0123456789abcdef0123"}))
    job = client.wave.generate("s", "x", async_=True, webhook_url="https://example.com/h", webhook_secret="s" * 20)
    assert job.request_id == "req_0123456789abcdef0123" and job.status == "queued"
    assert rec.json()["options"] == {
        "stream": False,
        "async": True,
        "webhook_url": "https://example.com/h",
        "webhook_secret": "s" * 20,
    }


# ------------------------------------------------------------------------------------------------ jobs
def job_client(states, **kw):
    seq = list(states)

    def handler(r):
        if r.method == "POST" and r.url.path.endswith("/cancel"):
            return jr(state("cancelled"))
        if r.method == "POST":
            return jr(ACCEPTED, 202)
        return jr(seq.pop(0) if len(seq) > 1 else seq[0])

    return make(handler, **kw)


def test_wait_long_polls_until_completed_and_returns_the_sync_shape():
    client, rec = job_client([state("running"), state("running"), state("completed")])
    job = client.wave.generate("s", "x", async_=True)
    seen = []
    env = job.wait(on_progress=lambda e: seen.append(e.status))
    gets = [r for r in rec.requests if r.method == "GET"]
    assert len(gets) == 3 and all(g.headers["prefer"] == "wait=25" for g in gets)
    assert seen == ["running", "running", "completed"]
    assert env.status == "completed" and env.data == {"count": 1, "requested": 1, "failed": 0} and env.files[0].file_id


def test_wait_returns_needs_input():
    client, _ = job_client([state("needs_input")])
    env = client.wave.generate("s", "x", async_=True).wait()
    assert env.status == "needs_input"


def test_a_failed_job_raises_its_own_error():
    client, _ = job_client([state("failed")])
    job = client.wave.generate("s", "x", async_=True)
    with pytest.raises((JobFailedError, QuotaExceededError)) as caught:
        job.wait()
    assert caught.value.request_id and caught.value.code


def test_a_job_that_failed_with_quota_raises_quota_exceeded():
    body = state("failed")
    body["error"] = {"code": "QUOTA_EXCEEDED", "message": "out", "retryable": False, "details": {"remaining": 0}}
    client, _ = job_client([body])
    with pytest.raises(QuotaExceededError):
        client.wave.generate("s", "x", async_=True).wait()


def test_a_cancelled_job_raises_cancelled():
    client, _ = job_client([state("cancelled")])
    with pytest.raises(JobCancelledError):
        client.wave.generate("s", "x", async_=True).wait()


def test_wait_times_out_without_cancelling(monkeypatch):
    client, rec = job_client([state("running")])
    job = client.wave.generate("s", "x", async_=True)
    t = iter([0.0, 0.0, 100.0, 100.0, 100.0])
    monkeypatch.setattr("falcore._jobs.time.monotonic", lambda: next(t))
    with pytest.raises(JobTimeoutError):
        job.wait(timeout=5)
    assert not any(r.url.path.endswith("/cancel") for r in rec.requests)


def test_cancel_posts_and_updates_status():
    client, rec = job_client([state("running")])
    job = client.wave.generate("s", "x", async_=True)
    assert job.cancel().status == "cancelled" and job.status == "cancelled"


def test_events_replay_resumes_after_a_dropped_connection(sleeps):
    calls = []
    full = fixture_text("requests/events.sse")

    def handler(r):
        if r.method == "POST":
            return jr(ACCEPTED, 202)
        calls.append(r.headers.get("last-event-id"))
        if len(calls) == 1:
            cut = full.index("id: 3")

            def gen():
                yield full[:cut].encode()
                raise httpx.ReadError("dropped")

            return httpx.Response(200, content=gen(), headers={"content-type": "text/event-stream"})
        cut = full.index("id: 3")
        return sse(full[cut:])

    client, _ = make(handler)
    job = client.wave.generate("s", "x", async_=True)
    names = [f.event for f in job.events()]
    assert names == ["started", "progress", "file", "usage", "done"] and calls == [None, "2"]


def test_requests_list_and_pagination():
    pages = [
        {**fixture("requests/list.200.json"), "data": {"requests": [{"id": "a"}], "next_cursor": "c2"}},
        {**fixture("requests/list.200.json"), "data": {"requests": [{"id": "b"}], "next_cursor": None}},
    ]
    seen = []

    def handler(r):
        seen.append(r.url.params.get("cursor"))
        return jr(pages.pop(0))

    client, _ = make(handler)
    assert [x["id"] for x in client.requests.iter(session_id="s", limit=1)] == ["a", "b"] and seen == [None, "c2"]


async def test_async_job_flow():
    seq = [state("running"), state("completed")]

    def handler(r):
        if r.method == "POST":
            return jr(ACCEPTED, 202)
        return jr(seq.pop(0))

    client, _ = make_async(handler)
    job = await client.wave.generate("s", "x", async_=True)
    env = await job.wait()
    assert env.status == "completed" and env.files


# --------------------------------------------------------------------------------------------- raw response
def test_with_raw_response_exposes_headers_and_parse():
    client, _ = make(
        lambda r: jr(
            fixture("wave.generate.200.json"),
            200,
            {
                "idempotent-replayed": "true",
                "ratelimit-remaining": "41",
                "ratelimit-limit": "60",
                "x-plumes-balance": "99",
            },
        )
    )
    raw = client.with_raw_response.wave.generate("s", "x")
    assert (
        raw.status_code == 200
        and raw.idempotent_replayed
        and raw.rate_limit["remaining"] == 41
        and raw.rate_limit["plumes_balance"] == 99
    )
    assert raw.parse().files and raw.request_id == "req_0123456789abcdef0123"


def test_a_job_made_with_raw_responses_still_waits_normally():
    client, _ = job_client([state("completed")])
    raw = client.with_raw_response.wave.generate("s", "x", async_=True)
    job = raw.parse()
    assert job.wait().status == "completed"


# ---------------------------------------------------------------------------------- usage tokens sessions
def test_usage_tokens_sessions_tools():
    def handler(r):
        p = r.url.path
        if p == "/v1/usage":
            return jr(
                {
                    "success": True,
                    "request_id": "req_x",
                    "data": {
                        "key": {"prefix": "fal_live_Ab", "mode": "live", "via": "key"},
                        "period": "2026-11",
                        "plumes": {"remaining": 5, "used": 2, "exhausted": False, "exhausted_at": None},
                        "requests": 3,
                        "limits": {"requests_per_minute": 60},
                        "webhook_configured": False,
                    },
                }
            )
        if p == "/v1/tokens":
            return jr(
                {
                    "success": True,
                    "request_id": "req_x",
                    "data": {
                        "token": "fal_tok_" + "x" * 40,
                        "expires_at": 1,
                        "expires_in": 60,
                        "scopes": ["chat"],
                        "mode": "live",
                    },
                }
            )
        if p.startswith("/v1/fetch/"):
            return jr(fixture("fetch.timeline.public.json"))
        return jr({"success": True, "request_id": "req_x", "data": {"registered": 1}})

    client, rec = make(handler)
    u = client.usage.get()
    assert u.plumes.remaining == 5 and u.key.mode == "live" and u.limits["requests_per_minute"] == 60
    t = client.tokens.create(ttl_seconds=60, scopes=["chat"], origin="https://app.example.com")
    assert t.token.startswith("fal_tok_") and "x" * 40 not in repr(t)
    assert [x for x in rec.requests if x.url.path == "/v1/tokens"][
        0
    ].content == b'{"ttl_seconds":60,"scopes":["chat"],"origin":"https://app.example.com"}'
    tl = client.sessions.timeline("s")
    assert tl.tracks[0].id.startswith("trk_") and tl.chunks[1].index == 1
    client.tools.register("c1", [{"name": "t", "description": "d"}], mode="replace")
    assert rec.json() == {"client_id": "c1", "tools": [{"name": "t", "description": "d"}], "mode": "replace"}


# ----------------------------------------------------------------------------------------------- files
def test_files_url_and_download_with_progress_and_atomic_write(tmp_path):
    blob = b"RIFF" + bytes(range(256)) * 400

    def handler(r):
        if r.url.path == "/v1/download":
            return jr(
                {
                    "success": True,
                    "request_id": "req_x",
                    "data": {"url": "https://api.test/v1/files/tok123", "expires_at": "2026-12-01T00:00:00Z"},
                }
            )
        return httpx.Response(200, content=blob, headers={"content-length": str(len(blob))})

    client, rec = make(handler)
    assert client.files.url("s", "fil_1", expires_in=60).url.endswith("/tok123") and rec.json() == {
        "session_id": "s",
        "file_id": "fil_1",
        "expires_in": 60,
    }
    seen = []
    out = client.files.download("s", "fil_1", tmp_path / "a.wav", on_progress=lambda d, t: seen.append((d, t)))
    assert out.read_bytes() == blob and seen[-1] == (len(blob), len(blob)) and not list(tmp_path.glob("*.part"))
    assert client.files.download("s", "fil_1") == blob
    assert client.files.download("s", "fil_1", tmp_path, format="wav").name == "fil_1.wav"


def test_a_failed_download_leaves_no_partial_file(tmp_path, sleeps):
    def gen():
        yield b"abc"
        raise httpx.ReadError("cut")

    client, _ = make(lambda r: httpx.Response(200, content=gen()), max_retries=0)
    from falcore import APIConnectionError

    with pytest.raises(APIConnectionError):
        client.files.download_url("https://api.test/v1/files/t", tmp_path / "x.wav")
    assert list(tmp_path.iterdir()) == []


# --------------------------------------------------------------------------------------------- uploads
def test_small_upload_is_one_multipart_post_with_session_before_file(tmp_path):
    p = tmp_path / "clip.mp4"
    p.write_bytes(b"\x00\x00\x00\x18ftypmp42" + b"x" * 5000)
    client, rec = make(lambda r: jr(fixture("upload.200.json")))
    seen = []
    env = client.uploads.create("sess", p, on_progress=lambda d, t: seen.append((d, t)))
    body = rec.requests[0].content
    assert rec.requests[0].url.path == "/v1/upload" and env.data["video_id"].startswith("vid_")
    assert body.index(b'name="session_id"') < body.index(b'name="file"') and b'filename="clip.mp4"' in body
    assert seen and seen[-1][0] == seen[-1][1] == p.stat().st_size


def parts_server(size, part_size=1024, have=()):
    state = {"parts": {n: None for n in have}, "puts": [], "completed": 0}
    count = -(-size // part_size)

    def view(upload_id="upl_1"):
        got = sorted(state["parts"])
        return {
            "upload_id": upload_id,
            "part_size_bytes": part_size,
            "part_count": count,
            "parts_received": got,
            "parts_missing": [n for n in range(1, count + 1) if n not in state["parts"]],
        }

    def handler(r):
        p = r.url.path
        if p == "/v1/uploads":
            return jr({"success": True, "request_id": "req_x", "data": view()})
        if p == "/v1/uploads/upl_1" and r.method == "GET":
            return jr({"success": True, "request_id": "req_x", "data": view()})
        if "/parts/" in p:
            n = int(p.rsplit("/", 1)[1])
            assert (
                r.headers["x-content-sha256"] == hashlib.sha256(r.content).hexdigest()
                and r.headers["content-type"] == "application/octet-stream"
            )
            state["parts"][n] = r.content
            state["puts"].append(n)
            return jr({"success": True, "request_id": "req_x", "data": {"part": n}})
        if p.endswith("/complete"):
            state["completed"] += 1
            return jr(fixture("upload.200.json"))
        raise AssertionError(p)

    return handler, state


def test_multipart_upload_sends_every_part_checksummed_in_parallel_and_completes():
    data = bytes(range(256)) * 20  # 5120 bytes, 5 parts of 1024
    handler, state = parts_server(len(data))
    client, _ = make(handler)
    seen = []
    env = client.uploads.create(
        "sess", data, multipart=True, filename="a.mp4", concurrency=3, on_progress=lambda d, t: seen.append(d)
    )
    assert (
        sorted(state["puts"]) == [1, 2, 3, 4, 5] and b"".join(state["parts"][n] for n in sorted(state["parts"])) == data
    )
    assert state["completed"] == 1 and env.data["video_id"] and max(seen) == len(data)


def test_resume_sends_only_the_missing_parts():
    data = bytes(range(256)) * 20
    handler, state = parts_server(len(data), have=(1, 2, 3))
    state["parts"][1], state["parts"][2], state["parts"][3] = data[:1024], data[1024:2048], data[2048:3072]
    client, _ = make(handler)
    client.uploads.resume("upl_1", data)
    assert sorted(state["puts"]) == [4, 5] and state["completed"] == 1


def test_upload_threshold_chooses_parts(monkeypatch):
    import falcore._constants as C

    monkeypatch.setattr("falcore.resources.files.C.SINGLE_UPLOAD_LIMIT", 100)
    data = b"x" * 3000
    handler, state = parts_server(len(data))
    client, rec = make(handler)
    client.uploads.create("s", data)
    assert rec.requests[0].url.path == "/v1/uploads" and C.SINGLE_UPLOAD_LIMIT


async def test_async_multipart():
    data = bytes(range(256)) * 20
    handler, state = parts_server(len(data))
    client, _ = make_async(handler)
    env = await client.uploads.create("sess", io.BytesIO(data), multipart=True, filename="a.mp4")
    assert sorted(state["puts"]) == [1, 2, 3, 4, 5] and env.data["video_id"]


# ------------------------------------------------------------------------------------------- webhooks
SECRET = "whsec_0123456789abcdef0123"


def sign(body: bytes, t: int, secret: str = SECRET) -> str:
    return f"t={t},v1=" + hmac.new(secret.encode(), f"{t}.".encode() + body, hashlib.sha256).hexdigest()


def test_verify_accepts_a_good_signature_for_request_and_account_events():
    body = fixture_text("requests/webhook.request.completed.json").encode()
    ev = verify_webhook(body, sign(body, int(time.time())), SECRET)
    assert isinstance(ev, dict)
    body2 = json.dumps({"id": "evt_1", "type": "quota.exhausted", "data": {"remaining": 0}}).encode()
    assert verify_webhook(body2.decode(), sign(body2, int(time.time())), SECRET)["type"] == "quota.exhausted"


@pytest.mark.parametrize("bad", ["", "garbage", "t=abc,v1=ff", "t=1", "v1=ff"])
def test_verify_rejects_malformed_headers(bad):
    with pytest.raises(WebhookVerificationError):
        verify_webhook(b"{}", bad, SECRET)


def test_verify_rejects_wrong_secret_tampered_body_and_old_timestamps():
    body, now = b'{"a":1}', int(time.time())
    with pytest.raises(WebhookVerificationError, match="match"):
        verify_webhook(body, sign(body, now), "other-secret-xxxxxxxxxxxx")
    with pytest.raises(WebhookVerificationError, match="match"):
        verify_webhook(b'{"a":2}', sign(body, now), SECRET)
    with pytest.raises(WebhookVerificationError, match="tolerance"):
        verify_webhook(body, sign(body, now - 301), SECRET)
    assert verify_webhook(body, sign(body, now - 301), SECRET, tolerance=600)
    with pytest.raises(WebhookVerificationError, match="tolerance"):
        verify_webhook(body, sign(body, now + 400), SECRET)


def test_verify_accepts_one_matching_signature_among_rotated_ones():
    body, now = b'{"a":1}', int(time.time())
    header = sign(body, now) + ",v1=" + "0" * 64
    assert verify_webhook(body, header, SECRET) == {"a": 1}


def test_client_exposes_verify():
    client, _ = make(lambda r: jr({}))
    assert client.webhooks.verify is verify_webhook
