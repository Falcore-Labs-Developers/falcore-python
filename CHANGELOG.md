# Changelog

## Unreleased

- **Sound design in an editor (multi-call turns).** `ToolCall` now carries `batch_id`, `sequence`, `total` and `depends_on`. `ClientToolRunner` / `AsyncClientToolRunner` run every call of a batch in `sequence` order, answer a call whose dependency failed with `skipped: dependency failed` without running it, and answer them all in one `client_tool_results` array (a single plain call still goes as `client_tool_result`). New runner options: `capabilities`, `validate_arguments`, `answer_chunk_size` (partial resume), `timeout`, `on_result`, `handler_timeout` (async); `run(results=...)` resumes a turn; `add_all`, `download_files`, `regenerate`.
- **Capabilities.** `tools.register(..., capabilities=ToolCapabilities(multi_call=True, max_calls=16))` on `Falcore` and `Catalyst` (sync and async); `chat.create(..., client_tool_results=[...])`.
- **Editor protocol v1.** `falcore.lib.editor`: `facade_tools()` (the 11 `editor_*` definitions), `EDITOR_CAPABILITIES`, typed `EditorContext` / `Timebase` / `VideoClip` / `MarkedArea` / `EditorClip` (geometry for exact sync). `ToolResult` (`ok`, `fail`, `skipped`, `to_wire`) and `ToolCapabilities` models.
- **Files and timeline.** `catalyst.download_call_files(call)`; `Track.length_seconds` / `.source_in_seconds`, `Timeline.track()` / `.tracks_named()` / `.by_kind()`.
- **Redo one sound.** `catalyst.regenerate(track_or_id, prompt=, mode=, chunk_id=)` with the client's default session.
- `examples/sound_design_editor.py` (a complete in-memory editor, `--demo` runs offline) and `examples/fake_catalyst.py` (a scripted Catalyst for tests).
- **Client tools, per session.** `Tool` and `Param` describe a tool without hand-written JSON Schema. `catalyst.tools.register(tools, client_id=, session_id=, mode=, strict=)`, `tools.list(all=)`, `tools.delete(names)` and `tools.scope_id()` work on the `Catalyst` client; tools belong to the session they are registered in (the SDK sends `<client_id>:<session_id>`). The old `tools.register("client-id", [dicts])` form is unchanged. A refused tool raises `InvalidRequestError` (code `TOOL_REJECTED`) unless `strict=False`.
- **`catalyst.update_session_id(id)`** (alias `update_sessionId`) switches the default session, checked. `Catalyst(client_id=...)` / `catalyst.client_id` set the default tool-set name (`sdk`).
- **`catalyst.chat.create / stream`** take `tools=True` or `client_id="name"` to let the agent use this session's tools.
- **`ClientToolRunner(catalyst, "name")`** now accepts a `Catalyst` client: it registers for the session of each run (the client's own by default), `.add(tool, fn)` takes a `Tool`, and `run()` no longer needs a session id. `AsyncClientToolRunner` likewise.
- `tools.list()` needs a gateway that keeps a copy of registrations and says so when it does not.

## 0.2.0

- **`Catalyst`, `AsyncCatalyst`, `Wave`, `Composer`**: the new front door. `catalyst.wave.generate(prompt)`, `catalyst.composer.compose(prompt)`, `catalyst.chat.create(message)`, `catalyst.download(file)`, `catalyst.upload(path)`. The session id is optional on generating calls (a private default session is created and reused); `Falcore` is unchanged.
- **`Generation`** results with `.file`, `.master`, `.stems`, `.stem(role)`, `.track_id(id)`, `.download()`; every `File` now carries its `session_id`.
- **Downloading** takes `format` (default `mp3`), `dest`, `to_bytes`, `overwrite`, `expires_in`, `expiry_date`, `disposition`, `on_progress`; new `catalyst.url()` and `catalyst.download_all()`. A bare file id needs `session_id=`; the SDK never guesses a session for it.
- **Checks before sending**: models (with `wave-apex-1` mapped to `wave-apex-v1`), `effort`, `steps`, `guidance_scale`, `duration`, prompts, ids, formats and link options fail locally as `InvalidRequestError` and cost nothing.
- **`CatalystMCP`**: setup text for AI tools, and `tools()` / `call()` against the Falcore MCP server.
- `base_url` accepts a trailing `/v1`.

## 0.1.0

First release. Sync and async clients; wave, composer, chat (stream, async), uploads (single and resumable), files, sessions, assets, tools, requests, usage, tokens, webhooks, realtime; `sound_design.score_video`, `ClientToolRunner`; typed errors; retries with idempotency keys; SSE parser with property tests.
