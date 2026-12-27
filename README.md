# falcore for Python

The official Python client for the Falcore API at `https://api.falcorelabs.com`: sound effects and ambience (**Wave**), music (**Composer**), and the agent that designs sound for video (**Chat**).

**Documentation:** the [`docs/`](docs/README.md) folder has the step-by-step [tutorial: build your first product](docs/first-product/README.md) (Python, runnable, with an offline mock server), the [API contract](docs/api/contract-baseline.md), and [MCP setup](docs/mcp-setup.md). This README is the full reference.

```bash
pip install falcore               # Python 3.10 or newer
uv add falcore                    # using uv
pip install "falcore[ws]"         # adds WebSocket chat
pip install "falcore[mix]"        # adds bundled ffmpeg for mixing sound onto a video
```

```python
from falcore import Catalyst

catalyst = Catalyst(api_key="fal_live_...")          # or: export FALCORE_API_KEY=... and call Catalyst()

sound = catalyst.wave.generate("rain on a tin roof", duration=4)
catalyst.download(sound)                              # saves ./<file_id>.mp3

song = catalyst.composer.compose("calm piano", effort="low")
catalyst.download(song.master, "song.mp3")
```

That is the whole first run. The API address is built in. You never create or pass a session id unless you want to.

**What you get:** nothing is printed. Two files appear in the folder you ran it from: one named after the sound's file id (for example `fil_005033c8d6174369a80df306.mp3`; the id differs on every call) and `song.mp3`. Both were produced by running this exact code with each SDK against a replay of a recorded production answer, and the result was the same in all three languages.

> **Use a `fal_test_` key while you build.** Every call is free and answers with a small canned sound, so your tests are fast and cost nothing. Switch to `fal_live_` when you ship.

## Contents

