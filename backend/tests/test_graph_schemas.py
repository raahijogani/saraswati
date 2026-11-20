"""Pure model tests for knowledge graph response schemas and mapping functions.

Tests strict validation, immutability, extra-field rejection, canonical JSON/Python
dumps, JSON Schema properties, and mapping functions using real repository projections.
"""

from __future__ import annotations

import inspect
import json
from typing import get_type_hints
from uuid import UUID, uuid4

import pytest
from pydantic import ValidationError

from saraswati_api.graph_schemas import (
    ConceptDetailResponse,
    ConceptSummaryResponse,
    EdgeSummaryResponse,
    GraphTraversalResponse,
    concept_detail_response,
    concept_summary_response,
    edge_summary_response,
    graph_traversal_response,
)
from saraswati_db.graph_repository import (
    ConceptDetail,
    ConceptSummary,
    EdgeSummary,
    TraversalResult,
)
from saraswati_db.models import EdgeType


def test_public_api_exports() -> None:
    """Verify that graph_schemas defines the expected public API exports."""
    import saraswati_api.graph_schemas as module

    expected = {
        "ConceptDetailResponse",
        "ConceptSummaryResponse",
        "EdgeSummaryResponse",
        "GraphTraversalResponse",
        "concept_detail_response",
        "concept_summary_response",
        "edge_summary_response",
        "graph_traversal_response",
    }
    assert set(module.__all__) == expected


def test_mapping_function_signatures() -> None:
    """Verify exact signatures of module-level mapping functions."""
    summary_hints = get_type_hints(concept_summary_response)
    assert summary_hints["concept"] is ConceptSummary
    assert summary_hints["return"] is ConceptSummaryResponse

    summary_sig = inspect.signature(concept_summary_response)
    assert list(summary_sig.parameters.keys()) == ["concept"]

    detail_hints = get_type_hints(concept_detail_response)
    assert detail_hints["concept"] is ConceptDetail
    assert detail_hints["return"] is ConceptDetailResponse

    detail_sig = inspect.signature(concept_detail_response)
    assert list(detail_sig.parameters.keys()) == ["concept"]

    edge_hints = get_type_hints(edge_summary_response)
    assert edge_hints["edge"] is EdgeSummary
    assert edge_hints["return"] is EdgeSummaryResponse

    edge_sig = inspect.signature(edge_summary_response)
    assert list(edge_sig.parameters.keys()) == ["edge"]

    traversal_hints = get_type_hints(graph_traversal_response)
    assert traversal_hints["result"] is TraversalResult
    assert traversal_hints["return"] is GraphTraversalResponse

    traversal_sig = inspect.signature(graph_traversal_response)
    assert list(traversal_sig.parameters.keys()) == ["result"]


def test_config_dict_settings_and_inheritance() -> None:
    """Verify all models enforce the required ConfigDict settings."""
    for model_cls in (
        ConceptSummaryResponse,
        ConceptDetailResponse,
        EdgeSummaryResponse,
        GraphTraversalResponse,
    ):
        cfg = model_cls.model_config
        assert cfg.get("strict") is True
        assert cfg.get("frozen") is True
        assert cfg.get("extra") == "forbid"
        assert cfg.get("hide_input_in_errors") is True


def test_concept_summary_response_mapping_and_dump_shapes() -> None:
    """Assert exact Python dump and JSON dump shapes for ConceptSummaryResponse."""
    test_id = uuid4()
    test_title = "Category Theory"
    projection = ConceptSummary(id=test_id, title=test_title)

    dto = concept_summary_response(projection)

    assert isinstance(dto, ConceptSummaryResponse)
    assert dto.id == test_id
    assert dto.title == test_title

    # Python dump preserves UUID object
    py_dump = dto.model_dump()
    assert py_dump == {"id": test_id, "title": test_title}
    assert isinstance(py_dump["id"], UUID)
    assert set(py_dump.keys()) == {"id", "title"}

    # JSON dump serializes canonical UUID string
    json_str = dto.model_dump_json()
    json_dump = json.loads(json_str)
    assert json_dump == {"id": str(test_id), "title": test_title}
    assert json_dump["id"] == str(test_id)
    assert set(json_dump.keys()) == {"id", "title"}


def test_concept_detail_response_mapping_and_dump_shapes() -> None:
    """Assert exact Python dump and JSON dump shapes for ConceptDetailResponse."""
    test_id = uuid4()
    test_title = "Monads in Functional Programming"
    test_description = "A monad is a monoid in the category of endofunctors."
    projection = ConceptDetail(
        id=test_id,
        title=test_title,
        description=test_description,
    )

    dto = concept_detail_response(projection)

    assert isinstance(dto, ConceptDetailResponse)
    assert isinstance(dto, ConceptSummaryResponse)  # Inherits from summary
    assert dto.id == test_id
    assert dto.title == test_title
    assert dto.description == test_description

    # Python dump preserves UUID object
    py_dump = dto.model_dump()
    assert py_dump == {
        "id": test_id,
        "title": test_title,
        "description": test_description,
    }
    assert isinstance(py_dump["id"], UUID)
    assert set(py_dump.keys()) == {"id", "title", "description"}

    # JSON dump serializes canonical UUID string
    json_str = dto.model_dump_json()
    json_dump = json.loads(json_str)
    assert json_dump == {
        "id": str(test_id),
        "title": test_title,
        "description": test_description,
    }
    assert json_dump["id"] == str(test_id)
    assert set(json_dump.keys()) == {"id", "title", "description"}
    assert ConceptDetailResponse.model_validate_json(json_str) == dto


