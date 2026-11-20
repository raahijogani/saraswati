"""Unit tests for the pure graph page cursor codec.

Verifies:
- Public API exports, ValueError inheritance, and constant error messages.
- Module docstring contract: opaque, keyset positions, owner-scoped queries.
- Fixed golden vectors from independent stdlib calculations and known bytes.
- Round-trip encoding and decoding across nil, max, and ordinary UUIDs.
- Strict type rejection for encode (exact uuid.UUID only, rejecting subclasses).
- Strict type rejection for decode (exact builtin str only, rejecting subclasses).
- Exact length (25 chars) and prefix ('v1.') enforcement before scanning/parsing.
- Strict base64url charset rejection for padding, standard base64, whitespace, NUL.
- Noncanonical trailing pad bits rejected with independent proof of lax decoding.
- Hostile exceptions and metadata redacted; causes suppressed via from None.
- Length bounds prevent regex and decode dispatch using monkeypatching.
- BaseException (e.g., KeyboardInterrupt) is not caught.
"""

from __future__ import annotations

import base64
import traceback
from unittest.mock import MagicMock
from uuid import UUID

import pytest

import saraswati_api.graph_cursors as graph_cursors_mod
from saraswati_api.graph_cursors import (
    GRAPH_CURSOR_ERROR_MESSAGE,
    GraphCursorError,
    decode_graph_cursor,
    encode_graph_cursor,
)


class SubUUID(UUID):
    """Subclass of UUID to verify exact type checks."""


class SubStr(str):
    """Subclass of str to verify exact type checks."""


# Fixed deterministic UUID vectors
_NIL_UUID = UUID("00000000-0000-0000-0000-000000000000")
_MAX_UUID = UUID("ffffffff-ffff-ffff-ffff-ffffffffffff")
_DNS_UUID = UUID("6ba7b810-9dad-11d1-80b4-00c04fd430c8")
_SEQ_UUID = UUID("01234567-89ab-cdef-0123-456789abcdef")
_ALT_UUID = UUID("aa55aa55-aa55-aa55-aa55-aa55aa55aa55")

_GOLDEN_VECTORS: list[tuple[UUID, str]] = [
    (_NIL_UUID, "v1.AAAAAAAAAAAAAAAAAAAAAA"),
    (_MAX_UUID, "v1._____________________w"),
    (_DNS_UUID, "v1.a6e4EJ2tEdGAtADAT9QwyA"),
    (_SEQ_UUID, "v1.ASNFZ4mrze8BI0VniavN7w"),
    (_ALT_UUID, "v1.qlWqVapVqlWqVapVqlWqVQ"),
]


# =============================================================================
# 1. API Shape, Interface, and Docstring Contract
# =============================================================================


def test_public_api_exports_and_types() -> None:
    """Verify exact public exports and class inheritance."""
    assert sorted(graph_cursors_mod.__all__) == sorted(
        ["GraphCursorError", "decode_graph_cursor", "encode_graph_cursor"]
    )
    assert issubclass(GraphCursorError, ValueError)
    assert issubclass(GraphCursorError, Exception)


def test_module_docstring_contract() -> None:
    """Verify module docstring documents security and ownership boundaries."""
    doc = graph_cursors_mod.__doc__
    assert doc is not None
    normalized_doc = " ".join(doc.split())
    assert "opaque" in normalized_doc
    assert "reversible keyset positions" in normalized_doc
    assert "secrets" in normalized_doc
    assert "authorization" in normalized_doc
    assert "signatures" in normalized_doc
    assert "owner-scoped" in normalized_doc


# =============================================================================
# 2. Fixed Golden Vectors and Round-Trip Determinism
# =============================================================================


@pytest.mark.parametrize(("uuid_val", "expected_cursor"), _GOLDEN_VECTORS)
def test_fixed_golden_vectors_encode(uuid_val: UUID, expected_cursor: str) -> None:
    """Verify encoding produces exact golden cursor strings from known bytes."""
    independent_b64 = (
        base64.urlsafe_b64encode(uuid_val.bytes).rstrip(b"=").decode("ascii")
    )
    assert f"v1.{independent_b64}" == expected_cursor

    assert encode_graph_cursor(uuid_val) == expected_cursor


