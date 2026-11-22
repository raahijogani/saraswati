"""Private owner-scoped storage for staged uploaded document bytes.

This module provides a pure filesystem-backed document storage service for
storing, reading, and deleting uploaded document bytes in isolated owner namespaces.

IMPORTANT ARCHITECTURAL AND SECURITY GUARANTEES:
- This is NOT an HTTP router, database metadata layer, or MIME validator.
- Storage keys are server-generated opaque UUID-like strings; never derived
  from untrusted display names, URLs, or client-supplied paths.
- All operations are strictly owner-scoped. Every path is verified to remain
  within the owner's private directory and within the configured root directory.
- Symlinks escaping the owner namespace or root directory are rejected.
- Uploads are published atomically using same-filesystem temporary files with
  mode 0o600 (read/write only, non-executable).
- Partial files are cleaned up on failures and cancellation.
- Caller-owned handles remain unclosed and unmanaged by the service.
- Error messages are constant and redacted, never echoing hostile caller inputs,
  and foreign exception causes are suppressed.
"""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterable, Coroutine, Iterable
from dataclasses import dataclass
import hashlib
import inspect
import os
from pathlib import Path
import re
from typing import Any, BinaryIO, Final
from uuid import UUID, uuid4

from saraswati_api.document_upload_stream import UploadStreamTooLargeError

__all__ = [
    "DOCUMENT_STORAGE_FAILURE_MESSAGE",
    "DOCUMENT_STORAGE_NOT_FOUND_ERROR_MESSAGE",
    "DOCUMENT_STORAGE_TOO_LARGE_ERROR_MESSAGE",
    "DOCUMENT_STORAGE_VALIDATION_ERROR_MESSAGE",
    "DocumentStorageConfig",
    "DocumentStorageError",
    "DocumentStorageFailure",
    "DocumentStorageNotFoundError",
    "DocumentStorageReceipt",
    "DocumentStorageService",
    "DocumentStorageTooLargeError",
    "DocumentStorageValidationError",
    "MAX_DOCUMENT_UPLOAD_BYTES",
    "generate_storage_key",
]

MAX_DOCUMENT_UPLOAD_BYTES: Final[int] = 1_048_576

DOCUMENT_STORAGE_VALIDATION_ERROR_MESSAGE: Final[str] = "Invalid document storage request"
DOCUMENT_STORAGE_NOT_FOUND_ERROR_MESSAGE: Final[str] = "Document storage record not found"
DOCUMENT_STORAGE_TOO_LARGE_ERROR_MESSAGE: Final[str] = "Document upload is too large"
DOCUMENT_STORAGE_FAILURE_MESSAGE: Final[str] = "Document storage unavailable"

_UUID_PATTERN: Final[re.Pattern[str]] = re.compile(
    r"^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$",
    re.IGNORECASE,
)
_HEX_KEY_PATTERN: Final[re.Pattern[str]] = re.compile(
    r"^[0-9a-f]{32}$",
    re.IGNORECASE,
)
_FORBIDDEN_KEY_CHARS: Final[frozenset[str]] = frozenset(
    {"/", "\\", "\0", "\r", "\n", "\t", "\x00"}
)


class DocumentStorageError(Exception):
    """Base exception for all document storage operations.

    Constructor ignores arbitrary arguments and suppresses causes so that
    args, str, and repr contain only the constant redacted message.
    """

    DEFAULT_MESSAGE: str = DOCUMENT_STORAGE_FAILURE_MESSAGE

    def __init__(self, *args: object, **kwargs: object) -> None:
        self.__cause__ = None
        self.__suppress_context__ = True
        super().__init__(self.DEFAULT_MESSAGE)

    def __repr__(self) -> str:
        return f"{self.__class__.__name__}({self.DEFAULT_MESSAGE!r})"


class DocumentStorageValidationError(DocumentStorageError, ValueError):
    """Raised when parameters, keys, paths, or types are invalid or hostile."""

    DEFAULT_MESSAGE: str = DOCUMENT_STORAGE_VALIDATION_ERROR_MESSAGE


