"""Pure bounded extraction boundary for initial PDF documents.

Composes accepted document primitives into a synchronous, pure extraction boundary.
Validates canonical application/pdf declarations, enforces strict byte, page, and chunk limits,
partitions text into deterministic chunks with exact 1-based page numbers and character offsets,
derives stable citation identifiers, and treats document text strictly as untrusted data
without executing JavaScript, actions, launch commands, or following external references.
"""

from __future__ import annotations

from dataclasses import dataclass
import hashlib
import io
from typing import Final, Literal
from uuid import UUID

from pypdf import PdfReader

from saraswati_api.document_media_type import (
    DocumentMediaTypeError,
    normalize_document_media_type,
)
from saraswati_api.document_text import DocumentTextChunk
from saraswati_api.document_upload_admission import DocumentUploadDeclaration
from saraswati_api.document_upload_stage import StagedDocumentUpload
from saraswati_api.document_upload_stream import UploadStreamReceipt

__all__ = [
    "DOCUMENT_EXTRACTION_ERROR_MESSAGE",
    "DOCUMENT_PDF_EXTRACTION_ERROR_MESSAGE",
    "MAX_DOCUMENT_PDF_BYTES",
    "MAX_DOCUMENT_PDF_CHUNK_CHARS",
    "MAX_DOCUMENT_PDF_PAGES",
    "MAX_DOCUMENT_PDF_TOTAL_CHARS",
    "MAX_DOCUMENT_TEXT_BYTES",
    "MAX_DOCUMENT_TEXT_CHUNK_CHARS",
    "SUPPORTED_DOCUMENT_MEDIA_TYPES",
    "DocumentChunk",
    "DocumentExtractionConfig",
    "DocumentExtractionError",
    "DocumentExtractionResult",
    "DocumentPdfChunk",
    "DocumentPdfExtractionConfig",
    "DocumentPdfExtractionError",
    "DocumentPdfExtractionResult",
    "DocumentPdfPage",
    "ExtractedDocumentChunk",
    "ExtractedDocumentPdfChunk",
    "derive_document_citation_id",
    "derive_document_pdf_citation_id",
    "extract_document",
    "extract_pdf",
    "extract_pdf_document",
    "extract_staged_document",
    "extract_staged_pdf_document",
]

DOCUMENT_PDF_EXTRACTION_ERROR_MESSAGE: Final[str] = "Invalid document extraction"
DOCUMENT_EXTRACTION_ERROR_MESSAGE: Final[str] = DOCUMENT_PDF_EXTRACTION_ERROR_MESSAGE

SUPPORTED_DOCUMENT_MEDIA_TYPES: Final[frozenset[str]] = frozenset({"application/pdf"})

MAX_DOCUMENT_PDF_BYTES: Final[int] = 1_048_576
MAX_DOCUMENT_TEXT_BYTES: Final[int] = MAX_DOCUMENT_PDF_BYTES
MAX_DOCUMENT_PDF_CHUNK_CHARS: Final[int] = 4_096
MAX_DOCUMENT_TEXT_CHUNK_CHARS: Final[int] = MAX_DOCUMENT_PDF_CHUNK_CHARS
MAX_DOCUMENT_PDF_PAGES: Final[int] = 1_000
MAX_DOCUMENT_PDF_TOTAL_CHARS: Final[int] = 1_048_576

_MAX_DOCUMENT_ID_CHARS: Final[int] = 256
_MAX_MEDIA_TYPE_CHARS: Final[int] = 128

_FORBIDDEN_CONTROL_CHARS: Final[frozenset[str]] = frozenset(
    chr(cp) for cp in (*range(0x00, 0x09), 0x0B, 0x0C, *range(0x0E, 0x20), 0x7F)
)


class DocumentPdfExtractionError(ValueError):
    """Raised when PDF document extraction validation or parsing fails.

    Enforces a constant, sanitized error message to prevent leaking untrusted
    document contents, prompt instructions, filenames, or internal exception context.
    """

    def __init__(self, *args: object, **kwargs: object) -> None:
        super().__init__(DOCUMENT_PDF_EXTRACTION_ERROR_MESSAGE)
        self.__cause__ = None
        self.__context__ = None

    def __str__(self) -> str:
        return DOCUMENT_PDF_EXTRACTION_ERROR_MESSAGE

    def __repr__(self) -> str:
        return f"{self.__class__.__name__}({DOCUMENT_PDF_EXTRACTION_ERROR_MESSAGE!r})"


