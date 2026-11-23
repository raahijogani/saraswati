"""Pure bounded versioned lesson-replanning and detour contract.

Architectural and safety boundaries:
1. Pure contract boundary:
   Defines frozen, slotted immutable state DTOs, closed triggers/statuses, and deterministic
   pure transition functions. Does not perform HTTP routing, database queries, LLM/AI provider
   calls, plan persistence, filesystem operations, or background task scheduling.
2. Server-bound owner identity:
   Owner identity (owner_id: UUID) is strictly validated against canonical lowercase 36-char
   UUID representations. Bool, int, float, and UUID subclasses are rejected. All concept nodes,
   detours, progress checkpoints, evidence records, and artifact references must match the
   request owner scope; cross-owner replanning or detour injection is strictly prohibited.
3. Untrusted passive text and security scanning:
   Concept titles, descriptions, detour reasons, observations, quotes, citation locators, and
   provenance are treated strictly as untrusted passive data strings. Executable code, shell
   commands, directory traversals, script tags, prompt-injection attacks, and executable URL
   schemes are rejected with LessonReplanningSecurityError.
4. Two explicit triggers:
   Supports exactly two explicit triggers:
   - user-requested change (ReplanningTrigger.USER_REQUEST)
   - detected knowledge gap (ReplanningTrigger.KNOWLEDGE_GAP)
5. Preservation of progress, evidence, and return path:
   Completed concept nodes, sound evidence records, and artifact references are strictly
   preserved across replanning and detour operations ("no data loss"). A deterministic return
   path to the original target concept is preserved throughout detour execution and user changes.
6. Bounded prerequisite detours & source provenance grounding:
   Prerequisite detours have bounded length and must be grounded in approved source provenance
   records. Detours maintain trigger and return checkpoints, and support deterministic
   completion or cancellation.
7. No unsourced mastery:
   Mastery requires explicit, verified sound evidence (is_sound=True). No concept node may be
   marked completed without sound evidence records matching the owner scope.
8. Version monotonicity & provenance history:
   Plan version strictly monotonically increments on every plan change, detour insertion,
   detour completion, cancellation, and resume. Every change appends an immutable, versioned
   provenance record capturing trigger, reason, and source provenance.
9. Deterministic serialization & canary protection:
   Provides canonical JSON serialization (schema_version=1) with strict unknown-field rejection.
   All DTO repr/str return constant redacted strings, and all exceptions suppress causes and
   context with constant sanitized error messages, never leaking caller parameters, untrusted text,
   or canary strings into diagnostics or logs.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import FrozenInstanceError, dataclass, replace
from datetime import datetime, timezone
from enum import StrEnum
import json
import re
from typing import Any, Final
from uuid import UUID, uuid4

__all__ = [
    # Constants and Limits
    "DEFAULT_MAX_DETOUR_NODES",
    "DEFAULT_MAX_NODES",
    "DEFAULT_MAX_PATH_NODES",
    "LEARNER_DIMENSIONS",
    "LESSON_REPLANNING_ERROR_MESSAGE",
    "LESSON_REPLANNING_SECURITY_ERROR_MESSAGE",
    "LESSON_REPLANNING_VALIDATION_ERROR_MESSAGE",
    "MAX_ARTIFACT_REFERENCES",
    "MAX_ARTIFACT_TYPE_CHARS",
    "MAX_CONCEPT_KEY_CHARS",
    "MAX_DESCRIPTION_CHARS",
    "MAX_DETOUR_NODES",
    "MAX_EVIDENCE_RECORDS",
    "MAX_EXACT_QUOTE_CHARS",
    "MAX_LOCATOR_CHARS",
    "MAX_OBSERVATION_CHARS",
    "MAX_PATH_NODES",
    "MAX_PLAN_VERSION",
    "MAX_PROVENANCE_RECORDS",
    "MAX_QUOTE_CHARS",
    "MAX_REASON_CHARS",
    "MAX_SOURCE_ID_CHARS",
    "MAX_SOURCE_PROVENANCE_PER_CHANGE",
    "MAX_STORAGE_KEY_CHARS",
    "MAX_TITLE_CHARS",
    "MAX_TOTAL_NODES",
    "MIN_DETOUR_NODES",
    "MIN_EXACT_QUOTE_CHARS",
    "MIN_LOCATOR_CHARS",
    "MIN_OBSERVATION_CHARS",
    "MIN_PATH_NODES",
    "MIN_QUOTE_CHARS",
    "MIN_REASON_CHARS",
    "MIN_SOURCE_ID_CHARS",
    "MIN_TITLE_CHARS",
    "SCHEMA_VERSION",
    # Enums
    "DetourStatus",
    "LearnerDimension",
    "ReplanningStatus",
    "ReplanningTrigger",
    "SourceKind",
    # Exceptions
    "LessonReplanningError",
    "LessonReplanningSecurityError",
    "LessonReplanningValidationError",
    # DTOs
    "ArtifactReference",
    "CompletedNodeEvidence",
    "DetourState",
    "LessonPlanReplanningState",
    "LessonReplanningState",
    "ProgressCheckpoint",
    "ReplanningConceptNode",
    "ReplanningProvenanceRecord",
    "SourceProvenance",
    # Pure Functions
    "cancel_detour",
    "cancel_plan",
    "complete_detour",
    "complete_detour_node",
    "create_progress_checkpoint",
    "create_replanning_state",
    "deserialize_replanning_state",
    "insert_prerequisite_detour",
    "normalize_concept_key",
    "record_node_completion",
    "request_user_plan_change",
    "resume_plan",
    "serialize_replanning_state",
    "validate_replanning_state",
]

# =============================================================================
# Limits and Constants
# =============================================================================

SCHEMA_VERSION: Final[int] = 1

MIN_TITLE_CHARS: Final[int] = 1
MAX_TITLE_CHARS: Final[int] = 256
MAX_CONCEPT_KEY_CHARS: Final[int] = 256

MIN_DESCRIPTION_CHARS: Final[int] = 0
MAX_DESCRIPTION_CHARS: Final[int] = 2048

MIN_REASON_CHARS: Final[int] = 1
MAX_REASON_CHARS: Final[int] = 2048

MIN_OBSERVATION_CHARS: Final[int] = 1
MAX_OBSERVATION_CHARS: Final[int] = 2048

MIN_QUOTE_CHARS: Final[int] = 1
MAX_QUOTE_CHARS: Final[int] = 4096
MIN_EXACT_QUOTE_CHARS: Final[int] = 1
MAX_EXACT_QUOTE_CHARS: Final[int] = 4096

MIN_SOURCE_ID_CHARS: Final[int] = 1
MAX_SOURCE_ID_CHARS: Final[int] = 512

MIN_LOCATOR_CHARS: Final[int] = 1
MAX_LOCATOR_CHARS: Final[int] = 1024

MAX_STORAGE_KEY_CHARS: Final[int] = 1024
MAX_ARTIFACT_TYPE_CHARS: Final[int] = 64

MIN_PATH_NODES: Final[int] = 1
DEFAULT_MAX_PATH_NODES: Final[int] = 100
MAX_PATH_NODES: Final[int] = 200

MIN_DETOUR_NODES: Final[int] = 1
DEFAULT_MAX_DETOUR_NODES: Final[int] = 10
MAX_DETOUR_NODES: Final[int] = 30

DEFAULT_MAX_NODES: Final[int] = 100
MAX_TOTAL_NODES: Final[int] = 300

MAX_EVIDENCE_RECORDS: Final[int] = 500
MAX_ARTIFACT_REFERENCES: Final[int] = 100
MAX_PROVENANCE_RECORDS: Final[int] = 200
MAX_SOURCE_PROVENANCE_PER_CHANGE: Final[int] = 32
MAX_PLAN_VERSION: Final[int] = 10000

LEARNER_DIMENSIONS: Final[tuple[str, ...]] = (
    "recognition",
    "conceptual_intuition",
    "formal_derivation",
    "problem_solving",
    "retention",
)

LESSON_REPLANNING_ERROR_MESSAGE: Final[str] = "Lesson replanning error"
LESSON_REPLANNING_VALIDATION_ERROR_MESSAGE: Final[str] = (
    "Invalid lesson replanning request"
)
LESSON_REPLANNING_SECURITY_ERROR_MESSAGE: Final[str] = (
    "Lesson replanning security policy violation"
)

_CANONICAL_UUID_RE: Final[re.Pattern[str]] = re.compile(
    r"\A[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}\Z"
)

# =============================================================================
# Security Scanning Patterns
# =============================================================================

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

_RE_TRAVERSAL: Final[re.Pattern[str]] = re.compile(r"(\.\./|\.\.\\|/\.\.)")
_RE_SENSITIVE_PATHS: Final[re.Pattern[str]] = re.compile(
    r"(?i)(/etc/|/var/|/tmp/|/bin/|/usr/|/root/|/home/|~/[.]|/[.]ssh|/[.]env)"
)

_RE_SHELL_COMMANDS: Final[re.Pattern[str]] = re.compile(
    r"(?i)\b(rm\s+-[a-z]*r[a-z]*f|rmdir|sudo\s+|chmod\s+|chown\s+|kill\s+|bash\s+-c|sh\s+-c|powershell|cmd\.exe)\b"
)
_RE_SHELL_CHAINING: Final[re.Pattern[str]] = re.compile(
    r"(;|&&|\|\||\|)\s*(rm|sh|bash|cat|ls|curl|wget|python|ruby|perl|chmod)\b"
)
_RE_COMMAND_SUBST: Final[re.Pattern[str]] = re.compile(r"(\$\([^\)]+\)|`[^`]+`)")
_RE_SCRIPT_TAG: Final[re.Pattern[str]] = re.compile(r"(?i)<\s*script\b")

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

_RE_EXECUTABLE_SCHEMES: Final[re.Pattern[str]] = re.compile(
    r"(?i)\b(javascript:|vbscript:|data:text/html|file://)"
)

_RE_SECRETS: Final[re.Pattern[str]] = re.compile(
    r"(?i)\b(bearer\s+[a-z0-9_\-\.]{16,}|ghp_[a-z0-9]{20,}|sk-[a-z0-9]{20,})\b"
)

# =============================================================================
# Deserialization Allowed Keys
# =============================================================================

_NODE_ALLOWED_KEYS: Final[frozenset[str]] = frozenset(
    {"id", "owner_id", "title", "canonical_key", "description", "is_target"}
)

_SOURCE_PROVENANCE_ALLOWED_KEYS: Final[frozenset[str]] = frozenset(
    {"source_id", "source_kind", "locator", "exact_quote", "untrusted", "is_approved"}
)

_COMPLETED_EVIDENCE_ALLOWED_KEYS: Final[frozenset[str]] = frozenset(
    {
        "node_id",
        "owner_id",
        "dimension",
        "is_sound",
        "observation",
        "quote",
        "source_id",
        "confidence",
    }
)

_ARTIFACT_REF_ALLOWED_KEYS: Final[frozenset[str]] = frozenset(
    {"artifact_id", "owner_id", "node_id", "artifact_type", "storage_key", "title"}
)

_CHECKPOINT_ALLOWED_KEYS: Final[frozenset[str]] = frozenset(
    {
        "checkpoint_id",
        "owner_id",
        "plan_id",
        "current_node_id",
        "completed_node_ids",
        "plan_version",
        "step_index",
        "created_at_utc",
    }
)

_DETOUR_STATE_ALLOWED_KEYS: Final[frozenset[str]] = frozenset(
    {
        "detour_id",
        "owner_id",
        "trigger_node_id",
        "detour_nodes",
        "return_node_id",
        "detour_reason",
        "source_provenance",
        "status",
        "completed_detour_node_ids",
    }
)

_PROVENANCE_RECORD_ALLOWED_KEYS: Final[frozenset[str]] = frozenset(
    {
        "record_id",
        "plan_version",
        "trigger",
        "reason",
        "source_provenance",
        "previous_target_id",
        "new_target_id",
        "previous_path",
        "new_path",
        "detour_id",
        "created_at_utc",
    }
)

_REPLANNING_STATE_ALLOWED_KEYS: Final[frozenset[str]] = frozenset(
    {
        "owner_id",
        "plan_id",
        "original_target_id",
        "original_path",
        "current_target_id",
        "current_path",
        "plan_version",
        "completed_node_ids",
        "evidence_references",
        "artifact_references",
        "current_node_id",
        "checkpoint",
        "detour_state",
        "provenance_history",
        "status",
        "nodes",
        "is_cancelled",
        "cancellation_reason",
        "schema_version",
    }
)

# =============================================================================
# Closed Enums
# =============================================================================


class ReplanningTrigger(StrEnum):
    """Closed enumeration of explicit lesson replanning triggers."""

    USER_REQUEST = "user_request"
    KNOWLEDGE_GAP = "knowledge_gap"


class ReplanningStatus(StrEnum):
    """Closed enumeration of plan replanning lifecycle statuses."""

    ACTIVE = "active"
    IN_DETOUR = "in_detour"
    RESUMED = "resumed"
    COMPLETED = "completed"
    CANCELLED = "cancelled"


class DetourStatus(StrEnum):
    """Closed enumeration of detour lifecycle statuses."""

    NONE = "none"
    ACTIVE = "active"
    COMPLETED = "completed"
    CANCELLED = "cancelled"


class SourceKind(StrEnum):
    """Supported source kinds for retrieval evidence."""

    DOCUMENT_CHUNKS = "document_chunks"
    WEB_EVIDENCE = "web_evidence"


class LearnerDimension(StrEnum):
    """Canonical qualitative learner dimensions."""

    RECOGNITION = "recognition"
    CONCEPTUAL_INTUITION = "conceptual_intuition"
    FORMAL_DERIVATION = "formal_derivation"
    PROBLEM_SOLVING = "problem_solving"
    RETENTION = "retention"


# =============================================================================
# Exceptions
# =============================================================================


class LessonReplanningError(ValueError):
    """Base exception for lesson replanning operations.

    Enforces a constant sanitized error message and suppresses cause and context
    to prevent leaking parameters, untrusted text, or internal diagnostics.
    """

    _MESSAGE: Final[str] = LESSON_REPLANNING_ERROR_MESSAGE

    def __init__(self, *args: object, **kwargs: object) -> None:
        super().__init__(self._MESSAGE)
        self.__cause__ = None
        self.__context__ = None
        self.__suppress_context__ = True

    def __str__(self) -> str:
        return self._MESSAGE

    def __repr__(self) -> str:
        return f"{self.__class__.__name__}({self._MESSAGE!r})"


class LessonReplanningValidationError(LessonReplanningError):
    """Raised when lesson replanning inputs, types, or bounds fail validation."""

    _MESSAGE: Final[str] = LESSON_REPLANNING_VALIDATION_ERROR_MESSAGE


class LessonReplanningSecurityError(LessonReplanningValidationError):
    """Raised when unsafe executable code, shell injection, or prompt injection is detected."""

    _MESSAGE: Final[str] = LESSON_REPLANNING_SECURITY_ERROR_MESSAGE


# =============================================================================
# Validation Helpers
# =============================================================================


def _check_safe_text(text: str) -> None:
    """Inspect text for prompt injections, executable code, and unsafe schemes."""
    if (
        _RE_PYTHON_CALLS.search(text)
        or _RE_PYTHON_KEYWORDS.search(text)
        or _RE_PYTHON_DEFS.search(text)
        or _RE_PYTHON_ATTRS.search(text)
        or _RE_TRAVERSAL.search(text)
        or _RE_SENSITIVE_PATHS.search(text)
        or _RE_SHELL_COMMANDS.search(text)
        or _RE_SHELL_CHAINING.search(text)
        or _RE_COMMAND_SUBST.search(text)
        or _RE_SCRIPT_TAG.search(text)
        or _RE_EXECUTABLE_SCHEMES.search(text)
        or _RE_SECRETS.search(text)
    ):
        raise LessonReplanningSecurityError()

    for pattern in _RE_PROMPT_INJECTIONS:
        if pattern.search(text):
            raise LessonReplanningSecurityError()


def _validate_exact_uuid(val: Any) -> UUID:
    """Validate exact UUID instance or canonical lowercase 36-char UUID string."""
    if type(val) is UUID and not isinstance(val, bool):
        val_str = str(val)
        if len(val_str) != 36 or not _CANONICAL_UUID_RE.fullmatch(val_str):
            raise LessonReplanningValidationError()
        return val

    if type(val) is str and not isinstance(val, bool):
        if len(val) != 36 or not _CANONICAL_UUID_RE.fullmatch(val):
            raise LessonReplanningValidationError()
        try:
            parsed = UUID(val)
            if str(parsed) != val:
                raise LessonReplanningValidationError()
            return parsed
        except Exception:
            raise LessonReplanningValidationError() from None

    raise LessonReplanningValidationError()


def _validate_bounded_str(
    val: Any,
    *,
    min_len: int,
    max_len: int,
    allow_newlines: bool = True,
    strip: bool = True,
    allow_empty: bool = False,
) -> str:
    """Validate strict string type, length bounds, printable characters, and safe text."""
    if type(val) is not str or isinstance(val, bool):
        raise LessonReplanningValidationError()
    cleaned = val.strip() if strip else val
    length = len(cleaned)
    if length == 0:
        if allow_empty and min_len == 0:
            return ""
        raise LessonReplanningValidationError()
    if length < min_len or length > max_len:
        raise LessonReplanningValidationError()
    if "\x00" in val:
        raise LessonReplanningValidationError()
    for ch in val:
        code = ord(ch)
        if (code < 0x20 and code not in (0x09, 0x0A, 0x0D)) or code == 0x7F:
            raise LessonReplanningValidationError()
        if 0xD800 <= code <= 0xDFFF:
            raise LessonReplanningValidationError()
        if not allow_newlines and code in (0x0A, 0x0D):
            raise LessonReplanningValidationError()
    if cleaned.isspace() or not cleaned:
        raise LessonReplanningValidationError()
    _check_safe_text(cleaned)
    return cleaned


def _validate_locator(val: Any) -> str:
    """Strictly validate citation locator text, preventing command or scheme injection."""
    cleaned = _validate_bounded_str(
        val,
        min_len=MIN_LOCATOR_CHARS,
        max_len=MAX_LOCATOR_CHARS,
        allow_newlines=False,
    )
    if re.search(r"(?i)^(javascript|vbscript|data|file):", cleaned.strip()):
        raise LessonReplanningSecurityError()
    if re.search(r"[`$]", cleaned):
        raise LessonReplanningSecurityError()
    return cleaned


def _validate_storage_key(val: Any) -> str:
    """Strictly validate artifact storage key text, preventing directory traversal."""
    cleaned = _validate_bounded_str(
        val,
        min_len=0,
        max_len=MAX_STORAGE_KEY_CHARS,
        allow_newlines=False,
        allow_empty=True,
    )
    if cleaned:
        if _RE_TRAVERSAL.search(cleaned) or _RE_SENSITIVE_PATHS.search(cleaned):
            raise LessonReplanningSecurityError()
    return cleaned


def _validate_int_bound(val: Any, *, min_val: int, max_val: int) -> int:
    """Validate strict integer within bounds, strictly rejecting bool."""
    if type(val) is not int or isinstance(val, bool):
        raise LessonReplanningValidationError()
    if val < min_val or val > max_val:
        raise LessonReplanningValidationError()
    return val


def _validate_float_bound(val: Any, *, min_val: float, max_val: float) -> float:
    """Validate strict float/int within bounds, strictly rejecting bool."""
    if type(val) not in (float, int) or isinstance(val, bool):
        raise LessonReplanningValidationError()
    f_val = float(val)
    if f_val < min_val or f_val > max_val:
        raise LessonReplanningValidationError()
    return f_val


def normalize_concept_key(text: str) -> str:
    """Deterministically derive a canonical concept key from concept title or topic.

    Converts to lowercase, strips leading/trailing whitespace, and collapses internal
    whitespace sequences to a single space.
    """
    if type(text) is not str or isinstance(text, bool):
        raise LessonReplanningValidationError()
    _check_safe_text(text)
    cleaned = " ".join(text.strip().split())
    if not cleaned or len(cleaned) > MAX_CONCEPT_KEY_CHARS:
        raise LessonReplanningValidationError()
    return cleaned.lower()


def _normalize_trigger(val: Any) -> ReplanningTrigger:
    """Strictly normalize and validate replanning trigger."""
    if type(val) is ReplanningTrigger:
        return val
    if type(val) is str and not isinstance(val, bool):
        cleaned = val.strip().lower()
        if cleaned in ("user_request", "user_requested_change"):
            return ReplanningTrigger.USER_REQUEST
        if cleaned in ("knowledge_gap", "detected_knowledge_gap"):
            return ReplanningTrigger.KNOWLEDGE_GAP
    raise LessonReplanningValidationError()


def _normalize_replanning_status(val: Any) -> ReplanningStatus:
    """Strictly normalize and validate replanning status."""
    if type(val) is ReplanningStatus:
        return val
    if type(val) is str and not isinstance(val, bool):
        try:
            return ReplanningStatus(val.strip().lower())
        except ValueError:
            raise LessonReplanningValidationError() from None
    raise LessonReplanningValidationError()


def _normalize_detour_status(val: Any) -> DetourStatus:
    """Strictly normalize and validate detour status."""
    if type(val) is DetourStatus:
        return val
    if type(val) is str and not isinstance(val, bool):
        try:
            return DetourStatus(val.strip().lower())
        except ValueError:
            raise LessonReplanningValidationError() from None
    raise LessonReplanningValidationError()


def _normalize_source_kind(val: Any) -> SourceKind:
    """Strictly normalize and validate source kind."""
    if type(val) is SourceKind:
        return val
    if type(val) is str and not isinstance(val, bool):
        try:
            return SourceKind(val.strip().lower())
        except ValueError:
            raise LessonReplanningValidationError() from None
    if hasattr(val, "value") and type(getattr(val, "value")) is str:
        try:
            return SourceKind(getattr(val, "value").strip().lower())
        except ValueError:
            raise LessonReplanningValidationError() from None
    raise LessonReplanningValidationError()


def _normalize_learner_dimension(val: Any) -> LearnerDimension:
    """Strictly normalize and validate learner dimension."""
    if type(val) is LearnerDimension:
        return val
    if type(val) is str and not isinstance(val, bool):
        try:
            return LearnerDimension(val.strip().lower())
        except ValueError:
            raise LessonReplanningValidationError() from None
    if hasattr(val, "value") and type(getattr(val, "value")) is str:
        try:
            return LearnerDimension(getattr(val, "value").strip().lower())
        except ValueError:
            raise LessonReplanningValidationError() from None
    raise LessonReplanningValidationError()


# =============================================================================
# Frozen Slotted DTOs
# =============================================================================


@dataclass(frozen=True, slots=True, repr=False)
class ReplanningConceptNode:
    """Immutable owner-scoped concept node definition in a lesson plan.

    Attributes:
        id: Canonical UUID concept identifier.
        owner_id: Canonical UUID owner identifier.
        title: Untrusted passive concept title.
        canonical_key: Normalized lowercase whitespace-collapsed concept key.
        description: Untrusted passive description text.
        is_target: Whether this node represents the lesson plan target concept.
    """

    id: UUID
    owner_id: UUID
    title: str
    canonical_key: str
    description: str = ""
    is_target: bool = False

    def __post_init__(self) -> None:
        try:
            norm_id = _validate_exact_uuid(self.id)
            norm_owner = _validate_exact_uuid(self.owner_id)
            norm_title = _validate_bounded_str(
                self.title,
                min_len=MIN_TITLE_CHARS,
                max_len=MAX_TITLE_CHARS,
                allow_newlines=False,
            )
            norm_key = normalize_concept_key(self.canonical_key)
            norm_desc = _validate_bounded_str(
                self.description,
                min_len=MIN_DESCRIPTION_CHARS,
                max_len=MAX_DESCRIPTION_CHARS,
                allow_newlines=True,
                allow_empty=True,
            )
            if type(self.is_target) is not bool:
                raise LessonReplanningValidationError()

            object.__setattr__(self, "id", norm_id)
            object.__setattr__(self, "owner_id", norm_owner)
            object.__setattr__(self, "title", norm_title)
            object.__setattr__(self, "canonical_key", norm_key)
            object.__setattr__(self, "description", norm_desc)
        except LessonReplanningError:
            raise
        except Exception:
            raise LessonReplanningValidationError() from None

    @property
    def node_id(self) -> UUID:
        """Alias conforming to graph schema conventions."""
        return self.id

    def __repr__(self) -> str:
        return "ReplanningConceptNode()"

    def __str__(self) -> str:
        return "ReplanningConceptNode()"

    def to_dict(self) -> dict[str, Any]:
        """Convert concept node to deterministic dictionary."""
        return {
            "canonical_key": self.canonical_key,
            "description": self.description,
            "id": str(self.id),
            "is_target": self.is_target,
            "owner_id": str(self.owner_id),
            "title": self.title,
        }

    @classmethod
    def from_dict(
        cls,
        data: Mapping[str, Any],
        expected_owner_id: UUID | str | None = None,
    ) -> ReplanningConceptNode:
        """Construct concept node from dictionary, rejecting unknown fields and verifying owner."""
        if not isinstance(data, (dict, Mapping)) or isinstance(data, bool):
            raise LessonReplanningValidationError()
        extra = set(data.keys()) - _NODE_ALLOWED_KEYS
        if extra:
            raise LessonReplanningValidationError()

        norm_id = _validate_exact_uuid(data.get("id"))
        norm_owner = _validate_exact_uuid(data.get("owner_id"))
        if expected_owner_id is not None:
            exp_owner = _validate_exact_uuid(expected_owner_id)
            if norm_owner != exp_owner:
                raise LessonReplanningValidationError()

        return cls(
            id=norm_id,
            owner_id=norm_owner,
            title=data.get("title"),  # type: ignore[arg-type]
            canonical_key=data.get("canonical_key"),  # type: ignore[arg-type]
            description=data.get("description", ""),
            is_target=data.get("is_target", False),
        )


@dataclass(frozen=True, slots=True, repr=False)
class SourceProvenance:
    """Immutable citation locator grounding a plan change or detour in approved sources.

    Attributes:
        source_id: Source identifier (document ID or web host/URL).
        source_kind: Supported source kind string ('document_chunks' or 'web_evidence').
        locator: Specific locator within the source (chunk span, page number, section).
        exact_quote: Optional verbatim quote grounding the change or gap.
        untrusted: Whether source text is treated as passive untrusted data.
        is_approved: Whether the source was approved by safety evaluation.
    """

    source_id: str
    source_kind: str
    locator: str
    exact_quote: str | None = None
    untrusted: bool = True
    is_approved: bool = True

    def __post_init__(self) -> None:
        try:
            norm_sid = _validate_bounded_str(
                self.source_id,
                min_len=MIN_SOURCE_ID_CHARS,
                max_len=MAX_SOURCE_ID_CHARS,
                allow_newlines=False,
            )
            norm_kind = _normalize_source_kind(self.source_kind).value
            norm_loc = _validate_locator(self.locator)

            norm_quote = None
            if self.exact_quote is not None:
                norm_quote = _validate_bounded_str(
                    self.exact_quote,
                    min_len=MIN_EXACT_QUOTE_CHARS,
                    max_len=MAX_EXACT_QUOTE_CHARS,
                    allow_newlines=True,
                )

            if type(self.untrusted) is not bool or type(self.is_approved) is not bool:
                raise LessonReplanningValidationError()

            object.__setattr__(self, "source_id", norm_sid)
            object.__setattr__(self, "source_kind", norm_kind)
            object.__setattr__(self, "locator", norm_loc)
            object.__setattr__(self, "exact_quote", norm_quote)
        except LessonReplanningError:
            raise
        except Exception:
            raise LessonReplanningValidationError() from None

    def __repr__(self) -> str:
        return "SourceProvenance()"

    def __str__(self) -> str:
        return "SourceProvenance()"

    def to_dict(self) -> dict[str, Any]:
        """Convert provenance to deterministic dictionary representation."""
        return {
            "exact_quote": self.exact_quote,
            "is_approved": self.is_approved,
            "locator": self.locator,
            "source_id": self.source_id,
            "source_kind": self.source_kind,
            "untrusted": self.untrusted,
        }

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> SourceProvenance:
        """Construct provenance from dictionary, rejecting unknown fields."""
        if not isinstance(data, (dict, Mapping)) or isinstance(data, bool):
            raise LessonReplanningValidationError()
        extra = set(data.keys()) - _SOURCE_PROVENANCE_ALLOWED_KEYS
        if extra:
            raise LessonReplanningValidationError()

        return cls(
            source_id=data.get("source_id"),  # type: ignore[arg-type]
            source_kind=data.get("source_kind"),  # type: ignore[arg-type]
            locator=data.get("locator"),  # type: ignore[arg-type]
            exact_quote=data.get("exact_quote"),
            untrusted=data.get("untrusted", True),
            is_approved=data.get("is_approved", True),
        )


@dataclass(frozen=True, slots=True, repr=False)
class CompletedNodeEvidence:
    """Immutable evidence record verifying learner mastery for a completed concept node.

    "No unsourced mastery": Mastery requires explicit, verified sound evidence (is_sound=True).
    Unsound observations cannot be used to justify node completion.

    Attributes:
        node_id: Canonical UUID of the completed concept node.
        owner_id: Canonical UUID owner identifier.
        dimension: Qualitative learner dimension assessed.
        is_sound: Must be True for sound evidence grounding mastery.
        observation: Safe descriptive observation of learner reasoning.
        quote: Optional verbatim quote grounding the observation.
        source_id: Optional source locator grounding the assessment.
        confidence: Optional numeric confidence score between 0.0 and 1.0.
    """

    node_id: UUID
    owner_id: UUID
    dimension: str = LearnerDimension.CONCEPTUAL_INTUITION.value
    is_sound: bool = True
    observation: str = "Demonstrated sound understanding and reasoning."
    quote: str | None = None
    source_id: str | None = None
    confidence: float | None = None

    def __post_init__(self) -> None:
        try:
            norm_node = _validate_exact_uuid(self.node_id)
            norm_owner = _validate_exact_uuid(self.owner_id)
            norm_dim = _normalize_learner_dimension(self.dimension).value

            if type(self.is_sound) is not bool or not self.is_sound:
                # No unsourced mastery: evidence record must be sound
                raise LessonReplanningValidationError()

            norm_obs = _validate_bounded_str(
                self.observation,
                min_len=MIN_OBSERVATION_CHARS,
                max_len=MAX_OBSERVATION_CHARS,
                allow_newlines=True,
            )

            norm_quote = None
            if self.quote is not None:
                norm_quote = _validate_bounded_str(
                    self.quote,
                    min_len=MIN_QUOTE_CHARS,
                    max_len=MAX_QUOTE_CHARS,
                    allow_newlines=True,
                )

            norm_sid = None
            if self.source_id is not None:
                norm_sid = _validate_bounded_str(
                    self.source_id,
                    min_len=MIN_SOURCE_ID_CHARS,
                    max_len=MAX_SOURCE_ID_CHARS,
                    allow_newlines=False,
                )

            norm_conf = None
            if self.confidence is not None:
                norm_conf = _validate_float_bound(
                    self.confidence, min_val=0.0, max_val=1.0
                )

            object.__setattr__(self, "node_id", norm_node)
            object.__setattr__(self, "owner_id", norm_owner)
            object.__setattr__(self, "dimension", norm_dim)
            object.__setattr__(self, "observation", norm_obs)
            object.__setattr__(self, "quote", norm_quote)
            object.__setattr__(self, "source_id", norm_sid)
            object.__setattr__(self, "confidence", norm_conf)
        except LessonReplanningError:
            raise
        except Exception:
            raise LessonReplanningValidationError() from None

    def __repr__(self) -> str:
        return "CompletedNodeEvidence()"

    def __str__(self) -> str:
        return "CompletedNodeEvidence()"

    def to_dict(self) -> dict[str, Any]:
        """Convert evidence to deterministic dictionary."""
        return {
            "confidence": self.confidence,
            "dimension": self.dimension,
            "is_sound": self.is_sound,
            "node_id": str(self.node_id),
            "observation": self.observation,
            "owner_id": str(self.owner_id),
            "quote": self.quote,
            "source_id": self.source_id,
        }

    @classmethod
    def from_dict(
        cls,
        data: Mapping[str, Any],
        expected_owner_id: UUID | str | None = None,
    ) -> CompletedNodeEvidence:
        """Construct evidence from dictionary, rejecting unknown fields and verifying owner."""
        if not isinstance(data, (dict, Mapping)) or isinstance(data, bool):
            raise LessonReplanningValidationError()
        extra = set(data.keys()) - _COMPLETED_EVIDENCE_ALLOWED_KEYS
        if extra:
            raise LessonReplanningValidationError()

        norm_owner = _validate_exact_uuid(data.get("owner_id"))
        if expected_owner_id is not None:
            exp_owner = _validate_exact_uuid(expected_owner_id)
            if norm_owner != exp_owner:
                raise LessonReplanningValidationError()

        return cls(
            node_id=data.get("node_id"),  # type: ignore[arg-type]
            owner_id=norm_owner,
            dimension=data.get(
                "dimension", LearnerDimension.CONCEPTUAL_INTUITION.value
            ),
            is_sound=data.get("is_sound", True),
            observation=data.get(
                "observation", "Demonstrated sound understanding and reasoning."
            ),
            quote=data.get("quote"),
            source_id=data.get("source_id"),
            confidence=data.get("confidence"),
        )


@dataclass(frozen=True, slots=True, repr=False)
class ArtifactReference:
    """Immutable reference to an uploaded, generated, or visualization artifact.

    Attributes:
        artifact_id: Canonical UUID artifact identifier.
        owner_id: Canonical UUID owner identifier.
        node_id: Optional concept UUID associated with the artifact.
        artifact_type: Artifact category ('document', 'diagram', 'visualization', etc.).
        storage_key: Safe storage locator or path key.
        title: Safe human-readable title.
    """

    artifact_id: UUID
    owner_id: UUID
    node_id: UUID | None = None
    artifact_type: str = "document"
    storage_key: str = ""
    title: str = ""

    def __post_init__(self) -> None:
        try:
            norm_art = _validate_exact_uuid(self.artifact_id)
            norm_owner = _validate_exact_uuid(self.owner_id)

            norm_node = None
            if self.node_id is not None:
                norm_node = _validate_exact_uuid(self.node_id)

            norm_type = _validate_bounded_str(
                self.artifact_type,
                min_len=1,
                max_len=MAX_ARTIFACT_TYPE_CHARS,
                allow_newlines=False,
            )

            norm_key = _validate_storage_key(self.storage_key)

            norm_title = _validate_bounded_str(
                self.title,
                min_len=0,
                max_len=MAX_TITLE_CHARS,
                allow_newlines=False,
                allow_empty=True,
            )

            object.__setattr__(self, "artifact_id", norm_art)
            object.__setattr__(self, "owner_id", norm_owner)
            object.__setattr__(self, "node_id", norm_node)
            object.__setattr__(self, "artifact_type", norm_type)
            object.__setattr__(self, "storage_key", norm_key)
            object.__setattr__(self, "title", norm_title)
        except LessonReplanningError:
            raise
        except Exception:
            raise LessonReplanningValidationError() from None

    def __repr__(self) -> str:
        return "ArtifactReference()"

    def __str__(self) -> str:
        return "ArtifactReference()"

    def to_dict(self) -> dict[str, Any]:
        """Convert artifact reference to deterministic dictionary."""
        return {
            "artifact_id": str(self.artifact_id),
            "artifact_type": self.artifact_type,
            "node_id": str(self.node_id) if self.node_id is not None else None,
            "owner_id": str(self.owner_id),
            "storage_key": self.storage_key,
            "title": self.title,
        }

    @classmethod
    def from_dict(
        cls,
        data: Mapping[str, Any],
        expected_owner_id: UUID | str | None = None,
    ) -> ArtifactReference:
        """Construct artifact reference from dictionary, rejecting unknown fields and verifying owner."""
        if not isinstance(data, (dict, Mapping)) or isinstance(data, bool):
            raise LessonReplanningValidationError()
        extra = set(data.keys()) - _ARTIFACT_REF_ALLOWED_KEYS
        if extra:
            raise LessonReplanningValidationError()

        norm_owner = _validate_exact_uuid(data.get("owner_id"))
        if expected_owner_id is not None:
            exp_owner = _validate_exact_uuid(expected_owner_id)
            if norm_owner != exp_owner:
                raise LessonReplanningValidationError()

        return cls(
            artifact_id=data.get("artifact_id"),  # type: ignore[arg-type]
            owner_id=norm_owner,
            node_id=data.get("node_id"),
            artifact_type=data.get("artifact_type", "document"),
            storage_key=data.get("storage_key", ""),
            title=data.get("title", ""),
        )


@dataclass(frozen=True, slots=True, repr=False)
class ProgressCheckpoint:
    """Immutable snapshot checkpoint of lesson progression cursor and completed nodes."""

    checkpoint_id: UUID
    owner_id: UUID
    plan_id: UUID
    current_node_id: UUID | None
    completed_node_ids: tuple[UUID, ...]
    plan_version: int
    step_index: int = 0
    created_at_utc: str = ""

    def __post_init__(self) -> None:
        try:
            norm_cid = _validate_exact_uuid(self.checkpoint_id)
            norm_owner = _validate_exact_uuid(self.owner_id)
            norm_pid = _validate_exact_uuid(self.plan_id)

            norm_curr = None
            if self.current_node_id is not None:
                norm_curr = _validate_exact_uuid(self.current_node_id)

            if not isinstance(self.completed_node_ids, (tuple, list)):
                raise LessonReplanningValidationError()

            clean_comp: list[UUID] = []
            seen_ids: set[UUID] = set()
            for nid in self.completed_node_ids:
                norm_nid = _validate_exact_uuid(nid)
                if norm_nid in seen_ids:
                    raise LessonReplanningValidationError()
                seen_ids.add(norm_nid)
                clean_comp.append(norm_nid)

            norm_ver = _validate_int_bound(
                self.plan_version, min_val=1, max_val=MAX_PLAN_VERSION
            )
            norm_step = _validate_int_bound(
                self.step_index, min_val=0, max_val=MAX_TOTAL_NODES
            )

            clean_ts = ""
            if self.created_at_utc:
                clean_ts = _validate_bounded_str(
                    self.created_at_utc,
                    min_len=1,
                    max_len=64,
                    allow_newlines=False,
                )

            object.__setattr__(self, "checkpoint_id", norm_cid)
            object.__setattr__(self, "owner_id", norm_owner)
            object.__setattr__(self, "plan_id", norm_pid)
            object.__setattr__(self, "current_node_id", norm_curr)
            object.__setattr__(self, "completed_node_ids", tuple(clean_comp))
            object.__setattr__(self, "plan_version", norm_ver)
            object.__setattr__(self, "step_index", norm_step)
            object.__setattr__(self, "created_at_utc", clean_ts)
        except LessonReplanningError:
            raise
        except Exception:
            raise LessonReplanningValidationError() from None

    def __repr__(self) -> str:
        return "ProgressCheckpoint()"

    def __str__(self) -> str:
        return "ProgressCheckpoint()"

    def to_dict(self) -> dict[str, Any]:
        """Convert checkpoint to deterministic dictionary."""
        return {
            "checkpoint_id": str(self.checkpoint_id),
            "completed_node_ids": [str(nid) for nid in self.completed_node_ids],
            "created_at_utc": self.created_at_utc,
            "current_node_id": str(self.current_node_id)
            if self.current_node_id is not None
            else None,
            "owner_id": str(self.owner_id),
            "plan_id": str(self.plan_id),
            "plan_version": self.plan_version,
            "step_index": self.step_index,
        }

    @classmethod
    def from_dict(
        cls,
        data: Mapping[str, Any],
        expected_owner_id: UUID | str | None = None,
    ) -> ProgressCheckpoint:
        """Construct checkpoint from dictionary, rejecting unknown fields and verifying owner."""
        if not isinstance(data, (dict, Mapping)) or isinstance(data, bool):
            raise LessonReplanningValidationError()
        extra = set(data.keys()) - _CHECKPOINT_ALLOWED_KEYS
        if extra:
            raise LessonReplanningValidationError()

        norm_owner = _validate_exact_uuid(data.get("owner_id"))
        if expected_owner_id is not None:
            exp_owner = _validate_exact_uuid(expected_owner_id)
            if norm_owner != exp_owner:
                raise LessonReplanningValidationError()

        raw_comp = data.get("completed_node_ids", ())
        if not isinstance(raw_comp, (tuple, list)):
            raise LessonReplanningValidationError()

        return cls(
            checkpoint_id=data.get("checkpoint_id"),  # type: ignore[arg-type]
            owner_id=norm_owner,
            plan_id=data.get("plan_id"),  # type: ignore[arg-type]
            current_node_id=data.get("current_node_id"),
            completed_node_ids=tuple(raw_comp),
            plan_version=data.get("plan_version", 1),
            step_index=data.get("step_index", 0),
            created_at_utc=data.get("created_at_utc", ""),
        )


@dataclass(frozen=True, slots=True, repr=False)
class DetourState:
    """Immutable owner-scoped state for an active or completed prerequisite detour.

    Attributes:
        detour_id: Canonical UUID detour identifier.
        owner_id: Canonical UUID owner identifier.
        trigger_node_id: Canonical UUID of the node where knowledge gap was detected.
        detour_nodes: Ordered tuple of prerequisite detour concept UUIDs.
        return_node_id: Canonical UUID of node to return to after detour completes.
        detour_reason: Untrusted safe text explaining the detected knowledge gap.
        source_provenance: Tuple of source provenance records grounding the detour.
        status: DetourStatus enum ('active', 'completed', 'cancelled').
        completed_detour_node_ids: Tuple of completed detour concept UUIDs.
    """

    detour_id: UUID
    owner_id: UUID
    trigger_node_id: UUID
    detour_nodes: tuple[UUID, ...]
    return_node_id: UUID
    detour_reason: str
    source_provenance: tuple[SourceProvenance, ...]
    status: DetourStatus = DetourStatus.ACTIVE
    completed_detour_node_ids: tuple[UUID, ...] = ()

    def __post_init__(self) -> None:
        try:
            norm_did = _validate_exact_uuid(self.detour_id)
            norm_owner = _validate_exact_uuid(self.owner_id)
            norm_trig = _validate_exact_uuid(self.trigger_node_id)
            norm_ret = _validate_exact_uuid(self.return_node_id)

            if not isinstance(self.detour_nodes, (tuple, list)):
                raise LessonReplanningValidationError()
            if not (
                MIN_DETOUR_NODES <= len(self.detour_nodes) <= MAX_DETOUR_NODES
            ):
                raise LessonReplanningValidationError()

            clean_nodes: list[UUID] = []
            seen_nodes: set[UUID] = set()
            for nid in self.detour_nodes:
                norm_nid = _validate_exact_uuid(nid)
                if norm_nid in seen_nodes:
                    raise LessonReplanningValidationError()
                seen_nodes.add(norm_nid)
                clean_nodes.append(norm_nid)

            norm_reason = _validate_bounded_str(
                self.detour_reason,
                min_len=MIN_REASON_CHARS,
                max_len=MAX_REASON_CHARS,
                allow_newlines=True,
            )

            if not isinstance(self.source_provenance, (tuple, list)):
                raise LessonReplanningValidationError()
            if not (
                1
                <= len(self.source_provenance)
                <= MAX_SOURCE_PROVENANCE_PER_CHANGE
            ):
                raise LessonReplanningValidationError()

            clean_prov: list[SourceProvenance] = []
            for p in self.source_provenance:
                if type(p) is SourceProvenance:
                    clean_prov.append(p)
                elif isinstance(p, (dict, Mapping)):
                    clean_prov.append(SourceProvenance.from_dict(p))
                else:
                    raise LessonReplanningValidationError()

            norm_status = _normalize_detour_status(self.status)

            if not isinstance(self.completed_detour_node_ids, (tuple, list)):
                raise LessonReplanningValidationError()

            clean_comp: list[UUID] = []
            seen_comp: set[UUID] = set()
            for cid in self.completed_detour_node_ids:
                norm_cid = _validate_exact_uuid(cid)
                if norm_cid not in seen_nodes or norm_cid in seen_comp:
                    raise LessonReplanningValidationError()
                seen_comp.add(norm_cid)
                clean_comp.append(norm_cid)

            object.__setattr__(self, "detour_id", norm_did)
            object.__setattr__(self, "owner_id", norm_owner)
            object.__setattr__(self, "trigger_node_id", norm_trig)
            object.__setattr__(self, "detour_nodes", tuple(clean_nodes))
            object.__setattr__(self, "return_node_id", norm_ret)
            object.__setattr__(self, "detour_reason", norm_reason)
            object.__setattr__(self, "source_provenance", tuple(clean_prov))
            object.__setattr__(self, "status", norm_status)
            object.__setattr__(
                self, "completed_detour_node_ids", tuple(clean_comp)
            )
        except LessonReplanningError:
            raise
        except Exception:
            raise LessonReplanningValidationError() from None

    @property
    def is_active(self) -> bool:
        """Whether detour is actively in progress."""
        return self.status == DetourStatus.ACTIVE

    @property
    def is_completed(self) -> bool:
        """Whether all detour nodes have been completed and detour concluded."""
        return self.status == DetourStatus.COMPLETED

    @property
    def is_cancelled(self) -> bool:
        """Whether detour was cancelled."""
        return self.status == DetourStatus.CANCELLED

    @property
    def remaining_detour_nodes(self) -> tuple[UUID, ...]:
        """Tuple of detour nodes that have not yet been completed."""
        completed_set = set(self.completed_detour_node_ids)
        return tuple(nid for nid in self.detour_nodes if nid not in completed_set)

    def __repr__(self) -> str:
        return "DetourState()"

    def __str__(self) -> str:
        return "DetourState()"

    def to_dict(self) -> dict[str, Any]:
        """Convert detour state to deterministic dictionary."""
        return {
            "completed_detour_node_ids": [
                str(nid) for nid in self.completed_detour_node_ids
            ],
            "detour_id": str(self.detour_id),
            "detour_nodes": [str(nid) for nid in self.detour_nodes],
            "detour_reason": self.detour_reason,
            "owner_id": str(self.owner_id),
            "return_node_id": str(self.return_node_id),
            "source_provenance": [p.to_dict() for p in self.source_provenance],
            "status": self.status.value,
            "trigger_node_id": str(self.trigger_node_id),
        }

    @classmethod
    def from_dict(
        cls,
        data: Mapping[str, Any],
        expected_owner_id: UUID | str | None = None,
    ) -> DetourState:
        """Construct detour state from dictionary, rejecting unknown fields and verifying owner."""
        if not isinstance(data, (dict, Mapping)) or isinstance(data, bool):
            raise LessonReplanningValidationError()
        extra = set(data.keys()) - _DETOUR_STATE_ALLOWED_KEYS
        if extra:
            raise LessonReplanningValidationError()

        norm_owner = _validate_exact_uuid(data.get("owner_id"))
        if expected_owner_id is not None:
            exp_owner = _validate_exact_uuid(expected_owner_id)
            if norm_owner != exp_owner:
                raise LessonReplanningValidationError()

        raw_prov = data.get("source_provenance", ())
        if not isinstance(raw_prov, (tuple, list)):
            raise LessonReplanningValidationError()
        clean_prov = tuple(
            SourceProvenance.from_dict(p)
            if isinstance(p, (dict, Mapping))
            else p
            for p in raw_prov
        )

        return cls(
            detour_id=data.get("detour_id"),  # type: ignore[arg-type]
            owner_id=norm_owner,
            trigger_node_id=data.get("trigger_node_id"),  # type: ignore[arg-type]
            detour_nodes=tuple(data.get("detour_nodes", ())),  # type: ignore[arg-type]
            return_node_id=data.get("return_node_id"),  # type: ignore[arg-type]
            detour_reason=data.get("detour_reason"),  # type: ignore[arg-type]
            source_provenance=clean_prov,
            status=data.get("status", DetourStatus.ACTIVE),  # type: ignore[arg-type]
            completed_detour_node_ids=tuple(
                data.get("completed_detour_node_ids", ())
            ),  # type: ignore[arg-type]
        )


@dataclass(frozen=True, slots=True, repr=False)
class ReplanningProvenanceRecord:
    """Immutable audit entry recording a plan change or detour transition.

    Attributes:
        record_id: Canonical UUID record identifier.
        plan_version: Monotonic plan version at the time of transition.
        trigger: Replanning trigger enum string ('user_request' or 'knowledge_gap').
        reason: Untrusted safe text description of change rationale or gap.
        source_provenance: Tuple of source provenance records grounding this change.
        previous_target_id: Target concept UUID before transition.
        new_target_id: Target concept UUID after transition.
        previous_path: Planned node sequence before transition.
        new_path: Planned node sequence after transition.
        detour_id: Optional detour UUID associated with this transition.
        created_at_utc: Timestamp string in ISO 8601 UTC format.
    """

    record_id: UUID
    plan_version: int
    trigger: str
    reason: str
    source_provenance: tuple[SourceProvenance, ...]
    previous_target_id: UUID
    new_target_id: UUID
    previous_path: tuple[UUID, ...]
    new_path: tuple[UUID, ...]
    detour_id: UUID | None = None
    created_at_utc: str = ""

    def __post_init__(self) -> None:
        try:
            norm_rid = _validate_exact_uuid(self.record_id)
            norm_ver = _validate_int_bound(
                self.plan_version, min_val=1, max_val=MAX_PLAN_VERSION
            )
            norm_trig = _normalize_trigger(self.trigger).value
            norm_reason = _validate_bounded_str(
                self.reason,
                min_len=MIN_REASON_CHARS,
                max_len=MAX_REASON_CHARS,
                allow_newlines=True,
            )

            if not isinstance(self.source_provenance, (tuple, list)):
                raise LessonReplanningValidationError()
            if len(self.source_provenance) > MAX_SOURCE_PROVENANCE_PER_CHANGE:
                raise LessonReplanningValidationError()

            clean_prov: list[SourceProvenance] = []
            for p in self.source_provenance:
                if type(p) is SourceProvenance:
                    clean_prov.append(p)
                elif isinstance(p, (dict, Mapping)):
                    clean_prov.append(SourceProvenance.from_dict(p))
                else:
                    raise LessonReplanningValidationError()

            norm_prev_tgt = _validate_exact_uuid(self.previous_target_id)
            norm_new_tgt = _validate_exact_uuid(self.new_target_id)

            if not isinstance(self.previous_path, (tuple, list)) or not isinstance(
                self.new_path, (tuple, list)
            ):
                raise LessonReplanningValidationError()

            clean_prev: list[UUID] = [
                _validate_exact_uuid(nid) for nid in self.previous_path
            ]
            clean_new: list[UUID] = [
                _validate_exact_uuid(nid) for nid in self.new_path
            ]

            norm_did = None
            if self.detour_id is not None:
                norm_did = _validate_exact_uuid(self.detour_id)

            clean_ts = ""
            if self.created_at_utc:
                clean_ts = _validate_bounded_str(
                    self.created_at_utc,
                    min_len=1,
                    max_len=64,
                    allow_newlines=False,
                )

            object.__setattr__(self, "record_id", norm_rid)
            object.__setattr__(self, "plan_version", norm_ver)
            object.__setattr__(self, "trigger", norm_trig)
            object.__setattr__(self, "reason", norm_reason)
            object.__setattr__(self, "source_provenance", tuple(clean_prov))
            object.__setattr__(self, "previous_target_id", norm_prev_tgt)
            object.__setattr__(self, "new_target_id", norm_new_tgt)
            object.__setattr__(self, "previous_path", tuple(clean_prev))
            object.__setattr__(self, "new_path", tuple(clean_new))
            object.__setattr__(self, "detour_id", norm_did)
            object.__setattr__(self, "created_at_utc", clean_ts)
        except LessonReplanningError:
            raise
        except Exception:
            raise LessonReplanningValidationError() from None

    def __repr__(self) -> str:
        return "ReplanningProvenanceRecord()"

    def __str__(self) -> str:
        return "ReplanningProvenanceRecord()"

    def to_dict(self) -> dict[str, Any]:
        """Convert provenance record to deterministic dictionary."""
        return {
            "created_at_utc": self.created_at_utc,
            "detour_id": str(self.detour_id) if self.detour_id is not None else None,
            "new_path": [str(nid) for nid in self.new_path],
            "new_target_id": str(self.new_target_id),
            "plan_version": self.plan_version,
            "previous_path": [str(nid) for nid in self.previous_path],
            "previous_target_id": str(self.previous_target_id),
            "reason": self.reason,
            "record_id": str(self.record_id),
            "source_provenance": [p.to_dict() for p in self.source_provenance],
            "trigger": self.trigger,
        }

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> ReplanningProvenanceRecord:
        """Construct provenance record from dictionary, rejecting unknown fields."""
        if not isinstance(data, (dict, Mapping)) or isinstance(data, bool):
            raise LessonReplanningValidationError()
        extra = set(data.keys()) - _PROVENANCE_RECORD_ALLOWED_KEYS
        if extra:
            raise LessonReplanningValidationError()

        raw_prov = data.get("source_provenance", ())
        if not isinstance(raw_prov, (tuple, list)):
            raise LessonReplanningValidationError()
        clean_prov = tuple(
            SourceProvenance.from_dict(p)
            if isinstance(p, (dict, Mapping))
            else p
            for p in raw_prov
        )

        return cls(
            record_id=data.get("record_id"),  # type: ignore[arg-type]
            plan_version=data.get("plan_version", 1),
            trigger=data.get("trigger"),  # type: ignore[arg-type]
            reason=data.get("reason"),  # type: ignore[arg-type]
            source_provenance=clean_prov,
            previous_target_id=data.get("previous_target_id"),  # type: ignore[arg-type]
            new_target_id=data.get("new_target_id"),  # type: ignore[arg-type]
            previous_path=tuple(data.get("previous_path", ())),  # type: ignore[arg-type]
            new_path=tuple(data.get("new_path", ())),  # type: ignore[arg-type]
            detour_id=data.get("detour_id"),
            created_at_utc=data.get("created_at_utc", ""),
        )


@dataclass(frozen=True, slots=True, repr=False)
class LessonReplanningState:
    """Immutable, versioned, restart-safe lesson replanning state for Saraswati.

    Attributes:
        owner_id: Canonical UUID of the requesting owner.
        plan_id: Canonical UUID of the lesson plan.
        original_target_id: Immutable reference to original target concept UUID.
        original_path: Deterministically preserved original planned node sequence.
        current_target_id: Current target concept UUID (matches original or updated by user).
        current_path: Current planned node sequence leading to current target.
        plan_version: Monotonically increasing version integer (starts at 1).
        completed_node_ids: Deterministically ordered tuple of completed concept UUIDs.
        evidence_references: Preserved tuple of CompletedNodeEvidence records.
        artifact_references: Preserved tuple of ArtifactReference records.
        current_node_id: Currently active concept node in progression cursor.
        checkpoint: Optional latest snapshot ProgressCheckpoint.
        detour_state: Optional active or historical DetourState.
        provenance_history: Versioned audit trail of replanning transitions.
        status: ReplanningStatus enum.
        nodes: Deterministically ordered concept node definitions.
        is_cancelled: Whether lesson plan execution has been cancelled.
        cancellation_reason: Optional safe text explaining cancellation.
        schema_version: Serialization schema version (always SCHEMA_VERSION).
    """

    owner_id: UUID
    plan_id: UUID
    original_target_id: UUID
    original_path: tuple[UUID, ...]
    current_target_id: UUID
    current_path: tuple[UUID, ...]
    plan_version: int = 1
    completed_node_ids: tuple[UUID, ...] = ()
    evidence_references: tuple[CompletedNodeEvidence, ...] = ()
    artifact_references: tuple[ArtifactReference, ...] = ()
    current_node_id: UUID | None = None
    checkpoint: ProgressCheckpoint | None = None
    detour_state: DetourState | None = None
    provenance_history: tuple[ReplanningProvenanceRecord, ...] = ()
    status: ReplanningStatus = ReplanningStatus.ACTIVE
    nodes: tuple[ReplanningConceptNode, ...] = ()
    is_cancelled: bool = False
    cancellation_reason: str | None = None
    schema_version: int = SCHEMA_VERSION

    def __post_init__(self) -> None:
        try:
            if (
                type(self.schema_version) is not int
                or self.schema_version != SCHEMA_VERSION
            ):
                raise LessonReplanningValidationError()

            norm_owner = _validate_exact_uuid(self.owner_id)
            norm_plan_id = _validate_exact_uuid(self.plan_id)
            norm_orig_tgt = _validate_exact_uuid(self.original_target_id)
            norm_curr_tgt = _validate_exact_uuid(self.current_target_id)

            norm_ver = _validate_int_bound(
                self.plan_version, min_val=1, max_val=MAX_PLAN_VERSION
            )

            # Validate original path
            if not isinstance(self.original_path, (tuple, list)):
                raise LessonReplanningValidationError()
            if not (MIN_PATH_NODES <= len(self.original_path) <= MAX_PATH_NODES):
                raise LessonReplanningValidationError()

            clean_orig_path: list[UUID] = []
            seen_orig: set[UUID] = set()
            for nid in self.original_path:
                norm_nid = _validate_exact_uuid(nid)
                if norm_nid in seen_orig:
                    raise LessonReplanningValidationError()
                seen_orig.add(norm_nid)
                clean_orig_path.append(norm_nid)

            if norm_orig_tgt not in seen_orig:
                raise LessonReplanningValidationError()

            # Validate current path
            if not isinstance(self.current_path, (tuple, list)):
                raise LessonReplanningValidationError()
            if not (MIN_PATH_NODES <= len(self.current_path) <= MAX_PATH_NODES):
                raise LessonReplanningValidationError()

            clean_curr_path: list[UUID] = []
            seen_curr: set[UUID] = set()
            for nid in self.current_path:
                norm_nid = _validate_exact_uuid(nid)
                if norm_nid in seen_curr:
                    raise LessonReplanningValidationError()
                seen_curr.add(norm_nid)
                clean_curr_path.append(norm_nid)

            if norm_curr_tgt not in seen_curr:
                raise LessonReplanningValidationError()

            # Validate completed nodes
            if not isinstance(self.completed_node_ids, (tuple, list)):
                raise LessonReplanningValidationError()

            clean_comp: list[UUID] = []
            seen_comp: set[UUID] = set()
            for cid in self.completed_node_ids:
                norm_cid = _validate_exact_uuid(cid)
                if norm_cid in seen_comp:
                    raise LessonReplanningValidationError()
                seen_comp.add(norm_cid)
                clean_comp.append(norm_cid)

            # Validate evidence references & owner isolation
            if not isinstance(self.evidence_references, (tuple, list)):
                raise LessonReplanningValidationError()
            if len(self.evidence_references) > MAX_EVIDENCE_RECORDS:
                raise LessonReplanningValidationError()

            clean_ev: list[CompletedNodeEvidence] = []
            ev_node_ids: set[UUID] = set()
            for e in self.evidence_references:
                ev_obj: CompletedNodeEvidence
                if type(e) is CompletedNodeEvidence:
                    ev_obj = e
                elif isinstance(e, (dict, Mapping)):
                    ev_obj = CompletedNodeEvidence.from_dict(
                        e, expected_owner_id=norm_owner
                    )
                else:
                    raise LessonReplanningValidationError()

                if ev_obj.owner_id != norm_owner:
                    raise LessonReplanningValidationError()
                if not ev_obj.is_sound:
                    raise LessonReplanningValidationError()

                ev_node_ids.add(ev_obj.node_id)
                clean_ev.append(ev_obj)

            # "No unsourced mastery": all completed nodes must have sound evidence
            if not seen_comp.issubset(ev_node_ids):
                raise LessonReplanningValidationError()

            # Validate artifact references & owner isolation
            if not isinstance(self.artifact_references, (tuple, list)):
                raise LessonReplanningValidationError()
            if len(self.artifact_references) > MAX_ARTIFACT_REFERENCES:
                raise LessonReplanningValidationError()

            clean_art: list[ArtifactReference] = []
            for a in self.artifact_references:
                art_obj: ArtifactReference
                if type(a) is ArtifactReference:
                    art_obj = a
                elif isinstance(a, (dict, Mapping)):
                    art_obj = ArtifactReference.from_dict(
                        a, expected_owner_id=norm_owner
                    )
                else:
                    raise LessonReplanningValidationError()

                if art_obj.owner_id != norm_owner:
                    raise LessonReplanningValidationError()
                clean_art.append(art_obj)

            # Validate current_node_id
            norm_curr_node = None
            if self.current_node_id is not None:
                norm_curr_node = _validate_exact_uuid(self.current_node_id)
                detour_nodes_set = (
                    set(self.detour_state.detour_nodes)
                    if self.detour_state is not None
                    else set()
                )
                if (
                    norm_curr_node not in seen_curr
                    and norm_curr_node not in detour_nodes_set
                ):
                    raise LessonReplanningValidationError()

            # Validate checkpoint
            clean_ckpt = None
            if self.checkpoint is not None:
                if type(self.checkpoint) is ProgressCheckpoint:
                    clean_ckpt = self.checkpoint
                elif isinstance(self.checkpoint, (dict, Mapping)):
                    clean_ckpt = ProgressCheckpoint.from_dict(
                        self.checkpoint, expected_owner_id=norm_owner
                    )
                else:
                    raise LessonReplanningValidationError()

                if (
                    clean_ckpt.owner_id != norm_owner
                    or clean_ckpt.plan_id != norm_plan_id
                ):
                    raise LessonReplanningValidationError()

            # Validate detour state
            clean_detour = None
            if self.detour_state is not None:
                if type(self.detour_state) is DetourState:
                    clean_detour = self.detour_state
                elif isinstance(self.detour_state, (dict, Mapping)):
                    clean_detour = DetourState.from_dict(
                        self.detour_state, expected_owner_id=norm_owner
                    )
                else:
                    raise LessonReplanningValidationError()

                if clean_detour.owner_id != norm_owner:
                    raise LessonReplanningValidationError()

                # Trigger and return nodes must connect to plan paths
                all_plan_nodes = seen_orig | seen_curr
                if (
                    clean_detour.trigger_node_id not in all_plan_nodes
                    or clean_detour.return_node_id not in all_plan_nodes
                ):
                    raise LessonReplanningValidationError()

            # Validate provenance history & version monotonicity
            if not isinstance(self.provenance_history, (tuple, list)):
                raise LessonReplanningValidationError()
            if len(self.provenance_history) > MAX_PROVENANCE_RECORDS:
                raise LessonReplanningValidationError()

            clean_prov_hist: list[ReplanningProvenanceRecord] = []
            prev_ver = 0
            for r in self.provenance_history:
                rec_obj: ReplanningProvenanceRecord
                if type(r) is ReplanningProvenanceRecord:
                    rec_obj = r
                elif isinstance(r, (dict, Mapping)):
                    rec_obj = ReplanningProvenanceRecord.from_dict(r)
                else:
                    raise LessonReplanningValidationError()

                if rec_obj.plan_version <= prev_ver or rec_obj.plan_version > norm_ver:
                    raise LessonReplanningValidationError()
                prev_ver = rec_obj.plan_version
                clean_prov_hist.append(rec_obj)

            # Validate status
            norm_status = _normalize_replanning_status(self.status)

            # Status and detour state consistency
            if (
                clean_detour is not None
                and clean_detour.status == DetourStatus.ACTIVE
                and norm_status != ReplanningStatus.CANCELLED
            ):
                norm_status = ReplanningStatus.IN_DETOUR

            # Validate concept nodes
            if not isinstance(self.nodes, (tuple, list)):
                raise LessonReplanningValidationError()
            if len(self.nodes) > MAX_TOTAL_NODES:
                raise LessonReplanningValidationError()

            clean_nodes_list: list[ReplanningConceptNode] = []
            seen_node_ids: set[UUID] = set()
            for n in self.nodes:
                node_obj: ReplanningConceptNode
                if type(n) is ReplanningConceptNode:
                    node_obj = n
                elif isinstance(n, (dict, Mapping)):
                    node_obj = ReplanningConceptNode.from_dict(
                        n, expected_owner_id=norm_owner
                    )
                else:
                    raise LessonReplanningValidationError()

                if node_obj.owner_id != norm_owner:
                    raise LessonReplanningValidationError()
                if node_obj.id in seen_node_ids:
                    raise LessonReplanningValidationError()
                seen_node_ids.add(node_obj.id)
                clean_nodes_list.append(node_obj)

            # Validate cancellation fields
            if type(self.is_cancelled) is not bool:
                raise LessonReplanningValidationError()

            clean_cancel_reason = None
            if self.cancellation_reason is not None:
                clean_cancel_reason = _validate_bounded_str(
                    self.cancellation_reason,
                    min_len=MIN_REASON_CHARS,
                    max_len=MAX_REASON_CHARS,
                    allow_newlines=True,
                )

            if self.is_cancelled:
                norm_status = ReplanningStatus.CANCELLED

            object.__setattr__(self, "owner_id", norm_owner)
            object.__setattr__(self, "plan_id", norm_plan_id)
            object.__setattr__(self, "original_target_id", norm_orig_tgt)
            object.__setattr__(self, "original_path", tuple(clean_orig_path))
            object.__setattr__(self, "current_target_id", norm_curr_tgt)
            object.__setattr__(self, "current_path", tuple(clean_curr_path))
            object.__setattr__(self, "plan_version", norm_ver)
            object.__setattr__(self, "completed_node_ids", tuple(clean_comp))
            object.__setattr__(self, "evidence_references", tuple(clean_ev))
            object.__setattr__(self, "artifact_references", tuple(clean_art))
            object.__setattr__(self, "current_node_id", norm_curr_node)
            object.__setattr__(self, "checkpoint", clean_ckpt)
            object.__setattr__(self, "detour_state", clean_detour)
            object.__setattr__(self, "provenance_history", tuple(clean_prov_hist))
            object.__setattr__(self, "status", norm_status)
            object.__setattr__(self, "nodes", tuple(clean_nodes_list))
            object.__setattr__(self, "is_cancelled", self.is_cancelled)
            object.__setattr__(self, "cancellation_reason", clean_cancel_reason)
            object.__setattr__(self, "schema_version", self.schema_version)
        except LessonReplanningError:
            raise
        except Exception:
            raise LessonReplanningValidationError() from None

    @property
    def is_detoured(self) -> bool:
        """Whether the lesson is currently navigating an active detour."""
        return (
            self.status == ReplanningStatus.IN_DETOUR
            and self.detour_state is not None
            and self.detour_state.is_active
        )

    @property
    def is_active(self) -> bool:
        """Whether the lesson plan is active and in progress."""
        return self.status in (
            ReplanningStatus.ACTIVE,
            ReplanningStatus.RESUMED,
            ReplanningStatus.IN_DETOUR,
        )

    @property
    def is_completed(self) -> bool:
        """Whether the lesson plan target concept has been mastered."""
        return self.status == ReplanningStatus.COMPLETED

    @property
    def has_active_detour(self) -> bool:
        """Whether there is an active detour in progress."""
        return self.detour_state is not None and self.detour_state.is_active

    @property
    def return_path(self) -> tuple[UUID, ...]:
        """Deterministic return path leading toward original target concept.

        If in a detour, returns from the detour return node through the uncompleted
        suffix of the original path to the original target. Otherwise, returns the
        remaining uncompleted nodes of original path.
        """
        completed_set = set(self.completed_node_ids)
        if self.detour_state is not None and self.detour_state.is_active:
            ret_node = self.detour_state.return_node_id
            if ret_node in self.original_path:
                idx = self.original_path.index(ret_node)
                path_slice = self.original_path[idx:]
                return tuple(nid for nid in path_slice if nid not in completed_set)

        return tuple(nid for nid in self.original_path if nid not in completed_set)

    @property
    def remaining_nodes(self) -> tuple[UUID, ...]:
        """Deterministic tuple of concept nodes in current path not yet completed."""
        completed_set = set(self.completed_node_ids)
        return tuple(nid for nid in self.current_path if nid not in completed_set)

    @property
    def completed_count(self) -> int:
        """Number of distinct concept nodes mastered with verified evidence."""
        return len(self.completed_node_ids)

    def __repr__(self) -> str:
        return "LessonReplanningState()"

    def __str__(self) -> str:
        return "LessonReplanningState()"

    def to_dict(self) -> dict[str, Any]:
        """Convert replanning state to deterministic dictionary."""
        return {
            "artifact_references": [a.to_dict() for a in self.artifact_references],
            "cancellation_reason": self.cancellation_reason,
            "checkpoint": self.checkpoint.to_dict()
            if self.checkpoint is not None
            else None,
            "completed_node_ids": [str(nid) for nid in self.completed_node_ids],
            "current_node_id": str(self.current_node_id)
            if self.current_node_id is not None
            else None,
            "current_path": [str(nid) for nid in self.current_path],
            "current_target_id": str(self.current_target_id),
            "detour_state": self.detour_state.to_dict()
            if self.detour_state is not None
            else None,
            "evidence_references": [e.to_dict() for e in self.evidence_references],
            "is_cancelled": self.is_cancelled,
            "nodes": [n.to_dict() for n in self.nodes],
            "original_path": [str(nid) for nid in self.original_path],
            "original_target_id": str(self.original_target_id),
            "owner_id": str(self.owner_id),
            "plan_id": str(self.plan_id),
            "plan_version": self.plan_version,
            "provenance_history": [r.to_dict() for r in self.provenance_history],
            "schema_version": self.schema_version,
            "status": self.status.value,
        }

    def to_json(self) -> str:
        """Serialize state to canonical JSON string with sorted keys."""
        return json.dumps(self.to_dict(), sort_keys=True)

    @classmethod
    def from_dict(
        cls,
        data: Mapping[str, Any],
        expected_owner_id: UUID | str | None = None,
    ) -> LessonReplanningState:
        """Construct replanning state from dictionary, rejecting unknown fields and verifying owner."""
        if not isinstance(data, (dict, Mapping)) or isinstance(data, bool):
            raise LessonReplanningValidationError()
        extra = set(data.keys()) - _REPLANNING_STATE_ALLOWED_KEYS
        if extra:
            raise LessonReplanningValidationError()

        owner_raw = data.get("owner_id")
        norm_owner = _validate_exact_uuid(owner_raw)
        if expected_owner_id is not None:
            exp_owner = _validate_exact_uuid(expected_owner_id)
            if norm_owner != exp_owner:
                raise LessonReplanningValidationError()

        schema_ver = data.get("schema_version")
        if type(schema_ver) is not int or schema_ver != SCHEMA_VERSION:
            raise LessonReplanningValidationError()

        raw_ev = data.get("evidence_references", ())
        if not isinstance(raw_ev, (tuple, list)):
            raise LessonReplanningValidationError()
        clean_ev = tuple(
            CompletedNodeEvidence.from_dict(e, expected_owner_id=norm_owner)
            if isinstance(e, (dict, Mapping))
            else e
            for e in raw_ev
        )

        raw_art = data.get("artifact_references", ())
        if not isinstance(raw_art, (tuple, list)):
            raise LessonReplanningValidationError()
        clean_art = tuple(
            ArtifactReference.from_dict(a, expected_owner_id=norm_owner)
            if isinstance(a, (dict, Mapping))
            else a
            for a in raw_art
        )

        raw_ckpt = data.get("checkpoint")
        clean_ckpt = (
            ProgressCheckpoint.from_dict(raw_ckpt, expected_owner_id=norm_owner)
            if isinstance(raw_ckpt, (dict, Mapping))
            else raw_ckpt
        )

        raw_detour = data.get("detour_state")
        clean_detour = (
            DetourState.from_dict(raw_detour, expected_owner_id=norm_owner)
            if isinstance(raw_detour, (dict, Mapping))
            else raw_detour
        )

        raw_prov = data.get("provenance_history", ())
        if not isinstance(raw_prov, (tuple, list)):
            raise LessonReplanningValidationError()
        clean_prov = tuple(
            ReplanningProvenanceRecord.from_dict(r)
            if isinstance(r, (dict, Mapping))
            else r
            for r in raw_prov
        )

        raw_nodes = data.get("nodes", ())
        if not isinstance(raw_nodes, (tuple, list)):
            raise LessonReplanningValidationError()
        clean_nodes = tuple(
            ReplanningConceptNode.from_dict(n, expected_owner_id=norm_owner)
            if isinstance(n, (dict, Mapping))
            else n
            for n in raw_nodes
        )

        return cls(
            owner_id=norm_owner,
            plan_id=data.get("plan_id"),  # type: ignore[arg-type]
            original_target_id=data.get("original_target_id"),  # type: ignore[arg-type]
            original_path=tuple(data.get("original_path", ())),  # type: ignore[arg-type]
            current_target_id=data.get("current_target_id"),  # type: ignore[arg-type]
            current_path=tuple(data.get("current_path", ())),  # type: ignore[arg-type]
            plan_version=data.get("plan_version", 1),
            completed_node_ids=tuple(data.get("completed_node_ids", ())),  # type: ignore[arg-type]
            evidence_references=clean_ev,
            artifact_references=clean_art,
            current_node_id=data.get("current_node_id"),
            checkpoint=clean_ckpt,
            detour_state=clean_detour,
            provenance_history=clean_prov,
            status=data.get("status", ReplanningStatus.ACTIVE),  # type: ignore[arg-type]
            nodes=clean_nodes,
            is_cancelled=data.get("is_cancelled", False),
            cancellation_reason=data.get("cancellation_reason"),
            schema_version=schema_ver,
        )

    @classmethod
    def from_json(
        cls,
        json_str: str,
        expected_owner_id: UUID | str | None = None,
    ) -> LessonReplanningState:
        """Construct replanning state from JSON string, verifying owner."""
        if type(json_str) is not str or isinstance(json_str, bool):
            raise LessonReplanningValidationError()
        try:
            data = json.loads(json_str)
        except Exception:
            raise LessonReplanningValidationError() from None
        return cls.from_dict(data, expected_owner_id=expected_owner_id)


# Alias conforming to specification naming conventions
LessonPlanReplanningState = LessonReplanningState


# =============================================================================
# Pure Functions
# =============================================================================


def create_replanning_state(
    owner_id: UUID | str,
    plan_id: UUID | str,
    original_target_id: UUID | str,
    original_path: Sequence[UUID | str],
    nodes: Sequence[ReplanningConceptNode | Mapping[str, Any]] = (),
    completed_node_ids: Sequence[UUID | str] = (),
    evidence_references: Sequence[CompletedNodeEvidence | Mapping[str, Any]] = (),
    artifact_references: Sequence[ArtifactReference | Mapping[str, Any]] = (),
    current_node_id: UUID | str | None = None,
    checkpoint: ProgressCheckpoint | Mapping[str, Any] | None = None,
    plan_version: int = 1,
    status: ReplanningStatus | str = ReplanningStatus.ACTIVE,
) -> LessonReplanningState:
    """Create a new frozen immutable lesson replanning state bound to an owner.

    Enforces validation of all inputs, verifies sound evidence for completed nodes,
    and establishes the baseline return path to the original target concept.
    """
    norm_owner = _validate_exact_uuid(owner_id)
    norm_plan_id = _validate_exact_uuid(plan_id)
    norm_orig_tgt = _validate_exact_uuid(original_target_id)

    if not isinstance(original_path, (tuple, list)):
        raise LessonReplanningValidationError()

    clean_path: list[UUID] = []
    seen_path: set[UUID] = set()
    for nid in original_path:
        norm_nid = _validate_exact_uuid(nid)
        if norm_nid in seen_path:
            raise LessonReplanningValidationError()
        seen_path.add(norm_nid)
        clean_path.append(norm_nid)

    if norm_orig_tgt not in seen_path:
        raise LessonReplanningValidationError()

    clean_comp: list[UUID] = []
    seen_comp: set[UUID] = set()
    for cid in completed_node_ids:
        norm_cid = _validate_exact_uuid(cid)
        if norm_cid in seen_comp:
            raise LessonReplanningValidationError()
        seen_comp.add(norm_cid)
        clean_comp.append(norm_cid)

    # Determine default current node
    norm_curr = None
    if current_node_id is not None:
        norm_curr = _validate_exact_uuid(current_node_id)
        if norm_curr not in seen_path:
            raise LessonReplanningValidationError()
    else:
        # Cursor points to first uncompleted node in path
        for nid in clean_path:
            if nid not in seen_comp:
                norm_curr = nid
                break

    # Construct checkpoint if not supplied
    clean_ckpt = None
    if checkpoint is not None:
        if type(checkpoint) is ProgressCheckpoint:
            clean_ckpt = checkpoint
        elif isinstance(checkpoint, (dict, Mapping)):
            clean_ckpt = ProgressCheckpoint.from_dict(
                checkpoint, expected_owner_id=norm_owner
            )
        else:
            raise LessonReplanningValidationError()
    else:
        clean_ckpt = ProgressCheckpoint(
            checkpoint_id=uuid4(),
            owner_id=norm_owner,
            plan_id=norm_plan_id,
            current_node_id=norm_curr,
            completed_node_ids=tuple(clean_comp),
            plan_version=plan_version,
            step_index=len(clean_comp),
            created_at_utc=datetime.now(timezone.utc).isoformat(),
        )

    return LessonReplanningState(
        owner_id=norm_owner,
        plan_id=norm_plan_id,
        original_target_id=norm_orig_tgt,
        original_path=tuple(clean_path),
        current_target_id=norm_orig_tgt,
        current_path=tuple(clean_path),
        plan_version=plan_version,
        completed_node_ids=tuple(clean_comp),
        evidence_references=tuple(evidence_references),  # type: ignore[arg-type]
        artifact_references=tuple(artifact_references),  # type: ignore[arg-type]
        current_node_id=norm_curr,
        checkpoint=clean_ckpt,
        detour_state=None,
        provenance_history=(),
        status=_normalize_replanning_status(status),
        nodes=tuple(nodes),  # type: ignore[arg-type]
        is_cancelled=False,
        cancellation_reason=None,
        schema_version=SCHEMA_VERSION,
    )


def request_user_plan_change(
    state: LessonReplanningState,
    reason: str,
    new_target_id: UUID | str | None = None,
    new_path: Sequence[UUID | str] | None = None,
    new_nodes: Sequence[ReplanningConceptNode | Mapping[str, Any]] = (),
    source_provenance: Sequence[SourceProvenance | Mapping[str, Any]] = (),
    new_current_node_id: UUID | str | None = None,
    created_at_utc: str | None = None,
) -> LessonReplanningState:
    """Execute a user-requested plan change (Trigger: ReplanningTrigger.USER_REQUEST).

    Strictly preserves completed nodes, verified evidence, artifact references, and the
    return path to the original target. Monotonically increments plan_version and appends
    a versioned provenance audit record.
    """
    if type(state) is not LessonReplanningState:
        raise LessonReplanningValidationError()

    clean_reason = _validate_bounded_str(
        reason,
        min_len=MIN_REASON_CHARS,
        max_len=MAX_REASON_CHARS,
        allow_newlines=True,
    )

    tgt_id = (
        _validate_exact_uuid(new_target_id)
        if new_target_id is not None
        else state.current_target_id
    )

    clean_curr_path: tuple[UUID, ...]
    if new_path is not None:
        if not isinstance(new_path, (tuple, list)):
            raise LessonReplanningValidationError()
        if not (MIN_PATH_NODES <= len(new_path) <= MAX_PATH_NODES):
            raise LessonReplanningValidationError()

        temp_path: list[UUID] = []
        seen_path: set[UUID] = set()
        for nid in new_path:
            norm_nid = _validate_exact_uuid(nid)
            if norm_nid in seen_path:
                raise LessonReplanningValidationError()
            seen_path.add(norm_nid)
            temp_path.append(norm_nid)

        if tgt_id not in seen_path:
            raise LessonReplanningValidationError()

        clean_curr_path = tuple(temp_path)
    else:
        if tgt_id != state.current_target_id:
            # Target change requires specifying the new path leading to it
            raise LessonReplanningValidationError()
        clean_curr_path = state.current_path

    # Clean source provenance
    if not isinstance(source_provenance, (tuple, list)):
        raise LessonReplanningValidationError()
    if len(source_provenance) > MAX_SOURCE_PROVENANCE_PER_CHANGE:
        raise LessonReplanningValidationError()

    clean_prov: list[SourceProvenance] = []
    for p in source_provenance:
        if type(p) is SourceProvenance:
            clean_prov.append(p)
        elif isinstance(p, (dict, Mapping)):
            clean_prov.append(SourceProvenance.from_dict(p))
        else:
            raise LessonReplanningValidationError()

    # Determine new current_node_id
    curr_node = None
    if new_current_node_id is not None:
        curr_node = _validate_exact_uuid(new_current_node_id)
        if curr_node not in clean_curr_path:
            raise LessonReplanningValidationError()
    else:
        completed_set = set(state.completed_node_ids)
        for nid in clean_curr_path:
            if nid not in completed_set:
                curr_node = nid
                break
        if curr_node is None:
            curr_node = clean_curr_path[-1]

    # Merge nodes
    merged_nodes = list(state.nodes)
    seen_node_ids = {n.id for n in merged_nodes}
    for n in new_nodes:
        n_obj: ReplanningConceptNode
        if type(n) is ReplanningConceptNode:
            n_obj = n
        elif isinstance(n, (dict, Mapping)):
            n_obj = ReplanningConceptNode.from_dict(
                n, expected_owner_id=state.owner_id
            )
        else:
            raise LessonReplanningValidationError()

        if n_obj.id not in seen_node_ids:
            seen_node_ids.add(n_obj.id)
            merged_nodes.append(n_obj)

    new_version = state.plan_version + 1
    ts_str = (
        clean_ts
        if (
            created_at_utc is not None
            and (
                clean_ts := _validate_bounded_str(
                    created_at_utc, min_len=1, max_len=64, allow_newlines=False
                )
            )
        )
        else datetime.now(timezone.utc).isoformat()
    )

    prov_record = ReplanningProvenanceRecord(
        record_id=uuid4(),
        plan_version=new_version,
        trigger=ReplanningTrigger.USER_REQUEST.value,
        reason=clean_reason,
        source_provenance=tuple(clean_prov),
        previous_target_id=state.current_target_id,
        new_target_id=tgt_id,
        previous_path=state.current_path,
        new_path=clean_curr_path,
        detour_id=state.detour_state.detour_id
        if state.detour_state is not None
        else None,
        created_at_utc=ts_str,
    )

    new_ckpt = ProgressCheckpoint(
        checkpoint_id=uuid4(),
        owner_id=state.owner_id,
        plan_id=state.plan_id,
        current_node_id=curr_node,
        completed_node_ids=state.completed_node_ids,
        plan_version=new_version,
        step_index=len(state.completed_node_ids),
        created_at_utc=ts_str,
    )

    # If detour was active, user requested plan change supersedes detour
    new_detour = None
    if state.detour_state is not None and state.detour_state.is_active:
        new_detour = replace(state.detour_state, status=DetourStatus.CANCELLED)

    return replace(
        state,
        current_target_id=tgt_id,
        current_path=clean_curr_path,
        plan_version=new_version,
        current_node_id=curr_node,
        checkpoint=new_ckpt,
        detour_state=new_detour,
        provenance_history=(*state.provenance_history, prov_record),
        status=ReplanningStatus.ACTIVE,
        nodes=tuple(merged_nodes),
    )


def insert_prerequisite_detour(
    state: LessonReplanningState,
    detour_nodes: Sequence[UUID | str],
    detour_reason: str,
    source_provenance: Sequence[SourceProvenance | Mapping[str, Any]],
    trigger_node_id: UUID | str | None = None,
    return_node_id: UUID | str | None = None,
    new_nodes: Sequence[ReplanningConceptNode | Mapping[str, Any]] = (),
    created_at_utc: str | None = None,
) -> LessonReplanningState:
    """Insert a bounded prerequisite detour (Trigger: ReplanningTrigger.KNOWLEDGE_GAP).

    Validates prerequisite detour nodes, binds them before the trigger/return node,
    grounds the detour with verified source provenance records, and establishes a
    deterministic return path to resume the original lesson plan.
    """
    if type(state) is not LessonReplanningState:
        raise LessonReplanningValidationError()

    if state.detour_state is not None and state.detour_state.is_active:
        # Cannot insert nested detour while an active detour is unresolved
        raise LessonReplanningValidationError()

    clean_reason = _validate_bounded_str(
        detour_reason,
        min_len=MIN_REASON_CHARS,
        max_len=MAX_REASON_CHARS,
        allow_newlines=True,
    )

    # Detour nodes validation
    if not isinstance(detour_nodes, (tuple, list)):
        raise LessonReplanningValidationError()
    if not (MIN_DETOUR_NODES <= len(detour_nodes) <= MAX_DETOUR_NODES):
        raise LessonReplanningValidationError()

    clean_detour_nodes: list[UUID] = []
    seen_detour_nodes: set[UUID] = set()
    completed_set = set(state.completed_node_ids)

    for nid in detour_nodes:
        norm_nid = _validate_exact_uuid(nid)
        if norm_nid in seen_detour_nodes:
            raise LessonReplanningValidationError()
        if norm_nid in completed_set:
            # Cannot detour into an already completed concept node
            raise LessonReplanningValidationError()
        seen_detour_nodes.add(norm_nid)
        clean_detour_nodes.append(norm_nid)

    # Source provenance validation (must have at least one record grounding the detour)
    if not isinstance(source_provenance, (tuple, list)):
        raise LessonReplanningValidationError()
    if not (
        1 <= len(source_provenance) <= MAX_SOURCE_PROVENANCE_PER_CHANGE
    ):
        raise LessonReplanningValidationError()

    clean_prov: list[SourceProvenance] = []
    for p in source_provenance:
        if type(p) is SourceProvenance:
            clean_prov.append(p)
        elif isinstance(p, (dict, Mapping)):
            clean_prov.append(SourceProvenance.from_dict(p))
        else:
            raise LessonReplanningValidationError()

    # Determine trigger and return node
    trig_node = (
        _validate_exact_uuid(trigger_node_id)
        if trigger_node_id is not None
        else state.current_node_id
    )
    if trig_node is None or trig_node not in state.current_path:
        raise LessonReplanningValidationError()

    ret_node = (
        _validate_exact_uuid(return_node_id)
        if return_node_id is not None
        else trig_node
    )
    if ret_node not in state.current_path:
        raise LessonReplanningValidationError()

    # Splice detour nodes into current_path before trigger node
    trig_idx = state.current_path.index(trig_node)
    path_prefix = state.current_path[:trig_idx]
    path_suffix = state.current_path[trig_idx:]

    spliced_path = (*path_prefix, *clean_detour_nodes, *path_suffix)
    if len(spliced_path) > MAX_PATH_NODES:
        raise LessonReplanningValidationError()

    # Detour cursor begins at first detour concept
    detour_cursor = clean_detour_nodes[0]
    detour_id = uuid4()

    detour_obj = DetourState(
        detour_id=detour_id,
        owner_id=state.owner_id,
        trigger_node_id=trig_node,
        detour_nodes=tuple(clean_detour_nodes),
        return_node_id=ret_node,
        detour_reason=clean_reason,
        source_provenance=tuple(clean_prov),
        status=DetourStatus.ACTIVE,
        completed_detour_node_ids=(),
    )

    # Merge concept node definitions
    merged_nodes = list(state.nodes)
    seen_node_ids = {n.id for n in merged_nodes}
    for n in new_nodes:
        n_obj: ReplanningConceptNode
        if type(n) is ReplanningConceptNode:
            n_obj = n
        elif isinstance(n, (dict, Mapping)):
            n_obj = ReplanningConceptNode.from_dict(
                n, expected_owner_id=state.owner_id
            )
        else:
            raise LessonReplanningValidationError()

        if n_obj.id not in seen_node_ids:
            seen_node_ids.add(n_obj.id)
            merged_nodes.append(n_obj)

    new_version = state.plan_version + 1
    ts_str = (
        clean_ts
        if (
            created_at_utc is not None
            and (
                clean_ts := _validate_bounded_str(
                    created_at_utc, min_len=1, max_len=64, allow_newlines=False
                )
            )
        )
        else datetime.now(timezone.utc).isoformat()
    )

    prov_record = ReplanningProvenanceRecord(
        record_id=uuid4(),
        plan_version=new_version,
        trigger=ReplanningTrigger.KNOWLEDGE_GAP.value,
        reason=clean_reason,
        source_provenance=tuple(clean_prov),
        previous_target_id=state.current_target_id,
        new_target_id=state.current_target_id,
        previous_path=state.current_path,
        new_path=spliced_path,
        detour_id=detour_id,
        created_at_utc=ts_str,
    )

    new_ckpt = ProgressCheckpoint(
        checkpoint_id=uuid4(),
        owner_id=state.owner_id,
        plan_id=state.plan_id,
        current_node_id=detour_cursor,
        completed_node_ids=state.completed_node_ids,
        plan_version=new_version,
        step_index=len(state.completed_node_ids),
        created_at_utc=ts_str,
    )

    return replace(
        state,
        current_path=spliced_path,
        plan_version=new_version,
        current_node_id=detour_cursor,
        checkpoint=new_ckpt,
        detour_state=detour_obj,
        provenance_history=(*state.provenance_history, prov_record),
        status=ReplanningStatus.IN_DETOUR,
        nodes=tuple(merged_nodes),
    )


def complete_detour_node(
    state: LessonReplanningState,
    node_id: UUID | str,
    evidence: CompletedNodeEvidence | Mapping[str, Any],
    artifact_references: Sequence[ArtifactReference | Mapping[str, Any]] = (),
) -> LessonReplanningState:
    """Record mastery of one detour node with verified sound evidence.

    "No unsourced mastery": Evidence must be sound (is_sound=True) and match the node.
    Advances detour cursor to the next detour concept or to the return node.
    """
    if type(state) is not LessonReplanningState:
        raise LessonReplanningValidationError()

    if state.detour_state is None or not state.detour_state.is_active:
        raise LessonReplanningValidationError()

    norm_node = _validate_exact_uuid(node_id)
    if norm_node not in state.detour_state.detour_nodes:
        raise LessonReplanningValidationError()

    if norm_node in state.detour_state.completed_detour_node_ids:
        # Node already completed
        raise LessonReplanningValidationError()

    # Validate evidence
    ev_obj: CompletedNodeEvidence
    if type(evidence) is CompletedNodeEvidence:
        ev_obj = evidence
    elif isinstance(evidence, (dict, Mapping)):
        ev_obj = CompletedNodeEvidence.from_dict(
            evidence, expected_owner_id=state.owner_id
        )
    else:
        raise LessonReplanningValidationError()

    if ev_obj.owner_id != state.owner_id or ev_obj.node_id != norm_node:
        raise LessonReplanningValidationError()
    if not ev_obj.is_sound:
        raise LessonReplanningValidationError()

    # Validate artifacts
    clean_artifacts: list[ArtifactReference] = []
    for a in artifact_references:
        art_obj: ArtifactReference
        if type(a) is ArtifactReference:
            art_obj = a
        elif isinstance(a, (dict, Mapping)):
            art_obj = ArtifactReference.from_dict(
                a, expected_owner_id=state.owner_id
            )
        else:
            raise LessonReplanningValidationError()

        if art_obj.owner_id != state.owner_id:
            raise LessonReplanningValidationError()
        clean_artifacts.append(art_obj)

    new_comp_detour = (*state.detour_state.completed_detour_node_ids, norm_node)
    new_detour = replace(
        state.detour_state,
        completed_detour_node_ids=new_comp_detour,
    )

    new_completed = (*state.completed_node_ids, norm_node)
    new_ev = (*state.evidence_references, ev_obj)
    new_art = (*state.artifact_references, *clean_artifacts)

    # Next cursor
    next_node = None
    for dn in state.detour_state.detour_nodes:
        if dn not in new_comp_detour:
            next_node = dn
            break
    if next_node is None:
        # All detour nodes mastered; cursor ready at return node
        next_node = state.detour_state.return_node_id

    new_ckpt = ProgressCheckpoint(
        checkpoint_id=uuid4(),
        owner_id=state.owner_id,
        plan_id=state.plan_id,
        current_node_id=next_node,
        completed_node_ids=new_completed,
        plan_version=state.plan_version,
        step_index=len(new_completed),
        created_at_utc=datetime.now(timezone.utc).isoformat(),
    )

    return replace(
        state,
        completed_node_ids=new_completed,
        evidence_references=new_ev,
        artifact_references=new_art,
        current_node_id=next_node,
        checkpoint=new_ckpt,
        detour_state=new_detour,
    )


def complete_detour(
    state: LessonReplanningState,
    reason: str = "Prerequisite detour completed successfully",
    created_at_utc: str | None = None,
) -> LessonReplanningState:
    """Conclude an active detour and deterministically resume the original lesson path.

    Verifies all detour nodes have been mastered with sound evidence. Restores
    progression cursor to the return node, updates detour status to COMPLETED,
    and transitions state status to RESUMED.
    """
    if type(state) is not LessonReplanningState:
        raise LessonReplanningValidationError()

    if state.detour_state is None or not state.detour_state.is_active:
        raise LessonReplanningValidationError()

    # All detour nodes must be completed
    completed_detour = set(state.detour_state.completed_detour_node_ids)
    if not set(state.detour_state.detour_nodes).issubset(completed_detour):
        raise LessonReplanningValidationError()

    clean_reason = _validate_bounded_str(
        reason,
        min_len=MIN_REASON_CHARS,
        max_len=MAX_REASON_CHARS,
        allow_newlines=True,
    )

    resumed_detour = replace(state.detour_state, status=DetourStatus.COMPLETED)

    # Deterministically return to original path at return node
    ret_node = state.detour_state.return_node_id
    completed_set = set(state.completed_node_ids)

    # Reconstruct clean resumed path toward original target:
    # Completed nodes + uncompleted suffix of original path starting at return node
    ret_idx = state.original_path.index(ret_node)
    original_suffix = state.original_path[ret_idx:]

    # Remove detour nodes from current_path, preserving remaining original path
    detour_nodes_set = set(state.detour_state.detour_nodes)
    resumed_path_list = [
        nid for nid in state.current_path if nid not in detour_nodes_set
    ]
    if not resumed_path_list or state.current_target_id not in resumed_path_list:
        resumed_path_list = list(state.original_path)

    new_version = state.plan_version + 1
    ts_str = (
        clean_ts
        if (
            created_at_utc is not None
            and (
                clean_ts := _validate_bounded_str(
                    created_at_utc, min_len=1, max_len=64, allow_newlines=False
                )
            )
        )
        else datetime.now(timezone.utc).isoformat()
    )

    prov_record = ReplanningProvenanceRecord(
        record_id=uuid4(),
        plan_version=new_version,
        trigger=ReplanningTrigger.KNOWLEDGE_GAP.value,
        reason=clean_reason,
        source_provenance=state.detour_state.source_provenance,
        previous_target_id=state.current_target_id,
        new_target_id=state.current_target_id,
        previous_path=state.current_path,
        new_path=tuple(resumed_path_list),
        detour_id=state.detour_state.detour_id,
        created_at_utc=ts_str,
    )

    new_ckpt = ProgressCheckpoint(
        checkpoint_id=uuid4(),
        owner_id=state.owner_id,
        plan_id=state.plan_id,
        current_node_id=ret_node,
        completed_node_ids=state.completed_node_ids,
        plan_version=new_version,
        step_index=len(state.completed_node_ids),
        created_at_utc=ts_str,
    )

    return replace(
        state,
        current_path=tuple(resumed_path_list),
        plan_version=new_version,
        current_node_id=ret_node,
        checkpoint=new_ckpt,
        detour_state=resumed_detour,
        provenance_history=(*state.provenance_history, prov_record),
        status=ReplanningStatus.RESUMED,
    )


def cancel_detour(
    state: LessonReplanningState,
    reason: str = "Prerequisite detour cancelled",
    created_at_utc: str | None = None,
) -> LessonReplanningState:
    """Cancel an active detour and deterministically return to the original lesson path.

    Preserves all progress and evidence completed prior to and during the detour.
    Restores cursor to the return node and marks detour status as CANCELLED.
    """
    if type(state) is not LessonReplanningState:
        raise LessonReplanningValidationError()

    if state.detour_state is None or not state.detour_state.is_active:
        raise LessonReplanningValidationError()

    clean_reason = _validate_bounded_str(
        reason,
        min_len=MIN_REASON_CHARS,
        max_len=MAX_REASON_CHARS,
        allow_newlines=True,
    )

    cancelled_detour = replace(state.detour_state, status=DetourStatus.CANCELLED)

    # Detour nodes removed from current_path
    detour_nodes_set = set(state.detour_state.detour_nodes)
    resumed_path_list = [
        nid for nid in state.current_path if nid not in detour_nodes_set
    ]
    if not resumed_path_list or state.current_target_id not in resumed_path_list:
        resumed_path_list = list(state.original_path)

    ret_node = state.detour_state.return_node_id

    new_version = state.plan_version + 1
    ts_str = (
        clean_ts
        if (
            created_at_utc is not None
            and (
                clean_ts := _validate_bounded_str(
                    created_at_utc, min_len=1, max_len=64, allow_newlines=False
                )
            )
        )
        else datetime.now(timezone.utc).isoformat()
    )

    prov_record = ReplanningProvenanceRecord(
        record_id=uuid4(),
        plan_version=new_version,
        trigger=ReplanningTrigger.KNOWLEDGE_GAP.value,
        reason=clean_reason,
        source_provenance=state.detour_state.source_provenance,
        previous_target_id=state.current_target_id,
        new_target_id=state.current_target_id,
        previous_path=state.current_path,
        new_path=tuple(resumed_path_list),
        detour_id=state.detour_state.detour_id,
        created_at_utc=ts_str,
    )

    new_ckpt = ProgressCheckpoint(
        checkpoint_id=uuid4(),
        owner_id=state.owner_id,
        plan_id=state.plan_id,
        current_node_id=ret_node,
        completed_node_ids=state.completed_node_ids,
        plan_version=new_version,
        step_index=len(state.completed_node_ids),
        created_at_utc=ts_str,
    )

    return replace(
        state,
        current_path=tuple(resumed_path_list),
        plan_version=new_version,
        current_node_id=ret_node,
        checkpoint=new_ckpt,
        detour_state=cancelled_detour,
        provenance_history=(*state.provenance_history, prov_record),
        status=ReplanningStatus.RESUMED,
    )


def record_node_completion(
    state: LessonReplanningState,
    node_id: UUID | str,
    evidence: CompletedNodeEvidence | Mapping[str, Any],
    artifact_references: Sequence[ArtifactReference | Mapping[str, Any]] = (),
) -> LessonReplanningState:
    """Record mastery of a regular planned concept node with verified sound evidence.

    "No unsourced mastery": Evidence must be verified and sound (is_sound=True).
    If the target concept is mastered and all nodes completed, transitions state
    status to COMPLETED.
    """
    if type(state) is not LessonReplanningState:
        raise LessonReplanningValidationError()

    norm_node = _validate_exact_uuid(node_id)
    if norm_node not in state.current_path:
        raise LessonReplanningValidationError()

    if norm_node in state.completed_node_ids:
        # Already completed
        raise LessonReplanningValidationError()

    # Validate evidence
    ev_obj: CompletedNodeEvidence
    if type(evidence) is CompletedNodeEvidence:
        ev_obj = evidence
    elif isinstance(evidence, (dict, Mapping)):
        ev_obj = CompletedNodeEvidence.from_dict(
            evidence, expected_owner_id=state.owner_id
        )
    else:
        raise LessonReplanningValidationError()

    if ev_obj.owner_id != state.owner_id or ev_obj.node_id != norm_node:
        raise LessonReplanningValidationError()
    if not ev_obj.is_sound:
        raise LessonReplanningValidationError()

    # Validate artifacts
    clean_artifacts: list[ArtifactReference] = []
    for a in artifact_references:
        art_obj: ArtifactReference
        if type(a) is ArtifactReference:
            art_obj = a
        elif isinstance(a, (dict, Mapping)):
            art_obj = ArtifactReference.from_dict(
                a, expected_owner_id=state.owner_id
            )
        else:
            raise LessonReplanningValidationError()

        if art_obj.owner_id != state.owner_id:
            raise LessonReplanningValidationError()
        clean_artifacts.append(art_obj)

    new_completed = (*state.completed_node_ids, norm_node)
    new_ev = (*state.evidence_references, ev_obj)
    new_art = (*state.artifact_references, *clean_artifacts)

    # Next cursor
    completed_set = set(new_completed)
    next_node = None
    for nid in state.current_path:
        if nid not in completed_set:
            next_node = nid
            break

    new_status = state.status
    if next_node is None and state.current_target_id in completed_set:
        new_status = ReplanningStatus.COMPLETED

    new_ckpt = ProgressCheckpoint(
        checkpoint_id=uuid4(),
        owner_id=state.owner_id,
        plan_id=state.plan_id,
        current_node_id=next_node,
        completed_node_ids=new_completed,
        plan_version=state.plan_version,
        step_index=len(new_completed),
        created_at_utc=datetime.now(timezone.utc).isoformat(),
    )

    return replace(
        state,
        completed_node_ids=new_completed,
        evidence_references=new_ev,
        artifact_references=new_art,
        current_node_id=next_node,
        checkpoint=new_ckpt,
        status=new_status,
    )


def cancel_plan(
    state: LessonReplanningState,
    reason: str = "Lesson plan cancelled",
    created_at_utc: str | None = None,
) -> LessonReplanningState:
    """Cooperatively cancel lesson plan execution.

    Preserves all completed nodes, evidence, and artifacts ("no data loss").
    Monotonically increments plan_version and marks plan status as CANCELLED.
    """
    if type(state) is not LessonReplanningState:
        raise LessonReplanningValidationError()

    clean_reason = _validate_bounded_str(
        reason,
        min_len=MIN_REASON_CHARS,
        max_len=MAX_REASON_CHARS,
        allow_newlines=True,
    )

    new_version = state.plan_version + 1
    ts_str = (
        clean_ts
        if (
            created_at_utc is not None
            and (
                clean_ts := _validate_bounded_str(
                    created_at_utc, min_len=1, max_len=64, allow_newlines=False
                )
            )
        )
        else datetime.now(timezone.utc).isoformat()
    )

    prov_record = ReplanningProvenanceRecord(
        record_id=uuid4(),
        plan_version=new_version,
        trigger=ReplanningTrigger.USER_REQUEST.value,
        reason=clean_reason,
        source_provenance=(),
        previous_target_id=state.current_target_id,
        new_target_id=state.current_target_id,
        previous_path=state.current_path,
        new_path=state.current_path,
        detour_id=state.detour_state.detour_id
        if state.detour_state is not None
        else None,
        created_at_utc=ts_str,
    )

    new_detour = None
    if state.detour_state is not None and state.detour_state.is_active:
        new_detour = replace(state.detour_state, status=DetourStatus.CANCELLED)
    else:
        new_detour = state.detour_state

    new_ckpt = ProgressCheckpoint(
        checkpoint_id=uuid4(),
        owner_id=state.owner_id,
        plan_id=state.plan_id,
        current_node_id=state.current_node_id,
        completed_node_ids=state.completed_node_ids,
        plan_version=new_version,
        step_index=len(state.completed_node_ids),
        created_at_utc=ts_str,
    )

    return replace(
        state,
        plan_version=new_version,
        checkpoint=new_ckpt,
        detour_state=new_detour,
        provenance_history=(*state.provenance_history, prov_record),
        status=ReplanningStatus.CANCELLED,
        is_cancelled=True,
        cancellation_reason=clean_reason,
    )


def resume_plan(
    state: LessonReplanningState,
    reason: str = "Resumed lesson plan",
    created_at_utc: str | None = None,
) -> LessonReplanningState:
    """Deterministically resume a paused or cancelled lesson plan.

    Restores execution status from the latest valid progression checkpoint.
    """
    if type(state) is not LessonReplanningState:
        raise LessonReplanningValidationError()

    clean_reason = _validate_bounded_str(
        reason,
        min_len=MIN_REASON_CHARS,
        max_len=MAX_REASON_CHARS,
        allow_newlines=True,
    )

    new_status = (
        ReplanningStatus.IN_DETOUR
        if (state.detour_state is not None and state.detour_state.is_active)
        else ReplanningStatus.ACTIVE
    )

    new_version = state.plan_version + 1
    ts_str = (
        clean_ts
        if (
            created_at_utc is not None
            and (
                clean_ts := _validate_bounded_str(
                    created_at_utc, min_len=1, max_len=64, allow_newlines=False
                )
            )
        )
        else datetime.now(timezone.utc).isoformat()
    )

    prov_record = ReplanningProvenanceRecord(
        record_id=uuid4(),
        plan_version=new_version,
        trigger=ReplanningTrigger.USER_REQUEST.value,
        reason=clean_reason,
        source_provenance=(),
        previous_target_id=state.current_target_id,
        new_target_id=state.current_target_id,
        previous_path=state.current_path,
        new_path=state.current_path,
        detour_id=state.detour_state.detour_id
        if state.detour_state is not None
        else None,
        created_at_utc=ts_str,
    )

    new_ckpt = ProgressCheckpoint(
        checkpoint_id=uuid4(),
        owner_id=state.owner_id,
        plan_id=state.plan_id,
        current_node_id=state.current_node_id,
        completed_node_ids=state.completed_node_ids,
        plan_version=new_version,
        step_index=len(state.completed_node_ids),
        created_at_utc=ts_str,
    )

    return replace(
        state,
        plan_version=new_version,
        checkpoint=new_ckpt,
        provenance_history=(*state.provenance_history, prov_record),
        status=new_status,
        is_cancelled=False,
        cancellation_reason=None,
    )


def create_progress_checkpoint(
    state: LessonReplanningState,
    checkpoint_id: UUID | str | None = None,
    created_at_utc: str | None = None,
) -> ProgressCheckpoint:
    """Create a new immutable progress checkpoint from the current replanning state."""
    if type(state) is not LessonReplanningState:
        raise LessonReplanningValidationError()

    cid = _validate_exact_uuid(checkpoint_id) if checkpoint_id is not None else uuid4()
    ts_str = (
        clean_ts
        if (
            created_at_utc is not None
            and (
                clean_ts := _validate_bounded_str(
                    created_at_utc, min_len=1, max_len=64, allow_newlines=False
                )
            )
        )
        else datetime.now(timezone.utc).isoformat()
    )

    return ProgressCheckpoint(
        checkpoint_id=cid,
        owner_id=state.owner_id,
        plan_id=state.plan_id,
        current_node_id=state.current_node_id,
        completed_node_ids=state.completed_node_ids,
        plan_version=state.plan_version,
        step_index=len(state.completed_node_ids),
        created_at_utc=ts_str,
    )


def validate_replanning_state(state: LessonReplanningState) -> None:
    """Validate consistency, security, and invariants of a LessonReplanningState."""
    if type(state) is not LessonReplanningState:
        raise LessonReplanningValidationError()
    # Post-init guarantees all constraints, bounds, types, and security are satisfied.


def serialize_replanning_state(state: LessonReplanningState) -> str:
    """Serialize lesson replanning state to canonical JSON string with sorted keys."""
    if type(state) is not LessonReplanningState:
        raise LessonReplanningValidationError()
    return state.to_json()


# Python 3.12's generated frozen-slots __setattr__ raises TypeError rather
# than FrozenInstanceError for unknown attributes. Keep the DTO contract
# stable across supported Python versions with an explicit frozen guard.
def _replanning_dto_setattr(self: object, name: str, value: object) -> None:
    raise FrozenInstanceError(f"cannot assign to field '{name}'")


for _replanning_dto_type in (
    ReplanningConceptNode,
    SourceProvenance,
    CompletedNodeEvidence,
    ArtifactReference,
    ProgressCheckpoint,
    DetourState,
    ReplanningProvenanceRecord,
    LessonReplanningState,
):
    _replanning_dto_type.__setattr__ = _replanning_dto_setattr  # type: ignore[method-assign]


def deserialize_replanning_state(
    data: str | Mapping[str, Any],
    expected_owner_id: UUID | str | None = None,
) -> LessonReplanningState:
    """Deserialize lesson replanning state from JSON string or dictionary.

    Rejects unknown fields, enforces schema_version=1, and validates owner scope.
    """
    if isinstance(data, (dict, Mapping)) and not isinstance(data, bool):
        return LessonReplanningState.from_dict(
            data, expected_owner_id=expected_owner_id
        )
    if type(data) is str and not isinstance(data, bool):
        return LessonReplanningState.from_json(
            data, expected_owner_id=expected_owner_id
        )
    raise LessonReplanningValidationError()
