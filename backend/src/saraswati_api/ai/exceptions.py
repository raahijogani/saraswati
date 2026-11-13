"""Exceptions for the Saraswati AI chat completion adapter.

All exceptions sanitize details to avoid leaking authorization keys,
query parameters, private messages, or raw response bodies.
"""

from typing import Any


class ChatAdapterError(Exception):
    """Base exception for all chat adapter errors."""

    def __init__(self, message: str) -> None:
        super().__init__(message)
        self.message = message


class ConfigurationError(ChatAdapterError):
    """Raised when chat configuration is missing or invalid."""


class ValidationError(ChatAdapterError):
    """Raised when request parameters are invalid."""


class AuthenticationError(ChatAdapterError):
    """Raised on HTTP 401 or 403 authentication/authorization failures.

    Non-retryable.
    """

    def __init__(self, message: str, *, status_code: int = 401) -> None:
        super().__init__(message)
        self.status_code = status_code


class RateLimitError(ChatAdapterError):
    """Raised on HTTP 429 rate limit errors."""

    def __init__(
        self,
        message: str,
        *,
        status_code: int = 429,
        retry_after: float | None = None,
    ) -> None:
        super().__init__(message)
        self.status_code = status_code
        self.retry_after = retry_after


class ProviderUnavailableError(ChatAdapterError):
    """Raised on transient 502, 503, 504 server errors."""

    def __init__(
        self,
        message: str,
        *,
        status_code: int = 503,
        retry_after: float | None = None,
    ) -> None:
        super().__init__(message)
        self.status_code = status_code
        self.retry_after = retry_after


class TimeoutError(ChatAdapterError):
    """Raised when an HTTP or transport timeout occurs."""


class TransportError(ChatAdapterError):
    """Raised when network, connection, or protocol errors occur."""


class ResponseFormatError(ChatAdapterError):
    """Raised when provider response (JSON or SSE) is malformed or invalid."""