def test_json_schema_properties_and_required_sets() -> None:
    """Assert exact JSON Schema property and required sets including UUID format."""
    summary_schema = ConceptSummaryResponse.model_json_schema()
    assert summary_schema["type"] == "object"
    assert summary_schema.get("additionalProperties") is False
    assert set(summary_schema["required"]) == {"id", "title"}
    assert set(summary_schema["properties"].keys()) == {"id", "title"}
    assert summary_schema["properties"]["id"]["type"] == "string"
    assert summary_schema["properties"]["id"]["format"] == "uuid"
    assert summary_schema["properties"]["title"]["type"] == "string"

    detail_schema = ConceptDetailResponse.model_json_schema()
    assert detail_schema["type"] == "object"
    assert detail_schema.get("additionalProperties") is False
    assert set(detail_schema["required"]) == {"id", "title", "description"}
    assert set(detail_schema["properties"].keys()) == {"id", "title", "description"}
    assert detail_schema["properties"]["id"]["type"] == "string"
    assert detail_schema["properties"]["id"]["format"] == "uuid"
    assert detail_schema["properties"]["title"]["type"] == "string"
    assert detail_schema["properties"]["description"]["type"] == "string"


def test_summary_vs_detail_json_size_and_fields_with_large_description() -> None:
    """Assert real summary vs detail JSON size and field distinction with a large description."""
    test_id = uuid4()
    test_title = "Large Knowledge Base Node"
    large_description = "Concept in-depth technical explanation paragraph. " * 1280
    assert len(large_description) > 60000

    summary_proj = ConceptSummary(id=test_id, title=test_title)
    detail_proj = ConceptDetail(
        id=test_id,
        title=test_title,
        description=large_description,
    )

    summary_dto = concept_summary_response(summary_proj)
    detail_dto = concept_detail_response(detail_proj)

    summary_json = summary_dto.model_dump_json()
    detail_json = detail_dto.model_dump_json()

    assert "description" not in summary_json
    assert "description" in detail_json

    assert len(summary_json) < 150
    assert len(detail_json) > 60000
    assert len(detail_json) > len(summary_json) * 400


@pytest.mark.parametrize(
    "invalid_kwargs",
    [
        {"id": "not-a-uuid-object", "title": "Valid Title"},
        {"id": "36ba3532-1593-48cc-b2d9-7f22eb289684", "title": "Valid Title"},
        {"id": 12345, "title": "Valid Title"},
        {"id": True, "title": "Valid Title"},
        {"id": None, "title": "Valid Title"},
        {"id": uuid4(), "title": 12345},
        {"id": uuid4(), "title": True},
        {"id": uuid4(), "title": None},
        {"id": uuid4(), "title": ["list", "of", "titles"]},
    ],
)
def test_concept_summary_response_strict_python_validation(
    invalid_kwargs: dict[str, object],
) -> None:
    """Verify strict type validation for ConceptSummaryResponse in Python mode."""
    with pytest.raises(ValidationError):
        ConceptSummaryResponse(**invalid_kwargs)


@pytest.mark.parametrize(
    "invalid_kwargs",
    [
        {"id": "not-a-uuid-object", "title": "T", "description": "D"},
        {"id": "36ba3532-1593-48cc-b2d9-7f22eb289684", "title": "T", "description": "D"},
        {"id": uuid4(), "title": 123, "description": "D"},
        {"id": uuid4(), "title": "T", "description": 123},
        {"id": uuid4(), "title": "T", "description": True},
        {"id": uuid4(), "title": "T", "description": None},
        {"id": uuid4(), "title": None, "description": "D"},
        {"id": uuid4(), "title": "T", "description": b"binary description"},
    ],
)
def test_concept_detail_response_strict_python_validation(
    invalid_kwargs: dict[str, object],
) -> None:
    """Verify strict type validation for ConceptDetailResponse in Python mode."""
    with pytest.raises(ValidationError):
        ConceptDetailResponse(**invalid_kwargs)


