"""Tests for size-bounded async document upload streaming primitive.

These tests run purely in memory using synthetic bytes and async fake sinks only.
Uses asyncio.run to avoid extra pytest async plugins.
All asynchronous coordination uses events with bounded waits.
"""

from __future__ import annotations

import asyncio
from collections.abc import Coroutine
from dataclasses import FrozenInstanceError, is_dataclass
import hashlib
import traceback
from typing import Any, TypeVar

import pytest

from saraswati_api.document_upload_stream import (
    UPLOAD_STREAM_FAILURE_MESSAGE,
    UPLOAD_STREAM_TOO_LARGE_ERROR_MESSAGE,
    UPLOAD_STREAM_VALIDATION_ERROR_MESSAGE,
    UploadStreamFailure,
    UploadStreamReceipt,
    UploadStreamTooLargeError,
    UploadStreamValidationError,
    copy_document_upload,
)

DEFAULT_TIMEOUT = 5.0
T = TypeVar("T")


def run_async(coro: Coroutine[Any, Any, T]) -> T:
    """Run an async coroutine synchronously using asyncio.run."""
    return asyncio.run(coro)


class FakeStagingSink:
    """Async fake sink recording writes and supporting bounded event coordination."""

    def __init__(self) -> None:
        self.chunks: list[bytes] = []
        self.call_count: int = 0
        self.write_started_event: asyncio.Event | None = None
        self.write_gate_event: asyncio.Event | None = None
        self.fail_with: BaseException | None = None

    async def write_chunk(self, chunk: bytes) -> None:
        self.call_count += 1
        if self.write_started_event is not None:
            self.write_started_event.set()
        if self.write_gate_event is not None:
            await asyncio.wait_for(self.write_gate_event.wait(), timeout=DEFAULT_TIMEOUT)
        if self.fail_with is not None:
            raise self.fail_with
        self.chunks.append(chunk)

    @property
    def total_bytes(self) -> int:
        return sum(len(c) for c in self.chunks)

    @property
    def payload(self) -> bytes:
        return b"".join(self.chunks)


class TrackedAsyncIterable:
    """Async iterable tracking iterator entry and yield count with optional failure."""

    def __init__(
        self,
        chunks: list[Any],
        *,
        fail_at_index: int | None = None,
        fail_with: BaseException | None = None,
        before_yield_event: asyncio.Event | None = None,
        yield_gate_event: asyncio.Event | None = None,
    ) -> None:
        self.chunks = chunks
        self.fail_at_index = fail_at_index
        self.fail_with = fail_with
        self.before_yield_event = before_yield_event
        self.yield_gate_event = yield_gate_event
        self.aiter_entered = False
        self.yielded_count = 0

    def __aiter__(self) -> TrackedAsyncIterator:
        self.aiter_entered = True
        return TrackedAsyncIterator(self)


class TrackedAsyncIterator:
    """Iterator companion for TrackedAsyncIterable."""

    def __init__(self, parent: TrackedAsyncIterable) -> None:
        self.parent = parent
        self.index = 0

    async def __anext__(self) -> Any:
        if self.parent.fail_at_index is not None and self.index == self.parent.fail_at_index:
            assert self.parent.fail_with is not None
            raise self.parent.fail_with
        if self.index >= len(self.parent.chunks):
            raise StopAsyncIteration

        if self.parent.before_yield_event is not None:
            self.parent.before_yield_event.set()
        if self.parent.yield_gate_event is not None:
            await asyncio.wait_for(self.parent.yield_gate_event.wait(), timeout=DEFAULT_TIMEOUT)

        chunk = self.parent.chunks[self.index]
        self.index += 1
        self.parent.yielded_count += 1
        return chunk