@pytest.mark.parametrize(("expected_uuid", "cursor_str"), _GOLDEN_VECTORS)
def test_fixed_golden_vectors_decode(expected_uuid: UUID, cursor_str: str) -> None:
    """Verify decoding matches known UUID instances and exact lexical representations."""
    decoded = decode_graph_cursor(cursor_str)
    assert type(decoded) is UUID
    assert decoded == expected_uuid
    assert str(decoded) == str(expected_uuid)
    assert decoded.bytes == expected_uuid.bytes


@pytest.mark.parametrize(("uuid_val", "_cursor"), _GOLDEN_VECTORS)
def test_round_trip_preserves_lexical_value(uuid_val: UUID, _cursor: str) -> None:
    """Verify lossless round-trip for nil, max, and ordinary UUIDs."""
    cursor = encode_graph_cursor(uuid_val)
    decoded = decode_graph_cursor(cursor)
    assert decoded == uuid_val
    assert str(decoded) == str(uuid_val)
    assert encode_graph_cursor(decoded) == cursor


# =============================================================================
# 3. Strict Type Validation and Subclass Rejection
# =============================================================================


@pytest.mark.parametrize(
    "invalid_input",
    [
        None,
        False,
        True,
        12345,
        b"\x00" * 16,
        "00000000-0000-0000-0000-000000000000",
        [_NIL_UUID],
        SubUUID(int=0),
    ],
)
def test_encode_rejects_invalid_types_and_subclasses(invalid_input: object) -> None:
    """Verify encode accepts only exact uuid.UUID and rejects subclasses or non-UUIDs."""
    with pytest.raises(GraphCursorError) as exc_info:
        encode_graph_cursor(invalid_input)  # type: ignore[arg-type]

    err = exc_info.value
    assert str(err) == GRAPH_CURSOR_ERROR_MESSAGE
    assert err.__cause__ is None
    assert err.__suppress_context__ is True


@pytest.mark.parametrize(
    "invalid_cursor",
    [
        None,
        False,
        True,
        12345,
        b"v1.AAAAAAAAAAAAAAAAAAAAAA",
        _NIL_UUID,
        ["v1.AAAAAAAAAAAAAAAAAAAAAA"],
        SubStr("v1.AAAAAAAAAAAAAAAAAAAAAA"),
    ],
)
def test_decode_rejects_invalid_types_and_subclasses(invalid_cursor: object) -> None:
    """Verify decode accepts only exact builtin str and rejects subclasses or other types."""
    with pytest.raises(GraphCursorError) as exc_info:
        decode_graph_cursor(invalid_cursor)  # type: ignore[arg-type]

    err = exc_info.value
    assert str(err) == GRAPH_CURSOR_ERROR_MESSAGE
    assert err.__cause__ is None
    assert err.__suppress_context__ is True


def test_subclasses_with_raising_overrides_rejected() -> None:
    """Verify subclasses with raising overrides are rejected strictly by type checks."""
    class RaisingUUID(UUID):
        @property
        def bytes(self) -> bytes:
            raise RuntimeError("Hostile UUID bytes access")

    with pytest.raises(GraphCursorError) as exc_info:
        encode_graph_cursor(RaisingUUID(int=0))  # type: ignore[arg-type]

    err = exc_info.value
    assert str(err) == GRAPH_CURSOR_ERROR_MESSAGE
    assert err.__cause__ is None
    assert err.__suppress_context__ is True

    class RaisingStr(str):
        def __len__(self) -> int:
            raise RuntimeError("Hostile str len access")

    with pytest.raises(GraphCursorError) as exc_info2:
        decode_graph_cursor(RaisingStr("v1.AAAAAAAAAAAAAAAAAAAAAA"))  # type: ignore[arg-type]

    err2 = exc_info2.value
    assert str(err2) == GRAPH_CURSOR_ERROR_MESSAGE
    assert err2.__cause__ is None
    assert err2.__suppress_context__ is True


# =============================================================================
# 4. Strict Syntax, Version, Prefix, and Alphabet Rejection
# =============================================================================


