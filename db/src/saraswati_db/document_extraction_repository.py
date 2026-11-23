"""PostgreSQL-backed owner-scoped persistence repository for document extraction jobs and chunks.

Architectural and safety boundaries:
1. Owner-bound and document-scoped caller-transaction repository:
   Callers manage transaction lifecycle (commit, rollback, close). The repository
   flushes to validate state against database constraints, but never commits,
   rolls back, or closes the database session.
2. Complete owner isolation:
   Every query strictly scopes by owner_id. Foreign jobs and chunks are
   indistinguishable from nonexistent records and always raise DocumentExtractionNotFoundError.
3. Pure immutable projections:
   Returns detached frozen DocumentExtractionJobSnapshot and DocumentChunkSnapshot
   instances with zero ORM leakage. Nested metadata is deepcopied, and timestamps
   are normalized to timezone-aware UTC.
4. Input bounds, exact types, and pre-SQL validation:
   Strict exact type checking and boundary checks before SQL statement
   construction. Python bool is rejected where int, str, or UUID is expected.
   Constant and redacted error messages ensure untrusted inputs, malicious
   payloads, or potential secrets are never reflected in exceptions.
5. Closed finite statuses and legal lifecycle transitions:
   Statuses: queued, running, completed, failed, cancelled.
   Enforces legal state transitions and strictly forbids post-terminal mutation.
6. Immutable extracted chunks:
   Extracted chunks have deterministic sequence, bounded non-empty text,
   separate locator fields (page, section, character offsets), stable citation_id,
   and uniqueness preventing duplicate sequence or citation within a job.
   Source locators are kept separate from text, and storage paths are never exposed.
7. Secret, prompt, and learner blob protection:
   Does not store document bytes, prompts, bearer/session tokens, credentials,
   storage paths, raw tracebacks, or learner payloads.
"""

from __future__ import annotations

import copy
from dataclasses import dataclass
from datetime import datetime, timezone
import json
import math
import re
from typing import Any, Final, Optional, Sequence, Union
from uuid import UUID
import uuid

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from saraswati_db.models import (
    Document,
    DocumentChunk,
    DocumentExtractionJob,
    DocumentExtractionJobStatus,
)

__all__ = [
    "DEFAULT_LIST_LIMIT",
    "DocumentChunkInput",
    "DocumentChunkSnapshot",
    "DocumentExtractionDuplicateError",
    "DocumentExtractionJobSnapshot",
    "DocumentExtractionJobStatus",
    "DocumentExtractionNotFoundError",
    "DocumentExtractionRepository",
    "DocumentExtractionRepositoryError",
    "DocumentExtractionStateError",
    "DocumentExtractionValidationError",
    "ERROR_CHUNK_NOT_FOUND",
    "ERROR_DOCUMENT_NOT_FOUND",
    "ERROR_DUPLICATE_CITATION",
    "ERROR_DUPLICATE_JOB",
    "ERROR_DUPLICATE_SEQUENCE",
    "ERROR_INVALID_ATTEMPTS",
    "ERROR_INVALID_CHAR_LOCATORS",
    "ERROR_INVALID_CHUNK_ID",
    "ERROR_INVALID_CHUNK_TEXT",
    "ERROR_INVALID_CITATION_ID",
    "ERROR_INVALID_DOCUMENT_ID",
    "ERROR_INVALID_JOB_ID",
    "ERROR_INVALID_LIMIT",
    "ERROR_INVALID_METADATA",
    "ERROR_INVALID_OWNER_ID",
    "ERROR_INVALID_PAGE_NUMBER",
    "ERROR_INVALID_SECTION",
    "ERROR_INVALID_SEQUENCE_NUMBER",
    "ERROR_INVALID_STATE_TRANSITION",
    "ERROR_INVALID_STATUS",
    "ERROR_INVALID_TIMESTAMP",
    "ERROR_JOB_NOT_FOUND",
    "ERROR_TERMINAL_JOB_IMMUTABLE",
    "ExtractedChunkSnapshot",
    "ExtractedDocumentChunkSnapshot",
    "LEGAL_TRANSITIONS",
    "MAX_CHUNK_TEXT_CHARS",
    "MAX_ERROR_CODE_LEN",
    "MAX_LIST_LIMIT",
    "MAX_METADATA_SIZE_BYTES",
    "MAX_METADATA_STRING_LEN",
    "MIN_LIST_LIMIT",
    "TERMINAL_STATUSES",
    "VALID_STATUSES",
]

# =============================================================================
# Closed Sets and Lifecycle Transitions
# =============================================================================

VALID_STATUSES: Final[frozenset[str]] = frozenset(
    {s.value for s in DocumentExtractionJobStatus}
)

TERMINAL_STATUSES: Final[frozenset[str]] = frozenset(
    {
        DocumentExtractionJobStatus.COMPLETED.value,
        DocumentExtractionJobStatus.FAILED.value,
        DocumentExtractionJobStatus.CANCELLED.value,
    }
)

LEGAL_TRANSITIONS: Final[dict[str, frozenset[str]]] = {
    DocumentExtractionJobStatus.QUEUED.value: frozenset(
        {
            DocumentExtractionJobStatus.RUNNING.value,
            DocumentExtractionJobStatus.CANCELLED.value,
        }
    ),
    DocumentExtractionJobStatus.RUNNING.value: frozenset(
        {
            DocumentExtractionJobStatus.COMPLETED.value,
            DocumentExtractionJobStatus.FAILED.value,
            DocumentExtractionJobStatus.CANCELLED.value,
        }
    ),
    DocumentExtractionJobStatus.COMPLETED.value: frozenset(),
    DocumentExtractionJobStatus.FAILED.value: frozenset(),
    DocumentExtractionJobStatus.CANCELLED.value: frozenset(),
}

# =============================================================================
# Limits and Constants
# =============================================================================

MIN_LIST_LIMIT: Final[int] = 1
DEFAULT_LIST_LIMIT: Final[int] = 50
MAX_LIST_LIMIT: Final[int] = 500

