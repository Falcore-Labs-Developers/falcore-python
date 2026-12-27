"""The agentic sound-design flow end to end, offline: a simple in-memory editor (examples/sound_design_editor.py) driven by the SDK
against a scripted fake Catalyst (examples/fake_catalyst.py) that replays multi-call turns, a failed dependency, a partial resume and a
one-stem redo. The fake checks the protocol too: `fake.violations` must stay empty."""

from __future__ import annotations

import sys
from pathlib import Path

import httpx
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "examples"))

from fake_catalyst import AMB, DOOR, FOLEY, FakeCatalyst, serve  # noqa: E402
from sound_design_editor import SimpleEditor, drive, regenerate_stem  # noqa: E402

from falcore import (  # noqa: E402
    AsyncCatalyst,
    AsyncClientToolRunner,
    Catalyst,
    InvalidRequestError,
    ToolCall,
    ToolCapabilities,
    ToolResult,
)
from falcore.lib.editor import FACADE_TOOL_NAMES, EditorContext, editor_context_to_wire, facade_tools  # noqa: E402


def setup(fake=None, **runner_kw):
    fake = fake or FakeCatalyst()
    catalyst = Catalyst(
        "fal_test_key", base_url="https://fake.test", http_client=httpx.Client(transport=fake.transport())
    )
    catalyst.update_session_id("sdk-demo")
    editor = SimpleEditor()
    runner = drive(editor, catalyst)
    for k, v in runner_kw.items():
        setattr(runner, k, v)
    return fake, catalyst, editor, runner


def answers_by_name(fake):
    """tool name -> result, in the order the calls were made."""
    calls = {}
    for c in fake.issued:
        calls[c["tool_call_id"]] = c["tool_name"]
    return {calls[i]: r for i, r in fake.answers.items()}


# ------------------------------------------------------------------------------------------------ registration
def test_registers_the_facade_and_extras_with_capabilities():
    fake, _, editor, runner = setup()
    runner.register(session_id="sdk-demo")
    assert fake.capabilities == {"multi_call": True, "max_calls": 16}
    assert set(FACADE_TOOL_NAMES) <= set(fake.registered)
    assert {
        "list_tracks",
        "add_track",
        "rename_track",
        "trim_clip",
        "split_clip",
        "set_clip_name",
        "export_sound_stems",
    } <= set(fake.registered)
    assert len(FACADE_TOOL_NAMES) == 11
    assert not any("video" in n for n in fake.registered)  # sound design only


def test_facade_tools_are_copies_and_only_filters():
    a = facade_tools()
    a[0]["name"] = "changed"
    assert facade_tools()[0]["name"] == "editor_get_state"
    assert [t["name"] for t in facade_tools(only=["editor_undo"])] == ["editor_undo"]
    with pytest.raises(ValueError):
        facade_tools(only=["nope"])


def test_bad_capabilities_are_a_client_side_error():
    _, catalyst, _, _ = setup()
    with pytest.raises(InvalidRequestError, match="capabilities"):
        catalyst.tools.register([{"name": "t", "description": "d"}], capabilities={"multi_call": True, "max_calls": 0})


# ------------------------------------------------------------------------------------------------ a multi-call turn
def test_multi_call_turn_runs_in_order_and_answers_in_one_array():
    fake, _, editor, runner = setup()
    env = runner.run(message="Add sound design to my cut")
    assert env.reply == "Done."
    assert fake.violations == []
    answer = fake.chat_bodies[1]
    assert "client_tool_result" not in answer and len(answer["client_tool_results"]) == 4
    assert [a["tool_call_id"] for a in answer["client_tool_results"]] == [c["tool_call_id"] for c in fake.issued]
    assert all(a["result"]["success"] is True for a in answer["client_tool_results"])
    # the editor now has the three sounds, markers, the gain and the fades the agent asked for
    assert sorted(c.kind for c in editor.clips.values()) == ["ambience", "foley", "hard_sfx"]
    foley = next(c for c in editor.clips.values() if c.trk == FOLEY)
    assert foley.gain_db == -3.0 and foley.trim_start == 0.05
    assert next(c for c in editor.clips.values() if c.trk == AMB).fade_in == 0.1
    assert editor.markers[0]["name"] == "door slam"
    # geometry: the video clip starts at 01:00:00:00 on the sequence, so media 9.2 s lands at 3609.2 s
    placed = fake.answers[fake.issued[0]["tool_call_id"]]["data"]["placed"]
    assert next(p for p in placed if p["track_id"] == DOOR)["sequence_start_seconds"] == 3609.2


