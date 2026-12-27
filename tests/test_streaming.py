from __future__ import annotations

import json

import httpx
import pytest
from hypothesis import given
from hypothesis import strategies as st

from conftest import fixture_text, make, make_async, sse
from falcore import APIConnectionError, QuotaExceededError, SSEDecoder
from falcore._streaming import final_from_frames, frame_from_event


def decode(chunks):
    d = SSEDecoder()
    out = []
    for c in chunks:
        out += d.feed(c)
    out += d.finish()
    return out


def test_basic_event_and_comment_and_crlf():
    evs = decode([b": keepalive\n\nevent: a\ndata: 1\n\n", b"event: b\r\ndata: 2\r\n\r\n"])
    assert [(e.event, e.data) for e in evs] == [("a", "1"), ("b", "2")]


def test_multi_line_data_joins_with_newline_and_id_and_retry():
    evs = decode([b"id: 7\nretry: 1500\ndata: x\ndata: y\n\n"])
    assert evs[0].data == "x\ny" and evs[0].id == "7" and evs[0].retry == 1500


def test_a_frame_split_at_every_byte():
    raw = (
        b"event: progress\ndata: "
        + json.dumps({"event": "progress", "data": {"message": "héllo \U0001f3b5"}}).encode()
        + b"\n\n"
    )
    evs = decode([raw[i : i + 1] for i in range(len(raw))])
    assert len(evs) == 1 and json.loads(evs[0].data)["data"]["message"] == "héllo \U0001f3b5"


def test_a_last_line_without_a_blank_line_is_dropped_but_a_final_unterminated_data_line_with_blank_is_kept():
    assert decode([b"data: lost"]) == []  # never completed by a blank line: not an event
    assert len(decode([b"data: kept\n\n"])) == 1


def test_comment_only_and_unknown_fields_are_ignored():
    assert decode([b": a\n: b\n\nfoo: bar\n\n"]) == []


def test_leading_space_is_stripped_once():
    assert decode([b"data:  two\n\n"])[0].data == " two"


@given(st.lists(st.integers(min_value=1, max_value=17), min_size=1, max_size=40))
def test_any_chunking_gives_the_same_events(sizes):
    raw = b""
    for i in range(5):
        raw += (
            f": keepalive\n\nid: {i}\nevent: progress\ndata: ".encode()
            + json.dumps({"event": "progress", "data": {"i": i, "t": "é\U0001f3b5"}}).encode()
            + b"\n\n"
        )
    whole = decode([raw])
    chunks, pos = [], 0
    for s in sizes:
        chunks.append(raw[pos : pos + s])
        pos += s
    chunks.append(raw[pos:])
    got = decode([c for c in chunks if c])
    assert [(e.event, e.data, e.id) for e in got] == [(e.event, e.data, e.id) for e in whole]
    assert len(whole) == 5


@given(st.binary(max_size=200))
def test_garbage_never_crashes_the_decoder(blob):
    for e in decode([blob]):
        frame_from_event(e)


def test_non_json_data_is_ignored_not_fatal():
    assert frame_from_event(decode([b"data: not json\n\n"])[0]) is None
    assert frame_from_event(decode([b"data: [1,2]\n\n"])[0]) is None


# ------------------------------------------------------------------------------------------------ Stream
def test_the_recorded_plan_stream_to_the_final_envelope():
    client, rec = make(lambda r: sse(fixture_text("chat.score-video.plan.sse")))
    with client.chat.stream("s", "Add sound design", video_id="vid_1") as stream:
        names = [f.event for f in stream]
        env = stream.get_final()
    assert names[0] == "started" and names[-1] == "done" and "plan" in names and "narration" in names
    assert env.status == "needs_input" and env.plan_markdown and env.plan_markdown.startswith("# Sound design plan")
    assert (
        env.reply
        and rec.json()["options"]["stream"] is True
        and rec.requests[0].headers["accept"] == "text/event-stream"
    )


def test_text_helper_yields_only_the_reply_text():
    client, _ = make(lambda r: sse(fixture_text("chat.proceed.execute.sse")))
    with client.chat.stream("s", "PROCEED") as stream:
        text = "".join(stream.text())
    assert text


def test_proceed_stream_yields_files_and_sounds():
    client, _ = make(lambda r: sse(fixture_text("chat.proceed.execute.sse")))
    with client.chat.stream("s", "PROCEED") as stream:
        frames = list(stream)
    files = [f.file for f in frames if f.file]
    assert len(files) == 8 and all(f.file_id.startswith("fil_") for f in files)
    assert client.chat.stream  # noqa: B015


def _frame(event, data, rid="req_x"):
    return "event: %s\ndata: %s\n\n" % (event, json.dumps({"event": event, "request_id": rid, "data": data}))


def test_an_error_frame_mid_stream_raises_the_right_error_from_get_final():
    body = _frame("started", {}) + _frame(
        "error", {"code": "QUOTA_EXCEEDED", "message": "out", "retryable": False, "details": {"remaining": 0}}
    )
    client, _ = make(lambda r: sse(body))
    stream = client.chat.stream("s", "hi")
    with pytest.raises(QuotaExceededError) as caught:
        stream.get_final()
    assert caught.value.details == {"remaining": 0} and caught.value.status == 402


def test_a_stream_that_ends_without_done_is_a_connection_error_not_a_silent_success():
    client, _ = make(lambda r: sse(_frame("started", {}) + _frame("progress", {"message": "x"})))
    stream = client.chat.stream("s", "hi")
    with pytest.raises(APIConnectionError, match="before it finished"):
        stream.get_final()


def test_closing_early_stops_reading():
    pulled = []

    def gen():
        for i in range(1000):
            pulled.append(i)
            yield _frame("progress", {"i": i}).encode()

    client, _ = make(lambda r: httpx.Response(200, content=gen(), headers={"content-type": "text/event-stream"}))
    with client.chat.stream("s", "hi") as stream:
        for f in stream:
            if f.data["i"] == 2:
                break
    assert max(pulled) < 50


def test_stream_and_async_cannot_be_combined():
    client, _ = make(lambda r: sse(""))
    with pytest.raises(falcore_invalid()):
        client.chat.create("s", "x", stream=True, async_=True)


def falcore_invalid():
    from falcore import InvalidRequestError

    return InvalidRequestError


def test_the_first_event_error_response_is_a_normal_error_not_a_stream():
    client, _ = make(
        lambda r: httpx.Response(
            402,
            json={
                "success": False,
                "request_id": "req_x",
                "error": {"code": "QUOTA_EXCEEDED", "message": "m", "retryable": False},
            },
        )
    )
    with pytest.raises(QuotaExceededError):
        client.chat.stream("s", "hi")


def test_final_from_frames_handles_cancelled():
    from falcore import Frame

    env = final_from_frames([Frame(event="started", request_id="r"), Frame(event="cancelled", request_id="r")])
    assert env.status == "cancelled"


async def test_async_stream_matches_the_sync_one():
    client, _ = make_async(lambda r: sse(fixture_text("chat.score-video.plan.sse")))
    stream = await client.chat.stream("s", "Add sound design", video_id="vid_1")
    async with stream:
        env = await stream.get_final()
    assert env.status == "needs_input" and env.plan_markdown


async def test_async_stream_error_frame():
    body = _frame("error", {"code": "RATE_LIMITED", "message": "slow", "retryable": True})
    client, _ = make_async(lambda r: sse(body))
    stream = await client.chat.stream("s", "hi")
    from falcore import RateLimitError

    with pytest.raises(RateLimitError):
        await stream.get_final()
