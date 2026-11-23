"""Owner-scoped retrieval boundary over persisted extracted document chunks.

Architectural and safety boundaries:
1. Owner-bound and document-scoped caller-transaction boundary:
   Executes read-only queries against persisted extracted document chunks.
   Callers own transaction lifecycles (never commits, rolls back, or closes
   injected caller sessions).
2. Complete owner isolation:
   Every query strictly scopes by owner_id. Foreign documents and chunks are
   indistinguishable from nonexistent records and raise DocumentChunkRetrievalNotFoundError.
3. Pure immutable projections:
   Returns detached frozen DocumentChunkRetrievalResult and DocumentChunkCitation
   instances with slots and zero ORM leakage.
4. Input bounds, exact types, and pre-SQL validation:
   Strict exact type checking and boundary checks before SQL statement
   construction. Python bool is rejected where int, str, or UUID is expected.
   Subclasses of int, str, and datetime are strictly rejected.
   Hostile values, prompt injections, and canary strings are never reflected
   in exceptions.
5. Deterministic keyword matching and ranking:
   Untrusted chunk text is treated strictly as passive data and never executed
   or interpreted as instructions. Matches keywords case-insensitively, ranking
   by distinct keyword count, total occurrence count, sequence number, document ID,
   and chunk ID for total deterministic tie-breaking.
6. Keyset and limit bounds with strict context caps:
   Enforces maximum chunk limits and strict context/token/character caps,
   protecting downstream LLM contexts from budget exhaustion.
7. Secret, prompt, and learner blob protection:
   Does not store, expose, or return raw storage paths, learner state blobs,
   prompts, bearer tokens, credentials, or raw tracebacks.
"""

from __future__ import annotations

from collections.abc import Callable, Sequence
from dataclasses import dataclass
from datetime import datetime, timezone
import math
import re
from typing import Any, Final, Optional, Union
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.orm import Session, sessionmaker

from saraswati_db.models import Document, DocumentChunk

__all__ = [
    "DEFAULT_LIMIT",
    "DEFAULT_MAX_TOTAL_CHARS",
    "DEFAULT_MAX_TOTAL_TOKENS",
    "DOCUMENT_NOT_FOUND_MESSAGE",
    "DOCUMENT_RETRIEVAL_ERROR_MESSAGE",
    "DocumentChunkCitation",
    "DocumentChunkRetrievalError",
    "DocumentChunkRetrievalNotFoundError",
    "DocumentChunkRetrievalRequest",
    "DocumentChunkRetrievalResult",
    "DocumentChunkRetrievalService",
    "DocumentChunkRetrievalValidationError",
    "DocumentChunkRetriever",
    "ERROR_DOCUMENT_NOT_FOUND",
    "ERROR_INVALID_AFTER_ID",
    "ERROR_INVALID_AFTER_SEQUENCE",
    "ERROR_INVALID_DOCUMENT_ID",
    "ERROR_INVALID_LIMIT",
    "ERROR_INVALID_MAX_TOTAL_CHARS",
    "ERROR_INVALID_MAX_TOTAL_TOKENS",
    "ERROR_INVALID_OWNER_ID",
    "ERROR_INVALID_QUERY",
    "ERROR_INVALID_REQUEST",
    "ERROR_INVALID_TIMESTAMP",
    "ExtractedChunkCitation",
    "MAX_CHUNK_TEXT_CHARS",
    "MAX_KEYWORDS_COUNT",
    "MAX_KEYWORD_LEN",
    "MAX_LIMIT",
    "MAX_QUERY_LEN",
    "MAX_SCAN_CHUNKS",
    "MAX_TOTAL_CHARS_CAP",
    "MAX_TOTAL_TOKENS_CAP",
    "MIN_LIMIT",
    "RetrievedChunk",
    "RetrievedChunkCitation",
    "RetrievedDocumentChunk",
    "estimate_text_tokens",
    "retrieve_document_chunks",
]

# =============================================================================
# Limits and Constants
# =============================================================================

MIN_LIMIT: Final[int] = 1
DEFAULT_LIMIT: Final[int] = 10
MAX_LIMIT: Final[int] = 100

DEFAULT_MAX_TOTAL_CHARS: Final[int] = 32768
MAX_TOTAL_CHARS_CAP: Final[int] = 65536

