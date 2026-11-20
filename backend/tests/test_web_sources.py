"""Focused unit tests for WebSearchSource and WebSourceValidationError.

Verifies:
- Public API exports, constructor shape, and immutability.
- Normalization of title, snippet, UTC retrieved_at, and URL.
- Stable citation IDs across scheme/host case, default port 443, and fragments.
- Distinction across origins, paths, and query parameter order.
- Sanitization canaries in repr, str, and exception diagnostics.
- Strict rejection of invalid provider, title, snippet, timestamp, and URL inputs.
- Pure data-boundary safety: fixtures use example.org / valid DNS names; no network calls.
"""

from __future__ import annotations

from dataclasses import FrozenInstanceError, is_dataclass
from datetime import date, datetime, timedelta, timezone, tzinfo
import hashlib
import traceback
from typing import Final

import pytest

import saraswati_api.web_sources as web_sources_mod
from saraswati_api.web_sources import (
    WEB_SOURCE_VALIDATION_ERROR_MESSAGE,
    WebSearchSource,
    WebSourceValidationError,
)


class DummyStr(str):
    """Subclass of str to verify exact type checks."""


class FaultyTz(tzinfo):
    """Timezone implementation that raises on utcoffset access."""

    def utcoffset(self, dt: datetime | None) -> timedelta | None:
        raise RuntimeError("faulty timezone callback failure")

    def dst(self, dt: datetime | None) -> timedelta | None:
        return timedelta(0)

    def tzname(self, dt: datetime | None) -> str | None:
        return "FAULTY"


_VALID_DT: Final[datetime] = datetime(2026, 11, 20, 12, 0, 0, tzinfo=timezone.utc)


# =============================================================================
# 1. API Shape, Interface, and Immutability
# =============================================================================


def test_public_api_exports_and_dataclass_shape() -> None:
    """Verify exact public exports, dataclass configuration, and constructor shape."""
    assert sorted(web_sources_mod.__all__) == sorted(
        ["WebSearchSource", "WebSourceValidationError"]
    )
    assert issubclass(WebSourceValidationError, ValueError)
    assert is_dataclass(WebSearchSource)

    record = WebSearchSource(
        provider="google",
        url="https://example.org/",
        title="Test Title",
        snippet="Test Snippet",
        retrieved_at=_VALID_DT,
    )
    assert record.provider == "google"
    assert record.url == "https://example.org/"
    assert record.title == "Test Title"
    assert record.snippet == "Test Snippet"
    assert record.retrieved_at == _VALID_DT
    assert record.citation_id.startswith("web:")

    # Verify constructor accepts positional arguments
    record_pos = WebSearchSource(
        "google",
        "https://example.org/",
        "Test Title",
        "Test Snippet",
        _VALID_DT,
    )
    assert record_pos == record

    # Verify missing arguments raise TypeError
    with pytest.raises(TypeError):
        WebSearchSource()  # type: ignore[call-arg]


def test_immutability_and_no_id_injection() -> None:
    """Verify citation_id cannot be injected at init or mutated on instance."""
    with pytest.raises(TypeError, match="unexpected keyword argument 'citation_id'"):
        WebSearchSource(
            provider="google",
            url="https://example.org/",
            title="Title",
            snippet="Snippet",
            retrieved_at=_VALID_DT,
            citation_id="web:injected_fake_hash",  # type: ignore[call-arg]
        )

    record = WebSearchSource(
        provider="google",
        url="https://example.org/",
        title="Title",
        snippet="Snippet",
        retrieved_at=_VALID_DT,
    )

    with pytest.raises(FrozenInstanceError):
        record.citation_id = "web:mutated"  # type: ignore[misc]

    with pytest.raises(FrozenInstanceError):
        record.url = "https://example.org/new"  # type: ignore[misc]

    with pytest.raises(FrozenInstanceError):
        del record.title  # type: ignore[misc]

    with pytest.raises((FrozenInstanceError, AttributeError, TypeError)):
        record.extra = "disallowed"  # type: ignore[attr-defined]