MAX_CHUNK_TEXT_CHARS: Final[int] = 65536
MAX_METADATA_SIZE_BYTES: Final[int] = 65536
MAX_METADATA_STRING_LEN: Final[int] = 4096
MAX_METADATA_DEPTH: Final[int] = 10
MAX_ERROR_CODE_LEN: Final[int] = 64
MAX_SECTION_LEN: Final[int] = 500
MAX_CITATION_ID_LEN: Final[int] = 255

_ERROR_CODE_REGEX: Final[re.Pattern[str]] = re.compile(r"^[a-z0-9_.-]{1,64}$")
_BEARER_TOKEN_REGEX: Final[re.Pattern[str]] = re.compile(r"(?i)\bbearer\s+[a-z0-9_.-]+")
_JWT_PATTERN_REGEX: Final[re.Pattern[str]] = re.compile(r"eyJ[a-zA-Z0-9_-]{10,}\.eyJ[a-zA-Z0-9_-]{10,}")

FORBIDDEN_METADATA_EXACT_KEYS: Final[frozenset[str]] = frozenset(
    {
        "prompt",
        "prompts",
        "system_prompt",
        "user_prompt",
        "token",
        "tokens",
        "bearer",
        "bearer_token",
        "session_token",
        "auth_token",
        "access_token",
        "api_key",
        "password",
        "secret",
        "credentials",
        "credential",
        "raw_error",
        "traceback",
        "stack_trace",
        "exception",
        "learner_payload",
        "learner_state",
        "learner_blob",
        "payload",
        "storage_path",
        "storage_key",
        "raw_bytes",
        "bytes",
        "blob",
        "file_path",
        "path",
    }
)

ALLOWED_CHUNK_INPUT_KEYS: Final[frozenset[str]] = frozenset(
    {
        "sequence_number",
        "chunk_index",
        "sequence",
        "text",
        "text_content",
        "citation_id",
        "page_number",
        "page",
        "section",
        "section_heading",
        "section_title",
        "start_char",
        "end_char",
    }
)

FORBIDDEN_KEY_SUBSTRINGS: Final[tuple[str, ...]] = (
    "prompt",
    "credential",
    "bearer",
)

FORBIDDEN_KEY_SUFFIXES: Final[tuple[str, ...]] = (
    "_token",
    "_secret",
    "_password",
    "_key",
)

# Constant error message strings (caller inputs are NEVER reflected)
ERROR_JOB_NOT_FOUND: Final[str] = "Extraction job not found"
ERROR_CHUNK_NOT_FOUND: Final[str] = "Document chunk not found"
ERROR_DOCUMENT_NOT_FOUND: Final[str] = "Document not found"
ERROR_INVALID_OWNER_ID: Final[str] = "Invalid owner id"
ERROR_INVALID_DOCUMENT_ID: Final[str] = "Invalid document id"
ERROR_INVALID_JOB_ID: Final[str] = "Invalid job id"
ERROR_INVALID_CHUNK_ID: Final[str] = "Invalid chunk id"
ERROR_INVALID_STATUS: Final[str] = "Invalid status"
ERROR_INVALID_STATE_TRANSITION: Final[str] = "Invalid extraction job state transition"
ERROR_TERMINAL_JOB_IMMUTABLE: Final[str] = "Cannot mutate job in terminal state"
ERROR_DUPLICATE_JOB: Final[str] = "Extraction job already exists"
ERROR_DUPLICATE_SEQUENCE: Final[str] = "Duplicate chunk sequence number within job"
ERROR_DUPLICATE_CITATION: Final[str] = "Duplicate citation id within job"
ERROR_INVALID_METADATA: Final[str] = "Invalid metadata"
ERROR_INVALID_LIMIT: Final[str] = "limit must be an integer between 1 and 500"
ERROR_INVALID_ATTEMPTS: Final[str] = "Invalid attempts count"
ERROR_INVALID_SEQUENCE_NUMBER: Final[str] = "Invalid chunk sequence number"
ERROR_INVALID_CHUNK_TEXT: Final[str] = "Invalid chunk text"
ERROR_INVALID_PAGE_NUMBER: Final[str] = "Invalid page number"
ERROR_INVALID_SECTION: Final[str] = "Invalid section heading"
ERROR_INVALID_CHAR_LOCATORS: Final[str] = "Invalid character locators"
ERROR_INVALID_CITATION_ID: Final[str] = "Invalid citation id"
ERROR_INVALID_TIMESTAMP: Final[str] = "Invalid timezone-aware datetime"


# =============================================================================
# Exceptions
# =============================================================================

class DocumentExtractionRepositoryError(ValueError):
    """Base exception for all document extraction repository errors."""


class DocumentExtractionNotFoundError(DocumentExtractionRepositoryError):
    """Raised when an extraction job, document, or chunk is not found or inaccessible."""

    def __init__(self, message: str = ERROR_JOB_NOT_FOUND, *args: object, **kwargs: object) -> None:
        allowed = frozenset({
            ERROR_JOB_NOT_FOUND,
            ERROR_CHUNK_NOT_FOUND,
            ERROR_DOCUMENT_NOT_FOUND,
        })
        super().__init__(message if type(message) is str and message in allowed else ERROR_JOB_NOT_FOUND)


class DocumentExtractionValidationError(DocumentExtractionRepositoryError):
    """Raised when input parameters violate types, bounds, or security rules.

    Ignores arbitrary caller-provided text so hostile values cannot be reflected.
    """

    def __init__(self, message: str = "Invalid extraction parameter", *args: object, **kwargs: object) -> None:
        allowed = frozenset({
            "Invalid extraction parameter",
            ERROR_INVALID_OWNER_ID,
            ERROR_INVALID_DOCUMENT_ID,
            ERROR_INVALID_JOB_ID,
            ERROR_INVALID_CHUNK_ID,
            ERROR_INVALID_STATUS,
            ERROR_INVALID_METADATA,
            ERROR_INVALID_LIMIT,
            ERROR_INVALID_ATTEMPTS,
            ERROR_INVALID_SEQUENCE_NUMBER,
            ERROR_INVALID_CHUNK_TEXT,
            ERROR_INVALID_PAGE_NUMBER,
            ERROR_INVALID_SECTION,
            ERROR_INVALID_CHAR_LOCATORS,
            ERROR_INVALID_CITATION_ID,
            ERROR_INVALID_TIMESTAMP,
        })
        super().__init__(message if type(message) is str and message in allowed else "Invalid extraction parameter")