1. [Concepts you need once](#1-concepts-you-need-once)
2. [Create a client](#2-create-a-client)
3. [`wave.generate`](#3-wavegenerate): sound effects
4. [`composer.compose`](#4-composercompose): music
5. [`chat.create` and `chat.stream`](#5-chatcreate-and-chatstream): the agent
   - [5b. Client tools](#5b-client-tools-and-sessions): let the agent act in your editor, per session
   - [5c. Sound design in an editor](#5c-sound-design-in-an-editor-multi-call-turns-the-façade-redo-one-stem): several calls per turn, the editor protocol, redo one stem
6. [What you get back](#6-what-you-get-back)
7. [`download`, `url`, `download_all`](#7-download-url-and-download_all)
8. [`upload`](#8-upload)
9. [Background jobs](#9-background-jobs)
10. [Streaming](#10-streaming)
11. [Errors](#11-errors)
12. [Validation before the request](#12-validation-before-the-request)
13. [Retries, timeouts, idempotency](#13-retries-timeouts-idempotency)
14. [Async](#14-async)
15. [`Wave` and `Composer` on their own](#15-wave-and-composer-on-their-own)
16. [`CatalystMCP`](#16-catalystmcp)
17. [Everything else on the client](#17-everything-else-on-the-client)
18. [Security](#18-security)
19. [Development](#19-development)

---

## 1. Concepts you need once

| Term | What it is | Why you care |
|---|---|---|
| **Session** | A private workspace on the server that holds everything you generate for one piece of work. | Files belong to a session, and continuing a conversation with the agent needs the same session. |
| **Default session** | `Catalyst` creates one (`sdk-<20 hex>`) when you build the client and uses it for every call that does not pass `session_id=`. | You can ignore sessions entirely. Read it with `catalyst.session_id`; switch with `catalyst.update_session_id("customer-42")` or start a fresh one with `catalyst.new_session()`. |
| **Client tool** | A tool your editor or plugin can run for the agent, for example `place_clip`. | You describe it once with `Tool(...)`; the agent decides when to call it. Tools belong to a session. See [5b](#5b-client-tools-and-sessions). |
| **File** | One output (`fil_...`): a sound, a master, a stem, a video. | Returned in `result.files`. Each one remembers its session, so `catalyst.download(file)` needs nothing else. |
| **Generation** | The object a generating call returns. | Wraps the server's answer and adds `.file`, `.master`, `.stems`, `.stem()`, `.track_id()`, `.download()`. |
| **PLUMES** | The unit your balance is counted in. | `result.usage.plumes` is what the call cost. A failed call costs nothing. |
| **Request** | One call, identified by `request_id` (`req_...`). | Quote it when you contact support. Background jobs are followed by it. |

A `fal_live_` key charges your balance. A `fal_test_` key never does.

## 2. Create a client

```python
Catalyst(
    api_key: str | None = None,
    *,
    client_id: str | None = None,
    base_url: str | None = None,
    timeout: float | httpx.Timeout | None = None,
    max_retries: int = 2,
    default_headers: Mapping[str, str] | None = None,
    http_client: httpx.Client | None = None,
)
```

| Argument | Default | What it does |
|---|---|---|
| `api_key` | `$FALCORE_API_KEY` | Your key (`fal_live_...` or `fal_test_...`). Pass it as the first positional argument or by name. If neither is set, `FalcoreError` is raised at construction, before any request. |
| `client_id` | `"sdk"` | The default name of your tool set (see [5b](#5b-client-tools-and-sessions)). |
| `base_url` | `https://api.falcorelabs.com` (or `$FALCORE_BASE_URL`) | For staging or self-hosting only. A trailing `/` or `/v1` is accepted and removed, so `https://api.falcorelabs.com/v1/` works. |
| `timeout` | connect 5 s, ordinary reads 30 s, generation and streams 10 min | One number (seconds) for everything, or an `httpx.Timeout` for fine control. Can be overridden per call. |
| `max_retries` | `2` | How many times a retryable failure is retried. `0` turns retries off. See [section 13](#13-retries-timeouts-idempotency). |
| `default_headers` | none | Extra headers sent on every request. |
| `http_client` | a new `httpx.Client` | Supply your own to set proxies, certificates or a connection pool, or a mock transport in tests. |

| Member | What it does |
|---|---|
| `catalyst.session_id` | The default session id. Assignable: `catalyst.session_id = "my-project"` continues earlier work. |
| `catalyst.update_session_id(id)` | Makes `id` the default session (checked), and returns it. `update_sessionId` is the same method. Use it to give each of your users or clients their own session. |
| `catalyst.client_id` | The default tool-set name (`sdk`). Assignable. |
| `catalyst.new_session()` | Starts a fresh default session and returns its id. |
| `catalyst.copy(**overrides)` | A client with some settings changed, sharing the connection pool and the session. Accepts the constructor arguments above. |
| `catalyst.with_raw_response` | The same client where every call returns a `RawResponse` (headers, status, `request_id`, `rate_limit`, `.parse()`). |
| `catalyst.api_key` | The key (read only). `repr(catalyst)` masks it. |
| `catalyst.close()` | Close the connection pool. `with Catalyst(...) as catalyst:` does it for you. |

## 3. `wave.generate`

Sound effects and ambience from a text description.

```python
catalyst.wave.generate(
    prompt: str | None = None,
    *,
    model: str = "wave-apex-v1",
    steps: int | None = None,
    guidance_scale: float | None = None,
    duration: float | None = None,
    prompts: list[str] | None = None,
    session_id: str | None = None,
    # job options, all optional:
    stream: bool = False,
    async_: bool = False,
    webhook_url: str | None = None,
    webhook_secret: str | None = None,
    metadata: Mapping[str, Any] | None = None,
    idempotency_key: str | None = None,
    timeout: float | httpx.Timeout | None = None,
    extra_headers: Mapping[str, str] | None = None,
) -> Generation | Job | Stream
```

| Argument | Type | Default | Limits | What it does |
|---|---|---|---|---|
| `prompt` | `str` | none | 1 to 8000 characters | What the sound is. Give `prompt` **or** `prompts`, not both and not neither. |
| `prompts` | `list[str]` | none | 1 to 50 items, each 1 to 8000 characters | Several sounds in one call. One file is returned per prompt. |
| `model` | `str` | `"wave-apex-v1"` | `wave-apex-v1` | The Wave model. `wave-apex-1` and `wave-apex` are accepted and sent as `wave-apex-v1`. Anything else fails locally with the list of valid names. |
| `steps` | `int` | server default | 10 to 50 | Generation steps. More steps are slower and usually cleaner. |
| `guidance_scale` | `float` | server default | 1 to 10 | How closely the sound follows the prompt. Higher is stricter. |
| `duration` | `float` | server default | above 0, at most 300 seconds | Length of each sound. |
| `session_id` | `str` | the client's default session | letters, digits, `. _ : -`; starts with a letter or digit; up to 160 characters | Which session the files belong to. |
| `stream` | `bool` | `False` | cannot combine with `async_` | Return a [`Stream`](#10-streaming) of events instead of waiting. |
| `async_` | `bool` | `False` | | Return a [`Job`](#9-background-jobs) at once; the work continues on the server. |
| `webhook_url` | `str` | none | needs `async_=True`; up to 2048 characters | The server calls this URL when the job ends. |
| `webhook_secret` | `str` | none | 16 to 256 characters | Signs the webhook so you can [verify it](#9-background-jobs). |
| `metadata` | `Mapping` | none | JSON object | Your own data, kept with the request. |
| `idempotency_key` | `str` | generated | | See [section 13](#13-retries-timeouts-idempotency). Pass your own to make a retry from *your* code safe too. |
| `timeout` | `float` or `httpx.Timeout` | 10 minutes | | Overrides the client timeout for this call. |
| `extra_headers` | `Mapping` | none | | Headers added to this call only. |

```python
sound = catalyst.wave.generate("a door slam in a stairwell", steps=30, guidance_scale=5, duration=2.5)
sound.file            # the File
sound.file.file_id    # "fil_..."
sound.usage.plumes    # what it cost

many = catalyst.wave.generate(prompts=["rain", "thunder", "distant traffic"], duration=6)
len(many.files)       # 3
```

## 4. `composer.compose`

Music from a text description. Returns a finished track (the **master**) and one **stem** per instrument.

```python
catalyst.composer.compose(
    prompt: str,
    *,
    model: str = "composer-omni-2.5",
    effort: str | None = None,
    duration: float | None = None,
    session_id: str | None = None,
    # job options, all optional:
    stream: bool = False,
    async_: bool = False,
    webhook_url: str | None = None,
    webhook_secret: str | None = None,
    metadata: Mapping[str, Any] | None = None,
    idempotency_key: str | None = None,
    timeout: float | httpx.Timeout | None = None,
    extra_headers: Mapping[str, str] | None = None,
) -> Generation | Job | Stream
```

| Argument | Type | Default | Limits | What it does |
|---|---|---|---|---|
| `prompt` | `str` | **required** | 1 to 8000 characters | The music you want: mood, genre, instruments, tempo. |
| `model` | `str` | `"composer-omni-2.5"` | `composer-omni-2.5`, `composer-omni-2.0`, `wave-composer-omni-v1`, `wave-composer-pulse-v1` | The Composer model. `composer-omni-2.0` is served by 2.5. The legacy and pulse models are offered for compatibility. |
| `effort` | `str` | server default (`low`) | `low`, `medium` (`mid` also accepted) | `medium` adds the symbolic note model and takes longer. Applies to `composer-omni-2.0` and `2.5`. |
| `duration` | `float` | server default | above 0, at most 300 seconds | Target length. |
| `session_id` | `str` | the client's default session | as in `wave.generate` | Which session the files belong to. |
| `stream`, `async_`, `webhook_url`, `webhook_secret`, `metadata`, `idempotency_key`, `timeout`, `extra_headers` | | | | Identical to [`wave.generate`](#3-wavegenerate). |

```python
song = catalyst.composer.compose("warm lo-fi, vinyl crackle, 80 bpm", effort="medium", duration=60)

song.master                      # File: the finished mp3 track
song.stems                       # list[File]: one MIDI part per instrument
song.stem("Grand Piano")         # one stem by instrument name (case does not matter)
song.data["bpm"], song.data["key"], song.data["genre"]
```

**About output formats.** `compose` has no `format` or `file_type` argument because the server decides what a composition is: an mp3 master plus MIDI stems. You choose the format when you *download*: `catalyst.download(song.master, format="wav")` (or `flac`, `ogg`). Stems download as `mid` by default, or can be rendered as audio.

## 5. `chat.create` and `chat.stream`

The agent. Describe what you want in words. With a `video_id` it designs sound for that video: it writes a plan, you approve or edit it, then it generates.

```python
catalyst.chat.create(
    message: str | None = None,
    *,
    video_id: str | None = None,
    session_id: str | None = None,
    plan_markdown: str | None = None,
    client_id: str | None = None,
    client_tool_result: Mapping[str, Any] | None = None,
    editor_context: Mapping[str, Any] | None = None,
    # job options: stream, async_, webhook_url, webhook_secret, metadata,
    #              idempotency_key, timeout, extra_headers
) -> Generation | Job | Stream

catalyst.chat.stream(message=None, *, video_id=None, session_id=None, **same_options) -> Stream
```

| Argument | What it does |
|---|---|
| `message` | What you say to the agent (up to 8000 characters). |
| `video_id` | A video from [`upload`](#8-upload). Without one the agent works from text alone. |
| `session_id` | The conversation. Reuse it to continue; the default session is used otherwise. |
| `plan_markdown` | Your edited version of the plan the agent proposed. Send it with the approving message to change the plan. |
| `client_id` | Identifies your editor or app when you registered [client tools](#17-everything-else-on-the-client). |
| `client_tool_result` | The result of a tool call the agent asked your app to run. |
| `editor_context` | Information about the editor state (selection, playhead) the agent may use. |
| Job options | As in [`wave.generate`](#3-wavegenerate). `chat.stream(...)` is `create(..., stream=True)`. |

`result.status` is `needs_input` when the agent is waiting for you (a plan to approve, a video to upload). `result.reply` is its text and `result.plan_markdown` is the plan.

```python
with catalyst.chat.stream("Make this scene feel tense", video_id=video_id) as stream:
    for text in stream.text():
        print(text, end="")
    final = stream.get_final()
```

## 5b. Client tools and sessions

Let the agent act inside **your** editor or plugin (Premiere, Resolve, a DAW, your own app): you describe the tools your app can run, the agent decides when to use one, you run it and answer. Tools belong to a **session**, so each of your users or clients can have their own.

### Describe a tool

```python
from falcore import Param, Tool

place_clip = Tool(
    name="place_clip",
    description="Place an audio file on the timeline",      # write this for the agent: it decides from it
    params=[
        Param("file_id", "string", "The file to place", required=True),
        Param("start", "number", "Start time in seconds", required=True),
        Param("track", "integer", "Track number (default 1)"),
    ],
)
print(place_clip.to_definition())     # exactly the JSON that will be sent
```

```text
{'name': 'place_clip', 'description': 'Place an audio file on the timeline', 'input_schema': {'type': 'object', 'properties': {'file_id': {'type': 'string', 'description': 'The file to place'}, 'start': {'type': 'number', 'description': 'Start time in seconds'}, 'track': {'type': 'integer', 'description': 'Track number (default 1)'}}, 'required': ['file_id', 'start']}}
```

| `Tool(...)` argument | Meaning |
|---|---|
| `name` | What the agent calls it. Non-empty; unique in one registration. |
| `description` | When to use it. The only thing the agent knows about the tool. |
| `params` | A list of `Param`, or a dict `{"at": "number", "label": {"type": "string", "required": True}}`. No params means no arguments. |
| `input_schema` | A ready-made JSON Schema instead of `params`. Not both. |

| `Param(...)` argument | Meaning |
|---|---|
| `name`, `type` | `type` is `string` (default), `number`, `integer`, `boolean`, `array`, `object`, or the Python type (`str`, `float`, `int`, `bool`, `list`, `dict`). |
| `description` | What the argument is. |
| `required` | The agent must always give it. Default `False`. |
| `enum` | Restrict the value to a list. |
| `items` | The element type of an `array`. |
| `default` | Documentation for the agent; the API does not fill it in. |

Mistakes (empty name, unknown type, repeated names, `items` on a non-array, both `params` and `input_schema`) raise `InvalidRequestError` before anything is sent. Plain dicts `{name, description, input_schema}` are accepted everywhere a `Tool` is.

### Register, list, delete

```python
catalyst = Catalyst()                                  # a session already exists: catalyst.session_id

result = catalyst.tools.register([place_clip])         # for the current session
print(result.accepted, result.client_id)               # ['place_clip'] sdk:sdk-4cdc7c245bf54c0ab066

for tool in catalyst.tools.list():                     # this session's tools
    print(tool.name, "-", tool.description)            # place_clip - Place an audio file on the timeline

catalyst.tools.list(all=True)                          # every tool the account has registered
catalyst.tools.delete("place_clip")                    # remove by name
catalyst.tools.register([place_clip], mode="replace")  # make these the whole set
```

| Call | Returns |
|---|---|
| `tools.register(tools, *, client_id=None, session_id=None, mode="upsert", strict=True, timeout=None)` | `ToolRegistration`: `.accepted` (names), `.rejected` (`{name, reason}`), `.client_id` (what was sent), `.ok`. `mode`: `upsert` adds or updates, `replace` makes these the whole set, `delete` removes the named ones. |
| `tools.list(*, client_id=None, session_id=None, all=False)` | `list[RegisteredTool]`: `client_id`, `name`, `description`, `input_schema`, `updated_at`. |
| `tools.delete(names, *, client_id=None, session_id=None)` | `ToolRegistration` for the removed names. |
| `tools.scope_id(client_id=None, session_id=None)` | The `<client>:<session>` identifier that is sent. |

With `strict=True` (default) a tool the API refuses raises `InvalidRequestError` (code `TOOL_REJECTED`) naming each tool and the reason; with `strict=False` read `result.rejected`. A refused tool is not stored. Listing is free. It needs a gateway that keeps a copy of registrations; on one that does not, `list()` raises `FalcoreError("This server cannot list registered tools ...")`. Tools registered through the MCP `register_editor_tools` tool or a WebSocket message do not appear in `list()`.

### One session per user or per client

`catalyst.update_session_id(id)` makes `id` the session every later call uses (it checks the id and returns it; `update_sessionId` is the same method). A session is just an id you choose: letters, digits, `.`, `_`, `:`, `-`, up to 160 characters, starting with a letter or digit.

```python
catalyst.update_session_id("customer-42")
catalyst.tools.register([place_clip, add_marker])
catalyst.update_session_id("customer-43")              # another customer: nothing registered yet
print([t.name for t in catalyst.tools.list()])         # []
```

```text
customer-42: ['add_marker', 'place_clip']
customer-43: []
customer-43: ['place_clip']
```

Tools belong to the session they were registered in, so register again after switching if the new session should have them. One client serving many users at once should not share a switching `Catalyst`; pass `session_id=` on each call instead (`catalyst.tools.register([t], session_id="customer-42")`, `catalyst.chat.create("...", session_id="customer-42", tools=True)`).

**What is sent.** The API stores tools per account and one `client_id`. To keep sessions apart the SDK sends `<client_id>:<session_id>` (default client `sdk`, so `sdk:customer-42`). Registering, listing, deleting and chatting all build it the same way; you will see it in `tools.list()` results. If you call the HTTP API yourself, use the same form. Named tool sets inside one session: `catalyst.tools.register([...], client_id="premiere")`, `catalyst.chat.create("...", client_id="premiere")`, or `Catalyst(client_id="premiere")` / `catalyst.client_id = "premiere"` for the default name. The whole identifier must fit in 160 characters.

### Let the agent use them

```python
catalyst.chat.create("Put a whoosh at 2.5 seconds", tools=True)          # this session's tools, default name
catalyst.chat.create("...", client_id="premiere")                         # a named tool set
```

Without `tools=True` or `client_id=`, no tools are offered. When the agent wants a tool it sends a `tool_call` event; you answer with `client_tool_result` on the next turn. **`ClientToolRunner` does that loop for you:**

```python
from falcore import Catalyst, ClientToolRunner, Param, Tool

catalyst = Catalyst()
runner = ClientToolRunner(catalyst, "sdk", editor_context=lambda: {"playhead": 12.0})
runner.add(
    Tool("place_clip", "Place an audio file on the timeline",
         params=[Param("file_id", "string", required=True), Param("start", "number", required=True)]),
    lambda call: {"track": 2, "offset": call.arguments["start"]},      # runs in YOUR app
)
answer = runner.run(message="Put a whoosh at 2.5 seconds")              # the client's own session
print(answer.reply)
```

Output of `examples/client_tools.py` against the local mock server (`docs/first-product/mock_server.py`; a real agent chooses its own words):

```text
session: sdk-4cdc7c245bf54c0ab066
registered: ['place_clip'] as sdk:sdk-4cdc7c245bf54c0ab066
listed: place_clip - Place an audio file on the timeline
agent asked for: place_clip {'file_id': 'fil_demo', 'start': 2.5}
agent says: Done, it is on the timeline.
tools in customer-42: 0
```

The runner registers your tools for the run's session (once per session, `mode="replace"`), chats with them on, calls your function for every `tool_call`, sends back what it returns (`success: True`, `data`), reports an exception or an unknown tool as `success: False` with the message (the agent decides what next), and stops at `done` (or with an error after `max_turns`, default 25). Return a dict; anything else is wrapped as `{"value": ...}`. `editor_context` is a function whose result is sent with every turn (playhead, selection). Give `upload_video=lambda: "scene.mp4"` to `run()` for when the agent needs a video. `AsyncClientToolRunner` is the asyncio twin. `@runner.tool("name", description=..., input_schema=...)` is the decorator form.

## 5c. Sound design in an editor: multi-call turns, the façade, redo one stem

A plugin that lets the agent do sound design in an editor needs five things beyond one tool call: to say it can take **several calls per turn**, to describe **the editor's state and geometry**, to **download** the files a call refers to, to answer **every call** (with the right error when an earlier one failed), and to **redo one sound**. All are in the SDK; `examples/sound_design_editor.py` is a complete editor (in-memory timeline, sound design only) you can run offline with `--demo`.

```python
from falcore import Catalyst, ClientToolRunner, EDITOR_CAPABILITIES, EditorContext, Timebase, VideoClip, facade_tools

def state() -> EditorContext:                      # called before EVERY request: the agent sees the editor as it is now
    return EditorContext(video_seconds=60, playhead=12.0, sample_rate=48000,
                         timebase=Timebase(fps_num=24000, fps_den=1001),
                         video_clip=VideoClip(clip_id="v1", sequence_start_seconds=3600.0))

runner = ClientToolRunner(catalyst, "my-editor", editor_context=state,
                          capabilities=EDITOR_CAPABILITIES,        # {multi_call: True, max_calls: 16}
                          validate_arguments=True)                 # bad arguments become a failed answer, not a half-applied edit
runner.add_all(facade_tools(), {"editor_place_sounds": place_sounds, ...})   # the 11 tools of editor protocol v1
reply = runner.run(message="Add sound design to my cut", upload_video=lambda: "cut.mp4")
```

**Capabilities.** `capabilities=ToolCapabilities(multi_call=True, max_calls=16)` (or a dict) goes with the registration: `runner.register()`, `catalyst.tools.register(tools, capabilities=...)` and `Falcore.tools.register(client_id, tools, capabilities=...)` all take it. `max_calls` is 1 to 64. The server honours `multi_call` only where it is switched on; elsewhere you keep one call per turn and nothing else changes.

**The loop.** With `multi_call` the agent may send a batch: several `tool_call` frames in one turn, each a `ToolCall` with `batch_id`, a 1-based `sequence`, `total` and `depends_on` (the `sequence` of a call that must succeed first). The runner runs them in `sequence` order, answers a call whose dependency failed with `success: False, error: "skipped: dependency failed"` WITHOUT running it (`ToolResult.skipped(call)`), and sends all answers as one `client_tool_results` array. A plain single call still goes out as `client_tool_result`. A handler returns a dict (a success), a `ToolResult` (`ToolResult.ok(call, data)`, `ToolResult.fail(call, "download expired", data={...})`; use it for "placed 2 of 3": a success carrying a `failed` list), or raises (a failure with the message).

**Partial resume.** `ClientToolRunner(..., answer_chunk_size=4)` sends answers four at a time; the API waits until every call is answered and sends nothing again meanwhile. `runner.run(results=[...])` sends answers you saved (`ToolResult`s or the `{tool_call_id, result}` dicts) before anything else, for a plugin that restarted mid-batch. `chat.create(..., client_tool_results=[...])` is the raw field.

**Files.** A `tool_call` lists files (ids and metadata, no link). `runner.download_files(call, dest=None)` (or `catalyst.download_call_files(call, dest, session_id=None)`) fetches each through `POST /v1/download` and returns `{file_id: Path}`, saved as `<file_id>.<format>` (default folder: a new temp folder). Fetch them inside the handler, just before placing; links are short-lived.

**Timeline.** `catalyst.sessions.timeline(session)` returns `Timeline`/`Track` objects. A `Track` has `start_seconds`, `end_seconds`, `trim_start_seconds` (skip this much of the file) and `trim_end_seconds`; `track.length_seconds` and `track.source_in_seconds` give the visible length and where playback starts in the file (`falcore.lib.mix.mix_onto_video` applies the trim). `timeline.track(id)`, `.tracks_named(id)` (a `trk_` id repeats across chunks: it names a lane) and `.by_kind("foley")` look tracks up.

**Redo one sound.** `catalyst.regenerate(track_or_id, prompt=None, mode=None, chunk_id=None)` redoes ONE sound and touches nothing else (`mode`: `improve_prompt`, `vary_params`, `custom_prompt`; `chunk_id` picks one clip of a lane and is taken from a `Track`). It returns a `Generation`; its `.file` is the new sound, which you download and swap into your editor (the API does not call your tools for this; `regenerate_stem()` in the example shows it). Or ask in chat ("redo only the footsteps") and the agent sends the remove-and-place calls itself, which your runner answers like any other batch. `runner.regenerate(track)` is the same call on the runner.

**Other runner options.** `timeout=` (seconds, per request), `on_result=lambda call, result: ...` (progress), `AsyncClientToolRunner(handler_timeout=5)` (a slow async handler becomes a failed answer), `editor_context` may return a dict or an `EditorContext` (checked against Catalyst's 24,000-byte limit before sending). Retries, idempotency keys and error types are the client's, as for every call (section 13).

## 6. What you get back

### `Generation`

`wave.generate`, `composer.compose` and `chat.create` return a `Generation`: the server's answer plus shortcuts.

| Member | Type | Meaning |
|---|---|---|
| `.success` | `bool` | `True` unless the call failed (failures raise instead). |
| `.request_id` | `str` | `req_...`. Quote it to support. |
| `.session_id` | `str \| None` | The session the files are in. |
| `.status` | `str` | `completed`, `needs_input`, `queued`, `running`, `failed`, `cancelled`. |
| `.data` | `dict` | Route-specific result. For music: `genre`, `mood`, `bpm`, `key`, `effort`, `message`. For sounds: `count`, `requested`, `failed`. |
| `.files` | `list[File]` | Every file produced. |
| `.usage` | | `.plumes` charged and `.pricing_version`. |
| `.file` | `File \| None` | The main file: the master of a composition, otherwise the first file. |
| `.master` | `File \| None` | The finished track (role `master`); for a single sound, that sound. |
| `.stems` | `list[File]` | Files whose kind is `stem`. |
| `.stem(role)` | `File` | One stem by instrument name. Raises `KeyError` listing the available names. |
| `.track_id(track_id)` | `File` | The file behind a timeline track id (`trk_...`). Makes one free call to read the session timeline. Raises `KeyError` if the track is not in the session. |
| `.download(dest=None, **options)` | `Path \| bytes` | `catalyst.download(self.file, dest, **options)`. |
| `.needs_input`, `.reply`, `.plan_markdown` | | Chat helpers. |

Fields the SDK does not know yet are kept (`model_extra`), so a newer API never breaks an older SDK.

### `File`

| Field | Meaning |
|---|---|
| `file_id` | `fil_...` |
| `kind` | `audio`, `stem` or `video` |
| `role` | `master`, `sound`, or an instrument name for a stem |
| `format` | The stored format (`mp3`, `wav`, `mid`, `mp4`) |
| `duration`, `size_bytes` | When the server knows them |
| `plumes` | What this file cost |
| `expires_at` | When the stored file is removed |
| `session_id` | Filled in by the SDK |

## 7. `download`, `url` and `download_all`

### `download`

```python
catalyst.download(
    target: File | Generation | str | None = None,
    dest: str | os.PathLike | None = None,
    *,
    file_id: str | None = None,
    session_id: str | None = None,
    format: str | None = None,
    to_bytes: bool = False,
    overwrite: bool = True,
    expires_in: int | None = None,
    expiry_date: str | None = None,
    disposition: str | None = None,
    on_progress: Callable[[int, int], None] | None = None,
    timeout: float | httpx.Timeout | None = None,
) -> Path | bytes
```

| Argument | Default | What it does |
|---|---|---|
| `target` | none | What to download: a `File`, a `Generation` (its main file) or a file id string. Give this **or** `file_id`. |
| `dest` | current folder | Where to write. A **file path** is used exactly. A **folder** keeps the name `<file_id>.<format>`. Nothing means `./<file_id>.<format>`. The parent folder must exist. The data is written to `<name>.part` and renamed when complete, so an interrupted download never leaves a half-written file under the real name. |
| `file_id` | none | A file id, instead of `target`. |
| `session_id` | the file's own session | Which session holds the file. **Required** when `target` is a plain file id the SDK has not returned, or when you use `file_id=` for such an id. |
| `format` | `"mp3"` | `mp3`, `wav`, `flac`, `ogg`, `mid` or `midi` (stems), `mp4` (video). A leading dot and capitals are tolerated (`.MP3`). A video downloads in its own format unless you ask. Anything else raises before any request. |
| `to_bytes` | `False` | Return the bytes instead of writing a file. `dest` is ignored. |
| `overwrite` | `True` | `False` raises `FileExistsError` if `dest` already exists, and leaves it untouched. |
| `expires_in` | server default (30 days) | How long the signed link lives, in seconds: above 0, at most one year. |
| `expiry_date` | none | The link expires at this moment instead: ISO 8601 (`2026-12-31T00:00:00Z`) or epoch seconds. |
| `disposition` | `"attachment"` | `attachment` or `inline`. Matters only if the link is opened in a browser. |
| `on_progress` | none | `callback(done_bytes, total_bytes)`; `total` is 0 when the server does not say. |
| `timeout` | 10 minutes | Seconds, or an `httpx.Timeout`. |

**Which session is used.** The API finds a file by its session, so a download always needs one. The SDK fills it in whenever it can be sure: a `File` (or `Generation`) returned by this SDK carries its session, including files from a finished background job, and a file id this client has returned is remembered. For any other file id (from another program, an older run, a database) **`session_id=` is required**. The SDK never guesses: without it, `download` and `url` raise `InvalidRequestError` (field `session_id`) before any request is sent.

```python
catalyst.download(song.master)                                   # ./fil_....mp3
catalyst.download(song.master, "out/song.wav", format="wav")     # exact path
catalyst.download(song.stem("Grand Piano"), "stems/", format="mid")
data = catalyst.download(sound, to_bytes=True)                   # bytes, nothing on disk
catalyst.download(file_id="fil_...", session_id="my-project", dest="a.mp3", overwrite=False)
catalyst.download(sound, on_progress=lambda done, total: print(done, "/", total))
```

### `url`

The same selection arguments, but it returns a `DownloadLink` (`.url`, `.expires_at`, `.file_id`) and downloads nothing. **The link needs no key, so anyone who has it can fetch the file until it expires.** Treat it like a password.

```python
catalyst.url(
    target=None, *, file_id=None, session_id=None, format=None,
    expires_in=None, expiry_date=None, disposition=None, timeout=None,
) -> DownloadLink
```

### `download_all`

```python
catalyst.download_all(
    generation: Generation,
    dest: str | os.PathLike = ".",
    *,
    stems: bool = True,
    format: str | None = None,
    stem_format: str | None = None,
    overwrite: bool = True,
    **download_options,      # session_id, expires_in, expiry_date, disposition, on_progress, timeout
) -> dict[str, Path]
```

| Argument | Default | What it does |
|---|---|---|
| `generation` | **required** | The result of `wave.generate`, `composer.compose` or `chat.create`. |
| `dest` | current folder | Folder to fill. Created if missing. |
| `stems` | `True` | `False` downloads only the main file. |
| `format` | `mp3` | Format of the main file. |
| `stem_format` | `mid` | Format of each stem. Use `mp3` or `wav` for rendered audio. |
| `overwrite` | `True` | As in `download`. |

Returns `{"master": Path, "Grand Piano": Path, ...}`.

## 8. `upload`

Upload a video so the agent can score it.

```python
catalyst.upload(
    file: str | os.PathLike | bytes | BinaryIO,
    *,
    session_id: str | None = None,
    filename: str | None = None,
    content_type: str = "video/mp4",
    auto_delete_days: int | None = None,
    on_progress: Callable[[int, int], None] | None = None,
    multipart: bool | None = None,
    concurrency: int = 3,
    timeout: float | httpx.Timeout | None = None,
) -> Envelope
```

| Argument | Default | What it does |
|---|---|---|
| `file` | **required** | A path, the bytes, or an open binary file. |
| `session_id` | default session | The session the video joins. |
| `filename` | the path's name | Name stored with the video. Needed for bytes and streams. |
| `content_type` | `video/mp4` | MP4 is what the API accepts. |
| `auto_delete_days` | server default | Delete the video after this many days. |
| `on_progress` | none | `callback(done_bytes, total_bytes)`. |
| `multipart` | automatic | `None` chooses by size; `True` or `False` forces one way. |
| `concurrency` | `3` | How many 16 MiB parts go up at once (multipart only). |
| `timeout` | 10 minutes | Per request. |

A file up to about 90 MB goes in one request. A bigger one goes up in resumable 16 MiB parts, each verified by SHA-256; if it is interrupted, `catalyst.uploads.resume(upload_id, file)` sends only what is missing. The answer holds `data["video_id"]`, which you pass to `chat.create(video_id=...)`.

```python
up = catalyst.upload("clip.mp4", on_progress=lambda d, t: print(f"{d}/{t}"))
reply = catalyst.chat.create("Add ambient city night sound", video_id=up.data["video_id"])
```

## 9. Background jobs

Add `async_=True` to `wave.generate`, `composer.compose` or `chat.create`. The call returns a `Job` immediately and the work continues on the server.

```python
job = catalyst.composer.compose("epic orchestral build", duration=120, async_=True)

job.request_id                # "req_..."
job.status                    # latest known status
env = job.wait(timeout=600)   # blocks; returns the finished Envelope
job.get(wait=10)              # one poll; wait=N long-polls up to N seconds
job.cancel()
for frame in job.events():    # replays the request's events; resumes after a dropped connection
    print(frame.event)
```

| `Job` member | What it does |
|---|---|
| `wait(timeout=600, *, on_progress=None)` | Waits for `completed` or `needs_input`. A `failed` request raises its own error (`QuotaExceededError`, `JobFailedError`, ...), a `cancelled` one raises `JobCancelledError`, and running out of `timeout` seconds raises `JobTimeoutError` (the job keeps running). `on_progress(envelope)` is called after each poll. |
| `get(*, wait=None)` | Fetch the current state. |
| `cancel()` | Ask the server to stop. |
| `events(*, after=None)` | Iterate events, resuming after a drop. |

`env.files` holds the results. Each file carries its session, so `catalyst.download(env.files[0])` works as is.

**Webhook instead of waiting.** Pass `webhook_url` and a `webhook_secret` (16 to 256 characters). The server POSTs the result when done. Check every delivery before trusting it:

```python
from falcore import verify_webhook, WebhookVerificationError

# verify_webhook(payload, signature, secret, *, tolerance=300, now=None) -> dict
try:
    event = verify_webhook(raw_body_bytes, request.headers["Falcore-Signature"], secret)
except WebhookVerificationError:
    ...  # answer 400 and ignore the delivery
```

`payload` must be the raw bytes of the body, not re-encoded JSON. `tolerance` is how many seconds old a delivery may be (default 5 minutes).

## 10. Streaming

`stream=True` returns a `Stream` of typed frames. Use it in a `with` block so the connection closes.

```python
with catalyst.wave.generate("rain", stream=True) as stream:
    for frame in stream:
        print(frame.event, frame.data)
    final = stream.get_final()     # the same envelope a normal call returns
```

Frame events: `started`, `progress`, `narration`, `message`, `plan`, `sound`, `file`, `tool_call`, `needs_video`, `usage`, `done`, `error`, `cancelled`. `stream.text()` yields just the message text. A stream is never silently repeated: if the connection drops, resume with `catalyst.requests.events(request_id, after=last_event_id)`.

## 11. Errors

Everything the SDK raises on purpose derives from `FalcoreError`.

```
FalcoreError
├── APIConnectionError          could not reach the server
│   └── APITimeoutError         no answer in time
├── APIStatusError              the server answered with an error
│   ├── InvalidRequestError     400/422 (also raised locally, see section 12)
│   ├── AuthenticationError     401  UNAUTHORIZED, KEY_EXPIRED
│   ├── QuotaExceededError      402  QUOTA_EXCEEDED   (never retried)
│   ├── PermissionDeniedError   403
│   ├── NotFoundError           404
│   ├── ConflictError           409
│   ├── PayloadTooLargeError    413
│   ├── RateLimitError          429  RATE_LIMITED, CONCURRENCY_LIMIT
│   └── InternalServerError     5xx
│       └── UpstreamError       a service behind the API failed
├── JobFailedError, JobCancelledError, JobTimeoutError
└── WebhookVerificationError
```

`APIStatusError` fields: `status`, `code`, `message`, `retryable`, `request_id`, `details`, `response`, `body`. `RateLimitError` adds `retry_after` (seconds). **Branch on `code`, never on `message`.**

```python
from falcore import (AuthenticationError, QuotaExceededError, RateLimitError,
                     InvalidRequestError, APIConnectionError, APIStatusError)

try:
    song = catalyst.composer.compose("calm piano")
except InvalidRequestError as e:
    print("fix the request:", e.details)            # also raised locally, before sending
except AuthenticationError as e:
    print("check your key:", e.code)                # UNAUTHORIZED or KEY_EXPIRED
except QuotaExceededError as e:
    print("out of plumes, remaining:", e.details["remaining"])
except RateLimitError as e:
    print("slow down for", e.retry_after, "seconds")
except APIConnectionError:
    print("network problem; safe to retry")
except APIStatusError as e:
    print(e.status, e.code, e.request_id)           # anything else the server said
```

File problems from `download` are ordinary Python errors: `FileExistsError` (with `overwrite=False`), `FileNotFoundError` (missing parent folder), `PermissionError`. `KeyError` comes from `.stem()` and `.track_id()` when the name is not there. A key never appears in an error message or `repr` (it shows as `fal_live_****`).

## 12. Validation before the request

The SDK checks the live API's own limits first, so a typo is a clear local `InvalidRequestError` (status 422, code `INVALID_REQUEST`) with `details=[{"field": ..., "message": ..., "client_side": True}]`. **No request is sent and nothing is charged.**

| Field | Rule |
|---|---|
| `prompt` | 1 to 8000 characters, not blank; required for `compose` |
| `prompts` | 1 to 50 items; not together with `prompt` |
| `model` | one of the lists in sections 3 and 4 (aliases mapped) |
| `effort` | `low` or `medium` (`mid` mapped) |
| `steps` | integer, 10 to 50 |
| `guidance_scale` | number, 1 to 10 |
| `duration` | above 0, at most 300 |
| `session_id`, `file_id` | `^[A-Za-z0-9][A-Za-z0-9._:\-]{0,159}$` |
| `format` | `mp3 wav flac ogg mid midi mp4` |
| `expires_in` | integer, above 0, at most 365 days |
| `disposition` | `attachment` or `inline` |

If the server one day allows more than the SDK does, the server is still the judge: the SDK only stops requests it knows would be refused.

## 13. Retries, timeouts, idempotency

- **What is retried:** connection errors, `408`, `409` when the server says it is retryable, `429` (the `Retry-After` header is honoured) and `5xx`. Waits start at 0.5 s and double up to 8 s, with jitter, up to `max_retries` (default 2). A `Retry-After` longer than 120 s is not waited for: the error is raised.
- **Never retried:** `QuotaExceededError` and every other `4xx`.
- **Idempotency:** every generating POST carries an `Idempotency-Key` (generated, or yours via `idempotency_key=`) that is reused across the SDK's own retries, so a retry never creates a second job or a second charge. Reusing a key with a *different* request raises `ConflictError`.
- **Timeouts:** connect 5 s, reads 30 s, generation and streams 10 minutes. Override per client (`timeout=`) or per call.

## 14. Async

`AsyncCatalyst` has the same surface; every call is awaited.

```python
import asyncio
from falcore import AsyncCatalyst

async def main():
    async with AsyncCatalyst(api_key="fal_live_...") as catalyst:
        song = await catalyst.composer.compose("calm piano")
        await song.download("song.mp3")
        await catalyst.download(song.master, "again.mp3")

asyncio.run(main())
```

`AsyncGeneration.track_id()` and `.download()` are awaited. Jobs use `await job.wait()`, streams use `async for`.

## 15. `Wave` and `Composer` on their own

If you only need one product:

```python
from falcore import Wave, Composer

wave = Wave(api_key="fal_live_...")
sound = wave.generate("rain on a tin roof", duration=4)    # same arguments as catalyst.wave.generate
wave.download(sound)                                       # same arguments as catalyst.download
wave.upload("clip.mp4")                                    # same arguments as catalyst.upload

composer = Composer(api_key="fal_live_...")
song = composer.compose("calm piano", effort="low")        # same arguments as catalyst.composer.compose
composer.download(song.master)
```

Both take the same constructor arguments as `Catalyst`, and each keeps its own session (`.session_id`). `AsyncWave` and `AsyncComposer` are the awaited versions.

## 16. `CatalystMCP`

The Falcore MCP server lets AI tools (Claude, Cursor, VS Code, Windsurf) call Falcore directly. `CatalystMCP` is deliberately not called `mcp`, so it never collides with the `mcp` package.

```python
from falcore import CatalystMCP

mcp = CatalystMCP(api_key="fal_live_...", url="https://api.falcorelabs.com/mcp", timeout=60.0)

print(CatalystMCP.config("claude-code"))   # claude-code | claude-desktop | cursor | vscode | windsurf | stdio
mcp.tools()                                # [{"name": "get_usage", "description": ..., "inputSchema": ...}, ...]
mcp.call("get_usage", {})                  # run one tool: returns {"content": [...], "isError": ...}
```

| Member | What it does |
|---|---|
| `CatalystMCP(api_key=None, *, url=..., timeout=60.0)` | Reads `$FALCORE_API_KEY` if `api_key` is omitted. |
| `CatalystMCP.config(client)` | Static. Setup text for an AI tool. It refers to `$FALCORE_API_KEY` and never contains your key. An unknown client raises `InvalidRequestError`. |
| `.tools()` | The server's tool list. |
| `.call(name, arguments=None)` | Run a tool. Failures raise `FalcoreError`. |
| `.url` | The endpoint. |

Fourteen tools exist: `chat`, `generate_sound`, `compose_music`, `upload_video`, `score_video`, `approve_plan`, `edit_plan`, `get_session`, `get_file_url`, `regenerate_layer`, `register_editor_tools`, `get_request`, `cancel_request`, `get_usage`. For an editor that cannot speak HTTP MCP, run the bridge: `FALCORE_API_KEY=... npx -y @falcore/mcp`.

## 17. Everything else on the client

All of these live on `Catalyst` as well as `Falcore`.

| Call | Purpose |
|---|---|
| `catalyst.usage.get()` | Balance (`plumes.remaining`), this month's use, limits and prices. Free, and works at a zero balance. |
| `catalyst.sessions.fetch(session_id, *, file_id=None, video_id=None)` | A session's timeline, files and videos. |
| `catalyst.sessions.timeline(session_id)` | The sounds on the timeline with stable `trk_` and `chk_` ids. |
| `catalyst.assets.regenerate(session_id, track_id, *, chunk_id=None, mode=None, prompt=None, ...)` | Redo one sound. `mode` is `improve_prompt`, `vary_params` or `custom_prompt`. Also takes the job options. |
| `catalyst.tools.register(tools, *, client_id=None, session_id=None, mode="upsert", strict=True)` | Tell the agent which editor tools you can run, for a session. Also `tools.list()`, `tools.delete()`, `tools.scope_id()`. The old `register(client_id, [dicts])` form still works. See [5b](#5b-client-tools-and-sessions). |
| `catalyst.requests.get / list / iter / cancel / events` | Follow any request. `list` and `iter` filter by `session_id`, `status`, `limit` (and `cursor` for `list`). |
| `catalyst.tokens.create(*, ttl_seconds=300, scopes=None, origin=None)` | A 30 to 600 second token for a browser. Create it on your server; never ship your key to a page. |
| `catalyst.webhooks.set(url) / get() / delete()` | The account-wide webhook. |
| `catalyst.realtime.connect(session_id)` | WebSocket chat (`pip install "falcore[ws]"`). |
| `catalyst.sound_design.score_video(path, prompt=..., *, session_id=None, approve="auto", edit=None, out_dir=None, mix=False, timeout=1800.0, on_progress=None)` | Upload, plan, approve, generate, download and optionally mix, in one call. `approve` is `"auto"`, `"never"`, or a function that gets the plan and returns `True`, `False` or an edited plan. |
| `catalyst.uploads.create / get / resume / complete / abort` | The lower-level upload calls (these take `session_id` first). |
| `catalyst.files.url / download / download_url` | The lower-level download calls (these take `session_id` first). |

The older `Falcore` client, where every call takes `session_id` first, keeps working exactly as before. There is also a command line: `falcore login`, `falcore usage`, `falcore sound "rain" -o rain.wav`, `falcore compose`, `falcore chat`, `falcore score clip.mp4`, `falcore mcp config claude-code`.

## 18. Security

- Your key is never logged and never appears in an error or `repr`.
- The SDK sends no `Origin` header. For a browser, mint a short-lived token on your server with `catalyst.tokens.create()`.
- Signed download links need no key: do not paste them in public places.
- Verify every webhook with `verify_webhook` before acting on it.

Report a vulnerability as described in [`SECURITY.md`](SECURITY.md).

## 19. Development

```bash
uv venv && uv pip install -e . --group dev
.venv/bin/ruff check . && .venv/bin/mypy && .venv/bin/pytest --cov=falcore
FALCORE_LIVE=1 FALCORE_API_KEY=fal_test_... .venv/bin/pytest tests/live     # against a real deployment
```

Recorded fixtures live in [`docs/fixtures`](docs/fixtures); the API contract in [`docs/api`](docs/api).

## Before you ship

> [!IMPORTANT] Production checklist
> - Use a `fal_live_` key only on your server, from an environment variable.
> - Give every billed call an idempotency key (the SDK does this for you) so a retry never bills twice.
> - Put music and video sound design in background jobs (`async_=True`) and use a webhook or `job.wait()`.
> - Catch `QuotaExceededError` and `RateLimitError`; never retry quota errors.
> - Pin an exact version of `falcore`: the SDK is 0.x and its surface can change between minor versions.

> [!WARNING] Never ship a live key in code that runs in a browser or on a user's device.
