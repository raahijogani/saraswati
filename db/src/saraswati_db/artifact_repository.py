"""PostgreSQL-backed owner-scoped persistence repository for artifact metadata.

Architectural and safety boundaries:
1. Owner-bound caller-transaction repository:
   Callers manage transaction lifecycle (commit, rollback, close). The repository
   flushes to validate state against database constraints, but never commits,
   rolls back, or closes the database session.
2. Complete owner isolation:
   Every query strictly scopes by owner_id. Foreign artifacts or referenced
   entities are indistinguishable from nonexistent records and always raise
   ArtifactNotFoundError or ArtifactConceptNotFoundError.
3. Pure immutable projections:
   Returns detached frozen ArtifactSnapshot instances with zero ORM leakage.
   Mutable nested metadata is deepcopied. Timestamps are normalized to
   timezone-aware UTC.
4. Input bounds, exact types, and pre-SQL validation:
   Strict exact type checking and boundary checks before SQL statement
   construction. Python bool is rejected where int, str, or UUID is expected.
   Constant and redacted error messages ensure untrusted inputs, malicious
   payloads, or potential secrets are never reflected in exceptions.
5. Finite closed media and kind sets:
   Artifact kinds: document, diagram, demonstration, visualization, exercise,
   notes, interactive_demonstration, animated_visualization, code.
   Media types: application/pdf, text/plain, text/markdown, text/html,
   application/json, image/svg+xml, image/png, image/jpeg, image/webp.
   Source types: generated, uploaded.
6. Deterministic and immutable versioning:
   Artifact records are versioned and immutable once written. Duplicate version
   races are prevented with unique database constraints on
   (owner_id, artifact_id, version). Overwriting existing versions is rejected.
7. Opaque safe storage metadata:
   storage_key is treated strictly as opaque metadata and never joined to user
   paths or filesystem roots. Traversal sequences (such as '..') and leading/
   trailing slashes are rejected.
8. Secret, prompt, token, and learner blob protection:
   Does not store prompts, bearer/session tokens, credentials, storage paths,
   raw bytes, raw error tracebacks, or learner payloads.
"""

from __future__ import annotations

import copy
from dataclasses import dataclass
from datetime import datetime, timezone
import json
import math
import re
from typing import Any, Final, Optional, Sequence
from uuid import UUID
import uuid

from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from saraswati_db.models import (
    Artifact,
    ArtifactKind,
    ArtifactSourceType,
    Concept,
    LessonPlan,
)

__all__ = [
    "ArtifactConceptNotFoundError",
    "ArtifactDuplicateVersionError",
    "ArtifactKind",
    "ArtifactNotFoundError",
    "ArtifactRepository",
    "ArtifactRepositoryError",
    "ArtifactSnapshot",
    "ArtifactSourceType",
    "ArtifactValidationError",
    "DEFAULT_LIST_LIMIT",
    "ERROR_ARTIFACT_NOT_FOUND",
    "ERROR_CONCEPT_NOT_FOUND",
    "ERROR_DUPLICATE_VERSION",
    "ERROR_INVALID_ARTIFACT_ID",
    "ERROR_INVALID_BYTE_SIZE",
    "ERROR_INVALID_CONCEPT_ID",
    "ERROR_INVALID_KIND",
    "ERROR_INVALID_LESSON_PLAN_ID",
    "ERROR_INVALID_LIMIT",
    "ERROR_INVALID_MEDIA_TYPE",
    "ERROR_INVALID_METADATA",
    "ERROR_INVALID_OWNER_ID",
    "ERROR_INVALID_PROVENANCE",
    "ERROR_INVALID_SESSION_ID",
    "ERROR_INVALID_SHA256_DIGEST",
    "ERROR_INVALID_SOURCE_TYPE",
    "ERROR_INVALID_STORAGE_KEY",
    "ERROR_INVALID_TIMESTAMP",
    "ERROR_INVALID_VERSION",
    "ERROR_LESSON_PLAN_NOT_FOUND",
    "MAX_ARTIFACT_BYTE_SIZE",
    "MAX_CITATION_IDS_COUNT",
    "MAX_CITATION_ID_LEN",
    "MAX_LIST_LIMIT",
    "MAX_METADATA_DEPTH",
    "MAX_METADATA_SIZE_BYTES",
    "MAX_METADATA_STRING_LEN",
    "MAX_STORAGE_KEY_LEN",
    "MAX_VERSION",
    "MIN_ARTIFACT_BYTE_SIZE",
    "MIN_LIST_LIMIT",
    "MIN_STORAGE_KEY_LEN",
    "MIN_VERSION",
    "VALID_ARTIFACT_KINDS",
    "VALID_MEDIA_TYPES",
    "VALID_SOURCE_TYPES",
]

# =============================================================================
# Closed Sets and Constants
# =============================================================================

VALID_ARTIFACT_KINDS: Final[frozenset[str]] = frozenset(
    {k.value for k in ArtifactKind}
)

