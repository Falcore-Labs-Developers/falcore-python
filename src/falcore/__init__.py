"""Falcore: official Python client for the Falcore API.

from falcore import Catalyst
catalyst = Catalyst()                   # reads FALCORE_API_KEY
sound = catalyst.wave.generate("rain on a tin roof")
catalyst.download(sound)
"""

from ._base_client import RawResponse
from ._catalyst import (
    AsyncCatalyst,
    AsyncComposer,
    AsyncGeneration,
    AsyncWave,
    Catalyst,
    CatalystMCP,
    Composer,
    Generation,
    Wave,
)
from ._client import AsyncFalcore, Falcore
from ._constants import API_VERSION, DEFAULT_BASE_URL
from ._exceptions import (
    APIConnectionError,
    APIError,
    APIStatusError,
    APITimeoutError,
    AuthenticationError,
    ConflictError,
    FalcoreError,
    InternalServerError,
    InvalidRequestError,
    JobCancelledError,
    JobFailedError,
    JobTimeoutError,
    NotFoundError,
    PayloadTooLargeError,
    PermissionDeniedError,
    QuotaExceededError,
    RateLimitError,
    UpstreamError,
    WebhookVerificationError,
)
from ._jobs import AsyncJob, Job
from ._models import (
    AccountUsage,
    BrowserToken,
    Chunk,
    DownloadLink,
    Envelope,
    File,
    Frame,
    RegisteredTool,
    Timeline,
    ToolCall,
    ToolCapabilities,
    ToolRegistration,
    ToolResult,
    Track,
    UploadPlan,
)
from ._streaming import AsyncStream, SSEDecoder, Stream
from ._version import __version__
from .lib.editor import (
    EDITOR_CAPABILITIES,
    EditorClip,
    EditorContext,
    MarkedArea,
    Timebase,
    VideoClip,
    facade_tools,
)
from .lib.sound_design import ScoreResult
from .lib.tool_runner import AsyncClientToolRunner, ClientToolRunner
from .lib.tools import Param, Tool
from .resources.account import verify_webhook

__all__ = [
    "AsyncCatalyst",
    "AsyncComposer",
    "AsyncGeneration",
    "AsyncWave",
    "Catalyst",
    "CatalystMCP",
    "Composer",
    "Generation",
    "Wave",
    "APIConnectionError",
    "APIError",
    "APIStatusError",
    "APITimeoutError",
    "API_VERSION",
    "AccountUsage",
    "AsyncClientToolRunner",
    "AsyncFalcore",
    "AsyncJob",
    "AsyncStream",
    "AuthenticationError",
    "BrowserToken",
    "Chunk",
    "ClientToolRunner",
    "ConflictError",
    "DEFAULT_BASE_URL",
    "DownloadLink",
    "Envelope",
    "Falcore",
    "FalcoreError",
    "File",
    "Frame",
    "Param",
    "RegisteredTool",
    "Tool",
    "ToolRegistration",
    "InternalServerError",
    "InvalidRequestError",
    "Job",
    "JobCancelledError",
    "JobFailedError",
    "JobTimeoutError",
    "NotFoundError",
    "PayloadTooLargeError",
    "PermissionDeniedError",
    "QuotaExceededError",
    "RateLimitError",
    "RawResponse",
    "SSEDecoder",
    "EDITOR_CAPABILITIES",
    "EditorClip",
    "EditorContext",
    "MarkedArea",
    "Timebase",
    "ToolCapabilities",
    "ToolResult",
    "VideoClip",
    "facade_tools",
    "ScoreResult",
    "Stream",
    "Timeline",
    "ToolCall",
    "Track",
    "UploadPlan",
    "UpstreamError",
    "WebhookVerificationError",
    "__version__",
    "verify_webhook",
]