def test_models_are_frozen_and_reject_mutation() -> None:
    """Verify both concept models are frozen and reject attribute reassignment or deletion."""
    test_id = uuid4()
    summary = ConceptSummaryResponse(id=test_id, title="Original Title")
    detail = ConceptDetailResponse(
        id=test_id,
        title="Original Title",
        description="Original Description",
    )

    with pytest.raises(ValidationError):
        summary.title = "Mutated Title"  # type: ignore[misc]

    with pytest.raises(ValidationError):
        summary.id = uuid4()  # type: ignore[misc]

    with pytest.raises(ValidationError):
        del summary.title  # type: ignore[misc]

    with pytest.raises(ValidationError):
        detail.description = "Mutated Description"  # type: ignore[misc]

    with pytest.raises(ValidationError):
        detail.title = "Mutated Title"  # type: ignore[misc]

    with pytest.raises(ValidationError):
        detail.id = uuid4()  # type: ignore[misc]

    with pytest.raises(ValidationError):
        del detail.description  # type: ignore[misc]


@pytest.mark.parametrize(
    "forbidden_extra",
    [
        {"learner_state": "mastered"},
        {"owner_id": uuid4()},
        {"document_id": uuid4()},
        {"description": "unexpected description in summary"},
        {"extra_field": "CANARY_SECRET_EXTRA_VALUE_1"},
    ],
)
def test_concept_summary_response_rejects_extra_fields(
    forbidden_extra: dict[str, object],
) -> None:
    """Verify ConceptSummaryResponse rejects extra fields with extra='forbid'."""
    kwargs: dict[str, object] = {"id": uuid4(), "title": "Valid Title"}
    kwargs.update(forbidden_extra)

    with pytest.raises(ValidationError) as exc_info:
        ConceptSummaryResponse(**kwargs)

    errors = exc_info.value.errors()
    assert len(errors) >= 1
    assert any(err["type"] == "extra_forbidden" for err in errors)
    err_str = str(exc_info.value)
    assert "input_value=" not in err_str
    assert "CANARY_SECRET_EXTRA_VALUE_1" not in err_str


@pytest.mark.parametrize(
    "forbidden_extra",
    [
        {"learner_state": "in_progress"},
        {"owner_id": uuid4()},
        {"document_id": uuid4()},
        {"edge_ids": [uuid4()]},
        {"metadata": {"foo": "CANARY_SECRET_EXTRA_VALUE_2"}},
    ],
)
def test_concept_detail_response_rejects_extra_fields(
    forbidden_extra: dict[str, object],
) -> None:
    """Verify ConceptDetailResponse rejects extra fields with extra='forbid'."""
    kwargs: dict[str, object] = {
        "id": uuid4(),
        "title": "Valid Title",
        "description": "Valid Description",
    }
    kwargs.update(forbidden_extra)

    with pytest.raises(ValidationError) as exc_info:
        ConceptDetailResponse(**kwargs)

    errors = exc_info.value.errors()
    assert len(errors) >= 1
    assert any(err["type"] == "extra_forbidden" for err in errors)
    err_str = str(exc_info.value)
    assert "input_value=" not in err_str
    assert "CANARY_SECRET_EXTRA_VALUE_2" not in err_str


def test_no_unexpected_attribute_access_while_mapping() -> None:
    """Assert mapping functions only read explicit scalar fields and never read unmapped attributes."""
    test_id = uuid4()

    class TrappingConceptSummary(ConceptSummary):
        @property
        def learner_state(self) -> None:
            raise AssertionError("Unexpected access: learner_state should not be read")

        @property
        def owner_id(self) -> None:
            raise AssertionError("Unexpected access: owner_id should not be read")

        @property
        def document_id(self) -> None:
            raise AssertionError("Unexpected access: document_id should not be read")

        @property
        def description(self) -> None:
            raise AssertionError("Unexpected access: description should not be read")

    class TrappingConceptDetail(ConceptDetail):
        @property
        def learner_state(self) -> None:
            raise AssertionError("Unexpected access: learner_state should not be read")

        @property
        def owner_id(self) -> None:
            raise AssertionError("Unexpected access: owner_id should not be read")

        @property
        def document_id(self) -> None:
            raise AssertionError("Unexpected access: document_id should not be read")

    trapping_summary = TrappingConceptSummary(id=test_id, title="Trapping Summary")
    summary_dto = concept_summary_response(trapping_summary)
    assert summary_dto.id == test_id
    assert summary_dto.title == "Trapping Summary"

    trapping_detail = TrappingConceptDetail(
        id=test_id,
        title="Trapping Detail",
        description="Trapping Description",
    )
    detail_dto = concept_detail_response(trapping_detail)
    assert detail_dto.id == test_id
    assert detail_dto.title == "Trapping Detail"
    assert detail_dto.description == "Trapping Description"


