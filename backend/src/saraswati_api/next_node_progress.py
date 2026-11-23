"""Pure bounded prerequisite-aware next-node selection and lesson-plan progress contract.

Architectural and safety boundaries:
1. Pure offline execution:
   Defines frozen, slotted immutable state DTOs and deterministic pure progression functions.
   Does not perform database queries/writes, HTTP routing, LLM/provider calls, subprocesses,
   filesystem I/O, background task scheduling, or persistence.
2. Server-bound owner identity:
   Owner identity (owner_id: UUID) is strictly validated against canonical lowercase 36-char
   UUID representations. Bool, int, float, and UUID subclasses are rejected. All concept nodes,
   states, transitions, and updates must match the request owner scope; cross-owner progression
   is strictly prohibited.
3. Untrusted passive text and prompt-injection rejection:
   Concept titles, descriptions, notes, and reasons are treated strictly as untrusted passive
   data strings. Executable code, shell commands, directory traversals, script tags, and
   prompt-injection attacks are rejected with NextNodeProgressSecurityError.
4. Prerequisite-aware eligibility & diamond/branching graphs:
   A node is eligible if and only if all of its required prerequisite predecessors are handled/mastered
   or explicitly not-applicable. Preserves branching and diamond DAGs, breaks ties deterministically
   by canonical criteria, and strictly rejects cycles and self-loops.
5. No mastery inference from missing/unknown evidence:
   Never infers or assumes mastery from missing, unknown, or flawed evidence. Learner qualitative
   dimension states are verified strictly against sound evidence and certainty requirements.
6. Progress progression vs inspection separation:
   Strictly separates progression (advance_node) from side-pane inspection (inspect_node).
   Inspecting any node in the graph (whether unvisited, blocked, or completed) never advances
   the progression cursor, changes node handling states, or alters progress completion.
7. Explicit assessment and handling updates with bounded history:
   Supports explicit handling updates and assessment outcomes as inputs. Maintains a bounded,
   deterministic progression audit history.
8. Restart-safe versioned serialization & canary protection:
   Provides versioned (schema_version=1) serialization with strict unknown-field rejection.
   All DTO repr/str return constant redacted representations, and all exceptions suppress causes
   and return constant sanitized error messages, never leaking caller parameters or canaries.
"""

from __future__ import annotations

from collections import deque
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from enum import StrEnum
import json
import re
from typing import Any, Final
from uuid import UUID

try:
    from saraswati_db.models import EdgeType
except ImportError:
    EdgeType = None  # type: ignore[assignment, misc]

try:
    from saraswati_api.prerequisite_frontier import (
        PrerequisiteEdgeType as _PFEdgeType,
    )
except ImportError:
    _PFEdgeType = None  # type: ignore[assignment, misc]

try:
    from saraswati_api.lesson_graph_pruning import (
        PruningEdgeType as _PLEdgeType,
    )
except ImportError:
    _PLEdgeType = None  # type: ignore[assignment, misc]

__all__ = [
    # Constants
    "DEFAULT_MAX_EDGES",
    "DEFAULT_MAX_HISTORY",
    "DEFAULT_MAX_NODES",
    "LEARNER_DIMENSIONS",
    "MAX_DESCRIPTION_CHARS",
    "MAX_MAX_EDGES",
    "MAX_MAX_HISTORY",
    "MAX_MAX_NODES",
    "MAX_NOTES_CHARS",
    "MAX_OBSERVATION_CHARS",
    "MAX_QUOTE_CHARS",
    "MAX_REASON_CHARS",
    "MAX_TITLE_CHARS",
    "MIN_OBSERVATION_CHARS",
    "MIN_QUOTE_CHARS",
    "MIN_REASON_CHARS",
    "MIN_TITLE_CHARS",
    "NEXT_NODE_PROGRESS_ERROR_MESSAGE",
    "NEXT_NODE_PROGRESS_SECURITY_ERROR_MESSAGE",
    "NEXT_NODE_PROGRESS_VALIDATION_ERROR_MESSAGE",
    "SCHEMA_VERSION",
    # Enums
    "DimensionAssessmentState",
    "LearnerDimension",
    "NodeHandlingStatus",
    "ProgressAction",
    "ProgressEdgeType",
    # Exceptions
    "NextNodeProgressError",
    "NextNodeProgressSecurityError",
    "NextNodeProgressValidationError",
    # DTOs
    "BlockedReason",
    "DimensionEvidenceRecord",
    "EligibleNode",
    "LessonPlanProgressState",
    "NextNodeProgressState",
    "NodeDimensionState",
    "NodeHandlingState",
    "NodeHandlingUpdate",
    "ProgressConceptNode",
    "ProgressEdge",
    "ProgressHistoryEntry",
    "ProgressNode",
    "ProgressPlanGraph",
    "ProgressState",
    # Pure Functions
    "advance_node",
    "apply_handling_update",
    "create_progress_state",
    "evaluate_graph_eligibility",
    "inspect_node",
    "normalize_concept_key",
    "select_next_node",
    "validate_progress_state",
]

# =============================================================================
# Limits and Constants
# =============================================================================

SCHEMA_VERSION: Final[int] = 1

DEFAULT_MAX_NODES: Final[int] = 100
MAX_MAX_NODES: Final[int] = 500

DEFAULT_MAX_EDGES: Final[int] = 200
MAX_MAX_EDGES: Final[int] = 2000

DEFAULT_MAX_HISTORY: Final[int] = 100
MAX_MAX_HISTORY: Final[int] = 1000

MIN_TITLE_CHARS: Final[int] = 1
MAX_TITLE_CHARS: Final[int] = 256

MAX_DESCRIPTION_CHARS: Final[int] = 4096

MIN_REASON_CHARS: Final[int] = 1
MAX_REASON_CHARS: Final[int] = 1024

MAX_NOTES_CHARS: Final[int] = 1024
MIN_OBSERVATION_CHARS: Final[int] = 1
MAX_OBSERVATION_CHARS: Final[int] = 1024
MIN_QUOTE_CHARS: Final[int] = 1
MAX_QUOTE_CHARS: Final[int] = 512

LEARNER_DIMENSIONS: Final[tuple[str, ...]] = (
    "recognition",
    "conceptual_intuition",
    "formal_derivation",
    "problem_solving",
    "retention",
)

NEXT_NODE_PROGRESS_ERROR_MESSAGE: Final[str] = (
    "Next-node progress error"
)
NEXT_NODE_PROGRESS_VALIDATION_ERROR_MESSAGE: Final[str] = (
    "Invalid next-node progress request"
)
NEXT_NODE_PROGRESS_SECURITY_ERROR_MESSAGE: Final[str] = (
    "Next-node progress security policy violation"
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

# =============================================================================
# Exceptions
# =============================================================================


class NextNodeProgressError(ValueError):
    """Base exception for next-node progress operations.

    Enforces a constant sanitized error message and suppresses cause and context
    to prevent leaking parameters, untrusted text, or internal diagnostics.
    """

    _MESSAGE: Final[str] = NEXT_NODE_PROGRESS_ERROR_MESSAGE

    def __init__(self, *args: object, **kwargs: object) -> None:
        super().__init__(self._MESSAGE)
        self.__cause__ = None
        self.__context__ = None
        self.__suppress_context__ = True

    def __str__(self) -> str:
        return self._MESSAGE

    def __repr__(self) -> str:
        return f"{self.__class__.__name__}({self._MESSAGE!r})"


class NextNodeProgressValidationError(NextNodeProgressError):
    """Raised when progress inputs, graph bounds, types, or topologies fail validation."""

    _MESSAGE: Final[str] = NEXT_NODE_PROGRESS_VALIDATION_ERROR_MESSAGE


class NextNodeProgressSecurityError(NextNodeProgressValidationError):
    """Raised when unsafe executable code, shell injection, or prompt injection is detected."""

    _MESSAGE: Final[str] = NEXT_NODE_PROGRESS_SECURITY_ERROR_MESSAGE


# =============================================================================
# Closed Enums
# =============================================================================


class ProgressEdgeType(StrEnum):
    """Closed enumeration of supported directed prerequisite edge types."""

    PREREQUISITE_OF = "prerequisite_of"
    IMPLIES = "implies"
    DERIVED_FROM = "derived_from"
    GENERALIZES = "generalizes"


class NodeHandlingStatus(StrEnum):
    """Closed enumeration of node handling and mastery states."""

    UNVISITED = "unvisited"
    IN_PROGRESS = "in_progress"
    HANDLED = "handled"
    MASTERED = "mastered"
    NOT_APPLICABLE = "not_applicable"


class ProgressAction(StrEnum):
    """Closed enumeration of recorded progress actions."""

    INITIALIZE = "initialize"
    ADVANCE = "advance"
    INSPECT = "inspect"
    HANDLING_UPDATE = "handling_update"
    ASSESSMENT_UPDATE = "assessment_update"
    COMPLETE = "complete"


class DimensionAssessmentState(StrEnum):
    """Qualitative assessment state for a learner dimension."""

    UNKNOWN = "unknown"
    NOT_APPLICABLE = "not_applicable"
    ASSESSED = "assessed"


class LearnerDimension(StrEnum):
    """Standard Saraswati learner qualitative dimensions."""

    RECOGNITION = "recognition"
    CONCEPTUAL_INTUITION = "conceptual_intuition"
    FORMAL_DERIVATION = "formal_derivation"
    PROBLEM_SOLVING = "problem_solving"
    RETENTION = "retention"


# =============================================================================
# Validation and Helper Functions
# =============================================================================


def _check_safe_text(text: str) -> None:
    """Inspect text for prompt injections, directory traversals, and executable code."""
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
    ):
        raise NextNodeProgressSecurityError()

    for pattern in _RE_PROMPT_INJECTIONS:
        if pattern.search(text):
            raise NextNodeProgressSecurityError()