VALID_MEDIA_TYPES: Final[frozenset[str]] = frozenset(
    {
        "application/pdf",
        "text/plain",
        "text/markdown",
        "text/html",
        "application/json",
        "image/svg+xml",
        "image/png",
        "image/jpeg",
        "image/webp",
    }
)

VALID_SOURCE_TYPES: Final[frozenset[str]] = frozenset(
    {s.value for s in ArtifactSourceType}
)

MIN_ARTIFACT_BYTE_SIZE: Final[int] = 1
MAX_ARTIFACT_BYTE_SIZE: Final[int] = 9_223_372_036_854_775_807  # PostgreSQL BIGINT max

MIN_STORAGE_KEY_LEN: Final[int] = 1
MAX_STORAGE_KEY_LEN: Final[int] = 1024

MIN_VERSION: Final[int] = 1
MAX_VERSION: Final[int] = 1_000_000

MIN_LIST_LIMIT: Final[int] = 1
DEFAULT_LIST_LIMIT: Final[int] = 50
MAX_LIST_LIMIT: Final[int] = 500

MAX_CITATION_ID_LEN: Final[int] = 255
MAX_CITATION_IDS_COUNT: Final[int] = 500

MAX_METADATA_SIZE_BYTES: Final[int] = 65536
MAX_METADATA_STRING_LEN: Final[int] = 4096
MAX_METADATA_DEPTH: Final[int] = 10

_SHA256_REGEX: Final[re.Pattern[str]] = re.compile(r"^[a-f0-9]{64}$")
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

# Constant, sanitized error messages
ERROR_ARTIFACT_NOT_FOUND: Final[str] = "Artifact not found"
ERROR_CONCEPT_NOT_FOUND: Final[str] = "Concept not found"
ERROR_LESSON_PLAN_NOT_FOUND: Final[str] = "Lesson plan not found"
ERROR_DUPLICATE_VERSION: Final[str] = "Artifact version already exists"
ERROR_INVALID_OWNER_ID: Final[str] = "Invalid owner id"
ERROR_INVALID_ARTIFACT_ID: Final[str] = "Invalid artifact id"
ERROR_INVALID_CONCEPT_ID: Final[str] = "Invalid concept id"
ERROR_INVALID_SESSION_ID: Final[str] = "Invalid session id"
ERROR_INVALID_LESSON_PLAN_ID: Final[str] = "Invalid lesson plan id"
ERROR_INVALID_KIND: Final[str] = "Invalid artifact kind"
ERROR_INVALID_MEDIA_TYPE: Final[str] = "Invalid artifact media type"
ERROR_INVALID_BYTE_SIZE: Final[str] = "Invalid artifact byte size"
ERROR_INVALID_SHA256_DIGEST: Final[str] = "Invalid artifact sha256 digest"
ERROR_INVALID_STORAGE_KEY: Final[str] = "Invalid artifact storage key"
ERROR_INVALID_VERSION: Final[str] = "Invalid artifact version"
ERROR_INVALID_SOURCE_TYPE: Final[str] = "Invalid artifact source type"
ERROR_INVALID_PROVENANCE: Final[str] = "Invalid provenance citation id"
ERROR_INVALID_METADATA: Final[str] = "Invalid artifact metadata"
ERROR_INVALID_LIMIT: Final[str] = "limit must be an integer between 1 and 500"
ERROR_INVALID_TIMESTAMP: Final[str] = "Invalid timezone-aware datetime"


# =============================================================================
# Exceptions
# =============================================================================

class ArtifactRepositoryError(ValueError):
    """Base exception for all artifact repository errors."""


class ArtifactNotFoundError(ArtifactRepositoryError):
    """Raised when an artifact or referenced entity is not found or inaccessible."""

    def __init__(self, message: str = ERROR_ARTIFACT_NOT_FOUND, *args: object, **kwargs: object) -> None:
        allowed = frozenset({
            ERROR_ARTIFACT_NOT_FOUND,
            ERROR_CONCEPT_NOT_FOUND,
            ERROR_LESSON_PLAN_NOT_FOUND,
        })
        msg = message if type(message) is str and message in allowed else ERROR_ARTIFACT_NOT_FOUND
        super().__init__(msg)


class ArtifactConceptNotFoundError(ArtifactNotFoundError):
    """Raised when the referenced concept is not found or owned by another user."""

    def __init__(self, *args: object, **kwargs: object) -> None:
        super().__init__(ERROR_CONCEPT_NOT_FOUND)


class ArtifactDuplicateVersionError(ArtifactRepositoryError):
    """Raised when an artifact version already exists for the owner."""

    def __init__(self, *args: object, **kwargs: object) -> None:
        super().__init__(ERROR_DUPLICATE_VERSION)


