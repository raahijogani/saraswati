"""Pure backend contract boundary for future isolated Manim rendering.

Architectural and safety boundaries:
1. Pure contract boundary:
   Defines frozen, slotted immutable request and outcome DTOs, closed scene kind
   whitelists, explicit resource limits, safe media metadata, and input validators.
   Does not invoke subprocesses, Docker containers, filesystem I/O, network calls,
   or database operations.
2. Closed scene kind allowlist:
   Only explicitly enumerated educational scene kinds (graph, number_line,
   coordinate_plot, geometric_construction) are permitted. Unregistered or arbitrary
   scene kinds are strictly rejected.
3. Strict UUID references:
   Owner, artifact, and job identities must be canonical 36-character hyphenated UUIDs
   or exact UUID instances. Bool, int, float, and UUID subclasses are rejected.
4. Bounded titles, descriptions, and scene parameters:
   All text fields have strict length and content bounds. Null bytes and non-printable
   control characters are rejected. Parameter schemas are closed and validated per scene kind.
5. Strict security scanning and input sanitization:
   Arbitrary Python code, source definitions, file paths, directory traversal,
   shell commands, network URLs, credentials/secrets, unknown fields, and prompt-injection
   patterns are strictly rejected as executable input.
6. Explicit resource limits:
   Enforces finite, positive bounds on animation duration, dimensions (width, height),
   framerate (fps), frame count, output byte size, and timeout. Cross-validates timeouts
   and frame counts against duration and framerate.
7. Safe media metadata and fixed sanitized errors:
   Render outcomes distinguish completed, failed, timed_out, and cancelled states.
   Completed outcomes require valid, bounded SafeMediaMetadata with approved media types
   and SHA-256 digests. Failed, timed_out, and cancelled outcomes require structured,
   fixed error codes and sanitized constant error messages.
8. Canary protection and redaction:
   Exceptions and DTO string representations (__str__, __repr__) never reflect caller
   payloads, untrusted text, or canary strings. Exception context and causes are suppressed.
9. Deterministic serialization:
   Provides canonical JSON serialization with sorted keys and normalized representations
   for reproducible transport.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
import copy
from dataclasses import dataclass, field
from datetime import datetime, timezone
from enum import StrEnum
import json
import math
import re
from types import MappingProxyType
from typing import Any, Final, Optional
from uuid import UUID

__all__ = [
    "ALLOWED_ERROR_CODES",
    "ALLOWED_ERROR_MESSAGES",
    "ALLOWED_MANIM_SCENE_KINDS",
    "ALLOWED_MEDIA_TYPES",
    "ALLOWED_RENDER_STATUSES",
    "ALLOWED_SCENE_PARAMETERS",
    "ERROR_INVALID_MEDIA_METADATA",
    "ERROR_INVALID_RENDER_REQUEST",
    "ERROR_RENDER_CANCELLED",
    "ERROR_RENDER_EXECUTION_FAILED",
    "ERROR_RENDER_SECURITY_VIOLATION",
    "ERROR_RENDER_TIMED_OUT",
    "ERROR_UNKNOWN_FIELD",
    "MAX_DESCRIPTION_LEN",
    "MAX_DURATION_SECONDS",
    "MAX_FPS",
    "MAX_FRAME_COUNT",
    "MAX_HEIGHT",
    "MAX_OUTPUT_BYTES",
    "MAX_PROVENANCE_COUNT",
    "MAX_PROVENANCE_ID_LEN",
    "MAX_STORAGE_KEY_LEN",
    "MAX_TIMEOUT_SECONDS",
    "MAX_TITLE_LEN",
    "MAX_WIDTH",
    "MIN_DURATION_SECONDS",
    "MIN_FPS",
    "MIN_FRAME_COUNT",
    "MIN_HEIGHT",
    "MIN_OUTPUT_BYTES",
    "MIN_STORAGE_KEY_LEN",
    "MIN_TIMEOUT_SECONDS",
    "MIN_TITLE_LEN",
    "MIN_WIDTH",
    "ManimRenderCancelledError",
    "ManimRenderError",
    "ManimRenderErrorCode",
    "ManimRenderExecutionError",
    "ManimRenderOutcome",
    "ManimRenderRequest",
    "ManimRenderSecurityError",
    "ManimRenderStatus",
    "ManimRenderTimeoutError",
    "ManimRenderValidationError",
    "ManimResourceLimits",
    "ManimSceneKind",
    "SafeMediaMetadata",
    "create_cancelled_outcome",
    "create_completed_outcome",
    "create_failed_outcome",
    "create_manim_render_request",
    "create_timed_out_outcome",
    "deserialize_render_outcome",
    "deserialize_render_request",
    "serialize_render_outcome",
    "serialize_render_request",
]

# =============================================================================
# Error Messages and Codes
# =============================================================================

ERROR_INVALID_RENDER_REQUEST: Final[str] = "Invalid animation render request"
ERROR_RENDER_SECURITY_VIOLATION: Final[str] = "Animation render security policy violation"
ERROR_RENDER_EXECUTION_FAILED: Final[str] = "Animation render execution failed"
ERROR_RENDER_TIMED_OUT: Final[str] = "Animation render execution timed out"
ERROR_RENDER_CANCELLED: Final[str] = "Animation render execution was cancelled"
ERROR_INVALID_MEDIA_METADATA: Final[str] = "Invalid animation render media metadata"
ERROR_UNKNOWN_FIELD: Final[str] = "Unknown field in render contract"

ALLOWED_ERROR_MESSAGES: Final[frozenset[str]] = frozenset({
    ERROR_INVALID_RENDER_REQUEST,
    ERROR_RENDER_SECURITY_VIOLATION,
    ERROR_RENDER_EXECUTION_FAILED,
    ERROR_RENDER_TIMED_OUT,
    ERROR_RENDER_CANCELLED,
    ERROR_INVALID_MEDIA_METADATA,
    ERROR_UNKNOWN_FIELD,
    "Render internal execution error",
    "Render resource limit exceeded",
})


# =============================================================================
# Closed Enums
# =============================================================================


class ManimSceneKind(StrEnum):
    """Closed allowlist of approved animation scene kinds."""

    GRAPH = "graph"
    NUMBER_LINE = "number_line"
    COORDINATE_PLOT = "coordinate_plot"
    GEOMETRIC_CONSTRUCTION = "geometric_construction"


ALLOWED_MANIM_SCENE_KINDS: Final[frozenset[ManimSceneKind]] = frozenset(ManimSceneKind)
_ALLOWED_SCENE_KIND_STRS: Final[frozenset[str]] = frozenset(
    k.value for k in ManimSceneKind
)


class ManimRenderStatus(StrEnum):
    """Closed set of animation render job outcome statuses."""

    COMPLETED = "completed"
    FAILED = "failed"
    TIMED_OUT = "timed_out"
    CANCELLED = "cancelled"


ALLOWED_RENDER_STATUSES: Final[frozenset[ManimRenderStatus]] = frozenset(
    ManimRenderStatus
)
_ALLOWED_RENDER_STATUS_STRS: Final[frozenset[str]] = frozenset(
    s.value for s in ManimRenderStatus
)


class ManimRenderErrorCode(StrEnum):
    """Structured, fixed error codes for render failures."""

    INVALID_REQUEST = "invalid_request"
    SECURITY_VIOLATION = "security_violation"
    SCENE_NOT_ALLOWED = "scene_not_allowed"
    RESOURCE_LIMIT_EXCEEDED = "resource_limit_exceeded"
    EXECUTION_FAILED = "execution_failed"
    TIMED_OUT = "timed_out"
    CANCELLED = "cancelled"
    INTERNAL_ERROR = "internal_error"


ALLOWED_ERROR_CODES: Final[frozenset[ManimRenderErrorCode]] = frozenset(
    ManimRenderErrorCode
)
_ALLOWED_ERROR_CODE_STRS: Final[frozenset[str]] = frozenset(
    c.value for c in ManimRenderErrorCode
)


# =============================================================================
# Closed Sets, Formats, and Numerical Bounds
# =============================================================================

ALLOWED_MEDIA_TYPES: Final[frozenset[str]] = frozenset({
    "video/mp4",
    "image/gif",
    "image/webp",
    "image/png",
    "image/svg+xml",
})

MIN_DURATION_SECONDS: Final[float] = 0.1
MAX_DURATION_SECONDS: Final[float] = 300.0  # 5 minutes maximum

MIN_WIDTH: Final[int] = 160
MAX_WIDTH: Final[int] = 3840  # 4K maximum

MIN_HEIGHT: Final[int] = 120
MAX_HEIGHT: Final[int] = 2160

MIN_FPS: Final[int] = 1
MAX_FPS: Final[int] = 60

MIN_FRAME_COUNT: Final[int] = 1
MAX_FRAME_COUNT: Final[int] = 18000  # 300s * 60fps

MIN_OUTPUT_BYTES: Final[int] = 1
MAX_OUTPUT_BYTES: Final[int] = 104_857_600  # 100 MB maximum

MIN_TIMEOUT_SECONDS: Final[float] = 1.0
MAX_TIMEOUT_SECONDS: Final[float] = 600.0  # 10 minutes maximum

MIN_TITLE_LEN: Final[int] = 1
MAX_TITLE_LEN: Final[int] = 256

MAX_DESCRIPTION_LEN: Final[int] = 4096

MIN_STORAGE_KEY_LEN: Final[int] = 1
MAX_STORAGE_KEY_LEN: Final[int] = 1024

MAX_PROVENANCE_COUNT: Final[int] = 100
MAX_PROVENANCE_ID_LEN: Final[int] = 255

MAX_PARAMETER_DEPTH: Final[int] = 5
MAX_PARAMETER_ITEMS: Final[int] = 500
MAX_PARAMETER_STRING_LEN: Final[int] = 1024

_CANONICAL_UUID_RE: Final[re.Pattern[str]] = re.compile(
    r"\A[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}\Z"
)
_SHA256_RE: Final[re.Pattern[str]] = re.compile(r"\A[a-f0-9]{64}\Z")
_STORAGE_KEY_SAFE_RE: Final[re.Pattern[str]] = re.compile(
    r"\A[a-zA-Z0-9_.-]+(/[a-zA-Z0-9_.-]+)*\Z"
)
_PARAM_KEY_RE: Final[re.Pattern[str]] = re.compile(r"\A[a-zA-Z0-9_]{1,64}\Z")

# Allowed parameter keys for each scene kind
ALLOWED_SCENE_PARAMETERS: Final[dict[ManimSceneKind, frozenset[str]]] = {
    ManimSceneKind.GRAPH: frozenset({
        "directed",
        "edges",
        "highlight_edges",
        "highlight_nodes",
        "labels",
        "layout",
        "nodes",
        "theme",
        "weight_labels",
    }),
    ManimSceneKind.NUMBER_LINE: frozenset({
        "highlight_points",
        "include_numbers",
        "intervals",
        "labels",
        "step",
        "theme",
        "unit_size",
        "x_max",
        "x_min",
    }),
    ManimSceneKind.COORDINATE_PLOT: frozenset({
        "axes_labels",
        "functions",
        "grid",
        "highlight_points",
        "plot_type",
        "shading",
        "theme",
        "x_range",
        "y_range",
    }),
    ManimSceneKind.GEOMETRIC_CONSTRUCTION: frozenset({
        "circles",
        "construction_steps",
        "figures",
        "highlight_elements",
        "labels",
        "lines",
        "points",
        "polygons",
        "theme",
    }),
}

_ALLOWED_REQUEST_FIELDS: Final[frozenset[str]] = frozenset({
    "artifact_id",
    "concept_id",
    "description",
    "job_id",
    "lesson_plan_id",
    "owner_id",
    "provenance",
    "resource_limits",
    "scene_kind",
    "scene_parameters",
    "session_id",
    "title",
})

_ALLOWED_LIMIT_FIELDS: Final[frozenset[str]] = frozenset({
    "duration_seconds",
    "fps",
    "frame_count",
    "height",
    "output_bytes",
    "timeout_seconds",
    "width",
})

_ALLOWED_MEDIA_FIELDS: Final[frozenset[str]] = frozenset({
    "byte_size",
    "duration_seconds",
    "fps",
    "frame_count",
    "height",
    "media_type",
    "sha256_digest",
    "storage_key",
    "width",
})

_ALLOWED_OUTCOME_FIELDS: Final[frozenset[str]] = frozenset({
    "artifact_id",
    "completed_at",
    "duration_seconds",
    "error_code",
    "error_message",
    "job_id",
    "media",
    "owner_id",
    "provenance",
    "started_at",
    "status",
})


# =============================================================================
# Exception Hierarchy
# =============================================================================


class ManimRenderError(Exception):
    """Base exception for Manim render contract violations.

    Enforces constant sanitized error messages to prevent leaking untrusted caller text,
    sensitive canaries, system paths, or execution diagnostics.
    """

    _MESSAGE: str = "Animation render error"

    def __init__(self, message: str | None = None) -> None:
        super().__init__(self._MESSAGE)
        self.__cause__ = None
        self.__context__ = None
        self.__suppress_context__ = True

    def __str__(self) -> str:
        return self._MESSAGE

    def __repr__(self) -> str:
        return f"{self.__class__.__name__}({self._MESSAGE!r})"


class ManimRenderValidationError(ManimRenderError, ValueError):
    """Raised when request, limits, or outcome DTOs fail validation."""

    _MESSAGE = ERROR_INVALID_RENDER_REQUEST

    def __init__(self, message: str | None = None) -> None:
        super().__init__(self._MESSAGE)


class ManimRenderSecurityError(ManimRenderValidationError):
    """Raised when untrusted text, code, shell commands, or credentials are detected."""

    _MESSAGE = ERROR_RENDER_SECURITY_VIOLATION

    def __init__(self, message: str | None = None) -> None:
        super().__init__(self._MESSAGE)


class ManimRenderTimeoutError(ManimRenderError, TimeoutError):
    """Raised or referenced when a render job exceeds its allocated timeout."""

    _MESSAGE = ERROR_RENDER_TIMED_OUT

    def __init__(self, message: str | None = None) -> None:
        super().__init__(self._MESSAGE)


class ManimRenderCancelledError(ManimRenderError):
    """Raised or referenced when a render job has been cancelled."""

    _MESSAGE = ERROR_RENDER_CANCELLED

    def __init__(self, message: str | None = None) -> None:
        super().__init__(self._MESSAGE)


class ManimRenderExecutionError(ManimRenderError, RuntimeError):
    """Raised or referenced when a render job execution fails."""

    _MESSAGE = ERROR_RENDER_EXECUTION_FAILED

    def __init__(self, message: str | None = None) -> None:
        super().__init__(self._MESSAGE)


# =============================================================================
# Security Scanning and Text Sanitization
# =============================================================================

# Python / Source Code patterns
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
_RE_WINDOWS_PATHS: Final[re.Pattern[str]] = re.compile(r"(?i)\b[a-z]:[\\/]")

# Shell Commands and Injection
_RE_SHELL_COMMANDS: Final[re.Pattern[str]] = re.compile(
    r"(?i)\b(rm\s+-[a-z]*r[a-z]*f|rmdir|sudo\s+|chmod\s+|chown\s+|kill\s+|bash\s+-c|sh\s+-c|powershell|cmd\.exe|curl\s+|wget\s+|netcat\b|iptables\b)"
)
_RE_SHELL_CHAINING: Final[re.Pattern[str]] = re.compile(
    r"(;|&&|\|\||\|)\s*(rm|sh|bash|cat|ls|curl|wget|python|ruby|perl|chmod)\b"
)
_RE_COMMAND_SUBST: Final[re.Pattern[str]] = re.compile(r"(\$\([^\)]+\)|`[^`]+`)")

# Network URLs
_RE_NETWORK_URLS: Final[re.Pattern[str]] = re.compile(
    r"(?i)\b(https?|ftp|file|ws|wss|gopher|smb|ldap)://"
)

# Credentials and Secrets
_RE_BEARER: Final[re.Pattern[str]] = re.compile(r"(?i)\bbearer\s+[a-z0-9_.-]+")
_RE_JWT: Final[re.Pattern[str]] = re.compile(
    r"eyJ[a-zA-Z0-9_-]{10,}\.eyJ[a-zA-Z0-9_-]{10,}"
)
_RE_CREDENTIAL_ASSIGNMENT: Final[re.Pattern[str]] = re.compile(
    r"(?i)\b(api[_-]?key|secret[_-]?key|auth[_-]?token|access[_-]?token|private[_-]?key|password)\s*[:=]"
)
_RE_KNOWN_SECRET_PREFIXES: Final[re.Pattern[str]] = re.compile(
    r"\b(ghp_[a-zA-Z0-9]{20,}|sk-[a-zA-Z0-9]{20,}|AKIA[0-9A-Z]{16})"
)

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


def _check_untrusted_text(text: str) -> None:
    """Inspect untrusted string input against security policies.

    Rejects null bytes, non-printable control characters, code injection,
    file paths, shell commands, URLs, credentials, and prompt injections.
    """
    if "\x00" in text:
        raise ManimRenderValidationError()

    # Reject non-printable control characters (allow standard \t, \n, \r)
    for ch in text:
        code = ord(ch)
        if code < 32 and ch not in ("\t", "\n", "\r"):
            raise ManimRenderValidationError()

    # Python / code execution
    if (
        _RE_PYTHON_CALLS.search(text)
        or _RE_PYTHON_KEYWORDS.search(text)
        or _RE_PYTHON_DEFS.search(text)
        or _RE_PYTHON_ATTRS.search(text)
    ):
        raise ManimRenderSecurityError()

    # File paths and directory traversal
    if (
        _RE_TRAVERSAL.search(text)
        or _RE_SENSITIVE_PATHS.search(text)
        or _RE_WINDOWS_PATHS.search(text)
    ):
        raise ManimRenderSecurityError()

    # Shell commands and syntax
    if (
        _RE_SHELL_COMMANDS.search(text)
        or _RE_SHELL_CHAINING.search(text)
        or _RE_COMMAND_SUBST.search(text)
    ):
        raise ManimRenderSecurityError()

    # Network URLs
    if _RE_NETWORK_URLS.search(text):
        raise ManimRenderSecurityError()

    # Credentials, tokens, and secrets
    if (
        _RE_BEARER.search(text)
        or _RE_JWT.search(text)
        or _RE_CREDENTIAL_ASSIGNMENT.search(text)
        or _RE_KNOWN_SECRET_PREFIXES.search(text)
    ):
        raise ManimRenderSecurityError()

    # Prompt injections
    for pattern in _RE_PROMPT_INJECTIONS:
        if pattern.search(text):
            raise ManimRenderSecurityError()


# =============================================================================
# Validation Helper Functions
# =============================================================================


def _validate_exact_uuid(val: Any) -> UUID:
    """Validate exact UUID instance or canonical lowercase 36-char UUID string."""
    if type(val) is UUID and not isinstance(val, bool):
        if not (0 <= val.int < (1 << 128)):
            raise ManimRenderValidationError()
        return val

    if type(val) is str and not isinstance(val, bool):
        if len(val) != 36 or not _CANONICAL_UUID_RE.fullmatch(val):
            raise ManimRenderValidationError()
        try:
            parsed = UUID(val)
            if str(parsed) != val:
                raise ManimRenderValidationError()
            return parsed
        except Exception:
            raise ManimRenderValidationError() from None

    raise ManimRenderValidationError()


def _validate_optional_uuid(val: Any) -> UUID | None:
    """Validate optional UUID, returning None if val is None."""
    if val is None:
        return None
    return _validate_exact_uuid(val)


def _validate_exact_int(val: Any, *, min_val: int, max_val: int) -> int:
    """Validate exact builtin int within bounds, strictly rejecting bool and subclasses."""
    if type(val) is not int or isinstance(val, bool):
        raise ManimRenderValidationError()
    if not (min_val <= val <= max_val):
        raise ManimRenderValidationError()
    return val


def _validate_exact_float(
    val: Any, *, min_val: float, max_val: float
) -> float:
    """Validate exact builtin float or int within bounds, strictly rejecting bool and non-finite."""
    if type(val) not in (float, int) or isinstance(val, bool):
        raise ManimRenderValidationError()
    num = float(val)
    if not math.isfinite(num):
        raise ManimRenderValidationError()
    if not (min_val <= num <= max_val):
        raise ManimRenderValidationError()
    return num


def _validate_exact_str(
    val: Any,
    *,
    min_len: int,
    max_len: int,
    strip: bool = False,
) -> str:
    """Validate exact builtin str within bounds, strictly rejecting subclasses."""
    if type(val) is not str or isinstance(val, bool):
        raise ManimRenderValidationError()
    res = val.strip() if strip else val
    if not (min_len <= len(res) <= max_len):
        raise ManimRenderValidationError()
    _check_untrusted_text(res)
    return res


def _validate_scene_kind(val: Any) -> ManimSceneKind:
    """Validate scene kind against closed allowlist."""
    if isinstance(val, ManimSceneKind):
        return val
    if type(val) is str and not isinstance(val, bool):
        if val in _ALLOWED_SCENE_KIND_STRS:
            return ManimSceneKind(val)
    raise ManimRenderValidationError()


def _validate_render_status(val: Any) -> ManimRenderStatus:
    """Validate render outcome status against closed set."""
    if isinstance(val, ManimRenderStatus):
        return val
    if type(val) is str and not isinstance(val, bool):
        if val in _ALLOWED_RENDER_STATUS_STRS:
            return ManimRenderStatus(val)
    raise ManimRenderValidationError()


def _validate_error_code(val: Any) -> ManimRenderErrorCode | None:
    """Validate error code against closed set."""
    if val is None:
        return None
    if isinstance(val, ManimRenderErrorCode):
        return val
    if type(val) is str and not isinstance(val, bool):
        if val in _ALLOWED_ERROR_CODE_STRS:
            return ManimRenderErrorCode(val)
    raise ManimRenderValidationError()


def _validate_provenance(items: Any) -> tuple[str, ...]:
    """Validate bounded sequence of opaque provenance identifiers."""
    if not isinstance(items, (list, tuple)):
        raise ManimRenderValidationError()
    if len(items) > MAX_PROVENANCE_COUNT:
        raise ManimRenderValidationError()

    clean: list[str] = []
    for item in items:
        if type(item) is not str or isinstance(item, bool):
            raise ManimRenderValidationError()
        if not (1 <= len(item) <= MAX_PROVENANCE_ID_LEN):
            raise ManimRenderValidationError()
        if "\x00" in item:
            raise ManimRenderValidationError()
        clean.append(item)
    return tuple(clean)


def _validate_storage_key(val: Any) -> str:
    """Validate opaque storage key against traversal and formatting rules."""
    if type(val) is not str or isinstance(val, bool):
        raise ManimRenderValidationError()
    if not (MIN_STORAGE_KEY_LEN <= len(val) <= MAX_STORAGE_KEY_LEN):
        raise ManimRenderValidationError()
    if "\x00" in val or ".." in val or val.startswith("/") or val.endswith("/"):
        raise ManimRenderValidationError()
    if not _STORAGE_KEY_SAFE_RE.fullmatch(val):
        raise ManimRenderValidationError()
    return val


def _validate_sha256_digest(val: Any) -> str:
    """Validate 64-character lowercase hexadecimal SHA-256 digest."""
    if type(val) is not str or isinstance(val, bool):
        raise ManimRenderValidationError()
    if not _SHA256_RE.fullmatch(val):
        raise ManimRenderValidationError()
    return val


def _validate_media_type(val: Any) -> str:
    """Validate media type against closed allowlist."""
    if type(val) is not str or isinstance(val, bool):
        raise ManimRenderValidationError()
    if val not in ALLOWED_MEDIA_TYPES:
        raise ManimRenderValidationError()
    return val


def _validate_timestamp(val: Any) -> datetime | None:
    """Validate timezone-aware datetime normalized to UTC."""
    if val is None:
        return None
    if type(val) is not datetime or isinstance(val, bool):
        raise ManimRenderValidationError()
    if val.tzinfo is None:
        raise ManimRenderValidationError()
    try:
        return val.astimezone(timezone.utc)
    except Exception:
        raise ManimRenderValidationError() from None


def _validate_nested_param_value(
    val: Any, depth: int, item_counter: list[int]
) -> Any:
    """Recursively validate parameter values ensuring safe types, bounds, and immutability."""
    if depth > MAX_PARAMETER_DEPTH:
        raise ManimRenderValidationError()

    item_counter[0] += 1
    if item_counter[0] > MAX_PARAMETER_ITEMS:
        raise ManimRenderValidationError()

    if val is None:
        return None

    if type(val) is bool:
        return val

    if type(val) is int:
        return val

    if type(val) is float:
        if not math.isfinite(val):
            raise ManimRenderValidationError()
        return val

    if type(val) is str:
        if len(val) > MAX_PARAMETER_STRING_LEN:
            raise ManimRenderValidationError()
        _check_untrusted_text(val)
        return val

    if isinstance(val, (list, tuple)):
        return tuple(
            _validate_nested_param_value(v, depth + 1, item_counter)
            for v in val
        )

    if isinstance(val, (dict, Mapping)):
        cleaned_dict: dict[str, Any] = {}
        for k, v in val.items():
            if type(k) is not str or isinstance(k, bool):
                raise ManimRenderValidationError()
            if not _PARAM_KEY_RE.fullmatch(k):
                raise ManimRenderValidationError()
            cleaned_dict[k] = _validate_nested_param_value(
                v, depth + 1, item_counter
            )
        return MappingProxyType(cleaned_dict)

    raise ManimRenderValidationError()


def _validate_scene_parameters(
    scene_kind: ManimSceneKind, raw_params: Any
) -> MappingProxyType[str, Any]:
    """Validate scene parameters against the closed parameter whitelist for scene_kind."""
    if not isinstance(raw_params, (dict, Mapping)):
        raise ManimRenderValidationError()

    allowed_keys = ALLOWED_SCENE_PARAMETERS[scene_kind]
    unknown_keys = set(raw_params.keys()) - allowed_keys
    if unknown_keys:
        raise ManimRenderValidationError()

    item_counter = [0]
    cleaned: dict[str, Any] = {}
    for key, val in raw_params.items():
        if type(key) is not str or isinstance(key, bool):
            raise ManimRenderValidationError()
        cleaned[key] = _validate_nested_param_value(val, 1, item_counter)

    return MappingProxyType(cleaned)


# =============================================================================
# DTO Definitions
# =============================================================================


@dataclass(frozen=True, slots=True, repr=False)
class ManimResourceLimits:
    """Explicit, bounded execution and resource limits for a Manim render job."""

    duration_seconds: float = 30.0
    width: int = 1920
    height: int = 1080
    fps: int = 30
    frame_count: int = 900
    output_bytes: int = 52_428_800  # 50 MB default
    timeout_seconds: float = 60.0

    def __post_init__(self) -> None:
        norm_duration = _validate_exact_float(
            self.duration_seconds,
            min_val=MIN_DURATION_SECONDS,
            max_val=MAX_DURATION_SECONDS,
        )
        norm_width = _validate_exact_int(
            self.width, min_val=MIN_WIDTH, max_val=MAX_WIDTH
        )
        norm_height = _validate_exact_int(
            self.height, min_val=MIN_HEIGHT, max_val=MAX_HEIGHT
        )
        norm_fps = _validate_exact_int(
            self.fps, min_val=MIN_FPS, max_val=MAX_FPS
        )
        norm_frames = _validate_exact_int(
            self.frame_count,
            min_val=MIN_FRAME_COUNT,
            max_val=MAX_FRAME_COUNT,
        )
        norm_bytes = _validate_exact_int(
            self.output_bytes,
            min_val=MIN_OUTPUT_BYTES,
            max_val=MAX_OUTPUT_BYTES,
        )
        norm_timeout = _validate_exact_float(
            self.timeout_seconds,
            min_val=MIN_TIMEOUT_SECONDS,
            max_val=MAX_TIMEOUT_SECONDS,
        )

        # Cross-validation
        if norm_timeout < norm_duration:
            raise ManimRenderValidationError()

        min_required_frames = math.ceil(norm_duration * norm_fps)
        if norm_frames < min_required_frames:
            raise ManimRenderValidationError()

        object.__setattr__(self, "duration_seconds", norm_duration)
        object.__setattr__(self, "width", norm_width)
        object.__setattr__(self, "height", norm_height)
        object.__setattr__(self, "fps", norm_fps)
        object.__setattr__(self, "frame_count", norm_frames)
        object.__setattr__(self, "output_bytes", norm_bytes)
        object.__setattr__(self, "timeout_seconds", norm_timeout)

    def __repr__(self) -> str:
        return (
            f"ManimResourceLimits(duration={self.duration_seconds}s, "
            f"resolution={self.width}x{self.height}, fps={self.fps}, "
            f"frame_count={self.frame_count}, timeout={self.timeout_seconds}s)"
        )

    def __str__(self) -> str:
        return self.__repr__()

    def to_dict(self) -> dict[str, Any]:
        """Convert limits to deterministic dictionary representation."""
        return {
            "duration_seconds": self.duration_seconds,
            "fps": self.fps,
            "frame_count": self.frame_count,
            "height": self.height,
            "output_bytes": self.output_bytes,
            "timeout_seconds": self.timeout_seconds,
            "width": self.width,
        }

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> ManimResourceLimits:
        """Create limits from dictionary, rejecting unknown fields."""
        if not isinstance(data, (dict, Mapping)):
            raise ManimRenderValidationError()
        unknown = set(data.keys()) - _ALLOWED_LIMIT_FIELDS
        if unknown:
            raise ManimRenderValidationError()
        return cls(**data)


@dataclass(frozen=True, slots=True, repr=False)
class SafeMediaMetadata:
    """Validated, safe metadata for completed animation render artifacts."""

    media_type: str
    byte_size: int
    sha256_digest: str
    storage_key: str
    width: int
    height: int
    fps: int
    duration_seconds: float
    frame_count: int

    def __post_init__(self) -> None:
        norm_type = _validate_media_type(self.media_type)
        norm_size = _validate_exact_int(
            self.byte_size, min_val=MIN_OUTPUT_BYTES, max_val=MAX_OUTPUT_BYTES
        )
        norm_digest = _validate_sha256_digest(self.sha256_digest)
        norm_key = _validate_storage_key(self.storage_key)
        norm_width = _validate_exact_int(
            self.width, min_val=MIN_WIDTH, max_val=MAX_WIDTH
        )
        norm_height = _validate_exact_int(
            self.height, min_val=MIN_HEIGHT, max_val=MAX_HEIGHT
        )
        norm_fps = _validate_exact_int(
            self.fps, min_val=MIN_FPS, max_val=MAX_FPS
        )
        norm_duration = _validate_exact_float(
            self.duration_seconds,
            min_val=MIN_DURATION_SECONDS,
            max_val=MAX_DURATION_SECONDS,
        )
        norm_frames = _validate_exact_int(
            self.frame_count,
            min_val=MIN_FRAME_COUNT,
            max_val=MAX_FRAME_COUNT,
        )

        object.__setattr__(self, "media_type", norm_type)
        object.__setattr__(self, "byte_size", norm_size)
        object.__setattr__(self, "sha256_digest", norm_digest)
        object.__setattr__(self, "storage_key", norm_key)
        object.__setattr__(self, "width", norm_width)
        object.__setattr__(self, "height", norm_height)
        object.__setattr__(self, "fps", norm_fps)
        object.__setattr__(self, "duration_seconds", norm_duration)
        object.__setattr__(self, "frame_count", norm_frames)

    def __repr__(self) -> str:
        return (
            f"SafeMediaMetadata(media_type={self.media_type!r}, "
            f"byte_size={self.byte_size}, digest={self.sha256_digest[:8]}...)"
        )

    def __str__(self) -> str:
        return self.__repr__()

    def to_dict(self) -> dict[str, Any]:
        """Convert media metadata to deterministic dictionary representation."""
        return {
            "byte_size": self.byte_size,
            "duration_seconds": self.duration_seconds,
            "fps": self.fps,
            "frame_count": self.frame_count,
            "height": self.height,
            "media_type": self.media_type,
            "sha256_digest": self.sha256_digest,
            "storage_key": self.storage_key,
            "width": self.width,
        }

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> SafeMediaMetadata:
        """Create media metadata from dictionary, rejecting unknown fields."""
        if not isinstance(data, (dict, Mapping)):
            raise ManimRenderValidationError()
        unknown = set(data.keys()) - _ALLOWED_MEDIA_FIELDS
        if unknown:
            raise ManimRenderValidationError()
        return cls(**data)


@dataclass(frozen=True, slots=True, repr=False)
class ManimRenderRequest:
    """Immutable, validated specification for an approved animation render job."""

    job_id: UUID
    owner_id: UUID
    artifact_id: UUID
    scene_kind: ManimSceneKind
    title: str
    description: str | None = None
    scene_parameters: Mapping[str, Any] = field(default_factory=dict)
    resource_limits: ManimResourceLimits = field(
        default_factory=ManimResourceLimits
    )
    provenance: tuple[str, ...] = ()
    concept_id: UUID | None = None
    session_id: UUID | None = None
    lesson_plan_id: UUID | None = None

    def __post_init__(self) -> None:
        norm_job = _validate_exact_uuid(self.job_id)
        norm_owner = _validate_exact_uuid(self.owner_id)
        norm_artifact = _validate_exact_uuid(self.artifact_id)
        norm_scene = _validate_scene_kind(self.scene_kind)

        norm_title = _validate_exact_str(
            self.title,
            min_len=MIN_TITLE_LEN,
            max_len=MAX_TITLE_LEN,
            strip=True,
        )

        norm_desc: str | None = None
        if self.description is not None:
            norm_desc = _validate_exact_str(
                self.description,
                min_len=0,
                max_len=MAX_DESCRIPTION_LEN,
                strip=False,
            )

        norm_params = _validate_scene_parameters(
            norm_scene, self.scene_parameters
        )

        if not isinstance(self.resource_limits, ManimResourceLimits):
            if isinstance(self.resource_limits, (dict, Mapping)):
                norm_limits = ManimResourceLimits.from_dict(
                    self.resource_limits
                )
            else:
                raise ManimRenderValidationError()
        else:
            norm_limits = self.resource_limits

        norm_prov = _validate_provenance(self.provenance)
        norm_concept = _validate_optional_uuid(self.concept_id)
        norm_session = _validate_optional_uuid(self.session_id)
        norm_plan = _validate_optional_uuid(self.lesson_plan_id)

        object.__setattr__(self, "job_id", norm_job)
        object.__setattr__(self, "owner_id", norm_owner)
        object.__setattr__(self, "artifact_id", norm_artifact)
        object.__setattr__(self, "scene_kind", norm_scene)
        object.__setattr__(self, "title", norm_title)
        object.__setattr__(self, "description", norm_desc)
        object.__setattr__(self, "scene_parameters", norm_params)
        object.__setattr__(self, "resource_limits", norm_limits)
        object.__setattr__(self, "provenance", norm_prov)
        object.__setattr__(self, "concept_id", norm_concept)
        object.__setattr__(self, "session_id", norm_session)
        object.__setattr__(self, "lesson_plan_id", norm_plan)

    def __repr__(self) -> str:
        return (
            f"ManimRenderRequest(job_id={self.job_id!s}, "
            f"owner_id={self.owner_id!s}, artifact_id={self.artifact_id!s}, "
            f"scene_kind={self.scene_kind.value!r})"
        )

    def __str__(self) -> str:
        return (
            f"ManimRenderRequest(job_id={self.job_id!s}, "
            f"scene_kind={self.scene_kind.value!r})"
        )

    def to_dict(self) -> dict[str, Any]:
        """Convert request to deterministic JSON-serializable dictionary."""
        def _to_json_compatible(val: Any) -> Any:
            if isinstance(val, (Mapping, MappingProxyType)):
                return {k: _to_json_compatible(v) for k, v in val.items()}
            if isinstance(val, (tuple, list)):
                return [_to_json_compatible(v) for v in val]
            return val

        return {
            "artifact_id": str(self.artifact_id),
            "concept_id": str(self.concept_id) if self.concept_id else None,
            "description": self.description,
            "job_id": str(self.job_id),
            "lesson_plan_id": (
                str(self.lesson_plan_id) if self.lesson_plan_id else None
            ),
            "owner_id": str(self.owner_id),
            "provenance": list(self.provenance),
            "resource_limits": self.resource_limits.to_dict(),
            "scene_kind": self.scene_kind.value,
            "scene_parameters": _to_json_compatible(self.scene_parameters),
            "session_id": str(self.session_id) if self.session_id else None,
            "title": self.title,
        }

    def to_json(self) -> str:
        """Serialize request to canonical, deterministic JSON string."""
        return json.dumps(self.to_dict(), sort_keys=True, separators=(",", ":"))

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> ManimRenderRequest:
        """Construct request from dictionary, strictly rejecting unknown fields."""
        if not isinstance(data, (dict, Mapping)):
            raise ManimRenderValidationError()
        unknown = set(data.keys()) - _ALLOWED_REQUEST_FIELDS
        if unknown:
            raise ManimRenderValidationError()

        data_copy = dict(data)
        if "resource_limits" in data_copy and isinstance(
            data_copy["resource_limits"], (dict, Mapping)
        ):
            data_copy["resource_limits"] = ManimResourceLimits.from_dict(
                data_copy["resource_limits"]
            )

        return cls(**data_copy)

    @classmethod
    def from_json(cls, json_str: str) -> ManimRenderRequest:
        """Deserialize request from canonical JSON string."""
        if type(json_str) is not str or isinstance(json_str, bool):
            raise ManimRenderValidationError()
        try:
            parsed = json.loads(json_str)
        except Exception:
            raise ManimRenderValidationError() from None
        return cls.from_dict(parsed)


@dataclass(frozen=True, slots=True, repr=False)
class ManimRenderOutcome:
    """Immutable, validated outcome of an animation render job."""

    status: ManimRenderStatus
    job_id: UUID
    owner_id: UUID
    artifact_id: UUID
    media: SafeMediaMetadata | None = None
    error_code: ManimRenderErrorCode | None = None
    error_message: str | None = None
    duration_seconds: float | None = None
    started_at: datetime | None = None
    completed_at: datetime | None = None
    provenance: tuple[str, ...] = ()

    def __post_init__(self) -> None:
        norm_status = _validate_render_status(self.status)
        norm_job = _validate_exact_uuid(self.job_id)
        norm_owner = _validate_exact_uuid(self.owner_id)
        norm_artifact = _validate_exact_uuid(self.artifact_id)

        norm_started = _validate_timestamp(self.started_at)
        norm_completed = _validate_timestamp(self.completed_at)
        if (
            norm_started is not None
            and norm_completed is not None
            and norm_completed < norm_started
        ):
            raise ManimRenderValidationError()

        norm_duration: float | None = None
        if self.duration_seconds is not None:
            norm_duration = _validate_exact_float(
                self.duration_seconds, min_val=0.0, max_val=MAX_TIMEOUT_SECONDS
            )

        norm_prov = _validate_provenance(self.provenance)

        norm_media: SafeMediaMetadata | None = None
        norm_code: ManimRenderErrorCode | None = None
        norm_msg: str | None = None

        if norm_status == ManimRenderStatus.COMPLETED:
            if self.media is None:
                raise ManimRenderValidationError()
            if isinstance(self.media, SafeMediaMetadata):
                norm_media = self.media
            elif isinstance(self.media, (dict, Mapping)):
                norm_media = SafeMediaMetadata.from_dict(self.media)
            else:
                raise ManimRenderValidationError()

            if self.error_code is not None or self.error_message is not None:
                raise ManimRenderValidationError()

        else:
            if self.media is not None:
                raise ManimRenderValidationError()

            norm_code = _validate_error_code(self.error_code)
            if norm_code is None:
                raise ManimRenderValidationError()

            if (
                self.error_message is None
                or type(self.error_message) is not str
                or isinstance(self.error_message, bool)
            ):
                raise ManimRenderValidationError()

            if self.error_message not in ALLOWED_ERROR_MESSAGES:
                raise ManimRenderValidationError()
            norm_msg = self.error_message

            # Status-specific code consistency
            if norm_status == ManimRenderStatus.TIMED_OUT:
                if norm_code != ManimRenderErrorCode.TIMED_OUT:
                    raise ManimRenderValidationError()
                if norm_msg != ERROR_RENDER_TIMED_OUT:
                    raise ManimRenderValidationError()
            elif norm_status == ManimRenderStatus.CANCELLED:
                if norm_code != ManimRenderErrorCode.CANCELLED:
                    raise ManimRenderValidationError()
                if norm_msg != ERROR_RENDER_CANCELLED:
                    raise ManimRenderValidationError()

        object.__setattr__(self, "status", norm_status)
        object.__setattr__(self, "job_id", norm_job)
        object.__setattr__(self, "owner_id", norm_owner)
        object.__setattr__(self, "artifact_id", norm_artifact)
        object.__setattr__(self, "media", norm_media)
        object.__setattr__(self, "error_code", norm_code)
        object.__setattr__(self, "error_message", norm_msg)
        object.__setattr__(self, "duration_seconds", norm_duration)
        object.__setattr__(self, "started_at", norm_started)
        object.__setattr__(self, "completed_at", norm_completed)
        object.__setattr__(self, "provenance", norm_prov)

    def __repr__(self) -> str:
        return (
            f"ManimRenderOutcome(job_id={self.job_id!s}, "
            f"status={self.status.value!r})"
        )

    def __str__(self) -> str:
        return (
            f"ManimRenderOutcome(job_id={self.job_id!s}, "
            f"status={self.status.value!r})"
        )

    def to_dict(self) -> dict[str, Any]:
        """Convert outcome to deterministic JSON-serializable dictionary."""
        return {
            "artifact_id": str(self.artifact_id),
            "completed_at": (
                self.completed_at.isoformat() if self.completed_at else None
            ),
            "duration_seconds": self.duration_seconds,
            "error_code": self.error_code.value if self.error_code else None,
            "error_message": self.error_message,
            "job_id": str(self.job_id),
            "media": self.media.to_dict() if self.media else None,
            "owner_id": str(self.owner_id),
            "provenance": list(self.provenance),
            "started_at": (
                self.started_at.isoformat() if self.started_at else None
            ),
            "status": self.status.value,
        }

    def to_json(self) -> str:
        """Serialize outcome to canonical, deterministic JSON string."""
        return json.dumps(self.to_dict(), sort_keys=True, separators=(",", ":"))

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> ManimRenderOutcome:
        """Construct outcome from dictionary, strictly rejecting unknown fields."""
        if not isinstance(data, (dict, Mapping)):
            raise ManimRenderValidationError()
        unknown = set(data.keys()) - _ALLOWED_OUTCOME_FIELDS
        if unknown:
            raise ManimRenderValidationError()

        data_copy = dict(data)
        if "media" in data_copy and isinstance(
            data_copy["media"], (dict, Mapping)
        ):
            data_copy["media"] = SafeMediaMetadata.from_dict(
                data_copy["media"]
            )
        if "started_at" in data_copy and isinstance(
            data_copy["started_at"], str
        ):
            data_copy["started_at"] = datetime.fromisoformat(
                data_copy["started_at"]
            )
        if "completed_at" in data_copy and isinstance(
            data_copy["completed_at"], str
        ):
            data_copy["completed_at"] = datetime.fromisoformat(
                data_copy["completed_at"]
            )

        return cls(**data_copy)

    @classmethod
    def from_json(cls, json_str: str) -> ManimRenderOutcome:
        """Deserialize outcome from canonical JSON string."""
        if type(json_str) is not str or isinstance(json_str, bool):
            raise ManimRenderValidationError()
        try:
            parsed = json.loads(json_str)
        except Exception:
            raise ManimRenderValidationError() from None
        return cls.from_dict(parsed)


# =============================================================================
# Factory and Helper Functions
# =============================================================================


def create_manim_render_request(
    *,
    job_id: UUID | str,
    owner_id: UUID | str,
    artifact_id: UUID | str,
    scene_kind: ManimSceneKind | str,
    title: str,
    description: str | None = None,
    scene_parameters: Mapping[str, Any] | None = None,
    resource_limits: ManimResourceLimits | Mapping[str, Any] | None = None,
    provenance: Sequence[str] = (),
    concept_id: UUID | str | None = None,
    session_id: UUID | str | None = None,
    lesson_plan_id: UUID | str | None = None,
    **extra_kwargs: Any,
) -> ManimRenderRequest:
    """Create a validated ManimRenderRequest, strictly rejecting unknown fields."""
    if extra_kwargs:
        raise ManimRenderValidationError()

    limits = (
        ManimResourceLimits()
        if resource_limits is None
        else (
            resource_limits
            if isinstance(resource_limits, ManimResourceLimits)
            else ManimResourceLimits.from_dict(resource_limits)
        )
    )

    return ManimRenderRequest(
        job_id=_validate_exact_uuid(job_id),
        owner_id=_validate_exact_uuid(owner_id),
        artifact_id=_validate_exact_uuid(artifact_id),
        scene_kind=_validate_scene_kind(scene_kind),
        title=title,
        description=description,
        scene_parameters=scene_parameters or {},
        resource_limits=limits,
        provenance=tuple(provenance),
        concept_id=_validate_optional_uuid(concept_id),
        session_id=_validate_optional_uuid(session_id),
        lesson_plan_id=_validate_optional_uuid(lesson_plan_id),
    )


def create_completed_outcome(
    *,
    job_id: UUID | str,
    owner_id: UUID | str,
    artifact_id: UUID | str,
    media: SafeMediaMetadata | Mapping[str, Any],
    duration_seconds: float | None = None,
    started_at: datetime | None = None,
    completed_at: datetime | None = None,
    provenance: Sequence[str] = (),
    **extra_kwargs: Any,
) -> ManimRenderOutcome:
    """Create a completed ManimRenderOutcome with validated safe media metadata."""
    if extra_kwargs:
        raise ManimRenderValidationError()

    media_dto = (
        media
        if isinstance(media, SafeMediaMetadata)
        else SafeMediaMetadata.from_dict(media)
    )

    return ManimRenderOutcome(
        status=ManimRenderStatus.COMPLETED,
        job_id=_validate_exact_uuid(job_id),
        owner_id=_validate_exact_uuid(owner_id),
        artifact_id=_validate_exact_uuid(artifact_id),
        media=media_dto,
        duration_seconds=duration_seconds,
        started_at=started_at,
        completed_at=completed_at,
        provenance=tuple(provenance),
    )


def create_failed_outcome(
    *,
    job_id: UUID | str,
    owner_id: UUID | str,
    artifact_id: UUID | str,
    error_code: ManimRenderErrorCode | str = ManimRenderErrorCode.EXECUTION_FAILED,
    error_message: str = ERROR_RENDER_EXECUTION_FAILED,
    duration_seconds: float | None = None,
    started_at: datetime | None = None,
    completed_at: datetime | None = None,
    provenance: Sequence[str] = (),
    **extra_kwargs: Any,
) -> ManimRenderOutcome:
    """Create a failed ManimRenderOutcome with fixed, sanitized error code and message."""
    if extra_kwargs:
        raise ManimRenderValidationError()

    code = _validate_error_code(error_code) or ManimRenderErrorCode.EXECUTION_FAILED
    msg = (
        error_message
        if error_message in ALLOWED_ERROR_MESSAGES
        else ERROR_RENDER_EXECUTION_FAILED
    )

    return ManimRenderOutcome(
        status=ManimRenderStatus.FAILED,
        job_id=_validate_exact_uuid(job_id),
        owner_id=_validate_exact_uuid(owner_id),
        artifact_id=_validate_exact_uuid(artifact_id),
        error_code=code,
        error_message=msg,
        duration_seconds=duration_seconds,
        started_at=started_at,
        completed_at=completed_at,
        provenance=tuple(provenance),
    )


def create_timed_out_outcome(
    *,
    job_id: UUID | str,
    owner_id: UUID | str,
    artifact_id: UUID | str,
    duration_seconds: float | None = None,
    started_at: datetime | None = None,
    completed_at: datetime | None = None,
    provenance: Sequence[str] = (),
    **extra_kwargs: Any,
) -> ManimRenderOutcome:
    """Create a timed_out ManimRenderOutcome with fixed timeout code and message."""
    if extra_kwargs:
        raise ManimRenderValidationError()

    return ManimRenderOutcome(
        status=ManimRenderStatus.TIMED_OUT,
        job_id=_validate_exact_uuid(job_id),
        owner_id=_validate_exact_uuid(owner_id),
        artifact_id=_validate_exact_uuid(artifact_id),
        error_code=ManimRenderErrorCode.TIMED_OUT,
        error_message=ERROR_RENDER_TIMED_OUT,
        duration_seconds=duration_seconds,
        started_at=started_at,
        completed_at=completed_at,
        provenance=tuple(provenance),
    )


def create_cancelled_outcome(
    *,
    job_id: UUID | str,
    owner_id: UUID | str,
    artifact_id: UUID | str,
    duration_seconds: float | None = None,
    started_at: datetime | None = None,
    completed_at: datetime | None = None,
    provenance: Sequence[str] = (),
    **extra_kwargs: Any,
) -> ManimRenderOutcome:
    """Create a cancelled ManimRenderOutcome with fixed cancellation code and message."""
    if extra_kwargs:
        raise ManimRenderValidationError()

    return ManimRenderOutcome(
        status=ManimRenderStatus.CANCELLED,
        job_id=_validate_exact_uuid(job_id),
        owner_id=_validate_exact_uuid(owner_id),
        artifact_id=_validate_exact_uuid(artifact_id),
        error_code=ManimRenderErrorCode.CANCELLED,
        error_message=ERROR_RENDER_CANCELLED,
        duration_seconds=duration_seconds,
        started_at=started_at,
        completed_at=completed_at,
        provenance=tuple(provenance),
    )


def serialize_render_request(req: ManimRenderRequest) -> str:
    """Serialize request to canonical deterministic JSON string."""
    if not isinstance(req, ManimRenderRequest):
        raise ManimRenderValidationError()
    return req.to_json()


def deserialize_render_request(
    data: Mapping[str, Any] | str,
) -> ManimRenderRequest:
    """Deserialize request from JSON string or dictionary, rejecting unknown fields."""
    if isinstance(data, str):
        return ManimRenderRequest.from_json(data)
    if isinstance(data, (dict, Mapping)):
        return ManimRenderRequest.from_dict(data)
    raise ManimRenderValidationError()


def serialize_render_outcome(outcome: ManimRenderOutcome) -> str:
    """Serialize outcome to canonical deterministic JSON string."""
    if not isinstance(outcome, ManimRenderOutcome):
        raise ManimRenderValidationError()
    return outcome.to_json()


def deserialize_render_outcome(
    data: Mapping[str, Any] | str,
) -> ManimRenderOutcome:
    """Deserialize outcome from JSON string or dictionary, rejecting unknown fields."""
    if isinstance(data, str):
        return ManimRenderOutcome.from_json(data)
    if isinstance(data, (dict, Mapping)):
        return ManimRenderOutcome.from_dict(data)
    raise ManimRenderValidationError()