def test_editor_context_with_geometry_is_sent_fresh_every_turn():
    fake, _, _, runner = setup()
    runner.run(message="Add sound design")
    first, second = fake.chat_bodies[0]["editor_context"], fake.chat_bodies[1]["editor_context"]
    assert first["timebase"] == {"fps_num": 24000, "fps_den": 1001, "drop_frame": False}
    assert first["sample_rate"] == 48000
    assert first["video_clip"]["sequence_start_seconds"] == 3600.0 and first["video_clip"]["speed"] == 1.0
    assert first["clips"] == [] and len(second["clips"]) == 3  # the second request shows what the first turn placed
    assert all(set(c) >= {"id", "role", "start", "duration", "volume", "muted"} for c in second["clips"])


def test_downloads_use_post_download_and_save_in_the_files_format():
    fake, _, editor, runner = setup()
    runner.run(message="Add sound design")
    posts = [r for r in fake.requests if r["method"] == "POST" and r["path"].endswith("/download")]
    assert {p["body"]["file_id"] for p in posts} == {"fil_amb_1", "fil_foley_1", "fil_door_1"}
    assert all(p["body"]["session_id"] == "sdk-demo" and p["body"]["format"] == "wav" for p in posts)
    assert all(str(c.path).endswith(".wav") and Path(c.path).exists() for c in editor.clips.values())


# ------------------------------------------------------------------------------------------------ a failed dependency
def test_a_failed_dependency_skips_its_dependents_and_runs_the_rest():
    fake, _, editor, runner = setup(FakeCatalyst(expired={"fil_amb_1", "fil_foley_1", "fil_door_1"}))
    env = runner.run(message="Add sound design")
    assert "failed" in env.reply
    by = answers_by_name(fake)
    assert by["editor_place_sounds"]["success"] is False
    assert by["editor_set_gain"] == {"success": False, "error": "skipped: dependency failed"}
    assert by["editor_set_fades"] == {"success": False, "error": "skipped: dependency failed"}
    assert by["editor_mark_cues"]["success"] is True  # independent of the failed call, still runs
    assert editor.clips == {} and len(editor.markers) == 1
    assert fake.violations == []


def test_a_partly_failed_placement_still_succeeds_and_reports_the_failures():
    fake, _, editor, runner = setup(FakeCatalyst(expired={"fil_door_1"}))
    runner.run(message="Add sound design")
    res = answers_by_name(fake)["editor_place_sounds"]
    assert res["success"] is True and [f["track_id"] for f in res["data"]["failed"]] == [DOOR]
    assert answers_by_name(fake)["editor_set_gain"]["success"] is True  # its dependency (the placement) succeeded
    assert len(editor.clips) == 2


# ------------------------------------------------------------------------------------------------ partial resume
def test_answers_can_be_sent_in_chunks_the_partial_resume():
    fake, _, editor, runner = setup(answer_chunk_size=2)
    env = runner.run(message="Add sound design")
    assert env.reply == "Done."
    sizes = [len(b.get("client_tool_results") or [b["client_tool_result"]]) for b in fake.chat_bodies[1:]]
    assert sizes == [2, 2]
    assert len(fake.answers) == 4 and fake.violations == [] and len(editor.clips) == 3


def test_a_turn_can_be_resumed_with_answers_from_before():
    fake, _, _, runner = setup()
    first = fake.handle(
        "POST", "/v1/chat", {"client_id": "x", "input": {"prompt": "Add sound design"}}, "https://fake.test"
    )
    assert first.status_code == 200
    fake.capabilities = {"multi_call": True}
    ids = [c["tool_call_id"] for c in fake.issued]
    results = [ToolResult.ok(i, {"n": k}) for k, i in enumerate(ids)]
    # a restarted plugin hands the saved answers to run(); no message is sent
    env = runner.run(results=results[:2] + [r.to_wire() for r in results[2:]])
    assert env.reply == "Done." and fake.chat_bodies[-1].get("input") in (None, {})
    assert len(fake.chat_bodies[-1]["client_tool_results"]) == 4


# ------------------------------------------------------------------------------------------------ redo only one stem
def test_follow_up_through_the_agent_replaces_only_the_foley_clips():
    fake, _, editor, runner = setup()
    runner.run(message="Add sound design")
    before = {c.trk: (c.file_id, c.path, c.media_start) for c in editor.clips.values()}
    env = runner.run(message="Redo only the footsteps, they sound wrong")
    assert env.reply == "Done."
    after = {c.trk: (c.file_id, c.path, c.media_start) for c in editor.clips.values()}
    assert after[AMB] == before[AMB] and after[DOOR] == before[DOOR]
    assert after[FOLEY][0] == "fil_foley_2" and after[FOLEY][0] != before[FOLEY][0]
    assert fake.violations == []