# =============================================================================
# 2. Normalization & Derived Fields
# =============================================================================


def test_valid_record_field_normalization() -> None:
    """Verify title/snippet whitespace collapsing and timezone conversion to UTC."""
    offset_tz = timezone(timedelta(hours=5, minutes=30))
    dt_with_offset = datetime(2026, 11, 20, 17, 30, 0, tzinfo=offset_tz)

    record = WebSearchSource(
        provider="brave",
        url="https://EXAMPLE.ORG:443/docs/guide?tag=search#intro",
        title="  Detailed   \t\n  Guide \r\n to   Saraswati  ",
        snippet="\n   Summary \t text with\r\n multiple \nspaces  ",
        retrieved_at=dt_with_offset,
    )

    assert record.provider == "brave"
    assert record.title == "Detailed Guide to Saraswati"
    assert record.snippet == "Summary text with multiple spaces"
    assert record.retrieved_at.tzinfo == timezone.utc
    assert record.retrieved_at == dt_with_offset
    assert record.retrieved_at.hour == 12
    assert record.retrieved_at.minute == 0
    assert record.url == "https://example.org/docs/guide?tag=search"

    expected_sha = hashlib.sha256(
        b"https://example.org/docs/guide?tag=search"
    ).hexdigest().lower()
    assert record.citation_id == f"web:{expected_sha}"


def test_empty_optional_snippet_permitted() -> None:
    """Verify empty or whitespace-only snippet normalizes to empty string."""
    record_empty = WebSearchSource(
        provider="bing",
        url="https://example.org/",
        title="Title",
        snippet="",
        retrieved_at=_VALID_DT,
    )
    assert record_empty.snippet == ""

    record_ws = WebSearchSource(
        provider="bing",
        url="https://example.org/",
        title="Title",
        snippet="   \t\r\n  ",
        retrieved_at=_VALID_DT,
    )
    assert record_ws.snippet == ""


# =============================================================================
# 3. Citation ID Stability, Equivalence & Query Order
# =============================================================================


def test_url_case_defaultport_fragment_equivalence() -> None:
    """Verify case, default :443, empty path, and fragments yield identical citation ID."""
    urls = [
        "https://example.org",
        "https://example.org/",
        "https://EXAMPLE.ORG/",
        "https://example.org:443",
        "https://example.org:443/",
        "https://example.org/#top",
        "https://EXAMPLE.ORG:443#frag",
    ]
    records = [
        WebSearchSource(
            provider="google",
            url=u,
            title="Title",
            snippet="Snippet",
            retrieved_at=_VALID_DT,
        )
        for u in urls
    ]
    for r in records:
        assert r.url == "https://example.org/"
        assert r.citation_id == records[0].citation_id


def test_citation_id_provider_independence() -> None:
    """Verify identical URL produces identical citation_id across providers."""
    providers = ["google", "bing", "brave", "duckduckgo", "custom-search"]
    records = [
        WebSearchSource(
            provider=p,
            url="https://example.org/article",
            title=f"Title from {p}",
            snippet=f"Snippet from {p}",
            retrieved_at=_VALID_DT,
        )
        for p in providers
    ]
    first_id = records[0].citation_id
    for r in records:
        assert r.citation_id == first_id


def test_origin_and_path_distinctions() -> None:
    """Verify distinct hosts, paths, and query values produce distinct citation IDs."""
    base = WebSearchSource("google", "https://example.org/a", "T", "S", _VALID_DT)
    diff_path = WebSearchSource("google", "https://example.org/b", "T", "S", _VALID_DT)
    diff_host = WebSearchSource("google", "https://another-domain.org/a", "T", "S", _VALID_DT)
    diff_query = WebSearchSource("google", "https://example.org/a?v=1", "T", "S", _VALID_DT)

    ids = {base.citation_id, diff_path.citation_id, diff_host.citation_id, diff_query.citation_id}
    assert len(ids) == 4


