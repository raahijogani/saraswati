"""Bounded, lossless text decoding without executing document content."""

from __future__ import annotations

import traceback

import pytest

from saraswati_api.document_text import (
    MAX_DOCUMENT_TEXT_BYTES,
    DocumentTextError,
    decode_document_text,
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
