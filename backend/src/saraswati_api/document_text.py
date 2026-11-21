"""Pure bounded UTF-8 decoding primitive for document extraction."""

from __future__ import annotations

from dataclasses import dataclass

__all__ = [
    "DocumentTextChunk",
    "DocumentTextError",
    "MAX_DOCUMENT_TEXT_BYTES",
    "MAX_DOCUMENT_TEXT_CHUNK_CHARS",
    "decode_document_text",
    "extract_document_text",
]

MAX_DOCUMENT_TEXT_BYTES: int = 1_048_576
MAX_DOCUMENT_TEXT_CHUNK_CHARS: int = 4_096

_FORBIDDEN_CONTROL_CHARS: frozenset[str] = frozenset(
    chr(cp) for cp in (*range(0x00, 0x09), 0x0B, 0x0C, *range(0x0E, 0x20), 0x7F)
)


class DocumentTextError(ValueError):
    """Raised when document text decoding or validation fails."""

    def __init__(self) -> None:
        super().__init__("Invalid document text")


@dataclass(frozen=True, slots=True)
class DocumentTextChunk:
    """Half-open Unicode code-point span in decoded, BOM-stripped text."""

    start_char: int
    end_char: int
    text: str


def decode_document_text(data: bytes) -> str:
    """Decode and validate bounded UTF-8 document text.

    Args:
        data: Raw document bytes to decode. Must be exact builtin bytes.

    Returns:
        Decoded text with exact code points and line endings preserved.

    Raises:
        DocumentTextError: If data is not exact bytes, exceeds byte limit,
            contains invalid UTF-8, decodes to empty or whitespace-only text,
            or contains forbidden ASCII control characters.
    """
    if type(data) is not bytes:
        raise DocumentTextError()

    if len(data) > MAX_DOCUMENT_TEXT_BYTES:
        raise DocumentTextError()

    try:
        text = data.decode("utf-8-sig")
    except UnicodeDecodeError:
        # Raise after leaving the handler so the codec error isn't attached.
        text = None

    if not text or text.isspace():
        raise DocumentTextError()

    if any(ch in _FORBIDDEN_CONTROL_CHARS for ch in text):
        raise DocumentTextError()

    return text


def extract_document_text(data: bytes) -> tuple[DocumentTextChunk, ...]:
    """Decode and partition validated text without changing its contents.

    Windows can split CRLF or grapheme clusters, not code points. They are
    local spans, not persistent citation IDs. Invalid bytes raise
    DocumentTextError as in decode_document_text.
    """
    text = decode_document_text(data)
    step = MAX_DOCUMENT_TEXT_CHUNK_CHARS
    length = len(text)
    return tuple(
        DocumentTextChunk(
            start_char=start,
            end_char=min(start + step, length),
            text=text[start : start + step],
        )
        for start in range(0, length, step)
    )
