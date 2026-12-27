"""A scripted, offline stand-in for Catalyst, used by `sound_design_editor.py --demo` and by the tests. No network, no key.

It speaks the parts of the API a sound-design editor uses: `POST /v1/tools`, `POST /v1/chat` (server-sent events, including multi-call
turns), `GET /v1/fetch/{session}`, `POST /v1/assets/regenerate`, `POST /v1/download` and `GET /v1/files/{token}`. It also CHECKS what the
client sends (a result for an unknown call id, a batch answered twice...) and records every problem in `fake.violations`, so a test can
assert the client followed the protocol.

What the "agent" does is decided by the message (case-insensitive):

* contains `sound design`     one multi-call turn of 4 calls: place 3 sounds, mark cues, set gain (depends on 1), set fades (depends on 1)
* contains `redo` or `regenerate`  a multi-call turn that replaces ONLY the foley lane: remove it, place the new file (depends on 1)
* anything else               a plain text reply with no tool call

`FakeCatalyst(expired={"fil_..."})` makes those files fail to download (HTTP 410), which makes the placement call fail on the host side.
"""

from __future__ import annotations

import io
import json
import math
import re
import struct
import threading
import wave
from collections.abc import Iterator
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any

import httpx

SESSION = "sdk-demo"


def trk(name: str) -> str:
    """A `trk_...` id (the real ones are `trk_` plus 20 hex characters)."""
    return "trk_" + name.encode().hex().ljust(20, "0")[:20]


AMB, FOLEY, DOOR = trk("ambience"), trk("foley"), trk("door")


