"""Client tools on the Catalyst client: describing tools, registering them for a session, listing them, and switching sessions."""

from __future__ import annotations

import json

import httpx
import pytest

from conftest import KEY, Recorder, jr, sse
from falcore import AsyncCatalyst, Catalyst, ClientToolRunner, FalcoreError, InvalidRequestError, Param, Tool
from falcore.lib.tool_runner import AsyncClientToolRunner
from falcore.lib.tools import scope_id
from test_helpers import DONE, frame


def make_cat(handler, cls=Catalyst, **kw):
    rec = Recorder(handler)
    transport = httpx.MockTransport(rec)
    http = httpx.AsyncClient(transport=transport) if cls is AsyncCatalyst else httpx.Client(transport=transport)
    return cls(KEY, base_url="https://api.test", http_client=http, **kw), rec


def accepted(*names, rejected=()):
    return {"success": True, "accepted": list(names), "rejected": list(rejected)}


PLACE = Tool(
    name="place_clip",
    description="Place a clip",
    params=[
        Param("file_id", "string", "The file", required=True),
        Param("start", float, "Seconds", required=True),
        Param("track", int),
    ],
)


# ------------------------------------------------------------------ describing a tool
def test_a_tool_becomes_the_json_the_api_expects():
    assert PLACE.to_definition() == {
        "name": "place_clip",
        "description": "Place a clip",
        "input_schema": {
            "type": "object",
            "properties": {
                "file_id": {"type": "string", "description": "The file"},
                "start": {"type": "number", "description": "Seconds"},
                "track": {"type": "integer"},
            },
            "required": ["file_id", "start"],
        },
    }


def test_params_can_be_a_dict_and_a_tool_with_no_params_takes_no_arguments():
    tool = Tool(
        "mark",
        "Add a marker",
        params={"at": "number", "label": {"type": "string", "description": "Text", "required": True}},
    )
    schema = tool.to_definition()["input_schema"]
    assert schema["properties"]["at"] == {"type": "number"} and schema["required"] == ["label"]
    assert Tool("ping", "Ping").to_definition()["input_schema"] == {"type": "object", "properties": {}}


def test_array_enum_default_and_ready_made_schema():
    t = Tool("x", "d", params=[Param("ids", "array", items=str), Param("mode", enum=["a", "b"], default="a")])
    props = t.to_definition()["input_schema"]["properties"]
    assert props["ids"] == {"type": "array", "items": {"type": "string"}}
    assert props["mode"] == {"type": "string", "enum": ["a", "b"], "default": "a"}
    raw = {"type": "object", "properties": {"q": {"type": "string"}}}
    assert Tool("y", "d", input_schema=raw).to_definition()["input_schema"] == raw


@pytest.mark.parametrize(
    "bad",
    [
        lambda: Tool("", "d").to_definition(),
        lambda: Tool("x", "d", params=[Param("a", "colour")]).to_definition(),
        lambda: Tool("x", "d", params=[Param("a"), Param("a")]).to_definition(),
        lambda: Tool("x", "d", params=[Param("a", "string", items="string")]).to_definition(),
        lambda: Tool("x", "d", params=[Param("a")], input_schema={"type": "object"}).to_definition(),
        lambda: Tool("x", "d", params={"a": {"typ": "string"}}).to_definition(),
    ],
)
def test_mistakes_in_a_tool_are_caught_before_anything_is_sent(bad):
    with pytest.raises(InvalidRequestError):
        bad()


# ------------------------------------------------------------------ session and scope
def test_scope_id_joins_client_and_session_and_checks_the_length():
    assert scope_id("premiere", "s1") == "premiere:s1"
    with pytest.raises(InvalidRequestError):
        scope_id("c" * 100, "s" * 100)
    with pytest.raises(InvalidRequestError):
        scope_id("bad id", "s1")


def test_update_session_id_switches_the_session_and_the_camel_case_alias_works():
    c, _ = make_cat(lambda r: jr({}))
    first = c.session_id
    assert c.update_session_id("user-42") == "user-42" and c.session_id == "user-42" != first
    c.update_sessionId("user-43")
    assert c.session_id == "user-43"
    for bad in ("", "has space", None):
        with pytest.raises(InvalidRequestError):
            c.update_session_id(bad)
    assert c.session_id == "user-43"


# ------------------------------------------------------------------ register / list / delete
def test_register_puts_the_tools_in_the_current_sessions_tool_set():
    c, rec = make_cat(lambda r: jr(accepted("place_clip")))
    c.update_session_id("user-1")
    result = c.tools.register([PLACE, {"name": "raw", "description": "dict form", "input_schema": {"type": "object"}}])
    body = rec.json()
    assert rec.requests[-1].method == "POST" and rec.requests[-1].url.path == "/v1/tools"
    assert body["client_id"] == "sdk:user-1" and body["mode"] == "upsert"
    assert [t["name"] for t in body["tools"]] == ["place_clip", "raw"]
    assert result.accepted == ["place_clip"] and result.client_id == "sdk:user-1" and result.ok


def test_one_tool_a_named_client_and_an_explicit_session():
    c, rec = make_cat(lambda r: jr(accepted("place_clip")))
    c.tools.register(PLACE, client_id="premiere", session_id="other", mode="replace")
    assert rec.json()["client_id"] == "premiere:other" and rec.json()["mode"] == "replace"
    c.client_id = "resolve"
    c.tools.register(PLACE)
    assert rec.json()["client_id"] == f"resolve:{c.session_id}"
    assert Catalyst(KEY, client_id="fl").client_id == "fl"