class TestUploadStreamExceptionsAndReceipt:
    """Tests for typed exceptions, constructor redaction, and receipt immutability."""

    def test_validation_error_constant_message_and_ignored_args(self) -> None:
        canary = "CANARY_SECRET_12345"
        exc = UploadStreamValidationError(canary, "extra", secret=999)
        assert isinstance(exc, ValueError)
        assert str(exc) == UPLOAD_STREAM_VALIDATION_ERROR_MESSAGE
        assert exc.args == (UPLOAD_STREAM_VALIDATION_ERROR_MESSAGE,)
        assert repr(exc) == f"UploadStreamValidationError({UPLOAD_STREAM_VALIDATION_ERROR_MESSAGE!r})"
        assert canary not in str(exc)
        assert canary not in repr(exc)
        assert canary not in str(exc.args)

    def test_too_large_error_constant_message_and_ignored_args(self) -> None:
        canary = "CANARY_SECRET_67890"
        exc = UploadStreamTooLargeError(canary, 42, key="val")
        assert isinstance(exc, ValueError)
        assert str(exc) == UPLOAD_STREAM_TOO_LARGE_ERROR_MESSAGE
        assert exc.args == (UPLOAD_STREAM_TOO_LARGE_ERROR_MESSAGE,)
        assert repr(exc) == f"UploadStreamTooLargeError({UPLOAD_STREAM_TOO_LARGE_ERROR_MESSAGE!r})"
        assert canary not in str(exc)
        assert canary not in repr(exc)
        assert canary not in str(exc.args)

    def test_failure_constant_message_and_ignored_args(self) -> None:
        canary = "CANARY_SECRET_FAILURE"
        exc = UploadStreamFailure(canary, {"private": "data"})
        assert isinstance(exc, RuntimeError)
        assert str(exc) == UPLOAD_STREAM_FAILURE_MESSAGE
        assert exc.args == (UPLOAD_STREAM_FAILURE_MESSAGE,)
        assert repr(exc) == f"UploadStreamFailure({UPLOAD_STREAM_FAILURE_MESSAGE!r})"
        assert canary not in str(exc)
        assert canary not in repr(exc)
        assert canary not in str(exc.args)

    def test_receipt_immutability_and_slots(self) -> None:
        receipt = UploadStreamReceipt(byte_count=42, sha256_hex="abcdef0123456789" * 4)
        assert is_dataclass(receipt)
        assert hasattr(receipt, "__slots__")
        assert set(UploadStreamReceipt.__slots__) == {"byte_count", "sha256_hex"}
        assert receipt.byte_count == 42
        assert receipt.sha256_hex == "abcdef0123456789" * 4

        with pytest.raises((FrozenInstanceError, AttributeError)):
            receipt.byte_count = 100  # type: ignore[misc]

        with pytest.raises((FrozenInstanceError, AttributeError)):
            receipt.sha256_hex = "0000"  # type: ignore[misc]

        with pytest.raises((FrozenInstanceError, AttributeError, TypeError)):
            receipt.extra_field = "blocked"  # type: ignore[attr-defined]

        with pytest.raises((FrozenInstanceError, AttributeError)):
            del receipt.byte_count  # type: ignore[misc]


