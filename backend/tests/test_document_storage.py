"""Tests for private owner-scoped document storage service.

Tests cover:
- Safe key generation and immutability of receipts/configs
- Traversal, absolute path, separator, NUL, control char, and symlink rejection
- Explicit owner isolation in read, open, delete, and publish
- Atomic publish from bytes, files, handles, and streams
- Exact byte size bounds and short/long declaration enforcement
- Partial file cleanup on failures and async cancellation
- Caller-owned file handle preservation
- Missing records handling
- Redacted, constant error messages and suppressed foreign causes
"""

from __future__ import annotations

import asyncio
from dataclasses import FrozenInstanceError, is_dataclass
import hashlib
import io
import os
from pathlib import Path
import stat
from uuid import UUID, uuid4

import pytest

from saraswati_api.document_storage import (
    DOCUMENT_STORAGE_FAILURE_MESSAGE,
    DOCUMENT_STORAGE_NOT_FOUND_ERROR_MESSAGE,
    DOCUMENT_STORAGE_TOO_LARGE_ERROR_MESSAGE,
    DOCUMENT_STORAGE_VALIDATION_ERROR_MESSAGE,
    DocumentStorageConfig,
    DocumentStorageError,
    DocumentStorageFailure,
    DocumentStorageNotFoundError,
    DocumentStorageReceipt,
    DocumentStorageService,
    DocumentStorageTooLargeError,
    DocumentStorageValidationError,
    MAX_DOCUMENT_UPLOAD_BYTES,
    generate_storage_key,
)
from saraswati_api.document_upload_stream import UploadStreamTooLargeError


@pytest.fixture
def storage_service(tmp_path: Path) -> DocumentStorageService:
    """Fixture providing a fresh DocumentStorageService backed by tmp_path."""
    config = DocumentStorageConfig(root_dir=tmp_path / "storage_root")
    return DocumentStorageService(config)


@pytest.fixture
def owner_a() -> UUID:
    return uuid4()


@pytest.fixture
def owner_b() -> UUID:
    return uuid4()


# =============================================================================
# 1. Configuration and Receipt Tests
# =============================================================================


class TestConfigurationAndReceipt:
    def test_config_immutable(self, tmp_path: Path) -> None:
        cfg = DocumentStorageConfig(root_dir=tmp_path, max_bytes=1000)
        assert is_dataclass(cfg)
        with pytest.raises(FrozenInstanceError):
            cfg.root_dir = tmp_path / "other"  # type: ignore[misc]
        with pytest.raises(FrozenInstanceError):
            cfg.max_bytes = 2000  # type: ignore[misc]

    def test_config_rejects_bool_and_invalid_bytes(self, tmp_path: Path) -> None:
        for bad_val in (True, False, 0, -1, MAX_DOCUMENT_UPLOAD_BYTES + 1, "1000"):
            with pytest.raises(DocumentStorageValidationError):
                DocumentStorageConfig(root_dir=tmp_path, max_bytes=bad_val)  # type: ignore[arg-type]

    def test_config_rejects_invalid_root_type(self) -> None:
        for bad_root in (123, None, True, ["/tmp"]):
            with pytest.raises(DocumentStorageValidationError):
                DocumentStorageConfig(root_dir=bad_root)  # type: ignore[arg-type]

    def test_receipt_immutable_and_awaitable(self, owner_a: UUID) -> None:
        receipt = DocumentStorageReceipt(
            storage_key="00000000-0000-0000-0000-000000000001",
            owner_id=owner_a,
            byte_count=42,
            sha256_hex="e3b0c44298fc1c149afbf4c8996fb92427ae41e4649b934ca495991b7852b855",
        )
        assert is_dataclass(receipt)
        with pytest.raises(FrozenInstanceError):
            receipt.byte_count = 100  # type: ignore[misc]

        # Verify awaitable
        async def check_await() -> DocumentStorageReceipt:
            return await receipt

        res = asyncio.run(check_await())
        assert res == receipt


# =============================================================================
# 2. Key Generation Tests
# =============================================================================