DocumentExtractionError = DocumentPdfExtractionError


@dataclass(frozen=True, slots=True)
class DocumentPdfExtractionConfig:
    """Bounded configuration for PDF extraction and chunking.

    Attributes:
        max_chunk_chars: Maximum code points per chunk (1 to 4,096).
        max_document_bytes: Maximum allowed document size in bytes (1 to 1,048,576).
        max_pages: Maximum allowed page count (1 to 1,000).
        max_total_text_chars: Maximum allowed total text code points (1 to 1,048,576).
    """

    max_chunk_chars: int = MAX_DOCUMENT_PDF_CHUNK_CHARS
    max_document_bytes: int = MAX_DOCUMENT_PDF_BYTES
    max_pages: int = MAX_DOCUMENT_PDF_PAGES
    max_total_text_chars: int = MAX_DOCUMENT_PDF_TOTAL_CHARS

    def __post_init__(self) -> None:
        if (
            type(self.max_chunk_chars) is not int
            or not (1 <= self.max_chunk_chars <= MAX_DOCUMENT_PDF_CHUNK_CHARS)
        ):
            raise DocumentPdfExtractionError()
        if (
            type(self.max_document_bytes) is not int
            or not (1 <= self.max_document_bytes <= MAX_DOCUMENT_PDF_BYTES)
        ):
            raise DocumentPdfExtractionError()
        if (
            type(self.max_pages) is not int
            or not (1 <= self.max_pages <= MAX_DOCUMENT_PDF_PAGES)
        ):
            raise DocumentPdfExtractionError()
        if (
            type(self.max_total_text_chars) is not int
            or not (1 <= self.max_total_text_chars <= MAX_DOCUMENT_PDF_TOTAL_CHARS)
        ):
            raise DocumentPdfExtractionError()


DocumentExtractionConfig = DocumentPdfExtractionConfig


@dataclass(frozen=True, slots=True)
class DocumentPdfChunk:
    """Immutable deterministic PDF document text chunk with exact page locator.

    Attributes:
        page_number: 1-based exact page number.
        chunk_index: 0-based sequence index within the page.
        start_char: Half-open Unicode code-point start offset within the page text.
        end_char: Half-open Unicode code-point end offset within the page text.
        text: Non-empty chunk text content.
        citation_id: Stable citation identifier derived from document identity and page locator.
    """

    page_number: int
    chunk_index: int
    start_char: int
    end_char: int
    text: str
    citation_id: str

    def __post_init__(self) -> None:
        if type(self.page_number) is not int or self.page_number < 1:
            raise DocumentPdfExtractionError()
        if type(self.chunk_index) is not int or self.chunk_index < 0:
            raise DocumentPdfExtractionError()
        if type(self.start_char) is not int or self.start_char < 0:
            raise DocumentPdfExtractionError()
        if type(self.end_char) is not int or self.end_char <= self.start_char:
            raise DocumentPdfExtractionError()
        if type(self.text) is not str or len(self.text) != (self.end_char - self.start_char):
            raise DocumentPdfExtractionError()
        if type(self.citation_id) is not str or not self.citation_id:
            raise DocumentPdfExtractionError()

    def to_text_chunk(self) -> DocumentTextChunk:
        """Convert to primitive DocumentTextChunk for exact quote verification within the page."""
        return DocumentTextChunk(
            start_char=self.start_char,
            end_char=self.end_char,
            text=self.text,
        )


DocumentChunk = DocumentPdfChunk
ExtractedDocumentPdfChunk = DocumentPdfChunk
ExtractedDocumentChunk = DocumentPdfChunk


@dataclass(frozen=True, slots=True)
class DocumentPdfPage:
    """Immutable extracted page from a PDF document.

    Attributes:
        page_number: 1-based exact page number.
        text: Decoded text content of the page.
        chunks: Deterministic partitioned chunks for this page.
        char_count: Exact code point count of this page's text.
    """

    page_number: int
    text: str
    chunks: tuple[DocumentPdfChunk, ...]
    char_count: int

    def __post_init__(self) -> None:
        if type(self.page_number) is not int or self.page_number < 1:
            raise DocumentPdfExtractionError()
        if type(self.text) is not str:
            raise DocumentPdfExtractionError()
        if type(self.chunks) is not tuple:
            raise DocumentPdfExtractionError()
        if type(self.char_count) is not int or self.char_count != len(self.text):
            raise DocumentPdfExtractionError()