class ArtifactValidationError(ArtifactRepositoryError):
    """Raised when input parameters violate types, bounds, or security rules."""

    def __init__(self, message: str = "Invalid artifact metadata", *args: object, **kwargs: object) -> None:
        allowed = frozenset({
            "Invalid artifact metadata",
            ERROR_INVALID_OWNER_ID,
            ERROR_INVALID_ARTIFACT_ID,
            ERROR_INVALID_CONCEPT_ID,
            ERROR_INVALID_SESSION_ID,
            ERROR_INVALID_LESSON_PLAN_ID,
            ERROR_INVALID_KIND,
            ERROR_INVALID_MEDIA_TYPE,
            ERROR_INVALID_BYTE_SIZE,
            ERROR_INVALID_SHA256_DIGEST,
            ERROR_INVALID_STORAGE_KEY,
            ERROR_INVALID_VERSION,
            ERROR_INVALID_SOURCE_TYPE,
            ERROR_INVALID_PROVENANCE,
            ERROR_INVALID_METADATA,
            ERROR_INVALID_LIMIT,
            ERROR_INVALID_TIMESTAMP,
        })
        msg = message if type(message) is str and message in allowed else "Invalid artifact metadata"
        super().__init__(msg)


# =============================================================================
# Projections / Dataclasses
# =============================================================================

@dataclass(frozen=True, slots=True)
class ArtifactSnapshot:
    """Detached, immutable projection of an Artifact record."""

    id: UUID
    owner_id: UUID
    artifact_id: UUID
    version: int
    artifact_kind: str
    media_type: str
    byte_size: int
    sha256_digest: str
    storage_key: str
    source_type: str
    concept_id: Optional[UUID] = None
    session_id: Optional[UUID] = None
    lesson_plan_id: Optional[UUID] = None
    source_citation_ids: tuple[str, ...] = ()
    metadata: Optional[dict[str, Any]] = None
    created_at: datetime = None
    updated_at: datetime = None

    @property
    def kind(self) -> str:
        return self.artifact_kind

    @property
    def digest(self) -> str:
        return self.sha256_digest

    @property
    def is_generated(self) -> bool:
        return self.source_type == ArtifactSourceType.GENERATED.value

    @property
    def is_uploaded(self) -> bool:
        return self.source_type == ArtifactSourceType.UPLOADED.value

    @property
    def citation_ids(self) -> list[str]:
        return list(self.source_citation_ids)

    @property
    def provenance(self) -> list[str]:
        return list(self.source_citation_ids)

    @property
    def artifact_metadata(self) -> Optional[dict[str, Any]]:
        return copy.deepcopy(self.metadata) if self.metadata is not None else None

    @property
    def lesson_id(self) -> Optional[UUID]:
        return self.lesson_plan_id


# =============================================================================
# Validation Helpers
# =============================================================================

def _validate_uuid(val: Any, field_name: str) -> UUID:
    """Validate UUID instance, rejecting bool, numbers, and malformed strings."""
    if isinstance(val, UUID):
        return val
    if isinstance(val, str) and not isinstance(val, bool):
        try:
            return UUID(val)
        except (ValueError, TypeError, AttributeError):
            pass
    if field_name == "owner_id":
        raise ArtifactValidationError(ERROR_INVALID_OWNER_ID)
    if field_name == "concept_id":
        raise ArtifactValidationError(ERROR_INVALID_CONCEPT_ID)
    if field_name == "session_id":
        raise ArtifactValidationError(ERROR_INVALID_SESSION_ID)
    if field_name in ("lesson_plan_id", "lesson_id"):
        raise ArtifactValidationError(ERROR_INVALID_LESSON_PLAN_ID)
    raise ArtifactValidationError(ERROR_INVALID_ARTIFACT_ID)


def _validate_artifact_kind(kind: Any) -> str:
    """Validate artifact kind against closed supported set."""
    if isinstance(kind, ArtifactKind):
        return kind.value
    if type(kind) is not str or isinstance(kind, bool):
        raise ArtifactValidationError(ERROR_INVALID_KIND)
    if kind not in VALID_ARTIFACT_KINDS:
        raise ArtifactValidationError(ERROR_INVALID_KIND)
    return kind


def _validate_media_type(media_type: Any) -> str:
    """Validate media type against closed supported set."""
    if type(media_type) is not str or isinstance(media_type, bool):
        raise ArtifactValidationError(ERROR_INVALID_MEDIA_TYPE)
    if media_type not in VALID_MEDIA_TYPES:
        raise ArtifactValidationError(ERROR_INVALID_MEDIA_TYPE)
    return media_type


def _validate_byte_size(byte_size: Any) -> int:
    """Validate byte size within positive 64-bit integer range."""
    if type(byte_size) is not int or isinstance(byte_size, bool):
        raise ArtifactValidationError(ERROR_INVALID_BYTE_SIZE)
    if not (MIN_ARTIFACT_BYTE_SIZE <= byte_size <= MAX_ARTIFACT_BYTE_SIZE):
        raise ArtifactValidationError(ERROR_INVALID_BYTE_SIZE)
    return byte_size


