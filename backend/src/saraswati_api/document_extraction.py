"""Pure bounded extraction boundary for initial UTF-8 text and Markdown documents.

Composes existing accepted document primitives into a synchronous, pure extraction
boundary. Validates declarations, enforces strict byte and chunk limits, strips BOM,
partitions text into deterministic chunks with stable citation identifiers, and
treats document text (including Markdown) strictly as untrusted data without
executing instructions or claiming external provenance.
"""

from __future__ import annotations

from dataclasses import dataclass
import hashlib
from typing import Final, Literal
from uuid import UUID

from saraswati_api.document_media_type import (
    DocumentMediaTypeError,
    normalize_document_media_type,
)
from saraswati_api.document_text import (
    MAX_DOCUMENT_TEXT_BYTES,
    MAX_DOCUMENT_TEXT_CHUNK_CHARS,
    DocumentTextChunk,
    DocumentTextError,
    decode_document_text,
)
from saraswati_api.document_upload_admission import DocumentUploadDeclaration
from saraswati_api.document_upload_stage import StagedDocumentUpload

__all__ = [
    "DOCUMENT_EXTRACTION_ERROR_MESSAGE",
    "MAX_DOCUMENT_TEXT_BYTES",
    "MAX_DOCUMENT_TEXT_CHUNK_CHARS",
    "SUPPORTED_DOCUMENT_MEDIA_TYPES",
    "DocumentChunk",
    "DocumentExtractionConfig",
    "DocumentExtractionError",
    "DocumentExtractionResult",
    "ExtractedDocumentChunk",
    "derive_document_citation_id",
    "extract_document",
    "extract_staged_document",
]

DOCUMENT_EXTRACTION_ERROR_MESSAGE: Final[str] = "Invalid document extraction"

SUPPORTED_DOCUMENT_MEDIA_TYPES: Final[frozenset[str]] = frozenset(
    {"text/plain", "text/markdown"}
)

_MAX_DOCUMENT_ID_CHARS: Final[int] = 256
_MAX_MEDIA_TYPE_CHARS: Final[int] = 128


class DocumentExtractionError(ValueError):
    """Raised when document extraction validation or decoding fails.

    Enforces a constant, sanitized error message to prevent leaking untrusted
    document contents, prompt instructions, filenames, or internal exception context.
    """

    def __init__(self, *args: object, **kwargs: object) -> None:
        super().__init__(DOCUMENT_EXTRACTION_ERROR_MESSAGE)
        self.__cause__ = None
        self.__context__ = None

    def __str__(self) -> str:
        return DOCUMENT_EXTRACTION_ERROR_MESSAGE

    def __repr__(self) -> str:
        return f"{self.__class__.__name__}({DOCUMENT_EXTRACTION_ERROR_MESSAGE!r})"


@dataclass(frozen=True, slots=True)
class DocumentExtractionConfig:
    """Bounded configuration for document extraction and chunking.

    Attributes:
        max_chunk_chars: Maximum code points per chunk (1 to 4,096).
        max_document_bytes: Maximum allowed document size in bytes (1 to 1,048,576).
    """

    max_chunk_chars: int = MAX_DOCUMENT_TEXT_CHUNK_CHARS
    max_document_bytes: int = MAX_DOCUMENT_TEXT_BYTES

    def __post_init__(self) -> None:
        if (
            type(self.max_chunk_chars) is not int
            or not (1 <= self.max_chunk_chars <= MAX_DOCUMENT_TEXT_CHUNK_CHARS)
        ):
            raise DocumentExtractionError()
        if (
            type(self.max_document_bytes) is not int
            or not (1 <= self.max_document_bytes <= MAX_DOCUMENT_TEXT_BYTES)
        ):
            raise DocumentExtractionError()


@dataclass(frozen=True, slots=True)
class DocumentChunk:
    """Immutable deterministic document text chunk with source locator and citation ID.

    Attributes:
        chunk_index: 0-based sequence index of the chunk.
        start_char: Half-open Unicode code-point start offset in decoded text.
        end_char: Half-open Unicode code-point end offset in decoded text.
        text: Non-empty chunk text content.
        citation_id: Stable citation identifier derived from document identity and index.
    """

    chunk_index: int
    start_char: int
    end_char: int
    text: str
    citation_id: str

    def to_text_chunk(self) -> DocumentTextChunk:
        """Convert to primitive DocumentTextChunk for exact quote verification."""
        return DocumentTextChunk(
            start_char=self.start_char,
            end_char=self.end_char,
            text=self.text,
        )


