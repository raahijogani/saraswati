"""Provider-neutral, bounded multi-source retrieval facade.

This module provides a pure, immutable retrieval facade that coordinates
injected child retrievers (document chunks and web evidence), validates request
parameters and bounds, scopes queries to owners, enforces per-source and
combined result/context/token limits, and deterministically merges and orders
citations while treating all retrieved content strictly as untrusted data.

Architectural and safety boundaries:
1. Pure boundary:
   Does not perform network requests, database operations, HTTP requests,
   or background tasks. Injected retrievers must be cancellation-cooperative.
2. Untrusted content:
   All retrieved text is marked untrusted (`untrusted=True`). It is never
   executed as instructions, evaluated, formatted into prompts, or inspected
   as trusted input.
3. Explicit scope isolation:
   Owner identifier and query scope are passed explicitly to each child
   retriever using `ChildRetrievalScope`.
4. Fixed redacted errors:
   All validation and child execution errors enforce constant, sanitized
   messages with `from None` to avoid leaking parameters, prompts, tokens,
   or internal diagnostics.
5. Injected protocols:
   Child retrievers are injected as callables or protocols conforming to
   `ChildRetriever`.
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable, Mapping, Sequence
from dataclasses import dataclass, field
from enum import StrEnum
import inspect
from typing import Final, Literal, Protocol, runtime_checkable

__all__ = [
    "ALLOWED_SOURCE_KINDS",
    "DEFAULT_SOURCE_KINDS",
    "SOURCE_RETRIEVAL_ERROR_MESSAGE",
    "SOURCE_RETRIEVAL_VALIDATION_ERROR_MESSAGE",
    "ChildRetrievalScope",
    "ChildRetriever",
    "RetrievalLimits",
    "SourceCitation",
    "SourceKind",
    "SourceRetrievalError",
    "SourceRetrievalFacade",
    "SourceRetrievalRequest",
    "SourceRetrievalResult",
    "SourceRetrievalValidationError",
    "retrieve_sources",
    "retrieve_sources_sync",
]

SOURCE_RETRIEVAL_VALIDATION_ERROR_MESSAGE: Final[str] = (
    "Invalid source retrieval request"
)
SOURCE_RETRIEVAL_ERROR_MESSAGE: Final[str] = "Source retrieval failed"


class SourceRetrievalValidationError(ValueError):
    """Raised when source retrieval request or configuration is invalid.

    Enforces a constant sanitized message to prevent leaking sensitive
    parameters or internal diagnostics.
    """

    def __init__(self, *args: object, **kwargs: object) -> None:
        super().__init__(SOURCE_RETRIEVAL_VALIDATION_ERROR_MESSAGE)
        self.__cause__ = None
        self.__context__ = None

    def __str__(self) -> str:
        return SOURCE_RETRIEVAL_VALIDATION_ERROR_MESSAGE

    def __repr__(self) -> str:
        return f"SourceRetrievalValidationError({SOURCE_RETRIEVAL_VALIDATION_ERROR_MESSAGE!r})"


class SourceRetrievalError(RuntimeError):
    """Raised when source retrieval fails during child execution.

    Enforces a constant sanitized message to prevent leaking internal
    diagnostics, provider information, or child failure details.
    """

    def __init__(self, *args: object, **kwargs: object) -> None:
        super().__init__(SOURCE_RETRIEVAL_ERROR_MESSAGE)
        self.__cause__ = None
        self.__context__ = None

    def __str__(self) -> str:
        return SOURCE_RETRIEVAL_ERROR_MESSAGE

    def __repr__(self) -> str:
        return f"SourceRetrievalError({SOURCE_RETRIEVAL_ERROR_MESSAGE!r})"


class SourceKind(StrEnum):
    """Supported source kinds for retrieval."""

    DOCUMENT_CHUNKS = "document_chunks"
    WEB_EVIDENCE = "web_evidence"


ALLOWED_SOURCE_KINDS: Final[frozenset[SourceKind]] = frozenset(
    {SourceKind.DOCUMENT_CHUNKS, SourceKind.WEB_EVIDENCE}
)
DEFAULT_SOURCE_KINDS: Final[tuple[SourceKind, ...]] = (
    SourceKind.DOCUMENT_CHUNKS,
    SourceKind.WEB_EVIDENCE,
)


def _estimate_tokens(text: str) -> int:
    """Deterministic, pure token estimation from text length (~4 chars per token)."""
    if not text:
        return 0
    return max(1, (len(text) + 3) // 4)


_MIN_RESULTS_PER_SOURCE: Final[int] = 1
_MAX_RESULTS_PER_SOURCE: Final[int] = 100
_MIN_TOTAL_RESULTS: Final[int] = 1
_MAX_TOTAL_RESULTS: Final[int] = 200

_MIN_CONTEXT_CHARS_PER_SOURCE: Final[int] = 1
_MAX_CONTEXT_CHARS_PER_SOURCE: Final[int] = 65_536
_MIN_TOTAL_CONTEXT_CHARS: Final[int] = 1
_MAX_TOTAL_CONTEXT_CHARS: Final[int] = 131_072

_MIN_TOKENS_PER_SOURCE: Final[int] = 1
_MAX_TOKENS_PER_SOURCE: Final[int] = 16_384
_MIN_TOTAL_TOKENS: Final[int] = 1
_MAX_TOTAL_TOKENS: Final[int] = 32_768


@dataclass(frozen=True, slots=True, repr=False)
class RetrievalLimits:
    """Immutable bounds on per-source and combined retrieval capacity."""

    max_results_per_source: int = 5
    max_total_results: int = 10
    max_context_chars_per_source: int = 16_384
    max_total_context_chars: int = 32_768
    max_tokens_per_source: int = 4_096
    max_total_tokens: int = 8_192

    def __post_init__(self) -> None:
        def _check_int(val: object, min_val: int, max_val: int) -> None:
            if type(val) is not int or isinstance(val, bool):
                raise SourceRetrievalValidationError()
            if not (min_val <= val <= max_val):
                raise SourceRetrievalValidationError()

        try:
            _check_int(
                self.max_results_per_source,
                _MIN_RESULTS_PER_SOURCE,
                _MAX_RESULTS_PER_SOURCE,
            )
            _check_int(
                self.max_total_results,
                _MIN_TOTAL_RESULTS,
                _MAX_TOTAL_RESULTS,
            )
            _check_int(
                self.max_context_chars_per_source,
                _MIN_CONTEXT_CHARS_PER_SOURCE,
                _MAX_CONTEXT_CHARS_PER_SOURCE,
            )
            _check_int(
                self.max_total_context_chars,
                _MIN_TOTAL_CONTEXT_CHARS,
                _MAX_TOTAL_CONTEXT_CHARS,
            )
            _check_int(
                self.max_tokens_per_source,
                _MIN_TOKENS_PER_SOURCE,
                _MAX_TOKENS_PER_SOURCE,
            )
            _check_int(
                self.max_total_tokens,
                _MIN_TOTAL_TOKENS,
                _MAX_TOTAL_TOKENS,
            )
        except Exception:
            raise SourceRetrievalValidationError() from None

    def __repr__(self) -> str:
        return "RetrievalLimits()"

    def __str__(self) -> str:
        return "RetrievalLimits()"


@dataclass(frozen=True, slots=True, repr=False)
class SourceCitation:
    """Immutable record of an extracted source citation with untrusted text."""

    citation_id: str
    source_kind: SourceKind
    source_id: str
    locator: str
    text: str
    untrusted: bool = True
    provenance: str = ""
    estimated_tokens: int | None = None

    def __post_init__(self) -> None:
        try:
            if (
                type(self.citation_id) is not str
                or not self.citation_id.strip()
                or len(self.citation_id) > 512
            ):
                raise SourceRetrievalValidationError()
            if "\x00" in self.citation_id:
                raise SourceRetrievalValidationError()

            norm_kind: SourceKind
            if (
                type(self.source_kind) is SourceKind
                and self.source_kind in ALLOWED_SOURCE_KINDS
            ):
                norm_kind = self.source_kind
            elif type(self.source_kind) is str:
                try:
                    candidate = SourceKind(self.source_kind)
                    if candidate not in ALLOWED_SOURCE_KINDS:
                        raise SourceRetrievalValidationError()
                    norm_kind = candidate
                except ValueError:
                    raise SourceRetrievalValidationError()
            else:
                raise SourceRetrievalValidationError()

            if (
                type(self.source_id) is not str
                or not self.source_id.strip()
                or len(self.source_id) > 512
            ):
                raise SourceRetrievalValidationError()
            if "\x00" in self.source_id:
                raise SourceRetrievalValidationError()

            if type(self.locator) is not str or len(self.locator) > 1024:
                raise SourceRetrievalValidationError()
            if "\x00" in self.locator:
                raise SourceRetrievalValidationError()

            if type(self.text) is not str or "\x00" in self.text:
                raise SourceRetrievalValidationError()

            if self.untrusted is not True or type(self.untrusted) is not bool:
                raise SourceRetrievalValidationError()

            if (
                type(self.provenance) is not str
                or len(self.provenance) > 1024
                or "\x00" in self.provenance
            ):
                raise SourceRetrievalValidationError()

            tokens: int
            if self.estimated_tokens is None:
                tokens = _estimate_tokens(self.text)
            elif (
                type(self.estimated_tokens) is int
                and not isinstance(self.estimated_tokens, bool)
                and self.estimated_tokens >= 0
            ):
                tokens = self.estimated_tokens
            else:
                raise SourceRetrievalValidationError()

            object.__setattr__(self, "source_kind", norm_kind)
            object.__setattr__(self, "untrusted", True)
            object.__setattr__(self, "estimated_tokens", tokens)
        except Exception:
            raise SourceRetrievalValidationError() from None

    def __repr__(self) -> str:
        return "SourceCitation()"

    def __str__(self) -> str:
        return "SourceCitation()"


@dataclass(frozen=True, slots=True, repr=False)
class ChildRetrievalScope:
    """Immutable scope passed explicitly to a child retriever."""

    owner_id: str
    query: str
    source_kind: SourceKind
    max_results: int
    max_context_chars: int
    max_tokens: int

    def __post_init__(self) -> None:
        try:
            if (
                type(self.owner_id) is not str
                or not self.owner_id.strip()
                or len(self.owner_id) > 128
            ):
                raise SourceRetrievalValidationError()
            if "\x00" in self.owner_id:
                raise SourceRetrievalValidationError()

            if (
                type(self.query) is not str
                or not self.query.strip()
                or len(self.query) > 4096
            ):
                raise SourceRetrievalValidationError()
            if "\x00" in self.query:
                raise SourceRetrievalValidationError()

            norm_kind: SourceKind
            if (
                type(self.source_kind) is SourceKind
                and self.source_kind in ALLOWED_SOURCE_KINDS
            ):
                norm_kind = self.source_kind
            elif type(self.source_kind) is str:
                norm_kind = SourceKind(self.source_kind)
                if norm_kind not in ALLOWED_SOURCE_KINDS:
                    raise SourceRetrievalValidationError()
            else:
                raise SourceRetrievalValidationError()

            if (
                type(self.max_results) is not int
                or isinstance(self.max_results, bool)
                or self.max_results <= 0
            ):
                raise SourceRetrievalValidationError()
            if (
                type(self.max_context_chars) is not int
                or isinstance(self.max_context_chars, bool)
                or self.max_context_chars <= 0
            ):
                raise SourceRetrievalValidationError()
            if (
                type(self.max_tokens) is not int
                or isinstance(self.max_tokens, bool)
                or self.max_tokens <= 0
            ):
                raise SourceRetrievalValidationError()

            object.__setattr__(self, "source_kind", norm_kind)
        except Exception:
            raise SourceRetrievalValidationError() from None

    def __repr__(self) -> str:
        return "ChildRetrievalScope()"

    def __str__(self) -> str:
        return "ChildRetrievalScope()"


MergeStrategy = Literal["interleave", "sequential"]
_VALID_MERGE_STRATEGIES: Final[frozenset[str]] = frozenset(
    {"interleave", "sequential"}
)


@dataclass(frozen=True, slots=True, repr=False)
class SourceRetrievalRequest:
    """Immutable request specification for multi-source retrieval."""

    owner_id: str
    query: str
    sources: tuple[SourceKind, ...] = DEFAULT_SOURCE_KINDS
    limits: RetrievalLimits = field(default_factory=RetrievalLimits)
    merge_strategy: str = "interleave"

    def __post_init__(self) -> None:
        try:
            if (
                type(self.owner_id) is not str
                or not self.owner_id.strip()
                or len(self.owner_id) > 128
            ):
                raise SourceRetrievalValidationError()
            if "\x00" in self.owner_id:
                raise SourceRetrievalValidationError()

            if (
                type(self.query) is not str
                or not self.query.strip()
                or len(self.query) > 4096
            ):
                raise SourceRetrievalValidationError()
            if "\x00" in self.query:
                raise SourceRetrievalValidationError()
            for ch in self.query:
                if 0xD800 <= ord(ch) <= 0xDFFF:
                    raise SourceRetrievalValidationError()

            if not isinstance(self.sources, (tuple, list)):
                raise SourceRetrievalValidationError()
            if len(self.sources) == 0:
                raise SourceRetrievalValidationError()

            cleaned_sources: list[SourceKind] = []
            seen: set[SourceKind] = set()
            for s in self.sources:
                kind: SourceKind
                if type(s) is SourceKind and s in ALLOWED_SOURCE_KINDS:
                    kind = s
                elif type(s) is str:
                    try:
                        kind = SourceKind(s)
                    except ValueError:
                        raise SourceRetrievalValidationError()
                    if kind not in ALLOWED_SOURCE_KINDS:
                        raise SourceRetrievalValidationError()
                else:
                    raise SourceRetrievalValidationError()
                if kind not in seen:
                    seen.add(kind)
                    cleaned_sources.append(kind)

            if type(self.limits) is not RetrievalLimits:
                raise SourceRetrievalValidationError()

            if (
                type(self.merge_strategy) is not str
                or self.merge_strategy not in _VALID_MERGE_STRATEGIES
            ):
                raise SourceRetrievalValidationError()

            object.__setattr__(self, "sources", tuple(cleaned_sources))
        except Exception:
            raise SourceRetrievalValidationError() from None

    def __repr__(self) -> str:
        return "SourceRetrievalRequest()"

    def __str__(self) -> str:
        return "SourceRetrievalRequest()"


@dataclass(frozen=True, slots=True, repr=False)
class SourceRetrievalResult:
    """Immutable result of multi-source retrieval."""

    citations: tuple[SourceCitation, ...]
    sources_queried: tuple[SourceKind, ...]
    total_results: int
    total_context_chars: int
    total_tokens: int

    def __post_init__(self) -> None:
        try:
            if not isinstance(self.citations, tuple):
                raise SourceRetrievalValidationError()
            for c in self.citations:
                if type(c) is not SourceCitation:
                    raise SourceRetrievalValidationError()

            if not isinstance(self.sources_queried, tuple):
                raise SourceRetrievalValidationError()
            for s in self.sources_queried:
                if type(s) is not SourceKind or s not in ALLOWED_SOURCE_KINDS:
                    raise SourceRetrievalValidationError()

            if (
                type(self.total_results) is not int
                or isinstance(self.total_results, bool)
                or self.total_results < 0
            ):
                raise SourceRetrievalValidationError()
            if (
                type(self.total_context_chars) is not int
                or isinstance(self.total_context_chars, bool)
                or self.total_context_chars < 0
            ):
                raise SourceRetrievalValidationError()
            if (
                type(self.total_tokens) is not int
                or isinstance(self.total_tokens, bool)
                or self.total_tokens < 0
            ):
                raise SourceRetrievalValidationError()
        except Exception:
            raise SourceRetrievalValidationError() from None

    def __repr__(self) -> str:
        return "SourceRetrievalResult()"

    def __str__(self) -> str:
        return "SourceRetrievalResult()"


@runtime_checkable
class ChildRetriever(Protocol):
    """Protocol for injected child source retrievers."""

    def __call__(
        self,
        scope: ChildRetrievalScope,
        /,
    ) -> Awaitable[Sequence[SourceCitation]] | Sequence[SourceCitation]:
        ...


def _resolve_retrievers(
    request: SourceRetrievalRequest,
    *,
    retrievers: Mapping[SourceKind | str, ChildRetriever] | None,
    document_retriever: ChildRetriever | None,
    web_retriever: ChildRetriever | None,
) -> dict[SourceKind, ChildRetriever]:
    """Resolve and validate retriever callables for all requested sources."""
    if retrievers is not None and not isinstance(retrievers, Mapping):
        raise SourceRetrievalValidationError()

    resolved: dict[SourceKind, ChildRetriever] = {}

    for kind in request.sources:
        candidate: ChildRetriever | None = None
        if retrievers is not None:
            if kind in retrievers:
                candidate = retrievers[kind]
            elif kind.value in retrievers:
                candidate = retrievers[kind.value]

        if candidate is None:
            if kind == SourceKind.DOCUMENT_CHUNKS and document_retriever is not None:
                candidate = document_retriever
            elif kind == SourceKind.WEB_EVIDENCE and web_retriever is not None:
                candidate = web_retriever

        if candidate is None or not callable(candidate):
            raise SourceRetrievalValidationError()

        resolved[kind] = candidate

    return resolved


def _call_retriever_sync(
    retriever: ChildRetriever,
    scope: ChildRetrievalScope,
) -> Sequence[SourceCitation]:
    """Execute a single child retriever synchronously with sanitized errors."""
    try:
        raw = retriever(scope)
        if inspect.isawaitable(raw):
            raise SourceRetrievalError()
    except Exception:
        raise SourceRetrievalError() from None

    return _validate_child_citations(raw, scope)


async def _call_retriever_async(
    retriever: ChildRetriever,
    scope: ChildRetrievalScope,
) -> Sequence[SourceCitation]:
    """Execute a single child retriever asynchronously with sanitized errors."""
    try:
        raw = retriever(scope)
        if inspect.isawaitable(raw):
            raw = await raw
    except Exception:
        raise SourceRetrievalError() from None

    return _validate_child_citations(raw, scope)


def _validate_child_citations(
    raw: object,
    scope: ChildRetrievalScope,
) -> Sequence[SourceCitation]:
    """Validate that raw child output is a sequence of matching SourceCitations."""
    if not isinstance(raw, (list, tuple)):
        raise SourceRetrievalError()

    citations: list[SourceCitation] = []
    for item in raw:
        if type(item) is not SourceCitation:
            raise SourceRetrievalError()
        if item.source_kind != scope.source_kind:
            raise SourceRetrievalError()
        if not item.untrusted:
            raise SourceRetrievalError()
        citations.append(item)

    return citations


def _apply_per_source_limits(
    citations: Sequence[SourceCitation],
    limits: RetrievalLimits,
) -> list[SourceCitation]:
    """Enforce per-source bounds on count, context characters, and tokens."""
    bounded: list[SourceCitation] = []
    cur_chars = 0
    cur_tokens = 0
    seen_ids: set[str] = set()

    for c in citations:
        if c.citation_id in seen_ids:
            continue
        if len(bounded) >= limits.max_results_per_source:
            break
        c_chars = len(c.text)
        if cur_chars + c_chars > limits.max_context_chars_per_source:
            break
        c_tokens = (
            c.estimated_tokens
            if c.estimated_tokens is not None
            else _estimate_tokens(c.text)
        )
        if cur_tokens + c_tokens > limits.max_tokens_per_source:
            break

        seen_ids.add(c.citation_id)
        bounded.append(c)
        cur_chars += c_chars
        cur_tokens += c_tokens

    return bounded


def _merge_and_limit_citations(
    per_source: dict[SourceKind, list[SourceCitation]],
    request: SourceRetrievalRequest,
) -> tuple[tuple[SourceCitation, ...], int, int]:
    """Merge per-source results deterministically and apply combined limits."""
    candidates: list[SourceCitation] = []

    if request.merge_strategy == "interleave":
        max_len = max((len(per_source[k]) for k in request.sources), default=0)
        for idx in range(max_len):
            for k in request.sources:
                items = per_source[k]
                if idx < len(items):
                    candidates.append(items[idx])
    elif request.merge_strategy == "sequential":
        for k in request.sources:
            candidates.extend(per_source[k])
    else:
        raise SourceRetrievalValidationError()

    final_citations: list[SourceCitation] = []
    seen_ids: set[str] = set()
    total_chars = 0
    total_tokens = 0

    for c in candidates:
        if c.citation_id in seen_ids:
            continue
        if len(final_citations) >= request.limits.max_total_results:
            break
        c_chars = len(c.text)
        if total_chars + c_chars > request.limits.max_total_context_chars:
            break
        c_tokens = (
            c.estimated_tokens
            if c.estimated_tokens is not None
            else _estimate_tokens(c.text)
        )
        if total_tokens + c_tokens > request.limits.max_total_tokens:
            break

        seen_ids.add(c.citation_id)
        final_citations.append(c)
        total_chars += c_chars
        total_tokens += c_tokens

    return (tuple(final_citations), total_chars, total_tokens)


def retrieve_sources_sync(
    request: SourceRetrievalRequest,
    *,
    retrievers: Mapping[SourceKind | str, ChildRetriever] | None = None,
    document_retriever: ChildRetriever | None = None,
    web_retriever: ChildRetriever | None = None,
) -> SourceRetrievalResult:
    """Retrieve and merge sources synchronously across injected child retrievers.

    Validates request and retrievers before invoking any child. Enforces
    owner isolation, per-source limits, and combined limits. Child failures
    are sanitized into SourceRetrievalError.
    """
    if type(request) is not SourceRetrievalRequest:
        raise SourceRetrievalValidationError()

    resolved_retrievers = _resolve_retrievers(
        request,
        retrievers=retrievers,
        document_retriever=document_retriever,
        web_retriever=web_retriever,
    )

    per_source: dict[SourceKind, list[SourceCitation]] = {}
    for kind in request.sources:
        scope = ChildRetrievalScope(
            owner_id=request.owner_id,
            query=request.query,
            source_kind=kind,
            max_results=request.limits.max_results_per_source,
            max_context_chars=request.limits.max_context_chars_per_source,
            max_tokens=request.limits.max_tokens_per_source,
        )
        raw_citations = _call_retriever_sync(resolved_retrievers[kind], scope)
        per_source[kind] = _apply_per_source_limits(
            raw_citations, request.limits
        )

    merged, total_chars, total_tokens = _merge_and_limit_citations(
        per_source, request
    )

    return SourceRetrievalResult(
        citations=merged,
        sources_queried=request.sources,
        total_results=len(merged),
        total_context_chars=total_chars,
        total_tokens=total_tokens,
    )


async def retrieve_sources(
    request: SourceRetrievalRequest,
    *,
    retrievers: Mapping[SourceKind | str, ChildRetriever] | None = None,
    document_retriever: ChildRetriever | None = None,
    web_retriever: ChildRetriever | None = None,
) -> SourceRetrievalResult:
    """Retrieve and merge sources asynchronously across injected child retrievers.

    Validates request and retrievers before invoking any child. Enforces
    owner isolation, per-source limits, and combined limits. Child failures
    are sanitized into SourceRetrievalError.
    """
    if type(request) is not SourceRetrievalRequest:
        raise SourceRetrievalValidationError()

    resolved_retrievers = _resolve_retrievers(
        request,
        retrievers=retrievers,
        document_retriever=document_retriever,
        web_retriever=web_retriever,
    )

    per_source: dict[SourceKind, list[SourceCitation]] = {}
    for kind in request.sources:
        scope = ChildRetrievalScope(
            owner_id=request.owner_id,
            query=request.query,
            source_kind=kind,
            max_results=request.limits.max_results_per_source,
            max_context_chars=request.limits.max_context_chars_per_source,
            max_tokens=request.limits.max_tokens_per_source,
        )
        raw_citations = await _call_retriever_async(
            resolved_retrievers[kind], scope
        )
        per_source[kind] = _apply_per_source_limits(
            raw_citations, request.limits
        )

    merged, total_chars, total_tokens = _merge_and_limit_citations(
        per_source, request
    )

    return SourceRetrievalResult(
        citations=merged,
        sources_queried=request.sources,
        total_results=len(merged),
        total_context_chars=total_chars,
        total_tokens=total_tokens,
    )


@dataclass(frozen=True, slots=True)
class SourceRetrievalFacade:
    """Thin wrapper coordinating injected child retrievers."""

    retrievers: Mapping[SourceKind | str, ChildRetriever] | None = None
    document_retriever: ChildRetriever | None = None
    web_retriever: ChildRetriever | None = None

    async def retrieve(
        self, request: SourceRetrievalRequest
    ) -> SourceRetrievalResult:
        """Asynchronously execute retrieval using bound retrievers."""
        return await retrieve_sources(
            request,
            retrievers=self.retrievers,
            document_retriever=self.document_retriever,
            web_retriever=self.web_retriever,
        )

    def retrieve_sync(
        self, request: SourceRetrievalRequest
    ) -> SourceRetrievalResult:
        """Synchronously execute retrieval using bound retrievers."""
        return retrieve_sources_sync(
            request,
            retrievers=self.retrievers,
            document_retriever=self.document_retriever,
            web_retriever=self.web_retriever,
        )