DEFAULT_MAX_TOTAL_TOKENS: Final[int] = 8192
MAX_TOTAL_TOKENS_CAP: Final[int] = 16384

MAX_QUERY_LEN: Final[int] = 1024
MAX_KEYWORD_LEN: Final[int] = 128
MAX_KEYWORDS_COUNT: Final[int] = 32

MAX_CHUNK_TEXT_CHARS: Final[int] = 65536
MAX_SCAN_CHUNKS: Final[int] = 500

DOCUMENT_RETRIEVAL_ERROR_MESSAGE: Final[str] = "Invalid document retrieval request"
DOCUMENT_NOT_FOUND_MESSAGE: Final[str] = "Document not found"

ERROR_INVALID_REQUEST: Final[str] = "Invalid document retrieval request"
ERROR_DOCUMENT_NOT_FOUND: Final[str] = "Document not found"
ERROR_INVALID_OWNER_ID: Final[str] = "Invalid owner id"
ERROR_INVALID_DOCUMENT_ID: Final[str] = "Invalid document id"
ERROR_INVALID_QUERY: Final[str] = "Invalid query"
ERROR_INVALID_LIMIT: Final[str] = "Invalid limit"
ERROR_INVALID_MAX_TOTAL_CHARS: Final[str] = "Invalid max total chars"
ERROR_INVALID_MAX_TOTAL_TOKENS: Final[str] = "Invalid max total tokens"
ERROR_INVALID_AFTER_ID: Final[str] = "Invalid after id"
ERROR_INVALID_AFTER_SEQUENCE: Final[str] = "Invalid after sequence"
ERROR_INVALID_TIMESTAMP: Final[str] = "Invalid timestamp"

ALLOWED_ERROR_MESSAGES: Final[frozenset[str]] = frozenset({
    ERROR_INVALID_REQUEST,
    ERROR_DOCUMENT_NOT_FOUND,
    ERROR_INVALID_OWNER_ID,
    ERROR_INVALID_DOCUMENT_ID,
    ERROR_INVALID_QUERY,
    ERROR_INVALID_LIMIT,
    ERROR_INVALID_MAX_TOTAL_CHARS,
    ERROR_INVALID_MAX_TOTAL_TOKENS,
    ERROR_INVALID_AFTER_ID,
    ERROR_INVALID_AFTER_SEQUENCE,
    ERROR_INVALID_TIMESTAMP,
})

_WORD_REGEX: Final[re.Pattern[str]] = re.compile(r"[\w.-]+", re.UNICODE)


# =============================================================================
# Exceptions
# =============================================================================

class DocumentChunkRetrievalError(ValueError):
    """Base exception for document chunk retrieval.

    Constructor ignores caller-supplied arguments so hostile values, canaries,
    or prompt injections cannot be reflected.
    """

    def __init__(self, message: str = ERROR_INVALID_REQUEST, *args: object, **kwargs: object) -> None:
        safe_msg = (
            message
            if type(message) is str and message in ALLOWED_ERROR_MESSAGES
            else ERROR_INVALID_REQUEST
        )
        super().__init__(safe_msg)
        self.__cause__ = None
        self.__context__ = None

    def __str__(self) -> str:
        return self.args[0] if self.args else ERROR_INVALID_REQUEST

    def __repr__(self) -> str:
        msg = self.args[0] if self.args else ERROR_INVALID_REQUEST
        return f"{self.__class__.__name__}({msg!r})"


class DocumentChunkRetrievalValidationError(DocumentChunkRetrievalError):
    """Raised when retrieval parameters fail validation or boundary rules."""


class DocumentChunkRetrievalNotFoundError(DocumentChunkRetrievalError):
    """Raised when an owner-scoped document or chunk is not found or inaccessible."""

    def __init__(self, message: str = ERROR_DOCUMENT_NOT_FOUND, *args: object, **kwargs: object) -> None:
        super().__init__(ERROR_DOCUMENT_NOT_FOUND)


# =============================================================================
# Validation Helpers
# =============================================================================

def _validate_uuid(val: Any, error_msg: str) -> UUID:
    """Validate and return UUID instance, strictly rejecting bool and malformed values."""
    if isinstance(val, bool):
        raise DocumentChunkRetrievalValidationError(error_msg)
    if isinstance(val, UUID):
        return val
    if type(val) is str:
        try:
            return UUID(val)
        except Exception:
            raise DocumentChunkRetrievalValidationError(error_msg) from None
    raise DocumentChunkRetrievalValidationError(error_msg)