@pytest.mark.parametrize(
    ("invalid_cursor", "description"),
    [
        # Wrong version or prefix
        ("v2.AAAAAAAAAAAAAAAAAAAAAA", "unsupported version v2"),
        ("v0.AAAAAAAAAAAAAAAAAAAAAA", "unsupported version v0"),
        ("v1_AAAAAAAAAAAAAAAAAAAAAA", "underscore instead of dot"),
        ("V1.AAAAAAAAAAAAAAAAAAAAAA", "uppercase version prefix"),
        ("1.AAAAAAAAAAAAAAAAAAAAAAA", "missing v in prefix"),
        ("v1:AAAAAAAAAAAAAAAAAAAAAA", "colon instead of dot"),
        ("v1/AAAAAAAAAAAAAAAAAAAAAA", "slash instead of dot"),
        ("abcAAAAAAAAAAAAAAAAAAAAAA", "unrelated prefix"),
        # Wrong length
        ("", "empty string"),
        ("v1.", "prefix only"),
        ("v1.A", "length 4"),
        ("v1.AAAAAAAAAAAAAAAAAAAAA", "length 24 (one char short)"),
        ("v1.AAAAAAAAAAAAAAAAAAAAAAA", "length 26 (one char extra)"),
        ("v1." + "A" * 97, "length 100"),
        ("A" * 25, "missing prefix but length 25"),
        # Standard base64 characters (not urlsafe)
        ("v1.AAAAAAAAAAAAAAAAAAA+AA", "plus char instead of urlsafe"),
        ("v1.AAAAAAAAAAAAAAAAAAA/AA", "slash char instead of urlsafe"),
        ("v1." + "+" * 22, "all plus suffix"),
        ("v1." + "/" * 22, "all slash suffix"),
        # Padding characters
        ("v1.AAAAAAAAAAAAAAAAAAAAAA==", "length 27 with standard padding"),
        ("v1.AAAAAAAAAAAAAAAAAAAA==", "length 25 ending with double pad"),
        ("v1.AAAAAAAAAAAAAAAAAAAAA=", "length 25 ending with single pad"),
        ("v1.AAAAAAAAAAAAAAAAAAA===", "length 25 ending with triple pad"),
        # Whitespace and newlines
        (" v1.AAAAAAAAAAAAAAAAAAAAA", "leading space with length 25"),
        ("v1.AAAAAAAAAAAAAAAAAAAAA ", "trailing space with length 25"),
        ("v1. AAAAAAAAAAAAAAAAAAAA", "space in suffix"),
        ("v1.\nAAAAAAAAAAAAAAAAAAAA", "newline in suffix"),
        ("v1.\r\nAAAAAAAAAAAAAAAAAAA", "CRLF in suffix"),
        ("v1.\tAAAAAAAAAAAAAAAAAAAA", "tab in suffix"),
        ("  v1.AAAAAAAAAAAAAAAAAAAAAA  ", "unstripped whitespace"),
        # NUL byte and non-ASCII
        ("v1.\x00AAAAAAAAAAAAAAAAAAAA", "NUL byte in suffix"),
        ("v1.AAAAAAAAAAAAAAAAAAAAA\x00", "trailing NUL byte"),
        ("v1.AAAA\x00AAAAAAAAAAAAAAA", "middle NUL byte"),
        ("v1.AAAAAAAAAAAAAAAAAAA\u2014A", "em-dash in suffix"),
        ("v1.AAAAAAAAAAAAAAAAAAAA\xe9A", "latin-1 accent in suffix"),
        ("v1.AAAAAAAAAAAAAAAAAAAA\U0001F600A", "emoji in suffix"),
        ("v1.AAAAAAAAAAAAAAAAAAA\uff41A", "fullwidth letter in suffix"),
        # Percent-encoded sequences
        ("v1.%41AAAAAAAAAAAAAAAAAAA", "percent-encoded ASCII char"),
        ("v1.AAAAAAAAAAAAAAAAAAAA%3D", "percent-encoded equal sign"),
    ],
)
def test_decode_rejects_malformed_syntax_and_versions(
    invalid_cursor: str, description: str
) -> None:
    """Verify decode strictly rejects any malformed prefix, version, charset, or length."""
    with pytest.raises(GraphCursorError) as exc_info:
        decode_graph_cursor(invalid_cursor)

    err = exc_info.value
    assert str(err) == GRAPH_CURSOR_ERROR_MESSAGE
    assert err.__cause__ is None


