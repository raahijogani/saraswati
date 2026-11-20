"""Pure validation helper for untrusted uploaded document display metadata.

IMPORTANT SECURITY NOTICE:
This validator validates untrusted **display metadata only**:
- It is NOT a filesystem path or storage identifier.
- It is NOT verified file type or file content.
- It is NOT safe to interpolate into an HTTP header (such as Content-Disposition)
  or HTML/DOM templates without context-appropriate escaping.
- Future storage uses independent server-generated IDs.
- Rendering must use context-appropriate escaping.
"""

from __future__ import annotations

import unicodedata

__all__ = [
    "DEFAULT_ERROR_MESSAGE",
    "DocumentDisplayNameError",
    "validate_document_display_name",
]

DEFAULT_ERROR_MESSAGE = "Invalid document display name"

FORBIDDEN_ASCII_CHARS = frozenset('/\\:*?"<>|')
_ASCII_UPPER = str.maketrans("abcdefghijklmnopqrstuvwxyz", "ABCDEFGHIJKLMNOPQRSTUVWXYZ")

RESERVED_DEVICE_STEMS = frozenset({
    "CON",
    "PRN",
    "AUX",
    "NUL",
    *(f"COM{i}" for i in range(1, 10)),
    *(f"LPT{i}" for i in range(1, 10)),
    "COM¹",
    "COM²",
    "COM³",
    "LPT¹",
    "LPT²",
    "LPT³",
})


class DocumentDisplayNameError(ValueError):
    """Raised when an untrusted document display name is invalid.

    The constructor accepts and ignores arbitrary positional arguments so
    that str, repr, and args contain only the constant
    'Invalid document display name'.
    """

    def __init__(self, *args: object, **kwargs: object) -> None:
        super().__init__(DEFAULT_ERROR_MESSAGE)


def validate_document_display_name(value: str) -> str:
    """Validate untrusted document display metadata.

    Security constraints and design guarantees:
    - This is untrusted **display metadata only**, not a path or storage identifier,
      not verified type/content, not safe to interpolate into a header or HTML.
    - Future storage uses independent server-generated IDs and rendering must use
      context-appropriate escaping.
    - Input must be an exact builtin str (subclasses and non-strings are rejected
      without calling arbitrary methods or generating untrusted representations).
    - Preserves accepted values unchanged (no trimming, percent decoding, Unicode
      normalization, path joining, or fallbacks).

    Validation rules:
    - Rejects non-str types and str subclasses.
    - Rejects empty strings and strings exceeding 255 Unicode code points before scanning/encoding.
    - Rejects values whose strict UTF-8 encoded length exceeds 255 bytes.
    - Rejects leading or trailing whitespace (`str.isspace`).
    - Rejects leading or trailing ASCII periods (`.`).
    - Rejects ASCII characters: / \\ : * ? " < > |
    - Rejects Unicode categories starting with C (Cc, Cf, Cs, Co, Cn) or Zl/Zp.
    - Rejects portable reserved device stems (CON, PRN, AUX, NUL, COM1..COM9, LPT1..LPT9,
      and COM/LPT with superscripts ¹²³) before the first ASCII period (case-insensitively,
      ignoring trailing ASCII spaces in the stem).

    Args:
        value: Untrusted document display name string.

    Returns:
        The exact input string if valid.

    Raises:
        DocumentDisplayNameError: If the input fails any validation check.
    """
    if type(value) is not str:
        raise DocumentDisplayNameError()

    if not value or len(value) > 255:
        raise DocumentDisplayNameError()

    try:
        encoded = value.encode("utf-8")
    except UnicodeEncodeError:
        raise DocumentDisplayNameError() from None

    if len(encoded) > 255:
        raise DocumentDisplayNameError()

    if value[0].isspace() or value[-1].isspace():
        raise DocumentDisplayNameError()

    if value[0] == "." or value[-1] == ".":
        raise DocumentDisplayNameError()

    for ch in value:
        if ch in FORBIDDEN_ASCII_CHARS:
            raise DocumentDisplayNameError()
        cat = unicodedata.category(ch)
        if cat.startswith("C") or cat in ("Zl", "Zp"):
            raise DocumentDisplayNameError()

    stem = value.split(".", 1)[0].rstrip(" ")
    if stem.translate(_ASCII_UPPER) in RESERVED_DEVICE_STEMS:
        raise DocumentDisplayNameError()

    return value