class TestKeyGeneration:
    def test_generate_storage_key_format(self, storage_service: DocumentStorageService) -> None:
        key = storage_service.generate_storage_key()
        assert isinstance(key, str)
        parsed = UUID(key)
        assert str(parsed) == key
        assert key == key.lower()

    def test_generate_storage_key_distinct_and_opaque(
        self, storage_service: DocumentStorageService
    ) -> None:
        keys = {storage_service.generate_storage_key() for _ in range(100)}
        assert len(keys) == 100
        standalone_key = generate_storage_key()
        assert len(standalone_key) == 36
        assert UUID(standalone_key)


# =============================================================================
# 3. Traversal, Absolute Path, and Key Validation Tests
# =============================================================================


class TestKeyAndPathValidation:
    @pytest.mark.parametrize(
        "bad_key",
        [
            "",
            "../secret",
            "../../etc/passwd",
            "..\\windows\\system32",
            "/etc/passwd",
            "/root/secret",
            "C:\\Windows\\System32",
            ".hidden",
            "..",
            ".",
            ".tmp_partial",
            "key/with/slash",
            "key\\with\\backslash",
            "key\x00with_nul",
            "\0",
            "key\nwith_newline",
            "key\rwith_cr",
            "key\twith_tab",
            "valid_looking_file.txt",
            "document.pdf",
            "12345",
            "not-a-uuid-format-string-at-all!!",
            "f47ac10b-58cc-4372-a567-0e02b2c3d47g",  # invalid hex 'g'
            "f47ac10b-58cc-4372-a567-0e02b2c3d47",  # too short
            "f47ac10b-58cc-4372-a567-0e02b2c3d4799",  # too long
        ],
    )
    def test_rejects_hostile_and_invalid_storage_keys(
        self,
        storage_service: DocumentStorageService,
        owner_a: UUID,
        bad_key: str,
    ) -> None:
        with pytest.raises(DocumentStorageValidationError):
            storage_service.read(owner_a, bad_key)

        with pytest.raises(DocumentStorageValidationError):
            storage_service.open(owner_a, bad_key)

        with pytest.raises(DocumentStorageValidationError):
            storage_service.delete(owner_a, bad_key)

        with pytest.raises(DocumentStorageValidationError):
            storage_service.publish_bytes(owner_a, b"data", storage_key=bad_key)

    @pytest.mark.parametrize(
        "bad_key_type",
        [
            123,
            True,
            False,
            None,
            b"f47ac10b-58cc-4372-a567-0e02b2c3d479",
            ["f47ac10b-58cc-4372-a567-0e02b2c3d479"],
            {"key": "val"},
        ],
    )
    def test_rejects_non_string_storage_keys(
        self,
        storage_service: DocumentStorageService,
        owner_a: UUID,
        bad_key_type: object,
    ) -> None:
        with pytest.raises(DocumentStorageValidationError):
            storage_service.read(owner_a, bad_key_type)  # type: ignore[arg-type]


# =============================================================================
# 4. Owner Validation Tests
# =============================================================================


class TestOwnerValidation:
    def test_accepts_uuid_object_and_canonical_string(
        self, storage_service: DocumentStorageService
    ) -> None:
        uuid_obj = uuid4()
        receipt = storage_service.publish_bytes(uuid_obj, b"test payload 1")
        assert receipt.owner_id == uuid_obj

        receipt2 = storage_service.publish_bytes(str(uuid_obj), b"test payload 2")
        assert receipt2.owner_id == uuid_obj

    @pytest.mark.parametrize(
        "bad_owner",
        [
            "",
            "admin",
            "user_123",
            "../../etc/passwd",
            "/root",
            "C:\\Users",
            "12345678-1234-1234-1234-12345678901g",  # invalid hex
            "12345678-1234-1234-1234-12345678901",  # short
            "12345678-1234-1234-1234-1234567890123",  # long
            12345,
            True,
            False,
            None,
            b"12345678-1234-1234-1234-123456789012",
        ],
    )
    def test_rejects_invalid_and_hostile_owner_ids(
        self, storage_service: DocumentStorageService, bad_owner: object
    ) -> None:
        with pytest.raises(DocumentStorageValidationError):
            storage_service.publish_bytes(bad_owner, b"content")  # type: ignore[arg-type]

        with pytest.raises(DocumentStorageValidationError):
            storage_service.read(bad_owner, "00000000-0000-0000-0000-000000000001")  # type: ignore[arg-type]