@pytest.mark.parametrize(
    "description_val",
    [
        "",  # Empty description
        "Short plain text description",
        "Café au lait, naïve façade, résumé, élève (Latin-1 supplement / diacritics)",
        "グラフ理論 ノード エッジ 概念 (Japanese CJK)",
        "نظرية المخططات (Arabic script)",
        "Теория графов (Cyrillic script)",
        "∫ e^{iπ} + 1 = 0 ∧ ∀x ∈ ℝ, ∃y : y > x (Math symbols)",
        "🧠 📚 🚀 ⚡ 🔬 ✨ (Unicode Emoji)",
        "Multi-line\ndescription\nwith\r\nnewlines and \t tabs.",
    ],
)
def test_empty_and_unicode_descriptions_round_trip(description_val: str) -> None:
    """Verify empty and Unicode descriptions round trip identically through DTO and JSON serialization."""
    test_id = uuid4()
    test_title = "Unicode Concept — 概念: π ≈ 3.14159 🌟"

    projection = ConceptDetail(
        id=test_id,
        title=test_title,
        description=description_val,
    )

    dto = concept_detail_response(projection)
    assert dto.id == test_id
    assert dto.title == test_title
    assert dto.description == description_val

    # Python dump round-trip
    py_dump = dto.model_dump()
    assert py_dump["description"] == description_val
    assert py_dump["title"] == test_title

    # JSON dump round-trip
    json_str = dto.model_dump_json()
    parsed_json = json.loads(json_str)
    assert parsed_json["description"] == description_val
    assert parsed_json["title"] == test_title


# -----------------------------------------------------------------------------
# EdgeSummaryResponse & GraphTraversalResponse Projection & Mapping Tests
# -----------------------------------------------------------------------------


@pytest.mark.parametrize(
    "edge_type",
    [
        EdgeType.PREREQUISITE_OF,
        EdgeType.IMPLIES,
        EdgeType.DERIVED_FROM,
        EdgeType.GENERALIZES,
        EdgeType.ANALOGOUS_TO,
        EdgeType.APPLIED_IN,
    ],
)
def test_edge_summary_response_mapping_all_six_enum_values(
    edge_type: EdgeType,
) -> None:
    """Map real EdgeSummary repository projections with each accepted EdgeType enum value."""
    edge_id = uuid4()
    source_id = uuid4()
    target_id = uuid4()

    projection = EdgeSummary(
        id=edge_id,
        source_concept_id=source_id,
        target_concept_id=target_id,
        edge_type=edge_type,
    )

    dto = edge_summary_response(projection)

    assert isinstance(dto, EdgeSummaryResponse)
    assert dto.id == edge_id
    assert dto.source_concept_id == source_id
    assert dto.target_concept_id == target_id
    assert dto.edge_type == edge_type

    # Python dump preserves UUID instances and enum instance
    py_dump = dto.model_dump()
    assert py_dump == {
        "id": edge_id,
        "source_concept_id": source_id,
        "target_concept_id": target_id,
        "edge_type": edge_type,
    }
    assert isinstance(py_dump["id"], UUID)
    assert isinstance(py_dump["source_concept_id"], UUID)
    assert isinstance(py_dump["target_concept_id"], UUID)
    assert isinstance(py_dump["edge_type"], EdgeType)
    assert set(py_dump.keys()) == {
        "id",
        "source_concept_id",
        "target_concept_id",
        "edge_type",
    }

    # JSON dump serializes canonical UUID strings and enum value strings
    json_str = dto.model_dump_json()
    json_dump = json.loads(json_str)
    assert json_dump == {
        "id": str(edge_id),
        "source_concept_id": str(source_id),
        "target_concept_id": str(target_id),
        "edge_type": edge_type.value,
    }
    assert set(json_dump.keys()) == {
        "id",
        "source_concept_id",
        "target_concept_id",
        "edge_type",
    }

    # JSON round trip
    assert EdgeSummaryResponse.model_validate_json(json_str) == dto


