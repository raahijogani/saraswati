"""Validate raw upload declarations, not document contents or stream length."""

from __future__ import annotations

from dataclasses import dataclass
import re
from typing import Final, Literal

from saraswati_api.document_media_type import (
    DocumentMediaTypeError,
    normalize_document_media_type,
)
from saraswati_api.document_upload_stream import UploadStreamTooLargeError

__all__ = [
    "DocumentUploadDeclaration",
    "DocumentUploadDeclarationError",
    "admit_document_upload",
]

_MAX_CONFIG_BYTES: Final[int] = 9_223_372_036_854_775_807
_MAX_CONTENT_TYPE_BYTES: Final[int] = 128
_MAX_CONTENT_LENGTH_DIGITS: Final[int] = 19
_CONTENT_LENGTH_PATTERN: Final[re.Pattern[bytes]] = re.compile(rb"0|[1-9][0-9]{0,18}")


class DocumentUploadDeclarationError(ValueError):
    """An upload header container or declared length is malformed."""


@dataclass(frozen=True, slots=True)
class DocumentUploadDeclaration:
    """Canonical media type and declared length, if supplied."""

    media_type: Literal["application/pdf", "text/plain", "text/markdown"]
    content_length: int | None


def admit_document_upload(
    *,
    content_types: tuple[bytes, ...],
    content_lengths: tuple[bytes, ...],
    max_bytes: int,
) -> DocumentUploadDeclaration:
    """Validate all selected header occurrences before stream consumption.

    The caller still owns framing, deadlines, staging, cleanup, length mismatch
    policy, and the independent limit on bytes actually read.
    """
    if type(max_bytes) is not int or not (1 <= max_bytes <= _MAX_CONFIG_BYTES):
        raise ValueError("Invalid document upload limit")

    if type(content_types) is not tuple or type(content_lengths) is not tuple:
        raise DocumentUploadDeclarationError("Invalid document upload declaration")
    if len(content_types) != 1:
        raise DocumentMediaTypeError("Unsupported document media type")
    if len(content_lengths) > 1:
        raise DocumentUploadDeclarationError("Invalid document upload declaration")

    raw_type = content_types[0]
    if (type(raw_type) is not bytes or len(raw_type) > _MAX_CONTENT_TYPE_BYTES
            or not raw_type.isascii()):
        raise DocumentMediaTypeError("Unsupported document media type")
    media_type = normalize_document_media_type(raw_type.decode("ascii"))

    if not content_lengths:
        return DocumentUploadDeclaration(media_type, None)
    raw_length = content_lengths[0]
    if (type(raw_length) is not bytes or not 1 <= len(raw_length) <= _MAX_CONTENT_LENGTH_DIGITS
            or _CONTENT_LENGTH_PATTERN.fullmatch(raw_length) is None):
        raise DocumentUploadDeclarationError("Invalid document upload declaration")
    content_length = int(raw_length)
    if content_length > max_bytes:
        raise UploadStreamTooLargeError()
    return DocumentUploadDeclaration(media_type, content_length)