# =============================================================================
# 5. Symlink and Directory Escape Tests
# =============================================================================


class TestSymlinkAndEscapeRejection:
    def test_rejects_symlink_escaping_owner_namespace_outside_root(
        self,
        storage_service: DocumentStorageService,
        owner_a: UUID,
        tmp_path: Path,
    ) -> None:
        # Create an external target outside the storage root
        external_file = tmp_path / "external_secret.txt"
        external_file.write_bytes(b"sensitive host content")

        owner_dir = storage_service.root_dir / str(owner_a)
        owner_dir.mkdir(parents=True, exist_ok=True)

        target_key = storage_service.generate_storage_key()
        symlink_path = owner_dir / target_key
        symlink_path.symlink_to(external_file)

        # Neither read, open, nor delete should follow symlink escaping the owner namespace
        with pytest.raises(DocumentStorageValidationError):
            storage_service.read(owner_a, target_key)

        with pytest.raises(DocumentStorageValidationError):
            storage_service.open(owner_a, target_key)

        with pytest.raises(DocumentStorageValidationError):
            storage_service.delete(owner_a, target_key)

    def test_rejects_symlink_escaping_to_another_owner_namespace(
        self,
        storage_service: DocumentStorageService,
        owner_a: UUID,
        owner_b: UUID,
    ) -> None:
        # Owner B publishes legitimate content
        receipt_b = storage_service.publish_bytes(owner_b, b"owner B private file")

        owner_a_dir = storage_service.root_dir / str(owner_a)
        owner_a_dir.mkdir(parents=True, exist_ok=True)

        # Owner A tries to create a symlink to Owner B's document
        target_key = storage_service.generate_storage_key()
        symlink_path = owner_a_dir / target_key
        target_b_file = storage_service.root_dir / str(owner_b) / receipt_b.storage_key
        symlink_path.symlink_to(target_b_file)

        # Owner A reading via symlink to Owner B must be rejected
        with pytest.raises(DocumentStorageValidationError):
            storage_service.read(owner_a, target_key)

        with pytest.raises(DocumentStorageValidationError):
            storage_service.open(owner_a, target_key)

        with pytest.raises(DocumentStorageValidationError):
            storage_service.delete(owner_a, target_key)

    def test_rejects_owner_dir_symlink_escape(
        self,
        tmp_path: Path,
        owner_a: UUID,
    ) -> None:
        root_dir = tmp_path / "root"
        root_dir.mkdir(parents=True, exist_ok=True)

        external_dir = tmp_path / "outside_dir"
        external_dir.mkdir(parents=True, exist_ok=True)

        # Symlink root_dir / owner_a -> external_dir
        symlinked_owner_dir = root_dir / str(owner_a)
        symlinked_owner_dir.symlink_to(external_dir)

        svc = DocumentStorageService(DocumentStorageConfig(root_dir=root_dir))
        with pytest.raises(DocumentStorageValidationError):
            svc.publish_bytes(owner_a, b"content")


# =============================================================================
# 6. Owner Isolation Tests
# =============================================================================


class TestOwnerIsolation:
    def test_owner_isolation_across_all_operations(
        self,
        storage_service: DocumentStorageService,
        owner_a: UUID,
        owner_b: UUID,
    ) -> None:
        payload = b"secret owner a document"
        receipt = storage_service.publish_bytes(owner_a, payload)

        # Owner A can read and check existence
        assert storage_service.exists(owner_a, receipt.storage_key) is True
        assert storage_service.read(owner_a, receipt.storage_key) == payload

        # Owner B cannot access Owner A's record
        assert storage_service.exists(owner_b, receipt.storage_key) is False

        with pytest.raises(DocumentStorageNotFoundError):
            storage_service.read(owner_b, receipt.storage_key)

        with pytest.raises(DocumentStorageNotFoundError):
            storage_service.open(owner_b, receipt.storage_key)

        with pytest.raises(DocumentStorageNotFoundError):
            storage_service.delete(owner_b, receipt.storage_key)

        # Owner B deleting with missing_ok=True returns False without affecting Owner A
        assert storage_service.delete(owner_b, receipt.storage_key, missing_ok=True) is False
        assert storage_service.read(owner_a, receipt.storage_key) == payload

        # Owner A deleting removes the document
        assert storage_service.delete(owner_a, receipt.storage_key) is True
        assert storage_service.exists(owner_a, receipt.storage_key) is False


