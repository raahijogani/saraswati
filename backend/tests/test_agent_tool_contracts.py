"""Comprehensive unit tests for provider-neutral agent tool contracts.

Verifies:
- Public API exports, shapes, enums, and immutability (frozen & slotted).
- Strict bounds, exact type validation, and rejection of bool/subclasses.
- Server-bound owner identity and rejection of caller-selected owner overrides.
- Concept reuse across plans within owner scope without global scope.
- Closed tool allowlist and rejection of unallowed tools.
- Strict payload separation: learner qualitative evidence vs graph summary/detail.
- No raw SQL, shell, provider, prompt, token, or learner-history blobs.
- Redaction of hostile errors, canary strings, and exception cause suppression.
- Preservation of unknown metrics (None) and known metrics (0) without coercion.
- Typed callable protocols and runtime checkability.
- Pre-validation guarantees: tools are never invoked when validation fails.
- Synchronous, asynchronous, and safe dispatching with structured error results.
- Pure in-memory boundary with no side effects.
"""

from __future__ import annotations

import asyncio
from dataclasses import FrozenInstanceError
from enum import StrEnum
import inspect
import traceback
from typing import Any, Final
from uuid import UUID, uuid4

import pytest

import saraswati_api.agent_tool_contracts as contracts_mod
from saraswati_api.agent_tool_contracts import (
    AGENT_TOOL_EXECUTION_ERROR_MESSAGE,
    AGENT_TOOL_NOT_FOUND_ERROR_MESSAGE,
    AGENT_TOOL_SECURITY_ERROR_MESSAGE,
    AGENT_TOOL_VALIDATION_ERROR_MESSAGE,
    ALLOWED_AGENT_TOOL_NAMES,
    ALLOWED_GRAPH_DIRECTIONS,
    ALLOWED_LEARNER_DIMENSIONS,
    ALLOWED_LEARNER_EVIDENCE_KINDS,
    ALLOWED_LEARNER_STATES,
    AgentToolDispatcher,
    AgentToolError,
    AgentToolErrorCode,
    AgentToolErrorResult,
    AgentToolExecutionError,
    AgentToolName,
    AgentToolNotFoundError,
    AgentToolSecurityError,
    AgentToolValidationError,
    GraphConceptDetailRequest,
    GraphConceptDetailResult,
    GraphConceptPageResult,
    GraphConceptSummaryRequest,
    GraphConceptSummaryResult,
    GraphDetailTool,
    GraphDirection,
    GraphEdgeSummaryResult,
    GraphNeighborhoodRequest,
    GraphNeighborhoodResult,
    GraphNeighborhoodTool,
    GraphPlanSubgraphRequest,
    GraphPlanSubgraphResult,
    GraphPlanSubgraphTool,
    GraphSummaryTool,
    LearnerDimensionEvidence,
    LearnerDimensionState,
    LearnerEvidenceItem,
    LearnerEvidenceKind,
    LearnerEvidenceTool,
    LearnerQualitativeEvidenceRequest,
    LearnerQualitativeEvidenceResult,
    ServerToolContext,
    SourceCitationResult,
    SourceRetrievalTool,
    SourceRetrievalToolRequest,
    SourceRetrievalToolResult,
    create_agent_tool_request,
    invoke_agent_tool,
    invoke_agent_tool_async,
)
from saraswati_api.graph_cursors import encode_graph_cursor
from saraswati_api.source_retrieval import SourceKind
from saraswati_db.models import EdgeType

_CANONICAL_OWNER: Final[UUID] = UUID("11111111-1111-1111-1111-111111111111")
_CANONICAL_CONCEPT: Final[UUID] = UUID("22222222-2222-2222-2222-222222222222")
_CANONICAL_PLAN_1: Final[UUID] = UUID("33333333-3333-3333-3333-333333333333")
_CANONICAL_PLAN_2: Final[UUID] = UUID("44444444-4444-4444-4444-444444444444")
_CANONICAL_EDGE: Final[UUID] = UUID("55555555-5555-5555-5555-555555555555")
_TARGET_CONCEPT: Final[UUID] = UUID("66666666-6666-6666-6666-666666666666")


class CustomStrSubclass(str):
    """Subclass of str to verify exact type checks reject string subclasses."""


class CustomIntSubclass(int):
    """Subclass of int to verify exact type checks reject int subclasses."""


class CustomUUIDSubclass(UUID):
    """Subclass of UUID to verify exact type checks reject UUID subclasses."""


# =============================================================================
# 1. Public API, Enum Shape, and Allowlist
# =============================================================================


