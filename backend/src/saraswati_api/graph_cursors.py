"""Opaque, reversible keyset cursor codec for graph collection pagination.

Callers must treat cursors as opaque strings. These tokens are reversible keyset
positions, not secrets, authorization tokens, or digital signatures. Decoding
a cursor verifies only format and byte-level validity; it says nothing about
user ownership, cursor existence, validity for a route/filter/snapshot, or
caller permissions. Application queries must always stay owner-scoped.
"""

from __future__ import annotations

import base64
import re
from typing import Final
from uuid import UUID

GRAPH_CURSOR_ERROR_MESSAGE: Final[str] = "Invalid graph page cursor"

_PREFIX: Final[str] = "v1."
_PREFIX_LEN: Final[int] = 3
_SUFFIX_LEN: Final[int] = 22
_TOTAL_LEN: Final[int] = _PREFIX_LEN + _SUFFIX_LEN
_SUFFIX_RE: Final[re.Pattern[str]] = re.compile(r"[A-Za-z0-9_-]{22}")

__all__ = [
    "GraphCursorError",
    "decode_graph_cursor",
    "encode_graph_cursor",
]


class GraphCursorError(ValueError):
    """Raised when a graph page cursor cannot be encoded or decoded.

    Accepts arbitrary positional arguments but ignores them, preserving the
    constant sanitized error message 'Invalid graph page cursor' without
    interpolating input or foreign diagnostics.
    """

    def __init__(self, *args: object, **kwargs: object) -> None:
        super().__init__(GRAPH_CURSOR_ERROR_MESSAGE)

    def __str__(self) -> str:
        return GRAPH_CURSOR_ERROR_MESSAGE

    def __repr__(self) -> str:
        return f"GraphCursorError({GRAPH_CURSOR_ERROR_MESSAGE!r})"


def encode_graph_cursor(after_id: UUID) -> str:
    """Encode an ascending UUID keyset boundary into an opaque v1 graph cursor.

    Accepts only exact uuid.UUID instances (not subclasses). Rejects invalid or
    corrupted internal object state with GraphCursorError.
    """
    try:
        if type(after_id) is not UUID:
            raise ValueError
        value = after_id.int
        if type(value) is not int or not 0 <= value < 1 << 128:
            raise ValueError
        raw_bytes = after_id.bytes
        if type(raw_bytes) is not bytes or len(raw_bytes) != 16:
            raise ValueError
        encoded_bytes = base64.b64encode(raw_bytes, altchars=b"-_")
        if len(encoded_bytes) != 24 or not encoded_bytes.endswith(b"=="):
            raise ValueError
        payload = encoded_bytes[:_SUFFIX_LEN].decode("ascii")
        return f"{_PREFIX}{payload}"
    except Exception:
        raise GraphCursorError() from None


def decode_graph_cursor(cursor: str) -> UUID:
    """Decode an opaque v1 graph cursor into an ascending UUID keyset boundary.

    Accepts only exact builtin str instances with exact length 25 before any
    scanning or parsing. Requires literal ASCII 'v1.' prefix, exact 22-char
    base64url suffix, standard library strict decode with added b'==', and
    re-encoding verification to reject noncanonical trailing pad bits.
    """
    try:
        if type(cursor) is not str or len(cursor) != _TOTAL_LEN or not cursor.startswith(_PREFIX):
            raise ValueError
        suffix = cursor[_PREFIX_LEN:]
        if not _SUFFIX_RE.fullmatch(suffix):
            raise ValueError
        suffix_bytes = suffix.encode("ascii") + b"=="
        raw_bytes = base64.b64decode(suffix_bytes, altchars=b"-_", validate=True)
        if type(raw_bytes) is not bytes or len(raw_bytes) != 16:
            raise ValueError
        canonical_bytes = base64.b64encode(raw_bytes, altchars=b"-_")
        if canonical_bytes != suffix_bytes:
            raise ValueError
        return UUID(bytes=raw_bytes)
    except Exception:
        raise GraphCursorError() from None
