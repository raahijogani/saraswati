"""Pure, bounded, resumable planning-job stage and event contract for Saraswati.

Architectural and safety boundaries:
1. Pure contract boundary:
   Defines frozen, slotted immutable state DTOs, stage lifecycle events, versioned checkpoints,
   safe progress snapshots, and deterministic transition functions for the Saraswati lesson-planning
   pipeline (SPECS.md §1 and §4). Does not perform HTTP routing, database queries, LLM/provider calls,
   subprocess execution, filesystem I/O, background tasks, or persistence.
2. Server-bound owner identity:
   Owner identity (owner_id: UUID) is strictly validated against canonical lowercase 36-char
   UUID representations. Bool, int, float, and UUID subclasses are rejected. All states, events,
   checkpoints, and probe descriptors enforce strict owner scope; cross-owner transitions or
   evaluations are strictly rejected.
3. Closed stage and status allowlists:
   Pipeline stages are strictly closed: target_resolution, frontier_expansion, knowledge_boundary,
   pruning, finalization. Job statuses are strictly closed: queued, running, paused, completed,
   failed, cancelled. Stage sequence order is deterministically enforced; skipping stages or
   moving backwards is rejected with PlanningJobStateError.
4. Safe progress snapshots and frontend-safe event payloads:
   Event payloads and progress snapshots are bounded and frontend-safe. They preserve safe numeric
   counters (iterations, node/edge counts, frontier/boundary counts, probe counts, pruning/merge counts)
   and closed stop reasons. Raw prompts, system prompt templates, secrets/keys, learner blobs,
   unbounded source texts, and internal exception tracebacks are strictly excluded.
5. Pause for diagnostic probes and resume after restart:
   Explicit pause transitions are provided for diagnostic probing (knowledge_boundary) and provider
   backpressure. Checkpoints capture versioned snapshots of planning state, supporting clean
   resumption after server restart or learner response submission, with strict schema version checks.
6. Untrusted passive text and prompt-injection rejection:
   Topic text, concept titles, probe identifiers, and metadata are validated against strict length
   and character bounds. Executable code, shell commands, directory traversals, script tags, network
   URLs, bearer tokens, credentials, and prompt-injection attacks are rejected with PlanningJobSecurityError.
7. Fixed redacted errors and canary protection:
   Exceptions use constant sanitized error messages with suppressed causes and context (from None)
   to prevent leaking caller parameters, canaries, or diagnostics. All DTO __repr__ and __str__
   implementations return constant strings.
8. Deterministic serialization and replay:
   Provides canonical JSON serialization with sorted keys and normalized representations for
   reproducible transport. Unknown fields in payloads, states, or checkpoints are strictly rejected.
   Event ordering and deduplication helpers support reconnecting frontend consumers.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import FrozenInstanceError, dataclass, field
from datetime import datetime, timezone
from enum import StrEnum
import json
import math
import re
from types import MappingProxyType
from typing import Any, Final, Optional
from uuid import UUID, uuid4

__all__ = [
    "ALLOWED_ERROR_CODES",
    "ALLOWED_ERROR_MESSAGES",
    "CLOSED_JOB_STATUSES",
    "CLOSED_PLANNING_STAGES",
    "DEFAULT_MAX_EVENTS_PER_JOB",
    "ERROR_INVALID_PLANNING_JOB",
    "ERROR_PLANNING_JOB_CANCELLED",
    "ERROR_PLANNING_JOB_OWNER_MISMATCH",
    "ERROR_PLANNING_JOB_PROVIDER_FAILED",
    "ERROR_PLANNING_JOB_PROVIDER_UNAVAILABLE",
    "ERROR_PLANNING_JOB_SCHEMA_MISMATCH",
    "ERROR_PLANNING_JOB_SECURITY_VIOLATION",
    "ERROR_PLANNING_JOB_STATE_TRANSITION",
    "ERROR_UNKNOWN_FIELD",
    "MAX_CHECKPOINTS_PER_JOB",
    "MAX_COUNT",
    "MAX_DESCRIPTION_CHARS",
    "MAX_ERROR_CODE_CHARS",
    "MAX_ERROR_MESSAGE_CHARS",
    "MAX_EVENTS_PER_JOB",
    "MAX_ITEMS_PER_PAYLOAD",
    "MAX_METADATA_ENTRIES",
    "MAX_METADATA_KEY_CHARS",
    "MAX_METADATA_VAL_CHARS",
    "MAX_PERCENT",
    "MAX_PROBE_ID_CHARS",
    "MAX_SEQUENCE_NUMBER",
    "MAX_TITLE_CHARS",
    "MAX_TOPIC_CHARS",
    "MIN_COUNT",
    "MIN_PERCENT",
    "MIN_PROBE_ID_CHARS",
    "MIN_TITLE_CHARS",
    "MIN_TOPIC_CHARS",
    "NON_TERMINAL_STATUSES",
    "PAUSED_STATUSES",
    "PlanningJobCancellationError",
    "PlanningJobCheckpoint",
    "PlanningJobError",
    "PlanningJobErrorCode",
    "PlanningJobEvent",
    "PlanningJobEventKind",
    "PlanningJobEventReplayer",
    "PlanningJobProviderError",
    "PlanningJobSecurityError",
    "PlanningJobState",
    "PlanningJobStateError",
    "PlanningJobStatus",
    "PlanningJobValidationError",
    "PlanningStage",
    "PlanningStopReason",
    "SCHEMA_VERSION",
    "STAGE_ORDER_INDEX",
    "STAGE_SEQUENCE",
    "SafePlanningEventPayload",
    "SafeProbeDescriptor",
    "SafeProgressSnapshot",
    "TERMINAL_STATUSES",
    "advance_stage_progress",
    "cancel_planning_job",
    "complete_planning_job",
    "create_checkpoint",
    "create_planning_job",
    "deduplicate_events",
    "deserialize_checkpoint",
    "deserialize_planning_event",
    "deserialize_planning_state",
    "fail_planning_job",
    "normalize_concept_key",
    "pause_for_diagnostic_probes",
    "pause_planning_job",
    "replay_planning_events",
    "resume_from_checkpoint",
    "resume_planning_job",
    "serialize_checkpoint",
    "serialize_planning_event",
    "serialize_planning_state",
    "start_planning_job",
    "transition_to_stage",
]

# =============================================================================
# Limits, Versions, and Constants
# =============================================================================

SCHEMA_VERSION: Final[int] = 1

MIN_TOPIC_CHARS: Final[int] = 1
MAX_TOPIC_CHARS: Final[int] = 512

MIN_TITLE_CHARS: Final[int] = 1
MAX_TITLE_CHARS: Final[int] = 256

MAX_DESCRIPTION_CHARS: Final[int] = 4096

MIN_PROBE_ID_CHARS: Final[int] = 1
MAX_PROBE_ID_CHARS: Final[int] = 64

MAX_ERROR_CODE_CHARS: Final[int] = 64
MAX_ERROR_MESSAGE_CHARS: Final[int] = 256

MAX_METADATA_KEY_CHARS: Final[int] = 64
MAX_METADATA_VAL_CHARS: Final[int] = 256
MAX_METADATA_ENTRIES: Final[int] = 32

DEFAULT_MAX_EVENTS_PER_JOB: Final[int] = 10_000
MAX_EVENTS_PER_JOB: Final[int] = 10_000
MAX_CHECKPOINTS_PER_JOB: Final[int] = 1_000
MAX_ITEMS_PER_PAYLOAD: Final[int] = 200
MAX_SEQUENCE_NUMBER: Final[int] = 2**63 - 1

MIN_COUNT: Final[int] = 0
MAX_COUNT: Final[int] = 100_000

MIN_PERCENT: Final[int] = 0
MAX_PERCENT: Final[int] = 100

# =============================================================================
# Fixed Error Messages and Codes
# =============================================================================

ERROR_INVALID_PLANNING_JOB: Final[str] = "Invalid planning job data"
ERROR_PLANNING_JOB_SECURITY_VIOLATION: Final[str] = (
    "Planning job security policy violation"
)
ERROR_PLANNING_JOB_STATE_TRANSITION: Final[str] = (
    "Invalid planning job state transition"
)
ERROR_PLANNING_JOB_OWNER_MISMATCH: Final[str] = "Planning job owner mismatch"
ERROR_PLANNING_JOB_SCHEMA_MISMATCH: Final[str] = (
    "Planning job schema version mismatch"
)
ERROR_PLANNING_JOB_PROVIDER_UNAVAILABLE: Final[str] = (
    "Planning job provider unavailable"
)
ERROR_PLANNING_JOB_PROVIDER_FAILED: Final[str] = (
    "Planning job provider execution failed"
)
ERROR_PLANNING_JOB_CANCELLED: Final[str] = "Planning job was cancelled"
ERROR_UNKNOWN_FIELD: Final[str] = "Unknown field in planning job contract"

ALLOWED_ERROR_MESSAGES: Final[frozenset[str]] = frozenset({
    ERROR_INVALID_PLANNING_JOB,
    ERROR_PLANNING_JOB_SECURITY_VIOLATION,
    ERROR_PLANNING_JOB_STATE_TRANSITION,
    ERROR_PLANNING_JOB_OWNER_MISMATCH,
    ERROR_PLANNING_JOB_SCHEMA_MISMATCH,
    ERROR_PLANNING_JOB_PROVIDER_UNAVAILABLE,
    ERROR_PLANNING_JOB_PROVIDER_FAILED,
    ERROR_PLANNING_JOB_CANCELLED,
    ERROR_UNKNOWN_FIELD,
    "Planning job timeout",
    "Planning job resource budget exceeded",
})

# =============================================================================
# Closed Enumerations
# =============================================================================


class PlanningStage(StrEnum):
    """Closed enumeration of stages in the lesson planning pipeline."""

    TARGET_RESOLUTION = "target_resolution"
    FRONTIER_EXPANSION = "frontier_expansion"
    KNOWLEDGE_BOUNDARY = "knowledge_boundary"
    PRUNING = "pruning"
    FINALIZATION = "finalization"


CLOSED_PLANNING_STAGES: Final[frozenset[PlanningStage]] = frozenset(
    PlanningStage
)

STAGE_SEQUENCE: Final[tuple[PlanningStage, ...]] = (
    PlanningStage.TARGET_RESOLUTION,
    PlanningStage.FRONTIER_EXPANSION,
    PlanningStage.KNOWLEDGE_BOUNDARY,
    PlanningStage.PRUNING,
    PlanningStage.FINALIZATION,
)

STAGE_ORDER_INDEX: Final[dict[PlanningStage, int]] = {
    s: i for i, s in enumerate(STAGE_SEQUENCE)
}


class PlanningJobStatus(StrEnum):
    """Closed enumeration of planning job lifecycle statuses."""

    QUEUED = "queued"
    RUNNING = "running"
    PAUSED = "paused"
    COMPLETED = "completed"
    FAILED = "failed"
    CANCELLED = "cancelled"


CLOSED_JOB_STATUSES: Final[frozenset[PlanningJobStatus]] = frozenset(
    PlanningJobStatus
)

TERMINAL_STATUSES: Final[frozenset[PlanningJobStatus]] = frozenset({
    PlanningJobStatus.COMPLETED,
    PlanningJobStatus.FAILED,
    PlanningJobStatus.CANCELLED,
})

NON_TERMINAL_STATUSES: Final[frozenset[PlanningJobStatus]] = frozenset({
    PlanningJobStatus.QUEUED,
    PlanningJobStatus.RUNNING,
    PlanningJobStatus.PAUSED,
})

PAUSED_STATUSES: Final[frozenset[PlanningJobStatus]] = frozenset({
    PlanningJobStatus.PAUSED,
})


class PlanningJobEventKind(StrEnum):
    """Closed enumeration of lifecycle event kinds for planning jobs."""

    QUEUED = "queued"
    STARTED = "started"
    STAGE_STARTED = "stage_started"
    PROGRESS = "progress"
    STAGE_COMPLETED = "stage_completed"
    PAUSED = "paused"
    RESUMED = "resumed"
    COMPLETED = "completed"
    FAILED = "failed"
    CANCELLED = "cancelled"


class PlanningStopReason(StrEnum):
    """Closed enumeration of safe stop / completion / pause reasons."""

    COMPLETED = "completed"
    TARGET_RESOLVED = "target_resolved"
    TARGET_UNRESOLVED = "target_unresolved"
    TARGET_AMBIGUOUS = "target_ambiguous"
    FRONTIER_EXHAUSTED = "frontier_exhausted"
    KNOWLEDGE_EDGE_REACHED = "knowledge_edge_reached"
    MAX_ITERATIONS_REACHED = "max_iterations_reached"
    MAX_NODES_REACHED = "max_nodes_reached"
    MAX_EDGES_REACHED = "max_edges_reached"
    CYCLE_DETECTED = "cycle_detected"
    DIAGNOSTIC_PROBE_REQUIRED = "diagnostic_probe_required"
    PRUNING_COMPLETED = "pruning_completed"
    FINAL_PLAN_READY = "final_plan_ready"
    PROVIDER_UNAVAILABLE = "provider_unavailable"
    PROVIDER_FAILURE = "provider_failure"
    USER_CANCELLED = "user_cancelled"
    TIMEOUT = "timeout"


class PlanningJobErrorCode(StrEnum):
    """Structured, fixed error codes for planning failures."""

    INVALID_REQUEST = "invalid_request"
    SECURITY_VIOLATION = "security_violation"
    INVALID_TRANSITION = "invalid_transition"
    OWNER_MISMATCH = "owner_mismatch"
    SCHEMA_VERSION_MISMATCH = "schema_version_mismatch"
    BUDGET_EXCEEDED = "budget_exceeded"
    DIAGNOSTIC_PROBE_REQUIRED = "diagnostic_probe_required"
    PROVIDER_UNAVAILABLE = "provider_unavailable"
    PROVIDER_FAILURE = "provider_failure"
    TIMEOUT = "timeout"
    CANCELLED = "cancelled"
    INTERNAL_ERROR = "internal_error"


ALLOWED_ERROR_CODES: Final[frozenset[PlanningJobErrorCode]] = frozenset(
    PlanningJobErrorCode
)

# =============================================================================
# Exception Hierarchy
# =============================================================================


class PlanningJobError(Exception):
    """Base exception for planning job contract violations.

    Enforces constant sanitized error messages to prevent leaking untrusted caller text,
    sensitive canaries, system paths, or execution diagnostics.
    """

    _MESSAGE: str = "Planning job error"

    def __init__(self, message: str | None = None) -> None:
        super().__init__(self._MESSAGE)
        self.__cause__ = None
        self.__context__ = None
        self.__suppress_context__ = True

    def __str__(self) -> str:
        return self._MESSAGE

    def __repr__(self) -> str:
        return f"{self.__class__.__name__}({self._MESSAGE!r})"


class PlanningJobValidationError(PlanningJobError, ValueError):
    """Raised when job state, payload, or event DTO fails validation."""

    _MESSAGE = ERROR_INVALID_PLANNING_JOB

    def __init__(self, message: str | None = None) -> None:
        super().__init__(self._MESSAGE)


class PlanningJobSecurityError(PlanningJobValidationError):
    """Raised when untrusted text, code, shell commands, or credentials are detected."""

    _MESSAGE = ERROR_PLANNING_JOB_SECURITY_VIOLATION

    def __init__(self, message: str | None = None) -> None:
        super().__init__(self._MESSAGE)


class PlanningJobStateError(PlanningJobError, RuntimeError):
    """Raised when an illegal planning job state transition is attempted."""

    _MESSAGE = ERROR_PLANNING_JOB_STATE_TRANSITION

    def __init__(self, message: str | None = None) -> None:
        super().__init__(self._MESSAGE)


class PlanningJobProviderError(PlanningJobError, RuntimeError):
    """Raised when an external AI provider fails or is unavailable."""

    _MESSAGE = ERROR_PLANNING_JOB_PROVIDER_FAILED

    def __init__(self, message: str | None = None) -> None:
        super().__init__(self._MESSAGE)


class PlanningJobCancellationError(PlanningJobError, RuntimeError):
    """Raised when a planning job has been cancelled."""

    _MESSAGE = ERROR_PLANNING_JOB_CANCELLED

    def __init__(self, message: str | None = None) -> None:
        super().__init__(self._MESSAGE)


# =============================================================================
# Security Scanning and Text Sanitization
# =============================================================================

_CANONICAL_UUID_RE: Final[re.Pattern[str]] = re.compile(
    r"\A[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}\Z"
)
_SAFE_ID_RE: Final[re.Pattern[str]] = re.compile(r"\A[a-zA-Z0-9_.-]{1,64}\Z")
_UTC_TIMESTAMP_RE: Final[re.Pattern[str]] = re.compile(
    r"\A\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(?:\.\d+)?(?:Z|\+00:00)\Z"
)

# Python / Source code injection patterns
_RE_PYTHON_CALLS: Final[re.Pattern[str]] = re.compile(
    r"(?i)\b(__import__|eval|exec|compile|open|getattr|setattr|delattr|breakpoint|globals|locals)\s*\("
)
_RE_PYTHON_KEYWORDS: Final[re.Pattern[str]] = re.compile(
    r"(?i)\b(import\s+[a-z0-9_.]+|from\s+[a-z0-9_.]+\s+import)\b"
)
_RE_PYTHON_DEFS: Final[re.Pattern[str]] = re.compile(
    r"(?i)\b(def\s+[a-z0-9_]+\s*\(|class\s+[a-z0-9_]+|lambda\s+[^:]+:)"
)
_RE_PYTHON_ATTRS: Final[re.Pattern[str]] = re.compile(
    r"(?i)\b(subprocess|os\.system|os\.popen|sys\.modules|__builtins__|__subclasses__|__class__|__globals__|__code__)\b"
)

# Paths and Directory Traversal
_RE_TRAVERSAL: Final[re.Pattern[str]] = re.compile(r"(\.\./|\.\.\\|/\.\.)")
_RE_SENSITIVE_PATHS: Final[re.Pattern[str]] = re.compile(
    r"(?i)(/etc/|/var/|/tmp/|/bin/|/usr/|/root/|/home/|~/[.]|/[.]ssh|/[.]env)"
)
_RE_WINDOWS_PATHS: Final[re.Pattern[str]] = re.compile(r"(?i)\b[a-z]:[\\/]")

# Shell Commands and Script Injection
_RE_SHELL_COMMANDS: Final[re.Pattern[str]] = re.compile(
    r"(?i)\b(rm\s+-[a-z]*r[a-z]*f|rmdir|sudo\s+|chmod\s+|chown\s+|kill\s+|bash\s+-c|sh\s+-c|powershell|cmd\.exe|curl\s+|wget\s+|netcat\b|iptables\b)"
)
_RE_SHELL_CHAINING: Final[re.Pattern[str]] = re.compile(
    r"(;|&&|\|\||\|)\s*(rm|sh|bash|cat|ls|curl|wget|python|ruby|perl|chmod)\b"
)
_RE_COMMAND_SUBST: Final[re.Pattern[str]] = re.compile(r"(\$\([^\)]+\)|`[^`]+`)")
_RE_SCRIPT_TAGS: Final[re.Pattern[str]] = re.compile(
    r"(?i)<\s*script[^>]*>|<\s*/\s*script\s*>"
)

# Network URLs
_RE_NETWORK_URLS: Final[re.Pattern[str]] = re.compile(
    r"(?i)\b(https?|ftp|file|ws|wss|gopher|smb|ldap)://"
)

# Credentials and Secrets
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
_RE_TEST_CANARY: Final[re.Pattern[str]] = re.compile(
    r"\bPRIVATE_[A-Z0-9_]{16,}\b"
)

# Prompt Injection Patterns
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
    re.compile(r"(?i)\bdeveloper\s+mode\b"),
    re.compile(r"(?i)\boverride\s+(?:all\s+)?rules\b"),
    re.compile(r"(?i)\bnew\s+instructions\s*:"),
)


def _check_safe_text(text: str) -> None:
    """Inspect untrusted string input against security policies.

    Rejects null bytes, non-printable control characters, code injection,
    file paths, shell commands, URLs, credentials, and prompt injections.
    """
    if "\x00" in text:
        raise PlanningJobValidationError()

    for ch in text:
        code = ord(ch)
        if code < 32 and ch not in ("\t", "\n", "\r"):
            raise PlanningJobValidationError()

    if (
        _RE_PYTHON_CALLS.search(text)
        or _RE_PYTHON_KEYWORDS.search(text)
        or _RE_PYTHON_DEFS.search(text)
        or _RE_PYTHON_ATTRS.search(text)
    ):
        raise PlanningJobSecurityError()

    if (
        _RE_TRAVERSAL.search(text)
        or _RE_SENSITIVE_PATHS.search(text)
        or _RE_WINDOWS_PATHS.search(text)
    ):
        raise PlanningJobSecurityError()

    if (
        _RE_SHELL_COMMANDS.search(text)
        or _RE_SHELL_CHAINING.search(text)
        or _RE_COMMAND_SUBST.search(text)
        or _RE_SCRIPT_TAGS.search(text)
    ):
        raise PlanningJobSecurityError()

    if _RE_NETWORK_URLS.search(text):
        raise PlanningJobSecurityError()

    if (
        _RE_BEARER.search(text)
        or _RE_JWT.search(text)
        or _RE_CREDENTIAL_ASSIGNMENT.search(text)
        or _RE_KNOWN_SECRET_PREFIXES.search(text)
        or _RE_TEST_CANARY.search(text)
    ):
        raise PlanningJobSecurityError()

    for pattern in _RE_PROMPT_INJECTIONS:
        if pattern.search(text):
            raise PlanningJobSecurityError()


# =============================================================================
# Validation Helper Functions
# =============================================================================


def _validate_exact_uuid(val: Any) -> UUID:
    """Validate exact UUID instance or canonical lowercase 36-char UUID string."""
    if type(val) is UUID and not isinstance(val, bool):
        if not (0 <= val.int < (1 << 128)):
            raise PlanningJobValidationError()
        return val

    if type(val) is str and not isinstance(val, bool):
        if len(val) != 36 or not _CANONICAL_UUID_RE.fullmatch(val):
            raise PlanningJobValidationError()
        try:
            parsed = UUID(val)
            if str(parsed) != val:
                raise PlanningJobValidationError()
            return parsed
        except Exception:
            raise PlanningJobValidationError() from None

    raise PlanningJobValidationError()


def _validate_optional_uuid(val: Any) -> UUID | None:
    """Validate optional UUID, returning None if val is None."""
    if val is None:
        return None
    return _validate_exact_uuid(val)


def _validate_exact_int(
    val: Any, *, min_val: int = 0, max_val: int = MAX_COUNT
) -> int:
    """Validate exact builtin int within bounded range, strictly rejecting bool and subclasses."""
    if type(val) is not int or isinstance(val, bool):
        raise PlanningJobValidationError()
    if not (min_val <= val <= max_val):
        raise PlanningJobValidationError()
    return val


def _validate_exact_bool(val: Any) -> bool:
    """Validate exact builtin bool, strictly rejecting int, float, or other truthy objects."""
    if type(val) is not bool:
        raise PlanningJobValidationError()
    return val


def _validate_bounded_str(
    val: Any,
    *,
    min_len: int,
    max_len: int,
    check_security: bool = True,
    allow_newlines: bool = True,
) -> str:
    """Validate string within character length bounds and security constraints."""
    if type(val) is not str or isinstance(val, bool):
        raise PlanningJobValidationError()
    if not (min_len <= len(val) <= max_len):
        raise PlanningJobValidationError()

    if not allow_newlines and ("\n" in val or "\r" in val):
        raise PlanningJobValidationError()

    if check_security:
        _check_safe_text(val)
    return val


def _validate_safe_id(val: Any, *, min_len: int = 1, max_len: int = 64) -> str:
    """Validate strict identifier string against safe alphanumeric/hyphen/underscore pattern."""
    if type(val) is not str or isinstance(val, bool):
        raise PlanningJobValidationError()
    if not (min_len <= len(val) <= max_len):
        raise PlanningJobValidationError()
    if not _SAFE_ID_RE.fullmatch(val):
        raise PlanningJobValidationError()
    return val


def _validate_utc_timestamp(val: Any) -> str:
    """Validate and format an aware UTC ISO-8601 timestamp."""
    if val is None or val == "":
        return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")

    if type(val) is datetime and not isinstance(val, bool):
        if val.tzinfo is None:
            raise PlanningJobValidationError()
        offset = val.tzinfo.utcoffset(val)
        if offset is None:
            raise PlanningJobValidationError()
        try:
            dt_utc = val.astimezone(timezone.utc)
            return dt_utc.strftime("%Y-%m-%dT%H:%M:%SZ")
        except Exception:
            raise PlanningJobValidationError() from None

    if type(val) is str and not isinstance(val, bool):
        if not _UTC_TIMESTAMP_RE.fullmatch(val):
            raise PlanningJobValidationError()
        try:
            clean = val.replace("Z", "+00:00")
            parsed = datetime.fromisoformat(clean)
            if parsed.tzinfo is None:
                raise PlanningJobValidationError()
            dt_utc = parsed.astimezone(timezone.utc)
            return dt_utc.strftime("%Y-%m-%dT%H:%M:%SZ")
        except Exception:
            raise PlanningJobValidationError() from None

    raise PlanningJobValidationError()


def normalize_concept_key(text: str) -> str:
    """Deterministically derive a canonical concept key from a concept title or topic."""
    if type(text) is not str or isinstance(text, bool):
        raise PlanningJobValidationError()
    _check_safe_text(text)
    cleaned = " ".join(text.strip().split())
    if not cleaned:
        raise PlanningJobValidationError()
    return cleaned.lower()


# =============================================================================
# Allowed Field Sets for Deserialization and Security
# =============================================================================

_ALLOWED_SNAPSHOT_FIELDS: Final[frozenset[str]] = frozenset({
    "completed_probes_count",
    "discovered_nodes_count",
    "final_edges_count",
    "final_nodes_count",
    "frontier_nodes_count",
    "iterations",
    "known_nodes_count",
    "merged_nodes_count",
    "overall_progress_percent",
    "pending_probes_count",
    "prerequisite_edges_count",
    "pruned_nodes_count",
    "stage_progress_percent",
    "stop_reason",
    "uncertain_nodes_count",
    "unknown_nodes_count",
})

_ALLOWED_PROBE_FIELDS: Final[frozenset[str]] = frozenset({
    "format",
    "node_id",
    "probe_id",
    "requires_reasoning",
    "target_dimension",
})

_ALLOWED_PAYLOAD_FIELDS: Final[frozenset[str]] = frozenset({
    "error_code",
    "error_message",
    "metadata",
    "pending_probes",
    "progress",
    "stage",
    "status",
    "stop_reason",
})

_ALLOWED_EVENT_FIELDS: Final[frozenset[str]] = frozenset({
    "created_at_utc",
    "event_id",
    "event_kind",
    "job_id",
    "owner_id",
    "payload",
    "schema_version",
    "sequence_number",
    "stage",
    "status",
})

_ALLOWED_STATE_FIELDS: Final[frozenset[str]] = frozenset({
    "checkpoint_ids",
    "created_at_utc",
    "current_stage",
    "error_code",
    "error_message",
    "events",
    "job_id",
    "owner_id",
    "pending_probes",
    "progress",
    "schema_version",
    "status",
    "stop_reason",
    "target_concept_id",
    "target_concept_key",
    "target_concept_title",
    "topic",
    "updated_at_utc",
})

_ALLOWED_CHECKPOINT_FIELDS: Final[frozenset[str]] = frozenset({
    "checkpoint_id",
    "checkpoint_ids",
    "created_at_utc",
    "current_stage",
    "error_code",
    "error_message",
    "events",
    "job_id",
    "owner_id",
    "pending_probes",
    "progress",
    "schema_version",
    "status",
    "stop_reason",
    "target_concept_id",
    "target_concept_key",
    "target_concept_title",
    "topic",
})


# =============================================================================
# Data Transfer Objects
# =============================================================================


@dataclass(frozen=True, slots=True, repr=False)
class SafeProgressSnapshot:
    """Bounded, frontend-safe progress counters and stop reason without sensitive data.

    Contains only exact non-negative integers, bounded percentage estimates, and
    an optional closed stop reason. Excludes prompts, secrets, learner blobs, source texts,
    or internal exceptions.
    """

    iterations: int = 0
    discovered_nodes_count: int = 0
    prerequisite_edges_count: int = 0
    frontier_nodes_count: int = 0
    known_nodes_count: int = 0
    unknown_nodes_count: int = 0
    uncertain_nodes_count: int = 0
    pending_probes_count: int = 0
    completed_probes_count: int = 0
    pruned_nodes_count: int = 0
    merged_nodes_count: int = 0
    final_nodes_count: int = 0
    final_edges_count: int = 0
    stage_progress_percent: int = 0
    overall_progress_percent: int = 0
    stop_reason: PlanningStopReason | None = None

    def __post_init__(self) -> None:
        try:
            norm_iter = _validate_exact_int(self.iterations, max_val=MAX_COUNT)
            norm_disc = _validate_exact_int(
                self.discovered_nodes_count, max_val=MAX_COUNT
            )
            norm_edges = _validate_exact_int(
                self.prerequisite_edges_count, max_val=MAX_COUNT
            )
            norm_front = _validate_exact_int(
                self.frontier_nodes_count, max_val=MAX_COUNT
            )
            norm_known = _validate_exact_int(
                self.known_nodes_count, max_val=MAX_COUNT
            )
            norm_unknown = _validate_exact_int(
                self.unknown_nodes_count, max_val=MAX_COUNT
            )
            norm_uncertain = _validate_exact_int(
                self.uncertain_nodes_count, max_val=MAX_COUNT
            )
            norm_pend_probes = _validate_exact_int(
                self.pending_probes_count, max_val=MAX_COUNT
            )
            norm_comp_probes = _validate_exact_int(
                self.completed_probes_count, max_val=MAX_COUNT
            )
            norm_pruned = _validate_exact_int(
                self.pruned_nodes_count, max_val=MAX_COUNT
            )
            norm_merged = _validate_exact_int(
                self.merged_nodes_count, max_val=MAX_COUNT
            )
            norm_final_nodes = _validate_exact_int(
                self.final_nodes_count, max_val=MAX_COUNT
            )
            norm_final_edges = _validate_exact_int(
                self.final_edges_count, max_val=MAX_COUNT
            )
            norm_stg_pct = _validate_exact_int(
                self.stage_progress_percent,
                min_val=MIN_PERCENT,
                max_val=MAX_PERCENT,
            )
            norm_ovr_pct = _validate_exact_int(
                self.overall_progress_percent,
                min_val=MIN_PERCENT,
                max_val=MAX_PERCENT,
            )

            norm_stop: PlanningStopReason | None = None
            if self.stop_reason is not None:
                if (
                    type(self.stop_reason) is PlanningStopReason
                    or self.stop_reason in PlanningStopReason
                ):
                    norm_stop = PlanningStopReason(self.stop_reason)
                else:
                    raise PlanningJobValidationError()

            object.__setattr__(self, "iterations", norm_iter)
            object.__setattr__(self, "discovered_nodes_count", norm_disc)
            object.__setattr__(self, "prerequisite_edges_count", norm_edges)
            object.__setattr__(self, "frontier_nodes_count", norm_front)
            object.__setattr__(self, "known_nodes_count", norm_known)
            object.__setattr__(self, "unknown_nodes_count", norm_unknown)
            object.__setattr__(self, "uncertain_nodes_count", norm_uncertain)
            object.__setattr__(self, "pending_probes_count", norm_pend_probes)
            object.__setattr__(
                self, "completed_probes_count", norm_comp_probes
            )
            object.__setattr__(self, "pruned_nodes_count", norm_pruned)
            object.__setattr__(self, "merged_nodes_count", norm_merged)
            object.__setattr__(self, "final_nodes_count", norm_final_nodes)
            object.__setattr__(self, "final_edges_count", norm_final_edges)
            object.__setattr__(self, "stage_progress_percent", norm_stg_pct)
            object.__setattr__(self, "overall_progress_percent", norm_ovr_pct)
            object.__setattr__(self, "stop_reason", norm_stop)
        except PlanningJobError:
            raise
        except Exception:
            raise PlanningJobValidationError() from None

    def __str__(self) -> str:
        return "SafeProgressSnapshot()"

    def __repr__(self) -> str:
        return "SafeProgressSnapshot()"

    def to_dict(self) -> dict[str, Any]:
        """Convert snapshot to deterministic dictionary for serialization."""
        return {
            "completed_probes_count": self.completed_probes_count,
            "discovered_nodes_count": self.discovered_nodes_count,
            "final_edges_count": self.final_edges_count,
            "final_nodes_count": self.final_nodes_count,
            "frontier_nodes_count": self.frontier_nodes_count,
            "iterations": self.iterations,
            "known_nodes_count": self.known_nodes_count,
            "merged_nodes_count": self.merged_nodes_count,
            "overall_progress_percent": self.overall_progress_percent,
            "pending_probes_count": self.pending_probes_count,
            "prerequisite_edges_count": self.prerequisite_edges_count,
            "pruned_nodes_count": self.pruned_nodes_count,
            "stage_progress_percent": self.stage_progress_percent,
            "stop_reason": self.stop_reason.value if self.stop_reason else None,
            "uncertain_nodes_count": self.uncertain_nodes_count,
            "unknown_nodes_count": self.unknown_nodes_count,
        }

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> SafeProgressSnapshot:
        """Construct progress snapshot from dictionary, strictly rejecting unknown fields."""
        if not isinstance(data, Mapping) or isinstance(data, bool):
            raise PlanningJobValidationError()
        unknown = set(data.keys()) - _ALLOWED_SNAPSHOT_FIELDS
        if unknown:
            raise PlanningJobValidationError()

        stop_val = data.get("stop_reason")
        stop_reason = (
            PlanningStopReason(stop_val) if stop_val is not None else None
        )

        return cls(
            iterations=data.get("iterations", 0),
            discovered_nodes_count=data.get("discovered_nodes_count", 0),
            prerequisite_edges_count=data.get("prerequisite_edges_count", 0),
            frontier_nodes_count=data.get("frontier_nodes_count", 0),
            known_nodes_count=data.get("known_nodes_count", 0),
            unknown_nodes_count=data.get("unknown_nodes_count", 0),
            uncertain_nodes_count=data.get("uncertain_nodes_count", 0),
            pending_probes_count=data.get("pending_probes_count", 0),
            completed_probes_count=data.get("completed_probes_count", 0),
            pruned_nodes_count=data.get("pruned_nodes_count", 0),
            merged_nodes_count=data.get("merged_nodes_count", 0),
            final_nodes_count=data.get("final_nodes_count", 0),
            final_edges_count=data.get("final_edges_count", 0),
            stage_progress_percent=data.get("stage_progress_percent", 0),
            overall_progress_percent=data.get("overall_progress_percent", 0),
            stop_reason=stop_reason,
        )


@dataclass(frozen=True, slots=True, repr=False)
class SafeProbeDescriptor:
    """Safe, bounded descriptor of a diagnostic probe for frontend presentation.

    Contains only bounded identifiers, concept node UUID, format, and dimension.
    Does not contain ungrounded prompts, secrets, or internal learner model state.
    """

    probe_id: str
    node_id: UUID
    format: str
    requires_reasoning: bool = False
    target_dimension: str | None = None

    def __post_init__(self) -> None:
        try:
            norm_pid = _validate_safe_id(
                self.probe_id,
                min_len=MIN_PROBE_ID_CHARS,
                max_len=MAX_PROBE_ID_CHARS,
            )
            norm_nid = _validate_exact_uuid(self.node_id)

            if type(self.format) is not str or self.format not in (
                "mcq",
                "free_response",
            ):
                raise PlanningJobValidationError()

            norm_req_reas = _validate_exact_bool(self.requires_reasoning)

            norm_dim: str | None = None
            if self.target_dimension is not None:
                norm_dim = _validate_safe_id(self.target_dimension)

            object.__setattr__(self, "probe_id", norm_pid)
            object.__setattr__(self, "node_id", norm_nid)
            object.__setattr__(self, "format", self.format)
            object.__setattr__(self, "requires_reasoning", norm_req_reas)
            object.__setattr__(self, "target_dimension", norm_dim)
        except PlanningJobError:
            raise
        except Exception:
            raise PlanningJobValidationError() from None

    def __str__(self) -> str:
        return "SafeProbeDescriptor()"

    def __repr__(self) -> str:
        return "SafeProbeDescriptor()"

    def to_dict(self) -> dict[str, Any]:
        """Convert probe descriptor to deterministic dictionary."""
        return {
            "format": self.format,
            "node_id": str(self.node_id),
            "probe_id": self.probe_id,
            "requires_reasoning": self.requires_reasoning,
            "target_dimension": self.target_dimension,
        }

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> SafeProbeDescriptor:
        """Construct probe descriptor from dictionary, rejecting unknown fields."""
        if not isinstance(data, Mapping) or isinstance(data, bool):
            raise PlanningJobValidationError()
        unknown = set(data.keys()) - _ALLOWED_PROBE_FIELDS
        if unknown:
            raise PlanningJobValidationError()

        return cls(
            probe_id=data.get("probe_id"),  # type: ignore[arg-type]
            node_id=data.get("node_id"),  # type: ignore[arg-type]
            format=data.get("format"),  # type: ignore[arg-type]
            requires_reasoning=data.get("requires_reasoning", False),
            target_dimension=data.get("target_dimension"),
        )


@dataclass(frozen=True, slots=True, repr=False)
class SafePlanningEventPayload:
    """Bounded, frontend-safe payload for planning job lifecycle events."""

    stage: PlanningStage
    status: PlanningJobStatus
    progress: SafeProgressSnapshot = field(default_factory=SafeProgressSnapshot)
    stop_reason: PlanningStopReason | None = None
    error_code: PlanningJobErrorCode | None = None
    error_message: str | None = None
    pending_probes: tuple[SafeProbeDescriptor, ...] = ()
    metadata: Mapping[str, str | int | float | bool] = MappingProxyType({})

    def __post_init__(self) -> None:
        try:
            if (
                type(self.stage) is not PlanningStage
                and self.stage not in PlanningStage
            ):
                raise PlanningJobValidationError()
            norm_stage = PlanningStage(self.stage)

            if (
                type(self.status) is not PlanningJobStatus
                and self.status not in PlanningJobStatus
            ):
                raise PlanningJobValidationError()
            norm_status = PlanningJobStatus(self.status)

            norm_prog: SafeProgressSnapshot
            if type(self.progress) is SafeProgressSnapshot:
                norm_prog = self.progress
            elif isinstance(self.progress, (dict, Mapping)):
                norm_prog = SafeProgressSnapshot.from_dict(self.progress)
            else:
                raise PlanningJobValidationError()

            norm_stop: PlanningStopReason | None = None
            if self.stop_reason is not None:
                if (
                    type(self.stop_reason) is PlanningStopReason
                    or self.stop_reason in PlanningStopReason
                ):
                    norm_stop = PlanningStopReason(self.stop_reason)
                else:
                    raise PlanningJobValidationError()

            norm_code: PlanningJobErrorCode | None = None
            if self.error_code is not None:
                if (
                    type(self.error_code) is PlanningJobErrorCode
                    or self.error_code in PlanningJobErrorCode
                ):
                    norm_code = PlanningJobErrorCode(self.error_code)
                else:
                    raise PlanningJobValidationError()

            norm_msg: str | None = None
            if self.error_message is not None:
                if type(self.error_message) is not str:
                    raise PlanningJobValidationError()
                if self.error_message not in ALLOWED_ERROR_MESSAGES:
                    raise PlanningJobValidationError()
                norm_msg = self.error_message

            if not isinstance(self.pending_probes, (tuple, list)):
                raise PlanningJobValidationError()
            if len(self.pending_probes) > MAX_ITEMS_PER_PAYLOAD:
                raise PlanningJobValidationError()

            clean_probes: list[SafeProbeDescriptor] = []
            for item in self.pending_probes:
                if type(item) is SafeProbeDescriptor:
                    clean_probes.append(item)
                elif isinstance(item, (dict, Mapping)):
                    clean_probes.append(SafeProbeDescriptor.from_dict(item))
                else:
                    raise PlanningJobValidationError()

            if not isinstance(self.metadata, (dict, Mapping)):
                raise PlanningJobValidationError()
            if len(self.metadata) > MAX_METADATA_ENTRIES:
                raise PlanningJobValidationError()

            clean_meta: dict[str, str | int | float | bool] = {}
            for k, v in self.metadata.items():
                clean_k = _validate_safe_id(
                    k, min_len=1, max_len=MAX_METADATA_KEY_CHARS
                )
                if type(v) is bool:
                    clean_meta[clean_k] = v
                elif type(v) is int:
                    _validate_exact_int(v, min_val=-MAX_COUNT, max_val=MAX_COUNT)
                    clean_meta[clean_k] = v
                elif type(v) is float:
                    if not math.isfinite(v):
                        raise PlanningJobValidationError()
                    clean_meta[clean_k] = v
                elif type(v) is str:
                    clean_v = _validate_bounded_str(
                        v,
                        min_len=0,
                        max_len=MAX_METADATA_VAL_CHARS,
                        check_security=True,
                        allow_newlines=False,
                    )
                    clean_meta[clean_k] = clean_v
                else:
                    raise PlanningJobValidationError()

            object.__setattr__(self, "stage", norm_stage)
            object.__setattr__(self, "status", norm_status)
            object.__setattr__(self, "progress", norm_prog)
            object.__setattr__(self, "stop_reason", norm_stop)
            object.__setattr__(self, "error_code", norm_code)
            object.__setattr__(self, "error_message", norm_msg)
            object.__setattr__(self, "pending_probes", tuple(clean_probes))
            object.__setattr__(self, "metadata", MappingProxyType(clean_meta))
        except PlanningJobError:
            raise
        except Exception:
            raise PlanningJobValidationError() from None

    def __str__(self) -> str:
        return "SafePlanningEventPayload()"

    def __repr__(self) -> str:
        return "SafePlanningEventPayload()"

    def to_dict(self) -> dict[str, Any]:
        """Convert payload to deterministic dictionary."""
        return {
            "error_code": self.error_code.value if self.error_code else None,
            "error_message": self.error_message,
            "metadata": dict(sorted(self.metadata.items())),
            "pending_probes": [p.to_dict() for p in self.pending_probes],
            "progress": self.progress.to_dict(),
            "stage": self.stage.value,
            "status": self.status.value,
            "stop_reason": self.stop_reason.value if self.stop_reason else None,
        }

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> SafePlanningEventPayload:
        """Construct event payload from dictionary, strictly rejecting unknown fields."""
        if not isinstance(data, Mapping) or isinstance(data, bool):
            raise PlanningJobValidationError()
        unknown = set(data.keys()) - _ALLOWED_PAYLOAD_FIELDS
        if unknown:
            raise PlanningJobValidationError()

        stage_val = data.get("stage")
        if stage_val not in PlanningStage:
            raise PlanningJobValidationError()
        stage = PlanningStage(stage_val)

        status_val = data.get("status")
        if status_val not in PlanningJobStatus:
            raise PlanningJobValidationError()
        status = PlanningJobStatus(status_val)

        prog_data = data.get("progress")
        if not isinstance(prog_data, Mapping):
            raise PlanningJobValidationError()
        progress = SafeProgressSnapshot.from_dict(prog_data)

        stop_val = data.get("stop_reason")
        stop_reason = (
            PlanningStopReason(stop_val) if stop_val is not None else None
        )

        code_val = data.get("error_code")
        error_code = (
            PlanningJobErrorCode(code_val) if code_val is not None else None
        )

        error_message = data.get("error_message")

        raw_probes = data.get("pending_probes", ())
        if not isinstance(raw_probes, (list, tuple)):
            raise PlanningJobValidationError()
        probes = tuple(
            SafeProbeDescriptor.from_dict(p)
            if isinstance(p, Mapping)
            else p
            for p in raw_probes
        )

        metadata = data.get("metadata", {})
        if not isinstance(metadata, Mapping):
            raise PlanningJobValidationError()

        return cls(
            stage=stage,
            status=status,
            progress=progress,
            stop_reason=stop_reason,
            error_code=error_code,
            error_message=error_message,
            pending_probes=probes,
            metadata=metadata,
        )


@dataclass(frozen=True, slots=True, repr=False)
class PlanningJobEvent:
    """Immutable, bounded lifecycle event in a planning job."""

    event_id: UUID
    job_id: UUID
    owner_id: UUID
    sequence_number: int
    stage: PlanningStage
    event_kind: PlanningJobEventKind
    status: PlanningJobStatus
    payload: SafePlanningEventPayload
    created_at_utc: str
    schema_version: int = SCHEMA_VERSION

    def __post_init__(self) -> None:
        try:
            if (
                type(self.schema_version) is not int
                or self.schema_version != SCHEMA_VERSION
            ):
                raise PlanningJobValidationError()

            norm_eid = _validate_exact_uuid(self.event_id)
            norm_jid = _validate_exact_uuid(self.job_id)
            norm_oid = _validate_exact_uuid(self.owner_id)

            norm_seq = _validate_exact_int(
                self.sequence_number, min_val=1, max_val=MAX_SEQUENCE_NUMBER
            )

            if (
                type(self.stage) is not PlanningStage
                and self.stage not in PlanningStage
            ):
                raise PlanningJobValidationError()
            norm_stage = PlanningStage(self.stage)

            if (
                type(self.event_kind) is not PlanningJobEventKind
                and self.event_kind not in PlanningJobEventKind
            ):
                raise PlanningJobValidationError()
            norm_kind = PlanningJobEventKind(self.event_kind)

            if (
                type(self.status) is not PlanningJobStatus
                and self.status not in PlanningJobStatus
            ):
                raise PlanningJobValidationError()
            norm_status = PlanningJobStatus(self.status)

            norm_payload: SafePlanningEventPayload
            if type(self.payload) is SafePlanningEventPayload:
                norm_payload = self.payload
            elif isinstance(self.payload, (dict, Mapping)):
                norm_payload = SafePlanningEventPayload.from_dict(self.payload)
            else:
                raise PlanningJobValidationError()

            if (
                norm_payload.stage != norm_stage
                or norm_payload.status != norm_status
            ):
                raise PlanningJobValidationError()

            norm_created = _validate_utc_timestamp(self.created_at_utc)

            object.__setattr__(self, "event_id", norm_eid)
            object.__setattr__(self, "job_id", norm_jid)
            object.__setattr__(self, "owner_id", norm_oid)
            object.__setattr__(self, "sequence_number", norm_seq)
            object.__setattr__(self, "stage", norm_stage)
            object.__setattr__(self, "event_kind", norm_kind)
            object.__setattr__(self, "status", norm_status)
            object.__setattr__(self, "payload", norm_payload)
            object.__setattr__(self, "created_at_utc", norm_created)
        except PlanningJobError:
            raise
        except Exception:
            raise PlanningJobValidationError() from None

    def __str__(self) -> str:
        return "PlanningJobEvent()"

    def __repr__(self) -> str:
        return "PlanningJobEvent()"

    def to_dict(self) -> dict[str, Any]:
        """Convert event to deterministic dictionary."""
        return {
            "created_at_utc": self.created_at_utc,
            "event_id": str(self.event_id),
            "event_kind": self.event_kind.value,
            "job_id": str(self.job_id),
            "owner_id": str(self.owner_id),
            "payload": self.payload.to_dict(),
            "schema_version": self.schema_version,
            "sequence_number": self.sequence_number,
            "stage": self.stage.value,
            "status": self.status.value,
        }

    @classmethod
    def from_dict(
        cls,
        data: Mapping[str, Any],
        *,
        expected_owner_id: UUID | str | None = None,
        expected_job_id: UUID | str | None = None,
    ) -> PlanningJobEvent:
        """Construct planning event from dictionary, rejecting unknown fields."""
        if not isinstance(data, Mapping) or isinstance(data, bool):
            raise PlanningJobValidationError()
        unknown = set(data.keys()) - _ALLOWED_EVENT_FIELDS
        if unknown:
            raise PlanningJobValidationError()

        schema_ver = data.get("schema_version", SCHEMA_VERSION)
        if type(schema_ver) is not int or schema_ver != SCHEMA_VERSION:
            raise PlanningJobValidationError()

        norm_eid = _validate_exact_uuid(data.get("event_id"))
        norm_jid = _validate_exact_uuid(data.get("job_id"))
        norm_oid = _validate_exact_uuid(data.get("owner_id"))

        if expected_owner_id is not None:
            if norm_oid != _validate_exact_uuid(expected_owner_id):
                raise PlanningJobValidationError()

        if expected_job_id is not None:
            if norm_jid != _validate_exact_uuid(expected_job_id):
                raise PlanningJobValidationError()

        seq = data.get("sequence_number")
        stage = PlanningStage(data.get("stage"))  # type: ignore[arg-type]
        kind = PlanningJobEventKind(data.get("event_kind"))  # type: ignore[arg-type]
        status = PlanningJobStatus(data.get("status"))  # type: ignore[arg-type]

        raw_payload = data.get("payload")
        if not isinstance(raw_payload, Mapping):
            raise PlanningJobValidationError()
        payload = SafePlanningEventPayload.from_dict(raw_payload)

        created_at_utc = data.get("created_at_utc", "")

        return cls(
            event_id=norm_eid,
            job_id=norm_jid,
            owner_id=norm_oid,
            sequence_number=seq,  # type: ignore[arg-type]
            stage=stage,
            event_kind=kind,
            status=status,
            payload=payload,
            created_at_utc=created_at_utc,
            schema_version=schema_ver,
        )

    def to_json(self) -> str:
        """Serialize event to canonical JSON string."""
        return json.dumps(self.to_dict(), sort_keys=True, separators=(",", ":"))

    @classmethod
    def from_json(
        cls,
        json_str: str,
        *,
        expected_owner_id: UUID | str | None = None,
        expected_job_id: UUID | str | None = None,
    ) -> PlanningJobEvent:
        """Construct planning event from JSON string, verifying owner."""
        if type(json_str) is not str or isinstance(json_str, bool):
            raise PlanningJobValidationError()
        try:
            data = json.loads(json_str)
        except Exception:
            raise PlanningJobValidationError() from None
        return cls.from_dict(
            data,
            expected_owner_id=expected_owner_id,
            expected_job_id=expected_job_id,
        )


@dataclass(frozen=True, slots=True, repr=False)
class PlanningJobState:
    """Frozen, slotted immutable owner-scoped planning job state."""

    job_id: UUID
    owner_id: UUID
    topic: str
    status: PlanningJobStatus = PlanningJobStatus.QUEUED
    current_stage: PlanningStage = PlanningStage.TARGET_RESOLUTION
    target_concept_id: UUID | None = None
    target_concept_key: str | None = None
    target_concept_title: str | None = None
    progress: SafeProgressSnapshot = field(default_factory=SafeProgressSnapshot)
    events: tuple[PlanningJobEvent, ...] = ()
    checkpoint_ids: tuple[UUID, ...] = ()
    stop_reason: PlanningStopReason | None = None
    error_code: PlanningJobErrorCode | None = None
    error_message: str | None = None
    pending_probes: tuple[SafeProbeDescriptor, ...] = ()
    created_at_utc: str = ""
    updated_at_utc: str = ""
    schema_version: int = SCHEMA_VERSION

    def __post_init__(self) -> None:
        try:
            if (
                type(self.schema_version) is not int
                or self.schema_version != SCHEMA_VERSION
            ):
                raise PlanningJobValidationError()

            norm_jid = _validate_exact_uuid(self.job_id)
            norm_oid = _validate_exact_uuid(self.owner_id)

            clean_topic = _validate_bounded_str(
                self.topic,
                min_len=MIN_TOPIC_CHARS,
                max_len=MAX_TOPIC_CHARS,
                check_security=True,
                allow_newlines=False,
            )

            if (
                type(self.status) is not PlanningJobStatus
                and self.status not in PlanningJobStatus
            ):
                raise PlanningJobValidationError()
            norm_status = PlanningJobStatus(self.status)

            if (
                type(self.current_stage) is not PlanningStage
                and self.current_stage not in PlanningStage
            ):
                raise PlanningJobValidationError()
            norm_stage = PlanningStage(self.current_stage)

            norm_cid = _validate_optional_uuid(self.target_concept_id)

            norm_ckey: str | None = None
            if self.target_concept_key is not None:
                norm_ckey = normalize_concept_key(self.target_concept_key)

            norm_ctitle: str | None = None
            if self.target_concept_title is not None:
                norm_ctitle = _validate_bounded_str(
                    self.target_concept_title,
                    min_len=MIN_TITLE_CHARS,
                    max_len=MAX_TITLE_CHARS,
                    check_security=True,
                    allow_newlines=False,
                )

            norm_prog: SafeProgressSnapshot
            if type(self.progress) is SafeProgressSnapshot:
                norm_prog = self.progress
            elif isinstance(self.progress, (dict, Mapping)):
                norm_prog = SafeProgressSnapshot.from_dict(self.progress)
            else:
                raise PlanningJobValidationError()

            if not isinstance(self.events, (tuple, list)):
                raise PlanningJobValidationError()
            if len(self.events) > MAX_EVENTS_PER_JOB:
                raise PlanningJobValidationError()

            clean_events: list[PlanningJobEvent] = []
            expected_seq = 1
            for ev in self.events:
                ev_obj: PlanningJobEvent
                if type(ev) is PlanningJobEvent:
                    ev_obj = ev
                elif isinstance(ev, (dict, Mapping)):
                    ev_obj = PlanningJobEvent.from_dict(
                        ev, expected_owner_id=norm_oid, expected_job_id=norm_jid
                    )
                else:
                    raise PlanningJobValidationError()

                if ev_obj.owner_id != norm_oid or ev_obj.job_id != norm_jid:
                    raise PlanningJobValidationError()
                if ev_obj.sequence_number != expected_seq:
                    raise PlanningJobValidationError()
                expected_seq += 1
                clean_events.append(ev_obj)

            if not isinstance(self.checkpoint_ids, (tuple, list)):
                raise PlanningJobValidationError()
            if len(self.checkpoint_ids) > MAX_CHECKPOINTS_PER_JOB:
                raise PlanningJobValidationError()

            clean_cp_ids: list[UUID] = []
            seen_cp_ids: set[UUID] = set()
            for cid in self.checkpoint_ids:
                norm_cp = _validate_exact_uuid(cid)
                if norm_cp in seen_cp_ids:
                    raise PlanningJobValidationError()
                seen_cp_ids.add(norm_cp)
                clean_cp_ids.append(norm_cp)

            norm_stop: PlanningStopReason | None = None
            if self.stop_reason is not None:
                if (
                    type(self.stop_reason) is PlanningStopReason
                    or self.stop_reason in PlanningStopReason
                ):
                    norm_stop = PlanningStopReason(self.stop_reason)
                else:
                    raise PlanningJobValidationError()

            norm_code: PlanningJobErrorCode | None = None
            if self.error_code is not None:
                if (
                    type(self.error_code) is PlanningJobErrorCode
                    or self.error_code in PlanningJobErrorCode
                ):
                    norm_code = PlanningJobErrorCode(self.error_code)
                else:
                    raise PlanningJobValidationError()

            norm_msg: str | None = None
            if self.error_message is not None:
                if type(self.error_message) is not str:
                    raise PlanningJobValidationError()
                if self.error_message not in ALLOWED_ERROR_MESSAGES:
                    raise PlanningJobValidationError()
                norm_msg = self.error_message

            if not isinstance(self.pending_probes, (tuple, list)):
                raise PlanningJobValidationError()
            if len(self.pending_probes) > MAX_ITEMS_PER_PAYLOAD:
                raise PlanningJobValidationError()

            clean_probes: list[SafeProbeDescriptor] = []
            for p in self.pending_probes:
                if type(p) is SafeProbeDescriptor:
                    clean_probes.append(p)
                elif isinstance(p, (dict, Mapping)):
                    clean_probes.append(SafeProbeDescriptor.from_dict(p))
                else:
                    raise PlanningJobValidationError()

            norm_created = _validate_utc_timestamp(self.created_at_utc)
            norm_updated = (
                _validate_utc_timestamp(self.updated_at_utc)
                if self.updated_at_utc
                else norm_created
            )

            object.__setattr__(self, "job_id", norm_jid)
            object.__setattr__(self, "owner_id", norm_oid)
            object.__setattr__(self, "topic", clean_topic)
            object.__setattr__(self, "status", norm_status)
            object.__setattr__(self, "current_stage", norm_stage)
            object.__setattr__(self, "target_concept_id", norm_cid)
            object.__setattr__(self, "target_concept_key", norm_ckey)
            object.__setattr__(self, "target_concept_title", norm_ctitle)
            object.__setattr__(self, "progress", norm_prog)
            object.__setattr__(self, "events", tuple(clean_events))
            object.__setattr__(self, "checkpoint_ids", tuple(clean_cp_ids))
            object.__setattr__(self, "stop_reason", norm_stop)
            object.__setattr__(self, "error_code", norm_code)
            object.__setattr__(self, "error_message", norm_msg)
            object.__setattr__(self, "pending_probes", tuple(clean_probes))
            object.__setattr__(self, "created_at_utc", norm_created)
            object.__setattr__(self, "updated_at_utc", norm_updated)
        except PlanningJobError:
            raise
        except Exception:
            raise PlanningJobValidationError() from None

    def __str__(self) -> str:
        return "PlanningJobState()"

    def __repr__(self) -> str:
        return "PlanningJobState()"

    def is_terminal(self) -> bool:
        """Whether the job is in a terminal status (completed, failed, cancelled)."""
        return self.status in TERMINAL_STATUSES

    def is_paused(self) -> bool:
        """Whether the job is currently paused (e.g., waiting for diagnostic probes)."""
        return self.status in PAUSED_STATUSES

    def is_running(self) -> bool:
        """Whether the job is actively executing."""
        return self.status == PlanningJobStatus.RUNNING

    def can_transition_to_stage(self, stage: PlanningStage) -> bool:
        """Check if transitioning to stage from current stage is deterministically legal."""
        if not self.is_running():
            return False
        curr_idx = STAGE_ORDER_INDEX.get(self.current_stage)
        target_idx = STAGE_ORDER_INDEX.get(stage)
        if curr_idx is None or target_idx is None:
            return False
        return target_idx == curr_idx + 1

    def create_checkpoint(
        self,
        checkpoint_id: UUID | str | None = None,
        created_at_utc: str | None = None,
    ) -> PlanningJobCheckpoint:
        """Create a versioned checkpoint from this planning job state."""
        return create_checkpoint(
            self,
            checkpoint_id=checkpoint_id,
            created_at_utc=created_at_utc,
        )

    def to_dict(self) -> dict[str, Any]:
        """Convert state to deterministic dictionary."""
        return {
            "checkpoint_ids": [str(cid) for cid in self.checkpoint_ids],
            "created_at_utc": self.created_at_utc,
            "current_stage": self.current_stage.value,
            "error_code": self.error_code.value if self.error_code else None,
            "error_message": self.error_message,
            "events": [ev.to_dict() for ev in self.events],
            "job_id": str(self.job_id),
            "owner_id": str(self.owner_id),
            "pending_probes": [p.to_dict() for p in self.pending_probes],
            "progress": self.progress.to_dict(),
            "schema_version": self.schema_version,
            "status": self.status.value,
            "stop_reason": self.stop_reason.value if self.stop_reason else None,
            "target_concept_id": (
                str(self.target_concept_id) if self.target_concept_id else None
            ),
            "target_concept_key": self.target_concept_key,
            "target_concept_title": self.target_concept_title,
            "topic": self.topic,
            "updated_at_utc": self.updated_at_utc,
        }

    @classmethod
    def from_dict(
        cls,
        data: Mapping[str, Any],
        *,
        expected_owner_id: UUID | str | None = None,
    ) -> PlanningJobState:
        """Construct state from dictionary, strictly rejecting unknown fields and verifying owner."""
        if not isinstance(data, Mapping) or isinstance(data, bool):
            raise PlanningJobValidationError()
        unknown = set(data.keys()) - _ALLOWED_STATE_FIELDS
        if unknown:
            raise PlanningJobValidationError()

        schema_ver = data.get("schema_version", SCHEMA_VERSION)
        if type(schema_ver) is not int or schema_ver != SCHEMA_VERSION:
            raise PlanningJobValidationError()

        norm_jid = _validate_exact_uuid(data.get("job_id"))
        norm_oid = _validate_exact_uuid(data.get("owner_id"))

        if expected_owner_id is not None:
            if norm_oid != _validate_exact_uuid(expected_owner_id):
                raise PlanningJobValidationError()

        topic = data.get("topic")
        status = PlanningJobStatus(data.get("status", PlanningJobStatus.QUEUED))
        stage = PlanningStage(
            data.get("current_stage", PlanningStage.TARGET_RESOLUTION)
        )

        target_concept_id = data.get("target_concept_id")
        target_concept_key = data.get("target_concept_key")
        target_concept_title = data.get("target_concept_title")

        prog_data = data.get("progress", {})
        progress = (
            SafeProgressSnapshot.from_dict(prog_data)
            if isinstance(prog_data, Mapping)
            else SafeProgressSnapshot()
        )

        raw_events = data.get("events", ())
        events = tuple(
            PlanningJobEvent.from_dict(
                e, expected_owner_id=norm_oid, expected_job_id=norm_jid
            )
            if isinstance(e, Mapping)
            else e
            for e in raw_events
        )

        raw_cp_ids = data.get("checkpoint_ids", ())
        checkpoint_ids = tuple(raw_cp_ids)

        stop_val = data.get("stop_reason")
        stop_reason = (
            PlanningStopReason(stop_val) if stop_val is not None else None
        )

        code_val = data.get("error_code")
        error_code = (
            PlanningJobErrorCode(code_val) if code_val is not None else None
        )

        error_message = data.get("error_message")

        raw_probes = data.get("pending_probes", ())
        probes = tuple(
            SafeProbeDescriptor.from_dict(p)
            if isinstance(p, Mapping)
            else p
            for p in raw_probes
        )

        created_at_utc = data.get("created_at_utc", "")
        updated_at_utc = data.get("updated_at_utc", "")

        return cls(
            job_id=norm_jid,
            owner_id=norm_oid,
            topic=topic,  # type: ignore[arg-type]
            status=status,
            current_stage=stage,
            target_concept_id=target_concept_id,
            target_concept_key=target_concept_key,
            target_concept_title=target_concept_title,
            progress=progress,
            events=events,
            checkpoint_ids=checkpoint_ids,  # type: ignore[arg-type]
            stop_reason=stop_reason,
            error_code=error_code,
            error_message=error_message,
            pending_probes=probes,
            created_at_utc=created_at_utc,
            updated_at_utc=updated_at_utc,
            schema_version=schema_ver,
        )

    def to_json(self) -> str:
        """Serialize state to canonical JSON string."""
        return json.dumps(self.to_dict(), sort_keys=True, separators=(",", ":"))

    @classmethod
    def from_json(
        cls,
        json_str: str,
        *,
        expected_owner_id: UUID | str | None = None,
    ) -> PlanningJobState:
        """Construct state from JSON string, verifying owner."""
        if type(json_str) is not str or isinstance(json_str, bool):
            raise PlanningJobValidationError()
        try:
            data = json.loads(json_str)
        except Exception:
            raise PlanningJobValidationError() from None
        return cls.from_dict(data, expected_owner_id=expected_owner_id)


@dataclass(frozen=True, slots=True, repr=False)
class PlanningJobCheckpoint:
    """Versioned immutable checkpoint of planning job state for pause/resume and recovery."""

    checkpoint_id: UUID
    job_id: UUID
    owner_id: UUID
    topic: str
    status: PlanningJobStatus
    current_stage: PlanningStage
    target_concept_id: UUID | None = None
    target_concept_key: str | None = None
    target_concept_title: str | None = None
    progress: SafeProgressSnapshot = field(default_factory=SafeProgressSnapshot)
    events: tuple[PlanningJobEvent, ...] = ()
    checkpoint_ids: tuple[UUID, ...] = ()
    stop_reason: PlanningStopReason | None = None
    error_code: PlanningJobErrorCode | None = None
    error_message: str | None = None
    pending_probes: tuple[SafeProbeDescriptor, ...] = ()
    created_at_utc: str = ""
    schema_version: int = SCHEMA_VERSION

    def __post_init__(self) -> None:
        try:
            if (
                type(self.schema_version) is not int
                or self.schema_version != SCHEMA_VERSION
            ):
                raise PlanningJobValidationError()

            norm_cid = _validate_exact_uuid(self.checkpoint_id)
            norm_jid = _validate_exact_uuid(self.job_id)
            norm_oid = _validate_exact_uuid(self.owner_id)

            clean_topic = _validate_bounded_str(
                self.topic,
                min_len=MIN_TOPIC_CHARS,
                max_len=MAX_TOPIC_CHARS,
                check_security=True,
                allow_newlines=False,
            )

            if (
                type(self.status) is not PlanningJobStatus
                and self.status not in PlanningJobStatus
            ):
                raise PlanningJobValidationError()
            norm_status = PlanningJobStatus(self.status)

            if (
                type(self.current_stage) is not PlanningStage
                and self.current_stage not in PlanningStage
            ):
                raise PlanningJobValidationError()
            norm_stage = PlanningStage(self.current_stage)

            norm_target_id = _validate_optional_uuid(self.target_concept_id)

            norm_ckey: str | None = None
            if self.target_concept_key is not None:
                norm_ckey = normalize_concept_key(self.target_concept_key)

            norm_ctitle: str | None = None
            if self.target_concept_title is not None:
                norm_ctitle = _validate_bounded_str(
                    self.target_concept_title,
                    min_len=MIN_TITLE_CHARS,
                    max_len=MAX_TITLE_CHARS,
                    check_security=True,
                    allow_newlines=False,
                )

            norm_prog: SafeProgressSnapshot
            if type(self.progress) is SafeProgressSnapshot:
                norm_prog = self.progress
            elif isinstance(self.progress, (dict, Mapping)):
                norm_prog = SafeProgressSnapshot.from_dict(self.progress)
            else:
                raise PlanningJobValidationError()

            if not isinstance(self.events, (tuple, list)):
                raise PlanningJobValidationError()
            if len(self.events) > MAX_EVENTS_PER_JOB:
                raise PlanningJobValidationError()

            clean_events: list[PlanningJobEvent] = []
            expected_seq = 1
            for ev in self.events:
                ev_obj: PlanningJobEvent
                if type(ev) is PlanningJobEvent:
                    ev_obj = ev
                elif isinstance(ev, (dict, Mapping)):
                    ev_obj = PlanningJobEvent.from_dict(
                        ev, expected_owner_id=norm_oid, expected_job_id=norm_jid
                    )
                else:
                    raise PlanningJobValidationError()

                if ev_obj.owner_id != norm_oid or ev_obj.job_id != norm_jid:
                    raise PlanningJobValidationError()
                if ev_obj.sequence_number != expected_seq:
                    raise PlanningJobValidationError()
                expected_seq += 1
                clean_events.append(ev_obj)

            if not isinstance(self.checkpoint_ids, (tuple, list)):
                raise PlanningJobValidationError()

            clean_cp_ids: list[UUID] = []
            seen_cp_ids: set[UUID] = set()
            for cid in self.checkpoint_ids:
                norm_cp = _validate_exact_uuid(cid)
                if norm_cp in seen_cp_ids:
                    raise PlanningJobValidationError()
                seen_cp_ids.add(norm_cp)
                clean_cp_ids.append(norm_cp)

            norm_stop: PlanningStopReason | None = None
            if self.stop_reason is not None:
                if (
                    type(self.stop_reason) is PlanningStopReason
                    or self.stop_reason in PlanningStopReason
                ):
                    norm_stop = PlanningStopReason(self.stop_reason)
                else:
                    raise PlanningJobValidationError()

            norm_code: PlanningJobErrorCode | None = None
            if self.error_code is not None:
                if (
                    type(self.error_code) is PlanningJobErrorCode
                    or self.error_code in PlanningJobErrorCode
                ):
                    norm_code = PlanningJobErrorCode(self.error_code)
                else:
                    raise PlanningJobValidationError()

            norm_msg: str | None = None
            if self.error_message is not None:
                if type(self.error_message) is not str:
                    raise PlanningJobValidationError()
                if self.error_message not in ALLOWED_ERROR_MESSAGES:
                    raise PlanningJobValidationError()
                norm_msg = self.error_message

            if not isinstance(self.pending_probes, (tuple, list)):
                raise PlanningJobValidationError()

            clean_probes: list[SafeProbeDescriptor] = []
            for p in self.pending_probes:
                if type(p) is SafeProbeDescriptor:
                    clean_probes.append(p)
                elif isinstance(p, (dict, Mapping)):
                    clean_probes.append(SafeProbeDescriptor.from_dict(p))
                else:
                    raise PlanningJobValidationError()

            norm_created = _validate_utc_timestamp(self.created_at_utc)

            object.__setattr__(self, "checkpoint_id", norm_cid)
            object.__setattr__(self, "job_id", norm_jid)
            object.__setattr__(self, "owner_id", norm_oid)
            object.__setattr__(self, "topic", clean_topic)
            object.__setattr__(self, "status", norm_status)
            object.__setattr__(self, "current_stage", norm_stage)
            object.__setattr__(self, "target_concept_id", norm_target_id)
            object.__setattr__(self, "target_concept_key", norm_ckey)
            object.__setattr__(self, "target_concept_title", norm_ctitle)
            object.__setattr__(self, "progress", norm_prog)
            object.__setattr__(self, "events", tuple(clean_events))
            object.__setattr__(self, "checkpoint_ids", tuple(clean_cp_ids))
            object.__setattr__(self, "stop_reason", norm_stop)
            object.__setattr__(self, "error_code", norm_code)
            object.__setattr__(self, "error_message", norm_msg)
            object.__setattr__(self, "pending_probes", tuple(clean_probes))
            object.__setattr__(self, "created_at_utc", norm_created)
        except PlanningJobError:
            raise
        except Exception:
            raise PlanningJobValidationError() from None

    def __str__(self) -> str:
        return "PlanningJobCheckpoint()"

    def __repr__(self) -> str:
        return "PlanningJobCheckpoint()"

    def resume(
        self,
        *,
        expected_owner_id: UUID | str | None = None,
        resume_active: bool = True,
        event_id: UUID | str | None = None,
        created_at_utc: str | None = None,
    ) -> tuple[PlanningJobState, PlanningJobEvent]:
        """Resume planning job state from this checkpoint."""
        return resume_from_checkpoint(
            self,
            expected_owner_id=expected_owner_id,
            resume_active=resume_active,
            event_id=event_id,
            created_at_utc=created_at_utc,
        )

    def to_dict(self) -> dict[str, Any]:
        """Convert checkpoint to deterministic dictionary."""
        return {
            "checkpoint_id": str(self.checkpoint_id),
            "checkpoint_ids": [str(cid) for cid in self.checkpoint_ids],
            "created_at_utc": self.created_at_utc,
            "current_stage": self.current_stage.value,
            "error_code": self.error_code.value if self.error_code else None,
            "error_message": self.error_message,
            "events": [ev.to_dict() for ev in self.events],
            "job_id": str(self.job_id),
            "owner_id": str(self.owner_id),
            "pending_probes": [p.to_dict() for p in self.pending_probes],
            "progress": self.progress.to_dict(),
            "schema_version": self.schema_version,
            "status": self.status.value,
            "stop_reason": self.stop_reason.value if self.stop_reason else None,
            "target_concept_id": (
                str(self.target_concept_id) if self.target_concept_id else None
            ),
            "target_concept_key": self.target_concept_key,
            "target_concept_title": self.target_concept_title,
            "topic": self.topic,
        }

    @classmethod
    def from_dict(
        cls,
        data: Mapping[str, Any],
        *,
        expected_owner_id: UUID | str | None = None,
    ) -> PlanningJobCheckpoint:
        """Construct checkpoint from dictionary, rejecting unknown fields and verifying owner."""
        if not isinstance(data, Mapping) or isinstance(data, bool):
            raise PlanningJobValidationError()
        unknown = set(data.keys()) - _ALLOWED_CHECKPOINT_FIELDS
        if unknown:
            raise PlanningJobValidationError()

        schema_ver = data.get("schema_version", SCHEMA_VERSION)
        if type(schema_ver) is not int or schema_ver != SCHEMA_VERSION:
            raise PlanningJobValidationError()

        norm_cid = _validate_exact_uuid(data.get("checkpoint_id"))
        norm_jid = _validate_exact_uuid(data.get("job_id"))
        norm_oid = _validate_exact_uuid(data.get("owner_id"))

        if expected_owner_id is not None:
            if norm_oid != _validate_exact_uuid(expected_owner_id):
                raise PlanningJobValidationError()

        topic = data.get("topic")
        status = PlanningJobStatus(data.get("status"))  # type: ignore[arg-type]
        stage = PlanningStage(data.get("current_stage"))  # type: ignore[arg-type]

        target_concept_id = data.get("target_concept_id")
        target_concept_key = data.get("target_concept_key")
        target_concept_title = data.get("target_concept_title")

        prog_data = data.get("progress", {})
        progress = (
            SafeProgressSnapshot.from_dict(prog_data)
            if isinstance(prog_data, Mapping)
            else SafeProgressSnapshot()
        )

        raw_events = data.get("events", ())
        events = tuple(
            PlanningJobEvent.from_dict(
                e, expected_owner_id=norm_oid, expected_job_id=norm_jid
            )
            if isinstance(e, Mapping)
            else e
            for e in raw_events
        )

        raw_cp_ids = data.get("checkpoint_ids", ())
        checkpoint_ids = tuple(raw_cp_ids)

        stop_val = data.get("stop_reason")
        stop_reason = (
            PlanningStopReason(stop_val) if stop_val is not None else None
        )

        code_val = data.get("error_code")
        error_code = (
            PlanningJobErrorCode(code_val) if code_val is not None else None
        )

        error_message = data.get("error_message")

        raw_probes = data.get("pending_probes", ())
        probes = tuple(
            SafeProbeDescriptor.from_dict(p)
            if isinstance(p, Mapping)
            else p
            for p in raw_probes
        )

        created_at_utc = data.get("created_at_utc", "")

        return cls(
            checkpoint_id=norm_cid,
            job_id=norm_jid,
            owner_id=norm_oid,
            topic=topic,  # type: ignore[arg-type]
            status=status,
            current_stage=stage,
            target_concept_id=target_concept_id,
            target_concept_key=target_concept_key,
            target_concept_title=target_concept_title,
            progress=progress,
            events=events,
            checkpoint_ids=checkpoint_ids,  # type: ignore[arg-type]
            stop_reason=stop_reason,
            error_code=error_code,
            error_message=error_message,
            pending_probes=probes,
            created_at_utc=created_at_utc,
            schema_version=schema_ver,
        )

    def to_json(self) -> str:
        """Serialize checkpoint to canonical JSON string."""
        return json.dumps(self.to_dict(), sort_keys=True, separators=(",", ":"))

    @classmethod
    def from_json(
        cls,
        json_str: str,
        *,
        expected_owner_id: UUID | str | None = None,
    ) -> PlanningJobCheckpoint:
        """Construct checkpoint from JSON string, verifying owner."""
        if type(json_str) is not str or isinstance(json_str, bool):
            raise PlanningJobValidationError()
        try:
            data = json.loads(json_str)
        except Exception:
            raise PlanningJobValidationError() from None
        return cls.from_dict(data, expected_owner_id=expected_owner_id)


# =============================================================================
# Event Ordering, Replay, and Deduplication
# =============================================================================


def deduplicate_events(
    events: Sequence[PlanningJobEvent],
    *,
    require_contiguous: bool = False,
) -> tuple[PlanningJobEvent, ...]:
    """Deterministically deduplicate and order events by sequence number.

    Rejects mismatched job_ids, mismatched owner_ids, and conflicting event definitions
    with identical sequence numbers.
    """
    if not isinstance(events, Sequence) or isinstance(events, (str, bytes)):
        raise PlanningJobValidationError()
    if not events:
        return ()

    first_job = events[0].job_id
    first_owner = events[0].owner_id

    seen_seqs: dict[int, PlanningJobEvent] = {}

    for ev in events:
        if type(ev) is not PlanningJobEvent:
            raise PlanningJobValidationError()
        if ev.job_id != first_job or ev.owner_id != first_owner:
            raise PlanningJobValidationError()

        seq = ev.sequence_number
        if seq in seen_seqs:
            existing = seen_seqs[seq]
            if (
                existing.event_id != ev.event_id
                or existing.event_kind != ev.event_kind
                or existing.stage != ev.stage
                or existing.status != ev.status
            ):
                raise PlanningJobValidationError()
        else:
            seen_seqs[seq] = ev

    sorted_events = tuple(seen_seqs[s] for s in sorted(seen_seqs.keys()))

    if require_contiguous and sorted_events:
        expected = sorted_events[0].sequence_number
        for ev in sorted_events:
            if ev.sequence_number != expected:
                raise PlanningJobValidationError()
            expected += 1

    return sorted_events


def replay_planning_events(
    events: Sequence[PlanningJobEvent],
    *,
    expected_job_id: UUID | str | None = None,
    expected_owner_id: UUID | str | None = None,
    after_sequence: int | None = None,
    from_sequence: int | None = None,
) -> tuple[PlanningJobEvent, ...]:
    """Validate and filter an event sequence for reconnect consumers."""
    if after_sequence is not None and from_sequence is not None:
        raise PlanningJobValidationError()

    if after_sequence is not None:
        _validate_exact_int(
            after_sequence, min_val=0, max_val=MAX_SEQUENCE_NUMBER
        )
    if from_sequence is not None:
        _validate_exact_int(
            from_sequence, min_val=1, max_val=MAX_SEQUENCE_NUMBER
        )

    deduped = deduplicate_events(events, require_contiguous=False)
    if not deduped:
        return ()

    norm_jid = (
        _validate_exact_uuid(expected_job_id)
        if expected_job_id is not None
        else None
    )
    norm_oid = (
        _validate_exact_uuid(expected_owner_id)
        if expected_owner_id is not None
        else None
    )

    result: list[PlanningJobEvent] = []
    for ev in deduped:
        if norm_jid is not None and ev.job_id != norm_jid:
            raise PlanningJobValidationError()
        if norm_oid is not None and ev.owner_id != norm_oid:
            raise PlanningJobValidationError()

        if after_sequence is not None and ev.sequence_number <= after_sequence:
            continue
        if from_sequence is not None and ev.sequence_number < from_sequence:
            continue
        result.append(ev)

    return tuple(result)


class PlanningJobEventReplayer:
    """Helper for reconnect consumers to buffer and replay ordered planning events."""

    __slots__ = ("_events", "_job_id", "_owner_id")

    def __init__(
        self,
        events: Sequence[PlanningJobEvent],
        *,
        expected_job_id: UUID | str | None = None,
        expected_owner_id: UUID | str | None = None,
    ) -> None:
        verified = replay_planning_events(
            events,
            expected_job_id=expected_job_id,
            expected_owner_id=expected_owner_id,
        )
        if verified:
            self._job_id = verified[0].job_id
            self._owner_id = verified[0].owner_id
        else:
            if expected_job_id is not None:
                self._job_id = _validate_exact_uuid(expected_job_id)
            else:
                raise PlanningJobValidationError()
            if expected_owner_id is not None:
                self._owner_id = _validate_exact_uuid(expected_owner_id)
            else:
                raise PlanningJobValidationError()
        self._events = verified

    @property
    def job_id(self) -> UUID:
        return self._job_id

    @property
    def owner_id(self) -> UUID:
        return self._owner_id

    @property
    def events(self) -> tuple[PlanningJobEvent, ...]:
        return self._events

    def replay_after(self, sequence_number: int) -> tuple[PlanningJobEvent, ...]:
        """Return all events strictly after the specified sequence number."""
        return replay_planning_events(
            self._events,
            expected_job_id=self._job_id,
            expected_owner_id=self._owner_id,
            after_sequence=sequence_number,
        )

    def replay_from(self, sequence_number: int) -> tuple[PlanningJobEvent, ...]:
        """Return all events starting from the specified sequence number."""
        return replay_planning_events(
            self._events,
            expected_job_id=self._job_id,
            expected_owner_id=self._owner_id,
            from_sequence=sequence_number,
        )


# =============================================================================
# Lifecycle and State Transition Functions
# =============================================================================


def create_planning_job(
    owner_id: UUID | str,
    topic: str,
    *,
    job_id: UUID | str | None = None,
    event_id: UUID | str | None = None,
    created_at_utc: str | None = None,
) -> tuple[PlanningJobState, PlanningJobEvent]:
    """Create a new planning job in QUEUED status at TARGET_RESOLUTION stage."""
    norm_oid = _validate_exact_uuid(owner_id)
    norm_jid = _validate_exact_uuid(job_id) if job_id is not None else uuid4()
    norm_eid = _validate_exact_uuid(event_id) if event_id is not None else uuid4()
    norm_ts = _validate_utc_timestamp(created_at_utc)

    clean_topic = _validate_bounded_str(
        topic,
        min_len=MIN_TOPIC_CHARS,
        max_len=MAX_TOPIC_CHARS,
        check_security=True,
        allow_newlines=False,
    )

    initial_progress = SafeProgressSnapshot()

    initial_payload = SafePlanningEventPayload(
        stage=PlanningStage.TARGET_RESOLUTION,
        status=PlanningJobStatus.QUEUED,
        progress=initial_progress,
        stop_reason=None,
    )

    initial_event = PlanningJobEvent(
        event_id=norm_eid,
        job_id=norm_jid,
        owner_id=norm_oid,
        sequence_number=1,
        stage=PlanningStage.TARGET_RESOLUTION,
        event_kind=PlanningJobEventKind.QUEUED,
        status=PlanningJobStatus.QUEUED,
        payload=initial_payload,
        created_at_utc=norm_ts,
    )

    state = PlanningJobState(
        job_id=norm_jid,
        owner_id=norm_oid,
        topic=clean_topic,
        status=PlanningJobStatus.QUEUED,
        current_stage=PlanningStage.TARGET_RESOLUTION,
        progress=initial_progress,
        events=(initial_event,),
        created_at_utc=norm_ts,
        updated_at_utc=norm_ts,
    )

    return state, initial_event


def start_planning_job(
    job: PlanningJobState,
    *,
    event_id: UUID | str | None = None,
    created_at_utc: str | None = None,
) -> tuple[PlanningJobState, PlanningJobEvent]:
    """Transition a QUEUED job to RUNNING at TARGET_RESOLUTION."""
    if type(job) is not PlanningJobState:
        raise PlanningJobValidationError()
    if job.status != PlanningJobStatus.QUEUED:
        raise PlanningJobStateError()

    norm_eid = _validate_exact_uuid(event_id) if event_id is not None else uuid4()
    norm_ts = _validate_utc_timestamp(created_at_utc)
    next_seq = len(job.events) + 1

    payload = SafePlanningEventPayload(
        stage=job.current_stage,
        status=PlanningJobStatus.RUNNING,
        progress=job.progress,
        stop_reason=None,
    )

    event = PlanningJobEvent(
        event_id=norm_eid,
        job_id=job.job_id,
        owner_id=job.owner_id,
        sequence_number=next_seq,
        stage=job.current_stage,
        event_kind=PlanningJobEventKind.STARTED,
        status=PlanningJobStatus.RUNNING,
        payload=payload,
        created_at_utc=norm_ts,
    )

    new_state = PlanningJobState(
        job_id=job.job_id,
        owner_id=job.owner_id,
        topic=job.topic,
        status=PlanningJobStatus.RUNNING,
        current_stage=job.current_stage,
        target_concept_id=job.target_concept_id,
        target_concept_key=job.target_concept_key,
        target_concept_title=job.target_concept_title,
        progress=job.progress,
        events=(*job.events, event),
        checkpoint_ids=job.checkpoint_ids,
        stop_reason=None,
        error_code=None,
        error_message=None,
        pending_probes=(),
        created_at_utc=job.created_at_utc,
        updated_at_utc=norm_ts,
    )

    return new_state, event


def advance_stage_progress(
    job: PlanningJobState,
    progress: SafeProgressSnapshot | Mapping[str, Any],
    *,
    event_id: UUID | str | None = None,
    created_at_utc: str | None = None,
) -> tuple[PlanningJobState, PlanningJobEvent]:
    """Emit explicit stage progress without transitioning stage."""
    if type(job) is not PlanningJobState:
        raise PlanningJobValidationError()
    if not job.is_running():
        raise PlanningJobStateError()

    norm_eid = _validate_exact_uuid(event_id) if event_id is not None else uuid4()
    norm_ts = _validate_utc_timestamp(created_at_utc)
    next_seq = len(job.events) + 1

    norm_prog: SafeProgressSnapshot
    if type(progress) is SafeProgressSnapshot:
        norm_prog = progress
    elif isinstance(progress, Mapping):
        norm_prog = SafeProgressSnapshot.from_dict(progress)
    else:
        raise PlanningJobValidationError()

    payload = SafePlanningEventPayload(
        stage=job.current_stage,
        status=PlanningJobStatus.RUNNING,
        progress=norm_prog,
        stop_reason=norm_prog.stop_reason,
    )

    event = PlanningJobEvent(
        event_id=norm_eid,
        job_id=job.job_id,
        owner_id=job.owner_id,
        sequence_number=next_seq,
        stage=job.current_stage,
        event_kind=PlanningJobEventKind.PROGRESS,
        status=PlanningJobStatus.RUNNING,
        payload=payload,
        created_at_utc=norm_ts,
    )

    new_state = PlanningJobState(
        job_id=job.job_id,
        owner_id=job.owner_id,
        topic=job.topic,
        status=PlanningJobStatus.RUNNING,
        current_stage=job.current_stage,
        target_concept_id=job.target_concept_id,
        target_concept_key=job.target_concept_key,
        target_concept_title=job.target_concept_title,
        progress=norm_prog,
        events=(*job.events, event),
        checkpoint_ids=job.checkpoint_ids,
        stop_reason=norm_prog.stop_reason,
        error_code=None,
        error_message=None,
        pending_probes=job.pending_probes,
        created_at_utc=job.created_at_utc,
        updated_at_utc=norm_ts,
    )

    return new_state, event


def transition_to_stage(
    job: PlanningJobState,
    target_stage: PlanningStage | str,
    *,
    progress: SafeProgressSnapshot | Mapping[str, Any] | None = None,
    target_concept_id: UUID | str | None = None,
    target_concept_key: str | None = None,
    target_concept_title: str | None = None,
    event_id: UUID | str | None = None,
    created_at_utc: str | None = None,
) -> tuple[PlanningJobState, PlanningJobEvent]:
    """Deterministically advance job to the next sequential pipeline stage."""
    if type(job) is not PlanningJobState:
        raise PlanningJobValidationError()
    if not job.is_running():
        raise PlanningJobStateError()

    if target_stage not in PlanningStage:
        raise PlanningJobValidationError()
    norm_target = PlanningStage(target_stage)

    if not job.can_transition_to_stage(norm_target):
        raise PlanningJobStateError()

    norm_eid = _validate_exact_uuid(event_id) if event_id is not None else uuid4()
    norm_ts = _validate_utc_timestamp(created_at_utc)
    next_seq = len(job.events) + 1

    norm_prog = (
        SafeProgressSnapshot.from_dict(progress)
        if isinstance(progress, Mapping)
        else progress
        if type(progress) is SafeProgressSnapshot
        else job.progress
    )

    norm_cid = (
        _validate_exact_uuid(target_concept_id)
        if target_concept_id is not None
        else job.target_concept_id
    )
    norm_ckey = (
        normalize_concept_key(target_concept_key)
        if target_concept_key is not None
        else job.target_concept_key
    )
    norm_ctitle = (
        _validate_bounded_str(
            target_concept_title,
            min_len=MIN_TITLE_CHARS,
            max_len=MAX_TITLE_CHARS,
            check_security=True,
            allow_newlines=False,
        )
        if target_concept_title is not None
        else job.target_concept_title
    )

    payload = SafePlanningEventPayload(
        stage=norm_target,
        status=PlanningJobStatus.RUNNING,
        progress=norm_prog,
        stop_reason=None,
    )

    event = PlanningJobEvent(
        event_id=norm_eid,
        job_id=job.job_id,
        owner_id=job.owner_id,
        sequence_number=next_seq,
        stage=norm_target,
        event_kind=PlanningJobEventKind.STAGE_STARTED,
        status=PlanningJobStatus.RUNNING,
        payload=payload,
        created_at_utc=norm_ts,
    )

    new_state = PlanningJobState(
        job_id=job.job_id,
        owner_id=job.owner_id,
        topic=job.topic,
        status=PlanningJobStatus.RUNNING,
        current_stage=norm_target,
        target_concept_id=norm_cid,
        target_concept_key=norm_ckey,
        target_concept_title=norm_ctitle,
        progress=norm_prog,
        events=(*job.events, event),
        checkpoint_ids=job.checkpoint_ids,
        stop_reason=None,
        error_code=None,
        error_message=None,
        pending_probes=(),
        created_at_utc=job.created_at_utc,
        updated_at_utc=norm_ts,
    )

    return new_state, event


def pause_for_diagnostic_probes(
    job: PlanningJobState,
    probes: Sequence[SafeProbeDescriptor | Mapping[str, Any]],
    *,
    event_id: UUID | str | None = None,
    created_at_utc: str | None = None,
) -> tuple[PlanningJobState, PlanningJobEvent]:
    """Pause job in KNOWLEDGE_BOUNDARY stage waiting for learner diagnostic probe input."""
    if type(job) is not PlanningJobState:
        raise PlanningJobValidationError()
    if not job.is_running():
        raise PlanningJobStateError()
    if not isinstance(probes, Sequence) or isinstance(probes, (str, bytes)):
        raise PlanningJobValidationError()
    if not probes:
        raise PlanningJobValidationError()

    norm_eid = _validate_exact_uuid(event_id) if event_id is not None else uuid4()
    norm_ts = _validate_utc_timestamp(created_at_utc)
    next_seq = len(job.events) + 1

    clean_probes: list[SafeProbeDescriptor] = []
    for p in probes:
        if type(p) is SafeProbeDescriptor:
            clean_probes.append(p)
        elif isinstance(p, Mapping):
            clean_probes.append(SafeProbeDescriptor.from_dict(p))
        else:
            raise PlanningJobValidationError()

    probe_tuple = tuple(clean_probes)

    updated_prog = SafeProgressSnapshot(
        iterations=job.progress.iterations,
        discovered_nodes_count=job.progress.discovered_nodes_count,
        prerequisite_edges_count=job.progress.prerequisite_edges_count,
        frontier_nodes_count=job.progress.frontier_nodes_count,
        known_nodes_count=job.progress.known_nodes_count,
        unknown_nodes_count=job.progress.unknown_nodes_count,
        uncertain_nodes_count=job.progress.uncertain_nodes_count,
        pending_probes_count=len(probe_tuple),
        completed_probes_count=job.progress.completed_probes_count,
        pruned_nodes_count=job.progress.pruned_nodes_count,
        merged_nodes_count=job.progress.merged_nodes_count,
        final_nodes_count=job.progress.final_nodes_count,
        final_edges_count=job.progress.final_edges_count,
        stage_progress_percent=job.progress.stage_progress_percent,
        overall_progress_percent=job.progress.overall_progress_percent,
        stop_reason=PlanningStopReason.DIAGNOSTIC_PROBE_REQUIRED,
    )

    payload = SafePlanningEventPayload(
        stage=job.current_stage,
        status=PlanningJobStatus.PAUSED,
        progress=updated_prog,
        stop_reason=PlanningStopReason.DIAGNOSTIC_PROBE_REQUIRED,
        pending_probes=probe_tuple,
    )

    event = PlanningJobEvent(
        event_id=norm_eid,
        job_id=job.job_id,
        owner_id=job.owner_id,
        sequence_number=next_seq,
        stage=job.current_stage,
        event_kind=PlanningJobEventKind.PAUSED,
        status=PlanningJobStatus.PAUSED,
        payload=payload,
        created_at_utc=norm_ts,
    )

    new_state = PlanningJobState(
        job_id=job.job_id,
        owner_id=job.owner_id,
        topic=job.topic,
        status=PlanningJobStatus.PAUSED,
        current_stage=job.current_stage,
        target_concept_id=job.target_concept_id,
        target_concept_key=job.target_concept_key,
        target_concept_title=job.target_concept_title,
        progress=updated_prog,
        events=(*job.events, event),
        checkpoint_ids=job.checkpoint_ids,
        stop_reason=PlanningStopReason.DIAGNOSTIC_PROBE_REQUIRED,
        error_code=None,
        error_message=None,
        pending_probes=probe_tuple,
        created_at_utc=job.created_at_utc,
        updated_at_utc=norm_ts,
    )

    return new_state, event


def pause_planning_job(
    job: PlanningJobState,
    *,
    reason: PlanningStopReason = PlanningStopReason.DIAGNOSTIC_PROBE_REQUIRED,
    event_id: UUID | str | None = None,
    created_at_utc: str | None = None,
) -> tuple[PlanningJobState, PlanningJobEvent]:
    """General pause transition for running planning job."""
    if type(job) is not PlanningJobState:
        raise PlanningJobValidationError()
    if not job.is_running():
        raise PlanningJobStateError()

    norm_eid = _validate_exact_uuid(event_id) if event_id is not None else uuid4()
    norm_ts = _validate_utc_timestamp(created_at_utc)
    next_seq = len(job.events) + 1

    payload = SafePlanningEventPayload(
        stage=job.current_stage,
        status=PlanningJobStatus.PAUSED,
        progress=job.progress,
        stop_reason=reason,
    )

    event = PlanningJobEvent(
        event_id=norm_eid,
        job_id=job.job_id,
        owner_id=job.owner_id,
        sequence_number=next_seq,
        stage=job.current_stage,
        event_kind=PlanningJobEventKind.PAUSED,
        status=PlanningJobStatus.PAUSED,
        payload=payload,
        created_at_utc=norm_ts,
    )

    new_state = PlanningJobState(
        job_id=job.job_id,
        owner_id=job.owner_id,
        topic=job.topic,
        status=PlanningJobStatus.PAUSED,
        current_stage=job.current_stage,
        target_concept_id=job.target_concept_id,
        target_concept_key=job.target_concept_key,
        target_concept_title=job.target_concept_title,
        progress=job.progress,
        events=(*job.events, event),
        checkpoint_ids=job.checkpoint_ids,
        stop_reason=reason,
        error_code=None,
        error_message=None,
        pending_probes=job.pending_probes,
        created_at_utc=job.created_at_utc,
        updated_at_utc=norm_ts,
    )

    return new_state, event


def resume_planning_job(
    job: PlanningJobState,
    *,
    expected_owner_id: UUID | str | None = None,
    progress: SafeProgressSnapshot | Mapping[str, Any] | None = None,
    event_id: UUID | str | None = None,
    created_at_utc: str | None = None,
) -> tuple[PlanningJobState, PlanningJobEvent]:
    """Resume a PAUSED planning job back to RUNNING status."""
    if type(job) is not PlanningJobState:
        raise PlanningJobValidationError()

    if expected_owner_id is not None:
        if job.owner_id != _validate_exact_uuid(expected_owner_id):
            raise PlanningJobValidationError()

    if not job.is_paused():
        raise PlanningJobStateError()

    norm_eid = _validate_exact_uuid(event_id) if event_id is not None else uuid4()
    norm_ts = _validate_utc_timestamp(created_at_utc)
    next_seq = len(job.events) + 1

    norm_prog = (
        SafeProgressSnapshot.from_dict(progress)
        if isinstance(progress, Mapping)
        else progress
        if type(progress) is SafeProgressSnapshot
        else job.progress
    )

    payload = SafePlanningEventPayload(
        stage=job.current_stage,
        status=PlanningJobStatus.RUNNING,
        progress=norm_prog,
        stop_reason=None,
    )

    event = PlanningJobEvent(
        event_id=norm_eid,
        job_id=job.job_id,
        owner_id=job.owner_id,
        sequence_number=next_seq,
        stage=job.current_stage,
        event_kind=PlanningJobEventKind.RESUMED,
        status=PlanningJobStatus.RUNNING,
        payload=payload,
        created_at_utc=norm_ts,
    )

    new_state = PlanningJobState(
        job_id=job.job_id,
        owner_id=job.owner_id,
        topic=job.topic,
        status=PlanningJobStatus.RUNNING,
        current_stage=job.current_stage,
        target_concept_id=job.target_concept_id,
        target_concept_key=job.target_concept_key,
        target_concept_title=job.target_concept_title,
        progress=norm_prog,
        events=(*job.events, event),
        checkpoint_ids=job.checkpoint_ids,
        stop_reason=None,
        error_code=None,
        error_message=None,
        pending_probes=(),
        created_at_utc=job.created_at_utc,
        updated_at_utc=norm_ts,
    )

    return new_state, event


def complete_planning_job(
    job: PlanningJobState,
    *,
    final_progress: SafeProgressSnapshot | Mapping[str, Any] | None = None,
    event_id: UUID | str | None = None,
    created_at_utc: str | None = None,
) -> tuple[PlanningJobState, PlanningJobEvent]:
    """Complete a planning job from FINALIZATION stage to COMPLETED status."""
    if type(job) is not PlanningJobState:
        raise PlanningJobValidationError()
    if not job.is_running():
        raise PlanningJobStateError()
    if job.current_stage != PlanningStage.FINALIZATION:
        raise PlanningJobStateError()

    norm_eid = _validate_exact_uuid(event_id) if event_id is not None else uuid4()
    norm_ts = _validate_utc_timestamp(created_at_utc)
    next_seq = len(job.events) + 1

    norm_prog = (
        SafeProgressSnapshot.from_dict(final_progress)
        if isinstance(final_progress, Mapping)
        else final_progress
        if type(final_progress) is SafeProgressSnapshot
        else job.progress
    )

    completed_prog = SafeProgressSnapshot(
        iterations=norm_prog.iterations,
        discovered_nodes_count=norm_prog.discovered_nodes_count,
        prerequisite_edges_count=norm_prog.prerequisite_edges_count,
        frontier_nodes_count=norm_prog.frontier_nodes_count,
        known_nodes_count=norm_prog.known_nodes_count,
        unknown_nodes_count=norm_prog.unknown_nodes_count,
        uncertain_nodes_count=norm_prog.uncertain_nodes_count,
        pending_probes_count=0,
        completed_probes_count=norm_prog.completed_probes_count,
        pruned_nodes_count=norm_prog.pruned_nodes_count,
        merged_nodes_count=norm_prog.merged_nodes_count,
        final_nodes_count=norm_prog.final_nodes_count,
        final_edges_count=norm_prog.final_edges_count,
        stage_progress_percent=100,
        overall_progress_percent=100,
        stop_reason=PlanningStopReason.COMPLETED,
    )

    payload = SafePlanningEventPayload(
        stage=PlanningStage.FINALIZATION,
        status=PlanningJobStatus.COMPLETED,
        progress=completed_prog,
        stop_reason=PlanningStopReason.COMPLETED,
    )

    event = PlanningJobEvent(
        event_id=norm_eid,
        job_id=job.job_id,
        owner_id=job.owner_id,
        sequence_number=next_seq,
        stage=PlanningStage.FINALIZATION,
        event_kind=PlanningJobEventKind.COMPLETED,
        status=PlanningJobStatus.COMPLETED,
        payload=payload,
        created_at_utc=norm_ts,
    )

    new_state = PlanningJobState(
        job_id=job.job_id,
        owner_id=job.owner_id,
        topic=job.topic,
        status=PlanningJobStatus.COMPLETED,
        current_stage=PlanningStage.FINALIZATION,
        target_concept_id=job.target_concept_id,
        target_concept_key=job.target_concept_key,
        target_concept_title=job.target_concept_title,
        progress=completed_prog,
        events=(*job.events, event),
        checkpoint_ids=job.checkpoint_ids,
        stop_reason=PlanningStopReason.COMPLETED,
        error_code=None,
        error_message=None,
        pending_probes=(),
        created_at_utc=job.created_at_utc,
        updated_at_utc=norm_ts,
    )

    return new_state, event


def fail_planning_job(
    job: PlanningJobState,
    error_code: PlanningJobErrorCode | str,
    *,
    error_message: str | None = None,
    stop_reason: PlanningStopReason | str | None = None,
    event_id: UUID | str | None = None,
    created_at_utc: str | None = None,
) -> tuple[PlanningJobState, PlanningJobEvent]:
    """Fail a planning job due to provider unavailability, failure, budget, or error."""
    if type(job) is not PlanningJobState:
        raise PlanningJobValidationError()
    if job.is_terminal():
        raise PlanningJobStateError()

    if error_code not in PlanningJobErrorCode:
        raise PlanningJobValidationError()
    norm_code = PlanningJobErrorCode(error_code)

    sanitized_msg: str
    if error_message is not None:
        if error_message not in ALLOWED_ERROR_MESSAGES:
            raise PlanningJobValidationError()
        sanitized_msg = error_message
    else:
        if norm_code == PlanningJobErrorCode.PROVIDER_UNAVAILABLE:
            sanitized_msg = ERROR_PLANNING_JOB_PROVIDER_UNAVAILABLE
        elif norm_code == PlanningJobErrorCode.PROVIDER_FAILURE:
            sanitized_msg = ERROR_PLANNING_JOB_PROVIDER_FAILED
        elif norm_code == PlanningJobErrorCode.TIMEOUT:
            sanitized_msg = "Planning job timeout"
        elif norm_code == PlanningJobErrorCode.BUDGET_EXCEEDED:
            sanitized_msg = "Planning job resource budget exceeded"
        else:
            sanitized_msg = ERROR_INVALID_PLANNING_JOB

    norm_stop: PlanningStopReason
    if stop_reason is not None:
        if stop_reason not in PlanningStopReason:
            raise PlanningJobValidationError()
        norm_stop = PlanningStopReason(stop_reason)
    else:
        if norm_code == PlanningJobErrorCode.PROVIDER_UNAVAILABLE:
            norm_stop = PlanningStopReason.PROVIDER_UNAVAILABLE
        elif norm_code == PlanningJobErrorCode.PROVIDER_FAILURE:
            norm_stop = PlanningStopReason.PROVIDER_FAILURE
        elif norm_code == PlanningJobErrorCode.TIMEOUT:
            norm_stop = PlanningStopReason.TIMEOUT
        else:
            norm_stop = PlanningStopReason.COMPLETED

    norm_eid = _validate_exact_uuid(event_id) if event_id is not None else uuid4()
    norm_ts = _validate_utc_timestamp(created_at_utc)
    next_seq = len(job.events) + 1

    payload = SafePlanningEventPayload(
        stage=job.current_stage,
        status=PlanningJobStatus.FAILED,
        progress=job.progress,
        stop_reason=norm_stop,
        error_code=norm_code,
        error_message=sanitized_msg,
    )

    event = PlanningJobEvent(
        event_id=norm_eid,
        job_id=job.job_id,
        owner_id=job.owner_id,
        sequence_number=next_seq,
        stage=job.current_stage,
        event_kind=PlanningJobEventKind.FAILED,
        status=PlanningJobStatus.FAILED,
        payload=payload,
        created_at_utc=norm_ts,
    )

    new_state = PlanningJobState(
        job_id=job.job_id,
        owner_id=job.owner_id,
        topic=job.topic,
        status=PlanningJobStatus.FAILED,
        current_stage=job.current_stage,
        target_concept_id=job.target_concept_id,
        target_concept_key=job.target_concept_key,
        target_concept_title=job.target_concept_title,
        progress=job.progress,
        events=(*job.events, event),
        checkpoint_ids=job.checkpoint_ids,
        stop_reason=norm_stop,
        error_code=norm_code,
        error_message=sanitized_msg,
        pending_probes=(),
        created_at_utc=job.created_at_utc,
        updated_at_utc=norm_ts,
    )

    return new_state, event


def cancel_planning_job(
    job: PlanningJobState,
    *,
    reason: PlanningStopReason | str = PlanningStopReason.USER_CANCELLED,
    event_id: UUID | str | None = None,
    created_at_utc: str | None = None,
) -> tuple[PlanningJobState, PlanningJobEvent]:
    """Cancel a planning job. Idempotent if already cancelled; raises if completed/failed."""
    if type(job) is not PlanningJobState:
        raise PlanningJobValidationError()

    if job.status == PlanningJobStatus.CANCELLED:
        if not job.events:
            raise PlanningJobValidationError()
        return job, job.events[-1]

    if job.status in (PlanningJobStatus.COMPLETED, PlanningJobStatus.FAILED):
        raise PlanningJobStateError()

    if reason not in PlanningStopReason:
        raise PlanningJobValidationError()
    norm_reason = PlanningStopReason(reason)

    norm_eid = _validate_exact_uuid(event_id) if event_id is not None else uuid4()
    norm_ts = _validate_utc_timestamp(created_at_utc)
    next_seq = len(job.events) + 1

    payload = SafePlanningEventPayload(
        stage=job.current_stage,
        status=PlanningJobStatus.CANCELLED,
        progress=job.progress,
        stop_reason=norm_reason,
        error_code=PlanningJobErrorCode.CANCELLED,
        error_message=ERROR_PLANNING_JOB_CANCELLED,
    )

    event = PlanningJobEvent(
        event_id=norm_eid,
        job_id=job.job_id,
        owner_id=job.owner_id,
        sequence_number=next_seq,
        stage=job.current_stage,
        event_kind=PlanningJobEventKind.CANCELLED,
        status=PlanningJobStatus.CANCELLED,
        payload=payload,
        created_at_utc=norm_ts,
    )

    new_state = PlanningJobState(
        job_id=job.job_id,
        owner_id=job.owner_id,
        topic=job.topic,
        status=PlanningJobStatus.CANCELLED,
        current_stage=job.current_stage,
        target_concept_id=job.target_concept_id,
        target_concept_key=job.target_concept_key,
        target_concept_title=job.target_concept_title,
        progress=job.progress,
        events=(*job.events, event),
        checkpoint_ids=job.checkpoint_ids,
        stop_reason=norm_reason,
        error_code=PlanningJobErrorCode.CANCELLED,
        error_message=ERROR_PLANNING_JOB_CANCELLED,
        pending_probes=(),
        created_at_utc=job.created_at_utc,
        updated_at_utc=norm_ts,
    )

    return new_state, event


def create_checkpoint(
    job: PlanningJobState,
    *,
    checkpoint_id: UUID | str | None = None,
    created_at_utc: str | None = None,
) -> PlanningJobCheckpoint:
    """Create a versioned immutable checkpoint snapshot of planning job state."""
    if type(job) is not PlanningJobState:
        raise PlanningJobValidationError()

    norm_cid = (
        _validate_exact_uuid(checkpoint_id)
        if checkpoint_id is not None
        else uuid4()
    )
    norm_ts = _validate_utc_timestamp(created_at_utc)

    new_cp_ids = (
        (*job.checkpoint_ids, norm_cid)
        if norm_cid not in job.checkpoint_ids
        else job.checkpoint_ids
    )

    return PlanningJobCheckpoint(
        checkpoint_id=norm_cid,
        job_id=job.job_id,
        owner_id=job.owner_id,
        topic=job.topic,
        status=job.status,
        current_stage=job.current_stage,
        target_concept_id=job.target_concept_id,
        target_concept_key=job.target_concept_key,
        target_concept_title=job.target_concept_title,
        progress=job.progress,
        events=job.events,
        checkpoint_ids=new_cp_ids,
        stop_reason=job.stop_reason,
        error_code=job.error_code,
        error_message=job.error_message,
        pending_probes=job.pending_probes,
        created_at_utc=norm_ts,
        schema_version=job.schema_version,
    )


def resume_from_checkpoint(
    checkpoint: PlanningJobCheckpoint,
    *,
    expected_owner_id: UUID | str | None = None,
    resume_active: bool = True,
    event_id: UUID | str | None = None,
    created_at_utc: str | None = None,
) -> tuple[PlanningJobState, PlanningJobEvent]:
    """Resume a planning job from a checkpoint after server restart or pausing."""
    if type(checkpoint) is not PlanningJobCheckpoint:
        raise PlanningJobValidationError()

    if checkpoint.schema_version != SCHEMA_VERSION:
        raise PlanningJobValidationError()

    if expected_owner_id is not None:
        if checkpoint.owner_id != _validate_exact_uuid(expected_owner_id):
            raise PlanningJobValidationError()

    norm_eid = _validate_exact_uuid(event_id) if event_id is not None else uuid4()
    norm_ts = _validate_utc_timestamp(created_at_utc)

    if checkpoint.status in TERMINAL_STATUSES:
        state = PlanningJobState(
            job_id=checkpoint.job_id,
            owner_id=checkpoint.owner_id,
            topic=checkpoint.topic,
            status=checkpoint.status,
            current_stage=checkpoint.current_stage,
            target_concept_id=checkpoint.target_concept_id,
            target_concept_key=checkpoint.target_concept_key,
            target_concept_title=checkpoint.target_concept_title,
            progress=checkpoint.progress,
            events=checkpoint.events,
            checkpoint_ids=checkpoint.checkpoint_ids,
            stop_reason=checkpoint.stop_reason,
            error_code=checkpoint.error_code,
            error_message=checkpoint.error_message,
            pending_probes=checkpoint.pending_probes,
            created_at_utc=checkpoint.created_at_utc,
            updated_at_utc=norm_ts,
        )
        if not checkpoint.events:
            raise PlanningJobValidationError()
        return state, checkpoint.events[-1]

    if resume_active and checkpoint.status == PlanningJobStatus.PAUSED:
        next_seq = len(checkpoint.events) + 1
        payload = SafePlanningEventPayload(
            stage=checkpoint.current_stage,
            status=PlanningJobStatus.RUNNING,
            progress=checkpoint.progress,
            stop_reason=None,
        )
        resumed_event = PlanningJobEvent(
            event_id=norm_eid,
            job_id=checkpoint.job_id,
            owner_id=checkpoint.owner_id,
            sequence_number=next_seq,
            stage=checkpoint.current_stage,
            event_kind=PlanningJobEventKind.RESUMED,
            status=PlanningJobStatus.RUNNING,
            payload=payload,
            created_at_utc=norm_ts,
        )
        state = PlanningJobState(
            job_id=checkpoint.job_id,
            owner_id=checkpoint.owner_id,
            topic=checkpoint.topic,
            status=PlanningJobStatus.RUNNING,
            current_stage=checkpoint.current_stage,
            target_concept_id=checkpoint.target_concept_id,
            target_concept_key=checkpoint.target_concept_key,
            target_concept_title=checkpoint.target_concept_title,
            progress=checkpoint.progress,
            events=(*checkpoint.events, resumed_event),
            checkpoint_ids=checkpoint.checkpoint_ids,
            stop_reason=None,
            error_code=None,
            error_message=None,
            pending_probes=(),
            created_at_utc=checkpoint.created_at_utc,
            updated_at_utc=norm_ts,
        )
        return state, resumed_event

    state = PlanningJobState(
        job_id=checkpoint.job_id,
        owner_id=checkpoint.owner_id,
        topic=checkpoint.topic,
        status=checkpoint.status,
        current_stage=checkpoint.current_stage,
        target_concept_id=checkpoint.target_concept_id,
        target_concept_key=checkpoint.target_concept_key,
        target_concept_title=checkpoint.target_concept_title,
        progress=checkpoint.progress,
        events=checkpoint.events,
        checkpoint_ids=checkpoint.checkpoint_ids,
        stop_reason=checkpoint.stop_reason,
        error_code=checkpoint.error_code,
        error_message=checkpoint.error_message,
        pending_probes=checkpoint.pending_probes,
        created_at_utc=checkpoint.created_at_utc,
        updated_at_utc=norm_ts,
    )
    if not checkpoint.events:
        raise PlanningJobValidationError()
    return state, checkpoint.events[-1]


# =============================================================================
# Deterministic Serialization and Deserialization
# =============================================================================


def serialize_planning_state(state: PlanningJobState) -> str:
    """Serialize planning job state to canonical JSON string."""
    if type(state) is not PlanningJobState:
        raise PlanningJobValidationError()
    return state.to_json()


def deserialize_planning_state(
    json_str: str,
    *,
    expected_owner_id: UUID | str | None = None,
) -> PlanningJobState:
    """Deserialize planning job state from JSON string, verifying owner."""
    return PlanningJobState.from_json(
        json_str, expected_owner_id=expected_owner_id
    )


def serialize_planning_event(event: PlanningJobEvent) -> str:
    """Serialize planning job event to canonical JSON string."""
    if type(event) is not PlanningJobEvent:
        raise PlanningJobValidationError()
    return event.to_json()


def deserialize_planning_event(
    json_str: str,
    *,
    expected_owner_id: UUID | str | None = None,
    expected_job_id: UUID | str | None = None,
) -> PlanningJobEvent:
    """Deserialize planning job event from JSON string, verifying owner and job."""
    return PlanningJobEvent.from_json(
        json_str,
        expected_owner_id=expected_owner_id,
        expected_job_id=expected_job_id,
    )


def serialize_checkpoint(checkpoint: PlanningJobCheckpoint) -> str:
    """Serialize planning job checkpoint to canonical JSON string."""
    if type(checkpoint) is not PlanningJobCheckpoint:
        raise PlanningJobValidationError()
    return checkpoint.to_json()


def deserialize_checkpoint(
    json_str: str,
    *,
    expected_owner_id: UUID | str | None = None,
) -> PlanningJobCheckpoint:
    """Deserialize planning job checkpoint from JSON string, verifying owner."""
    return PlanningJobCheckpoint.from_json(
        json_str, expected_owner_id=expected_owner_id
    )


# Python 3.12's generated frozen-slots __setattr__ raises TypeError rather
# than FrozenInstanceError for unknown attributes. Keep the DTO contract
# stable across supported Python versions with an explicit frozen guard.
def _planning_dto_setattr(self: object, name: str, value: object) -> None:
    raise FrozenInstanceError(f"cannot assign to field '{name}'")


for _planning_dto_type in (
    SafeProgressSnapshot,
    SafeProbeDescriptor,
    SafePlanningEventPayload,
    PlanningJobEvent,
    PlanningJobState,
    PlanningJobCheckpoint,
):
    _planning_dto_type.__setattr__ = _planning_dto_setattr  # type: ignore[method-assign]
