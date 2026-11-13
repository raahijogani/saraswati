"""Tests for authentication configuration settings and loader.

Validates that AuthSettings and load_auth_settings enforce bounded integer ranges,
strict typing, token format validation, complete isolation from monkeypatched
environments, and constant redacted error messages without secret leakage.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import FrozenInstanceError
import os
import traceback
import pytest
from pydantic import SecretStr

from saraswati_api.auth.config import (
    AUTH_CONFIG_ERROR_MESSAGE,
    AuthConfigurationError,
    AuthSettings,
    DEFAULT_SESSION_TTL_SECONDS,
    ENV_BOOTSTRAP_TOKEN,
    ENV_SESSION_TTL,
    MAX_SESSION_TTL_SECONDS,
    MIN_SESSION_TTL_SECONDS,
    load_auth_settings,
)


VALID_TOKEN_43: str = "A" * 43
VALID_TOKEN_64: str = "B" * 64
VALID_TOKEN_128: str = "C" * 128
CANARY_SECRET_TOKEN: str = "CANARY_TOKEN_SECRET_XYZ9876543210_DO_NOT_LEAK"
CANARY_MALICIOUS_KEY: str = "CANARY_ATTACKER_ENV_KEY_12345"


def test_auth_settings_defaults() -> None:
    """Verify default constructor parameters."""
    settings = AuthSettings()
    assert settings.session_ttl_seconds == DEFAULT_SESSION_TTL_SECONDS
    assert settings.session_ttl_seconds == 604800
    assert settings.bootstrap_token is None


def test_auth_settings_valid_custom() -> None:
    """Verify valid custom TTL and SecretStr bootstrap token."""
    secret = SecretStr(VALID_TOKEN_43)
    settings = AuthSettings(session_ttl_seconds=3600, bootstrap_token=secret)
    assert settings.session_ttl_seconds == 3600
    assert settings.bootstrap_token is secret
    assert settings.bootstrap_token.get_secret_value() == VALID_TOKEN_43


def test_auth_settings_repr_masks_secret() -> None:
    """Verify bootstrap token is omitted from dataclass repr and SecretStr masks value."""
    secret = SecretStr(VALID_TOKEN_43)
    settings = AuthSettings(bootstrap_token=secret)
    rep = repr(settings)
    assert VALID_TOKEN_43 not in rep
    assert "bootstrap_token" not in rep
    assert repr(settings.bootstrap_token) == "SecretStr('**********')"


def test_auth_settings_immutable() -> None:
    """Verify AuthSettings is frozen and slotted."""
    settings = AuthSettings()
    with pytest.raises(FrozenInstanceError):
        settings.session_ttl_seconds = 7200  # type: ignore[misc]


def test_auth_settings_rejects_raw_string_in_constructor() -> None:
    """Verify constructor does not silently accept raw string token."""
    with pytest.raises(AuthConfigurationError) as exc_info:
        AuthSettings(bootstrap_token=VALID_TOKEN_43)  # type: ignore[arg-type]
    assert str(exc_info.value) == AUTH_CONFIG_ERROR_MESSAGE
    assert exc_info.value.__cause__ is None


@pytest.mark.parametrize(
    "invalid_ttl",
    [
        True,
        False,
        604800.0,
        float("nan"),
        float("inf"),
        "604800",
        None,
        [604800],
        3599,
        2592001,
        0,
        -3600,
    ],
)
def test_auth_settings_rejects_invalid_ttl(invalid_ttl: object) -> None:
    """Verify strict type and range enforcement on session_ttl_seconds."""
    with pytest.raises(AuthConfigurationError) as exc_info:
        AuthSettings(session_ttl_seconds=invalid_ttl)  # type: ignore[arg-type]
    assert str(exc_info.value) == AUTH_CONFIG_ERROR_MESSAGE
    assert exc_info.value.__cause__ is None


@pytest.mark.parametrize(
    "invalid_token",
    [
        SecretStr("short"),
        SecretStr("A" * 42),
        SecretStr("A" * 129),
        SecretStr(" " + VALID_TOKEN_43),
        SecretStr(VALID_TOKEN_43 + " "),
        SecretStr("   "),
        SecretStr("A" * 42 + "!"),
        SecretStr("A" * 42 + "+"),
        SecretStr("A" * 42 + "/"),
        SecretStr("A" * 42 + "="),
        SecretStr("A" * 42 + "\n"),
        SecretStr("A" * 42 + "\u00e9"),
    ],
)
def test_auth_settings_rejects_invalid_token(invalid_token: SecretStr) -> None:
    """Verify format checks on SecretStr bootstrap token."""
    with pytest.raises(AuthConfigurationError) as exc_info:
        AuthSettings(bootstrap_token=invalid_token)
    assert str(exc_info.value) == AUTH_CONFIG_ERROR_MESSAGE
    assert exc_info.value.__cause__ is None


def test_load_auth_settings_defaults(monkeypatch: pytest.MonkeyPatch) -> None:
    """Verify load_auth_settings with empty env returns defaults."""
    monkeypatch.delenv(ENV_SESSION_TTL, raising=False)
    monkeypatch.delenv(ENV_BOOTSTRAP_TOKEN, raising=False)
    settings = load_auth_settings()
    assert settings.session_ttl_seconds == DEFAULT_SESSION_TTL_SECONDS
    assert settings.bootstrap_token is None


def test_load_auth_settings_call_time_env(monkeypatch: pytest.MonkeyPatch) -> None:
    """Verify load_auth_settings reads os.environ at call time."""
    monkeypatch.setenv(ENV_SESSION_TTL, "7200")
    monkeypatch.setenv(ENV_BOOTSTRAP_TOKEN, VALID_TOKEN_43)
    settings = load_auth_settings()
    assert settings.session_ttl_seconds == 7200
    assert settings.bootstrap_token is not None
    assert settings.bootstrap_token.get_secret_value() == VALID_TOKEN_43


def test_load_auth_settings_explicit_mapping_isolation(monkeypatch: pytest.MonkeyPatch) -> None:
    """Verify explicit mapping does not fall back to os.environ and ignores unrelated vars."""
    monkeypatch.setenv(ENV_SESSION_TTL, "3600")
    monkeypatch.setenv(ENV_BOOTSTRAP_TOKEN, VALID_TOKEN_64)

    explicit_env = {
        "UNRELATED_SYSTEM_VAR": "foo_bar",
        ENV_SESSION_TTL: "14400",
    }
    settings = load_auth_settings(explicit_env)
    assert settings.session_ttl_seconds == 14400
    # Bootstrap token was absent in explicit_env, must NOT fall back to monkeypatched env
    assert settings.bootstrap_token is None


def test_load_auth_settings_exact_empty_token_disables() -> None:
    """Verify exact empty bootstrap token string disables bootstrap."""
    settings = load_auth_settings({ENV_BOOTSTRAP_TOKEN: ""})
    assert settings.bootstrap_token is None


def test_load_auth_settings_nonempty_valid_token() -> None:
    """Verify valid token strings are wrapped in SecretStr without normalization."""
    settings = load_auth_settings({ENV_BOOTSTRAP_TOKEN: VALID_TOKEN_128})
    assert settings.bootstrap_token is not None
    assert settings.bootstrap_token.get_secret_value() == VALID_TOKEN_128


@pytest.mark.parametrize(
    "invalid_ttl_str",
    [
        " 3600",
        "3600 ",
        " 3600 ",
        "+3600",
        "-3600",
        "03600",
        "0604800",
        "0",
        "3600.0",
        "3600.5",
        "1e5",
        "NaN",
        "Infinity",
        "",
        "3599",
        "2592001",
        "10000000",  # 8 digits
        "3600s",
        "\u0663\u0666\u0660\u0660",  # Arabic digits
        "\u0969\u096c\u0966\u0966",  # Devanagari digits
    ],
)
def test_load_auth_settings_rejects_non_canonical_ttl(invalid_ttl_str: str) -> None:
    """Verify load_auth_settings strictly validates canonical positive ASCII decimal <= 7 digits."""
    with pytest.raises(AuthConfigurationError) as exc_info:
        load_auth_settings({ENV_SESSION_TTL: invalid_ttl_str})
    assert str(exc_info.value) == AUTH_CONFIG_ERROR_MESSAGE
    assert exc_info.value.__cause__ is None


@pytest.mark.parametrize(
    "invalid_env_types",
    [
        {ENV_SESSION_TTL: 604800},
        {ENV_SESSION_TTL: True},
        {ENV_SESSION_TTL: None},
        {ENV_BOOTSTRAP_TOKEN: 12345},
        {ENV_BOOTSTRAP_TOKEN: True},
        {ENV_BOOTSTRAP_TOKEN: None},
    ],
)
def test_load_auth_settings_rejects_non_string_env_values(invalid_env_types: dict[str, object]) -> None:
    """Verify load_auth_settings rejects non-string values in environment mapping."""
    with pytest.raises(AuthConfigurationError) as exc_info:
        load_auth_settings(invalid_env_types)  # type: ignore[arg-type]
    assert str(exc_info.value) == AUTH_CONFIG_ERROR_MESSAGE
    assert exc_info.value.__cause__ is None


def test_load_auth_settings_rejects_non_mapping() -> None:
    """Verify non-mapping env argument raises AuthConfigurationError."""
    with pytest.raises(AuthConfigurationError) as exc_info:
        load_auth_settings("not_a_mapping")  # type: ignore[arg-type]
    assert str(exc_info.value) == AUTH_CONFIG_ERROR_MESSAGE
    assert exc_info.value.__cause__ is None


def test_load_auth_settings_rejects_invalid_token_no_strip() -> None:
    """Verify whitespace around token is not stripped and causes failure."""
    with pytest.raises(AuthConfigurationError) as exc_info:
        load_auth_settings({ENV_BOOTSTRAP_TOKEN: " " + VALID_TOKEN_43})
    assert str(exc_info.value) == AUTH_CONFIG_ERROR_MESSAGE

    with pytest.raises(AuthConfigurationError) as exc_info:
        load_auth_settings({ENV_BOOTSTRAP_TOKEN: "   "})
    assert str(exc_info.value) == AUTH_CONFIG_ERROR_MESSAGE


def test_auth_configuration_error_redaction_and_traceback_safety() -> None:
    """Verify error string, repr, and traceback never reveal test canaries or values."""
    canary_token_val = "INVALID_CHAR_!_CANARY_" + "A" * 40
    canary_key_val = "ATTACKER_ENV_KEY_CANARY_12345"
    try:
        load_auth_settings({
            canary_key_val: "ignored_val",
            ENV_BOOTSTRAP_TOKEN: canary_token_val,
        })
    except AuthConfigurationError as err:
        err_str = str(err)
        err_repr = repr(err)
        tb_text = "".join(traceback.format_exception(err))

        assert err_str == AUTH_CONFIG_ERROR_MESSAGE
        assert err_repr == f"AuthConfigurationError('{AUTH_CONFIG_ERROR_MESSAGE}')"
        assert canary_token_val not in err_str
        assert canary_token_val not in err_repr
        assert canary_token_val not in tb_text
        assert err.__cause__ is None
        assert err.__suppress_context__ is True
    else:
        pytest.fail("Expected AuthConfigurationError was not raised")


@pytest.mark.parametrize("failure_stage", ["contains", "getitem"])
@pytest.mark.parametrize("failure_type", [RuntimeError, AuthConfigurationError])
def test_review_mapping_failures_are_constant_and_redacted(failure_stage, failure_type):
    """A supported Mapping source can fail while accessing secret-backed values."""
    canary = "PRIVATE_CONFIG_SOURCE_CANARY"

    class BrokenSource(Mapping):
        def __iter__(self):
            return iter([ENV_SESSION_TTL])

        def __len__(self):
            return 1

        def __contains__(self, key):
            if failure_stage == "contains":
                raise failure_type(canary)
            return key == ENV_SESSION_TTL

        def __getitem__(self, key):
            raise failure_type(canary)

    with pytest.raises(AuthConfigurationError) as captured:
        load_auth_settings(BrokenSource())
    assert str(captured.value) == AUTH_CONFIG_ERROR_MESSAGE
    assert captured.value.__cause__ is None
    assert captured.value.__suppress_context__ is True
    assert canary not in "".join(traceback.format_exception(captured.value))


@pytest.mark.parametrize("ttl", [MIN_SESSION_TTL_SECONDS, MAX_SESSION_TTL_SECONDS])
def test_review_both_valid_ttl_boundaries(ttl):
    assert AuthSettings(session_ttl_seconds=ttl).session_ttl_seconds == ttl
    assert load_auth_settings({ENV_SESSION_TTL: str(ttl)}).session_ttl_seconds == ttl