def _validate_exact_uuid(val: Any) -> UUID:
    """Validate exact UUID instance or canonical lowercase 36-char UUID string."""
    if type(val) is UUID and not isinstance(val, bool):
        if not (0 <= val.int < (1 << 128)):
            raise NextNodeProgressValidationError()
        return val

    if type(val) is str and not isinstance(val, bool):
        if len(val) != 36 or not _CANONICAL_UUID_RE.fullmatch(val):
            raise NextNodeProgressValidationError()
        try:
            parsed = UUID(val)
            if str(parsed) != val:
                raise NextNodeProgressValidationError()
            return parsed
        except Exception:
            raise NextNodeProgressValidationError() from None

    raise NextNodeProgressValidationError()


def _validate_bounded_str(
    val: Any,
    *,
    min_len: int,
    max_len: int,
    allow_newlines: bool = True,
    strip: bool = True,
) -> str:
    """Validate strict string type, length bounds, printable characters, and safe text."""
    if type(val) is not str or isinstance(val, bool):
        raise NextNodeProgressValidationError()
    cleaned = val.strip() if strip else val
    length = len(cleaned)
    if length < min_len or length > max_len:
        raise NextNodeProgressValidationError()
    if min_len == 0 and length == 0:
        return ""
    if "\x00" in cleaned:
        raise NextNodeProgressValidationError()
    for ch in cleaned:
        code = ord(ch)
        if (code < 0x20 and code not in (0x09, 0x0A, 0x0D)) or code == 0x7F:
            raise NextNodeProgressValidationError()
        if 0xD800 <= code <= 0xDFFF:
            raise NextNodeProgressValidationError()
        if not allow_newlines and code in (0x0A, 0x0D):
            raise NextNodeProgressValidationError()
    if cleaned.isspace() or not cleaned:
        raise NextNodeProgressValidationError()
    _check_safe_text(cleaned)
    return cleaned


def _validate_int_bound(val: Any, *, min_val: int, max_val: int) -> int:
    """Validate strict integer within bounds, strictly rejecting bool."""
    if type(val) is not int or isinstance(val, bool):
        raise NextNodeProgressValidationError()
    if val < min_val or val > max_val:
        raise NextNodeProgressValidationError()
    return val


def normalize_concept_key(text: str) -> str:
    """Deterministically derive a canonical concept key from concept title or topic.

    Converts to lowercase, strips leading/trailing whitespace, and collapses internal
    whitespace sequences to a single space.
    """
    if type(text) is not str or isinstance(text, bool):
        raise NextNodeProgressValidationError()
    _check_safe_text(text)
    cleaned = " ".join(text.strip().split())
    if not cleaned:
        raise NextNodeProgressValidationError()
    return cleaned.lower()


def _normalize_edge_type(val: Any) -> ProgressEdgeType:
    """Strictly normalize and validate edge type."""
    if type(val) is ProgressEdgeType:
        return val
    if EdgeType is not None and type(val) is EdgeType:
        try:
            return ProgressEdgeType(val.value)
        except ValueError:
            raise NextNodeProgressValidationError() from None
    if _PFEdgeType is not None and type(val) is _PFEdgeType:
        try:
            return ProgressEdgeType(val.value)
        except ValueError:
            raise NextNodeProgressValidationError() from None
    if _PLEdgeType is not None and type(val) is _PLEdgeType:
        try:
            return ProgressEdgeType(val.value)
        except ValueError:
            raise NextNodeProgressValidationError() from None
    if type(val) is str and not isinstance(val, bool):
        try:
            return ProgressEdgeType(val)
        except ValueError:
            raise NextNodeProgressValidationError() from None
    raise NextNodeProgressValidationError()


def _normalize_handling_status(val: Any) -> NodeHandlingStatus:
    """Strictly normalize and validate node handling status."""
    if type(val) is NodeHandlingStatus:
        return val
    if type(val) is str and not isinstance(val, bool):
        try:
            return NodeHandlingStatus(val)
        except ValueError:
            raise NextNodeProgressValidationError() from None
    raise NextNodeProgressValidationError()


def _normalize_progress_action(val: Any) -> ProgressAction:
    """Strictly normalize and validate progress action."""
    if type(val) is ProgressAction:
        return val
    if type(val) is str and not isinstance(val, bool):
        try:
            return ProgressAction(val)
        except ValueError:
            raise NextNodeProgressValidationError() from None
    raise NextNodeProgressValidationError()


def _normalize_dimension_state(val: Any) -> DimensionAssessmentState:
    """Strictly normalize and validate dimension assessment state."""
    if type(val) is DimensionAssessmentState:
        return val
    if type(val) is str and not isinstance(val, bool):
        try:
            return DimensionAssessmentState(val)
        except ValueError:
            raise NextNodeProgressValidationError() from None
    raise NextNodeProgressValidationError()


def _normalize_learner_dimension(val: Any) -> LearnerDimension:
    """Strictly normalize and validate learner dimension name."""
    if type(val) is LearnerDimension:
        return val
    if type(val) is str and not isinstance(val, bool):
        try:
            return LearnerDimension(val)
        except ValueError:
            raise NextNodeProgressValidationError() from None
    raise NextNodeProgressValidationError()


# =============================================================================
# Data Transfer Objects
# =============================================================================


@dataclass(frozen=True, slots=True, repr=False)
class DimensionEvidenceRecord:
    """Immutable evidence record for a learner dimension assessment.

    Attributes:
        is_sound: Whether the demonstrated reasoning was logically sound.
        observation: Safe descriptive observation of the learner's response.
        quote: Optional verbatim quote grounding the observation.
    """

    is_sound: bool
    observation: str
    quote: str | None = None

    def __post_init__(self) -> None:
        try:
            if type(self.is_sound) is not bool:
                raise NextNodeProgressValidationError()

            norm_obs = _validate_bounded_str(
                self.observation,
                min_len=MIN_OBSERVATION_CHARS,
                max_len=MAX_OBSERVATION_CHARS,
            )
            norm_quote = None
            if self.quote is not None:
                norm_quote = _validate_bounded_str(
                    self.quote,
                    min_len=MIN_QUOTE_CHARS,
                    max_len=MAX_QUOTE_CHARS,
                )

            object.__setattr__(self, "observation", norm_obs)
            object.__setattr__(self, "quote", norm_quote)
        except NextNodeProgressError:
            raise
        except Exception:
            raise NextNodeProgressValidationError() from None

    def __repr__(self) -> str:
        return "DimensionEvidenceRecord()"

    def __str__(self) -> str:
        return "DimensionEvidenceRecord()"

    def to_dict(self) -> dict[str, Any]:
        """Convert evidence record to deterministic dictionary."""
        return {
            "is_sound": self.is_sound,
            "observation": self.observation,
            "quote": self.quote,
        }

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> DimensionEvidenceRecord:
        """Construct from dictionary, rejecting unknown fields."""
        if not isinstance(data, (dict, Mapping)):
            raise NextNodeProgressValidationError()
        allowed = {"is_sound", "observation", "quote"}
        if set(data.keys()) - allowed:
            raise NextNodeProgressValidationError()
        return cls(
            is_sound=data.get("is_sound"),  # type: ignore[arg-type]
            observation=data.get("observation"),  # type: ignore[arg-type]
            quote=data.get("quote"),
        )


@dataclass(frozen=True, slots=True, repr=False)
class NodeDimensionState:
    """Immutable assessment record across a specific qualitative learner dimension.

    Attributes:
        dimension: Learner dimension identifier.
        state: Assessment status ('unknown', 'not_applicable', 'assessed').
        evidence: Tuple of verified evidence records.
        is_uncertain: Whether uncertainty exists regarding learner mastery.
        confidence: Optional numeric confidence score between 0.0 and 1.0.
        reasoning: Optional safe text detailing the evaluation reasoning.
    """

    dimension: str
    state: str = DimensionAssessmentState.UNKNOWN.value
    evidence: tuple[DimensionEvidenceRecord, ...] = ()
    is_uncertain: bool = False
    confidence: float | None = None
    reasoning: str | None = None

    def __post_init__(self) -> None:
        try:
            norm_dim = _normalize_learner_dimension(self.dimension).value
            norm_state = _normalize_dimension_state(self.state).value

            if type(self.is_uncertain) is not bool:
                raise NextNodeProgressValidationError()

            norm_conf = None
            if self.confidence is not None:
                if (
                    not isinstance(self.confidence, (int, float))
                    or isinstance(self.confidence, bool)
                    or self.confidence < 0.0
                    or self.confidence > 1.0
                ):
                    raise NextNodeProgressValidationError()
                norm_conf = float(self.confidence)

            norm_reasoning = None
            if self.reasoning is not None:
                norm_reasoning = _validate_bounded_str(
                    self.reasoning,
                    min_len=MIN_REASON_CHARS,
                    max_len=MAX_REASON_CHARS,
                )

            if not isinstance(self.evidence, (tuple, list)):
                raise NextNodeProgressValidationError()

            clean_evidence: list[DimensionEvidenceRecord] = []
            for ev in self.evidence:
                if type(ev) is DimensionEvidenceRecord:
                    clean_evidence.append(ev)
                elif isinstance(ev, (dict, Mapping)):
                    clean_evidence.append(DimensionEvidenceRecord.from_dict(ev))
                else:
                    raise NextNodeProgressValidationError()

            # Rule: Assessed dimensions require at least one evidence record
            if norm_state == DimensionAssessmentState.ASSESSED.value and not clean_evidence:
                raise NextNodeProgressValidationError()

            # Rule: Unknown or not-applicable dimensions cannot have evidence
            if norm_state != DimensionAssessmentState.ASSESSED.value and clean_evidence:
                raise NextNodeProgressValidationError()

            object.__setattr__(self, "dimension", norm_dim)
            object.__setattr__(self, "state", norm_state)
            object.__setattr__(self, "evidence", tuple(clean_evidence))
            object.__setattr__(self, "confidence", norm_conf)
            object.__setattr__(self, "reasoning", norm_reasoning)
        except NextNodeProgressError:
            raise
        except Exception:
            raise NextNodeProgressValidationError() from None

    def __repr__(self) -> str:
        return "NodeDimensionState()"

    def __str__(self) -> str:
        return "NodeDimensionState()"

    def to_dict(self) -> dict[str, Any]:
        """Convert dimension state to deterministic dictionary."""
        return {
            "confidence": self.confidence,
            "dimension": self.dimension,
            "evidence": [ev.to_dict() for ev in self.evidence],
            "is_uncertain": self.is_uncertain,
            "reasoning": self.reasoning,
            "state": self.state,
        }

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> NodeDimensionState:
        """Construct from dictionary, rejecting unknown fields."""
        if not isinstance(data, (dict, Mapping)):
            raise NextNodeProgressValidationError()
        allowed = {"confidence", "dimension", "evidence", "is_uncertain", "reasoning", "state"}
        if set(data.keys()) - allowed:
            raise NextNodeProgressValidationError()
        return cls(
            confidence=data.get("confidence"),
            dimension=data.get("dimension"),  # type: ignore[arg-type]
            evidence=data.get("evidence", ()),
            is_uncertain=data.get("is_uncertain", False),
            reasoning=data.get("reasoning"),
            state=data.get("state", DimensionAssessmentState.UNKNOWN.value),
        )


