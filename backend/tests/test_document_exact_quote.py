import pytest

from saraswati_api.document_exact_quote import verify_document_quote
from saraswati_api.document_text import (
    MAX_DOCUMENT_TEXT_BYTES,
    MAX_DOCUMENT_TEXT_CHUNK_CHARS,
    DocumentTextChunk,
    extract_document_text,
)


def test_extracted_offsets_are_bom_stripped_literal_code_points():
    (chunk,) = extract_document_text("\ufeffHeader\r\n🌟 e\u0301".encode("utf-8"))
    assert verify_document_quote(chunk, start_char=0, end_char=8, quote="Header\r\n")
    assert verify_document_quote(chunk, start_char=8, end_char=12, quote="🌟 e\u0301")
    assert not verify_document_quote(chunk, start_char=0, end_char=8, quote="header\r\n")
    assert not verify_document_quote(chunk, start_char=0, end_char=7, quote="Header\n")
    assert not verify_document_quote(chunk, start_char=10, end_char=11, quote="é")
    assert not verify_document_quote(chunk, start_char=6, end_char=8, quote="\r\n")


def test_extracted_chunk_boundary_and_nonzero_base():
    boundary = MAX_DOCUMENT_TEXT_CHUNK_CHARS
    left, right = extract_document_text(("a" * (boundary - 1) + "XY").encode())
    assert verify_document_quote(left, start_char=boundary - 1, end_char=boundary, quote="X")
    assert verify_document_quote(right, start_char=boundary, end_char=boundary + 1, quote="Y")
    for chunk in (left, right):
        assert not verify_document_quote(chunk, start_char=boundary - 1, end_char=boundary + 1, quote="XY")


def test_no_search_for_same_quote_at_other_positions():
    chunk = DocumentTextChunk(20, 31, "one two one")
    assert verify_document_quote(chunk, start_char=20, end_char=23, quote="one")
    assert verify_document_quote(chunk, start_char=28, end_char=31, quote="one")
    assert not verify_document_quote(chunk, start_char=24, end_char=27, quote="one")


class _OtherInt(int):
    def __lt__(self, other):
        pytest.fail("untrusted integer subclass was inspected")


class _OtherString(str):
    def __len__(self):
        pytest.fail("untrusted string subclass was inspected")


class _OtherChunk(DocumentTextChunk):
    def __getattribute__(self, name):
        pytest.fail("untrusted chunk subclass was inspected")


@pytest.mark.parametrize(
    ("start", "end", "quote"),
    [
        (True, 2, "b"), (0, True, "a"),
        pytest.param(_OtherInt(0), 1, "a", id="start-subclass"),
        pytest.param(0, _OtherInt(1), "a", id="end-subclass"),
        pytest.param(0, 1, _OtherString("a"), id="quote-subclass"), (0, 1, b"a"),
        ("0", 1, "a"), (0, "1", "a"),
        (-1, 1, " a"), (0, 3, "abc"), (1, 0, "a"), (0, 0, ""),
        (10**100, 10**100 + 1, "a"), (0, 10**100, "a"),
        (0, 1, " " * 100_000),
    ],
)
def test_rejects_invalid_candidates(start, end, quote):
    assert not verify_document_quote(DocumentTextChunk(0, 2, "ab"), start_char=start, end_char=end, quote=quote)


@pytest.mark.parametrize("text", ["\u3000", "\t", " "])
def test_rejects_exact_whitespace_slice(text):
    assert not verify_document_quote(DocumentTextChunk(0, 2, "a" + text), start_char=1, end_char=2, quote=text)


@pytest.mark.parametrize(
    ("chunk", "start"),
    [
        (None, 0),
        pytest.param(_OtherChunk(0, 1, "a"), 0, id="chunk-subclass"),
        pytest.param(object.__new__(DocumentTextChunk), 0, id="uninitialized-chunk"),
        (DocumentTextChunk(-1, 1, "ba"), 0),
        (DocumentTextChunk(1, 0, "a"), 0),
        (DocumentTextChunk(0, 0, ""), 0),
        (DocumentTextChunk(MAX_DOCUMENT_TEXT_BYTES, MAX_DOCUMENT_TEXT_BYTES + 1, "a"), MAX_DOCUMENT_TEXT_BYTES),
        (DocumentTextChunk(0, 2, "a"), 0),
        (DocumentTextChunk(0, MAX_DOCUMENT_TEXT_CHUNK_CHARS + 1, "a" * (MAX_DOCUMENT_TEXT_CHUNK_CHARS + 1)), 0),
        (DocumentTextChunk(False, 1, "a"), 0),
        (DocumentTextChunk(0, True, "a"), 0),
        pytest.param(DocumentTextChunk(0, 1, _OtherString("a")), 0, id="text-subclass"),
    ],
)
def test_rejects_invalid_chunks(chunk, start):
    assert not verify_document_quote(chunk, start_char=start, end_char=start + 1, quote="a")
