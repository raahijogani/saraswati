"""Injected retrieval boundary over normalized approved web evidence records.

This module provides an immutable, offline retrieval boundary over pre-approved,
normalized web search evidence records.

Guarantees & Constraints:
- Injected evidence store: Operates strictly over injected, pre-approved evidence
  records. This module is NOT a live network fetcher, crawler, or search engine.
- URL validation is lexical only: Does NOT resolve DNS, perform socket I/O, connect
  to remote hosts, or evaluate TLS certificates.
- No authenticity claim: Does NOT certify remote server identity, content
  authenticity, or live reachability of URLs.
- Approved-only evidence: Accepts only explicitly approved normalized evidence
  records; rejects unapproved, tampered, or unsafe records via constant sanitized errors.
- Strict bounded limits: Enforces deterministic keyword filtering, ranking, result count,
  per-snippet text bounds, and total context character budgets.
- Untrusted text: Titles, snippets, and query text are treated as untrusted data.
  Prompt-injection payloads remain inert data strings.
- Exception sanitization: All errors enforce constant messages with cause suppression
  to prevent leaking sensitive URLs, query parameters, diagnostics, or canaries.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timezone
import hashlib
import re
from typing import Any, Callable, Container, Final, Protocol, Sequence, runtime_checkable

from saraswati_api.web_source_safety import (
    WebSourceSafetyDecision,
    WebSourceSafetyPolicy,
    canonicalize_and_validate_url,
    validate_web_url,
)
from saraswati_api.web_sources import WebSearchSource

WEB_EVIDENCE_RETRIEVAL_ERROR_MESSAGE: Final[str] = "Web evidence retrieval failed"
WEB_EVIDENCE_INPUT_ERROR_MESSAGE: Final[str] = "Invalid web evidence request"
WEB_EVIDENCE_SAFETY_ERROR_MESSAGE: Final[str] = "Unsafe or unapproved web evidence"

_PROVIDER_RE: Final[re.Pattern[str]] = re.compile(r"\A[a-z][a-z0-9_-]{0,47}\Z")
_CITATION_ID_RE: Final[re.Pattern[str]] = re.compile(r"\Aweb:[0-9a-f]{64}\Z")

__all__ = [
    "WEB_EVIDENCE_INPUT_ERROR_MESSAGE",
    "WEB_EVIDENCE_RETRIEVAL_ERROR_MESSAGE",
    "WEB_EVIDENCE_SAFETY_ERROR_MESSAGE",
    "ApprovedWebEvidence",
    "WebEvidenceApprovalError",
    "WebEvidenceCitation",
    "WebEvidenceError",
    "WebEvidenceInputError",
    "WebEvidenceRequest",
    "WebEvidenceResult",
    "WebEvidenceRetrievalError",
    "WebEvidenceRetrievalRequest",
    "WebEvidenceRetrievalResult",
    "WebEvidenceRetriever",
    "WebEvidenceSafetyError",
    "WebEvidenceStore",
    "WebEvidenceValidationError",
    "WebSourceCitation",
    "approve_web_evidence",
    "retrieve_web_evidence",
]


class WebEvidenceRetrievalError(RuntimeError):
    """Base error for runtime web evidence retrieval failures.

    Enforces a constant sanitized message to prevent leaking internal
    diagnostics, SQL errors, or sensitive metadata.
    """

    _MESSAGE: Final[str] = WEB_EVIDENCE_RETRIEVAL_ERROR_MESSAGE

    def __init__(self, *args: object, **kwargs: object) -> None:
        super().__init__(self._MESSAGE)
        self.__cause__ = None
        self.__context__ = None
        self.__suppress_context__ = True

    def __str__(self) -> str:
        return self._MESSAGE

    def __repr__(self) -> str:
        return f"{self.__class__.__name__}({self._MESSAGE!r})"


class WebEvidenceInputError(ValueError, WebEvidenceRetrievalError):
    """Raised when web evidence request parameters are invalid.

    Enforces a constant sanitized message to prevent leaking query terms,
    canaries, or validation parameters.
    """

    _MESSAGE: Final[str] = WEB_EVIDENCE_INPUT_ERROR_MESSAGE

    def __init__(self, *args: object, **kwargs: object) -> None:
        super().__init__(self._MESSAGE)
        self.__cause__ = None
        self.__context__ = None
        self.__suppress_context__ = True

    def __str__(self) -> str:
        return self._MESSAGE

    def __repr__(self) -> str:
        return f"{self.__class__.__name__}({self._MESSAGE!r})"


class WebEvidenceSafetyError(ValueError, WebEvidenceRetrievalError):
    """Raised when web evidence is unapproved, unsafe, or violates safety policy.

    Enforces a constant sanitized message to prevent leaking unsafe URLs,
    private IPs, or policy diagnostic strings.
    """

    _MESSAGE: Final[str] = WEB_EVIDENCE_SAFETY_ERROR_MESSAGE

    def __init__(self, *args: object, **kwargs: object) -> None:
        super().__init__(self._MESSAGE)
        self.__cause__ = None
        self.__context__ = None
        self.__suppress_context__ = True

    def __str__(self) -> str:
        return self._MESSAGE

    def __repr__(self) -> str:
        return f"{self.__class__.__name__}({self._MESSAGE!r})"


WebEvidenceError = WebEvidenceRetrievalError
WebEvidenceValidationError = WebEvidenceInputError
WebEvidenceApprovalError = WebEvidenceSafetyError


@dataclass(frozen=True, slots=True, repr=False)
class WebEvidenceRequest:
    """Bounded, validated request for web evidence retrieval.

    Parameters:
        query: Search/retrieval query (1..512 characters, valid UTF-8, no controls).
        limit: Maximum number of citations to return (1..20, default 5).
        max_context_chars: Maximum cumulative snippet characters (50..32000, default 4000).
        max_snippet_chars: Maximum snippet characters per citation (10..2000, default 2000).
        keywords: Optional explicit tuple of keyword strings to match.
    """

    query: str
    limit: int = 5
    max_context_chars: int = 4000
    max_snippet_chars: int = 2000
    keywords: tuple[str, ...] | None = None

    def __post_init__(self) -> None:
        try:
            if type(self.query) is not str:
                raise WebEvidenceInputError()
            if len(self.query) < 1 or len(self.query) > 512:
                raise WebEvidenceInputError()

            try:
                self.query.encode("utf-8")
            except UnicodeEncodeError:
                raise WebEvidenceInputError() from None

            for ch in self.query:
                code = ord(ch)
                if (
                    (code < 0x20 and code not in (0x09, 0x0A, 0x0D))
                    or code == 0x7F
                    or (0x80 <= code <= 0x9F)
                ):
                    raise WebEvidenceInputError()

            norm_query = " ".join(self.query.split())
            if not norm_query:
                raise WebEvidenceInputError()

            if (
                type(self.limit) is not int
                or self.limit < 1
                or self.limit > 20
            ):
                raise WebEvidenceInputError()

            if (
                type(self.max_context_chars) is not int
                or self.max_context_chars < 50
                or self.max_context_chars > 32000
            ):
                raise WebEvidenceInputError()

            if (
                type(self.max_snippet_chars) is not int
                or self.max_snippet_chars < 10
                or self.max_snippet_chars > 2000
            ):
                raise WebEvidenceInputError()

            norm_keywords: tuple[str, ...] | None = None
            if self.keywords is not None:
                if not isinstance(self.keywords, (tuple, list)):
                    raise WebEvidenceInputError()
                kw_list: list[str] = []
                for kw in self.keywords:
                    if type(kw) is not str:
                        raise WebEvidenceInputError()
                    cleaned_kw = " ".join(kw.split()).lower()
                    if cleaned_kw and cleaned_kw not in kw_list:
                        kw_list.append(cleaned_kw)
                if not kw_list:
                    raise WebEvidenceInputError()
                norm_keywords = tuple(kw_list)

            object.__setattr__(self, "query", norm_query)
            object.__setattr__(self, "keywords", norm_keywords)
        except WebEvidenceRetrievalError:
            raise
        except Exception:
            raise WebEvidenceInputError() from None

    @property
    def max_results(self) -> int:
        return self.limit

    def __repr__(self) -> str:
        return "WebEvidenceRequest()"

    def __str__(self) -> str:
        return "WebEvidenceRequest()"


WebEvidenceRetrievalRequest = WebEvidenceRequest


@dataclass(frozen=True, slots=True, repr=False)
class WebEvidenceCitation:
    """Immutable, validated web source citation record.

    Preserves citation ID, canonical URL, provider provenance, and UTC timestamp.
    Source text (title, snippet) is untrusted data and must remain inert.
    """

    citation_id: str
    url: str
    title: str
    snippet: str
    provider: str
    retrieved_at: datetime

    def __post_init__(self) -> None:
        try:
            if type(self.citation_id) is not str or not _CITATION_ID_RE.fullmatch(self.citation_id):
                raise WebEvidenceInputError()

            if type(self.url) is not str:
                raise WebEvidenceInputError()

            canonical_url = canonicalize_and_validate_url(self.url)
            if self.url != canonical_url:
                raise WebEvidenceInputError()

            expected_citation_id = f"web:{hashlib.sha256(canonical_url.encode('ascii')).hexdigest()}"
            if self.citation_id != expected_citation_id:
                raise WebEvidenceInputError()

            if type(self.title) is not str or not self.title or len(self.title) > 500:
                raise WebEvidenceInputError()

            if type(self.snippet) is not str or len(self.snippet) > 2000:
                raise WebEvidenceInputError()

            if type(self.provider) is not str or not _PROVIDER_RE.fullmatch(self.provider):
                raise WebEvidenceInputError()

            if type(self.retrieved_at) is not datetime:
                raise WebEvidenceInputError()
            offset = self.retrieved_at.utcoffset()
            if offset is None:
                raise WebEvidenceInputError()
            norm_retrieved_at = (self.retrieved_at.replace(tzinfo=None) - offset).replace(
                tzinfo=timezone.utc, fold=0
            )
            object.__setattr__(self, "retrieved_at", norm_retrieved_at)
        except WebEvidenceRetrievalError:
            raise
        except Exception:
            raise WebEvidenceInputError() from None

    @classmethod
    def from_source(
        cls,
        source: WebSearchSource,
        *,
        max_snippet_chars: int = 2000,
    ) -> WebEvidenceCitation:
        if type(source) is not WebSearchSource:
            raise WebEvidenceInputError()
        snippet = source.snippet
        if len(snippet) > max_snippet_chars:
            snippet = snippet[:max_snippet_chars]
        return cls(
            citation_id=source.citation_id,
            url=source.url,
            title=source.title,
            snippet=snippet,
            provider=source.provider,
            retrieved_at=source.retrieved_at,
        )

    @property
    def text(self) -> str:
        return self.snippet

    @property
    def content(self) -> str:
        return self.snippet

    def __repr__(self) -> str:
        return "WebEvidenceCitation()"

    def __str__(self) -> str:
        return "WebEvidenceCitation()"


WebSourceCitation = WebEvidenceCitation


@dataclass(frozen=True, slots=True, repr=False)
class WebEvidenceResult:
    """Immutable, bounded result containing ordered web evidence citations."""

    query: str
    citations: tuple[WebEvidenceCitation, ...]
    total_citations: int
    total_chars: int
    truncated: bool = False

    def __post_init__(self) -> None:
        try:
            if type(self.query) is not str or not self.query:
                raise WebEvidenceInputError()
            if type(self.citations) is not tuple:
                raise WebEvidenceInputError()
            for c in self.citations:
                if type(c) is not WebEvidenceCitation:
                    raise WebEvidenceInputError()
            if type(self.total_citations) is not int or self.total_citations != len(self.citations):
                raise WebEvidenceInputError()
            if type(self.total_chars) is not int or self.total_chars < 0:
                raise WebEvidenceInputError()
            if type(self.truncated) is not bool:
                raise WebEvidenceInputError()
        except WebEvidenceRetrievalError:
            raise
        except Exception:
            raise WebEvidenceInputError() from None

    @property
    def items(self) -> tuple[WebEvidenceCitation, ...]:
        return self.citations

    @property
    def results(self) -> tuple[WebEvidenceCitation, ...]:
        return self.citations

    def __repr__(self) -> str:
        return "WebEvidenceResult()"

    def __str__(self) -> str:
        return "WebEvidenceResult()"


WebEvidenceRetrievalResult = WebEvidenceResult


@dataclass(frozen=True, slots=True, repr=False)
class ApprovedWebEvidence:
    """Explicitly approved normalized web evidence record."""

    source: WebSearchSource
    approved: bool = True
    safety_decision: WebSourceSafetyDecision | None = None

    def __post_init__(self) -> None:
        try:
            if type(self.source) is not WebSearchSource:
                raise WebEvidenceSafetyError()
            if type(self.approved) is not bool:
                raise WebEvidenceSafetyError()
            if self.safety_decision is not None:
                if type(self.safety_decision) is not WebSourceSafetyDecision:
                    raise WebEvidenceSafetyError()
                if (
                    self.safety_decision.target_url != self.source.url
                    and self.safety_decision.original_url != self.source.url
                ):
                    raise WebEvidenceSafetyError()
        except WebEvidenceRetrievalError:
            raise
        except Exception:
            raise WebEvidenceSafetyError() from None

    def __repr__(self) -> str:
        return "ApprovedWebEvidence()"

    def __str__(self) -> str:
        return "ApprovedWebEvidence()"


def approve_web_evidence(
    source: WebSearchSource,
    *,
    policy: WebSourceSafetyPolicy | None = None,
) -> ApprovedWebEvidence:
    """Validate a WebSearchSource against safety policy and construct ApprovedWebEvidence."""
    if type(source) is not WebSearchSource:
        raise WebEvidenceSafetyError() from None
    active_policy = policy if policy is not None else WebSourceSafetyPolicy()
    try:
        decision = validate_web_url(source.url, policy=active_policy)
        return ApprovedWebEvidence(
            source=source,
            approved=True,
            safety_decision=decision,
        )
    except Exception:
        raise WebEvidenceSafetyError() from None


@runtime_checkable
class WebEvidenceStore(Protocol):
    """Protocol for injected approved web evidence store."""

    def get_approved_evidence(
        self,
        request: WebEvidenceRequest | None = None,
    ) -> Sequence[ApprovedWebEvidence | WebSearchSource]: ...


def _extract_query_terms(query: str, explicit_keywords: tuple[str, ...] | None) -> tuple[str, ...]:
    if explicit_keywords is not None:
        return explicit_keywords
    terms: list[str] = []
    for raw_word in query.lower().split():
        clean = raw_word.strip(".,;:!?\"'()[]{}<>/\\`~@#$%^&*+=")
        if clean and clean not in terms:
            terms.append(clean)
    return tuple(terms)


def _score_source(
    terms: tuple[str, ...],
    title: str,
    snippet: str,
) -> tuple[int, int]:
    """Calculate deterministic keyword score.

    Returns (distinct_term_matches, total_term_score).
    """
    title_lower = title.lower()
    snippet_lower = snippet.lower()
    distinct_count = 0
    total_count = 0

    for term in terms:
        t_count = title_lower.count(term)
        s_count = snippet_lower.count(term)
        if t_count > 0 or s_count > 0:
            distinct_count += 1
            total_count += (t_count * 2) + s_count

    return distinct_count, total_count


def _extract_raw_records(store: Any, request: WebEvidenceRequest) -> Sequence[Any]:
    try:
        if hasattr(store, "get_approved_evidence") and callable(store.get_approved_evidence):
            try:
                return store.get_approved_evidence(request)
            except TypeError:
                return store.get_approved_evidence()
        elif callable(store):
            try:
                return store(request)
            except TypeError:
                return store()
        elif isinstance(store, (list, tuple, set, frozenset)):
            return list(store)
        else:
            raise WebEvidenceRetrievalError()
    except Exception as exc:
        if issubclass(type(exc), WebEvidenceRetrievalError):
            raise
        raise WebEvidenceRetrievalError() from None


def _validate_approved_record(
    record: Any,
    policy: WebSourceSafetyPolicy,
    approved_citation_ids: Container[str] | None,
) -> WebSearchSource:
    """Validate that record is explicitly approved and complies with safety policy."""
    if type(record) is ApprovedWebEvidence:
        if not record.approved:
            raise WebEvidenceSafetyError()
        source = record.source
    elif type(record) is WebSearchSource:
        if approved_citation_ids is None or record.citation_id not in approved_citation_ids:
            raise WebEvidenceSafetyError()
        source = record
    else:
        raise WebEvidenceSafetyError()

    if type(source) is not WebSearchSource:
        raise WebEvidenceSafetyError()

    try:
        decision = validate_web_url(source.url, policy=policy)
        if source.url != decision.target_url:
            raise WebEvidenceSafetyError()
    except Exception:
        raise WebEvidenceSafetyError() from None

    expected_id = f"web:{hashlib.sha256(decision.target_url.encode('ascii')).hexdigest()}"
    if source.citation_id != expected_id:
        raise WebEvidenceSafetyError()

    return source


def retrieve_web_evidence(
    arg1: Any = None,
    arg2: Any = None,
    *,
    request: WebEvidenceRequest | None = None,
    store: Any = None,
    evidence: Any = None,
    policy: WebSourceSafetyPolicy | None = None,
    approved_citation_ids: Container[str] | None = None,
    limit: int | None = None,
    max_context_chars: int | None = None,
    max_snippet_chars: int | None = None,
) -> WebEvidenceResult:
    """Retrieve filtered, bounded, and ranked web evidence citations.

    Parameters:
        request: Validated WebEvidenceRequest instance.
        store / evidence: Injected WebEvidenceStore, callable, or record sequence.
        policy: Optional WebSourceSafetyPolicy to enforce.
        approved_citation_ids: Optional set of approved citation IDs for bare WebSearchSource records.

    Returns:
        WebEvidenceResult containing bounded citations in deterministic order.

    Raises:
        WebEvidenceInputError: If request parameters are malformed.
        WebEvidenceSafetyError: If any evidence record is unapproved, unsafe, or malformed.
        WebEvidenceRetrievalError: If the injected store fails.
    """
    req: WebEvidenceRequest | None = None
    st: Any = None

    if isinstance(arg1, WebEvidenceRequest):
        req = arg1
        st = arg2 if arg2 is not None else (store if store is not None else evidence)
    elif isinstance(arg2, WebEvidenceRequest):
        req = arg2
        st = arg1
    else:
        req = request
        st = store if store is not None else (evidence if evidence is not None else arg1)

    if req is None or type(req) is not WebEvidenceRequest:
        raise WebEvidenceInputError()

    if limit is not None or max_context_chars is not None or max_snippet_chars is not None:
        try:
            req = WebEvidenceRequest(
                query=req.query,
                limit=limit if limit is not None else req.limit,
                max_context_chars=max_context_chars if max_context_chars is not None else req.max_context_chars,
                max_snippet_chars=max_snippet_chars if max_snippet_chars is not None else req.max_snippet_chars,
                keywords=req.keywords,
            )
        except Exception:
            raise WebEvidenceInputError() from None

    if st is None:
        raise WebEvidenceInputError()

    active_policy = policy if policy is not None else WebSourceSafetyPolicy()
    if type(active_policy) is not WebSourceSafetyPolicy:
        raise WebEvidenceSafetyError()

    raw_records = _extract_raw_records(st, req)
    if not isinstance(raw_records, (list, tuple, set, frozenset)):
        raise WebEvidenceRetrievalError()

    terms = _extract_query_terms(req.query, req.keywords)

    valid_sources: list[WebSearchSource] = []
    for item in raw_records:
        valid_source = _validate_approved_record(item, active_policy, approved_citation_ids)
        valid_sources.append(valid_source)

    candidates_by_citation: dict[str, tuple[int, int, float, str, str, WebSearchSource]] = {}
    for source in valid_sources:
        distinct_matches, total_score = _score_source(terms, source.title, source.snippet)
        if distinct_matches > 0:
            ts = source.retrieved_at.timestamp()
            entry = (distinct_matches, total_score, ts, source.citation_id, source.url, source)
            existing = candidates_by_citation.get(source.citation_id)
            if existing is None:
                candidates_by_citation[source.citation_id] = entry
            else:
                existing_key = (-existing[0], -existing[1], -existing[2], existing[3], existing[4])
                new_key = (-entry[0], -entry[1], -entry[2], entry[3], entry[4])
                if new_key < existing_key:
                    candidates_by_citation[source.citation_id] = entry

    scored_items = list(candidates_by_citation.values())
    scored_items.sort(key=lambda x: (-x[0], -x[1], -x[2], x[3], x[4]))

    selected_citations: list[WebEvidenceCitation] = []
    accumulated_chars = 0
    truncated = False

    for _, _, _, _, _, src in scored_items:
        if len(selected_citations) >= req.limit:
            truncated = True
            break

        snippet = src.snippet
        if len(snippet) > req.max_snippet_chars:
            snippet = snippet[:req.max_snippet_chars]

        snippet_len = len(snippet)
        if accumulated_chars + snippet_len > req.max_context_chars:
            truncated = True
            break

        citation = WebEvidenceCitation(
            citation_id=src.citation_id,
            url=src.url,
            title=src.title,
            snippet=snippet,
            provider=src.provider,
            retrieved_at=src.retrieved_at,
        )
        selected_citations.append(citation)
        accumulated_chars += snippet_len

    if len(scored_items) > len(selected_citations):
        truncated = True

    return WebEvidenceResult(
        query=req.query,
        citations=tuple(selected_citations),
        total_citations=len(selected_citations),
        total_chars=accumulated_chars,
        truncated=truncated,
    )


@dataclass(frozen=True, slots=True, repr=False)
class WebEvidenceRetriever:
    """Injected web evidence retrieval service."""

    store: Any
    policy: WebSourceSafetyPolicy = field(default_factory=WebSourceSafetyPolicy)
    approved_citation_ids: frozenset[str] | None = None

    def __post_init__(self) -> None:
        try:
            if type(self.policy) is not WebSourceSafetyPolicy:
                raise WebEvidenceSafetyError()
            if self.approved_citation_ids is not None:
                if not isinstance(self.approved_citation_ids, (frozenset, set)):
                    raise WebEvidenceInputError()
                object.__setattr__(self, "approved_citation_ids", frozenset(self.approved_citation_ids))
        except WebEvidenceRetrievalError:
            raise
        except Exception:
            raise WebEvidenceInputError() from None

    def retrieve(self, request: WebEvidenceRequest) -> WebEvidenceResult:
        return retrieve_web_evidence(
            request=request,
            store=self.store,
            policy=self.policy,
            approved_citation_ids=self.approved_citation_ids,
        )

    def __repr__(self) -> str:
        return "WebEvidenceRetriever()"

    def __str__(self) -> str:
        return "WebEvidenceRetriever()"
