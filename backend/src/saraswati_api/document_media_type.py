"""Validate declared document media types, not file contents or safety.

The HTTP layer must reject multiple Content-Type fields before calling this helper.
"""

import re
from typing import Literal

__all__ = ["DocumentMediaTypeError", "normalize_document_media_type"]

_MEDIA_TYPE = re.compile(
    r'[ \t]*(?:(application/pdf)|(text/plain|text/markdown)'
    r'(?:[ \t]*;[ \t]*charset[ \t]*=[ \t]*(?:utf-8|"utf-8"))?)[ \t]*',
    re.ASCII | re.IGNORECASE,
)


class DocumentMediaTypeError(ValueError):
    """The declared media type is unsupported or malformed."""


def normalize_document_media_type(value: str) -> Literal["application/pdf", "text/plain", "text/markdown"]:
    """Return the canonical media type without optional UTF-8 metadata."""
    if type(value) is str and len(value) <= 128:
        match = _MEDIA_TYPE.fullmatch(value)
        if match is not None:
            if match[1] is not None:
                return "application/pdf"
            return "text/plain" if match[2].lower() == "text/plain" else "text/markdown"
    raise DocumentMediaTypeError("Unsupported document media type")
