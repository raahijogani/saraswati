"""Provider-neutral, bounded agent tool contracts and typed protocols.

This module defines pure, immutable request/result/error data transfer objects (DTOs)
and typed callable protocols for educational subagents in the Saraswati learning application.
Subagents (planner, prober, teacher, assessor) interact with system capabilities strictly
through these bounded tool contracts.

Architectural and safety boundaries:
1. Pure contract boundary:
   Defines schemas, DTOs, protocols, and validation boundaries only. Does not perform
   database queries, HTTP routing, network calls, file I/O, or background task scheduling.
2. Server-bound owner identity:
   Owner identity (owner_id: UUID) must be explicit and strictly bound from server context.
   Caller-selected owner overrides (e.g. attempting to pass owner_id, owner, user_id, or
   principal_id in tool arguments) are strictly rejected with AgentToolSecurityError.
3. Closed tool allowlist:
   Only tools enumerated in AgentToolName are supported. Unregistered, dynamic, or unallowed
   tool names are strictly rejected with AgentToolNotFoundError.
4. Strict limits, cursors, and UUID validation:
   Exact builtin types are enforced. Python bool is strictly rejected where int, str, or
   UUID is expected. Integer and string subclasses are rejected. Keyset cursors follow the
   v1 keyset encoding contract. Canonical lowercase 36-character hyphenated UUIDs are
   enforced with boundary checks.
5. Payload separation:
   Learner qualitative evidence payloads are strictly separated from graph summary and
   graph detail payloads. Graph projections never expose learner state, and learner
   projections never expose raw learner-history dictionaries, raw SQL, shell commands,
   provider prompts, or bearer tokens.
6. Plan reuse without global scope:
   Concepts can be associated with multiple lesson plans (plan_ids), but all entities remain
   strictly scoped to the server-bound owner. Global, unscoped, or cross-tenant concept
   access is impossible.
7. Hostile error sanitization:
   Exceptions raised by injected tool callables are caught and sanitized to constant,
   structured error messages. Raw provider error blobs, tracebacks, and hostile error canaries
   are never leaked.
8. Unknown metrics preservation:
   Missing token counts, context sizes, and counts remain None (never coerced to fabricated 0).
   Explicit zero is preserved only when supplied.
9. Immutability & slotted DTOs:
   All DTOs are frozen with slots (slots=True), preventing attribute mutation, attribute
   pollution, and memory leaks. String representations (str, repr) never leak payload canaries.
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable, Mapping, Sequence
from dataclasses import dataclass, field
from enum import StrEnum
import inspect
import re
from typing import Any, Final, Literal, Protocol, runtime_checkable
from uuid import UUID

from saraswati_api.graph_cursors import GraphCursorError, decode_graph_cursor
from saraswati_api.source_retrieval import ALLOWED_SOURCE_KINDS, SourceKind
from saraswati_db.models import EdgeType, LEARNER_DIMENSIONS

__all__ = [
    "AGENT_TOOL_EXECUTION_ERROR_MESSAGE",
    "AGENT_TOOL_NOT_FOUND_ERROR_MESSAGE",
    "AGENT_TOOL_SECURITY_ERROR_MESSAGE",
    "AGENT_TOOL_VALIDATION_ERROR_MESSAGE",
    "ALLOWED_AGENT_TOOL_NAMES",
    "ALLOWED_GRAPH_DIRECTIONS",
    "ALLOWED_LEARNER_DIMENSIONS",
    "ALLOWED_LEARNER_EVIDENCE_KINDS",
    "ALLOWED_LEARNER_STATES",
    "AgentToolDispatcher",
    "AgentToolErrorCode",
    "AgentToolError",
    "AgentToolErrorResult",
    "AgentToolExecutionError",
    "AgentToolName",
    "AgentToolNotFoundError",
    "AgentToolSecurityError",
    "AgentToolValidationError",
    "GraphConceptDetailRequest",
    "GraphConceptDetailResult",
    "GraphConceptPageResult",
    "GraphConceptSummaryRequest",
    "GraphConceptSummaryResult",
    "GraphDetailTool",
    "GraphDirection",
    "GraphEdgeSummaryResult",
    "GraphNeighborhoodRequest",
    "GraphNeighborhoodResult",
    "GraphNeighborhoodTool",
    "GraphPlanSubgraphRequest",
    "GraphPlanSubgraphResult",
    "GraphPlanSubgraphTool",
    "GraphSummaryTool",
    "LearnerDimensionEvidence",
    "LearnerDimensionState",
    "LearnerEvidenceItem",
    "LearnerEvidenceKind",
    "LearnerEvidenceTool",
    "LearnerQualitativeEvidenceRequest",
    "LearnerQualitativeEvidenceResult",
    "ServerToolContext",
    "SourceCitationResult",
    "SourceRetrievalTool",
    "SourceRetrievalToolRequest",
    "SourceRetrievalToolResult",
    "create_agent_tool_request",
    "invoke_agent_tool",
    "invoke_agent_tool_async",
]

# =============================================================================
# Constants and Error Messages
# =============================================================================

AGENT_TOOL_VALIDATION_ERROR_MESSAGE: Final[str] = "Invalid agent tool request"
AGENT_TOOL_EXECUTION_ERROR_MESSAGE: Final[str] = "Agent tool execution failed"
AGENT_TOOL_SECURITY_ERROR_MESSAGE: Final[str] = "Caller-selected owner override is forbidden"
AGENT_TOOL_NOT_FOUND_ERROR_MESSAGE: Final[str] = "Unknown or unallowed agent tool"

_FORBIDDEN_CALLER_KEYS: Final[frozenset[str]] = frozenset(
    {"owner_id", "owner", "user_id", "principal_id", "raw_sql", "sql", "shell", "prompt", "history"}
)

_MAX_TITLE_LEN: Final[int] = 512
_MAX_DESC_LEN: Final[int] = 65536
_MAX_QUERY_LEN: Final[int] = 4096
_MAX_REASONING_LEN: Final[int] = 4096
_MAX_QUOTE_LEN: Final[int] = 4096
_MAX_SOURCE_REF_LEN: Final[int] = 512
_MAX_CITATION_ID_LEN: Final[int] = 512
_MAX_SOURCE_ID_LEN: Final[int] = 512
_MAX_LOCATOR_LEN: Final[int] = 1024
_MAX_PROVENANCE_LEN: Final[int] = 1024
_MAX_CITATION_TEXT_LEN: Final[int] = 65536
_MAX_ROLE_LEN: Final[int] = 64

_MIN_LIMIT: Final[int] = 1
_MAX_LIMIT: Final[int] = 100
_MIN_DEPTH: Final[int] = 1
_MAX_DEPTH: Final[int] = 20
_MIN_NODES: Final[int] = 1
_MAX_NODES: Final[int] = 100
_MIN_EDGES: Final[int] = 1
_MAX_EDGES: Final[int] = 2000
_MIN_RESULTS: Final[int] = 1
_MAX_RESULTS: Final[int] = 100
_MIN_CONTEXT_CHARS: Final[int] = 1
_MAX_CONTEXT_CHARS: Final[int] = 65536
_MIN_EVIDENCE_PER_DIMENSION: Final[int] = 1
_MAX_EVIDENCE_PER_DIMENSION: Final[int] = 50

_CANONICAL_UUID_RE: Final[re.Pattern[str]] = re.compile(
    r"\A[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}\Z"
)


# =============================================================================
# Exception Hierarchy
# =============================================================================


class AgentToolError(Exception):
    """Base error for agent tool contract violations.

    All subclasses enforce constant sanitized error messages to prevent leaking
    untrusted caller text, sensitive canaries, SQL diagnostics, or provider details.
    """

    _MESSAGE: str = AGENT_TOOL_VALIDATION_ERROR_MESSAGE

    def __init__(self, *args: object, **kwargs: object) -> None:
        super().__init__(self._MESSAGE)
        self.__cause__ = None
        self.__context__ = None
        self.__suppress_context__ = True

    def __str__(self) -> str:
        return self._MESSAGE

    def __repr__(self) -> str:
        return f"{self.__class__.__name__}({self._MESSAGE!r})"


class AgentToolValidationError(AgentToolError, ValueError):
    """Raised when an agent tool request fails type, bounds, or schema validation."""

    _MESSAGE = AGENT_TOOL_VALIDATION_ERROR_MESSAGE

    def __init__(self, *args: object, **kwargs: object) -> None:
        super().__init__(*args, **kwargs)


class AgentToolSecurityError(AgentToolValidationError):
    """Raised when a caller attempts to supply or override server-bound owner identity."""

    _MESSAGE = AGENT_TOOL_SECURITY_ERROR_MESSAGE

    def __init__(self, *args: object, **kwargs: object) -> None:
        super().__init__(*args, **kwargs)


class AgentToolNotFoundError(AgentToolValidationError):
    """Raised when an unallowed or unregistered tool name is requested."""

    _MESSAGE = AGENT_TOOL_NOT_FOUND_ERROR_MESSAGE

    def __init__(self, *args: object, **kwargs: object) -> None:
        super().__init__(*args, **kwargs)


class AgentToolExecutionError(AgentToolError, RuntimeError):
    """Raised when an injected tool callable fails or produces invalid results."""

    _MESSAGE = AGENT_TOOL_EXECUTION_ERROR_MESSAGE

    def __init__(self, *args: object, **kwargs: object) -> None:
        super().__init__(*args, **kwargs)


# =============================================================================
# Closed Enums and Allowlist
# =============================================================================


class AgentToolName(StrEnum):
    """Closed allowlist of approved agent tool names."""

    GRAPH_CONCEPT_SUMMARY = "graph_concept_summary"
    GRAPH_CONCEPT_DETAIL = "graph_concept_detail"
    GRAPH_NEIGHBORHOOD = "graph_neighborhood"
    GRAPH_PLAN_SUBGRAPH = "graph_plan_subgraph"
    LEARNER_QUALITATIVE_EVIDENCE = "learner_qualitative_evidence"
    SOURCE_RETRIEVAL = "source_retrieval"


ALLOWED_AGENT_TOOL_NAMES: Final[frozenset[AgentToolName]] = frozenset(AgentToolName)


class AgentToolErrorCode(StrEnum):
    """Structured fixed error codes for agent tool outcomes."""

    INVALID_REQUEST = "invalid_request"
    TOOL_NOT_FOUND = "tool_not_found"
    VALIDATION_FAILED = "validation_failed"
    OWNER_OVERRIDE_FORBIDDEN = "owner_override_forbidden"
    EXECUTION_FAILED = "execution_failed"
    NOT_FOUND = "not_found"
    UNAVAILABLE = "unavailable"


class GraphDirection(StrEnum):
    """Supported graph traversal directions."""

    PREDECESSORS = "predecessors"
    SUCCESSORS = "successors"
    BOTH = "both"


ALLOWED_GRAPH_DIRECTIONS: Final[frozenset[GraphDirection]] = frozenset(GraphDirection)


class LearnerDimensionState(StrEnum):
    """Qualitative states for learner dimensions."""

    UNKNOWN = "unknown"
    NOT_APPLICABLE = "not_applicable"
    ASSESSED = "assessed"


ALLOWED_LEARNER_STATES: Final[frozenset[str]] = frozenset(
    {s.value for s in LearnerDimensionState}
)


class LearnerEvidenceKind(StrEnum):
    """Approved kinds of qualitative learner evidence."""

    LEARNER_RESPONSE = "learner_response"
    ASSESSMENT = "assessment"
    DOCUMENT = "document"
    SEARCH = "search"
    OBSERVATION = "observation"


ALLOWED_LEARNER_EVIDENCE_KINDS: Final[frozenset[str]] = frozenset(
    {k.value for k in LearnerEvidenceKind}
)

ALLOWED_LEARNER_DIMENSIONS: Final[frozenset[str]] = frozenset(LEARNER_DIMENSIONS)

_EDGE_TYPE_MAP: Final[dict[str, EdgeType]] = {e.value: e for e in EdgeType}


# =============================================================================
# Validation Helper Functions
# =============================================================================


def _validate_exact_uuid(val: Any, *, allow_str: bool = True) -> UUID:
    """Validate exact UUID or canonical 36-char lowercase hyphenated UUID string.

    Strictly rejects bool, integer, subclasses of UUID, and non-canonical forms.
    """
    if type(val) is UUID and not isinstance(val, bool):
        if not (0 <= val.int < (1 << 128)):
            raise AgentToolValidationError()
        return val

    if allow_str and type(val) is str and not isinstance(val, bool):
        if len(val) != 36 or not _CANONICAL_UUID_RE.fullmatch(val):
            raise AgentToolValidationError()
        try:
            parsed = UUID(val)
            if str(parsed) != val:
                raise AgentToolValidationError()
            return parsed
        except Exception:
            raise AgentToolValidationError() from None

    raise AgentToolValidationError()


def _validate_exact_int(val: Any, *, min_val: int, max_val: int) -> int:
    """Validate exact builtin int within inclusive bounds, strictly rejecting bool and subclasses."""
    if type(val) is not int or isinstance(val, bool):
        raise AgentToolValidationError()
    if not (min_val <= val <= max_val):
        raise AgentToolValidationError()
    return val


def _validate_exact_str(
    val: Any,
    *,
    min_len: int,
    max_len: int,
    no_nulls: bool = True,
    no_whitespace_only: bool = False,
) -> str:
    """Validate exact builtin str within length bounds, strictly rejecting subclasses."""
    if type(val) is not str or isinstance(val, bool):
        raise AgentToolValidationError()
    if no_nulls and "\x00" in val:
        raise AgentToolValidationError()
    if not (min_len <= len(val) <= max_len):
        raise AgentToolValidationError()
    if no_whitespace_only and not val.strip():
        raise AgentToolValidationError()
    return val


def _validate_optional_int(val: Any, *, min_val: int, max_val: int) -> int | None:
    """Validate optional integer metric, preserving None if unknown and 0 if explicit."""
    if val is None:
        return None
    return _validate_exact_int(val, min_val=min_val, max_val=max_val)


# =============================================================================
# Context DTO
# =============================================================================


@dataclass(frozen=True, slots=True, repr=False)
class ServerToolContext:
    """Explicit, server-bound context for agent tool execution.

    Holds the authenticated owner identity and agent role. Callers/agents can never
    supply or override owner_id.
    """

    owner_id: UUID
    role: str = "agent"

    def __post_init__(self) -> None:
        norm_owner = _validate_exact_uuid(self.owner_id, allow_str=True)
        norm_role = _validate_exact_str(
            self.role, min_len=1, max_len=_MAX_ROLE_LEN, no_whitespace_only=True
        )
        object.__setattr__(self, "owner_id", norm_owner)
        object.__setattr__(self, "role", norm_role)

    def __repr__(self) -> str:
        return "ServerToolContext()"

    def __str__(self) -> str:
        return "ServerToolContext()"


# =============================================================================
# Structured Error Result DTO
# =============================================================================


@dataclass(frozen=True, slots=True, repr=False)
class AgentToolErrorResult:
    """Structured error outcome for failed agent tool operations."""

    tool_name: str
    error_code: str
    message: str
    details: tuple[str, ...] = ()

    def __post_init__(self) -> None:
        norm_tool = _validate_exact_str(
            self.tool_name, min_len=1, max_len=64, no_whitespace_only=True
        )
        norm_code = _validate_exact_str(
            self.error_code, min_len=1, max_len=64, no_whitespace_only=True
        )
        norm_msg = _validate_exact_str(
            self.message, min_len=1, max_len=512, no_whitespace_only=True
        )
        if not isinstance(self.details, (tuple, list)):
            raise AgentToolValidationError()
        clean_details = tuple(
            _validate_exact_str(d, min_len=1, max_len=512) for d in self.details
        )
        object.__setattr__(self, "tool_name", norm_tool)
        object.__setattr__(self, "error_code", norm_code)
        object.__setattr__(self, "message", norm_msg)
        object.__setattr__(self, "details", clean_details)

    def __repr__(self) -> str:
        return "AgentToolErrorResult()"

    def __str__(self) -> str:
        return "AgentToolErrorResult()"


# =============================================================================
# Graph Summary / Detail / Neighborhood DTOs
# =============================================================================


@dataclass(frozen=True, slots=True, repr=False)
class GraphConceptSummaryRequest:
    """Request specification for concept summary or keyset pagination.

    Supports querying by single concept_id or listing concepts with an opaque cursor.
    Supports plan-scoped filtering via plan_id without global scope.
    """

    owner_id: UUID
    concept_id: UUID | None = None
    cursor: str | None = None
    limit: int = 10
    plan_id: UUID | None = None

    def __post_init__(self) -> None:
        norm_owner = _validate_exact_uuid(self.owner_id)
        norm_concept = (
            _validate_exact_uuid(self.concept_id) if self.concept_id is not None else None
        )
        norm_plan = (
            _validate_exact_uuid(self.plan_id) if self.plan_id is not None else None
        )
        norm_limit = _validate_exact_int(
            self.limit, min_val=_MIN_LIMIT, max_val=_MAX_LIMIT
        )
        norm_cursor: str | None = None
        if self.cursor is not None:
            if type(self.cursor) is not str or isinstance(self.cursor, bool):
                raise AgentToolValidationError()
            try:
                decode_graph_cursor(self.cursor)
            except Exception:
                raise AgentToolValidationError() from None
            norm_cursor = self.cursor

        object.__setattr__(self, "owner_id", norm_owner)
        object.__setattr__(self, "concept_id", norm_concept)
        object.__setattr__(self, "cursor", norm_cursor)
        object.__setattr__(self, "limit", norm_limit)
        object.__setattr__(self, "plan_id", norm_plan)

    def __repr__(self) -> str:
        return "GraphConceptSummaryRequest()"

    def __str__(self) -> str:
        return "GraphConceptSummaryRequest()"


@dataclass(frozen=True, slots=True, repr=False)
class GraphConceptSummaryResult:
    """Lightweight projection of a knowledge graph concept.

    Supports concept reuse across multiple plans (plan_ids) without global scope.
    Does NOT contain learner state or evidence payloads.
    """

    concept_id: UUID
    title: str
    plan_ids: tuple[UUID, ...] = ()

    def __post_init__(self) -> None:
        norm_concept = _validate_exact_uuid(self.concept_id)
        norm_title = _validate_exact_str(
            self.title, min_len=1, max_len=_MAX_TITLE_LEN, no_whitespace_only=True
        )
        if not isinstance(self.plan_ids, (tuple, list)):
            raise AgentToolValidationError()
        clean_plans = tuple(_validate_exact_uuid(p) for p in self.plan_ids)
        object.__setattr__(self, "concept_id", norm_concept)
        object.__setattr__(self, "title", norm_title)
        object.__setattr__(self, "plan_ids", clean_plans)

    def __repr__(self) -> str:
        return "GraphConceptSummaryResult()"

    def __str__(self) -> str:
        return "GraphConceptSummaryResult()"


@dataclass(frozen=True, slots=True, repr=False)
class GraphConceptPageResult:
    """Paginated collection of lightweight concept summaries."""

    items: tuple[GraphConceptSummaryResult, ...]
    next_cursor: str | None = None
    total_count: int | None = None
    plan_id: UUID | None = None

    def __post_init__(self) -> None:
        if not isinstance(self.items, (tuple, list)):
            raise AgentToolValidationError()
        clean_items = []
        for item in self.items:
            if type(item) is not GraphConceptSummaryResult:
                raise AgentToolValidationError()
            clean_items.append(item)

        norm_cursor: str | None = None
        if self.next_cursor is not None:
            if type(self.next_cursor) is not str or isinstance(self.next_cursor, bool):
                raise AgentToolValidationError()
            try:
                decode_graph_cursor(self.next_cursor)
            except Exception:
                raise AgentToolValidationError() from None
            norm_cursor = self.next_cursor

        norm_total = _validate_optional_int(
            self.total_count, min_val=0, max_val=10_000_000
        )
        norm_plan = (
            _validate_exact_uuid(self.plan_id) if self.plan_id is not None else None
        )

        object.__setattr__(self, "items", tuple(clean_items))
        object.__setattr__(self, "next_cursor", norm_cursor)
        object.__setattr__(self, "total_count", norm_total)
        object.__setattr__(self, "plan_id", norm_plan)

    def __repr__(self) -> str:
        return "GraphConceptPageResult()"

    def __str__(self) -> str:
        return "GraphConceptPageResult()"


@dataclass(frozen=True, slots=True, repr=False)
class GraphConceptDetailRequest:
    """Request specification for detailed concept projection."""

    owner_id: UUID
    concept_id: UUID
    plan_id: UUID | None = None

    def __post_init__(self) -> None:
        norm_owner = _validate_exact_uuid(self.owner_id)
        norm_concept = _validate_exact_uuid(self.concept_id)
        norm_plan = (
            _validate_exact_uuid(self.plan_id) if self.plan_id is not None else None
        )
        object.__setattr__(self, "owner_id", norm_owner)
        object.__setattr__(self, "concept_id", norm_concept)
        object.__setattr__(self, "plan_id", norm_plan)

    def __repr__(self) -> str:
        return "GraphConceptDetailRequest()"

    def __str__(self) -> str:
        return "GraphConceptDetailRequest()"


@dataclass(frozen=True, slots=True, repr=False)
class GraphConceptDetailResult:
    """Detailed concept projection including title and description.

    Supports concept reuse across multiple plans (plan_ids) without global scope.
    Does NOT contain learner state or evidence payloads.
    """

    concept_id: UUID
    title: str
    description: str
    plan_ids: tuple[UUID, ...] = ()

    def __post_init__(self) -> None:
        norm_concept = _validate_exact_uuid(self.concept_id)
        norm_title = _validate_exact_str(
            self.title, min_len=1, max_len=_MAX_TITLE_LEN, no_whitespace_only=True
        )
        norm_desc = _validate_exact_str(
            self.description, min_len=0, max_len=_MAX_DESC_LEN
        )
        if not isinstance(self.plan_ids, (tuple, list)):
            raise AgentToolValidationError()
        clean_plans = tuple(_validate_exact_uuid(p) for p in self.plan_ids)
        object.__setattr__(self, "concept_id", norm_concept)
        object.__setattr__(self, "title", norm_title)
        object.__setattr__(self, "description", norm_desc)
        object.__setattr__(self, "plan_ids", clean_plans)

    def __repr__(self) -> str:
        return "GraphConceptDetailResult()"

    def __str__(self) -> str:
        return "GraphConceptDetailResult()"


@dataclass(frozen=True, slots=True, repr=False)
class GraphEdgeSummaryResult:
    """Summary of a directed edge between two concepts."""

    edge_id: UUID
    source_concept_id: UUID
    target_concept_id: UUID
    edge_type: EdgeType

    def __post_init__(self) -> None:
        norm_edge = _validate_exact_uuid(self.edge_id)
        norm_src = _validate_exact_uuid(self.source_concept_id)
        norm_tgt = _validate_exact_uuid(self.target_concept_id)
        norm_type: EdgeType
        if type(self.edge_type) is EdgeType:
            norm_type = self.edge_type
        elif type(self.edge_type) is str and self.edge_type in _EDGE_TYPE_MAP:
            norm_type = _EDGE_TYPE_MAP[self.edge_type]
        else:
            raise AgentToolValidationError()
        object.__setattr__(self, "edge_id", norm_edge)
        object.__setattr__(self, "source_concept_id", norm_src)
        object.__setattr__(self, "target_concept_id", norm_tgt)
        object.__setattr__(self, "edge_type", norm_type)

    def __repr__(self) -> str:
        return "GraphEdgeSummaryResult()"

    def __str__(self) -> str:
        return "GraphEdgeSummaryResult()"


@dataclass(frozen=True, slots=True, repr=False)
class GraphNeighborhoodRequest:
    """Request specification for bounded graph neighborhood traversal."""

    owner_id: UUID
    concept_id: UUID
    direction: GraphDirection | str = GraphDirection.PREDECESSORS
    edge_types: tuple[EdgeType, ...] = (EdgeType.PREREQUISITE_OF,)
    max_depth: int = 3
    max_nodes: int = 50
    max_edges: int = 1000
    plan_id: UUID | None = None

    def __post_init__(self) -> None:
        norm_owner = _validate_exact_uuid(self.owner_id)
        norm_concept = _validate_exact_uuid(self.concept_id)
        norm_plan = (
            _validate_exact_uuid(self.plan_id) if self.plan_id is not None else None
        )

        norm_dir: GraphDirection
        if type(self.direction) is GraphDirection:
            norm_dir = self.direction
        elif type(self.direction) is str and self.direction in ALLOWED_GRAPH_DIRECTIONS:
            norm_dir = GraphDirection(self.direction)
        else:
            raise AgentToolValidationError()

        if not isinstance(self.edge_types, (tuple, list)) or not self.edge_types:
            raise AgentToolValidationError()
        if len(self.edge_types) > 6:
            raise AgentToolValidationError()

        parsed_edges: list[EdgeType] = []
        seen_edges: set[EdgeType] = set()
        for e in self.edge_types:
            et: EdgeType
            if type(e) is EdgeType:
                et = e
            elif type(e) is str and e in _EDGE_TYPE_MAP:
                et = _EDGE_TYPE_MAP[e]
            else:
                raise AgentToolValidationError()
            if et in seen_edges:
                raise AgentToolValidationError()
            seen_edges.add(et)
            parsed_edges.append(et)

        norm_depth = _validate_exact_int(
            self.max_depth, min_val=_MIN_DEPTH, max_val=_MAX_DEPTH
        )
        norm_nodes = _validate_exact_int(
            self.max_nodes, min_val=_MIN_NODES, max_val=_MAX_NODES
        )
        norm_edges = _validate_exact_int(
            self.max_edges, min_val=_MIN_EDGES, max_val=_MAX_EDGES
        )

        object.__setattr__(self, "owner_id", norm_owner)
        object.__setattr__(self, "concept_id", norm_concept)
        object.__setattr__(self, "direction", norm_dir)
        object.__setattr__(self, "edge_types", tuple(parsed_edges))
        object.__setattr__(self, "max_depth", norm_depth)
        object.__setattr__(self, "max_nodes", norm_nodes)
        object.__setattr__(self, "max_edges", norm_edges)
        object.__setattr__(self, "plan_id", norm_plan)

    def __repr__(self) -> str:
        return "GraphNeighborhoodRequest()"

    def __str__(self) -> str:
        return "GraphNeighborhoodRequest()"


@dataclass(frozen=True, slots=True, repr=False)
class GraphNeighborhoodResult:
    """Result of a bounded graph traversal."""

    root_concept_id: UUID
    nodes: tuple[GraphConceptSummaryResult, ...]
    edges: tuple[GraphEdgeSummaryResult, ...]
    truncated: bool
    plan_id: UUID | None = None

    def __post_init__(self) -> None:
        norm_root = _validate_exact_uuid(self.root_concept_id)
        if not isinstance(self.nodes, (tuple, list)):
            raise AgentToolValidationError()
        for node in self.nodes:
            if type(node) is not GraphConceptSummaryResult:
                raise AgentToolValidationError()

        if not isinstance(self.edges, (tuple, list)):
            raise AgentToolValidationError()
        for edge in self.edges:
            if type(edge) is not GraphEdgeSummaryResult:
                raise AgentToolValidationError()

        if type(self.truncated) is not bool:
            raise AgentToolValidationError()

        norm_plan = (
            _validate_exact_uuid(self.plan_id) if self.plan_id is not None else None
        )

        object.__setattr__(self, "root_concept_id", norm_root)
        object.__setattr__(self, "nodes", tuple(self.nodes))
        object.__setattr__(self, "edges", tuple(self.edges))
        object.__setattr__(self, "truncated", self.truncated)
        object.__setattr__(self, "plan_id", norm_plan)

    def __repr__(self) -> str:
        return "GraphNeighborhoodResult()"

    def __str__(self) -> str:
        return "GraphNeighborhoodResult()"


@dataclass(frozen=True, slots=True, repr=False)
class GraphPlanSubgraphRequest:
    """Request specification for lesson-plan induced subgraph views."""

    owner_id: UUID
    plan_id: UUID
    max_nodes: int = 50
    max_edges: int = 1000

    def __post_init__(self) -> None:
        norm_owner = _validate_exact_uuid(self.owner_id)
        norm_plan = _validate_exact_uuid(self.plan_id)
        norm_nodes = _validate_exact_int(
            self.max_nodes, min_val=_MIN_NODES, max_val=_MAX_NODES
        )
        norm_edges = _validate_exact_int(
            self.max_edges, min_val=_MIN_EDGES, max_val=_MAX_EDGES
        )
        object.__setattr__(self, "owner_id", norm_owner)
        object.__setattr__(self, "plan_id", norm_plan)
        object.__setattr__(self, "max_nodes", norm_nodes)
        object.__setattr__(self, "max_edges", norm_edges)

    def __repr__(self) -> str:
        return "GraphPlanSubgraphRequest()"

    def __str__(self) -> str:
        return "GraphPlanSubgraphRequest()"


@dataclass(frozen=True, slots=True, repr=False)
class GraphPlanSubgraphResult:
    """Induced subgraph projection for an owned lesson plan."""

    plan_id: UUID
    title: str
    target_concept_id: UUID
    nodes: tuple[GraphConceptSummaryResult, ...]
    edges: tuple[GraphEdgeSummaryResult, ...]
    truncated: bool

    def __post_init__(self) -> None:
        norm_plan = _validate_exact_uuid(self.plan_id)
        norm_title = _validate_exact_str(
            self.title, min_len=1, max_len=_MAX_TITLE_LEN, no_whitespace_only=True
        )
        norm_target = _validate_exact_uuid(self.target_concept_id)

        if not isinstance(self.nodes, (tuple, list)):
            raise AgentToolValidationError()
        for node in self.nodes:
            if type(node) is not GraphConceptSummaryResult:
                raise AgentToolValidationError()

        if not isinstance(self.edges, (tuple, list)):
            raise AgentToolValidationError()
        for edge in self.edges:
            if type(edge) is not GraphEdgeSummaryResult:
                raise AgentToolValidationError()

        if type(self.truncated) is not bool:
            raise AgentToolValidationError()

        object.__setattr__(self, "plan_id", norm_plan)
        object.__setattr__(self, "title", norm_title)
        object.__setattr__(self, "target_concept_id", norm_target)
        object.__setattr__(self, "nodes", tuple(self.nodes))
        object.__setattr__(self, "edges", tuple(self.edges))
        object.__setattr__(self, "truncated", self.truncated)

    def __repr__(self) -> str:
        return "GraphPlanSubgraphResult()"

    def __str__(self) -> str:
        return "GraphPlanSubgraphResult()"


# =============================================================================
# Learner Qualitative Evidence DTOs
# =============================================================================


@dataclass(frozen=True, slots=True, repr=False)
class LearnerEvidenceItem:
    """Individual qualitative evidence item supporting a learner dimension assessment.

    Does not contain raw database history or execution blobs.
    """

    kind: str
    reasoning: str
    source_ref: str | None = None
    quote: str | None = None

    def __post_init__(self) -> None:
        if type(self.kind) is not str or self.kind not in ALLOWED_LEARNER_EVIDENCE_KINDS:
            raise AgentToolValidationError()
        norm_reasoning = _validate_exact_str(
            self.reasoning, min_len=1, max_len=_MAX_REASONING_LEN, no_whitespace_only=True
        )
        norm_ref: str | None = None
        if self.source_ref is not None:
            norm_ref = _validate_exact_str(
                self.source_ref, min_len=0, max_len=_MAX_SOURCE_REF_LEN
            )
        norm_quote: str | None = None
        if self.quote is not None:
            norm_quote = _validate_exact_str(
                self.quote, min_len=0, max_len=_MAX_QUOTE_LEN
            )
        object.__setattr__(self, "reasoning", norm_reasoning)
        object.__setattr__(self, "source_ref", norm_ref)
        object.__setattr__(self, "quote", norm_quote)

    def __repr__(self) -> str:
        return "LearnerEvidenceItem()"

    def __str__(self) -> str:
        return "LearnerEvidenceItem()"


@dataclass(frozen=True, slots=True, repr=False)
class LearnerDimensionEvidence:
    """Qualitative evaluation and supporting evidence for a single learning dimension."""

    dimension: str
    state: str
    description: str | None = None
    evidence: tuple[LearnerEvidenceItem, ...] = ()

    def __post_init__(self) -> None:
        if (
            type(self.dimension) is not str
            or self.dimension not in ALLOWED_LEARNER_DIMENSIONS
        ):
            raise AgentToolValidationError()
        if type(self.state) is not str or self.state not in ALLOWED_LEARNER_STATES:
            raise AgentToolValidationError()

        norm_desc: str | None = None
        if self.state == LearnerDimensionState.ASSESSED:
            if self.description is None:
                raise AgentToolValidationError()
            norm_desc = _validate_exact_str(
                self.description, min_len=1, max_len=_MAX_DESC_LEN, no_whitespace_only=True
            )
        elif self.description is not None:
            norm_desc = _validate_exact_str(
                self.description, min_len=0, max_len=_MAX_DESC_LEN
            )

        if not isinstance(self.evidence, (tuple, list)):
            raise AgentToolValidationError()
        if len(self.evidence) > _MAX_EVIDENCE_PER_DIMENSION:
            raise AgentToolValidationError()
        clean_evidence = []
        for item in self.evidence:
            if type(item) is not LearnerEvidenceItem:
                raise AgentToolValidationError()
            clean_evidence.append(item)

        object.__setattr__(self, "description", norm_desc)
        object.__setattr__(self, "evidence", tuple(clean_evidence))

    def __repr__(self) -> str:
        return "LearnerDimensionEvidence()"

    def __str__(self) -> str:
        return "LearnerDimensionEvidence()"


@dataclass(frozen=True, slots=True, repr=False)
class LearnerQualitativeEvidenceRequest:
    """Request specification for concept learner qualitative evidence."""

    owner_id: UUID
    concept_id: UUID
    dimensions: tuple[str, ...] | None = None
    max_evidence_per_dimension: int = 5
    plan_id: UUID | None = None

    def __post_init__(self) -> None:
        norm_owner = _validate_exact_uuid(self.owner_id)
        norm_concept = _validate_exact_uuid(self.concept_id)
        norm_plan = (
            _validate_exact_uuid(self.plan_id) if self.plan_id is not None else None
        )
        norm_max = _validate_exact_int(
            self.max_evidence_per_dimension,
            min_val=_MIN_EVIDENCE_PER_DIMENSION,
            max_val=_MAX_EVIDENCE_PER_DIMENSION,
        )

        norm_dims: tuple[str, ...] | None = None
        if self.dimensions is not None:
            if not isinstance(self.dimensions, (tuple, list)) or not self.dimensions:
                raise AgentToolValidationError()
            seen_dims: set[str] = set()
            clean_dims: list[str] = []
            for d in self.dimensions:
                if type(d) is not str or d not in ALLOWED_LEARNER_DIMENSIONS:
                    raise AgentToolValidationError()
                if d in seen_dims:
                    raise AgentToolValidationError()
                seen_dims.add(d)
                clean_dims.append(d)
            norm_dims = tuple(clean_dims)

        object.__setattr__(self, "owner_id", norm_owner)
        object.__setattr__(self, "concept_id", norm_concept)
        object.__setattr__(self, "dimensions", norm_dims)
        object.__setattr__(self, "max_evidence_per_dimension", norm_max)
        object.__setattr__(self, "plan_id", norm_plan)

    def __repr__(self) -> str:
        return "LearnerQualitativeEvidenceRequest()"

    def __str__(self) -> str:
        return "LearnerQualitativeEvidenceRequest()"


@dataclass(frozen=True, slots=True, repr=False)
class LearnerQualitativeEvidenceResult:
    """Standalone qualitative learner assessment result for a concept.

    Strictly decoupled from graph summary/detail projections.
    Does not expose raw history dicts, internal timestamps, or SQL structures.
    """

    concept_id: UUID
    dimensions: tuple[LearnerDimensionEvidence, ...]

    def __post_init__(self) -> None:
        norm_concept = _validate_exact_uuid(self.concept_id)
        if not isinstance(self.dimensions, (tuple, list)) or not self.dimensions:
            raise AgentToolValidationError()
        seen_dims: set[str] = set()
        clean_dims: list[LearnerDimensionEvidence] = []
        for dim in self.dimensions:
            if type(dim) is not LearnerDimensionEvidence:
                raise AgentToolValidationError()
            if dim.dimension in seen_dims:
                raise AgentToolValidationError()
            seen_dims.add(dim.dimension)
            clean_dims.append(dim)

        object.__setattr__(self, "concept_id", norm_concept)
        object.__setattr__(self, "dimensions", tuple(clean_dims))

    def __repr__(self) -> str:
        return "LearnerQualitativeEvidenceResult()"

    def __str__(self) -> str:
        return "LearnerQualitativeEvidenceResult()"


# =============================================================================
# Source Retrieval DTOs
# =============================================================================


@dataclass(frozen=True, slots=True, repr=False)
class SourceCitationResult:
    """Record of an extracted citation from document or web retrieval."""

    citation_id: str
    source_kind: SourceKind
    source_id: str
    locator: str
    text: str
    untrusted: bool = True
    provenance: str = ""
    estimated_tokens: int | None = None

    def __post_init__(self) -> None:
        norm_cid = _validate_exact_str(
            self.citation_id, min_len=1, max_len=_MAX_CITATION_ID_LEN, no_whitespace_only=True
        )
        norm_kind: SourceKind
        if type(self.source_kind) is SourceKind:
            norm_kind = self.source_kind
        elif type(self.source_kind) is str and self.source_kind in ALLOWED_SOURCE_KINDS:
            norm_kind = SourceKind(self.source_kind)
        else:
            raise AgentToolValidationError()

        norm_sid = _validate_exact_str(
            self.source_id, min_len=1, max_len=_MAX_SOURCE_ID_LEN, no_whitespace_only=True
        )
        norm_loc = _validate_exact_str(self.locator, min_len=0, max_len=_MAX_LOCATOR_LEN)
        norm_txt = _validate_exact_str(self.text, min_len=0, max_len=_MAX_CITATION_TEXT_LEN)
        if self.untrusted is not True:
            raise AgentToolValidationError()
        norm_prov = _validate_exact_str(
            self.provenance, min_len=0, max_len=_MAX_PROVENANCE_LEN
        )
        norm_tokens = _validate_optional_int(
            self.estimated_tokens, min_val=0, max_val=10_000_000
        )

        object.__setattr__(self, "citation_id", norm_cid)
        object.__setattr__(self, "source_kind", norm_kind)
        object.__setattr__(self, "source_id", norm_sid)
        object.__setattr__(self, "locator", norm_loc)
        object.__setattr__(self, "text", norm_txt)
        object.__setattr__(self, "untrusted", True)
        object.__setattr__(self, "provenance", norm_prov)
        object.__setattr__(self, "estimated_tokens", norm_tokens)

    def __repr__(self) -> str:
        return "SourceCitationResult()"

    def __str__(self) -> str:
        return "SourceCitationResult()"


@dataclass(frozen=True, slots=True, repr=False)
class SourceRetrievalToolRequest:
    """Request specification for multi-source retrieval."""

    owner_id: UUID
    query: str
    sources: tuple[SourceKind, ...] = (
        SourceKind.DOCUMENT_CHUNKS,
        SourceKind.WEB_EVIDENCE,
    )
    max_results: int = 10
    max_context_chars: int = 32768
    merge_strategy: str = "interleave"
    plan_id: UUID | None = None
    concept_id: UUID | None = None

    def __post_init__(self) -> None:
        norm_owner = _validate_exact_uuid(self.owner_id)
        norm_query = _validate_exact_str(
            self.query, min_len=1, max_len=_MAX_QUERY_LEN, no_whitespace_only=True
        )

        if not isinstance(self.sources, (tuple, list)) or not self.sources:
            raise AgentToolValidationError()
        clean_sources: list[SourceKind] = []
        seen_sources: set[SourceKind] = set()
        for s in self.sources:
            sk: SourceKind
            if type(s) is SourceKind:
                sk = s
            elif type(s) is str and s in ALLOWED_SOURCE_KINDS:
                sk = SourceKind(s)
            else:
                raise AgentToolValidationError()
            if sk in seen_sources:
                raise AgentToolValidationError()
            seen_sources.add(sk)
            clean_sources.append(sk)

        norm_results = _validate_exact_int(
            self.max_results, min_val=_MIN_RESULTS, max_val=_MAX_RESULTS
        )
        norm_chars = _validate_exact_int(
            self.max_context_chars,
            min_val=_MIN_CONTEXT_CHARS,
            max_val=_MAX_CONTEXT_CHARS,
        )

        if (
            type(self.merge_strategy) is not str
            or self.merge_strategy not in ("interleave", "sequential")
        ):
            raise AgentToolValidationError()

        norm_plan = (
            _validate_exact_uuid(self.plan_id) if self.plan_id is not None else None
        )
        norm_concept = (
            _validate_exact_uuid(self.concept_id) if self.concept_id is not None else None
        )

        object.__setattr__(self, "owner_id", norm_owner)
        object.__setattr__(self, "query", norm_query)
        object.__setattr__(self, "sources", tuple(clean_sources))
        object.__setattr__(self, "max_results", norm_results)
        object.__setattr__(self, "max_context_chars", norm_chars)
        object.__setattr__(self, "plan_id", norm_plan)
        object.__setattr__(self, "concept_id", norm_concept)

    def __repr__(self) -> str:
        return "SourceRetrievalToolRequest()"

    def __str__(self) -> str:
        return "SourceRetrievalToolRequest()"


@dataclass(frozen=True, slots=True, repr=False)
class SourceRetrievalToolResult:
    """Result of multi-source retrieval."""

    citations: tuple[SourceCitationResult, ...]
    sources_queried: tuple[SourceKind, ...]
    total_results: int
    total_context_chars: int
    total_tokens: int | None = None

    def __post_init__(self) -> None:
        if not isinstance(self.citations, (tuple, list)):
            raise AgentToolValidationError()
        for c in self.citations:
            if type(c) is not SourceCitationResult:
                raise AgentToolValidationError()

        if not isinstance(self.sources_queried, (tuple, list)):
            raise AgentToolValidationError()
        for s in self.sources_queried:
            if type(s) is not SourceKind:
                raise AgentToolValidationError()

        norm_results = _validate_exact_int(
            self.total_results, min_val=0, max_val=10_000_000
        )
        norm_chars = _validate_exact_int(
            self.total_context_chars, min_val=0, max_val=100_000_000
        )
        norm_tokens = _validate_optional_int(
            self.total_tokens, min_val=0, max_val=100_000_000
        )

        object.__setattr__(self, "citations", tuple(self.citations))
        object.__setattr__(self, "sources_queried", tuple(self.sources_queried))
        object.__setattr__(self, "total_results", norm_results)
        object.__setattr__(self, "total_context_chars", norm_chars)
        object.__setattr__(self, "total_tokens", norm_tokens)

    def __repr__(self) -> str:
        return "SourceRetrievalToolResult()"

    def __str__(self) -> str:
        return "SourceRetrievalToolResult()"


# =============================================================================
# Typed Callable Protocols
# =============================================================================


@runtime_checkable
class GraphSummaryTool(Protocol):
    """Callable protocol for graph concept summary retrieval."""

    def __call__(
        self, request: GraphConceptSummaryRequest, /
    ) -> (
        GraphConceptSummaryResult
        | GraphConceptPageResult
        | Awaitable[GraphConceptSummaryResult | GraphConceptPageResult]
    ):
        ...


@runtime_checkable
class GraphDetailTool(Protocol):
    """Callable protocol for detailed concept projection."""

    def __call__(
        self, request: GraphConceptDetailRequest, /
    ) -> GraphConceptDetailResult | Awaitable[GraphConceptDetailResult]:
        ...


@runtime_checkable
class GraphNeighborhoodTool(Protocol):
    """Callable protocol for bounded graph neighborhood traversal."""

    def __call__(
        self, request: GraphNeighborhoodRequest, /
    ) -> GraphNeighborhoodResult | Awaitable[GraphNeighborhoodResult]:
        ...


@runtime_checkable
class GraphPlanSubgraphTool(Protocol):
    """Callable protocol for lesson plan induced subgraph retrieval."""

    def __call__(
        self, request: GraphPlanSubgraphRequest, /
    ) -> GraphPlanSubgraphResult | Awaitable[GraphPlanSubgraphResult]:
        ...


@runtime_checkable
class LearnerEvidenceTool(Protocol):
    """Callable protocol for qualitative learner evidence retrieval."""

    def __call__(
        self, request: LearnerQualitativeEvidenceRequest, /
    ) -> (
        LearnerQualitativeEvidenceResult
        | Awaitable[LearnerQualitativeEvidenceResult]
    ):
        ...


@runtime_checkable
class SourceRetrievalTool(Protocol):
    """Callable protocol for multi-source evidence retrieval."""

    def __call__(
        self, request: SourceRetrievalToolRequest, /
    ) -> SourceRetrievalToolResult | Awaitable[SourceRetrievalToolResult]:
        ...


# =============================================================================
# Request Creation / Parsing Boundary
# =============================================================================

_ALLOWED_ARGS_BY_TOOL: Final[dict[AgentToolName, frozenset[str]]] = {
    AgentToolName.GRAPH_CONCEPT_SUMMARY: frozenset(
        {"concept_id", "cursor", "limit", "plan_id"}
    ),
    AgentToolName.GRAPH_CONCEPT_DETAIL: frozenset({"concept_id", "plan_id"}),
    AgentToolName.GRAPH_NEIGHBORHOOD: frozenset(
        {
            "concept_id",
            "direction",
            "edge_types",
            "max_depth",
            "max_nodes",
            "max_edges",
            "plan_id",
        }
    ),
    AgentToolName.GRAPH_PLAN_SUBGRAPH: frozenset({"plan_id", "max_nodes", "max_edges"}),
    AgentToolName.LEARNER_QUALITATIVE_EVIDENCE: frozenset(
        {"concept_id", "dimensions", "max_evidence_per_dimension", "plan_id"}
    ),
    AgentToolName.SOURCE_RETRIEVAL: frozenset(
        {
            "query",
            "sources",
            "max_results",
            "max_context_chars",
            "merge_strategy",
            "plan_id",
            "concept_id",
        }
    ),
}


def create_agent_tool_request(
    tool_name: AgentToolName | str,
    arguments: Mapping[str, Any],
    *,
    context: ServerToolContext,
) -> Any:
    """Validate arguments and construct an immutable request DTO bound to context.owner_id.

    Rejects caller-supplied owner_id/user_id override attempts with AgentToolSecurityError.
    Rejects unallowed tool names with AgentToolNotFoundError.
    Rejects unrecognized extra keys with AgentToolValidationError.
    """
    if type(context) is not ServerToolContext:
        raise AgentToolValidationError()

    norm_tool_name: AgentToolName
    if type(tool_name) is AgentToolName:
        norm_tool_name = tool_name
    elif type(tool_name) is str and tool_name in ALLOWED_AGENT_TOOL_NAMES:
        norm_tool_name = AgentToolName(tool_name)
    else:
        raise AgentToolNotFoundError()

    if not isinstance(arguments, Mapping):
        raise AgentToolValidationError()

    # Reject caller-selected owner override attempts
    for forbidden_key in _FORBIDDEN_CALLER_KEYS:
        if forbidden_key in arguments:
            raise AgentToolSecurityError()

    allowed_keys = _ALLOWED_ARGS_BY_TOOL[norm_tool_name]
    for key in arguments:
        if key not in allowed_keys:
            raise AgentToolValidationError()

    try:
        if norm_tool_name == AgentToolName.GRAPH_CONCEPT_SUMMARY:
            return GraphConceptSummaryRequest(
                owner_id=context.owner_id,
                concept_id=arguments.get("concept_id"),
                cursor=arguments.get("cursor"),
                limit=arguments.get("limit", 10),
                plan_id=arguments.get("plan_id"),
            )

        if norm_tool_name == AgentToolName.GRAPH_CONCEPT_DETAIL:
            if "concept_id" not in arguments:
                raise AgentToolValidationError()
            return GraphConceptDetailRequest(
                owner_id=context.owner_id,
                concept_id=arguments["concept_id"],
                plan_id=arguments.get("plan_id"),
            )

        if norm_tool_name == AgentToolName.GRAPH_NEIGHBORHOOD:
            if "concept_id" not in arguments:
                raise AgentToolValidationError()
            kwargs: dict[str, Any] = {
                "owner_id": context.owner_id,
                "concept_id": arguments["concept_id"],
            }
            if "direction" in arguments:
                kwargs["direction"] = arguments["direction"]
            if "edge_types" in arguments:
                kwargs["edge_types"] = arguments["edge_types"]
            if "max_depth" in arguments:
                kwargs["max_depth"] = arguments["max_depth"]
            if "max_nodes" in arguments:
                kwargs["max_nodes"] = arguments["max_nodes"]
            if "max_edges" in arguments:
                kwargs["max_edges"] = arguments["max_edges"]
            if "plan_id" in arguments:
                kwargs["plan_id"] = arguments["plan_id"]
            return GraphNeighborhoodRequest(**kwargs)

        if norm_tool_name == AgentToolName.GRAPH_PLAN_SUBGRAPH:
            if "plan_id" not in arguments:
                raise AgentToolValidationError()
            kwargs = {
                "owner_id": context.owner_id,
                "plan_id": arguments["plan_id"],
            }
            if "max_nodes" in arguments:
                kwargs["max_nodes"] = arguments["max_nodes"]
            if "max_edges" in arguments:
                kwargs["max_edges"] = arguments["max_edges"]
            return GraphPlanSubgraphRequest(**kwargs)

        if norm_tool_name == AgentToolName.LEARNER_QUALITATIVE_EVIDENCE:
            if "concept_id" not in arguments:
                raise AgentToolValidationError()
            kwargs = {
                "owner_id": context.owner_id,
                "concept_id": arguments["concept_id"],
            }
            if "dimensions" in arguments:
                kwargs["dimensions"] = arguments["dimensions"]
            if "max_evidence_per_dimension" in arguments:
                kwargs["max_evidence_per_dimension"] = arguments[
                    "max_evidence_per_dimension"
                ]
            if "plan_id" in arguments:
                kwargs["plan_id"] = arguments["plan_id"]
            return LearnerQualitativeEvidenceRequest(**kwargs)

        if norm_tool_name == AgentToolName.SOURCE_RETRIEVAL:
            if "query" not in arguments:
                raise AgentToolValidationError()
            kwargs = {
                "owner_id": context.owner_id,
                "query": arguments["query"],
            }
            if "sources" in arguments:
                kwargs["sources"] = arguments["sources"]
            if "max_results" in arguments:
                kwargs["max_results"] = arguments["max_results"]
            if "max_context_chars" in arguments:
                kwargs["max_context_chars"] = arguments["max_context_chars"]
            if "merge_strategy" in arguments:
                kwargs["merge_strategy"] = arguments["merge_strategy"]
            if "plan_id" in arguments:
                kwargs["plan_id"] = arguments["plan_id"]
            if "concept_id" in arguments:
                kwargs["concept_id"] = arguments["concept_id"]
            return SourceRetrievalToolRequest(**kwargs)

    except AgentToolError:
        raise
    except Exception:
        raise AgentToolValidationError() from None

    raise AgentToolNotFoundError()


# =============================================================================
# Injected Tool Invoker & Dispatcher
# =============================================================================

_REQUEST_TYPE_MAP: Final[dict[AgentToolName, tuple[type, ...]]] = {
    AgentToolName.GRAPH_CONCEPT_SUMMARY: (GraphConceptSummaryRequest,),
    AgentToolName.GRAPH_CONCEPT_DETAIL: (GraphConceptDetailRequest,),
    AgentToolName.GRAPH_NEIGHBORHOOD: (GraphNeighborhoodRequest,),
    AgentToolName.GRAPH_PLAN_SUBGRAPH: (GraphPlanSubgraphRequest,),
    AgentToolName.LEARNER_QUALITATIVE_EVIDENCE: (LearnerQualitativeEvidenceRequest,),
    AgentToolName.SOURCE_RETRIEVAL: (SourceRetrievalToolRequest,),
}

_RESULT_TYPE_MAP: Final[dict[AgentToolName, tuple[type, ...]]] = {
    AgentToolName.GRAPH_CONCEPT_SUMMARY: (
        GraphConceptSummaryResult,
        GraphConceptPageResult,
    ),
    AgentToolName.GRAPH_CONCEPT_DETAIL: (GraphConceptDetailResult,),
    AgentToolName.GRAPH_NEIGHBORHOOD: (GraphNeighborhoodResult,),
    AgentToolName.GRAPH_PLAN_SUBGRAPH: (GraphPlanSubgraphResult,),
    AgentToolName.LEARNER_QUALITATIVE_EVIDENCE: (LearnerQualitativeEvidenceResult,),
    AgentToolName.SOURCE_RETRIEVAL: (SourceRetrievalToolResult,),
}


def _validate_request_and_context(
    tool_name: AgentToolName | str,
    arguments_or_request: Mapping[str, Any] | Any,
    context: ServerToolContext,
) -> tuple[AgentToolName, Any]:
    """Validate tool name, server context, and request payload."""
    if type(context) is not ServerToolContext:
        raise AgentToolValidationError()

    norm_tool_name: AgentToolName
    if type(tool_name) is AgentToolName:
        norm_tool_name = tool_name
    elif type(tool_name) is str and tool_name in ALLOWED_AGENT_TOOL_NAMES:
        norm_tool_name = AgentToolName(tool_name)
    else:
        raise AgentToolNotFoundError()

    expected_req_types = _REQUEST_TYPE_MAP[norm_tool_name]
    request: Any

    if type(arguments_or_request) in expected_req_types:
        if arguments_or_request.owner_id != context.owner_id:
            raise AgentToolSecurityError()
        request = arguments_or_request
    elif isinstance(arguments_or_request, Mapping):
        request = create_agent_tool_request(
            norm_tool_name, arguments_or_request, context=context
        )
    else:
        raise AgentToolValidationError()

    return norm_tool_name, request


def _validate_tool_result(tool_name: AgentToolName, raw_result: Any) -> Any:
    """Validate that tool callable result conforms to expected slotted DTO type."""
    expected_result_types = _RESULT_TYPE_MAP[tool_name]
    if type(raw_result) not in expected_result_types:
        raise AgentToolExecutionError()
    return raw_result


def invoke_agent_tool(
    tool_name: AgentToolName | str,
    arguments_or_request: Mapping[str, Any] | Any,
    *,
    context: ServerToolContext,
    tools: Mapping[AgentToolName | str, Any],
) -> Any:
    """Synchronously invoke an injected agent tool callable.

    Validates exact types and bounds before invocation.
    Sanitizes hostile exceptions from injected tools into AgentToolExecutionError.
    Preserves unknown metrics (None) and known metrics (0) without coercion.
    """
    norm_tool_name, request = _validate_request_and_context(
        tool_name, arguments_or_request, context
    )

    if not isinstance(tools, Mapping):
        raise AgentToolValidationError()

    tool_callable = tools.get(norm_tool_name)
    if tool_callable is None:
        tool_callable = tools.get(norm_tool_name.value)
    if tool_callable is None or not callable(tool_callable):
        raise AgentToolNotFoundError()

    try:
        raw_result = tool_callable(request)
        if inspect.isawaitable(raw_result):
            raise AgentToolExecutionError()
    except (KeyboardInterrupt, SystemExit):
        raise
    except AgentToolError:
        raise
    except Exception:
        raise AgentToolExecutionError() from None

    return _validate_tool_result(norm_tool_name, raw_result)


async def invoke_agent_tool_async(
    tool_name: AgentToolName | str,
    arguments_or_request: Mapping[str, Any] | Any,
    *,
    context: ServerToolContext,
    tools: Mapping[AgentToolName | str, Any],
) -> Any:
    """Asynchronously invoke an injected agent tool callable, awaiting if awaitable."""
    norm_tool_name, request = _validate_request_and_context(
        tool_name, arguments_or_request, context
    )

    if not isinstance(tools, Mapping):
        raise AgentToolValidationError()

    tool_callable = tools.get(norm_tool_name)
    if tool_callable is None:
        tool_callable = tools.get(norm_tool_name.value)
    if tool_callable is None or not callable(tool_callable):
        raise AgentToolNotFoundError()

    try:
        raw_result = tool_callable(request)
        if inspect.isawaitable(raw_result):
            raw_result = await raw_result
    except (KeyboardInterrupt, SystemExit):
        raise
    except AgentToolError:
        raise
    except Exception:
        raise AgentToolExecutionError() from None

    return _validate_tool_result(norm_tool_name, raw_result)


class AgentToolDispatcher:
    """Registry and dispatcher for educational agent tools."""

    def __init__(
        self,
        *,
        graph_summary_tool: GraphSummaryTool | None = None,
        graph_detail_tool: GraphDetailTool | None = None,
        graph_neighborhood_tool: GraphNeighborhoodTool | None = None,
        graph_plan_subgraph_tool: GraphPlanSubgraphTool | None = None,
        learner_evidence_tool: LearnerEvidenceTool | None = None,
        source_retrieval_tool: SourceRetrievalTool | None = None,
    ) -> None:
        self._tools: dict[AgentToolName, Any] = {}
        if graph_summary_tool is not None:
            if not callable(graph_summary_tool):
                raise AgentToolValidationError()
            self._tools[AgentToolName.GRAPH_CONCEPT_SUMMARY] = graph_summary_tool
        if graph_detail_tool is not None:
            if not callable(graph_detail_tool):
                raise AgentToolValidationError()
            self._tools[AgentToolName.GRAPH_CONCEPT_DETAIL] = graph_detail_tool
        if graph_neighborhood_tool is not None:
            if not callable(graph_neighborhood_tool):
                raise AgentToolValidationError()
            self._tools[AgentToolName.GRAPH_NEIGHBORHOOD] = graph_neighborhood_tool
        if graph_plan_subgraph_tool is not None:
            if not callable(graph_plan_subgraph_tool):
                raise AgentToolValidationError()
            self._tools[AgentToolName.GRAPH_PLAN_SUBGRAPH] = graph_plan_subgraph_tool
        if learner_evidence_tool is not None:
            if not callable(learner_evidence_tool):
                raise AgentToolValidationError()
            self._tools[AgentToolName.LEARNER_QUALITATIVE_EVIDENCE] = learner_evidence_tool
        if source_retrieval_tool is not None:
            if not callable(source_retrieval_tool):
                raise AgentToolValidationError()
            self._tools[AgentToolName.SOURCE_RETRIEVAL] = source_retrieval_tool

    def dispatch(
        self,
        tool_name: AgentToolName | str,
        arguments_or_request: Mapping[str, Any] | Any,
        *,
        context: ServerToolContext,
    ) -> Any:
        """Dispatch a tool request synchronously."""
        return invoke_agent_tool(
            tool_name, arguments_or_request, context=context, tools=self._tools
        )

    async def dispatch_async(
        self,
        tool_name: AgentToolName | str,
        arguments_or_request: Mapping[str, Any] | Any,
        *,
        context: ServerToolContext,
    ) -> Any:
        """Dispatch a tool request asynchronously."""
        return await invoke_agent_tool_async(
            tool_name, arguments_or_request, context=context, tools=self._tools
        )

    def dispatch_safe(
        self,
        tool_name: AgentToolName | str,
        arguments_or_request: Mapping[str, Any] | Any,
        *,
        context: ServerToolContext,
    ) -> Any:
        """Dispatch a tool request synchronously, returning structured AgentToolErrorResult on failure."""
        try:
            return self.dispatch(
                tool_name, arguments_or_request, context=context
            )
        except AgentToolSecurityError:
            name_str = (
                tool_name.value
                if isinstance(tool_name, AgentToolName)
                else str(tool_name)
            )
            return AgentToolErrorResult(
                tool_name=name_str,
                error_code=AgentToolErrorCode.OWNER_OVERRIDE_FORBIDDEN.value,
                message=AGENT_TOOL_SECURITY_ERROR_MESSAGE,
            )
        except AgentToolNotFoundError:
            name_str = (
                tool_name.value
                if isinstance(tool_name, AgentToolName)
                else str(tool_name)
            )
            return AgentToolErrorResult(
                tool_name=name_str,
                error_code=AgentToolErrorCode.TOOL_NOT_FOUND.value,
                message=AGENT_TOOL_NOT_FOUND_ERROR_MESSAGE,
            )
        except AgentToolValidationError:
            name_str = (
                tool_name.value
                if isinstance(tool_name, AgentToolName)
                else str(tool_name)
            )
            return AgentToolErrorResult(
                tool_name=name_str,
                error_code=AgentToolErrorCode.VALIDATION_FAILED.value,
                message=AGENT_TOOL_VALIDATION_ERROR_MESSAGE,
            )
        except AgentToolExecutionError:
            name_str = (
                tool_name.value
                if isinstance(tool_name, AgentToolName)
                else str(tool_name)
            )
            return AgentToolErrorResult(
                tool_name=name_str,
                error_code=AgentToolErrorCode.EXECUTION_FAILED.value,
                message=AGENT_TOOL_EXECUTION_ERROR_MESSAGE,
            )
        except Exception:
            name_str = (
                tool_name.value
                if isinstance(tool_name, AgentToolName)
                else str(tool_name)
            )
            return AgentToolErrorResult(
                tool_name=name_str,
                error_code=AgentToolErrorCode.EXECUTION_FAILED.value,
                message=AGENT_TOOL_EXECUTION_ERROR_MESSAGE,
            )
