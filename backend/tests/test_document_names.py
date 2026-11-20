"""Tests for pure validation helper of untrusted document display metadata.

These tests run purely in memory without any filesystem, networking, or database calls.
"""

from __future__ import annotations

import traceback

import pytest

from saraswati_api.document_names import (
    DEFAULT_ERROR_MESSAGE,
    DocumentDisplayNameError,
    validate_document_display_name,
)


class TestDocumentDisplayNameError:
    """Tests for DocumentDisplayNameError exception class."""

    def test_error_default_construction(self) -> None:
        exc = DocumentDisplayNameError()
        assert isinstance(exc, ValueError)
        assert str(exc) == DEFAULT_ERROR_MESSAGE
        assert repr(exc) == f"DocumentDisplayNameError({DEFAULT_ERROR_MESSAGE!r})"
        assert exc.args == (DEFAULT_ERROR_MESSAGE,)

    def test_error_ignores_positional_arguments_and_canary(self) -> None:
        canary = "CANARY_SECRET_12345"
        exc = DocumentDisplayNameError(canary, "extra", 999)
        assert canary not in str(exc)
        assert canary not in repr(exc)
        assert canary not in str(exc.args)
        assert exc.args == (DEFAULT_ERROR_MESSAGE,)
        assert str(exc) == DEFAULT_ERROR_MESSAGE
        assert repr(exc) == f"DocumentDisplayNameError({DEFAULT_ERROR_MESSAGE!r})"

    def test_error_ignores_keyword_arguments(self) -> None:
        exc = DocumentDisplayNameError(detail="some detail", code=400)
        assert exc.args == (DEFAULT_ERROR_MESSAGE,)
        assert str(exc) == DEFAULT_ERROR_MESSAGE
        assert repr(exc) == f"DocumentDisplayNameError({DEFAULT_ERROR_MESSAGE!r})"


class TestValidDocumentDisplayNames:
    """Tests covering valid document display names preserved unchanged."""

    @pytest.mark.parametrize(
        "name",
        [
            "report.pdf",
            "notes-2024_final.txt",
            "my document (v2).docx",
            "annual, quarterly & monthly report [final].xlsx",
            "hello world #1.txt",
            "100% genuine.pdf",
            "report%2Fsummary.pdf",  # Literal display text; never percent-decoded.
            "user's notes.txt",
            "chapter~1.md",
            "file+name.dat",
            "dollar$sign.txt",
            "at@symbol.pdf",
        ],
    )
    def test_exact_valid_ascii_preserved(self, name: str) -> None:
        result = validate_document_display_name(name)
        assert result == name
        assert result is name

    @pytest.mark.parametrize(
        "name",
        [
            "README",
            "LICENSE",
            "Makefile",
            "just-a-name",
            "document",
        ],
    )
    def test_extensionless_names_preserved(self, name: str) -> None:
        result = validate_document_display_name(name)
        assert result == name
        assert result is name

    @pytest.mark.parametrize(
        "name",
        [
            "archive.tar.gz",
            "backup.2024.11.20.json",
            "v1.0.0.alpha.1.tar.bz2",
            "foo..bar.txt",
            "my..file",
        ],
    )
    def test_multiple_dot_names_preserved(self, name: str) -> None:
        result = validate_document_display_name(name)
        assert result == name
        assert result is name

    @pytest.mark.parametrize(
        "name",
        [
            "my document.pdf",
            "word with  multiple   spaces.txt",
            "a b c d e.f",
        ],
    )
    def test_internal_spaces_preserved(self, name: str) -> None:
        result = validate_document_display_name(name)
        assert result == name
        assert result is name

    def test_nfc_and_decomposed_unicode_preserved_without_normalization(self) -> None:
        # Precomposed NFC: 'é' is U+00E9 (1 code point, 2 UTF-8 bytes) + 'tude.pdf' (8 code points) = 9
        nfc_name = "\u00e9tude.pdf"
        assert len(nfc_name) == 9
        assert validate_document_display_name(nfc_name) == nfc_name

        # Decomposed NFD: 'e' + U+0301 (combining acute accent) + 'tude.pdf' = 10 code points
        decomposed_name = "e\u0301tude.pdf"
        assert len(decomposed_name) == 10
        result = validate_document_display_name(decomposed_name)
        assert result == decomposed_name
        # Must NOT be normalized to NFC: length and exact code points must remain intact
        assert len(result) == 10
        assert result[0] == "e"
        assert result[1] == "\u0301"

    @pytest.mark.parametrize(
        "name",
        [
            "论文.pdf",
            "σημειώσεις.txt",
            "документ.odt",
            "सरस्वती.pdf",
            "وثيقة.pdf",
            "עברית.txt",
            "日本語のノート.md",
        ],
    )
    def test_multilingual_unicode_preserved(self, name: str) -> None:
        assert validate_document_display_name(name) == name


