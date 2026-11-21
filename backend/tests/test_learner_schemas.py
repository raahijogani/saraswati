"""Behavior and wire shape of the standalone learner response models."""

from uuid import uuid4

import pytest
from pydantic import ValidationError

from saraswati_api.learner_schemas import (
    LearnerDimensionResponse,
    LearnerDimensionsResponse,
    LearnerQualitativeResponse,
)
from saraswati_db.models import LEARNER_DIMENSIONS


@pytest.fixture
def payload() -> dict:
    return {
        "concept_id": uuid4(),
        "dimensions": {
            name: {"state": "unknown", "description": None} for name in LEARNER_DIMENSIONS
        },
    }


def test_exact_json_round_trip_preserves_all_states_and_text(payload):
    payload["dimensions"]["recognition"] = {
        "state": "assessed", "description": "  Explains <limits>\nwith an example.  ",
    }
    payload["dimensions"]["formal_derivation"] = {"state": "not_applicable", "description": ""}
    response = LearnerQualitativeResponse.model_validate(payload)
    expected = {**payload, "concept_id": str(payload["concept_id"])}
    assert response.model_dump(mode="json") == expected
    assert tuple(response.model_dump(mode="json")["dimensions"]) == LEARNER_DIMENSIONS
    assert LearnerQualitativeResponse.model_validate_json(response.model_dump_json()) == response


@pytest.mark.parametrize("dimension", [
    {"state": "private invalid state", "description": None},
    {"state": True, "description": None},
    {"state": "unknown", "description": 42},
    {"state": "unknown", "description": b"text"},
    {"state": "assessed", "description": None},
    {"state": "assessed", "description": ""},
    {"state": "assessed", "description": " \t\n"},
])
def test_invalid_dimension_values_fail_without_raw_input_in_error_string(dimension):
    with pytest.raises(ValidationError) as error:
        LearnerDimensionResponse.model_validate(dimension)
    assert "private invalid state" not in str(error.value)
    if dimension["state"] == "assessed":
        assert "An assessed dimension requires a nonblank description." in str(error.value)


@pytest.mark.parametrize("path,required,extra", [
    ((), "concept_id", "notes"),
    (("dimensions",), "retention", "extra_dimension"),
    (("dimensions", "recognition"), "description", "evidence"),
])
@pytest.mark.parametrize("missing", [True, False])
def test_required_and_forbidden_keys_at_every_level(payload, path, required, extra, missing):
    target = payload
    for key in path:
        target = target[key]
    if missing:
        del target[required]
        kind, loc = "missing", required
    else:
        target[extra] = []
        kind, loc = "extra_forbidden", extra
    with pytest.raises(ValidationError) as error:
        LearnerQualitativeResponse.model_validate(payload)
    [(actual_kind, actual_loc)] = [(e["type"], e["loc"]) for e in error.value.errors()]
    assert (actual_kind, actual_loc) == (kind, (*path, loc))


def test_python_uuid_is_strict_and_response_is_frozen(payload):
    with pytest.raises(ValidationError):
        LearnerQualitativeResponse.model_validate({**payload, "concept_id": str(payload["concept_id"])})
    response = LearnerQualitativeResponse.model_validate(payload)
    for model, field in ((response, "concept_id"), (response.dimensions, "recognition"),
                         (response.dimensions.recognition, "description")):
        with pytest.raises(ValidationError, match="Instance is frozen"):
            setattr(model, field, None)


def test_json_schema_required_properties_and_nullable_description():
    response = LearnerQualitativeResponse.model_json_schema()
    dimensions = LearnerDimensionsResponse.model_json_schema()
    dimension = LearnerDimensionResponse.model_json_schema()
    for schema, fields in ((response, ("concept_id", "dimensions")),
                           (dimensions, LEARNER_DIMENSIONS),
                           (dimension, ("state", "description"))):
        assert tuple(schema["required"]) == fields
        assert schema["additionalProperties"] is False
    assert response["properties"]["concept_id"]["format"] == "uuid"
    assert dimension["properties"]["state"]["enum"] == ["unknown", "not_applicable", "assessed"]
    assert {branch["type"] for branch in dimension["properties"]["description"]["anyOf"]} == {"string", "null"}