def test_graph_traversal_response_mapping_preserves_node_and_edge_order() -> None:
    """Verify graph_traversal_response preserves order of multiple nodes and edges."""
    node_ids = [uuid4() for _ in range(3)]
    node_projections = [
        ConceptSummary(id=node_ids[0], title="Node Zero (Start)"),
        ConceptSummary(id=node_ids[1], title="Node One (Intermediate)"),
        ConceptSummary(id=node_ids[2], title="Node Two (Terminal)"),
    ]

    edge_ids = [uuid4() for _ in range(2)]
    edge_projections = [
        EdgeSummary(
            id=edge_ids[0],
            source_concept_id=node_ids[0],
            target_concept_id=node_ids[1],
            edge_type=EdgeType.PREREQUISITE_OF,
        ),
        EdgeSummary(
            id=edge_ids[1],
            source_concept_id=node_ids[1],
            target_concept_id=node_ids[2],
            edge_type=EdgeType.DERIVED_FROM,
        ),
    ]

    traversal_proj = TraversalResult(
        nodes=node_projections,
        edges=edge_projections,
        truncated=False,
    )

    dto = graph_traversal_response(traversal_proj)

    assert isinstance(dto, GraphTraversalResponse)
    assert isinstance(dto.nodes, tuple)
    assert isinstance(dto.edges, tuple)
    assert dto.truncated is False

    # Check node projections and ordering
    assert len(dto.nodes) == 3
    for i, node_dto in enumerate(dto.nodes):
        assert isinstance(node_dto, ConceptSummaryResponse)
        assert node_dto.id == node_ids[i]
        assert node_dto.title == node_projections[i].title

    # Check edge projections and ordering
    assert len(dto.edges) == 2
    for j, edge_dto in enumerate(dto.edges):
        assert isinstance(edge_dto, EdgeSummaryResponse)
        assert edge_dto.id == edge_ids[j]
        assert edge_dto.source_concept_id == edge_projections[j].source_concept_id
        assert edge_dto.target_concept_id == edge_projections[j].target_concept_id
        assert edge_dto.edge_type == edge_projections[j].edge_type

    # Python dump preserves nested tuples
    py_dump = dto.model_dump()
    assert isinstance(py_dump["nodes"], tuple)
    assert isinstance(py_dump["edges"], tuple)
    assert py_dump["truncated"] is False
    assert set(py_dump.keys()) == {"nodes", "edges", "truncated"}

    # JSON dump serializes tuples as ordered JSON arrays
    json_str = dto.model_dump_json()
    json_dump = json.loads(json_str)
    assert isinstance(json_dump["nodes"], list)
    assert isinstance(json_dump["edges"], list)
    assert json_dump["truncated"] is False
    assert set(json_dump.keys()) == {"nodes", "edges", "truncated"}

    assert json_dump["nodes"] == [
        {"id": str(node.id), "title": node.title} for node in node_projections
    ]
    assert [e["id"] for e in json_dump["edges"]] == [str(eid) for eid in edge_ids]
    assert [e["edge_type"] for e in json_dump["edges"]] == [
        EdgeType.PREREQUISITE_OF.value,
        EdgeType.DERIVED_FROM.value,
    ]

    # JSON round trip
    assert GraphTraversalResponse.model_validate_json(json_str) == dto


def test_graph_traversal_response_empty_result() -> None:
    """Verify empty traversal result maps to empty tuples and empty JSON arrays."""
    traversal_proj = TraversalResult(nodes=[], edges=[], truncated=False)

    dto = graph_traversal_response(traversal_proj)

    assert isinstance(dto, GraphTraversalResponse)
    assert dto.nodes == ()
    assert dto.edges == ()
    assert dto.truncated is False

    py_dump = dto.model_dump()
    assert py_dump == {"nodes": (), "edges": (), "truncated": False}

    json_str = dto.model_dump_json()
    json_dump = json.loads(json_str)
    assert json_dump == {"nodes": [], "edges": [], "truncated": False}

    # JSON round trip with empty arrays
    round_trip = GraphTraversalResponse.model_validate_json(json_str)
    assert round_trip == dto
    assert round_trip.nodes == ()
    assert round_trip.edges == ()


@pytest.mark.parametrize("truncated_flag", [True, False])
def test_graph_traversal_response_truncated_flag_preservation(
    truncated_flag: bool,
) -> None:
    """Verify graph_traversal_response preserves the exact truncated boolean flag."""
    traversal_proj = TraversalResult(nodes=[], edges=[], truncated=truncated_flag)
    dto = graph_traversal_response(traversal_proj)
    assert dto.truncated is truncated_flag

    py_dump = dto.model_dump()
    assert py_dump["truncated"] is truncated_flag

    json_str = dto.model_dump_json()
    json_dump = json.loads(json_str)
    assert json_dump["truncated"] is truncated_flag

    round_trip = GraphTraversalResponse.model_validate_json(json_str)
    assert round_trip.truncated is truncated_flag


def test_graph_traversal_tuple_snapshot_isolation_from_list_mutations() -> None:
    """Verify tuple snapshot in GraphTraversalResponse does not reflect subsequent list mutations."""
    n1 = ConceptSummary(id=uuid4(), title="Concept 1")
    n2 = ConceptSummary(id=uuid4(), title="Concept 2")
    e1 = EdgeSummary(
        id=uuid4(),
        source_concept_id=n1.id,
        target_concept_id=n2.id,
        edge_type=EdgeType.IMPLIES,
    )

    nodes_list = [n1, n2]
    edges_list = [e1]

    traversal_result = TraversalResult(
        nodes=nodes_list,
        edges=edges_list,
        truncated=False,
    )

    dto = graph_traversal_response(traversal_result)

    assert len(dto.nodes) == 2
    assert len(dto.edges) == 1

    # Mutate the original repository lists
    n3 = ConceptSummary(id=uuid4(), title="Concept 3 (Added Post-Mapping)")
    e2 = EdgeSummary(
        id=uuid4(),
        source_concept_id=n2.id,
        target_concept_id=n3.id,
        edge_type=EdgeType.GENERALIZES,
    )
    nodes_list.append(n3)
    edges_list.append(e2)
    nodes_list.pop(0)

    # Verify DTO snapshot is completely unaffected
    assert len(dto.nodes) == 2
    assert dto.nodes[0].id == n1.id
    assert dto.nodes[0].title == "Concept 1"
    assert dto.nodes[1].id == n2.id
    assert dto.nodes[1].title == "Concept 2"

    assert len(dto.edges) == 1
    assert dto.edges[0].id == e1.id

    assert isinstance(dto.nodes, tuple)
    assert isinstance(dto.edges, tuple)