class TestLengthAndByteLimits:
    """Tests for exact ASCII and UTF-8 byte and code point limits."""

    def test_exact_255_ascii_characters_accepted(self) -> None:
        name = "a" * 255
        assert len(name) == 255
        assert len(name.encode("utf-8")) == 255
        assert validate_document_display_name(name) == name

    def test_256_ascii_characters_rejected(self) -> None:
        name = "a" * 256
        with pytest.raises(DocumentDisplayNameError):
            validate_document_display_name(name)

    def test_multibyte_utf8_exact_255_bytes_accepted(self) -> None:
        # '文' is 3 bytes in UTF-8. 85 * 3 = 255 bytes.
        name = "文" * 85
        assert len(name) == 85
        assert len(name.encode("utf-8")) == 255
        assert validate_document_display_name(name) == name

        # 'é' is 2 bytes in UTF-8. 127 * 2 = 254 bytes + 1 ASCII 'a' = 255 bytes.
        name2 = ("é" * 127) + "a"
        assert len(name2) == 128
        assert len(name2.encode("utf-8")) == 255
        assert validate_document_display_name(name2) == name2

    def test_multibyte_utf8_exceeding_255_bytes_rejected_even_under_255_codepoints(
        self,
    ) -> None:
        # 86 '文' code points = 258 UTF-8 bytes (len is 86 < 255, but bytes > 255)
        name = "文" * 86
        assert len(name) == 86
        assert len(name.encode("utf-8")) == 258
        with pytest.raises(DocumentDisplayNameError):
            validate_document_display_name(name)

        # 128 'é' code points = 256 UTF-8 bytes (len is 128 < 255, but bytes > 255)
        name2 = "é" * 128
        assert len(name2) == 128
        assert len(name2.encode("utf-8")) == 256
        with pytest.raises(DocumentDisplayNameError):
            validate_document_display_name(name2)


class TestTypeAndEmptyChecks:
    """Tests for empty string, None, non-str types, and hostile subclasses."""

    def test_empty_string_rejected(self) -> None:
        with pytest.raises(DocumentDisplayNameError):
            validate_document_display_name("")

    @pytest.mark.parametrize(
        "invalid_value",
        [
            None,
            123,
            45.67,
            b"report.pdf",
            ["report.pdf"],
            {"name": "report.pdf"},
            True,
            False,
        ],
    )
    def test_non_str_types_rejected_without_coercion(self, invalid_value: object) -> None:
        with pytest.raises(DocumentDisplayNameError):
            validate_document_display_name(invalid_value)  # type: ignore[arg-type]

    def test_str_subclass_with_raising_overrides_rejected_without_arbitrary_calls(
        self,
    ) -> None:
        class HostileStr(str):
            def __str__(self) -> str:
                raise RuntimeError("Hostile __str__ executed")

            def __repr__(self) -> str:
                raise RuntimeError("Hostile __repr__ executed")

            def __len__(self) -> int:
                raise RuntimeError("Hostile __len__ executed")

            def __getitem__(self, item: object) -> str:
                raise RuntimeError("Hostile __getitem__ executed")

            def encode(self, *args: object, **kwargs: object) -> bytes:
                raise RuntimeError("Hostile encode executed")

            def split(self, *args: object, **kwargs: object) -> list[str]:
                raise RuntimeError("Hostile split executed")

            def isspace(self) -> bool:
                raise RuntimeError("Hostile isspace executed")

            def upper(self) -> str:
                raise RuntimeError("Hostile upper executed")

        hostile = HostileStr("valid_looking_name.txt")
        # Must raise DocumentDisplayNameError directly without executing any hostile overrides
        with pytest.raises(DocumentDisplayNameError):
            validate_document_display_name(hostile)


