from __future__ import annotations

import io
import json
import os
from pathlib import Path

import httpx

from conftest import KEY, fixture, jr, make
from falcore import cli


def run(argv, handler=None, **kw):
    client, rec = make(handler or (lambda r: jr({})))
    out, err = io.StringIO(), io.StringIO()
    code = cli.run(argv, make_client=lambda k, b: client, out=out, err=err, **kw)
    return code, out.getvalue(), err.getvalue(), rec


def test_mcp_config_prints_each_client_and_never_a_real_key():
    for name in ["claude-code", "claude-desktop", "cursor", "vscode", "windsurf", "stdio"]:
        code, out, _, _ = run(["mcp", "config", name])
        assert code == 0 and "falcore" in out.lower() and KEY not in out
    assert (
        "claude mcp add --transport http falcore https://api.falcorelabs.com/mcp"
        in run(["mcp", "config", "claude-code"])[1]
    )
    assert json.loads(run(["mcp", "config", "cursor"])[1])["mcpServers"]["falcore"]["url"].endswith("/mcp")


def test_login_saves_the_key_with_mode_600_and_refuses_a_non_key(tmp_path, monkeypatch):
    monkeypatch.setenv("FALCORE_CONFIG", str(tmp_path / "c" / "config.json"))
    code, out, err, _ = run(["login"], secret=lambda _p: "nope")
    assert code == 2 and "does not look like" in err
    code, out, _, _ = run(["login"], secret=lambda _p: "fal_test_abcdefghijklmnop")
    path = tmp_path / "c" / "config.json"
    assert (
        code == 0
        and json.loads(path.read_text()) == {"api_key": "fal_test_abcdefghijklmnop"}
        and (os.name == "nt" or oct(path.stat().st_mode)[-3:] == "600")
    )
    assert "abcdefghijklmnop" not in out and "fal_test_****" in out
    assert cli.saved_key() == "fal_test_abcdefghijklmnop"


def test_usage_human_and_json():
    body = {
        "success": True,
        "request_id": "r",
        "data": {
            "key": {"prefix": "fal_live_Ab", "mode": "live"},
            "plumes": {"remaining": 0, "used": 9, "exhausted": True},
            "requests": 4,
            "limits": {},
        },
    }
    code, out, _, _ = run(["usage"], lambda r: jr(body))
    assert code == 0 and "0 plumes left" in out and "run out" in out
    assert json.loads(run(["--json", "usage"], lambda r: jr(body))[1])["plumes"]["used"] == 9


def test_sound_generates_and_saves(tmp_path):
    def handler(r):
        if r.url.path == "/v1/wave":
            return jr(fixture("wave.generate.200.json"))
        if r.url.path == "/v1/download":
            return jr({"success": True, "request_id": "r", "data": {"url": "https://api.test/v1/files/t"}})
        return httpx.Response(200, content=b"RIFFxxxx")

    target = tmp_path / "rain.wav"
    code, out, _, rec = run(["sound", "rain", "-o", str(target), "-d", "3"], handler)
    assert code == 0 and target.read_bytes() == b"RIFFxxxx" and str(target) in out
    assert json.loads(rec.requests[0].content)["options"]["duration"] == 3


def test_an_api_error_is_a_message_and_exit_code_1():
    body = fixture("errors/gateway.402.quota-exceeded.json")
    code, _, err, _ = run(["sound", "x"], lambda r: jr(body, 402))
    assert code == 1 and "QUOTA_EXCEEDED" in err and "falcore usage" in err and KEY not in err


def test_chat_streams_the_reply():
    frames = "".join(
        f"event: {e}\ndata: {json.dumps({'event': e, 'request_id': 'r', 'data': d})}\n\n"
        for e, d in [
            ("started", {}),
            ("message", {"text": "Hello "}),
            ("message", {"text": "there"}),
            ("done", {"summary": {"reply": "Hello there", "status": "completed"}, "files": [], "usage": {"plumes": 0}}),
        ]
    )
    code, out, _, _ = run(
        ["chat", "hi"],
        lambda r: httpx.Response(200, content=frames.encode(), headers={"content-type": "text/event-stream"}),
    )
    assert code == 0 and "Hello there" in out


def test_score_asks_before_proceeding(tmp_path):
    from test_helpers import score_server

    video = tmp_path / "v.mp4"
    video.write_bytes(b"\x00\x00\x00\x18ftypmp42" + b"x" * 100)
    asked = []
    code, out, _, _ = run(
        ["score", str(video), "-o", str(tmp_path / "o")], score_server([]), ask=lambda p: (asked.append(p), "n")[1]
    )
    assert code == 0 and asked and "not approved" in out.lower() and not (tmp_path / "o").exists()
    code, out, _, _ = run(["score", str(video), "-o", str(tmp_path / "o"), "-y"], score_server([]))
    assert code == 0 and "2 layers saved" in out and len(list((tmp_path / "o").iterdir())) == 2


def test_the_env_key_wins_over_the_saved_one(monkeypatch, tmp_path):
    monkeypatch.setenv("FALCORE_CONFIG", str(tmp_path / "c.json"))
    (tmp_path / "c.json").write_text(json.dumps({"api_key": "fal_live_saved"}))
    seen = {}
    monkeypatch.setenv("FALCORE_API_KEY", "fal_live_fromenv")
    cli.run(["mcp", "config", "stdio"], out=io.StringIO())
    client, _ = make(lambda r: jr({"success": True, "request_id": "r", "data": {"plumes": {}, "key": {}}}))
    cli.run(
        ["usage"], make_client=lambda k, b: seen.setdefault("k", k) and client, out=io.StringIO(), err=io.StringIO()
    )
    assert seen["k"] == "fal_live_fromenv"
    monkeypatch.delenv("FALCORE_API_KEY")
    seen.clear()
    cli.run(
        ["usage"], make_client=lambda k, b: seen.setdefault("k", k) and client, out=io.StringIO(), err=io.StringIO()
    )
    assert (
        seen["k"] == "fal_live_saved"
        and os.environ.get("FALCORE_API_KEY") is None
        and Path(str(tmp_path / "c.json")).exists()
    )