def test_public_api_exports_and_shape() -> None:
    """Verify exported symbols and closed allowlists."""
    assert issubclass(AgentToolName, StrEnum)
    assert len(ALLOWED_AGENT_TOOL_NAMES) == 6
    assert AgentToolName.GRAPH_CONCEPT_SUMMARY in ALLOWED_AGENT_TOOL_NAMES
    assert AgentToolName.GRAPH_CONCEPT_DETAIL in ALLOWED_AGENT_TOOL_NAMES
    assert AgentToolName.GRAPH_NEIGHBORHOOD in ALLOWED_AGENT_TOOL_NAMES
    assert AgentToolName.GRAPH_PLAN_SUBGRAPH in ALLOWED_AGENT_TOOL_NAMES
    assert AgentToolName.LEARNER_QUALITATIVE_EVIDENCE in ALLOWED_AGENT_TOOL_NAMES
    assert AgentToolName.SOURCE_RETRIEVAL in ALLOWED_AGENT_TOOL_NAMES

    assert issubclass(AgentToolErrorCode, StrEnum)
    assert issubclass(GraphDirection, StrEnum)
    assert issubclass(LearnerDimensionState, StrEnum)
    assert issubclass(LearnerEvidenceKind, StrEnum)

    for item in contracts_mod.__all__:
        assert hasattr(contracts_mod, item), f"Missing export: {item}"


# =============================================================================
# 2. Immutability, Slots, and Representation
# =============================================================================


def test_dtos_are_frozen_and_slotted() -> None:
    """Verify that all DTOs are frozen with slots, preventing mutation and dict pollution."""
    ctx = ServerToolContext(owner_id=_CANONICAL_OWNER)
    assert not hasattr(ctx, "__dict__")

    with pytest.raises((FrozenInstanceError, AttributeError, TypeError)):
        ctx.owner_id = _CANONICAL_CONCEPT  # type: ignore[misc]

    with pytest.raises((FrozenInstanceError, AttributeError, TypeError)):
        ctx.extra_field = "pollution"  # type: ignore[attr-defined]

    req = GraphConceptDetailRequest(
        owner_id=_CANONICAL_OWNER, concept_id=_CANONICAL_CONCEPT
    )
    assert not hasattr(req, "__dict__")
    with pytest.raises((FrozenInstanceError, AttributeError, TypeError)):
        req.concept_id = _TARGET_CONCEPT  # type: ignore[misc]
    with pytest.raises((FrozenInstanceError, AttributeError, TypeError)):
        req.new_attr = "val"  # type: ignore[attr-defined]

    res = GraphConceptDetailResult(
        concept_id=_CANONICAL_CONCEPT,
        title="Topology",
        description="Study of geometric properties",
        plan_ids=(_CANONICAL_PLAN_1,),
    )
    assert not hasattr(res, "__dict__")
    with pytest.raises((FrozenInstanceError, AttributeError, TypeError)):
        res.title = "Modified"  # type: ignore[misc]
    with pytest.raises((FrozenInstanceError, AttributeError, TypeError)):
        res.new_attr = 123  # type: ignore[attr-defined]


def test_dtos_repr_and_str_do_not_leak_canaries() -> None:
    """Verify that str and repr never echo sensitive payloads or canaries."""
    canary = "SECRET_PROMPT_INJECTION_OR_CANARY_98765"

    ctx = ServerToolContext(owner_id=_CANONICAL_OWNER, role=canary)
    assert repr(ctx) == "ServerToolContext()"
    assert str(ctx) == "ServerToolContext()"
    assert canary not in repr(ctx)
    assert canary not in str(ctx)

    req = SourceRetrievalToolRequest(owner_id=_CANONICAL_OWNER, query=canary)
    assert repr(req) == "SourceRetrievalToolRequest()"
    assert str(req) == "SourceRetrievalToolRequest()"
    assert canary not in repr(req)
    assert canary not in str(req)

    cite = SourceCitationResult(
        citation_id="doc:1",
        source_kind=SourceKind.DOCUMENT_CHUNKS,
        source_id="doc_1",
        locator="p1",
        text=canary,
    )
    assert repr(cite) == "SourceCitationResult()"
    assert str(cite) == "SourceCitationResult()"
    assert canary not in repr(cite)
    assert canary not in str(cite)

    err_dto = AgentToolErrorResult(
        tool_name="source_retrieval",
        error_code="failed",
        message=canary,
        details=(canary,),
    )
    assert repr(err_dto) == "AgentToolErrorResult()"
    assert str(err_dto) == "AgentToolErrorResult()"
    assert canary not in repr(err_dto)


# =============================================================================
# 3. Server-Bound Owner Identity and Rejection of Caller Overrides
# =============================================================================


def test_server_tool_context_validation() -> None:
    """Verify ServerToolContext requires exact UUID and rejects invalid types."""
    ctx = ServerToolContext(owner_id=_CANONICAL_OWNER)
    assert ctx.owner_id == _CANONICAL_OWNER
    assert ctx.role == "agent"

    # String canonical UUID normalized to UUID
    ctx_str = ServerToolContext(owner_id=str(_CANONICAL_OWNER))  # type: ignore[arg-type]
    assert ctx_str.owner_id == _CANONICAL_OWNER

    # Invalid owner_id rejected
    with pytest.raises(AgentToolValidationError):
        ServerToolContext(owner_id=True)  # type: ignore[arg-type]
    with pytest.raises(AgentToolValidationError):
        ServerToolContext(owner_id=None)  # type: ignore[arg-type]
    with pytest.raises(AgentToolValidationError):
        ServerToolContext(owner_id=123)  # type: ignore[arg-type]
    with pytest.raises(AgentToolValidationError):
        ServerToolContext(owner_id="invalid-uuid")  # type: ignore[arg-type]
    with pytest.raises(AgentToolValidationError):
        ServerToolContext(owner_id=_CANONICAL_OWNER, role="")
    with pytest.raises(AgentToolValidationError):
        ServerToolContext(owner_id=_CANONICAL_OWNER, role="   ")
    with pytest.raises(AgentToolValidationError):
        ServerToolContext(owner_id=_CANONICAL_OWNER, role="a" * 65)
    with pytest.raises(AgentToolValidationError):
        ServerToolContext(owner_id=_CANONICAL_OWNER, role="role\x00bad")


