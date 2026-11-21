"""Locate and verify an exact document quote within a single text chunk.

Checks whether candidate half-open offsets locate an exact, non-whitespace
quote slice wholly inside the supplied chunk. This verification does not echo
text, nor does it prove document ownership, persistent citation identity,
extraction integrity, or whether evidence supports any claim.
"""

from __future__ import annotations

from saraswati_api.document_text import (
    MAX_DOCUMENT_TEXT_BYTES,
    MAX_DOCUMENT_TEXT_CHUNK_CHARS,
    DocumentTextChunk,
)

__all__ = ["verify_document_quote"]


def verify_document_quote(
    chunk: DocumentTextChunk,
    *,
    start_char: int,
    end_char: int,
    quote: str,
) -> bool:
    """Verify that a candidate quote matches the exact slice within the chunk.

    Fails closed with False on wrong types, invalid or uninitialized fields,
    out-of-bounds or non-positive spans, whitespace-only quotes, or any
    literal mismatch.
    """
    if type(chunk) is not DocumentTextChunk:
        return False
    if type(start_char) is not int or type(end_char) is not int:
        return False
    if type(quote) is not str:
        return False

    try:
        c_start = chunk.start_char
        c_end = chunk.end_char
        c_text = chunk.text
    except AttributeError:
        return False

    if type(c_start) is not int or type(c_end) is not int:
        return False
    if type(c_text) is not str:
        return False

    if not (0 <= c_start < c_end <= MAX_DOCUMENT_TEXT_BYTES):
        return False

    chunk_len = c_end - c_start
    if chunk_len > MAX_DOCUMENT_TEXT_CHUNK_CHARS or len(c_text) != chunk_len:
        return False

    if not (c_start <= start_char < end_char <= c_end):
        return False

    span_len = end_char - start_char
    if len(quote) != span_len:
        return False

    if quote.isspace():
        return False

    rel_start = start_char - c_start
    rel_end = end_char - c_start
    return c_text[rel_start:rel_end] == quote