def test_a_refused_tool_raises_unless_strict_is_off():
    rejected = [{"name": "wave", "reason": "collides with a server tool"}]
    c, _ = make_cat(lambda r: jr(accepted("ok", rejected=rejected)))
    with pytest.raises(InvalidRequestError, match="wave: collides"):
        c.tools.register([{"name": "ok"}, {"name": "wave"}])
    result = c.tools.register([{"name": "ok"}, {"name": "wave"}], strict=False)
    assert result.accepted == ["ok"] and result.rejected == rejected and not result.ok


def test_the_old_two_argument_form_is_unchanged_and_not_tied_to_a_session():
    c, rec = make_cat(lambda r: jr({"success": True, "request_id": "req_x"}))
    c.tools.register("c1", [{"name": "t", "description": "d"}], mode="replace")
    assert rec.json() == {"client_id": "c1", "tools": [{"name": "t", "description": "d"}], "mode": "replace"}


def test_list_reads_this_sessions_tools_or_everything():
    listing = {
        "count": 1,
        "tools": [
            {"client_id": "sdk:s9", "name": "place_clip", "description": "Place", "input_schema": {}, "updated_at": 5}
        ],
        "clients": {},
    }
    c, rec = make_cat(lambda r: jr({"success": True, "request_id": "req_x", "status": "completed", "data": listing}))
    c.update_session_id("s9")
    tools = c.tools.list()
    req = rec.requests[-1]
    assert req.method == "GET" and req.url.path == "/v1/tools" and req.url.params["client_id"] == "sdk:s9"
    assert [(t.name, t.client_id, t.updated_at) for t in tools] == [("place_clip", "sdk:s9", 5)]
    c.tools.list(all=True)
    assert "client_id" not in rec.requests[-1].url.params
    c.tools.list(client_id="premiere", session_id="x")
    assert rec.requests[-1].url.params["client_id"] == "premiere:x"


def test_list_explains_itself_when_the_server_has_no_list_route():
    c, _ = make_cat(lambda r: httpx.Response(405, json={"error": {"code": "METHOD_NOT_ALLOWED", "message": "no"}}))
    with pytest.raises(FalcoreError, match="cannot list registered tools"):
        c.tools.list()


def test_delete_sends_names_in_delete_mode():
    c, rec = make_cat(lambda r: jr(accepted("a", "b")))
    c.tools.delete(["a", "b"], session_id="s")
    assert rec.json() == {"client_id": "sdk:s", "tools": [{"name": "a"}, {"name": "b"}], "mode": "delete"}
    c.tools.delete("a", session_id="s")
    assert rec.json()["tools"] == [{"name": "a"}]


# ------------------------------------------------------------------ chat and the runner
def test_chat_sends_the_session_tool_set_only_when_asked():
    def handler(r):
        return jr(
            {
                "success": True,
                "request_id": "req_x",
                "status": "completed",
                "files": [],
                "usage": {"plumes": 0},
                "data": {},
            }
        )

    c, rec = make_cat(handler)
    c.update_session_id("u1")
    c.chat.create("hello")
    assert rec.json().get("client_id") is None
    c.chat.create("hello", tools=True)
    assert rec.json()["client_id"] == "sdk:u1"
    c.chat.create("hello", client_id="premiere", session_id="u2")
    assert rec.json()["client_id"] == "premiere:u2" and rec.json()["session_id"] == "u2"


def test_the_runner_on_a_catalyst_client_registers_for_its_session_and_answers_tool_calls():
    log = []
    turns = [
        frame(
            "tool_call", {"tool_call_id": "tc1", "tool_name": "place_clip", "arguments": {"file_id": "f", "start": 2.5}}
        ),
        frame("started", {}) + DONE,
    ]

    def handler(r):
        if r.url.path.endswith("/chat"):
            log.append(json.loads(r.content))
            return sse(turns.pop(0))
        log.append(json.loads(r.content))
        return jr(accepted("place_clip"))

    c, _ = make_cat(handler)
    c.update_session_id("user-7")
    runner = ClientToolRunner(c, "premiere")
    runner.add(PLACE, lambda call: {"track": 2, "offset": call.arguments["start"]})
    env = runner.run(message="put a whoosh at 2.5")  # no session id: the client's own
    assert env.reply == "All placed."
    assert log[0]["client_id"] == "premiere:user-7" and log[0]["mode"] == "replace"  # registered for the session
    assert log[1]["client_id"] == "premiere:user-7" and log[1]["session_id"] == "user-7"
    assert log[2]["client_tool_result"]["result"] == {"success": True, "data": {"track": 2, "offset": 2.5}}


@pytest.mark.asyncio
async def test_async_client_register_list_and_runner():
    log = []
    turns = [frame("started", {}) + DONE]

    def handler(r):
        if r.url.path.endswith("/chat"):
            log.append(json.loads(r.content))
            return sse(turns.pop(0))
        if r.method == "GET":
            return jr(
                {
                    "success": True,
                    "request_id": "req_x",
                    "status": "completed",
                    "data": {"tools": [{"client_id": "sdk:a1", "name": "t"}]},
                }
            )
        log.append(json.loads(r.content))
        return jr(accepted("t"))

    c, _ = make_cat(handler, AsyncCatalyst)
    c.update_sessionId("a1")
    result = await c.tools.register(Tool("t", "d"))
    assert result.accepted == ["t"] and log[0]["client_id"] == "sdk:a1"
    assert [t.name for t in await c.tools.list()] == ["t"]
    runner = AsyncClientToolRunner(c, "ed")
    runner.add(Tool("t", "d"), lambda call: {})
    await runner.run(message="go")
    assert log[-1]["client_id"] == "ed:a1"
    await c.close()
