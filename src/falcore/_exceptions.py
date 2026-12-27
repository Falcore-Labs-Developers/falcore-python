"""The error tree. Every error the API sends (gateway or Catalyst) is the same envelope and becomes one of these classes."""

from __future__ import annotations

from typing import Any

import httpx

__all__ = [
    "APIConnectionError",
    "APIError",
    "APIStatusError",
    "APITimeoutError",
    "AuthenticationError",
    "ConflictError",
    "FalcoreError",
    "InternalServerError",
    "InvalidRequestError",
    "JobCancelledError",
    "JobFailedError",
    "JobTimeoutError",
    "NotFoundError",
    "PayloadTooLargeError",
    "PermissionDeniedError",
    "QuotaExceededError",
    "RateLimitError",
    "UpstreamError",
    "WebhookVerificationError",
]


class FalcoreError(Exception):
    """Base class of everything this library raises."""


class APIError(FalcoreError):
    def __init__(self, message: str, *, request: httpx.Request | None = None) -> None:
        super().__init__(message)
        self.message = message
        self.request = request


class APIConnectionError(APIError):
    """The request never got an answer (network down, DNS, TLS, or a stream that ended before `done`)."""

    def __init__(self, message: str = "Connection error.", *, request: httpx.Request | None = None) -> None:
        super().__init__(message, request=request)


class APITimeoutError(APIConnectionError):
    def __init__(self, request: httpx.Request | None = None) -> None:
        super().__init__("Request timed out.", request=request)


class APIStatusError(APIError):
    """The API answered with an error. `code` is the stable machine-readable name; branch on it, never on `message`."""

    def __init__(
        self,
        message: str,
        *,
        status: int | None,
        code: str | None = None,
        retryable: bool = False,
        request_id: str | None = None,
        details: Any = None,
        response: httpx.Response | None = None,
        body: Any = None,
    ) -> None:
        super().__init__(message, request=response.request if response is not None else None)
        self.status = status
        self.status_code = status
        self.code = code
        self.retryable = retryable
        self.request_id = request_id
        self.details = details
        self.response = response
        self.body = body

    def __str__(self) -> str:
        bits = [str(self.status) if self.status else None, self.code, self.message]
        text = " ".join(b for b in bits if b)
        return f"{text} (request {self.request_id})" if self.request_id else text


class InvalidRequestError(APIStatusError):
    """400 or 422: the request is malformed. `details` lists the invalid fields."""


class AuthenticationError(APIStatusError):
    """401: missing, invalid, revoked or expired key (`UNAUTHORIZED`, `KEY_EXPIRED`)."""


class QuotaExceededError(APIStatusError):
    """402 `QUOTA_EXCEEDED`: the balance is used up. Never retried. `details.remaining` and `details.required` say how short."""


class PermissionDeniedError(APIStatusError):
    """403: the key lacks the scope (`details.required_scope`), the IP is not allowed, or the account is pending."""


class NotFoundError(APIStatusError):
    """404."""


class ConflictError(APIStatusError):
    """409: the idempotency key was used with a different request, or a duplicate is still in flight."""


class PayloadTooLargeError(APIStatusError):
    """413."""


class RateLimitError(APIStatusError):
    """429 (`RATE_LIMITED`, `CONCURRENCY_LIMIT`). `retry_after` is in seconds when the server said."""

    def __init__(self, message: str, *, retry_after: float | None = None, **kw: Any) -> None:
        super().__init__(message, **kw)
        self.retry_after = retry_after


class InternalServerError(APIStatusError):
    """5xx."""


class UpstreamError(InternalServerError):
    """`UPSTREAM_ERROR` / `UPSTREAM_UNAVAILABLE`: a service behind the API failed."""


class JobFailedError(APIStatusError):
    """An asynchronous request ended `failed`. Carries the request's own error (`code`, `details`)."""


class JobCancelledError(FalcoreError):
    def __init__(self, request_id: str) -> None:
        super().__init__(f"Request {request_id} was cancelled.")
        self.request_id = request_id


class WebhookVerificationError(FalcoreError):
    """A webhook signature is missing, malformed, too old or does not match."""