def make_wav(seconds: float = 0.5, rate: int = 8000, hz: float = 440.0) -> bytes:
    buf = io.BytesIO()
    with wave.open(buf, "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(rate)
        n = int(seconds * rate)
        w.writeframes(b"".join(struct.pack("<h", int(8000 * math.sin(2 * math.pi * hz * i / rate))) for i in range(n)))
    return buf.getvalue()


def file_ref(file_id: str, role: str, duration: float = 0.5) -> dict[str, Any]:
    return {"file_id": file_id, "kind": "audio", "role": role, "format": "wav", "duration": duration, "plumes": 0}


def sse(event: str, data: dict[str, Any], session: str = SESSION) -> str:
    body = {"event": event, "service": "catalyst", "session_id": session, "request_id": "req_fake", "data": data}
    return f"event: {event}\ndata: {json.dumps(body)}\n\n"


class FakeCatalyst:
    """The scripted server. Use it as an httpx transport handler (`httpx.MockTransport(fake)`) or over a real socket (`serve(fake)`)."""

    def __init__(self, *, expired: set[str] | None = None, scenario: str | None = None) -> None:
        self.expired = set(expired or ())
        self.requests: list[dict[str, Any]] = []
        self.violations: list[str] = []
        self.registered: dict[str, Any] = {}
        self.capabilities: dict[str, Any] | None = None
        self.answers: dict[str, dict[str, Any]] = {}  # tool_call_id -> result, every answer ever accepted
        self.chat_bodies: list[dict[str, Any]] = []
        self.regenerated: list[dict[str, Any]] = []
        self.issued: list[dict[str, Any]] = []  # every tool_call the agent sent, in order
        self._awaiting: list[str] = []  # tool_call_ids of the batch still waiting for answers
        self._current: list[str] = []  # every call id of the batch being answered
        self._serial = 0
        self._tokens: dict[str, str] = {}
        self._versions: dict[str, int] = {}
        self.timeline_tracks = [
            self._track(AMB, "ambience", "fil_amb_1", 0.0, 12.0),
            self._track(FOLEY, "foley", "fil_foley_1", 5.8, 6.3),
            self._track(DOOR, "hard_sfx", "fil_door_1", 9.2, 9.7),
        ]

    # ------------------------------------------------------------------------------------------------ helpers
    @staticmethod
    def _track(track_id: str, kind: str, file_id: str, start: float, end: float) -> dict[str, Any]:
        return {
            "id": track_id,
            "kind": kind,
            "layer": 1,
            "chunk_id": "chk_" + "a" * 20,
            "file_id": file_id,
            "start_seconds": start,
            "end_seconds": end,
            "trim_start_seconds": 0.05,
            "trim_end_seconds": 0.0,
            "prompt": f"{kind} for the scene",
        }

    def _id(self, prefix: str) -> str:
        self._serial += 1
        return f"{prefix}_{self._serial:04d}"

    def _json(self, body: Any, status: int = 200) -> httpx.Response:
        return httpx.Response(status, json=body, headers={"x-request-id": "req_0123456789abcdef0123"})

    def _envelope(self, data: Any, files: list[dict[str, Any]] | None = None) -> httpx.Response:
        return self._json(
            {
                "success": True,
                "request_id": "req_0123456789abcdef0123",
                "service": "catalyst",
                "session_id": SESSION,
                "status": "completed",
                "data": data,
                "files": files or [],
                "usage": {"plumes": 0},
                "error": None,
            }
        )

    def _error(self, status: int, code: str, message: str) -> httpx.Response:
        return self._json(
            {
                "success": False,
                "request_id": "req_0123456789abcdef0123",
                "status": "failed",
                "error": {"code": code, "message": message, "retryable": False},
            },
            status,
        )

    def _call(self, name: str, arguments: dict[str, Any], batch: dict[str, Any] | None, **extra: Any) -> dict[str, Any]:
        call: dict[str, Any] = {
            "tool_call_id": self._id("call"),
            "tool_name": name,
            "arguments": arguments,
            "files": extra.pop("files", []),
        }
        if batch is not None:
            call.update(batch)
            call.update(extra)
        return call

    def _stream(self, calls: list[dict[str, Any]], reply: str, status: str) -> httpx.Response:
        text = sse("started", {}) + sse("narration", {"text": "Working on it"}) + sse("message", {"text": reply})
        for c in calls:
            self.issued.append(c)
            text += sse("tool_call", c)
        text += sse("usage", {"plumes": 0})
        text += sse("done", {"summary": {"reply": reply, "status": status}, "files": [], "usage": {"plumes": 0}})
        return httpx.Response(200, content=text.encode(), headers={"content-type": "text/event-stream"})

    # ------------------------------------------------------------------------------------------------ the agent
    def _batch(self, plans: list[tuple[str, dict[str, Any], dict[str, Any]]], reply: str) -> httpx.Response:
        """Several calls as one multi-call turn. A plan is (tool_name, arguments, extras) where extras may hold `files` and `depends_on`."""
        batch_id = self._id("bat")
        calls = [
            self._call(name, args, {"batch_id": batch_id, "sequence": i, "total": len(plans)}, **dict(extra))
            for i, (name, args, extra) in enumerate(plans, start=1)
        ]
        self._awaiting = [str(c["tool_call_id"]) for c in calls]
        self._current = list(self._awaiting)
        if len(calls) > 1 and not (self.capabilities or {}).get("multi_call"):
            self.violations.append("multi-call turn for a client that did not register multi_call")
        return self._stream(calls, reply, "needs_input")

    def _plan_sound_design(self) -> httpx.Response:
        items = [
            {
                "track_id": AMB,
                "file_id": "fil_amb_1",
                "kind": "ambience",
                "lane": "ambience_track_1",
                "start_seconds": 0.0,
                "trim_start_seconds": 0.05,
                "trim_end_seconds": 0.0,
                "visible_seconds": 0.4,
                "gain_db": 0.0,
                "fade_in_seconds": 0.0,
                "fade_out_seconds": 0.0,
            },
            {
                "track_id": FOLEY,
                "file_id": "fil_foley_1",
                "kind": "foley",
                "lane": "foley_track_1",
                "start_seconds": 5.8,
                "trim_start_seconds": 0.05,
                "trim_end_seconds": 0.0,
                "visible_seconds": 0.4,
                "gain_db": 0.0,
                "fade_in_seconds": 0.0,
                "fade_out_seconds": 0.0,
            },
            {
                "track_id": DOOR,
                "file_id": "fil_door_1",
                "kind": "hard_sfx",
                "lane": "hard_sfx_track_1",
                "start_seconds": 9.2,
                "trim_start_seconds": 0.0,
                "trim_end_seconds": 0.0,
                "visible_seconds": 0.5,
                "gain_db": 0.0,
                "fade_in_seconds": 0.0,
                "fade_out_seconds": 0.12,
            },
        ]
        files = [
            file_ref("fil_amb_1", "ambience"),
            file_ref("fil_foley_1", "foley"),
            file_ref("fil_door_1", "hard_sfx"),
        ]
        return self._batch(
            [
                ("editor_place_sounds", {"items": items}, {"files": files}),
                ("editor_mark_cues", {"markers": [{"seconds": 9.2, "name": "door slam"}]}, {}),
                ("editor_set_gain", {"track_ids": [FOLEY], "db": -3.0, "mode": "adjust"}, {"depends_on": 1}),
                (
                    "editor_set_fades",
                    {"track_ids": [AMB], "fade_in_seconds": 0.1, "fade_out_seconds": 0.1},
                    {"depends_on": 1},
                ),
            ],
            "I placed three sounds.",
        )

    def _plan_redo_foley(self) -> httpx.Response:
        version = self._versions.get(FOLEY, 1) + 1
        self._versions[FOLEY] = version
        new_id = f"fil_foley_{version}"
        self.timeline_tracks[1]["file_id"] = new_id
        item = {
            "track_id": FOLEY,
            "file_id": new_id,
            "kind": "foley",
            "lane": "foley_track_1",
            "start_seconds": 5.8,
            "trim_start_seconds": 0.0,
            "trim_end_seconds": 0.0,
            "visible_seconds": 0.5,
            "gain_db": 0.0,
            "fade_in_seconds": 0.0,
            "fade_out_seconds": 0.0,
        }
        return self._batch(
            [
                ("editor_remove_sounds", {"track_ids": [FOLEY]}, {}),
                ("editor_place_sounds", {"items": [item]}, {"files": [file_ref(new_id, "foley")], "depends_on": 1}),
            ],
            "Replaced the footsteps only.",
        )

    def _chat(self, body: dict[str, Any]) -> httpx.Response:
        self.chat_bodies.append(body)
        if not body.get("client_id"):
            self.violations.append("chat without client_id")
        answers = list(body.get("client_tool_results") or [])
        if body.get("client_tool_result"):
            if body.get("client_tool_results"):
                self.violations.append("both client_tool_result and client_tool_results sent")
            answers.append(body["client_tool_result"])
        if answers:
            for a in answers:
                cid = a.get("tool_call_id")
                if cid not in self._awaiting:
                    self.violations.append(f"answer for a call that is not awaiting: {cid}")
                    return self._error(422, "INVALID_REQUEST", f"Unknown tool_call_id {cid}.")
                if not isinstance(a.get("result", {}).get("success"), bool):
                    self.violations.append("success is not a boolean")
                self.answers[cid] = a["result"]
                self._awaiting.remove(cid)
            if self._awaiting:  # nothing is re-sent while answers are missing
                return self._stream([], f"Waiting for {len(self._awaiting)} more answer(s).", "needs_input")
            failed = [c for c in self._current if not self.answers[c]["success"]]
            return self._stream(
                [], "Done." if not failed else f"Done, {len(failed)} call(s) failed or were skipped.", "completed"
            )
        prompt = ((body.get("input") or {}).get("prompt") or "").lower()
        if "sound design" in prompt:
            return self._plan_sound_design()
        if "redo" in prompt or "regenerate" in prompt:
            return self._plan_redo_foley()
        return self._stream([], "Tell me what to do with the sound.", "completed")

    # ------------------------------------------------------------------------------------------------ HTTP
    def handle(self, method: str, path: str, body: dict[str, Any] | None, base: str) -> httpx.Response:
        self.requests.append({"method": method, "path": path, "body": body})
        route = path.removeprefix("/v1")
        if method == "POST" and route == "/tools":
            assert body is not None
            self.registered = {t["name"]: t for t in body["tools"]}
            self.capabilities = body.get("capabilities")
            return self._json(
                {"success": True, "request_id": "req_x", "accepted": list(self.registered), "rejected": []}
            )
        if method == "POST" and route == "/chat":
            assert body is not None
            return self._chat(body)
        if method == "GET" and route.startswith("/fetch/"):
            return self._envelope({"timeline": {"chunks": [], "tracks": self.timeline_tracks}})
        if method == "POST" and route == "/assets/regenerate":
            assert body is not None
            self.regenerated.append(body)
            track = next((t for t in self.timeline_tracks if t["id"] == body["track_id"]), None)
            if track is None:
                return self._error(404, "NOT_FOUND", "That track is not in this session's timeline.")
            version = self._versions.get(track["id"], 1) + 1
            self._versions[track["id"]] = version
            track["file_id"] = f"fil_{track['kind']}_{version}"
            return self._envelope(
                {
                    "track_id": track["id"],
                    "chunk_id": track["chunk_id"],
                    "mode": body.get("mode") or "improve_prompt",
                    "reply": "Regenerated.",
                },
                [file_ref(track["file_id"], track["kind"])],
            )
        if method == "POST" and route == "/download":
            assert body is not None
            token = "tok_" + body["file_id"]
            self._tokens[token] = body["file_id"]
            return self._envelope(
                {"url": f"{base}/v1/files/{token}", "file_id": body["file_id"], "expires_at": "2099-01-01T00:00:00Z"}
            )
        m = re.fullmatch(r"/files/(.+)", route)
        if method == "GET" and m:
            file_id = self._tokens.get(m.group(1))
            if file_id is None or file_id in self.expired:
                return self._error(410, "NOT_FOUND", "This link has expired.")
            return httpx.Response(200, content=make_wav(), headers={"content-type": "audio/wav"})
        return self._error(404, "NOT_FOUND", f"{method} {path}")

    def __call__(self, request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content) if request.content else None
        return self.handle(
            request.method, request.url.path, body, f"{request.url.scheme}://{request.url.netloc.decode()}"
        )

    def transport(self) -> httpx.MockTransport:
        return httpx.MockTransport(self)


@contextmanager
def serve(fake: FakeCatalyst) -> Iterator[str]:
    """Run `fake` on a real loopback socket and yield its base URL (`http://127.0.0.1:<port>`), so the whole HTTP and SSE path is exercised."""
    holder: dict[str, str] = {}

    class Handler(BaseHTTPRequestHandler):
        def _go(self, method: str) -> None:
            length = int(self.headers.get("content-length") or 0)
            raw = self.rfile.read(length) if length else b""
            res = fake.handle(method, self.path.split("?")[0], json.loads(raw) if raw else None, holder["base"])
            self.send_response(res.status_code)
            for k, v in res.headers.items():
                if k.lower() not in ("content-length", "transfer-encoding", "content-encoding"):
                    self.send_header(k, v)
            self.send_header("content-length", str(len(res.content)))
            self.end_headers()
            self.wfile.write(res.content)

        def do_GET(self) -> None:  # noqa: N802
            self._go("GET")

        def do_POST(self) -> None:  # noqa: N802
            self._go("POST")

        def log_message(self, *_: Any) -> None:
            pass

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    holder["base"] = f"http://127.0.0.1:{server.server_address[1]}"
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield holder["base"]
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=5)
