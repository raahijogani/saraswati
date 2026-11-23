"""Pure, bounded target-concept resolution contract for the lesson-planning pipeline.

Architectural and safety boundaries:
1. Pure contract boundary:
   Defines frozen, slotted immutable request and result DTOs, strict input validators,
   and deterministic candidate resolution. Does not perform HTTP routing, database queries,
   LLM or AI provider calls, plan persistence, or background task scheduling.
2. Server-bound owner identity:
   Owner identity (owner_id: UUID) is strictly validated against canonical lowercase 36-char
   UUID representations. Bool, int, float, and UUID subclasses are rejected. Candidates must
   match the request owner scope; merging candidates across owner scopes is strictly prohibited.
3. Untrusted passive text and prompt-injection rejection:
   Topic text, candidate titles, descriptions, citation locators, and quotes are treated
   strictly as untrusted passive data strings. Executable code, shell commands, directory
   traversals, script tags, and prompt-injection attacks are rejected with
   TargetResolutionSecurityError.
4. Deterministic normalization and deduplication:
   Candidates are deterministically normalized and deduplicated by canonical concept key.
   All valid citation and provenance records across duplicates are preserved, deduplicated,
   and deterministically sorted.
5. Strict provenance enforcement:
   Source-backed candidates must have non-empty, valid provenance locators referencing
   approved source kinds. Fabricated or missing provenance is strictly rejected.
6. Closed decision statuses:
   Resolution outcomes adhere to closed decision statuses (resolved, ambiguous, uncertain,
   unresolved) and structured unresolved reasons.
7. Fixed redacted errors:
   All validation and security exceptions use constant sanitized error messages with
   suppressed causes (from None) to prevent leaking caller parameters, canaries, or diagnostics.
8. Canary protection and redaction:
   DTO repr and str implementations return constant, redacted strings to prevent leaking
   untrusted text, canaries, or sensitive prompts into logs or tracebacks.
9. Deterministic serialization:
   Provides canonical JSON serialization with sorted keys and normalized representations
   for reproducible transport, strictly rejecting unknown fields upon deserialization.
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

__all__ = [
    "DEFAULT_AMBIGUITY_THRESHOLD",
    "DEFAULT_CONFIDENCE_THRESHOLD",
    "MAX_CANDIDATES",
    "MAX_CONCEPT_TITLE_CHARS",
    "MAX_DESCRIPTION_CHARS",
    "MAX_EXACT_QUOTE_CHARS",
    "MAX_LOCATOR_CHARS",
    "MAX_PROVENANCE_PER_CANDIDATE",
    "MAX_SOURCE_ID_CHARS",
    "MAX_TOPIC_CHARS",
    "MIN_CONCEPT_TITLE_CHARS",
    "MIN_EXACT_QUOTE_CHARS",
    "MIN_LOCATOR_CHARS",
    "MIN_SOURCE_ID_CHARS",
    "MIN_TOPIC_CHARS",
    "TARGET_RESOLUTION_ERROR_MESSAGE",
    "TARGET_RESOLUTION_SECURITY_ERROR_MESSAGE",
    "TARGET_RESOLUTION_VALIDATION_ERROR_MESSAGE",
    "ResolvedTargetConcept",
    "TargetConceptCandidate",
    "TargetConceptProvenance",
    "TargetConceptResolutionRequest",
    "TargetConceptResolutionResult",
    "TargetResolutionError",
    "TargetResolutionSecurityError",
    "TargetResolutionStatus",
    "TargetResolutionValidationError",
    "UnresolvedReason",
    "deduplicate_candidates",
    "deserialize_resolution_request",
    "deserialize_resolution_result",
    "normalize_concept_key",
    "resolve_target_concept",
    "serialize_resolution_request",
    "serialize_resolution_result",
]

# =============================================================================
# Limits and Constants
# =============================================================================

MIN_TOPIC_CHARS: Final[int] = 1
MAX_TOPIC_CHARS: Final[int] = 512

MIN_CONCEPT_TITLE_CHARS: Final[int] = 1
MAX_CONCEPT_TITLE_CHARS: Final[int] = 256

MAX_DESCRIPTION_CHARS: Final[int] = 4096

MIN_SOURCE_ID_CHARS: Final[int] = 1
MAX_SOURCE_ID_CHARS: Final[int] = 512

MIN_LOCATOR_CHARS: Final[int] = 1
MAX_LOCATOR_CHARS: Final[int] = 1024

MIN_EXACT_QUOTE_CHARS: Final[int] = 1
MAX_EXACT_QUOTE_CHARS: Final[int] = 2048

MAX_CANDIDATES: Final[int] = 64
MAX_PROVENANCE_PER_CANDIDATE: Final[int] = 64

DEFAULT_CONFIDENCE_THRESHOLD: Final[float] = 0.5
DEFAULT_AMBIGUITY_THRESHOLD: Final[float] = 0.05

TARGET_RESOLUTION_ERROR_MESSAGE: Final[str] = "Target concept resolution error"
TARGET_RESOLUTION_VALIDATION_ERROR_MESSAGE: Final[str] = (
    "Invalid target concept resolution request"
)
TARGET_RESOLUTION_SECURITY_ERROR_MESSAGE: Final[str] = (
    "Target concept resolution security policy violation"
)

_CANONICAL_UUID_RE: Final[re.Pattern[str]] = re.compile(
    r"\A[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}\Z"
)

# =============================================================================
# Security Scanning Patterns
# =============================================================================

# Executable code and Python patterns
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

# Paths and Directory Traversal
_RE_TRAVERSAL: Final[re.Pattern[str]] = re.compile(r"(\.\./|\.\.\\|/\.\.)")
_RE_SENSITIVE_PATHS: Final[re.Pattern[str]] = re.compile(
    r"(?i)(/etc/|/var/|/tmp/|/bin/|/usr/|/root/|/home/|~/[.]|/[.]ssh|/[.]env)"
)

# Shell Commands and Syntax Injection
_RE_SHELL_COMMANDS: Final[re.Pattern[str]] = re.compile(
    r"(?i)\b(rm\s+-[a-z]*r[a-z]*f|rmdir|sudo\s+|chmod\s+|chown\s+|kill\s+|bash\s+-c|sh\s+-c|powershell|cmd\.exe)\b"
)
_RE_SHELL_CHAINING: Final[re.Pattern[str]] = re.compile(
    r"(;|&&|\|\||\|)\s*(rm|sh|bash|cat|ls|curl|wget|python|ruby|perl|chmod)\b"
)
_RE_COMMAND_SUBST: Final[re.Pattern[str]] = re.compile(r"(\$\([^\)]+\)|`[^`]+`)")

# HTML and Script Tag Injection
_RE_SCRIPT_TAG: Final[re.Pattern[str]] = re.compile(r"(?i)<\s*script\b")

# Prompt Injection Patterns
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


class TargetResolutionError(ValueError):
    """Base exception for target concept resolution.

    Enforces a constant sanitized error message and suppresses cause and context
    to prevent leaking parameters, untrusted text, or internal diagnostics.
    """

    _MESSAGE: Final[str] = TARGET_RESOLUTION_ERROR_MESSAGE

    def __init__(self, *args: object, **kwargs: object) -> None:
        super().__init__(self._MESSAGE)
        self.__cause__ = None
        self.__context__ = None
        self.__suppress_context__ = True

    def __str__(self) -> str:
        return self._MESSAGE

    def __repr__(self) -> str:
        return f"{self.__class__.__name__}({self._MESSAGE!r})"


class TargetResolutionValidationError(TargetResolutionError):
    """Raised when resolution inputs, candidate bounds, or types fail validation."""

    _MESSAGE: Final[str] = TARGET_RESOLUTION_VALIDATION_ERROR_MESSAGE


class TargetResolutionSecurityError(TargetResolutionValidationError):
    """Raised when unsafe executable code, shell injection, or prompt injection is detected."""

    _MESSAGE: Final[str] = TARGET_RESOLUTION_SECURITY_ERROR_MESSAGE


# =============================================================================
# Closed Enums
# =============================================================================


class TargetResolutionStatus(StrEnum):
    """Closed enumeration of target concept resolution decision statuses."""

    RESOLVED = "resolved"
    AMBIGUOUS = "ambiguous"
    UNCERTAIN = "uncertain"
    UNRESOLVED = "unresolved"


class UnresolvedReason(StrEnum):
    """Closed enumeration of reasons why target concept resolution remained unresolved."""

    NO_CANDIDATES = "no_candidates"
    AMBIGUOUS_CANDIDATES = "ambiguous_candidates"
    LOW_CONFIDENCE = "low_confidence"
    UNCERTAIN_INTENT = "uncertain_intent"
    CONFLICTING_EVIDENCE = "conflicting_evidence"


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
        raise TargetResolutionSecurityError()

    for pattern in _RE_PROMPT_INJECTIONS:
        if pattern.search(text):
            raise TargetResolutionSecurityError()


def _validate_exact_uuid(val: Any) -> UUID:
    """Validate exact UUID instance or canonical lowercase 36-char UUID string."""
    if type(val) is UUID and not isinstance(val, bool):
        if not (0 <= val.int < (1 << 128)):
            raise TargetResolutionValidationError()
        return val

    if type(val) is str and not isinstance(val, bool):
        if len(val) != 36 or not _CANONICAL_UUID_RE.fullmatch(val):
            raise TargetResolutionValidationError()
        try:
            parsed = UUID(val)
            if str(parsed) != val:
                raise TargetResolutionValidationError()
            return parsed
        except Exception:
            raise TargetResolutionValidationError() from None

    raise TargetResolutionValidationError()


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
        raise TargetResolutionValidationError()
    cleaned = val.strip() if strip else val
    length = len(cleaned)
    if length < min_len or length > max_len:
        raise TargetResolutionValidationError()
    if "\x00" in cleaned:
        raise TargetResolutionValidationError()
    for ch in cleaned:
        code = ord(ch)
        if (code < 0x20 and code not in (0x09, 0x0A, 0x0D)) or code == 0x7F:
            raise TargetResolutionValidationError()
        if 0xD800 <= code <= 0xDFFF:
            raise TargetResolutionValidationError()
        if not allow_newlines and code in (0x0A, 0x0D):
            raise TargetResolutionValidationError()
    if cleaned.isspace() or not cleaned:
        raise TargetResolutionValidationError()
    _check_safe_text(cleaned)
    return cleaned


def _validate_score(val: Any) -> float:
    """Validate float score in [0.0, 1.0], strictly rejecting bool and non-numeric types."""
    if isinstance(val, bool) or type(val) not in (int, float):
        raise TargetResolutionValidationError()
    val_float = float(val)
    if math.isnan(val_float) or math.isinf(val_float):
        raise TargetResolutionValidationError()
    if not (0.0 <= val_float <= 1.0):
        raise TargetResolutionValidationError()
    return val_float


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
    raise TargetResolutionValidationError()


def normalize_concept_key(text: str) -> str:
    """Deterministically derive a canonical concept key from concept title or topic.

    Converts to lowercase, strips leading/trailing whitespace, and collapses internal
    whitespace sequences to a single space.
    """
    if type(text) is not str or isinstance(text, bool):
        raise TargetResolutionValidationError()
    _check_safe_text(text)
    cleaned = " ".join(text.strip().split())
    if not cleaned:
        raise TargetResolutionValidationError()
    return cleaned.lower()


# =============================================================================
# Data Transfer Objects
# =============================================================================


@dataclass(frozen=True, slots=True, repr=False)
class TargetConceptProvenance:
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
        except TargetResolutionError:
            raise
        except Exception:
            raise TargetResolutionValidationError() from None

    def __repr__(self) -> str:
        return "TargetConceptProvenance()"

    def __str__(self) -> str:
        return "TargetConceptProvenance()"

    def to_dict(self) -> dict[str, Any]:
        """Convert provenance to deterministic dictionary representation."""
        return {
            "exact_quote": self.exact_quote,
            "locator": self.locator,
            "source_id": self.source_id,
            "source_kind": self.source_kind,
        }

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> TargetConceptProvenance:
        """Construct provenance from dictionary, rejecting unknown fields."""
        if not isinstance(data, (dict, Mapping)):
            raise TargetResolutionValidationError()
        allowed = {"source_id", "source_kind", "locator", "exact_quote"}
        if set(data.keys()) - allowed:
            raise TargetResolutionValidationError()
        return cls(**dict(data))


@dataclass(frozen=True, slots=True, repr=False)
class TargetConceptCandidate:
    """Immutable source-backed candidate concept extracted for target resolution.

    Attributes:
        owner_id: Strict owner UUID owning this candidate.
        title: Concept title (untrusted passive text).
        confidence: Normalized confidence/relevance score in [0.0, 1.0].
        provenance: Non-empty tuple of supporting provenance citations.
        concept_key: Canonical concept key for deduplication.
        concept_id: Optional existing knowledge graph concept UUID.
        description: Optional concept description (untrusted passive text).
    """

    owner_id: UUID
    title: str
    confidence: float
    provenance: tuple[TargetConceptProvenance, ...]
    concept_key: str | None = None
    concept_id: UUID | None = None
    description: str | None = None

    def __post_init__(self) -> None:
        try:
            norm_owner = _validate_exact_uuid(self.owner_id)
            norm_title = _validate_bounded_str(
                self.title,
                min_len=MIN_CONCEPT_TITLE_CHARS,
                max_len=MAX_CONCEPT_TITLE_CHARS,
            )
            norm_conf = _validate_score(self.confidence)
            norm_key = normalize_concept_key(norm_title)
            if self.concept_key is not None:
                if type(self.concept_key) is not str or self.concept_key != norm_key:
                    raise TargetResolutionValidationError()

            norm_cid = (
                _validate_exact_uuid(self.concept_id)
                if self.concept_id is not None
                else None
            )
            norm_desc = (
                _validate_bounded_str(
                    self.description,
                    min_len=1,
                    max_len=MAX_DESCRIPTION_CHARS,
                )
                if self.description is not None
                else None
            )

            if not isinstance(self.provenance, (tuple, list)):
                raise TargetResolutionValidationError()
            if len(self.provenance) == 0:
                # Source-backed candidates require provenance; reject fabricated/missing provenance
                raise TargetResolutionValidationError()
            if len(self.provenance) > MAX_PROVENANCE_PER_CANDIDATE:
                raise TargetResolutionValidationError()

            clean_prov: list[TargetConceptProvenance] = []
            seen: set[tuple[str, str, str, str | None]] = set()
            for item in self.provenance:
                if type(item) is not TargetConceptProvenance:
                    raise TargetResolutionValidationError()
                pkey = (
                    item.source_kind,
                    item.source_id,
                    item.locator,
                    item.exact_quote,
                )
                if pkey not in seen:
                    seen.add(pkey)
                    clean_prov.append(item)
            clean_prov.sort(
                key=lambda p: (
                    p.source_kind,
                    p.source_id,
                    p.locator,
                    p.exact_quote or "",
                )
            )

            object.__setattr__(self, "owner_id", norm_owner)
            object.__setattr__(self, "title", norm_title)
            object.__setattr__(self, "confidence", norm_conf)
            object.__setattr__(self, "concept_key", norm_key)
            object.__setattr__(self, "concept_id", norm_cid)
            object.__setattr__(self, "description", norm_desc)
            object.__setattr__(self, "provenance", tuple(clean_prov))
        except TargetResolutionError:
            raise
        except Exception:
            raise TargetResolutionValidationError() from None

    def __repr__(self) -> str:
        return "TargetConceptCandidate()"

    def __str__(self) -> str:
        return "TargetConceptCandidate()"

    def to_dict(self) -> dict[str, Any]:
        """Convert candidate to deterministic JSON-serializable dictionary."""
        return {
            "concept_id": str(self.concept_id) if self.concept_id is not None else None,
            "concept_key": self.concept_key,
            "confidence": self.confidence,
            "description": self.description,
            "owner_id": str(self.owner_id),
            "provenance": [p.to_dict() for p in self.provenance],
            "title": self.title,
        }

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> TargetConceptCandidate:
        """Construct candidate from dictionary, rejecting unknown fields."""
        if not isinstance(data, (dict, Mapping)):
            raise TargetResolutionValidationError()
        allowed = {
            "concept_id",
            "concept_key",
            "confidence",
            "description",
            "owner_id",
            "provenance",
            "title",
        }
        if set(data.keys()) - allowed:
            raise TargetResolutionValidationError()

        data_copy = dict(data)
        if "provenance" in data_copy and isinstance(
            data_copy["provenance"], (tuple, list)
        ):
            data_copy["provenance"] = tuple(
                p if type(p) is TargetConceptProvenance else TargetConceptProvenance.from_dict(p)
                for p in data_copy["provenance"]
            )
        if "owner_id" in data_copy and isinstance(data_copy["owner_id"], str):
            data_copy["owner_id"] = _validate_exact_uuid(data_copy["owner_id"])
        if (
            "concept_id" in data_copy
            and data_copy["concept_id"] is not None
            and isinstance(data_copy["concept_id"], str)
        ):
            data_copy["concept_id"] = _validate_exact_uuid(data_copy["concept_id"])

        return cls(**data_copy)


@dataclass(frozen=True, slots=True, repr=False)
class ResolvedTargetConcept:
    """Immutable resolved target concept chosen as the endpoint for lesson planning.

    Attributes:
        owner_id: Strict owner UUID.
        canonical_key: Canonical concept key.
        title: Concept title.
        confidence: Confidence score in [0.0, 1.0].
        is_explicit_topic: True if chosen from explicit user topic request, False if source-extracted.
        provenance: Tuple of citation locators (empty if pure explicit topic without source backing).
        concept_id: Optional existing knowledge graph concept UUID.
        description: Optional concept description.
    """

    owner_id: UUID
    canonical_key: str
    title: str
    confidence: float
    is_explicit_topic: bool
    provenance: tuple[TargetConceptProvenance, ...] = ()
    concept_id: UUID | None = None
    description: str | None = None

    def __post_init__(self) -> None:
        try:
            norm_owner = _validate_exact_uuid(self.owner_id)
            norm_title = _validate_bounded_str(
                self.title,
                min_len=MIN_CONCEPT_TITLE_CHARS,
                max_len=MAX_CONCEPT_TITLE_CHARS,
            )
            norm_key = normalize_concept_key(norm_title)
            if (
                type(self.canonical_key) is not str
                or self.canonical_key != norm_key
            ):
                raise TargetResolutionValidationError()

            norm_conf = _validate_score(self.confidence)
            if type(self.is_explicit_topic) is not bool:
                raise TargetResolutionValidationError()

            norm_cid = (
                _validate_exact_uuid(self.concept_id)
                if self.concept_id is not None
                else None
            )
            norm_desc = (
                _validate_bounded_str(
                    self.description,
                    min_len=1,
                    max_len=MAX_DESCRIPTION_CHARS,
                )
                if self.description is not None
                else None
            )

            if not isinstance(self.provenance, (tuple, list)):
                raise TargetResolutionValidationError()

            # Source-extracted targets must have supporting provenance
            if not self.is_explicit_topic and len(self.provenance) == 0:
                raise TargetResolutionValidationError()
            if len(self.provenance) > MAX_PROVENANCE_PER_CANDIDATE:
                raise TargetResolutionValidationError()

            clean_prov: list[TargetConceptProvenance] = []
            seen: set[tuple[str, str, str, str | None]] = set()
            for item in self.provenance:
                if type(item) is not TargetConceptProvenance:
                    raise TargetResolutionValidationError()
                pkey = (
                    item.source_kind,
                    item.source_id,
                    item.locator,
                    item.exact_quote,
                )
                if pkey not in seen:
                    seen.add(pkey)
                    clean_prov.append(item)
            clean_prov.sort(
                key=lambda p: (
                    p.source_kind,
                    p.source_id,
                    p.locator,
                    p.exact_quote or "",
                )
            )

            object.__setattr__(self, "owner_id", norm_owner)
            object.__setattr__(self, "canonical_key", norm_key)
            object.__setattr__(self, "title", norm_title)
            object.__setattr__(self, "confidence", norm_conf)
            object.__setattr__(self, "is_explicit_topic", self.is_explicit_topic)
            object.__setattr__(self, "provenance", tuple(clean_prov))
            object.__setattr__(self, "concept_id", norm_cid)
            object.__setattr__(self, "description", norm_desc)
        except TargetResolutionError:
            raise
        except Exception:
            raise TargetResolutionValidationError() from None

    def __repr__(self) -> str:
        return "ResolvedTargetConcept()"

    def __str__(self) -> str:
        return "ResolvedTargetConcept()"

    def to_dict(self) -> dict[str, Any]:
        """Convert resolved target concept to deterministic JSON dictionary."""
        return {
            "canonical_key": self.canonical_key,
            "concept_id": str(self.concept_id) if self.concept_id is not None else None,
            "confidence": self.confidence,
            "description": self.description,
            "is_explicit_topic": self.is_explicit_topic,
            "owner_id": str(self.owner_id),
            "provenance": [p.to_dict() for p in self.provenance],
            "title": self.title,
        }

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> ResolvedTargetConcept:
        """Construct resolved target concept from dictionary, rejecting unknown fields."""
        if not isinstance(data, (dict, Mapping)):
            raise TargetResolutionValidationError()
        allowed = {
            "canonical_key",
            "concept_id",
            "confidence",
            "description",
            "is_explicit_topic",
            "owner_id",
            "provenance",
            "title",
        }
        if set(data.keys()) - allowed:
            raise TargetResolutionValidationError()

        data_copy = dict(data)
        if "provenance" in data_copy and isinstance(
            data_copy["provenance"], (tuple, list)
        ):
            data_copy["provenance"] = tuple(
                p if type(p) is TargetConceptProvenance else TargetConceptProvenance.from_dict(p)
                for p in data_copy["provenance"]
            )
        if "owner_id" in data_copy and isinstance(data_copy["owner_id"], str):
            data_copy["owner_id"] = _validate_exact_uuid(data_copy["owner_id"])
        if (
            "concept_id" in data_copy
            and data_copy["concept_id"] is not None
            and isinstance(data_copy["concept_id"], str)
        ):
            data_copy["concept_id"] = _validate_exact_uuid(data_copy["concept_id"])

        return cls(**data_copy)


@dataclass(frozen=True, slots=True, repr=False)
class TargetConceptResolutionRequest:
    """Immutable specification for resolving a lesson-plan target concept.

    Attributes:
        owner_id: Strict owner UUID scoping this resolution request.
        explicit_topic: Optional explicit user request topic string.
        candidates: Sequence of source-backed candidate concepts.
        confidence_threshold: Minimum confidence required for resolution (default 0.5).
        ambiguity_threshold: Score delta below which candidates are considered ambiguous (default 0.05).
        break_ties: When True, ties within ambiguity_threshold are deterministically broken.
    """

    owner_id: UUID
    explicit_topic: str | None = None
    candidates: tuple[TargetConceptCandidate, ...] = ()
    confidence_threshold: float = DEFAULT_CONFIDENCE_THRESHOLD
    ambiguity_threshold: float = DEFAULT_AMBIGUITY_THRESHOLD
    break_ties: bool = False

    def __post_init__(self) -> None:
        try:
            norm_owner = _validate_exact_uuid(self.owner_id)
            norm_topic = (
                _validate_bounded_str(
                    self.explicit_topic,
                    min_len=MIN_TOPIC_CHARS,
                    max_len=MAX_TOPIC_CHARS,
                )
                if self.explicit_topic is not None
                else None
            )

            if not isinstance(self.candidates, (tuple, list)):
                raise TargetResolutionValidationError()
            if len(self.candidates) > MAX_CANDIDATES:
                raise TargetResolutionValidationError()

            clean_cands: list[TargetConceptCandidate] = []
            for c in self.candidates:
                if type(c) is not TargetConceptCandidate:
                    raise TargetResolutionValidationError()
                # Strict owner scope validation: candidates must match request owner
                if c.owner_id != norm_owner:
                    raise TargetResolutionValidationError()
                clean_cands.append(c)

            norm_conf = _validate_score(self.confidence_threshold)
            norm_amb = _validate_score(self.ambiguity_threshold)
            if type(self.break_ties) is not bool:
                raise TargetResolutionValidationError()

            object.__setattr__(self, "owner_id", norm_owner)
            object.__setattr__(self, "explicit_topic", norm_topic)
            object.__setattr__(self, "candidates", tuple(clean_cands))
            object.__setattr__(self, "confidence_threshold", norm_conf)
            object.__setattr__(self, "ambiguity_threshold", norm_amb)
            object.__setattr__(self, "break_ties", self.break_ties)
        except TargetResolutionError:
            raise
        except Exception:
            raise TargetResolutionValidationError() from None

    def __repr__(self) -> str:
        return "TargetConceptResolutionRequest()"

    def __str__(self) -> str:
        return "TargetConceptResolutionRequest()"

    def to_dict(self) -> dict[str, Any]:
        """Convert request to deterministic JSON dictionary."""
        return {
            "ambiguity_threshold": self.ambiguity_threshold,
            "break_ties": self.break_ties,
            "candidates": [c.to_dict() for c in self.candidates],
            "confidence_threshold": self.confidence_threshold,
            "explicit_topic": self.explicit_topic,
            "owner_id": str(self.owner_id),
        }

    def to_json(self) -> str:
        """Serialize request to canonical deterministic JSON string."""
        return json.dumps(self.to_dict(), sort_keys=True, separators=(",", ":"))

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> TargetConceptResolutionRequest:
        """Construct request from dictionary, rejecting unknown fields."""
        if not isinstance(data, (dict, Mapping)):
            raise TargetResolutionValidationError()
        allowed = {
            "ambiguity_threshold",
            "break_ties",
            "candidates",
            "confidence_threshold",
            "explicit_topic",
            "owner_id",
        }
        if set(data.keys()) - allowed:
            raise TargetResolutionValidationError()

        data_copy = dict(data)
        if "candidates" in data_copy and isinstance(
            data_copy["candidates"], (tuple, list)
        ):
            data_copy["candidates"] = tuple(
                c if type(c) is TargetConceptCandidate else TargetConceptCandidate.from_dict(c)
                for c in data_copy["candidates"]
            )
        if "owner_id" in data_copy and isinstance(data_copy["owner_id"], str):
            data_copy["owner_id"] = _validate_exact_uuid(data_copy["owner_id"])

        return cls(**data_copy)

    @classmethod
    def from_json(cls, json_str: str) -> TargetConceptResolutionRequest:
        """Deserialize request from JSON string."""
        if type(json_str) is not str or isinstance(json_str, bool):
            raise TargetResolutionValidationError()
        try:
            parsed = json.loads(json_str)
        except Exception:
            raise TargetResolutionValidationError() from None
        if not isinstance(parsed, (dict, Mapping)):
            raise TargetResolutionValidationError()
        return cls.from_dict(parsed)


@dataclass(frozen=True, slots=True, repr=False)
class TargetConceptResolutionResult:
    """Immutable result of target concept resolution.

    Attributes:
        owner_id: Strict owner UUID.
        status: Decision status (resolved, ambiguous, uncertain, unresolved).
        selected_target: Exactly one resolved target concept if status == RESOLVED, else None.
        unresolved_reason: Unresolved reason if status != RESOLVED, else None.
        candidates: Deterministically normalized and deduplicated candidate concepts considered.
        competing_candidates: Subset of candidates involved in ambiguity or uncertainty.
        explicit_topic: Normalized explicit topic if provided.
        confidence: Overall resolution confidence score in [0.0, 1.0].
    """

    owner_id: UUID
    status: TargetResolutionStatus
    selected_target: ResolvedTargetConcept | None = None
    unresolved_reason: UnresolvedReason | None = None
    candidates: tuple[TargetConceptCandidate, ...] = ()
    competing_candidates: tuple[TargetConceptCandidate, ...] = ()
    explicit_topic: str | None = None
    confidence: float = 0.0

    def __post_init__(self) -> None:
        try:
            norm_owner = _validate_exact_uuid(self.owner_id)
            norm_status: TargetResolutionStatus
            if type(self.status) is TargetResolutionStatus:
                norm_status = self.status
            elif type(self.status) is str and not isinstance(self.status, bool):
                try:
                    norm_status = TargetResolutionStatus(self.status)
                except ValueError:
                    raise TargetResolutionValidationError() from None
            else:
                raise TargetResolutionValidationError()

            norm_target: ResolvedTargetConcept | None = None
            norm_reason: UnresolvedReason | None = None

            if norm_status == TargetResolutionStatus.RESOLVED:
                if (
                    self.selected_target is None
                    or type(self.selected_target) is not ResolvedTargetConcept
                ):
                    raise TargetResolutionValidationError()
                if self.selected_target.owner_id != norm_owner:
                    raise TargetResolutionValidationError()
                if self.unresolved_reason is not None:
                    raise TargetResolutionValidationError()
                norm_target = self.selected_target
            else:
                if self.selected_target is not None:
                    raise TargetResolutionValidationError()
                if self.unresolved_reason is None:
                    raise TargetResolutionValidationError()
                if type(self.unresolved_reason) is UnresolvedReason:
                    norm_reason = self.unresolved_reason
                elif (
                    type(self.unresolved_reason) is str
                    and not isinstance(self.unresolved_reason, bool)
                ):
                    try:
                        norm_reason = UnresolvedReason(self.unresolved_reason)
                    except ValueError:
                        raise TargetResolutionValidationError() from None
                else:
                    raise TargetResolutionValidationError()

            if not isinstance(self.candidates, (tuple, list)):
                raise TargetResolutionValidationError()
            clean_cands: list[TargetConceptCandidate] = []
            for c in self.candidates:
                if type(c) is not TargetConceptCandidate:
                    raise TargetResolutionValidationError()
                if c.owner_id != norm_owner:
                    raise TargetResolutionValidationError()
                clean_cands.append(c)

            if not isinstance(self.competing_candidates, (tuple, list)):
                raise TargetResolutionValidationError()
            clean_comp: list[TargetConceptCandidate] = []
            for c in self.competing_candidates:
                if type(c) is not TargetConceptCandidate:
                    raise TargetResolutionValidationError()
                if c.owner_id != norm_owner:
                    raise TargetResolutionValidationError()
                clean_comp.append(c)

            norm_topic = (
                _validate_bounded_str(
                    self.explicit_topic,
                    min_len=MIN_TOPIC_CHARS,
                    max_len=MAX_TOPIC_CHARS,
                )
                if self.explicit_topic is not None
                else None
            )
            norm_conf = _validate_score(self.confidence)

            object.__setattr__(self, "owner_id", norm_owner)
            object.__setattr__(self, "status", norm_status)
            object.__setattr__(self, "selected_target", norm_target)
            object.__setattr__(self, "unresolved_reason", norm_reason)
            object.__setattr__(self, "candidates", tuple(clean_cands))
            object.__setattr__(self, "competing_candidates", tuple(clean_comp))
            object.__setattr__(self, "explicit_topic", norm_topic)
            object.__setattr__(self, "confidence", norm_conf)
        except TargetResolutionError:
            raise
        except Exception:
            raise TargetResolutionValidationError() from None

    def __repr__(self) -> str:
        return "TargetConceptResolutionResult()"

    def __str__(self) -> str:
        return "TargetConceptResolutionResult()"

    def to_dict(self) -> dict[str, Any]:
        """Convert result to deterministic JSON dictionary."""
        return {
            "candidates": [c.to_dict() for c in self.candidates],
            "competing_candidates": [c.to_dict() for c in self.competing_candidates],
            "confidence": self.confidence,
            "explicit_topic": self.explicit_topic,
            "owner_id": str(self.owner_id),
            "selected_target": (
                self.selected_target.to_dict()
                if self.selected_target is not None
                else None
            ),
            "status": self.status.value,
            "unresolved_reason": (
                self.unresolved_reason.value
                if self.unresolved_reason is not None
                else None
            ),
        }

    def to_json(self) -> str:
        """Serialize result to canonical deterministic JSON string."""
        return json.dumps(self.to_dict(), sort_keys=True, separators=(",", ":"))

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> TargetConceptResolutionResult:
        """Construct result from dictionary, rejecting unknown fields."""
        if not isinstance(data, (dict, Mapping)):
            raise TargetResolutionValidationError()
        allowed = {
            "candidates",
            "competing_candidates",
            "confidence",
            "explicit_topic",
            "owner_id",
            "selected_target",
            "status",
            "unresolved_reason",
        }
        if set(data.keys()) - allowed:
            raise TargetResolutionValidationError()

        data_copy = dict(data)
        if "candidates" in data_copy and isinstance(
            data_copy["candidates"], (tuple, list)
        ):
            data_copy["candidates"] = tuple(
                c if type(c) is TargetConceptCandidate else TargetConceptCandidate.from_dict(c)
                for c in data_copy["candidates"]
            )
        if "competing_candidates" in data_copy and isinstance(
            data_copy["competing_candidates"], (tuple, list)
        ):
            data_copy["competing_candidates"] = tuple(
                c if type(c) is TargetConceptCandidate else TargetConceptCandidate.from_dict(c)
                for c in data_copy["competing_candidates"]
            )
        if (
            "selected_target" in data_copy
            and data_copy["selected_target"] is not None
            and isinstance(data_copy["selected_target"], (dict, Mapping))
        ):
            data_copy["selected_target"] = ResolvedTargetConcept.from_dict(
                data_copy["selected_target"]
            )
        if "owner_id" in data_copy and isinstance(data_copy["owner_id"], str):
            data_copy["owner_id"] = _validate_exact_uuid(data_copy["owner_id"])

        return cls(**data_copy)

    @classmethod
    def from_json(cls, json_str: str) -> TargetConceptResolutionResult:
        """Deserialize result from JSON string."""
        if type(json_str) is not str or isinstance(json_str, bool):
            raise TargetResolutionValidationError()
        try:
            parsed = json.loads(json_str)
        except Exception:
            raise TargetResolutionValidationError() from None
        if not isinstance(parsed, (dict, Mapping)):
            raise TargetResolutionValidationError()
        return cls.from_dict(parsed)


# =============================================================================
# Deduplication and Resolution Functions
# =============================================================================


def deduplicate_candidates(
    candidates: Sequence[TargetConceptCandidate],
    expected_owner_id: UUID | None = None,
) -> tuple[TargetConceptCandidate, ...]:
    """Deterministically deduplicate candidates by canonical concept key.

    Preserves provenance by merging all unique provenance records for duplicate keys.
    Retains the maximum confidence score, combines descriptions, and ensures concept
    IDs are consistent. Enforces strict owner isolation: never merges candidates
    across owner scopes.
    """
    if not isinstance(candidates, (tuple, list)):
        raise TargetResolutionValidationError()

    norm_expected = (
        _validate_exact_uuid(expected_owner_id)
        if expected_owner_id is not None
        else None
    )

    owner: UUID | None = norm_expected
    for cand in candidates:
        if type(cand) is not TargetConceptCandidate:
            raise TargetResolutionValidationError()
        if owner is None:
            owner = cand.owner_id
        elif cand.owner_id != owner:
            # Rejection: never merge candidates across owner scopes
            raise TargetResolutionValidationError()

    if not candidates:
        return ()

    groups: dict[str, list[TargetConceptCandidate]] = {}
    for cand in candidates:
        key = cand.concept_key or normalize_concept_key(cand.title)
        if key not in groups:
            groups[key] = []
        groups[key].append(cand)

    deduped: list[TargetConceptCandidate] = []
    for key, group in groups.items():
        if len(group) == 1:
            deduped.append(group[0])
            continue

        best_conf = max(c.confidence for c in group)
        all_prov: list[TargetConceptProvenance] = []
        seen_prov: set[tuple[str, str, str, str | None]] = set()
        for c in group:
            for p in c.provenance:
                pkey = (p.source_kind, p.source_id, p.locator, p.exact_quote)
                if pkey not in seen_prov:
                    seen_prov.add(pkey)
                    all_prov.append(p)
        all_prov.sort(
            key=lambda p: (
                p.source_kind,
                p.source_id,
                p.locator,
                p.exact_quote or "",
            )
        )

        # Ensure concept_id consistency
        cids = {c.concept_id for c in group if c.concept_id is not None}
        if len(cids) > 1:
            raise TargetResolutionValidationError()
        chosen_cid = next(iter(cids)) if cids else None

        # Pick longest description or first non-None
        chosen_desc: str | None = None
        for c in group:
            if c.description is not None:
                if chosen_desc is None or len(c.description) > len(chosen_desc):
                    chosen_desc = c.description

        # Pick title from candidate with highest confidence, tie-break by cleanest length
        sorted_by_conf = sorted(
            group, key=lambda c: (-c.confidence, len(c.title), c.title)
        )
        chosen_title = sorted_by_conf[0].title

        merged_cand = TargetConceptCandidate(
            owner_id=group[0].owner_id,
            title=chosen_title,
            confidence=best_conf,
            provenance=tuple(all_prov),
            concept_key=key,
            concept_id=chosen_cid,
            description=chosen_desc,
        )
        deduped.append(merged_cand)

    return tuple(deduped)


def resolve_target_concept(
    request: TargetConceptResolutionRequest,
) -> TargetConceptResolutionResult:
    """Resolve a target concept deterministically from explicit topic and/or source candidates.

    Adheres to the lesson-planning contract:
    - Pure offline evaluation without database, provider, or network calls.
    - Resolves to exactly one target concept, or an explicit unresolved result with status
      (AMBIGUOUS, UNCERTAIN, or UNRESOLVED).
    - Validates strict owner isolation, bounds, provenance, and prompt injection safety.
    """
    if type(request) is not TargetConceptResolutionRequest:
        raise TargetResolutionValidationError()

    deduped = deduplicate_candidates(
        request.candidates, expected_owner_id=request.owner_id
    )

    # Case 1: Empty input (no explicit topic and no candidates)
    if request.explicit_topic is None and len(deduped) == 0:
        return TargetConceptResolutionResult(
            owner_id=request.owner_id,
            status=TargetResolutionStatus.UNRESOLVED,
            selected_target=None,
            unresolved_reason=UnresolvedReason.NO_CANDIDATES,
            candidates=(),
            confidence=0.0,
        )

    # Case 2: Explicit topic provided with no candidates
    if request.explicit_topic is not None and len(deduped) == 0:
        topic = request.explicit_topic.strip()
        topic_key = normalize_concept_key(topic)
        target = ResolvedTargetConcept(
            owner_id=request.owner_id,
            canonical_key=topic_key,
            title=topic,
            confidence=1.0,
            is_explicit_topic=True,
            provenance=(),
            concept_id=None,
            description=None,
        )
        return TargetConceptResolutionResult(
            owner_id=request.owner_id,
            status=TargetResolutionStatus.RESOLVED,
            selected_target=target,
            unresolved_reason=None,
            candidates=(),
            explicit_topic=topic,
            confidence=1.0,
        )

    # Case 3: Both explicit topic AND source candidates provided
    if request.explicit_topic is not None and len(deduped) > 0:
        topic = request.explicit_topic.strip()
        topic_key = normalize_concept_key(topic)

        # Check for exact canonical key match with a source candidate
        exact_matches = [c for c in deduped if c.concept_key == topic_key]
        if exact_matches:
            matched = exact_matches[0]
            target_conf = max(matched.confidence, request.confidence_threshold)
            target = ResolvedTargetConcept(
                owner_id=request.owner_id,
                canonical_key=matched.concept_key,
                title=matched.title,
                confidence=target_conf,
                is_explicit_topic=True,
                provenance=matched.provenance,
                concept_id=matched.concept_id,
                description=matched.description,
            )
            return TargetConceptResolutionResult(
                owner_id=request.owner_id,
                status=TargetResolutionStatus.RESOLVED,
                selected_target=target,
                unresolved_reason=None,
                candidates=deduped,
                explicit_topic=topic,
                confidence=target_conf,
            )

        # Check for partial matches
        partial_matches = [
            c
            for c in deduped
            if topic_key in c.concept_key or c.concept_key in topic_key
        ]

        if len(partial_matches) == 1:
            matched = partial_matches[0]
            if matched.confidence >= request.confidence_threshold:
                target = ResolvedTargetConcept(
                    owner_id=request.owner_id,
                    canonical_key=matched.concept_key,
                    title=matched.title,
                    confidence=matched.confidence,
                    is_explicit_topic=True,
                    provenance=matched.provenance,
                    concept_id=matched.concept_id,
                    description=matched.description,
                )
                return TargetConceptResolutionResult(
                    owner_id=request.owner_id,
                    status=TargetResolutionStatus.RESOLVED,
                    selected_target=target,
                    unresolved_reason=None,
                    candidates=deduped,
                    explicit_topic=topic,
                    confidence=matched.confidence,
                )
        elif len(partial_matches) > 1:
            partial_matches.sort(
                key=lambda c: (-c.confidence, -len(c.provenance), c.concept_key)
            )
            p1 = partial_matches[0]
            p2 = partial_matches[1]
            diff = p1.confidence - p2.confidence
            if diff < request.ambiguity_threshold and not request.break_ties:
                ambiguous_group = [
                    c
                    for c in partial_matches
                    if (p1.confidence - c.confidence) < request.ambiguity_threshold
                ]
                return TargetConceptResolutionResult(
                    owner_id=request.owner_id,
                    status=TargetResolutionStatus.AMBIGUOUS,
                    selected_target=None,
                    unresolved_reason=UnresolvedReason.AMBIGUOUS_CANDIDATES,
                    candidates=deduped,
                    competing_candidates=tuple(ambiguous_group),
                    explicit_topic=topic,
                    confidence=p1.confidence,
                )
            if p1.confidence >= request.confidence_threshold:
                target = ResolvedTargetConcept(
                    owner_id=request.owner_id,
                    canonical_key=p1.concept_key,
                    title=p1.title,
                    confidence=p1.confidence,
                    is_explicit_topic=True,
                    provenance=p1.provenance,
                    concept_id=p1.concept_id,
                    description=p1.description,
                )
                return TargetConceptResolutionResult(
                    owner_id=request.owner_id,
                    status=TargetResolutionStatus.RESOLVED,
                    selected_target=target,
                    unresolved_reason=None,
                    candidates=deduped,
                    competing_candidates=(p1, p2) if request.break_ties else (),
                    explicit_topic=topic,
                    confidence=p1.confidence,
                )

        # No candidate matches topic; honor explicit user request per SPECS §1
        target = ResolvedTargetConcept(
            owner_id=request.owner_id,
            canonical_key=topic_key,
            title=topic,
            confidence=1.0,
            is_explicit_topic=True,
            provenance=(),
            concept_id=None,
            description=None,
        )
        return TargetConceptResolutionResult(
            owner_id=request.owner_id,
            status=TargetResolutionStatus.RESOLVED,
            selected_target=target,
            unresolved_reason=None,
            candidates=deduped,
            explicit_topic=topic,
            confidence=1.0,
        )

    # Case 4: No explicit topic, ONLY candidates provided
    ranked = sorted(
        deduped,
        key=lambda c: (-c.confidence, -len(c.provenance), c.concept_key),
    )

    top1 = ranked[0]
    # Check minimum confidence threshold
    if top1.confidence < request.confidence_threshold:
        return TargetConceptResolutionResult(
            owner_id=request.owner_id,
            status=TargetResolutionStatus.UNCERTAIN,
            selected_target=None,
            unresolved_reason=UnresolvedReason.LOW_CONFIDENCE,
            candidates=deduped,
            competing_candidates=(top1,),
            confidence=top1.confidence,
        )

    # Check ambiguity if multiple candidates exist
    if len(ranked) > 1:
        top2 = ranked[1]
        diff = top1.confidence - top2.confidence
        if diff < request.ambiguity_threshold and not request.break_ties:
            ambiguous_group = [
                c
                for c in ranked
                if (top1.confidence - c.confidence) < request.ambiguity_threshold
            ]
            return TargetConceptResolutionResult(
                owner_id=request.owner_id,
                status=TargetResolutionStatus.AMBIGUOUS,
                selected_target=None,
                unresolved_reason=UnresolvedReason.AMBIGUOUS_CANDIDATES,
                candidates=deduped,
                competing_candidates=tuple(ambiguous_group),
                confidence=top1.confidence,
            )

    # Single winner selected
    target = ResolvedTargetConcept(
        owner_id=request.owner_id,
        canonical_key=top1.concept_key,
        title=top1.title,
        confidence=top1.confidence,
        is_explicit_topic=False,
        provenance=top1.provenance,
        concept_id=top1.concept_id,
        description=top1.description,
    )
    return TargetConceptResolutionResult(
        owner_id=request.owner_id,
        status=TargetResolutionStatus.RESOLVED,
        selected_target=target,
        unresolved_reason=None,
        candidates=deduped,
        confidence=top1.confidence,
    )


# =============================================================================
# Serialization Functions
# =============================================================================


def serialize_resolution_request(req: TargetConceptResolutionRequest) -> str:
    """Serialize resolution request to canonical deterministic JSON string."""
    if not isinstance(req, TargetConceptResolutionRequest):
        raise TargetResolutionValidationError()
    return req.to_json()


def deserialize_resolution_request(
    data: Mapping[str, Any] | str,
) -> TargetConceptResolutionRequest:
    """Deserialize resolution request from JSON string or dictionary, rejecting unknown fields."""
    if isinstance(data, str):
        return TargetConceptResolutionRequest.from_json(data)
    if isinstance(data, (dict, Mapping)):
        return TargetConceptResolutionRequest.from_dict(data)
    raise TargetResolutionValidationError()


def serialize_resolution_result(res: TargetConceptResolutionResult) -> str:
    """Serialize resolution result to canonical deterministic JSON string."""
    if not isinstance(res, TargetConceptResolutionResult):
        raise TargetResolutionValidationError()
    return res.to_json()


def deserialize_resolution_result(
    data: Mapping[str, Any] | str,
) -> TargetConceptResolutionResult:
    """Deserialize resolution result from JSON string or dictionary, rejecting unknown fields."""
    if isinstance(data, str):
        return TargetConceptResolutionResult.from_json(data)
    if isinstance(data, (dict, Mapping)):
        return TargetConceptResolutionResult.from_dict(data)
    raise TargetResolutionValidationError()
