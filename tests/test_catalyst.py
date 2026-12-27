from __future__ import annotations

import json

import httpx
import pytest

import falcore._catalyst as cat
from conftest import KEY, Recorder, fixture, jr
from falcore import AsyncCatalyst, Catalyst, CatalystMCP, Composer, File, Generation, Wave
from falcore._exceptions import InvalidRequestError

LINK = {
    "success": True,
    "request_id": "req_0123456789abcdef0123",
    "status": "completed",
    "files": [],
    "usage": {"plumes": 0},
    "data": {"url": "https://api.test/v1/files/tok123", "expires_at": "2026-12-01T00:00:00Z", "file_id": "fil_x"},
}


def router(request: httpx.Request) -> httpx.Response:
    path = request.url.path
    if path == "/v1/wave":
        return jr(fixture("wave.generate.200.json"))
    if path == "/v1/composer/compose":
        return jr(fixture("composer.compose.200.json"))
    if path == "/v1/download":
        return jr(LINK)
    if path.startswith("/v1/files/"):
        return httpx.Response(200, content=b"AUDIO-BYTES")
    if path.startswith("/v1/fetch/"):
        return jr(fixture("fetch.timeline.public.json"))
    return httpx.Response(404, json={"error": {"code": "NOT_FOUND", "message": "x"}})


def make_cat(handler=router, cls=Catalyst, **kw):
    rec = Recorder(handler)
    client = cls(KEY, base_url="https://api.test", http_client=httpx.Client(transport=httpx.MockTransport(rec)), **kw)
    return client, rec


def test_base_url_may_end_in_v1_and_key_is_positional():
    c = Catalyst(KEY, base_url="https://api.test/v1/")
    assert c.base_url == "https://api.test"
    assert c._url("/wave") == "https://api.test/v1/wave"


def test_default_url_is_the_hardcoded_host():
    assert Catalyst(KEY).base_url == "https://api.falcorelabs.com"


def test_wave_generate_creates_a_session_and_reuses_it():
    c, rec = make_cat()
    out = c.wave.generate("rain", duration=3, steps=20, guidance_scale=4)
    assert isinstance(out, Generation)
    body = rec.json()
    assert body["session_id"] == c.session_id and c.session_id.startswith("sdk-")
    assert body["model"] == "wave-apex-v1" and body["input"] == {"prompt": "rain"}
    assert (
        body["options"]["steps"] == 20 and body["options"]["guidance_scale"] == 4 and body["options"]["duration"] == 3
    )
    c.wave.generate("again")
    assert rec.json()["session_id"] == c.session_id


def test_explicit_session_id_wins_and_new_session_changes_default():
    c, rec = make_cat()
    c.wave.generate("rain", session_id="my-session")
    assert rec.json()["session_id"] == "my-session"
    before = c.session_id
    assert c.new_session() != before


def test_compose_returns_master_and_stems():
    c, rec = make_cat()
    song = c.composer.compose("lofi", effort="low", duration=30)
    body = rec.json()
    assert rec.requests[0].url.path == "/v1/composer/compose"
    assert (
        body["model"] == "composer-omni-2.5"
        and body["options"]["effort"] == "low"
        and body["input"] == {"prompt": "lofi"}
    )
    assert song.master.role == "master" and song.master.format == "mp3"
    assert song.file is song.master
    assert [s.role for s in song.stems][:2] == ["drum kit", "Solo Contrabass"]
    assert song.stem("grand piano").file_id.startswith("fil_")
    with pytest.raises(KeyError):
        song.stem("Kazoo")
    assert all(f.session_id == "sdk-e2e-005" for f in song.files)