@pytest.mark.parametrize(
    "override_key",
    ["owner_id", "owner", "user_id", "principal_id", "raw_sql", "sql", "shell", "prompt", "history"],
)
def test_caller_selected_owner_override_is_strictly_rejected(override_key: str) -> None:
    """Verify caller attempting to supply owner_id or forbidden keys raises AgentToolSecurityError."""
    ctx = ServerToolContext(owner_id=_CANONICAL_OWNER)

    # In concept summary
    with pytest.raises(AgentToolSecurityError) as exc_info:
        create_agent_tool_request(
            AgentToolName.GRAPH_CONCEPT_SUMMARY,
            {"concept_id": str(_CANONICAL_CONCEPT), override_key: str(_CANONICAL_OWNER)},
            context=ctx,
        )
    assert str(exc_info.value) == AGENT_TOOL_SECURITY_ERROR_MESSAGE

    # In source retrieval
    with pytest.raises(AgentToolSecurityError):
        create_agent_tool_request(
            AgentToolName.SOURCE_RETRIEVAL,
            {"query": "quantum computing", override_key: "attacker-chosen-owner"},
            context=ctx,
        )


def test_mismatched_request_owner_vs_context_rejected() -> None:
    """Verify that passing an existing request DTO with mismatched owner is rejected."""
    ctx = ServerToolContext(owner_id=_CANONICAL_OWNER)
    foreign_owner = UUID("99999999-9999-9999-9999-999999999999")

    req = GraphConceptDetailRequest(
        owner_id=foreign_owner, concept_id=_CANONICAL_CONCEPT
    )

    dispatcher = AgentToolDispatcher(graph_detail_tool=lambda r: None)
    with pytest.raises(AgentToolSecurityError):
        dispatcher.dispatch(AgentToolName.GRAPH_CONCEPT_DETAIL, req, context=ctx)


# =============================================================================
# 4. Closed Tool Allowlist
# =============================================================================


@pytest.mark.parametrize(
    "unallowed_tool",
    [
        "execute_sql",
        "bash",
        "cat /etc/passwd",
        "run_command",
        "eval",
        "python",
        "custom_tool",
        "",
        "unknown",
    ],
)
def test_unallowed_tools_rejected_with_not_found_error(unallowed_tool: str) -> None:
    """Verify that unallowed or malicious tool names raise AgentToolNotFoundError."""
    ctx = ServerToolContext(owner_id=_CANONICAL_OWNER)
    dispatcher = AgentToolDispatcher()

    with pytest.raises(AgentToolNotFoundError) as exc_info:
        dispatcher.dispatch(unallowed_tool, {}, context=ctx)
    assert str(exc_info.value) == AGENT_TOOL_NOT_FOUND_ERROR_MESSAGE

    with pytest.raises(AgentToolNotFoundError):
        create_agent_tool_request(unallowed_tool, {}, context=ctx)


# =============================================================================
# 5. Concept Reuse Across Plans Without Global Scope
# =============================================================================


def test_concept_reuse_across_plans_within_owner_scope() -> None:
    """Verify graph concepts can belong to multiple plans while strictly owner-scoped."""
    summary = GraphConceptSummaryResult(
        concept_id=_CANONICAL_CONCEPT,
        title="Eigenvectors",
        plan_ids=(_CANONICAL_PLAN_1, _CANONICAL_PLAN_2),
    )
    assert summary.concept_id == _CANONICAL_CONCEPT
    assert summary.plan_ids == (_CANONICAL_PLAN_1, _CANONICAL_PLAN_2)

    detail = GraphConceptDetailResult(
        concept_id=_CANONICAL_CONCEPT,
        title="Eigenvectors",
        description="Non-zero vector that changes by a scalar factor",
        plan_ids=(_CANONICAL_PLAN_1, _CANONICAL_PLAN_2),
    )
    assert detail.plan_ids == (_CANONICAL_PLAN_1, _CANONICAL_PLAN_2)

    # Scoped request by plan_id
    req_plan1 = GraphConceptDetailRequest(
        owner_id=_CANONICAL_OWNER,
        concept_id=_CANONICAL_CONCEPT,
        plan_id=_CANONICAL_PLAN_1,
    )
    assert req_plan1.owner_id == _CANONICAL_OWNER
    assert req_plan1.plan_id == _CANONICAL_PLAN_1

    # Request without plan_id (across owner's plans, but still strictly owner-scoped)
    req_general = GraphConceptDetailRequest(
        owner_id=_CANONICAL_OWNER,
        concept_id=_CANONICAL_CONCEPT,
        plan_id=None,
    )
    assert req_general.owner_id == _CANONICAL_OWNER
    assert req_general.plan_id is None