def test_regenerate_one_track_through_the_api_changes_only_that_stem():
    fake, catalyst, editor, runner = setup()
    runner.run(message="Add sound design")
    before = {c.trk: c.file_id for c in editor.clips.values()}
    swapped = regenerate_stem(editor, catalyst, runner, "foley", prompt="softer steps on gravel")
    after = {c.trk: c.file_id for c in editor.clips.values()}
    assert swapped == 1 and after[AMB] == before[AMB] and after[DOOR] == before[DOOR] and after[FOLEY] != before[FOLEY]
    body = fake.regenerated[0]
    assert (
        body["track_id"] == FOLEY
        and body["chunk_id"] == "chk_" + "a" * 20
        and body["prompt"] == "softer steps on gravel"
    )
    assert "client_id" not in body  # a regenerate must not leave a pending tool call in the session


def test_catalyst_regenerate_accepts_a_track_or_an_id_and_defaults_the_session():
    fake, catalyst, _, _ = setup()
    timeline = catalyst.sessions.timeline("sdk-demo")
    out = catalyst.regenerate(timeline.track(DOOR), mode="vary_params")
    assert out.file.file_id == "fil_hard_sfx_2" and out.file.session_id == "sdk-demo"
    catalyst.regenerate(AMB, chunk_id="chk_" + "b" * 20)
    assert fake.regenerated[0]["mode"] == "vary_params" and fake.regenerated[1]["chunk_id"] == "chk_" + "b" * 20
    with pytest.raises(Exception, match="not in this session"):
        catalyst.regenerate("trk_" + "f" * 20)


# ------------------------------------------------------------------------------------------------ the real HTTP and SSE path
def test_the_whole_flow_over_a_loopback_socket():
    fake = FakeCatalyst()
    with serve(fake) as base:
        catalyst = Catalyst("fal_test_key", base_url=base)
        catalyst.update_session_id("sdk-demo")
        editor = SimpleEditor()
        runner = drive(editor, catalyst)
        env = runner.run(message="Add sound design to my cut")
        catalyst.close()
    assert env.reply == "Done." and len(editor.clips) == 3 and fake.violations == []


# ------------------------------------------------------------------------------------------------ async
@pytest.mark.asyncio
async def test_async_runner_runs_a_multi_call_turn_with_async_handlers():
    fake = FakeCatalyst()
    catalyst = AsyncCatalyst(
        "fal_test_key", base_url="https://fake.test", http_client=httpx.AsyncClient(transport=fake.transport())
    )
    catalyst.update_session_id("sdk-demo")
    runner = AsyncClientToolRunner(catalyst, "ed", capabilities=ToolCapabilities(multi_call=True), answer_chunk_size=3)
    seen = []

    async def place(call):
        paths = await runner.download_files(call)
        seen.append(sorted(paths))
        return {"placed": len(paths)}

    def other(call):
        return {"ok": call.tool_name}

    runner.add({"name": "editor_place_sounds", "description": "d"}, place)
    for n in ("editor_mark_cues", "editor_set_gain", "editor_set_fades"):
        runner.add({"name": n, "description": "d"}, other)
    env = await runner.run(message="Add sound design")
    assert env.reply == "Done." and fake.violations == [] and len(seen[0]) == 3
    assert [len(b.get("client_tool_results") or [1]) for b in fake.chat_bodies[1:]] == [3, 1]
    out = await catalyst.regenerate(catalyst and "x" * 0 or FOLEY)
    assert out.file.file_id == "fil_foley_2"
    await catalyst.close()


@pytest.mark.asyncio
async def test_async_handler_timeout_is_reported_as_a_failed_call():
    import asyncio

    fake = FakeCatalyst()
    catalyst = AsyncCatalyst(
        "fal_test_key", base_url="https://fake.test", http_client=httpx.AsyncClient(transport=fake.transport())
    )
    catalyst.update_session_id("sdk-demo")
    runner = AsyncClientToolRunner(catalyst, "ed", capabilities={"multi_call": True}, handler_timeout=0.01)

    async def slow(call):
        await asyncio.sleep(1)

    for n in ("editor_place_sounds", "editor_mark_cues", "editor_set_gain", "editor_set_fades"):
        runner.add({"name": n, "description": "d"}, slow)
    await runner.run(message="Add sound design")
    results = fake.chat_bodies[1]["client_tool_results"]
    assert results[0]["result"]["success"] is False and "timed out" in results[0]["result"]["error"]
    assert results[2]["result"]["error"] == "skipped: dependency failed"
    await catalyst.close()