def test_query_order_preservation() -> None:
    """Verify query parameter order is preserved and order change changes citation ID."""
    r1 = WebSearchSource("google", "https://example.org/?b=2&a=1", "T", "S", _VALID_DT)
    r2 = WebSearchSource("google", "https://example.org/?a=1&b=2", "T", "S", _VALID_DT)

    assert r1.url == "https://example.org/?b=2&a=1"
    assert r2.url == "https://example.org/?a=1&b=2"
    assert r1.citation_id != r2.citation_id


def test_query_and_path_without_decoding() -> None:
    """Verify percent-encoded characters in path and query are preserved without decoding."""
    encoded_url = "https://example.org/search%20path?q=%2B&tag=%E6%97%A5%E6%9C%AC"
    record = WebSearchSource("google", encoded_url, "T", "S", _VALID_DT)

    assert record.url == encoded_url
    assert "%20" in record.url
    assert "%2B" in record.url
    assert "%E6%97%A5%E6%9C%AC" in record.url


# =============================================================================
# 4. Diagnostics, Canaries, and Cause Suppression
# =============================================================================


def test_repr_str_and_error_canaries() -> None:
    """Verify repr, str, and errors never echo raw inputs or sensitive canaries."""
    canary = "SECRET_CANARY_TOKEN_98765"
    record = WebSearchSource(
        provider="google",
        url=f"https://example.org/search?token={canary}",
        title=f"Secret Title {canary}",
        snippet=f"Secret Snippet {canary}",
        retrieved_at=_VALID_DT,
    )

    assert repr(record) == "WebSearchSource()"
    assert str(record) == "WebSearchSource()"
    assert canary not in repr(record)
    assert canary not in str(record)

    # Test WebSourceValidationError ignores arbitrary args and kwargs
    err = WebSourceValidationError(canary, "leak", field="bad_url")
    assert str(err) == WEB_SOURCE_VALIDATION_ERROR_MESSAGE
    assert repr(err) == f"WebSourceValidationError('{WEB_SOURCE_VALIDATION_ERROR_MESSAGE}')"
    assert err.args == (WEB_SOURCE_VALIDATION_ERROR_MESSAGE,)
    assert canary not in str(err)
    assert canary not in repr(err)

    formatted_trace = "".join(traceback.format_exception(err))
    assert canary not in formatted_trace


def test_error_traceback_cause_suppression() -> None:
    """Verify exceptions wrapped during construction suppress __cause__ and __context__."""
    with pytest.raises(WebSourceValidationError) as exc_info:
        WebSearchSource(
            provider="google",
            url="https://example.org/%zz_bad_percent",
            title="Title",
            snippet="Snippet",
            retrieved_at=_VALID_DT,
        )

    err = exc_info.value
    assert err.__cause__ is None
    assert err.__suppress_context__ is True
    assert str(err) == WEB_SOURCE_VALIDATION_ERROR_MESSAGE


# =============================================================================
# 5. Field Validation Negative Tests
# =============================================================================


@pytest.mark.parametrize(
    ("invalid_providers", "category"),
    [
        (
            [None, 123, False, DummyStr("google")],
            "type_and_subclass",
        ),
        (
            ["", " Google", "google ", "Google", "-google", "_google", "1google", "google.com", "a" * 49],
            "syntax_and_bounds",
        ),
    ],
)
def test_invalid_provider_cases(invalid_providers: list[object], category: str) -> None:
    """Reject invalid provider values (non-str, whitespace, uppercase, bad prefix/length)."""
    for invalid_provider in invalid_providers:
        with pytest.raises(WebSourceValidationError):
            WebSearchSource(
                provider=invalid_provider,  # type: ignore[arg-type]
                url="https://example.org/",
                title="Title",
                snippet="Snippet",
                retrieved_at=_VALID_DT,
            )