def _validate_sha256_digest(sha256_digest: Any) -> str:
    """Validate lowercase 64-character hexadecimal SHA-256 digest."""
    if type(sha256_digest) is not str or isinstance(sha256_digest, bool):
        raise ArtifactValidationError(ERROR_INVALID_SHA256_DIGEST)
    if not _SHA256_REGEX.fullmatch(sha256_digest):
        raise ArtifactValidationError(ERROR_INVALID_SHA256_DIGEST)
    return sha256_digest


def _validate_storage_key(storage_key: Any) -> str:
    """Validate opaque storage key identifier."""
    if type(storage_key) is not str or isinstance(storage_key, bool):
        raise ArtifactValidationError(ERROR_INVALID_STORAGE_KEY)
    if not (MIN_STORAGE_KEY_LEN <= len(storage_key) <= MAX_STORAGE_KEY_LEN):
        raise ArtifactValidationError(ERROR_INVALID_STORAGE_KEY)
    if not storage_key.isascii():
        raise ArtifactValidationError(ERROR_INVALID_STORAGE_KEY)

    for ch in storage_key:
        code = ord(ch)
        if code < 33 or code > 126:
            raise ArtifactValidationError(ERROR_INVALID_STORAGE_KEY)

    if (
        ".." in storage_key
        or storage_key.startswith("/")
        or storage_key.startswith("\\")
        or storage_key.endswith("/")
        or storage_key.endswith("\\")
    ):
        raise ArtifactValidationError(ERROR_INVALID_STORAGE_KEY)

    return storage_key


def _validate_version(version: Any) -> int:
    """Validate version integer."""
    if type(version) is not int or isinstance(version, bool):
        raise ArtifactValidationError(ERROR_INVALID_VERSION)
    if not (MIN_VERSION <= version <= MAX_VERSION):
        raise ArtifactValidationError(ERROR_INVALID_VERSION)
    return version


def _validate_source_type(source_type: Any) -> str:
    """Validate source type discriminator."""
    if isinstance(source_type, ArtifactSourceType):
        return source_type.value
    if type(source_type) is not str or isinstance(source_type, bool):
        raise ArtifactValidationError(ERROR_INVALID_SOURCE_TYPE)
    if source_type not in VALID_SOURCE_TYPES:
        raise ArtifactValidationError(ERROR_INVALID_SOURCE_TYPE)
    return source_type


def _validate_source_citation_ids(citation_ids: Any) -> list[str]:
    """Validate provenance source citation IDs."""
    if citation_ids is None:
        return []
    if isinstance(citation_ids, (str, bytes, dict)) or isinstance(citation_ids, bool):
        raise ArtifactValidationError(ERROR_INVALID_PROVENANCE)
    if not isinstance(citation_ids, (list, tuple, set, frozenset)):
        raise ArtifactValidationError(ERROR_INVALID_PROVENANCE)
    if len(citation_ids) > MAX_CITATION_IDS_COUNT:
        raise ArtifactValidationError(ERROR_INVALID_PROVENANCE)

    result: list[str] = []
    for item in citation_ids:
        if type(item) is not str or isinstance(item, bool):
            raise ArtifactValidationError(ERROR_INVALID_PROVENANCE)
        if not (1 <= len(item) <= MAX_CITATION_ID_LEN):
            raise ArtifactValidationError(ERROR_INVALID_PROVENANCE)
        for ch in item:
            if ch.isspace() or ord(ch) < 32 or ord(ch) == 127:
                raise ArtifactValidationError(ERROR_INVALID_PROVENANCE)
        result.append(item)
    return result


def _validate_metadata_key(key: Any, depth: int) -> None:
    """Validate metadata key name against security rules and bounded length."""
    if type(key) is not str or isinstance(key, bool) or not key:
        raise ArtifactValidationError(ERROR_INVALID_METADATA)
    if len(key) > 64:
        raise ArtifactValidationError(ERROR_INVALID_METADATA)

    k_lower = key.lower()
    if k_lower in FORBIDDEN_METADATA_EXACT_KEYS:
        raise ArtifactValidationError(ERROR_INVALID_METADATA)
    for sub in FORBIDDEN_KEY_SUBSTRINGS:
        if sub in k_lower:
            raise ArtifactValidationError(ERROR_INVALID_METADATA)
    for sfx in FORBIDDEN_KEY_SUFFIXES:
        if k_lower.endswith(sfx):
            raise ArtifactValidationError(ERROR_INVALID_METADATA)


def _validate_metadata_value(val: Any, depth: int) -> None:
    """Recursively validate JSON metadata values against size, nesting, and secret patterns."""
    if depth > MAX_METADATA_DEPTH:
        raise ArtifactValidationError(ERROR_INVALID_METADATA)
    if val is None or isinstance(val, (bool, int)):
        return
    if isinstance(val, float):
        if math.isnan(val) or math.isinf(val):
            raise ArtifactValidationError(ERROR_INVALID_METADATA)
        return
    if isinstance(val, str):
        if len(val) > MAX_METADATA_STRING_LEN:
            raise ArtifactValidationError(ERROR_INVALID_METADATA)
        if _BEARER_TOKEN_REGEX.search(val):
            raise ArtifactValidationError(ERROR_INVALID_METADATA)
        if _JWT_PATTERN_REGEX.search(val):
            raise ArtifactValidationError(ERROR_INVALID_METADATA)
        if "-----BEGIN " in val:
            raise ArtifactValidationError(ERROR_INVALID_METADATA)
        if "Traceback (most recent call last):" in val:
            raise ArtifactValidationError(ERROR_INVALID_METADATA)
        return
    if isinstance(val, list):
        for item in val:
            _validate_metadata_value(item, depth + 1)
        return
    if isinstance(val, dict):
        for k, v in val.items():
            _validate_metadata_key(k, depth)
            _validate_metadata_value(v, depth + 1)
        return
    raise ArtifactValidationError(ERROR_INVALID_METADATA)


