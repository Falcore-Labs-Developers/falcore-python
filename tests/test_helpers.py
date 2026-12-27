from __future__ import annotations

import json

import httpx
import pytest

from conftest import fixture, jr, make, make_async, sse
from falcore import ClientToolRunner, FalcoreError
from falcore.lib.tool_runner import AsyncClientToolRunner


def frame(event, data, rid="req_x"):
    return "event: %s\ndata: %s\n\n" % (
        event,
        json.dumps({"event": event, "request_id": rid, "session_id": "s", "data": data}),
    )


DONE = frame("done", {"summary": {"reply": "All placed.", "status": "completed"}, "files": [], "usage": {"plumes": 0}})


def tool_server(calls_log):
    turns = [
        frame("started", {})
        + frame(
            "tool_call",
            {"tool_call_id": "tc1", "tool_name": "place_clip", "arguments": {"file_id": "fil_1", "start": 2.5}},
        ),
        frame("started", {})
        + frame("tool_call", {"tool_call_id": "tc2", "tool_name": "missing_tool", "arguments": {}}),
        frame("started", {}) + DONE,
    ]

    def handler(r):
        if r.url.path.endswith("/chat"):
            calls_log.append(json.loads(r.content))
            return sse(turns.pop(0))
        return jr({"success": True, "request_id": "req_x", "data": {"registered": 1}})

    return handler


def test_runner_registers_runs_tools_and_answers_until_done():
    log = []
    client, rec = make(tool_server(log))
    runner = ClientToolRunner(client, "premiere", editor_context=lambda: {"playhead": 12.0})

    @runner.tool(
        description="Place a clip on the timeline",
        input_schema={"type": "object", "properties": {"file_id": {"type": "string"}}},
    )
    def place_clip(call):
        return {"track": 2, "offset": call.arguments["start"]}

    runner.register()
    assert rec.json() == {
        "client_id": "premiere",
        "tools": [
            {
                "name": "place_clip",
                "description": "Place a clip on the timeline",
                "input_schema": {"type": "object", "properties": {"file_id": {"type": "string"}}},
            }
        ],
        "mode": "replace",
    }
    env = runner.run("s", "Put the whoosh at 2.5 s")
    assert env.reply == "All placed." and len(log) == 3
    assert (
        log[0]["input"] == {"prompt": "Put the whoosh at 2.5 s"}
        and log[0]["editor_context"] == {"playhead": 12.0}
        and log[0]["client_id"] == "premiere"
    )
    assert log[1]["client_tool_result"] == {
        "tool_call_id": "tc1",
        "result": {"success": True, "data": {"track": 2, "offset": 2.5}},
    }
    assert "input" not in log[1] or log[1]["input"] == {}
    # a tool nobody registered is reported to the agent as a failure, not raised
    assert (
        log[2]["client_tool_result"]["tool_call_id"] == "tc2"
        and log[2]["client_tool_result"]["result"]["success"] is False
    )


def test_a_handler_that_raises_is_reported_as_a_failed_tool_result():
    log = []
    client, _ = make(tool_server(log))
    runner = ClientToolRunner(client, "c")

    @runner.tool()
    def place_clip(call):
        raise RuntimeError("timeline locked")

    runner.run("s", "go")
    assert log[1]["client_tool_result"]["result"] == {"success": False, "error": "timeline locked"}


def test_the_runner_stops_after_max_turns():
    def handler(r):
        return sse(frame("tool_call", {"tool_call_id": "t", "tool_name": "x", "arguments": {}}))

    client, _ = make(handler)
    runner = ClientToolRunner(client, "c", max_turns=3)
    runner.tool("x")(lambda call: {})
    with pytest.raises(FalcoreError, match="3 turns"):
        runner.run("s", "go")


def test_needs_video_uploads_then_repeats_the_message(tmp_path):
    video = tmp_path / "v.mp4"
    video.write_bytes(b"\x00\x00\x00\x18ftypmp42" + b"x" * 100)
    log = []
    turns = [frame("needs_video", {}), DONE]

    def handler(r):
        if r.url.path.endswith("/upload"):
            return jr(fixture("upload.200.json"))
        log.append(json.loads(r.content))
        return sse(turns.pop(0))

    client, _ = make(handler)
    runner = ClientToolRunner(client, "c")
    env = runner.run("s", "score it", upload_video=lambda: str(video))
    assert env.reply == "All placed." and log[1]["input"] == {
        "prompt": "score it",
        "video_id": "vid_e1608b5080dd4be6b8fcbf24",
    }


def test_needs_video_without_a_way_to_upload_is_a_clear_error():
    client, _ = make(lambda r: sse(frame("needs_video", {})))
    with pytest.raises(FalcoreError, match="upload_video"):
        ClientToolRunner(client, "c").run("s", "x")


async def test_async_runner():
    log = []
    client, _ = make_async(tool_server(log))
    runner = AsyncClientToolRunner(client, "c")

    @runner.tool()
    async def place_clip(call):
        return {"ok": True}

    env = await runner.run("s", "go")
    assert env.reply == "All placed." and log[1]["client_tool_result"]["result"] == {
        "success": True,
        "data": {"ok": True},
    }