@pytest.mark.parametrize(
    ("invalid_titles", "category"),
    [
        (
            [None, 123, DummyStr("Title"), "", "   \t\r\n  ", "a" * 501],
            "types_empty_and_bounds",
        ),
        (
            ["Title \ud800 surrogate", "Title \x00 NUL", "Title \x08 BS", "Title \x1f US", "Title \x7f DEL"],
            "controls_surrogates_and_del",
        ),
    ],
)
def test_invalid_title_cases(invalid_titles: list[object], category: str) -> None:
    """Reject invalid title values (types, empty, controls, DEL, surrogates, bounds)."""
    for invalid_title in invalid_titles:
        with pytest.raises(WebSourceValidationError):
            WebSearchSource(
                provider="google",
                url="https://example.org/",
                title=invalid_title,  # type: ignore[arg-type]
                snippet="Snippet",
                retrieved_at=_VALID_DT,
            )


@pytest.mark.parametrize(
    ("invalid_snippets", "category"),
    [
        (
            [None, 123, DummyStr("Snippet"), "a" * 2001],
            "types_and_bounds",
        ),
        (
            ["Snippet \ud800 surrogate", "Snippet \x00 NUL", "Snippet \x0b VT", "Snippet \x7f DEL"],
            "controls_surrogates_and_del",
        ),
    ],
)
def test_invalid_snippet_cases(invalid_snippets: list[object], category: str) -> None:
    """Reject invalid snippet values (types, controls, DEL, surrogates, bounds)."""
    for invalid_snippet in invalid_snippets:
        with pytest.raises(WebSourceValidationError):
            WebSearchSource(
                provider="google",
                url="https://example.org/",
                title="Title",
                snippet=invalid_snippet,  # type: ignore[arg-type]
                retrieved_at=_VALID_DT,
            )


@pytest.mark.parametrize(
    ("invalid_retrieved_ats", "category"),
    [
        (
            [None, "2026-11-20T12:00:00Z", date(2026, 11, 20), datetime(2026, 11, 20, 12, 0, 0)],
            "types_and_naive",
        ),
        (
            [datetime(2026, 11, 20, 12, 0, 0, tzinfo=FaultyTz())],
            "raising_timezone_callback",
        ),
    ],
)
def test_invalid_retrieved_at_cases(invalid_retrieved_ats: list[object], category: str) -> None:
    """Reject invalid retrieved_at values (types, naive datetime, callback exceptions)."""
    for invalid_retrieved_at in invalid_retrieved_ats:
        with pytest.raises(WebSourceValidationError):
            WebSearchSource(
                provider="google",
                url="https://example.org/",
                title="Title",
                snippet="Snippet",
                retrieved_at=invalid_retrieved_at,  # type: ignore[arg-type]
            )


# =============================================================================
# 6. URL Validation Negative Tests
# =============================================================================


@pytest.mark.parametrize(
    ("invalid_urls", "category"),
    [
        (
            [None, 123, DummyStr("https://example.org/"), "", "https://example.org/" + ("a" * 2040)],
            "types_empty_and_length",
        ),
        (
            [
                "https://example.org/has space",
                "https://example.org/\tpath",
                "https://example.org/path\n",
                "https://example.org\\path",
                "https:\\\\example.org",
                "https://example.org/café",
                "https://example.org/\x7f",
            ],
            "whitespace_backslash_unicode_del",
        ),
    ],
)
def test_invalid_url_raw_syntax(invalid_urls: list[object], category: str) -> None:
    """Reject invalid raw URL syntax (types, length, spaces, backslash, non-ASCII, DEL)."""
    for invalid_url in invalid_urls:
        with pytest.raises(WebSourceValidationError):
            WebSearchSource(
                provider="google",
                url=invalid_url,  # type: ignore[arg-type]
                title="Title",
                snippet="Snippet",
                retrieved_at=_VALID_DT,
            )


