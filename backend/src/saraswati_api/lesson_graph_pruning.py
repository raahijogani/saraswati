"""Pure, bounded, deterministic lesson-graph pruning and merge contract for Saraswati lesson planning.

Architectural and safety boundaries:
1. Pure offline execution:
   Defines frozen, slotted immutable state DTOs and deterministic pure reduction functions.
   Does not perform database queries/writes, HTTP routing, LLM/provider calls, subprocesses,
   filesystem I/O, background task scheduling, or persistence.
2. Server-bound owner identity:
   Owner identity (owner_id: UUID) is strictly validated against canonical lowercase 36-char
   UUID representations. Bool, int, float, and UUID subclasses are rejected. All candidate nodes
   must match the candidate plan graph owner scope; merging across owners is strictly prohibited.
3. Untrusted passive text and prompt-injection rejection:
   Concept titles, descriptions, citation locators, quotes, and aliases are treated strictly as
   untrusted passive data strings. Executable code, shell commands, directory traversals, script tags,
   and prompt-injection attacks are rejected with LessonGraphPruningSecurityError.
4. Deterministic reduction, pruning, and alias merging:
   Retains target concept and every concept node on a directed prerequisite path required by target.
   Prunes disconnected and irrelevant nodes without paths to target.
   Merges only explicit deterministic aliases and canonical concept key matches.
   Preserves diamond prerequisites and directed cycles safely without infinite loops.
   Target node is ALWAYS preserved at index 0 of the returned retained graph.
5. Lossless union of provenance and plan memberships:
   When concepts are merged, their citation provenance and lesson-plan memberships are unioned,
   deduplicated, and deterministically sorted without loss of evidence or membership context.
6. Edge integrity and topology validation:
   Self-loops, malformed endpoints, and duplicate edges are rejected on input. Self-loops created
   by alias merges are dropped, and redundant edges collapsed to unique directed edges.
7. Explicit budgets and bounded limits:
   Limits on nodes, edges, provenance per node, memberships, and alias counts are enforced.
8. Canary protection and redacted errors:
   All DTO repr/str return constant redacted strings. All exceptions suppress cause (from None)
   and return constant sanitized error messages, never leaking caller parameters, canaries, or diagnostics.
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

from saraswati_api.source_retrieval import ALLOWED_SOURCE_KINDS, SourceKind

try:
    from saraswati_db.models import EdgeType
except ImportError:
    EdgeType = None  # type: ignore[assignment, misc]

try:
    from saraswati_api.prerequisite_frontier import (
        FrontierEdge,
        FrontierNode,
        FrontierProvenance,
        PrerequisiteEdgeType as _PFEdgeType,
    )
except ImportError:
    FrontierEdge = None  # type: ignore[assignment, misc]
    FrontierNode = None  # type: ignore[assignment, misc]
    FrontierProvenance = None  # type: ignore[assignment, misc]
    _PFEdgeType = None  # type: ignore[assignment, misc]

__all__ = [
    "DEFAULT_MAX_EDGES",
    "DEFAULT_MAX_NODES",
    "LESSON_GRAPH_PRUNING_ERROR_MESSAGE",
    "LESSON_GRAPH_PRUNING_SECURITY_ERROR_MESSAGE",
    "LESSON_GRAPH_PRUNING_VALIDATION_ERROR_MESSAGE",
    "MAX_ALIASES_PER_NODE",
    "MAX_ALIAS_CHARS",
    "MAX_DESCRIPTION_CHARS",
    "MAX_EXACT_QUOTE_CHARS",
    "MAX_LOCATOR_CHARS",
    "MAX_MAX_EDGES",
    "MAX_MAX_NODES",
    "MAX_MEMBERSHIPS_PER_NODE",
    "MAX_PROVENANCE_PER_NODE",
    "MAX_SOURCE_ID_CHARS",
    "MAX_TITLE_CHARS",
    "MIN_ALIAS_CHARS",
    "MIN_EXACT_QUOTE_CHARS",
    "MIN_LOCATOR_CHARS",
    "MIN_SOURCE_ID_CHARS",
    "MIN_TITLE_CHARS",
    "PRUNING_ERROR_MESSAGE",
    "PRUNING_SECURITY_ERROR_MESSAGE",
    "PRUNING_VALIDATION_ERROR_MESSAGE",
    "CandidateConceptEdge",
    "CandidateConceptNode",
    "CandidateEdge",
    "CandidateGraph",
    "CandidateNode",
    "CandidatePlanGraph",
    "ConceptAlias",
    "ConceptProvenance",
    "LessonGraphPruningError",
    "LessonGraphPruningSecurityError",
    "LessonGraphPruningValidationError",
    "MergeDecision",
    "MergeReason",
    "PlanMembership",
    "PruneDecision",
    "PruneMergeDecisionSummary",
    "PruneReason",
    "PrunedGraph",
    "PrunedPlanGraph",
    "PruningDecisionSummary",
    "PruningEdge",
    "PruningEdgeType",
    "PruningError",
    "PruningNode",
    "PruningProvenance",
    "PruningResult",
    "PruningSecurityError",
    "PruningValidationError",
    "RetainDecision",
    "normalize_concept_key",
    "prune_and_merge_lesson_graph",
    "prune_lesson_graph",
    "reduce_lesson_graph",
]

# =============================================================================
# Limits and Constants
# =============================================================================

DEFAULT_MAX_NODES: Final[int] = 100
MAX_MAX_NODES: Final[int] = 500

DEFAULT_MAX_EDGES: Final[int] = 200
MAX_MAX_EDGES: Final[int] = 2000

MAX_PROVENANCE_PER_NODE: Final[int] = 64
MAX_MEMBERSHIPS_PER_NODE: Final[int] = 32
MAX_ALIASES_PER_NODE: Final[int] = 32

MIN_TITLE_CHARS: Final[int] = 1
MAX_TITLE_CHARS: Final[int] = 256

MAX_DESCRIPTION_CHARS: Final[int] = 4096

MIN_SOURCE_ID_CHARS: Final[int] = 1
MAX_SOURCE_ID_CHARS: Final[int] = 512

MIN_LOCATOR_CHARS: Final[int] = 1
MAX_LOCATOR_CHARS: Final[int] = 1024

MIN_EXACT_QUOTE_CHARS: Final[int] = 1
MAX_EXACT_QUOTE_CHARS: Final[int] = 2048

MIN_ALIAS_CHARS: Final[int] = 1
MAX_ALIAS_CHARS: Final[int] = 256

LESSON_GRAPH_PRUNING_ERROR_MESSAGE: Final[str] = (
    "Lesson graph pruning error"
)
LESSON_GRAPH_PRUNING_VALIDATION_ERROR_MESSAGE: Final[str] = (
    "Invalid lesson graph pruning request"
)
LESSON_GRAPH_PRUNING_SECURITY_ERROR_MESSAGE: Final[str] = (
    "Lesson graph pruning security policy violation"
)

PRUNING_ERROR_MESSAGE: Final[str] = LESSON_GRAPH_PRUNING_ERROR_MESSAGE
PRUNING_VALIDATION_ERROR_MESSAGE: Final[str] = LESSON_GRAPH_PRUNING_VALIDATION_ERROR_MESSAGE
PRUNING_SECURITY_ERROR_MESSAGE: Final[str] = LESSON_GRAPH_PRUNING_SECURITY_ERROR_MESSAGE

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


class LessonGraphPruningError(ValueError):
    """Base exception for lesson graph pruning and merging.

    Enforces a constant sanitized error message and suppresses cause and context
    to prevent leaking parameters, untrusted text, or internal diagnostics.
    """

    _MESSAGE: Final[str] = LESSON_GRAPH_PRUNING_ERROR_MESSAGE

    def __init__(self, *args: object, **kwargs: object) -> None:
        super().__init__(self._MESSAGE)
        self.__cause__ = None
        self.__context__ = None
        self.__suppress_context__ = True

    def __str__(self) -> str:
        return self._MESSAGE

    def __repr__(self) -> str:
        return f"{self.__class__.__name__}({self._MESSAGE!r})"


class LessonGraphPruningValidationError(LessonGraphPruningError):
    """Raised when candidate plan graph inputs, node bounds, types, or edges fail validation."""

    _MESSAGE: Final[str] = LESSON_GRAPH_PRUNING_VALIDATION_ERROR_MESSAGE


class LessonGraphPruningSecurityError(LessonGraphPruningValidationError):
    """Raised when unsafe executable code, shell injection, or prompt injection is detected."""

    _MESSAGE: Final[str] = LESSON_GRAPH_PRUNING_SECURITY_ERROR_MESSAGE


PruningError = LessonGraphPruningError
PruningValidationError = LessonGraphPruningValidationError
PruningSecurityError = LessonGraphPruningSecurityError

# =============================================================================
# Closed Enums
# =============================================================================


class PruningEdgeType(StrEnum):
    """Closed enumeration of supported directed edge types for prerequisite and support relations."""

    PREREQUISITE_OF = "prerequisite_of"
    IMPLIES = "implies"
    DERIVED_FROM = "derived_from"
    GENERALIZES = "generalizes"


class PruneReason(StrEnum):
    """Closed enumeration of reasons why a candidate node was pruned."""

    DISCONNECTED = "disconnected"
    IRRELEVANT = "irrelevant"


class MergeReason(StrEnum):
    """Closed enumeration of reasons why candidate nodes were merged."""

    CANONICAL_KEY_MATCH = "canonical_key_match"
    EXPLICIT_ALIAS = "explicit_alias"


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
        raise LessonGraphPruningSecurityError()

    for pattern in _RE_PROMPT_INJECTIONS:
        if pattern.search(text):
            raise LessonGraphPruningSecurityError()


def _validate_exact_uuid(val: Any) -> UUID:
    """Validate exact UUID instance or canonical lowercase 36-char UUID string."""
    if type(val) is UUID and not isinstance(val, bool):
        if not (0 <= val.int < (1 << 128)):
            raise LessonGraphPruningValidationError()
        return val

    if type(val) is str and not isinstance(val, bool):
        if len(val) != 36 or not _CANONICAL_UUID_RE.fullmatch(val):
            raise LessonGraphPruningValidationError()
        try:
            parsed = UUID(val)
            if str(parsed) != val:
                raise LessonGraphPruningValidationError()
            return parsed
        except Exception:
            raise LessonGraphPruningValidationError() from None

    raise LessonGraphPruningValidationError()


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
        raise LessonGraphPruningValidationError()
    cleaned = val.strip() if strip else val
    length = len(cleaned)
    if length < min_len or length > max_len:
        raise LessonGraphPruningValidationError()
    if "\x00" in cleaned:
        raise LessonGraphPruningValidationError()
    for ch in cleaned:
        code = ord(ch)
        if (code < 0x20 and code not in (0x09, 0x0A, 0x0D)) or code == 0x7F:
            raise LessonGraphPruningValidationError()
        if 0xD800 <= code <= 0xDFFF:
            raise LessonGraphPruningValidationError()
        if not allow_newlines and code in (0x0A, 0x0D):
            raise LessonGraphPruningValidationError()
    if cleaned.isspace() or not cleaned:
        raise LessonGraphPruningValidationError()
    _check_safe_text(cleaned)
    return cleaned


def _normalize_source_kind(val: Any) -> str:
    """Strictly normalize and validate source kind against allowed kinds."""
    if type(val) is SourceKind:
        return val.value
    if type(val) is str and not isinstance(val, bool):
        try:
            sk = SourceKind(val)
            if sk in ALLOWED_SOURCE_KINDS:
                return sk.value
        except ValueError:
            pass
    raise LessonGraphPruningValidationError()


def _normalize_edge_type(val: Any) -> PruningEdgeType:
    """Strictly normalize and validate edge type to PruningEdgeType."""
    if type(val) is PruningEdgeType:
        return val
    if EdgeType is not None and type(val) is EdgeType:
        try:
            return PruningEdgeType(val.value)
        except ValueError:
            raise LessonGraphPruningValidationError() from None
    if _PFEdgeType is not None and type(val) is _PFEdgeType:
        try:
            return PruningEdgeType(val.value)
        except ValueError:
            raise LessonGraphPruningValidationError() from None
    if type(val) is str and not isinstance(val, bool):
        try:
            return PruningEdgeType(val)
        except ValueError:
            raise LessonGraphPruningValidationError() from None
    raise LessonGraphPruningValidationError()


def normalize_concept_key(text: str) -> str:
    """Deterministically derive a canonical concept key from concept title or topic.

    Converts to lowercase, strips leading/trailing whitespace, and collapses internal
    whitespace sequences to a single space.
    """
    if type(text) is not str or isinstance(text, bool):
        raise LessonGraphPruningValidationError()
    _check_safe_text(text)
    cleaned = " ".join(text.strip().split())
    if not cleaned:
        raise LessonGraphPruningValidationError()
    return cleaned.lower()


def _validate_int_bound(val: Any, *, min_val: int, max_val: int) -> int:
    """Validate strict integer within bounds, strictly rejecting bool."""
    if type(val) is not int or isinstance(val, bool):
        raise LessonGraphPruningValidationError()
    if val < min_val or val > max_val:
        raise LessonGraphPruningValidationError()
    return val


# =============================================================================
# Data Transfer Objects
# =============================================================================


@dataclass(frozen=True, slots=True, repr=False)
class ConceptProvenance:
    """Immutable citation locator grounding a candidate concept in a retrieved source.

    Attributes:
        source_id: Source identifier (e.g. document ID or web source URL/host).
        source_kind: Source kind string ('document_chunks' or 'web_evidence').
        locator: Specific locator within the source (chunk span, page number, or section).
        exact_quote: Optional verbatim quote grounding the concept.
    """

    source_id: str
    source_kind: str
    locator: str
    exact_quote: str | None = None

    def __post_init__(self) -> None:
        try:
            norm_sid = _validate_bounded_str(
                self.source_id,
                min_len=MIN_SOURCE_ID_CHARS,
                max_len=MAX_SOURCE_ID_CHARS,
            )
            norm_kind = _normalize_source_kind(self.source_kind)
            norm_loc = _validate_bounded_str(
                self.locator,
                min_len=MIN_LOCATOR_CHARS,
                max_len=MAX_LOCATOR_CHARS,
            )
            norm_quote = None
            if self.exact_quote is not None:
                norm_quote = _validate_bounded_str(
                    self.exact_quote,
                    min_len=MIN_EXACT_QUOTE_CHARS,
                    max_len=MAX_EXACT_QUOTE_CHARS,
                )

            object.__setattr__(self, "source_id", norm_sid)
            object.__setattr__(self, "source_kind", norm_kind)
            object.__setattr__(self, "locator", norm_loc)
            object.__setattr__(self, "exact_quote", norm_quote)
        except LessonGraphPruningError:
            raise
        except Exception:
            raise LessonGraphPruningValidationError() from None

    def __repr__(self) -> str:
        return "ConceptProvenance()"

    def __str__(self) -> str:
        return "ConceptProvenance()"

    def to_dict(self) -> dict[str, Any]:
        """Convert provenance to deterministic dictionary representation."""
        return {
            "exact_quote": self.exact_quote,
            "locator": self.locator,
            "source_id": self.source_id,
            "source_kind": self.source_kind,
        }

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> ConceptProvenance:
        """Construct provenance from dictionary, rejecting unknown fields."""
        if not isinstance(data, (dict, Mapping)):
            raise LessonGraphPruningValidationError()
        allowed = {"exact_quote", "locator", "source_id", "source_kind"}
        if set(data.keys()) - allowed:
            raise LessonGraphPruningValidationError()
        return cls(**dict(data))


PruningProvenance = ConceptProvenance


@dataclass(frozen=True, slots=True, repr=False)
class PlanMembership:
    """Immutable plan membership linking a concept node into a lesson plan.

    Attributes:
        plan_id: Canonical UUID of the lesson plan.
        owner_id: Optional strict owner UUID owning the membership.
        concept_id: Optional concept UUID belonging to the plan.
        id: Optional membership record UUID.
    """

    plan_id: UUID
    owner_id: UUID | None = None
    concept_id: UUID | None = None
    id: UUID | None = None

    def __post_init__(self) -> None:
        try:
            norm_plan = _validate_exact_uuid(self.plan_id)
            norm_owner = (
                _validate_exact_uuid(self.owner_id)
                if self.owner_id is not None
                else None
            )
            norm_cid = (
                _validate_exact_uuid(self.concept_id)
                if self.concept_id is not None
                else None
            )
            norm_id = (
                _validate_exact_uuid(self.id) if self.id is not None else None
            )

            object.__setattr__(self, "plan_id", norm_plan)
            object.__setattr__(self, "owner_id", norm_owner)
            object.__setattr__(self, "concept_id", norm_cid)
            object.__setattr__(self, "id", norm_id)
        except LessonGraphPruningError:
            raise
        except Exception:
            raise LessonGraphPruningValidationError() from None

    def __repr__(self) -> str:
        return "PlanMembership()"

    def __str__(self) -> str:
        return "PlanMembership()"

    def to_dict(self) -> dict[str, Any]:
        """Convert plan membership to deterministic dictionary representation."""
        return {
            "concept_id": str(self.concept_id) if self.concept_id is not None else None,
            "id": str(self.id) if self.id is not None else None,
            "owner_id": str(self.owner_id) if self.owner_id is not None else None,
            "plan_id": str(self.plan_id),
        }

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> PlanMembership:
        """Construct plan membership from dictionary, rejecting unknown fields."""
        if not isinstance(data, (dict, Mapping)):
            raise LessonGraphPruningValidationError()
        allowed = {"concept_id", "id", "owner_id", "plan_id"}
        if set(data.keys()) - allowed:
            raise LessonGraphPruningValidationError()
        data_copy = dict(data)
        if "plan_id" in data_copy and isinstance(data_copy["plan_id"], str):
            data_copy["plan_id"] = _validate_exact_uuid(data_copy["plan_id"])
        if "owner_id" in data_copy and data_copy["owner_id"] is not None and isinstance(data_copy["owner_id"], str):
            data_copy["owner_id"] = _validate_exact_uuid(data_copy["owner_id"])
        if "concept_id" in data_copy and data_copy["concept_id"] is not None and isinstance(data_copy["concept_id"], str):
            data_copy["concept_id"] = _validate_exact_uuid(data_copy["concept_id"])
        if "id" in data_copy and data_copy["id"] is not None and isinstance(data_copy["id"], str):
            data_copy["id"] = _validate_exact_uuid(data_copy["id"])
        return cls(**data_copy)


@dataclass(frozen=True, slots=True, repr=False)
class CandidateConceptEdge:
    """Immutable directed graph edge representing a prerequisite or support relationship.

    In Saraswati, prerequisite edges are directed from prerequisite -> dependent
    (source_id is the prerequisite that precedes target_id).

    Attributes:
        source_id: Canonical UUID of the source concept (prerequisite).
        target_id: Canonical UUID of the target concept (dependent).
        edge_type: Directed edge relation (prerequisite_of, implies, derived_from, generalizes).
        id: Optional unique edge UUID.
    """

    source_id: UUID
    target_id: UUID
    edge_type: PruningEdgeType = PruningEdgeType.PREREQUISITE_OF
    id: UUID | None = None

    def __post_init__(self) -> None:
        try:
            norm_src = _validate_exact_uuid(self.source_id)
            norm_tgt = _validate_exact_uuid(self.target_id)
            if norm_src == norm_tgt:
                # No self-loops allowed!
                raise LessonGraphPruningValidationError()

            norm_type = _normalize_edge_type(self.edge_type)
            norm_id = _validate_exact_uuid(self.id) if self.id is not None else None

            object.__setattr__(self, "source_id", norm_src)
            object.__setattr__(self, "target_id", norm_tgt)
            object.__setattr__(self, "edge_type", norm_type)
            object.__setattr__(self, "id", norm_id)
        except LessonGraphPruningError:
            raise
        except Exception:
            raise LessonGraphPruningValidationError() from None

    @property
    def source_concept_id(self) -> UUID:
        """Alias conforming to graph schema projection conventions."""
        return self.source_id

    @property
    def target_concept_id(self) -> UUID:
        """Alias conforming to graph schema projection conventions."""
        return self.target_id

    @property
    def edge_id(self) -> UUID | None:
        """Alias conforming to frontier edge conventions."""
        return self.id

    def __repr__(self) -> str:
        return "CandidateConceptEdge()"

    def __str__(self) -> str:
        return "CandidateConceptEdge()"

    def to_dict(self) -> dict[str, Any]:
        """Convert edge to deterministic dictionary representation."""
        return {
            "edge_type": self.edge_type.value,
            "id": str(self.id) if self.id is not None else None,
            "source_id": str(self.source_id),
            "target_id": str(self.target_id),
        }

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> CandidateConceptEdge:
        """Construct edge from dictionary, rejecting unknown fields and supporting aliases."""
        if not isinstance(data, (dict, Mapping)):
            raise LessonGraphPruningValidationError()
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
            raise LessonGraphPruningValidationError()

        data_copy = dict(data)
        src = data_copy.pop("source_id", None) or data_copy.pop("source_concept_id", None)
        tgt = data_copy.pop("target_id", None) or data_copy.pop("target_concept_id", None)
        eid = data_copy.pop("id", None) or data_copy.pop("edge_id", None)
        etype = data_copy.pop("edge_type", PruningEdgeType.PREREQUISITE_OF)

        return cls(source_id=src, target_id=tgt, edge_type=etype, id=eid)


CandidateEdge = CandidateConceptEdge
PruningEdge = CandidateConceptEdge


@dataclass(frozen=True, slots=True, repr=False)
class CandidateConceptNode:
    """Immutable owner-scoped concept node in a candidate lesson plan graph.

    Attributes:
        id: Canonical concept UUID identifier.
        owner_id: Strict owner UUID owning this concept.
        title: Concept title (untrusted passive text).
        canonical_key: Normalized lowercase concept key.
        description: Optional concept description.
        provenance: Tuple of citation locators grounding the concept.
        plan_memberships: Tuple of lesson plan memberships.
        aliases: Tuple of normalized explicit alias strings for this concept.
        concept_id: Optional existing knowledge graph concept UUID (defaults to id).
        is_target: Whether this is the root target concept node of the plan.
    """

    id: UUID
    owner_id: UUID
    title: str
    canonical_key: str
    description: str | None = None
    provenance: tuple[ConceptProvenance, ...] = ()
    plan_memberships: tuple[PlanMembership, ...] = ()
    aliases: tuple[str, ...] = ()
    concept_id: UUID | None = None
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
            norm_key = normalize_concept_key(norm_title)
            if type(self.canonical_key) is not str or self.canonical_key != norm_key:
                raise LessonGraphPruningValidationError()

            norm_desc = None
            if self.description is not None:
                norm_desc = _validate_bounded_str(
                    self.description,
                    min_len=1,
                    max_len=MAX_DESCRIPTION_CHARS,
                )

            if type(self.is_target) is not bool:
                raise LessonGraphPruningValidationError()

            norm_cid = (
                _validate_exact_uuid(self.concept_id)
                if self.concept_id is not None
                else norm_id
            )

            # Validate provenance
            if not isinstance(self.provenance, (tuple, list)):
                raise LessonGraphPruningValidationError()
            if len(self.provenance) > MAX_PROVENANCE_PER_NODE:
                raise LessonGraphPruningValidationError()

            clean_prov: list[ConceptProvenance] = []
            seen_prov: set[tuple[str, str, str, str | None]] = set()
            for p in self.provenance:
                item: ConceptProvenance
                if type(p) is ConceptProvenance:
                    item = p
                elif FrontierProvenance is not None and type(p) is FrontierProvenance:
                    item = ConceptProvenance(
                        source_id=p.source_id,
                        source_kind=p.source_kind,
                        locator=p.locator,
                        exact_quote=p.exact_quote,
                    )
                elif isinstance(p, (dict, Mapping)):
                    item = ConceptProvenance.from_dict(p)
                else:
                    raise LessonGraphPruningValidationError()
                pkey = (
                    item.source_kind,
                    item.source_id,
                    item.locator,
                    item.exact_quote,
                )
                if pkey not in seen_prov:
                    seen_prov.add(pkey)
                    clean_prov.append(item)
            clean_prov.sort(
                key=lambda x: (
                    x.source_kind,
                    x.source_id,
                    x.locator,
                    x.exact_quote or "",
                )
            )

            # Validate plan memberships
            if not isinstance(self.plan_memberships, (tuple, list)):
                raise LessonGraphPruningValidationError()
            if len(self.plan_memberships) > MAX_MEMBERSHIPS_PER_NODE:
                raise LessonGraphPruningValidationError()

            clean_mem: list[PlanMembership] = []
            seen_mem: set[UUID] = set()
            for m in self.plan_memberships:
                mitem: PlanMembership
                if type(m) is PlanMembership:
                    mitem = m
                elif isinstance(m, UUID):
                    mitem = PlanMembership(
                        plan_id=m, owner_id=norm_owner, concept_id=norm_id
                    )
                elif isinstance(m, (dict, Mapping)):
                    mitem = PlanMembership.from_dict(m)
                else:
                    raise LessonGraphPruningValidationError()
                if mitem.owner_id is not None and mitem.owner_id != norm_owner:
                    raise LessonGraphPruningValidationError()
                if mitem.plan_id not in seen_mem:
                    seen_mem.add(mitem.plan_id)
                    clean_mem.append(mitem)
            clean_mem.sort(key=lambda x: str(x.plan_id))

            # Validate aliases
            if not isinstance(self.aliases, (tuple, list)):
                raise LessonGraphPruningValidationError()
            if len(self.aliases) > MAX_ALIASES_PER_NODE:
                raise LessonGraphPruningValidationError()

            clean_aliases: list[str] = []
            seen_aliases: set[str] = set()
            for a in self.aliases:
                norm_a = normalize_concept_key(a)
                if norm_a not in seen_aliases and norm_a != norm_key:
                    seen_aliases.add(norm_a)
                    clean_aliases.append(norm_a)
            clean_aliases.sort()

            object.__setattr__(self, "id", norm_id)
            object.__setattr__(self, "owner_id", norm_owner)
            object.__setattr__(self, "title", norm_title)
            object.__setattr__(self, "canonical_key", norm_key)
            object.__setattr__(self, "description", norm_desc)
            object.__setattr__(self, "provenance", tuple(clean_prov))
            object.__setattr__(self, "plan_memberships", tuple(clean_mem))
            object.__setattr__(self, "aliases", tuple(clean_aliases))
            object.__setattr__(self, "concept_id", norm_cid)
            object.__setattr__(self, "is_target", self.is_target)
        except LessonGraphPruningError:
            raise
        except Exception:
            raise LessonGraphPruningValidationError() from None

    def __repr__(self) -> str:
        return "CandidateConceptNode()"

    def __str__(self) -> str:
        return "CandidateConceptNode()"

    def to_dict(self) -> dict[str, Any]:
        """Convert concept node to deterministic dictionary representation."""
        return {
            "aliases": list(self.aliases),
            "canonical_key": self.canonical_key,
            "concept_id": str(self.concept_id) if self.concept_id is not None else None,
            "description": self.description,
            "id": str(self.id),
            "is_target": self.is_target,
            "owner_id": str(self.owner_id),
            "plan_memberships": [m.to_dict() for m in self.plan_memberships],
            "provenance": [p.to_dict() for p in self.provenance],
            "title": self.title,
        }

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> CandidateConceptNode:
        """Construct concept node from dictionary, rejecting unknown fields."""
        if not isinstance(data, (dict, Mapping)):
            raise LessonGraphPruningValidationError()
        allowed = {
            "aliases",
            "canonical_key",
            "concept_id",
            "description",
            "id",
            "is_target",
            "owner_id",
            "plan_memberships",
            "provenance",
            "title",
        }
        if set(data.keys()) - allowed:
            raise LessonGraphPruningValidationError()

        data_copy = dict(data)
        if "id" in data_copy and isinstance(data_copy["id"], str):
            data_copy["id"] = _validate_exact_uuid(data_copy["id"])
        if "owner_id" in data_copy and isinstance(data_copy["owner_id"], str):
            data_copy["owner_id"] = _validate_exact_uuid(data_copy["owner_id"])
        if (
            "concept_id" in data_copy
            and data_copy["concept_id"] is not None
            and isinstance(data_copy["concept_id"], str)
        ):
            data_copy["concept_id"] = _validate_exact_uuid(data_copy["concept_id"])
        if "provenance" in data_copy and isinstance(data_copy["provenance"], (tuple, list)):
            data_copy["provenance"] = tuple(
                p if type(p) is ConceptProvenance else ConceptProvenance.from_dict(p)
                for p in data_copy["provenance"]
            )
        if "plan_memberships" in data_copy and isinstance(
            data_copy["plan_memberships"], (tuple, list)
        ):
            data_copy["plan_memberships"] = tuple(
                m if type(m) is PlanMembership else PlanMembership.from_dict(m)
                for m in data_copy["plan_memberships"]
            )
        if "aliases" in data_copy and isinstance(data_copy["aliases"], (tuple, list)):
            data_copy["aliases"] = tuple(data_copy["aliases"])

        return cls(**data_copy)


CandidateNode = CandidateConceptNode
PruningNode = CandidateConceptNode


@dataclass(frozen=True, slots=True, repr=False)
class ConceptAlias:
    """Immutable explicit alias mapping an alias string to a canonical key or node ID.

    Attributes:
        alias: Alias title or phrase (untrusted passive text).
        canonical_key: Optional canonical concept key target.
        canonical_id: Optional canonical concept UUID target.
    """

    alias: str
    canonical_key: str | None = None
    canonical_id: UUID | None = None

    def __post_init__(self) -> None:
        try:
            norm_alias = normalize_concept_key(self.alias)
            norm_key = (
                normalize_concept_key(self.canonical_key)
                if self.canonical_key is not None
                else None
            )
            norm_id = (
                _validate_exact_uuid(self.canonical_id)
                if self.canonical_id is not None
                else None
            )

            if norm_key is None and norm_id is None:
                raise LessonGraphPruningValidationError()

            object.__setattr__(self, "alias", norm_alias)
            object.__setattr__(self, "canonical_key", norm_key)
            object.__setattr__(self, "canonical_id", norm_id)
        except LessonGraphPruningError:
            raise
        except Exception:
            raise LessonGraphPruningValidationError() from None

    def __repr__(self) -> str:
        return "ConceptAlias()"

    def __str__(self) -> str:
        return "ConceptAlias()"

    def to_dict(self) -> dict[str, Any]:
        """Convert alias to deterministic dictionary representation."""
        return {
            "alias": self.alias,
            "canonical_id": str(self.canonical_id) if self.canonical_id is not None else None,
            "canonical_key": self.canonical_key,
        }

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> ConceptAlias:
        """Construct alias from dictionary, rejecting unknown fields."""
        if not isinstance(data, (dict, Mapping)):
            raise LessonGraphPruningValidationError()
        allowed = {"alias", "canonical_id", "canonical_key"}
        if set(data.keys()) - allowed:
            raise LessonGraphPruningValidationError()

        data_copy = dict(data)
        if (
            "canonical_id" in data_copy
            and data_copy["canonical_id"] is not None
            and isinstance(data_copy["canonical_id"], str)
        ):
            data_copy["canonical_id"] = _validate_exact_uuid(data_copy["canonical_id"])
        return cls(**data_copy)


@dataclass(frozen=True, slots=True, repr=False)
class CandidatePlanGraph:
    """Immutable input candidate lesson plan graph for bounded pruning and alias merging.

    Attributes:
        owner_id: Strict owner UUID.
        target_id: Canonical UUID of the root target concept.
        nodes: Sequence of owner-scoped concept nodes.
        edges: Optional sequence of typed directed prerequisite edges.
        plan_id: Optional lesson plan UUID.
        aliases: Optional sequence of explicit concept alias directives.
        max_nodes: Configured maximum allowed nodes.
        max_edges: Configured maximum allowed edges.
    """

    owner_id: UUID
    target_id: UUID
    nodes: tuple[CandidateConceptNode, ...]
    edges: tuple[CandidateConceptEdge, ...] = ()
    plan_id: UUID | None = None
    aliases: tuple[ConceptAlias, ...] = ()
    max_nodes: int = DEFAULT_MAX_NODES
    max_edges: int = DEFAULT_MAX_EDGES

    def __post_init__(self) -> None:
        try:
            norm_owner = _validate_exact_uuid(self.owner_id)
            norm_target = _validate_exact_uuid(self.target_id)
            norm_plan = (
                _validate_exact_uuid(self.plan_id)
                if self.plan_id is not None
                else None
            )

            norm_max_nodes = _validate_int_bound(
                self.max_nodes, min_val=1, max_val=MAX_MAX_NODES
            )
            norm_max_edges = _validate_int_bound(
                self.max_edges, min_val=1, max_val=MAX_MAX_EDGES
            )

            if not isinstance(self.nodes, (tuple, list)):
                raise LessonGraphPruningValidationError()
            if len(self.nodes) == 0 or len(self.nodes) > norm_max_nodes:
                raise LessonGraphPruningValidationError()

            clean_nodes: list[CandidateConceptNode] = []
            node_ids: set[UUID] = set()
            target_found = False

            for n in self.nodes:
                node: CandidateConceptNode
                if type(n) is CandidateConceptNode:
                    node = n
                elif isinstance(n, (dict, Mapping)):
                    node = CandidateConceptNode.from_dict(n)
                else:
                    raise LessonGraphPruningValidationError()

                if node.owner_id != norm_owner:
                    # Strict owner isolation: every node must match graph owner scope
                    raise LessonGraphPruningValidationError()
                if node.id in node_ids:
                    # Duplicate node IDs are strictly prohibited on input
                    raise LessonGraphPruningValidationError()

                node_ids.add(node.id)
                if node.id == norm_target:
                    target_found = True
                    if not node.is_target:
                        node = CandidateConceptNode(
                            id=node.id,
                            owner_id=node.owner_id,
                            title=node.title,
                            canonical_key=node.canonical_key,
                            description=node.description,
                            provenance=node.provenance,
                            plan_memberships=node.plan_memberships,
                            aliases=node.aliases,
                            concept_id=node.concept_id,
                            is_target=True,
                        )
                clean_nodes.append(node)

            if not target_found:
                # Target ID must match an existing node in the graph
                raise LessonGraphPruningValidationError()

            if not isinstance(self.edges, (tuple, list)):
                raise LessonGraphPruningValidationError()
            if len(self.edges) > norm_max_edges:
                raise LessonGraphPruningValidationError()

            clean_edges: list[CandidateConceptEdge] = []
            seen_edges: set[tuple[UUID, UUID, str]] = set()

            for e in self.edges:
                edge: CandidateConceptEdge
                if type(e) is CandidateConceptEdge:
                    edge = e
                elif isinstance(e, (dict, Mapping)):
                    edge = CandidateConceptEdge.from_dict(e)
                else:
                    raise LessonGraphPruningValidationError()

                if edge.source_id not in node_ids or edge.target_id not in node_ids:
                    # Edge endpoints must exist in nodes
                    raise LessonGraphPruningValidationError()

                ekey = (edge.source_id, edge.target_id, edge.edge_type.value)
                if ekey in seen_edges:
                    # Duplicate edges strictly rejected on input
                    raise LessonGraphPruningValidationError()
                seen_edges.add(ekey)
                clean_edges.append(edge)

            clean_aliases: list[ConceptAlias] = []
            if isinstance(self.aliases, (tuple, list)):
                for a in self.aliases:
                    if type(a) is ConceptAlias:
                        clean_aliases.append(a)
                    elif isinstance(a, (dict, Mapping)):
                        clean_aliases.append(ConceptAlias.from_dict(a))
                    else:
                        raise LessonGraphPruningValidationError()
            elif isinstance(self.aliases, Mapping):
                for k, v in self.aliases.items():
                    if isinstance(v, UUID):
                        clean_aliases.append(ConceptAlias(alias=str(k), canonical_id=v))
                    else:
                        clean_aliases.append(ConceptAlias(alias=str(k), canonical_key=str(v)))
            else:
                raise LessonGraphPruningValidationError()

            object.__setattr__(self, "owner_id", norm_owner)
            object.__setattr__(self, "target_id", norm_target)
            object.__setattr__(self, "nodes", tuple(clean_nodes))
            object.__setattr__(self, "edges", tuple(clean_edges))
            object.__setattr__(self, "plan_id", norm_plan)
            object.__setattr__(self, "aliases", tuple(clean_aliases))
            object.__setattr__(self, "max_nodes", norm_max_nodes)
            object.__setattr__(self, "max_edges", norm_max_edges)
        except LessonGraphPruningError:
            raise
        except Exception:
            raise LessonGraphPruningValidationError() from None

    def __repr__(self) -> str:
        return "CandidatePlanGraph()"

    def __str__(self) -> str:
        return "CandidatePlanGraph()"

    def to_dict(self) -> dict[str, Any]:
        """Convert candidate graph to deterministic dictionary representation."""
        return {
            "aliases": [a.to_dict() for a in self.aliases],
            "edges": [e.to_dict() for e in self.edges],
            "max_edges": self.max_edges,
            "max_nodes": self.max_nodes,
            "nodes": [n.to_dict() for n in self.nodes],
            "owner_id": str(self.owner_id),
            "plan_id": str(self.plan_id) if self.plan_id is not None else None,
            "target_id": str(self.target_id),
        }

    def to_json(self) -> str:
        """Serialize candidate graph to canonical deterministic JSON string."""
        return json.dumps(self.to_dict(), sort_keys=True, separators=(",", ":"))

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> CandidatePlanGraph:
        """Construct candidate graph from dictionary, rejecting unknown fields."""
        if not isinstance(data, (dict, Mapping)):
            raise LessonGraphPruningValidationError()
        allowed = {
            "aliases",
            "edges",
            "max_edges",
            "max_nodes",
            "nodes",
            "owner_id",
            "plan_id",
            "target_id",
        }
        if set(data.keys()) - allowed:
            raise LessonGraphPruningValidationError()

        data_copy = dict(data)
        if "owner_id" in data_copy and isinstance(data_copy["owner_id"], str):
            data_copy["owner_id"] = _validate_exact_uuid(data_copy["owner_id"])
        if "target_id" in data_copy and isinstance(data_copy["target_id"], str):
            data_copy["target_id"] = _validate_exact_uuid(data_copy["target_id"])
        if (
            "plan_id" in data_copy
            and data_copy["plan_id"] is not None
            and isinstance(data_copy["plan_id"], str)
        ):
            data_copy["plan_id"] = _validate_exact_uuid(data_copy["plan_id"])
        if "nodes" in data_copy and isinstance(data_copy["nodes"], (tuple, list)):
            data_copy["nodes"] = tuple(
                n if type(n) is CandidateConceptNode else CandidateConceptNode.from_dict(n)
                for n in data_copy["nodes"]
            )
        if "edges" in data_copy and isinstance(data_copy["edges"], (tuple, list)):
            data_copy["edges"] = tuple(
                e if type(e) is CandidateConceptEdge else CandidateConceptEdge.from_dict(e)
                for e in data_copy["edges"]
            )
        if "aliases" in data_copy and isinstance(data_copy["aliases"], (tuple, list)):
            data_copy["aliases"] = tuple(
                a if type(a) is ConceptAlias else ConceptAlias.from_dict(a)
                for a in data_copy["aliases"]
            )

        return cls(**data_copy)

    @classmethod
    def from_json(cls, json_str: str) -> CandidatePlanGraph:
        """Deserialize candidate graph from JSON string."""
        if type(json_str) is not str or isinstance(json_str, bool):
            raise LessonGraphPruningValidationError()
        try:
            parsed = json.loads(json_str)
        except Exception:
            raise LessonGraphPruningValidationError() from None
        return cls.from_dict(parsed)


CandidateGraph = CandidatePlanGraph


# =============================================================================
# Decision DTOs
# =============================================================================


@dataclass(frozen=True, slots=True, repr=False)
class PruneDecision:
    """Immutable explicit decision record explaining why a node was pruned."""

    node_id: UUID
    canonical_key: str
    title: str
    reason: PruneReason = PruneReason.DISCONNECTED
    details: str | None = None

    def __post_init__(self) -> None:
        object.__setattr__(self, "node_id", _validate_exact_uuid(self.node_id))
        object.__setattr__(self, "canonical_key", str(self.canonical_key))
        object.__setattr__(self, "title", str(self.title))
        object.__setattr__(self, "reason", PruneReason(self.reason))

    def __repr__(self) -> str:
        return "PruneDecision()"

    def __str__(self) -> str:
        return "PruneDecision()"

    def to_dict(self) -> dict[str, Any]:
        """Convert prune decision to deterministic dictionary representation."""
        return {
            "canonical_key": self.canonical_key,
            "details": self.details,
            "node_id": str(self.node_id),
            "reason": self.reason.value,
            "title": self.title,
        }


@dataclass(frozen=True, slots=True, repr=False)
class MergeDecision:
    """Immutable explicit decision record explaining an alias/canonical concept key merge."""

    merged_node_id: UUID
    canonical_node_id: UUID
    merged_key: str
    canonical_key: str
    reason: MergeReason
    provenance_count_added: int = 0
    membership_count_added: int = 0

    def __post_init__(self) -> None:
        object.__setattr__(
            self, "merged_node_id", _validate_exact_uuid(self.merged_node_id)
        )
        object.__setattr__(
            self, "canonical_node_id", _validate_exact_uuid(self.canonical_node_id)
        )
        object.__setattr__(self, "merged_key", str(self.merged_key))
        object.__setattr__(self, "canonical_key", str(self.canonical_key))
        object.__setattr__(self, "reason", MergeReason(self.reason))

    def __repr__(self) -> str:
        return "MergeDecision()"

    def __str__(self) -> str:
        return "MergeDecision()"

    def to_dict(self) -> dict[str, Any]:
        """Convert merge decision to deterministic dictionary representation."""
        return {
            "canonical_key": self.canonical_key,
            "canonical_node_id": str(self.canonical_node_id),
            "membership_count_added": self.membership_count_added,
            "merged_key": self.merged_key,
            "merged_node_id": str(self.merged_node_id),
            "provenance_count_added": self.provenance_count_added,
            "reason": self.reason.value,
        }


@dataclass(frozen=True, slots=True, repr=False)
class RetainDecision:
    """Immutable explicit decision record explaining why a node was retained."""

    node_id: UUID
    canonical_key: str
    title: str
    is_target: bool
    reason: str = "required_by_target"

    def __post_init__(self) -> None:
        object.__setattr__(self, "node_id", _validate_exact_uuid(self.node_id))
        object.__setattr__(self, "canonical_key", str(self.canonical_key))
        object.__setattr__(self, "title", str(self.title))
        object.__setattr__(self, "is_target", bool(self.is_target))
        object.__setattr__(self, "reason", str(self.reason))

    def __repr__(self) -> str:
        return "RetainDecision()"

    def __str__(self) -> str:
        return "RetainDecision()"

    def to_dict(self) -> dict[str, Any]:
        """Convert retain decision to deterministic dictionary representation."""
        return {
            "canonical_key": self.canonical_key,
            "is_target": self.is_target,
            "node_id": str(self.node_id),
            "reason": self.reason,
            "title": self.title,
        }


@dataclass(frozen=True, slots=True, repr=False)
class PruneMergeDecisionSummary:
    """Immutable lossless summary of all prune, merge, and retain decisions made for a candidate graph."""

    retained_ids: tuple[UUID, ...]
    pruned_ids: tuple[UUID, ...]
    merged_ids: tuple[UUID, ...]
    retain_decisions: tuple[RetainDecision, ...] = ()
    prune_decisions: tuple[PruneDecision, ...] = ()
    merge_decisions: tuple[MergeDecision, ...] = ()
    total_input_nodes: int = 0
    total_retained_nodes: int = 0
    total_pruned_nodes: int = 0
    total_merged_nodes: int = 0
    total_input_edges: int = 0
    total_retained_edges: int = 0

    def __repr__(self) -> str:
        return "PruneMergeDecisionSummary()"

    def __str__(self) -> str:
        return "PruneMergeDecisionSummary()"

    def to_dict(self) -> dict[str, Any]:
        """Convert decision summary to deterministic dictionary representation."""
        return {
            "merge_decisions": [d.to_dict() for d in self.merge_decisions],
            "merged_ids": [str(i) for i in self.merged_ids],
            "prune_decisions": [d.to_dict() for d in self.prune_decisions],
            "pruned_ids": [str(i) for i in self.pruned_ids],
            "retain_decisions": [d.to_dict() for d in self.retain_decisions],
            "retained_ids": [str(i) for i in self.retained_ids],
            "total_input_edges": self.total_input_edges,
            "total_input_nodes": self.total_input_nodes,
            "total_merged_nodes": self.total_merged_nodes,
            "total_pruned_nodes": self.total_pruned_nodes,
            "total_retained_edges": self.total_retained_edges,
            "total_retained_nodes": self.total_retained_nodes,
        }


PruningDecisionSummary = PruneMergeDecisionSummary


# =============================================================================
# Output DTO
# =============================================================================


@dataclass(frozen=True, slots=True, repr=False)
class PrunedPlanGraph:
    """Immutable result of deterministic lesson-graph pruning and merge reduction.

    Attributes:
        owner_id: Strict owner UUID.
        target_id: Canonical UUID of the root target concept (ALWAYS index 0 of nodes).
        nodes: Deterministically ordered tuple of retained concept nodes.
        edges: Deterministically ordered tuple of unique directed edges between retained nodes.
        retained_ids: Deterministically ordered tuple of retained concept UUIDs.
        pruned_ids: Deterministically ordered tuple of pruned concept UUIDs.
        merged_ids: Deterministically ordered tuple of concept UUIDs merged away.
        decision_summary: Lossless summary of all prune, merge, and retain decisions.
        plan_id: Optional lesson plan UUID.
    """

    owner_id: UUID
    target_id: UUID
    nodes: tuple[CandidateConceptNode, ...]
    edges: tuple[CandidateConceptEdge, ...]
    retained_ids: tuple[UUID, ...]
    pruned_ids: tuple[UUID, ...]
    merged_ids: tuple[UUID, ...]
    decision_summary: PruneMergeDecisionSummary
    plan_id: UUID | None = None

    def __post_init__(self) -> None:
        try:
            norm_owner = _validate_exact_uuid(self.owner_id)
            norm_target = _validate_exact_uuid(self.target_id)
            norm_plan = (
                _validate_exact_uuid(self.plan_id)
                if self.plan_id is not None
                else None
            )

            if not isinstance(self.nodes, (tuple, list)):
                raise LessonGraphPruningValidationError()
            if len(self.nodes) == 0:
                raise LessonGraphPruningValidationError()

            # Ensure target concept is present and is ALWAYS index 0
            if self.nodes[0].id != norm_target or not self.nodes[0].is_target:
                raise LessonGraphPruningValidationError()

            object.__setattr__(self, "owner_id", norm_owner)
            object.__setattr__(self, "target_id", norm_target)
            object.__setattr__(self, "nodes", tuple(self.nodes))
            object.__setattr__(self, "edges", tuple(self.edges))
            object.__setattr__(self, "retained_ids", tuple(self.retained_ids))
            object.__setattr__(self, "pruned_ids", tuple(self.pruned_ids))
            object.__setattr__(self, "merged_ids", tuple(self.merged_ids))
            object.__setattr__(self, "decision_summary", self.decision_summary)
            object.__setattr__(self, "plan_id", norm_plan)
        except LessonGraphPruningError:
            raise
        except Exception:
            raise LessonGraphPruningValidationError() from None

    def __repr__(self) -> str:
        return "PrunedPlanGraph()"

    def __str__(self) -> str:
        return "PrunedPlanGraph()"

    def to_dict(self) -> dict[str, Any]:
        """Convert pruned graph to deterministic dictionary representation."""
        return {
            "decision_summary": self.decision_summary.to_dict(),
            "edges": [e.to_dict() for e in self.edges],
            "merged_ids": [str(i) for i in self.merged_ids],
            "nodes": [n.to_dict() for n in self.nodes],
            "owner_id": str(self.owner_id),
            "plan_id": str(self.plan_id) if self.plan_id is not None else None,
            "pruned_ids": [str(i) for i in self.pruned_ids],
            "retained_ids": [str(i) for i in self.retained_ids],
            "target_id": str(self.target_id),
        }

    def to_json(self) -> str:
        """Serialize pruned graph to canonical deterministic JSON string."""
        return json.dumps(self.to_dict(), sort_keys=True, separators=(",", ":"))

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> PrunedPlanGraph:
        """Construct pruned graph from dictionary, rejecting unknown fields."""
        if not isinstance(data, (dict, Mapping)):
            raise LessonGraphPruningValidationError()
        allowed = {
            "decision_summary",
            "edges",
            "merged_ids",
            "nodes",
            "owner_id",
            "plan_id",
            "pruned_ids",
            "retained_ids",
            "target_id",
        }
        if set(data.keys()) - allowed:
            raise LessonGraphPruningValidationError()

        data_copy = dict(data)
        if "owner_id" in data_copy and isinstance(data_copy["owner_id"], str):
            data_copy["owner_id"] = _validate_exact_uuid(data_copy["owner_id"])
        if "target_id" in data_copy and isinstance(data_copy["target_id"], str):
            data_copy["target_id"] = _validate_exact_uuid(data_copy["target_id"])
        if (
            "plan_id" in data_copy
            and data_copy["plan_id"] is not None
            and isinstance(data_copy["plan_id"], str)
        ):
            data_copy["plan_id"] = _validate_exact_uuid(data_copy["plan_id"])
        if "nodes" in data_copy and isinstance(data_copy["nodes"], (tuple, list)):
            data_copy["nodes"] = tuple(
                n if type(n) is CandidateConceptNode else CandidateConceptNode.from_dict(n)
                for n in data_copy["nodes"]
            )
        if "edges" in data_copy and isinstance(data_copy["edges"], (tuple, list)):
            data_copy["edges"] = tuple(
                e if type(e) is CandidateConceptEdge else CandidateConceptEdge.from_dict(e)
                for e in data_copy["edges"]
            )
        if "retained_ids" in data_copy and isinstance(data_copy["retained_ids"], (tuple, list)):
            data_copy["retained_ids"] = tuple(
                _validate_exact_uuid(i) for i in data_copy["retained_ids"]
            )
        if "pruned_ids" in data_copy and isinstance(data_copy["pruned_ids"], (tuple, list)):
            data_copy["pruned_ids"] = tuple(
                _validate_exact_uuid(i) for i in data_copy["pruned_ids"]
            )
        if "merged_ids" in data_copy and isinstance(data_copy["merged_ids"], (tuple, list)):
            data_copy["merged_ids"] = tuple(
                _validate_exact_uuid(i) for i in data_copy["merged_ids"]
            )

        return cls(**data_copy)

    @classmethod
    def from_json(cls, json_str: str) -> PrunedPlanGraph:
        """Deserialize pruned graph from JSON string."""
        if type(json_str) is not str or isinstance(json_str, bool):
            raise LessonGraphPruningValidationError()
        try:
            parsed = json.loads(json_str)
        except Exception:
            raise LessonGraphPruningValidationError() from None
        return cls.from_dict(parsed)


PruningResult = PrunedPlanGraph
PrunedGraph = PrunedPlanGraph


# =============================================================================
# Reducer Implementation
# =============================================================================


def prune_and_merge_lesson_graph(graph: CandidatePlanGraph) -> PrunedPlanGraph:
    """Pure, bounded, deterministic reduction of a candidate plan graph.

    Pipeline operations:
    1. Validation:
       Strict owner scoping, closed edge kinds, length bounds, no self-loops or
       duplicate edges, safe untrusted text.
    2. Explicit alias & canonical key merging:
       Concepts with matching canonical keys or matching explicit aliases are merged.
       Merging across owners is strictly forbidden.
       Citation provenance and plan memberships are unioned, deduplicated, and preserved without loss.
       Self-loops resulting from merges are removed.
       Duplicate edges resulting from merges are collapsed.
    3. Pruning:
       Retains the target concept and every concept node on a directed path to the target.
       Disconnected or irrelevant concepts without paths to target are pruned.
       Diamond prerequisites and directed cycles are safely preserved.
    4. Deterministic ordering:
       The target concept is always placed at index 0 of the returned nodes.
       All remaining nodes, edges, IDs, and decisions are deterministically sorted.
    5. Lossless decision reporting:
       Returns retained, pruned, and merged IDs along with a complete decision summary.
    """
    if type(graph) is not CandidatePlanGraph:
        if isinstance(graph, (dict, Mapping)):
            graph = CandidatePlanGraph.from_dict(graph)
        else:
            raise LessonGraphPruningValidationError()

    node_map: dict[UUID, CandidateConceptNode] = {n.id: n for n in graph.nodes}
    key_to_node_ids: dict[str, list[UUID]] = {}
    for n in graph.nodes:
        key_to_node_ids.setdefault(n.canonical_key, []).append(n.id)

    # -------------------------------------------------------------------------
    # Disjoint Set Union (Union-Find) for Alias Merging
    # -------------------------------------------------------------------------
    parent: dict[UUID, UUID] = {n.id: n.id for n in graph.nodes}

    def find(x: UUID) -> UUID:
        root = x
        while parent[root] != root:
            root = parent[root]
        curr = x
        while curr != root:
            nxt = parent[curr]
            parent[curr] = root
            curr = nxt
        return root

    def union(a: UUID, b: UUID) -> None:
        root_a = find(a)
        root_b = find(b)
        if root_a != root_b:
            node_a = node_map[root_a]
            node_b = node_map[root_b]
            # Strict safety check: NEVER merge across owners
            if node_a.owner_id != node_b.owner_id:
                raise LessonGraphPruningValidationError()
            # If target node is involved, target node must always remain root
            if root_a == graph.target_id:
                parent[root_b] = root_a
            elif root_b == graph.target_id:
                parent[root_a] = root_b
            else:
                # Deterministic tie-breaker: smaller canonical UUID string becomes root
                if str(root_a) <= str(root_b):
                    parent[root_b] = root_a
                else:
                    parent[root_a] = root_b

    # Merge Criterion A: Same canonical concept key
    for _, nids in key_to_node_ids.items():
        if len(nids) > 1:
            first = nids[0]
            for other_id in nids[1:]:
                union(first, other_id)

    # Merge Criterion B: Explicit aliases defined on concept nodes
    for n in graph.nodes:
        for alias in n.aliases:
            if alias in key_to_node_ids:
                for target_id in key_to_node_ids[alias]:
                    union(n.id, target_id)

    # Merge Criterion C: Explicit aliases defined on graph
    for ca in graph.aliases:
        alias_nodes = key_to_node_ids.get(ca.alias, [])
        target_nodes: list[UUID] = []
        if ca.canonical_id is not None and ca.canonical_id in node_map:
            target_nodes.append(ca.canonical_id)
        if ca.canonical_key is not None and ca.canonical_key in key_to_node_ids:
            target_nodes.extend(key_to_node_ids[ca.canonical_key])

        for an_id in alias_nodes:
            for tn_id in target_nodes:
                union(an_id, tn_id)

    # -------------------------------------------------------------------------
    # Cluster Assembly and Survivor Node Synthesis
    # -------------------------------------------------------------------------
    clusters: dict[UUID, list[CandidateConceptNode]] = {}
    for n in graph.nodes:
        root = find(n.id)
        clusters.setdefault(root, []).append(n)

    survivor_nodes: dict[UUID, CandidateConceptNode] = {}
    node_id_map: dict[UUID, UUID] = {}
    merge_decisions: list[MergeDecision] = []
    merged_ids: list[UUID] = []

    for root, cluster in clusters.items():
        if len(cluster) == 1:
            node = cluster[0]
            survivor_nodes[node.id] = node
            node_id_map[node.id] = node.id
            continue

        # Determine canonical survivor
        # 1. Target node always takes precedence
        survivor: CandidateConceptNode | None = None
        for n in cluster:
            if n.id == graph.target_id:
                survivor = n
                break

        if survivor is None:
            # Deterministic ordering for survivor selection
            sorted_cluster = sorted(cluster, key=lambda n: str(n.id))
            survivor = sorted_cluster[0]

        # Union and deduplicate provenance, plan memberships, and aliases
        all_provenance: list[ConceptProvenance] = list(survivor.provenance)
        seen_prov = {
            (p.source_kind, p.source_id, p.locator, p.exact_quote)
            for p in all_provenance
        }

        all_memberships: list[PlanMembership] = list(survivor.plan_memberships)
        seen_mem = {m.plan_id for m in all_memberships}

        all_aliases: list[str] = list(survivor.aliases)
        seen_aliases = set(all_aliases)

        other_descriptions: list[str] = []

        for other in cluster:
            node_id_map[other.id] = survivor.id
            if other.id == survivor.id:
                continue

            merged_ids.append(other.id)

            prov_added = 0
            for p in other.provenance:
                pkey = (p.source_kind, p.source_id, p.locator, p.exact_quote)
                if pkey not in seen_prov:
                    seen_prov.add(pkey)
                    all_provenance.append(p)
                    prov_added += 1

            mem_added = 0
            for m in other.plan_memberships:
                if m.plan_id not in seen_mem:
                    seen_mem.add(m.plan_id)
                    all_memberships.append(
                        PlanMembership(
                            plan_id=m.plan_id,
                            owner_id=survivor.owner_id,
                            concept_id=survivor.id,
                            id=m.id,
                        )
                    )
                    mem_added += 1

            if other.description:
                other_descriptions.append(other.description)

            if other.canonical_key != survivor.canonical_key:
                if other.canonical_key not in seen_aliases:
                    seen_aliases.add(other.canonical_key)
                    all_aliases.append(other.canonical_key)
                mreason = MergeReason.EXPLICIT_ALIAS
            else:
                mreason = MergeReason.CANONICAL_KEY_MATCH

            for a in other.aliases:
                if a not in seen_aliases and a != survivor.canonical_key:
                    seen_aliases.add(a)
                    all_aliases.append(a)

            merge_decisions.append(
                MergeDecision(
                    merged_node_id=other.id,
                    canonical_node_id=survivor.id,
                    merged_key=other.canonical_key,
                    canonical_key=survivor.canonical_key,
                    reason=mreason,
                    provenance_count_added=prov_added,
                    membership_count_added=mem_added,
                )
            )

        all_provenance.sort(
            key=lambda x: (
                x.source_kind,
                x.source_id,
                x.locator,
                x.exact_quote or "",
            )
        )
        all_memberships.sort(key=lambda x: str(x.plan_id))
        all_aliases.sort()

        final_desc = survivor.description
        if not final_desc and other_descriptions:
            final_desc = other_descriptions[0]

        unified_survivor = CandidateConceptNode(
            id=survivor.id,
            owner_id=survivor.owner_id,
            title=survivor.title,
            canonical_key=survivor.canonical_key,
            description=final_desc,
            provenance=tuple(all_provenance),
            plan_memberships=tuple(all_memberships),
            aliases=tuple(all_aliases),
            concept_id=survivor.concept_id,
            is_target=(survivor.id == graph.target_id),
        )
        survivor_nodes[survivor.id] = unified_survivor

    # -------------------------------------------------------------------------
    # Edge Rewiring, Self-loop Elimination, and Edge Deduplication
    # -------------------------------------------------------------------------
    rewired_edges: list[CandidateConceptEdge] = []
    seen_edges: set[tuple[UUID, UUID, str]] = set()

    for e in graph.edges:
        src = node_id_map[e.source_id]
        tgt = node_id_map[e.target_id]
        if src == tgt:
            # Self-loops resulting from alias merges are safely eliminated
            continue
        ekey = (src, tgt, e.edge_type.value)
        if ekey in seen_edges:
            # Duplicate edges resulting from alias merges are collapsed
            continue
        seen_edges.add(ekey)
        rewired_edges.append(
            CandidateConceptEdge(
                source_id=src,
                target_id=tgt,
                edge_type=e.edge_type,
                id=e.id,
            )
        )

    # -------------------------------------------------------------------------
    # Backward Reachability Traversal from Target
    # -------------------------------------------------------------------------
    incoming_edges: dict[UUID, list[UUID]] = {nid: [] for nid in survivor_nodes}
    for e in rewired_edges:
        if e.target_id in incoming_edges:
            incoming_edges[e.target_id].append(e.source_id)

    target_survivor_id = node_id_map[graph.target_id]
    reachable: set[UUID] = set()
    queue: deque[UUID] = deque([target_survivor_id])
    reachable.add(target_survivor_id)

    while queue:
        curr = queue.popleft()
        for pred in incoming_edges.get(curr, []):
            if pred not in reachable and pred in survivor_nodes:
                reachable.add(pred)
                queue.append(pred)

    # -------------------------------------------------------------------------
    # Partition into Retained and Pruned Concepts
    # -------------------------------------------------------------------------
    retained_nodes: list[CandidateConceptNode] = []
    retained_ids: list[UUID] = []
    pruned_ids: list[UUID] = []
    prune_decisions: list[PruneDecision] = []
    retain_decisions: list[RetainDecision] = []

    for nid, node in survivor_nodes.items():
        if nid in reachable:
            retained_nodes.append(node)
            retained_ids.append(nid)
            retain_decisions.append(
                RetainDecision(
                    node_id=nid,
                    canonical_key=node.canonical_key,
                    title=node.title,
                    is_target=(nid == target_survivor_id),
                    reason="target" if nid == target_survivor_id else "required_by_target",
                )
            )
        else:
            pruned_ids.append(nid)
            prune_decisions.append(
                PruneDecision(
                    node_id=nid,
                    canonical_key=node.canonical_key,
                    title=node.title,
                    reason=PruneReason.DISCONNECTED,
                    details="No prerequisite path to target concept",
                )
            )

    # Retained edges only between retained nodes
    final_edges: list[CandidateConceptEdge] = [
        e
        for e in rewired_edges
        if e.source_id in reachable and e.target_id in reachable
    ]

    # -------------------------------------------------------------------------
    # Deterministic Ordering
    # -------------------------------------------------------------------------
    # Target node is ALWAYS index 0 in retained nodes
    target_node = next(n for n in retained_nodes if n.id == target_survivor_id)
    other_retained = [n for n in retained_nodes if n.id != target_survivor_id]
    other_retained.sort(key=lambda n: (n.canonical_key, str(n.id)))
    deterministic_nodes = (target_node, *other_retained)

    final_edges.sort(
        key=lambda e: (str(e.source_id), str(e.target_id), e.edge_type.value)
    )

    retained_ids_deterministic = (
        target_survivor_id,
        *sorted((i for i in retained_ids if i != target_survivor_id), key=str),
    )
    pruned_ids.sort(key=str)
    merged_ids.sort(key=str)

    prune_decisions.sort(key=lambda pd: str(pd.node_id))
    merge_decisions.sort(
        key=lambda md: (str(md.canonical_node_id), str(md.merged_node_id))
    )

    target_retain = [rd for rd in retain_decisions if rd.is_target]
    other_retain = sorted(
        [rd for rd in retain_decisions if not rd.is_target],
        key=lambda rd: str(rd.node_id),
    )
    retain_decisions_deterministic = (*target_retain, *other_retain)

    summary = PruneMergeDecisionSummary(
        retained_ids=retained_ids_deterministic,
        pruned_ids=tuple(pruned_ids),
        merged_ids=tuple(merged_ids),
        retain_decisions=retain_decisions_deterministic,
        prune_decisions=tuple(prune_decisions),
        merge_decisions=tuple(merge_decisions),
        total_input_nodes=len(graph.nodes),
        total_retained_nodes=len(deterministic_nodes),
        total_pruned_nodes=len(pruned_ids),
        total_merged_nodes=len(merged_ids),
        total_input_edges=len(graph.edges),
        total_retained_edges=len(final_edges),
    )

    return PrunedPlanGraph(
        owner_id=graph.owner_id,
        target_id=target_survivor_id,
        nodes=deterministic_nodes,
        edges=tuple(final_edges),
        retained_ids=retained_ids_deterministic,
        pruned_ids=tuple(pruned_ids),
        merged_ids=tuple(merged_ids),
        decision_summary=summary,
        plan_id=graph.plan_id,
    )


prune_lesson_graph = prune_and_merge_lesson_graph
reduce_lesson_graph = prune_and_merge_lesson_graph
