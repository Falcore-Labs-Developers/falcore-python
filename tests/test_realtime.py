from __future__ import annotations

import asyncio
import json
import threading

import pytest

import falcore
from conftest import KEY, jr

websockets = pytest.importorskip("websockets")


class Server:
    """A tiny WebSocket server that speaks the frame protocol: connected, then answers chat / ping / resume."""

    def __init__(self):
        self.received: list[dict] = []
        self.paths: list[str] = []
        self.loop = asyncio.new_event_loop()
        self.ready = threading.Event()
        self.thread = threading.Thread(target=self._run, daemon=True)

    async def handler(self, ws):
        self.paths.append(ws.request.path)
        await ws.send(json.dumps({"event": "connected", "data": {"heartbeat_seconds": 20}}))
        seq = 0
        async for raw in ws:
            msg = json.loads(raw)
            self.received.append(msg)
            if msg["type"] == "ping":
                await ws.send(json.dumps({"event": "pong", "id": msg["id"], "data": {}}))
            elif msg["type"] == "chat":
                for name in ("accepted", "message", "done"):
                    seq += 1
                    await ws.send(
                        json.dumps(
                            {
                                "event": name,
                                "id": msg["id"],
                                "seq": seq,
                                "request_id": "req_ws",
                                "data": {"text": "hi"} if name == "message" else {},
                            }
                        )
                    )
            elif msg["type"] == "resume":
                await ws.send(
                    json.dumps(
                        {"event": "done", "id": msg["id"], "seq": 3, "request_id": msg["request_id"], "data": {}}
                    )
                )

    def _run(self):
        asyncio.set_event_loop(self.loop)

        async def main():
            async with websockets.serve(self.handler, "127.0.0.1", 0) as server:
                self.port = server.sockets[0].getsockname()[1]
                self.stop = self.loop.create_future()
                self.ready.set()
                await self.stop

        self.loop.run_until_complete(main())
        self.loop.close()

    def __enter__(self):
        self.thread.start()
        self.ready.wait(5)
        return self

    def __exit__(self, *a):
        self.loop.call_soon_threadsafe(self.stop.set_result, None)
        self.thread.join(10)


def client_for(server):
    import httpx

    def handler(r):
        assert r.url.path == "/v1/ws/ticket" and r.method == "POST"
        return jr({"success": True, "request_id": "req_t", "data": {"ticket": "tkt123", "expires_in": 60}})

    return falcore.Falcore(
        api_key=KEY,
        base_url=f"http://127.0.0.1:{server.port}",
        http_client=httpx.Client(transport=httpx.MockTransport(handler)),
    )


def test_sync_connection_chat_ping_resume_and_the_key_is_not_in_the_url():
    with Server() as server:
        client = client_for(server)
        with client.realtime.connect("sess-1") as conn:
            assert conn.recv(5).event == "connected"
            pid = conn.ping()
            pong = conn.recv(5)
            assert pong.event == "pong" and pong.id == pid
            mid = conn.send_chat("hello", client_id="c1")
            got = [conn.recv(5) for _ in range(3)]
            assert (
                [f.event for f in got] == ["accepted", "message", "done"]
                and all(f.id == mid for f in got)
                and conn.last_seq == 3
            )
            conn.resume("req_ws", after=1)
            assert conn.recv(5).event == "done"
    assert server.paths == ["/v1/ws/chat/sess-1?ticket=tkt123"] and KEY not in server.paths[0]
    chat = next(m for m in server.received if m["type"] == "chat")
    assert chat["body"] == {"input": {"prompt": "hello"}, "client_id": "c1"}


async def test_async_connection():
    import httpx

    with Server() as server:

        def handler(r):
            return jr({"success": True, "request_id": "req_t", "data": {"ticket": "tkt9", "expires_in": 60}})

        client = falcore.AsyncFalcore(
            api_key=KEY,
            base_url=f"http://127.0.0.1:{server.port}",
            http_client=httpx.AsyncClient(transport=httpx.MockTransport(handler)),
        )
        async with await client.realtime.connect("sess-2") as conn:
            assert (await conn.recv(5)).event == "connected"
            await conn.send_chat("hi")
            events = [(await conn.recv(5)).event for _ in range(3)]
            assert events == ["accepted", "message", "done"]
            await conn.cancel("req_ws")
    assert server.paths == ["/v1/ws/chat/sess-2?ticket=tkt9"]