@pytest.mark.parametrize(
    "invalid_kwargs",
    [
        # String UUIDs instead of UUID objects
        {
            "id": "36ba3532-1593-48cc-b2d9-7f22eb289684",
            "source_concept_id": uuid4(),
            "target_concept_id": uuid4(),
            "edge_type": EdgeType.PREREQUISITE_OF,
        },
        {
            "id": uuid4(),
            "source_concept_id": "36ba3532-1593-48cc-b2d9-7f22eb289684",
            "target_concept_id": uuid4(),
            "edge_type": EdgeType.PREREQUISITE_OF,
        },
        {
            "id": uuid4(),
            "source_concept_id": uuid4(),
            "target_concept_id": "36ba3532-1593-48cc-b2d9-7f22eb289684",
            "edge_type": EdgeType.PREREQUISITE_OF,
        },
        # String for EdgeType enum
        {
            "id": uuid4(),
            "source_concept_id": uuid4(),
            "target_concept_id": uuid4(),
            "edge_type": "prerequisite_of",
        },
        # Arbitrary string for EdgeType
        {
            "id": uuid4(),
            "source_concept_id": uuid4(),
            "target_concept_id": uuid4(),
            "edge_type": "invalid_edge_type",
        },
        # Integer for EdgeType
        {
            "id": uuid4(),
            "source_concept_id": uuid4(),
            "target_concept_id": uuid4(),
            "edge_type": 1,
        },
        # Integer for UUID
        {
            "id": 12345,
            "source_concept_id": uuid4(),
            "target_concept_id": uuid4(),
            "edge_type": EdgeType.PREREQUISITE_OF,
        },
        # None values
        {
            "id": None,
            "source_concept_id": uuid4(),
            "target_concept_id": uuid4(),
            "edge_type": EdgeType.PREREQUISITE_OF,
        },
        {
            "id": uuid4(),
            "source_concept_id": None,
            "target_concept_id": uuid4(),
            "edge_type": EdgeType.PREREQUISITE_OF,
        },
        {
            "id": uuid4(),
            "source_concept_id": uuid4(),
            "target_concept_id": None,
            "edge_type": EdgeType.PREREQUISITE_OF,
        },
        {
            "id": uuid4(),
            "source_concept_id": uuid4(),
            "target_concept_id": uuid4(),
            "edge_type": None,
        },
    ],
)
def test_edge_summary_response_strict_python_validation(
    invalid_kwargs: dict[str, object],
) -> None:
    """Verify strict type validation for EdgeSummaryResponse in Python mode."""
    with pytest.raises(ValidationError):
        EdgeSummaryResponse(**invalid_kwargs)


@pytest.mark.parametrize(
    "invalid_kwargs",
    [
        # List instead of tuple for nodes
        {
            "nodes": [ConceptSummaryResponse(id=uuid4(), title="Node")],
            "edges": (),
            "truncated": False,
        },
        # List instead of tuple for edges
        {
            "nodes": (),
            "edges": [
                EdgeSummaryResponse(
                    id=uuid4(),
                    source_concept_id=uuid4(),
                    target_concept_id=uuid4(),
                    edge_type=EdgeType.PREREQUISITE_OF,
                )
            ],
            "truncated": False,
        },
        # Integer 1 for boolean truncated
        {"nodes": (), "edges": (), "truncated": 1},
        # Integer 0 for boolean truncated
        {"nodes": (), "edges": (), "truncated": 0},
        # String for boolean truncated
        {"nodes": (), "edges": (), "truncated": "false"},
        # None for truncated
        {"nodes": (), "edges": (), "truncated": None},
        # None for nodes / edges
        {"nodes": None, "edges": (), "truncated": False},
        {"nodes": (), "edges": None, "truncated": False},
        # Elements of incorrect type in nodes tuple
        {
            "nodes": ("not_a_node_dto",),
            "edges": (),
            "truncated": False,
        },
        # Elements of incorrect type in edges tuple
        {
            "nodes": (),
            "edges": ("not_an_edge_dto",),
            "truncated": False,
        },
    ],
)
def test_graph_traversal_response_strict_python_validation(
    invalid_kwargs: dict[str, object],
) -> None:
    """Verify strict type validation for GraphTraversalResponse in Python mode."""
    with pytest.raises(ValidationError):
        GraphTraversalResponse(**invalid_kwargs)


