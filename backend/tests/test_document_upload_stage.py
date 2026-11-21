import asyncio
from dataclasses import FrozenInstanceError
from hashlib import sha256

import pytest

from saraswati_api.document_media_type import DocumentMediaTypeError
from saraswati_api.document_upload_admission import DocumentUploadDeclarationError
from saraswati_api.document_upload_stage import UploadLengthMismatchError, stage_document_upload
from saraswati_api.document_upload_stream import (
    UploadStreamFailure,
    UploadStreamTooLargeError,
    UploadStreamValidationError,
)


@pytest.mark.parametrize(
    "types, lengths, error",
    [
        ((), (), DocumentMediaTypeError),
        ((b"text/plain",), (b"00",), DocumentUploadDeclarationError),
        ((b"text/plain",), (b"11",), UploadStreamTooLargeError),
    ],
)
def test_rejects_declaration_before_io(types, lengths, error):
    class UnusedSource:
        def __aiter__(self):
            pytest.fail("opened the source before admission")

    async def write(_chunk):
        pytest.fail("wrote before admission")

    with pytest.raises(error):
        asyncio.run(stage_document_upload(
            UnusedSource(), write_chunk=write, content_types=types, content_lengths=lengths, max_bytes=10,
        ))


def stage(chunks, lengths, writes, *, max_bytes=10):
    async def read():
        for chunk in chunks:
            yield chunk

    async def write(chunk):
        writes.append(chunk)

    return asyncio.run(stage_document_upload(
        read(), write_chunk=write, content_types=(b"text/plain; charset=UTF-8",),
        content_lengths=lengths, max_bytes=max_bytes,
    ))


@pytest.mark.parametrize("lengths, declared", [((), None), ((b"3",), 3)])
def test_returns_declaration_and_receipt(lengths, declared):
    writes = []
    result = stage([b"a", b"", b"bc"], lengths, writes, max_bytes=3)
    assert writes == [b"a", b"bc"]
    assert result.declaration.media_type == "text/plain"
    assert result.declaration.content_length == declared
    assert result.receipt.byte_count == 3
    assert result.receipt.sha256_hex == sha256(b"abc").hexdigest()
    with pytest.raises(FrozenInstanceError):
        result.receipt = None


@pytest.mark.parametrize("length", [b"0", b"2", b"4"])
def test_length_mismatch_after_private_writes(length):
    writes = []
    with pytest.raises(UploadLengthMismatchError) as error:
        stage([b"a", b"bc"], (length,), writes)
    assert error.value.args == ("Document upload length does not match declaration",)
    assert writes == [b"a", b"bc"]


def test_independent_byte_cap_rejects_overflowing_chunk_even_if_underdeclared():
    writes = []
    with pytest.raises(UploadStreamTooLargeError):
        stage([b"a", b"bc", b"overflow"], (b"1",), writes)
    assert writes == [b"a", b"bc"]


@pytest.mark.parametrize("chunks", [[], [b""], [123]])
def test_zero_declaration_does_not_hide_stream_validation_failure(chunks):
    writes = []
    with pytest.raises(UploadStreamValidationError):
        stage(chunks, (b"0",), writes)
    assert writes == []


def test_source_failure_stays_a_stream_failure():
    async def read():
        yield b"part"
        raise OSError("private source error")

    async def write(_chunk):
        pass

    with pytest.raises(UploadStreamFailure, match="^Document upload unavailable$"):
        asyncio.run(stage_document_upload(
            read(), write_chunk=write, content_types=(b"text/plain",), content_lengths=(b"6",), max_bytes=10,
        ))


def test_cancellation_is_inline_and_stops_copying():
    async def run():
        entered = asyncio.Event()
        exited = asyncio.Event()

        async def read():
            yield b"a"
            pytest.fail("continued reading after cancellation")

        async def write(_chunk):
            assert asyncio.current_task() is task
            entered.set()
            try:
                await asyncio.Future()
            finally:
                exited.set()

        task = asyncio.create_task(stage_document_upload(
            read(), write_chunk=write, content_types=(b"text/plain",), content_lengths=(b"1",), max_bytes=10,
        ))
        try:
            await asyncio.wait_for(entered.wait(), timeout=5)
        finally:
            task.cancel("cancel staging")
            with pytest.raises(asyncio.CancelledError, match="cancel staging"):
                await task
        assert exited.is_set()

    asyncio.run(run())