def test_plan_subgraph_dto_projections() -> None:
    """Verify GraphPlanSubgraphRequest and GraphPlanSubgraphResult projection shapes."""
    req = GraphPlanSubgraphRequest(
        owner_id=_CANONICAL_OWNER,
        plan_id=_CANONICAL_PLAN_1,
        max_nodes=25,
        max_edges=100,
    )
    assert req.owner_id == _CANONICAL_OWNER
    assert req.plan_id == _CANONICAL_PLAN_1
    assert req.max_nodes == 25
    assert req.max_edges == 100

    node = GraphConceptSummaryResult(
        concept_id=_CANONICAL_CONCEPT,
        title="Vector Spaces",
        plan_ids=(_CANONICAL_PLAN_1,),
    )
    edge = GraphEdgeSummaryResult(
        edge_id=_CANONICAL_EDGE,
        source_concept_id=_CANONICAL_CONCEPT,
        target_concept_id=_TARGET_CONCEPT,
        edge_type=EdgeType.PREREQUISITE_OF,
    )
    result = GraphPlanSubgraphResult(
        plan_id=_CANONICAL_PLAN_1,
        title="Linear Algebra Plan",
        target_concept_id=_TARGET_CONCEPT,
        nodes=(node,),
        edges=(edge,),
        truncated=False,
    )
    assert result.plan_id == _CANONICAL_PLAN_1
    assert len(result.nodes) == 1
    assert len(result.edges) == 1
    assert result.truncated is False


# =============================================================================
# 6. Payload Separation: Learner Evidence vs Graph Summary/Detail
# =============================================================================


def test_payload_separation_learner_vs_graph() -> None:
    """Verify learner qualitative evidence is strictly decoupled from graph summary/detail."""
    graph_summary = GraphConceptSummaryResult(
        concept_id=_CANONICAL_CONCEPT,
        title="Calculus",
        plan_ids=(),
    )
    # Graph summary has no learner attributes
    assert not hasattr(graph_summary, "dimensions")
    assert not hasattr(graph_summary, "evidence")
    assert not hasattr(graph_summary, "state")

    graph_detail = GraphConceptDetailResult(
        concept_id=_CANONICAL_CONCEPT,
        title="Calculus",
        description="Study of continuous change",
        plan_ids=(),
    )
    assert not hasattr(graph_detail, "dimensions")
    assert not hasattr(graph_detail, "evidence")

    # Learner qualitative evidence has structured dimensions without raw history
    evidence_item = LearnerEvidenceItem(
        kind=LearnerEvidenceKind.OBSERVATION.value,
        reasoning="Learner solved integration problem with correct substitution.",
        source_ref="task_42",
        quote="Let u = x^2",
    )
    dim_evidence = LearnerDimensionEvidence(
        dimension="problem_solving",
        state=LearnerDimensionState.ASSESSED.value,
        description="Consistently applies substitution rule",
        evidence=(evidence_item,),
    )
    learner_result = LearnerQualitativeEvidenceResult(
        concept_id=_CANONICAL_CONCEPT,
        dimensions=(dim_evidence,),
    )
    assert learner_result.concept_id == _CANONICAL_CONCEPT
    assert len(learner_result.dimensions) == 1
    assert not hasattr(learner_result, "history")
    assert not hasattr(learner_result, "raw_sql")
    assert not hasattr(learner_result, "title")
    assert not hasattr(learner_result, "description")


# =============================================================================
# 7. Exact Type and Bounds Validation (Strict bool/subclass rejection)
# =============================================================================


def test_strict_bool_and_subclass_rejection_for_integers() -> None:
    """Verify that Python bool and int subclasses are strictly rejected where int is expected."""
    # bool passed for int
    with pytest.raises(AgentToolValidationError):
        GraphNeighborhoodRequest(
            owner_id=_CANONICAL_OWNER,
            concept_id=_CANONICAL_CONCEPT,
            max_depth=True,  # type: ignore[arg-type]
        )

    with pytest.raises(AgentToolValidationError):
        GraphConceptSummaryRequest(
            owner_id=_CANONICAL_OWNER,
            limit=False,  # type: ignore[arg-type]
        )

    # Subclass of int rejected
    with pytest.raises(AgentToolValidationError):
        GraphNeighborhoodRequest(
            owner_id=_CANONICAL_OWNER,
            concept_id=_CANONICAL_CONCEPT,
            max_depth=CustomIntSubclass(3),
        )


def test_strict_bool_and_subclass_rejection_for_strings() -> None:
    """Verify that str subclasses and bool are strictly rejected where str is expected."""
    with pytest.raises(AgentToolValidationError):
        SourceRetrievalToolRequest(
            owner_id=_CANONICAL_OWNER,
            query=CustomStrSubclass("custom string subclass"),
        )

    with pytest.raises(AgentToolValidationError):
        SourceRetrievalToolRequest(
            owner_id=_CANONICAL_OWNER,
            query=True,  # type: ignore[arg-type]
        )