ExtractedDocumentChunk = DocumentChunk


@dataclass(frozen=True, slots=True)
class DocumentExtractionResult:
    """Immutable extraction result for a validated text or Markdown document.

    Attributes:
        document_id: Supplied document identifier.
        media_type: Normalized canonical media type ('text/plain' or 'text/markdown').
        text: Complete decoded, BOM-stripped text.
        chunks: Deterministic partitioned chunks.
        byte_count: Exact total byte count of admitted input.
        char_count: Exact total code point count of decoded text.
    """

    document_id: str
    media_type: Literal["text/plain", "text/markdown"]
    text: str
    chunks: tuple[DocumentChunk, ...]
    byte_count: int
    char_count: int


def _validate_document_id(val: object) -> str:
    if isinstance(val, UUID):
        return str(val)
    if type(val) is not str:
        raise DocumentExtractionError()
    if not val or len(val) > _MAX_DOCUMENT_ID_CHARS or val.isspace():
        raise DocumentExtractionError()
    if val[0].isspace() or val[-1].isspace():
        raise DocumentExtractionError()
    if any(ord(ch) < 0x20 or ord(ch) == 0x7F for ch in val):
        raise DocumentExtractionError()
    return val


def derive_document_citation_id(document_id: str | UUID, chunk_index: int) -> str:
    """Derive a stable citation identifier from supplied identity and chunk index.

    Guarantees:
    - Purely derived from supplied document_id and non-negative chunk_index.
    - Does not hash or leak raw content secrets.
    - Does not invent citations or claim external provenance (uses 'doc:' scheme).
    """
    valid_id = _validate_document_id(document_id)
    if type(chunk_index) is not int or chunk_index < 0:
        raise DocumentExtractionError()
    clean_id = valid_id.removeprefix("doc:")
    return f"doc:{clean_id}:{chunk_index}"


def _resolve_and_reconcile_media_type(
    data: bytes,
    *,
    media_type: str | bytes | DocumentUploadDeclaration | None,
    staged: StagedDocumentUpload | None,
    max_bytes: int,
) -> Literal["text/plain", "text/markdown"]:
    if type(data) is not bytes:
        raise DocumentExtractionError()
    if len(data) > max_bytes:
        raise DocumentExtractionError()

    resolved_media_type: str | None = None

    if staged is not None:
        if type(staged) is not StagedDocumentUpload:
            raise DocumentExtractionError()
        if staged.receipt.byte_count != len(data):
            raise DocumentExtractionError()
        if staged.receipt.sha256_hex != hashlib.sha256(data).hexdigest():
            raise DocumentExtractionError()
        if (
            staged.declaration.content_length is not None
            and staged.declaration.content_length != len(data)
        ):
            raise DocumentExtractionError()
        staged_type = staged.declaration.media_type
        if staged_type not in SUPPORTED_DOCUMENT_MEDIA_TYPES:
            raise DocumentExtractionError()
        resolved_media_type = staged_type

    if media_type is not None:
        if isinstance(media_type, DocumentUploadDeclaration):
            if type(media_type) is not DocumentUploadDeclaration:
                raise DocumentExtractionError()
            if (
                media_type.content_length is not None
                and media_type.content_length != len(data)
            ):
                raise DocumentExtractionError()
            decl_type = media_type.media_type
            if decl_type not in SUPPORTED_DOCUMENT_MEDIA_TYPES:
                raise DocumentExtractionError()
            declared_norm = decl_type
        elif type(media_type) is bytes:
            if len(media_type) > _MAX_MEDIA_TYPE_CHARS or not media_type.isascii():
                raise DocumentExtractionError()
            norm_b: str | None = None
            try:
                norm_b = normalize_document_media_type(media_type.decode("ascii"))
            except Exception:
                pass
            if norm_b is None or norm_b not in SUPPORTED_DOCUMENT_MEDIA_TYPES:
                raise DocumentExtractionError()
            declared_norm = norm_b
        elif type(media_type) is str:
            if len(media_type) > _MAX_MEDIA_TYPE_CHARS:
                raise DocumentExtractionError()
            norm_s: str | None = None
            try:
                norm_s = normalize_document_media_type(media_type)
            except Exception:
                pass
            if norm_s is None or norm_s not in SUPPORTED_DOCUMENT_MEDIA_TYPES:
                raise DocumentExtractionError()
            declared_norm = norm_s
        else:
            raise DocumentExtractionError()

        if resolved_media_type is not None and resolved_media_type != declared_norm:
            raise DocumentExtractionError()
        resolved_media_type = declared_norm

    if resolved_media_type is None:
        raise DocumentExtractionError()

    if resolved_media_type == "text/plain":
        return "text/plain"
    if resolved_media_type == "text/markdown":
        return "text/markdown"
    raise DocumentExtractionError()