# ------------------------------------------------------------------------------------ score_video (mocked)
PLAN = {
    "success": True,
    "request_id": "req_p",
    "service": "catalyst",
    "session_id": "s",
    "status": "needs_input",
    "data": {
        "request": {"id": "req_p", "status": "needs_input"},
        "result": {"reply": "plan ready", "plan": {"version": 1, "markdown": "# Plan v1"}},
    },
    "files": [],
    "usage": {"plumes": 0},
    "error": None,
}
FILES = {
    "success": True,
    "request_id": "req_f",
    "service": "catalyst",
    "session_id": "s",
    "status": "completed",
    "data": {"request": {"id": "req_f", "status": "completed"}, "result": {"reply": "done"}},
    "files": [
        {"file_id": "fil_a", "kind": "audio", "role": "ambience", "format": "wav"},
        {"file_id": "fil_b", "kind": "audio", "role": "foley", "format": "wav"},
    ],
    "usage": {"plumes": 0},
    "error": None,
}


def score_server(log):
    queue = {"req_p": PLAN, "req_f": FILES}
    accepted = {
        "success": True,
        "request_id": "req_p",
        "status": "queued",
        "data": {"request": {"id": "req_p", "status": "queued"}},
    }

    def handler(r):
        p = r.url.path
        if p == "/v1/upload":
            return jr(fixture("upload.200.json"))
        if p == "/v1/chat":
            body = json.loads(r.content)
            log.append(body)
            if body["options"].get("async"):
                rid = "req_f" if body["input"].get("prompt") == "PROCEED" else "req_p"
                return jr({**accepted, "request_id": rid, "data": {"request": {"id": rid, "status": "queued"}}}, 202)
            return jr(
                {
                    "success": True,
                    "request_id": "req_e",
                    "status": "needs_input",
                    "data": {"reply": "saved", "plan": {"version": 2, "markdown": body["plan_markdown"]}},
                    "files": [],
                    "usage": {"plumes": 0},
                    "error": None,
                }
            )
        if p.startswith("/v1/requests/"):
            return jr(queue[p.rsplit("/", 1)[1]])
        if p == "/v1/download":
            return jr({"success": True, "request_id": "req_x", "data": {"url": "https://api.test/v1/files/t"}})
        if p == "/v1/files/t":
            return httpx.Response(200, content=b"RIFFdata")
        raise AssertionError(p)

    return handler


def test_score_video_full_flow_with_an_edit(tmp_path):
    video = tmp_path / "v.mp4"
    video.write_bytes(b"\x00\x00\x00\x18ftypmp42" + b"x" * 100)
    log, stages = [], []
    client, _ = make(score_server(log))
    result = client.sound_design.score_video(
        video,
        "ambience",
        edit=lambda plan: plan + "\n- more",
        out_dir=tmp_path / "out",
        on_progress=stages.append,
        session_id="s",
    )
    assert result.approved and result.plan_markdown == "# Plan v1\n- more"
    assert [b.get("plan_markdown") for b in log if "plan_markdown" in b] == ["# Plan v1\n- more"]
    assert [p.name for p in result.downloaded] == ["01-ambience-fil_a.wav", "02-foley-fil_b.wav"] and all(
        p.read_bytes() == b"RIFFdata" for p in result.downloaded
    )
    assert stages == ["uploading", "planning", "generating", "downloading"]
    assert log[0]["input"] == {"prompt": "ambience", "video_id": "vid_e1608b5080dd4be6b8fcbf24"} and log[-1][
        "input"
    ] == {"prompt": "PROCEED"}


def test_score_video_never_stops_at_the_plan(tmp_path):
    video = tmp_path / "v.mp4"
    video.write_bytes(b"\x00\x00\x00\x18ftypmp42" + b"x" * 100)
    log = []
    client, _ = make(score_server(log))
    result = client.sound_design.score_video(video, approve="never")
    assert (
        not result.approved
        and result.files == []
        and result.plan_markdown == "# Plan v1"
        and all(b["input"].get("prompt") != "PROCEED" for b in log)
    )


def test_score_video_approve_callback_can_edit_or_decline(tmp_path):
    video = tmp_path / "v.mp4"
    video.write_bytes(b"\x00\x00\x00\x18ftypmp42" + b"x" * 100)
    log = []
    client, _ = make(score_server(log))
    declined = client.sound_design.score_video(video, approve=lambda plan: False)
    assert not declined.approved
    edited = client.sound_design.score_video(video, approve=lambda plan: "# My plan")
    assert edited.approved and edited.plan_markdown == "# My plan" and edited.files


def test_mix_without_out_dir_is_an_error(tmp_path):
    video = tmp_path / "v.mp4"
    video.write_bytes(b"\x00\x00\x00\x18ftypmp42" + b"x" * 100)
    client, _ = make(score_server([]))
    with pytest.raises(FalcoreError, match="out_dir"):
        client.sound_design.score_video(video, mix=True)


async def test_async_score_video(tmp_path):
    video = tmp_path / "v.mp4"
    video.write_bytes(b"\x00\x00\x00\x18ftypmp42" + b"x" * 100)
    client, _ = make_async(score_server([]))
    result = await client.sound_design.score_video(video, approve=lambda plan: True, out_dir=tmp_path / "o")
    assert result.approved and len(result.downloaded) == 2