# =============================================================================
# 7. Atomic Publish and Read/Open/Delete Tests
# =============================================================================


class TestAtomicPublishAndOperations:
    def test_publish_bytes_and_read(
        self, storage_service: DocumentStorageService, owner_a: UUID
    ) -> None:
        payload = b"Hello, Saraswati document storage!"
        expected_sha = hashlib.sha256(payload).hexdigest()

        receipt = storage_service.publish_bytes(owner_a, payload)
        assert receipt.byte_count == len(payload)
        assert receipt.sha256_hex == expected_sha
        assert receipt.owner_id == owner_a

        data = storage_service.read(owner_a, receipt.storage_key)
        assert data == payload

    def test_publish_file_path(
        self,
        storage_service: DocumentStorageService,
        owner_a: UUID,
        tmp_path: Path,
    ) -> None:
        staged_file = tmp_path / "staged.bin"
        payload = b"staged file contents"
        staged_file.write_bytes(payload)

        receipt = storage_service.publish_file(owner_a, staged_file)
        assert receipt.byte_count == len(payload)
        assert storage_service.read(owner_a, receipt.storage_key) == payload

    def test_publish_caller_handle(
        self,
        storage_service: DocumentStorageService,
        owner_a: UUID,
        tmp_path: Path,
    ) -> None:
        staged_file = tmp_path / "caller_handle.bin"
        payload = b"caller owned handle content"
        staged_file.write_bytes(payload)

        with open(staged_file, "rb") as handle:
            receipt = storage_service.publish(owner_a, handle)
            assert not handle.closed

        assert receipt.byte_count == len(payload)
        assert storage_service.read(owner_a, receipt.storage_key) == payload

    def test_publish_async_stream(
        self, storage_service: DocumentStorageService, owner_a: UUID
    ) -> None:
        chunks = [b"chunk1_", b"chunk2_", b"chunk3"]
        full_payload = b"".join(chunks)

        async def stream():
            for c in chunks:
                yield c

        async def run() -> DocumentStorageReceipt:
            return await storage_service.publish_stream(owner_a, stream())

        receipt = asyncio.run(run())
        assert receipt.byte_count == len(full_payload)
        assert storage_service.read(owner_a, receipt.storage_key) == full_payload

    def test_open_returns_readable_stream(
        self, storage_service: DocumentStorageService, owner_a: UUID
    ) -> None:
        payload = b"binary stream download check"
        receipt = storage_service.publish_bytes(owner_a, payload)

        with storage_service.open(owner_a, receipt.storage_key) as stream:
            read_bytes = stream.read()
        assert read_bytes == payload

    def test_file_and_directory_permissions(
        self, storage_service: DocumentStorageService, owner_a: UUID
    ) -> None:
        payload = b"secure permissions payload"
        receipt = storage_service.publish_bytes(owner_a, payload)

        owner_dir = storage_service.root_dir / str(owner_a)
        target_path = owner_dir / receipt.storage_key

        dir_stat = owner_dir.stat()
        file_stat = target_path.stat()

        # Non-executable for file: no S_IXUSR, S_IXGRP, S_IXOTH
        assert not (file_stat.st_mode & (stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH))
        # Private to owner on POSIX
        if os.name == "posix":
            assert (dir_stat.st_mode & 0o777) == 0o700
            assert (file_stat.st_mode & 0o777) == 0o600


# =============================================================================
# 8. Size Bounds and Declaration Tests
# =============================================================================