@dataclass(frozen=True, slots=True)
class DocumentPdfExtractionResult:
    """Immutable extraction result for a validated PDF document.

    Attributes:
        document_id: Supplied document identifier.
        media_type: Canonical media type ('application/pdf').
        text: Complete combined text of all pages.
        chunks: All deterministic partitioned chunks across all pages.
        pages: Sequence of individual extracted pages.
        byte_count: Exact total byte count of admitted input.
        char_count: Exact total code point count of combined text.
        page_count: Exact total page count of the document.
    """

    document_id: str
    media_type: Literal["application/pdf"]
    text: str
    chunks: tuple[DocumentPdfChunk, ...]
    pages: tuple[DocumentPdfPage, ...]
    byte_count: int
    char_count: int
    page_count: int

    def __post_init__(self) -> None:
        if type(self.document_id) is not str or not self.document_id:
            raise DocumentPdfExtractionError()
        if self.media_type != "application/pdf":
            raise DocumentPdfExtractionError()
        if type(self.text) is not str:
            raise DocumentPdfExtractionError()
        if type(self.chunks) is not tuple:
            raise DocumentPdfExtractionError()
        if type(self.pages) is not tuple:
            raise DocumentPdfExtractionError()
        if type(self.byte_count) is not int or self.byte_count < 1:
            raise DocumentPdfExtractionError()
        if type(self.char_count) is not int or self.char_count != len(self.text):
            raise DocumentPdfExtractionError()
        if type(self.page_count) is not int or self.page_count != len(self.pages):
            raise DocumentPdfExtractionError()


DocumentExtractionResult = DocumentPdfExtractionResult


def _validate_document_id(val: object) -> str:
    if isinstance(val, UUID):
        return str(val)
    if type(val) is not str:
        raise DocumentPdfExtractionError()
    if not val or len(val) > _MAX_DOCUMENT_ID_CHARS or val.isspace():
        raise DocumentPdfExtractionError()
    if val[0].isspace() or val[-1].isspace():
        raise DocumentPdfExtractionError()
    if not val.isascii():
        raise DocumentPdfExtractionError()
    if any(ord(ch) < 0x20 or ord(ch) == 0x7F for ch in val):
        raise DocumentPdfExtractionError()
    return val


def derive_document_pdf_citation_id(
    document_id: str | UUID,
    page_number: int,
    chunk_index: int,
) -> str:
    """Derive a stable citation identifier from supplied identity, page number, and chunk index.

    Format: doc:<document-id>:page:<page>:<chunk-index>

    Guarantees:
    - Purely derived from supplied document_id, 1-based page_number, and 0-based chunk_index.
    - Does not hash or leak raw content secrets.
    - Does not invent citations or claim external provenance (uses 'doc:' scheme).
    """
    valid_id = _validate_document_id(document_id)
    if type(page_number) is not int or page_number < 1:
        raise DocumentPdfExtractionError()
    if type(chunk_index) is not int or chunk_index < 0:
        raise DocumentPdfExtractionError()
    clean_id = valid_id.removeprefix("doc:")
    return f"doc:{clean_id}:page:{page_number}:{chunk_index}"


def derive_document_citation_id(
    document_id: str | UUID,
    arg2: int,
    arg3: int | None = None,
    *,
    page_number: int | None = None,
    page: int | None = None,
    chunk_index: int | None = None,
) -> str:
    """Derive citation ID supporting multiple calling conventions."""
    if arg3 is not None:
        p = arg2
        c = arg3
    elif page_number is not None:
        p = page_number
        c = arg2
    elif page is not None:
        p = page
        c = arg2
    elif chunk_index is not None:
        p = arg2
        c = chunk_index
    else:
        p = 1
        c = arg2
    return derive_document_pdf_citation_id(document_id, p, c)