def test_edge_and_traversal_models_are_frozen_and_reject_mutation() -> None:
    """Verify EdgeSummaryResponse and GraphTraversalResponse are frozen and reject mutation."""
    edge = EdgeSummaryResponse(
        id=uuid4(),
        source_concept_id=uuid4(),
        target_concept_id=uuid4(),
        edge_type=EdgeType.PREREQUISITE_OF,
    )

    with pytest.raises(ValidationError):
        edge.id = uuid4()  # type: ignore[misc]

    with pytest.raises(ValidationError):
        edge.source_concept_id = uuid4()  # type: ignore[misc]

    with pytest.raises(ValidationError):
        edge.target_concept_id = uuid4()  # type: ignore[misc]

    with pytest.raises(ValidationError):
        edge.edge_type = EdgeType.IMPLIES  # type: ignore[misc]

    with pytest.raises(ValidationError):
        del edge.edge_type  # type: ignore[misc]

    traversal = GraphTraversalResponse(
        nodes=(),
        edges=(),
        truncated=False,
    )

    with pytest.raises(ValidationError):
        traversal.nodes = ()  # type: ignore[misc]

    with pytest.raises(ValidationError):
        traversal.edges = ()  # type: ignore[misc]

    with pytest.raises(ValidationError):
        traversal.truncated = True  # type: ignore[misc]

    with pytest.raises(ValidationError):
        del traversal.truncated  # type: ignore[misc]


@pytest.mark.parametrize(
    "forbidden_extra",
    [
        {"description": "edges have no descriptions"},
        {"owner_id": uuid4()},
        {"weight": 1.0},
        {"learner_state": "in_progress"},
        {"extra_field": "CANARY_SECRET_EDGE_EXTRA_1"},
    ],
)
def test_edge_summary_response_rejects_extra_fields_python(
    forbidden_extra: dict[str, object],
) -> None:
    """Verify EdgeSummaryResponse rejects extra fields in Python mode."""
    kwargs: dict[str, object] = {
        "id": uuid4(),
        "source_concept_id": uuid4(),
        "target_concept_id": uuid4(),
        "edge_type": EdgeType.PREREQUISITE_OF,
    }
    kwargs.update(forbidden_extra)

    with pytest.raises(ValidationError) as exc_info:
        EdgeSummaryResponse(**kwargs)

    errors = exc_info.value.errors()
    assert len(errors) >= 1
    assert any(err["type"] == "extra_forbidden" for err in errors)
    err_str = str(exc_info.value)
    assert "input_value=" not in err_str
    assert "CANARY_SECRET_EDGE_EXTRA_1" not in err_str


def test_edge_summary_response_rejects_extra_fields_json() -> None:
    """Verify EdgeSummaryResponse rejects extra fields in JSON parsing."""
    raw_json = json.dumps(
        {
            "id": str(uuid4()),
            "source_concept_id": str(uuid4()),
            "target_concept_id": str(uuid4()),
            "edge_type": EdgeType.IMPLIES.value,
            "unexpected_extra_field": "CANARY_SECRET_EDGE_JSON_EXTRA",
        }
    )

    with pytest.raises(ValidationError) as exc_info:
        EdgeSummaryResponse.model_validate_json(raw_json)

    errors = exc_info.value.errors()
    assert any(err["type"] == "extra_forbidden" for err in errors)
    err_str = str(exc_info.value)
    assert "CANARY_SECRET_EDGE_JSON_EXTRA" not in err_str


@pytest.mark.parametrize(
    "forbidden_extra",
    [
        {"depth": 3},
        {"owner_id": uuid4()},
        {"start_concept_id": uuid4()},
        {"learner_summary": {"mastered": 5}},
        {"extra_field": "CANARY_SECRET_TRAVERSAL_EXTRA_1"},
    ],
)
def test_graph_traversal_response_rejects_extra_fields_python(
    forbidden_extra: dict[str, object],
) -> None:
    """Verify GraphTraversalResponse rejects extra fields in Python mode."""
    kwargs: dict[str, object] = {
        "nodes": (),
        "edges": (),
        "truncated": False,
    }
    kwargs.update(forbidden_extra)

    with pytest.raises(ValidationError) as exc_info:
        GraphTraversalResponse(**kwargs)

    errors = exc_info.value.errors()
    assert len(errors) >= 1
    assert any(err["type"] == "extra_forbidden" for err in errors)
    err_str = str(exc_info.value)
    assert "input_value=" not in err_str
    assert "CANARY_SECRET_TRAVERSAL_EXTRA_1" not in err_str


def test_graph_traversal_response_rejects_extra_fields_json() -> None:
    """Verify GraphTraversalResponse rejects top-level extra fields in JSON."""
    raw_json = json.dumps(
        {
            "nodes": [],
            "edges": [],
            "truncated": False,
            "unexpected_top_level": "CANARY_SECRET_TRAVERSAL_JSON_EXTRA",
        }
    )

    with pytest.raises(ValidationError) as exc_info:
        GraphTraversalResponse.model_validate_json(raw_json)

    errors = exc_info.value.errors()
    assert any(err["type"] == "extra_forbidden" for err in errors)
    err_str = str(exc_info.value)
    assert "CANARY_SECRET_TRAVERSAL_JSON_EXTRA" not in err_str