class DocumentExtractionStateError(DocumentExtractionRepositoryError):
    """Raised when an operation violates lifecycle rules or attempts post-terminal mutation."""

    def __init__(self, message: str = ERROR_INVALID_STATE_TRANSITION, *args: object, **kwargs: object) -> None:
        allowed = frozenset({
            ERROR_INVALID_STATE_TRANSITION,
            ERROR_TERMINAL_JOB_IMMUTABLE,
        })
        super().__init__(message if type(message) is str and message in allowed else ERROR_INVALID_STATE_TRANSITION)


class DocumentExtractionDuplicateError(DocumentExtractionRepositoryError):
    """Raised when unique constraint violation occurs (sequence, citation, or job)."""

    def __init__(self, message: str = "Duplicate record detected", *args: object, **kwargs: object) -> None:
        allowed = frozenset({
            "Duplicate record detected",
            ERROR_DUPLICATE_JOB,
            ERROR_DUPLICATE_SEQUENCE,
            ERROR_DUPLICATE_CITATION,
        })
        super().__init__(message if type(message) is str and message in allowed else "Duplicate record detected")


# =============================================================================
# Immutable Snapshot Projections and Inputs
# =============================================================================

@dataclass(frozen=True, slots=True)
class DocumentExtractionJobSnapshot:
    """Detached, immutable projection of a DocumentExtractionJob record."""

    id: UUID
    owner_id: UUID
    document_id: UUID
    status: str
    attempts: int
    max_attempts: int
    total_chunks: int
    metadata: Optional[dict[str, Any]]
    error_code: Optional[str]
    created_at: datetime
    updated_at: datetime
    requested_at: datetime
    started_at: Optional[datetime] = None
    completed_at: Optional[datetime] = None

    @property
    def job_metadata(self) -> Optional[dict[str, Any]]:
        """Alias for metadata dictionary."""
        return self.metadata

    @property
    def chunk_count(self) -> int:
        """Alias for total_chunks counter."""
        return self.total_chunks

    @property
    def is_terminal(self) -> bool:
        """Return True if job is in a terminal status."""
        return self.status in TERMINAL_STATUSES


@dataclass(frozen=True, slots=True)
class DocumentChunkSnapshot:
    """Detached, immutable projection of an extracted DocumentChunk record."""

    id: UUID
    owner_id: UUID
    document_id: UUID
    job_id: UUID
    sequence_number: int
    text: str
    page_number: Optional[int]
    section: Optional[str]
    start_char: Optional[int]
    end_char: Optional[int]
    citation_id: str
    created_at: datetime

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
        """Alias for chunk text content."""
        return self.text


ExtractedChunkSnapshot = DocumentChunkSnapshot
ExtractedDocumentChunkSnapshot = DocumentChunkSnapshot


@dataclass(frozen=True, slots=True)
class DocumentChunkInput:
    """Input specification for recording an extracted chunk."""

    sequence_number: int
    text: str
    citation_id: str
    page_number: Optional[int] = None
    section: Optional[str] = None
    start_char: Optional[int] = None
    end_char: Optional[int] = None


# =============================================================================
# Validation Helpers
# =============================================================================

def _validate_uuid(val: Any, field_name: str) -> UUID:
    """Validate and return UUID instance, rejecting bool and malformed values."""
    if isinstance(val, UUID):
        return val
    if isinstance(val, str) and not isinstance(val, bool):
        try:
            return UUID(val)
        except (ValueError, TypeError, AttributeError):
            pass
    if field_name == "owner_id":
        raise DocumentExtractionValidationError(ERROR_INVALID_OWNER_ID)
    if field_name == "document_id":
        raise DocumentExtractionValidationError(ERROR_INVALID_DOCUMENT_ID)
    if field_name in ("job_id", "after_id"):
        raise DocumentExtractionValidationError(ERROR_INVALID_JOB_ID)
    if field_name == "chunk_id":
        raise DocumentExtractionValidationError(ERROR_INVALID_CHUNK_ID)
    raise DocumentExtractionValidationError(f"Invalid {field_name}")


def _validate_status(status: Any) -> str:
    """Validate status against closed set of lifecycle statuses."""
    if isinstance(status, DocumentExtractionJobStatus):
        return status.value
    if type(status) is not str or status not in VALID_STATUSES:
        raise DocumentExtractionValidationError(ERROR_INVALID_STATUS)
    return status


def _validate_exact_int(
    val: Any,
    field_name: str,
    *,
    min_val: int,
    max_val: int,
    error_msg: str,
) -> int:
    """Validate exact builtin int within inclusive bounds (rejecting bool)."""
    if type(val) is not int or isinstance(val, bool):
        raise DocumentExtractionValidationError(error_msg)
    if not (min_val <= val <= max_val):
        raise DocumentExtractionValidationError(error_msg)
    return val


def _validate_tz_datetime(val: Any, field_name: str) -> Optional[datetime]:
    """Validate optional timezone-aware datetime instance, converted to UTC.

    Hostile custom exceptions raised during timezone extraction are completely redacted.
    """
    if val is None:
        return None
    if not isinstance(val, datetime) or isinstance(val, bool):
        raise DocumentExtractionValidationError(ERROR_INVALID_TIMESTAMP)
    try:
        if val.tzinfo is None:
            raise DocumentExtractionValidationError(ERROR_INVALID_TIMESTAMP)
        offset = val.tzinfo.utcoffset(val)
        if offset is None:
            raise DocumentExtractionValidationError(ERROR_INVALID_TIMESTAMP)
        return val.astimezone(timezone.utc)
    except DocumentExtractionValidationError:
        raise
    except (KeyboardInterrupt, SystemExit):
        raise
    except BaseException:
        raise DocumentExtractionValidationError(ERROR_INVALID_TIMESTAMP) from None


