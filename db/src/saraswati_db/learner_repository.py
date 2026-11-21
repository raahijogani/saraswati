"""Learner state repository and domain access component.

Implements five-dimensional learner state management with lock serialization,
qualitative observations, and evidence tracking.
"""

from __future__ import annotations

import copy
import math
import uuid
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any, Optional, Sequence

from sqlalchemy import and_, select
from sqlalchemy.orm import Session

from saraswati_db.models import (
    Concept,
    LearnerState,
    LEARNER_DIMENSIONS,
)

__all__ = [
    "LearnerRepository",
    "LearnerSnapshot",
    "Evidence",
    "LearnerNotFoundError",
    "LearnerValidationError",
    "LearnerDimensionSummary",
    "LearnerQualitativeSummary",
]

VALID_STATES = frozenset({"unknown", "not_applicable", "assessed"})
VALID_EVIDENCE_KINDS = frozenset(
    {"learner_response", "assessment", "document", "search", "observation"}
)

ALLOWED_DIMENSION_KEYS = frozenset(
    {"state", "description", "evidence", "last_assessed_at", "confidence", "uncertainty"}
)
REQUIRED_DIMENSION_KEYS = frozenset(
    {"state", "description", "evidence", "last_assessed_at"}
)

ALLOWED_HISTORY_KEYS = frozenset(
    {"id", "dimension", "state", "description", "confidence", "uncertainty", "evidence", "observed_at"}
)
REQUIRED_HISTORY_KEYS = frozenset(
    {"id", "dimension", "state", "description", "evidence", "observed_at"}
)

ALLOWED_EVIDENCE_KEYS = frozenset(
    {"kind", "reasoning", "source_ref", "quote"}
)

MAX_NEW_EVIDENCE = 100
MAX_TEXT_LEN = 65536
MAX_UNCERTAINTY_LEN = 4096


class LearnerNotFoundError(Exception):
    """Raised when a concept is missing or inaccessible to the owner."""
    pass


class LearnerValidationError(Exception):
    """Raised when domain constraints or data validation rules are violated."""
    pass


@dataclass(frozen=True)
class Evidence:
    """Qualitative evidence item supporting an observation.

    Note on trust: source_ref remains an opaque, unverified caller reference.
    The repository performs no source trust inference or verification on this reference.
    """
    kind: str
    reasoning: str
    source_ref: Optional[str] = None
    quote: Optional[str] = None


@dataclass(frozen=True)
class LearnerSnapshot:
    """Detached snapshot; nested JSON is copied rather than deeply immutable."""
    concept_id: uuid.UUID
    dimensions: dict[str, dict[str, Any]]
    notes: Optional[str]
    history: list[dict[str, Any]]
    updated_at: Optional[datetime]


@dataclass(frozen=True, slots=True)
class LearnerDimensionSummary:
    """Frozen qualitative summary for a single learner dimension."""
    dimension: str
    state: str
    description: Optional[str] = None


@dataclass(frozen=True, slots=True)
class LearnerQualitativeSummary:
    """Frozen qualitative summary of all dimensions for an owned concept."""
    concept_id: uuid.UUID
    dimensions: tuple[LearnerDimensionSummary, ...]


def _make_default_dimensions() -> dict[str, dict[str, Any]]:
    """Return default scaffold for five-dimensional learner state."""
    return {
        dim: {
            "state": "unknown",
            "description": None,
            "evidence": [],
            "last_assessed_at": None,
            "confidence": None,
            "uncertainty": None,
        }
        for dim in LEARNER_DIMENSIONS
    }


def _validate_confidence_score(confidence: Any, context_desc: str = "Confidence") -> Optional[float]:
    """Validate numerical confidence score safely without overflow."""
    if confidence is None:
        return None
    if isinstance(confidence, bool):
        raise LearnerValidationError(f"{context_desc} cannot be boolean")
    if not isinstance(confidence, (int, float)):
        raise LearnerValidationError(f"{context_desc} must be a number between 0.0 and 1.0")

    if isinstance(confidence, int):
        if not (0 <= confidence <= 1):
            raise LearnerValidationError(f"{context_desc} must be between 0.0 and 1.0")
        return float(confidence)

    if math.isnan(confidence) or math.isinf(confidence):
        raise LearnerValidationError(f"{context_desc} must be a finite number")
    if not (0.0 <= confidence <= 1.0):
        raise LearnerValidationError(f"{context_desc} must be between 0.0 and 1.0")
    return float(confidence)