class TestPathAndWhitespaceRestrictions:
    """Tests for path separators, drive letters, UNC, dotfiles, trailing dot/space."""

    @pytest.mark.parametrize(
        "name",
        [
            "dir/file.pdf",
            "/file.pdf",
            "file.pdf/",
            "a/b/c",
            "../etc/passwd",
            "folder/sub/doc.txt",
        ],
    )
    def test_forward_slash_rejected(self, name: str) -> None:
        with pytest.raises(DocumentDisplayNameError):
            validate_document_display_name(name)

    @pytest.mark.parametrize(
        "name",
        [
            "dir\\file.pdf",
            "\\file.pdf",
            "file.pdf\\",
            "a\\b\\c",
            "..\\windows\\system32",
        ],
    )
    def test_backslash_rejected(self, name: str) -> None:
        with pytest.raises(DocumentDisplayNameError):
            validate_document_display_name(name)

    @pytest.mark.parametrize(
        "name",
        [
            "C:file.txt",
            "C:\\file.txt",
            "D:/file.txt",
            "c:report.pdf",
            "Z:data",
        ],
    )
    def test_drive_specifications_rejected(self, name: str) -> None:
        with pytest.raises(DocumentDisplayNameError):
            validate_document_display_name(name)

    @pytest.mark.parametrize(
        "name",
        [
            "\\\\server\\share\\file.txt",
            "\\\\?\\C:\\file.txt",
            "//server/share/file.txt",
        ],
    )
    def test_unc_paths_rejected(self, name: str) -> None:
        with pytest.raises(DocumentDisplayNameError):
            validate_document_display_name(name)

    @pytest.mark.parametrize(
        "name",
        [
            ".bashrc",
            ".env",
            ".gitignore",
            ".",
            "..",
            "...dot",
        ],
    )
    def test_leading_ascii_period_rejected(self, name: str) -> None:
        with pytest.raises(DocumentDisplayNameError):
            validate_document_display_name(name)

    @pytest.mark.parametrize(
        "name",
        [
            "file.",
            "document.pdf.",
            "...",
            "report..",
        ],
    )
    def test_trailing_ascii_period_rejected(self, name: str) -> None:
        with pytest.raises(DocumentDisplayNameError):
            validate_document_display_name(name)

    @pytest.mark.parametrize(
        "name",
        [
            " file.txt",
            "\tfile.txt",
            "\nfile.txt",
            "\rfile.txt",
            "\u00a0file.txt",
            "\u3000file.txt",
        ],
    )
    def test_leading_whitespace_rejected(self, name: str) -> None:
        with pytest.raises(DocumentDisplayNameError):
            validate_document_display_name(name)

    @pytest.mark.parametrize(
        "name",
        [
            "file.txt ",
            "file.txt\t",
            "file.txt\n",
            "file.txt\r",
            "file.txt\u00a0",
            "file.txt\u3000",
        ],
    )
    def test_trailing_whitespace_rejected(self, name: str) -> None:
        with pytest.raises(DocumentDisplayNameError):
            validate_document_display_name(name)

    @pytest.mark.parametrize(
        "name",
        [
            "file. ",
            "file .",
            "file . ",
        ],
    )
    def test_trailing_dot_and_space_rejected(self, name: str) -> None:
        with pytest.raises(DocumentDisplayNameError):
            validate_document_display_name(name)