def _validate_error_code(error_code: Any) -> Optional[str]:
    """Validate optional sanitized error code."""
    if error_code is None:
        return None
    if type(error_code) is not str or isinstance(error_code, bool):
        raise DocumentExtractionValidationError("Invalid extraction parameter")
    if not error_code or len(error_code) > MAX_ERROR_CODE_LEN:
        raise DocumentExtractionValidationError("Invalid extraction parameter")
    if not _ERROR_CODE_REGEX.fullmatch(error_code):
        raise DocumentExtractionValidationError("Invalid extraction parameter")
    return error_code


def _validate_metadata_value(val: Any, path: str, depth: int) -> None:
    """Recursively validate JSON metadata values against size, depth, and secret patterns."""
    if depth > MAX_METADATA_DEPTH:
        raise DocumentExtractionValidationError(ERROR_INVALID_METADATA)
    if val is None or isinstance(val, (bool, int)):
        return
    if isinstance(val, float):
        if math.isnan(val) or math.isinf(val):
            raise DocumentExtractionValidationError(ERROR_INVALID_METADATA)
        return
    if isinstance(val, str):
        if len(val) > MAX_METADATA_STRING_LEN:
            raise DocumentExtractionValidationError(ERROR_INVALID_METADATA)
        if _BEARER_TOKEN_REGEX.search(val):
            raise DocumentExtractionValidationError(ERROR_INVALID_METADATA)
        if _JWT_PATTERN_REGEX.search(val):
            raise DocumentExtractionValidationError(ERROR_INVALID_METADATA)
        if "-----BEGIN " in val:
            raise DocumentExtractionValidationError(ERROR_INVALID_METADATA)
        if "Traceback (most recent call last):" in val:
            raise DocumentExtractionValidationError(ERROR_INVALID_METADATA)
        return
    if isinstance(val, list):
        for idx, item in enumerate(val):
            _validate_metadata_value(item, f"{path}[{idx}]", depth + 1)
        return
    if isinstance(val, dict):
        for k, v in val.items():
            _validate_metadata_key(k)
            _validate_metadata_value(v, f"{path}.{k}", depth + 1)
        return
    raise DocumentExtractionValidationError(ERROR_INVALID_METADATA)


def _validate_metadata_key(key: Any) -> None:
    """Validate metadata key name against security rules and bounded length."""
    if type(key) is not str or isinstance(key, bool) or not key:
        raise DocumentExtractionValidationError(ERROR_INVALID_METADATA)
    if len(key) > 64:
        raise DocumentExtractionValidationError(ERROR_INVALID_METADATA)

    k_lower = key.lower()
    if k_lower in FORBIDDEN_METADATA_EXACT_KEYS:
        raise DocumentExtractionValidationError(ERROR_INVALID_METADATA)
    for sub in FORBIDDEN_KEY_SUBSTRINGS:
        if sub in k_lower:
            raise DocumentExtractionValidationError(ERROR_INVALID_METADATA)
    for suffix in FORBIDDEN_KEY_SUFFIXES:
        if k_lower.endswith(suffix):
            raise DocumentExtractionValidationError(ERROR_INVALID_METADATA)


def _validate_metadata(metadata: Any) -> Optional[dict[str, Any]]:
    """Validate metadata dictionary, bounding size and preventing leaks."""
    if metadata is None:
        return None
    if type(metadata) is not dict or isinstance(metadata, bool):
        raise DocumentExtractionValidationError(ERROR_INVALID_METADATA)

    try:
        serialized = json.dumps(metadata)
    except Exception:
        raise DocumentExtractionValidationError(ERROR_INVALID_METADATA) from None

    if len(serialized.encode("utf-8")) > MAX_METADATA_SIZE_BYTES:
        raise DocumentExtractionValidationError(ERROR_INVALID_METADATA)

    for k, v in metadata.items():
        _validate_metadata_key(k)
        _validate_metadata_value(v, k, 1)

    return copy.deepcopy(metadata)


def _validate_chunk_text(text: Any) -> str:
    """Validate chunk text content: non-empty, bounded length, not purely whitespace."""
    if type(text) is not str or isinstance(text, bool):
        raise DocumentExtractionValidationError(ERROR_INVALID_CHUNK_TEXT)
    if not text or len(text) > MAX_CHUNK_TEXT_CHARS:
        raise DocumentExtractionValidationError(ERROR_INVALID_CHUNK_TEXT)
    if not text.strip():
        raise DocumentExtractionValidationError(ERROR_INVALID_CHUNK_TEXT)
    if "\x00" in text:
        raise DocumentExtractionValidationError(ERROR_INVALID_CHUNK_TEXT)
    return text


def _validate_page_number(page_number: Any) -> Optional[int]:
    """Validate optional 1-based page number."""
    if page_number is None:
        return None
    return _validate_exact_int(
        page_number,
        "page_number",
        min_val=1,
        max_val=100000,
        error_msg=ERROR_INVALID_PAGE_NUMBER,
    )


def _validate_section(section: Any) -> Optional[str]:
    """Validate optional section heading."""
    if section is None:
        return None
    if type(section) is not str or isinstance(section, bool):
        raise DocumentExtractionValidationError(ERROR_INVALID_SECTION)
    if not section or len(section) > MAX_SECTION_LEN:
        raise DocumentExtractionValidationError(ERROR_INVALID_SECTION)
    if any(ord(c) < 0x20 and c not in "\t\n\r" for c in section):
        raise DocumentExtractionValidationError(ERROR_INVALID_SECTION)
    return section


def _validate_char_offsets(start_char: Any, end_char: Any) -> tuple[Optional[int], Optional[int]]:
    """Validate character locator offsets."""
    if start_char is None and end_char is None:
        return None, None
    if start_char is None or end_char is None:
        raise DocumentExtractionValidationError(ERROR_INVALID_CHAR_LOCATORS)

    s = _validate_exact_int(
        start_char,
        "start_char",
        min_val=0,
        max_val=10000000,
        error_msg=ERROR_INVALID_CHAR_LOCATORS,
    )
    e = _validate_exact_int(
        end_char,
        "end_char",
        min_val=0,
        max_val=10000000,
        error_msg=ERROR_INVALID_CHAR_LOCATORS,
    )
    if e < s:
        raise DocumentExtractionValidationError(ERROR_INVALID_CHAR_LOCATORS)
    return s, e