class TestInvalidCapBeforeIteratorEntry:
    """Tests requiring exact int max_bytes > 0 and callable sink before consuming source."""

    @pytest.mark.parametrize(
        "invalid_cap",
        [
            0,
            -1,
            -999,
            True,  # bool is subclass of int
            False,
            1.5,
            "100",
            None,
        ],
    )
    def test_invalid_cap_rejected_before_iterator_entry(self, invalid_cap: Any) -> None:
        source = TrackedAsyncIterable([b"chunk1", b"chunk2"])
        sink = FakeStagingSink()

        async def run() -> None:
            with pytest.raises(UploadStreamValidationError) as exc_info:
                await copy_document_upload(source, write_chunk=sink.write_chunk, max_bytes=invalid_cap)

            assert str(exc_info.value) == UPLOAD_STREAM_VALIDATION_ERROR_MESSAGE

        run_async(run())
        assert source.aiter_entered is False
        assert source.yielded_count == 0
        assert sink.call_count == 0

    def test_int_subclass_rejected_before_iterator_entry(self) -> None:
        class SubInt(int):
            pass

        source = TrackedAsyncIterable([b"chunk"])
        sink = FakeStagingSink()

        async def run() -> None:
            with pytest.raises(UploadStreamValidationError):
                await copy_document_upload(source, write_chunk=sink.write_chunk, max_bytes=SubInt(10))

        run_async(run())
        assert source.aiter_entered is False
        assert sink.call_count == 0

    @pytest.mark.parametrize("invalid_sink", [None, "not_callable", 123, []])
    def test_non_callable_sink_rejected_before_iterator_entry(self, invalid_sink: Any) -> None:
        source = TrackedAsyncIterable([b"chunk"])

        async def run() -> None:
            with pytest.raises(UploadStreamValidationError):
                await copy_document_upload(source, write_chunk=invalid_sink, max_bytes=100)

        run_async(run())
        assert source.aiter_entered is False

    @pytest.mark.parametrize("invalid_source", [None, [b"chunk"], b"chunk", "string", 123])
    def test_non_async_iterable_source_rejected(self, invalid_source: Any) -> None:
        sink = FakeStagingSink()

        async def run() -> None:
            with pytest.raises(UploadStreamValidationError):
                await copy_document_upload(invalid_source, write_chunk=sink.write_chunk, max_bytes=100)

        run_async(run())
        assert sink.call_count == 0


class TestExactCapNoForwardAndStopEarly:
    """Tests covering exact cap acceptance, no oversize forward, and immediate stop."""

    def test_exact_cap_single_chunk_succeeds(self) -> None:
        payload = b"0123456789"
        source = TrackedAsyncIterable([payload])
        sink = FakeStagingSink()

        async def run() -> None:
            receipt = await copy_document_upload(source, write_chunk=sink.write_chunk, max_bytes=10)
            assert receipt.byte_count == 10
            assert receipt.sha256_hex == hashlib.sha256(payload).hexdigest().lower()
            assert sink.call_count == 1
            assert sink.payload == payload
            assert source.yielded_count == 1

        run_async(run())

    def test_exact_cap_multiple_chunks_succeeds(self) -> None:
        chunks = [b"1234", b"56", b"7890"]
        expected_payload = b"1234567890"
        source = TrackedAsyncIterable(chunks)
        sink = FakeStagingSink()

        async def run() -> None:
            receipt = await copy_document_upload(source, write_chunk=sink.write_chunk, max_bytes=10)
            assert receipt.byte_count == 10
            assert receipt.sha256_hex == hashlib.sha256(expected_payload).hexdigest().lower()
            assert sink.call_count == 3
            assert sink.payload == expected_payload

        run_async(run())

    def test_oversize_first_chunk_never_reaches_sink_and_stops_early(self) -> None:
        source = TrackedAsyncIterable([b"0123456789X", b"should_not_fetch"])
        sink = FakeStagingSink()

        async def run() -> None:
            with pytest.raises(UploadStreamTooLargeError) as exc_info:
                await copy_document_upload(source, write_chunk=sink.write_chunk, max_bytes=10)

            assert str(exc_info.value) == UPLOAD_STREAM_TOO_LARGE_ERROR_MESSAGE
            assert sink.call_count == 0
            assert sink.chunks == []
            assert source.yielded_count == 1  # Stopped immediately, second chunk not fetched

        run_async(run())

    def test_oversize_subsequent_chunk_never_reaches_sink_and_stops_early(self) -> None:
        source = TrackedAsyncIterable([b"012345", b"67890X", b"trailing_chunk"])
        sink = FakeStagingSink()

        async def run() -> None:
            with pytest.raises(UploadStreamTooLargeError):
                await copy_document_upload(source, write_chunk=sink.write_chunk, max_bytes=10)

            assert sink.call_count == 1
            assert sink.chunks == [b"012345"]
            assert sink.total_bytes == 6
            # Second chunk exceeded remaining cap (6 + 6 > 10). It was never forwarded.
            # Trailing chunk was never fetched.
            assert source.yielded_count == 2

        run_async(run())