def _resolve_and_reconcile_media_type(
    data: bytes,
    *,
    media_type: str | bytes | DocumentUploadDeclaration | None,
    staged: StagedDocumentUpload | None,
    max_bytes: int,
) -> Literal["application/pdf"]:
    if type(data) is not bytes:
        raise DocumentPdfExtractionError()
    if len(data) > max_bytes:
        raise DocumentPdfExtractionError()

    resolved_media_type: str | None = None

    if staged is not None:
        if type(staged) is not StagedDocumentUpload:
            raise DocumentPdfExtractionError()
        if type(staged.declaration) is not DocumentUploadDeclaration:
            raise DocumentPdfExtractionError()
        if type(staged.receipt) is not UploadStreamReceipt:
            raise DocumentPdfExtractionError()
        if type(staged.receipt.byte_count) is not int or staged.receipt.byte_count != len(data):
            raise DocumentPdfExtractionError()
        if (
            type(staged.receipt.sha256_hex) is not str
            or staged.receipt.sha256_hex != hashlib.sha256(data).hexdigest()
        ):
            raise DocumentPdfExtractionError()
        if (
            staged.declaration.content_length is not None
            and (
                type(staged.declaration.content_length) is not int
                or staged.declaration.content_length != len(data)
            )
        ):
            raise DocumentPdfExtractionError()
        staged_type = staged.declaration.media_type
        if staged_type != "application/pdf":
            raise DocumentPdfExtractionError()
        resolved_media_type = staged_type

    if media_type is not None:
        if isinstance(media_type, DocumentUploadDeclaration):
            if type(media_type) is not DocumentUploadDeclaration:
                raise DocumentPdfExtractionError()
            if (
                media_type.content_length is not None
                and media_type.content_length != len(data)
            ):
                raise DocumentPdfExtractionError()
            decl_type = media_type.media_type
            if decl_type != "application/pdf":
                raise DocumentPdfExtractionError()
            declared_norm = decl_type
        elif type(media_type) is bytes:
            if len(media_type) > _MAX_MEDIA_TYPE_CHARS or not media_type.isascii():
                raise DocumentPdfExtractionError()
            norm_b: str | None = None
            try:
                norm_b = normalize_document_media_type(media_type.decode("ascii"))
            except Exception:
                pass
            if norm_b != "application/pdf":
                raise DocumentPdfExtractionError()
            declared_norm = norm_b
        elif type(media_type) is str:
            if len(media_type) > _MAX_MEDIA_TYPE_CHARS:
                raise DocumentPdfExtractionError()
            norm_s: str | None = None
            try:
                norm_s = normalize_document_media_type(media_type)
            except Exception:
                pass
            if norm_s != "application/pdf":
                raise DocumentPdfExtractionError()
            declared_norm = norm_s
        else:
            raise DocumentPdfExtractionError()

        if resolved_media_type is not None and resolved_media_type != declared_norm:
            raise DocumentPdfExtractionError()
        resolved_media_type = declared_norm

    if resolved_media_type is None:
        raise DocumentPdfExtractionError()

    if resolved_media_type == "application/pdf":
        return "application/pdf"
    raise DocumentPdfExtractionError()


