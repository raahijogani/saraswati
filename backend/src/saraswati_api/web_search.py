"""Provider-neutral, offline-tested async web search boundary.

This module provides an immutable async search boundary that coordinates
injected web search provider adapters, validates query parameters and limits,
enforces timeouts, and normalizes untrusted search hits into WebSearchSource records.

URL and content validation is lexical only. This module does not perform network
requests, DNS lookups, redirect evaluation, content fetching, or SSRF protection.
Normalized source content and URLs are untrusted metadata.
"""

from __future__ import annotations

import asyncio
from dataclasses import dataclass
from datetime import datetime
import math
import re
from typing import Final, Protocol, runtime_checkable

from saraswati_api.web_sources import WebSearchSource

WEB_SEARCH_ERROR_MESSAGE: Final[str] = "Web search failed"
WEB_SEARCH_INPUT_ERROR_MESSAGE: Final[str] = "Invalid web search request"
WEB_SEARCH_RATE_LIMIT_ERROR_MESSAGE: Final[str] = "Web search rate limited"
WEB_SEARCH_TIMEOUT_ERROR_MESSAGE: Final[str] = "Web search timed out"
WEB_SEARCH_UNAVAILABLE_ERROR_MESSAGE: Final[str] = "Web search unavailable"

_PROVIDER_RE: Final[re.Pattern[str]] = re.compile(r"\A[a-z][a-z0-9_-]{0,47}\Z")

__all__ = [
    "WEB_SEARCH_ERROR_MESSAGE",
    "WEB_SEARCH_INPUT_ERROR_MESSAGE",
    "WEB_SEARCH_RATE_LIMIT_ERROR_MESSAGE",
    "WEB_SEARCH_TIMEOUT_ERROR_MESSAGE",
    "WEB_SEARCH_UNAVAILABLE_ERROR_MESSAGE",
    "WebSearchError",
    "WebSearchHit",
    "WebSearchInputError",
    "WebSearchProvider",
    "WebSearchRateLimitError",
    "WebSearchTimeoutError",
    "WebSearchUnavailableError",
    "search_web",
]


class WebSearchInputError(ValueError):
    """Raised when web search request parameters are invalid.

    Enforces a constant sanitized message to prevent leaking query parameters
    or internal validation diagnostics.
    """

    def __init__(self, *args: object, **kwargs: object) -> None:
        super().__init__(WEB_SEARCH_INPUT_ERROR_MESSAGE)

    def __str__(self) -> str:
        return WEB_SEARCH_INPUT_ERROR_MESSAGE

    def __repr__(self) -> str:
        return f"WebSearchInputError({WEB_SEARCH_INPUT_ERROR_MESSAGE!r})"


class WebSearchError(RuntimeError):
    """Base error for runtime web search failures.

    Enforces a constant sanitized message to prevent leaking internal
    diagnostics or provider information.
    """

    _MESSAGE: Final[str] = WEB_SEARCH_ERROR_MESSAGE

    def __init__(self, *args: object, **kwargs: object) -> None:
        super().__init__(self._MESSAGE)

    def __str__(self) -> str:
        return self._MESSAGE

    def __repr__(self) -> str:
        return f"{self.__class__.__name__}({self._MESSAGE!r})"


class WebSearchRateLimitError(WebSearchError):
    """Raised when the search provider rate limits the request."""

    _MESSAGE = WEB_SEARCH_RATE_LIMIT_ERROR_MESSAGE


class WebSearchTimeoutError(WebSearchError):
    """Raised when web search execution times out."""

    _MESSAGE = WEB_SEARCH_TIMEOUT_ERROR_MESSAGE


class WebSearchUnavailableError(WebSearchError):
    """Raised when web search provider is unavailable or returns malformed results."""

    _MESSAGE = WEB_SEARCH_UNAVAILABLE_ERROR_MESSAGE


@dataclass(frozen=True, slots=True, repr=False)
class WebSearchHit:
    """Carrier of untrusted search adapter result fields.

    Fields are unvalidated carriers until normalized into a WebSearchSource.
    No provider name is carried in the hit.
    """

    url: str
    title: str
    snippet: str
    retrieved_at: datetime

    def __repr__(self) -> str:
        return "WebSearchHit()"

    def __str__(self) -> str:
        return "WebSearchHit()"


