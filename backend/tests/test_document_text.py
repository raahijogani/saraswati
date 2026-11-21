"""Bounded, lossless text decoding without executing document content."""

from __future__ import annotations

from dataclasses import FrozenInstanceError
import traceback

import pytest

from saraswati_api.document_text import (
    MAX_DOCUMENT_TEXT_BYTES,
    MAX_DOCUMENT_TEXT_CHUNK_CHARS,
    DocumentTextChunk,
    DocumentTextError,
    decode_document_text,
    extract_document_text,
)

_BOM = b"\xef\xbb\xbf"


@pytest.mark.parametrize("prefix", [b"", _BOM])
def test_preserves_content_except_single_leading_bom(prefix: bytes) -> None:
    text = (
        " \t# Café, 日本語, 🌟\r\n"
        "<script>example()</script>\n[reference]: https://example.test\r"
        "Retain \ufeff, \u0080, and \u200b. "
    )
    assert decode_document_text(prefix + text.encode("utf-8")) == text


def test_preserves_second_leading_bom() -> None:
    assert decode_document_text(_BOM + _BOM + b"text") == "\ufefftext"


@pytest.mark.parametrize("prefix", [b"", _BOM])
def test_byte_limit_counts_bom_and_multibyte_content(prefix: bytes) -> None:
    limit = MAX_DOCUMENT_TEXT_BYTES
    assert limit == 1_048_576
    repeat, padding = divmod(limit - len(prefix), 4)
    text = "🌟" * repeat + "a" * padding
    data = prefix + text.encode("utf-8")
    assert len(data) == limit
    assert decode_document_text(data) == text
    with pytest.raises(DocumentTextError):
        decode_document_text(data + b"x")


@pytest.mark.parametrize("data", [b"", _BOM, b" \r\n\t", _BOM + "\u3000\u00a0\u2028".encode()])
def test_rejects_empty_or_whitespace(data: bytes) -> None:
    with pytest.raises(DocumentTextError):
        decode_document_text(data)


@pytest.mark.parametrize("point", [*range(9), 11, 12, *range(14, 32), 127])
def test_rejects_exact_forbidden_controls(point: int) -> None:
    with pytest.raises(DocumentTextError):
        decode_document_text(b"before" + bytes([point]) + b"after")


@pytest.mark.parametrize("bad", [b"\xff", b"\xc0\xaf", b"\xe2\x82", b"\xed\xa0\x80"])
def test_rejects_malformed_utf8_without_attaching_input_or_codec_error(bad: bytes) -> None:
    canary = b"PRIVATE_DOCUMENT_CANARY"
    with pytest.raises(DocumentTextError) as exc:
        decode_document_text(canary + bad)
    err = exc.value
    assert isinstance(err, ValueError)
    assert err.args == ("Invalid document text",)
    assert err.__cause__ is None and err.__context__ is None
    rendered = "".join(traceback.format_exception(err))
    assert canary.decode() not in rendered + repr(err)
    assert "UnicodeDecodeError" not in rendered


@pytest.mark.parametrize("data", ["text", bytearray(b"text"), memoryview(b"text"), None, True])
def test_rejects_non_bytes(data: object) -> None:
    with pytest.raises(DocumentTextError):
        decode_document_text(data)  # type: ignore[arg-type]


def test_rejects_bytes_subclass_before_reading_it() -> None:
    class HostileBytes(bytes):
        def __getattribute__(self, name: str) -> object:
            raise AssertionError("Unexpected attribute lookup")

        def __len__(self) -> int:
            raise AssertionError("Unexpected length lookup")

    with pytest.raises(DocumentTextError):
        decode_document_text(HostileBytes(b"text"))


def test_chunk_dataclass_shape_and_immutability() -> None:
    (chunk,) = extract_document_text(b"hello")
    assert not hasattr(chunk, "__dict__")
    with pytest.raises(FrozenInstanceError):
        chunk.text = "world"  # type: ignore[misc]


@pytest.mark.parametrize("prefix", [b"", _BOM])
def test_extract_one_chunk_and_bom_handling(prefix: bytes) -> None:
    content = "Hello, world! 🌟"
    chunks = extract_document_text(prefix + content.encode("utf-8"))
    assert isinstance(chunks, tuple)
    assert chunks == (
        DocumentTextChunk(start_char=0, end_char=len(content), text=content),
    )