def _validate_citation_id(citation_id: Any) -> str:
    """Validate citation ID format."""
    if type(citation_id) is not str or isinstance(citation_id, bool):
        raise DocumentExtractionValidationError(ERROR_INVALID_CITATION_ID)
    if not citation_id or len(citation_id) > MAX_CITATION_ID_LEN:
        raise DocumentExtractionValidationError(ERROR_INVALID_CITATION_ID)
    if any(c.isspace() or ord(c) < 0x20 for c in citation_id):
        raise DocumentExtractionValidationError(ERROR_INVALID_CITATION_ID)
    return citation_id


def _validate_limit(limit: Any) -> int:
    """Validate pagination limit."""
    if type(limit) is not int or isinstance(limit, bool):
        raise DocumentExtractionValidationError(ERROR_INVALID_LIMIT)
    if not (MIN_LIST_LIMIT <= limit <= MAX_LIST_LIMIT):
        raise DocumentExtractionValidationError(ERROR_INVALID_LIMIT)
    return limit


def _job_to_snapshot(job: DocumentExtractionJob) -> DocumentExtractionJobSnapshot:
    """Convert an ORM DocumentExtractionJob model instance into an immutable detached snapshot."""
    def _utc(dt: Optional[datetime]) -> Optional[datetime]:
        if dt is None:
            return None
        if dt.tzinfo is None:
            return dt.replace(tzinfo=timezone.utc)
        return dt.astimezone(timezone.utc)

    return DocumentExtractionJobSnapshot(
        id=job.id,
        owner_id=job.owner_id,
        document_id=job.document_id,
        status=job.status,
        attempts=job.attempts,
        max_attempts=job.max_attempts,
        total_chunks=job.total_chunks,
        metadata=copy.deepcopy(job.job_metadata) if job.job_metadata is not None else None,
        error_code=job.error_code,
        created_at=_utc(job.created_at),  # type: ignore[arg-type]
        updated_at=_utc(job.updated_at),  # type: ignore[arg-type]
        requested_at=_utc(job.requested_at),  # type: ignore[arg-type]
        started_at=_utc(job.started_at),
        completed_at=_utc(job.completed_at),
    )


def _chunk_to_snapshot(chunk: DocumentChunk) -> DocumentChunkSnapshot:
    """Convert an ORM DocumentChunk model instance into an immutable detached snapshot."""
    created_at = chunk.created_at
    if created_at.tzinfo is None:
        created_at = created_at.replace(tzinfo=timezone.utc)
    else:
        created_at = created_at.astimezone(timezone.utc)

    return DocumentChunkSnapshot(
        id=chunk.id,
        owner_id=chunk.owner_id,
        document_id=chunk.document_id,
        job_id=chunk.job_id,
        sequence_number=chunk.sequence_number,
        text=chunk.text,
        page_number=chunk.page_number,
        section=chunk.section,
        start_char=chunk.start_char,
        end_char=chunk.end_char,
        citation_id=chunk.citation_id,
        created_at=created_at,
    )


# =============================================================================
# Document Extraction Repository
# =============================================================================

