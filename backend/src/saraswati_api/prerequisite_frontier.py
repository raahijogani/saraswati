"""Pure, bounded, resumable prerequisite-frontier expansion state machine for Saraswati lesson planning.

Architectural and safety boundaries:
1. Pure offline execution:
   Defines frozen, slotted immutable state DTOs and deterministic transition functions.
   Does not perform database queries, HTTP routing, LLM/provider calls, subprocesses,
   filesystem I/O, or background task scheduling.
2. Server-bound owner identity:
   Owner identity (owner_id: UUID) is strictly validated against canonical lowercase 36-char
   UUID representations. Bool, int, float, and UUID subclasses are rejected. All nodes and
   expansion items must match the request owner scope; merging across owners is strictly prohibited.
3. Untrusted passive text and prompt-injection rejection:
   Concept titles, descriptions, citation locators, and quotes are treated strictly as untrusted
   passive data strings. Executable code, shell commands, directory traversals, script tags,
   and prompt-injection attacks are rejected with PrerequisiteFrontierSecurityError.
4. Deterministic ordering and deduplication:
   Candidates and edges are deterministically normalized and deduplicated by canonical concept key.
   Target node is always preserved at index 0. All other nodes and edges are deterministically sorted.
   Duplicate provenance records are merged, deduplicated, and sorted.
5. Strict provenance enforcement:
   Source-backed prerequisite candidates must have non-empty, valid provenance locators referencing
   approved source kinds (document_chunks, web_evidence). Fabricated or missing provenance is strictly rejected.
6. Cycle detection and edge integrity:
   Cycle detection identifies directed cycles in prerequisite/support relationships, setting
   StopReason.CYCLE_DETECTED. Self-loops, duplicate edges, and malformed edges are rejected.
7. Explicit budgets and non-silent truncation:
   Limits on iterations, nodes, edges, and expansion items are enforced. When a budget is reached,
   an explicit stop reason is set and is_truncated is True; state is never silently truncated.
8. Resumability and schema versioning:
   Canonical JSON serialization and deserialization with strict schema versioning. Rejects unknown
   fields and incompatible resume states.
9. Canary protection and redacted errors:
   All DTO repr/str return constant redacted strings. All exceptions suppress cause (from None)
   and return constant sanitized error messages, never leaking caller parameters, canaries, or diagnostics.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from enum import StrEnum
import json
import math
import re
from typing import Any, Final
from uuid import UUID

from saraswati_api.source_retrieval import ALLOWED_SOURCE_KINDS, SourceKind

try:
    from saraswati_db.models import EdgeType
except ImportError:
    EdgeType = None  # type: ignore[assignment, misc]

try:
    from saraswati_api.target_concept_resolution import (
        ResolvedTargetConcept,
        TargetConceptProvenance,
    )
except ImportError:
    ResolvedTargetConcept = None  # type: ignore[assignment, misc]
    TargetConceptProvenance = None  # type: ignore[assignment, misc]

__all__ = [
    "DEFAULT_MAX_EDGES",
    "DEFAULT_MAX_EXPANSION_ITEMS",
    "DEFAULT_MAX_ITERATIONS",
    "DEFAULT_MAX_NODES",
    "MAX_DESCRIPTION_CHARS",
    "MAX_EXACT_QUOTE_CHARS",
    "MAX_LOCATOR_CHARS",
    "MAX_MAX_EDGES",
    "MAX_MAX_EXPANSION_ITEMS",
    "MAX_MAX_ITERATIONS",
    "MAX_MAX_NODES",
    "MAX_PROVENANCE_PER_NODE",
    "MAX_SOURCE_ID_CHARS",
    "MAX_TITLE_CHARS",
    "MIN_EXACT_QUOTE_CHARS",
    "MIN_LOCATOR_CHARS",
    "MIN_SOURCE_ID_CHARS",
    "MIN_TITLE_CHARS",
    "PREREQUISITE_FRONTIER_ERROR_MESSAGE",
    "PREREQUISITE_FRONTIER_SECURITY_ERROR_MESSAGE",
    "PREREQUISITE_FRONTIER_VALIDATION_ERROR_MESSAGE",
    "SCHEMA_VERSION",
    "ExpansionInput",
    "ExpansionResult",
    "FrontierEdge",
    "FrontierExpansionInput",
    "FrontierExpansionItem",
    "FrontierExpansionResult",
    "FrontierNode",
    "FrontierProvenance",
    "FrontierState",
    "FrontierUncertainty",
    "PrerequisiteEdgeType",
    "PrerequisiteFrontierError",
    "PrerequisiteFrontierSecurityError",
    "PrerequisiteFrontierStateMachine",
    "PrerequisiteFrontierValidationError",
    "StopReason",
    "deserialize_frontier_state",
    "detect_cycles",
    "expand_frontier_step",
    "initialize_frontier",
    "normalize_concept_key",
    "serialize_frontier_state",
    "step_frontier",
    "validate_resume_compatibility",
]

# =============================================================================
# Limits and Constants
# =============================================================================

SCHEMA_VERSION: Final[int] = 1

DEFAULT_MAX_ITERATIONS: Final[int] = 10
MAX_MAX_ITERATIONS: Final[int] = 50

DEFAULT_MAX_NODES: Final[int] = 50
MAX_MAX_NODES: Final[int] = 200

DEFAULT_MAX_EDGES: Final[int] = 100
MAX_MAX_EDGES: Final[int] = 500

DEFAULT_MAX_EXPANSION_ITEMS: Final[int] = 20
MAX_MAX_EXPANSION_ITEMS: Final[int] = 100

MAX_PROVENANCE_PER_NODE: Final[int] = 64

MIN_TITLE_CHARS: Final[int] = 1
MAX_TITLE_CHARS: Final[int] = 256

MAX_DESCRIPTION_CHARS: Final[int] = 4096

MIN_SOURCE_ID_CHARS: Final[int] = 1
MAX_SOURCE_ID_CHARS: Final[int] = 512

MIN_LOCATOR_CHARS: Final[int] = 1
MAX_LOCATOR_CHARS: Final[int] = 1024

MIN_EXACT_QUOTE_CHARS: Final[int] = 1
MAX_EXACT_QUOTE_CHARS: Final[int] = 2048

PREREQUISITE_FRONTIER_ERROR_MESSAGE: Final[str] = (
    "Prerequisite frontier expansion error"
)
PREREQUISITE_FRONTIER_VALIDATION_ERROR_MESSAGE: Final[str] = (
    "Invalid prerequisite frontier expansion request"
)
PREREQUISITE_FRONTIER_SECURITY_ERROR_MESSAGE: Final[str] = (
    "Prerequisite frontier security policy violation"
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


class PrerequisiteFrontierError(ValueError):
    """Base exception for prerequisite frontier expansion.

    Enforces a constant sanitized error message and suppresses cause and context
    to prevent leaking parameters, untrusted text, or internal diagnostics.
    """

    _MESSAGE: Final[str] = PREREQUISITE_FRONTIER_ERROR_MESSAGE

    def __init__(self, *args: object, **kwargs: object) -> None:
        super().__init__(self._MESSAGE)
        self.__cause__ = None
        self.__context__ = None
        self.__suppress_context__ = True

    def __str__(self) -> str:
        return self._MESSAGE

    def __repr__(self) -> str:
        return f"{self.__class__.__name__}({self._MESSAGE!r})"


class PrerequisiteFrontierValidationError(PrerequisiteFrontierError):
    """Raised when expansion inputs, node bounds, types, or edges fail validation."""

    _MESSAGE: Final[str] = PREREQUISITE_FRONTIER_VALIDATION_ERROR_MESSAGE


class PrerequisiteFrontierSecurityError(PrerequisiteFrontierValidationError):
    """Raised when unsafe executable code, shell injection, or prompt injection is detected."""

    _MESSAGE: Final[str] = PREREQUISITE_FRONTIER_SECURITY_ERROR_MESSAGE


# =============================================================================
# Closed Enums
# =============================================================================


class PrerequisiteEdgeType(StrEnum):
    """Closed enumeration of supported directed edge types for prerequisite and support relations."""

    PREREQUISITE_OF = "prerequisite_of"
    IMPLIES = "implies"
    DERIVED_FROM = "derived_from"
    GENERALIZES = "generalizes"


class StopReason(StrEnum):
    """Closed enumeration of reasons why frontier expansion completed or stopped."""

    COMPLETED = "completed"
    FRONTIER_EXHAUSTED = "frontier_exhausted"
    KNOWLEDGE_EDGE_REACHED = "knowledge_edge_reached"
    MAX_ITERATIONS_REACHED = "max_iterations_reached"
    MAX_NODES_REACHED = "max_nodes_reached"
    MAX_EDGES_REACHED = "max_edges_reached"
    ITEM_BUDGET_REACHED = "item_budget_reached"
    CYCLE_DETECTED = "cycle_detected"


# =============================================================================
# Validation and Helper Functions
# =============================================================================


def _check_safe_text(text: str) -> None:
    """Inspect text for prompt injections and executable code."""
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
        raise PrerequisiteFrontierSecurityError()

    for pattern in _RE_PROMPT_INJECTIONS:
        if pattern.search(text):
            raise PrerequisiteFrontierSecurityError()


def _validate_exact_uuid(val: Any) -> UUID:
    """Validate exact UUID instance or canonical lowercase 36-char UUID string."""
    if type(val) is UUID and not isinstance(val, bool):
        if not (0 <= val.int < (1 << 128)):
            raise PrerequisiteFrontierValidationError()
        return val

    if type(val) is str and not isinstance(val, bool):
        if len(val) != 36 or not _CANONICAL_UUID_RE.fullmatch(val):
            raise PrerequisiteFrontierValidationError()
        try:
            parsed = UUID(val)
            if str(parsed) != val:
                raise PrerequisiteFrontierValidationError()
            return parsed
        except Exception:
            raise PrerequisiteFrontierValidationError() from None

    raise PrerequisiteFrontierValidationError()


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
        raise PrerequisiteFrontierValidationError()
    cleaned = val.strip() if strip else val
    length = len(cleaned)
    if length < min_len or length > max_len:
        raise PrerequisiteFrontierValidationError()
    if "\x00" in cleaned:
        raise PrerequisiteFrontierValidationError()
    for ch in cleaned:
        code = ord(ch)
        if (code < 0x20 and code not in (0x09, 0x0A, 0x0D)) or code == 0x7F:
            raise PrerequisiteFrontierValidationError()
        if 0xD800 <= code <= 0xDFFF:
            raise PrerequisiteFrontierValidationError()
        if not allow_newlines and code in (0x0A, 0x0D):
            raise PrerequisiteFrontierValidationError()
    if cleaned.isspace() or not cleaned:
        raise PrerequisiteFrontierValidationError()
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
    raise PrerequisiteFrontierValidationError()


def _normalize_edge_type(val: Any) -> PrerequisiteEdgeType:
    """Strictly normalize and validate edge type to PrerequisiteEdgeType."""
    if type(val) is PrerequisiteEdgeType:
        return val
    if EdgeType is not None and type(val) is EdgeType:
        try:
            return PrerequisiteEdgeType(val.value)
        except ValueError:
            raise PrerequisiteFrontierValidationError() from None
    if type(val) is str and not isinstance(val, bool):
        try:
            return PrerequisiteEdgeType(val)
        except ValueError:
            raise PrerequisiteFrontierValidationError() from None
    raise PrerequisiteFrontierValidationError()


def normalize_concept_key(text: str) -> str:
    """Deterministically derive a canonical concept key from concept title or topic.

    Converts to lowercase, strips leading/trailing whitespace, and collapses internal
    whitespace sequences to a single space.
    """
    if type(text) is not str or isinstance(text, bool):
        raise PrerequisiteFrontierValidationError()
    _check_safe_text(text)
    cleaned = " ".join(text.strip().split())
    if not cleaned:
        raise PrerequisiteFrontierValidationError()
    return cleaned.lower()


def _validate_int_bound(
    val: Any, *, min_val: int, max_val: int
) -> int:
    """Validate strict integer within bounds, strictly rejecting bool."""
    if type(val) is not int or isinstance(val, bool):
        raise PrerequisiteFrontierValidationError()
    if val < min_val or val > max_val:
        raise PrerequisiteFrontierValidationError()
    return val


# =============================================================================
# Data Transfer Objects
# =============================================================================


@dataclass(frozen=True, slots=True, repr=False)
class FrontierProvenance:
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
        except PrerequisiteFrontierError:
            raise
        except Exception:
            raise PrerequisiteFrontierValidationError() from None

    def __repr__(self) -> str:
        return "FrontierProvenance()"

    def __str__(self) -> str:
        return "FrontierProvenance()"

    def to_dict(self) -> dict[str, Any]:
        """Convert provenance to deterministic dictionary representation."""
        return {
            "exact_quote": self.exact_quote,
            "locator": self.locator,
            "source_id": self.source_id,
            "source_kind": self.source_kind,
        }

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> FrontierProvenance:
        """Construct provenance from dictionary, rejecting unknown fields."""
        if not isinstance(data, (dict, Mapping)):
            raise PrerequisiteFrontierValidationError()
        allowed = {"source_id", "source_kind", "locator", "exact_quote"}
        if set(data.keys()) - allowed:
            raise PrerequisiteFrontierValidationError()
        return cls(**dict(data))


@dataclass(frozen=True, slots=True, repr=False)
class FrontierUncertainty:
    """Immutable uncertainty state preserving learner or evidence uncertainty for a concept.

    Attributes:
        is_uncertain: Whether the concept understanding or prerequisite relation is uncertain.
        reason: Optional brief reason explaining the uncertainty.
        confidence: Optional confidence score in [0.0, 1.0].
    """

    is_uncertain: bool = False
    reason: str | None = None
    confidence: float | None = None

    def __post_init__(self) -> None:
        try:
            if type(self.is_uncertain) is not bool:
                raise PrerequisiteFrontierValidationError()

            norm_reason = None
            if self.reason is not None:
                norm_reason = _validate_bounded_str(
                    self.reason,
                    min_len=1,
                    max_len=MAX_DESCRIPTION_CHARS,
                )

            norm_conf = None
            if self.confidence is not None:
                if (
                    isinstance(self.confidence, bool)
                    or type(self.confidence) not in (int, float)
                ):
                    raise PrerequisiteFrontierValidationError()
                val_float = float(self.confidence)
                if (
                    math.isnan(val_float)
                    or math.isinf(val_float)
                    or not (0.0 <= val_float <= 1.0)
                ):
                    raise PrerequisiteFrontierValidationError()
                norm_conf = val_float

            object.__setattr__(self, "is_uncertain", self.is_uncertain)
            object.__setattr__(self, "reason", norm_reason)
            object.__setattr__(self, "confidence", norm_conf)
        except PrerequisiteFrontierError:
            raise
        except Exception:
            raise PrerequisiteFrontierValidationError() from None

    def __repr__(self) -> str:
        return "FrontierUncertainty()"

    def __str__(self) -> str:
        return "FrontierUncertainty()"

    def to_dict(self) -> dict[str, Any]:
        """Convert uncertainty to deterministic dictionary."""
        return {
            "confidence": self.confidence,
            "is_uncertain": self.is_uncertain,
            "reason": self.reason,
        }

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> FrontierUncertainty:
        """Construct uncertainty from dictionary, rejecting unknown fields."""
        if not isinstance(data, (dict, Mapping)):
            raise PrerequisiteFrontierValidationError()
        allowed = {"is_uncertain", "reason", "confidence"}
        if set(data.keys()) - allowed:
            raise PrerequisiteFrontierValidationError()
        return cls(**dict(data))


@dataclass(frozen=True, slots=True, repr=False)
class FrontierNode:
    """Immutable concept node in the prerequisite frontier graph.

    Attributes:
        owner_id: Strict owner UUID owning this concept.
        canonical_key: Normalized lowercase concept key.
        title: Concept title (untrusted passive text).
        description: Optional concept description.
        provenance: Non-empty tuple of citations for source-backed prerequisites;
            may be empty for pure explicit user topics.
        depth: Distance from target (target is at depth 0, direct prerequisites at depth 1, etc.).
        is_target: True if this is the root target concept node.
        is_known: True if the learner already understands this concept (edge of knowledge).
        uncertainty: Optional uncertainty record.
        concept_id: Optional existing knowledge graph concept UUID.
    """

    owner_id: UUID
    canonical_key: str
    title: str
    description: str | None = None
    provenance: tuple[FrontierProvenance, ...] = ()
    depth: int = 0
    is_target: bool = False
    is_known: bool = False
    uncertainty: FrontierUncertainty | None = None
    concept_id: UUID | None = None

    def __post_init__(self) -> None:
        try:
            norm_owner = _validate_exact_uuid(self.owner_id)
            norm_title = _validate_bounded_str(
                self.title,
                min_len=MIN_TITLE_CHARS,
                max_len=MAX_TITLE_CHARS,
            )
            norm_key = normalize_concept_key(norm_title)
            if type(self.canonical_key) is not str or self.canonical_key != norm_key:
                raise PrerequisiteFrontierValidationError()

            norm_desc = None
            if self.description is not None:
                norm_desc = _validate_bounded_str(
                    self.description,
                    min_len=1,
                    max_len=MAX_DESCRIPTION_CHARS,
                )

            norm_depth = _validate_int_bound(
                self.depth, min_val=0, max_val=MAX_MAX_ITERATIONS
            )
            if type(self.is_target) is not bool:
                raise PrerequisiteFrontierValidationError()
            if type(self.is_known) is not bool:
                raise PrerequisiteFrontierValidationError()

            norm_cid = (
                _validate_exact_uuid(self.concept_id)
                if self.concept_id is not None
                else None
            )

            norm_unc: FrontierUncertainty | None = None
            if self.uncertainty is not None:
                if type(self.uncertainty) is FrontierUncertainty:
                    norm_unc = self.uncertainty
                elif isinstance(self.uncertainty, (dict, Mapping)):
                    norm_unc = FrontierUncertainty.from_dict(self.uncertainty)
                else:
                    raise PrerequisiteFrontierValidationError()

            if not isinstance(self.provenance, (tuple, list)):
                raise PrerequisiteFrontierValidationError()
            if not self.is_target and len(self.provenance) == 0:
                # Source-backed prerequisites MUST have supporting provenance
                raise PrerequisiteFrontierValidationError()
            if len(self.provenance) > MAX_PROVENANCE_PER_NODE:
                raise PrerequisiteFrontierValidationError()

            clean_prov: list[FrontierProvenance] = []
            seen_prov: set[tuple[str, str, str, str | None]] = set()
            for p in self.provenance:
                item: FrontierProvenance
                if type(p) is FrontierProvenance:
                    item = p
                elif TargetConceptProvenance is not None and type(p) is TargetConceptProvenance:
                    item = FrontierProvenance(
                        source_id=p.source_id,
                        source_kind=p.source_kind,
                        locator=p.locator,
                        exact_quote=p.exact_quote,
                    )
                elif isinstance(p, (dict, Mapping)):
                    item = FrontierProvenance.from_dict(p)
                else:
                    raise PrerequisiteFrontierValidationError()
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

            object.__setattr__(self, "owner_id", norm_owner)
            object.__setattr__(self, "canonical_key", norm_key)
            object.__setattr__(self, "title", norm_title)
            object.__setattr__(self, "description", norm_desc)
            object.__setattr__(self, "provenance", tuple(clean_prov))
            object.__setattr__(self, "depth", norm_depth)
            object.__setattr__(self, "is_target", self.is_target)
            object.__setattr__(self, "is_known", self.is_known)
            object.__setattr__(self, "uncertainty", norm_unc)
            object.__setattr__(self, "concept_id", norm_cid)
        except PrerequisiteFrontierError:
            raise
        except Exception:
            raise PrerequisiteFrontierValidationError() from None

    def __repr__(self) -> str:
        return "FrontierNode()"

    def __str__(self) -> str:
        return "FrontierNode()"

    def to_dict(self) -> dict[str, Any]:
        """Convert node to deterministic dictionary representation."""
        return {
            "canonical_key": self.canonical_key,
            "concept_id": str(self.concept_id) if self.concept_id is not None else None,
            "depth": self.depth,
            "description": self.description,
            "is_known": self.is_known,
            "is_target": self.is_target,
            "owner_id": str(self.owner_id),
            "provenance": [p.to_dict() for p in self.provenance],
            "title": self.title,
            "uncertainty": self.uncertainty.to_dict() if self.uncertainty else None,
        }

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> FrontierNode:
        """Construct node from dictionary, rejecting unknown fields."""
        if not isinstance(data, (dict, Mapping)):
            raise PrerequisiteFrontierValidationError()
        allowed = {
            "canonical_key",
            "concept_id",
            "depth",
            "description",
            "is_known",
            "is_target",
            "owner_id",
            "provenance",
            "title",
            "uncertainty",
        }
        if set(data.keys()) - allowed:
            raise PrerequisiteFrontierValidationError()

        data_copy = dict(data)
        if "owner_id" in data_copy and isinstance(data_copy["owner_id"], str):
            data_copy["owner_id"] = _validate_exact_uuid(data_copy["owner_id"])
        if (
            "concept_id" in data_copy
            and data_copy["concept_id"] is not None
            and isinstance(data_copy["concept_id"], str)
        ):
            data_copy["concept_id"] = _validate_exact_uuid(data_copy["concept_id"])
        if "provenance" in data_copy and isinstance(
            data_copy["provenance"], (tuple, list)
        ):
            data_copy["provenance"] = tuple(
                p if type(p) is FrontierProvenance else FrontierProvenance.from_dict(p)
                for p in data_copy["provenance"]
            )
        if (
            "uncertainty" in data_copy
            and data_copy["uncertainty"] is not None
            and isinstance(data_copy["uncertainty"], (dict, Mapping))
        ):
            data_copy["uncertainty"] = FrontierUncertainty.from_dict(
                data_copy["uncertainty"]
            )
        return cls(**data_copy)


@dataclass(frozen=True, slots=True, repr=False)
class FrontierEdge:
    """Immutable directed graph edge representing a prerequisite or support relationship.

    In Saraswati, prerequisite edges are directed from prerequisite -> dependent
    (e.g. source_key is the prerequisite that precedes target_key).

    Attributes:
        source_key: Canonical key of the source concept (e.g. prerequisite).
        target_key: Canonical key of the target concept (e.g. dependent concept).
        edge_type: Type of directed relationship (prerequisite_of, implies, derived_from, generalizes).
        edge_id: Optional edge UUID.
        source_concept_id: Optional source concept UUID.
        target_concept_id: Optional target concept UUID.
    """

    source_key: str
    target_key: str
    edge_type: PrerequisiteEdgeType = PrerequisiteEdgeType.PREREQUISITE_OF
    edge_id: UUID | None = None
    source_concept_id: UUID | None = None
    target_concept_id: UUID | None = None

    def __post_init__(self) -> None:
        try:
            norm_src = normalize_concept_key(self.source_key)
            norm_tgt = normalize_concept_key(self.target_key)
            if norm_src == norm_tgt:
                # No self-loops allowed!
                raise PrerequisiteFrontierValidationError()

            norm_type = _normalize_edge_type(self.edge_type)
            norm_eid = (
                _validate_exact_uuid(self.edge_id)
                if self.edge_id is not None
                else None
            )
            norm_sid = (
                _validate_exact_uuid(self.source_concept_id)
                if self.source_concept_id is not None
                else None
            )
            norm_tid = (
                _validate_exact_uuid(self.target_concept_id)
                if self.target_concept_id is not None
                else None
            )

            object.__setattr__(self, "source_key", norm_src)
            object.__setattr__(self, "target_key", norm_tgt)
            object.__setattr__(self, "edge_type", norm_type)
            object.__setattr__(self, "edge_id", norm_eid)
            object.__setattr__(self, "source_concept_id", norm_sid)
            object.__setattr__(self, "target_concept_id", norm_tid)
        except PrerequisiteFrontierError:
            raise
        except Exception:
            raise PrerequisiteFrontierValidationError() from None

    def __repr__(self) -> str:
        return "FrontierEdge()"

    def __str__(self) -> str:
        return "FrontierEdge()"

    def to_dict(self) -> dict[str, Any]:
        """Convert edge to deterministic dictionary representation."""
        return {
            "edge_id": str(self.edge_id) if self.edge_id is not None else None,
            "edge_type": self.edge_type.value,
            "source_concept_id": (
                str(self.source_concept_id)
                if self.source_concept_id is not None
                else None
            ),
            "source_key": self.source_key,
            "target_concept_id": (
                str(self.target_concept_id)
                if self.target_concept_id is not None
                else None
            ),
            "target_key": self.target_key,
        }

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> FrontierEdge:
        """Construct edge from dictionary, rejecting unknown fields."""
        if not isinstance(data, (dict, Mapping)):
            raise PrerequisiteFrontierValidationError()
        allowed = {
            "edge_id",
            "edge_type",
            "source_concept_id",
            "source_key",
            "target_concept_id",
            "target_key",
        }
        if set(data.keys()) - allowed:
            raise PrerequisiteFrontierValidationError()

        data_copy = dict(data)
        if (
            "edge_id" in data_copy
            and data_copy["edge_id"] is not None
            and isinstance(data_copy["edge_id"], str)
        ):
            data_copy["edge_id"] = _validate_exact_uuid(data_copy["edge_id"])
        if (
            "source_concept_id" in data_copy
            and data_copy["source_concept_id"] is not None
            and isinstance(data_copy["source_concept_id"], str)
        ):
            data_copy["source_concept_id"] = _validate_exact_uuid(
                data_copy["source_concept_id"]
            )
        if (
            "target_concept_id" in data_copy
            and data_copy["target_concept_id"] is not None
            and isinstance(data_copy["target_concept_id"], str)
        ):
            data_copy["target_concept_id"] = _validate_exact_uuid(
                data_copy["target_concept_id"]
            )
        return cls(**data_copy)


@dataclass(frozen=True, slots=True, repr=False)
class FrontierExpansionItem:
    """Immutable candidate prerequisite or supporting concept for an active frontier node.

    Attributes:
        owner_id: Strict owner UUID.
        frontier_key: Concept key of the active frontier node this candidate supports/precedes.
        title: Title of the prerequisite concept (untrusted passive text).
        provenance: Non-empty tuple of supporting citation locators.
        edge_type: Directed edge type from prerequisite to frontier node.
        description: Optional concept description.
        is_known: Whether learner already knows this prerequisite (edge of knowledge).
        uncertainty: Optional uncertainty record.
        concept_id: Optional existing knowledge graph concept UUID.
    """

    owner_id: UUID
    frontier_key: str
    title: str
    provenance: tuple[FrontierProvenance, ...]
    edge_type: PrerequisiteEdgeType = PrerequisiteEdgeType.PREREQUISITE_OF
    description: str | None = None
    is_known: bool = False
    uncertainty: FrontierUncertainty | None = None
    concept_id: UUID | None = None

    def __post_init__(self) -> None:
        try:
            norm_owner = _validate_exact_uuid(self.owner_id)
            norm_frontier = normalize_concept_key(self.frontier_key)
            norm_title = _validate_bounded_str(
                self.title,
                min_len=MIN_TITLE_CHARS,
                max_len=MAX_TITLE_CHARS,
            )
            norm_key = normalize_concept_key(norm_title)
            if norm_key == norm_frontier:
                # Candidate concept cannot be a prerequisite of itself (self-loop)
                raise PrerequisiteFrontierValidationError()

            norm_type = _normalize_edge_type(self.edge_type)
            norm_desc = None
            if self.description is not None:
                norm_desc = _validate_bounded_str(
                    self.description,
                    min_len=1,
                    max_len=MAX_DESCRIPTION_CHARS,
                )

            if type(self.is_known) is not bool:
                raise PrerequisiteFrontierValidationError()

            norm_cid = (
                _validate_exact_uuid(self.concept_id)
                if self.concept_id is not None
                else None
            )

            norm_unc: FrontierUncertainty | None = None
            if self.uncertainty is not None:
                if type(self.uncertainty) is FrontierUncertainty:
                    norm_unc = self.uncertainty
                elif isinstance(self.uncertainty, (dict, Mapping)):
                    norm_unc = FrontierUncertainty.from_dict(self.uncertainty)
                else:
                    raise PrerequisiteFrontierValidationError()

            if not isinstance(self.provenance, (tuple, list)):
                raise PrerequisiteFrontierValidationError()
            if len(self.provenance) == 0:
                # Source-backed prerequisites require non-empty provenance
                raise PrerequisiteFrontierValidationError()
            if len(self.provenance) > MAX_PROVENANCE_PER_NODE:
                raise PrerequisiteFrontierValidationError()

            clean_prov: list[FrontierProvenance] = []
            seen_prov: set[tuple[str, str, str, str | None]] = set()
            for p in self.provenance:
                item: FrontierProvenance
                if type(p) is FrontierProvenance:
                    item = p
                elif TargetConceptProvenance is not None and type(p) is TargetConceptProvenance:
                    item = FrontierProvenance(
                        source_id=p.source_id,
                        source_kind=p.source_kind,
                        locator=p.locator,
                        exact_quote=p.exact_quote,
                    )
                elif isinstance(p, (dict, Mapping)):
                    item = FrontierProvenance.from_dict(p)
                else:
                    raise PrerequisiteFrontierValidationError()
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

            object.__setattr__(self, "owner_id", norm_owner)
            object.__setattr__(self, "frontier_key", norm_frontier)
            object.__setattr__(self, "title", norm_title)
            object.__setattr__(self, "edge_type", norm_type)
            object.__setattr__(self, "description", norm_desc)
            object.__setattr__(self, "is_known", self.is_known)
            object.__setattr__(self, "uncertainty", norm_unc)
            object.__setattr__(self, "concept_id", norm_cid)
            object.__setattr__(self, "provenance", tuple(clean_prov))
        except PrerequisiteFrontierError:
            raise
        except Exception:
            raise PrerequisiteFrontierValidationError() from None

    def __repr__(self) -> str:
        return "FrontierExpansionItem()"

    def __str__(self) -> str:
        return "FrontierExpansionItem()"

    def to_dict(self) -> dict[str, Any]:
        """Convert expansion item to deterministic dictionary representation."""
        return {
            "concept_id": str(self.concept_id) if self.concept_id is not None else None,
            "description": self.description,
            "edge_type": self.edge_type.value,
            "frontier_key": self.frontier_key,
            "is_known": self.is_known,
            "owner_id": str(self.owner_id),
            "provenance": [p.to_dict() for p in self.provenance],
            "title": self.title,
            "uncertainty": self.uncertainty.to_dict() if self.uncertainty else None,
        }

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> FrontierExpansionItem:
        """Construct expansion item from dictionary, rejecting unknown fields."""
        if not isinstance(data, (dict, Mapping)):
            raise PrerequisiteFrontierValidationError()
        allowed = {
            "concept_id",
            "description",
            "edge_type",
            "frontier_key",
            "is_known",
            "owner_id",
            "provenance",
            "title",
            "uncertainty",
        }
        if set(data.keys()) - allowed:
            raise PrerequisiteFrontierValidationError()

        data_copy = dict(data)
        if "owner_id" in data_copy and isinstance(data_copy["owner_id"], str):
            data_copy["owner_id"] = _validate_exact_uuid(data_copy["owner_id"])
        if (
            "concept_id" in data_copy
            and data_copy["concept_id"] is not None
            and isinstance(data_copy["concept_id"], str)
        ):
            data_copy["concept_id"] = _validate_exact_uuid(data_copy["concept_id"])
        if "provenance" in data_copy and isinstance(
            data_copy["provenance"], (tuple, list)
        ):
            data_copy["provenance"] = tuple(
                p if type(p) is FrontierProvenance else FrontierProvenance.from_dict(p)
                for p in data_copy["provenance"]
            )
        if (
            "uncertainty" in data_copy
            and data_copy["uncertainty"] is not None
            and isinstance(data_copy["uncertainty"], (dict, Mapping))
        ):
            data_copy["uncertainty"] = FrontierUncertainty.from_dict(
                data_copy["uncertainty"]
            )
        return cls(**data_copy)


@dataclass(frozen=True, slots=True, repr=False)
class FrontierExpansionInput:
    """Immutable batch of expansion candidates and optional edges for an expansion iteration.

    Attributes:
        owner_id: Strict owner UUID.
        items: Sequence of candidate prerequisite concepts.
        edges: Optional sequence of explicit directed edges.
        expanded_keys: Optional sequence of frontier concept keys that were expanded with no new prerequisites.
    """

    owner_id: UUID
    items: tuple[FrontierExpansionItem, ...] = ()
    edges: tuple[FrontierEdge, ...] = ()
    expanded_keys: tuple[str, ...] = ()

    def __post_init__(self) -> None:
        try:
            norm_owner = _validate_exact_uuid(self.owner_id)

            if not isinstance(self.items, (tuple, list)):
                raise PrerequisiteFrontierValidationError()
            if len(self.items) > MAX_MAX_EXPANSION_ITEMS:
                raise PrerequisiteFrontierValidationError()

            clean_items: list[FrontierExpansionItem] = []
            for it in self.items:
                item: FrontierExpansionItem
                if type(it) is FrontierExpansionItem:
                    item = it
                elif isinstance(it, (dict, Mapping)):
                    item = FrontierExpansionItem.from_dict(it)
                else:
                    raise PrerequisiteFrontierValidationError()
                if item.owner_id != norm_owner:
                    # Enforce strict owner isolation
                    raise PrerequisiteFrontierValidationError()
                clean_items.append(item)

            if not isinstance(self.edges, (tuple, list)):
                raise PrerequisiteFrontierValidationError()
            if len(self.edges) > MAX_MAX_EDGES:
                raise PrerequisiteFrontierValidationError()

            clean_edges: list[FrontierEdge] = []
            for e in self.edges:
                edge: FrontierEdge
                if type(e) is FrontierEdge:
                    edge = e
                elif isinstance(e, (dict, Mapping)):
                    edge = FrontierEdge.from_dict(e)
                else:
                    raise PrerequisiteFrontierValidationError()
                clean_edges.append(edge)

            if not isinstance(self.expanded_keys, (tuple, list)):
                raise PrerequisiteFrontierValidationError()
            clean_exp_keys: list[str] = []
            for ek in self.expanded_keys:
                if type(ek) is not str or isinstance(ek, bool):
                    raise PrerequisiteFrontierValidationError()
                clean_exp_keys.append(normalize_concept_key(ek))

            object.__setattr__(self, "owner_id", norm_owner)
            object.__setattr__(self, "items", tuple(clean_items))
            object.__setattr__(self, "edges", tuple(clean_edges))
            object.__setattr__(self, "expanded_keys", tuple(sorted(set(clean_exp_keys))))
        except PrerequisiteFrontierError:
            raise
        except Exception:
            raise PrerequisiteFrontierValidationError() from None

    def __repr__(self) -> str:
        return "FrontierExpansionInput()"

    def __str__(self) -> str:
        return "FrontierExpansionInput()"

    def to_dict(self) -> dict[str, Any]:
        """Convert input to deterministic dictionary representation."""
        return {
            "edges": [e.to_dict() for e in self.edges],
            "expanded_keys": list(self.expanded_keys),
            "items": [i.to_dict() for i in self.items],
            "owner_id": str(self.owner_id),
        }

    def to_json(self) -> str:
        """Serialize input to canonical deterministic JSON string."""
        return json.dumps(self.to_dict(), sort_keys=True, separators=(",", ":"))

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> FrontierExpansionInput:
        """Construct input from dictionary, rejecting unknown fields."""
        if not isinstance(data, (dict, Mapping)):
            raise PrerequisiteFrontierValidationError()
        allowed = {"edges", "expanded_keys", "items", "owner_id"}
        if set(data.keys()) - allowed:
            raise PrerequisiteFrontierValidationError()

        data_copy = dict(data)
        if "owner_id" in data_copy and isinstance(data_copy["owner_id"], str):
            data_copy["owner_id"] = _validate_exact_uuid(data_copy["owner_id"])
        if "items" in data_copy and isinstance(data_copy["items"], (tuple, list)):
            data_copy["items"] = tuple(
                i if type(i) is FrontierExpansionItem else FrontierExpansionItem.from_dict(i)
                for i in data_copy["items"]
            )
        if "edges" in data_copy and isinstance(data_copy["edges"], (tuple, list)):
            data_copy["edges"] = tuple(
                e if type(e) is FrontierEdge else FrontierEdge.from_dict(e)
                for e in data_copy["edges"]
            )
        if "expanded_keys" in data_copy and isinstance(data_copy["expanded_keys"], (tuple, list)):
            data_copy["expanded_keys"] = tuple(data_copy["expanded_keys"])
        return cls(**data_copy)

    @classmethod
    def from_json(cls, json_str: str) -> FrontierExpansionInput:
        """Deserialize input from JSON string."""
        if type(json_str) is not str or isinstance(json_str, bool):
            raise PrerequisiteFrontierValidationError()
        try:
            parsed = json.loads(json_str)
        except Exception:
            raise PrerequisiteFrontierValidationError() from None
        return cls.from_dict(parsed)


# Alias for compatibility with prompt phrasing
ExpansionInput = FrontierExpansionInput


@dataclass(frozen=True, slots=True, repr=False)
class FrontierState:
    """Immutable, slotted, resumable state of the prerequisite frontier expansion.

    Attributes:
        owner_id: Strict owner UUID.
        target_concept_key: Canonical key of the final target concept.
        nodes: Deterministically ordered tuple of concept nodes. Target node is ALWAYS index 0.
        edges: Deterministically ordered tuple of unique directed prerequisite/support edges.
        frontier_keys: Deterministically ordered tuple of active unexpanded concept keys.
        expanded_keys: Deterministically ordered tuple of concepts already expanded.
        iteration: Current iteration number (0-indexed).
        is_complete: Whether expansion has completed or reached terminal condition.
        stop_reason: Explicit stop reason if completed or stopped, else None.
        is_truncated: Explicit flag indicating whether state was truncated due to budget exhaustion.
        max_iterations: Configured iteration budget.
        max_nodes: Configured node budget.
        max_edges: Configured edge budget.
        max_expansion_items: Configured expansion item budget per iteration.
        schema_version: Schema version integer for compatibility validation (default 1).
    """

    owner_id: UUID
    target_concept_key: str
    nodes: tuple[FrontierNode, ...]
    edges: tuple[FrontierEdge, ...] = ()
    frontier_keys: tuple[str, ...] = ()
    expanded_keys: tuple[str, ...] = ()
    iteration: int = 0
    is_complete: bool = False
    stop_reason: StopReason | None = None
    is_truncated: bool = False
    max_iterations: int = DEFAULT_MAX_ITERATIONS
    max_nodes: int = DEFAULT_MAX_NODES
    max_edges: int = DEFAULT_MAX_EDGES
    max_expansion_items: int = DEFAULT_MAX_EXPANSION_ITEMS
    schema_version: int = SCHEMA_VERSION

    def __post_init__(self) -> None:
        try:
            if type(self.schema_version) is not int or self.schema_version != SCHEMA_VERSION:
                raise PrerequisiteFrontierValidationError()

            norm_owner = _validate_exact_uuid(self.owner_id)
            norm_target_key = normalize_concept_key(self.target_concept_key)

            norm_max_iter = _validate_int_bound(
                self.max_iterations, min_val=1, max_val=MAX_MAX_ITERATIONS
            )
            norm_max_nodes = _validate_int_bound(
                self.max_nodes, min_val=1, max_val=MAX_MAX_NODES
            )
            norm_max_edges = _validate_int_bound(
                self.max_edges, min_val=1, max_val=MAX_MAX_EDGES
            )
            norm_max_items = _validate_int_bound(
                self.max_expansion_items, min_val=1, max_val=MAX_MAX_EXPANSION_ITEMS
            )

            norm_iter = _validate_int_bound(
                self.iteration, min_val=0, max_val=MAX_MAX_ITERATIONS
            )

            if type(self.is_complete) is not bool:
                raise PrerequisiteFrontierValidationError()
            if type(self.is_truncated) is not bool:
                raise PrerequisiteFrontierValidationError()

            norm_stop: StopReason | None = None
            if self.stop_reason is not None:
                if type(self.stop_reason) is StopReason:
                    norm_stop = self.stop_reason
                elif (
                    type(self.stop_reason) is str
                    and not isinstance(self.stop_reason, bool)
                ):
                    try:
                        norm_stop = StopReason(self.stop_reason)
                    except ValueError:
                        raise PrerequisiteFrontierValidationError() from None
                else:
                    raise PrerequisiteFrontierValidationError()

            if not isinstance(self.nodes, (tuple, list)):
                raise PrerequisiteFrontierValidationError()
            if len(self.nodes) == 0:
                raise PrerequisiteFrontierValidationError()
            if len(self.nodes) > norm_max_nodes:
                raise PrerequisiteFrontierValidationError()

            # Ensure all nodes belong to owner and canonical keys are unique
            clean_nodes: list[FrontierNode] = []
            node_keys: set[str] = set()
            for n in self.nodes:
                node: FrontierNode
                if type(n) is FrontierNode:
                    node = n
                elif isinstance(n, (dict, Mapping)):
                    node = FrontierNode.from_dict(n)
                else:
                    raise PrerequisiteFrontierValidationError()
                if node.owner_id != norm_owner:
                    raise PrerequisiteFrontierValidationError()
                if node.canonical_key in node_keys:
                    raise PrerequisiteFrontierValidationError()
                node_keys.add(node.canonical_key)
                clean_nodes.append(node)

            # Ensure target concept is present and is ALWAYS the first node (index 0)
            if clean_nodes[0].canonical_key != norm_target_key or not clean_nodes[0].is_target:
                raise PrerequisiteFrontierValidationError()

            # Validate edges: endpoints must exist in nodes, no duplicate edges, no self-loops
            if not isinstance(self.edges, (tuple, list)):
                raise PrerequisiteFrontierValidationError()
            if len(self.edges) > norm_max_edges:
                raise PrerequisiteFrontierValidationError()

            clean_edges: list[FrontierEdge] = []
            seen_edges: set[tuple[str, str, str]] = set()
            for e in self.edges:
                edge: FrontierEdge
                if type(e) is FrontierEdge:
                    edge = e
                elif isinstance(e, (dict, Mapping)):
                    edge = FrontierEdge.from_dict(e)
                else:
                    raise PrerequisiteFrontierValidationError()
                if edge.source_key not in node_keys or edge.target_key not in node_keys:
                    raise PrerequisiteFrontierValidationError()
                ekey = (edge.source_key, edge.target_key, edge.edge_type.value)
                if ekey in seen_edges:
                    raise PrerequisiteFrontierValidationError()
                seen_edges.add(ekey)
                clean_edges.append(edge)

            # Validate frontier_keys and expanded_keys
            if not isinstance(self.frontier_keys, (tuple, list)):
                raise PrerequisiteFrontierValidationError()
            clean_frontier: list[str] = []
            for fk in self.frontier_keys:
                if type(fk) is not str or isinstance(fk, bool):
                    raise PrerequisiteFrontierValidationError()
                norm_fk = normalize_concept_key(fk)
                if norm_fk not in node_keys:
                    raise PrerequisiteFrontierValidationError()
                clean_frontier.append(norm_fk)

            if not isinstance(self.expanded_keys, (tuple, list)):
                raise PrerequisiteFrontierValidationError()
            clean_expanded: list[str] = []
            for ek in self.expanded_keys:
                if type(ek) is not str or isinstance(ek, bool):
                    raise PrerequisiteFrontierValidationError()
                norm_ek = normalize_concept_key(ek)
                if norm_ek not in node_keys:
                    raise PrerequisiteFrontierValidationError()
                clean_expanded.append(norm_ek)

            object.__setattr__(self, "owner_id", norm_owner)
            object.__setattr__(self, "target_concept_key", norm_target_key)
            object.__setattr__(self, "nodes", tuple(clean_nodes))
            object.__setattr__(self, "edges", tuple(clean_edges))
            object.__setattr__(self, "frontier_keys", tuple(sorted(set(clean_frontier))))
            object.__setattr__(self, "expanded_keys", tuple(sorted(set(clean_expanded))))
            object.__setattr__(self, "iteration", norm_iter)
            object.__setattr__(self, "is_complete", self.is_complete)
            object.__setattr__(self, "stop_reason", norm_stop)
            object.__setattr__(self, "is_truncated", self.is_truncated)
            object.__setattr__(self, "max_iterations", norm_max_iter)
            object.__setattr__(self, "max_nodes", norm_max_nodes)
            object.__setattr__(self, "max_edges", norm_max_edges)
            object.__setattr__(self, "max_expansion_items", norm_max_items)
            object.__setattr__(self, "schema_version", self.schema_version)
        except PrerequisiteFrontierError:
            raise
        except Exception:
            raise PrerequisiteFrontierValidationError() from None

    def __repr__(self) -> str:
        return "FrontierState()"

    def __str__(self) -> str:
        return "FrontierState()"

    def to_dict(self) -> dict[str, Any]:
        """Convert state to deterministic JSON dictionary."""
        return {
            "edges": [e.to_dict() for e in self.edges],
            "expanded_keys": list(self.expanded_keys),
            "frontier_keys": list(self.frontier_keys),
            "is_complete": self.is_complete,
            "is_truncated": self.is_truncated,
            "iteration": self.iteration,
            "max_edges": self.max_edges,
            "max_expansion_items": self.max_expansion_items,
            "max_iterations": self.max_iterations,
            "max_nodes": self.max_nodes,
            "nodes": [n.to_dict() for n in self.nodes],
            "owner_id": str(self.owner_id),
            "schema_version": self.schema_version,
            "stop_reason": self.stop_reason.value if self.stop_reason else None,
            "target_concept_key": self.target_concept_key,
        }

    def to_json(self) -> str:
        """Serialize state to canonical deterministic JSON string."""
        return json.dumps(self.to_dict(), sort_keys=True, separators=(",", ":"))

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> FrontierState:
        """Construct state from dictionary, strictly rejecting unknown fields."""
        if not isinstance(data, (dict, Mapping)):
            raise PrerequisiteFrontierValidationError()
        allowed = {
            "edges",
            "expanded_keys",
            "frontier_keys",
            "is_complete",
            "is_truncated",
            "iteration",
            "max_edges",
            "max_expansion_items",
            "max_iterations",
            "max_nodes",
            "nodes",
            "owner_id",
            "schema_version",
            "stop_reason",
            "target_concept_key",
        }
        if set(data.keys()) - allowed:
            raise PrerequisiteFrontierValidationError()

        data_copy = dict(data)
        if "owner_id" in data_copy and isinstance(data_copy["owner_id"], str):
            data_copy["owner_id"] = _validate_exact_uuid(data_copy["owner_id"])
        if "nodes" in data_copy and isinstance(data_copy["nodes"], (tuple, list)):
            data_copy["nodes"] = tuple(
                n if type(n) is FrontierNode else FrontierNode.from_dict(n)
                for n in data_copy["nodes"]
            )
        if "edges" in data_copy and isinstance(data_copy["edges"], (tuple, list)):
            data_copy["edges"] = tuple(
                e if type(e) is FrontierEdge else FrontierEdge.from_dict(e)
                for e in data_copy["edges"]
            )
        if "frontier_keys" in data_copy and isinstance(
            data_copy["frontier_keys"], (tuple, list)
        ):
            data_copy["frontier_keys"] = tuple(data_copy["frontier_keys"])
        if "expanded_keys" in data_copy and isinstance(
            data_copy["expanded_keys"], (tuple, list)
        ):
            data_copy["expanded_keys"] = tuple(data_copy["expanded_keys"])
        return cls(**data_copy)

    @classmethod
    def from_json(cls, json_str: str) -> FrontierState:
        """Deserialize state from JSON string."""
        if type(json_str) is not str or isinstance(json_str, bool):
            raise PrerequisiteFrontierValidationError()
        try:
            parsed = json.loads(json_str)
        except Exception:
            raise PrerequisiteFrontierValidationError() from None
        return cls.from_dict(parsed)


@dataclass(frozen=True, slots=True, repr=False)
class FrontierExpansionResult:
    """Immutable result of an expansion step by the frontier state machine.

    Attributes:
        owner_id: Strict owner UUID.
        state: Updated immutable FrontierState.
        step_nodes_added: Count of new concept nodes added in this step.
        step_edges_added: Count of new directed edges added in this step.
        stop_reason: Stop reason if expansion paused, truncated, or completed.
        is_complete: Whether expansion is completed.
        is_truncated: Whether expansion was truncated by budget limits.
        cycle_detected: Whether a directed cycle was detected.
        cycle_nodes: Tuple of concept keys forming the cycle, if detected.
    """

    owner_id: UUID
    state: FrontierState
    step_nodes_added: int = 0
    step_edges_added: int = 0
    stop_reason: StopReason | None = None
    is_complete: bool = False
    is_truncated: bool = False
    cycle_detected: bool = False
    cycle_nodes: tuple[str, ...] = ()

    def __post_init__(self) -> None:
        try:
            norm_owner = _validate_exact_uuid(self.owner_id)
            if type(self.state) is not FrontierState:
                raise PrerequisiteFrontierValidationError()
            if self.state.owner_id != norm_owner:
                raise PrerequisiteFrontierValidationError()

            norm_sn = _validate_int_bound(
                self.step_nodes_added, min_val=0, max_val=MAX_MAX_NODES
            )
            norm_se = _validate_int_bound(
                self.step_edges_added, min_val=0, max_val=MAX_MAX_EDGES
            )
            if type(self.is_complete) is not bool:
                raise PrerequisiteFrontierValidationError()
            if type(self.is_truncated) is not bool:
                raise PrerequisiteFrontierValidationError()
            if type(self.cycle_detected) is not bool:
                raise PrerequisiteFrontierValidationError()

            norm_stop: StopReason | None = None
            if self.stop_reason is not None:
                if type(self.stop_reason) is StopReason:
                    norm_stop = self.stop_reason
                elif (
                    type(self.stop_reason) is str
                    and not isinstance(self.stop_reason, bool)
                ):
                    try:
                        norm_stop = StopReason(self.stop_reason)
                    except ValueError:
                        raise PrerequisiteFrontierValidationError() from None
                else:
                    raise PrerequisiteFrontierValidationError()

            if not isinstance(self.cycle_nodes, (tuple, list)):
                raise PrerequisiteFrontierValidationError()

            object.__setattr__(self, "owner_id", norm_owner)
            object.__setattr__(self, "state", self.state)
            object.__setattr__(self, "step_nodes_added", norm_sn)
            object.__setattr__(self, "step_edges_added", norm_se)
            object.__setattr__(self, "stop_reason", norm_stop)
            object.__setattr__(self, "is_complete", self.is_complete)
            object.__setattr__(self, "is_truncated", self.is_truncated)
            object.__setattr__(self, "cycle_detected", self.cycle_detected)
            object.__setattr__(self, "cycle_nodes", tuple(self.cycle_nodes))
        except PrerequisiteFrontierError:
            raise
        except Exception:
            raise PrerequisiteFrontierValidationError() from None

    def __repr__(self) -> str:
        return "FrontierExpansionResult()"

    def __str__(self) -> str:
        return "FrontierExpansionResult()"

    def to_dict(self) -> dict[str, Any]:
        """Convert result to deterministic JSON dictionary."""
        return {
            "cycle_detected": self.cycle_detected,
            "cycle_nodes": list(self.cycle_nodes),
            "is_complete": self.is_complete,
            "is_truncated": self.is_truncated,
            "owner_id": str(self.owner_id),
            "state": self.state.to_dict(),
            "step_edges_added": self.step_edges_added,
            "step_nodes_added": self.step_nodes_added,
            "stop_reason": self.stop_reason.value if self.stop_reason else None,
        }

    def to_json(self) -> str:
        """Serialize result to canonical deterministic JSON string."""
        return json.dumps(self.to_dict(), sort_keys=True, separators=(",", ":"))

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> FrontierExpansionResult:
        """Construct result from dictionary, rejecting unknown fields."""
        if not isinstance(data, (dict, Mapping)):
            raise PrerequisiteFrontierValidationError()
        allowed = {
            "cycle_detected",
            "cycle_nodes",
            "is_complete",
            "is_truncated",
            "owner_id",
            "state",
            "step_edges_added",
            "step_nodes_added",
            "stop_reason",
        }
        if set(data.keys()) - allowed:
            raise PrerequisiteFrontierValidationError()

        data_copy = dict(data)
        if "owner_id" in data_copy and isinstance(data_copy["owner_id"], str):
            data_copy["owner_id"] = _validate_exact_uuid(data_copy["owner_id"])
        if "state" in data_copy and isinstance(data_copy["state"], (dict, Mapping)):
            data_copy["state"] = FrontierState.from_dict(data_copy["state"])
        if "cycle_nodes" in data_copy and isinstance(
            data_copy["cycle_nodes"], (tuple, list)
        ):
            data_copy["cycle_nodes"] = tuple(data_copy["cycle_nodes"])
        return cls(**data_copy)

    @classmethod
    def from_json(cls, json_str: str) -> FrontierExpansionResult:
        """Deserialize result from JSON string."""
        if type(json_str) is not str or isinstance(json_str, bool):
            raise PrerequisiteFrontierValidationError()
        try:
            parsed = json.loads(json_str)
        except Exception:
            raise PrerequisiteFrontierValidationError() from None
        return cls.from_dict(parsed)


# Alias for compatibility with prompt phrasing
ExpansionResult = FrontierExpansionResult


# =============================================================================
# Graph Operations & Cycle Detection
# =============================================================================


def detect_cycles(edges: Sequence[FrontierEdge]) -> tuple[str, ...]:
    """Detect directed cycles among the given edges.

    Returns the canonical keys of the cycle path (e.g. ("a", "b", "a"))
    if a directed cycle exists, or an empty tuple if the edge set is acyclic.
    """
    if not isinstance(edges, (tuple, list)):
        raise PrerequisiteFrontierValidationError()

    adj: dict[str, list[str]] = {}
    nodes: set[str] = set()
    for e in edges:
        if type(e) is not FrontierEdge:
            raise PrerequisiteFrontierValidationError()
        nodes.add(e.source_key)
        nodes.add(e.target_key)
        if e.source_key not in adj:
            adj[e.source_key] = []
        adj[e.source_key].append(e.target_key)

    for k in adj:
        adj[k].sort()

    sorted_nodes = sorted(nodes)
    visited: set[str] = set()
    rec_stack: list[str] = []
    rec_set: set[str] = set()

    def dfs(u: str) -> tuple[str, ...] | None:
        visited.add(u)
        rec_stack.append(u)
        rec_set.add(u)

        for v in adj.get(u, []):
            if v in rec_set:
                idx = rec_stack.index(v)
                return tuple(rec_stack[idx:] + [v])
            if v not in visited:
                res = dfs(v)
                if res is not None:
                    return res

        rec_stack.pop()
        rec_set.remove(u)
        return None

    for n in sorted_nodes:
        if n not in visited:
            cycle = dfs(n)
            if cycle is not None:
                return cycle

    return ()


# =============================================================================
# Initialization & State Machine Functions
# =============================================================================


def initialize_frontier(
    target: Any,
    *,
    owner_id: UUID | str | None = None,
    title: str | None = None,
    provenance: Sequence[Any] = (),
    description: str | None = None,
    concept_id: UUID | str | None = None,
    max_iterations: int = DEFAULT_MAX_ITERATIONS,
    max_nodes: int = DEFAULT_MAX_NODES,
    max_edges: int = DEFAULT_MAX_EDGES,
    max_expansion_items: int = DEFAULT_MAX_EXPANSION_ITEMS,
) -> FrontierState:
    """Initialize a pure, bounded prerequisite frontier state from a target concept.

    Supports initialization directly from a ResolvedTargetConcept instance or
    from explicit keyword arguments.

    The root target concept is placed at index 0 of nodes at depth 0, and its
    canonical key is initialized as the active frontier.
    """
    try:
        norm_owner: UUID
        norm_title: str
        norm_key: str
        norm_desc: str | None = description
        norm_cid: UUID | None = None
        norm_prov: list[FrontierProvenance] = []

        if (
            ResolvedTargetConcept is not None
            and isinstance(target, ResolvedTargetConcept)
        ):
            norm_owner = target.owner_id
            norm_title = target.title
            norm_key = target.canonical_key
            norm_desc = target.description
            norm_cid = target.concept_id
            for p in target.provenance:
                norm_prov.append(
                    FrontierProvenance(
                        source_id=p.source_id,
                        source_kind=p.source_kind,
                        locator=p.locator,
                        exact_quote=p.exact_quote,
                    )
                )
            if owner_id is not None and _validate_exact_uuid(owner_id) != norm_owner:
                raise PrerequisiteFrontierValidationError()
        else:
            if owner_id is None:
                raise PrerequisiteFrontierValidationError()
            norm_owner = _validate_exact_uuid(owner_id)
            if isinstance(target, str):
                norm_title = target
            elif title is not None:
                norm_title = title
            else:
                raise PrerequisiteFrontierValidationError()
            norm_key = normalize_concept_key(norm_title)
            if concept_id is not None:
                norm_cid = _validate_exact_uuid(concept_id)
            if provenance:
                for p in provenance:
                    if type(p) is FrontierProvenance:
                        norm_prov.append(p)
                    elif (
                        TargetConceptProvenance is not None
                        and type(p) is TargetConceptProvenance
                    ):
                        norm_prov.append(
                            FrontierProvenance(
                                source_id=p.source_id,
                                source_kind=p.source_kind,
                                locator=p.locator,
                                exact_quote=p.exact_quote,
                            )
                        )
                    elif isinstance(p, (dict, Mapping)):
                        norm_prov.append(FrontierProvenance.from_dict(p))
                    else:
                        raise PrerequisiteFrontierValidationError()

        target_node = FrontierNode(
            owner_id=norm_owner,
            canonical_key=norm_key,
            title=norm_title,
            description=norm_desc,
            provenance=tuple(norm_prov),
            depth=0,
            is_target=True,
            is_known=False,
            concept_id=norm_cid,
        )

        return FrontierState(
            owner_id=norm_owner,
            target_concept_key=norm_key,
            nodes=(target_node,),
            edges=(),
            frontier_keys=(norm_key,),
            expanded_keys=(),
            iteration=0,
            is_complete=False,
            stop_reason=None,
            is_truncated=False,
            max_iterations=max_iterations,
            max_nodes=max_nodes,
            max_edges=max_edges,
            max_expansion_items=max_expansion_items,
        )
    except PrerequisiteFrontierError:
        raise
    except Exception:
        raise PrerequisiteFrontierValidationError() from None


def step_frontier(
    state: FrontierState,
    expansion: Any,
) -> FrontierExpansionResult:
    """Transition the frontier state machine by one expansion iteration.

    Expands target-first using injected candidate expansion items. Enforces
    owner isolation, deterministic ordering, node and edge deduplication,
    provenance merging, cycle detection, and explicit non-silent budget truncation.

    Returns an immutable FrontierExpansionResult containing the updated state.
    """
    if type(state) is not FrontierState:
        raise PrerequisiteFrontierValidationError()

    # If state is already marked complete, return unchanged result
    if state.is_complete:
        return FrontierExpansionResult(
            owner_id=state.owner_id,
            state=state,
            step_nodes_added=0,
            step_edges_added=0,
            stop_reason=state.stop_reason,
            is_complete=True,
            is_truncated=state.is_truncated,
            cycle_detected=(state.stop_reason == StopReason.CYCLE_DETECTED),
        )

    # Coerce and validate expansion input
    input_obj: FrontierExpansionInput
    if type(expansion) is FrontierExpansionInput:
        input_obj = expansion
    elif type(expansion) is FrontierExpansionResult:
        # If an ExpansionResult is injected, adapt its state or candidate items
        input_obj = FrontierExpansionInput(
            owner_id=expansion.owner_id,
            edges=expansion.state.edges,
        )
    elif isinstance(expansion, (dict, Mapping)):
        input_obj = FrontierExpansionInput.from_dict(expansion)
    elif isinstance(expansion, (tuple, list)):
        input_obj = FrontierExpansionInput(
            owner_id=state.owner_id,
            items=tuple(expansion),
        )
    else:
        raise PrerequisiteFrontierValidationError()

    if input_obj.owner_id != state.owner_id:
        raise PrerequisiteFrontierValidationError()

    # Check iteration budget before processing
    if state.iteration >= state.max_iterations:
        truncated_state = FrontierState(
            owner_id=state.owner_id,
            target_concept_key=state.target_concept_key,
            nodes=state.nodes,
            edges=state.edges,
            frontier_keys=state.frontier_keys,
            expanded_keys=state.expanded_keys,
            iteration=state.iteration,
            is_complete=True,
            stop_reason=StopReason.MAX_ITERATIONS_REACHED,
            is_truncated=True,
            max_iterations=state.max_iterations,
            max_nodes=state.max_nodes,
            max_edges=state.max_edges,
            max_expansion_items=state.max_expansion_items,
        )
        return FrontierExpansionResult(
            owner_id=state.owner_id,
            state=truncated_state,
            step_nodes_added=0,
            step_edges_added=0,
            stop_reason=StopReason.MAX_ITERATIONS_REACHED,
            is_complete=True,
            is_truncated=True,
        )

    # Active frontier keys
    current_frontier_set = set(state.frontier_keys)
    if not current_frontier_set:
        # All frontier branches are exhausted
        completed_state = FrontierState(
            owner_id=state.owner_id,
            target_concept_key=state.target_concept_key,
            nodes=state.nodes,
            edges=state.edges,
            frontier_keys=(),
            expanded_keys=state.expanded_keys,
            iteration=state.iteration,
            is_complete=True,
            stop_reason=StopReason.FRONTIER_EXHAUSTED,
            is_truncated=False,
            max_iterations=state.max_iterations,
            max_nodes=state.max_nodes,
            max_edges=state.max_edges,
            max_expansion_items=state.max_expansion_items,
        )
        return FrontierExpansionResult(
            owner_id=state.owner_id,
            state=completed_state,
            step_nodes_added=0,
            step_edges_added=0,
            stop_reason=StopReason.FRONTIER_EXHAUSTED,
            is_complete=True,
            is_truncated=False,
        )

    # Track working collections
    # Target node is ALWAYS preserved at index 0
    existing_nodes_by_key: dict[str, FrontierNode] = {
        n.canonical_key: n for n in state.nodes
    }
    existing_edges_set: set[tuple[str, str, str]] = {
        (e.source_key, e.target_key, e.edge_type.value) for e in state.edges
    }
    current_edges_list: list[FrontierEdge] = list(state.edges)

    expanded_keys_set = set(state.expanded_keys)
    next_frontier_candidates: set[str] = set()
    newly_expanded_in_this_step: set[str] = set()

    step_nodes_added = 0
    step_edges_added = 0
    stop_reason: StopReason | None = None
    is_truncated = False

    # Bounded item processing
    items_to_process = input_obj.items
    if len(items_to_process) > state.max_expansion_items:
        items_to_process = items_to_process[: state.max_expansion_items]
        stop_reason = StopReason.ITEM_BUDGET_REACHED
        is_truncated = True

    # Check candidate edges for self-loops and validate frontier connections
    candidate_new_edges: list[FrontierEdge] = []
    for it in items_to_process:
        if it.frontier_key not in existing_nodes_by_key:
            # Expansion item must attach to a concept that exists in the current state
            raise PrerequisiteFrontierValidationError()
        parent_node = existing_nodes_by_key[it.frontier_key]

        new_edge = FrontierEdge(
            source_key=normalize_concept_key(it.title),
            target_key=it.frontier_key,
            edge_type=it.edge_type,
            source_concept_id=it.concept_id,
            target_concept_id=parent_node.concept_id,
        )
        candidate_new_edges.append(new_edge)

    for ed in input_obj.edges:
        candidate_new_edges.append(ed)

    # Cycle Detection across existing edges + proposed new edges
    all_combined_edges = current_edges_list + [
        e
        for e in candidate_new_edges
        if (e.source_key, e.target_key, e.edge_type.value) not in existing_edges_set
    ]
    detected_cycle = detect_cycles(all_combined_edges)
    if detected_cycle:
        stopped_state = FrontierState(
            owner_id=state.owner_id,
            target_concept_key=state.target_concept_key,
            nodes=state.nodes,
            edges=state.edges,
            frontier_keys=state.frontier_keys,
            expanded_keys=state.expanded_keys,
            iteration=state.iteration + 1,
            is_complete=True,
            stop_reason=StopReason.CYCLE_DETECTED,
            is_truncated=False,
            max_iterations=state.max_iterations,
            max_nodes=state.max_nodes,
            max_edges=state.max_edges,
            max_expansion_items=state.max_expansion_items,
        )
        return FrontierExpansionResult(
            owner_id=state.owner_id,
            state=stopped_state,
            step_nodes_added=0,
            step_edges_added=0,
            stop_reason=StopReason.CYCLE_DETECTED,
            is_complete=True,
            is_truncated=False,
            cycle_detected=True,
            cycle_nodes=detected_cycle,
        )

    # Process items and integrate nodes
    for it in items_to_process:
        parent_node = existing_nodes_by_key[it.frontier_key]
        newly_expanded_in_this_step.add(it.frontier_key)
        prereq_key = normalize_concept_key(it.title)
        child_depth = parent_node.depth + 1

        if prereq_key in existing_nodes_by_key:
            # Node already exists: deterministically deduplicate and merge
            existing_node = existing_nodes_by_key[prereq_key]

            # Merge provenance records
            merged_prov: list[FrontierProvenance] = list(existing_node.provenance)
            seen_pkeys = {
                (p.source_kind, p.source_id, p.locator, p.exact_quote)
                for p in merged_prov
            }
            for p in it.provenance:
                pk = (p.source_kind, p.source_id, p.locator, p.exact_quote)
                if pk not in seen_pkeys:
                    seen_pkeys.add(pk)
                    merged_prov.append(p)
            merged_prov.sort(
                key=lambda x: (
                    x.source_kind,
                    x.source_id,
                    x.locator,
                    x.exact_quote or "",
                )
            )

            # Preserve uncertainty
            merged_unc = existing_node.uncertainty
            if it.uncertainty is not None and it.uncertainty.is_uncertain:
                merged_unc = it.uncertainty

            # Keep minimum depth
            merged_depth = min(existing_node.depth, child_depth)
            merged_known = existing_node.is_known or it.is_known
            merged_cid = existing_node.concept_id or it.concept_id
            merged_desc = existing_node.description or it.description

            updated_node = FrontierNode(
                owner_id=state.owner_id,
                canonical_key=prereq_key,
                title=existing_node.title,
                description=merged_desc,
                provenance=tuple(merged_prov),
                depth=merged_depth,
                is_target=existing_node.is_target,
                is_known=merged_known,
                uncertainty=merged_unc,
                concept_id=merged_cid,
            )
            existing_nodes_by_key[prereq_key] = updated_node

            if not merged_known and prereq_key not in expanded_keys_set:
                next_frontier_candidates.add(prereq_key)
        else:
            # Check node budget
            if len(existing_nodes_by_key) >= state.max_nodes:
                stop_reason = StopReason.MAX_NODES_REACHED
                is_truncated = True
                break

            new_node = FrontierNode(
                owner_id=state.owner_id,
                canonical_key=prereq_key,
                title=it.title,
                description=it.description,
                provenance=it.provenance,
                depth=child_depth,
                is_target=False,
                is_known=it.is_known,
                uncertainty=it.uncertainty,
                concept_id=it.concept_id,
            )
            existing_nodes_by_key[prereq_key] = new_node
            step_nodes_added += 1

            if not it.is_known:
                next_frontier_candidates.add(prereq_key)

    # Process edges
    for cand_edge in candidate_new_edges:
        if cand_edge.source_key not in existing_nodes_by_key:
            continue
        if cand_edge.target_key not in existing_nodes_by_key:
            continue
        ekey = (
            cand_edge.source_key,
            cand_edge.target_key,
            cand_edge.edge_type.value,
        )
        if ekey not in existing_edges_set:
            if len(current_edges_list) >= state.max_edges:
                stop_reason = StopReason.MAX_EDGES_REACHED
                is_truncated = True
                break
            existing_edges_set.add(ekey)
            current_edges_list.append(cand_edge)
            step_edges_added += 1

    # Update expanded keys and frontier keys
    if input_obj.expanded_keys:
        for ek in input_obj.expanded_keys:
            if ek not in existing_nodes_by_key:
                raise PrerequisiteFrontierValidationError()
            newly_expanded_in_this_step.add(ek)
    elif not items_to_process:
        # When no items or explicit keys were provided in this step, all currently active frontier
        # nodes are marked as expanded (i.e. having no further prerequisites)
        newly_expanded_in_this_step.update(current_frontier_set)

    expanded_keys_set.update(newly_expanded_in_this_step)
    # Remaining unexpanded nodes from previous frontier that weren't expanded yet
    unexpanded_previous = current_frontier_set - newly_expanded_in_this_step
    next_frontier_set = (unexpanded_previous | next_frontier_candidates) - expanded_keys_set

    # Filter out known concepts from active frontier
    final_frontier_set = {
        k for k in next_frontier_set if not existing_nodes_by_key[k].is_known
    }

    # Deterministic Node Ordering: Target node MUST remain first (index 0)
    target_node = existing_nodes_by_key[state.target_concept_key]
    other_nodes = [
        n for k, n in existing_nodes_by_key.items() if k != state.target_concept_key
    ]
    other_nodes.sort(key=lambda n: (n.depth, n.canonical_key))
    ordered_nodes = (target_node, *other_nodes)

    # Deterministic Edge Ordering
    current_edges_list.sort(
        key=lambda e: (e.source_key, e.target_key, e.edge_type.value)
    )
    ordered_edges = tuple(current_edges_list)

    next_iteration = state.iteration + 1
    is_complete = False

    # Check terminal conditions if not already stopped by a budget
    if stop_reason is None:
        if not final_frontier_set:
            is_complete = True
            # In-degree: nodes with incoming prerequisite edges (edges: prereq -> dependent)
            nodes_with_prereqs = {e.target_key for e in ordered_edges}
            leaf_keys = {
                k
                for k in existing_nodes_by_key
                if k != state.target_concept_key and k not in nodes_with_prereqs
            }
            if leaf_keys and all(existing_nodes_by_key[k].is_known for k in leaf_keys):
                stop_reason = StopReason.KNOWLEDGE_EDGE_REACHED
            else:
                stop_reason = StopReason.FRONTIER_EXHAUSTED
            is_truncated = False
        elif next_iteration >= state.max_iterations:
            is_complete = True
            stop_reason = StopReason.MAX_ITERATIONS_REACHED
            is_truncated = True
        elif len(ordered_nodes) >= state.max_nodes:
            is_complete = True
            stop_reason = StopReason.MAX_NODES_REACHED
            is_truncated = True
        elif len(ordered_edges) >= state.max_edges:
            is_complete = True
            stop_reason = StopReason.MAX_EDGES_REACHED
            is_truncated = True
    else:
        is_complete = True

    new_state = FrontierState(
        owner_id=state.owner_id,
        target_concept_key=state.target_concept_key,
        nodes=ordered_nodes,
        edges=ordered_edges,
        frontier_keys=tuple(sorted(final_frontier_set)),
        expanded_keys=tuple(sorted(expanded_keys_set)),
        iteration=next_iteration,
        is_complete=is_complete,
        stop_reason=stop_reason,
        is_truncated=is_truncated,
        max_iterations=state.max_iterations,
        max_nodes=state.max_nodes,
        max_edges=state.max_edges,
        max_expansion_items=state.max_expansion_items,
    )

    return FrontierExpansionResult(
        owner_id=state.owner_id,
        state=new_state,
        step_nodes_added=step_nodes_added,
        step_edges_added=step_edges_added,
        stop_reason=stop_reason,
        is_complete=is_complete,
        is_truncated=is_truncated,
        cycle_detected=False,
    )


expand_frontier_step = step_frontier


# =============================================================================
# State Machine Wrapper Class
# =============================================================================


class PrerequisiteFrontierStateMachine:
    """Stateful wrapper managing a pure immutable FrontierState over multiple iterations."""

    def __init__(self, state: FrontierState) -> None:
        if type(state) is not FrontierState:
            raise PrerequisiteFrontierValidationError()
        self._state = state

    @property
    def state(self) -> FrontierState:
        """Current immutable frontier state."""
        return self._state

    @property
    def is_complete(self) -> bool:
        """Whether expansion is complete or halted."""
        return self._state.is_complete

    @property
    def stop_reason(self) -> StopReason | None:
        """Stop reason if completed or halted."""
        return self._state.stop_reason

    @property
    def is_truncated(self) -> bool:
        """Whether state was truncated by budget bounds."""
        return self._state.is_truncated

    def step(self, expansion: Any) -> FrontierExpansionResult:
        """Advance expansion by one iteration."""
        res = step_frontier(self._state, expansion)
        self._state = res.state
        return res

    def expand(self, expansion: Any) -> FrontierExpansionResult:
        """Alias for step."""
        return self.step(expansion)

    def __repr__(self) -> str:
        return "PrerequisiteFrontierStateMachine()"

    def __str__(self) -> str:
        return "PrerequisiteFrontierStateMachine()"


# =============================================================================
# Resume State Compatibility & Serialization
# =============================================================================


def validate_resume_compatibility(
    saved_state: FrontierState,
    *,
    expected_owner_id: UUID | str | None = None,
    expected_target_key: str | None = None,
    max_iterations: int | None = None,
    max_nodes: int | None = None,
    max_edges: int | None = None,
) -> bool:
    """Validate that a saved frontier state is compatible for resumption.

    Checks schema version, owner isolation, target concept alignment, and budget
    compatibility. Raises PrerequisiteFrontierValidationError if incompatible.
    """
    if type(saved_state) is not FrontierState:
        raise PrerequisiteFrontierValidationError()

    if saved_state.schema_version != SCHEMA_VERSION:
        raise PrerequisiteFrontierValidationError()

    if expected_owner_id is not None:
        norm_expected_owner = _validate_exact_uuid(expected_owner_id)
        if saved_state.owner_id != norm_expected_owner:
            raise PrerequisiteFrontierValidationError()

    if expected_target_key is not None:
        norm_expected_target = normalize_concept_key(expected_target_key)
        if saved_state.target_concept_key != norm_expected_target:
            raise PrerequisiteFrontierValidationError()

    if max_iterations is not None:
        norm_max_iter = _validate_int_bound(
            max_iterations, min_val=1, max_val=MAX_MAX_ITERATIONS
        )
        if saved_state.iteration > norm_max_iter:
            raise PrerequisiteFrontierValidationError()

    if max_nodes is not None:
        norm_max_nodes = _validate_int_bound(
            max_nodes, min_val=1, max_val=MAX_MAX_NODES
        )
        if len(saved_state.nodes) > norm_max_nodes:
            raise PrerequisiteFrontierValidationError()

    if max_edges is not None:
        norm_max_edges = _validate_int_bound(
            max_edges, min_val=1, max_val=MAX_MAX_EDGES
        )
        if len(saved_state.edges) > norm_max_edges:
            raise PrerequisiteFrontierValidationError()

    # Structural check: target must be node[0]
    if (
        not saved_state.nodes
        or saved_state.nodes[0].canonical_key != saved_state.target_concept_key
        or not saved_state.nodes[0].is_target
    ):
        raise PrerequisiteFrontierValidationError()

    return True


def serialize_frontier_state(state: FrontierState) -> str:
    """Serialize a FrontierState to canonical deterministic JSON string."""
    if type(state) is not FrontierState:
        raise PrerequisiteFrontierValidationError()
    return state.to_json()


def deserialize_frontier_state(json_str: str) -> FrontierState:
    """Deserialize a canonical JSON string to FrontierState, rejecting unknown fields."""
    return FrontierState.from_json(json_str)