def _validate_confidence(confidence: Any, state: str) -> Optional[float]:
    """Validate optional confidence score."""
    val = _validate_confidence_score(confidence, "Confidence")
    if val is not None and state in ("unknown", "not_applicable"):
        raise LearnerValidationError(
            f"Confidence cannot be associated with state '{state}'"
        )
    return val


def _validate_description(description: Any, state: str) -> Optional[str]:
    """Validate qualitative description."""
    if description is None:
        if state == "assessed":
            raise LearnerValidationError("Assessed state requires a qualitative description")
        return None
    if isinstance(description, bool) or not isinstance(description, str):
        raise LearnerValidationError("Description must be a string")
    if len(description) > MAX_TEXT_LEN:
        raise LearnerValidationError(f"Description exceeds maximum length of {MAX_TEXT_LEN}")
    if state == "assessed" and not description.strip():
        raise LearnerValidationError("Assessed state requires a non-empty qualitative description")
    return description


def _validate_uncertainty(uncertainty: Any) -> Optional[str]:
    """Validate optional uncertainty notes."""
    if uncertainty is None:
        return None
    if isinstance(uncertainty, bool) or not isinstance(uncertainty, str):
        raise LearnerValidationError("Uncertainty must be a string")
    if len(uncertainty) > MAX_UNCERTAINTY_LEN:
        raise LearnerValidationError(f"Uncertainty exceeds maximum length of {MAX_UNCERTAINTY_LEN}")
    return uncertainty


def _validate_observed_at(observed_at: Optional[datetime]) -> datetime:
    """Validate and return UTC timezone-aware timestamp."""
    if observed_at is None:
        return datetime.now(timezone.utc)
    if not isinstance(observed_at, datetime):
        raise LearnerValidationError("observed_at must be a datetime instance")
    if observed_at.tzinfo is None or observed_at.tzinfo.utcoffset(observed_at) is None:
        raise LearnerValidationError("observed_at must be timezone-aware")
    return observed_at.astimezone(timezone.utc)


def _validate_and_normalize_evidence(evidence_seq: Any) -> list[dict[str, Any]]:
    """Validate and normalize new incoming evidence items.

    Enforces <= MAX_NEW_EVIDENCE items without eagerly materializing unbounded iterables.
    """
    if isinstance(evidence_seq, (str, bytes, dict)):
        raise LearnerValidationError("Evidence must be a sequence of evidence items")

    if isinstance(evidence_seq, (list, tuple)):
        if len(evidence_seq) > MAX_NEW_EVIDENCE:
            raise LearnerValidationError(
                f"Cannot add more than {MAX_NEW_EVIDENCE} evidence items per observation"
            )
        items = list(evidence_seq)
    else:
        try:
            iterator = iter(evidence_seq)
        except TypeError:
            raise LearnerValidationError("Evidence must be an iterable sequence")

        items = []
        for item in iterator:
            items.append(item)
            if len(items) > MAX_NEW_EVIDENCE:
                raise LearnerValidationError(
                    f"Cannot add more than {MAX_NEW_EVIDENCE} evidence items per observation"
                )

    normalized: list[dict[str, Any]] = []
    for item in items:
        if isinstance(item, Evidence):
            kind = item.kind
            reasoning = item.reasoning
            source_ref = item.source_ref
            quote = item.quote
        elif isinstance(item, dict):
            if not set(item.keys()).issubset(ALLOWED_EVIDENCE_KEYS):
                raise LearnerValidationError("Evidence dict contains unknown keys")
            if "kind" not in item or "reasoning" not in item:
                raise LearnerValidationError("Evidence dict missing required fields")
            kind = item["kind"]
            reasoning = item["reasoning"]
            source_ref = item.get("source_ref")
            quote = item.get("quote")
        else:
            raise LearnerValidationError("Evidence item must be an Evidence instance or dict")

        if not isinstance(kind, str) or kind not in VALID_EVIDENCE_KINDS:
            raise LearnerValidationError("Invalid evidence kind")

        if isinstance(reasoning, bool) or not isinstance(reasoning, str) or not reasoning.strip():
            raise LearnerValidationError("Evidence reasoning must be a non-empty string")
        if len(reasoning) > MAX_TEXT_LEN:
            raise LearnerValidationError(f"Evidence reasoning exceeds maximum length of {MAX_TEXT_LEN}")

        if source_ref is not None:
            if isinstance(source_ref, bool) or not isinstance(source_ref, str):
                raise LearnerValidationError("Evidence source_ref must be a string or None")
            if len(source_ref) > MAX_TEXT_LEN:
                raise LearnerValidationError(f"Evidence source_ref exceeds maximum length of {MAX_TEXT_LEN}")

        if quote is not None:
            if isinstance(quote, bool) or not isinstance(quote, str):
                raise LearnerValidationError("Evidence quote must be a string or None")
            if len(quote) > MAX_TEXT_LEN:
                raise LearnerValidationError(f"Evidence quote exceeds maximum length of {MAX_TEXT_LEN}")

        normalized.append({
            "kind": kind,
            "reasoning": reasoning,
            "source_ref": source_ref,
            "quote": quote,
        })

    return normalized