class DocumentExtractionRepository:
    """PostgreSQL-backed owner-scoped persistence repository for document extraction.

    Provides owner-isolated management for extraction jobs and immutable chunks.
    Preserves caller-owned transaction management (never commits, rolls back, or closes).
    """

    def __init__(
        self,
        session: Session,
        owner_id: UUID | str,
        document_id: Optional[UUID | str] = None,
    ) -> None:
        self.session = session
        self.owner_id = _validate_uuid(owner_id, "owner_id")
        self.document_id: Optional[UUID] = (
            _validate_uuid(document_id, "document_id") if document_id is not None else None
        )

    def _resolve_document_id(self, document_id: Optional[UUID | str]) -> UUID:
        """Resolve document_id from argument or instance binding."""
        if document_id is not None:
            resolved = _validate_uuid(document_id, "document_id")
            if self.document_id is not None and resolved != self.document_id:
                raise DocumentExtractionNotFoundError(ERROR_DOCUMENT_NOT_FOUND)
            return resolved
        if self.document_id is not None:
            return self.document_id
        raise DocumentExtractionValidationError(ERROR_INVALID_DOCUMENT_ID)

    # -------------------------------------------------------------------------
    # Extraction Job APIs
    # -------------------------------------------------------------------------

    def create_job(
        self,
        *,
        document_id: Optional[UUID | str] = None,
        job_id: Optional[UUID | str] = None,
        max_attempts: int = 3,
        metadata: Optional[dict[str, Any]] = None,
        job_metadata: Optional[dict[str, Any]] = None,
        requested_at: Optional[datetime] = None,
    ) -> DocumentExtractionJobSnapshot:
        """Create a new owner-scoped document extraction job in queued status."""
        valid_doc_id = self._resolve_document_id(document_id)
        valid_job_id = _validate_uuid(job_id, "job_id") if job_id is not None else uuid.uuid4()
        valid_max_attempts = _validate_exact_int(
            max_attempts,
            "max_attempts",
            min_val=1,
            max_val=100,
            error_msg=ERROR_INVALID_ATTEMPTS,
        )

        meta = metadata if metadata is not None else job_metadata
        valid_metadata = _validate_metadata(meta)
        valid_requested_at = _validate_tz_datetime(requested_at, "requested_at")

        # Verify that document exists and belongs to this owner
        with self.session.no_autoflush:
            doc_stmt = select(Document.id).where(
                Document.owner_id == self.owner_id,
                Document.id == valid_doc_id,
            )
            if self.session.execute(doc_stmt).scalar_one_or_none() is None:
                raise DocumentExtractionNotFoundError(ERROR_DOCUMENT_NOT_FOUND)

        req_time = valid_requested_at if valid_requested_at is not None else datetime.now(timezone.utc)

        job = DocumentExtractionJob(
            id=valid_job_id,
            owner_id=self.owner_id,
            document_id=valid_doc_id,
            status=DocumentExtractionJobStatus.QUEUED.value,
            attempts=0,
            max_attempts=valid_max_attempts,
            total_chunks=0,
            job_metadata=valid_metadata,
            error_code=None,
            requested_at=req_time,
        )
        self.session.add(job)
        try:
            self.session.flush()
        except IntegrityError as exc:
            exc_str = str(exc)
            if (
                "uq_document_extraction_jobs_owner_id_id" in exc_str
                or "pk_document_extraction_jobs" in exc_str
            ):
                raise DocumentExtractionDuplicateError(ERROR_DUPLICATE_JOB) from None
            raise

        return _job_to_snapshot(job)

    create_extraction_job = create_job
    create = create_job

    def get_job(self, job_id: UUID | str) -> DocumentExtractionJobSnapshot:
        """Retrieve an owned extraction job by UUID.

        Raises DocumentExtractionNotFoundError if missing or owned by another user.
        """
        jid = _validate_uuid(job_id, "job_id")
        with self.session.no_autoflush:
            stmt = select(DocumentExtractionJob).where(
                DocumentExtractionJob.owner_id == self.owner_id,
                DocumentExtractionJob.id == jid,
            )
            if self.document_id is not None:
                stmt = stmt.where(DocumentExtractionJob.document_id == self.document_id)
            job = self.session.execute(stmt).scalar_one_or_none()
            if job is None:
                raise DocumentExtractionNotFoundError(ERROR_JOB_NOT_FOUND)
            return _job_to_snapshot(job)

    get_extraction_job = get_job
    get = get_job

    def list_jobs(
        self,
        *,
        document_id: Optional[UUID | str] = None,
        status: Optional[str | DocumentExtractionJobStatus] = None,
        limit: int = DEFAULT_LIST_LIMIT,
        after_id: Optional[UUID | str] = None,
    ) -> tuple[DocumentExtractionJobSnapshot, ...]:
        """List owned extraction jobs using deterministic keyset pagination."""
        lim = _validate_limit(limit)
        with self.session.no_autoflush:
            stmt = select(DocumentExtractionJob).where(
                DocumentExtractionJob.owner_id == self.owner_id
            )
            if self.document_id is not None:
                if document_id is not None:
                    valid_doc = _validate_uuid(document_id, "document_id")
                    if valid_doc != self.document_id:
                        raise DocumentExtractionNotFoundError(ERROR_DOCUMENT_NOT_FOUND)
                stmt = stmt.where(DocumentExtractionJob.document_id == self.document_id)
            elif document_id is not None:
                valid_doc = _validate_uuid(document_id, "document_id")
                stmt = stmt.where(DocumentExtractionJob.document_id == valid_doc)

            if status is not None:
                valid_status = _validate_status(status)
                stmt = stmt.where(DocumentExtractionJob.status == valid_status)

            if after_id is not None:
                cursor_id = _validate_uuid(after_id, "after_id")
                stmt = stmt.where(DocumentExtractionJob.id > cursor_id)

            stmt = stmt.order_by(DocumentExtractionJob.id.asc()).limit(lim)

            results = self.session.execute(stmt).scalars().all()
            return tuple(_job_to_snapshot(j) for j in results)

    list_extraction_jobs = list_jobs
    list = list_jobs

    def transition_status(
        self,
        job_id: UUID | str,
        target_status: str | DocumentExtractionJobStatus,
        *,
        error_code: Optional[str] = None,
        metadata: Optional[dict[str, Any]] = None,
        job_metadata: Optional[dict[str, Any]] = None,
        started_at: Optional[datetime] = None,
        completed_at: Optional[datetime] = None,
        total_chunks: Optional[int] = None,
        increment_attempts: bool = False,
    ) -> DocumentExtractionJobSnapshot:
        """Transition an extraction job to target status enforcing lifecycle rules."""
        jid = _validate_uuid(job_id, "job_id")
        valid_target = _validate_status(target_status)
        valid_error_code = _validate_error_code(error_code)

        meta = metadata if metadata is not None else job_metadata
        valid_metadata = _validate_metadata(meta) if meta is not None else None

        valid_started_at = _validate_tz_datetime(started_at, "started_at")
        valid_completed_at = _validate_tz_datetime(completed_at, "completed_at")
        valid_total_chunks = (
            _validate_exact_int(
                total_chunks,
                "total_chunks",
                min_val=0,
                max_val=100000,
                error_msg=ERROR_INVALID_ATTEMPTS,
            )
            if total_chunks is not None
            else None
        )

        with self.session.no_autoflush:
            stmt = select(DocumentExtractionJob).where(
                DocumentExtractionJob.owner_id == self.owner_id,
                DocumentExtractionJob.id == jid,
            )
            if self.document_id is not None:
                stmt = stmt.where(DocumentExtractionJob.document_id == self.document_id)
            job = self.session.execute(stmt).scalar_one_or_none()
            if job is None:
                raise DocumentExtractionNotFoundError(ERROR_JOB_NOT_FOUND)

            # Enforce terminal immutability: no transitions out of terminal
            if job.status in TERMINAL_STATUSES:
                raise DocumentExtractionStateError(ERROR_TERMINAL_JOB_IMMUTABLE)

            # Enforce legal lifecycle transition
            if valid_target not in LEGAL_TRANSITIONS[job.status]:
                raise DocumentExtractionStateError(ERROR_INVALID_STATE_TRANSITION)

            now_utc = datetime.now(timezone.utc)

            if valid_target == DocumentExtractionJobStatus.RUNNING.value:
                if valid_started_at is not None:
                    job.started_at = valid_started_at
                elif job.started_at is None:
                    job.started_at = now_utc
                if increment_attempts:
                    if job.attempts >= job.max_attempts:
                        raise DocumentExtractionStateError(ERROR_INVALID_STATE_TRANSITION)
                    job.attempts += 1

            if valid_target in TERMINAL_STATUSES:
                if valid_completed_at is not None:
                    job.completed_at = valid_completed_at
                elif job.completed_at is None:
                    job.completed_at = now_utc

            if valid_target == DocumentExtractionJobStatus.FAILED.value:
                job.error_code = valid_error_code if valid_error_code is not None else "extraction_failed"
            elif valid_error_code is not None:
                job.error_code = valid_error_code

            if valid_metadata is not None:
                job.job_metadata = valid_metadata

            if valid_total_chunks is not None:
                job.total_chunks = valid_total_chunks

            job.status = valid_target

        self.session.flush()
        return _job_to_snapshot(job)

    def start_job(
        self,
        job_id: UUID | str,
        *,
        started_at: Optional[datetime] = None,
    ) -> DocumentExtractionJobSnapshot:
        """Transition job from queued to running, incrementing attempt counter."""
        return self.transition_status(
            job_id,
            DocumentExtractionJobStatus.RUNNING,
            started_at=started_at,
            increment_attempts=True,
        )

    def complete_job(
        self,
        job_id: UUID | str,
        *,
        completed_at: Optional[datetime] = None,
        metadata: Optional[dict[str, Any]] = None,
        job_metadata: Optional[dict[str, Any]] = None,
        total_chunks: Optional[int] = None,
    ) -> DocumentExtractionJobSnapshot:
        """Transition job to completed terminal state."""
        return self.transition_status(
            job_id,
            DocumentExtractionJobStatus.COMPLETED,
            completed_at=completed_at,
            metadata=metadata,
            job_metadata=job_metadata,
            total_chunks=total_chunks,
        )

    def fail_job(
        self,
        job_id: UUID | str,
        *,
        error_code: str = "extraction_failed",
        completed_at: Optional[datetime] = None,
        metadata: Optional[dict[str, Any]] = None,
        job_metadata: Optional[dict[str, Any]] = None,
    ) -> DocumentExtractionJobSnapshot:
        """Transition job to failed terminal state with fixed sanitized error_code."""
        return self.transition_status(
            job_id,
            DocumentExtractionJobStatus.FAILED,
            error_code=error_code,
            completed_at=completed_at,
            metadata=metadata,
            job_metadata=job_metadata,
        )

    def cancel_job(
        self,
        job_id: UUID | str,
        *,
        completed_at: Optional[datetime] = None,
    ) -> DocumentExtractionJobSnapshot:
        """Transition job to cancelled terminal state."""
        return self.transition_status(
            job_id,
            DocumentExtractionJobStatus.CANCELLED,
            completed_at=completed_at,
        )

    # -------------------------------------------------------------------------
    # Immutable Extracted Chunk APIs
    # -------------------------------------------------------------------------

    def create_chunks(
        self,
        job_id: UUID | str,
        chunks: Sequence[Union[DocumentChunkInput, dict[str, Any], Any]],
    ) -> tuple[DocumentChunkSnapshot, ...]:
        """Record immutable extracted chunks for an active extraction job.

        Enforces job ownership, prevents post-terminal mutation, validates chunk
        fields, and ensures sequence and citation uniqueness within the job.
        """
        jid = _validate_uuid(job_id, "job_id")

        with self.session.no_autoflush:
            stmt = select(DocumentExtractionJob).where(
                DocumentExtractionJob.owner_id == self.owner_id,
                DocumentExtractionJob.id == jid,
            )
            if self.document_id is not None:
                stmt = stmt.where(DocumentExtractionJob.document_id == self.document_id)
            job = self.session.execute(stmt).scalar_one_or_none()
            if job is None:
                raise DocumentExtractionNotFoundError(ERROR_JOB_NOT_FOUND)

            if job.status in TERMINAL_STATUSES:
                raise DocumentExtractionStateError(ERROR_TERMINAL_JOB_IMMUTABLE)

        if not chunks:
            return ()

        # Pre-validate and check uniqueness within the input batch
        seen_sequences: set[int] = set()
        seen_citations: set[str] = set()
        normalized_chunks: list[DocumentChunkInput] = []

        for item in chunks:
            if isinstance(item, DocumentChunkInput):
                seq = item.sequence_number
                txt = item.text
                cit = item.citation_id
                page = item.page_number
                sec = item.section
                start = item.start_char
                end = item.end_char
            elif isinstance(item, dict):
                for k in item:
                    k_str = str(k).lower()
                    if (
                        k_str not in ALLOWED_CHUNK_INPUT_KEYS
                        or k_str in FORBIDDEN_METADATA_EXACT_KEYS
                        or any(sub in k_str for sub in ("learner_", "storage_", "secret", "token", "password", "prompt", "raw_bytes"))
                    ):
                        raise DocumentExtractionValidationError(ERROR_INVALID_CHUNK_TEXT)
                seq = item.get("sequence_number", item.get("chunk_index", item.get("sequence")))
                txt = item.get("text", item.get("text_content"))
                cit = item.get("citation_id")
                page = item.get("page_number", item.get("page"))
                sec = item.get("section", item.get("section_heading", item.get("section_title")))
                start = item.get("start_char")
                end = item.get("end_char")
            else:
                for forbidden in (
                    "learner_payload",
                    "learner_state",
                    "learner_blob",
                    "storage_path",
                    "storage_key",
                    "raw_bytes",
                    "bytes",
                    "blob",
                ):
                    if hasattr(item, forbidden):
                        raise DocumentExtractionValidationError(ERROR_INVALID_CHUNK_TEXT)
                seq = getattr(item, "sequence_number", getattr(item, "chunk_index", getattr(item, "sequence", None)))
                txt = getattr(item, "text", getattr(item, "text_content", None))
                cit = getattr(item, "citation_id", None)
                page = getattr(item, "page_number", getattr(item, "page", None))
                sec = getattr(item, "section", getattr(item, "section_heading", None))
                start = getattr(item, "start_char", None)
                end = getattr(item, "end_char", None)

            valid_seq = _validate_exact_int(
                seq,
                "sequence_number",
                min_val=0,
                max_val=1000000,
                error_msg=ERROR_INVALID_SEQUENCE_NUMBER,
            )
            valid_txt = _validate_chunk_text(txt)
            valid_cit = _validate_citation_id(cit)
            valid_page = _validate_page_number(page)
            valid_sec = _validate_section(sec)
            valid_start, valid_end = _validate_char_offsets(start, end)

            if valid_seq in seen_sequences:
                raise DocumentExtractionDuplicateError(ERROR_DUPLICATE_SEQUENCE)
            if valid_cit in seen_citations:
                raise DocumentExtractionDuplicateError(ERROR_DUPLICATE_CITATION)

            seen_sequences.add(valid_seq)
            seen_citations.add(valid_cit)
            normalized_chunks.append(
                DocumentChunkInput(
                    sequence_number=valid_seq,
                    text=valid_txt,
                    citation_id=valid_cit,
                    page_number=valid_page,
                    section=valid_sec,
                    start_char=valid_start,
                    end_char=valid_end,
                )
            )

        with self.session.no_autoflush:
            # Check for existing duplicate sequence numbers or citation IDs in DB
            dup_seq_stmt = select(DocumentChunk.sequence_number).where(
                DocumentChunk.job_id == jid,
                DocumentChunk.sequence_number.in_(seen_sequences),
            )
            if self.session.execute(dup_seq_stmt).scalars().first() is not None:
                raise DocumentExtractionDuplicateError(ERROR_DUPLICATE_SEQUENCE)

            dup_cit_stmt = select(DocumentChunk.citation_id).where(
                DocumentChunk.job_id == jid,
                DocumentChunk.citation_id.in_(seen_citations),
            )
            if self.session.execute(dup_cit_stmt).scalars().first() is not None:
                raise DocumentExtractionDuplicateError(ERROR_DUPLICATE_CITATION)

            chunk_models: list[DocumentChunk] = []
            for c_input in normalized_chunks:
                model = DocumentChunk(
                    id=uuid.uuid4(),
                    owner_id=self.owner_id,
                    document_id=job.document_id,
                    job_id=jid,
                    sequence_number=c_input.sequence_number,
                    text=c_input.text,
                    page_number=c_input.page_number,
                    section=c_input.section,
                    start_char=c_input.start_char,
                    end_char=c_input.end_char,
                    citation_id=c_input.citation_id,
                )
                chunk_models.append(model)
                self.session.add(model)

            job.total_chunks += len(chunk_models)

        try:
            self.session.flush()
        except IntegrityError as exc:
            exc_str = str(exc)
            if "uq_document_chunks_job_sequence" in exc_str:
                raise DocumentExtractionDuplicateError(ERROR_DUPLICATE_SEQUENCE) from None
            if "uq_document_chunks_job_citation_id" in exc_str:
                raise DocumentExtractionDuplicateError(ERROR_DUPLICATE_CITATION) from None
            raise

        return tuple(_chunk_to_snapshot(m) for m in chunk_models)

    insert_chunks = create_chunks
    add_chunks = create_chunks
    record_chunks = create_chunks

    def create_chunk(
        self,
        job_id: UUID | str,
        *,
        sequence_number: int,
        text: str,
        citation_id: str,
        page_number: Optional[int] = None,
        section: Optional[str] = None,
        start_char: Optional[int] = None,
        end_char: Optional[int] = None,
        **disallowed_kwargs: Any,
    ) -> DocumentChunkSnapshot:
        """Record a single immutable extracted chunk."""
        if disallowed_kwargs:
            raise DocumentExtractionValidationError(ERROR_INVALID_CHUNK_TEXT)
        c_input = DocumentChunkInput(
            sequence_number=sequence_number,
            text=text,
            citation_id=citation_id,
            page_number=page_number,
            section=section,
            start_char=start_char,
            end_char=end_char,
        )
        created = self.create_chunks(job_id, [c_input])
        return created[0]

    add_chunk = create_chunk

    def get_chunk(self, chunk_id: UUID | str) -> DocumentChunkSnapshot:
        """Retrieve an extracted chunk by UUID."""
        cid = _validate_uuid(chunk_id, "chunk_id")
        with self.session.no_autoflush:
            stmt = select(DocumentChunk).where(
                DocumentChunk.owner_id == self.owner_id,
                DocumentChunk.id == cid,
            )
            if self.document_id is not None:
                stmt = stmt.where(DocumentChunk.document_id == self.document_id)
            chunk = self.session.execute(stmt).scalar_one_or_none()
            if chunk is None:
                raise DocumentExtractionNotFoundError(ERROR_CHUNK_NOT_FOUND)
            return _chunk_to_snapshot(chunk)

    def get_chunk_by_citation_id(
        self,
        job_id: UUID | str,
        citation_id: str,
    ) -> DocumentChunkSnapshot:
        """Retrieve an extracted chunk by job_id and citation_id."""
        jid = _validate_uuid(job_id, "job_id")
        valid_cit = _validate_citation_id(citation_id)
        with self.session.no_autoflush:
            stmt = select(DocumentChunk).where(
                DocumentChunk.owner_id == self.owner_id,
                DocumentChunk.job_id == jid,
                DocumentChunk.citation_id == valid_cit,
            )
            if self.document_id is not None:
                stmt = stmt.where(DocumentChunk.document_id == self.document_id)
            chunk = self.session.execute(stmt).scalar_one_or_none()
            if chunk is None:
                raise DocumentExtractionNotFoundError(ERROR_CHUNK_NOT_FOUND)
            return _chunk_to_snapshot(chunk)

    def list_chunks(
        self,
        job_id: UUID | str,
        *,
        limit: int = DEFAULT_LIST_LIMIT,
        after_sequence: Optional[int] = None,
    ) -> tuple[DocumentChunkSnapshot, ...]:
        """List chunks for an extraction job ordered deterministically by sequence_number."""
        jid = _validate_uuid(job_id, "job_id")
        lim = _validate_limit(limit)

        # Verify job exists and is accessible to caller
        self.get_job(jid)

        with self.session.no_autoflush:
            stmt = select(DocumentChunk).where(
                DocumentChunk.owner_id == self.owner_id,
                DocumentChunk.job_id == jid,
            )
            if self.document_id is not None:
                stmt = stmt.where(DocumentChunk.document_id == self.document_id)

            if after_sequence is not None:
                valid_after_seq = _validate_exact_int(
                    after_sequence,
                    "after_sequence",
                    min_val=0,
                    max_val=1000000,
                    error_msg=ERROR_INVALID_SEQUENCE_NUMBER,
                )
                stmt = stmt.where(DocumentChunk.sequence_number > valid_after_seq)

            stmt = stmt.order_by(DocumentChunk.sequence_number.asc()).limit(lim)
            results = self.session.execute(stmt).scalars().all()
            return tuple(_chunk_to_snapshot(c) for c in results)

    get_chunks_for_job = list_chunks