# =============================================================================
# 5. Noncanonical Trailing Pad Bits and Independent Proof
# =============================================================================


def test_noncanonical_pad_bits_nil_uuid_rejected_with_proof() -> None:
    """Verify all 15 noncanonical nil variants are rejected despite lax decode equivalence.

    In base64url, 16 zero bytes require 22 chars where the 22nd char has
    value 000000 (char 'A'). Characters 'B' through 'P' share the same two
    data bits (00) but contain non-zero trailing pad bits (0001 through 1111).
    A lax decoder maps all 15 variants to the exact nil UUID; this test independently
    proves the lax mapping and verifies that decode_graph_cursor rejects every variant.
    """
    noncanonical_chars = "BCDEFGHIJKLMNOP"

    for c in noncanonical_chars:
        noncanonical_suffix = "A" * 21 + c
        cursor = f"v1.{noncanonical_suffix}"

        # Independent proof: lax base64 decode yields identical 16 zero bytes
        lax_bytes = base64.b64decode(
            (noncanonical_suffix + "==").encode("ascii"),
            altchars=b"-_",
            validate=True,
        )
        assert lax_bytes == b"\x00" * 16
        assert UUID(bytes=lax_bytes) == _NIL_UUID

        # Canonical re-encoding would yield 'A', exposing the noncanonical bits
        reencoded = base64.b64encode(lax_bytes, altchars=b"-_").decode("ascii")
        assert reencoded == "AAAAAAAAAAAAAAAAAAAAAA=="
        assert reencoded[:22] != noncanonical_suffix

        # Strict decode_graph_cursor must reject the noncanonical spelling
        with pytest.raises(GraphCursorError) as exc_info:
            decode_graph_cursor(cursor)

        assert str(exc_info.value) == GRAPH_CURSOR_ERROR_MESSAGE
        assert exc_info.value.__cause__ is None


def test_noncanonical_pad_bits_max_uuid_rejected_with_proof() -> None:
    """Verify all 15 noncanonical max variants are rejected despite lax decode equivalence.

    In base64url, 16 0xFF bytes require 22 chars where the 22nd char has
    value 110000 (char 'w'). The remaining 15 characters with top two bits 11
    ('x', 'y', 'z', '0'..'9', '-', '_') contain non-zero trailing pad bits.
    A lax decoder maps all 15 to the max UUID; this test independently proves
    the lax mapping and verifies that decode_graph_cursor rejects every variant.
    """
    base64url_alphabet = (
        "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789-_"
    )
    # Characters 49 through 63 have data bits 11 and non-zero pad bits
    noncanonical_max_chars = base64url_alphabet[49:64]
    assert len(noncanonical_max_chars) == 15
    assert noncanonical_max_chars == "xyz0123456789-_"

    for c in noncanonical_max_chars:
        noncanonical_suffix = "_" * 21 + c
        cursor = f"v1.{noncanonical_suffix}"

        # Independent proof: lax decode yields 16 0xFF bytes
        lax_bytes = base64.b64decode(
            (noncanonical_suffix + "==").encode("ascii"),
            altchars=b"-_",
            validate=True,
        )
        assert lax_bytes == b"\xff" * 16
        assert UUID(bytes=lax_bytes) == _MAX_UUID

        # Canonical re-encoding yields 'w', proving the discrepancy
        reencoded = base64.b64encode(lax_bytes, altchars=b"-_").decode("ascii")
        assert reencoded == "_" * 21 + "w=="
        assert reencoded[:22] != noncanonical_suffix

        # Strict decode_graph_cursor must reject the noncanonical spelling
        with pytest.raises(GraphCursorError) as exc_info:
            decode_graph_cursor(cursor)

        assert str(exc_info.value) == GRAPH_CURSOR_ERROR_MESSAGE
        assert exc_info.value.__cause__ is None