def _validate_metadata(metadata: Any) -> Optional[dict[str, Any]]:
    """Validate JSON metadata structure and bounds."""
    if metadata is None:
        return None
    if type(metadata) is not dict or isinstance(metadata, bool):
        raise ArtifactValidationError(ERROR_INVALID_METADATA)

    try:
        encoded = json.dumps(metadata)
        if len(encoded.encode("utf-8")) > MAX_METADATA_SIZE_BYTES:
            raise ArtifactValidationError(ERROR_INVALID_METADATA)
    except (TypeError, ValueError, OverflowError):
        raise ArtifactValidationError(ERROR_INVALID_METADATA) from None

    for k, v in metadata.items():
        _validate_metadata_key(k, 0)
        _validate_metadata_value(v, 1)

    return copy.deepcopy(metadata)


def _validate_tz_datetime(val: Any) -> Optional[datetime]:
    """Validate optional timezone-aware datetime instance, converted to UTC."""
    if val is None:
        return None
    if not isinstance(val, datetime) or isinstance(val, bool):
        raise ArtifactValidationError(ERROR_INVALID_TIMESTAMP)
    if val.tzinfo is None:
        raise ArtifactValidationError(ERROR_INVALID_TIMESTAMP)
    try:
        offset = val.tzinfo.utcoffset(val)
        if offset is None:
            raise ArtifactValidationError(ERROR_INVALID_TIMESTAMP)
        return val.astimezone(timezone.utc)
    except ArtifactValidationError:
        raise
    except Exception:
        raise ArtifactValidationError(ERROR_INVALID_TIMESTAMP) from None


def _validate_limit(limit: Any) -> int:
    """Validate pagination limit."""
    if type(limit) is not int or isinstance(limit, bool):
        raise ArtifactValidationError(ERROR_INVALID_LIMIT)
    if not (MIN_LIST_LIMIT <= limit <= MAX_LIST_LIMIT):
        raise ArtifactValidationError(ERROR_INVALID_LIMIT)
    return limit


def _to_snapshot(model: Artifact) -> ArtifactSnapshot:
    """Convert an ORM Artifact instance into an immutable detached snapshot."""
    try:
        created_at = model.created_at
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
        raise ArtifactRepositoryError("Invalid artifact timestamp") from None

    return ArtifactSnapshot(
        id=model.id,
        owner_id=model.owner_id,
        artifact_id=model.artifact_id,
        version=model.version,
        artifact_kind=model.artifact_kind,
        media_type=model.media_type,
        byte_size=model.byte_size,
        sha256_digest=model.sha256_digest,
        storage_key=model.storage_key,
        source_type=model.source_type,
        concept_id=model.concept_id,
        session_id=model.session_id,
        lesson_plan_id=model.lesson_plan_id,
        source_citation_ids=tuple(model.source_citation_ids) if model.source_citation_ids else (),
        metadata=copy.deepcopy(model.artifact_metadata) if model.artifact_metadata is not None else None,
        created_at=created_at,
        updated_at=updated_at,
    )


# =============================================================================
# Artifact Repository
# =============================================================================