def _is_dimension_mastered(dimensions: Sequence[NodeDimensionState]) -> bool:
    """Pure evaluation verifying whether dimension records prove genuine mastery.

    In Saraswati, mastery requires:
    1. At least one assessed dimension.
    2. All applicable dimensions are assessed and sound (all evidence records are sound).
    3. No dimension has uncertainty or confidence below 0.7.
    4. Missing, unknown, or unsound evidence is NEVER treated as mastery.
    """
    if not dimensions:
        return False

    dim_map: dict[str, NodeDimensionState] = {d.dimension: d for d in dimensions}
    assessed_count = 0

    for dim_name in LEARNER_DIMENSIONS:
        if dim_name not in dim_map:
            # Missing dimension evidence -> never mastery
            return False

        d = dim_map[dim_name]
        if d.state == DimensionAssessmentState.UNKNOWN.value:
            # Unknown dimension evidence -> never mastery
            return False

        if d.state == DimensionAssessmentState.NOT_APPLICABLE.value:
            continue

        if d.state == DimensionAssessmentState.ASSESSED.value:
            if d.is_uncertain:
                return False
            if d.confidence is not None and d.confidence < 0.7:
                return False
            if not d.evidence:
                return False
            if any(not ev.is_sound for ev in d.evidence):
                return False
            assessed_count += 1

    return assessed_count > 0


@dataclass(frozen=True, slots=True, repr=False)
class NodeHandlingState:
    """Immutable handling and mastery lifecycle state for a concept node.

    Attributes:
        node_id: Canonical UUID of the concept node.
        status: Lifecycle handling status (unvisited, in_progress, handled, mastered, not_applicable).
        dimensions: Tuple of learner dimension assessments.
        notes: Optional safe descriptive notes.
    """

    node_id: UUID
    status: NodeHandlingStatus = NodeHandlingStatus.UNVISITED
    dimensions: tuple[NodeDimensionState, ...] = ()
    notes: str | None = None

    def __post_init__(self) -> None:
        try:
            norm_node_id = _validate_exact_uuid(self.node_id)
            norm_status = _normalize_handling_status(self.status)

            norm_notes = None
            if self.notes is not None:
                norm_notes = _validate_bounded_str(
                    self.notes,
                    min_len=0,
                    max_len=MAX_NOTES_CHARS,
                )

            if not isinstance(self.dimensions, (tuple, list)):
                raise NextNodeProgressValidationError()

            clean_dims: list[NodeDimensionState] = []
            seen_dims: set[str] = set()
            for d in self.dimensions:
                dim_obj: NodeDimensionState
                if type(d) is NodeDimensionState:
                    dim_obj = d
                elif isinstance(d, (dict, Mapping)):
                    dim_obj = NodeDimensionState.from_dict(d)
                else:
                    raise NextNodeProgressValidationError()

                if dim_obj.dimension in seen_dims:
                    raise NextNodeProgressValidationError()
                seen_dims.add(dim_obj.dimension)
                clean_dims.append(dim_obj)

            clean_dims.sort(key=lambda x: x.dimension)

            # Rule: Never infer or claim mastery from missing/unknown evidence
            if norm_status == NodeHandlingStatus.MASTERED and clean_dims:
                if not _is_dimension_mastered(clean_dims):
                    raise NextNodeProgressValidationError()

            object.__setattr__(self, "node_id", norm_node_id)
            object.__setattr__(self, "status", norm_status)
            object.__setattr__(self, "dimensions", tuple(clean_dims))
            object.__setattr__(self, "notes", norm_notes)
        except NextNodeProgressError:
            raise
        except Exception:
            raise NextNodeProgressValidationError() from None

    @property
    def is_satisfied(self) -> bool:
        """Return True if this node satisfies prerequisite requirements for dependents."""
        return self.status in (
            NodeHandlingStatus.HANDLED,
            NodeHandlingStatus.MASTERED,
            NodeHandlingStatus.NOT_APPLICABLE,
        )

    def __repr__(self) -> str:
        return "NodeHandlingState()"

    def __str__(self) -> str:
        return "NodeHandlingState()"

    def to_dict(self) -> dict[str, Any]:
        """Convert node handling state to deterministic dictionary."""
        return {
            "dimensions": [d.to_dict() for d in self.dimensions],
            "node_id": str(self.node_id),
            "notes": self.notes,
            "status": self.status.value,
        }

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> NodeHandlingState:
        """Construct from dictionary, rejecting unknown fields."""
        if not isinstance(data, (dict, Mapping)):
            raise NextNodeProgressValidationError()
        allowed = {"dimensions", "node_id", "notes", "status"}
        if set(data.keys()) - allowed:
            raise NextNodeProgressValidationError()
        return cls(
            dimensions=data.get("dimensions", ()),
            node_id=data.get("node_id"),  # type: ignore[arg-type]
            notes=data.get("notes"),
            status=data.get("status", NodeHandlingStatus.UNVISITED),
        )


