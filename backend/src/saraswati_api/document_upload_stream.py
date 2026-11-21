"""Size-bounded async document upload streaming primitive.

This module provides a pure async streaming helper for consuming untrusted
document upload bodies under a caller-supplied size cap and forwarding accepted
nonempty chunks into a private caller-provided staging sink.

IMPORTANT ARCHITECTURAL AND SECURITY BOUNDARIES:
- This is NOT a router, file writer, MIME/content validator, sandbox,
  quota implementation, or persistence layer.
- The caller is responsible for supplying a trusted cancellation-cooperative source
  and a private staging sink. Never write into a public or live destination.
- The caller owns stream closure, partial writes in staging, atomic publish,
  cleanup after any failure/cancellation, and timeout deadlines.
- The helper itself never handles filesystem paths, files, or content types.
- Chunks are not accumulated, and no background tasks are created. The byte
  cap does not bound individual input buffers, time, or empty chunk count.
"""

from __future__ import annotations

import hashlib
from collections.abc import AsyncIterable, Awaitable, Callable
from dataclasses import dataclass
from inspect import getattr_static

__all__ = [
    "UPLOAD_STREAM_FAILURE_MESSAGE",
    "UPLOAD_STREAM_TOO_LARGE_ERROR_MESSAGE",
    "UPLOAD_STREAM_VALIDATION_ERROR_MESSAGE",
    "UploadStreamFailure",
    "UploadStreamReceipt",
    "UploadStreamTooLargeError",
    "UploadStreamValidationError",
    "copy_document_upload",
]

UPLOAD_STREAM_VALIDATION_ERROR_MESSAGE = "Invalid document upload stream"
UPLOAD_STREAM_TOO_LARGE_ERROR_MESSAGE = "Document upload is too large"
UPLOAD_STREAM_FAILURE_MESSAGE = "Document upload unavailable"


class UploadStreamValidationError(ValueError):
    """Raised for bad parameter validation, empty stream, or foreign/invalid chunks.

    The constructor accepts and ignores arbitrary positional and keyword arguments
    so that str, repr, and args contain only the constant message.
    """

    def __init__(self, *args: object, **kwargs: object) -> None:
        super().__init__(UPLOAD_STREAM_VALIDATION_ERROR_MESSAGE)


class UploadStreamTooLargeError(ValueError):
    """Raised when an incoming chunk would exceed the caller-supplied max_bytes cap.

    The constructor accepts and ignores arbitrary positional and keyword arguments
    so that str, repr, and args contain only the constant message.
    """

    def __init__(self, *args: object, **kwargs: object) -> None:
        super().__init__(UPLOAD_STREAM_TOO_LARGE_ERROR_MESSAGE)


class UploadStreamFailure(RuntimeError):
    """Raised when ordinary foreign source iteration or sink operations fail.

    The constructor accepts and ignores arbitrary positional and keyword arguments
    so that str, repr, and args contain only the constant message.
    """

    def __init__(self, *args: object, **kwargs: object) -> None:
        super().__init__(UPLOAD_STREAM_FAILURE_MESSAGE)


@dataclass(frozen=True, slots=True)
class UploadStreamReceipt:
    """Immutable receipt returned upon successful stream copying.

    Attributes:
        byte_count: Exact total number of bytes successfully written to the sink.
        sha256_hex: Lowercase hexadecimal SHA-256 digest of the copied stream.
    """

    byte_count: int
    sha256_hex: str


async def copy_document_upload(
    chunks: AsyncIterable[bytes],
    *,
    write_chunk: Callable[[bytes], Awaitable[None]],
    max_bytes: int,
) -> UploadStreamReceipt:
    """Copy an async stream of bytes into a private staging sink up to max_bytes.

    Args:
        chunks: An async iterable yielding bytes chunks.
        write_chunk: An async callable taking a bytes chunk and awaiting its write.
        max_bytes: Exact positive integer specifying the maximum allowed bytes.

    Returns:
        UploadStreamReceipt containing the exact byte count and lower-hex SHA-256 digest.

    Raises:
        UploadStreamValidationError: If arguments are invalid, any chunk is not exact bytes,
            or the stream finishes with an empty body.
        UploadStreamTooLargeError: If an accepted nonempty chunk would exceed max_bytes.
        UploadStreamFailure: If the foreign iterator or sink raises an ordinary exception.
    """
    if type(max_bytes) is not int or max_bytes <= 0:
        raise UploadStreamValidationError()

    if not callable(write_chunk):
        raise UploadStreamValidationError()

    # Async iteration resolves __aiter__ on the type, not via instance hooks.
    if getattr_static(type(chunks), "__aiter__", None) is None:
        raise UploadStreamValidationError()
    try:
        iterator = aiter(chunks)
    except Exception:
        raise UploadStreamFailure() from None

    byte_count = 0
    hasher = hashlib.sha256()

    while True:
        try:
            chunk = await anext(iterator)
        except StopAsyncIteration:
            break
        except Exception:
            raise UploadStreamFailure() from None

        if type(chunk) is not bytes:
            raise UploadStreamValidationError()

        chunk_len = len(chunk)
        if chunk_len == 0:
            continue

        if byte_count + chunk_len > max_bytes:
            raise UploadStreamTooLargeError()

        try:
            await write_chunk(chunk)
        except Exception:
            raise UploadStreamFailure() from None

        byte_count += chunk_len
        hasher.update(chunk)

    if byte_count == 0:
        raise UploadStreamValidationError()

    return UploadStreamReceipt(
        byte_count=byte_count,
        sha256_hex=hasher.hexdigest(),
    )