class DocumentStorageNotFoundError(DocumentStorageError, LookupError):
    """Raised when a storage key does not exist within the owner's namespace."""

    DEFAULT_MESSAGE: str = DOCUMENT_STORAGE_NOT_FOUND_ERROR_MESSAGE


class DocumentStorageTooLargeError(DocumentStorageError, UploadStreamTooLargeError):
    """Raised when document bytes exceed the configured maximum size limit."""

    DEFAULT_MESSAGE: str = DOCUMENT_STORAGE_TOO_LARGE_ERROR_MESSAGE


class DocumentStorageFailure(DocumentStorageError, RuntimeError):
    """Raised when an unexpected I/O or filesystem failure occurs."""

    DEFAULT_MESSAGE: str = DOCUMENT_STORAGE_FAILURE_MESSAGE


def generate_storage_key() -> str:
    """Generate a cryptographically secure, opaque UUID storage key."""
    return str(uuid4())


def _validate_owner_id(val: Any) -> UUID:
    """Validate and return canonical UUID for an owner, rejecting hostile inputs."""
    if isinstance(val, UUID):
        return val
    if type(val) is not str or isinstance(val, bool):
        raise DocumentStorageValidationError() from None
    if not val or len(val) > 36 or any(c in val for c in _FORBIDDEN_KEY_CHARS):
        raise DocumentStorageValidationError() from None
    if _UUID_PATTERN.fullmatch(val) is None and _HEX_KEY_PATTERN.fullmatch(val) is None:
        raise DocumentStorageValidationError() from None
    try:
        return UUID(val)
    except Exception:
        raise DocumentStorageValidationError() from None


def _validate_storage_key(val: Any) -> str:
    """Validate and return canonical storage key, rejecting traversal, escapes, and non-UUIDs."""
    if type(val) is not str or isinstance(val, bool):
        raise DocumentStorageValidationError() from None
    if not val or len(val) > 36:
        raise DocumentStorageValidationError() from None
    if any(c in val for c in _FORBIDDEN_KEY_CHARS):
        raise DocumentStorageValidationError() from None
    if ".." in val or val.startswith("."):
        raise DocumentStorageValidationError() from None
    if any(ord(c) < 32 or ord(c) == 127 for c in val):
        raise DocumentStorageValidationError() from None
    if _UUID_PATTERN.fullmatch(val) is None and _HEX_KEY_PATTERN.fullmatch(val) is None:
        raise DocumentStorageValidationError() from None
    return val.lower()


@dataclass(frozen=True, slots=True)
class DocumentStorageConfig:
    """Immutable typed configuration for document storage.

    Attributes:
        root_dir: Base directory for all owner storage namespaces.
        max_bytes: Maximum byte limit per document (1 to MAX_DOCUMENT_UPLOAD_BYTES).
    """

    root_dir: Path
    max_bytes: int = MAX_DOCUMENT_UPLOAD_BYTES

    def __post_init__(self) -> None:
        if type(self.root_dir) is str:
            object.__setattr__(self, "root_dir", Path(self.root_dir))
        elif not isinstance(self.root_dir, Path):
            raise DocumentStorageValidationError() from None

        try:
            resolved = self.root_dir.resolve()
            object.__setattr__(self, "root_dir", resolved)
        except Exception:
            raise DocumentStorageValidationError() from None

        if type(self.max_bytes) is not int or isinstance(self.max_bytes, bool):
            raise DocumentStorageValidationError() from None
        if not (1 <= self.max_bytes <= MAX_DOCUMENT_UPLOAD_BYTES):
            raise DocumentStorageValidationError() from None


