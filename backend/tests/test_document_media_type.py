"""Admission checks for one declared document Content-Type value."""

import pytest

from saraswati_api.document_media_type import DocumentMediaTypeError, normalize_document_media_type


@pytest.mark.parametrize("value, expected", [
    ("application/pdf", "application/pdf"),
    ("  \tAPPLICATION/PDF\t", "application/pdf"),
    ("text/plain", "text/plain"),
    ("text/markdown", "text/markdown"),
    (" TeXt/PLAIN\t ; cHaRsEt\t= UTF-8 \t", "text/plain"),
    (' TeXt/MARKDOWN; CHARSET="UtF-8"\t', "text/markdown"),
])
def test_canonical_declared_media_type(value, expected):
    result = normalize_document_media_type(value)
    assert type(result) is str
    assert result == expected


def test_raw_length_is_bounded_before_matching_or_whitespace_removal():
    padded = 'text/plain; charset="utf-8"'.ljust(128)
    assert normalize_document_media_type(padded) == "text/plain"
    with pytest.raises(DocumentMediaTypeError, match="^Unsupported document media type$"):
        normalize_document_media_type(padded + " ")


@pytest.mark.parametrize("value", [
    "", " \t", "missing/private-value", "application/octet-stream", "text/*", "text/x-markdown",
    "application/pdf; charset=utf-8", "text/plain; charset=utf16", "text/plain; format=flowed",
    "text/plain; charset=utf-8; charset=utf-8", "text/plain; charset=utf-8; format=flowed",
    "text/plain;", 'text/plain; charset="utf-8', "text/plain; charset='utf-8'",
    "text/plain, text/markdown", "text/plain\r\n", "text/plain\0", "text/plain\v",
    "\u00a0text/plain", "text/mar\u212adown", "text/pla\u0131n", "text/plain; char\u017fet=utf-8",
    None, b"application/pdf", 42, ["text/plain"],
])
def test_rejects_unsupported_or_ambiguous_values_without_echoing_input(value):
    with pytest.raises(DocumentMediaTypeError) as error:
        normalize_document_media_type(value)
    assert error.value.args == ("Unsupported document media type",)
    assert error.value.__cause__ is error.value.__context__ is None


def test_rejects_a_str_subclass_without_inspecting_it():
    class ForeignString(str):
        def __len__(self):
            raise AssertionError("length accessed")

        def __str__(self):
            raise AssertionError("converted to string")

        def __repr__(self):
            raise AssertionError("represented")

    with pytest.raises(DocumentMediaTypeError, match="^Unsupported document media type$"):
        normalize_document_media_type(ForeignString("text/plain"))
