"""Bounded literal lookup within decoded UTF-8 document chunks."""

from __future__ import annotations

from dataclasses import dataclass

from saraswati_api.document_text import extract_document_text


@dataclass(frozen=True, slots=True)
class DocumentQuoteSpan:
    """Half-open Unicode code-point span of a literal match within a chunk."""

    chunk_start_char: int
    start_char: int
    end_char: int


@dataclass(frozen=True, slots=True)
class DocumentLiteralMatches:
    """Bounded collection of non-overlapping literal document quote spans."""

    spans: tuple[DocumentQuoteSpan, ...]
    truncated: bool


def _invalid_character(ch: str) -> bool:
    return (ch < "\x20" and ch not in "\t\n\r") or ch == "\x7f" or "\ud800" <= ch <= "\udfff"


def find_document_literal_matches(
    data: bytes,
    literal: str,
    *,
    max_matches: int = 20,
) -> DocumentLiteralMatches:
    """Find case-sensitive, non-overlapping matches without normalizing text.

    Offsets are half-open Unicode code-point positions after BOM removal. Ignore
    matches across chunk boundaries so each span can be checked against its own
    chunk. Spans contain no text and do not establish provenance or claim support.
    """
    if (
        type(literal) is not str
        or type(max_matches) is not int
        or not 1 <= max_matches <= 100
        or not 1 <= len(literal) <= 256
        or literal.isspace()
        or any(_invalid_character(ch) for ch in literal)
    ):
        raise ValueError("Invalid document lookup") from None

    spans: list[DocumentQuoteSpan] = []
    width = len(literal)
    for chunk in extract_document_text(data):
        pos = 0
        while (index := chunk.text.find(literal, pos)) != -1:
            if len(spans) == max_matches:
                return DocumentLiteralMatches(tuple(spans), truncated=True)
            start = chunk.start_char + index
            spans.append(DocumentQuoteSpan(chunk.start_char, start, start + width))
            pos = index + width
    return DocumentLiteralMatches(tuple(spans), truncated=False)