def test_dto_numeric_bounds() -> None:
    """Verify exact inclusive boundary enforcement on numeric parameters."""
    # limit: 1..100
    GraphConceptSummaryRequest(owner_id=_CANONICAL_OWNER, limit=1)
    GraphConceptSummaryRequest(owner_id=_CANONICAL_OWNER, limit=100)
    with pytest.raises(AgentToolValidationError):
        GraphConceptSummaryRequest(owner_id=_CANONICAL_OWNER, limit=0)
    with pytest.raises(AgentToolValidationError):
        GraphConceptSummaryRequest(owner_id=_CANONICAL_OWNER, limit=101)
    with pytest.raises(AgentToolValidationError):
        GraphConceptSummaryRequest(owner_id=_CANONICAL_OWNER, limit=-5)

    # max_depth: 1..20
    GraphNeighborhoodRequest(
        owner_id=_CANONICAL_OWNER, concept_id=_CANONICAL_CONCEPT, max_depth=1
    )
    GraphNeighborhoodRequest(
        owner_id=_CANONICAL_OWNER, concept_id=_CANONICAL_CONCEPT, max_depth=20
    )
    with pytest.raises(AgentToolValidationError):
        GraphNeighborhoodRequest(
            owner_id=_CANONICAL_OWNER, concept_id=_CANONICAL_CONCEPT, max_depth=0
        )
    with pytest.raises(AgentToolValidationError):
        GraphNeighborhoodRequest(
            owner_id=_CANONICAL_OWNER, concept_id=_CANONICAL_CONCEPT, max_depth=21
        )

    # max_nodes: 1..100
    GraphNeighborhoodRequest(
        owner_id=_CANONICAL_OWNER, concept_id=_CANONICAL_CONCEPT, max_nodes=1
    )
    GraphNeighborhoodRequest(
        owner_id=_CANONICAL_OWNER, concept_id=_CANONICAL_CONCEPT, max_nodes=100
    )
    with pytest.raises(AgentToolValidationError):
        GraphNeighborhoodRequest(
            owner_id=_CANONICAL_OWNER, concept_id=_CANONICAL_CONCEPT, max_nodes=0
        )
    with pytest.raises(AgentToolValidationError):
        GraphNeighborhoodRequest(
            owner_id=_CANONICAL_OWNER, concept_id=_CANONICAL_CONCEPT, max_nodes=101
        )

    # max_edges: 1..2000
    GraphNeighborhoodRequest(
        owner_id=_CANONICAL_OWNER, concept_id=_CANONICAL_CONCEPT, max_edges=1
    )
    GraphNeighborhoodRequest(
        owner_id=_CANONICAL_OWNER, concept_id=_CANONICAL_CONCEPT, max_edges=2000
    )
    with pytest.raises(AgentToolValidationError):
        GraphNeighborhoodRequest(
            owner_id=_CANONICAL_OWNER, concept_id=_CANONICAL_CONCEPT, max_edges=0
        )
    with pytest.raises(AgentToolValidationError):
        GraphNeighborhoodRequest(
            owner_id=_CANONICAL_OWNER, concept_id=_CANONICAL_CONCEPT, max_edges=2001
        )

    # max_evidence_per_dimension: 1..50
    LearnerQualitativeEvidenceRequest(
        owner_id=_CANONICAL_OWNER,
        concept_id=_CANONICAL_CONCEPT,
        max_evidence_per_dimension=1,
    )
    LearnerQualitativeEvidenceRequest(
        owner_id=_CANONICAL_OWNER,
        concept_id=_CANONICAL_CONCEPT,
        max_evidence_per_dimension=50,
    )
    with pytest.raises(AgentToolValidationError):
        LearnerQualitativeEvidenceRequest(
            owner_id=_CANONICAL_OWNER,
            concept_id=_CANONICAL_CONCEPT,
            max_evidence_per_dimension=0,
        )
    with pytest.raises(AgentToolValidationError):
        LearnerQualitativeEvidenceRequest(
            owner_id=_CANONICAL_OWNER,
            concept_id=_CANONICAL_CONCEPT,
            max_evidence_per_dimension=51,
        )


def test_cursor_validation() -> None:
    """Verify keyset cursors are validated against v1 keyset encoding."""
    valid_cursor = encode_graph_cursor(_CANONICAL_CONCEPT)
    req = GraphConceptSummaryRequest(owner_id=_CANONICAL_OWNER, cursor=valid_cursor)
    assert req.cursor == valid_cursor

    # Malformed cursor rejected
    with pytest.raises(AgentToolValidationError):
        GraphConceptSummaryRequest(
            owner_id=_CANONICAL_OWNER, cursor="invalid_cursor_format"
        )
    with pytest.raises(AgentToolValidationError):
        GraphConceptSummaryRequest(
            owner_id=_CANONICAL_OWNER, cursor="v1.non_canonical_bits=="
        )