def _validate_stored_evidence_item(item: Any, location_desc: str) -> dict[str, Any]:
    """Validate a stored evidence item from the database.

    Does not impose new-request length caps or count caps on legacy stored evidence.
    """
    if isinstance(item, bool) or not isinstance(item, dict):
        raise LearnerValidationError(f"Invalid evidence item in {location_desc}")

    if not set(item.keys()).issubset(ALLOWED_EVIDENCE_KEYS):
        raise LearnerValidationError(f"Evidence item contains unknown keys in {location_desc}")

    if "kind" not in item or "reasoning" not in item:
        raise LearnerValidationError(f"Evidence item missing required fields in {location_desc}")

    kind = item["kind"]
    if not isinstance(kind, str) or kind not in VALID_EVIDENCE_KINDS:
        raise LearnerValidationError(f"Invalid evidence kind in {location_desc}")

    reasoning = item["reasoning"]
    if isinstance(reasoning, bool) or not isinstance(reasoning, str) or not reasoning.strip():
        raise LearnerValidationError(f"Invalid evidence reasoning in {location_desc}")

    source_ref = item.get("source_ref")
    if source_ref is not None and (isinstance(source_ref, bool) or not isinstance(source_ref, str)):
        raise LearnerValidationError(f"Invalid evidence source_ref in {location_desc}")

    quote = item.get("quote")
    if quote is not None and (isinstance(quote, bool) or not isinstance(quote, str)):
        raise LearnerValidationError(f"Invalid evidence quote in {location_desc}")

    return {
        "kind": kind,
        "reasoning": reasoning,
        "source_ref": source_ref,
        "quote": quote,
    }