# =============================================================================
# 6. Error Sanitization, Cause Suppression, and Traceback Redaction
# =============================================================================


def test_graph_cursor_error_constructor_redacts_arguments() -> None:
    """Verify GraphCursorError ignores arbitrary args and kwargs without leaking diagnostics."""
    secret_canary = "SUPER_SECRET_DATABASE_CREDENTIAL_98765"
    err = GraphCursorError(secret_canary, 42, canary=secret_canary)

    assert str(err) == GRAPH_CURSOR_ERROR_MESSAGE
    assert repr(err) == f"GraphCursorError('{GRAPH_CURSOR_ERROR_MESSAGE}')"
    assert err.args == (GRAPH_CURSOR_ERROR_MESSAGE,)
    assert secret_canary not in str(err)
    assert secret_canary not in repr(err)
    assert secret_canary not in str(err.args)

    tb = "".join(traceback.format_exception(err))
    assert secret_canary not in tb


def test_encode_corrupted_uuid_and_hostile_override_sanitized(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Verify corrupted UUID state or hostile property exceptions are redacted."""
    secret_leak = "INTERNAL_POSTGRES_METADATA_SECRET"

    # 1. Corrupt internal object state via invalid int attribute
    corrupted_uuid = UUID(int=0)
    object.__setattr__(corrupted_uuid, "int", -1)
    with pytest.raises(GraphCursorError) as exc_info:
        encode_graph_cursor(corrupted_uuid)

    err = exc_info.value
    assert str(err) == GRAPH_CURSOR_ERROR_MESSAGE
    assert err.__cause__ is None
    assert err.__suppress_context__ is True

    # 2. Hostile descriptor failure on UUID.bytes
    def hostile_bytes(self: UUID) -> bytes:
        raise RuntimeError(secret_leak)

    monkeypatch.setattr(UUID, "bytes", property(hostile_bytes))

    valid_uuid = UUID(int=0)
    with pytest.raises(GraphCursorError) as exc_info:
        encode_graph_cursor(valid_uuid)

    err = exc_info.value
    assert str(err) == GRAPH_CURSOR_ERROR_MESSAGE
    assert err.__cause__ is None
    assert err.__suppress_context__ is True
    assert secret_leak not in str(err)

    tb = "".join(traceback.format_exception(err))
    assert secret_leak not in tb


@pytest.mark.parametrize(
    "invalid_int",
    [True, 1 << 128, type("IntSubtype", (int,), {})(0)],
    ids=["bool", "out_of_range", "int_subclass"],
)
def test_encode_rejects_corrupted_uuid_integer(invalid_int: object) -> None:
    corrupted_uuid = UUID(int=0)
    object.__setattr__(corrupted_uuid, "int", invalid_int)
    with pytest.raises(GraphCursorError, match="^Invalid graph page cursor$"):
        encode_graph_cursor(corrupted_uuid)


@pytest.mark.parametrize("operation", ["encode", "decode"])
def test_codec_replaces_foreign_typed_exception(
    monkeypatch: pytest.MonkeyPatch, operation: str
) -> None:
    class ForeignCursorError(GraphCursorError):
        def __str__(self) -> str:
            return "PRIVATE_CURSOR_CANARY"

    foreign_error = ForeignCursorError()

    def fail(*args: object, **kwargs: object) -> bytes:
        raise foreign_error

    primitive = "b64encode" if operation == "encode" else "b64decode"
    monkeypatch.setattr(graph_cursors_mod.base64, primitive, fail)
    with pytest.raises(GraphCursorError) as caught:
        if operation == "encode":
            encode_graph_cursor(_NIL_UUID)
        else:
            decode_graph_cursor(_GOLDEN_VECTORS[0][1])
    assert type(caught.value) is GraphCursorError
    assert caught.value is not foreign_error
    assert str(caught.value) == GRAPH_CURSOR_ERROR_MESSAGE
    assert caught.value.__cause__ is None
    assert caught.value.__suppress_context__ is True
    assert "PRIVATE_CURSOR_CANARY" not in "".join(traceback.format_exception(caught.value))


def test_decode_hostile_exception_sanitized(monkeypatch: pytest.MonkeyPatch) -> None:
    """Verify hostile exceptions during decoding are sanitized and suppressed."""
    secret_leak = "INTERNAL_DECODER_SECRET_FAULT"

    def hostile_decode(*args: object, **kwargs: object) -> bytes:
        raise RuntimeError(secret_leak)

    monkeypatch.setattr(graph_cursors_mod.base64, "b64decode", hostile_decode)

    with pytest.raises(GraphCursorError) as exc_info:
        decode_graph_cursor("v1.AAAAAAAAAAAAAAAAAAAAAA")

    err = exc_info.value
    assert str(err) == GRAPH_CURSOR_ERROR_MESSAGE
    assert err.__cause__ is None
    assert err.__suppress_context__ is True
    assert secret_leak not in str(err)

    tb = "".join(traceback.format_exception(err))
    assert secret_leak not in tb


# =============================================================================
# 7. Bound Checks Prevent Dispatch for Oversized Inputs
# =============================================================================


def test_bounds_prevent_decode_dispatch_for_oversized_values(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Verify exact length check occurs before regex scanning or base64 decoding."""
    mock_pattern = MagicMock()
    mock_pattern.fullmatch.side_effect = AssertionError(
        "Regex fullmatch must not be dispatched for out-of-bounds input"
    )
    mock_b64decode = MagicMock(
        side_effect=AssertionError(
            "b64decode must not be dispatched for out-of-bounds input"
        )
    )

    monkeypatch.setattr(graph_cursors_mod, "_SUFFIX_RE", mock_pattern)
    monkeypatch.setattr(graph_cursors_mod.base64, "b64decode", mock_b64decode)

    # 1. Moderately oversized input
    with pytest.raises(GraphCursorError):
        decode_graph_cursor("v1." + "A" * 1000)

    # 2. Very large malformed input
    with pytest.raises(GraphCursorError):
        decode_graph_cursor("X" * 100_000)

    # 3. Too short inputs
    with pytest.raises(GraphCursorError):
        decode_graph_cursor("v1.A")

    with pytest.raises(GraphCursorError):
        decode_graph_cursor("v1.AAAAAAAAAAAAAAAAAAAAA")

    # 4. Non-string inputs
    with pytest.raises(GraphCursorError):
        decode_graph_cursor(None)  # type: ignore[arg-type]

    # Verify zero dispatch occurred for any out-of-bounds input
    assert mock_pattern.fullmatch.call_count == 0
    assert mock_b64decode.call_count == 0


# =============================================================================
# 8. BaseException Is Not Caught
# =============================================================================


def test_encode_and_decode_do_not_catch_base_exception(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Verify BaseException (such as KeyboardInterrupt) propagates uncaught."""
    # Encode with KeyboardInterrupt
    def raise_interrupt(self: UUID) -> bytes:
        raise KeyboardInterrupt("Simulated user interrupt")

    monkeypatch.setattr(UUID, "bytes", property(raise_interrupt))
    with pytest.raises(KeyboardInterrupt):
        encode_graph_cursor(_NIL_UUID)

    monkeypatch.undo()

    # Decode with KeyboardInterrupt
    def raise_decode_interrupt(*args: object, **kwargs: object) -> bytes:
        raise KeyboardInterrupt("Simulated user interrupt")

    monkeypatch.setattr(graph_cursors_mod.base64, "b64decode", raise_decode_interrupt)
    with pytest.raises(KeyboardInterrupt):
        decode_graph_cursor("v1.AAAAAAAAAAAAAAAAAAAAAA")


# =============================================================================
# 9. Purity and Side-Effect Freedom
# =============================================================================


def test_codec_is_side_effect_free_and_deterministic() -> None:
    """Verify repeated codec executions produce identical outputs without state changes."""
    for _ in range(50):
        enc = encode_graph_cursor(_DNS_UUID)
        assert enc == "v1.a6e4EJ2tEdGAtADAT9QwyA"
        dec = decode_graph_cursor(enc)
        assert dec == _DNS_UUID