def extract_document(
    data: bytes | StagedDocumentUpload,
    *,
    document_id: str | UUID | None = None,
    media_type: str | bytes | DocumentUploadDeclaration | None = None,
    staged: StagedDocumentUpload | None = None,
    raw_bytes: bytes | None = None,
    identity: str | UUID | None = None,
    config: DocumentExtractionConfig | None = None,
) -> DocumentExtractionResult:
    """Extract and chunk bounded UTF-8 text or Markdown documents.

    Args:
        data: Bounded raw document bytes, or an accepted StagedDocumentUpload.
        document_id: Required document identity (string or UUID).
        media_type: Declared media type ('text/plain' or 'text/markdown', raw or declaration).
        staged: Optional StagedDocumentUpload representation to reconcile against data.
        raw_bytes: Optional raw bytes when data is passed as a StagedDocumentUpload.
        identity: Alias for document_id.
        config: Bounded chunk configuration. Defaults to DocumentExtractionConfig().

    Returns:
        Immutable DocumentExtractionResult with deterministic chunks.

    Raises:
        DocumentExtractionError: On malformed bytes, unsupported media, invalid bounds,
            oversized input, inconsistent declarations, or invalid identity.
    """
    if type(data) is StagedDocumentUpload:
        if staged is not None and staged is not data:
            raise DocumentExtractionError()
        active_staged: StagedDocumentUpload | None = data
        if raw_bytes is None or type(raw_bytes) is not bytes:
            raise DocumentExtractionError()
        payload_bytes: bytes = raw_bytes
    elif type(data) is bytes:
        if raw_bytes is not None and raw_bytes != data:
            raise DocumentExtractionError()
        active_staged = staged
        payload_bytes = data
    else:
        raise DocumentExtractionError()

    if document_id is not None and identity is not None and document_id != identity:
        raise DocumentExtractionError()
    supplied_id = document_id if document_id is not None else identity
    if supplied_id is None:
        raise DocumentExtractionError()
    valid_doc_id = _validate_document_id(supplied_id)

    if config is None:
        cfg = DocumentExtractionConfig()
    elif type(config) is DocumentExtractionConfig:
        cfg = config
    else:
        raise DocumentExtractionError()

    canonical_media_type = _resolve_and_reconcile_media_type(
        payload_bytes,
        media_type=media_type,
        staged=active_staged,
        max_bytes=cfg.max_document_bytes,
    )

    text: str | None = None
    try:
        text = decode_document_text(payload_bytes)
    except Exception:
        pass

    if text is None:
        raise DocumentExtractionError()

    step = cfg.max_chunk_chars
    text_len = len(text)
    chunks = tuple(
        DocumentChunk(
            chunk_index=idx,
            start_char=start,
            end_char=min(start + step, text_len),
            text=text[start : start + step],
            citation_id=derive_document_citation_id(valid_doc_id, idx),
        )
        for idx, start in enumerate(range(0, text_len, step))
    )

    return DocumentExtractionResult(
        document_id=valid_doc_id,
        media_type=canonical_media_type,
        text=text,
        chunks=chunks,
        byte_count=len(payload_bytes),
        char_count=text_len,
    )


def extract_staged_document(
    staged: StagedDocumentUpload,
    data: bytes,
    *,
    document_id: str | UUID | None = None,
    identity: str | UUID | None = None,
    config: DocumentExtractionConfig | None = None,
) -> DocumentExtractionResult:
    """Extract from an already-admitted staged document upload and raw bytes."""
    return extract_document(
        data,
        document_id=document_id,
        identity=identity,
        staged=staged,
        config=config,
    )