class TestSizeBoundsAndDeclarations:
    def test_exact_limit_success_and_overflow_failure(
        self, tmp_path: Path, owner_a: UUID
    ) -> None:
        max_bytes = 100
        svc = DocumentStorageService(DocumentStorageConfig(root_dir=tmp_path, max_bytes=max_bytes))

        # Exactly 100 bytes succeeds
        exact_data = b"x" * max_bytes
        receipt = svc.publish_bytes(owner_a, exact_data)
        assert receipt.byte_count == max_bytes

        # 101 bytes fails
        overflow_data = b"x" * (max_bytes + 1)
        with pytest.raises(DocumentStorageTooLargeError) as exc_info:
            svc.publish_bytes(owner_a, overflow_data)
        assert str(exc_info.value) == DOCUMENT_STORAGE_TOO_LARGE_ERROR_MESSAGE
        assert isinstance(exc_info.value, UploadStreamTooLargeError)

    def test_bounded_read_exceeds_limit(
        self, storage_service: DocumentStorageService, owner_a: UUID
    ) -> None:
        receipt = storage_service.publish_bytes(owner_a, b"1234567890")
        with pytest.raises(DocumentStorageTooLargeError):
            storage_service.read(owner_a, receipt.storage_key, max_bytes=5)

    def test_short_and_long_declarations(
        self, storage_service: DocumentStorageService, owner_a: UUID
    ) -> None:
        # Short declaration: expected 10, got 5
        with pytest.raises(DocumentStorageValidationError):
            storage_service.publish_bytes(owner_a, b"12345", expected_bytes=10)

        # Long declaration: expected 5, got 10
        with pytest.raises(DocumentStorageValidationError):
            storage_service.publish_bytes(owner_a, b"1234567890", expected_bytes=5)

        # Correct declaration: expected 5, got 5
        receipt = storage_service.publish_bytes(owner_a, b"12345", expected_bytes=5)
        assert receipt.byte_count == 5

    def test_rejects_bool_and_invalid_expected_bytes(
        self, storage_service: DocumentStorageService, owner_a: UUID
    ) -> None:
        for bad_expected in (True, False, 0, -5, "10", 3.14):
            with pytest.raises(DocumentStorageValidationError):
                storage_service.publish_bytes(owner_a, b"12345", expected_bytes=bad_expected)  # type: ignore[arg-type]

    def test_rejects_empty_data(
        self, storage_service: DocumentStorageService, owner_a: UUID
    ) -> None:
        with pytest.raises(DocumentStorageValidationError):
            storage_service.publish_bytes(owner_a, b"")

    def test_rejects_non_bytes_payload(
        self, storage_service: DocumentStorageService, owner_a: UUID
    ) -> None:
        for bad_data in ("string", 12345, True, ["bytes"]):
            with pytest.raises(DocumentStorageValidationError):
                storage_service.publish_bytes(owner_a, bad_data)  # type: ignore[arg-type]


# =============================================================================
# 9. Partial Cleanup on Failure and Cancellation Tests
# =============================================================================


class TestPartialCleanupOnFailure:
    def test_cleanup_on_stream_error(
        self, storage_service: DocumentStorageService, owner_a: UUID
    ) -> None:
        owner_dir = storage_service.root_dir / str(owner_a)

        async def failing_stream():
            yield b"first chunk"
            raise RuntimeError("Stream broken midway")

        async def run() -> None:
            with pytest.raises(DocumentStorageFailure):
                await storage_service.publish_stream(owner_a, failing_stream())

        asyncio.run(run())

        # No partial files remaining in owner directory
        if owner_dir.exists():
            remaining = list(owner_dir.glob(".tmp_*"))
            assert remaining == []

    def test_cleanup_on_stream_too_large(
        self, tmp_path: Path, owner_a: UUID
    ) -> None:
        svc = DocumentStorageService(DocumentStorageConfig(root_dir=tmp_path, max_bytes=10))
        owner_dir = svc.root_dir / str(owner_a)

        async def oversized_stream():
            yield b"12345"
            yield b"6789012345"  # exceeds 10 bytes

        async def run() -> None:
            with pytest.raises(DocumentStorageTooLargeError):
                await svc.publish_stream(owner_a, oversized_stream())

        asyncio.run(run())

        if owner_dir.exists():
            remaining = list(owner_dir.glob(".tmp_*"))
            assert remaining == []

    def test_cleanup_on_async_cancellation(
        self, storage_service: DocumentStorageService, owner_a: UUID
    ) -> None:
        owner_dir = storage_service.root_dir / str(owner_a)
        yield_gate = asyncio.Event()

        async def hung_stream():
            yield b"initial chunk"
            await yield_gate.wait()
            yield b"second chunk"

        async def run() -> None:
            task = asyncio.create_task(storage_service.publish_stream(owner_a, hung_stream()))
            await asyncio.sleep(0.01)  # allow first chunk to be processed and temp file created
            task.cancel()
            with pytest.raises(asyncio.CancelledError):
                await task

        asyncio.run(run())

        if owner_dir.exists():
            remaining = list(owner_dir.glob(".tmp_*"))
            assert remaining == []


