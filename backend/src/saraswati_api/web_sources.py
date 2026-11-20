"""Normalized web search result record data boundary.

This module provides immutable data records for normalized web search results.

URL validation is lexical only. It does not check DNS or redirect targets,
prove retrieval or authenticity, evaluate content safety, or provide SSRF
protection. Fetchers must enforce separate network safeguards.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timezone
import hashlib
import re
from string import hexdigits
from typing import Final
from urllib.parse import urlsplit

WEB_SOURCE_VALIDATION_ERROR_MESSAGE: Final[str] = "Invalid web source record"

_PROVIDER_RE: Final[re.Pattern[str]] = re.compile(r"\A[a-z][a-z0-9_-]{0,47}\Z")
_LABEL_RE: Final[re.Pattern[str]] = re.compile(
    r"\A[a-zA-Z0-9](?:[a-zA-Z0-9-]{0,61}[a-zA-Z0-9])?\Z"
)
_DENYLIST_FINAL_LABELS: Final[frozenset[str]] = frozenset(
    {"localhost", "local", "internal", "invalid", "onion", "test", "example"}
)

__all__ = ["WebSearchSource", "WebSourceValidationError"]


class WebSourceValidationError(ValueError):
    """Raised when web source record validation or normalization fails.

    This exception enforces a constant, sanitized message to prevent leaking
    sensitive URLs, parameters, raw snippets, or internal failure diagnostics.
    """

    def __init__(self, *args: object, **kwargs: object) -> None:
        super().__init__(WEB_SOURCE_VALIDATION_ERROR_MESSAGE)

    def __str__(self) -> str:
        return WEB_SOURCE_VALIDATION_ERROR_MESSAGE

    def __repr__(self) -> str:
        return f"WebSourceValidationError({WEB_SOURCE_VALIDATION_ERROR_MESSAGE!r})"


def _validate_provider(provider: object) -> str:
    if type(provider) is not str:
        raise WebSourceValidationError()
    if not _PROVIDER_RE.fullmatch(provider):
        raise WebSourceValidationError()
    return provider


def _validate_text(
    val: object,
    min_len: int,
    max_len: int,
    allow_empty_norm: bool,
) -> str:
    if type(val) is not str:
        raise WebSourceValidationError()
    raw_len = len(val)
    if raw_len < min_len or raw_len > max_len:
        raise WebSourceValidationError()

    val.encode("utf-8")

    for c in val:
        code = ord(c)
        if (code < 0x20 and code not in (0x09, 0x0A, 0x0D)) or code == 0x7F:
            raise WebSourceValidationError()

    norm = " ".join(val.split())
    if not norm and not allow_empty_norm:
        raise WebSourceValidationError()
    return norm


def _validate_retrieved_at(val: object) -> datetime:
    if type(val) is not datetime:
        raise WebSourceValidationError()
    offset = val.utcoffset()
    if offset is None:
        raise WebSourceValidationError()
    # Convert using the validated offset, without a second timezone callback.
    return (val.replace(tzinfo=None) - offset).replace(tzinfo=timezone.utc, fold=0)


def _validate_and_normalize_url(url: object) -> tuple[str, str]:
    if type(url) is not str:
        raise WebSourceValidationError()

    url_len = len(url)
    if url_len < 1 or url_len > 2048:
        raise WebSourceValidationError()

    # Raw exact str 1..2048 visible ASCII (0x21..0x7e), no backslash
    for ch in url:
        code = ord(ch)
        if code < 0x21 or code > 0x7E or ch == "\\":
            raise WebSourceValidationError()

    # Valid percent triplets only, reject percent-encoded ASCII control bytes (including DEL) and backslash
    # Check these BEFORE urllib.parse.urlsplit
    i = 0
    while i < url_len:
        if url[i] == "%":
            if i + 2 >= url_len:
                raise WebSourceValidationError()
            digits = url[i + 1 : i + 3]
            if any(digit not in hexdigits for digit in digits):
                raise WebSourceValidationError()
            byte_val = int(digits, 16)
            if byte_val < 0x20 or byte_val == 0x7F or byte_val == 0x5C:
                raise WebSourceValidationError()
            i += 3
        else:
            i += 1

    parsed = urlsplit(url)

    if parsed.scheme.lower() != "https":
        raise WebSourceValidationError()

    raw_authority = parsed.netloc
    if not raw_authority:
        raise WebSourceValidationError()

    if "@" in raw_authority:
        raise WebSourceValidationError()

    if "[" in raw_authority or "]" in raw_authority:
        raise WebSourceValidationError()

    if ":" in raw_authority:
        if raw_authority.count(":") != 1:
            raise WebSourceValidationError()
        raw_host, port_str = raw_authority.split(":", 1)
        if port_str != "443":
            raise WebSourceValidationError()
    else:
        raw_host = raw_authority

    if not raw_host:
        raise WebSourceValidationError()

    if len(raw_host) > 253:
        raise WebSourceValidationError()

    if raw_host.startswith(".") or raw_host.endswith(".") or ".." in raw_host:
        raise WebSourceValidationError()

    labels = raw_host.split(".")
    if len(labels) < 2:
        raise WebSourceValidationError()

    for label in labels:
        if len(label) < 1 or len(label) > 63:
            raise WebSourceValidationError()
        if not _LABEL_RE.fullmatch(label):
            raise WebSourceValidationError()

    final_label = labels[-1]
    if len(final_label) < 2:
        raise WebSourceValidationError()
    first_final = final_label[0]
    if not (first_final.isascii() and first_final.isalpha()):
        raise WebSourceValidationError()

    if final_label.lower() in _DENYLIST_FINAL_LABELS:
        raise WebSourceValidationError()

    norm_host = raw_host.lower()
    raw_path = parsed.path
    norm_path = raw_path if raw_path else "/"
    norm_url = f"https://{norm_host}{norm_path}"
    if "?" in url.partition("#")[0]:
        norm_url += f"?{parsed.query}"

    citation_id = f"web:{hashlib.sha256(norm_url.encode('ascii')).hexdigest()}"
    return norm_url, citation_id


@dataclass(frozen=True, slots=True, repr=False)
class WebSearchSource:
    """Immutable normalized web search result record.

    Represents untrusted metadata attributed to a search provider. Text and
    URL syntax are normalized at construction; neither identity nor retrieval
    is verified.

    Note: This is a pure data record and does NOT perform network fetching,
    DNS lookups, SSRF mitigation, or content evaluation.
    """

    provider: str
    url: str
    title: str
    snippet: str
    retrieved_at: datetime
    citation_id: str = field(init=False)

    def __post_init__(self) -> None:
        try:
            norm_provider = _validate_provider(self.provider)
            norm_url, citation_id = _validate_and_normalize_url(self.url)
            norm_title = _validate_text(
                self.title, min_len=1, max_len=500, allow_empty_norm=False
            )
            norm_snippet = _validate_text(
                self.snippet, min_len=0, max_len=2000, allow_empty_norm=True
            )
            norm_retrieved_at = _validate_retrieved_at(self.retrieved_at)

            object.__setattr__(self, "provider", norm_provider)
            object.__setattr__(self, "url", norm_url)
            object.__setattr__(self, "title", norm_title)
            object.__setattr__(self, "snippet", norm_snippet)
            object.__setattr__(self, "retrieved_at", norm_retrieved_at)
            object.__setattr__(self, "citation_id", citation_id)
        except Exception:
            raise WebSourceValidationError() from None

    def __repr__(self) -> str:
        return "WebSearchSource()"

    def __str__(self) -> str:
        return "WebSearchSource()"