@runtime_checkable
class WebSearchProvider(Protocol):
    """Protocol for trusted, cancellation-cooperative async adapters.

    Adapters must not block the event loop or suppress external cancellation.
    The deadline requests cancellation; it cannot preempt blocking adapter code.
    """

    async def search(
        self, *, query: str, limit: int
    ) -> tuple[WebSearchHit, ...]: ...


def _validate_request(
    *,
    provider_id: object,
    query: object,
    limit: object,
    timeout_seconds: object,
) -> tuple[str, str, int, float | int]:
    if type(provider_id) is not str or not _PROVIDER_RE.fullmatch(provider_id):
        raise WebSearchInputError()

    if type(query) is not str:
        raise WebSearchInputError()
    if len(query) < 1 or len(query) > 512:
        raise WebSearchInputError()
    try:
        query.encode("utf-8")
    except UnicodeEncodeError:
        raise WebSearchInputError() from None

    for ch in query:
        code = ord(ch)
        if (
            (code < 0x20 and code not in (0x09, 0x0A, 0x0D))
            or code == 0x7F
            or (0x80 <= code <= 0x9F)
        ):
            raise WebSearchInputError()

    norm_query = " ".join(query.split())
    if not norm_query:
        raise WebSearchInputError()

    if type(limit) is not int or limit < 1 or limit > 20:
        raise WebSearchInputError()

    if type(timeout_seconds) not in (int, float):
        raise WebSearchInputError()
    if type(timeout_seconds) is float and not math.isfinite(timeout_seconds):
        raise WebSearchInputError()
    if not (0.01 <= timeout_seconds <= 30):
        raise WebSearchInputError()

    return provider_id, norm_query, limit, timeout_seconds


async def search_web(
    provider: WebSearchProvider,
    *,
    provider_id: str,
    query: str,
    limit: int = 5,
    timeout_seconds: float = 5.0,
) -> tuple[WebSearchSource, ...]:
    """Execute a validated web search query via the injected provider.

    Parameters:
        provider: Injected WebSearchProvider adapter.
        provider_id: Search provider identifier matching [a-z][a-z0-9_-]{0,47}.
        query: Search query string (1..512 chars, valid UTF-8, no controls except tab/newline/cr).
        limit: Maximum results to retrieve (1..20, default 5).
        timeout_seconds: Timeout in seconds (0.01..30, default 5.0).

    Returns:
        A tuple of validated, deduplicated WebSearchSource records.
    """
    valid_provider_id, norm_query, valid_limit, valid_timeout = _validate_request(
        provider_id=provider_id,
        query=query,
        limit=limit,
        timeout_seconds=timeout_seconds,
    )

    timeout_scope: asyncio.Timeout | None = None
    try:
        async with asyncio.timeout(valid_timeout) as timeout_scope:
            raw_hits = await provider.search(query=norm_query, limit=valid_limit)
    except Exception as exc:
        if timeout_scope is not None and timeout_scope.expired():
            raise WebSearchTimeoutError() from None
        # Classify the actual exception type without reading adapter attributes.
        if issubclass(type(exc), WebSearchRateLimitError):
            raise WebSearchRateLimitError() from None
        if issubclass(type(exc), WebSearchTimeoutError):
            raise WebSearchTimeoutError() from None
        raise WebSearchUnavailableError() from None

    if timeout_scope is not None and timeout_scope.expired():
        raise WebSearchTimeoutError() from None

    if type(raw_hits) is not tuple:
        raise WebSearchUnavailableError() from None

    if len(raw_hits) > valid_limit:
        raise WebSearchUnavailableError() from None

    normalized_sources: list[WebSearchSource] = []
    for hit in raw_hits:
        if type(hit) is not WebSearchHit:
            raise WebSearchUnavailableError() from None
        try:
            source = WebSearchSource(
                provider=valid_provider_id,
                url=hit.url,
                title=hit.title,
                snippet=hit.snippet,
                retrieved_at=hit.retrieved_at,
            )
        except Exception:
            raise WebSearchUnavailableError() from None
        normalized_sources.append(source)

    seen_citations: set[str] = set()
    deduped_sources: list[WebSearchSource] = []
    for source in normalized_sources:
        if source.citation_id not in seen_citations:
            seen_citations.add(source.citation_id)
            deduped_sources.append(source)

    return tuple(deduped_sources)
