"""Pure bounded source-grounded teaching-session contract for one planned lesson node.

Architectural and safety boundaries:
1. Pure offline execution:
   Defines frozen, slotted immutable state DTOs and deterministic pure execution functions.
   Does not perform database queries/writes, HTTP routing, LLM/provider calls, subprocesses,
   filesystem I/O, background task scheduling, or persistence.
2. Server-bound owner identity & node binding:
   Owner identity (owner_id: UUID) is strictly validated against canonical lowercase 36-char
   UUID representations. Bool, int, float, and UUID subclasses are rejected. The teaching session
   is bound to exactly one planned node and its selected learner dimension focus. Cross-owner
   requests or mismatched node IDs are strictly rejected.
3. Untrusted passive text and security scanning:
   Titles, content, questions, learner answers, reasoning, citations, locators, and provenance
   are treated strictly as untrusted passive data strings. Executable code, shell commands,
   directory traversals, script tags, prompt-injection attacks, and executable URL schemes
   are rejected with TeachingSessionSecurityError.
4. Source-grounded instruction & explicit grounding pauses:
   A teacher turn must carry bounded source citations and provenance from approved retrieval
   results. Insufficient or contradictory evidence produces an explicit sources_needed or
   grounding_pause outcome and never an unsourced lesson.
5. Five qualitative learner dimensions & weak-dimension focus:
   Focuses instruction and assessment on the selected weak learner dimension:
   recognition, conceptual_intuition, formal_derivation, problem_solving, or retention.
6. Resumable typed provider failures & cancellation without fabrication:
   Provider errors and cancellations return typed, sanitized outcomes without fabricating
   hallucinatory content. The session cursor and history remain uncorrupted and resumable.
7. Diagnostic probe & quiz turn kinds with learner reasoning:
   Supports teaching, diagnostic probe, and assessment quiz turn kinds. MCQ and free-response
   formats preserve learner answers and learner reasoning / elaboration fields faithfully.
8. Deterministic versioned serialization & canary protection:
   Provides versioned (schema_version=1) serialization with strict unknown-field rejection.
   All DTO repr/str return constant redacted representations, and all exceptions suppress
   causes and return constant sanitized messages, never leaking caller parameters or canaries.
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

try:
    from saraswati_api.ai.agent_telemetry import (
        AgentTelemetry,
        normalize_telemetry,
    )
except ImportError:
    AgentTelemetry = None  # type: ignore[assignment, misc]
    normalize_telemetry = None  # type: ignore[assignment, misc]

try:
    from saraswati_api.source_retrieval import SourceCitation as _SourceCitation
except ImportError:
    _SourceCitation = None  # type: ignore[assignment, misc]

__all__ = [
    # Constants and Limits
    "DEFAULT_MAX_TURNS",
    "LEARNER_DIMENSIONS",
    "MAX_ANSWER_CHARS",
    "MAX_CITATION_ID_LEN",
    "MAX_CITATIONS_PER_TURN",
    "MAX_CONCEPT_KEY_CHARS",
    "MAX_CONTENT_CHARS",
    "MAX_LOCATOR_LEN",
    "MAX_MAX_TURNS",
    "MAX_MCQ_OPTIONS",
    "MAX_OPTION_CHARS",
    "MAX_PLANNED_NODES",
    "MAX_PROVENANCE_LEN",
    "MAX_QUESTION_CHARS",
    "MAX_REASONING_CHARS",
    "MAX_SOURCE_EXCERPT_CHARS",
    "MAX_SOURCE_ID_LEN",
    "MAX_TITLE_CHARS",
    "MIN_ANSWER_CHARS",
    "MIN_CITATIONS_PER_TEACHER_TURN",
    "MIN_CONTENT_CHARS",
    "MIN_MAX_TURNS",
    "MIN_MCQ_OPTIONS",
    "MIN_OPTION_CHARS",
    "MIN_PLANNED_NODES",
    "MIN_QUESTION_CHARS",
    "MIN_REASONING_CHARS",
    "MIN_TITLE_CHARS",
    "SCHEMA_VERSION",
    "TEACHING_SESSION_ERROR_MESSAGE",
    "TEACHING_SESSION_GROUNDING_ERROR_MESSAGE",
    "TEACHING_SESSION_PROVIDER_ERROR_MESSAGE",
    "TEACHING_SESSION_SECURITY_ERROR_MESSAGE",
    "TEACHING_SESSION_VALIDATION_ERROR_MESSAGE",
    # Enums
    "AssessmentFormat",
    "LearnerDimension",
    "SourceKind",
    "TeachingOutcomeStatus",
    "TeachingSessionStatus",
    "TeachingTurnKind",
    # Exceptions
    "TeachingSessionError",
    "TeachingSessionGroundingError",
    "TeachingSessionProviderError",
    "TeachingSessionSecurityError",
    "TeachingSessionValidationError",
    # DTOs
    "TeachingCitation",
    "TeachingSessionCheckpoint",
    "TeachingSessionRequest",
    "TeachingSessionState",
    "TeachingTurn",
    "TeachingTurnOutcome",
    # Pure Functions
    "create_checkpoint",
    "create_teaching_session",
    "deserialize_checkpoint",
    "deserialize_teaching_session",
    "execute_teaching_turn",
    "normalize_concept_key",
    "resume_teaching_session",
    "serialize_checkpoint",
    "serialize_teaching_session",
    "validate_teaching_session",
]

# =============================================================================
# Limits and Constants
# =============================================================================

SCHEMA_VERSION: Final[int] = 1

DEFAULT_MAX_TURNS: Final[int] = 20
MIN_MAX_TURNS: Final[int] = 1
MAX_MAX_TURNS: Final[int] = 100

MIN_TITLE_CHARS: Final[int] = 1
MAX_TITLE_CHARS: Final[int] = 256
MAX_CONCEPT_KEY_CHARS: Final[int] = 256

MIN_CONTENT_CHARS: Final[int] = 1
MAX_CONTENT_CHARS: Final[int] = 8192

MIN_QUESTION_CHARS: Final[int] = 1
MAX_QUESTION_CHARS: Final[int] = 2048

MIN_ANSWER_CHARS: Final[int] = 1
MAX_ANSWER_CHARS: Final[int] = 2048

MIN_REASONING_CHARS: Final[int] = 1
MAX_REASONING_CHARS: Final[int] = 4096

MIN_OPTION_CHARS: Final[int] = 1
MAX_OPTION_CHARS: Final[int] = 512
MIN_MCQ_OPTIONS: Final[int] = 2
MAX_MCQ_OPTIONS: Final[int] = 10

MIN_CITATIONS_PER_TEACHER_TURN: Final[int] = 1
MAX_CITATIONS_PER_TURN: Final[int] = 32

MAX_CITATION_ID_LEN: Final[int] = 512
MAX_SOURCE_ID_LEN: Final[int] = 512
MAX_LOCATOR_LEN: Final[int] = 1024
MAX_PROVENANCE_LEN: Final[int] = 1024
MAX_SOURCE_EXCERPT_CHARS: Final[int] = 8192

MIN_PLANNED_NODES: Final[int] = 1
MAX_PLANNED_NODES: Final[int] = 200

LEARNER_DIMENSIONS: Final[tuple[str, ...]] = (
    "recognition",
    "conceptual_intuition",
    "formal_derivation",
    "problem_solving",
    "retention",
)

TEACHING_SESSION_ERROR_MESSAGE: Final[str] = "Teaching session error"
TEACHING_SESSION_VALIDATION_ERROR_MESSAGE: Final[str] = (
    "Invalid teaching session request"
)
TEACHING_SESSION_SECURITY_ERROR_MESSAGE: Final[str] = (
    "Teaching session security policy violation"
)
TEACHING_SESSION_GROUNDING_ERROR_MESSAGE: Final[str] = (
    "Teaching session grounding error"
)
TEACHING_SESSION_PROVIDER_ERROR_MESSAGE: Final[str] = (
    "Teaching session provider error"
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

_OPPOSITE_PAIRS: Final[frozenset[frozenset[str]]] = frozenset(
    {
        frozenset({"true", "false"}),
        frozenset({"yes", "no"}),
        frozenset({"enabled", "disabled"}),
        frozenset({"active", "inactive"}),
        frozenset({"increase", "decrease"}),
        frozenset({"increased", "decreased"}),
        frozenset({"approved", "rejected"}),
        frozenset({"supported", "unsupported"}),
        frozenset({"valid", "invalid"}),
        frozenset({"present", "absent"}),
        frozenset({"success", "failure"}),
        frozenset({"succeeded", "failed"}),
        frozenset({"allow", "deny"}),
        frozenset({"allowed", "denied"}),
    }
)

# =============================================================================
# Deserialization Allowed Keys
# =============================================================================

_CITATION_ALLOWED_KEYS: Final[frozenset[str]] = frozenset(
    {
        "citation_id",
        "source_kind",
        "source_id",
        "locator",
        "text",
        "provenance",
        "untrusted",
        "is_approved",
    }
)

_TURN_ALLOWED_KEYS: Final[frozenset[str]] = frozenset(
    {
        "turn_id",
        "turn_number",
        "turn_kind",
        "content",
        "dimension_focus",
        "citations",
        "format",
        "mcq_options",
        "learner_answer",
        "learner_reasoning",
        "telemetry",
    }
)

_REQUEST_ALLOWED_KEYS: Final[frozenset[str]] = frozenset(
    {
        "owner_id",
        "node_id",
        "planned_node_sequence",
        "weak_dimension_focus",
        "turn_kind",
        "current_node_id",
        "plan_id",
        "citations",
        "retrieval_contradiction",
        "content_prompt",
        "assessment_format",
        "mcq_options",
        "learner_answer",
        "learner_reasoning",
        "provider_failure_code",
        "is_cancellation_requested",
    }
)

_OUTCOME_ALLOWED_KEYS: Final[frozenset[str]] = frozenset(
    {
        "status",
        "turn",
        "sources_needed",
        "grounding_paused",
        "contradiction_detected",
        "is_resumable",
        "error_code",
        "error_message",
        "telemetry",
    }
)

_SESSION_ALLOWED_KEYS: Final[frozenset[str]] = frozenset(
    {
        "session_id",
        "owner_id",
        "node_id",
        "concept_key",
        "title",
        "planned_node_sequence",
        "current_node_id",
        "weak_dimension_focus",
        "plan_id",
        "status",
        "turns",
        "max_turns",
        "schema_version",
    }
)

_CHECKPOINT_ALLOWED_KEYS: Final[frozenset[str]] = frozenset(
    {
        "checkpoint_id",
        "owner_id",
        "session_id",
        "node_id",
        "concept_key",
        "title",
        "planned_node_sequence",
        "current_node_id",
        "weak_dimension_focus",
        "status",
        "plan_id",
        "turns",
        "max_turns",
        "schema_version",
        "created_at_utc",
    }
)

# =============================================================================
# Closed Enums
# =============================================================================


class TeachingTurnKind(StrEnum):
    """Closed enumeration of teaching session turn kinds."""

    TEACHING = "teaching"
    PROBE = "probe"
    QUIZ = "quiz"


class TeachingOutcomeStatus(StrEnum):
    """Closed enumeration of turn execution outcome statuses."""

    COMPLETED = "completed"
    SOURCES_NEEDED = "sources_needed"
    GROUNDING_PAUSE = "grounding_pause"
    PROVIDER_FAILURE = "provider_failure"
    CANCELLED = "cancelled"


class TeachingSessionStatus(StrEnum):
    """Closed enumeration of teaching session life-cycle statuses."""

    ACTIVE = "active"
    PAUSED = "paused"
    COMPLETED = "completed"
    CANCELLED = "cancelled"
    FAILED = "failed"


class LearnerDimension(StrEnum):
    """Canonical qualitative learner dimensions."""

    RECOGNITION = "recognition"
    CONCEPTUAL_INTUITION = "conceptual_intuition"
    FORMAL_DERIVATION = "formal_derivation"
    PROBLEM_SOLVING = "problem_solving"
    RETENTION = "retention"


class AssessmentFormat(StrEnum):
    """Supported assessment presentation formats for probe and quiz turns."""

    MULTIPLE_CHOICE = "multiple_choice"
    FREE_RESPONSE = "free_response"


class SourceKind(StrEnum):
    """Supported source kinds for retrieval evidence."""

    DOCUMENT_CHUNKS = "document_chunks"
    WEB_EVIDENCE = "web_evidence"


# =============================================================================
# Exceptions
# =============================================================================


class TeachingSessionError(ValueError):
    """Base exception for teaching session operations.

    Enforces a constant sanitized error message and suppresses cause and context
    to prevent leaking parameters, untrusted text, or internal diagnostics.
    """

    _MESSAGE: Final[str] = TEACHING_SESSION_ERROR_MESSAGE

    def __init__(self, *args: object, **kwargs: object) -> None:
        super().__init__(self._MESSAGE)
        self.__cause__ = None
        self.__context__ = None
        self.__suppress_context__ = True

    def __str__(self) -> str:
        return self._MESSAGE

    def __repr__(self) -> str:
        return f"{self.__class__.__name__}({self._MESSAGE!r})"


class TeachingSessionValidationError(TeachingSessionError):
    """Raised when teaching session inputs, types, or bounds fail validation."""

    _MESSAGE: Final[str] = TEACHING_SESSION_VALIDATION_ERROR_MESSAGE


class TeachingSessionSecurityError(TeachingSessionValidationError):
    """Raised when unsafe executable code, shell injection, or prompt injection is detected."""

    _MESSAGE: Final[str] = TEACHING_SESSION_SECURITY_ERROR_MESSAGE


class TeachingSessionGroundingError(TeachingSessionError):
    """Raised when source citations or grounding requirements are violated."""

    _MESSAGE: Final[str] = TEACHING_SESSION_GROUNDING_ERROR_MESSAGE


class TeachingSessionProviderError(TeachingSessionError):
    """Raised when a typed provider execution failure occurs."""

    _MESSAGE: Final[str] = TEACHING_SESSION_PROVIDER_ERROR_MESSAGE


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
        raise TeachingSessionSecurityError()

    for pattern in _RE_PROMPT_INJECTIONS:
        if pattern.search(text):
            raise TeachingSessionSecurityError()


def _validate_exact_uuid(val: Any) -> UUID:
    """Validate exact UUID instance or canonical lowercase 36-char UUID string."""
    if type(val) is UUID and not isinstance(val, bool):
        val_str = str(val)
        if len(val_str) != 36 or not _CANONICAL_UUID_RE.fullmatch(val_str):
            raise TeachingSessionValidationError()
        return val

    if type(val) is str and not isinstance(val, bool):
        if len(val) != 36 or not _CANONICAL_UUID_RE.fullmatch(val):
            raise TeachingSessionValidationError()
        try:
            parsed = UUID(val)
            if str(parsed) != val:
                raise TeachingSessionValidationError()
            return parsed
        except Exception:
            raise TeachingSessionValidationError() from None

    raise TeachingSessionValidationError()


def _validate_strict_str(
    val: Any,
    *,
    min_len: int,
    max_len: int,
    allow_newlines: bool = True,
    allow_empty: bool = False,
) -> str:
    """Strictly validate exact str type, length bounds, control codes, and safety."""
    if type(val) is not str or isinstance(val, bool):
        raise TeachingSessionValidationError()
    length = len(val)
    if length == 0:
        if allow_empty and min_len == 0:
            return ""
        raise TeachingSessionValidationError()
    if length < min_len or length > max_len:
        raise TeachingSessionValidationError()
    if "\x00" in val:
        raise TeachingSessionValidationError()
    for ch in val:
        code = ord(ch)
        if (code < 0x20 and code not in (0x09, 0x0A, 0x0D)) or code == 0x7F:
            raise TeachingSessionValidationError()
        if 0xD800 <= code <= 0xDFFF:
            raise TeachingSessionValidationError()
        if not allow_newlines and code in (0x0A, 0x0D):
            raise TeachingSessionValidationError()
    if val.isspace():
        raise TeachingSessionValidationError()
    _check_safe_text(val)
    return val


def _validate_locator(val: Any) -> str:
    """Strictly validate citation locator text, preventing command or scheme injection."""
    cleaned = _validate_strict_str(
        val,
        min_len=1,
        max_len=MAX_LOCATOR_LEN,
        allow_newlines=False,
    )
    if re.search(r"(?i)^(javascript|vbscript|data|file):", cleaned.strip()):
        raise TeachingSessionSecurityError()
    if re.search(r"[`$]", cleaned):
        raise TeachingSessionSecurityError()
    return cleaned


def _validate_int_bound(val: Any, *, min_val: int, max_val: int) -> int:
    """Validate strict integer within bounds, strictly rejecting bool."""
    if type(val) is not int or isinstance(val, bool):
        raise TeachingSessionValidationError()
    if val < min_val or val > max_val:
        raise TeachingSessionValidationError()
    return val


def normalize_concept_key(text: str) -> str:
    """Deterministically derive a canonical concept key from concept title or topic.

    Converts to lowercase, strips leading/trailing whitespace, and collapses internal
    whitespace sequences to a single space.
    """
    if type(text) is not str or isinstance(text, bool):
        raise TeachingSessionValidationError()
    _check_safe_text(text)
    cleaned = " ".join(text.strip().split())
    if not cleaned or len(cleaned) > MAX_CONCEPT_KEY_CHARS:
        raise TeachingSessionValidationError()
    return cleaned.lower()


def _normalize_learner_dimension(val: Any) -> LearnerDimension:
    """Strictly normalize and validate learner dimension."""
    if type(val) is LearnerDimension:
        return val
    if type(val) is str and not isinstance(val, bool):
        try:
            return LearnerDimension(val)
        except ValueError:
            raise TeachingSessionValidationError() from None
    # Support instances from related modules
    if hasattr(val, "value") and type(getattr(val, "value")) is str:
        try:
            return LearnerDimension(getattr(val, "value"))
        except ValueError:
            raise TeachingSessionValidationError() from None
    raise TeachingSessionValidationError()


def _normalize_turn_kind(val: Any) -> TeachingTurnKind:
    """Strictly normalize and validate teaching turn kind."""
    if type(val) is TeachingTurnKind:
        return val
    if type(val) is str and not isinstance(val, bool):
        try:
            return TeachingTurnKind(val)
        except ValueError:
            raise TeachingSessionValidationError() from None
    raise TeachingSessionValidationError()


def _normalize_session_status(val: Any) -> TeachingSessionStatus:
    """Strictly normalize and validate teaching session status."""
    if type(val) is TeachingSessionStatus:
        return val
    if type(val) is str and not isinstance(val, bool):
        try:
            return TeachingSessionStatus(val)
        except ValueError:
            raise TeachingSessionValidationError() from None
    raise TeachingSessionValidationError()


def _normalize_outcome_status(val: Any) -> TeachingOutcomeStatus:
    """Strictly normalize and validate teaching outcome status."""
    if type(val) is TeachingOutcomeStatus:
        return val
    if type(val) is str and not isinstance(val, bool):
        try:
            return TeachingOutcomeStatus(val)
        except ValueError:
            raise TeachingSessionValidationError() from None
    raise TeachingSessionValidationError()


def _normalize_assessment_format(val: Any) -> AssessmentFormat:
    """Strictly normalize and validate assessment presentation format."""
    if type(val) is AssessmentFormat:
        return val
    if type(val) is str and not isinstance(val, bool):
        try:
            return AssessmentFormat(val)
        except ValueError:
            raise TeachingSessionValidationError() from None
    raise TeachingSessionValidationError()


def _normalize_source_kind(val: Any) -> SourceKind:
    """Strictly normalize and validate retrieval source kind."""
    if type(val) is SourceKind:
        return val
    if type(val) is str and not isinstance(val, bool):
        try:
            return SourceKind(val)
        except ValueError:
            raise TeachingSessionValidationError() from None
    if hasattr(val, "value") and type(getattr(val, "value")) is str:
        try:
            return SourceKind(getattr(val, "value"))
        except ValueError:
            raise TeachingSessionValidationError() from None
    raise TeachingSessionValidationError()


def _check_citation_contradictions(citations: Sequence[TeachingCitation]) -> bool:
    """Check for contradictory factual claims across citations using opposite pairs."""
    if len(citations) < 2:
        return False
    words_per_citation: list[set[str]] = []
    for c in citations:
        words = set(re.findall(r"\b\w+\b", c.text.lower()))
        words_per_citation.append(words)

    for i in range(len(words_per_citation)):
        for j in range(i + 1, len(words_per_citation)):
            w1 = words_per_citation[i]
            w2 = words_per_citation[j]
            for pair in _OPPOSITE_PAIRS:
                p_list = list(pair)
                if (p_list[0] in w1 and p_list[1] in w2) or (
                    p_list[1] in w1 and p_list[0] in w2
                ):
                    return True
    return False


# =============================================================================
# Data Transfer Objects
# =============================================================================


@dataclass(frozen=True, slots=True, repr=False)
class TeachingCitation:
    """Immutable bounded citation record from approved retrieval results."""

    citation_id: str
    source_kind: SourceKind
    source_id: str
    locator: str
    text: str
    provenance: str = ""
    untrusted: bool = True
    is_approved: bool = True

    def __post_init__(self) -> None:
        try:
            clean_cid = _validate_strict_str(
                self.citation_id,
                min_len=1,
                max_len=MAX_CITATION_ID_LEN,
                allow_newlines=False,
            )
            norm_kind = _normalize_source_kind(self.source_kind)
            clean_sid = _validate_strict_str(
                self.source_id,
                min_len=1,
                max_len=MAX_SOURCE_ID_LEN,
                allow_newlines=False,
            )
            clean_loc = _validate_locator(self.locator)
            clean_text = _validate_strict_str(
                self.text,
                min_len=1,
                max_len=MAX_SOURCE_EXCERPT_CHARS,
                allow_newlines=True,
            )
            clean_prov = _validate_strict_str(
                self.provenance,
                min_len=0,
                max_len=MAX_PROVENANCE_LEN,
                allow_newlines=False,
                allow_empty=True,
            )
            if type(self.untrusted) is not bool:
                raise TeachingSessionValidationError()
            if type(self.is_approved) is not bool:
                raise TeachingSessionValidationError()

            object.__setattr__(self, "citation_id", clean_cid)
            object.__setattr__(self, "source_kind", norm_kind)
            object.__setattr__(self, "source_id", clean_sid)
            object.__setattr__(self, "locator", clean_loc)
            object.__setattr__(self, "text", clean_text)
            object.__setattr__(self, "provenance", clean_prov)
            object.__setattr__(self, "untrusted", self.untrusted)
            object.__setattr__(self, "is_approved", self.is_approved)
        except TeachingSessionError:
            raise
        except Exception:
            raise TeachingSessionValidationError() from None

    def __repr__(self) -> str:
        return "TeachingCitation()"

    def __str__(self) -> str:
        return "TeachingCitation()"

    def to_dict(self) -> dict[str, Any]:
        """Convert citation to deterministic dictionary for serialization."""
        return {
            "citation_id": self.citation_id,
            "is_approved": self.is_approved,
            "locator": self.locator,
            "provenance": self.provenance,
            "source_id": self.source_id,
            "source_kind": self.source_kind.value,
            "text": self.text,
            "untrusted": self.untrusted,
        }

    def to_json(self) -> str:
        """Serialize citation to deterministic JSON string."""
        return json.dumps(self.to_dict(), sort_keys=True)

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> TeachingCitation:
        """Construct citation from dictionary, rejecting unknown fields."""
        if not isinstance(data, (dict, Mapping)) or isinstance(data, bool):
            raise TeachingSessionValidationError()
        extra = set(data.keys()) - _CITATION_ALLOWED_KEYS
        if extra:
            raise TeachingSessionValidationError()
        return cls(
            citation_id=data.get("citation_id"),  # type: ignore[arg-type]
            source_kind=data.get("source_kind"),  # type: ignore[arg-type]
            source_id=data.get("source_id"),  # type: ignore[arg-type]
            locator=data.get("locator"),  # type: ignore[arg-type]
            text=data.get("text"),  # type: ignore[arg-type]
            provenance=data.get("provenance", ""),
            untrusted=data.get("untrusted", True),
            is_approved=data.get("is_approved", True),
        )

    @classmethod
    def from_json(cls, json_str: str) -> TeachingCitation:
        """Construct citation from JSON string."""
        if type(json_str) is not str or isinstance(json_str, bool):
            raise TeachingSessionValidationError()
        try:
            data = json.loads(json_str)
        except Exception:
            raise TeachingSessionValidationError() from None
        return cls.from_dict(data)

    @classmethod
    def from_source_citation(cls, citation: Any) -> TeachingCitation:
        """Convert a source_retrieval SourceCitation into a TeachingCitation."""
        if not hasattr(citation, "citation_id") or not hasattr(citation, "locator"):
            raise TeachingSessionValidationError()
        source_kind = getattr(citation, "source_kind", SourceKind.DOCUMENT_CHUNKS)
        if hasattr(source_kind, "value"):
            source_kind = source_kind.value
        return cls(
            citation_id=getattr(citation, "citation_id"),
            source_kind=SourceKind(source_kind),
            source_id=getattr(citation, "source_id", "source-default"),
            locator=getattr(citation, "locator", ""),
            text=getattr(citation, "text", ""),
            provenance=getattr(citation, "provenance", ""),
            untrusted=bool(getattr(citation, "untrusted", True)),
            is_approved=True,
        )


@dataclass(frozen=True, slots=True, repr=False)
class TeachingTurn:
    """Immutable record of a completed teaching, probe, or quiz turn."""

    turn_id: UUID
    turn_number: int
    turn_kind: TeachingTurnKind
    content: str
    dimension_focus: LearnerDimension
    citations: tuple[TeachingCitation, ...] = ()
    format: AssessmentFormat | None = None
    mcq_options: tuple[str, ...] = ()
    learner_answer: str | None = None
    learner_reasoning: str | None = None
    telemetry: Any | None = None

    def __post_init__(self) -> None:
        try:
            norm_tid = _validate_exact_uuid(self.turn_id)
            norm_num = _validate_int_bound(
                self.turn_number, min_val=1, max_val=MAX_MAX_TURNS
            )
            norm_kind = _normalize_turn_kind(self.turn_kind)
            clean_content = _validate_strict_str(
                self.content,
                min_len=MIN_CONTENT_CHARS,
                max_len=MAX_CONTENT_CHARS,
                allow_newlines=True,
            )
            norm_dim = _normalize_learner_dimension(self.dimension_focus)

            if not isinstance(self.citations, (tuple, list)):
                raise TeachingSessionValidationError()
            if len(self.citations) > MAX_CITATIONS_PER_TURN:
                raise TeachingSessionValidationError()

            clean_citations: list[TeachingCitation] = []
            for c in self.citations:
                if type(c) is TeachingCitation:
                    clean_citations.append(c)
                elif isinstance(c, (dict, Mapping)):
                    clean_citations.append(TeachingCitation.from_dict(c))
                elif _SourceCitation is not None and isinstance(c, _SourceCitation):
                    clean_citations.append(TeachingCitation.from_source_citation(c))
                else:
                    raise TeachingSessionValidationError()

            # Teacher turn must carry at least one approved citation
            if norm_kind == TeachingTurnKind.TEACHING:
                if len(clean_citations) < MIN_CITATIONS_PER_TEACHER_TURN:
                    raise TeachingSessionGroundingError()
                if any(not cit.is_approved for cit in clean_citations):
                    raise TeachingSessionGroundingError()

            # Format and MCQ options validation
            norm_format = None
            clean_options: tuple[str, ...] = ()
            if norm_kind in (TeachingTurnKind.PROBE, TeachingTurnKind.QUIZ):
                if self.format is not None:
                    norm_format = _normalize_assessment_format(self.format)
                if norm_format == AssessmentFormat.MULTIPLE_CHOICE:
                    if not isinstance(self.mcq_options, (tuple, list)):
                        raise TeachingSessionValidationError()
                    if not (
                        MIN_MCQ_OPTIONS <= len(self.mcq_options) <= MAX_MCQ_OPTIONS
                    ):
                        raise TeachingSessionValidationError()
                    opts = [
                        _validate_strict_str(
                            opt,
                            min_len=MIN_OPTION_CHARS,
                            max_len=MAX_OPTION_CHARS,
                            allow_newlines=False,
                        )
                        for opt in self.mcq_options
                    ]
                    clean_options = tuple(opts)
                elif norm_format == AssessmentFormat.FREE_RESPONSE:
                    if self.mcq_options and len(self.mcq_options) > 0:
                        raise TeachingSessionValidationError()
            else:
                if self.format is not None:
                    raise TeachingSessionValidationError()
                if self.mcq_options and len(self.mcq_options) > 0:
                    raise TeachingSessionValidationError()

            # Learner answer and reasoning validation
            clean_answer = None
            if self.learner_answer is not None:
                clean_answer = _validate_strict_str(
                    self.learner_answer,
                    min_len=MIN_ANSWER_CHARS,
                    max_len=MAX_ANSWER_CHARS,
                    allow_newlines=True,
                )

            clean_reasoning = None
            if self.learner_reasoning is not None:
                clean_reasoning = _validate_strict_str(
                    self.learner_reasoning,
                    min_len=MIN_REASONING_CHARS,
                    max_len=MAX_REASONING_CHARS,
                    allow_newlines=True,
                )

            # Telemetry normalization
            norm_telemetry = None
            if self.telemetry is not None:
                if AgentTelemetry is not None and type(self.telemetry) is AgentTelemetry:
                    norm_telemetry = self.telemetry
                elif normalize_telemetry is not None and isinstance(
                    self.telemetry, (dict, Mapping)
                ):
                    norm_telemetry = normalize_telemetry(self.telemetry)
                elif isinstance(self.telemetry, (dict, Mapping)):
                    norm_telemetry = dict(self.telemetry)
                else:
                    raise TeachingSessionValidationError()

            object.__setattr__(self, "turn_id", norm_tid)
            object.__setattr__(self, "turn_number", norm_num)
            object.__setattr__(self, "turn_kind", norm_kind)
            object.__setattr__(self, "content", clean_content)
            object.__setattr__(self, "dimension_focus", norm_dim)
            object.__setattr__(self, "citations", tuple(clean_citations))
            object.__setattr__(self, "format", norm_format)
            object.__setattr__(self, "mcq_options", clean_options)
            object.__setattr__(self, "learner_answer", clean_answer)
            object.__setattr__(self, "learner_reasoning", clean_reasoning)
            object.__setattr__(self, "telemetry", norm_telemetry)
        except TeachingSessionError:
            raise
        except Exception:
            raise TeachingSessionValidationError() from None

    def __repr__(self) -> str:
        return "TeachingTurn()"

    def __str__(self) -> str:
        return "TeachingTurn()"

    def to_dict(self) -> dict[str, Any]:
        """Convert turn to deterministic dictionary for serialization."""
        telem_dict = None
        if self.telemetry is not None:
            if hasattr(self.telemetry, "to_dict"):
                telem_dict = self.telemetry.to_dict()
            elif isinstance(self.telemetry, dict):
                telem_dict = dict(self.telemetry)
        return {
            "citations": [c.to_dict() for c in self.citations],
            "content": self.content,
            "dimension_focus": self.dimension_focus.value,
            "format": self.format.value if self.format is not None else None,
            "learner_answer": self.learner_answer,
            "learner_reasoning": self.learner_reasoning,
            "mcq_options": list(self.mcq_options),
            "telemetry": telem_dict,
            "turn_id": str(self.turn_id),
            "turn_kind": self.turn_kind.value,
            "turn_number": self.turn_number,
        }

    def to_json(self) -> str:
        """Serialize turn to deterministic JSON string."""
        return json.dumps(self.to_dict(), sort_keys=True)

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> TeachingTurn:
        """Construct turn from dictionary, rejecting unknown fields."""
        if not isinstance(data, (dict, Mapping)) or isinstance(data, bool):
            raise TeachingSessionValidationError()
        extra = set(data.keys()) - _TURN_ALLOWED_KEYS
        if extra:
            raise TeachingSessionValidationError()

        citations_raw = data.get("citations", ())
        citations = tuple(
            TeachingCitation.from_dict(c) if isinstance(c, (dict, Mapping)) else c
            for c in citations_raw
        )
        return cls(
            turn_id=data.get("turn_id"),  # type: ignore[arg-type]
            turn_number=data.get("turn_number"),  # type: ignore[arg-type]
            turn_kind=data.get("turn_kind"),  # type: ignore[arg-type]
            content=data.get("content"),  # type: ignore[arg-type]
            dimension_focus=data.get("dimension_focus"),  # type: ignore[arg-type]
            citations=citations,
            format=data.get("format"),
            mcq_options=tuple(data.get("mcq_options", ())),
            learner_answer=data.get("learner_answer"),
            learner_reasoning=data.get("learner_reasoning"),
            telemetry=data.get("telemetry"),
        )

    @classmethod
    def from_json(cls, json_str: str) -> TeachingTurn:
        """Construct turn from JSON string."""
        if type(json_str) is not str or isinstance(json_str, bool):
            raise TeachingSessionValidationError()
        try:
            data = json.loads(json_str)
        except Exception:
            raise TeachingSessionValidationError() from None
        return cls.from_dict(data)


@dataclass(frozen=True, slots=True, repr=False)
class TeachingSessionRequest:
    """Immutable owner-scoped request to execute or advance a teaching session turn."""

    owner_id: UUID
    node_id: UUID
    planned_node_sequence: tuple[UUID, ...]
    weak_dimension_focus: LearnerDimension
    turn_kind: TeachingTurnKind
    current_node_id: UUID | None = None
    plan_id: UUID | None = None
    citations: tuple[TeachingCitation, ...] = ()
    retrieval_contradiction: bool = False
    content_prompt: str | None = None
    assessment_format: AssessmentFormat | None = None
    mcq_options: tuple[str, ...] = ()
    learner_answer: str | None = None
    learner_reasoning: str | None = None
    provider_failure_code: str | None = None
    is_cancellation_requested: bool = False

    def __post_init__(self) -> None:
        try:
            norm_owner = _validate_exact_uuid(self.owner_id)
            norm_node = _validate_exact_uuid(self.node_id)
            norm_curr = (
                _validate_exact_uuid(self.current_node_id)
                if self.current_node_id is not None
                else norm_node
            )
            if norm_curr != norm_node:
                raise TeachingSessionValidationError()

            norm_plan_id = (
                _validate_exact_uuid(self.plan_id)
                if self.plan_id is not None
                else None
            )

            if not isinstance(self.planned_node_sequence, (tuple, list)):
                raise TeachingSessionValidationError()
            if not (
                MIN_PLANNED_NODES
                <= len(self.planned_node_sequence)
                <= MAX_PLANNED_NODES
            ):
                raise TeachingSessionValidationError()

            clean_seq: list[UUID] = []
            seen_seq_ids: set[UUID] = set()
            for nid in self.planned_node_sequence:
                norm_nid = _validate_exact_uuid(nid)
                if norm_nid in seen_seq_ids:
                    raise TeachingSessionValidationError()
                seen_seq_ids.add(norm_nid)
                clean_seq.append(norm_nid)

            if norm_node not in seen_seq_ids:
                raise TeachingSessionValidationError()

            norm_dim = _normalize_learner_dimension(self.weak_dimension_focus)
            norm_kind = _normalize_turn_kind(self.turn_kind)

            if not isinstance(self.citations, (tuple, list)):
                raise TeachingSessionValidationError()
            if len(self.citations) > MAX_CITATIONS_PER_TURN:
                raise TeachingSessionValidationError()

            clean_citations: list[TeachingCitation] = []
            for c in self.citations:
                if type(c) is TeachingCitation:
                    clean_citations.append(c)
                elif isinstance(c, (dict, Mapping)):
                    clean_citations.append(TeachingCitation.from_dict(c))
                elif _SourceCitation is not None and isinstance(c, _SourceCitation):
                    clean_citations.append(TeachingCitation.from_source_citation(c))
                else:
                    raise TeachingSessionValidationError()

            if type(self.retrieval_contradiction) is not bool:
                raise TeachingSessionValidationError()

            clean_prompt = None
            if self.content_prompt is not None:
                clean_prompt = _validate_strict_str(
                    self.content_prompt,
                    min_len=MIN_CONTENT_CHARS,
                    max_len=MAX_CONTENT_CHARS,
                    allow_newlines=True,
                )

            norm_format = None
            clean_options: tuple[str, ...] = ()
            if norm_kind in (TeachingTurnKind.PROBE, TeachingTurnKind.QUIZ):
                if self.assessment_format is not None:
                    norm_format = _normalize_assessment_format(self.assessment_format)
                if norm_format == AssessmentFormat.MULTIPLE_CHOICE:
                    if not isinstance(self.mcq_options, (tuple, list)):
                        raise TeachingSessionValidationError()
                    if not (
                        MIN_MCQ_OPTIONS <= len(self.mcq_options) <= MAX_MCQ_OPTIONS
                    ):
                        raise TeachingSessionValidationError()
                    clean_options = tuple(
                        _validate_strict_str(
                            opt,
                            min_len=MIN_OPTION_CHARS,
                            max_len=MAX_OPTION_CHARS,
                            allow_newlines=False,
                        )
                        for opt in self.mcq_options
                    )
                elif norm_format == AssessmentFormat.FREE_RESPONSE:
                    if self.mcq_options and len(self.mcq_options) > 0:
                        raise TeachingSessionValidationError()
            else:
                if self.assessment_format is not None:
                    raise TeachingSessionValidationError()
                if self.mcq_options and len(self.mcq_options) > 0:
                    raise TeachingSessionValidationError()

            clean_answer = None
            if self.learner_answer is not None:
                clean_answer = _validate_strict_str(
                    self.learner_answer,
                    min_len=MIN_ANSWER_CHARS,
                    max_len=MAX_ANSWER_CHARS,
                    allow_newlines=True,
                )

            clean_reasoning = None
            if self.learner_reasoning is not None:
                clean_reasoning = _validate_strict_str(
                    self.learner_reasoning,
                    min_len=MIN_REASONING_CHARS,
                    max_len=MAX_REASONING_CHARS,
                    allow_newlines=True,
                )

            clean_pfc = None
            if self.provider_failure_code is not None:
                clean_pfc = _validate_strict_str(
                    self.provider_failure_code,
                    min_len=1,
                    max_len=128,
                    allow_newlines=False,
                )

            if type(self.is_cancellation_requested) is not bool:
                raise TeachingSessionValidationError()

            object.__setattr__(self, "owner_id", norm_owner)
            object.__setattr__(self, "node_id", norm_node)
            object.__setattr__(self, "current_node_id", norm_curr)
            object.__setattr__(self, "plan_id", norm_plan_id)
            object.__setattr__(self, "planned_node_sequence", tuple(clean_seq))
            object.__setattr__(self, "weak_dimension_focus", norm_dim)
            object.__setattr__(self, "turn_kind", norm_kind)
            object.__setattr__(self, "citations", tuple(clean_citations))
            object.__setattr__(
                self, "retrieval_contradiction", self.retrieval_contradiction
            )
            object.__setattr__(self, "content_prompt", clean_prompt)
            object.__setattr__(self, "assessment_format", norm_format)
            object.__setattr__(self, "mcq_options", clean_options)
            object.__setattr__(self, "learner_answer", clean_answer)
            object.__setattr__(self, "learner_reasoning", clean_reasoning)
            object.__setattr__(self, "provider_failure_code", clean_pfc)
            object.__setattr__(
                self, "is_cancellation_requested", self.is_cancellation_requested
            )
        except TeachingSessionError:
            raise
        except Exception:
            raise TeachingSessionValidationError() from None

    def __repr__(self) -> str:
        return "TeachingSessionRequest()"

    def __str__(self) -> str:
        return "TeachingSessionRequest()"

    def to_dict(self) -> dict[str, Any]:
        """Convert request to deterministic dictionary for serialization."""
        return {
            "assessment_format": self.assessment_format.value
            if self.assessment_format is not None
            else None,
            "citations": [c.to_dict() for c in self.citations],
            "content_prompt": self.content_prompt,
            "current_node_id": str(self.current_node_id)
            if self.current_node_id is not None
            else None,
            "is_cancellation_requested": self.is_cancellation_requested,
            "learner_answer": self.learner_answer,
            "learner_reasoning": self.learner_reasoning,
            "mcq_options": list(self.mcq_options),
            "node_id": str(self.node_id),
            "owner_id": str(self.owner_id),
            "plan_id": str(self.plan_id) if self.plan_id is not None else None,
            "planned_node_sequence": [str(nid) for nid in self.planned_node_sequence],
            "provider_failure_code": self.provider_failure_code,
            "retrieval_contradiction": self.retrieval_contradiction,
            "turn_kind": self.turn_kind.value,
            "weak_dimension_focus": self.weak_dimension_focus.value,
        }

    def to_json(self) -> str:
        """Serialize request to deterministic JSON string."""
        return json.dumps(self.to_dict(), sort_keys=True)

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> TeachingSessionRequest:
        """Construct request from dictionary, rejecting unknown fields."""
        if not isinstance(data, (dict, Mapping)) or isinstance(data, bool):
            raise TeachingSessionValidationError()
        extra = set(data.keys()) - _REQUEST_ALLOWED_KEYS
        if extra:
            raise TeachingSessionValidationError()

        citations_raw = data.get("citations", ())
        citations = tuple(
            TeachingCitation.from_dict(c) if isinstance(c, (dict, Mapping)) else c
            for c in citations_raw
        )
        return cls(
            owner_id=data.get("owner_id"),  # type: ignore[arg-type]
            node_id=data.get("node_id"),  # type: ignore[arg-type]
            planned_node_sequence=tuple(data.get("planned_node_sequence", ())),  # type: ignore[arg-type]
            weak_dimension_focus=data.get("weak_dimension_focus"),  # type: ignore[arg-type]
            turn_kind=data.get("turn_kind"),  # type: ignore[arg-type]
            current_node_id=data.get("current_node_id"),
            plan_id=data.get("plan_id"),
            citations=citations,
            retrieval_contradiction=data.get("retrieval_contradiction", False),
            content_prompt=data.get("content_prompt"),
            assessment_format=data.get("assessment_format"),
            mcq_options=tuple(data.get("mcq_options", ())),
            learner_answer=data.get("learner_answer"),
            learner_reasoning=data.get("learner_reasoning"),
            provider_failure_code=data.get("provider_failure_code"),
            is_cancellation_requested=data.get("is_cancellation_requested", False),
        )

    @classmethod
    def from_json(cls, json_str: str) -> TeachingSessionRequest:
        """Construct request from JSON string."""
        if type(json_str) is not str or isinstance(json_str, bool):
            raise TeachingSessionValidationError()
        try:
            data = json.loads(json_str)
        except Exception:
            raise TeachingSessionValidationError() from None
        return cls.from_dict(data)


@dataclass(frozen=True, slots=True, repr=False)
class TeachingTurnOutcome:
    """Immutable outcome of executing a teaching session turn."""

    status: TeachingOutcomeStatus
    turn: TeachingTurn | None = None
    sources_needed: bool = False
    grounding_paused: bool = False
    contradiction_detected: bool = False
    is_resumable: bool = False
    error_code: str | None = None
    error_message: str | None = None
    telemetry: Any | None = None

    def __post_init__(self) -> None:
        try:
            norm_status = _normalize_outcome_status(self.status)
            if type(self.sources_needed) is not bool:
                raise TeachingSessionValidationError()
            if type(self.grounding_paused) is not bool:
                raise TeachingSessionValidationError()
            if type(self.contradiction_detected) is not bool:
                raise TeachingSessionValidationError()
            if type(self.is_resumable) is not bool:
                raise TeachingSessionValidationError()

            norm_turn = None
            if self.turn is not None:
                if type(self.turn) is TeachingTurn:
                    norm_turn = self.turn
                elif isinstance(self.turn, (dict, Mapping)):
                    norm_turn = TeachingTurn.from_dict(self.turn)
                else:
                    raise TeachingSessionValidationError()

            # When grounding fails or sources needed, turn must never carry unsourced content
            if norm_status in (
                TeachingOutcomeStatus.SOURCES_NEEDED,
                TeachingOutcomeStatus.GROUNDING_PAUSE,
                TeachingOutcomeStatus.PROVIDER_FAILURE,
                TeachingOutcomeStatus.CANCELLED,
            ):
                if norm_turn is not None:
                    raise TeachingSessionValidationError()

            clean_code = None
            if self.error_code is not None:
                clean_code = _validate_strict_str(
                    self.error_code, min_len=1, max_len=128, allow_newlines=False
                )

            clean_msg = None
            if self.error_message is not None:
                clean_msg = _validate_strict_str(
                    self.error_message, min_len=1, max_len=256, allow_newlines=False
                )

            norm_telemetry = None
            if self.telemetry is not None:
                if AgentTelemetry is not None and type(self.telemetry) is AgentTelemetry:
                    norm_telemetry = self.telemetry
                elif normalize_telemetry is not None and isinstance(
                    self.telemetry, (dict, Mapping)
                ):
                    norm_telemetry = normalize_telemetry(self.telemetry)
                elif isinstance(self.telemetry, (dict, Mapping)):
                    norm_telemetry = dict(self.telemetry)
                else:
                    raise TeachingSessionValidationError()

            object.__setattr__(self, "status", norm_status)
            object.__setattr__(self, "turn", norm_turn)
            object.__setattr__(self, "sources_needed", self.sources_needed)
            object.__setattr__(self, "grounding_paused", self.grounding_paused)
            object.__setattr__(
                self, "contradiction_detected", self.contradiction_detected
            )
            object.__setattr__(self, "is_resumable", self.is_resumable)
            object.__setattr__(self, "error_code", clean_code)
            object.__setattr__(self, "error_message", clean_msg)
            object.__setattr__(self, "telemetry", norm_telemetry)
        except TeachingSessionError:
            raise
        except Exception:
            raise TeachingSessionValidationError() from None

    def __repr__(self) -> str:
        return "TeachingTurnOutcome()"

    def __str__(self) -> str:
        return "TeachingTurnOutcome()"

    def to_dict(self) -> dict[str, Any]:
        """Convert outcome to deterministic dictionary for serialization."""
        telem_dict = None
        if self.telemetry is not None:
            if hasattr(self.telemetry, "to_dict"):
                telem_dict = self.telemetry.to_dict()
            elif isinstance(self.telemetry, dict):
                telem_dict = dict(self.telemetry)
        return {
            "contradiction_detected": self.contradiction_detected,
            "error_code": self.error_code,
            "error_message": self.error_message,
            "grounding_paused": self.grounding_paused,
            "is_resumable": self.is_resumable,
            "sources_needed": self.sources_needed,
            "status": self.status.value,
            "telemetry": telem_dict,
            "turn": self.turn.to_dict() if self.turn is not None else None,
        }

    def to_json(self) -> str:
        """Serialize outcome to deterministic JSON string."""
        return json.dumps(self.to_dict(), sort_keys=True)

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> TeachingTurnOutcome:
        """Construct outcome from dictionary, rejecting unknown fields."""
        if not isinstance(data, (dict, Mapping)) or isinstance(data, bool):
            raise TeachingSessionValidationError()
        extra = set(data.keys()) - _OUTCOME_ALLOWED_KEYS
        if extra:
            raise TeachingSessionValidationError()

        turn_raw = data.get("turn")
        turn = (
            TeachingTurn.from_dict(turn_raw)
            if isinstance(turn_raw, (dict, Mapping))
            else turn_raw
        )
        return cls(
            status=data.get("status"),  # type: ignore[arg-type]
            turn=turn,
            sources_needed=data.get("sources_needed", False),
            grounding_paused=data.get("grounding_paused", False),
            contradiction_detected=data.get("contradiction_detected", False),
            is_resumable=data.get("is_resumable", False),
            error_code=data.get("error_code"),
            error_message=data.get("error_message"),
            telemetry=data.get("telemetry"),
        )

    @classmethod
    def from_json(cls, json_str: str) -> TeachingTurnOutcome:
        """Construct outcome from JSON string."""
        if type(json_str) is not str or isinstance(json_str, bool):
            raise TeachingSessionValidationError()
        try:
            data = json.loads(json_str)
        except Exception:
            raise TeachingSessionValidationError() from None
        return cls.from_dict(data)


@dataclass(frozen=True, slots=True, repr=False)
class TeachingSessionState:
    """Immutable state of a teaching session bound to one planned lesson node."""

    session_id: UUID
    owner_id: UUID
    node_id: UUID
    concept_key: str
    title: str
    planned_node_sequence: tuple[UUID, ...]
    current_node_id: UUID
    weak_dimension_focus: LearnerDimension
    plan_id: UUID | None = None
    status: TeachingSessionStatus = TeachingSessionStatus.ACTIVE
    turns: tuple[TeachingTurn, ...] = ()
    max_turns: int = DEFAULT_MAX_TURNS
    schema_version: int = SCHEMA_VERSION

    def __post_init__(self) -> None:
        try:
            if (
                type(self.schema_version) is not int
                or self.schema_version != SCHEMA_VERSION
            ):
                raise TeachingSessionValidationError()

            norm_sid = _validate_exact_uuid(self.session_id)
            norm_owner = _validate_exact_uuid(self.owner_id)
            norm_node = _validate_exact_uuid(self.node_id)
            norm_curr = _validate_exact_uuid(self.current_node_id)
            if norm_curr != norm_node:
                raise TeachingSessionValidationError()

            norm_plan_id = (
                _validate_exact_uuid(self.plan_id)
                if self.plan_id is not None
                else None
            )

            clean_title = _validate_strict_str(
                self.title,
                min_len=MIN_TITLE_CHARS,
                max_len=MAX_TITLE_CHARS,
                allow_newlines=False,
            )

            clean_ckey = normalize_concept_key(self.concept_key)

            if not isinstance(self.planned_node_sequence, (tuple, list)):
                raise TeachingSessionValidationError()
            if not (
                MIN_PLANNED_NODES
                <= len(self.planned_node_sequence)
                <= MAX_PLANNED_NODES
            ):
                raise TeachingSessionValidationError()

            clean_seq: list[UUID] = []
            seen_seq_ids: set[UUID] = set()
            for nid in self.planned_node_sequence:
                norm_nid = _validate_exact_uuid(nid)
                if norm_nid in seen_seq_ids:
                    raise TeachingSessionValidationError()
                seen_seq_ids.add(norm_nid)
                clean_seq.append(norm_nid)

            if norm_node not in seen_seq_ids:
                raise TeachingSessionValidationError()

            norm_dim = _normalize_learner_dimension(self.weak_dimension_focus)
            norm_status = _normalize_session_status(self.status)
            norm_max_turns = _validate_int_bound(
                self.max_turns, min_val=MIN_MAX_TURNS, max_val=MAX_MAX_TURNS
            )

            if not isinstance(self.turns, (tuple, list)):
                raise TeachingSessionValidationError()
            if len(self.turns) > norm_max_turns:
                raise TeachingSessionValidationError()

            clean_turns: list[TeachingTurn] = []
            expected_num = 1
            for t in self.turns:
                turn_obj: TeachingTurn
                if type(t) is TeachingTurn:
                    turn_obj = t
                elif isinstance(t, (dict, Mapping)):
                    turn_obj = TeachingTurn.from_dict(t)
                else:
                    raise TeachingSessionValidationError()
                if turn_obj.turn_number != expected_num:
                    raise TeachingSessionValidationError()
                expected_num += 1
                clean_turns.append(turn_obj)

            object.__setattr__(self, "session_id", norm_sid)
            object.__setattr__(self, "owner_id", norm_owner)
            object.__setattr__(self, "node_id", norm_node)
            object.__setattr__(self, "concept_key", clean_ckey)
            object.__setattr__(self, "title", clean_title)
            object.__setattr__(self, "planned_node_sequence", tuple(clean_seq))
            object.__setattr__(self, "current_node_id", norm_curr)
            object.__setattr__(self, "weak_dimension_focus", norm_dim)
            object.__setattr__(self, "plan_id", norm_plan_id)
            object.__setattr__(self, "status", norm_status)
            object.__setattr__(self, "turns", tuple(clean_turns))
            object.__setattr__(self, "max_turns", norm_max_turns)
            object.__setattr__(self, "schema_version", self.schema_version)
        except TeachingSessionError:
            raise
        except Exception:
            raise TeachingSessionValidationError() from None

    @property
    def current_node_index(self) -> int:
        """Zero-based index of current node in planned sequence."""
        return self.planned_node_sequence.index(self.node_id)

    @property
    def dimension_focus(self) -> LearnerDimension:
        """Alias for weak_dimension_focus."""
        return self.weak_dimension_focus

    @property
    def turn_count(self) -> int:
        """Number of completed turns in this session."""
        return len(self.turns)

    @property
    def is_completed(self) -> bool:
        """Whether the teaching session is completed."""
        return self.status == TeachingSessionStatus.COMPLETED

    @property
    def is_paused(self) -> bool:
        """Whether the teaching session is paused."""
        return self.status == TeachingSessionStatus.PAUSED

    @property
    def is_active(self) -> bool:
        """Whether the teaching session is active."""
        return self.status == TeachingSessionStatus.ACTIVE

    @property
    def last_turn(self) -> TeachingTurn | None:
        """Return the most recent turn, or None if no turns executed."""
        if not self.turns:
            return None
        return self.turns[-1]

    def execute_turn(
        self, request: TeachingSessionRequest
    ) -> tuple[TeachingSessionState, TeachingTurnOutcome]:
        """Execute one bounded turn on this session."""
        return execute_teaching_turn(self, request)

    def create_checkpoint(
        self,
        checkpoint_id: UUID | str | None = None,
        created_at_utc: str | None = None,
    ) -> TeachingSessionCheckpoint:
        """Create a versioned checkpoint from this session state."""
        return create_checkpoint(
            self, checkpoint_id=checkpoint_id, created_at_utc=created_at_utc
        )

    def __repr__(self) -> str:
        return "TeachingSessionState()"

    def __str__(self) -> str:
        return "TeachingSessionState()"

    def to_dict(self) -> dict[str, Any]:
        """Convert session state to deterministic dictionary for serialization."""
        return {
            "concept_key": self.concept_key,
            "current_node_id": str(self.current_node_id),
            "max_turns": self.max_turns,
            "node_id": str(self.node_id),
            "owner_id": str(self.owner_id),
            "plan_id": str(self.plan_id) if self.plan_id is not None else None,
            "planned_node_sequence": [str(nid) for nid in self.planned_node_sequence],
            "schema_version": self.schema_version,
            "session_id": str(self.session_id),
            "status": self.status.value,
            "title": self.title,
            "turns": [t.to_dict() for t in self.turns],
            "weak_dimension_focus": self.weak_dimension_focus.value,
        }

    def to_json(self) -> str:
        """Serialize session state to deterministic JSON string."""
        return json.dumps(self.to_dict(), sort_keys=True)

    @classmethod
    def from_dict(
        cls,
        data: Mapping[str, Any],
        expected_owner_id: UUID | str | None = None,
    ) -> TeachingSessionState:
        """Construct session state from dictionary, rejecting unknown fields and verifying owner."""
        if not isinstance(data, (dict, Mapping)) or isinstance(data, bool):
            raise TeachingSessionValidationError()
        extra = set(data.keys()) - _SESSION_ALLOWED_KEYS
        if extra:
            raise TeachingSessionValidationError()

        owner_raw = data.get("owner_id")
        norm_owner = _validate_exact_uuid(owner_raw)
        if expected_owner_id is not None:
            exp_owner = _validate_exact_uuid(expected_owner_id)
            if norm_owner != exp_owner:
                raise TeachingSessionValidationError()

        schema_ver = data.get("schema_version")
        if type(schema_ver) is not int or schema_ver != SCHEMA_VERSION:
            raise TeachingSessionValidationError()

        turns_raw = data.get("turns", ())
        turns = tuple(
            TeachingTurn.from_dict(t) if isinstance(t, (dict, Mapping)) else t
            for t in turns_raw
        )

        return cls(
            session_id=data.get("session_id"),  # type: ignore[arg-type]
            owner_id=norm_owner,
            node_id=data.get("node_id"),  # type: ignore[arg-type]
            concept_key=data.get("concept_key"),  # type: ignore[arg-type]
            title=data.get("title"),  # type: ignore[arg-type]
            planned_node_sequence=tuple(data.get("planned_node_sequence", ())),  # type: ignore[arg-type]
            current_node_id=data.get("current_node_id"),  # type: ignore[arg-type]
            weak_dimension_focus=data.get("weak_dimension_focus"),  # type: ignore[arg-type]
            plan_id=data.get("plan_id"),
            status=data.get("status", TeachingSessionStatus.ACTIVE),
            turns=turns,
            max_turns=data.get("max_turns", DEFAULT_MAX_TURNS),
            schema_version=schema_ver,
        )

    @classmethod
    def from_json(
        cls,
        json_str: str,
        expected_owner_id: UUID | str | None = None,
    ) -> TeachingSessionState:
        """Construct session state from JSON string, verifying owner."""
        if type(json_str) is not str or isinstance(json_str, bool):
            raise TeachingSessionValidationError()
        try:
            data = json.loads(json_str)
        except Exception:
            raise TeachingSessionValidationError() from None
        return cls.from_dict(data, expected_owner_id=expected_owner_id)


@dataclass(frozen=True, slots=True, repr=False)
class TeachingSessionCheckpoint:
    """Immutable checkpoint snapshot of teaching session for pause/resume."""

    checkpoint_id: UUID
    owner_id: UUID
    session_id: UUID
    node_id: UUID
    concept_key: str
    title: str
    planned_node_sequence: tuple[UUID, ...]
    current_node_id: UUID
    weak_dimension_focus: LearnerDimension
    status: TeachingSessionStatus
    plan_id: UUID | None = None
    turns: tuple[TeachingTurn, ...] = ()
    max_turns: int = DEFAULT_MAX_TURNS
    schema_version: int = SCHEMA_VERSION
    created_at_utc: str = ""

    def __post_init__(self) -> None:
        try:
            if (
                type(self.schema_version) is not int
                or self.schema_version != SCHEMA_VERSION
            ):
                raise TeachingSessionValidationError()

            norm_cid = _validate_exact_uuid(self.checkpoint_id)
            norm_owner = _validate_exact_uuid(self.owner_id)
            norm_sid = _validate_exact_uuid(self.session_id)
            norm_node = _validate_exact_uuid(self.node_id)
            norm_curr = _validate_exact_uuid(self.current_node_id)
            if norm_curr != norm_node:
                raise TeachingSessionValidationError()

            norm_plan_id = (
                _validate_exact_uuid(self.plan_id)
                if self.plan_id is not None
                else None
            )

            clean_title = _validate_strict_str(
                self.title,
                min_len=MIN_TITLE_CHARS,
                max_len=MAX_TITLE_CHARS,
                allow_newlines=False,
            )
            clean_ckey = normalize_concept_key(self.concept_key)

            if not isinstance(self.planned_node_sequence, (tuple, list)):
                raise TeachingSessionValidationError()
            if not (
                MIN_PLANNED_NODES
                <= len(self.planned_node_sequence)
                <= MAX_PLANNED_NODES
            ):
                raise TeachingSessionValidationError()

            clean_seq: list[UUID] = []
            seen_seq_ids: set[UUID] = set()
            for nid in self.planned_node_sequence:
                norm_nid = _validate_exact_uuid(nid)
                if norm_nid in seen_seq_ids:
                    raise TeachingSessionValidationError()
                seen_seq_ids.add(norm_nid)
                clean_seq.append(norm_nid)

            if norm_node not in seen_seq_ids:
                raise TeachingSessionValidationError()

            norm_dim = _normalize_learner_dimension(self.weak_dimension_focus)
            norm_status = _normalize_session_status(self.status)
            norm_max_turns = _validate_int_bound(
                self.max_turns, min_val=MIN_MAX_TURNS, max_val=MAX_MAX_TURNS
            )

            if not isinstance(self.turns, (tuple, list)):
                raise TeachingSessionValidationError()
            if len(self.turns) > norm_max_turns:
                raise TeachingSessionValidationError()

            clean_turns: list[TeachingTurn] = []
            expected_num = 1
            for t in self.turns:
                turn_obj: TeachingTurn
                if type(t) is TeachingTurn:
                    turn_obj = t
                elif isinstance(t, (dict, Mapping)):
                    turn_obj = TeachingTurn.from_dict(t)
                else:
                    raise TeachingSessionValidationError()
                if turn_obj.turn_number != expected_num:
                    raise TeachingSessionValidationError()
                expected_num += 1
                clean_turns.append(turn_obj)

            # Validate or default timestamp
            if not self.created_at_utc:
                utc_str = datetime.now(timezone.utc).isoformat()
            else:
                if type(self.created_at_utc) is not str or isinstance(
                    self.created_at_utc, bool
                ):
                    raise TeachingSessionValidationError()
                try:
                    dt = datetime.fromisoformat(
                        self.created_at_utc.replace("Z", "+00:00")
                    )
                    if dt.tzinfo is None:
                        raise TeachingSessionValidationError()
                    utc_str = self.created_at_utc
                except Exception:
                    raise TeachingSessionValidationError() from None

            object.__setattr__(self, "checkpoint_id", norm_cid)
            object.__setattr__(self, "owner_id", norm_owner)
            object.__setattr__(self, "session_id", norm_sid)
            object.__setattr__(self, "node_id", norm_node)
            object.__setattr__(self, "concept_key", clean_ckey)
            object.__setattr__(self, "title", clean_title)
            object.__setattr__(self, "planned_node_sequence", tuple(clean_seq))
            object.__setattr__(self, "current_node_id", norm_curr)
            object.__setattr__(self, "weak_dimension_focus", norm_dim)
            object.__setattr__(self, "status", norm_status)
            object.__setattr__(self, "plan_id", norm_plan_id)
            object.__setattr__(self, "turns", tuple(clean_turns))
            object.__setattr__(self, "max_turns", norm_max_turns)
            object.__setattr__(self, "schema_version", self.schema_version)
            object.__setattr__(self, "created_at_utc", utc_str)
        except TeachingSessionError:
            raise
        except Exception:
            raise TeachingSessionValidationError() from None

    def resume(
        self,
        expected_owner_id: UUID | str | None = None,
        resume_active: bool = True,
    ) -> TeachingSessionState:
        """Resume session state from this checkpoint."""
        return resume_teaching_session(
            self, expected_owner_id=expected_owner_id, resume_active=resume_active
        )

    def __repr__(self) -> str:
        return "TeachingSessionCheckpoint()"

    def __str__(self) -> str:
        return "TeachingSessionCheckpoint()"

    def to_dict(self) -> dict[str, Any]:
        """Convert checkpoint to deterministic dictionary for serialization."""
        return {
            "checkpoint_id": str(self.checkpoint_id),
            "concept_key": self.concept_key,
            "created_at_utc": self.created_at_utc,
            "current_node_id": str(self.current_node_id),
            "max_turns": self.max_turns,
            "node_id": str(self.node_id),
            "owner_id": str(self.owner_id),
            "plan_id": str(self.plan_id) if self.plan_id is not None else None,
            "planned_node_sequence": [str(nid) for nid in self.planned_node_sequence],
            "schema_version": self.schema_version,
            "session_id": str(self.session_id),
            "status": self.status.value,
            "title": self.title,
            "turns": [t.to_dict() for t in self.turns],
            "weak_dimension_focus": self.weak_dimension_focus.value,
        }

    def to_json(self) -> str:
        """Serialize checkpoint to deterministic JSON string."""
        return json.dumps(self.to_dict(), sort_keys=True)

    @classmethod
    def from_dict(
        cls,
        data: Mapping[str, Any],
        expected_owner_id: UUID | str | None = None,
    ) -> TeachingSessionCheckpoint:
        """Construct checkpoint from dictionary, rejecting unknown fields and verifying owner."""
        if not isinstance(data, (dict, Mapping)) or isinstance(data, bool):
            raise TeachingSessionValidationError()
        extra = set(data.keys()) - _CHECKPOINT_ALLOWED_KEYS
        if extra:
            raise TeachingSessionValidationError()

        owner_raw = data.get("owner_id")
        norm_owner = _validate_exact_uuid(owner_raw)
        if expected_owner_id is not None:
            exp_owner = _validate_exact_uuid(expected_owner_id)
            if norm_owner != exp_owner:
                raise TeachingSessionValidationError()

        schema_ver = data.get("schema_version")
        if type(schema_ver) is not int or schema_ver != SCHEMA_VERSION:
            raise TeachingSessionValidationError()

        turns_raw = data.get("turns", ())
        turns = tuple(
            TeachingTurn.from_dict(t) if isinstance(t, (dict, Mapping)) else t
            for t in turns_raw
        )

        return cls(
            checkpoint_id=data.get("checkpoint_id"),  # type: ignore[arg-type]
            owner_id=norm_owner,
            session_id=data.get("session_id"),  # type: ignore[arg-type]
            node_id=data.get("node_id"),  # type: ignore[arg-type]
            concept_key=data.get("concept_key"),  # type: ignore[arg-type]
            title=data.get("title"),  # type: ignore[arg-type]
            planned_node_sequence=tuple(data.get("planned_node_sequence", ())),  # type: ignore[arg-type]
            current_node_id=data.get("current_node_id"),  # type: ignore[arg-type]
            weak_dimension_focus=data.get("weak_dimension_focus"),  # type: ignore[arg-type]
            status=data.get("status"),  # type: ignore[arg-type]
            plan_id=data.get("plan_id"),
            turns=turns,
            max_turns=data.get("max_turns", DEFAULT_MAX_TURNS),
            schema_version=schema_ver,
            created_at_utc=data.get("created_at_utc", ""),
        )

    @classmethod
    def from_json(
        cls,
        json_str: str,
        expected_owner_id: UUID | str | None = None,
    ) -> TeachingSessionCheckpoint:
        """Construct checkpoint from JSON string, verifying owner."""
        if type(json_str) is not str or isinstance(json_str, bool):
            raise TeachingSessionValidationError()
        try:
            data = json.loads(json_str)
        except Exception:
            raise TeachingSessionValidationError() from None
        return cls.from_dict(data, expected_owner_id=expected_owner_id)


# =============================================================================
# Pure Functions
# =============================================================================


def create_teaching_session(
    owner_id: UUID | str,
    node_id: UUID | str,
    title: str,
    planned_node_sequence: Sequence[UUID | str],
    weak_dimension_focus: LearnerDimension | str,
    plan_id: UUID | str | None = None,
    concept_key: str | None = None,
    max_turns: int = DEFAULT_MAX_TURNS,
    session_id: UUID | str | None = None,
) -> TeachingSessionState:
    """Create a new teaching session strictly bound to one planned node and its weak dimension."""
    norm_owner = _validate_exact_uuid(owner_id)
    norm_node = _validate_exact_uuid(node_id)
    norm_sid = _validate_exact_uuid(session_id) if session_id is not None else uuid4()
    norm_pid = _validate_exact_uuid(plan_id) if plan_id is not None else None
    norm_dim = _normalize_learner_dimension(weak_dimension_focus)

    clean_title = _validate_strict_str(
        title, min_len=MIN_TITLE_CHARS, max_len=MAX_TITLE_CHARS, allow_newlines=False
    )
    clean_ckey = (
        normalize_concept_key(concept_key)
        if concept_key is not None
        else normalize_concept_key(clean_title)
    )

    clean_seq: list[UUID] = []
    seen_ids: set[UUID] = set()
    for nid in planned_node_sequence:
        norm_nid = _validate_exact_uuid(nid)
        if norm_nid in seen_ids:
            raise TeachingSessionValidationError()
        seen_ids.add(norm_nid)
        clean_seq.append(norm_nid)

    if norm_node not in seen_ids:
        raise TeachingSessionValidationError()

    return TeachingSessionState(
        session_id=norm_sid,
        owner_id=norm_owner,
        node_id=norm_node,
        concept_key=clean_ckey,
        title=clean_title,
        planned_node_sequence=tuple(clean_seq),
        current_node_id=norm_node,
        weak_dimension_focus=norm_dim,
        plan_id=norm_pid,
        status=TeachingSessionStatus.ACTIVE,
        turns=(),
        max_turns=max_turns,
        schema_version=SCHEMA_VERSION,
    )


def execute_teaching_turn(
    session: TeachingSessionState,
    request: TeachingSessionRequest,
) -> tuple[TeachingSessionState, TeachingTurnOutcome]:
    """Execute one bounded turn on the teaching session.

    Enforces source citations for teacher turns, pauses on contradictory or missing evidence,
    sanitizes provider failures, and guarantees no unsourced content is produced.
    """
    if type(session) is not TeachingSessionState:
        raise TeachingSessionValidationError()
    if type(request) is not TeachingSessionRequest:
        raise TeachingSessionValidationError()

    # Owner isolation
    if request.owner_id != session.owner_id:
        raise TeachingSessionValidationError()

    # Node and sequence binding
    if request.node_id != session.node_id:
        raise TeachingSessionValidationError()
    if request.current_node_id != session.current_node_id:
        raise TeachingSessionValidationError()
    if request.planned_node_sequence != session.planned_node_sequence:
        raise TeachingSessionValidationError()
    if request.weak_dimension_focus != session.weak_dimension_focus:
        raise TeachingSessionValidationError()

    # Cannot advance closed or cancelled sessions
    if session.status in (
        TeachingSessionStatus.COMPLETED,
        TeachingSessionStatus.CANCELLED,
    ):
        raise TeachingSessionValidationError()

    # Turn budget bound
    if len(session.turns) >= session.max_turns:
        raise TeachingSessionValidationError()

    # 1. Cooperative Cancellation Outcome
    if request.is_cancellation_requested:
        cancelled_state = replace(session, status=TeachingSessionStatus.CANCELLED)
        outcome = TeachingTurnOutcome(
            status=TeachingOutcomeStatus.CANCELLED,
            turn=None,
            sources_needed=False,
            grounding_paused=False,
            contradiction_detected=False,
            is_resumable=False,
        )
        return cancelled_state, outcome

    # 2. Resumable Provider Failure Outcome
    if request.provider_failure_code is not None:
        paused_state = replace(session, status=TeachingSessionStatus.PAUSED)
        outcome = TeachingTurnOutcome(
            status=TeachingOutcomeStatus.PROVIDER_FAILURE,
            turn=None,
            sources_needed=False,
            grounding_paused=False,
            contradiction_detected=False,
            is_resumable=True,
            error_code=request.provider_failure_code,
            error_message=TEACHING_SESSION_PROVIDER_ERROR_MESSAGE,
        )
        return paused_state, outcome

    # 3. Grounding Contradiction Check
    has_contradiction = (
        request.retrieval_contradiction
        or _check_citation_contradictions(request.citations)
    )
    if has_contradiction:
        paused_state = replace(session, status=TeachingSessionStatus.PAUSED)
        outcome = TeachingTurnOutcome(
            status=TeachingOutcomeStatus.GROUNDING_PAUSE,
            turn=None,
            sources_needed=False,
            grounding_paused=True,
            contradiction_detected=True,
            is_resumable=True,
        )
        return paused_state, outcome

    # 4. Teacher Turn Citation Requirements & Sources Needed Check
    if request.turn_kind == TeachingTurnKind.TEACHING:
        # Teacher turn MUST have at least one approved citation
        if len(request.citations) < MIN_CITATIONS_PER_TEACHER_TURN or any(
            not c.is_approved for c in request.citations
        ):
            paused_state = replace(session, status=TeachingSessionStatus.PAUSED)
            outcome = TeachingTurnOutcome(
                status=TeachingOutcomeStatus.SOURCES_NEEDED,
                turn=None,
                sources_needed=True,
                grounding_paused=False,
                contradiction_detected=False,
                is_resumable=True,
            )
            return paused_state, outcome

    # 5. Build Validated Turn
    turn_num = len(session.turns) + 1
    if request.content_prompt is not None:
        content = request.content_prompt
    elif request.turn_kind == TeachingTurnKind.TEACHING:
        primary_cit = request.citations[0]
        content = (
            f"Lesson on {session.title} ({session.weak_dimension_focus.value}): "
            f"{primary_cit.text[:200]}"
        )
    elif request.turn_kind == TeachingTurnKind.PROBE:
        content = f"Diagnostic probe on {session.title} targeting {session.weak_dimension_focus.value}."
    else:  # QUIZ
        content = f"Assessment quiz on {session.title} targeting {session.weak_dimension_focus.value}."

    new_turn = TeachingTurn(
        turn_id=uuid4(),
        turn_number=turn_num,
        turn_kind=request.turn_kind,
        content=content,
        dimension_focus=session.weak_dimension_focus,
        citations=request.citations,
        format=request.assessment_format,
        mcq_options=request.mcq_options,
        learner_answer=request.learner_answer,
        learner_reasoning=request.learner_reasoning,
    )

    new_turns = session.turns + (new_turn,)
    new_status = (
        TeachingSessionStatus.COMPLETED
        if len(new_turns) >= session.max_turns
        else TeachingSessionStatus.ACTIVE
    )
    updated_session = replace(session, turns=new_turns, status=new_status)
    outcome = TeachingTurnOutcome(
        status=TeachingOutcomeStatus.COMPLETED,
        turn=new_turn,
        sources_needed=False,
        grounding_paused=False,
        contradiction_detected=False,
        is_resumable=False,
    )
    return updated_session, outcome


def create_checkpoint(
    session: TeachingSessionState,
    checkpoint_id: UUID | str | None = None,
    created_at_utc: str | None = None,
) -> TeachingSessionCheckpoint:
    """Create a versioned checkpoint snapshot of the teaching session."""
    if type(session) is not TeachingSessionState:
        raise TeachingSessionValidationError()
    norm_cid = (
        _validate_exact_uuid(checkpoint_id)
        if checkpoint_id is not None
        else uuid4()
    )
    return TeachingSessionCheckpoint(
        checkpoint_id=norm_cid,
        owner_id=session.owner_id,
        session_id=session.session_id,
        node_id=session.node_id,
        concept_key=session.concept_key,
        title=session.title,
        planned_node_sequence=session.planned_node_sequence,
        current_node_id=session.current_node_id,
        weak_dimension_focus=session.weak_dimension_focus,
        status=session.status,
        plan_id=session.plan_id,
        turns=session.turns,
        max_turns=session.max_turns,
        schema_version=session.schema_version,
        created_at_utc=created_at_utc if created_at_utc is not None else "",
    )


def resume_teaching_session(
    checkpoint: TeachingSessionCheckpoint,
    expected_owner_id: UUID | str | None = None,
    resume_active: bool = True,
) -> TeachingSessionState:
    """Resume a teaching session from a checkpoint, optionally unpausing it."""
    if type(checkpoint) is not TeachingSessionCheckpoint:
        raise TeachingSessionValidationError()

    if expected_owner_id is not None:
        norm_expected = _validate_exact_uuid(expected_owner_id)
        if checkpoint.owner_id != norm_expected:
            raise TeachingSessionValidationError()

    new_status = checkpoint.status
    if (
        resume_active
        and checkpoint.status == TeachingSessionStatus.PAUSED
    ):
        new_status = TeachingSessionStatus.ACTIVE

    return TeachingSessionState(
        session_id=checkpoint.session_id,
        owner_id=checkpoint.owner_id,
        node_id=checkpoint.node_id,
        concept_key=checkpoint.concept_key,
        title=checkpoint.title,
        planned_node_sequence=checkpoint.planned_node_sequence,
        current_node_id=checkpoint.current_node_id,
        weak_dimension_focus=checkpoint.weak_dimension_focus,
        plan_id=checkpoint.plan_id,
        status=new_status,
        turns=checkpoint.turns,
        max_turns=checkpoint.max_turns,
        schema_version=checkpoint.schema_version,
    )


def serialize_teaching_session(session: TeachingSessionState) -> str:
    """Serialize teaching session to deterministic JSON string."""
    if type(session) is not TeachingSessionState:
        raise TeachingSessionValidationError()
    return session.to_json()


def deserialize_teaching_session(
    json_str: str,
    expected_owner_id: UUID | str | None = None,
) -> TeachingSessionState:
    """Deserialize teaching session from JSON string, verifying owner."""
    return TeachingSessionState.from_json(
        json_str, expected_owner_id=expected_owner_id
    )


def serialize_checkpoint(checkpoint: TeachingSessionCheckpoint) -> str:
    """Serialize checkpoint to deterministic JSON string."""
    if type(checkpoint) is not TeachingSessionCheckpoint:
        raise TeachingSessionValidationError()
    return checkpoint.to_json()


def deserialize_checkpoint(
    json_str: str,
    expected_owner_id: UUID | str | None = None,
) -> TeachingSessionCheckpoint:
    """Deserialize checkpoint from JSON string, verifying owner."""
    return TeachingSessionCheckpoint.from_json(
        json_str, expected_owner_id=expected_owner_id
    )


def validate_teaching_session(session: TeachingSessionState) -> None:
    """Perform validation checks on an existing teaching session."""
    if type(session) is not TeachingSessionState:
        raise TeachingSessionValidationError()
    _validate_exact_uuid(session.session_id)
    _validate_exact_uuid(session.owner_id)
    _validate_exact_uuid(session.node_id)
    _validate_exact_uuid(session.current_node_id)
    if session.current_node_id != session.node_id:
        raise TeachingSessionValidationError()
    if session.node_id not in session.planned_node_sequence:
        raise TeachingSessionValidationError()


# Python 3.12's generated frozen-slots __setattr__ raises a TypeError rather
# than FrozenInstanceError for unknown attributes. Install a small explicit
# frozen guard after class creation so the DTO contract is stable on every
# supported interpreter; __post_init__ already uses object.__setattr__.
def _teaching_dto_setattr(self: object, name: str, value: object) -> None:
    raise FrozenInstanceError(f"cannot assign to field '{name}'")


for _teaching_dto_type in (
    TeachingCitation,
    TeachingTurn,
    TeachingSessionRequest,
    TeachingTurnOutcome,
    TeachingSessionState,
    TeachingSessionCheckpoint,
):
    _teaching_dto_type.__setattr__ = _teaching_dto_setattr  # type: ignore[method-assign]