# ------------------------------------------------------------------------------------------------ small pieces
def test_tool_call_batch_fields_and_results_on_the_wire():
    call = ToolCall.model_validate(
        {"tool_call_id": "c3", "tool_name": "t", "batch_id": "bat_1", "sequence": 3, "total": 3, "depends_on": 1}
    )
    assert call.in_batch and (call.sequence, call.total, call.depends_on) == (3, 3, 1)
    assert not ToolCall(tool_name="t", tool_call_id="x").in_batch
    assert ToolResult.ok(call, {"a": 1}).to_wire() == {
        "tool_call_id": "c3",
        "result": {"success": True, "data": {"a": 1}},
    }
    assert ToolResult.ok("c3", 5).data == {"value": 5}
    assert ToolResult.skipped(call).to_wire()["result"] == {"success": False, "error": "skipped: dependency failed"}
    assert len(ToolResult.fail("c", "x" * 900).error) == 500
    with pytest.raises(ValueError):
        ToolResult.ok(ToolCall(tool_name="t"))


def test_handlers_can_return_a_toolresult_and_arguments_can_be_validated():
    fake, _, _, runner = setup(validate_arguments=True)
    runner.add(facade_tools(only=["editor_set_gain"])[0], lambda call: ToolResult.fail(call, "locked", {"why": "x"}))
    out = runner._run_calls(
        [
            ToolCall(tool_name="editor_set_gain", tool_call_id="a", arguments={"track_ids": [FOLEY], "db": -3}),
            ToolCall(tool_name="editor_set_gain", tool_call_id="b", arguments={"track_ids": [], "db": 99, "extra": 1}),
        ]
    )
    assert out[0].error == "locked" and out[0].data == {"why": "x"}
    assert (
        out[1].success is False and out[1].error.startswith("invalid arguments:") and "minimum" not in out[1].error[:5]
    )


def test_editor_context_helpers_and_size_limit():
    assert EditorContext(playhead=1.0).to_wire() == {"playhead": 1.0}
    assert editor_context_to_wire(None) is None and editor_context_to_wire({"a": 1}) == {"a": 1}
    with pytest.raises(InvalidRequestError, match="24000"):
        editor_context_to_wire({"clips": ["x" * 100] * 300})


def test_timeline_helpers_apply_trims():
    _, catalyst, _, _ = setup()
    tl = catalyst.sessions.timeline("sdk-demo")
    foley = tl.track(FOLEY)
    assert foley.source_in_seconds == 0.05 and round(foley.length_seconds, 3) == 0.5
    assert [t.kind for t in tl.by_kind("foley")] == ["foley"] and len(tl.tracks_named(AMB)) == 1
    with pytest.raises(KeyError):
        tl.track("trk_missing")


def test_download_call_files_defaults_to_a_temp_folder_and_the_client_session():
    fake, catalyst, _, _ = setup()
    call = ToolCall.model_validate(
        {"tool_call_id": "c", "tool_name": "t", "files": [{"file_id": "fil_amb_1", "kind": "audio", "format": "wav"}]}
    )
    paths = catalyst.download_call_files(call)
    assert paths["fil_amb_1"].suffix == ".wav" and paths["fil_amb_1"].read_bytes()[:4] == b"RIFF"
    assert fake.requests[0]["body"]["session_id"] == "sdk-demo"


def test_editor_extras_split_trim_rename_undo_and_export():
    _, _, editor, runner = setup()
    runner.run(message="Add sound design")
    foley = next(c for c in editor.clips.values() if c.trk == FOLEY)
    split = editor.split_clip(
        ToolCall(tool_name="split_clip", arguments={"clip_id": foley.id, "at_seconds": foley.media_start + 0.1})
    )
    editor.trim_clip(ToolCall(tool_name="trim_clip", arguments={"clip_id": split["right"], "start_seconds": 0.05}))
    editor.set_clip_name(ToolCall(tool_name="set_clip_name", arguments={"clip_id": split["left"], "name": "step A"}))
    editor.rename_track(
        ToolCall(tool_name="rename_track", arguments={"name": "foley_track_1", "new_name": "Footsteps"})
    )
    assert editor.list_tracks(ToolCall(tool_name="list_tracks"))["tracks"][1]["name"] == "Footsteps"
    manifest = editor.export_sound_stems(ToolCall(tool_name="export_sound_stems"))
    assert [s["lane"] for s in manifest["stems"]] == ["ambience_track_1", "Footsteps", "hard_sfx_track_1"]
    assert editor.editor_undo(ToolCall(tool_name="u", arguments={"steps": 4}))["undone"] == 4
    assert len(editor.clips) == 3 and editor.clips[foley.id].name != "step A"
