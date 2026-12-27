from __future__ import annotations

from collections.abc import Mapping
from typing import Any

import httpx

from . import _constants as C
from ._base_client import AsyncAPIClient, SyncAPIClient
from .resources import account, files, generate


class Falcore(SyncAPIClient):
    """The synchronous client. `api_key` defaults to `$FALCORE_API_KEY`; `base_url` to `https://api.falcorelabs.com`.

    client = Falcore()
    result = client.wave.generate("my-session", "rain on a tin roof")
    client.files.download("my-session", result.files[0].file_id, "rain.wav")
    """

    chat: generate.Chat
    wave: generate.Wave
    composer: generate.Composer
    assets: generate.Assets
    uploads: files.Uploads
    files: files.Files
    requests: account.Requests
    sessions: account.Sessions
    tools: account.Tools
    usage: account.Usage
    tokens: account.Tokens
    webhooks: account.Webhooks

    def __init__(
        self,
        *,
        api_key: str | None = None,
        base_url: str | None = None,
        timeout: float | httpx.Timeout | None = None,
        max_retries: int = C.DEFAULT_MAX_RETRIES,
        default_headers: Mapping[str, str] | None = None,
        http_client: httpx.Client | None = None,
    ) -> None:
        super().__init__(
            api_key=api_key,
            base_url=base_url,
            timeout=timeout,
            max_retries=max_retries,
            default_headers=default_headers,
            http_client=http_client,
        )
        self._mount()

    def _mount(self) -> None:
        from .lib.realtime import Realtime
        from .lib.sound_design import SoundDesign

        self.chat = generate.Chat(self)
        self.wave = generate.Wave(self)
        self.composer = generate.Composer(self)
        self.assets = generate.Assets(self)
        self.uploads = files.Uploads(self)
        self.files = files.Files(self)
        self.requests = account.Requests(self)
        self.sessions = account.Sessions(self)
        self.tools = account.Tools(self)
        self.usage = account.Usage(self)
        self.tokens = account.Tokens(self)
        self.webhooks = account.Webhooks(self)
        self.realtime = Realtime(self)
        self.sound_design = SoundDesign(self)

    def copy(self, **overrides: Any) -> Any:
        """A client with some settings changed (same connection pool)."""
        return type(self)(
            api_key=overrides.get("api_key", self._api_key),
            base_url=overrides.get("base_url", self.base_url),
            timeout=overrides.get("timeout", self.timeout),
            max_retries=overrides.get("max_retries", self.max_retries),
            default_headers={**self._default_headers, **overrides.get("default_headers", {})},
            http_client=self._client,
        )

    @property
    def with_raw_response(self) -> Falcore:
        """The same client, but every method returns a `RawResponse` (headers, status, `.parse()`)."""
        clone = self.copy()
        clone._raw = True
        clone._origin = self
        return clone


class AsyncFalcore(AsyncAPIClient):
    """The asyncio client; same surface, every call is awaited."""

    chat: generate.AsyncChat
    wave: generate.AsyncWave
    composer: generate.AsyncComposer
    assets: generate.AsyncAssets
    uploads: files.AsyncUploads
    files: files.AsyncFiles
    requests: account.AsyncRequests
    sessions: account.AsyncSessions
    tools: account.AsyncTools
    usage: account.AsyncUsage
    tokens: account.AsyncTokens
    webhooks: account.AsyncWebhooks

    def __init__(
        self,
        *,
        api_key: str | None = None,
        base_url: str | None = None,
        timeout: float | httpx.Timeout | None = None,
        max_retries: int = C.DEFAULT_MAX_RETRIES,
        default_headers: Mapping[str, str] | None = None,
        http_client: httpx.AsyncClient | None = None,
    ) -> None:
        super().__init__(
            api_key=api_key,
            base_url=base_url,
            timeout=timeout,
            max_retries=max_retries,
            default_headers=default_headers,
            http_client=http_client,
        )
        self._mount()

    def _mount(self) -> None:
        from .lib.realtime import AsyncRealtime
        from .lib.sound_design import AsyncSoundDesign

        self.chat = generate.AsyncChat(self)
        self.wave = generate.AsyncWave(self)
        self.composer = generate.AsyncComposer(self)
        self.assets = generate.AsyncAssets(self)
        self.uploads = files.AsyncUploads(self)
        self.files = files.AsyncFiles(self)
        self.requests = account.AsyncRequests(self)
        self.sessions = account.AsyncSessions(self)
        self.tools = account.AsyncTools(self)
        self.usage = account.AsyncUsage(self)
        self.tokens = account.AsyncTokens(self)
        self.webhooks = account.AsyncWebhooks(self)
        self.realtime = AsyncRealtime(self)
        self.sound_design = AsyncSoundDesign(self)

    def copy(self, **overrides: Any) -> Any:
        return type(self)(
            api_key=overrides.get("api_key", self._api_key),
            base_url=overrides.get("base_url", self.base_url),
            timeout=overrides.get("timeout", self.timeout),
            max_retries=overrides.get("max_retries", self.max_retries),
            default_headers={**self._default_headers, **overrides.get("default_headers", {})},
            http_client=self._client,
        )

    @property
    def with_raw_response(self) -> AsyncFalcore:
        clone = self.copy()
        clone._raw = True
        clone._origin = self
        return clone
