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
    concept_detail_response,
    concept_summary_response,
)
from saraswati_db.graph_repository import ConceptDetail, ConceptSummary


def test_public_api_exports() -> None:
    """Verify that graph_schemas defines the expected public API exports."""
    import saraswati_api.graph_schemas as module

    expected = {
        "ConceptDetailResponse",
        "ConceptSummaryResponse",
        "concept_detail_response",
        "concept_summary_response",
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


def test_config_dict_settings_and_inheritance() -> None:
    """Verify both models enforce the required ConfigDict settings inherited from summary."""
    for model_cls in (ConceptSummaryResponse, ConceptDetailResponse):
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
    # Create large 64 KiB description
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

    # Summary JSON payload is lightweight (~under 100 bytes)
    assert len(summary_json) < 150
    # Detail JSON payload contains full description (> 60,000 bytes)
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
    """Verify both models are frozen and reject attribute reassignment or deletion."""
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
    # Verify input_value is hidden from string error representation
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
    # Verify input_value is hidden from string error representation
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