def test_uuid_validation_and_canonical_representation() -> None:
    """Verify canonical lowercase 36-char UUID format is enforced."""
    # Valid UUID instance
    req1 = GraphConceptDetailRequest(
        owner_id=_CANONICAL_OWNER, concept_id=_CANONICAL_CONCEPT
    )
    assert req1.concept_id == _CANONICAL_CONCEPT

    # Canonical string UUID
    hex_uuid = UUID("22222222-aaaa-bbbb-cccc-222222222222")
    req2 = GraphConceptDetailRequest(
        owner_id=_CANONICAL_OWNER, concept_id=str(hex_uuid)  # type: ignore[arg-type]
    )
    assert req2.concept_id == hex_uuid

    # Uppercase string rejected
    with pytest.raises(AgentToolValidationError):
        GraphConceptDetailRequest(
            owner_id=_CANONICAL_OWNER,
            concept_id=str(hex_uuid).upper(),  # type: ignore[arg-type]
        )

    # Malformed / short / non-canonical string rejected
    with pytest.raises(AgentToolValidationError):
        GraphConceptDetailRequest(
            owner_id=_CANONICAL_OWNER, concept_id="12345"  # type: ignore[arg-type]
        )


def test_learner_evidence_validation() -> None:
    """Verify learner evidence constraints (dimension names, states, non-blank description for assessed)."""
    # Assessed without description raises
    with pytest.raises(AgentToolValidationError):
        LearnerDimensionEvidence(
            dimension="recognition",
            state=LearnerDimensionState.ASSESSED.value,
            description=None,
        )

    # Assessed with whitespace-only description raises
    with pytest.raises(AgentToolValidationError):
        LearnerDimensionEvidence(
            dimension="recognition",
            state=LearnerDimensionState.ASSESSED.value,
            description="   ",
        )

    # Invalid dimension raises
    with pytest.raises(AgentToolValidationError):
        LearnerDimensionEvidence(
            dimension="invalid_dimension_name",
            state=LearnerDimensionState.UNKNOWN.value,
        )

    # Invalid state raises
    with pytest.raises(AgentToolValidationError):
        LearnerDimensionEvidence(
            dimension="retention",
            state="mastered",  # Not in allowed states
        )

    # Valid assessed dimension
    dim = LearnerDimensionEvidence(
        dimension="retention",
        state=LearnerDimensionState.ASSESSED.value,
        description="Retains foundational theorem after 2 weeks",
    )
    assert dim.state == "assessed"
    assert dim.description == "Retains foundational theorem after 2 weeks"


def test_source_citation_mandatory_untrusted() -> None:
    """Verify that source citations strictly enforce untrusted=True."""
    cite = SourceCitationResult(
        citation_id="doc:1",
        source_kind=SourceKind.DOCUMENT_CHUNKS,
        source_id="doc_1",
        locator="loc:1",
        text="text",
        untrusted=True,
    )
    assert cite.untrusted is True

    # Untrusted=False is forbidden
    with pytest.raises(AgentToolValidationError):
        SourceCitationResult(
            citation_id="doc:1",
            source_kind=SourceKind.DOCUMENT_CHUNKS,
            source_id="doc_1",
            locator="loc:1",
            text="text",
            untrusted=False,  # type: ignore[arg-type]
        )


# =============================================================================
# 8. Error Sanitization, Redaction, and Cause Suppression
# =============================================================================


def test_hostile_injected_error_is_sanitized() -> None:
    """Verify that hostile exceptions with canaries from injected tools are sanitized."""
    canary = "HOSTILE_INTERNAL_DB_PASSWORD_CANARY_12345"

    def hostile_tool(req: Any) -> Any:
        raise RuntimeError(f"Database error: {canary}")

    ctx = ServerToolContext(owner_id=_CANONICAL_OWNER)
    dispatcher = AgentToolDispatcher(graph_detail_tool=hostile_tool)

    with pytest.raises(AgentToolExecutionError) as exc_info:
        dispatcher.dispatch(
            AgentToolName.GRAPH_CONCEPT_DETAIL,
            {"concept_id": str(_CANONICAL_CONCEPT)},
            context=ctx,
        )

    err = exc_info.value
    assert str(err) == AGENT_TOOL_EXECUTION_ERROR_MESSAGE
    assert repr(err) == f"AgentToolExecutionError('{AGENT_TOOL_EXECUTION_ERROR_MESSAGE}')"
    assert err.__cause__ is None
    assert err.__suppress_context__ is True

    # Canary must not appear in formatted traceback
    tb_str = "".join(traceback.format_exception(err))
    assert canary not in tb_str