def _validate_exact_int(
    val: Any,
    *,
    min_val: int,
    max_val: int,
    error_msg: str,
) -> int:
    """Validate exact builtin int within inclusive bounds, strictly rejecting bool and subclasses."""
    if type(val) is not int or isinstance(val, bool):
        raise DocumentChunkRetrievalValidationError(error_msg)
    if not (min_val <= val <= max_val):
        raise DocumentChunkRetrievalValidationError(error_msg)
    return val


def _validate_timestamp(val: Any) -> Optional[datetime]:
    """Validate timezone-aware datetime instance, strictly rejecting subclasses and naive values.

    Guards hostile timezone callbacks and returns normalized UTC datetime with from None.
    """
    if val is None:
        return None
    if type(val) is not datetime or isinstance(val, bool):
        raise DocumentChunkRetrievalValidationError(ERROR_INVALID_TIMESTAMP)
    try:
        if val.tzinfo is None:
            raise DocumentChunkRetrievalValidationError(ERROR_INVALID_TIMESTAMP)
        offset = val.utcoffset()
        if offset is None:
            raise DocumentChunkRetrievalValidationError(ERROR_INVALID_TIMESTAMP)
        return (val.replace(tzinfo=None) - offset).replace(tzinfo=timezone.utc, fold=0)
    except DocumentChunkRetrievalValidationError:
        raise
    except (KeyboardInterrupt, SystemExit):
        raise
    except BaseException:
        raise DocumentChunkRetrievalValidationError(ERROR_INVALID_TIMESTAMP) from None


def _validate_and_extract_keywords(
    query: Optional[str],
    keywords: Optional[Union[Sequence[str], tuple[str, ...]]],
) -> tuple[str, ...]:
    """Validate and extract deterministic keyword set from query or keyword sequence."""
    collected: list[str] = []

    if query is not None:
        if type(query) is not str or isinstance(query, bool):
            raise DocumentChunkRetrievalValidationError(ERROR_INVALID_QUERY)
        if not query or len(query) > MAX_QUERY_LEN:
            raise DocumentChunkRetrievalValidationError(ERROR_INVALID_QUERY)
        if not query.strip():
            raise DocumentChunkRetrievalValidationError(ERROR_INVALID_QUERY)
        if "\x00" in query:
            raise DocumentChunkRetrievalValidationError(ERROR_INVALID_QUERY)
        if any(ord(c) < 0x20 and c not in "\t\n\r" for c in query):
            raise DocumentChunkRetrievalValidationError(ERROR_INVALID_QUERY)

        q_lower = query.lower()
        parts = q_lower.split()
        for part in parts:
            cleaned = part.strip(" .,;:!?'\"()[]{}<>`")
            if cleaned and len(cleaned) <= MAX_KEYWORD_LEN:
                collected.append(cleaned)

    if keywords is not None:
        if not isinstance(keywords, (list, tuple)) or isinstance(keywords, (bool, str, bytes)):
            raise DocumentChunkRetrievalValidationError(ERROR_INVALID_QUERY)
        for kw in keywords:
            if type(kw) is not str or isinstance(kw, bool):
                raise DocumentChunkRetrievalValidationError(ERROR_INVALID_QUERY)
            if not kw or len(kw) > MAX_KEYWORD_LEN:
                raise DocumentChunkRetrievalValidationError(ERROR_INVALID_QUERY)
            if not kw.strip():
                raise DocumentChunkRetrievalValidationError(ERROR_INVALID_QUERY)
            if "\x00" in kw:
                raise DocumentChunkRetrievalValidationError(ERROR_INVALID_QUERY)
            if any(ord(c) < 0x20 and c not in "\t\n\r" for c in kw):
                raise DocumentChunkRetrievalValidationError(ERROR_INVALID_QUERY)
            collected.append(kw.lower().strip())

    # Deduplicate deterministically preserving first occurrence order
    deduped = tuple(dict.fromkeys(collected))
    if len(deduped) > MAX_KEYWORDS_COUNT:
        deduped = deduped[:MAX_KEYWORDS_COUNT]

    return deduped


