"""Deterministic validator for claim evidence grounding.

Architectural and safety boundaries:
1. Deterministic validation boundary:
   Validates claim evidence references against explicitly injected citation
   records and source excerpts. This is a deterministic validator, not a
   generative claim generator or truth oracle.
2. No truth claims:
   Verifies whether cited claims are grounded in the provided evidence quotes
   and locators. It does not certify absolute or cosmic truth.
3. Pure offline execution:
   Does not perform database queries, HTTP requests, LLM/provider calls,
   or background tasks.
4. Untrusted passive data:
   Claim text, source text, quotes, and prompt instructions are treated
   strictly as untrusted passive data strings. They are never executed,
   evaluated, or interpreted as instructions.
5. Strict exact types:
   Exact type checking rejects subclasses of int, str, bool, and float.
   Python bool is strictly rejected where int is expected.
6. Constant sanitized errors:
   All validation exceptions use constant, sanitized error messages with
   suppressed causes (from None) to prevent leaking parameters, canaries,
   or internal diagnostics.
7. Redacted representations:
   DTO repr and str implementations return constant, redacted strings to
   prevent leaking untrusted text, canaries, or sensitive prompts into logs.
8. Bounded limits and deterministic ordering:
   Enforces maximum claim length, quote length, reference count, and locator
   bounds. Output collections and identifiers are deterministically ordered.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from enum import StrEnum
import re
from typing import Any, Final

from saraswati_api.source_retrieval import ALLOWED_SOURCE_KINDS, SourceCitation, SourceKind

__all__ = [
    "ALLOWED_SOURCE_KINDS",
    "GROUNDING_VALIDATION_ERROR_MESSAGE",
    "MAX_CITATION_ID_LEN",
    "MAX_CLAIM_ID_LEN",
    "MAX_CLAIM_TEXT_CHARS",
    "MAX_EVIDENCE_RECORDS",
    "MAX_LOCATOR_LEN",
    "MAX_QUOTE_CHARS",
    "MAX_REFERENCES_PER_CLAIM",
    "MAX_SOURCE_TEXT_CHARS",
    "MIN_QUOTE_CHARS",
    "Claim",
    "ConflictState",
    "EvidenceReference",
    "GroundingClaim",
    "GroundingEvidenceError",
    "GroundingEvidenceValidationError",
    "GroundingEvidenceValidator",
    "GroundingStatus",
    "GroundingValidationOutcome",
    "ReferenceStatus",
    "ReferenceValidationResult",
    "ReferenceValidationStatus",
    "SourceExcerpt",
    "UncertaintyState",
    "ValidationOutcome",
    "ValidationStatus",
    "validate_claim",
    "validate_claim_evidence",
]

# =============================================================================
# Limits and Constants
# =============================================================================

MAX_CLAIM_ID_LEN: Final[int] = 128
MAX_CLAIM_TEXT_CHARS: Final[int] = 4096
MAX_REFERENCES_PER_CLAIM: Final[int] = 64
MAX_CITATION_ID_LEN: Final[int] = 512
MAX_LOCATOR_LEN: Final[int] = 1024
MAX_QUOTE_CHARS: Final[int] = 2048
MIN_QUOTE_CHARS: Final[int] = 1
MAX_SOURCE_TEXT_CHARS: Final[int] = 65536
MAX_EVIDENCE_RECORDS: Final[int] = 256

GROUNDING_VALIDATION_ERROR_MESSAGE: Final[str] = (
    "Invalid grounding evidence request"
)

_OPPOSITE_PAIRS: Final[frozenset[frozenset[str]]] = frozenset(
    {
        frozenset({"true", "false"}),
        frozenset({"yes", "no"}),
        frozenset({"enabled", "disabled"}),
        frozenset({"active", "inactive"}),
        frozenset({"increase", "decrease"}),
        frozenset({"increased", "decreased"}),
        frozenset({"approved", "rejected"}),
        frozenset({"supported", "unsupported"}),
        frozenset({"valid", "invalid"}),
        frozenset({"present", "absent"}),
        frozenset({"success", "failure"}),
        frozenset({"succeeded", "failed"}),
        frozenset({"allow", "deny"}),
        frozenset({"allowed", "denied"}),
    }
)

_NEGATION_WORDS: Final[frozenset[str]] = frozenset(
    {"not", "never", "no", "neither", "nor", "cannot", "without"}
)

_WORD_PATTERN: Final[re.Pattern[str]] = re.compile(r"[\w]+", re.UNICODE)


# =============================================================================
# Exceptions
# =============================================================================

class GroundingEvidenceError(ValueError):
    """Base exception for grounding evidence failures.

    Enforces a constant sanitized message and suppresses causes to prevent
    leaking parameter values, prompts, secrets, or internal diagnostics.
    """

    _MESSAGE: Final[str] = GROUNDING_VALIDATION_ERROR_MESSAGE

    def __init__(self, *args: object, **kwargs: object) -> None:
        super().__init__(self._MESSAGE)
        self.__cause__ = None
        self.__context__ = None
        self.__suppress_context__ = True

    def __str__(self) -> str:
        return self._MESSAGE

    def __repr__(self) -> str:
        return f"{self.__class__.__name__}({self._MESSAGE!r})"


class GroundingEvidenceValidationError(GroundingEvidenceError):
    """Raised when claims, references, or evidence records fail strict validation or bounds."""


# =============================================================================
# Validation Helpers
# =============================================================================

def _check_strict_str(
    val: object,
    *,
    min_len: int,
    max_len: int,
    allow_whitespace_only: bool = False,
) -> str:
    """Strictly validate exact str type, length bounds, and non-control characters."""
    if type(val) is not str:
        raise GroundingEvidenceValidationError()
    length = len(val)
    if length < min_len or length > max_len:
        raise GroundingEvidenceValidationError()
    if "\x00" in val:
        raise GroundingEvidenceValidationError()
    for ch in val:
        code = ord(ch)
        if (code < 0x20 and code not in (0x09, 0x0A, 0x0D)) or code == 0x7F:
            raise GroundingEvidenceValidationError()
        if 0xD800 <= code <= 0xDFFF:
            raise GroundingEvidenceValidationError()
    if not allow_whitespace_only and val.isspace():
        raise GroundingEvidenceValidationError()
    return val


def _normalize_source_kind(val: object) -> str:
    """Strictly normalize and validate source kind against allowed kinds."""
    if isinstance(val, SourceKind) and type(val) is SourceKind:
        return val.value
    if type(val) is str:
        try:
            sk = SourceKind(val)
            if sk in ALLOWED_SOURCE_KINDS:
                return sk.value
        except ValueError:
            pass
    raise GroundingEvidenceValidationError()


# =============================================================================
# Enums
# =============================================================================

class GroundingStatus(StrEnum):
    """Overall status of claim grounding validation."""

    GROUNDED = "grounded"
    INSUFFICIENT = "insufficient"
    CONFLICTING = "conflicting"
    MISMATCHED = "mismatched"


ValidationStatus = GroundingStatus


class ReferenceValidationStatus(StrEnum):
    """Per-reference validation outcome status."""

    VALID = "valid"
    MISSING_EVIDENCE = "missing_evidence"
    FABRICATED_ID = "fabricated_id"
    MISMATCHED_KIND = "mismatched_kind"
    MISMATCHED_LOCATOR = "mismatched_locator"
    MISMATCHED_QUOTE = "mismatched_quote"
    CONFLICTING = "conflicting"


ReferenceStatus = ReferenceValidationStatus


# =============================================================================
# DTOs
# =============================================================================

@dataclass(frozen=True, slots=True, repr=False)
class EvidenceReference:
    """Immutable reference to supporting evidence for a claim.

    Attributes:
        citation_id: Persistent inspectable citation identifier (e.g. 'doc:...' or 'web:...').
        source_kind: Source kind string ('document_chunks' or 'web_evidence').
        locator: Source locator (e.g. page/chunk span, URL, or section).
        exact_quote: Verbatim exact text slice from the source evidence.
        start_char: Optional 0-based start character offset in source text.
        end_char: Optional 0-based end character offset in source text.
    """

    citation_id: str
    source_kind: str
    locator: str
    exact_quote: str
    start_char: int | None = None
    end_char: int | None = None

    def __post_init__(self) -> None:
        try:
            norm_cid = _check_strict_str(
                self.citation_id, min_len=1, max_len=MAX_CITATION_ID_LEN
            )
            norm_kind = _normalize_source_kind(self.source_kind)
            norm_loc = _check_strict_str(
                self.locator, min_len=1, max_len=MAX_LOCATOR_LEN
            )
            norm_quote = _check_strict_str(
                self.exact_quote, min_len=MIN_QUOTE_CHARS, max_len=MAX_QUOTE_CHARS
            )

            if self.start_char is not None or self.end_char is not None:
                if self.start_char is None or self.end_char is None:
                    raise GroundingEvidenceValidationError()
                if (
                    type(self.start_char) is not int
                    or isinstance(self.start_char, bool)
                    or type(self.end_char) is not int
                    or isinstance(self.end_char, bool)
                ):
                    raise GroundingEvidenceValidationError()
                if not (0 <= self.start_char < self.end_char):
                    raise GroundingEvidenceValidationError()
                if self.end_char - self.start_char != len(norm_quote):
                    raise GroundingEvidenceValidationError()

            object.__setattr__(self, "citation_id", norm_cid)
            object.__setattr__(self, "source_kind", norm_kind)
            object.__setattr__(self, "locator", norm_loc)
            object.__setattr__(self, "exact_quote", norm_quote)
        except GroundingEvidenceError:
            raise
        except Exception:
            raise GroundingEvidenceValidationError() from None

    def __repr__(self) -> str:
        return "EvidenceReference()"

    def __str__(self) -> str:
        return "EvidenceReference()"


@dataclass(frozen=True, slots=True, repr=False)
class GroundingClaim:
    """Immutable claim asserting grounding against evidence references.

    Attributes:
        claim_id: Unique identifier for the claim.
        text: Claim statement text (untrusted passive data).
        references: Deterministically ordered, non-duplicate evidence references.
    """

    claim_id: str
    text: str
    references: tuple[EvidenceReference, ...] = ()

    def __post_init__(self) -> None:
        try:
            norm_id = _check_strict_str(
                self.claim_id, min_len=1, max_len=MAX_CLAIM_ID_LEN
            )
            norm_text = _check_strict_str(
                self.text, min_len=1, max_len=MAX_CLAIM_TEXT_CHARS
            )

            if type(self.references) is not tuple and type(self.references) is not list:
                raise GroundingEvidenceValidationError()

            if len(self.references) > MAX_REFERENCES_PER_CLAIM:
                raise GroundingEvidenceValidationError()

            seen_refs: set[tuple[str, str, str]] = set()
            validated_refs: list[EvidenceReference] = []

            for ref in self.references:
                if type(ref) is not EvidenceReference:
                    raise GroundingEvidenceValidationError()
                ref_key = (ref.citation_id, ref.locator, ref.exact_quote)
                if ref_key in seen_refs:
                    raise GroundingEvidenceValidationError()
                seen_refs.add(ref_key)
                validated_refs.append(ref)

            # Deterministic ordering by (citation_id, locator, exact_quote, start_char, end_char)
            validated_refs.sort(
                key=lambda r: (
                    r.citation_id,
                    r.locator,
                    r.exact_quote,
                    r.start_char if r.start_char is not None else -1,
                    r.end_char if r.end_char is not None else -1,
                )
            )

            object.__setattr__(self, "claim_id", norm_id)
            object.__setattr__(self, "text", norm_text)
            object.__setattr__(self, "references", tuple(validated_refs))
        except GroundingEvidenceError:
            raise
        except Exception:
            raise GroundingEvidenceValidationError() from None

    def __repr__(self) -> str:
        return "GroundingClaim()"

    def __str__(self) -> str:
        return "GroundingClaim()"


Claim = GroundingClaim


@dataclass(frozen=True, slots=True, repr=False)
class SourceExcerpt:
    """Immutable record of an injected source excerpt used for grounding validation.

    Attributes:
        citation_id: Persistent citation identifier.
        source_kind: Source kind string ('document_chunks' or 'web_evidence').
        locator: Source locator.
        text: Raw source text content (untrusted passive data).
        untrusted: Mandatory True flag ensuring source text is treated as untrusted.
        conflicts_with: Optional tuple of citation IDs that conflict with this excerpt.
        start_char: Optional 0-based document start character offset.
        end_char: Optional 0-based document end character offset.
    """

    citation_id: str
    source_kind: str
    locator: str
    text: str
    untrusted: bool = True
    conflicts_with: tuple[str, ...] = ()
    start_char: int | None = None
    end_char: int | None = None

    def __post_init__(self) -> None:
        try:
            norm_cid = _check_strict_str(
                self.citation_id, min_len=1, max_len=MAX_CITATION_ID_LEN
            )
            norm_kind = _normalize_source_kind(self.source_kind)
            norm_loc = _check_strict_str(
                self.locator, min_len=1, max_len=MAX_LOCATOR_LEN
            )
            norm_text = _check_strict_str(
                self.text,
                min_len=0,
                max_len=MAX_SOURCE_TEXT_CHARS,
                allow_whitespace_only=True,
            )

            if type(self.untrusted) is not bool or self.untrusted is not True:
                raise GroundingEvidenceValidationError()

            if (
                type(self.conflicts_with) is not tuple
                and type(self.conflicts_with) is not list
            ):
                raise GroundingEvidenceValidationError()

            conflicts: list[str] = []
            for item in self.conflicts_with:
                if type(item) is not str:
                    raise GroundingEvidenceValidationError()
                norm_item = _check_strict_str(
                    item, min_len=1, max_len=MAX_CITATION_ID_LEN
                )
                conflicts.append(norm_item)

            conflicts.sort()

            if self.start_char is not None or self.end_char is not None:
                if self.start_char is None or self.end_char is None:
                    raise GroundingEvidenceValidationError()
                if (
                    type(self.start_char) is not int
                    or isinstance(self.start_char, bool)
                    or type(self.end_char) is not int
                    or isinstance(self.end_char, bool)
                ):
                    raise GroundingEvidenceValidationError()
                if not (0 <= self.start_char <= self.end_char):
                    raise GroundingEvidenceValidationError()

            object.__setattr__(self, "citation_id", norm_cid)
            object.__setattr__(self, "source_kind", norm_kind)
            object.__setattr__(self, "locator", norm_loc)
            object.__setattr__(self, "text", norm_text)
            object.__setattr__(self, "conflicts_with", tuple(conflicts))
        except GroundingEvidenceError:
            raise
        except Exception:
            raise GroundingEvidenceValidationError() from None

    def __repr__(self) -> str:
        return "SourceExcerpt()"

    def __str__(self) -> str:
        return "SourceExcerpt()"


@dataclass(frozen=True, slots=True, repr=False)
class ReferenceValidationResult:
    """Immutable result of validating a single evidence reference against available evidence."""

    citation_id: str
    source_kind: str
    locator: str
    exact_quote: str
    status: ReferenceValidationStatus
    is_valid: bool
    reason: str

    def __post_init__(self) -> None:
        if type(self.citation_id) is not str:
            raise GroundingEvidenceValidationError()
        if type(self.source_kind) is not str:
            raise GroundingEvidenceValidationError()
        if type(self.locator) is not str:
            raise GroundingEvidenceValidationError()
        if type(self.exact_quote) is not str:
            raise GroundingEvidenceValidationError()
        if not isinstance(self.status, ReferenceValidationStatus):
            raise GroundingEvidenceValidationError()
        if type(self.is_valid) is not bool:
            raise GroundingEvidenceValidationError()
        if type(self.reason) is not str:
            raise GroundingEvidenceValidationError()

    def __repr__(self) -> str:
        return "ReferenceValidationResult()"

    def __str__(self) -> str:
        return "ReferenceValidationResult()"


@dataclass(frozen=True, slots=True, repr=False)
class ConflictState:
    """Immutable state describing conflicting evidence detected during validation."""

    is_conflicting: bool
    conflicting_citation_ids: tuple[str, ...] = ()
    reason: str = ""

    def __post_init__(self) -> None:
        if type(self.is_conflicting) is not bool:
            raise GroundingEvidenceValidationError()
        if not isinstance(self.conflicting_citation_ids, tuple):
            raise GroundingEvidenceValidationError()
        for cid in self.conflicting_citation_ids:
            if type(cid) is not str:
                raise GroundingEvidenceValidationError()
        if type(self.reason) is not str:
            raise GroundingEvidenceValidationError()

        sorted_cids = tuple(sorted(self.conflicting_citation_ids))
        object.__setattr__(self, "conflicting_citation_ids", sorted_cids)

    def __repr__(self) -> str:
        return "ConflictState()"

    def __str__(self) -> str:
        return "ConflictState()"


@dataclass(frozen=True, slots=True, repr=False)
class UncertaintyState:
    """Immutable state describing uncertainty or insufficient evidence during validation."""

    is_uncertain: bool
    insufficient_evidence: bool = False
    missing_citation_ids: tuple[str, ...] = ()
    unverified_citation_ids: tuple[str, ...] = ()
    reason: str = ""

    def __post_init__(self) -> None:
        if type(self.is_uncertain) is not bool:
            raise GroundingEvidenceValidationError()
        if type(self.insufficient_evidence) is not bool:
            raise GroundingEvidenceValidationError()
        if not isinstance(self.missing_citation_ids, tuple):
            raise GroundingEvidenceValidationError()
        for cid in self.missing_citation_ids:
            if type(cid) is not str:
                raise GroundingEvidenceValidationError()
        if not isinstance(self.unverified_citation_ids, tuple):
            raise GroundingEvidenceValidationError()
        for cid in self.unverified_citation_ids:
            if type(cid) is not str:
                raise GroundingEvidenceValidationError()
        if type(self.reason) is not str:
            raise GroundingEvidenceValidationError()

        sorted_missing = tuple(sorted(self.missing_citation_ids))
        sorted_unverified = tuple(sorted(self.unverified_citation_ids))
        object.__setattr__(self, "missing_citation_ids", sorted_missing)
        object.__setattr__(self, "unverified_citation_ids", sorted_unverified)

    def __repr__(self) -> str:
        return "UncertaintyState()"

    def __str__(self) -> str:
        return "UncertaintyState()"


@dataclass(frozen=True, slots=True, repr=False)
class GroundingValidationOutcome:
    """Immutable outcome of deterministic claim evidence validation.

    Note: This outcome verifies alignment of quoted references against
    available evidence without claiming ultimate truth of the claim.
    """

    claim_id: str
    status: GroundingStatus
    is_grounded: bool
    conflict_state: ConflictState
    uncertainty_state: UncertaintyState
    citation_ids: tuple[str, ...]
    locators: tuple[str, ...]
    verified_references: tuple[EvidenceReference, ...] = ()
    rejected_references: tuple[EvidenceReference, ...] = ()
    reference_results: tuple[ReferenceValidationResult, ...] = ()
    details: str = ""

    def __post_init__(self) -> None:
        if type(self.claim_id) is not str:
            raise GroundingEvidenceValidationError()
        if not isinstance(self.status, GroundingStatus):
            raise GroundingEvidenceValidationError()
        if type(self.is_grounded) is not bool:
            raise GroundingEvidenceValidationError()
        if type(self.conflict_state) is not ConflictState:
            raise GroundingEvidenceValidationError()
        if type(self.uncertainty_state) is not UncertaintyState:
            raise GroundingEvidenceValidationError()
        if not isinstance(self.citation_ids, tuple):
            raise GroundingEvidenceValidationError()
        if not isinstance(self.locators, tuple):
            raise GroundingEvidenceValidationError()
        if not isinstance(self.verified_references, tuple):
            raise GroundingEvidenceValidationError()
        if not isinstance(self.rejected_references, tuple):
            raise GroundingEvidenceValidationError()
        if not isinstance(self.reference_results, tuple):
            raise GroundingEvidenceValidationError()
        if type(self.details) is not str:
            raise GroundingEvidenceValidationError()

    def __repr__(self) -> str:
        return "GroundingValidationOutcome()"

    def __str__(self) -> str:
        return "GroundingValidationOutcome()"


ValidationOutcome = GroundingValidationOutcome


# =============================================================================
# Evidence Normalization and Conflict Detection
# =============================================================================

def _normalize_injected_record(record: Any) -> SourceExcerpt:
    """Normalize supported citation and excerpt records into a SourceExcerpt."""
    if type(record) is SourceExcerpt:
        return record

    if isinstance(record, SourceCitation):
        return SourceExcerpt(
            citation_id=record.citation_id,
            source_kind=str(record.source_kind),
            locator=record.locator,
            text=record.text,
            untrusted=True,
        )

    # DocumentTextChunk from saraswati_api.document_text
    if type(record).__name__ == "DocumentTextChunk" and hasattr(record, "start_char") and hasattr(record, "end_char"):
        sc = getattr(record, "start_char")
        ec = getattr(record, "end_char")
        txt = getattr(record, "text", "")
        cid = f"doc:chunk:{sc}-{ec}"
        return SourceExcerpt(
            citation_id=cid,
            source_kind="document_chunks",
            locator=f"{sc}-{ec}",
            text=txt,
            untrusted=True,
            start_char=sc,
            end_char=ec,
        )

    # Duck-typed or DTO records (such as DocumentChunkCitation or WebEvidenceCitation)
    try:
        cid = getattr(record, "citation_id", None)
        text = getattr(record, "text", None) or getattr(record, "snippet", None)
        if text is None:
            raise GroundingEvidenceValidationError()

        kind = getattr(record, "source_kind", None)
        if kind is None:
            # Infer from citation_id prefix or class name
            if isinstance(cid, str) and cid.startswith("web:"):
                kind = "web_evidence"
            elif isinstance(cid, str) and cid.startswith("doc:"):
                kind = "document_chunks"
            elif hasattr(record, "url"):
                kind = "web_evidence"
            else:
                kind = "document_chunks"

        loc = getattr(record, "locator", None)
        if loc is None:
            if hasattr(record, "url") and isinstance(record.url, str):
                loc = record.url
            elif hasattr(record, "sequence_number") and isinstance(record.sequence_number, int):
                loc = f"chunk:{record.sequence_number}"
            elif isinstance(cid, str):
                loc = cid
            else:
                raise GroundingEvidenceValidationError()

        conflicts = getattr(record, "conflicts_with", ())
        if not isinstance(conflicts, tuple):
            conflicts = tuple(conflicts)

        sc = getattr(record, "start_char", None)
        ec = getattr(record, "end_char", None)
        if type(sc) is not int or isinstance(sc, bool):
            sc = None
        if type(ec) is not int or isinstance(ec, bool):
            ec = None

        return SourceExcerpt(
            citation_id=cid,
            source_kind=kind,
            locator=loc,
            text=text,
            untrusted=True,
            conflicts_with=conflicts,
            start_char=sc,
            end_char=ec,
        )
    except GroundingEvidenceError:
        raise
    except Exception:
        raise GroundingEvidenceValidationError() from None


def _check_quotes_conflict(quote_a: str, quote_b: str) -> bool:
    """Deterministically check if two quotes contain directly contradictory assertions."""
    words_a = [w.lower() for w in _WORD_PATTERN.findall(quote_a)]
    words_b = [w.lower() for w in _WORD_PATTERN.findall(quote_b)]
    if not words_a or not words_b:
        return False

    set_a = set(words_a)
    set_b = set(words_b)

    # 1. Antonym/opposite pairs check
    for pair in _OPPOSITE_PAIRS:
        p_list = list(pair)
        word1, word2 = p_list[0], p_list[1]
        if (word1 in set_a and word2 in set_b) or (word2 in set_a and word1 in set_b):
            common_words = (set_a & set_b) - pair - _NEGATION_WORDS
            if len(common_words) >= 2 or len(common_words) >= min(len(set_a), len(set_b)) // 2:
                return True

    # 2. Direct negation check
    has_neg_a = bool(set_a & _NEGATION_WORDS)
    has_neg_b = bool(set_b & _NEGATION_WORDS)
    if has_neg_a != has_neg_b:
        non_neg_a = set_a - _NEGATION_WORDS
        non_neg_b = set_b - _NEGATION_WORDS
        common_words = non_neg_a & non_neg_b
        if common_words and len(common_words) >= max(len(non_neg_a), len(non_neg_b)) - 2:
            return True

    return False


# =============================================================================
# Validator Implementation
# =============================================================================

class GroundingEvidenceValidator:
    """Deterministic validator for claim evidence references against available evidence."""

    def __init__(
        self,
        evidence: Sequence[Any] | Mapping[str, Any] = (),
        *,
        conflicting_citation_pairs: Sequence[tuple[str, str]] | None = None,
    ) -> None:
        try:
            self._evidence_by_id: dict[str, SourceExcerpt] = {}
            self._conflicting_citation_ids: set[str] = set()
            self._conflict_pairs: set[frozenset[str]] = set()

            if conflicting_citation_pairs is not None:
                if not isinstance(conflicting_citation_pairs, (tuple, list)):
                    raise GroundingEvidenceValidationError()
                for pair in conflicting_citation_pairs:
                    if not isinstance(pair, (tuple, list)) or len(pair) != 2:
                        raise GroundingEvidenceValidationError()
                    id1, id2 = pair
                    if type(id1) is not str or type(id2) is not str:
                        raise GroundingEvidenceValidationError()
                    norm_id1 = _check_strict_str(id1, min_len=1, max_len=MAX_CITATION_ID_LEN)
                    norm_id2 = _check_strict_str(id2, min_len=1, max_len=MAX_CITATION_ID_LEN)
                    self._conflict_pairs.add(frozenset({norm_id1, norm_id2}))

            raw_records: list[Any] = []
            if isinstance(evidence, Mapping):
                raw_records.extend(evidence.values())
            elif isinstance(evidence, (tuple, list)):
                raw_records.extend(evidence)
            else:
                raise GroundingEvidenceValidationError()

            if len(raw_records) > MAX_EVIDENCE_RECORDS:
                raise GroundingEvidenceValidationError()

            for item in raw_records:
                normalized = _normalize_injected_record(item)
                cid = normalized.citation_id

                if cid in self._evidence_by_id:
                    existing = self._evidence_by_id[cid]
                    if (
                        existing.text != normalized.text
                        or existing.locator != normalized.locator
                        or existing.source_kind != normalized.source_kind
                    ):
                        self._conflicting_citation_ids.add(cid)
                else:
                    self._evidence_by_id[cid] = normalized

                for target_cid in normalized.conflicts_with:
                    self._conflict_pairs.add(frozenset({cid, target_cid}))
        except GroundingEvidenceError:
            raise
        except Exception:
            raise GroundingEvidenceValidationError() from None

    def validate(self, claim: GroundingClaim) -> GroundingValidationOutcome:
        """Deterministically validate claim references against available evidence."""
        if type(claim) is not GroundingClaim:
            raise GroundingEvidenceValidationError()

        all_citation_ids = tuple(sorted(dict.fromkeys(r.citation_id for r in claim.references)))
        all_locators = tuple(sorted(dict.fromkeys(r.locator for r in claim.references)))

        # 1. Handle claims with no references
        if not claim.references:
            return GroundingValidationOutcome(
                claim_id=claim.claim_id,
                status=GroundingStatus.INSUFFICIENT,
                is_grounded=False,
                conflict_state=ConflictState(is_conflicting=False, conflicting_citation_ids=()),
                uncertainty_state=UncertaintyState(
                    is_uncertain=True,
                    insufficient_evidence=True,
                    missing_citation_ids=(),
                    unverified_citation_ids=(),
                    reason="No evidence references provided",
                ),
                citation_ids=(),
                locators=(),
                verified_references=(),
                rejected_references=(),
                reference_results=(),
                details="No evidence references provided",
            )

        # 2. Check pairwise conflicts declared or injected
        conflicting_ids: set[str] = set()
        for cid in all_citation_ids:
            if cid in self._conflicting_citation_ids:
                conflicting_ids.add(cid)

        for pair in self._conflict_pairs:
            pair_list = list(pair)
            if len(pair_list) == 2:
                id1, id2 = pair_list[0], pair_list[1]
                if id1 in all_citation_ids and id2 in all_citation_ids:
                    conflicting_ids.add(id1)
                    conflicting_ids.add(id2)

        # 3. Check pairwise quote contradictions among references
        ref_count = len(claim.references)
        for i in range(ref_count):
            ref_a = claim.references[i]
            for j in range(i + 1, ref_count):
                ref_b = claim.references[j]
                if _check_quotes_conflict(ref_a.exact_quote, ref_b.exact_quote):
                    conflicting_ids.add(ref_a.citation_id)
                    conflicting_ids.add(ref_b.citation_id)

        # 4. Validate each reference
        reference_results: list[ReferenceValidationResult] = []
        verified_refs: list[EvidenceReference] = []
        rejected_refs: list[EvidenceReference] = []

        missing_cids: set[str] = set()
        mismatched_cids: set[str] = set()

        for ref in claim.references:
            if ref.citation_id in conflicting_ids:
                res = ReferenceValidationResult(
                    citation_id=ref.citation_id,
                    source_kind=ref.source_kind,
                    locator=ref.locator,
                    exact_quote=ref.exact_quote,
                    status=ReferenceValidationStatus.CONFLICTING,
                    is_valid=False,
                    reason="Conflicting evidence detected",
                )
                reference_results.append(res)
                rejected_refs.append(ref)
                continue

            if ref.citation_id not in self._evidence_by_id:
                missing_cids.add(ref.citation_id)
                is_fabricated = not (
                    ref.citation_id.startswith("doc:") or ref.citation_id.startswith("web:")
                )
                ref_status = (
                    ReferenceValidationStatus.FABRICATED_ID
                    if is_fabricated
                    else ReferenceValidationStatus.MISSING_EVIDENCE
                )
                res = ReferenceValidationResult(
                    citation_id=ref.citation_id,
                    source_kind=ref.source_kind,
                    locator=ref.locator,
                    exact_quote=ref.exact_quote,
                    status=ref_status,
                    is_valid=False,
                    reason=(
                        "Fabricated citation identifier"
                        if is_fabricated
                        else "Citation not found in available evidence"
                    ),
                )
                reference_results.append(res)
                rejected_refs.append(ref)
                continue

            source = self._evidence_by_id[ref.citation_id]

            if ref.source_kind != source.source_kind:
                mismatched_cids.add(ref.citation_id)
                res = ReferenceValidationResult(
                    citation_id=ref.citation_id,
                    source_kind=ref.source_kind,
                    locator=ref.locator,
                    exact_quote=ref.exact_quote,
                    status=ReferenceValidationStatus.MISMATCHED_KIND,
                    is_valid=False,
                    reason="Mismatched source kind",
                )
                reference_results.append(res)
                rejected_refs.append(ref)
                continue

            # Verify locator
            locator_match = ref.locator == source.locator
            if not locator_match:
                if ref.locator == source.citation_id:
                    locator_match = True
                elif source.start_char is not None and source.end_char is not None:
                    if ref.locator in (
                        f"{source.start_char}-{source.end_char}",
                        f"chars:{source.start_char}-{source.end_char}",
                    ):
                        locator_match = True

            if not locator_match:
                mismatched_cids.add(ref.citation_id)
                res = ReferenceValidationResult(
                    citation_id=ref.citation_id,
                    source_kind=ref.source_kind,
                    locator=ref.locator,
                    exact_quote=ref.exact_quote,
                    status=ReferenceValidationStatus.MISMATCHED_LOCATOR,
                    is_valid=False,
                    reason="Mismatched locator",
                )
                reference_results.append(res)
                rejected_refs.append(ref)
                continue

            # Verify exact quote matching
            quote_valid = False
            if ref.start_char is not None and ref.end_char is not None:
                # 1. Direct offset into chunk text
                if 0 <= ref.start_char < ref.end_char <= len(source.text):
                    slice_text = source.text[ref.start_char : ref.end_char]
                    if slice_text == ref.exact_quote:
                        quote_valid = True
                # 2. Offset relative to source document start_char
                if not quote_valid and source.start_char is not None:
                    if source.start_char <= ref.start_char < ref.end_char:
                        rel_start = ref.start_char - source.start_char
                        rel_end = ref.end_char - source.start_char
                        if 0 <= rel_start < rel_end <= len(source.text):
                            if source.text[rel_start:rel_end] == ref.exact_quote:
                                quote_valid = True
            else:
                if ref.exact_quote in source.text:
                    quote_valid = True

            if not quote_valid:
                mismatched_cids.add(ref.citation_id)
                res = ReferenceValidationResult(
                    citation_id=ref.citation_id,
                    source_kind=ref.source_kind,
                    locator=ref.locator,
                    exact_quote=ref.exact_quote,
                    status=ReferenceValidationStatus.MISMATCHED_QUOTE,
                    is_valid=False,
                    reason="Exact quote not found in source text",
                )
                reference_results.append(res)
                rejected_refs.append(ref)
                continue

            # Reference is valid
            res = ReferenceValidationResult(
                citation_id=ref.citation_id,
                source_kind=ref.source_kind,
                locator=ref.locator,
                exact_quote=ref.exact_quote,
                status=ReferenceValidationStatus.VALID,
                is_valid=True,
                reason="Exact quote and locator verified",
            )
            reference_results.append(res)
            verified_refs.append(ref)

        # 5. Determine overall outcome status
        conflict_state = ConflictState(
            is_conflicting=bool(conflicting_ids),
            conflicting_citation_ids=tuple(sorted(conflicting_ids)),
            reason="Conflicting evidence detected across citations" if conflicting_ids else "",
        )

        uncertainty_state = UncertaintyState(
            is_uncertain=bool(missing_cids or mismatched_cids),
            insufficient_evidence=bool(missing_cids),
            missing_citation_ids=tuple(sorted(missing_cids)),
            unverified_citation_ids=tuple(sorted(missing_cids | mismatched_cids)),
            reason="Evidence missing or unverified" if (missing_cids or mismatched_cids) else "",
        )

        if conflicting_ids:
            overall_status = GroundingStatus.CONFLICTING
            is_grounded = False
            details = "Validation failed: conflicting evidence detected"
        elif missing_cids:
            overall_status = GroundingStatus.INSUFFICIENT
            is_grounded = False
            details = "Validation failed: insufficient or missing evidence"
        elif mismatched_cids:
            overall_status = GroundingStatus.MISMATCHED
            is_grounded = False
            details = "Validation failed: mismatched citation id, kind, locator, or quote"
        else:
            overall_status = GroundingStatus.GROUNDED
            is_grounded = True
            details = "Claim grounded in verified evidence references"

        # Deterministic sorting of verified and rejected references
        verified_refs.sort(
            key=lambda r: (
                r.citation_id,
                r.locator,
                r.exact_quote,
                r.start_char if r.start_char is not None else -1,
                r.end_char if r.end_char is not None else -1,
            )
        )
        rejected_refs.sort(
            key=lambda r: (
                r.citation_id,
                r.locator,
                r.exact_quote,
                r.start_char if r.start_char is not None else -1,
                r.end_char if r.end_char is not None else -1,
            )
        )

        return GroundingValidationOutcome(
            claim_id=claim.claim_id,
            status=overall_status,
            is_grounded=is_grounded,
            conflict_state=conflict_state,
            uncertainty_state=uncertainty_state,
            citation_ids=all_citation_ids,
            locators=all_locators,
            verified_references=tuple(verified_refs),
            rejected_references=tuple(rejected_refs),
            reference_results=tuple(reference_results),
            details=details,
        )


def validate_claim_evidence(
    claim: GroundingClaim,
    evidence: Sequence[Any] | Mapping[str, Any] = (),
    *,
    conflicting_citation_pairs: Sequence[tuple[str, str]] | None = None,
) -> GroundingValidationOutcome:
    """Validate claim grounding evidence using a GroundingEvidenceValidator."""
    validator = GroundingEvidenceValidator(
        evidence=evidence,
        conflicting_citation_pairs=conflicting_citation_pairs,
    )
    return validator.validate(claim)


validate_claim = validate_claim_evidence