def test_download_defaults_to_mp3_and_saves_in_cwd(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    c, rec = make_cat()
    sound = c.wave.generate("rain")
    path = c.download(sound)
    assert path.name == f"{sound.file.file_id}.mp3" and path.read_bytes() == b"AUDIO-BYTES"
    dl = [json.loads(r.content) for r in rec.requests if r.url.path == "/v1/download"][0]
    assert dl == {"session_id": "sdk-e2e-001", "file_id": sound.file.file_id, "format": "mp3"}
    assert not list(tmp_path.glob("*.part"))


def test_download_format_dest_and_bytes(tmp_path):
    c, rec = make_cat()
    song = c.composer.compose("x")
    p = c.download(song.master, tmp_path / "song.flac", format="flac")
    assert p.name == "song.flac"
    assert json.loads([r for r in rec.requests if r.url.path == "/v1/download"][-1].content)["format"] == "flac"
    d = c.download(song.stem("Grand Piano"), tmp_path, format=".MID")
    assert d.name.endswith(".mid")
    assert c.download(song.master, to_bytes=True) == b"AUDIO-BYTES"
    assert song.download(tmp_path / "again.mp3").read_bytes() == b"AUDIO-BYTES"


def test_download_by_file_id_needs_a_session_unless_the_sdk_knows_it(tmp_path):
    c, rec = make_cat()
    sound = c.wave.generate("rain")
    c.download(file_id=sound.file.file_id, dest=tmp_path)  # remembered from this client's own result
    assert (
        json.loads([r for r in rec.requests if r.url.path == "/v1/download"][-1].content)["session_id"] == "sdk-e2e-001"
    )
    before = len(rec.requests)
    with pytest.raises(InvalidRequestError) as e:
        c.download("fil_unknown", tmp_path)
    assert e.value.details[0]["field"] == "session_id" and "session_id" in str(e.value)
    with pytest.raises(InvalidRequestError):
        c.url(file_id="fil_unknown")
    assert len(rec.requests) == before  # nothing was sent, nothing guessed
    c.download("fil_other", tmp_path, session_id="elsewhere")
    assert json.loads(rec.requests[-2].content)["session_id"] == "elsewhere"


def test_job_results_know_their_session(tmp_path):
    done = fixture("requests/get.completed.json")
    done["files"] = fixture("wave.generate.200.json")["files"]
    done["session_id"] = "sess-job"

    def handler(r):
        if r.url.path == "/v1/wave":
            return jr(fixture("requests/async.202.queued.json"), status=202)
        if r.url.path.startswith("/v1/requests/"):
            return jr(done)
        return router(r)

    c, rec = make_cat(handler)
    env = c.wave.generate("rain", async_=True).wait(timeout=5)
    assert env.files[0].session_id == "sess-job"
    c.download(env.files[0], tmp_path)
    assert json.loads([r for r in rec.requests if r.url.path == "/v1/download"][-1].content)["session_id"] == "sess-job"


def test_download_needs_a_file():
    c, _ = make_cat()
    with pytest.raises(InvalidRequestError):
        c.download()
    with pytest.raises(TypeError):
        c.download(42)  # type: ignore[arg-type]


def test_track_id_resolves_through_the_timeline(tmp_path):
    c, rec = make_cat()
    song = c.composer.compose("x")
    f = song.track_id("trk_c4e597ff01dd75fbbe77")
    assert isinstance(f, File) and f.file_id == "fil_005033c8d6174369a80df306" and f.session_id == "sdk-e2e-005"
    assert rec.requests[-1].url.path == "/v1/fetch/sdk-e2e-005"
    assert c.download(f, tmp_path).name == "fil_005033c8d6174369a80df306.mp3"
    with pytest.raises(KeyError):
        song.track_id("trk_nope")


def test_async_job_is_returned_unwrapped():
    c, _ = make_cat(lambda r: jr(fixture("requests/async.202.queued.json"), status=202))
    job = c.composer.compose("x", async_=True)
    assert type(job).__name__ == "Job"


def test_chat_create_passes_message_and_video_id():
    c, rec = make_cat(lambda r: jr(fixture("chat.plan-edit.needs_input.json")))
    out = c.chat.create("score this", video_id="vid_1")
    body = rec.json()
    assert body["session_id"] == c.session_id and body["input"] == {"prompt": "score this", "video_id": "vid_1"}
    assert isinstance(out, Generation)


def test_upload_goes_to_the_default_session(tmp_path):
    f = tmp_path / "v.mp4"
    f.write_bytes(b"0" * 100)
    c, rec = make_cat(lambda r: jr(fixture("upload.200.json")))
    c.upload(f)
    assert rec.requests[0].url.path == "/v1/upload"
    assert c.session_id.encode() in rec.requests[0].content


def test_copy_keeps_class_and_session():
    c, _ = make_cat()
    c.wave.generate("x")
    clone = c.with_raw_response
    assert isinstance(clone, Catalyst) and clone.session_id == c.session_id


def test_wave_and_composer_standalone(tmp_path):
    rec = Recorder(router)
    transport = httpx.Client(transport=httpx.MockTransport(rec))
    w = Wave(KEY, base_url="https://api.test", http_client=transport)
    s = w.generate("rain")
    assert w.download(s, tmp_path).read_bytes() == b"AUDIO-BYTES"
    k = Composer(KEY, base_url="https://api.test", http_client=transport)
    assert k.compose("x").master.role == "master"
    assert k.session_id != w.session_id


def test_key_never_in_repr():
    c, _ = make_cat()
    assert KEY not in repr(c) and KEY not in repr(Wave(KEY)) and KEY not in repr(CatalystMCP(KEY))


@pytest.mark.parametrize("client", cat.MCP_CLIENTS)
def test_mcp_config_has_no_secret(client):
    text = CatalystMCP.config(client)
    assert "fal_live_" not in text and ("falcore" in text)


def test_mcp_config_rejects_unknown_client():
    with pytest.raises(InvalidRequestError):
        CatalystMCP.config("emacs")


def test_mcp_tools_and_call(monkeypatch):
    seen = []

    def fake_post(url, headers=None, json=None, timeout=None):
        seen.append((url, headers, json))
        if json["method"] == "tools/list":
            return httpx.Response(
                200,
                json={"jsonrpc": "2.0", "id": json["id"], "result": {"tools": [{"name": "get_usage"}]}},
                headers={"mcp-session-id": "s1"},
            )
        event = 'event: message\ndata: {"jsonrpc":"2.0","id":2,"result":{"content":[{"type":"text","text":"ok"}]}}\n\n'
        return httpx.Response(200, content=event.encode(), headers={"content-type": "text/event-stream"})

    monkeypatch.setattr(cat.httpx, "post", fake_post)
    m = CatalystMCP(KEY)
    assert [t["name"] for t in m.tools()] == ["get_usage"]
    assert m.call("get_usage")["content"][0]["text"] == "ok"
    assert seen[0][1]["Authorization"] == f"Bearer {KEY}" and seen[1][1]["Mcp-Session-Id"] == "s1"


@pytest.mark.asyncio
async def test_async_catalyst_flow(tmp_path):
    rec = Recorder(router)
    c = AsyncCatalyst(
        KEY, base_url="https://api.test", http_client=httpx.AsyncClient(transport=httpx.MockTransport(rec))
    )
    song = await c.composer.compose("x")
    assert song.master.role == "master"
    path = await song.download(tmp_path / "s.mp3")
    assert path.read_bytes() == b"AUDIO-BYTES"
    assert (await song.track_id("trk_c4e597ff01dd75fbbe77")).session_id == "sdk-e2e-005"


# ------------------------------------------------------------------ the live API's own rules, checked locally
def test_wave_model_aliases_are_sent_as_the_real_name():
    c, rec = make_cat()
    c.wave.generate("rain", model="wave-apex-1")
    assert rec.json()["model"] == "wave-apex-v1"
    c.wave.generate("rain", model=" Wave-Apex ")
    assert rec.json()["model"] == "wave-apex-v1"


def test_unknown_models_efforts_and_formats_fail_before_any_request(tmp_path):
    c, rec = make_cat()
    for call, field in [
        (lambda: c.wave.generate("x", model="wave-apex-9"), "model"),
        (lambda: c.composer.compose("x", model="nope"), "model"),
        (lambda: c.composer.compose("x", effort="ultra"), "effort"),
        (lambda: c.download("fil_1", tmp_path, session_id="s1", format="aiff"), "format"),
    ]:
        with pytest.raises(InvalidRequestError) as e:
            call()
        assert e.value.details[0]["field"] == field and e.value.details[0]["client_side"] is True
    assert rec.requests == []


@pytest.mark.parametrize(
    "kw,field",
    [
        ({"steps": 9}, "steps"),
        ({"steps": 51}, "steps"),
        ({"steps": 20.5}, "steps"),
        ({"guidance_scale": 0.5}, "guidance_scale"),
        ({"guidance_scale": 11}, "guidance_scale"),
        ({"duration": 0}, "duration"),
        ({"duration": 301}, "duration"),
        ({"session_id": "bad id!"}, "session_id"),
        ({"prompts": ["a"] * 51}, "prompts"),
    ],
)
def test_wave_limits(kw, field):
    c, rec = make_cat()
    with pytest.raises(InvalidRequestError) as e:
        c.wave.generate(None if field == "prompts" else "x", **kw)
    assert field in str(e.value) and rec.requests == []


def test_wave_needs_exactly_one_of_prompt_or_prompts():
    c, _ = make_cat()
    with pytest.raises(InvalidRequestError):
        c.wave.generate()
    with pytest.raises(InvalidRequestError):
        c.wave.generate("a", prompts=["b"])
    with pytest.raises(InvalidRequestError):
        c.composer.compose("   ")


def test_mid_is_medium_and_limits_are_inclusive():
    c, rec = make_cat()
    c.composer.compose("x", effort="MID", duration=300)
    assert rec.json()["options"]["effort"] == "medium"
    c.wave.generate("x", steps=10, guidance_scale=10, duration=300)


# ------------------------------------------------------------------ download options
def test_download_link_options_are_sent(tmp_path):
    c, rec = make_cat()
    c.download(
        "fil_1", tmp_path, session_id="s1", expires_in=60, expiry_date="2026-12-31T00:00:00Z", disposition="inline"
    )
    body = json.loads([r for r in rec.requests if r.url.path == "/v1/download"][0].content)
    assert (
        body["expires_in"] == 60 and body["expiry_date"] == "2026-12-31T00:00:00Z" and body["disposition"] == "inline"
    )
    for bad_kw in ({"expires_in": 0}, {"expires_in": 10**9}, {"disposition": "weird"}):
        with pytest.raises(InvalidRequestError):
            c.download("fil_1", tmp_path, session_id="s1", **bad_kw)


def test_overwrite_false_protects_an_existing_file(tmp_path):
    c, _ = make_cat()
    target = tmp_path / "a.mp3"
    target.write_bytes(b"keep")
    with pytest.raises(FileExistsError):
        c.download("fil_1", target, session_id="s1", overwrite=False)
    assert target.read_bytes() == b"keep"
    c.download("fil_1", target, session_id="s1")
    assert target.read_bytes() == b"AUDIO-BYTES"


def test_url_returns_a_link_without_downloading():
    c, rec = make_cat()
    link = c.url("fil_1", session_id="s1", format="wav")
    assert link.url.endswith("/v1/files/tok123")
    assert [r.url.path for r in rec.requests] == ["/v1/download"]


def test_download_all_saves_master_and_stems(tmp_path):
    c, rec = make_cat()
    song = c.composer.compose("x")
    got = c.download_all(song, tmp_path / "out")
    assert list(got)[0] == "master" and "Grand Piano" in got and len(got) == 5
    assert got["Grand Piano"].suffix == ".mid" and got["master"].suffix == ".mp3"
    only = c.download_all(song, tmp_path / "m", stems=False, format="wav")
    assert list(only) == ["master"] and only["master"].suffix == ".wav"