class ArtifactRepository:
    """Owner-scoped persistence repository for artifact metadata."""

    def __init__(self, session: Session, owner_id: UUID | str) -> None:
        self.session = session
        self.owner_id = _validate_uuid(owner_id, "owner_id")

    def create(
        self,
        *,
        artifact_kind: Optional[str] = None,
        kind: Optional[str] = None,
        media_type: str,
        byte_size: int,
        sha256_digest: Optional[str] = None,
        digest: Optional[str] = None,
        storage_key: str,
        concept_id: Optional[UUID | str] = None,
        session_id: Optional[UUID | str] = None,
        lesson_plan_id: Optional[UUID | str] = None,
        lesson_id: Optional[UUID | str] = None,
        artifact_id: Optional[UUID | str] = None,
        version: int = 1,
        source_type: Optional[str] = None,
        is_generated: Optional[bool] = None,
        source_citation_ids: Optional[Sequence[str]] = None,
        citation_ids: Optional[Sequence[str]] = None,
        provenance: Optional[Sequence[str] | dict[str, Any]] = None,
        metadata: Optional[dict[str, Any]] = None,
        artifact_metadata: Optional[dict[str, Any]] = None,
        created_at: Optional[datetime] = None,
    ) -> ArtifactSnapshot:
        """Create a new artifact record.

        Caller owns transaction management; this method flushes changes.
        """
        # Resolve kind
        resolved_kind = artifact_kind if artifact_kind is not None else kind
        valid_kind = _validate_artifact_kind(resolved_kind)

        # Resolve media_type
        valid_media_type = _validate_media_type(media_type)

        # Resolve byte_size
        valid_byte_size = _validate_byte_size(byte_size)

        # Resolve digest
        resolved_digest = sha256_digest if sha256_digest is not None else digest
        valid_digest = _validate_sha256_digest(resolved_digest)

        # Resolve storage_key
        valid_storage_key = _validate_storage_key(storage_key)

        # Resolve version
        valid_version = _validate_version(version)

        # Resolve source_type
        if source_type is not None:
            valid_source_type = _validate_source_type(source_type)
        elif is_generated is not None:
            valid_source_type = (
                ArtifactSourceType.GENERATED.value
                if is_generated
                else ArtifactSourceType.UPLOADED.value
            )
        else:
            valid_source_type = ArtifactSourceType.GENERATED.value

        # Resolve concept_id
        valid_concept_id: Optional[UUID] = None
        if concept_id is not None:
            valid_concept_id = _validate_uuid(concept_id, "concept_id")
            # Verify owner-scoped concept existence
            concept_exists = self.session.execute(
                select(Concept.id).where(
                    Concept.owner_id == self.owner_id,
                    Concept.id == valid_concept_id,
                )
            ).scalar_one_or_none()
            if concept_exists is None:
                raise ArtifactConceptNotFoundError()

        # Resolve session_id
        valid_session_id: Optional[UUID] = None
        if session_id is not None:
            valid_session_id = _validate_uuid(session_id, "session_id")

        # Resolve lesson_plan_id
        resolved_plan_id = lesson_plan_id if lesson_plan_id is not None else lesson_id
        valid_plan_id: Optional[UUID] = None
        if resolved_plan_id is not None:
            valid_plan_id = _validate_uuid(resolved_plan_id, "lesson_plan_id")
            plan_exists = self.session.execute(
                select(LessonPlan.id).where(
                    LessonPlan.owner_id == self.owner_id,
                    LessonPlan.id == valid_plan_id,
                )
            ).scalar_one_or_none()
            if plan_exists is None:
                raise ArtifactNotFoundError(ERROR_LESSON_PLAN_NOT_FOUND)

        # Resolve provenance / citation IDs
        resolved_citations: Any = None
        if source_citation_ids is not None:
            resolved_citations = source_citation_ids
        elif citation_ids is not None:
            resolved_citations = citation_ids
        elif provenance is not None:
            if isinstance(provenance, dict):
                resolved_citations = provenance.get("citation_ids", provenance.get("source_citation_ids", []))
            else:
                resolved_citations = provenance

        valid_citations = _validate_source_citation_ids(resolved_citations)

        # Resolve metadata
        resolved_meta = metadata if metadata is not None else artifact_metadata
        valid_metadata = _validate_metadata(resolved_meta)

        # Resolve timestamp if provided
        valid_created_at = _validate_tz_datetime(created_at)

        # Resolve artifact_id and row id
        row_id = uuid.uuid4()
        if artifact_id is not None:
            valid_artifact_id = _validate_uuid(artifact_id, "artifact_id")
            # Check ownership if existing versions exist
            foreign_exists = self.session.execute(
                select(Artifact.owner_id).where(
                    Artifact.artifact_id == valid_artifact_id,
                ).limit(1)
            ).scalar_one_or_none()
            if foreign_exists is not None and foreign_exists != self.owner_id:
                raise ArtifactNotFoundError()

            # Pre-check for duplicate version
            duplicate_exists = self.session.execute(
                select(Artifact.id).where(
                    Artifact.owner_id == self.owner_id,
                    Artifact.artifact_id == valid_artifact_id,
                    Artifact.version == valid_version,
                )
            ).scalar_one_or_none()
            if duplicate_exists is not None:
                raise ArtifactDuplicateVersionError()
        else:
            valid_artifact_id = row_id

        artifact = Artifact(
            id=row_id,
            owner_id=self.owner_id,
            artifact_id=valid_artifact_id,
            version=valid_version,
            concept_id=valid_concept_id,
            session_id=valid_session_id,
            lesson_plan_id=valid_plan_id,
            artifact_kind=valid_kind,
            media_type=valid_media_type,
            byte_size=valid_byte_size,
            sha256_digest=valid_digest,
            storage_key=valid_storage_key,
            source_type=valid_source_type,
            source_citation_ids=valid_citations,
            artifact_metadata=valid_metadata,
        )
        if valid_created_at is not None:
            artifact.created_at = valid_created_at
            artifact.updated_at = valid_created_at

        self.session.add(artifact)
        try:
            self.session.flush()
        except IntegrityError as exc:
            exc_str = str(exc)
            if "uq_artifacts_owner_artifact_version" in exc_str:
                raise ArtifactDuplicateVersionError() from None
            if "fk_artifacts_concept" in exc_str:
                raise ArtifactConceptNotFoundError() from None
            if "fk_artifacts_lesson_plan" in exc_str:
                raise ArtifactNotFoundError(ERROR_LESSON_PLAN_NOT_FOUND) from None
            raise

        return _to_snapshot(artifact)

    def create_version(
        self,
        artifact_id: UUID | str,
        *,
        byte_size: int,
        storage_key: str,
        sha256_digest: Optional[str] = None,
        digest: Optional[str] = None,
        media_type: Optional[str] = None,
        artifact_kind: Optional[str] = None,
        kind: Optional[str] = None,
        version: Optional[int] = None,
        concept_id: Optional[UUID | str] = None,
        session_id: Optional[UUID | str] = None,
        lesson_plan_id: Optional[UUID | str] = None,
        source_type: Optional[str] = None,
        source_citation_ids: Optional[Sequence[str]] = None,
        citation_ids: Optional[Sequence[str]] = None,
        provenance: Optional[Sequence[str] | dict[str, Any]] = None,
        metadata: Optional[dict[str, Any]] = None,
        artifact_metadata: Optional[dict[str, Any]] = None,
    ) -> ArtifactSnapshot:
        """Create a new version of an existing owned artifact."""
        aid = _validate_uuid(artifact_id, "artifact_id")

        # Get latest existing version for defaults and ownership check
        latest = self.session.execute(
            select(Artifact).where(
                Artifact.owner_id == self.owner_id,
                Artifact.artifact_id == aid,
            ).order_by(Artifact.version.desc()).limit(1)
        ).scalar_one_or_none()

        if latest is None:
            raise ArtifactNotFoundError()

        target_version = version if version is not None else latest.version + 1
        target_kind = artifact_kind if artifact_kind is not None else (kind if kind is not None else latest.artifact_kind)
        target_media_type = media_type if media_type is not None else latest.media_type
        target_concept_id = concept_id if concept_id is not None else latest.concept_id
        target_session_id = session_id if session_id is not None else latest.session_id
        target_plan_id = lesson_plan_id if lesson_plan_id is not None else latest.lesson_plan_id
        target_source_type = source_type if source_type is not None else latest.source_type

        return self.create(
            artifact_id=aid,
            version=target_version,
            artifact_kind=target_kind,
            media_type=target_media_type,
            byte_size=byte_size,
            storage_key=storage_key,
            sha256_digest=sha256_digest,
            digest=digest,
            concept_id=target_concept_id,
            session_id=target_session_id,
            lesson_plan_id=target_plan_id,
            source_type=target_source_type,
            source_citation_ids=source_citation_ids,
            citation_ids=citation_ids,
            provenance=provenance,
            metadata=metadata,
            artifact_metadata=artifact_metadata,
        )

    def get(
        self,
        artifact_id_or_row_id: UUID | str,
        version: Optional[int] = None,
    ) -> ArtifactSnapshot:
        """Retrieve an owned artifact snapshot by artifact_id or row id."""
        target_id = _validate_uuid(artifact_id_or_row_id, "artifact_id")

        if version is not None:
            valid_v = _validate_version(version)
            stmt = select(Artifact).where(
                Artifact.owner_id == self.owner_id,
                (Artifact.artifact_id == target_id) | (Artifact.id == target_id),
                Artifact.version == valid_v,
            )
            item = self.session.execute(stmt).scalar_one_or_none()
            if item is None:
                raise ArtifactNotFoundError()
            return _to_snapshot(item)

        # Try by artifact_id first (latest version)
        stmt_artifact = (
            select(Artifact)
            .where(
                Artifact.owner_id == self.owner_id,
                Artifact.artifact_id == target_id,
            )
            .order_by(Artifact.version.desc())
            .limit(1)
        )
        item = self.session.execute(stmt_artifact).scalar_one_or_none()
        if item is not None:
            return _to_snapshot(item)

        # Fall back to row id
        stmt_row = select(Artifact).where(
            Artifact.owner_id == self.owner_id,
            Artifact.id == target_id,
        )
        item = self.session.execute(stmt_row).scalar_one_or_none()
        if item is None:
            raise ArtifactNotFoundError()
        return _to_snapshot(item)

    def get_by_id(self, row_id: UUID | str) -> ArtifactSnapshot:
        """Retrieve an owned artifact snapshot by exact row id."""
        rid = _validate_uuid(row_id, "artifact_id")
        stmt = select(Artifact).where(
            Artifact.owner_id == self.owner_id,
            Artifact.id == rid,
        )
        item = self.session.execute(stmt).scalar_one_or_none()
        if item is None:
            raise ArtifactNotFoundError()
        return _to_snapshot(item)

    def get_version(self, artifact_id: UUID | str, version: int) -> ArtifactSnapshot:
        """Retrieve a specific version of an owned artifact."""
        aid = _validate_uuid(artifact_id, "artifact_id")
        valid_v = _validate_version(version)
        stmt = select(Artifact).where(
            Artifact.owner_id == self.owner_id,
            Artifact.artifact_id == aid,
            Artifact.version == valid_v,
        )
        item = self.session.execute(stmt).scalar_one_or_none()
        if item is None:
            raise ArtifactNotFoundError()
        return _to_snapshot(item)

    def get_latest_version(self, artifact_id: UUID | str) -> ArtifactSnapshot:
        """Retrieve the latest version of an owned artifact."""
        aid = _validate_uuid(artifact_id, "artifact_id")
        stmt = (
            select(Artifact)
            .where(
                Artifact.owner_id == self.owner_id,
                Artifact.artifact_id == aid,
            )
            .order_by(Artifact.version.desc())
            .limit(1)
        )
        item = self.session.execute(stmt).scalar_one_or_none()
        if item is None:
            raise ArtifactNotFoundError()
        return _to_snapshot(item)

    def list_versions(self, artifact_id: UUID | str) -> list[ArtifactSnapshot]:
        """List all versions of an artifact in deterministic ascending order."""
        aid = _validate_uuid(artifact_id, "artifact_id")
        stmt = (
            select(Artifact)
            .where(
                Artifact.owner_id == self.owner_id,
                Artifact.artifact_id == aid,
            )
            .order_by(Artifact.version.asc())
        )
        items = self.session.scalars(stmt).all()
        if not items:
            raise ArtifactNotFoundError()
        return [_to_snapshot(m) for m in items]

    get_history = list_versions

    def list(
        self,
        *,
        limit: int = DEFAULT_LIST_LIMIT,
        after_id: Optional[UUID | str] = None,
        concept_id: Optional[UUID | str] = None,
        session_id: Optional[UUID | str] = None,
        lesson_plan_id: Optional[UUID | str] = None,
        artifact_kind: Optional[str] = None,
        kind: Optional[str] = None,
        media_type: Optional[str] = None,
        source_type: Optional[str] = None,
        artifact_id: Optional[UUID | str] = None,
    ) -> list[ArtifactSnapshot]:
        """List owned artifacts using deterministic keyset pagination."""
        valid_limit = _validate_limit(limit)

        stmt = select(Artifact).where(Artifact.owner_id == self.owner_id)

        if after_id is not None:
            aid = _validate_uuid(after_id, "after_id")
            stmt = stmt.where(Artifact.id > aid)

        if artifact_id is not None:
            valid_aid = _validate_uuid(artifact_id, "artifact_id")
            stmt = stmt.where(Artifact.artifact_id == valid_aid)

        if concept_id is not None:
            cid = _validate_uuid(concept_id, "concept_id")
            stmt = stmt.where(Artifact.concept_id == cid)

        if session_id is not None:
            sid = _validate_uuid(session_id, "session_id")
            stmt = stmt.where(Artifact.session_id == sid)

        if lesson_plan_id is not None:
            lpid = _validate_uuid(lesson_plan_id, "lesson_plan_id")
            stmt = stmt.where(Artifact.lesson_plan_id == lpid)

        resolved_kind = artifact_kind if artifact_kind is not None else kind
        if resolved_kind is not None:
            valid_kind = _validate_artifact_kind(resolved_kind)
            stmt = stmt.where(Artifact.artifact_kind == valid_kind)

        if media_type is not None:
            valid_mt = _validate_media_type(media_type)
            stmt = stmt.where(Artifact.media_type == valid_mt)

        if source_type is not None:
            valid_st = _validate_source_type(source_type)
            stmt = stmt.where(Artifact.source_type == valid_st)

        stmt = stmt.order_by(Artifact.id.asc()).limit(valid_limit)
        items = self.session.scalars(stmt).all()
        return [_to_snapshot(m) for m in items]

    list_artifacts = list

    def delete(
        self,
        artifact_id_or_row_id: UUID | str,
        version: Optional[int] = None,
    ) -> None:
        """Delete an owned artifact or specific version.

        Caller owns transaction management; this method flushes changes.
        """
        target_id = _validate_uuid(artifact_id_or_row_id, "artifact_id")

        if version is not None:
            valid_v = _validate_version(version)
            stmt = select(Artifact).where(
                Artifact.owner_id == self.owner_id,
                (Artifact.artifact_id == target_id) | (Artifact.id == target_id),
                Artifact.version == valid_v,
            )
            items = self.session.scalars(stmt).all()
            if not items:
                raise ArtifactNotFoundError()
            for it in items:
                self.session.delete(it)
            self.session.flush()
            return

        # Delete all versions of the artifact or row
        stmt = select(Artifact).where(
            Artifact.owner_id == self.owner_id,
            (Artifact.artifact_id == target_id) | (Artifact.id == target_id),
        )
        items = self.session.scalars(stmt).all()
        if not items:
            raise ArtifactNotFoundError()
        for it in items:
            self.session.delete(it)
        self.session.flush()

    delete_artifact = delete