@pytest.mark.parametrize(
    ("invalid_urls", "category"),
    [
        (
            ["https://example.org/%", "https://example.org/%2", "https://example.org/%zz", "https://example.org/%2g"],
            "malformed_triplets",
        ),
        (
            [
                "https://example.org/%00",
                "https://example.org/%09",
                "https://example.org/%0a",
                "https://example.org/%1f",
                "https://example.org/%7f",
                "https://example.org/%7F",
                "https://example.org/%5c",
                "https://example.org/%5C",
            ],
            "encoded_controls_del_backslash",
        ),
    ],
)
def test_invalid_url_percent_encoding(invalid_urls: list[str], category: str) -> None:
    """Reject invalid percent encodings (malformed triplets, controls, DEL, backslash)."""
    for invalid_url in invalid_urls:
        with pytest.raises(WebSourceValidationError):
            WebSearchSource(
                provider="google",
                url=invalid_url,
                title="Title",
                snippet="Snippet",
                retrieved_at=_VALID_DT,
            )


@pytest.mark.parametrize(
    ("invalid_urls", "category"),
    [
        (
            ["http://example.org", "ftp://example.org", "javascript:alert(1)", "https:example.org", "https:/example.org", "https:///example.org"],
            "schemes_and_slashes",
        ),
        (
            ["https://user@example.org", "https://user:pass@example.org", "https://user:pass@example.org:443"],
            "userinfo_rejection",
        ),
        (
            ["https://example.org:80", "https://example.org:8443", "https://example.org:0443", "https://example.org:", "https://example.org:443:443"],
            "non_443_ports",
        ),
    ],
)
def test_invalid_url_scheme_and_authority(invalid_urls: list[str], category: str) -> None:
    """Reject non-HTTPS schemes, userinfo, empty authorities, and non-443 ports."""
    for invalid_url in invalid_urls:
        with pytest.raises(WebSourceValidationError):
            WebSearchSource(
                provider="google",
                url=invalid_url,
                title="Title",
                snippet="Snippet",
                retrieved_at=_VALID_DT,
            )


@pytest.mark.parametrize(
    ("invalid_urls", "category"),
    [
        (
            ["https://[::1]", "https://[2001:db8::1]"],
            "ipv6_literals",
        ),
        (
            ["https://127.0.0.1", "https://192.168.1.1:443", "https://0.0.0.0", "https://0177.0.0.1", "https://0x7f.0.0.1", "https://2130706433"],
            "ipv4_and_legacy_numeric_ips",
        ),
    ],
)
def test_invalid_url_ip_forms(invalid_urls: list[str], category: str) -> None:
    """Reject numeric IPv4, legacy IP representations, and IPv6 literals."""
    for invalid_url in invalid_urls:
        with pytest.raises(WebSourceValidationError):
            WebSearchSource(
                provider="google",
                url=invalid_url,
                title="Title",
                snippet="Snippet",
                retrieved_at=_VALID_DT,
            )


@pytest.mark.parametrize(
    ("invalid_urls", "category"),
    [
        (
            ["https://localhost", "https://internal", "https://example.org.", "https://.example.org", "https://example..org"],
            "single_labels_and_dots",
        ),
        (
            [
                "https://bad_host.org",
                "https://-bad.org",
                "https://bad-.org",
                "https://" + ("a" * 64) + ".org",
                "https://" + ("a" * 60 + ".") * 4 + ("a" * 10) + ".org",
                "https://example.a",
                "https://sub.1org",
            ],
            "labels_underscores_and_bounds",
        ),
    ],
)
def test_invalid_url_hostname_syntax(invalid_urls: list[str], category: str) -> None:
    """Reject invalid DNS hostname syntax (single label, dots, underscores, bounds)."""
    for invalid_url in invalid_urls:
        with pytest.raises(WebSourceValidationError):
            WebSearchSource(
                provider="google",
                url=invalid_url,
                title="Title",
                snippet="Snippet",
                retrieved_at=_VALID_DT,
            )