class TestForbiddenCharactersAndUnicodeCategories:
    """Tests for forbidden ASCII characters and Unicode categories C, Zl, Zp."""

    @pytest.mark.parametrize("char", ["/", "\\", ":", "*", "?", '"', "<", ">", "|"])
    def test_forbidden_ascii_characters_rejected(self, char: str) -> None:
        with pytest.raises(DocumentDisplayNameError):
            validate_document_display_name(f"prefix{char}suffix.txt")

    @pytest.mark.parametrize(
        "control_char",
        [
            "\x00",  # NUL
            "\x01",  # SOH
            "\x07",  # BEL
            "\x08",  # BS
            "\t",    # TAB (internal)
            "\n",    # LF (internal)
            "\r",    # CR (internal)
            "\x1b",  # ESC
            "\x7f",  # DEL
            "\x85",  # NEL
            "\x9f",  # APC
        ],
    )
    def test_unicode_category_cc_controls_rejected(self, control_char: str) -> None:
        with pytest.raises(DocumentDisplayNameError):
            validate_document_display_name(f"hello{control_char}world.txt")

    @pytest.mark.parametrize(
        "format_char",
        [
            "\u202e",  # Right-to-Left Override
            "\u202d",  # Left-to-Right Override
            "\u202a",  # Left-to-Right Embedding
            "\u202b",  # Right-to-Left Embedding
            "\u202c",  # Pop Directional Formatting
            "\u2066",  # Left-to-Right Isolate
            "\u2067",  # Right-to-Left Isolate
            "\u2068",  # First Strong Isolate
            "\u2069",  # Pop Directional Isolate
            "\u200b",  # Zero Width Space
            "\u200c",  # Zero Width Non-Joiner
            "\u200d",  # Zero Width Joiner
            "\ufeff",  # Zero Width No-Break Space / BOM
        ],
    )
    def test_unicode_category_cf_formatting_rejected(self, format_char: str) -> None:
        with pytest.raises(DocumentDisplayNameError):
            validate_document_display_name(f"hello{format_char}world.txt")

    def test_unicode_category_zl_line_separator_rejected(self) -> None:
        with pytest.raises(DocumentDisplayNameError):
            validate_document_display_name("hello\u2028world.txt")

    def test_unicode_category_zp_paragraph_separator_rejected(self) -> None:
        with pytest.raises(DocumentDisplayNameError):
            validate_document_display_name("hello\u2029world.txt")

    def test_unicode_category_co_private_use_rejected(self) -> None:
        with pytest.raises(DocumentDisplayNameError):
            validate_document_display_name("hello\ue000world.txt")

    def test_unicode_category_cn_unassigned_rejected(self) -> None:
        # U+03FFFF is in plane 3, unassigned category Cn
        with pytest.raises(DocumentDisplayNameError):
            validate_document_display_name("hello\U0003ffffworld.txt")

    def test_lone_surrogate_rejected_without_encoding_traceback_cause(self) -> None:
        canary = "PRIVATE_DOCUMENT_DISPLAY_CANARY"
        surrogate_str = f"{canary}\ud800.txt"
        with pytest.raises(DocumentDisplayNameError) as exc_info:
            validate_document_display_name(surrogate_str)
        error = exc_info.value
        assert error.__cause__ is None
        assert error.__suppress_context__ is True
        formatted = "".join(traceback.format_exception(error))
        assert "UnicodeEncodeError" not in formatted
        assert canary not in formatted