def _normalize_stored_dimensions(dimensions: Any) -> dict[str, dict[str, Any]]:
    """Validate and normalize dimensions loaded from the database.

    Rejects unsupported keys with LearnerValidationError before any mutation.
    Validates types and shapes without raw values in error messages.
    """
    if not isinstance(dimensions, dict):
        raise LearnerValidationError("Stored dimensions must be an object")

    if set(dimensions.keys()) != set(LEARNER_DIMENSIONS):
        raise LearnerValidationError("Stored dimensions missing required keys or contains extra keys")

    normalized: dict[str, dict[str, Any]] = {}
    for dim in LEARNER_DIMENSIONS:
        dim_data = dimensions[dim]
        if not isinstance(dim_data, dict):
            raise LearnerValidationError(f"Stored dimension '{dim}' must be an object")

        if not set(dim_data.keys()).issubset(ALLOWED_DIMENSION_KEYS):
            raise LearnerValidationError(f"Stored dimension '{dim}' contains unsupported keys")

        if not REQUIRED_DIMENSION_KEYS.issubset(dim_data.keys()):
            raise LearnerValidationError(f"Stored dimension '{dim}' missing required fields")

        state = dim_data["state"]
        if not isinstance(state, str) or state not in VALID_STATES:
            raise LearnerValidationError(f"Invalid state in stored dimension '{dim}'")

        description = dim_data["description"]
        if state == "assessed":
            if description is None or isinstance(description, bool) or not isinstance(description, str) or not description.strip():
                raise LearnerValidationError(f"Assessed state in stored dimension '{dim}' requires a non-empty description")
        else:
            if description is not None and (isinstance(description, bool) or not isinstance(description, str)):
                raise LearnerValidationError(f"Invalid description in stored dimension '{dim}'")

        evidence = dim_data["evidence"]
        if not isinstance(evidence, list):
            raise LearnerValidationError(f"Invalid evidence list in stored dimension '{dim}'")

        norm_evidence: list[dict[str, Any]] = []
        for ev_item in evidence:
            norm_evidence.append(_validate_stored_evidence_item(ev_item, f"stored dimension '{dim}'"))

        if state == "assessed" and len(norm_evidence) < 1:
            raise LearnerValidationError(f"Assessed state in stored dimension '{dim}' requires at least one evidence item")

        last_assessed_at = dim_data["last_assessed_at"]
        if last_assessed_at is not None:
            if isinstance(last_assessed_at, bool) or not isinstance(last_assessed_at, str):
                raise LearnerValidationError(f"Invalid last_assessed_at in stored dimension '{dim}'")
            try:
                dt = datetime.fromisoformat(last_assessed_at)
            except (ValueError, TypeError):
                raise LearnerValidationError(f"Invalid last_assessed_at in stored dimension '{dim}'")
            if dt.tzinfo is None or dt.tzinfo.utcoffset(dt) is None:
                raise LearnerValidationError(f"Invalid last_assessed_at timezone in stored dimension '{dim}'")

        # Support scaffold records lacking optional confidence/uncertainty by defaulting to None
        confidence = dim_data.get("confidence")
        if confidence is not None:
            if isinstance(confidence, bool) or not isinstance(confidence, (int, float)):
                raise LearnerValidationError(f"Invalid confidence in stored dimension '{dim}'")
            if isinstance(confidence, int):
                if not (0 <= confidence <= 1):
                    raise LearnerValidationError(f"Invalid confidence range in stored dimension '{dim}'")
                confidence = float(confidence)
            elif isinstance(confidence, float):
                if math.isnan(confidence) or math.isinf(confidence) or not (0.0 <= confidence <= 1.0):
                    raise LearnerValidationError(f"Invalid confidence range in stored dimension '{dim}'")
                confidence = float(confidence)
            if state in ("unknown", "not_applicable"):
                raise LearnerValidationError(f"Confidence not allowed for stored state '{state}'")

        uncertainty = dim_data.get("uncertainty")
        if uncertainty is not None and (isinstance(uncertainty, bool) or not isinstance(uncertainty, str)):
            raise LearnerValidationError(f"Invalid uncertainty in stored dimension '{dim}'")

        normalized[dim] = {
            "state": state,
            "description": description,
            "evidence": norm_evidence,
            "last_assessed_at": last_assessed_at,
            "confidence": confidence,
            "uncertainty": uncertainty,
        }

    return normalized