def extract_pdf_document(
    data: bytes | StagedDocumentUpload,
    *,
    document_id: str | UUID | None = None,
    media_type: str | bytes | DocumentUploadDeclaration | None = None,
    staged: StagedDocumentUpload | None = None,
    raw_bytes: bytes | None = None,
    identity: str | UUID | None = None,
    config: DocumentPdfExtractionConfig | None = None,
) -> DocumentPdfExtractionResult:
    """Extract and chunk bounded PDF documents.

    Args:
        data: Bounded raw PDF bytes, or an accepted StagedDocumentUpload.
        document_id: Required document identity (string or UUID).
        media_type: Declared media type ('application/pdf', raw or declaration).
        staged: Optional StagedDocumentUpload representation to reconcile against data.
        raw_bytes: Optional raw bytes when data is passed as a StagedDocumentUpload.
        identity: Alias for document_id.
        config: Bounded chunk configuration. Defaults to DocumentPdfExtractionConfig().

    Returns:
        Immutable DocumentPdfExtractionResult with exact pages and deterministic chunks.

    Raises:
        DocumentPdfExtractionError: On malformed bytes, unsupported media, invalid bounds,
            oversized input, inconsistent declarations, encrypted PDFs, empty/no-text PDFs,
            or invalid identity.
    """
    if type(data) is StagedDocumentUpload:
        if staged is not None and staged is not data:
            raise DocumentPdfExtractionError()
        active_staged: StagedDocumentUpload | None = data
        if raw_bytes is None or type(raw_bytes) is not bytes:
            raise DocumentPdfExtractionError()
        payload_bytes: bytes = raw_bytes
    elif type(data) is bytes:
        if raw_bytes is not None and raw_bytes != data:
            raise DocumentPdfExtractionError()
        active_staged = staged
        payload_bytes = data
    else:
        raise DocumentPdfExtractionError()

    if document_id is not None and identity is not None and document_id != identity:
        raise DocumentPdfExtractionError()
    supplied_id = document_id if document_id is not None else identity
    if supplied_id is None:
        raise DocumentPdfExtractionError()
    valid_doc_id = _validate_document_id(supplied_id)

    if config is None:
        cfg = DocumentPdfExtractionConfig()
    elif type(config) is DocumentPdfExtractionConfig:
        cfg = config
    else:
        raise DocumentPdfExtractionError()

    _resolve_and_reconcile_media_type(
        payload_bytes,
        media_type=media_type,
        staged=active_staged,
        max_bytes=cfg.max_document_bytes,
    )

    if len(payload_bytes) == 0 or len(payload_bytes) > cfg.max_document_bytes:
        raise DocumentPdfExtractionError()

    if not payload_bytes.startswith(b"%PDF-"):
        raise DocumentPdfExtractionError()

    if b"%%EOF" not in payload_bytes:
        raise DocumentPdfExtractionError()

    try:
        stream = io.BytesIO(payload_bytes)
        reader = PdfReader(stream)
        if reader.is_encrypted:
            raise DocumentPdfExtractionError()
        num_pages = len(reader.pages)
    except DocumentPdfExtractionError:
        raise
    except Exception:
        raise DocumentPdfExtractionError() from None

    if num_pages == 0 or num_pages > cfg.max_pages:
        raise DocumentPdfExtractionError()

    extracted_pages: list[DocumentPdfPage] = []
    all_chunks: list[DocumentPdfChunk] = []
    total_chars = 0
    has_any_text = False

    for page_idx in range(num_pages):
        page_num = page_idx + 1
        try:
            page = reader.pages[page_idx]
            page_text = page.extract_text()
        except Exception:
            raise DocumentPdfExtractionError() from None

        if page_text is None:
            page_text = ""

        if any(ch in _FORBIDDEN_CONTROL_CHARS for ch in page_text) or any(
            0xD800 <= ord(ch) <= 0xDFFF for ch in page_text
        ):
            raise DocumentPdfExtractionError()

        total_chars += len(page_text)
        if total_chars > cfg.max_total_text_chars:
            raise DocumentPdfExtractionError()

        if page_text and not page_text.isspace():
            has_any_text = True

        page_chunks: list[DocumentPdfChunk] = []
        if page_text:
            step = cfg.max_chunk_chars
            page_len = len(page_text)
            for chunk_idx, start in enumerate(range(0, page_len, step)):
                end = min(start + step, page_len)
                chunk_text = page_text[start:end]
                cid = derive_document_pdf_citation_id(valid_doc_id, page_num, chunk_idx)
                pchunk = DocumentPdfChunk(
                    page_number=page_num,
                    chunk_index=chunk_idx,
                    start_char=start,
                    end_char=end,
                    text=chunk_text,
                    citation_id=cid,
                )
                page_chunks.append(pchunk)
                all_chunks.append(pchunk)

        extracted_pages.append(
            DocumentPdfPage(
                page_number=page_num,
                text=page_text,
                chunks=tuple(page_chunks),
                char_count=len(page_text),
            )
        )

    if not has_any_text:
        raise DocumentPdfExtractionError()

    if len(extracted_pages) == 1:
        full_text = extracted_pages[0].text
    else:
        full_text = "\n\n".join(p.text for p in extracted_pages)

    return DocumentPdfExtractionResult(
        document_id=valid_doc_id,
        media_type="application/pdf",
        text=full_text,
        chunks=tuple(all_chunks),
        pages=tuple(extracted_pages),
        byte_count=len(payload_bytes),
        char_count=len(full_text),
        page_count=len(extracted_pages),
    )


def extract_staged_pdf_document(
    staged: StagedDocumentUpload,
    data: bytes,
    *,
    document_id: str | UUID | None = None,
    identity: str | UUID | None = None,
    config: DocumentPdfExtractionConfig | None = None,
) -> DocumentPdfExtractionResult:
    """Extract from an already-admitted staged PDF upload and raw bytes."""
    return extract_pdf_document(
        data,
        document_id=document_id,
        identity=identity,
        staged=staged,
        config=config,
    )


extract_pdf = extract_pdf_document
extract_document = extract_pdf_document
extract_staged_document = extract_staged_pdf_document
