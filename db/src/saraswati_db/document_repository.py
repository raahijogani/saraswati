"""PostgreSQL-backed owner-scoped persistence repository for uploaded document metadata.

Architectural and safety boundaries:
1. Owner-bound caller-transaction repository:
   Callers manage transaction lifecycle (commit, rollback, close). The repository
   flushes to validate state against database constraints, but never commits,
   rolls back, or closes the database session.
2. Complete owner isolation:
   Every query strictly scopes by owner_id. Foreign documents are indistinguishable
   from nonexistent documents and always raise DocumentNotFoundError.
3. Pure immutable projections:
   Returns detached frozen DocumentSnapshot instances with zero ORM leakage.
   Timestamps are normalized to timezone-aware UTC.
4. Input bounds, exact types, and pre-SQL validation:
   Strict exact type checking and boundary checks before SQL statement
   construction. Python bool is rejected where int, str, or UUID is expected.
   Constant and redacted error messages ensure untrusted inputs, malicious
   payloads, or potential secrets are never reflected in exceptions.
5. Finite closed media types:
   Restricted to the closed supported media types defined by the backend
   document_media_type specification:
   - application/pdf
   - text/plain
   - text/markdown
6. Deterministic duplicate-name policy:
   Duplicate canonical display names per owner are rejected deterministically with
   DocumentDuplicateNameError, backed by a database unique constraint
   (uq_documents_owner_id_display_name).
7. Opaque storage metadata:
   storage_key is treated strictly as opaque metadata and never joined to user
   paths or filesystem roots. Slashes are permitted only as structural delimiters
   for object/CAS identifiers, and path traversal sequences (such as '..') are rejected.
8. Server-generated identifiers:
   IDs are generated server-side using UUIDv4; caller-supplied IDs are forbidden on create.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timezone
import re
from typing import Any, Final, Optional
import unicodedata
from uuid import UUID
import uuid

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from saraswati_db.models import Document

__all__ = [
    "DEFAULT_LIST_LIMIT",
    "DocumentDuplicateNameError",
    "DocumentNotFoundError",
    "DocumentRepository",
    "DocumentRepositoryError",
    "DocumentSnapshot",
    "DocumentValidationError",
    "ERROR_DOCUMENT_NOT_FOUND",
    "ERROR_DUPLICATE_DISPLAY_NAME",
    "ERROR_INVALID_BYTE_SIZE",
    "ERROR_INVALID_DISPLAY_NAME",
    "ERROR_INVALID_DOCUMENT_ID",
    "ERROR_INVALID_LIMIT",
    "ERROR_INVALID_MEDIA_TYPE",
    "ERROR_INVALID_OWNER_ID",
    "ERROR_INVALID_SHA256_DIGEST",
    "ERROR_INVALID_STORAGE_KEY",
    "MAX_DOCUMENT_BYTE_SIZE",
    "MAX_LIST_LIMIT",
    "MAX_STORAGE_KEY_LEN",
    "MIN_DOCUMENT_BYTE_SIZE",
    "MIN_STORAGE_KEY_LEN",
    "VALID_MEDIA_TYPES",
]

# =============================================================================
# Constants and Closed Sets
# =============================================================================

VALID_MEDIA_TYPES: Final[frozenset[str]] = frozenset(
    {"application/pdf", "text/plain", "text/markdown"}
)

MIN_DOCUMENT_BYTE_SIZE: Final[int] = 1
MAX_DOCUMENT_BYTE_SIZE: Final[int] = 9_223_372_036_854_775_807  # PostgreSQL BIGINT max

MIN_STORAGE_KEY_LEN: Final[int] = 1
MAX_STORAGE_KEY_LEN: Final[int] = 1024

DEFAULT_LIST_LIMIT: Final[int] = 50
MAX_LIST_LIMIT: Final[int] = 500

ERROR_DOCUMENT_NOT_FOUND: Final[str] = "Document not found"
ERROR_DUPLICATE_DISPLAY_NAME: Final[str] = "Document with this display name already exists"
ERROR_INVALID_DISPLAY_NAME: Final[str] = "Invalid document display name"
ERROR_INVALID_MEDIA_TYPE: Final[str] = "Invalid document media type"
ERROR_INVALID_BYTE_SIZE: Final[str] = "Invalid document byte size"
ERROR_INVALID_SHA256_DIGEST: Final[str] = "Invalid document sha256 digest"
ERROR_INVALID_STORAGE_KEY: Final[str] = "Invalid document storage key"
ERROR_INVALID_DOCUMENT_ID: Final[str] = "Invalid document id"
ERROR_INVALID_OWNER_ID: Final[str] = "Invalid owner id"
ERROR_INVALID_LIMIT: Final[str] = "limit must be an integer between 1 and 500"

FORBIDDEN_NAME_ASCII_CHARS: Final[frozenset[str]] = frozenset('/\\:*?"<>|')
_ASCII_UPPER: Final[dict[int, int]] = str.maketrans(
    "abcdefghijklmnopqrstuvwxyz", "ABCDEFGHIJKLMNOPQRSTUVWXYZ"
)
RESERVED_DEVICE_STEMS: Final[frozenset[str]] = frozenset({
    "CON",
    "PRN",
    "AUX",
    "NUL",
    *(f"COM{i}" for i in range(1, 10)),
    *(f"LPT{i}" for i in range(1, 10)),
    "COM¹",
    "COM²",
    "COM³",
    "LPT¹",
    "LPT²",
    "LPT³",
})

_SHA256_REGEX: Final[re.Pattern[str]] = re.compile(r"^[a-f0-9]{64}$")


# =============================================================================
# Exceptions
# =============================================================================

class DocumentRepositoryError(ValueError):
    """Base exception for all document repository errors."""


class DocumentNotFoundError(DocumentRepositoryError):
    """Raised when a document is not found or inaccessible to the caller.

    Maintains constant, redacted message to prevent leaking ownership or ID state.
    """

    def __init__(self, *args: object, **kwargs: object) -> None:
        super().__init__(ERROR_DOCUMENT_NOT_FOUND)


class DocumentValidationError(DocumentRepositoryError):
    """Raised when input parameters violate types, bounds, or security rules.

    The constructor deliberately ignores caller-provided text so hostile values
    cannot be reflected by repository validation errors.
    """

    def __init__(self, message: str = "Invalid document metadata", *args: object, **kwargs: object) -> None:
        allowed = frozenset({
            "Invalid document metadata",
            ERROR_INVALID_DISPLAY_NAME,
            ERROR_INVALID_MEDIA_TYPE,
            ERROR_INVALID_BYTE_SIZE,
            ERROR_INVALID_SHA256_DIGEST,
            ERROR_INVALID_STORAGE_KEY,
            ERROR_INVALID_DOCUMENT_ID,
            ERROR_INVALID_OWNER_ID,
            ERROR_INVALID_LIMIT,
        })
        super().__init__(message if type(message) is str and message in allowed else "Invalid document metadata")


class DocumentDuplicateNameError(DocumentRepositoryError):
    """Raised when a document with the same canonical display name already exists for the owner."""

    def __init__(self, *args: object, **kwargs: object) -> None:
        super().__init__(ERROR_DUPLICATE_DISPLAY_NAME)


# =============================================================================
# Snapshot Projections
# =============================================================================

@dataclass(frozen=True, slots=True)
class DocumentSnapshot:
    """Detached, immutable projection of a Document record."""

    id: UUID
    owner_id: UUID
    display_name: str
    media_type: str
    byte_size: int
    sha256_digest: str
    storage_key: str
    created_at: datetime
    updated_at: datetime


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
        raise DocumentValidationError(ERROR_INVALID_OWNER_ID)
    raise DocumentValidationError(ERROR_INVALID_DOCUMENT_ID)


def _validate_display_name(value: Any) -> str:
    """Validate untrusted document display metadata strictly and canonically."""
    if type(value) is not str or isinstance(value, bool):
        raise DocumentValidationError(ERROR_INVALID_DISPLAY_NAME)

    if not value or len(value) > 255:
        raise DocumentValidationError(ERROR_INVALID_DISPLAY_NAME)

    try:
        encoded = value.encode("utf-8")
    except UnicodeEncodeError:
        raise DocumentValidationError(ERROR_INVALID_DISPLAY_NAME) from None

    if len(encoded) > 255:
        raise DocumentValidationError(ERROR_INVALID_DISPLAY_NAME)

    if value[0].isspace() or value[-1].isspace():
        raise DocumentValidationError(ERROR_INVALID_DISPLAY_NAME)

    if value[0] == "." or value[-1] == ".":
        raise DocumentValidationError(ERROR_INVALID_DISPLAY_NAME)

    for ch in value:
        if ch in FORBIDDEN_NAME_ASCII_CHARS:
            raise DocumentValidationError(ERROR_INVALID_DISPLAY_NAME)
        cat = unicodedata.category(ch)
        if cat.startswith("C") or cat in ("Zl", "Zp"):
            raise DocumentValidationError(ERROR_INVALID_DISPLAY_NAME)

    stem = value.split(".", 1)[0].rstrip(" ")
    if stem.translate(_ASCII_UPPER) in RESERVED_DEVICE_STEMS:
        raise DocumentValidationError(ERROR_INVALID_DISPLAY_NAME)

    return value


def _validate_media_type(media_type: Any) -> str:
    """Validate canonical media type against closed supported set."""
    if type(media_type) is not str or isinstance(media_type, bool):
        raise DocumentValidationError(ERROR_INVALID_MEDIA_TYPE)
    if media_type not in VALID_MEDIA_TYPES:
        raise DocumentValidationError(ERROR_INVALID_MEDIA_TYPE)
    return media_type


def _validate_byte_size(byte_size: Any) -> int:
    """Validate document byte size within positive 64-bit signed integer range."""
    if type(byte_size) is not int or isinstance(byte_size, bool):
        raise DocumentValidationError(ERROR_INVALID_BYTE_SIZE)
    if not (MIN_DOCUMENT_BYTE_SIZE <= byte_size <= MAX_DOCUMENT_BYTE_SIZE):
        raise DocumentValidationError(ERROR_INVALID_BYTE_SIZE)
    return byte_size


def _validate_sha256_digest(sha256_digest: Any) -> str:
    """Validate sha256 lowercase 64-character hexadecimal digest."""
    if type(sha256_digest) is not str or isinstance(sha256_digest, bool):
        raise DocumentValidationError(ERROR_INVALID_SHA256_DIGEST)
    if not _SHA256_REGEX.fullmatch(sha256_digest):
        raise DocumentValidationError(ERROR_INVALID_SHA256_DIGEST)
    return sha256_digest


def _validate_storage_key(storage_key: Any) -> str:
    """Validate opaque storage key identifier."""
    if type(storage_key) is not str or isinstance(storage_key, bool):
        raise DocumentValidationError(ERROR_INVALID_STORAGE_KEY)
    if not (MIN_STORAGE_KEY_LEN <= len(storage_key) <= MAX_STORAGE_KEY_LEN):
        raise DocumentValidationError(ERROR_INVALID_STORAGE_KEY)
    if not storage_key.isascii():
        raise DocumentValidationError(ERROR_INVALID_STORAGE_KEY)

    # Reject whitespace or control characters
    for ch in storage_key:
        code = ord(ch)
        if code < 33 or code > 126:
            raise DocumentValidationError(ERROR_INVALID_STORAGE_KEY)

    # Reject path traversal patterns and unanchored edge slashes
    if (
        ".." in storage_key
        or storage_key.startswith("/")
        or storage_key.startswith("\\")
        or storage_key.endswith("/")
        or storage_key.endswith("\\")
    ):
        raise DocumentValidationError(ERROR_INVALID_STORAGE_KEY)

    return storage_key


def _validate_limit(limit: Any) -> int:
    """Validate keyset pagination limit."""
    if type(limit) is not int or isinstance(limit, bool):
        raise DocumentValidationError(ERROR_INVALID_LIMIT)
    if not (1 <= limit <= MAX_LIST_LIMIT):
        raise DocumentValidationError(ERROR_INVALID_LIMIT)
    return limit


def _to_snapshot(model: Document) -> DocumentSnapshot:
    """Convert an ORM Document model instance into an immutable detached snapshot."""
    created_at = model.created_at
    try:
        if created_at.tzinfo is None:
            created_at = created_at.replace(tzinfo=timezone.utc)
        else:
            created_at = created_at.astimezone(timezone.utc)

        updated_at = model.updated_at
        if updated_at.tzinfo is None:
            updated_at = updated_at.replace(tzinfo=timezone.utc)
        else:
            updated_at = updated_at.astimezone(timezone.utc)
    except Exception:
        raise DocumentRepositoryError("Invalid document timestamp") from None

    return DocumentSnapshot(
        id=model.id,
        owner_id=model.owner_id,
        display_name=model.display_name,
        media_type=model.media_type,
        byte_size=model.byte_size,
        sha256_digest=model.sha256_digest,
        storage_key=model.storage_key,
        created_at=created_at,
        updated_at=updated_at,
    )


# =============================================================================
# Document Repository
# =============================================================================

class DocumentRepository:
    """Owner-scoped persistence repository for uploaded document metadata."""

    def __init__(self, session: Session, owner_id: UUID | str) -> None:
        self.session = session
        self.owner_id = _validate_uuid(owner_id, "owner_id")

    def create(
        self,
        *,
        display_name: str,
        media_type: str,
        byte_size: int,
        sha256_digest: str,
        storage_key: str,
    ) -> DocumentSnapshot:
        """Create a new document metadata record.

        IDs are generated server-side. Duplicate display names for the same owner
        are rejected deterministically.
        Caller owns transaction management; this method flushes changes.
        """
        valid_display_name = _validate_display_name(display_name)
        valid_media_type = _validate_media_type(media_type)
        valid_byte_size = _validate_byte_size(byte_size)
        valid_sha256_digest = _validate_sha256_digest(sha256_digest)
        valid_storage_key = _validate_storage_key(storage_key)

        # Pre-check for duplicate canonical display name for this owner
        existing = self.find_by_display_name(valid_display_name)
        if existing is not None:
            raise DocumentDuplicateNameError()

        doc_id = uuid.uuid4()
        doc = Document(
            id=doc_id,
            owner_id=self.owner_id,
            display_name=valid_display_name,
            media_type=valid_media_type,
            byte_size=valid_byte_size,
            sha256_digest=valid_sha256_digest,
            storage_key=valid_storage_key,
        )
        self.session.add(doc)
        try:
            self.session.flush()
        except IntegrityError as exc:
            if "uq_documents_owner_id_display_name" in str(exc):
                raise DocumentDuplicateNameError() from None
            raise

        return _to_snapshot(doc)

    create_document = create

    def get(self, document_id: UUID | str) -> DocumentSnapshot:
        """Retrieve an owned document snapshot by UUID.

        Raises DocumentNotFoundError if missing or owned by another user.
        """
        did = _validate_uuid(document_id, "document_id")
        stmt = (
            select(Document)
            .where(
                Document.owner_id == self.owner_id,
                Document.id == did,
            )
        )
        doc = self.session.execute(stmt).scalar_one_or_none()
        if doc is None:
            raise DocumentNotFoundError()
        return _to_snapshot(doc)

    get_document = get

    def find_by_display_name(self, display_name: str) -> Optional[DocumentSnapshot]:
        """Find an owned document snapshot by exact canonical display name.

        Returns None if not found.
        """
        valid_name = _validate_display_name(display_name)
        stmt = (
            select(Document)
            .where(
                Document.owner_id == self.owner_id,
                Document.display_name == valid_name,
            )
        )
        doc = self.session.execute(stmt).scalar_one_or_none()
        if doc is None:
            return None
        return _to_snapshot(doc)

    find_by_name = find_by_display_name

    def list(
        self,
        *,
        limit: int = DEFAULT_LIST_LIMIT,
        after_id: Optional[UUID | str] = None,
        display_name: Optional[str] = None,
    ) -> list[DocumentSnapshot]:
        """List owned documents using deterministic keyset pagination.

        Ordered strictly by Document.id.asc().
        """
        validated_limit = _validate_limit(limit)

        stmt = select(Document).where(Document.owner_id == self.owner_id)

        if display_name is not None:
            valid_name = _validate_display_name(display_name)
            stmt = stmt.where(Document.display_name == valid_name)

        if after_id is not None:
            aid = _validate_uuid(after_id, "after_id")
            stmt = stmt.where(Document.id > aid)

        stmt = stmt.order_by(Document.id.asc()).limit(validated_limit)
        models = self.session.scalars(stmt).all()
        return [_to_snapshot(m) for m in models]

    list_documents = list

    def delete(self, document_id: UUID | str) -> None:
        """Delete an owned document by ID.

        Raises DocumentNotFoundError if missing or owned by another user.
        Caller owns transaction management; this method flushes changes.
        """
        did = _validate_uuid(document_id, "document_id")
        stmt = (
            select(Document)
            .where(
                Document.owner_id == self.owner_id,
                Document.id == did,
            )
        )
        doc = self.session.execute(stmt).scalar_one_or_none()
        if doc is None:
            raise DocumentNotFoundError()
        self.session.delete(doc)
        self.session.flush()

    delete_document = delete