# =============================================================================
# 10. Caller-Owned Handle Tests
# =============================================================================


class TestCallerOwnedHandles:
    def test_handle_preserved_on_success_and_failure(
        self,
        storage_service: DocumentStorageService,
        owner_a: UUID,
        tmp_path: Path,
    ) -> None:
        # Success case
        bio_success = io.BytesIO(b"valid bytes content")
        receipt = storage_service.publish(owner_a, bio_success)
        assert not bio_success.closed
        assert receipt.byte_count == 19

        # Failure case (too large)
        svc_small = DocumentStorageService(DocumentStorageConfig(root_dir=tmp_path, max_bytes=5))
        bio_fail = io.BytesIO(b"too large content")
        with pytest.raises(DocumentStorageTooLargeError):
            svc_small.publish(owner_a, bio_fail)
        assert not bio_fail.closed


# =============================================================================
# 11. Missing Records Tests
# =============================================================================


class TestMissingRecords:
    def test_missing_records_behavior(
        self, storage_service: DocumentStorageService, owner_a: UUID
    ) -> None:
        missing_key = storage_service.generate_storage_key()

        assert storage_service.exists(owner_a, missing_key) is False

        with pytest.raises(DocumentStorageNotFoundError):
            storage_service.read(owner_a, missing_key)

        with pytest.raises(DocumentStorageNotFoundError):
            storage_service.open(owner_a, missing_key)

        with pytest.raises(DocumentStorageNotFoundError):
            storage_service.delete(owner_a, missing_key)

        assert storage_service.delete(owner_a, missing_key, missing_ok=True) is False


# =============================================================================
# 12. Redacted Errors Tests
# =============================================================================


class TestRedactedErrors:
    def test_error_constructors_ignore_canary_and_suppress_causes(self) -> None:
        canary = "SUPER_SECRET_CANARY_TOKEN_999"

        for err_cls, expected_msg in [
            (DocumentStorageValidationError, DOCUMENT_STORAGE_VALIDATION_ERROR_MESSAGE),
            (DocumentStorageNotFoundError, DOCUMENT_STORAGE_NOT_FOUND_ERROR_MESSAGE),
            (DocumentStorageTooLargeError, DOCUMENT_STORAGE_TOO_LARGE_ERROR_MESSAGE),
            (DocumentStorageFailure, DOCUMENT_STORAGE_FAILURE_MESSAGE),
        ]:
            exc = err_cls(canary, "extra", secret=canary)
            assert str(exc) == expected_msg
            assert exc.args == (expected_msg,)
            assert repr(exc) == f"{err_cls.__name__}({expected_msg!r})"
            assert canary not in str(exc)
            assert canary not in repr(exc)
            assert canary not in str(exc.args)
            assert exc.__cause__ is None
            assert exc.__suppress_context__ is True

    def test_validation_does_not_echo_hostile_input(
        self, storage_service: DocumentStorageService, owner_a: UUID
    ) -> None:
        canary = "HOSTILE_TRAVERSAL_INJECTION_../../etc/shadow"

        with pytest.raises(DocumentStorageValidationError) as exc_info:
            storage_service.read(owner_a, canary)

        err = exc_info.value
        assert str(err) == DOCUMENT_STORAGE_VALIDATION_ERROR_MESSAGE
        assert canary not in str(err)
        assert canary not in repr(err)
        assert err.args == (DOCUMENT_STORAGE_VALIDATION_ERROR_MESSAGE,)
        assert err.__cause__ is None