def estimate_text_tokens(text: str) -> int:
    """Deterministically estimate token count for bounded chunk text.

    Uses integer arithmetic: max(word_count, ceil(char_count / 4.0)).
    """
    if not text:
        return 0
    words = len(text.split())
    char_tokens = (len(text) + 3) // 4
    return max(words, char_tokens, 1)


# =============================================================================
# Frozen Slotted DTOs
# =============================================================================

@dataclass(frozen=True, slots=True)
class DocumentChunkCitation:
    """Immutable projected citation locator for a retrieved document chunk."""

    id: UUID
    document_id: UUID
    citation_id: str
    sequence_number: int
    text: str
    page_number: Optional[int] = None
    section: Optional[str] = None
    start_char: Optional[int] = None
    end_char: Optional[int] = None
    match_count: int = 0
    matched_keywords: tuple[str, ...] = ()

    @property
    def chunk_id(self) -> UUID:
        """Alias for chunk identifier."""
        return self.id

    @property
    def chunk_index(self) -> int:
        """Alias for sequence_number."""
        return self.sequence_number

    @property
    def sequence(self) -> int:
        """Alias for sequence_number."""
        return self.sequence_number

    @property
    def text_content(self) -> str:
        """Alias for text."""
        return self.text


RetrievedChunkCitation = DocumentChunkCitation
ExtractedChunkCitation = DocumentChunkCitation
RetrievedDocumentChunk = DocumentChunkCitation
RetrievedChunk = DocumentChunkCitation


@dataclass(frozen=True, slots=True)
class DocumentChunkRetrievalRequest:
    """Immutable request specification for owner-scoped chunk retrieval."""

    owner_id: UUID | str
    query: Optional[str] = None
    document_id: Optional[UUID | str] = None
    limit: int = DEFAULT_LIMIT
    after_id: Optional[UUID | str] = None
    after_sequence: Optional[int] = None
    max_total_chars: int = DEFAULT_MAX_TOTAL_CHARS
    max_total_tokens: int = DEFAULT_MAX_TOTAL_TOKENS
    keywords: Optional[tuple[str, ...]] = None
    min_keyword_matches: int = 1
    as_of: Optional[datetime] = None

    def __post_init__(self) -> None:
        valid_owner = _validate_uuid(self.owner_id, ERROR_INVALID_OWNER_ID)
        object.__setattr__(self, "owner_id", valid_owner)

        if self.document_id is not None:
            valid_doc = _validate_uuid(self.document_id, ERROR_INVALID_DOCUMENT_ID)
            object.__setattr__(self, "document_id", valid_doc)

        if self.after_id is not None:
            valid_after_id = _validate_uuid(self.after_id, ERROR_INVALID_AFTER_ID)
            object.__setattr__(self, "after_id", valid_after_id)

        if self.after_sequence is not None:
            valid_after_seq = _validate_exact_int(
                self.after_sequence,
                min_val=0,
                max_val=1000000,
                error_msg=ERROR_INVALID_AFTER_SEQUENCE,
            )
            object.__setattr__(self, "after_sequence", valid_after_seq)

        valid_limit = _validate_exact_int(
            self.limit,
            min_val=MIN_LIMIT,
            max_val=MAX_LIMIT,
            error_msg=ERROR_INVALID_LIMIT,
        )
        object.__setattr__(self, "limit", valid_limit)

        valid_chars = _validate_exact_int(
            self.max_total_chars,
            min_val=1,
            max_val=MAX_TOTAL_CHARS_CAP,
            error_msg=ERROR_INVALID_MAX_TOTAL_CHARS,
        )
        object.__setattr__(self, "max_total_chars", valid_chars)

        valid_tokens = _validate_exact_int(
            self.max_total_tokens,
            min_val=1,
            max_val=MAX_TOTAL_TOKENS_CAP,
            error_msg=ERROR_INVALID_MAX_TOTAL_TOKENS,
        )
        object.__setattr__(self, "max_total_tokens", valid_tokens)

        valid_min_matches = _validate_exact_int(
            self.min_keyword_matches,
            min_val=1,
            max_val=100,
            error_msg=ERROR_INVALID_REQUEST,
        )
        object.__setattr__(self, "min_keyword_matches", valid_min_matches)

        if self.as_of is not None:
            valid_ts = _validate_timestamp(self.as_of)
            object.__setattr__(self, "as_of", valid_ts)

        # Validate query and keywords
        extracted = _validate_and_extract_keywords(self.query, self.keywords)
        if (self.query is not None or self.keywords is not None) and not extracted:
            raise DocumentChunkRetrievalValidationError(ERROR_INVALID_QUERY)


