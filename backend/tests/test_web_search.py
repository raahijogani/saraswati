"""Focused unit tests for the provider-neutral async search boundary.

Verifies:
- Public API exports, shapes, and immutability.
- Request parameter validation and rejection before touching the provider.
- Exact provider call arguments, count, and normalized query.
- Preserved first-hit order, metadata, and citation_id deduplication.
- All-or-nothing rejection of malformed batches, hit types, oversize returns, and invalid URLs.
- Redaction of generic and typed adapter errors (no leak of sensitive diagnostics).
- Deadline timeouts cancelling the provider and running finally blocks.
- Cooperative providers catching cancellation still timing out.
- External cancellation propagating CancelledError.
- Offline pure data boundary (no network calls, sockets, or live providers).
"""

from __future__ import annotations

import asyncio
from dataclasses import FrozenInstanceError, is_dataclass
from datetime import datetime, timezone
import math
import sys
from typing import Final

import pytest

import saraswati_api.web_search as web_search_mod
from saraswati_api.web_search import (
    WEB_SEARCH_ERROR_MESSAGE,
    WEB_SEARCH_INPUT_ERROR_MESSAGE,
    WEB_SEARCH_RATE_LIMIT_ERROR_MESSAGE,
    WEB_SEARCH_TIMEOUT_ERROR_MESSAGE,
    WEB_SEARCH_UNAVAILABLE_ERROR_MESSAGE,
    WebSearchError,
    WebSearchHit,
    WebSearchInputError,
    WebSearchProvider,
    WebSearchRateLimitError,
    WebSearchTimeoutError,
    WebSearchUnavailableError,
    search_web,
)
from saraswati_api.web_sources import WebSearchSource


class DummyStr(str):
    """Subclass of str to verify exact type checks."""


class DummyInt(int):
    """Subclass of int to verify exact type checks."""


class DummyFloat(float):
    """Subclass of float to verify exact type checks."""


class DummyHit(WebSearchHit):
    """Subclass of WebSearchHit to verify exact type checks."""


class DummyTuple(tuple):
    """Subclass of tuple to verify exact type checks."""


class CustomRateLimitError(WebSearchRateLimitError):
    """Subclass of rate limit error with sensitive carrier fields."""

    def __init__(self, secret: str) -> None:
        super().__init__()
        self.secret = secret


class CustomTimeoutError(WebSearchTimeoutError):
    """Subclass of timeout error with sensitive carrier fields."""

    def __init__(self, secret: str) -> None:
        super().__init__()
        self.secret = secret


_VALID_DT: Final[datetime] = datetime(2026, 11, 20, 12, 0, 0, tzinfo=timezone.utc)


class FakeProvider:
    """Configurable async fake provider for unit tests."""

    def __init__(
        self,
        hits: tuple[object, ...] | object = (),
        *,
        error: BaseException | None = None,
        started_event: asyncio.Event | None = None,
        hang_event: asyncio.Event | None = None,
        finally_event: asyncio.Event | None = None,
        catch_cancel_return: tuple[WebSearchHit, ...] | None = None,
        catch_cancel_raise: Exception | None = None,
    ) -> None:
        self.hits = hits
        self.error = error
        self.started_event = started_event
        self.hang_event = hang_event
        self.finally_event = finally_event
        self.catch_cancel_return = catch_cancel_return
        self.catch_cancel_raise = catch_cancel_raise
        self.call_count = 0
        self.last_query: str | None = None
        self.last_limit: int | None = None

    async def search(
        self, *, query: str, limit: int
    ) -> tuple[WebSearchHit, ...]:
        self.call_count += 1
        self.last_query = query
        self.last_limit = limit

        if self.started_event is not None:
            self.started_event.set()

        try:
            if self.hang_event is not None:
                await self.hang_event.wait()

            if self.error is not None:
                raise self.error

            return self.hits  # type: ignore[return-value]
        except asyncio.CancelledError:
            if self.catch_cancel_return is not None:
                return self.catch_cancel_return
            if self.catch_cancel_raise is not None:
                raise self.catch_cancel_raise
            raise
        finally:
            if self.finally_event is not None:
                self.finally_event.set()


# =============================================================================
# 1. Public API Exports, Dataclass Shape, and Error Hierarchy
# =============================================================================


