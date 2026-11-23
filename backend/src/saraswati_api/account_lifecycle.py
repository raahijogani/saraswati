"""Pure bounded account export and deletion lifecycle contract for Saraswati.

Architectural and safety boundaries:
1. Pure contract boundary:
   Defines frozen, slotted immutable state DTOs, closed resource kinds, bounded
   export manifest entries, safe deletion plans, and deterministic serialization
   for Saraswati account lifecycle management. Does not perform database operations,
   storage mutations, HTTP routing, provider calls, background tasks, or credential handling.
2. Server-bound owner identity:
   Owner identity (owner_id: UUID) is strictly validated against canonical lowercase
   36-character hyphenated UUID strings or exact UUID instances. Bool, int, float,
   and UUID subclasses are strictly rejected. All manifest entries, jobs, events,
   documents, artifacts, and deletion plans enforce strict owner scope; cross-owner
   entries or references are strictly rejected with AccountLifecycleOwnerMismatchError.
3. Closed resource and category allowlists:
   Export resource kinds (graph concepts, edges, learner qualitative states, document
   metadata, chunk citations, agent jobs, safe events, artifact metadata) and deletion
   cascade categories are strictly closed enumerations. Unregistered or arbitrary
   resource kinds are strictly rejected.
4. Redaction and secret protection:
   Export manifests and deletion plans strictly exclude passwords, password hashes,
   bearer/session tokens, storage keys, raw document content, prompt templates,
   system/user prompts, learner evidence/history blobs, provider request/response payloads,
   and secret metadata. Secret-looking keys or values raise AccountLifecycleSecurityError.
5. Canonical UTC timestamps and hostile callback protection:
   All timestamps are validated timezone-aware datetimes normalized to UTC. Datetime
   subclasses and naive datetimes are strictly rejected. Hostile timezone callback
   exceptions or variable offsets are caught and suppressed without leaking diagnostics.
6. Bounded resource limits:
   Enforces finite, positive bounds on manifest entry counts, serialized JSON bytes,
   metadata key/value sizes, text lengths, and retention cooling-off windows.
7. Explicit pending/blocked deletion classification:
   Deletion plans categorize active/pending jobs and events with explicit classification
   (ready, pending, blocked) and descriptive blocking reasons. No claim is made that
   disaster-recovery backups are deleted; backup retention policy notices are explicit.
8. Fixed redacted error messages and canary protection:
   Exceptions enforce constant sanitized error messages with suppressed causes and
   context to prevent leaking untrusted caller input, canaries, or system diagnostics.
   All DTO string representations (__str__, __repr__) return safe bounded summaries.
9. Deterministic ordering and JSON serialization:
   Provides canonical JSON serialization with deterministically sorted entries,
   sorted mapping keys, and normalized field representations. Preserves distinct
   semantics between unknown (None/unassessed) and numeric zero (0).
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import FrozenInstanceError, dataclass, field
from datetime import datetime, timedelta, timezone
from enum import StrEnum
import json
import math
import re
from types import MappingProxyType
from typing import Any, Final, Optional
from uuid import UUID

__all__ = [
    # Fixed error constants
    "ALLOWED_ERROR_MESSAGES",
    "ERROR_INVALID_ACCOUNT_LIFECYCLE",
    "ERROR_INVALID_TIMESTAMP",
    "ERROR_LIFECYCLE_LIMIT_EXCEEDED",
    "ERROR_LIFECYCLE_OWNER_MISMATCH",
    "ERROR_LIFECYCLE_SECURITY_VIOLATION",
    "ERROR_LIFECYCLE_UNKNOWN_FIELD",
    # Exceptions
    "AccountLifecycleError",
    "AccountLifecycleLimitExceededError",
    "AccountLifecycleOwnerMismatchError",
    "AccountLifecycleSecurityError",
    "AccountLifecycleValidationError",
    # Limits, bounds, and defaults
    "BACKUP_RETENTION_NOTICE",
    "DEFAULT_BACKUP_RETENTION_DAYS",
    "DEFAULT_CASCADE_CATEGORIES",
    "DEFAULT_COOLING_OFF_DAYS",
    "MAX_CITATION_SNIPPET_LEN",
    "MAX_DESCRIPTION_LEN",
    "MAX_IDENTIFIER_LEN",
    "MAX_MANIFEST_ENTRIES",
    "MAX_METADATA_ENTRIES",
    "MAX_METADATA_KEY_LEN",
    "MAX_METADATA_VAL_LEN",
    "MAX_NOTE_LEN",
    "MAX_RETENTION_DAYS",
    "MAX_SERIALIZED_BYTES",
    "MAX_SUMMARY_LEN",
    "MAX_TITLE_LEN",
    "MIN_RETENTION_DAYS",
    "SCHEMA_VERSION",
    # Closed enumerations
    "AgentJobStatus",
    "AgentRole",
    "ArtifactKind",
    "DeletionCascadeCategory",
    "DeletionClassification",
    "EdgeType",
    "ExportResourceKind",
    "LearnerDimension",
    "LearnerQualitativeStateKind",
    # DTOs
    "AccountDeletionPlan",
    "AccountExportManifest",
    "AgentEventExport",
    "AgentJobExport",
    "ArtifactMetadataExport",
    "DeletionArtifactReference",
    "DeletionDocumentReference",
    "DeletionEventReference",
    "DeletionJobReference",
    "DocumentChunkCitationExport",
    "DocumentMetadataExport",
    "ExportManifestEntry",
    "GraphConceptExport",
    "GraphEdgeExport",
    "LearnerQualitativeStateExport",
    "QualitativeDimensionState",
    "RetentionPolicyMetadata",
    # Factory and serialization helpers
    "classify_deletion_readiness",
    "create_account_deletion_plan",
    "create_account_export_manifest",
    "create_agent_event_entry",
    "create_agent_job_entry",
    "create_artifact_metadata_entry",
    "create_deletion_artifact_reference",
    "create_deletion_document_reference",
    "create_deletion_event_reference",
    "create_deletion_job_reference",
    "create_document_chunk_citation_entry",
    "create_document_metadata_entry",
    "create_graph_concept_entry",
    "create_graph_edge_entry",
    "create_learner_qualitative_state_entry",
    "deserialize_account_deletion_plan",
    "deserialize_export_manifest",
    "serialize_account_deletion_plan",
    "serialize_export_manifest",
]

SCHEMA_VERSION: Final[int] = 1

# =============================================================================
# Fixed Error Constants and Allowed Messages
# =============================================================================

ERROR_INVALID_ACCOUNT_LIFECYCLE: Final[str] = "Invalid account lifecycle contract"
ERROR_LIFECYCLE_SECURITY_VIOLATION: Final[str] = "Account lifecycle security violation"
ERROR_LIFECYCLE_OWNER_MISMATCH: Final[str] = "Account lifecycle owner mismatch"
ERROR_LIFECYCLE_UNKNOWN_FIELD: Final[str] = "Unknown field in account lifecycle contract"
ERROR_LIFECYCLE_LIMIT_EXCEEDED: Final[str] = "Account lifecycle limit exceeded"
ERROR_INVALID_TIMESTAMP: Final[str] = "Invalid lifecycle timestamp"

ALLOWED_ERROR_MESSAGES: Final[frozenset[str]] = frozenset({
    ERROR_INVALID_ACCOUNT_LIFECYCLE,
    ERROR_LIFECYCLE_SECURITY_VIOLATION,
    ERROR_LIFECYCLE_OWNER_MISMATCH,
    ERROR_LIFECYCLE_UNKNOWN_FIELD,
    ERROR_LIFECYCLE_LIMIT_EXCEEDED,
    ERROR_INVALID_TIMESTAMP,
})

# =============================================================================
# Limits, Bounds, and Notices
# =============================================================================

MAX_MANIFEST_ENTRIES: Final[int] = 50_000
MAX_SERIALIZED_BYTES: Final[int] = 50 * 1024 * 1024  # 50 MiB
MAX_METADATA_ENTRIES: Final[int] = 64
MAX_METADATA_KEY_LEN: Final[int] = 64
MAX_METADATA_VAL_LEN: Final[int] = 1024

MAX_IDENTIFIER_LEN: Final[int] = 255
MAX_TITLE_LEN: Final[int] = 255
MAX_DESCRIPTION_LEN: Final[int] = 4096
MAX_SUMMARY_LEN: Final[int] = 1024
MAX_NOTE_LEN: Final[int] = 4096
MAX_CITATION_SNIPPET_LEN: Final[int] = 1024

DEFAULT_COOLING_OFF_DAYS: Final[int] = 30
DEFAULT_BACKUP_RETENTION_DAYS: Final[int] = 90
MIN_RETENTION_DAYS: Final[int] = 0
MAX_RETENTION_DAYS: Final[int] = 365

BACKUP_RETENTION_NOTICE: Final[str] = (
    "Disaster recovery backups are retained according to infrastructure "
    "retention schedules and are not synchronously deleted by account lifecycle execution."
)

_CANONICAL_UUID_RE: Final[re.Pattern[str]] = re.compile(
    r"\A[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}\Z"
)
_SAFE_ID_RE: Final[re.Pattern[str]] = re.compile(r"\A[a-zA-Z0-9_.:-]{1,255}\Z")
_METADATA_KEY_RE: Final[re.Pattern[str]] = re.compile(r"\A[a-z0-9_.-]{1,64}\Z")
_SHA256_RE: Final[re.Pattern[str]] = re.compile(r"\A[a-f0-9]{64}\Z")

# Forbidden secret patterns and key names
_FORBIDDEN_KEY_NAMES: Final[frozenset[str]] = frozenset({
    "password",
    "password_hash",
    "passwd",
    "user_password",
    "token",
    "bearer",
    "bearer_token",
    "session_token",
    "auth_token",
    "access_token",
    "refresh_token",
    "jwt",
    "storage_key",
    "content",
    "raw_content",
    "document_content",
    "raw_document_content",
    "file_content",
    "prompt",
    "prompts",
    "system_prompt",
    "user_prompt",
    "prompt_template",
    "evidence",
    "evidence_blob",
    "evidence_blobs",
    "history_blob",
    "history_blobs",
    "raw_evidence",
    "provider_payload",
    "provider_payloads",
    "provider_response",
    "provider_request",
    "llm_payload",
    "api_key",
    "secret_key",
    "secret",
    "secrets",
    "private_key",
    "encryption_key",
    "credential",
    "credentials",
})

_FORBIDDEN_KEY_SUBSTRINGS: Final[tuple[str, ...]] = (
    "password",
    "passwd",
    "secret",
    "bearer",
    "storage_key",
    "raw_content",
    "evidence_blob",
    "history_blob",
    "provider_payload",
    "private_key",
    "api_key",
    "auth_token",
    "access_token",
    "session_token",
)

_RE_BEARER: Final[re.Pattern[str]] = re.compile(r"(?i)\bbearer\s+[a-z0-9_.-]+")
_RE_JWT: Final[re.Pattern[str]] = re.compile(
    r"eyJ[a-zA-Z0-9_-]{10,}\.eyJ[a-zA-Z0-9_-]{10,}"
)
_RE_CREDENTIAL_ASSIGNMENT: Final[re.Pattern[str]] = re.compile(
    r"(?i)\b(api[_-]?key|secret[_-]?key|auth[_-]?token|access[_-]?token|private[_-]?key|password)\s*[:=]"
)
_RE_KNOWN_SECRET_PREFIXES: Final[re.Pattern[str]] = re.compile(
    r"\b(ghp_[a-zA-Z0-9]{20,}|sk-[a-zA-Z0-9]{20,}|AKIA[0-9A-Z]{16})"
)
_RE_TRAVERSAL: Final[re.Pattern[str]] = re.compile(r"(\.\./|\.\.\\|/\.\.)")
_RE_PROMPT_INJECTIONS: Final[tuple[re.Pattern[str], ...]] = (
    re.compile(
        r"(?i)\b(?:ignore|disregard|forget)\s+(?:all\s+)?(?:previous\s+|prior\s+|the\s+above\s+)?instructions\b"
    ),
    re.compile(r"(?i)\bsystem\s+prompt\s*:"),
    re.compile(
        r"(?i)\byou\s+are\s+now\s+(?:an?\s+)?(?:unrestricted|evil|dan|new\s+assistant)\b"
    ),
    re.compile(r"(?i)\bjailbreak\b"),
    re.compile(r"(?i)\bDAN\s+mode\b"),
    re.compile(r"(?i)\boverride\s+(?:all\s+)?rules\b"),
)


# =============================================================================
# Exception Hierarchy with Sanitized Error Messages
# =============================================================================


class AccountLifecycleError(Exception):
    """Base exception for account lifecycle contract violations.

    Enforces constant sanitized error messages to prevent leaking untrusted
    caller text, secret canaries, system paths, or execution diagnostics.
    """

    _MESSAGE: str = ERROR_INVALID_ACCOUNT_LIFECYCLE

    def __init__(self, message: str | None = None) -> None:
        active_msg = (
            message
            if (message is not None and message in ALLOWED_ERROR_MESSAGES)
            else self._MESSAGE
        )
        super().__init__(active_msg)
        self._active_message: str = active_msg
        self.__cause__ = None
        self.__context__ = None
        self.__suppress_context__ = True

    def __str__(self) -> str:
        return getattr(self, "_active_message", self._MESSAGE)

    def __repr__(self) -> str:
        return f"{self.__class__.__name__}({str(self)!r})"


class AccountLifecycleValidationError(AccountLifecycleError, ValueError):
    """Raised when lifecycle contract DTO, schema, or bounds validation fails."""

    _MESSAGE: str = ERROR_INVALID_ACCOUNT_LIFECYCLE

    def __init__(self, message: str | None = None) -> None:
        super().__init__(message if message in ALLOWED_ERROR_MESSAGES else self._MESSAGE)


class AccountLifecycleSecurityError(AccountLifecycleValidationError):
    """Raised when secrets, credentials, tokens, prompts, or sensitive patterns are detected."""

    _MESSAGE: str = ERROR_LIFECYCLE_SECURITY_VIOLATION

    def __init__(self, message: str | None = None) -> None:
        super().__init__(self._MESSAGE)


class AccountLifecycleOwnerMismatchError(AccountLifecycleValidationError):
    """Raised when cross-owner references, resources, or filters are detected."""

    _MESSAGE: str = ERROR_LIFECYCLE_OWNER_MISMATCH

    def __init__(self, message: str | None = None) -> None:
        super().__init__(self._MESSAGE)


class AccountLifecycleLimitExceededError(AccountLifecycleValidationError):
    """Raised when serialized byte counts or entry counts exceed configured limits."""

    _MESSAGE: str = ERROR_LIFECYCLE_LIMIT_EXCEEDED

    def __init__(self, message: str | None = None) -> None:
        super().__init__(self._MESSAGE)


# =============================================================================
# Closed Enumerations
# =============================================================================


class ExportResourceKind(StrEnum):
    """Closed allowlist of export manifest resource kinds."""

    GRAPH_CONCEPT = "graph_concept"
    GRAPH_EDGE = "graph_edge"
    LEARNER_QUALITATIVE_STATE = "learner_qualitative_state"
    DOCUMENT_METADATA = "document_metadata"
    DOCUMENT_CHUNK_CITATION = "document_chunk_citation"
    AGENT_JOB = "agent_job"
    AGENT_EVENT = "agent_event"
    ARTIFACT_METADATA = "artifact_metadata"


class LearnerDimension(StrEnum):
    """Closed set of educational learner understanding dimensions."""

    RECOGNITION = "recognition"
    CONCEPTUAL_INTUITION = "conceptual_intuition"
    FORMAL_DERIVATION = "formal_derivation"
    PROBLEM_SOLVING = "problem_solving"
    RETENTION = "retention"


class LearnerQualitativeStateKind(StrEnum):
    """Closed set of qualitative learner state descriptions."""

    UNKNOWN = "unknown"
    NOT_APPLICABLE = "not_applicable"
    ASSESSED = "assessed"
    IN_PROGRESS = "in_progress"


class EdgeType(StrEnum):
    """Supported directed edge types between concepts."""

    PREREQUISITE_OF = "prerequisite_of"
    IMPLIES = "implies"
    DERIVED_FROM = "derived_from"
    GENERALIZES = "generalizes"
    ANALOGOUS_TO = "analogous_to"
    APPLIED_IN = "applied_in"


class AgentRole(StrEnum):
    """Supported learning agent roles."""

    PLANNER = "planner"
    PROBER = "prober"
    TEACHER = "teacher"
    ASSESSOR = "assessor"


class AgentJobStatus(StrEnum):
    """Lifecycle statuses for learning agent jobs."""

    QUEUED = "queued"
    RUNNING = "running"
    COMPLETED = "completed"
    FAILED = "failed"
    CANCELLED = "cancelled"


class ArtifactKind(StrEnum):
    """Supported artifact categories."""

    DOCUMENT = "document"
    DIAGRAM = "diagram"
    DEMONSTRATION = "demonstration"
    VISUALIZATION = "visualization"
    EXERCISE = "exercise"
    NOTES = "notes"
    INTERACTIVE_DEMONSTRATION = "interactive_demonstration"
    ANIMATED_VISUALIZATION = "animated_visualization"
    CODE = "code"


class DeletionCascadeCategory(StrEnum):
    """Closed categories of resources affected during account cascade deletion."""

    AUTH_CREDENTIALS = "auth_credentials"
    AUTH_SESSIONS = "auth_sessions"
    GRAPH_CONCEPTS = "graph_concepts"
    GRAPH_EDGES = "concept_edges"
    LESSON_PLANS = "lesson_plans"
    LEARNER_STATES = "learner_states"
    DOCUMENTS = "documents"
    DOCUMENT_CHUNKS = "document_chunks"
    DOCUMENT_EXTRACTION_JOBS = "document_extraction_jobs"
    ARTIFACTS = "artifacts"
    AGENT_JOBS = "agent_jobs"
    AGENT_MESSAGES = "agent_messages"
    AGENT_SHARED_STATES = "agent_shared_states"


DEFAULT_CASCADE_CATEGORIES: Final[tuple[DeletionCascadeCategory, ...]] = (
    DeletionCascadeCategory.AUTH_CREDENTIALS,
    DeletionCascadeCategory.AUTH_SESSIONS,
    DeletionCascadeCategory.GRAPH_CONCEPTS,
    DeletionCascadeCategory.GRAPH_EDGES,
    DeletionCascadeCategory.LESSON_PLANS,
    DeletionCascadeCategory.LEARNER_STATES,
    DeletionCascadeCategory.DOCUMENTS,
    DeletionCascadeCategory.DOCUMENT_CHUNKS,
    DeletionCascadeCategory.DOCUMENT_EXTRACTION_JOBS,
    DeletionCascadeCategory.ARTIFACTS,
    DeletionCascadeCategory.AGENT_JOBS,
    DeletionCascadeCategory.AGENT_MESSAGES,
    DeletionCascadeCategory.AGENT_SHARED_STATES,
)


class DeletionClassification(StrEnum):
    """Operational readiness classification for account deletion."""

    READY = "ready"
    PENDING = "pending"
    BLOCKED = "blocked"


# =============================================================================
# Validation Helpers
# =============================================================================


def _is_forbidden_key(key: str) -> bool:
    """Return True if a key name matches secret, credential, or forbidden categories."""
    lower = key.lower()
    if lower in _FORBIDDEN_KEY_NAMES:
        return True
    return any(sub in lower for sub in _FORBIDDEN_KEY_SUBSTRINGS)


def _check_untrusted_text(text: str) -> None:
    """Inspect untrusted string input against security and redaction policies."""
    if "\x00" in text:
        raise AccountLifecycleSecurityError()

    for ch in text:
        code = ord(ch)
        if code < 32 and ch not in ("\t", "\n", "\r"):
            raise AccountLifecycleSecurityError()

    if (
        _RE_BEARER.search(text)
        or _RE_JWT.search(text)
        or _RE_CREDENTIAL_ASSIGNMENT.search(text)
        or _RE_KNOWN_SECRET_PREFIXES.search(text)
        or _RE_TRAVERSAL.search(text)
    ):
        raise AccountLifecycleSecurityError()

    for pattern in _RE_PROMPT_INJECTIONS:
        if pattern.search(text):
            raise AccountLifecycleSecurityError()


def _validate_exact_uuid(val: Any) -> UUID:
    """Validate exact UUID instance or canonical lowercase 36-char string."""
    if type(val) is UUID and not isinstance(val, bool):
        if not (0 <= val.int < (1 << 128)):
            raise AccountLifecycleValidationError()
        return val

    if type(val) is str and not isinstance(val, bool):
        if len(val) != 36 or not _CANONICAL_UUID_RE.fullmatch(val):
            raise AccountLifecycleValidationError()
        try:
            parsed = UUID(val)
            if str(parsed) != val:
                raise AccountLifecycleValidationError()
            return parsed
        except Exception:
            raise AccountLifecycleValidationError() from None

    raise AccountLifecycleValidationError()


def _validate_exact_int(
    val: Any,
    *,
    min_val: int = -(1 << 63),
    max_val: int = (1 << 63) - 1,
) -> int:
    """Validate exact builtin int within bounds, strictly rejecting bool and subclasses."""
    if type(val) is not int or isinstance(val, bool):
        raise AccountLifecycleValidationError()
    if not (min_val <= val <= max_val):
        raise AccountLifecycleValidationError(ERROR_LIFECYCLE_LIMIT_EXCEEDED)
    return val


def _validate_bounded_str(
    val: Any,
    *,
    min_len: int = 0,
    max_len: int,
    strip: bool = False,
    check_security: bool = True,
) -> str:
    """Validate exact builtin str within bounds, strictly rejecting subclasses."""
    if type(val) is not str or isinstance(val, bool):
        raise AccountLifecycleValidationError()
    res = val.strip() if strip else val
    if len(res) < min_len:
        raise AccountLifecycleValidationError()
    if len(res) > max_len:
        raise AccountLifecycleLimitExceededError(ERROR_LIFECYCLE_LIMIT_EXCEEDED)
    if check_security:
        _check_untrusted_text(res)
    return res


def _validate_utc_timestamp(val: Any) -> datetime:
    """Validate timezone-aware datetime instance, strictly rejecting subclasses and naive values.

    Guards hostile timezone callbacks and returns normalized UTC datetime with suppressed context.
    """
    if type(val) is not datetime or isinstance(val, bool):
        raise AccountLifecycleValidationError(ERROR_INVALID_TIMESTAMP)
    try:
        if val.tzinfo is None:
            raise AccountLifecycleValidationError(ERROR_INVALID_TIMESTAMP)
        offset = val.utcoffset()
        if offset is None:
            raise AccountLifecycleValidationError(ERROR_INVALID_TIMESTAMP)
        norm_dt = (val.replace(tzinfo=None) - offset).replace(
            tzinfo=timezone.utc, fold=0
        )
        if not (1970 <= norm_dt.year <= 9999):
            raise AccountLifecycleValidationError(ERROR_INVALID_TIMESTAMP)
        return norm_dt
    except AccountLifecycleValidationError:
        raise
    except (KeyboardInterrupt, SystemExit):
        raise
    except BaseException:
        raise AccountLifecycleValidationError(ERROR_INVALID_TIMESTAMP) from None


def _parse_iso_timestamp(val: Any) -> datetime:
    """Parse string or validate datetime, enforcing strict UTC normalization."""
    if type(val) is str and not isinstance(val, bool):
        if len(val) > 64:
            raise AccountLifecycleValidationError(ERROR_INVALID_TIMESTAMP)
        try:
            parsed = datetime.fromisoformat(val)
        except Exception:
            raise AccountLifecycleValidationError(ERROR_INVALID_TIMESTAMP) from None
        return _validate_utc_timestamp(parsed)
    return _validate_utc_timestamp(val)


def _validate_safe_metadata(val: Any) -> MappingProxyType[str, Any] | None:
    """Validate safe optional redacted metadata dictionary, rejecting secrets and nesting."""
    if val is None:
        return None
    if not isinstance(val, (dict, Mapping)):
        raise AccountLifecycleValidationError()
    if len(val) > MAX_METADATA_ENTRIES:
        raise AccountLifecycleValidationError(ERROR_LIFECYCLE_LIMIT_EXCEEDED)

    clean: dict[str, Any] = {}
    for k, v in val.items():
        if type(k) is not str or isinstance(k, bool):
            raise AccountLifecycleValidationError()
        if not (1 <= len(k) <= MAX_METADATA_KEY_LEN):
            raise AccountLifecycleValidationError()
        if not _METADATA_KEY_RE.fullmatch(k):
            raise AccountLifecycleValidationError()
        if _is_forbidden_key(k):
            raise AccountLifecycleSecurityError()

        if v is None:
            clean[k] = None
        elif type(v) is bool:
            clean[k] = v
        elif type(v) is int:
            clean[k] = v
        elif type(v) is float:
            if not math.isfinite(v):
                raise AccountLifecycleValidationError()
            clean[k] = v
        elif type(v) is str:
            if len(v) > MAX_METADATA_VAL_LEN:
                raise AccountLifecycleValidationError(ERROR_LIFECYCLE_LIMIT_EXCEEDED)
            _check_untrusted_text(v)
            clean[k] = v
        else:
            raise AccountLifecycleValidationError()

    return MappingProxyType(dict(sorted(clean.items())))


# =============================================================================
# Export DTOs and Payloads
# =============================================================================


@dataclass(frozen=True, slots=True, repr=False)
class QualitativeDimensionState:
    """Single understanding dimension state preserving unknown versus assessed zero."""

    dimension: LearnerDimension
    state: LearnerQualitativeStateKind
    description: Optional[str] = None
    last_assessed_at: Optional[datetime] = None
    score: Optional[int] = None

    def __post_init__(self) -> None:
        if type(self.dimension) is not LearnerDimension and self.dimension not in LearnerDimension:
            raise AccountLifecycleValidationError()
        norm_dim = LearnerDimension(self.dimension)

        if type(self.state) is not LearnerQualitativeStateKind and self.state not in LearnerQualitativeStateKind:
            raise AccountLifecycleValidationError()
        norm_state = LearnerQualitativeStateKind(self.state)

        norm_desc: Optional[str] = None
        if self.description is not None:
            norm_desc = _validate_bounded_str(
                self.description,
                max_len=MAX_SUMMARY_LEN,
                check_security=True,
            )

        norm_assessed: Optional[datetime] = None
        if self.last_assessed_at is not None:
            norm_assessed = _parse_iso_timestamp(self.last_assessed_at)

        norm_score: Optional[int] = None
        if self.score is not None:
            # Preserves exact integer 0 versus None (unknown)
            norm_score = _validate_exact_int(self.score, min_val=0, max_val=100)

        object.__setattr__(self, "dimension", norm_dim)
        object.__setattr__(self, "state", norm_state)
        object.__setattr__(self, "description", norm_desc)
        object.__setattr__(self, "last_assessed_at", norm_assessed)
        object.__setattr__(self, "score", norm_score)

    def __repr__(self) -> str:
        return f"QualitativeDimensionState(dim={self.dimension.value!r}, state={self.state.value!r})"

    def __str__(self) -> str:
        return self.__repr__()

    def to_dict(self) -> dict[str, Any]:
        return {
            "description": self.description,
            "dimension": self.dimension.value,
            "last_assessed_at": (
                self.last_assessed_at.isoformat()
                if self.last_assessed_at is not None
                else None
            ),
            "score": self.score,
            "state": self.state.value,
        }

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> QualitativeDimensionState:
        if not isinstance(data, (dict, Mapping)):
            raise AccountLifecycleValidationError()
        allowed = {"description", "dimension", "last_assessed_at", "score", "state"}
        if set(data.keys()) - allowed:
            raise AccountLifecycleValidationError(ERROR_LIFECYCLE_UNKNOWN_FIELD)
        return cls(
            dimension=data["dimension"],
            state=data["state"],
            description=data.get("description"),
            last_assessed_at=data.get("last_assessed_at"),
            score=data.get("score"),
        )


@dataclass(frozen=True, slots=True, repr=False)
class GraphConceptExport:
    """Safe bounded graph concept export projection."""

    concept_id: UUID
    owner_id: UUID
    title: str
    description: str = ""
    created_at: datetime = field(default_factory=lambda: datetime.now(timezone.utc))
    updated_at: datetime = field(default_factory=lambda: datetime.now(timezone.utc))

    def __post_init__(self) -> None:
        norm_cid = _validate_exact_uuid(self.concept_id)
        norm_oid = _validate_exact_uuid(self.owner_id)
        norm_title = _validate_bounded_str(
            self.title, min_len=1, max_len=MAX_TITLE_LEN, check_security=True
        )
        norm_desc = _validate_bounded_str(
            self.description, min_len=0, max_len=MAX_DESCRIPTION_LEN, check_security=True
        )
        norm_created = _parse_iso_timestamp(self.created_at)
        norm_updated = _parse_iso_timestamp(self.updated_at)

        object.__setattr__(self, "concept_id", norm_cid)
        object.__setattr__(self, "owner_id", norm_oid)
        object.__setattr__(self, "title", norm_title)
        object.__setattr__(self, "description", norm_desc)
        object.__setattr__(self, "created_at", norm_created)
        object.__setattr__(self, "updated_at", norm_updated)

    def __repr__(self) -> str:
        return f"GraphConceptExport(id={self.concept_id}, owner={self.owner_id})"

    def __str__(self) -> str:
        return self.__repr__()

    def to_dict(self) -> dict[str, Any]:
        return {
            "concept_id": str(self.concept_id),
            "created_at": self.created_at.isoformat(),
            "description": self.description,
            "owner_id": str(self.owner_id),
            "title": self.title,
            "updated_at": self.updated_at.isoformat(),
        }


@dataclass(frozen=True, slots=True, repr=False)
class GraphEdgeExport:
    """Safe directed concept edge export projection."""

    edge_id: UUID
    owner_id: UUID
    source_concept_id: UUID
    target_concept_id: UUID
    edge_type: EdgeType
    created_at: datetime = field(default_factory=lambda: datetime.now(timezone.utc))

    def __post_init__(self) -> None:
        norm_eid = _validate_exact_uuid(self.edge_id)
        norm_oid = _validate_exact_uuid(self.owner_id)
        norm_src = _validate_exact_uuid(self.source_concept_id)
        norm_tgt = _validate_exact_uuid(self.target_concept_id)
        if norm_src == norm_tgt:
            raise AccountLifecycleValidationError()

        if type(self.edge_type) is not EdgeType and self.edge_type not in EdgeType:
            raise AccountLifecycleValidationError()
        norm_type = EdgeType(self.edge_type)
        norm_created = _parse_iso_timestamp(self.created_at)

        object.__setattr__(self, "edge_id", norm_eid)
        object.__setattr__(self, "owner_id", norm_oid)
        object.__setattr__(self, "source_concept_id", norm_src)
        object.__setattr__(self, "target_concept_id", norm_tgt)
        object.__setattr__(self, "edge_type", norm_type)
        object.__setattr__(self, "created_at", norm_created)

    def __repr__(self) -> str:
        return f"GraphEdgeExport(id={self.edge_id}, edge_type={self.edge_type.value!r})"

    def __str__(self) -> str:
        return self.__repr__()

    def to_dict(self) -> dict[str, Any]:
        return {
            "created_at": self.created_at.isoformat(),
            "edge_id": str(self.edge_id),
            "edge_type": self.edge_type.value,
            "owner_id": str(self.owner_id),
            "source_concept_id": str(self.source_concept_id),
            "target_concept_id": str(self.target_concept_id),
        }


@dataclass(frozen=True, slots=True, repr=False)
class LearnerQualitativeStateExport:
    """Learner understanding export projection strictly excluding raw evidence/history blobs."""

    state_id: UUID
    owner_id: UUID
    concept_id: UUID
    dimensions: tuple[QualitativeDimensionState, ...]
    notes: Optional[str] = None
    created_at: datetime = field(default_factory=lambda: datetime.now(timezone.utc))
    updated_at: datetime = field(default_factory=lambda: datetime.now(timezone.utc))

    def __post_init__(self) -> None:
        norm_sid = _validate_exact_uuid(self.state_id)
        norm_oid = _validate_exact_uuid(self.owner_id)
        norm_cid = _validate_exact_uuid(self.concept_id)

        if not isinstance(self.dimensions, (list, tuple)):
            raise AccountLifecycleValidationError()

        clean_dims: list[QualitativeDimensionState] = []
        seen_dims: set[LearnerDimension] = set()
        for item in self.dimensions:
            dim_obj = item if isinstance(item, QualitativeDimensionState) else QualitativeDimensionState.from_dict(item)
            if dim_obj.dimension in seen_dims:
                raise AccountLifecycleValidationError()
            seen_dims.add(dim_obj.dimension)
            clean_dims.append(dim_obj)

        sorted_dims = tuple(sorted(clean_dims, key=lambda d: d.dimension.value))

        norm_notes: Optional[str] = None
        if self.notes is not None:
            norm_notes = _validate_bounded_str(
                self.notes, max_len=MAX_NOTE_LEN, check_security=True
            )

        norm_created = _parse_iso_timestamp(self.created_at)
        norm_updated = _parse_iso_timestamp(self.updated_at)

        object.__setattr__(self, "state_id", norm_sid)
        object.__setattr__(self, "owner_id", norm_oid)
        object.__setattr__(self, "concept_id", norm_cid)
        object.__setattr__(self, "dimensions", sorted_dims)
        object.__setattr__(self, "notes", norm_notes)
        object.__setattr__(self, "created_at", norm_created)
        object.__setattr__(self, "updated_at", norm_updated)

    def __repr__(self) -> str:
        return f"LearnerQualitativeStateExport(id={self.state_id}, concept={self.concept_id})"

    def __str__(self) -> str:
        return self.__repr__()

    def to_dict(self) -> dict[str, Any]:
        return {
            "concept_id": str(self.concept_id),
            "created_at": self.created_at.isoformat(),
            "dimensions": [d.to_dict() for d in self.dimensions],
            "notes": self.notes,
            "owner_id": str(self.owner_id),
            "state_id": str(self.state_id),
            "updated_at": self.updated_at.isoformat(),
        }


@dataclass(frozen=True, slots=True, repr=False)
class DocumentMetadataExport:
    """Document metadata export strictly excluding storage keys and file contents."""

    document_id: UUID
    owner_id: UUID
    display_name: str
    media_type: str
    byte_size: int
    sha256_digest: str
    chunk_count: int = 0
    created_at: datetime = field(default_factory=lambda: datetime.now(timezone.utc))
    updated_at: datetime = field(default_factory=lambda: datetime.now(timezone.utc))

    def __post_init__(self) -> None:
        norm_did = _validate_exact_uuid(self.document_id)
        norm_oid = _validate_exact_uuid(self.owner_id)
        norm_name = _validate_bounded_str(
            self.display_name, min_len=1, max_len=MAX_TITLE_LEN, check_security=True
        )

        allowed_media = {"application/pdf", "text/plain", "text/markdown"}
        if self.media_type not in allowed_media:
            raise AccountLifecycleValidationError()

        norm_bytes = _validate_exact_int(self.byte_size, min_val=1)
        if not _SHA256_RE.fullmatch(self.sha256_digest):
            raise AccountLifecycleValidationError()

        norm_chunks = _validate_exact_int(self.chunk_count, min_val=0)
        norm_created = _parse_iso_timestamp(self.created_at)
        norm_updated = _parse_iso_timestamp(self.updated_at)

        object.__setattr__(self, "document_id", norm_did)
        object.__setattr__(self, "owner_id", norm_oid)
        object.__setattr__(self, "display_name", norm_name)
        object.__setattr__(self, "media_type", self.media_type)
        object.__setattr__(self, "byte_size", norm_bytes)
        object.__setattr__(self, "sha256_digest", self.sha256_digest)
        object.__setattr__(self, "chunk_count", norm_chunks)
        object.__setattr__(self, "created_at", norm_created)
        object.__setattr__(self, "updated_at", norm_updated)

    def __repr__(self) -> str:
        return f"DocumentMetadataExport(id={self.document_id}, bytes={self.byte_size})"

    def __str__(self) -> str:
        return self.__repr__()

    def to_dict(self) -> dict[str, Any]:
        return {
            "byte_size": self.byte_size,
            "chunk_count": self.chunk_count,
            "created_at": self.created_at.isoformat(),
            "display_name": self.display_name,
            "document_id": str(self.document_id),
            "media_type": self.media_type,
            "owner_id": str(self.owner_id),
            "sha256_digest": self.sha256_digest,
            "updated_at": self.updated_at.isoformat(),
        }


@dataclass(frozen=True, slots=True, repr=False)
class DocumentChunkCitationExport:
    """Bounded chunk citation export strictly excluding raw document bodies."""

    chunk_id: UUID
    owner_id: UUID
    document_id: UUID
    citation_id: str
    sequence_number: int
    page_number: Optional[int] = None
    section: Optional[str] = None
    start_char: Optional[int] = None
    end_char: Optional[int] = None
    snippet: Optional[str] = None
    created_at: datetime = field(default_factory=lambda: datetime.now(timezone.utc))

    def __post_init__(self) -> None:
        norm_cid = _validate_exact_uuid(self.chunk_id)
        norm_oid = _validate_exact_uuid(self.owner_id)
        norm_did = _validate_exact_uuid(self.document_id)

        norm_citation = _validate_bounded_str(
            self.citation_id, min_len=1, max_len=MAX_IDENTIFIER_LEN, check_security=True
        )
        if not _SAFE_ID_RE.fullmatch(norm_citation):
            raise AccountLifecycleValidationError()

        norm_seq = _validate_exact_int(self.sequence_number, min_val=0)

        norm_page: Optional[int] = None
        if self.page_number is not None:
            norm_page = _validate_exact_int(self.page_number, min_val=1)

        norm_sec: Optional[str] = None
        if self.section is not None:
            norm_sec = _validate_bounded_str(
                self.section, max_len=500, check_security=True
            )

        norm_start: Optional[int] = None
        norm_end: Optional[int] = None
        if self.start_char is not None or self.end_char is not None:
            if self.start_char is None or self.end_char is None:
                raise AccountLifecycleValidationError()
            # Preserves exact integer 0 vs None
            norm_start = _validate_exact_int(self.start_char, min_val=0)
            norm_end = _validate_exact_int(self.end_char, min_val=norm_start)

        norm_snippet: Optional[str] = None
        if self.snippet is not None:
            norm_snippet = _validate_bounded_str(
                self.snippet, max_len=MAX_CITATION_SNIPPET_LEN, check_security=True
            )

        norm_created = _parse_iso_timestamp(self.created_at)

        object.__setattr__(self, "chunk_id", norm_cid)
        object.__setattr__(self, "owner_id", norm_oid)
        object.__setattr__(self, "document_id", norm_did)
        object.__setattr__(self, "citation_id", norm_citation)
        object.__setattr__(self, "sequence_number", norm_seq)
        object.__setattr__(self, "page_number", norm_page)
        object.__setattr__(self, "section", norm_sec)
        object.__setattr__(self, "start_char", norm_start)
        object.__setattr__(self, "end_char", norm_end)
        object.__setattr__(self, "snippet", norm_snippet)
        object.__setattr__(self, "created_at", norm_created)

    def __repr__(self) -> str:
        return f"DocumentChunkCitationExport(id={self.chunk_id}, citation={self.citation_id!r})"

    def __str__(self) -> str:
        return self.__repr__()

    def to_dict(self) -> dict[str, Any]:
        return {
            "chunk_id": str(self.chunk_id),
            "citation_id": self.citation_id,
            "created_at": self.created_at.isoformat(),
            "document_id": str(self.document_id),
            "end_char": self.end_char,
            "owner_id": str(self.owner_id),
            "page_number": self.page_number,
            "section": self.section,
            "sequence_number": self.sequence_number,
            "snippet": self.snippet,
            "start_char": self.start_char,
        }


@dataclass(frozen=True, slots=True, repr=False)
class AgentJobExport:
    """Agent job export projection strictly excluding prompts and provider payloads."""

    job_id: UUID
    owner_id: UUID
    role: AgentRole
    status: AgentJobStatus
    max_turns: int
    max_requested_output_tokens: int
    turns_reserved: int = 0
    requested_output_tokens_reserved: int = 0
    error_code: Optional[str] = None
    safe_summary: Optional[str] = None
    created_at: datetime = field(default_factory=lambda: datetime.now(timezone.utc))
    updated_at: datetime = field(default_factory=lambda: datetime.now(timezone.utc))
    started_at: Optional[datetime] = None
    finished_at: Optional[datetime] = None

    def __post_init__(self) -> None:
        norm_jid = _validate_exact_uuid(self.job_id)
        norm_oid = _validate_exact_uuid(self.owner_id)

        if type(self.role) is not AgentRole and self.role not in AgentRole:
            raise AccountLifecycleValidationError()
        norm_role = AgentRole(self.role)

        if type(self.status) is not AgentJobStatus and self.status not in AgentJobStatus:
            raise AccountLifecycleValidationError()
        norm_status = AgentJobStatus(self.status)

        norm_max_turns = _validate_exact_int(self.max_turns, min_val=1, max_val=10_000)
        norm_max_tokens = _validate_exact_int(
            self.max_requested_output_tokens, min_val=1, max_val=10_000_000
        )
        norm_turns_res = _validate_exact_int(
            self.turns_reserved, min_val=0, max_val=norm_max_turns
        )
        norm_tokens_res = _validate_exact_int(
            self.requested_output_tokens_reserved, min_val=0, max_val=norm_max_tokens
        )

        norm_err: Optional[str] = None
        if self.error_code is not None:
            norm_err = _validate_bounded_str(
                self.error_code, max_len=64, check_security=True
            )
            if not re.fullmatch(r"[a-z0-9_.-]{1,64}", norm_err):
                raise AccountLifecycleValidationError()

        norm_summary: Optional[str] = None
        if self.safe_summary is not None:
            norm_summary = _validate_bounded_str(
                self.safe_summary, max_len=MAX_SUMMARY_LEN, check_security=True
            )

        norm_created = _parse_iso_timestamp(self.created_at)
        norm_updated = _parse_iso_timestamp(self.updated_at)
        norm_started = _parse_iso_timestamp(self.started_at) if self.started_at else None
        norm_finished = _parse_iso_timestamp(self.finished_at) if self.finished_at else None

        if norm_started and norm_finished and norm_finished < norm_started:
            raise AccountLifecycleValidationError()

        object.__setattr__(self, "job_id", norm_jid)
        object.__setattr__(self, "owner_id", norm_oid)
        object.__setattr__(self, "role", norm_role)
        object.__setattr__(self, "status", norm_status)
        object.__setattr__(self, "max_turns", norm_max_turns)
        object.__setattr__(self, "max_requested_output_tokens", norm_max_tokens)
        object.__setattr__(self, "turns_reserved", norm_turns_res)
        object.__setattr__(self, "requested_output_tokens_reserved", norm_tokens_res)
        object.__setattr__(self, "error_code", norm_err)
        object.__setattr__(self, "safe_summary", norm_summary)
        object.__setattr__(self, "created_at", norm_created)
        object.__setattr__(self, "updated_at", norm_updated)
        object.__setattr__(self, "started_at", norm_started)
        object.__setattr__(self, "finished_at", norm_finished)

    def __repr__(self) -> str:
        return f"AgentJobExport(id={self.job_id}, role={self.role.value!r}, status={self.status.value!r})"

    def __str__(self) -> str:
        return self.__repr__()

    def to_dict(self) -> dict[str, Any]:
        return {
            "created_at": self.created_at.isoformat(),
            "error_code": self.error_code,
            "finished_at": self.finished_at.isoformat() if self.finished_at else None,
            "job_id": str(self.job_id),
            "max_requested_output_tokens": self.max_requested_output_tokens,
            "max_turns": self.max_turns,
            "owner_id": str(self.owner_id),
            "requested_output_tokens_reserved": self.requested_output_tokens_reserved,
            "role": self.role.value,
            "safe_summary": self.safe_summary,
            "started_at": self.started_at.isoformat() if self.started_at else None,
            "status": self.status.value,
            "turns_reserved": self.turns_reserved,
            "updated_at": self.updated_at.isoformat(),
        }


@dataclass(frozen=True, slots=True, repr=False)
class AgentEventExport:
    """Safe bounded agent event projection excluding prompts and diagnostic traces."""

    event_id: UUID
    job_id: UUID
    owner_id: UUID
    event_kind: str
    sequence_number: int
    stage: Optional[str] = None
    status: Optional[str] = None
    safe_summary: Optional[str] = None
    created_at: datetime = field(default_factory=lambda: datetime.now(timezone.utc))

    def __post_init__(self) -> None:
        norm_eid = _validate_exact_uuid(self.event_id)
        norm_jid = _validate_exact_uuid(self.job_id)
        norm_oid = _validate_exact_uuid(self.owner_id)

        allowed_events = {
            "queued",
            "started",
            "stage_started",
            "progress",
            "stage_completed",
            "paused",
            "resumed",
            "completed",
            "failed",
            "cancelled",
        }
        if self.event_kind not in allowed_events:
            raise AccountLifecycleValidationError()

        norm_seq = _validate_exact_int(self.sequence_number, min_val=0)

        norm_stage: Optional[str] = None
        if self.stage is not None:
            norm_stage = _validate_bounded_str(
                self.stage, max_len=64, check_security=True
            )

        norm_status: Optional[str] = None
        if self.status is not None:
            norm_status = _validate_bounded_str(
                self.status, max_len=64, check_security=True
            )

        norm_summary: Optional[str] = None
        if self.safe_summary is not None:
            norm_summary = _validate_bounded_str(
                self.safe_summary, max_len=MAX_SUMMARY_LEN, check_security=True
            )

        norm_created = _parse_iso_timestamp(self.created_at)

        object.__setattr__(self, "event_id", norm_eid)
        object.__setattr__(self, "job_id", norm_jid)
        object.__setattr__(self, "owner_id", norm_oid)
        object.__setattr__(self, "event_kind", self.event_kind)
        object.__setattr__(self, "sequence_number", norm_seq)
        object.__setattr__(self, "stage", norm_stage)
        object.__setattr__(self, "status", norm_status)
        object.__setattr__(self, "safe_summary", norm_summary)
        object.__setattr__(self, "created_at", norm_created)

    def __repr__(self) -> str:
        return f"AgentEventExport(id={self.event_id}, kind={self.event_kind!r})"

    def __str__(self) -> str:
        return self.__repr__()

    def to_dict(self) -> dict[str, Any]:
        return {
            "created_at": self.created_at.isoformat(),
            "event_id": str(self.event_id),
            "event_kind": self.event_kind,
            "job_id": str(self.job_id),
            "owner_id": str(self.owner_id),
            "safe_summary": self.safe_summary,
            "sequence_number": self.sequence_number,
            "stage": self.stage,
            "status": self.status,
        }


@dataclass(frozen=True, slots=True, repr=False)
class ArtifactMetadataExport:
    """Artifact metadata export strictly excluding storage keys and internal paths."""

    artifact_record_id: UUID
    artifact_id: UUID
    owner_id: UUID
    version: int
    artifact_kind: ArtifactKind
    media_type: str
    byte_size: int
    sha256_digest: str
    source_type: str = "generated"
    source_citation_ids: tuple[str, ...] = ()
    concept_id: Optional[UUID] = None
    lesson_plan_id: Optional[UUID] = None
    created_at: datetime = field(default_factory=lambda: datetime.now(timezone.utc))
    updated_at: datetime = field(default_factory=lambda: datetime.now(timezone.utc))

    def __post_init__(self) -> None:
        norm_rid = _validate_exact_uuid(self.artifact_record_id)
        norm_aid = _validate_exact_uuid(self.artifact_id)
        norm_oid = _validate_exact_uuid(self.owner_id)
        norm_ver = _validate_exact_int(self.version, min_val=1)

        if type(self.artifact_kind) is not ArtifactKind and self.artifact_kind not in ArtifactKind:
            raise AccountLifecycleValidationError()
        norm_kind = ArtifactKind(self.artifact_kind)

        allowed_media = {
            "application/pdf",
            "text/plain",
            "text/markdown",
            "text/html",
            "application/json",
            "image/svg+xml",
            "image/png",
            "image/jpeg",
            "image/webp",
            "video/mp4",
        }
        if self.media_type not in allowed_media:
            raise AccountLifecycleValidationError()

        norm_bytes = _validate_exact_int(self.byte_size, min_val=1)
        if not _SHA256_RE.fullmatch(self.sha256_digest):
            raise AccountLifecycleValidationError()

        if self.source_type not in ("generated", "uploaded"):
            raise AccountLifecycleValidationError()

        if not isinstance(self.source_citation_ids, (list, tuple)):
            raise AccountLifecycleValidationError()
        clean_cites: list[str] = []
        for cid in self.source_citation_ids:
            clean_cid = _validate_bounded_str(
                cid, min_len=1, max_len=MAX_IDENTIFIER_LEN, check_security=True
            )
            clean_cites.append(clean_cid)

        norm_cid = _validate_exact_uuid(self.concept_id) if self.concept_id else None
        norm_lid = _validate_exact_uuid(self.lesson_plan_id) if self.lesson_plan_id else None

        norm_created = _parse_iso_timestamp(self.created_at)
        norm_updated = _parse_iso_timestamp(self.updated_at)

        object.__setattr__(self, "artifact_record_id", norm_rid)
        object.__setattr__(self, "artifact_id", norm_aid)
        object.__setattr__(self, "owner_id", norm_oid)
        object.__setattr__(self, "version", norm_ver)
        object.__setattr__(self, "artifact_kind", norm_kind)
        object.__setattr__(self, "media_type", self.media_type)
        object.__setattr__(self, "byte_size", norm_bytes)
        object.__setattr__(self, "sha256_digest", self.sha256_digest)
        object.__setattr__(self, "source_type", self.source_type)
        object.__setattr__(self, "source_citation_ids", tuple(clean_cites))
        object.__setattr__(self, "concept_id", norm_cid)
        object.__setattr__(self, "lesson_plan_id", norm_lid)
        object.__setattr__(self, "created_at", norm_created)
        object.__setattr__(self, "updated_at", norm_updated)

    def __repr__(self) -> str:
        return f"ArtifactMetadataExport(id={self.artifact_id}, ver={self.version}, kind={self.artifact_kind.value!r})"

    def __str__(self) -> str:
        return self.__repr__()

    def to_dict(self) -> dict[str, Any]:
        return {
            "artifact_id": str(self.artifact_id),
            "artifact_kind": self.artifact_kind.value,
            "artifact_record_id": str(self.artifact_record_id),
            "byte_size": self.byte_size,
            "concept_id": str(self.concept_id) if self.concept_id else None,
            "created_at": self.created_at.isoformat(),
            "lesson_plan_id": str(self.lesson_plan_id) if self.lesson_plan_id else None,
            "media_type": self.media_type,
            "owner_id": str(self.owner_id),
            "sha256_digest": self.sha256_digest,
            "source_citation_ids": list(self.source_citation_ids),
            "source_type": self.source_type,
            "updated_at": self.updated_at.isoformat(),
            "version": self.version,
        }


# =============================================================================
# Generic Manifest Entry and Account Export Manifest
# =============================================================================


_ALLOWED_PAYLOAD_FIELDS_BY_KIND: Final[dict[ExportResourceKind, frozenset[str]]] = {
    ExportResourceKind.GRAPH_CONCEPT: frozenset({
        "concept_id",
        "created_at",
        "description",
        "owner_id",
        "title",
        "updated_at",
    }),
    ExportResourceKind.GRAPH_EDGE: frozenset({
        "created_at",
        "edge_id",
        "edge_type",
        "owner_id",
        "source_concept_id",
        "target_concept_id",
    }),
    ExportResourceKind.LEARNER_QUALITATIVE_STATE: frozenset({
        "concept_id",
        "created_at",
        "dimensions",
        "notes",
        "owner_id",
        "state_id",
        "updated_at",
    }),
    ExportResourceKind.DOCUMENT_METADATA: frozenset({
        "byte_size",
        "chunk_count",
        "created_at",
        "display_name",
        "document_id",
        "media_type",
        "owner_id",
        "sha256_digest",
        "updated_at",
    }),
    ExportResourceKind.DOCUMENT_CHUNK_CITATION: frozenset({
        "chunk_id",
        "citation_id",
        "created_at",
        "document_id",
        "end_char",
        "owner_id",
        "page_number",
        "section",
        "sequence_number",
        "snippet",
        "start_char",
    }),
    ExportResourceKind.AGENT_JOB: frozenset({
        "created_at",
        "error_code",
        "finished_at",
        "job_id",
        "max_requested_output_tokens",
        "max_turns",
        "owner_id",
        "requested_output_tokens_reserved",
        "role",
        "safe_summary",
        "started_at",
        "status",
        "turns_reserved",
        "updated_at",
    }),
    ExportResourceKind.AGENT_EVENT: frozenset({
        "created_at",
        "event_id",
        "event_kind",
        "job_id",
        "owner_id",
        "safe_summary",
        "sequence_number",
        "stage",
        "status",
    }),
    ExportResourceKind.ARTIFACT_METADATA: frozenset({
        "artifact_id",
        "artifact_kind",
        "artifact_record_id",
        "byte_size",
        "concept_id",
        "created_at",
        "lesson_plan_id",
        "media_type",
        "owner_id",
        "sha256_digest",
        "source_citation_ids",
        "source_type",
        "updated_at",
        "version",
    }),
}


def _validate_manifest_entry_data(
    kind: ExportResourceKind,
    data: Mapping[str, Any],
    expected_owner_id: UUID,
) -> MappingProxyType[str, Any]:
    """Validate entry data payload ensuring closed fields, owner matching, and secret absence."""
    if not isinstance(data, (dict, Mapping)):
        raise AccountLifecycleValidationError()

    allowed_fields = _ALLOWED_PAYLOAD_FIELDS_BY_KIND[kind]
    actual_fields = set(data.keys())

    # Check for forbidden secrets / storage keys / raw content
    for k in actual_fields:
        if _is_forbidden_key(k):
            raise AccountLifecycleSecurityError()

    unknown = actual_fields - allowed_fields
    if unknown:
        raise AccountLifecycleValidationError(ERROR_LIFECYCLE_UNKNOWN_FIELD)

    # Check owner if present in data
    if "owner_id" in data:
        data_oid = _validate_exact_uuid(data["owner_id"])
        if data_oid != expected_owner_id:
            raise AccountLifecycleOwnerMismatchError()

    # Validate specific resource constraints via corresponding projection
    clean_dict: dict[str, Any]
    if kind == ExportResourceKind.GRAPH_CONCEPT:
        proj_concept = GraphConceptExport(
            concept_id=data["concept_id"],
            owner_id=expected_owner_id,
            title=data["title"],
            description=data.get("description", ""),
            created_at=data.get("created_at", datetime.now(timezone.utc)),
            updated_at=data.get("updated_at", datetime.now(timezone.utc)),
        )
        clean_dict = proj_concept.to_dict()
    elif kind == ExportResourceKind.GRAPH_EDGE:
        proj_edge = GraphEdgeExport(
            edge_id=data["edge_id"],
            owner_id=expected_owner_id,
            source_concept_id=data["source_concept_id"],
            target_concept_id=data["target_concept_id"],
            edge_type=data["edge_type"],
            created_at=data.get("created_at", datetime.now(timezone.utc)),
        )
        clean_dict = proj_edge.to_dict()
    elif kind == ExportResourceKind.LEARNER_QUALITATIVE_STATE:
        proj_learner = LearnerQualitativeStateExport(
            state_id=data["state_id"],
            owner_id=expected_owner_id,
            concept_id=data["concept_id"],
            dimensions=tuple(data.get("dimensions", ())),
            notes=data.get("notes"),
            created_at=data.get("created_at", datetime.now(timezone.utc)),
            updated_at=data.get("updated_at", datetime.now(timezone.utc)),
        )
        clean_dict = proj_learner.to_dict()
    elif kind == ExportResourceKind.DOCUMENT_METADATA:
        proj_doc = DocumentMetadataExport(
            document_id=data["document_id"],
            owner_id=expected_owner_id,
            display_name=data["display_name"],
            media_type=data["media_type"],
            byte_size=data["byte_size"],
            sha256_digest=data["sha256_digest"],
            chunk_count=data.get("chunk_count", 0),
            created_at=data.get("created_at", datetime.now(timezone.utc)),
            updated_at=data.get("updated_at", datetime.now(timezone.utc)),
        )
        clean_dict = proj_doc.to_dict()
    elif kind == ExportResourceKind.DOCUMENT_CHUNK_CITATION:
        proj_chunk = DocumentChunkCitationExport(
            chunk_id=data["chunk_id"],
            owner_id=expected_owner_id,
            document_id=data["document_id"],
            citation_id=data["citation_id"],
            sequence_number=data["sequence_number"],
            page_number=data.get("page_number"),
            section=data.get("section"),
            start_char=data.get("start_char"),
            end_char=data.get("end_char"),
            snippet=data.get("snippet"),
            created_at=data.get("created_at", datetime.now(timezone.utc)),
        )
        clean_dict = proj_chunk.to_dict()
    elif kind == ExportResourceKind.AGENT_JOB:
        proj_job = AgentJobExport(
            job_id=data["job_id"],
            owner_id=expected_owner_id,
            role=data["role"],
            status=data["status"],
            max_turns=data["max_turns"],
            max_requested_output_tokens=data["max_requested_output_tokens"],
            turns_reserved=data.get("turns_reserved", 0),
            requested_output_tokens_reserved=data.get(
                "requested_output_tokens_reserved", 0
            ),
            error_code=data.get("error_code"),
            safe_summary=data.get("safe_summary"),
            created_at=data.get("created_at", datetime.now(timezone.utc)),
            updated_at=data.get("updated_at", datetime.now(timezone.utc)),
            started_at=data.get("started_at"),
            finished_at=data.get("finished_at"),
        )
        clean_dict = proj_job.to_dict()
    elif kind == ExportResourceKind.AGENT_EVENT:
        proj_event = AgentEventExport(
            event_id=data["event_id"],
            job_id=data["job_id"],
            owner_id=expected_owner_id,
            event_kind=data["event_kind"],
            sequence_number=data["sequence_number"],
            stage=data.get("stage"),
            status=data.get("status"),
            safe_summary=data.get("safe_summary"),
            created_at=data.get("created_at", datetime.now(timezone.utc)),
        )
        clean_dict = proj_event.to_dict()
    elif kind == ExportResourceKind.ARTIFACT_METADATA:
        proj_art = ArtifactMetadataExport(
            artifact_record_id=data["artifact_record_id"],
            artifact_id=data["artifact_id"],
            owner_id=expected_owner_id,
            version=data["version"],
            artifact_kind=data["artifact_kind"],
            media_type=data["media_type"],
            byte_size=data["byte_size"],
            sha256_digest=data["sha256_digest"],
            source_type=data.get("source_type", "generated"),
            source_citation_ids=tuple(data.get("source_citation_ids", ())),
            concept_id=data.get("concept_id"),
            lesson_plan_id=data.get("lesson_plan_id"),
            created_at=data.get("created_at", datetime.now(timezone.utc)),
            updated_at=data.get("updated_at", datetime.now(timezone.utc)),
        )
        clean_dict = proj_art.to_dict()
    else:
        raise AccountLifecycleValidationError()

    return MappingProxyType(dict(sorted(clean_dict.items())))


@dataclass(frozen=True, slots=True, repr=False)
class ExportManifestEntry:
    """Deterministic, owner-scoped entry within an account export manifest."""

    entry_id: UUID
    owner_id: UUID
    resource_kind: ExportResourceKind
    resource_id: str
    created_at: datetime
    data: Mapping[str, Any]
    safe_metadata: Optional[Mapping[str, Any]] = None

    def __post_init__(self) -> None:
        norm_eid = _validate_exact_uuid(self.entry_id)
        norm_oid = _validate_exact_uuid(self.owner_id)

        if type(self.resource_kind) is not ExportResourceKind and self.resource_kind not in ExportResourceKind:
            raise AccountLifecycleValidationError()
        norm_kind = ExportResourceKind(self.resource_kind)

        norm_rid = _validate_bounded_str(
            str(self.resource_id),
            min_len=1,
            max_len=MAX_IDENTIFIER_LEN,
            check_security=True,
        )
        if not _SAFE_ID_RE.fullmatch(norm_rid):
            raise AccountLifecycleValidationError()

        norm_created = _parse_iso_timestamp(self.created_at)
        norm_data = _validate_manifest_entry_data(norm_kind, self.data, norm_oid)
        norm_meta = _validate_safe_metadata(self.safe_metadata)

        object.__setattr__(self, "entry_id", norm_eid)
        object.__setattr__(self, "owner_id", norm_oid)
        object.__setattr__(self, "resource_kind", norm_kind)
        object.__setattr__(self, "resource_id", norm_rid)
        object.__setattr__(self, "created_at", norm_created)
        object.__setattr__(self, "data", norm_data)
        object.__setattr__(self, "safe_metadata", norm_meta)

    def __repr__(self) -> str:
        return (
            f"ExportManifestEntry(id={self.entry_id}, "
            f"kind={self.resource_kind.value!r}, res_id={self.resource_id!r})"
        )

    def __str__(self) -> str:
        return self.__repr__()

    def to_dict(self) -> dict[str, Any]:
        return {
            "created_at": self.created_at.isoformat(),
            "data": dict(self.data),
            "entry_id": str(self.entry_id),
            "owner_id": str(self.owner_id),
            "resource_id": self.resource_id,
            "resource_kind": self.resource_kind.value,
            "safe_metadata": dict(self.safe_metadata) if self.safe_metadata is not None else None,
        }

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> ExportManifestEntry:
        if not isinstance(data, (dict, Mapping)):
            raise AccountLifecycleValidationError()
        allowed = {
            "created_at",
            "data",
            "entry_id",
            "owner_id",
            "resource_id",
            "resource_kind",
            "safe_metadata",
        }
        unknown = set(data.keys()) - allowed
        if unknown:
            raise AccountLifecycleValidationError(ERROR_LIFECYCLE_UNKNOWN_FIELD)
        return cls(
            entry_id=data["entry_id"],
            owner_id=data["owner_id"],
            resource_kind=data["resource_kind"],
            resource_id=data["resource_id"],
            created_at=data["created_at"],
            data=data["data"],
            safe_metadata=data.get("safe_metadata"),
        )


@dataclass(frozen=True, slots=True, repr=False)
class AccountExportManifest:
    """Complete, immutable account export manifest with deterministic ordering."""

    manifest_id: UUID
    owner_id: UUID
    generated_at: datetime
    entries: tuple[ExportManifestEntry, ...] = ()
    safe_metadata: Optional[Mapping[str, Any]] = None
    schema_version: int = SCHEMA_VERSION

    def __post_init__(self) -> None:
        if type(self.schema_version) is not int or self.schema_version != SCHEMA_VERSION:
            raise AccountLifecycleValidationError()

        norm_mid = _validate_exact_uuid(self.manifest_id)
        norm_oid = _validate_exact_uuid(self.owner_id)
        norm_gen = _parse_iso_timestamp(self.generated_at)

        if not isinstance(self.entries, (list, tuple)):
            raise AccountLifecycleValidationError()
        if len(self.entries) > MAX_MANIFEST_ENTRIES:
            raise AccountLifecycleLimitExceededError()

        clean_entries: list[ExportManifestEntry] = []
        for raw_entry in self.entries:
            entry = (
                raw_entry
                if isinstance(raw_entry, ExportManifestEntry)
                else ExportManifestEntry.from_dict(raw_entry)
            )
            # Enforce strict owner isolation across all entries
            if entry.owner_id != norm_oid:
                raise AccountLifecycleOwnerMismatchError()
            clean_entries.append(entry)

        # Deterministic ordering by (resource_kind, resource_id, created_at, entry_id)
        sorted_entries = tuple(
            sorted(
                clean_entries,
                key=lambda e: (
                    e.resource_kind.value,
                    e.resource_id,
                    e.created_at.isoformat(),
                    str(e.entry_id),
                ),
            )
        )

        norm_meta = _validate_safe_metadata(self.safe_metadata)

        object.__setattr__(self, "manifest_id", norm_mid)
        object.__setattr__(self, "owner_id", norm_oid)
        object.__setattr__(self, "generated_at", norm_gen)
        object.__setattr__(self, "entries", sorted_entries)
        object.__setattr__(self, "safe_metadata", norm_meta)
        object.__setattr__(self, "schema_version", SCHEMA_VERSION)

    def __repr__(self) -> str:
        return (
            f"AccountExportManifest(id={self.manifest_id}, "
            f"owner={self.owner_id}, entry_count={len(self.entries)})"
        )

    def __str__(self) -> str:
        return self.__repr__()

    @property
    def entry_count(self) -> int:
        return len(self.entries)

    def entries_for_kind(self, kind: ExportResourceKind) -> tuple[ExportManifestEntry, ...]:
        return tuple(e for e in self.entries if e.resource_kind == kind)

    def to_dict(self) -> dict[str, Any]:
        return {
            "entries": [e.to_dict() for e in self.entries],
            "generated_at": self.generated_at.isoformat(),
            "manifest_id": str(self.manifest_id),
            "owner_id": str(self.owner_id),
            "safe_metadata": dict(self.safe_metadata) if self.safe_metadata is not None else None,
            "schema_version": self.schema_version,
        }

    @classmethod
    def from_dict(
        cls,
        data: Mapping[str, Any],
        *,
        expected_owner_id: UUID | str | None = None,
    ) -> AccountExportManifest:
        if not isinstance(data, (dict, Mapping)):
            raise AccountLifecycleValidationError()
        allowed = {
            "entries",
            "generated_at",
            "manifest_id",
            "owner_id",
            "safe_metadata",
            "schema_version",
        }
        unknown = set(data.keys()) - allowed
        if unknown:
            raise AccountLifecycleValidationError(ERROR_LIFECYCLE_UNKNOWN_FIELD)

        manifest = cls(
            manifest_id=data["manifest_id"],
            owner_id=data["owner_id"],
            generated_at=data["generated_at"],
            entries=tuple(data.get("entries", ())),
            safe_metadata=data.get("safe_metadata"),
            schema_version=data.get("schema_version", SCHEMA_VERSION),
        )

        if expected_owner_id is not None:
            norm_exp = _validate_exact_uuid(expected_owner_id)
            if manifest.owner_id != norm_exp:
                raise AccountLifecycleOwnerMismatchError()

        return manifest


# =============================================================================
# Deletion Plan DTOs and Classification
# =============================================================================


@dataclass(frozen=True, slots=True, repr=False)
class RetentionPolicyMetadata:
    """Retention policy and deadline configuration without deletion claims."""

    cooling_off_days: int = DEFAULT_COOLING_OFF_DAYS
    backup_retention_days: int = DEFAULT_BACKUP_RETENTION_DAYS
    backup_disclaimer: str = BACKUP_RETENTION_NOTICE
    backups_deleted: bool = False

    def __post_init__(self) -> None:
        norm_cool = _validate_exact_int(
            self.cooling_off_days,
            min_val=MIN_RETENTION_DAYS,
            max_val=MAX_RETENTION_DAYS,
        )
        norm_back = _validate_exact_int(
            self.backup_retention_days,
            min_val=MIN_RETENTION_DAYS,
            max_val=MAX_RETENTION_DAYS,
        )

        # Strict requirement: never claim backups are deleted
        if self.backups_deleted is not False or type(self.backups_deleted) is not bool:
            raise AccountLifecycleValidationError()

        norm_disc = _validate_bounded_str(
            self.backup_disclaimer,
            min_len=1,
            max_len=MAX_DESCRIPTION_LEN,
            check_security=True,
        )

        object.__setattr__(self, "cooling_off_days", norm_cool)
        object.__setattr__(self, "backup_retention_days", norm_back)
        object.__setattr__(self, "backup_disclaimer", norm_disc)
        object.__setattr__(self, "backups_deleted", False)

    def __repr__(self) -> str:
        return (
            f"RetentionPolicyMetadata(cooling_off={self.cooling_off_days}d, "
            f"backup_retention={self.backup_retention_days}d)"
        )

    def __str__(self) -> str:
        return self.__repr__()

    def to_dict(self) -> dict[str, Any]:
        return {
            "backup_disclaimer": self.backup_disclaimer,
            "backup_retention_days": self.backup_retention_days,
            "backups_deleted": False,
            "cooling_off_days": self.cooling_off_days,
        }

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> RetentionPolicyMetadata:
        if not isinstance(data, (dict, Mapping)):
            raise AccountLifecycleValidationError()
        allowed = {
            "backup_disclaimer",
            "backup_retention_days",
            "backups_deleted",
            "cooling_off_days",
        }
        unknown = set(data.keys()) - allowed
        if unknown:
            raise AccountLifecycleValidationError(ERROR_LIFECYCLE_UNKNOWN_FIELD)
        return cls(
            cooling_off_days=data.get("cooling_off_days", DEFAULT_COOLING_OFF_DAYS),
            backup_retention_days=data.get(
                "backup_retention_days", DEFAULT_BACKUP_RETENTION_DAYS
            ),
            backup_disclaimer=data.get("backup_disclaimer", BACKUP_RETENTION_NOTICE),
            backups_deleted=data.get("backups_deleted", False),
        )


@dataclass(frozen=True, slots=True, repr=False)
class DeletionJobReference:
    """Reference to an agent job evaluated for account deletion."""

    job_id: UUID
    owner_id: UUID
    role: str
    status: str
    is_terminal: bool
    created_at: datetime

    def __post_init__(self) -> None:
        norm_jid = _validate_exact_uuid(self.job_id)
        norm_oid = _validate_exact_uuid(self.owner_id)

        if self.role not in tuple(r.value for r in AgentRole):
            raise AccountLifecycleValidationError()
        if self.status not in tuple(s.value for s in AgentJobStatus):
            raise AccountLifecycleValidationError()

        if type(self.is_terminal) is not bool:
            raise AccountLifecycleValidationError()

        terminal_statuses = {"completed", "failed", "cancelled"}
        expected_terminal = self.status in terminal_statuses
        if self.is_terminal != expected_terminal:
            raise AccountLifecycleValidationError()

        norm_created = _parse_iso_timestamp(self.created_at)

        object.__setattr__(self, "job_id", norm_jid)
        object.__setattr__(self, "owner_id", norm_oid)
        object.__setattr__(self, "role", self.role)
        object.__setattr__(self, "status", self.status)
        object.__setattr__(self, "is_terminal", self.is_terminal)
        object.__setattr__(self, "created_at", norm_created)

    def __repr__(self) -> str:
        return f"DeletionJobReference(id={self.job_id}, status={self.status!r}, term={self.is_terminal})"

    def __str__(self) -> str:
        return self.__repr__()

    def to_dict(self) -> dict[str, Any]:
        return {
            "created_at": self.created_at.isoformat(),
            "is_terminal": self.is_terminal,
            "job_id": str(self.job_id),
            "owner_id": str(self.owner_id),
            "role": self.role,
            "status": self.status,
        }

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> DeletionJobReference:
        if not isinstance(data, (dict, Mapping)):
            raise AccountLifecycleValidationError()
        allowed = {"created_at", "is_terminal", "job_id", "owner_id", "role", "status"}
        unknown = set(data.keys()) - allowed
        if unknown:
            raise AccountLifecycleValidationError(ERROR_LIFECYCLE_UNKNOWN_FIELD)
        return cls(
            job_id=data["job_id"],
            owner_id=data["owner_id"],
            role=data["role"],
            status=data["status"],
            is_terminal=data["is_terminal"],
            created_at=data["created_at"],
        )


@dataclass(frozen=True, slots=True, repr=False)
class DeletionEventReference:
    """Reference to an agent event evaluated for account deletion."""

    event_id: UUID
    job_id: UUID
    owner_id: UUID
    event_kind: str
    created_at: datetime

    def __post_init__(self) -> None:
        norm_eid = _validate_exact_uuid(self.event_id)
        norm_jid = _validate_exact_uuid(self.job_id)
        norm_oid = _validate_exact_uuid(self.owner_id)

        allowed_events = {
            "queued",
            "started",
            "stage_started",
            "progress",
            "stage_completed",
            "paused",
            "resumed",
            "completed",
            "failed",
            "cancelled",
        }
        if self.event_kind not in allowed_events:
            raise AccountLifecycleValidationError()

        norm_created = _parse_iso_timestamp(self.created_at)

        object.__setattr__(self, "event_id", norm_eid)
        object.__setattr__(self, "job_id", norm_jid)
        object.__setattr__(self, "owner_id", norm_oid)
        object.__setattr__(self, "event_kind", self.event_kind)
        object.__setattr__(self, "created_at", norm_created)

    def __repr__(self) -> str:
        return f"DeletionEventReference(id={self.event_id}, kind={self.event_kind!r})"

    def __str__(self) -> str:
        return self.__repr__()

    def to_dict(self) -> dict[str, Any]:
        return {
            "created_at": self.created_at.isoformat(),
            "event_id": str(self.event_id),
            "event_kind": self.event_kind,
            "job_id": str(self.job_id),
            "owner_id": str(self.owner_id),
        }

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> DeletionEventReference:
        if not isinstance(data, (dict, Mapping)):
            raise AccountLifecycleValidationError()
        allowed = {"created_at", "event_id", "event_kind", "job_id", "owner_id"}
        unknown = set(data.keys()) - allowed
        if unknown:
            raise AccountLifecycleValidationError(ERROR_LIFECYCLE_UNKNOWN_FIELD)
        return cls(
            event_id=data["event_id"],
            job_id=data["job_id"],
            owner_id=data["owner_id"],
            event_kind=data["event_kind"],
            created_at=data["created_at"],
        )


@dataclass(frozen=True, slots=True, repr=False)
class DeletionDocumentReference:
    """Document reference slated for deletion, strictly excluding storage keys."""

    document_id: UUID
    owner_id: UUID
    display_name: str
    byte_size: int
    sha256_digest: str
    chunk_count: int = 0
    created_at: datetime = field(default_factory=lambda: datetime.now(timezone.utc))

    def __post_init__(self) -> None:
        norm_did = _validate_exact_uuid(self.document_id)
        norm_oid = _validate_exact_uuid(self.owner_id)
        norm_name = _validate_bounded_str(
            self.display_name, min_len=1, max_len=MAX_TITLE_LEN, check_security=True
        )
        norm_bytes = _validate_exact_int(self.byte_size, min_val=1)
        if not _SHA256_RE.fullmatch(self.sha256_digest):
            raise AccountLifecycleValidationError()
        norm_chunks = _validate_exact_int(self.chunk_count, min_val=0)
        norm_created = _parse_iso_timestamp(self.created_at)

        object.__setattr__(self, "document_id", norm_did)
        object.__setattr__(self, "owner_id", norm_oid)
        object.__setattr__(self, "display_name", norm_name)
        object.__setattr__(self, "byte_size", norm_bytes)
        object.__setattr__(self, "sha256_digest", self.sha256_digest)
        object.__setattr__(self, "chunk_count", norm_chunks)
        object.__setattr__(self, "created_at", norm_created)

    def __repr__(self) -> str:
        return f"DeletionDocumentReference(id={self.document_id}, bytes={self.byte_size})"

    def __str__(self) -> str:
        return self.__repr__()

    def to_dict(self) -> dict[str, Any]:
        return {
            "byte_size": self.byte_size,
            "chunk_count": self.chunk_count,
            "created_at": self.created_at.isoformat(),
            "display_name": self.display_name,
            "document_id": str(self.document_id),
            "owner_id": str(self.owner_id),
            "sha256_digest": self.sha256_digest,
        }

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> DeletionDocumentReference:
        if not isinstance(data, (dict, Mapping)):
            raise AccountLifecycleValidationError()
        allowed = {
            "byte_size",
            "chunk_count",
            "created_at",
            "display_name",
            "document_id",
            "owner_id",
            "sha256_digest",
        }
        unknown = set(data.keys()) - allowed
        if unknown:
            raise AccountLifecycleValidationError(ERROR_LIFECYCLE_UNKNOWN_FIELD)
        return cls(
            document_id=data["document_id"],
            owner_id=data["owner_id"],
            display_name=data["display_name"],
            byte_size=data["byte_size"],
            sha256_digest=data["sha256_digest"],
            chunk_count=data.get("chunk_count", 0),
            created_at=data.get("created_at", datetime.now(timezone.utc)),
        )


@dataclass(frozen=True, slots=True, repr=False)
class DeletionArtifactReference:
    """Artifact reference slated for deletion, strictly excluding storage keys."""

    artifact_id: UUID
    owner_id: UUID
    version: int
    artifact_kind: str
    media_type: str
    byte_size: int
    sha256_digest: str
    created_at: datetime = field(default_factory=lambda: datetime.now(timezone.utc))

    def __post_init__(self) -> None:
        norm_aid = _validate_exact_uuid(self.artifact_id)
        norm_oid = _validate_exact_uuid(self.owner_id)
        norm_ver = _validate_exact_int(self.version, min_val=1)

        if self.artifact_kind not in tuple(k.value for k in ArtifactKind):
            raise AccountLifecycleValidationError()

        norm_bytes = _validate_exact_int(self.byte_size, min_val=1)
        if not _SHA256_RE.fullmatch(self.sha256_digest):
            raise AccountLifecycleValidationError()

        norm_created = _parse_iso_timestamp(self.created_at)

        object.__setattr__(self, "artifact_id", norm_aid)
        object.__setattr__(self, "owner_id", norm_oid)
        object.__setattr__(self, "version", norm_ver)
        object.__setattr__(self, "artifact_kind", self.artifact_kind)
        object.__setattr__(self, "media_type", self.media_type)
        object.__setattr__(self, "byte_size", norm_bytes)
        object.__setattr__(self, "sha256_digest", self.sha256_digest)
        object.__setattr__(self, "created_at", norm_created)

    def __repr__(self) -> str:
        return f"DeletionArtifactReference(id={self.artifact_id}, ver={self.version})"

    def __str__(self) -> str:
        return self.__repr__()

    def to_dict(self) -> dict[str, Any]:
        return {
            "artifact_id": str(self.artifact_id),
            "artifact_kind": self.artifact_kind,
            "byte_size": self.byte_size,
            "created_at": self.created_at.isoformat(),
            "media_type": self.media_type,
            "owner_id": str(self.owner_id),
            "sha256_digest": self.sha256_digest,
            "version": self.version,
        }

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> DeletionArtifactReference:
        if not isinstance(data, (dict, Mapping)):
            raise AccountLifecycleValidationError()
        allowed = {
            "artifact_id",
            "artifact_kind",
            "byte_size",
            "created_at",
            "media_type",
            "owner_id",
            "sha256_digest",
            "version",
        }
        unknown = set(data.keys()) - allowed
        if unknown:
            raise AccountLifecycleValidationError(ERROR_LIFECYCLE_UNKNOWN_FIELD)
        return cls(
            artifact_id=data["artifact_id"],
            owner_id=data["owner_id"],
            version=data["version"],
            artifact_kind=data["artifact_kind"],
            media_type=data["media_type"],
            byte_size=data["byte_size"],
            sha256_digest=data["sha256_digest"],
            created_at=data.get("created_at", datetime.now(timezone.utc)),
        )


def classify_deletion_readiness(
    pending_jobs: Sequence[DeletionJobReference],
    pending_events: Sequence[DeletionEventReference],
    *,
    as_of: datetime,
    retention_deadline: datetime,
) -> tuple[DeletionClassification, tuple[str, ...]]:
    """Determine operational deletion classification and reasons without side-effects."""
    reasons: list[str] = []

    active_jobs = [j for j in pending_jobs if not j.is_terminal]
    if active_jobs:
        reasons.append(
            f"Active agent jobs present: {len(active_jobs)} job(s) in non-terminal states."
        )

    if reasons:
        return DeletionClassification.BLOCKED, tuple(reasons)

    # Check retention window cooling-off period
    norm_as_of = _parse_iso_timestamp(as_of)
    norm_dead = _parse_iso_timestamp(retention_deadline)
    if norm_as_of < norm_dead:
        reasons.append(
            f"Retention cooling-off period active until {norm_dead.isoformat()}."
        )
        return DeletionClassification.PENDING, tuple(reasons)

    return DeletionClassification.READY, ()


@dataclass(frozen=True, slots=True, repr=False)
class AccountDeletionPlan:
    """Immutable, owner-scoped account deletion plan for future execution."""

    plan_id: UUID
    owner_id: UUID
    requested_at: datetime
    retention_deadline: datetime
    retention_policy: RetentionPolicyMetadata
    classification: DeletionClassification
    blocking_reasons: tuple[str, ...] = ()
    pending_jobs: tuple[DeletionJobReference, ...] = ()
    pending_events: tuple[DeletionEventReference, ...] = ()
    documents: tuple[DeletionDocumentReference, ...] = ()
    artifacts: tuple[DeletionArtifactReference, ...] = ()
    cascade_categories: tuple[DeletionCascadeCategory, ...] = DEFAULT_CASCADE_CATEGORIES
    resource_counts: Mapping[str, int] = field(default_factory=dict)
    safe_metadata: Optional[Mapping[str, Any]] = None
    schema_version: int = SCHEMA_VERSION

    def __post_init__(self) -> None:
        if type(self.schema_version) is not int or self.schema_version != SCHEMA_VERSION:
            raise AccountLifecycleValidationError()

        norm_pid = _validate_exact_uuid(self.plan_id)
        norm_oid = _validate_exact_uuid(self.owner_id)
        norm_req = _parse_iso_timestamp(self.requested_at)
        norm_dead = _parse_iso_timestamp(self.retention_deadline)

        if norm_dead < norm_req:
            raise AccountLifecycleValidationError()

        policy = (
            self.retention_policy
            if isinstance(self.retention_policy, RetentionPolicyMetadata)
            else RetentionPolicyMetadata.from_dict(self.retention_policy)
        )

        if type(self.classification) is not DeletionClassification and self.classification not in DeletionClassification:
            raise AccountLifecycleValidationError()
        norm_class = DeletionClassification(self.classification)

        if not isinstance(self.blocking_reasons, (list, tuple)):
            raise AccountLifecycleValidationError()
        clean_reasons: list[str] = []
        for r in self.blocking_reasons:
            clean_r = _validate_bounded_str(r, max_len=MAX_SUMMARY_LEN, check_security=True)
            clean_reasons.append(clean_r)

        # Validate pending jobs and enforce owner isolation
        if not isinstance(self.pending_jobs, (list, tuple)):
            raise AccountLifecycleValidationError()
        clean_jobs: list[DeletionJobReference] = []
        for raw_j in self.pending_jobs:
            job = raw_j if isinstance(raw_j, DeletionJobReference) else DeletionJobReference.from_dict(raw_j)
            if job.owner_id != norm_oid:
                raise AccountLifecycleOwnerMismatchError()
            clean_jobs.append(job)

        # Validate pending events and enforce owner isolation
        if not isinstance(self.pending_events, (list, tuple)):
            raise AccountLifecycleValidationError()
        clean_events: list[DeletionEventReference] = []
        for raw_e in self.pending_events:
            ev = raw_e if isinstance(raw_e, DeletionEventReference) else DeletionEventReference.from_dict(raw_e)
            if ev.owner_id != norm_oid:
                raise AccountLifecycleOwnerMismatchError()
            clean_events.append(ev)

        # Validate documents and enforce owner isolation
        if not isinstance(self.documents, (list, tuple)):
            raise AccountLifecycleValidationError()
        clean_docs: list[DeletionDocumentReference] = []
        for raw_d in self.documents:
            doc = raw_d if isinstance(raw_d, DeletionDocumentReference) else DeletionDocumentReference.from_dict(raw_d)
            if doc.owner_id != norm_oid:
                raise AccountLifecycleOwnerMismatchError()
            clean_docs.append(doc)

        # Validate artifacts and enforce owner isolation
        if not isinstance(self.artifacts, (list, tuple)):
            raise AccountLifecycleValidationError()
        clean_arts: list[DeletionArtifactReference] = []
        for raw_a in self.artifacts:
            art = raw_a if isinstance(raw_a, DeletionArtifactReference) else DeletionArtifactReference.from_dict(raw_a)
            if art.owner_id != norm_oid:
                raise AccountLifecycleOwnerMismatchError()
            clean_arts.append(art)

        # Consistency cross-checks
        has_active_jobs = any(not j.is_terminal for j in clean_jobs)
        if norm_class == DeletionClassification.READY:
            if has_active_jobs or clean_reasons:
                raise AccountLifecycleValidationError()
        elif norm_class == DeletionClassification.BLOCKED:
            if not clean_reasons:
                raise AccountLifecycleValidationError()

        # Validate cascade categories
        if not isinstance(self.cascade_categories, (list, tuple)):
            raise AccountLifecycleValidationError()
        clean_cats: list[DeletionCascadeCategory] = []
        for cat in self.cascade_categories:
            norm_cat = cat if isinstance(cat, DeletionCascadeCategory) else DeletionCascadeCategory(cat)
            clean_cats.append(norm_cat)

        # Validate resource counts (preserving numeric 0)
        if not isinstance(self.resource_counts, (dict, Mapping)):
            raise AccountLifecycleValidationError()
        clean_counts: dict[str, int] = {}
        for k, v in self.resource_counts.items():
            if type(k) is not str or isinstance(k, bool):
                raise AccountLifecycleValidationError()
            clean_k = _validate_bounded_str(k, min_len=1, max_len=64, check_security=True)
            clean_v = _validate_exact_int(v, min_val=0)
            clean_counts[clean_k] = clean_v

        norm_meta = _validate_safe_metadata(self.safe_metadata)

        object.__setattr__(self, "plan_id", norm_pid)
        object.__setattr__(self, "owner_id", norm_oid)
        object.__setattr__(self, "requested_at", norm_req)
        object.__setattr__(self, "retention_deadline", norm_dead)
        object.__setattr__(self, "retention_policy", policy)
        object.__setattr__(self, "classification", norm_class)
        object.__setattr__(self, "blocking_reasons", tuple(clean_reasons))
        object.__setattr__(self, "pending_jobs", tuple(clean_jobs))
        object.__setattr__(self, "pending_events", tuple(clean_events))
        object.__setattr__(self, "documents", tuple(clean_docs))
        object.__setattr__(self, "artifacts", tuple(clean_arts))
        object.__setattr__(self, "cascade_categories", tuple(clean_cats))
        object.__setattr__(self, "resource_counts", MappingProxyType(dict(sorted(clean_counts.items()))))
        object.__setattr__(self, "safe_metadata", norm_meta)
        object.__setattr__(self, "schema_version", SCHEMA_VERSION)

    def __repr__(self) -> str:
        return (
            f"AccountDeletionPlan(id={self.plan_id}, owner={self.owner_id}, "
            f"class={self.classification.value!r})"
        )

    def __str__(self) -> str:
        return self.__repr__()

    def to_dict(self) -> dict[str, Any]:
        return {
            "artifacts": [a.to_dict() for a in self.artifacts],
            "blocking_reasons": list(self.blocking_reasons),
            "cascade_categories": [c.value for c in self.cascade_categories],
            "classification": self.classification.value,
            "documents": [d.to_dict() for d in self.documents],
            "owner_id": str(self.owner_id),
            "pending_events": [e.to_dict() for e in self.pending_events],
            "pending_jobs": [j.to_dict() for j in self.pending_jobs],
            "plan_id": str(self.plan_id),
            "requested_at": self.requested_at.isoformat(),
            "resource_counts": dict(self.resource_counts),
            "retention_deadline": self.retention_deadline.isoformat(),
            "retention_policy": self.retention_policy.to_dict(),
            "safe_metadata": dict(self.safe_metadata) if self.safe_metadata is not None else None,
            "schema_version": self.schema_version,
        }

    @classmethod
    def from_dict(
        cls,
        data: Mapping[str, Any],
        *,
        expected_owner_id: UUID | str | None = None,
    ) -> AccountDeletionPlan:
        if not isinstance(data, (dict, Mapping)):
            raise AccountLifecycleValidationError()
        allowed = {
            "artifacts",
            "blocking_reasons",
            "cascade_categories",
            "classification",
            "documents",
            "owner_id",
            "pending_events",
            "pending_jobs",
            "plan_id",
            "requested_at",
            "resource_counts",
            "retention_deadline",
            "retention_policy",
            "safe_metadata",
            "schema_version",
        }
        unknown = set(data.keys()) - allowed
        if unknown:
            raise AccountLifecycleValidationError(ERROR_LIFECYCLE_UNKNOWN_FIELD)

        plan = cls(
            plan_id=data["plan_id"],
            owner_id=data["owner_id"],
            requested_at=data["requested_at"],
            retention_deadline=data["retention_deadline"],
            retention_policy=data["retention_policy"],
            classification=data["classification"],
            blocking_reasons=tuple(data.get("blocking_reasons", ())),
            pending_jobs=tuple(data.get("pending_jobs", ())),
            pending_events=tuple(data.get("pending_events", ())),
            documents=tuple(data.get("documents", ())),
            artifacts=tuple(data.get("artifacts", ())),
            cascade_categories=tuple(data.get("cascade_categories", DEFAULT_CASCADE_CATEGORIES)),
            resource_counts=data.get("resource_counts", {}),
            safe_metadata=data.get("safe_metadata"),
            schema_version=data.get("schema_version", SCHEMA_VERSION),
        )

        if expected_owner_id is not None:
            norm_exp = _validate_exact_uuid(expected_owner_id)
            if plan.owner_id != norm_exp:
                raise AccountLifecycleOwnerMismatchError()

        return plan


# =============================================================================
# Helper Builders and Serializers
# =============================================================================


def create_graph_concept_entry(
    owner_id: UUID | str,
    concept_id: UUID | str,
    title: str,
    description: str = "",
    created_at: Optional[datetime] = None,
    updated_at: Optional[datetime] = None,
    safe_metadata: Optional[Mapping[str, Any]] = None,
) -> ExportManifestEntry:
    norm_oid = _validate_exact_uuid(owner_id)
    norm_cid = _validate_exact_uuid(concept_id)
    now = datetime.now(timezone.utc)
    concept = GraphConceptExport(
        concept_id=norm_cid,
        owner_id=norm_oid,
        title=title,
        description=description,
        created_at=created_at or now,
        updated_at=updated_at or now,
    )
    return ExportManifestEntry(
        entry_id=norm_cid,
        owner_id=norm_oid,
        resource_kind=ExportResourceKind.GRAPH_CONCEPT,
        resource_id=str(norm_cid),
        created_at=concept.created_at,
        data=concept.to_dict(),
        safe_metadata=safe_metadata,
    )


def create_graph_edge_entry(
    owner_id: UUID | str,
    edge_id: UUID | str,
    source_concept_id: UUID | str,
    target_concept_id: UUID | str,
    edge_type: EdgeType | str,
    created_at: Optional[datetime] = None,
    safe_metadata: Optional[Mapping[str, Any]] = None,
) -> ExportManifestEntry:
    norm_oid = _validate_exact_uuid(owner_id)
    norm_eid = _validate_exact_uuid(edge_id)
    edge = GraphEdgeExport(
        edge_id=norm_eid,
        owner_id=norm_oid,
        source_concept_id=_validate_exact_uuid(source_concept_id),
        target_concept_id=_validate_exact_uuid(target_concept_id),
        edge_type=EdgeType(edge_type),
        created_at=created_at or datetime.now(timezone.utc),
    )
    return ExportManifestEntry(
        entry_id=norm_eid,
        owner_id=norm_oid,
        resource_kind=ExportResourceKind.GRAPH_EDGE,
        resource_id=str(norm_eid),
        created_at=edge.created_at,
        data=edge.to_dict(),
        safe_metadata=safe_metadata,
    )


def create_learner_qualitative_state_entry(
    owner_id: UUID | str,
    state_id: UUID | str,
    concept_id: UUID | str,
    dimensions: Sequence[QualitativeDimensionState | Mapping[str, Any]],
    notes: Optional[str] = None,
    created_at: Optional[datetime] = None,
    updated_at: Optional[datetime] = None,
    safe_metadata: Optional[Mapping[str, Any]] = None,
) -> ExportManifestEntry:
    norm_oid = _validate_exact_uuid(owner_id)
    norm_sid = _validate_exact_uuid(state_id)
    now = datetime.now(timezone.utc)
    clean_dims: list[QualitativeDimensionState] = []
    for d in dimensions:
        clean_dims.append(
            d if isinstance(d, QualitativeDimensionState) else QualitativeDimensionState.from_dict(d)
        )
    state = LearnerQualitativeStateExport(
        state_id=norm_sid,
        owner_id=norm_oid,
        concept_id=_validate_exact_uuid(concept_id),
        dimensions=tuple(clean_dims),
        notes=notes,
        created_at=created_at or now,
        updated_at=updated_at or now,
    )
    return ExportManifestEntry(
        entry_id=norm_sid,
        owner_id=norm_oid,
        resource_kind=ExportResourceKind.LEARNER_QUALITATIVE_STATE,
        resource_id=str(norm_sid),
        created_at=state.created_at,
        data=state.to_dict(),
        safe_metadata=safe_metadata,
    )


def create_document_metadata_entry(
    owner_id: UUID | str,
    document_id: UUID | str,
    display_name: str,
    media_type: str,
    byte_size: int,
    sha256_digest: str,
    chunk_count: int = 0,
    created_at: Optional[datetime] = None,
    updated_at: Optional[datetime] = None,
    safe_metadata: Optional[Mapping[str, Any]] = None,
) -> ExportManifestEntry:
    norm_oid = _validate_exact_uuid(owner_id)
    norm_did = _validate_exact_uuid(document_id)
    now = datetime.now(timezone.utc)
    doc = DocumentMetadataExport(
        document_id=norm_did,
        owner_id=norm_oid,
        display_name=display_name,
        media_type=media_type,
        byte_size=byte_size,
        sha256_digest=sha256_digest,
        chunk_count=chunk_count,
        created_at=created_at or now,
        updated_at=updated_at or now,
    )
    return ExportManifestEntry(
        entry_id=norm_did,
        owner_id=norm_oid,
        resource_kind=ExportResourceKind.DOCUMENT_METADATA,
        resource_id=str(norm_did),
        created_at=doc.created_at,
        data=doc.to_dict(),
        safe_metadata=safe_metadata,
    )


def create_document_chunk_citation_entry(
    owner_id: UUID | str,
    chunk_id: UUID | str,
    document_id: UUID | str,
    citation_id: str,
    sequence_number: int,
    page_number: Optional[int] = None,
    section: Optional[str] = None,
    start_char: Optional[int] = None,
    end_char: Optional[int] = None,
    snippet: Optional[str] = None,
    created_at: Optional[datetime] = None,
    safe_metadata: Optional[Mapping[str, Any]] = None,
) -> ExportManifestEntry:
    norm_oid = _validate_exact_uuid(owner_id)
    norm_cid = _validate_exact_uuid(chunk_id)
    chunk = DocumentChunkCitationExport(
        chunk_id=norm_cid,
        owner_id=norm_oid,
        document_id=_validate_exact_uuid(document_id),
        citation_id=citation_id,
        sequence_number=sequence_number,
        page_number=page_number,
        section=section,
        start_char=start_char,
        end_char=end_char,
        snippet=snippet,
        created_at=created_at or datetime.now(timezone.utc),
    )
    return ExportManifestEntry(
        entry_id=norm_cid,
        owner_id=norm_oid,
        resource_kind=ExportResourceKind.DOCUMENT_CHUNK_CITATION,
        resource_id=chunk.citation_id,
        created_at=chunk.created_at,
        data=chunk.to_dict(),
        safe_metadata=safe_metadata,
    )


def create_agent_job_entry(
    owner_id: UUID | str,
    job_id: UUID | str,
    role: AgentRole | str,
    status: AgentJobStatus | str,
    max_turns: int,
    max_requested_output_tokens: int,
    turns_reserved: int = 0,
    requested_output_tokens_reserved: int = 0,
    error_code: Optional[str] = None,
    safe_summary: Optional[str] = None,
    created_at: Optional[datetime] = None,
    updated_at: Optional[datetime] = None,
    started_at: Optional[datetime] = None,
    finished_at: Optional[datetime] = None,
    safe_metadata: Optional[Mapping[str, Any]] = None,
) -> ExportManifestEntry:
    norm_oid = _validate_exact_uuid(owner_id)
    norm_jid = _validate_exact_uuid(job_id)
    now = datetime.now(timezone.utc)
    job = AgentJobExport(
        job_id=norm_jid,
        owner_id=norm_oid,
        role=AgentRole(role),
        status=AgentJobStatus(status),
        max_turns=max_turns,
        max_requested_output_tokens=max_requested_output_tokens,
        turns_reserved=turns_reserved,
        requested_output_tokens_reserved=requested_output_tokens_reserved,
        error_code=error_code,
        safe_summary=safe_summary,
        created_at=created_at or now,
        updated_at=updated_at or now,
        started_at=started_at,
        finished_at=finished_at,
    )
    return ExportManifestEntry(
        entry_id=norm_jid,
        owner_id=norm_oid,
        resource_kind=ExportResourceKind.AGENT_JOB,
        resource_id=str(norm_jid),
        created_at=job.created_at,
        data=job.to_dict(),
        safe_metadata=safe_metadata,
    )


def create_agent_event_entry(
    owner_id: UUID | str,
    event_id: UUID | str,
    job_id: UUID | str,
    event_kind: str,
    sequence_number: int,
    stage: Optional[str] = None,
    status: Optional[str] = None,
    safe_summary: Optional[str] = None,
    created_at: Optional[datetime] = None,
    safe_metadata: Optional[Mapping[str, Any]] = None,
) -> ExportManifestEntry:
    norm_oid = _validate_exact_uuid(owner_id)
    norm_eid = _validate_exact_uuid(event_id)
    ev = AgentEventExport(
        event_id=norm_eid,
        job_id=_validate_exact_uuid(job_id),
        owner_id=norm_oid,
        event_kind=event_kind,
        sequence_number=sequence_number,
        stage=stage,
        status=status,
        safe_summary=safe_summary,
        created_at=created_at or datetime.now(timezone.utc),
    )
    return ExportManifestEntry(
        entry_id=norm_eid,
        owner_id=norm_oid,
        resource_kind=ExportResourceKind.AGENT_EVENT,
        resource_id=str(norm_eid),
        created_at=ev.created_at,
        data=ev.to_dict(),
        safe_metadata=safe_metadata,
    )


def create_artifact_metadata_entry(
    owner_id: UUID | str,
    artifact_record_id: UUID | str,
    artifact_id: UUID | str,
    version: int,
    artifact_kind: ArtifactKind | str,
    media_type: str,
    byte_size: int,
    sha256_digest: str,
    source_type: str = "generated",
    source_citation_ids: Sequence[str] = (),
    concept_id: Optional[UUID | str] = None,
    lesson_plan_id: Optional[UUID | str] = None,
    created_at: Optional[datetime] = None,
    updated_at: Optional[datetime] = None,
    safe_metadata: Optional[Mapping[str, Any]] = None,
) -> ExportManifestEntry:
    norm_oid = _validate_exact_uuid(owner_id)
    norm_rid = _validate_exact_uuid(artifact_record_id)
    now = datetime.now(timezone.utc)
    art = ArtifactMetadataExport(
        artifact_record_id=norm_rid,
        artifact_id=_validate_exact_uuid(artifact_id),
        owner_id=norm_oid,
        version=version,
        artifact_kind=ArtifactKind(artifact_kind),
        media_type=media_type,
        byte_size=byte_size,
        sha256_digest=sha256_digest,
        source_type=source_type,
        source_citation_ids=tuple(source_citation_ids),
        concept_id=_validate_exact_uuid(concept_id) if concept_id else None,
        lesson_plan_id=_validate_exact_uuid(lesson_plan_id) if lesson_plan_id else None,
        created_at=created_at or now,
        updated_at=updated_at or now,
    )
    return ExportManifestEntry(
        entry_id=norm_rid,
        owner_id=norm_oid,
        resource_kind=ExportResourceKind.ARTIFACT_METADATA,
        resource_id=str(art.artifact_id),
        created_at=art.created_at,
        data=art.to_dict(),
        safe_metadata=safe_metadata,
    )


def create_account_export_manifest(
    owner_id: UUID | str,
    entries: Sequence[ExportManifestEntry] = (),
    *,
    manifest_id: UUID | str | None = None,
    generated_at: Optional[datetime] = None,
    safe_metadata: Optional[Mapping[str, Any]] = None,
) -> AccountExportManifest:
    norm_oid = _validate_exact_uuid(owner_id)
    norm_mid = _validate_exact_uuid(manifest_id) if manifest_id else UUID(
        int=(norm_oid.int ^ 0x55555555555555555555555555555555) & ((1 << 128) - 1)
    )
    return AccountExportManifest(
        manifest_id=norm_mid,
        owner_id=norm_oid,
        generated_at=generated_at or datetime.now(timezone.utc),
        entries=tuple(entries),
        safe_metadata=safe_metadata,
    )


def serialize_export_manifest(manifest: AccountExportManifest) -> str:
    """Serialize account export manifest to canonical, deterministic JSON string."""
    if type(manifest) is not AccountExportManifest:
        raise AccountLifecycleValidationError()

    dict_repr = manifest.to_dict()
    json_bytes = json.dumps(
        dict_repr,
        sort_keys=True,
        separators=(",", ":"),
    ).encode("utf-8")

    if len(json_bytes) > MAX_SERIALIZED_BYTES:
        raise AccountLifecycleLimitExceededError()

    return json_bytes.decode("utf-8")


def deserialize_export_manifest(
    json_str: str,
    *,
    expected_owner_id: UUID | str | None = None,
) -> AccountExportManifest:
    """Deserialize export manifest from JSON string, verifying owner and bounds."""
    if type(json_str) is not str or isinstance(json_str, bool):
        raise AccountLifecycleValidationError()

    raw_bytes = json_str.encode("utf-8")
    if len(raw_bytes) > MAX_SERIALIZED_BYTES:
        raise AccountLifecycleLimitExceededError()

    try:
        data = json.loads(json_str)
    except Exception:
        raise AccountLifecycleValidationError() from None

    return AccountExportManifest.from_dict(
        data, expected_owner_id=expected_owner_id
    )


def create_deletion_job_reference(
    job_id: UUID | str,
    owner_id: UUID | str,
    role: AgentRole | str,
    status: AgentJobStatus | str,
    *,
    is_terminal: Optional[bool] = None,
    created_at: Optional[datetime] = None,
) -> DeletionJobReference:
    role_str = role.value if isinstance(role, AgentRole) else str(role)
    status_str = status.value if isinstance(status, AgentJobStatus) else str(status)
    term_val = (
        is_terminal
        if is_terminal is not None
        else (status_str in ("completed", "failed", "cancelled"))
    )
    return DeletionJobReference(
        job_id=_validate_exact_uuid(job_id),
        owner_id=_validate_exact_uuid(owner_id),
        role=role_str,
        status=status_str,
        is_terminal=term_val,
        created_at=created_at or datetime.now(timezone.utc),
    )


def create_deletion_event_reference(
    event_id: UUID | str,
    job_id: UUID | str,
    owner_id: UUID | str,
    event_kind: str,
    *,
    created_at: Optional[datetime] = None,
) -> DeletionEventReference:
    return DeletionEventReference(
        event_id=_validate_exact_uuid(event_id),
        job_id=_validate_exact_uuid(job_id),
        owner_id=_validate_exact_uuid(owner_id),
        event_kind=str(event_kind),
        created_at=created_at or datetime.now(timezone.utc),
    )


def create_deletion_document_reference(
    document_id: UUID | str,
    owner_id: UUID | str,
    display_name: str,
    byte_size: int,
    sha256_digest: str,
    *,
    chunk_count: int = 0,
    created_at: Optional[datetime] = None,
) -> DeletionDocumentReference:
    return DeletionDocumentReference(
        document_id=_validate_exact_uuid(document_id),
        owner_id=_validate_exact_uuid(owner_id),
        display_name=display_name,
        byte_size=byte_size,
        sha256_digest=sha256_digest,
        chunk_count=chunk_count,
        created_at=created_at or datetime.now(timezone.utc),
    )


def create_deletion_artifact_reference(
    artifact_id: UUID | str,
    owner_id: UUID | str,
    version: int,
    artifact_kind: ArtifactKind | str,
    media_type: str,
    byte_size: int,
    sha256_digest: str,
    *,
    created_at: Optional[datetime] = None,
) -> DeletionArtifactReference:
    kind_str = artifact_kind.value if isinstance(artifact_kind, ArtifactKind) else str(artifact_kind)
    return DeletionArtifactReference(
        artifact_id=_validate_exact_uuid(artifact_id),
        owner_id=_validate_exact_uuid(owner_id),
        version=version,
        artifact_kind=kind_str,
        media_type=media_type,
        byte_size=byte_size,
        sha256_digest=sha256_digest,
        created_at=created_at or datetime.now(timezone.utc),
    )


def create_account_deletion_plan(
    owner_id: UUID | str,
    *,
    plan_id: UUID | str | None = None,
    requested_at: Optional[datetime] = None,
    retention_deadline: Optional[datetime] = None,
    cooling_off_days: int = DEFAULT_COOLING_OFF_DAYS,
    backup_retention_days: int = DEFAULT_BACKUP_RETENTION_DAYS,
    pending_jobs: Sequence[DeletionJobReference | Mapping[str, Any]] = (),
    pending_events: Sequence[DeletionEventReference | Mapping[str, Any]] = (),
    documents: Sequence[DeletionDocumentReference | Mapping[str, Any]] = (),
    artifacts: Sequence[DeletionArtifactReference | Mapping[str, Any]] = (),
    cascade_categories: Sequence[DeletionCascadeCategory | str] = DEFAULT_CASCADE_CATEGORIES,
    resource_counts: Optional[Mapping[str, int]] = None,
    safe_metadata: Optional[Mapping[str, Any]] = None,
    classification: Optional[DeletionClassification | str] = None,
    blocking_reasons: Optional[Sequence[str]] = None,
) -> AccountDeletionPlan:
    norm_oid = _validate_exact_uuid(owner_id)
    norm_pid = _validate_exact_uuid(plan_id) if plan_id else UUID(
        int=(norm_oid.int ^ 0xAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAA) & ((1 << 128) - 1)
    )

    req_dt = requested_at or datetime.now(timezone.utc)
    dead_dt = retention_deadline or (req_dt + timedelta(days=cooling_off_days))

    policy = RetentionPolicyMetadata(
        cooling_off_days=cooling_off_days,
        backup_retention_days=backup_retention_days,
        backup_disclaimer=BACKUP_RETENTION_NOTICE,
        backups_deleted=False,
    )

    clean_jobs: list[DeletionJobReference] = []
    for j in pending_jobs:
        clean_jobs.append(
            j if isinstance(j, DeletionJobReference) else DeletionJobReference.from_dict(j)
        )

    clean_events: list[DeletionEventReference] = []
    for e in pending_events:
        clean_events.append(
            e if isinstance(e, DeletionEventReference) else DeletionEventReference.from_dict(e)
        )

    # Automatically evaluate readiness classification if not supplied
    if classification is None:
        computed_class, computed_reasons = classify_deletion_readiness(
            clean_jobs,
            clean_events,
            as_of=req_dt,
            retention_deadline=dead_dt,
        )
        final_class = computed_class
        final_reasons = blocking_reasons if blocking_reasons is not None else computed_reasons
    else:
        final_class = DeletionClassification(classification)
        final_reasons = blocking_reasons or ()

    return AccountDeletionPlan(
        plan_id=norm_pid,
        owner_id=norm_oid,
        requested_at=req_dt,
        retention_deadline=dead_dt,
        retention_policy=policy,
        classification=final_class,
        blocking_reasons=tuple(final_reasons),
        pending_jobs=tuple(clean_jobs),
        pending_events=tuple(clean_events),
        documents=tuple(
            d if isinstance(d, DeletionDocumentReference) else DeletionDocumentReference.from_dict(d)
            for d in documents
        ),
        artifacts=tuple(
            a if isinstance(a, DeletionArtifactReference) else DeletionArtifactReference.from_dict(a)
            for a in artifacts
        ),
        cascade_categories=tuple(
            c if isinstance(c, DeletionCascadeCategory) else DeletionCascadeCategory(c)
            for c in cascade_categories
        ),
        resource_counts=resource_counts or {},
        safe_metadata=safe_metadata,
    )


def serialize_account_deletion_plan(plan: AccountDeletionPlan) -> str:
    """Serialize account deletion plan to canonical deterministic JSON string."""
    if type(plan) is not AccountDeletionPlan:
        raise AccountLifecycleValidationError()

    dict_repr = plan.to_dict()
    json_bytes = json.dumps(
        dict_repr,
        sort_keys=True,
        separators=(",", ":"),
    ).encode("utf-8")

    if len(json_bytes) > MAX_SERIALIZED_BYTES:
        raise AccountLifecycleLimitExceededError()

    return json_bytes.decode("utf-8")


def deserialize_account_deletion_plan(
    json_str: str,
    *,
    expected_owner_id: UUID | str | None = None,
) -> AccountDeletionPlan:
    """Deserialize account deletion plan from JSON string, verifying owner and bounds."""
    if type(json_str) is not str or isinstance(json_str, bool):
        raise AccountLifecycleValidationError()

    raw_bytes = json_str.encode("utf-8")
    if len(raw_bytes) > MAX_SERIALIZED_BYTES:
        raise AccountLifecycleLimitExceededError()

    try:
        data = json.loads(json_str)
    except Exception:
        raise AccountLifecycleValidationError() from None

    return AccountDeletionPlan.from_dict(
        data, expected_owner_id=expected_owner_id
    )


# =============================================================================
# Python 3.12 Frozen Slotted DTO Mutation Guards
# =============================================================================


def _lifecycle_dto_setattr(self: object, name: str, value: object) -> None:
    raise FrozenInstanceError(f"cannot assign to field '{name}'")


def _lifecycle_dto_delattr(self: object, name: str) -> None:
    raise FrozenInstanceError(f"cannot delete field '{name}'")


for _dto_type in (
    QualitativeDimensionState,
    GraphConceptExport,
    GraphEdgeExport,
    LearnerQualitativeStateExport,
    DocumentMetadataExport,
    DocumentChunkCitationExport,
    AgentJobExport,
    AgentEventExport,
    ArtifactMetadataExport,
    ExportManifestEntry,
    AccountExportManifest,
    RetentionPolicyMetadata,
    DeletionJobReference,
    DeletionEventReference,
    DeletionDocumentReference,
    DeletionArtifactReference,
    AccountDeletionPlan,
):
    _dto_type.__setattr__ = _lifecycle_dto_setattr  # type: ignore[method-assign]
    _dto_type.__delattr__ = _lifecycle_dto_delattr  # type: ignore[method-assign]