@dataclass(frozen=True, slots=True, repr=False)
class ProgressConceptNode:
    """Immutable owner-scoped concept node in a lesson plan progress graph.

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
            )
            norm_key = normalize_concept_key(self.canonical_key)
            norm_desc = _validate_bounded_str(
                self.description,
                min_len=0,
                max_len=MAX_DESCRIPTION_CHARS,
            )
            if type(self.is_target) is not bool:
                raise NextNodeProgressValidationError()

            object.__setattr__(self, "id", norm_id)
            object.__setattr__(self, "owner_id", norm_owner)
            object.__setattr__(self, "title", norm_title)
            object.__setattr__(self, "canonical_key", norm_key)
            object.__setattr__(self, "description", norm_desc)
        except NextNodeProgressError:
            raise
        except Exception:
            raise NextNodeProgressValidationError() from None

    @property
    def node_id(self) -> UUID:
        """Alias conforming to graph schema conventions."""
        return self.id

    def __repr__(self) -> str:
        return "ProgressConceptNode()"

    def __str__(self) -> str:
        return "ProgressConceptNode()"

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
    def from_dict(cls, data: Mapping[str, Any]) -> ProgressConceptNode:
        """Construct from dictionary, rejecting unknown fields and supporting aliases."""
        if not isinstance(data, (dict, Mapping)):
            raise NextNodeProgressValidationError()
        allowed = {"canonical_key", "description", "id", "is_target", "node_id", "owner_id", "title"}
        if set(data.keys()) - allowed:
            raise NextNodeProgressValidationError()

        nid = data.get("id") or data.get("node_id")
        title = data.get("title")
        key = data.get("canonical_key")
        if key is None and title is not None and isinstance(title, str):
            key = normalize_concept_key(title)

        return cls(
            canonical_key=key,  # type: ignore[arg-type]
            description=data.get("description", ""),
            id=nid,  # type: ignore[arg-type]
            is_target=data.get("is_target", False),
            owner_id=data.get("owner_id"),  # type: ignore[arg-type]
            title=title,  # type: ignore[arg-type]
        )


ProgressNode = ProgressConceptNode


@dataclass(frozen=True, slots=True, repr=False)
class ProgressEdge:
    """Immutable directed graph edge representing a prerequisite relationship.

    In Saraswati, prerequisite edges are directed from prerequisite -> dependent
    (source_id is the prerequisite that must be handled before target_id).

    Attributes:
        source_id: Canonical UUID of the prerequisite concept.
        target_id: Canonical UUID of the dependent concept.
        edge_type: Relationship type (prerequisite_of, implies, derived_from, generalizes).
        id: Optional unique edge UUID.
    """

    source_id: UUID
    target_id: UUID
    edge_type: ProgressEdgeType = ProgressEdgeType.PREREQUISITE_OF
    id: UUID | None = None

    def __post_init__(self) -> None:
        try:
            norm_src = _validate_exact_uuid(self.source_id)
            norm_tgt = _validate_exact_uuid(self.target_id)
            if norm_src == norm_tgt:
                raise NextNodeProgressValidationError()

            norm_type = _normalize_edge_type(self.edge_type)
            norm_id = None
            if self.id is not None:
                norm_id = _validate_exact_uuid(self.id)

            object.__setattr__(self, "source_id", norm_src)
            object.__setattr__(self, "target_id", norm_tgt)
            object.__setattr__(self, "edge_type", norm_type)
            object.__setattr__(self, "id", norm_id)
        except NextNodeProgressError:
            raise
        except Exception:
            raise NextNodeProgressValidationError() from None

    @property
    def source_concept_id(self) -> UUID:
        """Alias conforming to graph schema conventions."""
        return self.source_id

    @property
    def target_concept_id(self) -> UUID:
        """Alias conforming to graph schema conventions."""
        return self.target_id

    def __repr__(self) -> str:
        return "ProgressEdge()"

    def __str__(self) -> str:
        return "ProgressEdge()"

    def to_dict(self) -> dict[str, Any]:
        """Convert edge to deterministic dictionary."""
        return {
            "edge_type": self.edge_type.value,
            "id": str(self.id) if self.id is not None else None,
            "source_id": str(self.source_id),
            "target_id": str(self.target_id),
        }

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> ProgressEdge:
        """Construct from dictionary, rejecting unknown fields and supporting aliases."""
        if not isinstance(data, (dict, Mapping)):
            raise NextNodeProgressValidationError()
        allowed = {
            "edge_id",
            "edge_type",
            "id",
            "source_concept_id",
            "source_id",
            "target_concept_id",
            "target_id",
        }
        if set(data.keys()) - allowed:
            raise NextNodeProgressValidationError()

        src = data.get("source_id") or data.get("source_concept_id")
        tgt = data.get("target_id") or data.get("target_concept_id")
        eid = data.get("id") or data.get("edge_id")
        etype = data.get("edge_type", ProgressEdgeType.PREREQUISITE_OF)

        return cls(
            edge_type=etype,
            id=eid,
            source_id=src,  # type: ignore[arg-type]
            target_id=tgt,  # type: ignore[arg-type]
        )


@dataclass(frozen=True, slots=True, repr=False)
class BlockedReason:
    """Immutable explanation detailing why a node is blocked from progression.

    Attributes:
        node_id: Canonical UUID of the blocked node.
        blocked_by_node_ids: Deterministically ordered tuple of unsatisfied prerequisite UUIDs.
        reason: Safe descriptive text explaining the blocker.
    """

    node_id: UUID
    blocked_by_node_ids: tuple[UUID, ...]
    reason: str

    def __post_init__(self) -> None:
        try:
            norm_node_id = _validate_exact_uuid(self.node_id)
            if not isinstance(self.blocked_by_node_ids, (tuple, list)):
                raise NextNodeProgressValidationError()
            if not self.blocked_by_node_ids:
                raise NextNodeProgressValidationError()

            clean_blockers = [
                _validate_exact_uuid(pid) for pid in self.blocked_by_node_ids
            ]
            clean_blockers.sort(key=str)

            norm_reason = _validate_bounded_str(
                self.reason,
                min_len=MIN_REASON_CHARS,
                max_len=MAX_REASON_CHARS,
            )

            object.__setattr__(self, "node_id", norm_node_id)
            object.__setattr__(self, "blocked_by_node_ids", tuple(clean_blockers))
            object.__setattr__(self, "reason", norm_reason)
        except NextNodeProgressError:
            raise
        except Exception:
            raise NextNodeProgressValidationError() from None

    @property
    def unhandled_prerequisites(self) -> tuple[UUID, ...]:
        """Alias conforming to blocked prerequisite conventions."""
        return self.blocked_by_node_ids

    def __repr__(self) -> str:
        return "BlockedReason()"

    def __str__(self) -> str:
        return "BlockedReason()"

    def to_dict(self) -> dict[str, Any]:
        """Convert blocked reason to deterministic dictionary."""
        return {
            "blocked_by_node_ids": [str(nid) for nid in self.blocked_by_node_ids],
            "node_id": str(self.node_id),
            "reason": self.reason,
        }

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> BlockedReason:
        """Construct from dictionary, rejecting unknown fields."""
        if not isinstance(data, (dict, Mapping)):
            raise NextNodeProgressValidationError()
        allowed = {"blocked_by_node_ids", "node_id", "reason", "unhandled_prerequisites"}
        if set(data.keys()) - allowed:
            raise NextNodeProgressValidationError()

        blockers = data.get("blocked_by_node_ids") or data.get("unhandled_prerequisites")
        return cls(
            blocked_by_node_ids=blockers,  # type: ignore[arg-type]
            node_id=data.get("node_id"),  # type: ignore[arg-type]
            reason=data.get("reason"),  # type: ignore[arg-type]
        )


@dataclass(frozen=True, slots=True, repr=False)
class EligibleNode:
    """Immutable view of a node whose prerequisites are fully satisfied.

    Attributes:
        node_id: Canonical UUID of the eligible concept node.
        canonical_key: Canonical normalized concept key.
        title: Concept title.
        is_target: Whether this node is the lesson plan target concept.
        satisfied_prerequisites: Deterministically ordered tuple of satisfied prerequisite UUIDs.
    """

    node_id: UUID
    canonical_key: str
    title: str
    is_target: bool
    satisfied_prerequisites: tuple[UUID, ...] = ()

    def __post_init__(self) -> None:
        try:
            norm_node_id = _validate_exact_uuid(self.node_id)
            norm_title = _validate_bounded_str(
                self.title,
                min_len=MIN_TITLE_CHARS,
                max_len=MAX_TITLE_CHARS,
            )
            norm_key = normalize_concept_key(self.canonical_key)
            if type(self.is_target) is not bool:
                raise NextNodeProgressValidationError()

            if not isinstance(self.satisfied_prerequisites, (tuple, list)):
                raise NextNodeProgressValidationError()

            clean_prereqs = [
                _validate_exact_uuid(pid) for pid in self.satisfied_prerequisites
            ]
            clean_prereqs.sort(key=str)

            object.__setattr__(self, "node_id", norm_node_id)
            object.__setattr__(self, "canonical_key", norm_key)
            object.__setattr__(self, "title", norm_title)
            object.__setattr__(self, "satisfied_prerequisites", tuple(clean_prereqs))
        except NextNodeProgressError:
            raise
        except Exception:
            raise NextNodeProgressValidationError() from None

    def __repr__(self) -> str:
        return "EligibleNode()"

    def __str__(self) -> str:
        return "EligibleNode()"

    def to_dict(self) -> dict[str, Any]:
        """Convert eligible node to deterministic dictionary."""
        return {
            "canonical_key": self.canonical_key,
            "is_target": self.is_target,
            "node_id": str(self.node_id),
            "satisfied_prerequisites": [str(pid) for pid in self.satisfied_prerequisites],
            "title": self.title,
        }

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> EligibleNode:
        """Construct from dictionary, rejecting unknown fields."""
        if not isinstance(data, (dict, Mapping)):
            raise NextNodeProgressValidationError()
        allowed = {"canonical_key", "is_target", "node_id", "satisfied_prerequisites", "title"}
        if set(data.keys()) - allowed:
            raise NextNodeProgressValidationError()
        return cls(
            canonical_key=data.get("canonical_key"),  # type: ignore[arg-type]
            is_target=data.get("is_target", False),
            node_id=data.get("node_id"),  # type: ignore[arg-type]
            satisfied_prerequisites=data.get("satisfied_prerequisites", ()),
            title=data.get("title"),  # type: ignore[arg-type]
        )


@dataclass(frozen=True, slots=True, repr=False)
class ProgressHistoryEntry:
    """Immutable audit record of a step taken in the lesson plan progression.

    Attributes:
        step_index: Deterministic non-negative sequence index.
        action: Executed action (initialize, advance, inspect, handling_update, complete).
        node_id: Node involved in the action, if any.
        previous_current_node_id: Pre-action progression node.
        new_current_node_id: Post-action progression node.
        status_before: Node status before the action.
        status_after: Node status after the action.
        details: Safe descriptive details.
    """

    step_index: int
    action: ProgressAction
    node_id: UUID | None = None
    previous_current_node_id: UUID | None = None
    new_current_node_id: UUID | None = None
    status_before: NodeHandlingStatus | None = None
    status_after: NodeHandlingStatus | None = None
    details: str = ""

    def __post_init__(self) -> None:
        try:
            norm_step = _validate_int_bound(
                self.step_index, min_val=0, max_val=MAX_MAX_HISTORY
            )
            norm_action = _normalize_progress_action(self.action)

            norm_nid = None
            if self.node_id is not None:
                norm_nid = _validate_exact_uuid(self.node_id)

            norm_prev = None
            if self.previous_current_node_id is not None:
                norm_prev = _validate_exact_uuid(self.previous_current_node_id)

            norm_new = None
            if self.new_current_node_id is not None:
                norm_new = _validate_exact_uuid(self.new_current_node_id)

            norm_sb = None
            if self.status_before is not None:
                norm_sb = _normalize_handling_status(self.status_before)

            norm_sa = None
            if self.status_after is not None:
                norm_sa = _normalize_handling_status(self.status_after)

            norm_details = _validate_bounded_str(
                self.details,
                min_len=0,
                max_len=MAX_REASON_CHARS,
            )

            object.__setattr__(self, "step_index", norm_step)
            object.__setattr__(self, "action", norm_action)
            object.__setattr__(self, "node_id", norm_nid)
            object.__setattr__(self, "previous_current_node_id", norm_prev)
            object.__setattr__(self, "new_current_node_id", norm_new)
            object.__setattr__(self, "status_before", norm_sb)
            object.__setattr__(self, "status_after", norm_sa)
            object.__setattr__(self, "details", norm_details)
        except NextNodeProgressError:
            raise
        except Exception:
            raise NextNodeProgressValidationError() from None

    def __repr__(self) -> str:
        return "ProgressHistoryEntry()"

    def __str__(self) -> str:
        return "ProgressHistoryEntry()"

    def to_dict(self) -> dict[str, Any]:
        """Convert history entry to deterministic dictionary."""
        return {
            "action": self.action.value,
            "details": self.details,
            "new_current_node_id": str(self.new_current_node_id)
            if self.new_current_node_id is not None
            else None,
            "node_id": str(self.node_id) if self.node_id is not None else None,
            "previous_current_node_id": str(self.previous_current_node_id)
            if self.previous_current_node_id is not None
            else None,
            "status_after": self.status_after.value
            if self.status_after is not None
            else None,
            "status_before": self.status_before.value
            if self.status_before is not None
            else None,
            "step_index": self.step_index,
        }

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> ProgressHistoryEntry:
        """Construct from dictionary, rejecting unknown fields."""
        if not isinstance(data, (dict, Mapping)):
            raise NextNodeProgressValidationError()
        allowed = {
            "action",
            "details",
            "new_current_node_id",
            "node_id",
            "previous_current_node_id",
            "status_after",
            "status_before",
            "step_index",
        }
        if set(data.keys()) - allowed:
            raise NextNodeProgressValidationError()
        return cls(
            action=data.get("action"),  # type: ignore[arg-type]
            details=data.get("details", ""),
            new_current_node_id=data.get("new_current_node_id"),
            node_id=data.get("node_id"),
            previous_current_node_id=data.get("previous_current_node_id"),
            status_after=data.get("status_after"),
            status_before=data.get("status_before"),
            step_index=data.get("step_index"),  # type: ignore[arg-type]
        )


@dataclass(frozen=True, slots=True, repr=False)
class NodeHandlingUpdate:
    """Immutable input request for updating a node's handling or assessment state.

    Attributes:
        node_id: Canonical UUID of the node to update.
        status: Optional explicit lifecycle status update.
        dimensions: Optional sequence of dimension assessment records.
        notes: Optional safe descriptive notes.
    """

    node_id: UUID
    status: NodeHandlingStatus | None = None
    dimensions: tuple[NodeDimensionState, ...] = ()
    notes: str | None = None

    def __post_init__(self) -> None:
        try:
            norm_node_id = _validate_exact_uuid(self.node_id)

            norm_status = None
            if self.status is not None:
                norm_status = _normalize_handling_status(self.status)

            norm_notes = None
            if self.notes is not None:
                norm_notes = _validate_bounded_str(
                    self.notes,
                    min_len=0,
                    max_len=MAX_NOTES_CHARS,
                )

            if not isinstance(self.dimensions, (tuple, list)):
                raise NextNodeProgressValidationError()

            clean_dims: list[NodeDimensionState] = []
            seen_dims: set[str] = set()
            for d in self.dimensions:
                dim_obj: NodeDimensionState
                if type(d) is NodeDimensionState:
                    dim_obj = d
                elif isinstance(d, (dict, Mapping)):
                    dim_obj = NodeDimensionState.from_dict(d)
                else:
                    raise NextNodeProgressValidationError()

                if dim_obj.dimension in seen_dims:
                    raise NextNodeProgressValidationError()
                seen_dims.add(dim_obj.dimension)
                clean_dims.append(dim_obj)

            clean_dims.sort(key=lambda x: x.dimension)

            # Rule: Never infer or claim mastery from missing/unknown evidence
            if norm_status == NodeHandlingStatus.MASTERED and clean_dims:
                if not _is_dimension_mastered(clean_dims):
                    raise NextNodeProgressValidationError()

            object.__setattr__(self, "node_id", norm_node_id)
            object.__setattr__(self, "status", norm_status)
            object.__setattr__(self, "dimensions", tuple(clean_dims))
            object.__setattr__(self, "notes", norm_notes)
        except NextNodeProgressError:
            raise
        except Exception:
            raise NextNodeProgressValidationError() from None

    def __repr__(self) -> str:
        return "NodeHandlingUpdate()"

    def __str__(self) -> str:
        return "NodeHandlingUpdate()"

    def to_dict(self) -> dict[str, Any]:
        """Convert update to deterministic dictionary."""
        return {
            "dimensions": [d.to_dict() for d in self.dimensions],
            "node_id": str(self.node_id),
            "notes": self.notes,
            "status": self.status.value if self.status is not None else None,
        }

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> NodeHandlingUpdate:
        """Construct from dictionary, rejecting unknown fields."""
        if not isinstance(data, (dict, Mapping)):
            raise NextNodeProgressValidationError()
        allowed = {"dimensions", "node_id", "notes", "status"}
        if set(data.keys()) - allowed:
            raise NextNodeProgressValidationError()
        return cls(
            dimensions=data.get("dimensions", ()),
            node_id=data.get("node_id"),  # type: ignore[arg-type]
            notes=data.get("notes"),
            status=data.get("status"),
        )


def _detect_cycles_and_validate_edges(
    node_ids: set[UUID], edges: Sequence[ProgressEdge]
) -> None:
    """Detect self-loops, endpoint existence, duplicate edges, and directed cycles.

    Raises NextNodeProgressValidationError if any cycle or topological defect exists.
    """
    in_degree: dict[UUID, int] = {nid: 0 for nid in node_ids}
    adj: dict[UUID, list[UUID]] = {nid: [] for nid in node_ids}
    seen_edges: set[tuple[UUID, UUID, str]] = set()

    for e in edges:
        if e.source_id not in node_ids or e.target_id not in node_ids:
            raise NextNodeProgressValidationError()
        if e.source_id == e.target_id:
            raise NextNodeProgressValidationError()

        ekey = (e.source_id, e.target_id, e.edge_type.value)
        if ekey in seen_edges:
            raise NextNodeProgressValidationError()
        seen_edges.add(ekey)

        adj[e.source_id].append(e.target_id)
        in_degree[e.target_id] += 1

    # Kahn's algorithm for directed cycle detection
    queue = deque([nid for nid, deg in in_degree.items() if deg == 0])
    visited_count = 0
    while queue:
        curr = queue.popleft()
        visited_count += 1
        for neighbor in adj[curr]:
            in_degree[neighbor] -= 1
            if in_degree[neighbor] == 0:
                queue.append(neighbor)

    if visited_count != len(node_ids):
        # Topological cycle detected
        raise NextNodeProgressValidationError()


@dataclass(frozen=True, slots=True, repr=False)
class ProgressPlanGraph:
    """Immutable topology specification of a lesson plan DAG.

    Attributes:
        owner_id: Strict owner UUID.
        target_id: Canonical target concept UUID.
        nodes: Deterministically ordered tuple of concept nodes.
        edges: Deterministically ordered tuple of prerequisite edges.
        plan_id: Optional lesson plan UUID.
    """

    owner_id: UUID
    target_id: UUID
    nodes: tuple[ProgressConceptNode, ...]
    edges: tuple[ProgressEdge, ...] = ()
    plan_id: UUID | None = None

    def __post_init__(self) -> None:
        try:
            norm_owner = _validate_exact_uuid(self.owner_id)
            norm_target = _validate_exact_uuid(self.target_id)

            norm_plan_id = None
            if self.plan_id is not None:
                norm_plan_id = _validate_exact_uuid(self.plan_id)

            if not isinstance(self.nodes, (tuple, list)):
                raise NextNodeProgressValidationError()
            if not self.nodes:
                raise NextNodeProgressValidationError()
            if len(self.nodes) > MAX_MAX_NODES:
                raise NextNodeProgressValidationError()

            clean_nodes: list[ProgressConceptNode] = []
            node_id_set: set[UUID] = set()
            for n in self.nodes:
                node: ProgressConceptNode
                if type(n) is ProgressConceptNode:
                    node = n
                elif isinstance(n, (dict, Mapping)):
                    node = ProgressConceptNode.from_dict(n)
                else:
                    raise NextNodeProgressValidationError()

                if node.owner_id != norm_owner:
                    raise NextNodeProgressValidationError()
                if node.id in node_id_set:
                    raise NextNodeProgressValidationError()

                node_id_set.add(node.id)
                clean_nodes.append(node)

            if norm_target not in node_id_set:
                raise NextNodeProgressValidationError()

            if not isinstance(self.edges, (tuple, list)):
                raise NextNodeProgressValidationError()
            if len(self.edges) > MAX_MAX_EDGES:
                raise NextNodeProgressValidationError()

            clean_edges: list[ProgressEdge] = []
            for e in self.edges:
                edge: ProgressEdge
                if type(e) is ProgressEdge:
                    edge = e
                elif isinstance(e, (dict, Mapping)):
                    edge = ProgressEdge.from_dict(e)
                else:
                    raise NextNodeProgressValidationError()
                clean_edges.append(edge)

            # Cycle and topology validation
            _detect_cycles_and_validate_edges(node_id_set, clean_edges)

            # Sort nodes: target node first, other nodes sorted by (canonical_key, str(id))
            target_node = next(n for n in clean_nodes if n.id == norm_target)
            other_nodes = sorted(
                (n for n in clean_nodes if n.id != norm_target),
                key=lambda n: (n.canonical_key, str(n.id)),
            )
            deterministic_nodes = (target_node, *other_nodes)

            clean_edges.sort(
                key=lambda e: (str(e.source_id), str(e.target_id), e.edge_type.value)
            )

            object.__setattr__(self, "owner_id", norm_owner)
            object.__setattr__(self, "target_id", norm_target)
            object.__setattr__(self, "nodes", deterministic_nodes)
            object.__setattr__(self, "edges", tuple(clean_edges))
            object.__setattr__(self, "plan_id", norm_plan_id)
        except NextNodeProgressError:
            raise
        except Exception:
            raise NextNodeProgressValidationError() from None

    def __repr__(self) -> str:
        return "ProgressPlanGraph()"

    def __str__(self) -> str:
        return "ProgressPlanGraph()"

    def to_dict(self) -> dict[str, Any]:
        """Convert graph to deterministic dictionary."""
        return {
            "edges": [e.to_dict() for e in self.edges],
            "nodes": [n.to_dict() for n in self.nodes],
            "owner_id": str(self.owner_id),
            "plan_id": str(self.plan_id) if self.plan_id is not None else None,
            "target_id": str(self.target_id),
        }

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> ProgressPlanGraph:
        """Construct from dictionary, rejecting unknown fields."""
        if not isinstance(data, (dict, Mapping)):
            raise NextNodeProgressValidationError()
        allowed = {"edges", "nodes", "owner_id", "plan_id", "target_id"}
        if set(data.keys()) - allowed:
            raise NextNodeProgressValidationError()
        return cls(
            edges=data.get("edges", ()),
            nodes=data.get("nodes"),  # type: ignore[arg-type]
            owner_id=data.get("owner_id"),  # type: ignore[arg-type]
            plan_id=data.get("plan_id"),
            target_id=data.get("target_id"),  # type: ignore[arg-type]
        )


def evaluate_graph_eligibility(
    nodes: Sequence[ProgressConceptNode],
    edges: Sequence[ProgressEdge],
    node_states: Mapping[UUID, NodeHandlingState],
    target_id: UUID,
) -> tuple[tuple[UUID, ...], tuple[BlockedReason, ...]]:
    """Deterministically compute eligible nodes and blocked reasons.

    A node is eligible if and only if:
    1. It is not yet handled/mastered/not-applicable.
    2. All of its prerequisite predecessors (edges pointing to this node) are satisfied
       (handled, mastered, or explicitly not-applicable).

    Tie-breaking:
    Eligible nodes are ordered deterministically by (canonical_key, str(id)).
    """
    node_map = {n.id: n for n in nodes}
    incoming_prereqs: dict[UUID, list[UUID]] = {n.id: [] for n in nodes}
    for e in edges:
        incoming_prereqs[e.target_id].append(e.source_id)

    eligible: list[ProgressConceptNode] = []
    blocked_reasons: list[BlockedReason] = []

    for n in nodes:
        state = node_states.get(n.id)
        if state is None:
            raise NextNodeProgressValidationError()

        if state.is_satisfied:
            # Already completed; no longer eligible for traversal
            continue

        prereqs = incoming_prereqs[n.id]
        unsatisfied_blockers: list[UUID] = []

        for pid in prereqs:
            p_state = node_states.get(pid)
            if p_state is None:
                raise NextNodeProgressValidationError()
            if not p_state.is_satisfied:
                unsatisfied_blockers.append(pid)

        if not unsatisfied_blockers:
            eligible.append(n)
        else:
            unsatisfied_blockers.sort(key=lambda pid: (node_map[pid].canonical_key, str(pid)))
            blocked_reasons.append(
                BlockedReason(
                    node_id=n.id,
                    blocked_by_node_ids=tuple(unsatisfied_blockers),
                    reason=f"Prerequisite concepts not mastered: {len(unsatisfied_blockers)} remaining",
                )
            )

    # Deterministic tie-breaking for eligible nodes
    eligible.sort(key=lambda n: (n.canonical_key, str(n.id)))
    blocked_reasons.sort(key=lambda br: (node_map[br.node_id].canonical_key, str(br.node_id)))

    return tuple(n.id for n in eligible), tuple(blocked_reasons)


@dataclass(frozen=True, slots=True, repr=False)
class LessonPlanProgressState:
    """Immutable, versioned, restart-safe progression state for a Saraswati lesson plan.

    Attributes:
        owner_id: Canonical UUID of the requesting owner.
        target_id: Canonical UUID of the lesson plan target concept.
        nodes: Deterministically ordered tuple of graph concept nodes.
        edges: Deterministically ordered tuple of directed prerequisite edges.
        node_states: Deterministically ordered tuple of node handling states.
        current_node_id: Currently active progression node (None if unselected or completed).
        inspected_node_id: Currently selected node in UI side-pane for inspection.
        eligible_node_ids: Deterministically ordered tuple of eligible concept UUIDs.
        blocked_reasons: Deterministically ordered tuple of BlockedReason records.
        is_completed: Whether the target concept has been mastered and lesson plan completed.
        plan_id: Optional lesson plan UUID.
        history: Deterministically ordered audit history of progression steps.
        schema_version: Serialization schema version (always SCHEMA_VERSION).
        max_history_entries: Bounded limit on history entries.
    """

    owner_id: UUID
    target_id: UUID
    nodes: tuple[ProgressConceptNode, ...]
    edges: tuple[ProgressEdge, ...]
    node_states: tuple[NodeHandlingState, ...]
    current_node_id: UUID | None
    inspected_node_id: UUID | None
    eligible_node_ids: tuple[UUID, ...]
    blocked_reasons: tuple[BlockedReason, ...]
    is_completed: bool = False
    plan_id: UUID | None = None
    history: tuple[ProgressHistoryEntry, ...] = ()
    schema_version: int = SCHEMA_VERSION
    max_history_entries: int = DEFAULT_MAX_HISTORY

    def __post_init__(self) -> None:
        try:
            if type(self.schema_version) is not int or self.schema_version != SCHEMA_VERSION:
                raise NextNodeProgressValidationError()

            norm_owner = _validate_exact_uuid(self.owner_id)
            norm_target = _validate_exact_uuid(self.target_id)

            norm_plan_id = None
            if self.plan_id is not None:
                norm_plan_id = _validate_exact_uuid(self.plan_id)

            norm_max_hist = _validate_int_bound(
                self.max_history_entries, min_val=1, max_val=MAX_MAX_HISTORY
            )

            if type(self.is_completed) is not bool:
                raise NextNodeProgressValidationError()

            if not isinstance(self.nodes, (tuple, list)):
                raise NextNodeProgressValidationError()
            if not self.nodes or len(self.nodes) > MAX_MAX_NODES:
                raise NextNodeProgressValidationError()

            clean_nodes: list[ProgressConceptNode] = []
            node_ids: set[UUID] = set()
            for n in self.nodes:
                node: ProgressConceptNode
                if type(n) is ProgressConceptNode:
                    node = n
                elif isinstance(n, (dict, Mapping)):
                    node = ProgressConceptNode.from_dict(n)
                else:
                    raise NextNodeProgressValidationError()

                if node.owner_id != norm_owner:
                    raise NextNodeProgressValidationError()
                if node.id in node_ids:
                    raise NextNodeProgressValidationError()
                node_ids.add(node.id)
                clean_nodes.append(node)

            if norm_target not in node_ids:
                raise NextNodeProgressValidationError()

            if not isinstance(self.edges, (tuple, list)):
                raise NextNodeProgressValidationError()
            if len(self.edges) > MAX_MAX_EDGES:
                raise NextNodeProgressValidationError()

            clean_edges: list[ProgressEdge] = []
            for e in self.edges:
                edge: ProgressEdge
                if type(e) is ProgressEdge:
                    edge = e
                elif isinstance(e, (dict, Mapping)):
                    edge = ProgressEdge.from_dict(e)
                else:
                    raise NextNodeProgressValidationError()
                clean_edges.append(edge)

            _detect_cycles_and_validate_edges(node_ids, clean_edges)

            # Validate node states
            if not isinstance(self.node_states, (tuple, list)):
                raise NextNodeProgressValidationError()

            clean_states: list[NodeHandlingState] = []
            seen_state_ids: set[UUID] = set()
            for ns in self.node_states:
                state_obj: NodeHandlingState
                if type(ns) is NodeHandlingState:
                    state_obj = ns
                elif isinstance(ns, (dict, Mapping)):
                    state_obj = NodeHandlingState.from_dict(ns)
                else:
                    raise NextNodeProgressValidationError()

                if state_obj.node_id not in node_ids:
                    raise NextNodeProgressValidationError()
                if state_obj.node_id in seen_state_ids:
                    raise NextNodeProgressValidationError()
                seen_state_ids.add(state_obj.node_id)
                clean_states.append(state_obj)

            if seen_state_ids != node_ids:
                raise NextNodeProgressValidationError()

            # Validate current_node_id and inspected_node_id
            norm_curr = None
            if self.current_node_id is not None:
                norm_curr = _validate_exact_uuid(self.current_node_id)
                if norm_curr not in node_ids:
                    raise NextNodeProgressValidationError()

            norm_insp = None
            if self.inspected_node_id is not None:
                norm_insp = _validate_exact_uuid(self.inspected_node_id)
                if norm_insp not in node_ids:
                    raise NextNodeProgressValidationError()

            # Validate eligible nodes
            if not isinstance(self.eligible_node_ids, (tuple, list)):
                raise NextNodeProgressValidationError()
            clean_eligible = [
                _validate_exact_uuid(nid) for nid in self.eligible_node_ids
            ]
            for nid in clean_eligible:
                if nid not in node_ids:
                    raise NextNodeProgressValidationError()

            # Validate blocked reasons
            if not isinstance(self.blocked_reasons, (tuple, list)):
                raise NextNodeProgressValidationError()
            clean_reasons: list[BlockedReason] = []
            for br in self.blocked_reasons:
                reason_obj: BlockedReason
                if type(br) is BlockedReason:
                    reason_obj = br
                elif isinstance(br, (dict, Mapping)):
                    reason_obj = BlockedReason.from_dict(br)
                else:
                    raise NextNodeProgressValidationError()
                if reason_obj.node_id not in node_ids:
                    raise NextNodeProgressValidationError()
                clean_reasons.append(reason_obj)

            # Validate history
            if not isinstance(self.history, (tuple, list)):
                raise NextNodeProgressValidationError()
            if len(self.history) > norm_max_hist:
                raise NextNodeProgressValidationError()

            clean_history: list[ProgressHistoryEntry] = []
            for h in self.history:
                hist_obj: ProgressHistoryEntry
                if type(h) is ProgressHistoryEntry:
                    hist_obj = h
                elif isinstance(h, (dict, Mapping)):
                    hist_obj = ProgressHistoryEntry.from_dict(h)
                else:
                    raise NextNodeProgressValidationError()
                clean_history.append(hist_obj)

            # Deterministic sorting
            node_map = {n.id: n for n in clean_nodes}
            target_node = next(n for n in clean_nodes if n.id == norm_target)
            other_nodes = sorted(
                (n for n in clean_nodes if n.id != norm_target),
                key=lambda n: (n.canonical_key, str(n.id)),
            )
            deterministic_nodes = (target_node, *other_nodes)

            clean_edges.sort(
                key=lambda e: (str(e.source_id), str(e.target_id), e.edge_type.value)
            )
            clean_states.sort(
                key=lambda s: (node_map[s.node_id].canonical_key, str(s.node_id))
            )
            clean_reasons.sort(
                key=lambda r: (node_map[r.node_id].canonical_key, str(r.node_id))
            )

            object.__setattr__(self, "owner_id", norm_owner)
            object.__setattr__(self, "target_id", norm_target)
            object.__setattr__(self, "nodes", deterministic_nodes)
            object.__setattr__(self, "edges", tuple(clean_edges))
            object.__setattr__(self, "node_states", tuple(clean_states))
            object.__setattr__(self, "current_node_id", norm_curr)
            object.__setattr__(self, "inspected_node_id", norm_insp)
            object.__setattr__(self, "eligible_node_ids", tuple(clean_eligible))
            object.__setattr__(self, "blocked_reasons", tuple(clean_reasons))
            object.__setattr__(self, "plan_id", norm_plan_id)
            object.__setattr__(self, "history", tuple(clean_history))
            object.__setattr__(self, "max_history_entries", norm_max_hist)
        except NextNodeProgressError:
            raise
        except Exception:
            raise NextNodeProgressValidationError() from None

    # Convenience accessors
    @property
    def current_node(self) -> ProgressConceptNode | None:
        """Return the current progression concept node, or None."""
        if self.current_node_id is None:
            return None
        return next((n for n in self.nodes if n.id == self.current_node_id), None)

    @property
    def inspected_node(self) -> ProgressConceptNode | None:
        """Return the inspected concept node, or None."""
        if self.inspected_node_id is None:
            return None
        return next((n for n in self.nodes if n.id == self.inspected_node_id), None)

    @property
    def target_node(self) -> ProgressConceptNode:
        """Return the lesson plan target concept node."""
        return next(n for n in self.nodes if n.id == self.target_id)

    @property
    def recommended_next_node_id(self) -> UUID | None:
        """Return the deterministically selected next eligible node, or None."""
        if not self.eligible_node_ids:
            return None
        return self.eligible_node_ids[0]

    @property
    def eligible_nodes(self) -> tuple[EligibleNode, ...]:
        """Return EligibleNode views for all currently eligible nodes."""
        node_map = {n.id: n for n in self.nodes}
        incoming_prereqs: dict[UUID, list[UUID]] = {n.id: [] for n in self.nodes}
        for e in self.edges:
            incoming_prereqs[e.target_id].append(e.source_id)

        result: list[EligibleNode] = []
        for nid in self.eligible_node_ids:
            node = node_map[nid]
            satisfied = sorted(incoming_prereqs[nid], key=str)
            result.append(
                EligibleNode(
                    canonical_key=node.canonical_key,
                    is_target=node.is_target,
                    node_id=node.id,
                    satisfied_prerequisites=tuple(satisfied),
                    title=node.title,
                )
            )
        return tuple(result)

    @property
    def completed_node_count(self) -> int:
        """Number of handled or mastered concept nodes."""
        return sum(1 for s in self.node_states if s.is_satisfied)

    @property
    def total_node_count(self) -> int:
        """Total concept nodes in this lesson plan."""
        return len(self.nodes)

    @property
    def progress_ratio(self) -> float:
        """Completion ratio between 0.0 and 1.0."""
        if not self.nodes:
            return 1.0
        return self.completed_node_count / len(self.nodes)

    def inspect_node(self, node_id: UUID) -> LessonPlanProgressState:
        """Select a node for inspection in the UI side-pane without changing progress."""
        return inspect_node(self, node_id)

    def advance_node(
        self,
        target_node_id: UUID | None = None,
        handling_update: NodeHandlingUpdate | None = None,
    ) -> LessonPlanProgressState:
        """Advance progression to next eligible node."""
        return advance_node(self, target_node_id=target_node_id, handling_update=handling_update)

    def apply_handling_update(
        self,
        update: NodeHandlingUpdate,
    ) -> LessonPlanProgressState:
        """Explicitly apply handling or assessment update to a node."""
        return apply_handling_update(self, update)

    def __repr__(self) -> str:
        return "LessonPlanProgressState()"

    def __str__(self) -> str:
        return "LessonPlanProgressState()"

    def to_dict(self) -> dict[str, Any]:
        """Convert state to deterministic dictionary for serialization."""
        return {
            "blocked_reasons": [br.to_dict() for br in self.blocked_reasons],
            "current_node_id": str(self.current_node_id)
            if self.current_node_id is not None
            else None,
            "edges": [e.to_dict() for e in self.edges],
            "eligible_node_ids": [str(nid) for nid in self.eligible_node_ids],
            "history": [h.to_dict() for h in self.history],
            "inspected_node_id": str(self.inspected_node_id)
            if self.inspected_node_id is not None
            else None,
            "is_completed": self.is_completed,
            "max_history_entries": self.max_history_entries,
            "node_states": [ns.to_dict() for ns in self.node_states],
            "nodes": [n.to_dict() for n in self.nodes],
            "owner_id": str(self.owner_id),
            "plan_id": str(self.plan_id) if self.plan_id is not None else None,
            "schema_version": self.schema_version,
            "target_id": str(self.target_id),
        }

    def to_json(self) -> str:
        """Serialize state to deterministic JSON string."""
        return json.dumps(self.to_dict(), sort_keys=True)

    @classmethod
    def from_dict(
        cls,
        data: Mapping[str, Any],
        expected_owner_id: UUID | str | None = None,
    ) -> LessonPlanProgressState:
        """Construct state from dictionary, rejecting unknown fields and verifying schema/owner."""
        if not isinstance(data, (dict, Mapping)):
            raise NextNodeProgressValidationError()
        allowed = {
            "blocked_reasons",
            "current_node_id",
            "edges",
            "eligible_node_ids",
            "history",
            "inspected_node_id",
            "is_completed",
            "max_history_entries",
            "node_states",
            "nodes",
            "owner_id",
            "plan_id",
            "schema_version",
            "target_id",
        }
        if set(data.keys()) - allowed:
            raise NextNodeProgressValidationError()

        version = data.get("schema_version")
        if type(version) is not int or version != SCHEMA_VERSION:
            raise NextNodeProgressValidationError()

        owner = data.get("owner_id")
        norm_owner = _validate_exact_uuid(owner)
        if expected_owner_id is not None:
            norm_expected = _validate_exact_uuid(expected_owner_id)
            if norm_owner != norm_expected:
                raise NextNodeProgressValidationError()

        return cls(
            blocked_reasons=data.get("blocked_reasons", ()),
            current_node_id=data.get("current_node_id"),
            edges=data.get("edges", ()),
            eligible_node_ids=data.get("eligible_node_ids", ()),
            history=data.get("history", ()),
            inspected_node_id=data.get("inspected_node_id"),
            is_completed=data.get("is_completed", False),
            max_history_entries=data.get("max_history_entries", DEFAULT_MAX_HISTORY),
            node_states=data.get("node_states", ()),
            nodes=data.get("nodes"),  # type: ignore[arg-type]
            owner_id=norm_owner,
            plan_id=data.get("plan_id"),
            schema_version=version,
            target_id=data.get("target_id"),  # type: ignore[arg-type]
        )

    @classmethod
    def from_json(
        cls,
        json_str: str,
        expected_owner_id: UUID | str | None = None,
    ) -> LessonPlanProgressState:
        """Deserialize state from JSON string, validating schema version and owner."""
        if type(json_str) is not str or isinstance(json_str, bool):
            raise NextNodeProgressValidationError()
        try:
            data = json.loads(json_str)
        except Exception:
            raise NextNodeProgressValidationError() from None
        if not isinstance(data, (dict, Mapping)):
            raise NextNodeProgressValidationError()
        return cls.from_dict(data, expected_owner_id=expected_owner_id)


NextNodeProgressState = LessonPlanProgressState
ProgressState = LessonPlanProgressState


# =============================================================================
# Pure Functional Operations
# =============================================================================


def create_progress_state(
    graph: ProgressPlanGraph | None = None,
    *,
    owner_id: UUID | str | None = None,
    target_id: UUID | str | None = None,
    nodes: Sequence[ProgressConceptNode] | None = None,
    edges: Sequence[ProgressEdge] = (),
    plan_id: UUID | str | None = None,
    initial_states: Sequence[NodeHandlingState] | None = None,
    inspected_node_id: UUID | str | None = None,
    max_history_entries: int = DEFAULT_MAX_HISTORY,
) -> LessonPlanProgressState:
    """Create a new immutable LessonPlanProgressState from a graph or component inputs.

    Initializes all concept nodes to UNVISITED (unless explicit initial states are passed),
    computes initial eligible nodes and blocked reasons, and sets current_node_id to the
    highest-priority eligible node.
    """
    plan_graph: ProgressPlanGraph
    if graph is not None:
        if type(graph) is not ProgressPlanGraph:
            raise NextNodeProgressValidationError()
        plan_graph = graph
    else:
        if owner_id is None or target_id is None or nodes is None:
            raise NextNodeProgressValidationError()
        norm_owner = _validate_exact_uuid(owner_id)
        norm_target = _validate_exact_uuid(target_id)
        norm_plan_id = _validate_exact_uuid(plan_id) if plan_id is not None else None
        plan_graph = ProgressPlanGraph(
            edges=tuple(edges),
            nodes=tuple(nodes),
            owner_id=norm_owner,
            plan_id=norm_plan_id,
            target_id=norm_target,
        )

    # Prepare node states
    node_states_map: dict[UUID, NodeHandlingState] = {}
    if initial_states is not None:
        if not isinstance(initial_states, (tuple, list)):
            raise NextNodeProgressValidationError()
        for s in initial_states:
            state_obj = s if type(s) is NodeHandlingState else NodeHandlingState.from_dict(s)
            if state_obj.node_id not in {n.id for n in plan_graph.nodes}:
                raise NextNodeProgressValidationError()
            node_states_map[state_obj.node_id] = state_obj

    for n in plan_graph.nodes:
        if n.id not in node_states_map:
            node_states_map[n.id] = NodeHandlingState(
                node_id=n.id,
                status=NodeHandlingStatus.UNVISITED,
            )

    # Initial eligibility and blockers
    eligible_ids, blocked_reasons = evaluate_graph_eligibility(
        nodes=plan_graph.nodes,
        edges=plan_graph.edges,
        node_states=node_states_map,
        target_id=plan_graph.target_id,
    )

    target_state = node_states_map[plan_graph.target_id]
    is_completed = target_state.is_satisfied

    # Determine starting progression node
    current_node_id: UUID | None = None
    if is_completed:
        current_node_id = plan_graph.target_id
    elif eligible_ids:
        # Starting eligible node transitions to in_progress
        current_node_id = eligible_ids[0]
        cur_st = node_states_map[current_node_id]
        if cur_st.status == NodeHandlingStatus.UNVISITED:
            node_states_map[current_node_id] = NodeHandlingState(
                dimensions=cur_st.dimensions,
                node_id=current_node_id,
                notes=cur_st.notes,
                status=NodeHandlingStatus.IN_PROGRESS,
            )

    norm_insp = None
    if inspected_node_id is not None:
        norm_insp = _validate_exact_uuid(inspected_node_id)
        if norm_insp not in {n.id for n in plan_graph.nodes}:
            raise NextNodeProgressValidationError()

    # Initial history step
    initial_history: tuple[ProgressHistoryEntry, ...] = (
        ProgressHistoryEntry(
            action=ProgressAction.INITIALIZE,
            details="Progress state initialized",
            new_current_node_id=current_node_id,
            node_id=current_node_id,
            previous_current_node_id=None,
            status_after=node_states_map[current_node_id].status if current_node_id else None,
            status_before=None,
            step_index=0,
        ),
    )

    return LessonPlanProgressState(
        blocked_reasons=blocked_reasons,
        current_node_id=current_node_id,
        edges=plan_graph.edges,
        eligible_node_ids=eligible_ids,
        history=initial_history,
        inspected_node_id=norm_insp,
        is_completed=is_completed,
        max_history_entries=max_history_entries,
        node_states=tuple(node_states_map.values()),
        nodes=plan_graph.nodes,
        owner_id=plan_graph.owner_id,
        plan_id=plan_graph.plan_id,
        schema_version=SCHEMA_VERSION,
        target_id=plan_graph.target_id,
    )


def inspect_node(
    state: LessonPlanProgressState,
    node_id: UUID | str,
) -> LessonPlanProgressState:
    """Select a node for inspection in the side pane without changing progress.

    Inspection is strictly separated from progression:
    - current_node_id is unchanged.
    - node_states are unchanged.
    - eligible_node_ids and blocked_reasons are unchanged.
    - is_completed is unchanged.
    """
    if type(state) is not LessonPlanProgressState:
        raise NextNodeProgressValidationError()

    norm_node_id = _validate_exact_uuid(node_id)
    if norm_node_id not in {n.id for n in state.nodes}:
        raise NextNodeProgressValidationError()

    return LessonPlanProgressState(
        blocked_reasons=state.blocked_reasons,
        current_node_id=state.current_node_id,
        edges=state.edges,
        eligible_node_ids=state.eligible_node_ids,
        history=state.history,
        inspected_node_id=norm_node_id,
        is_completed=state.is_completed,
        max_history_entries=state.max_history_entries,
        node_states=state.node_states,
        nodes=state.nodes,
        owner_id=state.owner_id,
        plan_id=state.plan_id,
        schema_version=state.schema_version,
        target_id=state.target_id,
    )


def apply_handling_update(
    state: LessonPlanProgressState,
    update: NodeHandlingUpdate,
) -> LessonPlanProgressState:
    """Explicitly update a node's handling or assessment status and recompute eligibility.

    Enforces that mastery is never inferred from missing or unknown evidence.
    """
    if type(state) is not LessonPlanProgressState:
        raise NextNodeProgressValidationError()
    if type(update) is not NodeHandlingUpdate:
        raise NextNodeProgressValidationError()

    node_ids = {n.id for n in state.nodes}
    if update.node_id not in node_ids:
        raise NextNodeProgressValidationError()

    state_map = {s.node_id: s for s in state.node_states}
    current_node_state = state_map[update.node_id]

    # Determine updated status and dimensions
    new_dims = update.dimensions if update.dimensions else current_node_state.dimensions

    new_status: NodeHandlingStatus
    if update.status is not None:
        new_status = update.status
        # Rule: Never claim mastery when dimensions contradict it
        if new_status == NodeHandlingStatus.MASTERED and new_dims:
            if not _is_dimension_mastered(new_dims):
                raise NextNodeProgressValidationError()
    elif update.dimensions:
        # Assess mastery from dimension evidence
        if _is_dimension_mastered(new_dims):
            new_status = NodeHandlingStatus.MASTERED
        else:
            # Cannot infer mastery -> keep current or in_progress
            new_status = (
                current_node_state.status
                if current_node_state.status != NodeHandlingStatus.UNVISITED
                else NodeHandlingStatus.IN_PROGRESS
            )
    else:
        new_status = current_node_state.status

    updated_node_state = NodeHandlingState(
        dimensions=new_dims,
        node_id=update.node_id,
        notes=update.notes or current_node_state.notes,
        status=new_status,
    )
    state_map[update.node_id] = updated_node_state

    # Recompute eligibility and blocked reasons
    eligible_ids, blocked_reasons = evaluate_graph_eligibility(
        nodes=state.nodes,
        edges=state.edges,
        node_states=state_map,
        target_id=state.target_id,
    )

    is_completed = state_map[state.target_id].is_satisfied

    # Record history step
    if len(state.history) >= state.max_history_entries:
        raise NextNodeProgressValidationError()

    action = (
        ProgressAction.ASSESSMENT_UPDATE
        if update.dimensions
        else ProgressAction.HANDLING_UPDATE
    )
    history_entry = ProgressHistoryEntry(
        action=action,
        details=update.notes or "Node handling updated",
        new_current_node_id=state.current_node_id,
        node_id=update.node_id,
        previous_current_node_id=state.current_node_id,
        status_after=new_status,
        status_before=current_node_state.status,
        step_index=len(state.history),
    )

    return LessonPlanProgressState(
        blocked_reasons=blocked_reasons,
        current_node_id=state.current_node_id,
        edges=state.edges,
        eligible_node_ids=eligible_ids,
        history=(*state.history, history_entry),
        inspected_node_id=state.inspected_node_id,
        is_completed=is_completed,
        max_history_entries=state.max_history_entries,
        node_states=tuple(state_map.values()),
        nodes=state.nodes,
        owner_id=state.owner_id,
        plan_id=state.plan_id,
        schema_version=state.schema_version,
        target_id=state.target_id,
    )


def select_next_node(state: LessonPlanProgressState) -> UUID | None:
    """Return the next recommended eligible node ID using deterministic tie-breaking."""
    if type(state) is not LessonPlanProgressState:
        raise NextNodeProgressValidationError()
    if state.is_completed or not state.eligible_node_ids:
        return None
    return state.eligible_node_ids[0]


def advance_node(
    state: LessonPlanProgressState,
    target_node_id: UUID | str | None = None,
    handling_update: NodeHandlingUpdate | None = None,
) -> LessonPlanProgressState:
    """Advance progression to a target eligible node, applying optional handling updates.

    A node can only be advanced to if all of its prerequisites are handled/mastered/not-applicable
    (it is in eligible_node_ids). Advancing an already completed lesson plan raises
    NextNodeProgressValidationError.
    """
    if type(state) is not LessonPlanProgressState:
        raise NextNodeProgressValidationError()
    if state.is_completed:
        raise NextNodeProgressValidationError()

    working_state = state
    # If a handling update was provided, apply it first
    if handling_update is not None:
        working_state = apply_handling_update(working_state, handling_update)
        if working_state.is_completed:
            # If target node was completed via this update, plan is complete
            return working_state

    # Determine target node to advance to
    next_node_id: UUID
    if target_node_id is not None:
        norm_target_node_id = _validate_exact_uuid(target_node_id)
        if norm_target_node_id not in working_state.eligible_node_ids:
            # Cannot advance to a blocked or non-eligible node!
            raise NextNodeProgressValidationError()
        next_node_id = norm_target_node_id
    else:
        # Deterministic tie-breaker selects the first eligible node
        if not working_state.eligible_node_ids:
            raise NextNodeProgressValidationError()
        next_node_id = working_state.eligible_node_ids[0]

    state_map = {s.node_id: s for s in working_state.node_states}
    target_state = state_map[next_node_id]
    prev_status = target_state.status

    # Node being worked on transitions from UNVISITED to IN_PROGRESS
    new_status = (
        NodeHandlingStatus.IN_PROGRESS
        if prev_status == NodeHandlingStatus.UNVISITED
        else prev_status
    )

    if new_status != prev_status:
        state_map[next_node_id] = NodeHandlingState(
            dimensions=target_state.dimensions,
            node_id=next_node_id,
            notes=target_state.notes,
            status=new_status,
        )

    # Recompute eligibility and blocked reasons
    eligible_ids, blocked_reasons = evaluate_graph_eligibility(
        nodes=working_state.nodes,
        edges=working_state.edges,
        node_states=state_map,
        target_id=working_state.target_id,
    )

    is_completed = state_map[working_state.target_id].is_satisfied

    if len(working_state.history) >= working_state.max_history_entries:
        raise NextNodeProgressValidationError()

    history_entry = ProgressHistoryEntry(
        action=ProgressAction.COMPLETE if is_completed else ProgressAction.ADVANCE,
        details="Advanced progression node",
        new_current_node_id=next_node_id,
        node_id=next_node_id,
        previous_current_node_id=working_state.current_node_id,
        status_after=new_status,
        status_before=prev_status,
        step_index=len(working_state.history),
    )

    return LessonPlanProgressState(
        blocked_reasons=blocked_reasons,
        current_node_id=next_node_id,
        edges=working_state.edges,
        eligible_node_ids=eligible_ids,
        history=(*working_state.history, history_entry),
        inspected_node_id=working_state.inspected_node_id,
        is_completed=is_completed,
        max_history_entries=working_state.max_history_entries,
        node_states=tuple(state_map.values()),
        nodes=working_state.nodes,
        owner_id=working_state.owner_id,
        plan_id=working_state.plan_id,
        schema_version=working_state.schema_version,
        target_id=working_state.target_id,
    )


def validate_progress_state(
    state: LessonPlanProgressState,
    expected_owner_id: UUID | str | None = None,
) -> None:
    """Validate internal structural and owner consistency of a LessonPlanProgressState.

    Raises NextNodeProgressValidationError if state is inconsistent or invalid.
    """
    if type(state) is not LessonPlanProgressState:
        raise NextNodeProgressValidationError()

    if state.schema_version != SCHEMA_VERSION:
        raise NextNodeProgressValidationError()

    if expected_owner_id is not None:
        norm_expected = _validate_exact_uuid(expected_owner_id)
        if state.owner_id != norm_expected:
            raise NextNodeProgressValidationError()
