from __future__ import annotations

import json
from collections.abc import Callable
from pathlib import Path
from typing import Any

import httpx
import pytest

import falcore._base_client as base
from falcore import AsyncFalcore, Falcore

FIXTURES = Path(__file__).resolve().parents[1] / "docs" / "fixtures"
KEY = "fal_live_SECRETSECRETSECRET1234567890"

Handler = Callable[[httpx.Request], httpx.Response]


def fixture(name: str) -> Any:
    return json.loads((FIXTURES / name).read_text())


def fixture_text(name: str) -> str:
    return (FIXTURES / name).read_text()


def jr(body: Any, status: int = 200, headers: dict[str, str] | None = None) -> httpx.Response:
    return httpx.Response(status, json=body, headers={"x-request-id": "req_0123456789abcdef0123", **(headers or {})})


def sse(text: str, status: int = 200) -> httpx.Response:
    return httpx.Response(status, content=text.encode(), headers={"content-type": "text/event-stream"})


class Recorder:
    def __init__(self, handler: Handler) -> None:
        self.handler = handler
        self.requests: list[httpx.Request] = []

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        return self.handler(request)

    def json(self, i: int = -1) -> Any:
        return json.loads(self.requests[i].content)


@pytest.fixture
def sleeps(monkeypatch: pytest.MonkeyPatch) -> list[float]:
    """Retry waits are recorded, never slept."""
    waited: list[float] = []
    monkeypatch.setattr(base.time, "sleep", waited.append)

    async def fake(seconds: float) -> None:
        waited.append(seconds)

    monkeypatch.setattr(base.asyncio, "sleep", fake)
    return waited


def make(handler: Handler, **kw: Any) -> tuple[Falcore, Recorder]:
    rec = Recorder(handler)
    client = Falcore(
        api_key=KEY, base_url="https://api.test", http_client=httpx.Client(transport=httpx.MockTransport(rec)), **kw
    )
    return client, rec


def make_async(handler: Handler, **kw: Any) -> tuple[AsyncFalcore, Recorder]:
    rec = Recorder(handler)
    client = AsyncFalcore(
        api_key=KEY,
        base_url="https://api.test",
        http_client=httpx.AsyncClient(transport=httpx.MockTransport(rec)),
        **kw,
    )
    return client, rec