def _normalize_stored_history(history: Any) -> list[dict[str, Any]]:
    """Validate and normalize history entries loaded from the database.

    Validates emitted observation record shape and ensures historical data is not silently discarded.
    """
    if not isinstance(history, list):
        raise LearnerValidationError("Stored history must be a list")

    normalized_hist: list[dict[str, Any]] = []
    for entry in history:
        if not isinstance(entry, dict):
            raise LearnerValidationError("Stored history entry must be an object")

        if not set(entry.keys()).issubset(ALLOWED_HISTORY_KEYS):
            raise LearnerValidationError("Stored history entry contains unsupported keys")

        if not REQUIRED_HISTORY_KEYS.issubset(entry.keys()):
            raise LearnerValidationError("Stored history entry missing required fields")

        h_id = entry["id"]
        if isinstance(h_id, bool) or not isinstance(h_id, (str, uuid.UUID)):
            raise LearnerValidationError("Invalid id in stored history entry")
        try:
            uuid.UUID(str(h_id))
        except (ValueError, TypeError, AttributeError):
            raise LearnerValidationError("Invalid id in stored history entry")

        h_dim = entry["dimension"]
        if not isinstance(h_dim, str) or h_dim not in LEARNER_DIMENSIONS:
            raise LearnerValidationError("Invalid dimension in stored history entry")

        h_state = entry["state"]
        if not isinstance(h_state, str) or h_state not in VALID_STATES:
            raise LearnerValidationError("Invalid state in stored history entry")

        h_desc = entry["description"]
        if h_state == "assessed":
            if h_desc is None or isinstance(h_desc, bool) or not isinstance(h_desc, str) or not h_desc.strip():
                raise LearnerValidationError("Assessed state in history requires a non-empty description")
        else:
            if h_desc is not None and (isinstance(h_desc, bool) or not isinstance(h_desc, str)):
                raise LearnerValidationError("Invalid description in stored history entry")

        h_ev = entry["evidence"]
        if not isinstance(h_ev, list):
            raise LearnerValidationError("Invalid evidence in stored history entry")

        norm_ev: list[dict[str, Any]] = []
        for ev_item in h_ev:
            norm_ev.append(_validate_stored_evidence_item(ev_item, "stored history entry"))

        h_conf = entry.get("confidence")
        if h_conf is not None:
            if isinstance(h_conf, bool) or not isinstance(h_conf, (int, float)):
                raise LearnerValidationError("Invalid confidence in stored history entry")
            if isinstance(h_conf, int):
                if not (0 <= h_conf <= 1):
                    raise LearnerValidationError("Invalid confidence range in stored history entry")
                h_conf = float(h_conf)
            elif isinstance(h_conf, float):
                if math.isnan(h_conf) or math.isinf(h_conf) or not (0.0 <= h_conf <= 1.0):
                    raise LearnerValidationError("Invalid confidence range in stored history entry")
                h_conf = float(h_conf)
            if h_state in ("unknown", "not_applicable"):
                raise LearnerValidationError(f"Confidence not allowed for stored history state '{h_state}'")

        h_unc = entry.get("uncertainty")
        if h_unc is not None and (isinstance(h_unc, bool) or not isinstance(h_unc, str)):
            raise LearnerValidationError("Invalid uncertainty in stored history entry")

        h_obs = entry["observed_at"]
        if isinstance(h_obs, bool) or not isinstance(h_obs, str):
            raise LearnerValidationError("Invalid observed_at in stored history entry")
        try:
            obs_dt = datetime.fromisoformat(h_obs)
        except (ValueError, TypeError):
            raise LearnerValidationError("Invalid observed_at in stored history entry")
        if obs_dt.tzinfo is None or obs_dt.tzinfo.utcoffset(obs_dt) is None:
            raise LearnerValidationError("Invalid observed_at timezone in stored history entry")

        normalized_hist.append({
            "id": str(h_id),
            "dimension": h_dim,
            "state": h_state,
            "description": h_desc,
            "confidence": h_conf,
            "uncertainty": h_unc,
            "evidence": norm_ev,
            "observed_at": h_obs,
        })

    return normalized_hist