def test_graph_traversal_response_rejects_node_description_in_json() -> None:
    """Verify nested node with description is rejected because ConceptSummaryResponse forbids extra fields."""
    raw_json = json.dumps(
        {
            "nodes": [
                {
                    "id": str(uuid4()),
                    "title": "Node with description",
                    "description": "Leaked or unexpected concept description",
                }
            ],
            "edges": [],
            "truncated": False,
        }
    )

    with pytest.raises(ValidationError) as exc_info:
        GraphTraversalResponse.model_validate_json(raw_json)

    errors = exc_info.value.errors()
    assert any(err["type"] == "extra_forbidden" for err in errors)


def test_edge_and_traversal_mapper_no_unexpected_attribute_access() -> None:
    """Assert edge and traversal mappers only read explicit scalar fields and never read unmapped attributes."""
    edge_id = uuid4()
    source_id = uuid4()
    target_id = uuid4()

    class TrappingEdgeSummary(EdgeSummary):
        @property
        def owner_id(self) -> None:
            raise AssertionError("Unexpected access: owner_id should not be read on EdgeSummary")

        @property
        def created_at(self) -> None:
            raise AssertionError("Unexpected access: created_at should not be read on EdgeSummary")

        @property
        def description(self) -> None:
            raise AssertionError("Unexpected access: description should not be read on EdgeSummary")

        @property
        def weight(self) -> None:
            raise AssertionError("Unexpected access: weight should not be read on EdgeSummary")

        @property
        def learner_state(self) -> None:
            raise AssertionError("Unexpected access: learner_state should not be read on EdgeSummary")

    class TrappingTraversalResult(TraversalResult):
        @property
        def owner_id(self) -> None:
            raise AssertionError("Unexpected access: owner_id should not be read on TraversalResult")

        @property
        def depth(self) -> None:
            raise AssertionError("Unexpected access: depth should not be read on TraversalResult")

        @property
        def visited_nodes(self) -> None:
            raise AssertionError("Unexpected access: visited_nodes should not be read on TraversalResult")

        @property
        def graph_id(self) -> None:
            raise AssertionError("Unexpected access: graph_id should not be read on TraversalResult")

    trapping_edge = TrappingEdgeSummary(
        id=edge_id,
        source_concept_id=source_id,
        target_concept_id=target_id,
        edge_type=EdgeType.APPLIED_IN,
    )
    edge_dto = edge_summary_response(trapping_edge)
    assert edge_dto.id == edge_id
    assert edge_dto.source_concept_id == source_id
    assert edge_dto.target_concept_id == target_id
    assert edge_dto.edge_type == EdgeType.APPLIED_IN

    trapping_traversal = TrappingTraversalResult(
        nodes=[],
        edges=[],
        truncated=False,
    )
    traversal_dto = graph_traversal_response(trapping_traversal)
    assert traversal_dto.nodes == ()
    assert traversal_dto.edges == ()
    assert traversal_dto.truncated is False


def test_edge_and_traversal_json_schema_properties_and_required_sets() -> None:
    """Assert exact JSON Schema property and required sets for EdgeSummaryResponse and GraphTraversalResponse."""
    edge_schema = EdgeSummaryResponse.model_json_schema()
    assert edge_schema["type"] == "object"
    assert edge_schema.get("additionalProperties") is False
    assert set(edge_schema["required"]) == {
        "id",
        "source_concept_id",
        "target_concept_id",
        "edge_type",
    }
    assert set(edge_schema["properties"].keys()) == {
        "id",
        "source_concept_id",
        "target_concept_id",
        "edge_type",
    }
    assert edge_schema["properties"]["id"]["type"] == "string"
    assert edge_schema["properties"]["id"]["format"] == "uuid"
    assert edge_schema["properties"]["source_concept_id"]["type"] == "string"
    assert edge_schema["properties"]["source_concept_id"]["format"] == "uuid"
    assert edge_schema["properties"]["target_concept_id"]["type"] == "string"
    assert edge_schema["properties"]["target_concept_id"]["format"] == "uuid"

    traversal_schema = GraphTraversalResponse.model_json_schema()
    assert traversal_schema["type"] == "object"
    assert traversal_schema.get("additionalProperties") is False
    assert set(traversal_schema["required"]) == {"nodes", "edges", "truncated"}
    assert set(traversal_schema["properties"].keys()) == {"nodes", "edges", "truncated"}
    assert traversal_schema["properties"]["nodes"]["type"] == "array"
    assert traversal_schema["properties"]["edges"]["type"] == "array"
    assert traversal_schema["properties"]["truncated"]["type"] == "boolean"