_BY_STATUS: dict[int, type[APIStatusError]] = {
    400: InvalidRequestError,
    401: AuthenticationError,
    402: QuotaExceededError,
    403: PermissionDeniedError,
    404: NotFoundError,
    409: ConflictError,
    413: PayloadTooLargeError,
    422: InvalidRequestError,
}
_BY_CODE: dict[str, type[APIStatusError]] = {
    "INVALID_REQUEST": InvalidRequestError,
    "UNAUTHORIZED": AuthenticationError,
    "KEY_EXPIRED": AuthenticationError,
    "QUOTA_EXCEEDED": QuotaExceededError,
    "FORBIDDEN": PermissionDeniedError,
    "ACCESS_DENIED": PermissionDeniedError,
    "ACCOUNT_PENDING": PermissionDeniedError,
    "NOT_FOUND": NotFoundError,
    "CONFLICT": ConflictError,
    "PAYLOAD_TOO_LARGE": PayloadTooLargeError,
    "RATE_LIMITED": RateLimitError,
    "CONCURRENCY_LIMIT": RateLimitError,
    "UPSTREAM_ERROR": UpstreamError,
    "UPSTREAM_UNAVAILABLE": UpstreamError,
}
_STATUS_FOR_CODE = {
    "QUOTA_EXCEEDED": 402,
    "RATE_LIMITED": 429,
    "CONCURRENCY_LIMIT": 429,
    "UNAUTHORIZED": 401,
    "KEY_EXPIRED": 401,
    "FORBIDDEN": 403,
    "NOT_FOUND": 404,
    "CONFLICT": 409,
    "INVALID_REQUEST": 422,
}


def parse_retry_after(headers: httpx.Headers | dict[str, str]) -> float | None:
    """`Retry-After` in seconds. Only the delta-seconds form is used (the API never sends a date)."""
    for name in ("retry-after-ms", "retry-after"):
        raw = headers.get(name)
        if raw is None:
            continue
        try:
            value = float(raw) / (1000.0 if name.endswith("-ms") else 1.0)
        except ValueError:
            continue
        if value >= 0:
            return value
    return None


def error_from_body(
    body: Any,
    *,
    status: int | None,
    response: httpx.Response | None = None,
    request_id: str | None = None,
    retry_after: float | None = None,
) -> APIStatusError:
    """Build the right error from a decoded body. Accepts the envelope (`{"error": {...}}`), a bare error body
    (a stream `error` frame) and the older `{"error": "text", "message": "text"}` shape."""
    code: str | None = None
    message = ""
    retryable: bool | None = None
    details: Any = None
    if isinstance(body, dict):
        request_id = body.get("request_id") or request_id
        err = body.get("error", body) if isinstance(body.get("error", body), dict) else None
        if err is not None:
            code = err.get("code")
            message = str(err.get("message") or "")
            retryable = err.get("retryable")
            details = err.get("details")
        else:
            code = body.get("error") if isinstance(body.get("error"), str) else None
            message = str(body.get("message") or "")
    if status is None and code:
        status = _STATUS_FOR_CODE.get(code)
    cls = (
        _BY_CODE.get(code or "")
        or (_BY_STATUS.get(status or 0))
        or (RateLimitError if status == 429 else InternalServerError if (status or 0) >= 500 else APIStatusError)
    )
    if not message:
        message = f"HTTP {status}" if status else "Request failed."
    if retryable is None:
        retryable = (status or 0) >= 500 or status in (408, 429)
    kw: dict[str, Any] = dict(
        status=status,
        code=code,
        retryable=bool(retryable),
        request_id=request_id,
        details=details,
        response=response,
        body=body,
    )
    if cls is RateLimitError:
        return RateLimitError(message, retry_after=retry_after, **kw)
    return cls(message, **kw)


class JobTimeoutError(FalcoreError):
    """`Job.wait(timeout)` ran out of time. The request keeps running; wait again or cancel it."""

    def __init__(self, request_id: str, timeout: float) -> None:
        super().__init__(f"Request {request_id} did not finish within {timeout:g} s.")
        self.request_id = request_id