def test_extract_preserves_second_leading_bom() -> None:
    chunks = extract_document_text(_BOM + _BOM + b"text")
    assert chunks == (
        DocumentTextChunk(start_char=0, end_char=5, text="\ufefftext"),
    )


def test_extract_exact_boundary_and_boundary_plus_one() -> None:
    exact_text = "x" * MAX_DOCUMENT_TEXT_CHUNK_CHARS
    exact_chunks = extract_document_text(exact_text.encode("utf-8"))
    assert exact_chunks == (
        DocumentTextChunk(
            start_char=0,
            end_char=MAX_DOCUMENT_TEXT_CHUNK_CHARS,
            text=exact_text,
        ),
    )

    plus_one_text = exact_text + "y"
    plus_one_chunks = extract_document_text(plus_one_text.encode("utf-8"))
    assert plus_one_chunks == (
        DocumentTextChunk(
            start_char=0,
            end_char=MAX_DOCUMENT_TEXT_CHUNK_CHARS,
            text=exact_text,
        ),
        DocumentTextChunk(
            start_char=MAX_DOCUMENT_TEXT_CHUNK_CHARS,
            end_char=MAX_DOCUMENT_TEXT_CHUNK_CHARS + 1,
            text="y",
        ),
    )


def test_extract_multibyte_slicing_with_whitespace_window() -> None:
    part0 = "🌟" * (MAX_DOCUMENT_TEXT_CHUNK_CHARS - 1) + "\r"
    part1 = "\n" + " " * (MAX_DOCUMENT_TEXT_CHUNK_CHARS - 1)
    part2 = "日本語\u0301"
    full_text = part0 + part1 + part2

    chunks = extract_document_text(full_text.encode("utf-8"))
    assert len(chunks) == 3

    assert chunks[0] == DocumentTextChunk(
        start_char=0,
        end_char=MAX_DOCUMENT_TEXT_CHUNK_CHARS,
        text=part0,
    )
    assert chunks[1] == DocumentTextChunk(
        start_char=MAX_DOCUMENT_TEXT_CHUNK_CHARS,
        end_char=MAX_DOCUMENT_TEXT_CHUNK_CHARS * 2,
        text=part1,
    )
    assert chunks[2] == DocumentTextChunk(
        start_char=MAX_DOCUMENT_TEXT_CHUNK_CHARS * 2,
        end_char=len(full_text),
        text=part2,
    )


@pytest.mark.parametrize("use_multibyte", [False, True])
def test_extract_reconstruction_and_offset_invariants_at_max_input(
    use_multibyte: bool,
) -> None:
    limit = MAX_DOCUMENT_TEXT_BYTES
    if use_multibyte:
        repeat, padding = divmod(limit - len(_BOM), 4)
        text = "🌟" * repeat + "a" * padding
        data = _BOM + text.encode("utf-8")
    else:
        text = "a" * limit
        data = text.encode("utf-8")

    assert len(data) == limit
    chunks = extract_document_text(data)

    assert isinstance(chunks, tuple)
    assert 1 <= len(chunks) <= 256
    if not use_multibyte:
        assert len(chunks) == 256

    assert chunks[0].start_char == 0
    assert chunks[-1].end_char == len(text)
    assert "".join(c.text for c in chunks) == text

    expected_start = 0
    for chunk in chunks:
        assert chunk.start_char == expected_start
        assert chunk.end_char == expected_start + len(chunk.text)
        assert chunk.text == text[chunk.start_char : chunk.end_char]
        assert 1 <= len(chunk.text) <= MAX_DOCUMENT_TEXT_CHUNK_CHARS
        expected_start = chunk.end_char

    with pytest.raises(DocumentTextError):
        extract_document_text(data + b"x")


def test_extract_preserves_decoder_error_without_attaching_raw_bytes() -> None:
    canary = b"PRIVATE_EXTRACT_CANARY"
    with pytest.raises(DocumentTextError, match="^Invalid document text$") as exc:
        extract_document_text(canary + b"\xff")
    err = exc.value
    assert err.__cause__ is None and err.__context__ is None
    assert canary.decode() not in "".join(traceback.format_exception(err)) + repr(err)