class TestFragmentationAndEmptyChunks:
    """Tests handling fragmentation, interspersed empty chunks, and empty bodies."""

    def test_interspersed_empty_chunks_skipped_and_valid_chunks_forwarded(self) -> None:
        chunks = [b"", b"hello", b"", b"", b" ", b"", b"world", b""]
        expected_payload = b"hello world"
        source = TrackedAsyncIterable(chunks)
        sink = FakeStagingSink()

        async def run() -> None:
            receipt = await copy_document_upload(source, write_chunk=sink.write_chunk, max_bytes=20)
            assert receipt.byte_count == 11
            assert receipt.sha256_hex == hashlib.sha256(expected_payload).hexdigest().lower()
            assert sink.call_count == 3  # b"hello", b" ", b"world"
            assert sink.chunks == [b"hello", b" ", b"world"]
            assert sink.payload == expected_payload

        run_async(run())

    def test_exact_cap_with_trailing_empty_chunk_succeeds(self) -> None:
        chunks = [b"exact_cap_10", b""]
        source = TrackedAsyncIterable(chunks)
        sink = FakeStagingSink()

        async def run() -> None:
            receipt = await copy_document_upload(source, write_chunk=sink.write_chunk, max_bytes=12)
            assert receipt.byte_count == 12
            assert sink.call_count == 1
            assert sink.payload == b"exact_cap_10"

        run_async(run())

    def test_completely_empty_stream_raises_validation_error(self) -> None:
        source = TrackedAsyncIterable([])
        sink = FakeStagingSink()

        async def run() -> None:
            with pytest.raises(UploadStreamValidationError) as exc_info:
                await copy_document_upload(source, write_chunk=sink.write_chunk, max_bytes=50)

            assert str(exc_info.value) == UPLOAD_STREAM_VALIDATION_ERROR_MESSAGE
            assert sink.call_count == 0

        run_async(run())

    def test_stream_with_only_empty_chunks_raises_validation_error(self) -> None:
        source = TrackedAsyncIterable([b"", b"", b""])
        sink = FakeStagingSink()

        async def run() -> None:
            with pytest.raises(UploadStreamValidationError) as exc_info:
                await copy_document_upload(source, write_chunk=sink.write_chunk, max_bytes=50)

            assert str(exc_info.value) == UPLOAD_STREAM_VALIDATION_ERROR_MESSAGE
            assert sink.call_count == 0

        run_async(run())


class TestChunkTypeValidation:
    """Tests strict rejection of foreign chunk types without calling sink."""

    @pytest.mark.parametrize(
        "invalid_chunk",
        [
            "string_chunk",
            bytearray(b"bytearray_chunk"),
            memoryview(b"memoryview_chunk"),
            123,
            None,
        ],
    )
    def test_foreign_chunk_type_rejected_immediately(self, invalid_chunk: Any) -> None:
        source = TrackedAsyncIterable([invalid_chunk])
        sink = FakeStagingSink()

        async def run() -> None:
            with pytest.raises(UploadStreamValidationError) as exc_info:
                await copy_document_upload(source, write_chunk=sink.write_chunk, max_bytes=100)

            assert str(exc_info.value) == UPLOAD_STREAM_VALIDATION_ERROR_MESSAGE
            assert sink.call_count == 0

        run_async(run())

    def test_bytes_subclass_rejected(self) -> None:
        class SubBytes(bytes):
            pass

        source = TrackedAsyncIterable([SubBytes(b"valid_data")])
        sink = FakeStagingSink()

        async def run() -> None:
            with pytest.raises(UploadStreamValidationError):
                await copy_document_upload(source, write_chunk=sink.write_chunk, max_bytes=100)

            assert sink.call_count == 0

        run_async(run())

    def test_foreign_chunk_after_valid_chunk_stops_stream(self) -> None:
        source = TrackedAsyncIterable([b"valid", "invalid_foreign_chunk", b"trailing"])
        sink = FakeStagingSink()

        async def run() -> None:
            with pytest.raises(UploadStreamValidationError):
                await copy_document_upload(source, write_chunk=sink.write_chunk, max_bytes=100)

            assert sink.call_count == 1
            assert sink.chunks == [b"valid"]
            assert source.yielded_count == 2

        run_async(run())


