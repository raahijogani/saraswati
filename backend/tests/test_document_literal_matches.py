from dataclasses import FrozenInstanceError
from unittest.mock import Mock

import pytest

from saraswati_api import document_literal_matches as lookup
from saraswati_api.document_exact_quote import verify_document_quote
from saraswati_api.document_literal_matches import (
    DocumentLiteralMatches,
    DocumentQuoteSpan,
    find_document_literal_matches,
)
from saraswati_api.document_text import (
    MAX_DOCUMENT_TEXT_CHUNK_CHARS,
    DocumentTextError,
    extract_document_text,
)


def test_literal_offsets_ignore_initial_bom_but_preserve_case_and_text() -> None:
    data = "\ufeff🌿\r\n Cafe\u0301\t".encode()
    literal = " Cafe\u0301\t"
    result = find_document_literal_matches(data, literal)
    span = DocumentQuoteSpan(0, 3, 10)
    assert result == DocumentLiteralMatches((span,), False)
    assert verify_document_quote(
        extract_document_text(data)[0],
        start_char=span.start_char,
        end_char=span.end_char,
        quote=literal,
    )
    assert find_document_literal_matches(data, "🌿\r\n ") == DocumentLiteralMatches(
        (DocumentQuoteSpan(0, 0, 4),), False
    )
    for nonmatch in (" Café\t", " cafe\u0301\t", "\ufeff"):
        assert find_document_literal_matches(data, nonmatch) == DocumentLiteralMatches((), False)
    assert not hasattr(span, "text")
    with pytest.raises(FrozenInstanceError):
        span.start_char = 4
    with pytest.raises(FrozenInstanceError):
        result.truncated = True


def test_cross_boundary_match_is_ignored_and_next_span_round_trips() -> None:
    boundary = MAX_DOCUMENT_TEXT_CHUNK_CHARS
    data = ("x" * (boundary - 2) + "needle needle").encode()
    span = DocumentQuoteSpan(boundary, boundary + 5, boundary + 11)
    assert find_document_literal_matches(data, "needle", max_matches=1) == (
        DocumentLiteralMatches((span,), False)
    )
    assert verify_document_quote(
        extract_document_text(data)[1],
        start_char=span.start_char,
        end_char=span.end_char,
        quote="needle",
    )


@pytest.mark.parametrize(("data", "truncated"), [(b"aaaaa", False), (b"aaaaaa", True)])
def test_nonoverlapping_results_and_precise_truncation(data: bytes, truncated: bool) -> None:
    assert find_document_literal_matches(data, "aa", max_matches=2) == DocumentLiteralMatches(
        (DocumentQuoteSpan(0, 0, 2), DocumentQuoteSpan(0, 2, 4)), truncated
    )


def test_extra_hit_in_later_chunk_sets_truncated() -> None:
    boundary = MAX_DOCUMENT_TEXT_CHUNK_CHARS
    first = DocumentQuoteSpan(0, 0, 3)
    later = DocumentQuoteSpan(boundary, boundary, boundary + 3)
    data = b"hit" + b"x" * (boundary - 3) + b"hit"
    assert find_document_literal_matches(data, "hit", max_matches=1) == DocumentLiteralMatches(
        (first,), True
    )
    assert find_document_literal_matches(data, "hit", max_matches=2) == DocumentLiteralMatches(
        (first, later), False
    )


def test_default_and_upper_limits() -> None:
    data = b"x" * 101
    for limit, result in (
        (20, find_document_literal_matches(data, "x")),
        (100, find_document_literal_matches(data, "x", max_matches=100)),
    ):
        assert result == DocumentLiteralMatches(
            tuple(DocumentQuoteSpan(0, i, i + 1) for i in range(limit)), True
        )
    literal = "雪" * 256
    assert find_document_literal_matches(literal.encode(), literal) == DocumentLiteralMatches(
        (DocumentQuoteSpan(0, 0, 256),), False
    )


@pytest.mark.parametrize(
    ("literal", "limit"),
    [
        (b"x", 1), ("", 1), ("x" * 257, 1), ("\t\n\r\u3000", 1),
        ("x\x00", 1), ("x\x0b", 1), ("x\x0c", 1), ("x\x1f", 1),
        ("x\x7f", 1), ("x\ud800", 1), ("x\udfff", 1),
        ("x", True), ("x", 0), ("x", 101), ("x", 1.0), ("x", "1"),
    ],
)
def test_invalid_args_do_not_extract(literal: object, limit: object, monkeypatch) -> None:
    extract = Mock(side_effect=AssertionError("must not extract"))
    monkeypatch.setattr(lookup, "extract_document_text", extract)
    with pytest.raises(ValueError) as caught:
        find_document_literal_matches(b"not inspected", literal, max_matches=limit)
    assert type(caught.value) is ValueError
    assert caught.value.args == ("Invalid document lookup",)
    assert caught.value.__context__ is None
    extract.assert_not_called()


def test_builtin_subclasses_are_not_inspected() -> None:
    class HostileStr(str):
        def __len__(self):
            pytest.fail("inspected str subclass")

    class HostileInt(int):
        def __lt__(self, other):
            pytest.fail("compared int subclass")

        __gt__ = __lt__

    for literal, limit in ((HostileStr("x"), 1), ("x", HostileInt(1))):
        with pytest.raises(ValueError, match="^Invalid document lookup$"):
            find_document_literal_matches(b"\xff", literal, max_matches=limit)


def test_extractor_is_called_once_and_error_is_preserved(monkeypatch) -> None:
    data = b"\xff"
    with pytest.raises(DocumentTextError) as original:
        extract_document_text(data)
    error = original.value
    extract = Mock(side_effect=error)
    monkeypatch.setattr(lookup, "extract_document_text", extract)
    with pytest.raises(DocumentTextError) as caught:
        find_document_literal_matches(data, "x")
    extract.assert_called_once_with(data)
    assert caught.value is error