def test_exception_classes_ignore_arbitrary_arguments() -> None:
    """Verify that all AgentToolError subclasses ignore caller text in str/repr."""
    canary = "MALICIOUS_CALLER_TEXT_67890"

    v_err = AgentToolValidationError(canary, 123, key="leak")
    assert str(v_err) == AGENT_TOOL_VALIDATION_ERROR_MESSAGE
    assert repr(v_err) == f"AgentToolValidationError('{AGENT_TOOL_VALIDATION_ERROR_MESSAGE}')"
    assert v_err.args == (AGENT_TOOL_VALIDATION_ERROR_MESSAGE,)
    assert canary not in str(v_err)
    assert canary not in repr(v_err)

    s_err = AgentToolSecurityError(canary, 456, key="leak")
    assert str(s_err) == AGENT_TOOL_SECURITY_ERROR_MESSAGE
    assert repr(s_err) == f"AgentToolSecurityError('{AGENT_TOOL_SECURITY_ERROR_MESSAGE}')"
    assert s_err.args == (AGENT_TOOL_SECURITY_ERROR_MESSAGE,)
    assert canary not in str(s_err)

    n_err = AgentToolNotFoundError(canary, 789, key="leak")
    assert str(n_err) == AGENT_TOOL_NOT_FOUND_ERROR_MESSAGE
    assert repr(n_err) == f"AgentToolNotFoundError('{AGENT_TOOL_NOT_FOUND_ERROR_MESSAGE}')"
    assert n_err.args == (AGENT_TOOL_NOT_FOUND_ERROR_MESSAGE,)
    assert canary not in str(n_err)

    e_err = AgentToolExecutionError(canary, 999, key="leak")
    assert str(e_err) == AGENT_TOOL_EXECUTION_ERROR_MESSAGE
    assert repr(e_err) == f"AgentToolExecutionError('{AGENT_TOOL_EXECUTION_ERROR_MESSAGE}')"
    assert e_err.args == (AGENT_TOOL_EXECUTION_ERROR_MESSAGE,)
    assert canary not in str(e_err)


# =============================================================================
# 9. Preservation of Unknown Metrics vs Zero
# =============================================================================


def test_preservation_of_unknown_metrics() -> None:
    """Verify that None metrics remain None and explicit 0 is preserved."""
    # Unknown total_tokens remains None
    res1 = SourceRetrievalToolResult(
        citations=(),
        sources_queried=(SourceKind.DOCUMENT_CHUNKS,),
        total_results=0,
        total_context_chars=0,
        total_tokens=None,
    )
    assert res1.total_tokens is None

    # Explicit 0 is preserved
    res2 = SourceRetrievalToolResult(
        citations=(),
        sources_queried=(SourceKind.DOCUMENT_CHUNKS,),
        total_results=0,
        total_context_chars=0,
        total_tokens=0,
    )
    assert res2.total_tokens == 0

    # In SourceCitationResult
    cite_unknown = SourceCitationResult(
        citation_id="c:1",
        source_kind=SourceKind.WEB_EVIDENCE,
        source_id="s_1",
        locator="loc",
        text="text",
        estimated_tokens=None,
    )
    assert cite_unknown.estimated_tokens is None

    cite_zero = SourceCitationResult(
        citation_id="c:2",
        source_kind=SourceKind.WEB_EVIDENCE,
        source_id="s_2",
        locator="loc",
        text="text",
        estimated_tokens=0,
    )
    assert cite_zero.estimated_tokens == 0

    # In GraphConceptPageResult
    page_unknown = GraphConceptPageResult(items=(), total_count=None)
    assert page_unknown.total_count is None

    page_zero = GraphConceptPageResult(items=(), total_count=0)
    assert page_zero.total_count == 0


# =============================================================================
# 10. Typed Protocols and Runtime Checkability
# =============================================================================


def test_typed_protocols_runtime_checkable() -> None:
    """Verify all tool protocols are runtime checkable protocols."""
    class FakeSummaryTool:
        def __call__(self, req: GraphConceptSummaryRequest) -> GraphConceptSummaryResult:
            return GraphConceptSummaryResult(req.concept_id or _CANONICAL_CONCEPT, "title")

    class FakeDetailTool:
        def __call__(self, req: GraphConceptDetailRequest) -> GraphConceptDetailResult:
            return GraphConceptDetailResult(req.concept_id, "title", "desc")

    class FakeNeighborhoodTool:
        def __call__(self, req: GraphNeighborhoodRequest) -> GraphNeighborhoodResult:
            return GraphNeighborhoodResult(req.concept_id, (), (), False)

    class FakePlanSubgraphTool:
        def __call__(self, req: GraphPlanSubgraphRequest) -> GraphPlanSubgraphResult:
            return GraphPlanSubgraphResult(req.plan_id, "title", _TARGET_CONCEPT, (), (), False)

    class FakeLearnerTool:
        def __call__(self, req: LearnerQualitativeEvidenceRequest) -> LearnerQualitativeEvidenceResult:
            dim = LearnerDimensionEvidence("recognition", "unknown")
            return LearnerQualitativeEvidenceResult(req.concept_id, (dim,))

    class FakeSourceTool:
        def __call__(self, req: SourceRetrievalToolRequest) -> SourceRetrievalToolResult:
            return SourceRetrievalToolResult((), req.sources, 0, 0)

    assert isinstance(FakeSummaryTool(), GraphSummaryTool)
    assert isinstance(FakeDetailTool(), GraphDetailTool)
    assert isinstance(FakeNeighborhoodTool(), GraphNeighborhoodTool)
    assert isinstance(FakePlanSubgraphTool(), GraphPlanSubgraphTool)
    assert isinstance(FakeLearnerTool(), LearnerEvidenceTool)
    assert isinstance(FakeSourceTool(), SourceRetrievalTool)


# =============================================================================
# 11. Injected Tool Dispatching, Pre-validation, and Safe Dispatch
# =============================================================================