class TestDigestIdentity:
    """Tests verifying digest correctness across varying chunk fragmentations."""

    def test_digest_identity_across_fragmentations(self) -> None:
        synthetic_payload = bytes(i % 256 for i in range(1500))
        expected_sha256 = hashlib.sha256(synthetic_payload).hexdigest().lower()

        async def run() -> None:
            # Fragmentation 1: single large chunk
            sink1 = FakeStagingSink()
            receipt1 = await copy_document_upload(
                TrackedAsyncIterable([synthetic_payload]),
                write_chunk=sink1.write_chunk,
                max_bytes=2000,
            )
            assert receipt1.byte_count == 1500
            assert receipt1.sha256_hex == expected_sha256

            # Fragmentation 2: 15 chunks of 100 bytes
            chunks_100 = [synthetic_payload[i : i + 100] for i in range(0, 1500, 100)]
            sink2 = FakeStagingSink()
            receipt2 = await copy_document_upload(
                TrackedAsyncIterable(chunks_100),
                write_chunk=sink2.write_chunk,
                max_bytes=2000,
            )
            assert receipt2.byte_count == 1500
            assert receipt2.sha256_hex == expected_sha256

            # Fragmentation 3: irregular sizes with empty chunks
            irregular = [
                b"",
                synthetic_payload[:13],
                b"",
                synthetic_payload[13:512],
                synthetic_payload[512:513],
                b"",
                synthetic_payload[513:1499],
                synthetic_payload[1499:],
                b"",
            ]
            sink3 = FakeStagingSink()
            receipt3 = await copy_document_upload(
                TrackedAsyncIterable(irregular),
                write_chunk=sink3.write_chunk,
                max_bytes=2000,
            )
            assert receipt3.byte_count == 1500
            assert receipt3.sha256_hex == expected_sha256

        run_async(run())


class TestActualAsyncSequencing:
    """Tests strictly sequential awaiting of write_chunk using events with bounded waits."""

    def test_sequential_write_awaiting_coordination(self) -> None:
        async def run() -> None:
            gate1 = asyncio.Event()
            gate2 = asyncio.Event()
            started1 = asyncio.Event()
            started2 = asyncio.Event()
            events_order: list[str] = []

            async def controlled_source() -> Any:
                events_order.append("source_chunk_0")
                yield b"chunk0"
                events_order.append("source_chunk_1")
                yield b"chunk1"

            async def controlled_sink(chunk: bytes) -> None:
                if chunk == b"chunk0":
                    events_order.append("sink_start_0")
                    started1.set()
                    await gate1.wait()
                    events_order.append("sink_end_0")
                elif chunk == b"chunk1":
                    events_order.append("sink_start_1")
                    started2.set()
                    await gate2.wait()
                    events_order.append("sink_end_1")

            copy_task = asyncio.create_task(
                copy_document_upload(controlled_source(), write_chunk=controlled_sink, max_bytes=100)
            )

            try:
                await asyncio.wait_for(started1.wait(), timeout=DEFAULT_TIMEOUT)
                assert events_order == ["source_chunk_0", "sink_start_0"]
                gate1.set()
                await asyncio.wait_for(started2.wait(), timeout=DEFAULT_TIMEOUT)
                assert events_order == [
                    "source_chunk_0", "sink_start_0", "sink_end_0", "source_chunk_1", "sink_start_1"
                ]
                gate2.set()
                receipt = await asyncio.wait_for(copy_task, timeout=DEFAULT_TIMEOUT)
            finally:
                if not copy_task.done():
                    copy_task.cancel()
                    await asyncio.gather(copy_task, return_exceptions=True)

            assert receipt.byte_count == 12
            assert events_order == [
                "source_chunk_0",
                "sink_start_0",
                "sink_end_0",
                "source_chunk_1",
                "sink_start_1",
                "sink_end_1",
            ]

        run_async(run())