@dataclass(frozen=True, slots=True)
class DocumentChunkRetrievalResult:
    """Immutable result collection of retrieved document chunks and context usage metrics."""

    items: tuple[DocumentChunkCitation, ...]
    total_chars: int
    estimated_tokens: int
    has_more: bool = False
    next_after_id: Optional[UUID] = None
    next_after_sequence: Optional[int] = None

    @property
    def chunks(self) -> tuple[DocumentChunkCitation, ...]:
        """Alias for items tuple."""
        return self.items

    @property
    def citations(self) -> tuple[DocumentChunkCitation, ...]:
        """Alias for items tuple."""
        return self.items

    @property
    def total_chunks(self) -> int:
        """Return the number of retrieved chunk citations."""
        return len(self.items)

    def __len__(self) -> int:
        return len(self.items)

    def __iter__(self):
        return iter(self.items)

    def __getitem__(self, index: int) -> DocumentChunkCitation:
        return self.items[index]


# =============================================================================
# Retrieval Boundary Implementation
# =============================================================================

class DocumentChunkRetriever:
    """Injected owner-scoped retrieval boundary over persisted extracted document chunks.

    Enforces:
    - Pre-SQL validation of all request inputs
    - Complete owner isolation
    - Deterministic keyword matching and tie-breaking over untrusted text
    - Keyset and limit bounds
    - Strict character and token output caps
    - Preservation of stable citation IDs and locators
    - Protection against prompt execution, learner blobs, and storage paths
    - Caller-owned transaction lifecycle
    """

    def __init__(
        self,
        session: Session | None = None,
        *,
        session_factory: Callable[[], Session] | sessionmaker[Session] | None = None,
        owner_id: UUID | str | None = None,
        document_id: UUID | str | None = None,
        default_limit: int = DEFAULT_LIMIT,
        default_max_total_chars: int = DEFAULT_MAX_TOTAL_CHARS,
        default_max_total_tokens: int = DEFAULT_MAX_TOTAL_TOKENS,
    ) -> None:
        self.session = session
        self.session_factory = session_factory
        self.owner_id: Optional[UUID] = (
            _validate_uuid(owner_id, ERROR_INVALID_OWNER_ID) if owner_id is not None else None
        )
        self.document_id: Optional[UUID] = (
            _validate_uuid(document_id, ERROR_INVALID_DOCUMENT_ID) if document_id is not None else None
        )
        self.default_limit = _validate_exact_int(
            default_limit,
            min_val=MIN_LIMIT,
            max_val=MAX_LIMIT,
            error_msg=ERROR_INVALID_LIMIT,
        )
        self.default_max_total_chars = _validate_exact_int(
            default_max_total_chars,
            min_val=1,
            max_val=MAX_TOTAL_CHARS_CAP,
            error_msg=ERROR_INVALID_MAX_TOTAL_CHARS,
        )
        self.default_max_total_tokens = _validate_exact_int(
            default_max_total_tokens,
            min_val=1,
            max_val=MAX_TOTAL_TOKENS_CAP,
            error_msg=ERROR_INVALID_MAX_TOTAL_TOKENS,
        )

    def _resolve_session(self) -> tuple[Session, bool]:
        """Resolve active session or create new session from injected factory."""
        if self.session is not None:
            return self.session, False
        if self.session_factory is not None:
            return self.session_factory(), True
        raise DocumentChunkRetrievalError("Session or session factory required")

    def retrieve(
        self,
        request: DocumentChunkRetrievalRequest,
    ) -> DocumentChunkRetrievalResult:
        """Execute owner-scoped chunk retrieval for the supplied request.

        Performs full input validation before executing any database statement.
        Caller retains full ownership of database transactions.
        """
        # Pre-SQL validation: validate request type and boundaries
        if not isinstance(request, DocumentChunkRetrievalRequest) or isinstance(request, bool):
            raise DocumentChunkRetrievalValidationError(ERROR_INVALID_REQUEST)

        # Validate owner scoping
        req_owner = _validate_uuid(request.owner_id, ERROR_INVALID_OWNER_ID)
        if self.owner_id is not None and req_owner != self.owner_id:
            raise DocumentChunkRetrievalNotFoundError(ERROR_DOCUMENT_NOT_FOUND)
        resolved_owner = req_owner

        # Validate document scoping
        resolved_doc: Optional[UUID] = None
        if self.document_id is not None:
            if request.document_id is not None:
                req_doc = _validate_uuid(request.document_id, ERROR_INVALID_DOCUMENT_ID)
                if req_doc != self.document_id:
                    raise DocumentChunkRetrievalNotFoundError(ERROR_DOCUMENT_NOT_FOUND)
            resolved_doc = self.document_id
        elif request.document_id is not None:
            resolved_doc = _validate_uuid(request.document_id, ERROR_INVALID_DOCUMENT_ID)

        # Validate limits and caps
        limit = _validate_exact_int(
            request.limit,
            min_val=MIN_LIMIT,
            max_val=MAX_LIMIT,
            error_msg=ERROR_INVALID_LIMIT,
        )
        max_chars = _validate_exact_int(
            request.max_total_chars,
            min_val=1,
            max_val=MAX_TOTAL_CHARS_CAP,
            error_msg=ERROR_INVALID_MAX_TOTAL_CHARS,
        )
        max_tokens = _validate_exact_int(
            request.max_total_tokens,
            min_val=1,
            max_val=MAX_TOTAL_TOKENS_CAP,
            error_msg=ERROR_INVALID_MAX_TOTAL_TOKENS,
        )

        after_id: Optional[UUID] = (
            _validate_uuid(request.after_id, ERROR_INVALID_AFTER_ID)
            if request.after_id is not None
            else None
        )
        after_sequence: Optional[int] = (
            _validate_exact_int(
                request.after_sequence,
                min_val=0,
                max_val=1000000,
                error_msg=ERROR_INVALID_AFTER_SEQUENCE,
            )
            if request.after_sequence is not None
            else None
        )

        keywords = _validate_and_extract_keywords(request.query, request.keywords)
        if (request.query is not None or request.keywords is not None) and not keywords:
            raise DocumentChunkRetrievalValidationError(ERROR_INVALID_QUERY)

        # All validation passed: execute database query with caller-owned transaction
        session, should_close = self._resolve_session()
        try:
            with session.no_autoflush:
                # If document_id is specified, verify existence and ownership
                if resolved_doc is not None:
                    doc_stmt = select(Document.id).where(
                        Document.owner_id == resolved_owner,
                        Document.id == resolved_doc,
                    )
                    if session.execute(doc_stmt).scalar_one_or_none() is None:
                        raise DocumentChunkRetrievalNotFoundError(ERROR_DOCUMENT_NOT_FOUND)

                # Fetch candidate chunks scoped strictly by owner_id and optional document_id
                stmt = select(DocumentChunk).where(DocumentChunk.owner_id == resolved_owner)
                if resolved_doc is not None:
                    stmt = stmt.where(DocumentChunk.document_id == resolved_doc)

                if after_sequence is not None:
                    stmt = stmt.where(DocumentChunk.sequence_number > after_sequence)
                elif after_id is not None:
                    stmt = stmt.where(DocumentChunk.id > after_id)

                if request.as_of is not None:
                    stmt = stmt.where(DocumentChunk.created_at <= request.as_of)

                stmt = stmt.order_by(DocumentChunk.sequence_number.asc(), DocumentChunk.id.asc())
                stmt = stmt.limit(MAX_SCAN_CHUNKS)

                db_chunks = session.execute(stmt).scalars().all()
        finally:
            if should_close:
                session.close()

        # Deterministic keyword matching and scoring over candidate chunks
        candidates: list[tuple[tuple[int, int, int, str, str], DocumentChunkCitation]] = []

        for chunk in db_chunks:
            # Treat chunk text strictly as passive untrusted data
            text = chunk.text
            if not text or len(text) > MAX_CHUNK_TEXT_CHARS:
                continue

            text_lower = text.lower()
            matched_kw: list[str] = []
            total_occurrences = 0

            if keywords:
                for kw in keywords:
                    count = text_lower.count(kw)
                    if count > 0:
                        matched_kw.append(kw)
                        total_occurrences += count

                if len(matched_kw) < request.min_keyword_matches:
                    continue
            else:
                total_occurrences = 1

            citation = DocumentChunkCitation(
                id=chunk.id,
                document_id=chunk.document_id,
                citation_id=chunk.citation_id,
                sequence_number=chunk.sequence_number,
                text=text,
                page_number=chunk.page_number,
                section=chunk.section,
                start_char=chunk.start_char,
                end_char=chunk.end_char,
                match_count=total_occurrences,
                matched_keywords=tuple(matched_kw),
            )

            # Deterministic tie-breaker sort key:
            # 1. Negative distinct matched keywords (higher ranks first)
            # 2. Negative total keyword occurrences (higher ranks first)
            # 3. Sequence number ascending (earlier in document ranks first)
            # 4. Document ID string ascending
            # 5. Chunk ID string ascending
            sort_key = (
                -len(matched_kw),
                -total_occurrences,
                chunk.sequence_number,
                str(chunk.document_id),
                str(chunk.id),
            )
            candidates.append((sort_key, citation))

        # Sort candidates deterministically
        candidates.sort(key=lambda item: item[0])

        # Enforce limit, max_total_chars, and max_total_tokens caps
        selected_citations: list[DocumentChunkCitation] = []
        total_chars = 0
        total_tokens = 0
        has_more = False

        for _, citation in candidates:
            if len(selected_citations) >= limit:
                has_more = True
                break

            chunk_chars = len(citation.text)
            chunk_tokens = estimate_text_tokens(citation.text)

            if total_chars + chunk_chars > max_chars:
                has_more = True
                break
            if total_tokens + chunk_tokens > max_tokens:
                has_more = True
                break

            selected_citations.append(citation)
            total_chars += chunk_chars
            total_tokens += chunk_tokens

        if not has_more and len(candidates) > len(selected_citations):
            has_more = True

        next_after_id: Optional[UUID] = (
            selected_citations[-1].id if selected_citations else None
        )
        next_after_sequence: Optional[int] = (
            selected_citations[-1].sequence_number if selected_citations else None
        )

        return DocumentChunkRetrievalResult(
            items=tuple(selected_citations),
            total_chars=total_chars,
            estimated_tokens=total_tokens,
            has_more=has_more,
            next_after_id=next_after_id,
            next_after_sequence=next_after_sequence,
        )

    def retrieve_chunks(
        self,
        query: Optional[str] = None,
        *,
        owner_id: Optional[UUID | str] = None,
        document_id: Optional[UUID | str] = None,
        limit: int = DEFAULT_LIMIT,
        max_total_chars: int = DEFAULT_MAX_TOTAL_CHARS,
        max_total_tokens: int = DEFAULT_MAX_TOTAL_TOKENS,
        after_id: Optional[UUID | str] = None,
        after_sequence: Optional[int] = None,
        keywords: Optional[tuple[str, ...]] = None,
        min_keyword_matches: int = 1,
        as_of: Optional[datetime] = None,
    ) -> DocumentChunkRetrievalResult:
        """Convenience method constructing request and executing retrieval."""
        effective_owner = owner_id if owner_id is not None else self.owner_id
        if effective_owner is None:
            raise DocumentChunkRetrievalValidationError(ERROR_INVALID_OWNER_ID)
        effective_doc = document_id if document_id is not None else self.document_id

        req = DocumentChunkRetrievalRequest(
            owner_id=effective_owner,
            query=query,
            document_id=effective_doc,
            limit=limit,
            after_id=after_id,
            after_sequence=after_sequence,
            max_total_chars=max_total_chars,
            max_total_tokens=max_total_tokens,
            keywords=keywords,
            min_keyword_matches=min_keyword_matches,
            as_of=as_of,
        )
        return self.retrieve(req)


DocumentChunkRetrievalService = DocumentChunkRetriever


def retrieve_document_chunks(
    session_or_factory: Session | Callable[[], Session] | sessionmaker[Session],
    request: DocumentChunkRetrievalRequest,
) -> DocumentChunkRetrievalResult:
    """Convenience function executing chunk retrieval over supplied session or factory."""
    if isinstance(session_or_factory, Session):
        retriever = DocumentChunkRetriever(session=session_or_factory)
    else:
        retriever = DocumentChunkRetriever(session_factory=session_or_factory)
    return retriever.retrieve(request)
