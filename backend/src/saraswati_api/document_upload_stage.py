"""Compose upload header admission, bounded copying, and length reconciliation."""

from collections.abc import AsyncIterable, Awaitable, Callable
from dataclasses import dataclass

from saraswati_api.document_upload_admission import (
    DocumentUploadDeclaration,
    admit_document_upload,
)
from saraswati_api.document_upload_stream import UploadStreamReceipt, copy_document_upload

__all__ = ["StagedDocumentUpload", "UploadLengthMismatchError", "stage_document_upload"]


class UploadLengthMismatchError(ValueError):
    """The copied byte count differs from the declared length."""


@dataclass(frozen=True, slots=True)
class StagedDocumentUpload:
    declaration: DocumentUploadDeclaration
    receipt: UploadStreamReceipt


async def stage_document_upload(
    chunks: AsyncIterable[bytes],
    *,
    write_chunk: Callable[[bytes], Awaitable[None]],
    content_types: tuple[bytes, ...],
    content_lengths: tuple[bytes, ...],
    max_bytes: int,
) -> StagedDocumentUpload:
    """Validate headers before copying into the caller's private staging sink.

    The actual byte limit is independent of the declared length. A mismatch is
    detected after copying, so partial or complete staged data can remain after
    failure. The caller owns framing, deadlines, cleanup, and publication, and
    must not publish data on error or cancellation. This does not verify content.
    """
    declaration = admit_document_upload(
        content_types=content_types, content_lengths=content_lengths, max_bytes=max_bytes,
    )
    receipt = await copy_document_upload(chunks, write_chunk=write_chunk, max_bytes=max_bytes)
    if declaration.content_length is not None and declaration.content_length != receipt.byte_count:
        raise UploadLengthMismatchError("Document upload length does not match declaration")
    return StagedDocumentUpload(declaration, receipt)
