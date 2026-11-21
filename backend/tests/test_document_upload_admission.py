from dataclasses import FrozenInstanceError

import pytest

from saraswati_api import document_upload_admission as admission
from saraswati_api.document_media_type import DocumentMediaTypeError
from saraswati_api.document_upload_admission import (
    DocumentUploadDeclaration,
    DocumentUploadDeclarationError,
    admit_document_upload,
)
from saraswati_api.document_upload_stream import UploadStreamTooLargeError

_MAX = 9_223_372_036_854_775_807
_LENGTH_ERROR = "Invalid document upload declaration"
_TYPE_ERROR = "Unsupported document media type"


class _BytesSubclass(bytes):
    def __len__(self):
        pytest.fail("called subclass length")

    def decode(self, *args, **kwargs):
        pytest.fail("called subclass decode")


class _TupleSubclass(tuple):
    def __len__(self):
        pytest.fail("called subclass length")


class _IntSubclass(int):
    def __ge__(self, other):
        pytest.fail("called subclass comparison")


@pytest.mark.parametrize(
    "content_type, lengths, max_bytes, expected",
    [
        (b"APPLICATION/PDF", (), 100, DocumentUploadDeclaration("application/pdf", None)),
        (b' Text/PLAIN; Charset="utf-8"\t', (b"0",), 1, DocumentUploadDeclaration("text/plain", 0)),
        (b"text/markdown; charset=UTF-8", (b"100",), 100, DocumentUploadDeclaration("text/markdown", 100)),
        (b"text/plain" + b" " * 118, (str(_MAX).encode(),), _MAX, DocumentUploadDeclaration("text/plain", _MAX)),
    ],
)
def test_admits_exact_bounds_and_returns_immutable_declaration(content_type, lengths, max_bytes, expected):
    result = admit_document_upload(content_types=(content_type,), content_lengths=lengths, max_bytes=max_bytes)
    assert result == expected
    assert not hasattr(result, "__dict__")
    with pytest.raises(FrozenInstanceError):
        result.content_length = 123


@pytest.mark.parametrize("cap, length", [(100, b"101"), (_MAX, b"9223372036854775808")])
def test_valid_over_cap_declaration_has_typed_error(cap, length):
    with pytest.raises(UploadStreamTooLargeError):
        admit_document_upload(content_types=(b"text/plain",), content_lengths=(length,), max_bytes=cap)


@pytest.mark.parametrize(
    "types",
    [(), (b"text/plain", b"text/plain"), (b"text/plain" + b" " * 119,),
     (b"text/\xff-private-canary",), (b"text/plain, text/markdown",),
     (b"image/png",), ("text/plain",), (_BytesSubclass(b"text/plain"),)],
)
def test_type_errors_are_constant_and_have_no_decode_context(types):
    with pytest.raises(DocumentMediaTypeError) as error:
        admit_document_upload(content_types=types, content_lengths=(), max_bytes=100)
    assert error.value.args == (_TYPE_ERROR,)
    assert error.value.__context__ is None
    assert error.value.__cause__ is None


@pytest.mark.parametrize(
    "lengths",
    [(b"10", b"10"), (b"",), (b"00",), (b"+1",), (b"-1",), (b" 1",),
     (b"1\r\n",), (b"1\x00",), (b"1,1",), (b"1\xff",), (b"1" * 20,),
     ("1",), (_BytesSubclass(b"1"),)],
)
def test_invalid_lengths_are_not_parsed(lengths):
    with pytest.raises(DocumentUploadDeclarationError, match=f"^{_LENGTH_ERROR}$"):
        admit_document_upload(content_types=(b"text/plain",), content_lengths=lengths, max_bytes=_MAX)


@pytest.mark.parametrize("types, lengths", [([b"text/plain"], ()), ((b"text/plain",), []),
    (_TupleSubclass((b"text/plain",)), ()), ((b"text/plain",), _TupleSubclass(()))])
def test_rejects_inexact_header_containers(types, lengths):
    with pytest.raises(DocumentUploadDeclarationError, match=f"^{_LENGTH_ERROR}$"):
        admit_document_upload(content_types=types, content_lengths=lengths, max_bytes=100)


@pytest.mark.parametrize("cap", [0, -1, True, "100", _MAX + 1, _IntSubclass(100)])
def test_invalid_config_precedes_header_validation(cap):
    with pytest.raises(ValueError, match="^Invalid document upload limit$") as error:
        admit_document_upload(content_types=object(), content_lengths=object(), max_bytes=cap)
    assert type(error.value) is ValueError


def test_occurrence_counts_precede_content_type_normalization(monkeypatch):
    def unexpected(value):
        pytest.fail("normalized type before validating counts")

    monkeypatch.setattr(admission, "normalize_document_media_type", unexpected)
    with pytest.raises(DocumentUploadDeclarationError, match=f"^{_LENGTH_ERROR}$"):
        admit_document_upload(content_types=(b"text/plain",), content_lengths=(b"1", b"1"), max_bytes=100)
    with pytest.raises(DocumentMediaTypeError, match=f"^{_TYPE_ERROR}$"):
        admit_document_upload(content_types=(), content_lengths=(b"1", b"1"), max_bytes=100)