class TestSourceAndSinkFailuresRedacted:
    """Tests redaction of ordinary failures and mimic exceptions to UploadStreamFailure."""

    def test_source_iterator_descriptor_failure_redacted(self) -> None:
        class BrokenSource:
            @property
            def __aiter__(self):
                raise RuntimeError("PRIVATE_ITERATOR_CANARY")

        sink = FakeStagingSink()
        with pytest.raises(UploadStreamFailure) as caught:
            run_async(copy_document_upload(BrokenSource(), write_chunk=sink.write_chunk, max_bytes=100))
        assert "PRIVATE_ITERATOR_CANARY" not in "".join(traceback.format_exception(caught.value))
        assert sink.call_count == 0

    def test_missing_special_method_does_not_read_instance_attribute(self) -> None:
        class BrokenSource:
            def __getattr__(self, name):
                raise AssertionError("Instance lookup must not run")

        sink = FakeStagingSink()
        with pytest.raises(UploadStreamValidationError):
            run_async(copy_document_upload(BrokenSource(), write_chunk=sink.write_chunk, max_bytes=100))
        assert sink.call_count == 0

    def test_source_ordinary_exception_redacted(self) -> None:
        source = TrackedAsyncIterable(
            [b"valid_chunk"],
            fail_at_index=1,
            fail_with=ConnectionResetError("leak_network_secret"),
        )
        sink = FakeStagingSink()

        async def run() -> None:
            with pytest.raises(UploadStreamFailure) as exc_info:
                await copy_document_upload(source, write_chunk=sink.write_chunk, max_bytes=100)

            exc = exc_info.value
            assert str(exc) == UPLOAD_STREAM_FAILURE_MESSAGE
            assert exc.__cause__ is None
            assert "leak_network_secret" not in str(exc)
            assert "leak_network_secret" not in repr(exc)
            assert "leak_network_secret" not in str(exc.args)

        run_async(run())

    def test_source_mimic_validation_error_redacted(self) -> None:
        canary = "MIMIC_SOURCE_VALIDATION_CANARY"
        source = TrackedAsyncIterable(
            [b"valid_chunk"],
            fail_at_index=1,
            fail_with=UploadStreamValidationError(canary),
        )
        sink = FakeStagingSink()

        async def run() -> None:
            with pytest.raises(UploadStreamFailure) as exc_info:
                await copy_document_upload(source, write_chunk=sink.write_chunk, max_bytes=100)

            exc = exc_info.value
            assert type(exc) is UploadStreamFailure
            assert str(exc) == UPLOAD_STREAM_FAILURE_MESSAGE
            assert exc.__cause__ is None
            assert canary not in str(exc)

        run_async(run())

    def test_source_mimic_too_large_error_redacted(self) -> None:
        canary = "MIMIC_SOURCE_TOO_LARGE_CANARY"
        source = TrackedAsyncIterable(
            [b"valid_chunk"],
            fail_at_index=1,
            fail_with=UploadStreamTooLargeError(canary),
        )
        sink = FakeStagingSink()

        async def run() -> None:
            with pytest.raises(UploadStreamFailure) as exc_info:
                await copy_document_upload(source, write_chunk=sink.write_chunk, max_bytes=100)

            exc = exc_info.value
            assert type(exc) is UploadStreamFailure
            assert str(exc) == UPLOAD_STREAM_FAILURE_MESSAGE
            assert exc.__cause__ is None

        run_async(run())

    def test_sink_ordinary_exception_redacted(self) -> None:
        canary = "SINK_DISK_FULL_SECRET"
        source = TrackedAsyncIterable([b"chunk1"])
        sink = FakeStagingSink()
        sink.fail_with = OSError(canary)

        async def run() -> None:
            with pytest.raises(UploadStreamFailure) as exc_info:
                await copy_document_upload(source, write_chunk=sink.write_chunk, max_bytes=100)

            exc = exc_info.value
            assert str(exc) == UPLOAD_STREAM_FAILURE_MESSAGE
            assert exc.__cause__ is None
            assert canary not in str(exc)
            assert canary not in repr(exc)

        run_async(run())

    def test_sink_mimic_validation_error_redacted(self) -> None:
        canary = "MIMIC_SINK_VALIDATION_CANARY"
        source = TrackedAsyncIterable([b"chunk1"])
        sink = FakeStagingSink()
        sink.fail_with = UploadStreamValidationError(canary)

        async def run() -> None:
            with pytest.raises(UploadStreamFailure) as exc_info:
                await copy_document_upload(source, write_chunk=sink.write_chunk, max_bytes=100)

            exc = exc_info.value
            assert type(exc) is UploadStreamFailure
            assert str(exc) == UPLOAD_STREAM_FAILURE_MESSAGE
            assert exc.__cause__ is None

        run_async(run())

    def test_sink_mimic_too_large_error_redacted(self) -> None:
        canary = "MIMIC_SINK_TOO_LARGE_CANARY"
        source = TrackedAsyncIterable([b"chunk1"])
        sink = FakeStagingSink()
        sink.fail_with = UploadStreamTooLargeError(canary)

        async def run() -> None:
            with pytest.raises(UploadStreamFailure) as exc_info:
                await copy_document_upload(source, write_chunk=sink.write_chunk, max_bytes=100)

            exc = exc_info.value
            assert type(exc) is UploadStreamFailure
            assert str(exc) == UPLOAD_STREAM_FAILURE_MESSAGE
            assert exc.__cause__ is None

        run_async(run())

    def test_sink_non_awaitable_return_redacted_as_failure(self) -> None:
        source = TrackedAsyncIterable([b"chunk1"])

        def sync_sink(_chunk: bytes) -> None:
            return None

        async def run() -> None:
            with pytest.raises(UploadStreamFailure) as exc_info:
                await copy_document_upload(source, write_chunk=sync_sink, max_bytes=100)  # type: ignore[arg-type]

            assert str(exc_info.value) == UPLOAD_STREAM_FAILURE_MESSAGE
            assert exc_info.value.__cause__ is None

        run_async(run())


class TestExternalCancellation:
    """Tests propagation of external cancellation without conversion to helper errors."""

    def test_cancellation_during_sink_propagates_cleanly(self) -> None:
        async def run() -> None:
            source = TrackedAsyncIterable([b"chunk1", b"chunk2"])
            sink = FakeStagingSink()
            sink.write_started_event = asyncio.Event()
            sink.write_gate_event = asyncio.Event()  # Will hold execution in sink

            copy_task = asyncio.create_task(
                copy_document_upload(source, write_chunk=sink.write_chunk, max_bytes=100)
            )

            await asyncio.wait_for(sink.write_started_event.wait(), timeout=DEFAULT_TIMEOUT)

            copy_task.cancel()

            with pytest.raises(asyncio.CancelledError):
                await copy_task

        run_async(run())

    def test_cancellation_from_source_propagates_cleanly(self) -> None:
        source = TrackedAsyncIterable([b"chunk1"], fail_at_index=0, fail_with=asyncio.CancelledError())
        sink = FakeStagingSink()

        async def run() -> None:
            with pytest.raises(asyncio.CancelledError):
                await copy_document_upload(source, write_chunk=sink.write_chunk, max_bytes=100)

            assert sink.call_count == 0

        run_async(run())