def test_public_api_exports_and_dataclass_shape() -> None:
    """Verify exact public exports, WebSearchHit shape, and immutability."""
    expected_exports = [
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
    assert sorted(web_search_mod.__all__) == sorted(expected_exports)

    hit = WebSearchHit(
        url="https://example.org",
        title="Title",
        snippet="Snippet",
        retrieved_at=_VALID_DT,
    )
    assert is_dataclass(hit)
    assert hasattr(hit, "__slots__")
    assert repr(hit) == "WebSearchHit()"
    assert str(hit) == "WebSearchHit()"
    assert not hasattr(hit, "provider")

    with pytest.raises(FrozenInstanceError):
        hit.title = "New Title"  # type: ignore[misc]

    # Carrier allows raw unvalidated inputs at construction
    unvalidated_hit = WebSearchHit(
        url="http://invalid-raw-url",
        title="",
        snippet="raw",
        retrieved_at=_VALID_DT,
    )
    assert unvalidated_hit.url == "http://invalid-raw-url"


def test_error_hierarchy_and_sanitization_canaries() -> None:
    """Verify error class hierarchy, constant messages, and parameter redaction."""
    assert issubclass(WebSearchInputError, ValueError)
    assert issubclass(WebSearchError, RuntimeError)
    assert issubclass(WebSearchRateLimitError, WebSearchError)
    assert issubclass(WebSearchTimeoutError, WebSearchError)
    assert issubclass(WebSearchUnavailableError, WebSearchError)

    cases = [
        (WebSearchInputError, WEB_SEARCH_INPUT_ERROR_MESSAGE),
        (WebSearchError, WEB_SEARCH_ERROR_MESSAGE),
        (WebSearchRateLimitError, WEB_SEARCH_RATE_LIMIT_ERROR_MESSAGE),
        (WebSearchTimeoutError, WEB_SEARCH_TIMEOUT_ERROR_MESSAGE),
        (WebSearchUnavailableError, WEB_SEARCH_UNAVAILABLE_ERROR_MESSAGE),
    ]

    for err_cls, expected_msg in cases:
        # Pass sensitive canaries that must be ignored
        err = err_cls("API_KEY=super_secret", "diagnostic_dump", sensitive=True)
        assert err.args == (expected_msg,)
        assert str(err) == expected_msg
        assert repr(err) == f"{err_cls.__name__}({expected_msg!r})"
        assert "super_secret" not in repr(err)
        assert "super_secret" not in str(err)


# =============================================================================
# 2. Valid Search, Arguments, Normalization, and Call Counts
# =============================================================================


def test_valid_search_normalized_query_exact_args_and_count() -> None:
    """Verify query whitespace normalization, exact keyword args, and single call."""
    hit = WebSearchHit(
        url="https://example.org/search?q=test",
        title="  Example  Result  ",
        snippet="  A snippet describing example.  ",
        retrieved_at=_VALID_DT,
    )
    provider = FakeProvider(hits=(hit,))

    raw_query = "   distributed   systems   \t\n  algorithms  "
    results = asyncio.run(
        search_web(
            provider,
            provider_id="brave",
            query=raw_query,
            limit=5,
            timeout_seconds=5.0,
        )
    )

    assert provider.call_count == 1
    assert provider.last_query == "distributed systems algorithms"
    assert provider.last_limit == 5

    assert len(results) == 1
    source = results[0]
    assert isinstance(source, WebSearchSource)
    assert source.provider == "brave"
    assert source.url == "https://example.org/search?q=test"
    assert source.title == "Example Result"
    assert source.snippet == "A snippet describing example."
    assert source.retrieved_at == _VALID_DT
    assert source.citation_id.startswith("web:")


def test_allowed_query_characters_and_bounds() -> None:
    """Verify accepted query lengths, UTF-8 unicode characters, and allowed controls."""
    provider = FakeProvider(hits=())

    # Allowed controls: HT (\t), LF (\n), CR (\r) collapsed to spaces
    asyncio.run(
        search_web(provider, provider_id="test", query="word1\tword2\nword3\rword4")
    )
    assert provider.last_query == "word1 word2 word3 word4"

    # Multilingual UTF-8
    unicode_query = "Machine Learning 机器学习 機械学習 🚀"
    asyncio.run(
        search_web(provider, provider_id="test", query=unicode_query)
    )
    assert provider.last_query == unicode_query

    # Exact boundary: 512 code points
    max_query = "a" * 512
    asyncio.run(search_web(provider, provider_id="test", query=max_query))
    assert provider.last_query == max_query


def test_no_hits_returns_empty_tuple() -> None:
    """Verify that an empty result from provider returns an empty tuple."""
    provider = FakeProvider(hits=())
    results = asyncio.run(search_web(provider, provider_id="test", query="empty"))
    assert results == ()
    assert type(results) is tuple


# =============================================================================
# 3. Deduplication, First-Hit Order, and Provenance
# =============================================================================


def test_order_and_first_dedup_and_provenance() -> None:
    """Verify duplicate citation_ids preserve first-hit order, metadata, and provider."""
    hit1 = WebSearchHit(
        url="https://example.org/docs/intro#section1",
        title="First Title",
        snippet="First Snippet",
        retrieved_at=_VALID_DT,
    )
    hit2 = WebSearchHit(
        url="https://EXAMPLE.ORG:443/docs/intro#section2",
        title="Second Duplicate Title",
        snippet="Second Duplicate Snippet",
        retrieved_at=_VALID_DT,
    )
    hit3 = WebSearchHit(
        url="https://example.org/docs/advanced",
        title="Third Distinct Title",
        snippet="Third Distinct Snippet",
        retrieved_at=_VALID_DT,
    )

    provider = FakeProvider(hits=(hit1, hit2, hit3))
    results = asyncio.run(
        search_web(provider, provider_id="my_engine", query="docs", limit=10)
    )

    assert len(results) == 2
    # First hit is preserved with its title/snippet
    assert results[0].url == "https://example.org/docs/intro"
    assert results[0].title == "First Title"
    assert results[0].snippet == "First Snippet"
    assert results[0].provider == "my_engine"

    # Distinct hit is preserved
    assert results[1].url == "https://example.org/docs/advanced"
    assert results[1].title == "Third Distinct Title"
    assert results[1].provider == "my_engine"


# =============================================================================
# 4. Request Validation Rejection Without Provider Call
# =============================================================================


@pytest.mark.parametrize(
    ("bad_provider_id", "case_desc"),
    [
        (None, "none"),
        (123, "int"),
        (DummyStr("engine"), "str_subclass"),
        ("", "empty"),
        ("Engine", "uppercase"),
        ("1engine", "starts_with_digit"),
        ("-engine", "starts_with_dash"),
        ("_engine", "starts_with_underscore"),
        ("engine@id", "illegal_char"),
        ("a" * 49, "too_long_49_chars"),
    ],
)
def test_invalid_provider_id_rejected_before_calling_provider(
    bad_provider_id: object, case_desc: str
) -> None:
    """Verify invalid provider_id raises WebSearchInputError without provider call."""
    provider = FakeProvider(hits=())
    with pytest.raises(WebSearchInputError) as exc_info:
        asyncio.run(
            search_web(provider, provider_id=bad_provider_id, query="valid query")  # type: ignore[arg-type]
        )
    assert str(exc_info.value) == WEB_SEARCH_INPUT_ERROR_MESSAGE
    assert provider.call_count == 0


@pytest.mark.parametrize(
    ("bad_query", "case_desc"),
    [
        (None, "none"),
        (123, "int"),
        (DummyStr("test"), "str_subclass"),
        ("", "empty"),
        ("   \t\r\n   ", "whitespace_only"),
        ("a" * 513, "too_long_513_chars"),
        ("surrogate_\ud800_end", "lone_surrogate_utf8"),
        ("control_\x00_test", "c0_null"),
        ("control_\x01_test", "c0_start_of_heading"),
        ("control_\x1f_test", "c0_unit_separator"),
        ("del_\x7f_test", "del_0x7f"),
        ("c1_\x80_test", "c1_0x80"),
        ("c1_\x85_test", "c1_0x85_nel"),
        ("c1_\x9f_test", "c1_0x9f_apc"),
    ],
)
def test_invalid_query_rejected_before_calling_provider(
    bad_query: object, case_desc: str
) -> None:
    """Verify invalid query raises WebSearchInputError without provider call."""
    provider = FakeProvider(hits=())
    with pytest.raises(WebSearchInputError) as exc_info:
        asyncio.run(
            search_web(provider, provider_id="test", query=bad_query)  # type: ignore[arg-type]
        )
    assert str(exc_info.value) == WEB_SEARCH_INPUT_ERROR_MESSAGE
    assert provider.call_count == 0


@pytest.mark.parametrize(
    ("bad_limit", "case_desc"),
    [
        (None, "none"),
        ("5", "str"),
        (True, "bool_true"),
        (False, "bool_false"),
        (5.0, "float"),
        (DummyInt(5), "int_subclass"),
        (0, "below_min_0"),
        (-1, "negative"),
        (21, "above_max_21"),
        (100, "large_limit"),
    ],
)
def test_invalid_limit_rejected_before_calling_provider(
    bad_limit: object, case_desc: str
) -> None:
    """Verify invalid limit raises WebSearchInputError without provider call."""
    provider = FakeProvider(hits=())
    with pytest.raises(WebSearchInputError) as exc_info:
        asyncio.run(
            search_web(
                provider, provider_id="test", query="valid", limit=bad_limit  # type: ignore[arg-type]
            )
        )
    assert str(exc_info.value) == WEB_SEARCH_INPUT_ERROR_MESSAGE
    assert provider.call_count == 0


@pytest.mark.parametrize(
    ("bad_timeout", "case_desc"),
    [
        (None, "none"),
        ("5.0", "str"),
        (True, "bool_true"),
        (False, "bool_false"),
        (DummyFloat(5.0), "float_subclass"),
        (DummyInt(5), "int_subclass"),
        (float("nan"), "nan"),
        (float("inf"), "pos_inf"),
        (float("-inf"), "neg_inf"),
        (0, "zero"),
        (0.009, "below_min_0_01"),
        (30.001, "above_max_30"),
        (10**1000, "giant_int"),
        (-(10**1000), "giant_negative_int"),
    ],
)
def test_invalid_timeout_rejected_before_calling_provider(
    bad_timeout: object, case_desc: str
) -> None:
    """Verify invalid timeout raises WebSearchInputError without provider call."""
    provider = FakeProvider(hits=())
    with pytest.raises(WebSearchInputError) as exc_info:
        asyncio.run(
            search_web(
                provider,
                provider_id="test",
                query="valid",
                timeout_seconds=bad_timeout,  # type: ignore[arg-type]
            )
        )
    assert str(exc_info.value) == WEB_SEARCH_INPUT_ERROR_MESSAGE
    assert provider.call_count == 0


# =============================================================================
# 5. Malformed Batch Return and All-Or-Nothing Rejection
# =============================================================================


def test_malformed_batch_type_and_oversize_rejected(monkeypatch: pytest.MonkeyPatch) -> None:
    """Verify malformed/oversized batches are rejected before normalization."""
    hit = WebSearchHit(
        url="https://example.org",
        title="Title",
        snippet="Snippet",
        retrieved_at=_VALID_DT,
    )

    # List instead of tuple
    provider = FakeProvider(hits=[hit])
    with pytest.raises(WebSearchUnavailableError) as exc_info:
        asyncio.run(search_web(provider, provider_id="test", query="test"))
    assert str(exc_info.value) == WEB_SEARCH_UNAVAILABLE_ERROR_MESSAGE
    assert exc_info.value.__cause__ is None

    # Subclass of tuple
    provider = FakeProvider(hits=DummyTuple([hit]))
    with pytest.raises(WebSearchUnavailableError):
        asyncio.run(search_web(provider, provider_id="test", query="test"))

    def unexpected_normalization(**kwargs: object) -> None:
        pytest.fail("A rejected batch reached source normalization")

    monkeypatch.setattr(web_search_mod, "WebSearchSource", unexpected_normalization)
    oversize = tuple(
        WebSearchHit(
            url=f"https://example.org/item/{i}",
            title="Title",
            snippet="Snippet",
            retrieved_at=_VALID_DT,
        )
        for i in range(6)
    )
    provider = FakeProvider(hits=oversize)
    with pytest.raises(WebSearchUnavailableError):
        asyncio.run(search_web(provider, provider_id="test", query="test", limit=5))


def test_malformed_hit_members_and_all_or_nothing_rejection() -> None:
    """Verify invalid hit members or URLs reject entire batch without partial return."""
    valid_hit = WebSearchHit(
        url="https://example.org/valid",
        title="Valid Title",
        snippet="Valid Snippet",
        retrieved_at=_VALID_DT,
    )
    dup_valid_hit = WebSearchHit(
        url="https://example.org/valid#frag",
        title="Duplicate Title",
        snippet="Duplicate Snippet",
        retrieved_at=_VALID_DT,
    )
    unsafe_url_hit = WebSearchHit(
        url="http://insecure.example.org",  # Scheme not https
        title="Insecure Title",
        snippet="Snippet",
        retrieved_at=_VALID_DT,
    )

    # Batch with valid hit, duplicate hit, and unsafe hit
    # Entire batch must be rejected; no partial return of valid_hit
    provider = FakeProvider(hits=(valid_hit, dup_valid_hit, unsafe_url_hit))
    with pytest.raises(WebSearchUnavailableError) as exc_info:
        asyncio.run(search_web(provider, provider_id="test", query="test"))
    assert str(exc_info.value) == WEB_SEARCH_UNAVAILABLE_ERROR_MESSAGE
    assert exc_info.value.__cause__ is None

    # Member is not WebSearchHit (e.g. dict or subclass)
    provider = FakeProvider(hits=(valid_hit, {"url": "https://example.org"}))
    with pytest.raises(WebSearchUnavailableError):
        asyncio.run(search_web(provider, provider_id="test", query="test"))

    subclass_hit = DummyHit(
        url="https://example.org",
        title="Title",
        snippet="Snippet",
        retrieved_at=_VALID_DT,
    )
    provider = FakeProvider(hits=(subclass_hit,))
    with pytest.raises(WebSearchUnavailableError):
        asyncio.run(search_web(provider, provider_id="test", query="test"))

    # Invalid title (empty normalization)
    bad_title_hit = WebSearchHit(
        url="https://example.org/ok",
        title="   ",
        snippet="Snippet",
        retrieved_at=_VALID_DT,
    )
    provider = FakeProvider(hits=(bad_title_hit,))
    with pytest.raises(WebSearchUnavailableError):
        asyncio.run(search_web(provider, provider_id="test", query="test"))

    # Naive timestamp
    naive_dt_hit = WebSearchHit(
        url="https://example.org/ok",
        title="Title",
        snippet="Snippet",
        retrieved_at=datetime(2026, 11, 20, 12, 0, 0),  # no tzinfo
    )
    provider = FakeProvider(hits=(naive_dt_hit,))
    with pytest.raises(WebSearchUnavailableError):
        asyncio.run(search_web(provider, provider_id="test", query="test"))


# =============================================================================
# 6. Redacted Generic and Typed Adapter Errors
# =============================================================================


def test_typed_adapter_errors_redacted_and_reemitted_fresh() -> None:
    """Verify provider rate limit and timeout errors are reemitted fresh without cause."""
    # Rate limit error
    provider = FakeProvider(error=CustomRateLimitError("SECRET_RATE_LIMIT_TOKEN"))
    with pytest.raises(WebSearchRateLimitError) as exc_info:
        asyncio.run(search_web(provider, provider_id="test", query="test"))
    assert type(exc_info.value) is WebSearchRateLimitError
    assert exc_info.value.args == (WEB_SEARCH_RATE_LIMIT_ERROR_MESSAGE,)
    assert exc_info.value.__cause__ is None
    assert not hasattr(exc_info.value, "secret")

    # Timeout error
    provider = FakeProvider(error=CustomTimeoutError("SECRET_TIMEOUT_INFO"))
    with pytest.raises(WebSearchTimeoutError) as exc_info:
        asyncio.run(search_web(provider, provider_id="test", query="test"))
    assert type(exc_info.value) is WebSearchTimeoutError
    assert exc_info.value.args == (WEB_SEARCH_TIMEOUT_ERROR_MESSAGE,)
    assert exc_info.value.__cause__ is None
    assert not hasattr(exc_info.value, "secret")


def test_generic_adapter_errors_mapped_to_unavailable_and_redacted() -> None:
    """Verify generic exceptions, adapter timeouts, and input errors map to unavailable."""
    for raw_err in [
        TimeoutError("low-level socket timeout"),
        RuntimeError("database connection failed"),
        ValueError("adapter internal format error"),
        WebSearchInputError("adapter input error"),
        WebSearchError("base error"),
    ]:
        provider = FakeProvider(error=raw_err)
        with pytest.raises(WebSearchUnavailableError) as exc_info:
            asyncio.run(search_web(provider, provider_id="test", query="test"))
        assert type(exc_info.value) is WebSearchUnavailableError
        assert exc_info.value.args == (WEB_SEARCH_UNAVAILABLE_ERROR_MESSAGE,)
        assert exc_info.value.__cause__ is None


def test_foreign_exception_class_metadata_is_not_accessed() -> None:
    class ForeignError(RuntimeError):
        @property
        def __class__(self) -> type:
            raise AssertionError("PRIVATE_WEB_ADAPTER_METADATA_CANARY")

    provider = FakeProvider(error=ForeignError())
    try:
        asyncio.run(search_web(provider, provider_id="test", query="test"))
    except Exception as exc:
        result = exc
    else:
        pytest.fail("The adapter error was not mapped")
    assert type(result) is WebSearchUnavailableError
    assert result.args == (WEB_SEARCH_UNAVAILABLE_ERROR_MESSAGE,)
    assert result.__suppress_context__


# =============================================================================
# 7. Async Timeout, Cancellation, and Cooperative Provider Scenarios
# =============================================================================


def test_own_timeout_cancels_and_runs_provider_finally() -> None:
    """Verify deadline expiration cancels provider and executes provider cleanup."""
    started_event = asyncio.Event()
    hang_event = asyncio.Event()
    finally_event = asyncio.Event()

    provider = FakeProvider(
        started_event=started_event,
        hang_event=hang_event,
        finally_event=finally_event,
    )

    with pytest.raises(WebSearchTimeoutError) as exc_info:
        asyncio.run(
            search_web(
                provider,
                provider_id="test",
                query="test",
                timeout_seconds=0.02,
            )
        )
    assert exc_info.value.args == (WEB_SEARCH_TIMEOUT_ERROR_MESSAGE,)
    assert exc_info.value.__cause__ is None
    assert started_event.is_set()
    assert finally_event.is_set()


def test_cooperative_provider_swallowing_deadline_cancellation_still_times_out() -> None:
    """Verify provider that catches cancellation and returns hits still times out."""
    hang_event = asyncio.Event()
    valid_hit = WebSearchHit(
        url="https://example.org/cooperative",
        title="Title",
        snippet="Snippet",
        retrieved_at=_VALID_DT,
    )
    provider = FakeProvider(
        hang_event=hang_event,
        catch_cancel_return=(valid_hit,),
    )

    with pytest.raises(WebSearchTimeoutError) as exc_info:
        asyncio.run(
            search_web(
                provider,
                provider_id="test",
                query="test",
                timeout_seconds=0.02,
            )
        )
    assert type(exc_info.value) is WebSearchTimeoutError
    assert exc_info.value.args == (WEB_SEARCH_TIMEOUT_ERROR_MESSAGE,)
    assert exc_info.value.__cause__ is None


def test_cooperative_provider_raising_on_cancellation_still_times_out() -> None:
    """Verify provider that catches cancellation and raises error still times out."""
    hang_event = asyncio.Event()
    provider = FakeProvider(
        hang_event=hang_event,
        catch_cancel_raise=RuntimeError("cleanup failed"),
    )

    with pytest.raises(WebSearchTimeoutError) as exc_info:
        asyncio.run(
            search_web(
                provider,
                provider_id="test",
                query="test",
                timeout_seconds=0.02,
            )
        )
    assert type(exc_info.value) is WebSearchTimeoutError
    assert exc_info.value.args == (WEB_SEARCH_TIMEOUT_ERROR_MESSAGE,)
    assert exc_info.value.__cause__ is None


def test_external_cancellation_propagates_cancelled_error() -> None:
    """Verify external task cancellation preserves asyncio.CancelledError."""
    started_event = asyncio.Event()
    hang_event = asyncio.Event()
    provider = FakeProvider(started_event=started_event, hang_event=hang_event)

    async def runner() -> None:
        task = asyncio.create_task(
            search_web(
                provider,
                provider_id="test",
                query="test",
                timeout_seconds=5.0,
            )
        )
        try:
            await asyncio.wait_for(started_event.wait(), timeout=1)
        finally:
            task.cancel()
            with pytest.raises(asyncio.CancelledError):
                await task

    asyncio.run(runner())


def test_docstring_lexical_only_and_untrusted_metadata() -> None:
    """Verify security notice regarding offline lexical checks in docstrings."""
    doc = web_search_mod.__doc__
    assert doc is not None
    assert "lexical only" in doc
    assert "SSRF" in doc
    assert "untrusted metadata" in doc