@pytest.mark.parametrize(
    ("invalid_urls", "category"),
    [
        (
            ["https://service.localhost", "https://device.local", "https://corp.internal", "https://lookup.invalid"],
            "special_use_denylist",
        ),
        (
            ["https://hidden.onion", "https://domain.test", "https://site.example", "https://service.LOCAL", "https://site.Onion"],
            "tld_and_case_denylist",
        ),
    ],
)
def test_invalid_url_denylist_final_labels(invalid_urls: list[str], category: str) -> None:
    """Reject hostname final labels present in deterministic v1 denylist."""
    for invalid_url in invalid_urls:
        with pytest.raises(WebSourceValidationError):
            WebSearchSource(
                provider="google",
                url=invalid_url,
                title="Title",
                snippet="Snippet",
                retrieved_at=_VALID_DT,
            )


# =============================================================================
# 7. Permitted Forms & Security Contract Documentation
# =============================================================================


def test_punycode_and_special_path_query_allowed() -> None:
    """Verify ASCII punycode domains and @ characters in path/query are allowed."""
    punycode_url = "https://xn--nxasmq6b.org/users/test@domain.com?email=alice@domain.com"
    record = WebSearchSource("google", punycode_url, "Title", "Snippet", _VALID_DT)
    assert record.url == punycode_url
    assert record.citation_id.startswith("web:")


def test_security_notice_in_docstrings() -> None:
    """Verify module and class docstrings document pure lexical scope and non-guarantees."""
    module_doc = web_sources_mod.__doc__ or ""
    class_doc = WebSearchSource.__doc__ or ""

    assert "DNS" in module_doc
    assert "retrieval" in module_doc
    assert "safety" in module_doc
    assert "SSRF" in module_doc

    assert "DNS" in class_doc
    assert "SSRF" in class_doc


def test_explicit_empty_query_is_preserved() -> None:
    no_query = WebSearchSource("google", "https://example.org/", "T", "", _VALID_DT)
    empty_query = WebSearchSource("google", "HTTPS://EXAMPLE.ORG:443?#fragment", "T", "", _VALID_DT)
    assert empty_query.url == "https://example.org/?"
    assert empty_query.citation_id != no_query.citation_id


def test_timestamp_cannot_be_overridden_by_datetime_subclass() -> None:
    class ForeignTimestamp(datetime):
        def astimezone(self, tz: tzinfo | None = None) -> datetime:
            return datetime(2026, 11, 20)  # Naive despite accepting a timezone argument.

    value = ForeignTimestamp(2026, 11, 20, tzinfo=timezone.utc)
    with pytest.raises(WebSourceValidationError, match="^Invalid web source record$"):
        WebSearchSource("google", "https://example.org/", "T", "", value)


def test_timezone_callback_errors_are_constant_and_redacted() -> None:
    canary = "PRIVATE_WEB_SOURCE_TIMEZONE_CANARY"

    class FailingOffset(tzinfo):
        def utcoffset(self, dt: datetime | None) -> timedelta:
            raise RuntimeError(canary)

    value = datetime(2026, 11, 20, tzinfo=FailingOffset())
    with pytest.raises(WebSourceValidationError, match="^Invalid web source record$") as error:
        WebSearchSource("google", "https://example.org/", "T", "", value)
    assert canary not in "".join(traceback.format_exception(error.value))


def test_timestamp_normalization_uses_only_the_validated_offset() -> None:
    class VariableOffset(tzinfo):
        calls = 0

        def utcoffset(self, dt: datetime | None) -> timedelta | None:
            self.calls += 1
            return timedelta(hours=2) if self.calls == 1 else None

    offset = VariableOffset()
    value = datetime(2026, 11, 20, 14, tzinfo=offset)
    record = WebSearchSource("google", "https://example.org/", "T", "", value)
    assert offset.calls == 1
    assert record.retrieved_at == _VALID_DT