class TestReservedDeviceStems:
    """Tests for DOS/Windows reserved device stems and nonreserved near names."""

    @pytest.mark.parametrize(
        "stem",
        [
            "CON", "con", "Con", "cON",
            "PRN", "prn", "Prn",
            "AUX", "aux", "Aux",
            "NUL", "nul", "Nul",
            "COM1", "com1", "Com1",
            "COM2", "com2",
            "COM3", "com3",
            "COM4", "com4",
            "COM5", "com5",
            "COM6", "com6",
            "COM7", "com7",
            "COM8", "com8",
            "COM9", "com9",
            "LPT1", "lpt1", "Lpt1",
            "LPT2", "lpt2",
            "LPT3", "lpt3",
            "LPT4", "lpt4",
            "LPT5", "lpt5",
            "LPT6", "lpt6",
            "LPT7", "lpt7",
            "LPT8", "lpt8",
            "LPT9", "lpt9",
            "COM¹", "com¹", "Com¹",
            "COM²", "com²", "Com²",
            "COM³", "com³", "Com³",
            "LPT¹", "lpt¹", "Lpt¹",
            "LPT²", "lpt²", "Lpt²",
            "LPT³", "lpt³", "Lpt³",
        ],
    )
    def test_reserved_stems_without_extension_rejected(self, stem: str) -> None:
        with pytest.raises(DocumentDisplayNameError):
            validate_document_display_name(stem)

    @pytest.mark.parametrize(
        "name",
        [
            "con.txt",
            "CON.pdf",
            "prn.dat",
            "aux.tar.gz",
            "nul.bin",
            "com1.log",
            "lpt9.docx",
            "com¹.txt",
            "COM².pdf",
            "lpt³.log",
        ],
    )
    def test_reserved_stems_with_extensions_rejected(self, name: str) -> None:
        with pytest.raises(DocumentDisplayNameError):
            validate_document_display_name(name)

    @pytest.mark.parametrize(
        "name",
        [
            "CON .txt",
            "con   .pdf",
            "aux .tar.gz",
            "nul  .dat",
            "com1 .log",
            "com¹ .txt",
            "lpt²  .bin",
        ],
    )
    def test_reserved_stems_with_trailing_spaces_before_dot_rejected(
        self, name: str
    ) -> None:
        with pytest.raises(DocumentDisplayNameError):
            validate_document_display_name(name)

    @pytest.mark.parametrize(
        "name",
        [
            "CON1.txt",
            "con1.pdf",
            "PRN2.txt",
            "prn2.dat",
            "AUXILIARY.txt",
            "auxiliary.pdf",
            "NUL2.txt",
            "nul0.dat",
            "COM0.txt",
            "com0.pdf",
            "COM10.txt",
            "com10.dat",
            "LPT0.txt",
            "lpt0.log",
            "LPT10.txt",
            "lpt10.bin",
            "console.pdf",
            "contact.txt",
            "context.docx",
            "auxiliar.dat",
            "null.txt",
            "com⁴.txt",
            "lpt⁴.pdf",
        ],
    )
    def test_nonreserved_near_names_accepted(self, name: str) -> None:
        assert validate_document_display_name(name) == name


class TestSecurityAndCanaryHandling:
    """Tests ensuring canary values and raw inputs never leak into error messages."""

    def test_canary_does_not_leak_in_validator_exception(self) -> None:
        canary = "SUPER_SECRET_TOKEN_99999"
        invalid_inputs = [
            f"invalid/{canary}",
            f"{canary}.txt.",
            f"\\unc\\{canary}",
            f"{canary}\x00",
            f"CON .{canary}",
            f"con.{canary}",
            f"{canary}*file.txt",
            f"<{canary}>",
            f"{canary}:stream",
            f"{canary}|pipe",
            f"{canary}?.txt",
        ]

        for bad_input in invalid_inputs:
            with pytest.raises(DocumentDisplayNameError) as exc_info:
                validate_document_display_name(bad_input)

            exc = exc_info.value
            assert canary not in str(exc)
            assert canary not in repr(exc)
            assert canary not in str(exc.args)
            assert exc.args == (DEFAULT_ERROR_MESSAGE,)
            assert str(exc) == DEFAULT_ERROR_MESSAGE
            assert repr(exc) == f"DocumentDisplayNameError({DEFAULT_ERROR_MESSAGE!r})"