def test_pre_validation_guarantee_tool_never_invoked_on_invalid_input() -> None:
    """Verify injected tool callable is NEVER called if input validation fails."""
    call_count = 0

    def mock_detail_tool(req: GraphConceptDetailRequest) -> GraphConceptDetailResult:
        nonlocal call_count
        call_count += 1
        return GraphConceptDetailResult(req.concept_id, "Title", "Desc")

    ctx = ServerToolContext(owner_id=_CANONICAL_OWNER)
    dispatcher = AgentToolDispatcher(graph_detail_tool=mock_detail_tool)

    # Invalid concept_id -> validation failure before tool invocation
    with pytest.raises(AgentToolValidationError):
        dispatcher.dispatch(
            AgentToolName.GRAPH_CONCEPT_DETAIL,
            {"concept_id": "malformed_uuid"},
            context=ctx,
        )

    assert call_count == 0

    # Successful call
    result = dispatcher.dispatch(
        AgentToolName.GRAPH_CONCEPT_DETAIL,
        {"concept_id": str(_CANONICAL_CONCEPT)},
        context=ctx,
    )
    assert call_count == 1
    assert result.concept_id == _CANONICAL_CONCEPT


def test_injected_tool_result_type_validation() -> None:
    """Verify that if an injected tool returns an unexpected type, execution error is raised."""
    def bad_tool(req: Any) -> Any:
        return {"not": "a slotted DTO"}

    ctx = ServerToolContext(owner_id=_CANONICAL_OWNER)
    dispatcher = AgentToolDispatcher(graph_detail_tool=bad_tool)

    with pytest.raises(AgentToolExecutionError):
        dispatcher.dispatch(
            AgentToolName.GRAPH_CONCEPT_DETAIL,
            {"concept_id": str(_CANONICAL_CONCEPT)},
            context=ctx,
        )


def test_async_tool_dispatching() -> None:
    """Verify dispatch_async properly awaits awaitable tool callables."""
    async def run_async_test() -> None:
        async def async_retrieval(req: SourceRetrievalToolRequest) -> SourceRetrievalToolResult:
            await asyncio.sleep(0.001)
            return SourceRetrievalToolResult(
                citations=(),
                sources_queried=req.sources,
                total_results=0,
                total_context_chars=0,
            )

        ctx = ServerToolContext(owner_id=_CANONICAL_OWNER)
        dispatcher = AgentToolDispatcher(source_retrieval_tool=async_retrieval)

        res = await dispatcher.dispatch_async(
            AgentToolName.SOURCE_RETRIEVAL,
            {"query": "Fourier transforms"},
            context=ctx,
        )
        assert res.total_results == 0
        assert res.sources_queried == (
            SourceKind.DOCUMENT_CHUNKS,
            SourceKind.WEB_EVIDENCE,
        )

    asyncio.run(run_async_test())


def test_safe_dispatch_structured_error_results() -> None:
    """Verify dispatch_safe returns structured AgentToolErrorResult on failure."""
    ctx = ServerToolContext(owner_id=_CANONICAL_OWNER)
    dispatcher = AgentToolDispatcher()

    # Tool not found
    err1 = dispatcher.dispatch_safe(
        "unregistered_tool", {}, context=ctx
    )
    assert isinstance(err1, AgentToolErrorResult)
    assert err1.error_code == AgentToolErrorCode.TOOL_NOT_FOUND.value
    assert err1.message == AGENT_TOOL_NOT_FOUND_ERROR_MESSAGE

    # Security error (owner override)
    err2 = dispatcher.dispatch_safe(
        AgentToolName.GRAPH_CONCEPT_SUMMARY,
        {"owner_id": "malicious"},
        context=ctx,
    )
    assert isinstance(err2, AgentToolErrorResult)
    assert err2.error_code == AgentToolErrorCode.OWNER_OVERRIDE_FORBIDDEN.value
    assert err2.message == AGENT_TOOL_SECURITY_ERROR_MESSAGE

    # Validation error (extra keys)
    err3 = dispatcher.dispatch_safe(
        AgentToolName.GRAPH_CONCEPT_DETAIL,
        {"concept_id": str(_CANONICAL_CONCEPT), "unrecognized": 123},
        context=ctx,
    )
    assert isinstance(err3, AgentToolErrorResult)
    assert err3.error_code == AgentToolErrorCode.VALIDATION_FAILED.value
    assert err3.message == AGENT_TOOL_VALIDATION_ERROR_MESSAGE


# =============================================================================
# 12. Pure Contract Boundary (No Side Effects)
# =============================================================================


def test_pure_contract_boundary_has_no_side_effects() -> None:
    """Verify agent_tool_contracts does not import or use network/DB/socket modules."""
    forbidden_modules = {"socket", "http.client", "urllib.request", "requests", "httpx"}
    for mod in forbidden_modules:
        assert mod not in dir(contracts_mod)

    # Creating requests and results produces zero side effects
    req = GraphConceptSummaryRequest(owner_id=_CANONICAL_OWNER)
    res = GraphConceptSummaryResult(_CANONICAL_CONCEPT, "Title")
    assert req.owner_id == _CANONICAL_OWNER
    assert res.concept_id == _CANONICAL_CONCEPT