@dataclass(frozen=True, slots=True)
class DocumentStorageReceipt:
    """Immutable receipt returned upon successful document publication.

    Attributes:
        storage_key: Server-generated opaque UUID storage key.
        owner_id: Canonical UUID of the owning user.
        byte_count: Exact number of bytes stored.
        sha256_hex: Lowercase hexadecimal SHA-256 digest of stored bytes.
    """

    storage_key: str
    owner_id: UUID
    byte_count: int
    sha256_hex: str

    def __await__(self):
        async def _identity():
            return self

        return _identity().__await__()


class DocumentStorageService:
    """Private owner-scoped document storage service."""

    def __init__(
        self,
        config: DocumentStorageConfig | Path | str,
        *,
        max_bytes: int = MAX_DOCUMENT_UPLOAD_BYTES,
    ) -> None:
        if isinstance(config, DocumentStorageConfig):
            self._config = config
        elif isinstance(config, (Path, str)):
            self._config = DocumentStorageConfig(root_dir=Path(config), max_bytes=max_bytes)
        else:
            raise DocumentStorageValidationError() from None
        self._ensure_root_dir()

    @property
    def config(self) -> DocumentStorageConfig:
        return self._config

    @property
    def root_dir(self) -> Path:
        return self._config.root_dir

    @property
    def max_bytes(self) -> int:
        return self._config.max_bytes

    @staticmethod
    def generate_storage_key() -> str:
        """Generate an opaque UUID-like storage key."""
        return generate_storage_key()

    def _ensure_root_dir(self) -> None:
        """Ensure configured root directory exists with private permissions."""
        try:
            self._config.root_dir.mkdir(parents=True, exist_ok=True, mode=0o700)
            try:
                os.chmod(self._config.root_dir, 0o700)
            except OSError:
                pass
        except Exception:
            raise DocumentStorageFailure() from None

    def _get_owner_dir(self, owner_id: UUID) -> Path:
        """Resolve and verify owner-scoped directory within the root."""
        owner_str = str(owner_id)
        owner_dir = (self._config.root_dir / owner_str).resolve()

        try:
            owner_dir.relative_to(self._config.root_dir)
        except ValueError:
            raise DocumentStorageValidationError() from None

        # Check for symlink escaping root or pointing to a different owner
        raw_owner_path = self._config.root_dir / owner_str
        if raw_owner_path.is_symlink():
            if not raw_owner_path.resolve().is_relative_to(self._config.root_dir):
                raise DocumentStorageValidationError() from None
            if raw_owner_path.resolve().name != owner_str:
                raise DocumentStorageValidationError() from None

        try:
            owner_dir.mkdir(parents=True, exist_ok=True, mode=0o700)
            try:
                os.chmod(owner_dir, 0o700)
            except OSError:
                pass
        except Exception:
            raise DocumentStorageFailure() from None

        return owner_dir

    def _get_file_path(
        self,
        owner_id: UUID,
        storage_key: str,
        *,
        must_exist: bool = True,
    ) -> Path:
        """Resolve target path, verifying owner isolation and symlink safety."""
        owner_dir = self._get_owner_dir(owner_id)
        target_path = owner_dir / storage_key

        if target_path.is_symlink():
            resolved_target = target_path.resolve()
            try:
                resolved_target.relative_to(owner_dir)
            except ValueError:
                raise DocumentStorageValidationError() from None

        try:
            target_path.resolve().relative_to(owner_dir)
        except ValueError:
            raise DocumentStorageValidationError() from None

        if must_exist:
            if not target_path.exists() or not target_path.is_file():
                raise DocumentStorageNotFoundError() from None

        return target_path

    def exists(self, owner_id: UUID | str, storage_key: str) -> bool:
        """Check whether a storage record exists within the owner's namespace."""
        owner_uuid = _validate_owner_id(owner_id)
        key = _validate_storage_key(storage_key)
        try:
            file_path = self._get_file_path(owner_uuid, key, must_exist=False)
            return file_path.is_file()
        except DocumentStorageNotFoundError:
            return False

    def open(self, owner_id: UUID | str, storage_key: str) -> BinaryIO:
        """Open an existing document for download.

        The returned file handle is caller-owned; the service retains no reference.
        """
        owner_uuid = _validate_owner_id(owner_id)
        key = _validate_storage_key(storage_key)
        file_path = self._get_file_path(owner_uuid, key, must_exist=True)

        try:
            flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0)
            fd = os.open(file_path, flags)
            try:
                st = os.fstat(fd)
                if st.st_size > self._config.max_bytes:
                    raise DocumentStorageTooLargeError() from None
                return os.fdopen(fd, "rb", closefd=True)
            except Exception:
                os.close(fd)
                raise
        except DocumentStorageError:
            raise
        except FileNotFoundError:
            raise DocumentStorageNotFoundError() from None
        except OSError as exc:
            if getattr(exc, "errno", None) in (getattr(os, "ELOOP", 40),):
                raise DocumentStorageValidationError() from None
            raise DocumentStorageFailure() from None

    def read(
        self,
        owner_id: UUID | str,
        storage_key: str,
        *,
        max_bytes: int | None = None,
    ) -> bytes:
        """Bounded read of document bytes for an owner."""
        owner_uuid = _validate_owner_id(owner_id)
        key = _validate_storage_key(storage_key)

        if max_bytes is not None:
            if type(max_bytes) is not int or isinstance(max_bytes, bool) or max_bytes <= 0:
                raise DocumentStorageValidationError() from None
            bound = min(max_bytes, self._config.max_bytes)
        else:
            bound = self._config.max_bytes

        file_path = self._get_file_path(owner_uuid, key, must_exist=True)

        try:
            flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0)
            fd = os.open(file_path, flags)
            try:
                st = os.fstat(fd)
                if st.st_size > bound:
                    raise DocumentStorageTooLargeError() from None
                chunks: list[bytes] = []
                total = 0
                with os.fdopen(fd, "rb", closefd=True) as f:
                    fd = -1
                    while True:
                        chunk = f.read(65536)
                        if not chunk:
                            break
                        total += len(chunk)
                        if total > bound:
                            raise DocumentStorageTooLargeError() from None
                        chunks.append(chunk)
                return b"".join(chunks)
            finally:
                if fd >= 0:
                    os.close(fd)
        except DocumentStorageError:
            raise
        except FileNotFoundError:
            raise DocumentStorageNotFoundError() from None
        except OSError as exc:
            if getattr(exc, "errno", None) in (getattr(os, "ELOOP", 40),):
                raise DocumentStorageValidationError() from None
            raise DocumentStorageFailure() from None

    def delete(
        self,
        owner_id: UUID | str,
        storage_key: str,
        *,
        missing_ok: bool = False,
    ) -> bool:
        """Delete a document within the owner's namespace."""
        owner_uuid = _validate_owner_id(owner_id)
        key = _validate_storage_key(storage_key)

        file_path = self._get_file_path(owner_uuid, key, must_exist=not missing_ok)

        if not file_path.exists():
            if missing_ok:
                return False
            raise DocumentStorageNotFoundError() from None

        try:
            os.unlink(file_path)
            return True
        except FileNotFoundError:
            if missing_ok:
                return False
            raise DocumentStorageNotFoundError() from None
        except Exception:
            raise DocumentStorageFailure() from None

    def publish_bytes(
        self,
        owner_id: UUID | str,
        data: bytes,
        *,
        expected_bytes: int | None = None,
        storage_key: str | None = None,
    ) -> DocumentStorageReceipt:
        """Publish exact raw bytes into the owner's private storage."""
        if type(data) is not bytes:
            raise DocumentStorageValidationError() from None
        return self._publish_sync(
            owner_id,
            data,
            expected_bytes=expected_bytes,
            storage_key=storage_key,
        )

    def publish_file(
        self,
        owner_id: UUID | str,
        file_path_or_obj: Path | str | BinaryIO,
        *,
        expected_bytes: int | None = None,
        storage_key: str | None = None,
    ) -> DocumentStorageReceipt:
        """Publish from a caller-owned staged file path or binary handle."""
        return self._publish_sync(
            owner_id,
            file_path_or_obj,
            expected_bytes=expected_bytes,
            storage_key=storage_key,
        )

    async def publish_stream(
        self,
        owner_id: UUID | str,
        chunks: AsyncIterable[bytes],
        *,
        expected_bytes: int | None = None,
        storage_key: str | None = None,
    ) -> DocumentStorageReceipt:
        """Publish from an async stream of bytes into the owner's private storage."""
        return await self._publish_async(
            owner_id,
            chunks,
            expected_bytes=expected_bytes,
            storage_key=storage_key,
        )

    def publish(
        self,
        owner_id: UUID | str,
        source: bytes | Path | str | BinaryIO | Iterable[bytes] | AsyncIterable[bytes],
        *,
        expected_bytes: int | None = None,
        storage_key: str | None = None,
    ) -> DocumentStorageReceipt | Coroutine[Any, Any, DocumentStorageReceipt]:
        """Publish document bytes from bytes, staged file, handle, or stream."""
        if inspect.isasyncgen(source) or hasattr(source, "__aiter__"):
            return self._publish_async(
                owner_id,
                source,  # type: ignore[arg-type]
                expected_bytes=expected_bytes,
                storage_key=storage_key,
            )
        return self._publish_sync(
            owner_id,
            source,  # type: ignore[arg-type]
            expected_bytes=expected_bytes,
            storage_key=storage_key,
        )

    def _publish_sync(
        self,
        owner_id: UUID | str,
        source: bytes | Path | str | BinaryIO | Iterable[bytes],
        *,
        expected_bytes: int | None = None,
        storage_key: str | None = None,
    ) -> DocumentStorageReceipt:
        owner_uuid = _validate_owner_id(owner_id)

        if storage_key is not None:
            target_key = _validate_storage_key(storage_key)
        else:
            target_key = self.generate_storage_key()

        if expected_bytes is not None:
            if type(expected_bytes) is not int or isinstance(expected_bytes, bool):
                raise DocumentStorageValidationError() from None
            if expected_bytes <= 0:
                raise DocumentStorageValidationError() from None
            if expected_bytes > self._config.max_bytes:
                raise DocumentStorageTooLargeError() from None

        owner_dir = self._get_owner_dir(owner_uuid)
        target_path = owner_dir / target_key
        temp_path = owner_dir / f".tmp_{uuid4().hex}"

        try:
            fd = os.open(temp_path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        except Exception:
            raise DocumentStorageFailure() from None

        hasher = hashlib.sha256()
        byte_count = 0

        try:
            with open(fd, "wb", closefd=True) as temp_file:
                if type(source) is bytes:
                    data_len = len(source)
                    if data_len == 0:
                        raise DocumentStorageValidationError() from None
                    if data_len > self._config.max_bytes:
                        raise DocumentStorageTooLargeError() from None
                    temp_file.write(source)
                    hasher.update(source)
                    byte_count = data_len
                elif isinstance(source, (str, Path)):
                    src_path = Path(source)
                    if not src_path.is_file():
                        raise DocumentStorageValidationError() from None
                    st = src_path.stat()
                    if st.st_size == 0:
                        raise DocumentStorageValidationError() from None
                    if st.st_size > self._config.max_bytes:
                        raise DocumentStorageTooLargeError() from None
                    with open(src_path, "rb") as src_in:
                        while True:
                            chunk = src_in.read(65536)
                            if not chunk:
                                break
                            if byte_count + len(chunk) > self._config.max_bytes:
                                raise DocumentStorageTooLargeError() from None
                            temp_file.write(chunk)
                            hasher.update(chunk)
                            byte_count += len(chunk)
                elif hasattr(source, "read") and callable(source.read):
                    # Caller-owned binary handle: do not close or take ownership
                    while True:
                        chunk = source.read(65536)
                        if not chunk:
                            break
                        if type(chunk) is not bytes:
                            raise DocumentStorageValidationError() from None
                        if byte_count + len(chunk) > self._config.max_bytes:
                            raise DocumentStorageTooLargeError() from None
                        temp_file.write(chunk)
                        hasher.update(chunk)
                        byte_count += len(chunk)
                elif hasattr(source, "__iter__"):
                    for chunk in source:
                        if type(chunk) is not bytes:
                            raise DocumentStorageValidationError() from None
                        if len(chunk) == 0:
                            continue
                        if byte_count + len(chunk) > self._config.max_bytes:
                            raise DocumentStorageTooLargeError() from None
                        temp_file.write(chunk)
                        hasher.update(chunk)
                        byte_count += len(chunk)
                else:
                    raise DocumentStorageValidationError() from None

                temp_file.flush()
                try:
                    os.fsync(temp_file.fileno())
                except OSError:
                    pass

            if byte_count == 0:
                raise DocumentStorageValidationError() from None
            if expected_bytes is not None and byte_count != expected_bytes:
                raise DocumentStorageValidationError() from None

            os.replace(temp_path, target_path)
            try:
                os.chmod(target_path, 0o600)
            except OSError:
                pass

            return DocumentStorageReceipt(
                storage_key=target_key,
                owner_id=owner_uuid,
                byte_count=byte_count,
                sha256_hex=hasher.hexdigest(),
            )
        except DocumentStorageError:
            raise
        except Exception:
            raise DocumentStorageFailure() from None
        finally:
            try:
                if temp_path.exists():
                    temp_path.unlink(missing_ok=True)
            except Exception:
                pass

    async def _publish_async(
        self,
        owner_id: UUID | str,
        source: AsyncIterable[bytes],
        *,
        expected_bytes: int | None = None,
        storage_key: str | None = None,
    ) -> DocumentStorageReceipt:
        owner_uuid = _validate_owner_id(owner_id)

        if storage_key is not None:
            target_key = _validate_storage_key(storage_key)
        else:
            target_key = self.generate_storage_key()

        if expected_bytes is not None:
            if type(expected_bytes) is not int or isinstance(expected_bytes, bool):
                raise DocumentStorageValidationError() from None
            if expected_bytes <= 0:
                raise DocumentStorageValidationError() from None
            if expected_bytes > self._config.max_bytes:
                raise DocumentStorageTooLargeError() from None

        owner_dir = self._get_owner_dir(owner_uuid)
        target_path = owner_dir / target_key
        temp_path = owner_dir / f".tmp_{uuid4().hex}"

        try:
            fd = os.open(temp_path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        except Exception:
            raise DocumentStorageFailure() from None

        hasher = hashlib.sha256()
        byte_count = 0

        try:
            with open(fd, "wb", closefd=True) as temp_file:
                async for chunk in source:
                    if type(chunk) is not bytes:
                        raise DocumentStorageValidationError() from None
                    if len(chunk) == 0:
                        continue
                    if byte_count + len(chunk) > self._config.max_bytes:
                        raise DocumentStorageTooLargeError() from None
                    temp_file.write(chunk)
                    hasher.update(chunk)
                    byte_count += len(chunk)

                temp_file.flush()
                try:
                    os.fsync(temp_file.fileno())
                except OSError:
                    pass

            if byte_count == 0:
                raise DocumentStorageValidationError() from None
            if expected_bytes is not None and byte_count != expected_bytes:
                raise DocumentStorageValidationError() from None

            os.replace(temp_path, target_path)
            try:
                os.chmod(target_path, 0o600)
            except OSError:
                pass

            return DocumentStorageReceipt(
                storage_key=target_key,
                owner_id=owner_uuid,
                byte_count=byte_count,
                sha256_hex=hasher.hexdigest(),
            )
        except asyncio.CancelledError:
            raise
        except DocumentStorageError:
            raise
        except Exception:
            raise DocumentStorageFailure() from None
        finally:
            try:
                if temp_path.exists():
                    temp_path.unlink(missing_ok=True)
            except Exception:
                pass
