"""Pure bounded clock-driven learner retention and revisit contract.

Architectural and safety boundaries:
1. Pure offline execution:
   Defines frozen, slotted immutable state DTOs and deterministic pure evaluation functions.
   Does not perform database queries/writes, HTTP routing, LLM/provider calls, subprocesses,
   filesystem I/O, background task scheduling, or persistence.
2. Injected clock boundary:
   All retention, staleness, interval, and backoff evaluations depend exclusively on an
   injected timezone-aware UTC datetime value ('now'). The contract never invokes wall-clock
   functions (such as datetime.now or datetime.utcnow) internally. Naive datetimes, non-UTC
   offsets, hostile timezone callbacks, and datetime subclasses are strictly rejected.
3. Server-bound owner identity & concept scope:
   Owner identity (owner_id: UUID) and concept identity (concept_id: UUID) are strictly
   validated against canonical lowercase 36-char hyphenated UUID representations. Bool, int,
   float, and UUID subclasses are strictly rejected. All records, evidence items, probes, and
   resume metadata must match the request owner scope; cross-owner evaluation is strictly rejected.
4. Five qualitative learner dimensions:
   Evaluates learner state across the five canonical dimensions: recognition, conceptual_intuition,
   formal_derivation, problem_solving, and retention. Strong current dimensions are preserved;
   dimensions are never flattened into an aggregate scalar, and unsupported mastery is never
   inferred from missing, unknown, or not-applicable evidence.
5. Deterministic evidence classification:
   Classifies dimension evidence into:
   - 'fresh': Assessed with sound evidence, high confidence, and within retention interval.
   - 'stale': Assessed with sound evidence, but elapsed time exceeded the retention interval.
   - 'uncertain': Flawed reasoning, low confidence, high uncertainty, or conflicting signals.
   - 'unknown': No prior assessment or missing evidence.
   - 'not_applicable': Explicitly marked not applicable for this concept node.
6. Opt-in revisit probes & minimal repetition:
   Revisit probes are scheduled strictly on an opt-in basis for stale, uncertain, or decayed
   evidence. Already-confirmed material is never repeated unless explicitly due. Diagnostic
   probes are deterministic, bound to the target dimension, require learner reasoning, and
   enforce bounded probe history to prevent repetitive probing.
7. Unknown-vs-zero semantics & provenance:
   Preserves evidence provenance, observations, and reasoning verbatim. Numerical metrics
   (confidence, uncertainty, repetition count, retention score) strictly preserve None as
   unknown/unassessed and 0/0.0 as an explicit zero measurement; neither is coerced to the other.
8. Versioned resume metadata & fixed sanitized errors:
   Provides versioned (schema_version=1) deterministic serialization with strict unknown-field
   rejection. All DTO repr and str return constant redacted representations, and all exceptions
   suppress causes (from None) and return constant sanitized error messages, never leaking caller
   parameters, canaries, or diagnostics.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from enum import StrEnum
import hashlib
import json
import math
import re
from typing import Any, Final
from uuid import UUID

from saraswati_api.learner_schemas import (
    LearnerDimensionResponse,
    LearnerDimensionsResponse,
)

__all__ = [
    # Constants and Limits
    "DEFAULT_BACKOFF_FACTOR",
    "DEFAULT_BASE_INTERVAL_SECONDS",
    "DEFAULT_CONFIDENCE_THRESHOLD",
    "DEFAULT_MAX_INTERVAL_SECONDS",
    "DEFAULT_MAX_PROBES",
    "DEFAULT_UNCERTAINTY_THRESHOLD",
    "LEARNER_DIMENSIONS",
    "MAX_BACKOFF_FACTOR",
    "MAX_BASE_INTERVAL_SECONDS",
    "MAX_EVIDENCE_PER_DIMENSION",
    "MAX_MAX_INTERVAL_SECONDS",
    "MAX_MAX_PROBES",
    "MAX_MCQ_OPTIONS",
    "MAX_OBSERVATION_CHARS",
    "MAX_OPTION_CHARS",
    "MAX_PROBE_HISTORY",
    "MAX_PROMPT_CHARS",
    "MAX_PROVENANCE_CHARS",
    "MAX_QUOTE_CHARS",
    "MAX_REASONING_CHARS",
    "MAX_REPETITION_COUNT",
    "MAX_SUMMARY_CHARS",
    "MAX_TITLE_CHARS",
    "MAX_UNCERTAINTY_REASON_CHARS",
    "MIN_BACKOFF_FACTOR",
    "MIN_BASE_INTERVAL_SECONDS",
    "MIN_MCQ_OPTIONS",
    "MIN_OBSERVATION_CHARS",
    "MIN_OPTION_CHARS",
    "MIN_PROMPT_CHARS",
    "MIN_PROVENANCE_CHARS",
    "MIN_QUOTE_CHARS",
    "MIN_REASONING_CHARS",
    "MIN_TITLE_CHARS",
    "RETENTION_REVISIT_ERROR_MESSAGE",
    "RETENTION_REVISIT_SECURITY_ERROR_MESSAGE",
    "RETENTION_REVISIT_VALIDATION_ERROR_MESSAGE",
    "SCHEMA_VERSION",
    # Enums
    "DimensionClassification",
    "EvidenceClassification",
    "ProbeFormat",
    "RetentionRevisitDecision",
    "RevisitDecision",
    # Exceptions
    "RetentionRevisitError",
    "RetentionRevisitSecurityError",
    "RetentionRevisitValidationError",
    # DTOs
    "RetentionDimensionRecord",
    "RetentionEvidence",
    "RetentionLearnerDimensions",
    "RetentionResumeMetadata",
    "RetentionRevisitPolicy",
    "RetentionRevisitRequest",
    "RetentionRevisitResult",
    "RevisitProbe",
    "RevisitRequest",
    "RevisitResult",
    "RevisitResumeMetadata",
    # Pure Functions
    "calculate_revisit_interval",
    "classify_dimension_evidence",
    "create_initial_retention_dimensions",
    "deserialize_resume_metadata",
    "deserialize_retention_revisit_result",
    "evaluate",
    "evaluate_retention_revisit",
    "generate_revisit_probe",
    "normalize_concept_key",
    "serialize_resume_metadata",
    "serialize_retention_revisit_result",
]

# =============================================================================
# Limits and Constants
# =============================================================================

SCHEMA_VERSION: Final[int] = 1

DEFAULT_CONFIDENCE_THRESHOLD: Final[float] = 0.7
DEFAULT_UNCERTAINTY_THRESHOLD: Final[float] = 0.3

DEFAULT_BASE_INTERVAL_SECONDS: Final[int] = 86400  # 1 day
MIN_BASE_INTERVAL_SECONDS: Final[int] = 60         # 1 minute
MAX_BASE_INTERVAL_SECONDS: Final[int] = 30 * 86400 # 30 days

DEFAULT_BACKOFF_FACTOR: Final[float] = 2.0
MIN_BACKOFF_FACTOR: Final[float] = 1.0
MAX_BACKOFF_FACTOR: Final[float] = 10.0

DEFAULT_MAX_INTERVAL_SECONDS: Final[int] = 30 * 86400  # 30 days
MAX_MAX_INTERVAL_SECONDS: Final[int] = 365 * 86400     # 365 days

DEFAULT_MAX_PROBES: Final[int] = 5
MAX_MAX_PROBES: Final[int] = 20

MIN_TITLE_CHARS: Final[int] = 1
MAX_TITLE_CHARS: Final[int] = 256

MIN_OBSERVATION_CHARS: Final[int] = 1
MAX_OBSERVATION_CHARS: Final[int] = 1024

MIN_REASONING_CHARS: Final[int] = 1
MAX_REASONING_CHARS: Final[int] = 2048

MIN_QUOTE_CHARS: Final[int] = 1
MAX_QUOTE_CHARS: Final[int] = 512

MIN_PROVENANCE_CHARS: Final[int] = 1
MAX_PROVENANCE_CHARS: Final[int] = 512

MIN_PROMPT_CHARS: Final[int] = 1
MAX_PROMPT_CHARS: Final[int] = 4096

MIN_OPTION_CHARS: Final[int] = 1
MAX_OPTION_CHARS: Final[int] = 1024

MIN_MCQ_OPTIONS: Final[int] = 2
MAX_MCQ_OPTIONS: Final[int] = 10

MAX_EVIDENCE_PER_DIMENSION: Final[int] = 64
MAX_PROBE_HISTORY: Final[int] = 100
MAX_REPETITION_COUNT: Final[int] = 100
MAX_UNCERTAINTY_REASON_CHARS: Final[int] = 512
MAX_SUMMARY_CHARS: Final[int] = 2048

RETENTION_REVISIT_ERROR_MESSAGE: Final[str] = (
    "Retention revisit error"
)
RETENTION_REVISIT_VALIDATION_ERROR_MESSAGE: Final[str] = (
    "Invalid retention revisit request"
)
RETENTION_REVISIT_SECURITY_ERROR_MESSAGE: Final[str] = (
    "Retention revisit security policy violation"
)

LEARNER_DIMENSIONS: Final[tuple[str, ...]] = (
    "recognition",
    "conceptual_intuition",
    "formal_derivation",
    "problem_solving",
    "retention",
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
# Closed Enums
# =============================================================================

class EvidenceClassification(StrEnum):
    """Qualitative classification of evidence age and certainty."""

    FRESH = "fresh"
    STALE = "stale"
    UNCERTAIN = "uncertain"
    UNKNOWN = "unknown"
    NOT_APPLICABLE = "not_applicable"


DimensionClassification = EvidenceClassification


class RetentionRevisitDecision(StrEnum):
    """Deterministic decisions reached by the retention revisit evaluator."""

    CURRENT = "current"
    REVISIT_NEEDED = "revisit_needed"
    INITIAL_ASSESSMENT_NEEDED = "initial_assessment_needed"
    NOT_APPLICABLE = "not_applicable"


RevisitDecision = RetentionRevisitDecision


class ProbeFormat(StrEnum):
    """Supported diagnostic revisit probe presentation formats."""

    MCQ = "mcq"
    FREE_RESPONSE = "free_response"


# =============================================================================
# Exceptions
# =============================================================================

class RetentionRevisitError(ValueError):
    """Base exception for retention revisit evaluation errors.

    Enforces a constant sanitized message and suppresses causes to prevent
    leaking parameter values, prompts, canaries, or internal diagnostics.
    """

    _MESSAGE: Final[str] = RETENTION_REVISIT_ERROR_MESSAGE

    def __init__(self, *args: object, **kwargs: object) -> None:
        super().__init__(self._MESSAGE)
        self.__cause__ = None
        self.__context__ = None
        self.__suppress_context__ = True

    def __str__(self) -> str:
        return self._MESSAGE

    def __repr__(self) -> str:
        return f"{self.__class__.__name__}({self._MESSAGE!r})"


class RetentionRevisitValidationError(RetentionRevisitError):
    """Raised when retention revisit inputs, bounds, types, or timestamps fail validation."""

    _MESSAGE: Final[str] = RETENTION_REVISIT_VALIDATION_ERROR_MESSAGE


class RetentionRevisitSecurityError(RetentionRevisitValidationError):
    """Raised when unsafe executable code, shell injection, or prompt injection is detected."""

    _MESSAGE: Final[str] = RETENTION_REVISIT_SECURITY_ERROR_MESSAGE


# =============================================================================
# Validation and Helper Functions
# =============================================================================

def _check_safe_text(text: str) -> None:
    """Inspect untrusted text for prompt injections and executable code."""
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
        raise RetentionRevisitSecurityError()

    for pattern in _RE_PROMPT_INJECTIONS:
        if pattern.search(text):
            raise RetentionRevisitSecurityError()


def _validate_exact_uuid(val: Any) -> UUID:
    """Validate exact UUID instance or canonical lowercase 36-char UUID string."""
    if type(val) is UUID and not isinstance(val, bool):
        raw_str = str(val)
        if len(raw_str) != 36 or not _CANONICAL_UUID_RE.fullmatch(raw_str):
            raise RetentionRevisitValidationError()
        return val

    if type(val) is str and not isinstance(val, bool):
        if len(val) != 36 or not _CANONICAL_UUID_RE.fullmatch(val):
            raise RetentionRevisitValidationError()
        try:
            parsed = UUID(val)
            if str(parsed) != val:
                raise RetentionRevisitValidationError()
            return parsed
        except Exception:
            raise RetentionRevisitValidationError() from None

    raise RetentionRevisitValidationError()


def _validate_strict_str(
    val: Any,
    *,
    min_len: int,
    max_len: int,
    allow_newlines: bool = True,
    strip: bool = True,
    allow_whitespace_only: bool = False,
) -> str:
    """Validate strict string type, length bounds, printable characters, and safe text."""
    if type(val) is not str or isinstance(val, bool):
        raise RetentionRevisitValidationError()
    cleaned = val.strip() if strip else val
    length = len(cleaned)
    if length < min_len or length > max_len:
        raise RetentionRevisitValidationError()
    if "\x00" in cleaned:
        raise RetentionRevisitValidationError()
    for ch in cleaned:
        code = ord(ch)
        if (code < 0x20 and code not in (0x09, 0x0A, 0x0D)) or code == 0x7F:
            raise RetentionRevisitValidationError()
        if 0xD800 <= code <= 0xDFFF:
            raise RetentionRevisitValidationError()
        if not allow_newlines and code in (0x0A, 0x0D):
            raise RetentionRevisitValidationError()
    if not allow_whitespace_only and (cleaned.isspace() or not cleaned):
        raise RetentionRevisitValidationError()
    _check_safe_text(cleaned)
    return cleaned


def _validate_strict_bool(val: Any) -> bool:
    """Strictly validate exact bool type (rejecting int or subclasses)."""
    if type(val) is not bool:
        raise RetentionRevisitValidationError()
    return val


def _validate_strict_int(val: Any, *, min_val: int, max_val: int) -> int:
    """Strictly validate exact int type within bounds (rejecting bool)."""
    if type(val) is not int or isinstance(val, bool):
        raise RetentionRevisitValidationError()
    if val < min_val or val > max_val:
        raise RetentionRevisitValidationError()
    return val


def _validate_strict_float(
    val: Any, *, min_val: float = 0.0, max_val: float = 1.0
) -> float:
    """Strictly validate exact float type within bounds (rejecting bool, int, NaN, Inf)."""
    if type(val) is not float or isinstance(val, bool):
        raise RetentionRevisitValidationError()
    if math.isnan(val) or math.isinf(val):
        raise RetentionRevisitValidationError()
    if val < min_val or val > max_val:
        raise RetentionRevisitValidationError()
    return val


def _validate_timestamp(val: Any) -> datetime:
    """Validate timezone-aware datetime instance, strictly rejecting subclasses and naive values.

    Guards hostile timezone callbacks and returns normalized UTC datetime with suppressed context.
    """
    if type(val) is not datetime or isinstance(val, bool):
        raise RetentionRevisitValidationError()
    try:
        if val.tzinfo is None:
            raise RetentionRevisitValidationError()
        offset = val.utcoffset()
        if offset is None:
            raise RetentionRevisitValidationError()
        return (val.replace(tzinfo=None) - offset).replace(
            tzinfo=timezone.utc, fold=0
        )
    except RetentionRevisitValidationError:
        raise
    except (KeyboardInterrupt, SystemExit):
        raise
    except BaseException:
        raise RetentionRevisitValidationError() from None


def _parse_iso_timestamp(val: Any) -> datetime:
    """Parse string or validate datetime, enforcing strict UTC normalization."""
    if type(val) is str and not isinstance(val, bool):
        try:
            parsed = datetime.fromisoformat(val)
        except Exception:
            raise RetentionRevisitValidationError() from None
        return _validate_timestamp(parsed)
    return _validate_timestamp(val)


def normalize_concept_key(text: str) -> str:
    """Deterministically derive a canonical concept key from concept title or topic."""
    if type(text) is not str or isinstance(text, bool):
        raise RetentionRevisitValidationError()
    _check_safe_text(text)
    cleaned = " ".join(text.strip().split())
    if not cleaned:
        raise RetentionRevisitValidationError()
    return cleaned.lower()


# =============================================================================
# Pure Mathematical Functions
# =============================================================================

def calculate_revisit_interval(
    repetition_count: int | None,
    *,
    base_interval_seconds: int = DEFAULT_BASE_INTERVAL_SECONDS,
    backoff_factor: float = DEFAULT_BACKOFF_FACTOR,
    max_interval_seconds: int = DEFAULT_MAX_INTERVAL_SECONDS,
) -> float:
    """Calculate deterministic revisit interval with exponential backoff.

    Args:
        repetition_count: Number of previous successful repetitions (None or >= 0).
        base_interval_seconds: Starting revisit interval in seconds.
        backoff_factor: Multiplier applied per successful repetition.
        max_interval_seconds: Upper bound clamping maximum revisit interval.

    Returns:
        Deterministic interval in seconds as a float.
    """
    if repetition_count is not None:
        reps = _validate_strict_int(
            repetition_count, min_val=0, max_val=MAX_REPETITION_COUNT
        )
    else:
        reps = 0

    base_sec = _validate_strict_int(
        base_interval_seconds,
        min_val=MIN_BASE_INTERVAL_SECONDS,
        max_val=MAX_BASE_INTERVAL_SECONDS,
    )
    b_factor = _validate_strict_float(
        backoff_factor,
        min_val=MIN_BACKOFF_FACTOR,
        max_val=MAX_BACKOFF_FACTOR,
    )
    max_sec = _validate_strict_int(
        max_interval_seconds,
        min_val=base_sec,
        max_val=MAX_MAX_INTERVAL_SECONDS,
    )

    if reps == 0:
        return float(base_sec)

    raw_interval = float(base_sec) * (b_factor ** reps)
    return min(float(max_sec), raw_interval)


# =============================================================================
# Data Transfer Objects
# =============================================================================

@dataclass(frozen=True, slots=True, repr=False)
class RetentionEvidence:
    """Immutable qualitative evidence item observed for a learner dimension.

    Attributes:
        dimension: Exact learner dimension name (one of LEARNER_DIMENSIONS).
        observation: Qualitative summary of observed reasoning or pattern.
        observed_at: Aware UTC datetime timestamp when evidence was observed.
        is_sound: Whether observed reasoning is sound (True) or flawed (False).
        reasoning: Optional detailed reasoning explanation.
        source_quote: Optional exact quote or snippet from learner input.
        provenance: Optional caller provenance or reference locator string.
    """

    dimension: str
    observation: str
    observed_at: datetime
    is_sound: bool = True
    reasoning: str | None = None
    source_quote: str | None = None
    provenance: str | None = None

    def __post_init__(self) -> None:
        try:
            if (
                type(self.dimension) is not str
                or self.dimension not in LEARNER_DIMENSIONS
            ):
                raise RetentionRevisitValidationError()
            norm_obs = _validate_strict_str(
                self.observation,
                min_len=MIN_OBSERVATION_CHARS,
                max_len=MAX_OBSERVATION_CHARS,
            )
            norm_at = _validate_timestamp(self.observed_at)
            norm_sound = _validate_strict_bool(self.is_sound)

            norm_reasoning: str | None = None
            if self.reasoning is not None:
                norm_reasoning = _validate_strict_str(
                    self.reasoning,
                    min_len=MIN_REASONING_CHARS,
                    max_len=MAX_REASONING_CHARS,
                )

            norm_quote: str | None = None
            if self.source_quote is not None:
                norm_quote = _validate_strict_str(
                    self.source_quote,
                    min_len=MIN_QUOTE_CHARS,
                    max_len=MAX_QUOTE_CHARS,
                )

            norm_prov: str | None = None
            if self.provenance is not None:
                norm_prov = _validate_strict_str(
                    self.provenance,
                    min_len=MIN_PROVENANCE_CHARS,
                    max_len=MAX_PROVENANCE_CHARS,
                )

            object.__setattr__(self, "dimension", self.dimension)
            object.__setattr__(self, "observation", norm_obs)
            object.__setattr__(self, "observed_at", norm_at)
            object.__setattr__(self, "is_sound", norm_sound)
            object.__setattr__(self, "reasoning", norm_reasoning)
            object.__setattr__(self, "source_quote", norm_quote)
            object.__setattr__(self, "provenance", norm_prov)
        except RetentionRevisitError:
            raise
        except Exception:
            raise RetentionRevisitValidationError() from None

    def __repr__(self) -> str:
        return "RetentionEvidence()"

    def __str__(self) -> str:
        return "RetentionEvidence()"

    def to_dict(self) -> dict[str, Any]:
        """Convert evidence to deterministic dictionary representation."""
        return {
            "dimension": self.dimension,
            "is_sound": self.is_sound,
            "observation": self.observation,
            "observed_at": self.observed_at.isoformat(),
            "provenance": self.provenance,
            "reasoning": self.reasoning,
            "source_quote": self.source_quote,
        }

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> RetentionEvidence:
        """Construct evidence from dictionary, rejecting unknown fields."""
        if not isinstance(data, (dict, Mapping)):
            raise RetentionRevisitValidationError()
        allowed = {
            "dimension",
            "is_sound",
            "observation",
            "observed_at",
            "provenance",
            "reasoning",
            "source_quote",
        }
        if set(data.keys()) - allowed:
            raise RetentionRevisitValidationError()
        kwargs = dict(data)
        if "observed_at" in kwargs:
            kwargs["observed_at"] = _parse_iso_timestamp(kwargs["observed_at"])
        return cls(**kwargs)


@dataclass(frozen=True, slots=True, repr=False)
class RetentionDimensionRecord:
    """Qualitative assessment and retention revisit record for a single learner dimension.

    Preserves unknown-vs-zero semantics: None indicates an unknown/unassessed metric,
    whereas 0 or 0.0 indicates an explicit zero measurement.

    Attributes:
        dimension: Exact learner dimension name (one of LEARNER_DIMENSIONS).
        state: Qualitative state ('assessed', 'unknown', 'not_applicable').
        classification: Evaluated EvidenceClassification state.
        description: Qualitative description (required non-blank if state is 'assessed').
        evidence: Deterministically sorted tuple of RetentionEvidence items.
        confidence: Optional confidence score in [0.0, 1.0].
        uncertainty: Optional uncertainty score in [0.0, 1.0].
        is_uncertain: Whether confidence in this assessment is uncertain.
        uncertainty_reason: Explanation of uncertainty if uncertain.
        repetition_count: Optional consecutive successful review count in [0, 100].
        last_assessed_at: Optional aware UTC timestamp of most recent assessment.
        next_due_at: Optional aware UTC timestamp when revisit is due.
        interval_seconds: Optional scheduled revisit interval in seconds.
        retention_score: Optional computed retention score in [0.0, 1.0].
    """

    dimension: str
    state: str
    classification: EvidenceClassification = EvidenceClassification.UNKNOWN
    description: str | None = None
    evidence: tuple[RetentionEvidence, ...] = ()
    confidence: float | None = None
    uncertainty: float | None = None
    is_uncertain: bool = False
    uncertainty_reason: str = ""
    repetition_count: int | None = None
    last_assessed_at: datetime | None = None
    next_due_at: datetime | None = None
    interval_seconds: float | None = None
    retention_score: float | None = None

    def __post_init__(self) -> None:
        try:
            if (
                type(self.dimension) is not str
                or self.dimension not in LEARNER_DIMENSIONS
            ):
                raise RetentionRevisitValidationError()
            if type(self.state) is not str or self.state not in (
                "unknown",
                "not_applicable",
                "assessed",
            ):
                raise RetentionRevisitValidationError()

            norm_class: EvidenceClassification
            if isinstance(self.classification, EvidenceClassification):
                norm_class = self.classification
            elif (
                type(self.classification) is str
                and self.classification in EvidenceClassification._value2member_map_
            ):
                norm_class = EvidenceClassification(self.classification)
            else:
                raise RetentionRevisitValidationError()

            norm_desc: str | None = None
            if self.state == "assessed":
                if self.description is None:
                    raise RetentionRevisitValidationError()
                norm_desc = _validate_strict_str(
                    self.description, min_len=1, max_len=2048
                )
            elif self.description is not None:
                norm_desc = _validate_strict_str(
                    self.description,
                    min_len=0,
                    max_len=2048,
                    allow_whitespace_only=True,
                )

            if type(self.evidence) not in (tuple, list):
                raise RetentionRevisitValidationError()
            if len(self.evidence) > MAX_EVIDENCE_PER_DIMENSION:
                raise RetentionRevisitValidationError()

            if self.state == "assessed" and len(self.evidence) == 0:
                raise RetentionRevisitValidationError()

            validated_evidence: list[RetentionEvidence] = []
            for item in self.evidence:
                r_item: RetentionEvidence
                if type(item) is RetentionEvidence:
                    r_item = item
                elif isinstance(item, (dict, Mapping)):
                    r_item = RetentionEvidence.from_dict(item)
                else:
                    raise RetentionRevisitValidationError()
                if r_item.dimension != self.dimension:
                    raise RetentionRevisitValidationError()
                validated_evidence.append(r_item)

            # Deterministic evidence sorting
            validated_evidence.sort(
                key=lambda e: (
                    e.observed_at,
                    e.observation,
                    e.is_sound,
                    e.reasoning or "",
                    e.provenance or "",
                    e.source_quote or "",
                )
            )

            norm_conf: float | None = None
            if self.confidence is not None:
                norm_conf = _validate_strict_float(
                    self.confidence, min_val=0.0, max_val=1.0
                )

            norm_unc: float | None = None
            if self.uncertainty is not None:
                norm_unc = _validate_strict_float(
                    self.uncertainty, min_val=0.0, max_val=1.0
                )

            norm_is_unc = _validate_strict_bool(self.is_uncertain)
            norm_ureason = _validate_strict_str(
                self.uncertainty_reason,
                min_len=0,
                max_len=MAX_UNCERTAINTY_REASON_CHARS,
                allow_whitespace_only=True,
            )

            norm_reps: int | None = None
            if self.repetition_count is not None:
                norm_reps = _validate_strict_int(
                    self.repetition_count,
                    min_val=0,
                    max_val=MAX_REPETITION_COUNT,
                )

            norm_last_at: datetime | None = None
            if self.last_assessed_at is not None:
                norm_last_at = _validate_timestamp(self.last_assessed_at)

            norm_next_due: datetime | None = None
            if self.next_due_at is not None:
                norm_next_due = _validate_timestamp(self.next_due_at)

            norm_interval: float | None = None
            if self.interval_seconds is not None:
                if (
                    type(self.interval_seconds) is not float
                    and type(self.interval_seconds) is not int
                ) or isinstance(self.interval_seconds, bool):
                    raise RetentionRevisitValidationError()
                if (
                    math.isnan(self.interval_seconds)
                    or math.isinf(self.interval_seconds)
                    or self.interval_seconds < 0.0
                ):
                    raise RetentionRevisitValidationError()
                norm_interval = float(self.interval_seconds)

            norm_rscore: float | None = None
            if self.retention_score is not None:
                norm_rscore = _validate_strict_float(
                    self.retention_score, min_val=0.0, max_val=1.0
                )

            object.__setattr__(self, "dimension", self.dimension)
            object.__setattr__(self, "state", self.state)
            object.__setattr__(self, "classification", norm_class)
            object.__setattr__(self, "description", norm_desc)
            object.__setattr__(self, "evidence", tuple(validated_evidence))
            object.__setattr__(self, "confidence", norm_conf)
            object.__setattr__(self, "uncertainty", norm_unc)
            object.__setattr__(self, "is_uncertain", norm_is_unc)
            object.__setattr__(self, "uncertainty_reason", norm_ureason)
            object.__setattr__(self, "repetition_count", norm_reps)
            object.__setattr__(self, "last_assessed_at", norm_last_at)
            object.__setattr__(self, "next_due_at", norm_next_due)
            object.__setattr__(self, "interval_seconds", norm_interval)
            object.__setattr__(self, "retention_score", norm_rscore)
        except RetentionRevisitError:
            raise
        except Exception:
            raise RetentionRevisitValidationError() from None

    def to_dimension_response(self) -> LearnerDimensionResponse:
        """Project this dimension assessment to repository LearnerDimensionResponse."""
        return LearnerDimensionResponse(
            state=self.state,  # type: ignore[arg-type]
            description=self.description,
        )

    def __repr__(self) -> str:
        return "RetentionDimensionRecord()"

    def __str__(self) -> str:
        return "RetentionDimensionRecord()"

    def to_dict(self) -> dict[str, Any]:
        """Convert dimension record to deterministic dictionary representation."""
        return {
            "classification": self.classification.value,
            "confidence": self.confidence,
            "description": self.description,
            "dimension": self.dimension,
            "evidence": [e.to_dict() for e in self.evidence],
            "interval_seconds": self.interval_seconds,
            "is_uncertain": self.is_uncertain,
            "last_assessed_at": self.last_assessed_at.isoformat()
            if self.last_assessed_at
            else None,
            "next_due_at": self.next_due_at.isoformat()
            if self.next_due_at
            else None,
            "repetition_count": self.repetition_count,
            "retention_score": self.retention_score,
            "state": self.state,
            "uncertainty": self.uncertainty,
            "uncertainty_reason": self.uncertainty_reason,
        }

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> RetentionDimensionRecord:
        """Construct dimension record from dictionary, rejecting unknown fields."""
        if not isinstance(data, (dict, Mapping)):
            raise RetentionRevisitValidationError()
        allowed = {
            "classification",
            "confidence",
            "description",
            "dimension",
            "evidence",
            "interval_seconds",
            "is_uncertain",
            "last_assessed_at",
            "next_due_at",
            "repetition_count",
            "retention_score",
            "state",
            "uncertainty",
            "uncertainty_reason",
        }
        if set(data.keys()) - allowed:
            raise RetentionRevisitValidationError()
        raw_evidence = data.get("evidence", ())
        if not isinstance(raw_evidence, (tuple, list)):
            raise RetentionRevisitValidationError()
        parsed_evidence = tuple(
            RetentionEvidence.from_dict(e)
            if isinstance(e, (dict, Mapping))
            else e
            for e in raw_evidence
        )
        kwargs = dict(data)
        kwargs["evidence"] = parsed_evidence
        if kwargs.get("last_assessed_at") is not None:
            kwargs["last_assessed_at"] = _parse_iso_timestamp(
                kwargs["last_assessed_at"]
            )
        if kwargs.get("next_due_at") is not None:
            kwargs["next_due_at"] = _parse_iso_timestamp(
                kwargs["next_due_at"]
            )
        return cls(**kwargs)


@dataclass(frozen=True, slots=True, repr=False)
class RetentionLearnerDimensions:
    """Immutable collection of the five learner qualitative dimension records.

    Attributes:
        recognition: Record for recognition dimension.
        conceptual_intuition: Record for conceptual intuition dimension.
        formal_derivation: Record for formal derivation dimension.
        problem_solving: Record for problem solving dimension.
        retention: Record for retention dimension.
    """

    recognition: RetentionDimensionRecord
    conceptual_intuition: RetentionDimensionRecord
    formal_derivation: RetentionDimensionRecord
    problem_solving: RetentionDimensionRecord
    retention: RetentionDimensionRecord

    def __post_init__(self) -> None:
        try:
            for dim_name in LEARNER_DIMENSIONS:
                val = getattr(self, dim_name)
                if type(val) is not RetentionDimensionRecord:
                    raise RetentionRevisitValidationError()
                if val.dimension != dim_name:
                    raise RetentionRevisitValidationError()
        except RetentionRevisitError:
            raise
        except Exception:
            raise RetentionRevisitValidationError() from None

    def __getitem__(self, key: str) -> RetentionDimensionRecord:
        if key in LEARNER_DIMENSIONS:
            return getattr(self, key)
        raise KeyError(key)

    def __iter__(self):
        for dim_name in LEARNER_DIMENSIONS:
            yield getattr(self, dim_name)

    def get(
        self, key: str, default: RetentionDimensionRecord | None = None
    ) -> RetentionDimensionRecord | None:
        if key in LEARNER_DIMENSIONS:
            return getattr(self, key)
        return default

    def to_dimensions_response(self) -> LearnerDimensionsResponse:
        """Project to repository LearnerDimensionsResponse."""
        return LearnerDimensionsResponse(
            recognition=self.recognition.to_dimension_response(),
            conceptual_intuition=self.conceptual_intuition.to_dimension_response(),
            formal_derivation=self.formal_derivation.to_dimension_response(),
            problem_solving=self.problem_solving.to_dimension_response(),
            retention=self.retention.to_dimension_response(),
        )

    def __repr__(self) -> str:
        return "RetentionLearnerDimensions()"

    def __str__(self) -> str:
        return "RetentionLearnerDimensions()"

    def to_dict(self) -> dict[str, Any]:
        """Convert dimensions collection to deterministic dictionary representation."""
        return {
            "conceptual_intuition": self.conceptual_intuition.to_dict(),
            "formal_derivation": self.formal_derivation.to_dict(),
            "problem_solving": self.problem_solving.to_dict(),
            "recognition": self.recognition.to_dict(),
            "retention": self.retention.to_dict(),
        }

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> RetentionLearnerDimensions:
        """Construct dimensions collection from dictionary, rejecting unknown fields."""
        if not isinstance(data, (dict, Mapping)):
            raise RetentionRevisitValidationError()
        allowed = set(LEARNER_DIMENSIONS)
        if set(data.keys()) - allowed or allowed - set(data.keys()):
            raise RetentionRevisitValidationError()
        mapped: dict[str, RetentionDimensionRecord] = {}
        for dim_name in LEARNER_DIMENSIONS:
            sub = data[dim_name]
            if isinstance(sub, (dict, Mapping)):
                mapped[dim_name] = RetentionDimensionRecord.from_dict(sub)
            elif type(sub) is RetentionDimensionRecord:
                mapped[dim_name] = sub
            else:
                raise RetentionRevisitValidationError()
        return cls(**mapped)


def create_initial_retention_dimensions(
    applicable_dimensions: Sequence[str] = LEARNER_DIMENSIONS,
    *,
    now: datetime,
) -> RetentionLearnerDimensions:
    """Create initial dimensions where applicable dimensions are 'unknown' and others 'not_applicable'."""
    norm_now = _validate_timestamp(now)
    app_set = set(applicable_dimensions)
    kwargs: dict[str, RetentionDimensionRecord] = {}
    for d in LEARNER_DIMENSIONS:
        is_app = d in app_set
        state = "unknown" if is_app else "not_applicable"
        classification = (
            EvidenceClassification.UNKNOWN
            if is_app
            else EvidenceClassification.NOT_APPLICABLE
        )
        kwargs[d] = RetentionDimensionRecord(
            dimension=d,
            state=state,
            classification=classification,
            description="Initial unassessed state" if is_app else "Not applicable",
            evidence=(),
            is_uncertain=True if is_app else False,
            last_assessed_at=None,
            next_due_at=None,
        )
    return RetentionLearnerDimensions(**kwargs)


@dataclass(frozen=True, slots=True, repr=False)
class RevisitProbe:
    """Immutable diagnostic revisit probe scheduled for a stale or uncertain dimension.

    Attributes:
        probe_id: Deterministic probe identifier string.
        owner_id: Strict owner UUID.
        concept_id: Concept node UUID.
        target_dimension: Dimension targeted for revisit (one of LEARNER_DIMENSIONS).
        format: Probe format ('mcq' or 'free_response').
        prompt: Question prompt text (untrusted passive text).
        scheduled_at: Aware UTC timestamp when probe was scheduled.
        due_at: Aware UTC timestamp when probe is due.
        options: Deterministic options for MCQ probes (2..10 items).
        requires_reasoning: Always True, enforcing reasoning over mere answers.
        reasoning_prompt: Prompt instructing learner to provide step-by-step thinking.
        is_opt_in: True, confirming this probe was generated under opt-in policy.
    """

    probe_id: str
    owner_id: UUID
    concept_id: UUID
    target_dimension: str
    format: str
    prompt: str
    scheduled_at: datetime
    due_at: datetime
    options: tuple[str, ...] = ()
    requires_reasoning: bool = True
    reasoning_prompt: str = (
        "Please elaborate on your step-by-step thinking process and explain the reasoning behind your answer."
    )
    is_opt_in: bool = True

    def __post_init__(self) -> None:
        try:
            norm_pid = _validate_strict_str(
                self.probe_id, min_len=1, max_len=128
            )
            norm_owner = _validate_exact_uuid(self.owner_id)
            norm_cid = _validate_exact_uuid(self.concept_id)
            if (
                type(self.target_dimension) is not str
                or self.target_dimension not in LEARNER_DIMENSIONS
            ):
                raise RetentionRevisitValidationError()

            if type(self.format) is not str or self.format not in (
                "mcq",
                "free_response",
            ):
                raise RetentionRevisitValidationError()

            norm_prompt = _validate_strict_str(
                self.prompt,
                min_len=MIN_PROMPT_CHARS,
                max_len=MAX_PROMPT_CHARS,
            )
            norm_sched = _validate_timestamp(self.scheduled_at)
            norm_due = _validate_timestamp(self.due_at)

            if type(self.options) not in (tuple, list):
                raise RetentionRevisitValidationError()

            norm_options: tuple[str, ...] = ()
            if self.format == "mcq":
                if not (MIN_MCQ_OPTIONS <= len(self.options) <= MAX_MCQ_OPTIONS):
                    raise RetentionRevisitValidationError()
                val_opts: list[str] = []
                for opt in self.options:
                    norm_opt = _validate_strict_str(
                        opt, min_len=MIN_OPTION_CHARS, max_len=MAX_OPTION_CHARS
                    )
                    val_opts.append(norm_opt)
                norm_options = tuple(val_opts)
            else:
                if len(self.options) != 0:
                    raise RetentionRevisitValidationError()

            norm_req_reasoning = _validate_strict_bool(self.requires_reasoning)
            norm_reasoning_prompt = _validate_strict_str(
                self.reasoning_prompt,
                min_len=1,
                max_len=MAX_PROMPT_CHARS,
            )
            norm_opt_in = _validate_strict_bool(self.is_opt_in)

            object.__setattr__(self, "probe_id", norm_pid)
            object.__setattr__(self, "owner_id", norm_owner)
            object.__setattr__(self, "concept_id", norm_cid)
            object.__setattr__(self, "target_dimension", self.target_dimension)
            object.__setattr__(self, "format", self.format)
            object.__setattr__(self, "prompt", norm_prompt)
            object.__setattr__(self, "scheduled_at", norm_sched)
            object.__setattr__(self, "due_at", norm_due)
            object.__setattr__(self, "options", norm_options)
            object.__setattr__(self, "requires_reasoning", norm_req_reasoning)
            object.__setattr__(self, "reasoning_prompt", norm_reasoning_prompt)
            object.__setattr__(self, "is_opt_in", norm_opt_in)
        except RetentionRevisitError:
            raise
        except Exception:
            raise RetentionRevisitValidationError() from None

    def __repr__(self) -> str:
        return "RevisitProbe()"

    def __str__(self) -> str:
        return "RevisitProbe()"

    def to_dict(self) -> dict[str, Any]:
        """Convert probe to deterministic dictionary representation."""
        return {
            "concept_id": str(self.concept_id),
            "due_at": self.due_at.isoformat(),
            "format": self.format,
            "is_opt_in": self.is_opt_in,
            "options": list(self.options),
            "owner_id": str(self.owner_id),
            "probe_id": self.probe_id,
            "prompt": self.prompt,
            "reasoning_prompt": self.reasoning_prompt,
            "requires_reasoning": self.requires_reasoning,
            "scheduled_at": self.scheduled_at.isoformat(),
            "target_dimension": self.target_dimension,
        }

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> RevisitProbe:
        """Construct probe from dictionary, rejecting unknown fields."""
        if not isinstance(data, (dict, Mapping)):
            raise RetentionRevisitValidationError()
        allowed = {
            "concept_id",
            "due_at",
            "format",
            "is_opt_in",
            "options",
            "owner_id",
            "probe_id",
            "prompt",
            "reasoning_prompt",
            "requires_reasoning",
            "scheduled_at",
            "target_dimension",
        }
        if set(data.keys()) - allowed:
            raise RetentionRevisitValidationError()
        raw_options = data.get("options", ())
        opts = tuple(raw_options) if isinstance(raw_options, (tuple, list)) else ()
        kwargs = dict(data)
        kwargs["options"] = opts
        if "scheduled_at" in kwargs:
            kwargs["scheduled_at"] = _parse_iso_timestamp(kwargs["scheduled_at"])
        if "due_at" in kwargs:
            kwargs["due_at"] = _parse_iso_timestamp(kwargs["due_at"])
        return cls(**kwargs)


@dataclass(frozen=True, slots=True, repr=False)
class RetentionRevisitPolicy:
    """Immutable policy configuration parameters for retention revisit calculation.

    Attributes:
        base_interval_seconds: Base revisit interval in seconds (default 86400, 1 day).
        backoff_factor: Multiplier for consecutive successful reviews (default 2.0).
        max_interval_seconds: Upper bound clamping maximum revisit interval (default 30 days).
        confidence_threshold: Minimum confidence score to treat as mastered (default 0.7).
        uncertainty_threshold: Uncertainty score threshold above which state is uncertain (default 0.3).
        max_probes: Maximum number of revisit probes generated per evaluation (default 5).
        opt_in: Whether revisit probes are enabled (default False).
    """

    base_interval_seconds: int = DEFAULT_BASE_INTERVAL_SECONDS
    backoff_factor: float = DEFAULT_BACKOFF_FACTOR
    max_interval_seconds: int = DEFAULT_MAX_INTERVAL_SECONDS
    confidence_threshold: float = DEFAULT_CONFIDENCE_THRESHOLD
    uncertainty_threshold: float = DEFAULT_UNCERTAINTY_THRESHOLD
    max_probes: int = DEFAULT_MAX_PROBES
    opt_in: bool = False

    def __post_init__(self) -> None:
        try:
            norm_base = _validate_strict_int(
                self.base_interval_seconds,
                min_val=MIN_BASE_INTERVAL_SECONDS,
                max_val=MAX_BASE_INTERVAL_SECONDS,
            )
            norm_backoff = _validate_strict_float(
                self.backoff_factor,
                min_val=MIN_BACKOFF_FACTOR,
                max_val=MAX_BACKOFF_FACTOR,
            )
            norm_max = _validate_strict_int(
                self.max_interval_seconds,
                min_val=norm_base,
                max_val=MAX_MAX_INTERVAL_SECONDS,
            )
            norm_conf = _validate_strict_float(
                self.confidence_threshold, min_val=0.0, max_val=1.0
            )
            norm_unc = _validate_strict_float(
                self.uncertainty_threshold, min_val=0.0, max_val=1.0
            )
            norm_max_probes = _validate_strict_int(
                self.max_probes, min_val=1, max_val=MAX_MAX_PROBES
            )
            norm_opt_in = _validate_strict_bool(self.opt_in)

            object.__setattr__(self, "base_interval_seconds", norm_base)
            object.__setattr__(self, "backoff_factor", norm_backoff)
            object.__setattr__(self, "max_interval_seconds", norm_max)
            object.__setattr__(self, "confidence_threshold", norm_conf)
            object.__setattr__(self, "uncertainty_threshold", norm_unc)
            object.__setattr__(self, "max_probes", norm_max_probes)
            object.__setattr__(self, "opt_in", norm_opt_in)
        except RetentionRevisitError:
            raise
        except Exception:
            raise RetentionRevisitValidationError() from None

    def __repr__(self) -> str:
        return "RetentionRevisitPolicy()"

    def __str__(self) -> str:
        return "RetentionRevisitPolicy()"

    def to_dict(self) -> dict[str, Any]:
        """Convert policy to deterministic dictionary representation."""
        return {
            "backoff_factor": self.backoff_factor,
            "base_interval_seconds": self.base_interval_seconds,
            "confidence_threshold": self.confidence_threshold,
            "max_interval_seconds": self.max_interval_seconds,
            "max_probes": self.max_probes,
            "opt_in": self.opt_in,
            "uncertainty_threshold": self.uncertainty_threshold,
        }

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> RetentionRevisitPolicy:
        """Construct policy from dictionary, rejecting unknown fields."""
        if not isinstance(data, (dict, Mapping)):
            raise RetentionRevisitValidationError()
        allowed = {
            "backoff_factor",
            "base_interval_seconds",
            "confidence_threshold",
            "max_interval_seconds",
            "max_probes",
            "opt_in",
            "uncertainty_threshold",
        }
        if set(data.keys()) - allowed:
            raise RetentionRevisitValidationError()
        return cls(**dict(data))


@dataclass(frozen=True, slots=True, repr=False)
class RetentionResumeMetadata:
    """Immutable resume metadata preserving probe history and deterministic state.

    Attributes:
        schema_version: Schema format version.
        owner_id: Strict owner UUID.
        concept_id: Concept node UUID.
        as_of: Aware UTC timestamp of the evaluation.
        probe_history: Deterministically ordered tuple of administered probe IDs.
        decision: Current RetentionRevisitDecision value string.
        dimension_classifications: Tuple of (dimension, classification) pairs.
        active_probe_id: Optional ID of currently active revisit probe.
        revisit_due_at: Optional earliest timestamp when any dimension is due.
        opt_in: Whether opt-in revisit probes were enabled.
    """

    owner_id: UUID
    concept_id: UUID
    as_of: datetime
    schema_version: int = SCHEMA_VERSION
    probe_history: tuple[str, ...] = ()
    decision: str = RetentionRevisitDecision.CURRENT.value
    dimension_classifications: tuple[tuple[str, str], ...] = ()
    active_probe_id: str | None = None
    revisit_due_at: datetime | None = None
    opt_in: bool = False

    def __post_init__(self) -> None:
        try:
            norm_ver = _validate_strict_int(
                self.schema_version, min_val=1, max_val=100
            )
            norm_owner = _validate_exact_uuid(self.owner_id)
            norm_cid = _validate_exact_uuid(self.concept_id)
            norm_as_of = _validate_timestamp(self.as_of)

            if type(self.probe_history) not in (tuple, list):
                raise RetentionRevisitValidationError()
            if len(self.probe_history) > MAX_PROBE_HISTORY:
                raise RetentionRevisitValidationError()

            val_hist: list[str] = []
            for p in self.probe_history:
                norm_p = _validate_strict_str(p, min_len=1, max_len=128)
                if norm_p not in val_hist:
                    val_hist.append(norm_p)

            if type(self.decision) is not str or self.decision not in (
                "current",
                "revisit_needed",
                "initial_assessment_needed",
                "not_applicable",
            ):
                raise RetentionRevisitValidationError()

            if type(self.dimension_classifications) not in (tuple, list, dict):
                raise RetentionRevisitValidationError()

            val_classes: list[tuple[str, str]] = []
            if isinstance(self.dimension_classifications, (dict, Mapping)):
                for d in LEARNER_DIMENSIONS:
                    if d in self.dimension_classifications:
                        c_val = str(self.dimension_classifications[d])
                        if c_val not in EvidenceClassification._value2member_map_:
                            raise RetentionRevisitValidationError()
                        val_classes.append((d, c_val))
            else:
                for pair in self.dimension_classifications:
                    if not isinstance(pair, (tuple, list)) or len(pair) != 2:
                        raise RetentionRevisitValidationError()
                    d, c = pair
                    if type(d) is not str or d not in LEARNER_DIMENSIONS:
                        raise RetentionRevisitValidationError()
                    if type(c) is not str or c not in EvidenceClassification._value2member_map_:
                        raise RetentionRevisitValidationError()
                    val_classes.append((d, c))

            norm_active: str | None = None
            if self.active_probe_id is not None:
                norm_active = _validate_strict_str(
                    self.active_probe_id, min_len=1, max_len=128
                )

            norm_due: datetime | None = None
            if self.revisit_due_at is not None:
                norm_due = _validate_timestamp(self.revisit_due_at)

            norm_opt_in = _validate_strict_bool(self.opt_in)

            object.__setattr__(self, "schema_version", norm_ver)
            object.__setattr__(self, "owner_id", norm_owner)
            object.__setattr__(self, "concept_id", norm_cid)
            object.__setattr__(self, "as_of", norm_as_of)
            object.__setattr__(self, "probe_history", tuple(val_hist))
            object.__setattr__(self, "decision", self.decision)
            object.__setattr__(
                self, "dimension_classifications", tuple(val_classes)
            )
            object.__setattr__(self, "active_probe_id", norm_active)
            object.__setattr__(self, "revisit_due_at", norm_due)
            object.__setattr__(self, "opt_in", norm_opt_in)
        except RetentionRevisitError:
            raise
        except Exception:
            raise RetentionRevisitValidationError() from None

    def __repr__(self) -> str:
        return "RetentionResumeMetadata()"

    def __str__(self) -> str:
        return "RetentionResumeMetadata()"

    def to_dict(self) -> dict[str, Any]:
        """Convert resume metadata to deterministic dictionary representation."""
        return {
            "active_probe_id": self.active_probe_id,
            "as_of": self.as_of.isoformat(),
            "concept_id": str(self.concept_id),
            "decision": self.decision,
            "dimension_classifications": dict(self.dimension_classifications),
            "opt_in": self.opt_in,
            "owner_id": str(self.owner_id),
            "probe_history": list(self.probe_history),
            "revisit_due_at": self.revisit_due_at.isoformat()
            if self.revisit_due_at
            else None,
            "schema_version": self.schema_version,
        }

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> RetentionResumeMetadata:
        """Construct resume metadata from dictionary, rejecting unknown fields."""
        if not isinstance(data, (dict, Mapping)):
            raise RetentionRevisitValidationError()
        allowed = {
            "active_probe_id",
            "as_of",
            "concept_id",
            "decision",
            "dimension_classifications",
            "opt_in",
            "owner_id",
            "probe_history",
            "revisit_due_at",
            "schema_version",
        }
        if set(data.keys()) - allowed:
            raise RetentionRevisitValidationError()
        raw_hist = data.get("probe_history", ())
        hist = tuple(raw_hist) if isinstance(raw_hist, (tuple, list)) else ()
        kwargs = dict(data)
        kwargs["probe_history"] = hist
        if "as_of" in kwargs:
            kwargs["as_of"] = _parse_iso_timestamp(kwargs["as_of"])
        if kwargs.get("revisit_due_at") is not None:
            kwargs["revisit_due_at"] = _parse_iso_timestamp(
                kwargs["revisit_due_at"]
            )
        return cls(**kwargs)


RevisitResumeMetadata = RetentionResumeMetadata


@dataclass(frozen=True, slots=True, repr=False)
class RetentionRevisitRequest:
    """Immutable request for clock-controlled retention and revisit evaluation.

    Attributes:
        owner_id: Strict owner UUID.
        concept_id: Concept node UUID.
        concept_title: Human-readable concept title (untrusted passive text).
        now: Injected timezone-aware UTC datetime. Never wall-clock!
        dimensions: Five-dimensional learner state on this concept.
        probe_history: Deterministic tuple of previously administered probe IDs.
        opt_in: Explicit opt-in flag enabling revisit probe generation.
        policy: Optional custom policy configuration.
        preferred_format: Preferred probe format ('mcq' or 'free_response').
    """

    owner_id: UUID
    concept_id: UUID
    concept_title: str
    now: datetime
    dimensions: RetentionLearnerDimensions
    probe_history: tuple[str, ...] = ()
    opt_in: bool = False
    policy: RetentionRevisitPolicy = RetentionRevisitPolicy()
    preferred_format: str = "mcq"

    def __post_init__(self) -> None:
        try:
            norm_owner = _validate_exact_uuid(self.owner_id)
            norm_cid = _validate_exact_uuid(self.concept_id)
            norm_title = _validate_strict_str(
                self.concept_title,
                min_len=MIN_TITLE_CHARS,
                max_len=MAX_TITLE_CHARS,
            )
            norm_now = _validate_timestamp(self.now)

            if type(self.dimensions) is not RetentionLearnerDimensions:
                raise RetentionRevisitValidationError()

            # Verify causal timeline: evidence or last_assessed_at cannot be in the future
            for dim_record in self.dimensions:
                if (
                    dim_record.last_assessed_at is not None
                    and dim_record.last_assessed_at > norm_now
                ):
                    raise RetentionRevisitValidationError()
                for ev in dim_record.evidence:
                    if ev.observed_at > norm_now:
                        raise RetentionRevisitValidationError()

            if type(self.probe_history) not in (tuple, list):
                raise RetentionRevisitValidationError()
            if len(self.probe_history) > MAX_PROBE_HISTORY:
                raise RetentionRevisitValidationError()

            val_hist: list[str] = []
            for p in self.probe_history:
                norm_p = _validate_strict_str(p, min_len=1, max_len=128)
                if norm_p not in val_hist:
                    val_hist.append(norm_p)

            norm_opt_in = _validate_strict_bool(self.opt_in)

            if type(self.policy) is not RetentionRevisitPolicy:
                raise RetentionRevisitValidationError()

            if type(self.preferred_format) is not str or self.preferred_format not in (
                "mcq",
                "free_response",
            ):
                raise RetentionRevisitValidationError()

            object.__setattr__(self, "owner_id", norm_owner)
            object.__setattr__(self, "concept_id", norm_cid)
            object.__setattr__(self, "concept_title", norm_title)
            object.__setattr__(self, "now", norm_now)
            object.__setattr__(self, "dimensions", self.dimensions)
            object.__setattr__(self, "probe_history", tuple(val_hist))
            object.__setattr__(self, "opt_in", norm_opt_in)
            object.__setattr__(self, "policy", self.policy)
            object.__setattr__(self, "preferred_format", self.preferred_format)
        except RetentionRevisitError:
            raise
        except Exception:
            raise RetentionRevisitValidationError() from None

    def __repr__(self) -> str:
        return "RetentionRevisitRequest()"

    def __str__(self) -> str:
        return "RetentionRevisitRequest()"

    def to_dict(self) -> dict[str, Any]:
        """Convert request to deterministic dictionary representation."""
        return {
            "concept_id": str(self.concept_id),
            "concept_title": self.concept_title,
            "dimensions": self.dimensions.to_dict(),
            "now": self.now.isoformat(),
            "opt_in": self.opt_in,
            "owner_id": str(self.owner_id),
            "policy": self.policy.to_dict(),
            "preferred_format": self.preferred_format,
            "probe_history": list(self.probe_history),
        }

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> RetentionRevisitRequest:
        """Construct request from dictionary, rejecting unknown fields."""
        if not isinstance(data, (dict, Mapping)):
            raise RetentionRevisitValidationError()
        allowed = {
            "concept_id",
            "concept_title",
            "dimensions",
            "now",
            "opt_in",
            "owner_id",
            "policy",
            "preferred_format",
            "probe_history",
        }
        if set(data.keys()) - allowed:
            raise RetentionRevisitValidationError()
        raw_dims = data["dimensions"]
        dims = (
            RetentionLearnerDimensions.from_dict(raw_dims)
            if isinstance(raw_dims, (dict, Mapping))
            else raw_dims
        )
        raw_pol = data.get("policy", RetentionRevisitPolicy())
        pol = (
            RetentionRevisitPolicy.from_dict(raw_pol)
            if isinstance(raw_pol, (dict, Mapping))
            else raw_pol
        )
        raw_hist = data.get("probe_history", ())
        hist = tuple(raw_hist) if isinstance(raw_hist, (tuple, list)) else ()
        kwargs = dict(data)
        kwargs["dimensions"] = dims
        kwargs["policy"] = pol
        kwargs["probe_history"] = hist
        if "now" in kwargs:
            kwargs["now"] = _parse_iso_timestamp(kwargs["now"])
        return cls(**kwargs)


RevisitRequest = RetentionRevisitRequest


@dataclass(frozen=True, slots=True, repr=False)
class RetentionRevisitResult:
    """Immutable result of clock-driven retention and revisit evaluation.

    Attributes:
        owner_id: Strict owner UUID.
        concept_id: Concept node UUID.
        evaluated_at: Injected UTC timestamp when evaluation occurred.
        decision: Evaluated RetentionRevisitDecision.
        dimensions: Classified five-dimensional learner assessment state.
        scheduled_probes: Deterministic tuple of scheduled RevisitProbes.
        probe_history: Deterministic tuple of administered probe IDs.
        next_earliest_due_at: Optional earliest timestamp when any dimension is due.
        opt_in: Whether opt-in revisit probes were active.
        reasoning_summary: Sanitized summary explanation of the retention decision.
        resume_metadata: Resumable metadata containing probe history and state.
    """

    owner_id: UUID
    concept_id: UUID
    evaluated_at: datetime
    decision: RetentionRevisitDecision
    dimensions: RetentionLearnerDimensions
    scheduled_probes: tuple[RevisitProbe, ...] = ()
    probe_history: tuple[str, ...] = ()
    next_earliest_due_at: datetime | None = None
    opt_in: bool = False
    reasoning_summary: str = ""
    resume_metadata: RetentionResumeMetadata = ...  # type: ignore[assignment]

    def __post_init__(self) -> None:
        try:
            norm_owner = _validate_exact_uuid(self.owner_id)
            norm_cid = _validate_exact_uuid(self.concept_id)
            norm_eval_at = _validate_timestamp(self.evaluated_at)

            if not isinstance(self.decision, RetentionRevisitDecision):
                raise RetentionRevisitValidationError()
            if type(self.dimensions) is not RetentionLearnerDimensions:
                raise RetentionRevisitValidationError()

            if type(self.scheduled_probes) not in (tuple, list):
                raise RetentionRevisitValidationError()
            val_probes: list[RevisitProbe] = []
            for p in self.scheduled_probes:
                if type(p) is not RevisitProbe:
                    if isinstance(p, (dict, Mapping)):
                        p = RevisitProbe.from_dict(p)
                    else:
                        raise RetentionRevisitValidationError()
                if p.owner_id != norm_owner or p.concept_id != norm_cid:
                    raise RetentionRevisitValidationError()
                val_probes.append(p)

            if type(self.probe_history) not in (tuple, list):
                raise RetentionRevisitValidationError()

            norm_due: datetime | None = None
            if self.next_earliest_due_at is not None:
                norm_due = _validate_timestamp(self.next_earliest_due_at)

            norm_opt_in = _validate_strict_bool(self.opt_in)
            norm_summary = _validate_strict_str(
                self.reasoning_summary,
                min_len=0,
                max_len=MAX_SUMMARY_CHARS,
                allow_whitespace_only=True,
            )

            res_meta = self.resume_metadata
            if type(res_meta) is not RetentionResumeMetadata:
                if isinstance(res_meta, (dict, Mapping)):
                    res_meta = RetentionResumeMetadata.from_dict(res_meta)
                else:
                    active_pid = val_probes[0].probe_id if val_probes else None
                    dim_classes = tuple(
                        (d, getattr(self.dimensions, d).classification.value)
                        for d in LEARNER_DIMENSIONS
                    )
                    res_meta = RetentionResumeMetadata(
                        owner_id=norm_owner,
                        concept_id=norm_cid,
                        as_of=norm_eval_at,
                        schema_version=SCHEMA_VERSION,
                        probe_history=tuple(self.probe_history),
                        decision=self.decision.value,
                        dimension_classifications=dim_classes,
                        active_probe_id=active_pid,
                        revisit_due_at=norm_due,
                        opt_in=norm_opt_in,
                    )

            if res_meta.owner_id != norm_owner or res_meta.concept_id != norm_cid:
                raise RetentionRevisitValidationError()

            object.__setattr__(self, "owner_id", norm_owner)
            object.__setattr__(self, "concept_id", norm_cid)
            object.__setattr__(self, "evaluated_at", norm_eval_at)
            object.__setattr__(self, "decision", self.decision)
            object.__setattr__(self, "dimensions", self.dimensions)
            object.__setattr__(self, "scheduled_probes", tuple(val_probes))
            object.__setattr__(self, "probe_history", tuple(self.probe_history))
            object.__setattr__(self, "next_earliest_due_at", norm_due)
            object.__setattr__(self, "opt_in", norm_opt_in)
            object.__setattr__(self, "reasoning_summary", norm_summary)
            object.__setattr__(self, "resume_metadata", res_meta)
        except RetentionRevisitError:
            raise
        except Exception:
            raise RetentionRevisitValidationError() from None

    def __repr__(self) -> str:
        return "RetentionRevisitResult()"

    def __str__(self) -> str:
        return "RetentionRevisitResult()"

    def to_dict(self) -> dict[str, Any]:
        """Convert result to deterministic dictionary representation."""
        return {
            "concept_id": str(self.concept_id),
            "decision": self.decision.value,
            "dimensions": self.dimensions.to_dict(),
            "evaluated_at": self.evaluated_at.isoformat(),
            "next_earliest_due_at": self.next_earliest_due_at.isoformat()
            if self.next_earliest_due_at
            else None,
            "opt_in": self.opt_in,
            "owner_id": str(self.owner_id),
            "probe_history": list(self.probe_history),
            "reasoning_summary": self.reasoning_summary,
            "resume_metadata": self.resume_metadata.to_dict(),
            "scheduled_probes": [p.to_dict() for p in self.scheduled_probes],
        }

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> RetentionRevisitResult:
        """Construct result from dictionary, rejecting unknown fields."""
        if not isinstance(data, (dict, Mapping)):
            raise RetentionRevisitValidationError()
        allowed = {
            "concept_id",
            "decision",
            "dimensions",
            "evaluated_at",
            "next_earliest_due_at",
            "opt_in",
            "owner_id",
            "probe_history",
            "reasoning_summary",
            "resume_metadata",
            "scheduled_probes",
        }
        if set(data.keys()) - allowed:
            raise RetentionRevisitValidationError()
        raw_dims = data["dimensions"]
        dims = (
            RetentionLearnerDimensions.from_dict(raw_dims)
            if isinstance(raw_dims, (dict, Mapping))
            else raw_dims
        )
        raw_probes = data.get("scheduled_probes", ())
        probes = tuple(
            RevisitProbe.from_dict(p) if isinstance(p, (dict, Mapping)) else p
            for p in raw_probes
        )
        raw_meta = data.get("resume_metadata")
        meta = (
            RetentionResumeMetadata.from_dict(raw_meta)
            if isinstance(raw_meta, (dict, Mapping))
            else raw_meta
        )
        dec_str = data["decision"]
        if dec_str not in RetentionRevisitDecision._value2member_map_:
            raise RetentionRevisitValidationError()
        dec = RetentionRevisitDecision(dec_str)
        raw_hist = data.get("probe_history", ())
        hist = tuple(raw_hist) if isinstance(raw_hist, (tuple, list)) else ()

        kwargs = dict(data)
        kwargs["dimensions"] = dims
        kwargs["scheduled_probes"] = probes
        kwargs["resume_metadata"] = meta
        kwargs["decision"] = dec
        kwargs["probe_history"] = hist
        if "evaluated_at" in kwargs:
            kwargs["evaluated_at"] = _parse_iso_timestamp(kwargs["evaluated_at"])
        if kwargs.get("next_earliest_due_at") is not None:
            kwargs["next_earliest_due_at"] = _parse_iso_timestamp(
                kwargs["next_earliest_due_at"]
            )
        return cls(**kwargs)


RevisitResult = RetentionRevisitResult


# =============================================================================
# Pure Evaluation Functions
# =============================================================================

def classify_dimension_evidence(
    dim_record: RetentionDimensionRecord,
    *,
    now: datetime,
    policy: RetentionRevisitPolicy = RetentionRevisitPolicy(),
) -> RetentionDimensionRecord:
    """Classify dimension evidence as fresh, stale, uncertain, unknown, or not_applicable.

    Preserves strong current dimensions without flattening or inferring unsupported mastery.
    """
    if type(dim_record) is not RetentionDimensionRecord:
        raise RetentionRevisitValidationError()
    norm_now = _validate_timestamp(now)
    if type(policy) is not RetentionRevisitPolicy:
        raise RetentionRevisitValidationError()

    if dim_record.state == "not_applicable":
        return RetentionDimensionRecord(
            dimension=dim_record.dimension,
            state="not_applicable",
            classification=EvidenceClassification.NOT_APPLICABLE,
            description=dim_record.description,
            evidence=dim_record.evidence,
            confidence=dim_record.confidence,
            uncertainty=dim_record.uncertainty,
            is_uncertain=False,
            uncertainty_reason=dim_record.uncertainty_reason,
            repetition_count=dim_record.repetition_count,
            last_assessed_at=dim_record.last_assessed_at,
            next_due_at=None,
            interval_seconds=None,
            retention_score=None,
        )

    if dim_record.state == "unknown" or (
        len(dim_record.evidence) == 0 and dim_record.last_assessed_at is None
    ):
        return RetentionDimensionRecord(
            dimension=dim_record.dimension,
            state="unknown",
            classification=EvidenceClassification.UNKNOWN,
            description=dim_record.description,
            evidence=dim_record.evidence,
            confidence=dim_record.confidence,
            uncertainty=dim_record.uncertainty,
            is_uncertain=True,
            uncertainty_reason=dim_record.uncertainty_reason,
            repetition_count=dim_record.repetition_count,
            last_assessed_at=None,
            next_due_at=None,
            interval_seconds=None,
            retention_score=None,
        )

    # State is 'assessed'
    has_flaw = any(not e.is_sound for e in dim_record.evidence)
    has_uncertainty_flag = dim_record.is_uncertain
    exceeds_uncertainty_threshold = (
        dim_record.uncertainty is not None
        and dim_record.uncertainty > policy.uncertainty_threshold
    )
    below_confidence_threshold = (
        dim_record.confidence is not None
        and dim_record.confidence < policy.confidence_threshold
    )

    is_uncertain = (
        has_flaw
        or has_uncertainty_flag
        or exceeds_uncertainty_threshold
        or below_confidence_threshold
    )

    if is_uncertain:
        # Uncertain understanding: reset interval to base interval and mark due immediately
        interval = float(policy.base_interval_seconds)
        rscore: float | None = None
        if dim_record.confidence is not None:
            rscore = round(min(dim_record.confidence, 0.4), 4)

        return RetentionDimensionRecord(
            dimension=dim_record.dimension,
            state="assessed",
            classification=EvidenceClassification.UNCERTAIN,
            description=dim_record.description,
            evidence=dim_record.evidence,
            confidence=dim_record.confidence,
            uncertainty=dim_record.uncertainty,
            is_uncertain=True,
            uncertainty_reason=dim_record.uncertainty_reason
            or "Evidence indicates uncertainty, flawed reasoning, or confidence below threshold",
            repetition_count=dim_record.repetition_count,
            last_assessed_at=dim_record.last_assessed_at,
            next_due_at=norm_now,
            interval_seconds=interval,
            retention_score=rscore,
        )

    # Sound evidence with acceptable confidence/uncertainty
    interval = calculate_revisit_interval(
        dim_record.repetition_count,
        base_interval_seconds=policy.base_interval_seconds,
        backoff_factor=policy.backoff_factor,
        max_interval_seconds=policy.max_interval_seconds,
    )

    last_at = dim_record.last_assessed_at
    if last_at is None:
        # If assessed but timestamp was missing, it is immediately stale
        return RetentionDimensionRecord(
            dimension=dim_record.dimension,
            state="assessed",
            classification=EvidenceClassification.STALE,
            description=dim_record.description,
            evidence=dim_record.evidence,
            confidence=dim_record.confidence,
            uncertainty=dim_record.uncertainty,
            is_uncertain=False,
            uncertainty_reason=dim_record.uncertainty_reason,
            repetition_count=dim_record.repetition_count,
            last_assessed_at=None,
            next_due_at=norm_now,
            interval_seconds=interval,
            retention_score=0.0 if dim_record.confidence is not None else None,
        )

    due_at = last_at + timedelta(seconds=interval)
    elapsed_seconds = (norm_now - last_at).total_seconds()
    decay_factor = 2.0 ** (-max(0.0, elapsed_seconds) / max(1.0, interval))

    calc_rscore: float | None = None
    if dim_record.confidence is not None:
        calc_rscore = round(
            min(1.0, max(0.0, dim_record.confidence * decay_factor)), 4
        )

    if norm_now < due_at:
        # Fresh: Retention is preserved, within interval
        return RetentionDimensionRecord(
            dimension=dim_record.dimension,
            state="assessed",
            classification=EvidenceClassification.FRESH,
            description=dim_record.description,
            evidence=dim_record.evidence,
            confidence=dim_record.confidence,
            uncertainty=dim_record.uncertainty,
            is_uncertain=False,
            uncertainty_reason=dim_record.uncertainty_reason,
            repetition_count=dim_record.repetition_count,
            last_assessed_at=last_at,
            next_due_at=due_at,
            interval_seconds=interval,
            retention_score=calc_rscore,
        )
    else:
        # Stale: Retention interval elapsed, decayed
        return RetentionDimensionRecord(
            dimension=dim_record.dimension,
            state="assessed",
            classification=EvidenceClassification.STALE,
            description=dim_record.description,
            evidence=dim_record.evidence,
            confidence=dim_record.confidence,
            uncertainty=dim_record.uncertainty,
            is_uncertain=False,
            uncertainty_reason=dim_record.uncertainty_reason,
            repetition_count=dim_record.repetition_count,
            last_assessed_at=last_at,
            next_due_at=due_at,
            interval_seconds=interval,
            retention_score=calc_rscore,
        )


def generate_revisit_probe(
    owner_id: UUID,
    concept_id: UUID,
    concept_title: str,
    target_dimension: str,
    *,
    now: datetime,
    repetition_count: int | None = 0,
    preferred_format: str = "mcq",
    probe_history: Sequence[str] = (),
    due_at: datetime | None = None,
) -> RevisitProbe:
    """Deterministically generate a diagnostic revisit probe for a stale or uncertain dimension."""
    norm_owner = _validate_exact_uuid(owner_id)
    norm_cid = _validate_exact_uuid(concept_id)
    norm_title = _validate_strict_str(
        concept_title, min_len=MIN_TITLE_CHARS, max_len=MAX_TITLE_CHARS
    )
    norm_now = _validate_timestamp(now)
    norm_due = _validate_timestamp(due_at) if due_at is not None else norm_now

    if (
        type(target_dimension) is not str
        or target_dimension not in LEARNER_DIMENSIONS
    ):
        raise RetentionRevisitValidationError()

    if (
        type(preferred_format) is not str
        or preferred_format not in ("mcq", "free_response")
    ):
        raise RetentionRevisitValidationError()

    reps = (
        _validate_strict_int(
            repetition_count, min_val=0, max_val=MAX_REPETITION_COUNT
        )
        if repetition_count is not None
        else 0
    )

    # Derive deterministic probe ID avoiding previous probes in history
    salt = 0
    probe_id = ""
    while salt < 20:
        token = (
            f"{norm_owner}:{norm_cid}:{target_dimension}:{SCHEMA_VERSION}:{reps}:{salt}"
        )
        h = hashlib.sha256(token.encode("utf-8")).hexdigest()[:32]
        cand_id = f"rev_{h}"
        if cand_id not in probe_history:
            probe_id = cand_id
            break
        salt += 1

    if not probe_id:
        h = hashlib.sha256(
            f"{norm_owner}:{norm_cid}:{target_dimension}:final".encode("utf-8")
        ).hexdigest()[:32]
        probe_id = f"rev_{h}"

    prompt: str
    options: tuple[str, ...]

    if target_dimension == "recognition":
        if preferred_format == "mcq":
            prompt = (
                f"Which statement best defines the fundamental concept of '{norm_title}'?"
            )
            options = (
                f"The canonical and verified definition of {norm_title}.",
                f"A common misconception confusing {norm_title} with unrelated effects.",
                f"An approximation that only holds under non-physical boundary conditions.",
                f"A formal definition applying exclusively to disjoint domain problems.",
            )
        else:
            prompt = (
                f"State the primary definition and distinguishing properties of '{norm_title}'."
            )
            options = ()
    elif target_dimension == "conceptual_intuition":
        if preferred_format == "mcq":
            prompt = (
                f"What is the physical and conceptual intuition underlying '{norm_title}'?"
            )
            options = (
                f"The core intuitive principle explaining why {norm_title} behaves as observed.",
                f"An intuitive heuristic that incorrectly predicts opposite directional behavior.",
                f"A static assumption ignoring dynamic equilibrium in {norm_title}.",
                f"A superficial analogy that breaks down at the first non-trivial edge case.",
            )
        else:
            prompt = (
                f"Explain the intuitive mechanism of '{norm_title}' and describe how it behaves under varying conditions."
            )
            options = ()
    elif target_dimension == "formal_derivation":
        if preferred_format == "mcq":
            prompt = (
                f"Which formal statement correctly captures the derivation steps for '{norm_title}'?"
            )
            options = (
                f"The valid deduction grounded directly in foundational governing equations.",
                f"A flawed derivation step that introduces an invalid boundary cancellation.",
                f"An incomplete derivation omitting necessary conservation constraints.",
                f"An expression with dimensional inconsistency across its fundamental units.",
            )
        else:
            prompt = (
                f"Outline the formal mathematical or logical derivation governing '{norm_title}'."
            )
            options = ()
    elif target_dimension == "problem_solving":
        if preferred_format == "mcq":
            prompt = (
                f"When applying '{norm_title}' to solve a novel target problem, what is the correct approach?"
            )
            options = (
                f"Identify system constraints, select the valid governing relation, and solve for the unknown.",
                f"Apply a memorized formula without verifying prerequisite boundary conditions.",
                f"Assume trivial zero-boundary values regardless of active initial conditions.",
                f"Invert dependent and independent variables before formulating equations.",
            )
        else:
            prompt = (
                f"Describe the step-by-step method to solve a concrete problem using '{norm_title}', explaining your intermediate reasoning."
            )
            options = ()
    else:  # retention
        if preferred_format == "mcq":
            prompt = (
                f"Which key invariant of '{norm_title}' remains consistently true across all valid applications?"
            )
            options = (
                f"The fundamental invariant relation that holds across all admissible domain states.",
                f"A temporary condition that only applies prior to reaching steady-state.",
                f"A historical conjecture that has since been refuted by experimental evidence.",
                f"An empirical rule-of-thumb that fails under extreme parameter regimes.",
            )
        else:
            prompt = (
                f"From memory, recall and summarize the core principles, governing constraints, and edge cases of '{norm_title}'."
            )
            options = ()

    return RevisitProbe(
        probe_id=probe_id,
        owner_id=norm_owner,
        concept_id=norm_cid,
        target_dimension=target_dimension,
        format=preferred_format,
        prompt=prompt,
        options=options,
        requires_reasoning=True,
        reasoning_prompt="Please elaborate on your step-by-step thinking process and explain the reasoning behind your answer.",
        is_opt_in=True,
        scheduled_at=norm_now,
        due_at=norm_due,
    )


def evaluate_retention_revisit(
    request: RetentionRevisitRequest,
) -> RetentionRevisitResult:
    """Execute pure clock-driven retention evaluation and revisit probe scheduling.

    Args:
        request: Validated RetentionRevisitRequest.

    Returns:
        Deterministic RetentionRevisitResult.
    """
    if type(request) is not RetentionRevisitRequest:
        raise RetentionRevisitValidationError()

    now = request.now
    policy = request.policy
    is_opt_in = request.opt_in or policy.opt_in

    classified_dims_map: dict[str, RetentionDimensionRecord] = {}
    for d in LEARNER_DIMENSIONS:
        orig_dim = getattr(request.dimensions, d)
        classified_dims_map[d] = classify_dimension_evidence(
            orig_dim, now=now, policy=policy
        )

    classified_dimensions = RetentionLearnerDimensions(**classified_dims_map)

    # Determine concept-level decision
    applicable_records = [
        r
        for r in classified_dimensions
        if r.classification != EvidenceClassification.NOT_APPLICABLE
    ]

    decision: RetentionRevisitDecision
    if not applicable_records:
        decision = RetentionRevisitDecision.NOT_APPLICABLE
    elif all(
        r.classification == EvidenceClassification.UNKNOWN
        for r in applicable_records
    ):
        decision = RetentionRevisitDecision.INITIAL_ASSESSMENT_NEEDED
    elif any(
        r.classification
        in (EvidenceClassification.STALE, EvidenceClassification.UNCERTAIN)
        for r in applicable_records
    ):
        decision = RetentionRevisitDecision.REVISIT_NEEDED
    elif all(
        r.classification == EvidenceClassification.FRESH
        for r in applicable_records
    ):
        decision = RetentionRevisitDecision.CURRENT
    else:
        # Mix of fresh and unknown
        decision = RetentionRevisitDecision.INITIAL_ASSESSMENT_NEEDED

    # Schedule revisit probes: strictly opt-in, only for stale/uncertain dimensions
    scheduled_probes: list[RevisitProbe] = []
    if is_opt_in and decision == RetentionRevisitDecision.REVISIT_NEEDED:
        for d in LEARNER_DIMENSIONS:
            record = classified_dimensions[d]
            if record.classification in (
                EvidenceClassification.STALE,
                EvidenceClassification.UNCERTAIN,
            ):
                probe = generate_revisit_probe(
                    owner_id=request.owner_id,
                    concept_id=request.concept_id,
                    concept_title=request.concept_title,
                    target_dimension=d,
                    now=now,
                    repetition_count=record.repetition_count,
                    preferred_format=request.preferred_format,
                    probe_history=request.probe_history
                    + tuple(p.probe_id for p in scheduled_probes),
                    due_at=record.next_due_at,
                )
                scheduled_probes.append(probe)
                if len(scheduled_probes) >= policy.max_probes:
                    break

    # Calculate earliest next due date across applicable dimensions
    due_dates = [
        r.next_due_at
        for r in applicable_records
        if r.next_due_at is not None
    ]
    next_earliest_due = min(due_dates) if due_dates else None

    # Deterministic summary
    stale_count = sum(
        1
        for r in applicable_records
        if r.classification == EvidenceClassification.STALE
    )
    uncertain_count = sum(
        1
        for r in applicable_records
        if r.classification == EvidenceClassification.UNCERTAIN
    )
    fresh_count = sum(
        1
        for r in applicable_records
        if r.classification == EvidenceClassification.FRESH
    )

    if decision == RetentionRevisitDecision.CURRENT:
        summary = (
            f"All {fresh_count} applicable dimensions are fresh; retention is confirmed current with no revisit required."
        )
    elif decision == RetentionRevisitDecision.REVISIT_NEEDED:
        if is_opt_in:
            summary = (
                f"Revisit needed ({stale_count} stale, {uncertain_count} uncertain); "
                f"{len(scheduled_probes)} revisit probe(s) scheduled under opt-in policy."
            )
        else:
            summary = (
                f"Revisit needed ({stale_count} stale, {uncertain_count} uncertain); "
                f"revisit probes suppressed because opt-in is disabled."
            )
    elif decision == RetentionRevisitDecision.INITIAL_ASSESSMENT_NEEDED:
        summary = "Initial teaching or diagnostic assessment needed; concept understanding unassessed."
    else:
        summary = "All dimensions marked not applicable for this concept."

    dim_classes = tuple(
        (d, classified_dimensions[d].classification.value)
        for d in LEARNER_DIMENSIONS
    )
    active_pid = scheduled_probes[0].probe_id if scheduled_probes else None
    all_probe_history = request.probe_history + tuple(
        p.probe_id for p in scheduled_probes
    )

    resume_metadata = RetentionResumeMetadata(
        owner_id=request.owner_id,
        concept_id=request.concept_id,
        as_of=now,
        schema_version=SCHEMA_VERSION,
        probe_history=all_probe_history,
        decision=decision.value,
        dimension_classifications=dim_classes,
        active_probe_id=active_pid,
        revisit_due_at=next_earliest_due,
        opt_in=is_opt_in,
    )

    return RetentionRevisitResult(
        owner_id=request.owner_id,
        concept_id=request.concept_id,
        evaluated_at=now,
        decision=decision,
        dimensions=classified_dimensions,
        scheduled_probes=tuple(scheduled_probes),
        probe_history=all_probe_history,
        next_earliest_due_at=next_earliest_due,
        opt_in=is_opt_in,
        reasoning_summary=summary,
        resume_metadata=resume_metadata,
    )


evaluate = evaluate_retention_revisit


# =============================================================================
# Deterministic Serialization and Resume Functions
# =============================================================================

def serialize_retention_revisit_result(result: RetentionRevisitResult) -> str:
    """Serialize RetentionRevisitResult to deterministic sorted JSON string."""
    if type(result) is not RetentionRevisitResult:
        raise RetentionRevisitValidationError()
    return json.dumps(result.to_dict(), sort_keys=True, indent=2)


def deserialize_retention_revisit_result(json_str: str) -> RetentionRevisitResult:
    """Deserialize RetentionRevisitResult from JSON string, verifying schema version."""
    if type(json_str) is not str or isinstance(json_str, bool):
        raise RetentionRevisitValidationError()
    try:
        data = json.loads(json_str)
    except Exception:
        raise RetentionRevisitValidationError() from None

    if not isinstance(data, (dict, Mapping)):
        raise RetentionRevisitValidationError()
    resume_meta = data.get("resume_metadata")
    if isinstance(resume_meta, (dict, Mapping)):
        ver = resume_meta.get("schema_version")
        if ver != SCHEMA_VERSION:
            raise RetentionRevisitValidationError()

    return RetentionRevisitResult.from_dict(data)


def serialize_resume_metadata(metadata: RetentionResumeMetadata) -> str:
    """Serialize RetentionResumeMetadata to deterministic sorted JSON string."""
    if type(metadata) is not RetentionResumeMetadata:
        raise RetentionRevisitValidationError()
    return json.dumps(metadata.to_dict(), sort_keys=True, indent=2)


def deserialize_resume_metadata(json_str: str) -> RetentionResumeMetadata:
    """Deserialize RetentionResumeMetadata from JSON string, verifying schema version."""
    if type(json_str) is not str or isinstance(json_str, bool):
        raise RetentionRevisitValidationError()
    try:
        data = json.loads(json_str)
    except Exception:
        raise RetentionRevisitValidationError() from None

    if not isinstance(data, (dict, Mapping)):
        raise RetentionRevisitValidationError()
    ver = data.get("schema_version")
    if ver != SCHEMA_VERSION:
        raise RetentionRevisitValidationError()

    return RetentionResumeMetadata.from_dict(data)