class LearnerRepository:
    """Repository managing per-concept multidimensional learner states."""

    def __init__(self, session: Session, owner_id: uuid.UUID) -> None:
        if isinstance(owner_id, str):
            try:
                owner_id = uuid.UUID(owner_id)
            except ValueError:
                raise LearnerValidationError("Invalid owner_id UUID")
        elif not isinstance(owner_id, uuid.UUID):
            raise LearnerValidationError("owner_id must be a UUID")
        self.session = session
        self.owner_id = owner_id

    def _coerce_uuid(self, concept_id: Any) -> uuid.UUID:
        if isinstance(concept_id, uuid.UUID):
            return concept_id
        if isinstance(concept_id, str):
            try:
                return uuid.UUID(concept_id)
            except ValueError:
                raise LearnerValidationError("Invalid concept_id UUID")
        raise LearnerValidationError("concept_id must be a UUID")

    def get(self, concept_id: uuid.UUID) -> LearnerSnapshot:
        """Fetch learner snapshot for owned concept.

        If owned concept exists but state row is absent, returns default unknown snapshot
        without inserting a row. Raises generic LearnerNotFoundError if missing or foreign.
        """
        cid = self._coerce_uuid(concept_id)

        # Check concept exists and is owned by caller
        concept_exists = self.session.scalar(
            select(Concept.id).where(
                Concept.id == cid,
                Concept.owner_id == self.owner_id,
            )
        )
        if concept_exists is None:
            raise LearnerNotFoundError("Concept not found")

        state = self.session.scalar(
            select(LearnerState).where(
                LearnerState.owner_id == self.owner_id,
                LearnerState.concept_id == cid,
            ).execution_options(populate_existing=True)
        )

        if state is None:
            return LearnerSnapshot(
                concept_id=cid,
                dimensions=_make_default_dimensions(),
                notes=None,
                history=[],
                updated_at=None,
            )

        norm_dims = _normalize_stored_dimensions(state.dimensions)
        norm_hist = _normalize_stored_history(state.history)

        return LearnerSnapshot(
            concept_id=cid,
            dimensions=copy.deepcopy(norm_dims),
            notes=state.notes,
            history=copy.deepcopy(norm_hist),
            updated_at=state.updated_at,
        )

    def get_qualitative_summary(self, concept_id: uuid.UUID) -> LearnerQualitativeSummary:
        """Fetch owner-bound, non-mutating qualitative summary for a concept.

        Projects only state and description, not evidence or history. The caller
        must explicitly flush any pending changes that this read should see.
        """
        cid = self._coerce_uuid(concept_id)

        cols = [Concept.id, LearnerState.id]
        for dim in LEARNER_DIMENSIONS:
            cols.append(LearnerState.dimensions[dim]["state"])
            cols.append(LearnerState.dimensions[dim]["description"])

        stmt = (
            select(*cols)
            .select_from(Concept)
            .outerjoin(
                LearnerState,
                and_(
                    LearnerState.concept_id == Concept.id,
                    LearnerState.owner_id == Concept.owner_id,
                ),
            )
            .where(
                Concept.id == cid,
                Concept.owner_id == self.owner_id,
            )
        )

        row = self.session.execute(stmt.execution_options(autoflush=False)).one_or_none()
        if row is None:
            raise LearnerNotFoundError("Concept not found")

        concept_uuid, state_uuid = row[0], row[1]

        if state_uuid is None:
            default_dims = tuple(
                LearnerDimensionSummary(dimension=dim, state="unknown", description=None)
                for dim in LEARNER_DIMENSIONS
            )
            return LearnerQualitativeSummary(concept_id=concept_uuid, dimensions=default_dims)

        dim_summaries: list[LearnerDimensionSummary] = []
        for idx, dim in enumerate(LEARNER_DIMENSIONS):
            raw_state = row[2 + idx * 2]
            raw_desc = row[2 + idx * 2 + 1]

            if type(raw_state) is not str or raw_state not in VALID_STATES:
                raise LearnerValidationError("Invalid stored qualitative summary")

            if raw_desc is not None and type(raw_desc) is not str:
                raise LearnerValidationError("Invalid stored qualitative summary")

            if raw_state == "assessed":
                if raw_desc is None or not raw_desc.strip():
                    raise LearnerValidationError("Invalid stored qualitative summary")

            dim_summaries.append(
                LearnerDimensionSummary(
                    dimension=dim,
                    state=raw_state,
                    description=raw_desc,
                )
            )

        return LearnerQualitativeSummary(
            concept_id=concept_uuid,
            dimensions=tuple(dim_summaries),
        )

    def initialize(self, concept_id: uuid.UUID) -> LearnerSnapshot:
        """Idempotently initialize five-dimensional learner state for owned concept.

        Serializes creation with SELECT FOR UPDATE on Concept.
        """
        cid = self._coerce_uuid(concept_id)

        # Lock Concept row for update
        locked_concept = self.session.scalar(
            select(Concept.id)
            .where(Concept.id == cid, Concept.owner_id == self.owner_id)
            .with_for_update()
        )
        if locked_concept is None:
            raise LearnerNotFoundError("Concept not found")

        state = self.session.scalar(
            select(LearnerState)
            .where(
                LearnerState.owner_id == self.owner_id,
                LearnerState.concept_id == cid,
            )
            .execution_options(populate_existing=True)
        )

        if state is None:
            dims = _make_default_dimensions()
            state = LearnerState(
                id=uuid.uuid4(),
                owner_id=self.owner_id,
                concept_id=cid,
                dimensions=dims,
                notes=None,
                history=[],
            )
            self.session.add(state)
            self.session.flush()
            return LearnerSnapshot(
                concept_id=cid,
                dimensions=copy.deepcopy(dims),
                notes=None,
                history=[],
                updated_at=state.updated_at,
            )

        norm_dims = _normalize_stored_dimensions(state.dimensions)
        norm_hist = _normalize_stored_history(state.history)
        if norm_dims != state.dimensions:
            state.dimensions = copy.deepcopy(norm_dims)
            self.session.flush()

        return LearnerSnapshot(
            concept_id=cid,
            dimensions=copy.deepcopy(norm_dims),
            notes=state.notes,
            history=copy.deepcopy(norm_hist),
            updated_at=state.updated_at,
        )

    def record_observation(
        self,
        concept_id: uuid.UUID,
        dimension: str,
        *,
        state: str,
        description: Optional[str] = None,
        evidence: Sequence[Evidence | dict[str, Any]] = (),
        confidence: Optional[float] = None,
        uncertainty: Optional[str] = None,
        observed_at: Optional[datetime] = None,
    ) -> LearnerSnapshot:
        """Record qualitative observation on a specific learner dimension.

        Validates all inputs before applying any mutations.
        """
        cid = self._coerce_uuid(concept_id)

        if not isinstance(dimension, str) or dimension not in LEARNER_DIMENSIONS:
            raise LearnerValidationError("Invalid dimension")

        if not isinstance(state, str) or state not in VALID_STATES:
            raise LearnerValidationError("Invalid state")

        valid_desc = _validate_description(description, state)
        valid_conf = _validate_confidence(confidence, state)
        valid_unc = _validate_uncertainty(uncertainty)
        observed_at_dt = _validate_observed_at(observed_at)
        new_evidence_list = _validate_and_normalize_evidence(evidence)

        # Lock Concept row for update
        locked_concept = self.session.scalar(
            select(Concept.id)
            .where(Concept.id == cid, Concept.owner_id == self.owner_id)
            .with_for_update()
        )
        if locked_concept is None:
            raise LearnerNotFoundError("Concept not found")

        learner_state = self.session.scalar(
            select(LearnerState)
            .where(
                LearnerState.owner_id == self.owner_id,
                LearnerState.concept_id == cid,
            )
            .execution_options(populate_existing=True)
        )

        if learner_state is None:
            current_dims = _make_default_dimensions()
            current_hist: list[dict[str, Any]] = []
            is_new = True
        else:
            current_dims = _normalize_stored_dimensions(learner_state.dimensions)
            current_hist = _normalize_stored_history(learner_state.history)
            is_new = False

        existing_evidence = current_dims[dimension]["evidence"]
        if state == "assessed" and (len(existing_evidence) + len(new_evidence_list) == 0):
            raise LearnerValidationError("Assessed state requires at least one evidence item")

        observed_at_iso = observed_at_dt.isoformat()
        target_dim = current_dims[dimension]
        target_dim["state"] = state
        target_dim["description"] = valid_desc
        target_dim["confidence"] = valid_conf
        target_dim["uncertainty"] = valid_unc
        target_dim["evidence"].extend(copy.deepcopy(new_evidence_list))

        if state == "assessed":
            target_dim["last_assessed_at"] = observed_at_iso

        history_entry = {
            "id": str(uuid.uuid4()),
            "dimension": dimension,
            "state": state,
            "description": valid_desc,
            "confidence": valid_conf,
            "uncertainty": valid_unc,
            "evidence": copy.deepcopy(new_evidence_list),
            "observed_at": observed_at_iso,
        }
        current_hist.append(history_entry)

        if is_new:
            learner_state = LearnerState(
                id=uuid.uuid4(),
                owner_id=self.owner_id,
                concept_id=cid,
                dimensions=copy.deepcopy(current_dims),
                notes=None,
                history=copy.deepcopy(current_hist),
            )
            self.session.add(learner_state)
        else:
            learner_state.dimensions = copy.deepcopy(current_dims)
            learner_state.history = copy.deepcopy(current_hist)

        self.session.flush()

        return LearnerSnapshot(
            concept_id=cid,
            dimensions=copy.deepcopy(current_dims),
            notes=learner_state.notes,
            history=copy.deepcopy(current_hist),
            updated_at=learner_state.updated_at,
        )
