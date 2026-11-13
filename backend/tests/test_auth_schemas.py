"""Tests for authentication schemas, DTOs, and request payloads.

Validates that all authentication models enforce strict typing, immutability,
canonical formats, secret redaction, timezone normalization, extra-field
rejection without key leakage, and OpenAPI schema compatibility.
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone, tzinfo
import json
import traceback
from types import SimpleNamespace
from uuid import UUID, uuid4
import pytest
from pydantic import SecretStr, ValidationError

from saraswati_api.auth.schemas import (
    AUTH_ERROR_DETAIL,
    AUTH_REQUEST_ERROR_MESSAGE,
    AuthBootstrapRequest,
    AuthBootstrapStatusResponse,
    AuthErrorResponse,
    AuthLoginRequest,
    AuthPrincipalResponse,
    AuthSessionResponse,
    invalid_auth_request_payload,
)


VALID_USERNAME: str = "alice_01"
VALID_PASSWORD: str = "ValidPassword123!"
VALID_TOKEN_43: str = "A" * 43
VALID_TOKEN_128: str = "B" * 128
CANARY_MALICIOUS_KEY: str = "CANARY_ATTACKER_FIELD_KEY_X77"
CANARY_MALICIOUS_VAL: str = "CANARY_ATTACKER_SECRET_VALUE_Z99"


# ---------------------------------------------------------------------------
# Extra Field & Canary Leakage Rejection Tests
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "model_cls,valid_kwargs",
    [
        (AuthLoginRequest, {"username": VALID_USERNAME, "password": VALID_PASSWORD}),
        (
            AuthBootstrapRequest,
            {
                "username": VALID_USERNAME,
                "password": VALID_PASSWORD,
                "bootstrap_token": VALID_TOKEN_43,
            },
        ),
        (
            AuthPrincipalResponse,
            {"user_id": uuid4(), "username": VALID_USERNAME},
        ),
        (
            AuthSessionResponse,
            {
                "access_token": VALID_TOKEN_43,
                "token_type": "bearer",
                "expires_at": datetime.now(timezone.utc),
                "user": {"user_id": uuid4(), "username": VALID_USERNAME},
            },
        ),
        (AuthBootstrapStatusResponse, {"available": True}),
        (AuthErrorResponse, {"detail": "Invalid authentication request"}),
    ],
)
def test_unknown_fields_rejected_without_canary_leakage(
    model_cls: type, valid_kwargs: dict[str, object]
) -> None:
    """Verify unknown fields are rejected and malicious field names/values never appear in error str or repr."""
    hostile_data = dict(valid_kwargs)
    hostile_data[CANARY_MALICIOUS_KEY] = CANARY_MALICIOUS_VAL

    with pytest.raises(ValidationError) as exc_info:
        model_cls(**hostile_data)

    err_str = str(exc_info.value)
    err_repr = repr(exc_info.value)

    assert CANARY_MALICIOUS_KEY not in err_str
    assert CANARY_MALICIOUS_VAL not in err_str
    assert CANARY_MALICIOUS_KEY not in err_repr
    assert CANARY_MALICIOUS_VAL not in err_repr
    assert AUTH_REQUEST_ERROR_MESSAGE in err_str


# ---------------------------------------------------------------------------
# AuthLoginRequest Tests
# ---------------------------------------------------------------------------


def test_auth_login_request_valid() -> None:
    """Verify valid login request creation and password SecretStr preservation."""
    req = AuthLoginRequest(username=VALID_USERNAME, password=VALID_PASSWORD)
    assert req.username == VALID_USERNAME
    assert isinstance(req.password, SecretStr)
    assert req.password.get_secret_value() == VALID_PASSWORD
    assert VALID_PASSWORD not in repr(req)
    assert VALID_PASSWORD not in repr(req.password)
    dumped = req.model_dump()
    assert isinstance(dumped["password"], SecretStr)
    assert repr(dumped["password"]) == "SecretStr('**********')"
    assert dumped["password"].get_secret_value() == VALID_PASSWORD
    assert VALID_PASSWORD not in str(dumped)
    assert VALID_PASSWORD not in req.model_dump_json()


@pytest.mark.parametrize(
    "canonical_user",
    [
        "abc",
        "user123",
        "user.name",
        "user_name",
        "user-name",
        "u" * 64,
        "0user",
    ],
)
def test_auth_login_request_valid_canonical_usernames(canonical_user: str) -> None:
    """Verify canonical usernames matching regex are accepted without change."""
    req = AuthLoginRequest(username=canonical_user, password=VALID_PASSWORD)
    assert req.username == canonical_user


@pytest.mark.parametrize(
    "invalid_user",
    [
        "ab",  # < 3 chars
        "u" * 65,  # > 64 chars
        "-user",  # starts with dash
        "_user",  # starts with underscore
        ".user",  # starts with dot
        "User",  # uppercase
        "user!",  # punctuation
        "user@name",
        "user name",
        " user",  # leading space (no trim)
        "user ",  # trailing space (no trim)
        "éric",  # non-ASCII
        "",
        123,  # non-string
        True,
    ],
)
def test_auth_login_request_invalid_usernames(invalid_user: object) -> None:
    """Verify non-canonical usernames are rejected strictly without lower/trim coercion."""
    with pytest.raises(ValidationError):
        AuthLoginRequest(username=invalid_user, password=VALID_PASSWORD)  # type: ignore[arg-type]


@pytest.mark.parametrize(
    "invalid_pass",
    [
        "short",  # < 12 chars
        "A" * 129,  # > 128 chars
        "validpassword\x00",  # NUL byte
        "validpassword\ud800",  # surrogate code point
        123456789012,  # non-string
        True,
    ],
)
def test_auth_login_request_invalid_passwords(invalid_pass: object) -> None:
    """Verify password policy is enforced."""
    with pytest.raises(ValidationError):
        AuthLoginRequest(username=VALID_USERNAME, password=invalid_pass)  # type: ignore[arg-type]


@pytest.mark.parametrize(
    "canary_invalid_password",
    [
        "CANARY_PW",  # < 12 chars (9 chars)
        "CANARY_LONG_PW_" + "Z" * 120,  # > 128 chars (135 chars)
        "CANARY_SECRET_\x00_PASSWORD",  # NUL byte
        "CANARY_SURROGATE_\ud800_PASS",  # Surrogate code point
    ],
)
def test_auth_login_request_malformed_password_redaction_with_canary(
    canary_invalid_password: str,
) -> None:
    """Verify malformed password canaries never leak into ValidationError str or repr."""
    with pytest.raises(ValidationError) as exc_info:
        AuthLoginRequest(username=VALID_USERNAME, password=canary_invalid_password)
    err_str = str(exc_info.value)
    err_repr = repr(exc_info.value)
    assert canary_invalid_password not in err_str
    assert canary_invalid_password not in err_repr
    assert AUTH_REQUEST_ERROR_MESSAGE in err_str


def test_auth_login_request_password_unicode_exactness_and_no_hashing(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Verify password accepts Unicode, preserves exact bytes, and never calls Argon2 hashing."""
    import saraswati_api.auth.security as sec

    def bomb_hasher(*args: object, **kwargs: object) -> str:
        raise AssertionError("Argon2 hasher must NOT be called during schema validation!")

    monkeypatch.setattr(sec, "hash_password", bomb_hasher)
    monkeypatch.setattr(sec, "verify_password", bomb_hasher)
    # Also catch previously imported function references reaching the backend.
    monkeypatch.setattr(sec, "_hasher", SimpleNamespace(hash=bomb_hasher, verify=bomb_hasher))

    unicode_pw = "Password-Ünïcöde-1234!"
    req = AuthLoginRequest(username=VALID_USERNAME, password=unicode_pw)
    assert req.password.get_secret_value() == unicode_pw


# ---------------------------------------------------------------------------
# AuthBootstrapRequest Tests
# ---------------------------------------------------------------------------


def test_auth_bootstrap_request_valid() -> None:
    """Verify valid bootstrap request creation and token SecretStr preservation."""
    req = AuthBootstrapRequest(
        username=VALID_USERNAME,
        password=VALID_PASSWORD,
        bootstrap_token=VALID_TOKEN_43,
    )
    assert req.username == VALID_USERNAME
    assert req.password.get_secret_value() == VALID_PASSWORD
    assert req.bootstrap_token.get_secret_value() == VALID_TOKEN_43
    assert VALID_TOKEN_43 not in repr(req)
    assert VALID_TOKEN_43 not in repr(req.bootstrap_token)
    dumped = req.model_dump()
    assert isinstance(dumped["bootstrap_token"], SecretStr)
    assert repr(dumped["bootstrap_token"]) == "SecretStr('**********')"
    assert dumped["bootstrap_token"].get_secret_value() == VALID_TOKEN_43
    assert VALID_TOKEN_43 not in str(dumped)
    assert VALID_TOKEN_43 not in req.model_dump_json()


@pytest.mark.parametrize(
    "invalid_token",
    [
        "short",
        "A" * 42,
        "A" * 129,
        " " + VALID_TOKEN_43,
        VALID_TOKEN_43 + " ",
        "A" * 42 + "!",
        "A" * 42 + "+",
        "A" * 42 + "/",
        "A" * 42 + "=",
        "A" * 42 + "\n",
        12345,
        True,
    ],
)
def test_auth_bootstrap_request_invalid_tokens(invalid_token: object) -> None:
    """Verify bootstrap token format validation."""
    with pytest.raises(ValidationError):
        AuthBootstrapRequest(
            username=VALID_USERNAME,
            password=VALID_PASSWORD,
            bootstrap_token=invalid_token,  # type: ignore[arg-type]
        )


@pytest.mark.parametrize(
    "canary_invalid_token",
    [
        "CANARY_TOKEN_SHORT",  # < 43 chars (18 chars)
        "CANARY_TOKEN_OVERSIZED_" + "Y" * 120,  # > 128 chars (143 chars)
        "CANARY_TOKEN_INVALID_CHAR_!@#_" + "A" * 30,  # invalid chars
        " CANARY_TOKEN_WHITESPACE_" + "A" * 30,  # leading space
    ],
)
def test_auth_bootstrap_request_malformed_token_redaction_with_canary(
    canary_invalid_token: str,
) -> None:
    """Verify malformed token canaries never leak into ValidationError str or repr."""
    with pytest.raises(ValidationError) as exc_info:
        AuthBootstrapRequest(
            username=VALID_USERNAME,
            password=VALID_PASSWORD,
            bootstrap_token=canary_invalid_token,
        )
    err_str = str(exc_info.value)
    err_repr = repr(exc_info.value)
    assert canary_invalid_token not in err_str
    assert canary_invalid_token not in err_repr
    assert AUTH_REQUEST_ERROR_MESSAGE in err_str


# ---------------------------------------------------------------------------
# AuthPrincipalResponse Tests
# ---------------------------------------------------------------------------


def test_auth_principal_response_valid() -> None:
    """Verify valid principal response creation and immutability."""
    uid = uuid4()
    principal = AuthPrincipalResponse(user_id=uid, username=VALID_USERNAME)
    assert principal.user_id == uid
    assert principal.username == VALID_USERNAME

    with pytest.raises(ValidationError):
        principal.username = "bob"  # type: ignore[misc]


def test_auth_principal_response_rejects_invalid_uuid() -> None:
    """Verify invalid UUID raises ValidationError."""
    with pytest.raises(ValidationError):
        AuthPrincipalResponse(user_id="not-a-uuid", username=VALID_USERNAME)  # type: ignore[arg-type]


# ---------------------------------------------------------------------------
# AuthSessionResponse Tests
# ---------------------------------------------------------------------------


def test_auth_session_response_valid_and_serialization() -> None:
    """Verify valid session creation, token redaction in Python, and plaintext JSON serialization."""
    uid = uuid4()
    principal = AuthPrincipalResponse(user_id=uid, username=VALID_USERNAME)
    now_utc = datetime(2026, 11, 13, 16, 0, 0, tzinfo=timezone.utc)

    session = AuthSessionResponse(
        access_token=SecretStr(VALID_TOKEN_43),
        token_type="bearer",
        expires_at=now_utc,
        user=principal,
    )

    # In Python repr, access_token is omitted because repr=False
    assert VALID_TOKEN_43 not in repr(session)
    assert VALID_TOKEN_43 not in repr(session.access_token)

    # In default model_dump, access_token is masked
    dumped = session.model_dump()
    assert isinstance(dumped["access_token"], SecretStr)
    assert repr(dumped["access_token"]) == "SecretStr('**********')"
    assert dumped["access_token"].get_secret_value() == VALID_TOKEN_43
    assert VALID_TOKEN_43 not in str(dumped)

    # In JSON serialization, access_token is intentionally plaintext for client OS keyring storage
    json_str = session.model_dump_json()
    parsed = json.loads(json_str)
    assert parsed["access_token"] == VALID_TOKEN_43
    assert parsed["token_type"] == "bearer"
    assert parsed["expires_at"] == "2026-11-13T16:00:00Z"
    assert parsed["user"]["user_id"] == str(uid)
    assert parsed["user"]["username"] == VALID_USERNAME


def test_auth_session_response_normalizes_aware_non_utc() -> None:
    """Verify aware non-UTC datetimes are normalized to UTC."""
    uid = uuid4()
    principal = AuthPrincipalResponse(user_id=uid, username=VALID_USERNAME)
    # UTC-5 (EST)
    est_time = datetime(2026, 11, 13, 11, 0, 0, tzinfo=timezone(timedelta(hours=-5)))

    session = AuthSessionResponse(
        access_token=VALID_TOKEN_43,
        expires_at=est_time,
        user=principal,
    )
    assert session.expires_at.tzinfo == timezone.utc
    assert session.expires_at == datetime(2026, 11, 13, 16, 0, 0, tzinfo=timezone.utc)


def test_auth_session_response_rejects_naive_datetime() -> None:
    """Verify naive datetime is rejected."""
    uid = uuid4()
    principal = AuthPrincipalResponse(user_id=uid, username=VALID_USERNAME)
    naive_time = datetime(2026, 11, 13, 16, 0, 0)

    with pytest.raises(ValidationError) as exc_info:
        AuthSessionResponse(
            access_token=VALID_TOKEN_43,
            expires_at=naive_time,
            user=principal,
        )
    assert AUTH_REQUEST_ERROR_MESSAGE in str(exc_info.value)


def test_auth_session_response_rejects_non_bearer_token_type() -> None:
    """Verify token_type strictly accepts only 'bearer'."""
    uid = uuid4()
    principal = AuthPrincipalResponse(user_id=uid, username=VALID_USERNAME)
    with pytest.raises(ValidationError):
        AuthSessionResponse(
            access_token=VALID_TOKEN_43,
            token_type="basic",  # type: ignore[arg-type]
            expires_at=datetime.now(timezone.utc),
            user=principal,
        )


# ---------------------------------------------------------------------------
# AuthBootstrapStatusResponse Tests
# ---------------------------------------------------------------------------


def test_auth_bootstrap_status_response_strict_bool() -> None:
    """Verify available field accepts only strict booleans."""
    assert AuthBootstrapStatusResponse(available=True).available is True
    assert AuthBootstrapStatusResponse(available=False).available is False

    with pytest.raises(ValidationError):
        AuthBootstrapStatusResponse(available=1)  # type: ignore[arg-type]

    with pytest.raises(ValidationError):
        AuthBootstrapStatusResponse(available="true")  # type: ignore[arg-type]


# ---------------------------------------------------------------------------
# AuthErrorResponse Tests
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "valid_detail",
    [
        "Invalid authentication request",
        "Invalid credentials",
        "Authentication required",
        "Bootstrap unavailable",
        "Authentication busy",
        "Authentication unavailable",
        "Too many authentication requests",
    ],
)
def test_auth_error_response_valid_details(valid_detail: AUTH_ERROR_DETAIL) -> None:
    """Verify all defined error literals are accepted."""
    err_resp = AuthErrorResponse(detail=valid_detail)
    assert err_resp.detail == valid_detail


@pytest.mark.parametrize(
    "invalid_detail",
    [
        "Unauthorized",
        "Internal server error",
        "Custom error detail",
        "",
        123,
    ],
)
def test_auth_error_response_rejects_arbitrary_details(invalid_detail: object) -> None:
    """Verify arbitrary or unknown error messages are rejected."""
    with pytest.raises(ValidationError):
        AuthErrorResponse(detail=invalid_detail)  # type: ignore[arg-type]


# ---------------------------------------------------------------------------
# invalid_auth_request_payload Function Tests
# ---------------------------------------------------------------------------


def test_invalid_auth_request_payload_returns_new_constant_dict() -> None:
    """Verify invalid_auth_request_payload returns independent copies of the constant payload."""
    p1 = invalid_auth_request_payload()
    p2 = invalid_auth_request_payload()

    assert p1 == {"detail": "Invalid authentication request"}
    assert p2 == {"detail": "Invalid authentication request"}
    assert p1 is not p2

    p1["detail"] = "tampered"
    assert p2["detail"] == "Invalid authentication request"


# ---------------------------------------------------------------------------
# OpenAPI / JSON Schema Generation Tests
# ---------------------------------------------------------------------------


def test_models_json_schema_generation() -> None:
    """Verify all models generate valid OpenAPI-compatible JSON schemas without side effects."""
    login_schema = AuthLoginRequest.model_json_schema()
    assert login_schema["type"] == "object"
    assert "username" in login_schema["properties"]
    assert "password" in login_schema["properties"]

    bootstrap_schema = AuthBootstrapRequest.model_json_schema()
    assert "bootstrap_token" in bootstrap_schema["properties"]

    principal_schema = AuthPrincipalResponse.model_json_schema()
    assert "user_id" in principal_schema["properties"]
    assert "username" in principal_schema["properties"]

    session_schema = AuthSessionResponse.model_json_schema()
    assert "access_token" in session_schema["properties"]
    assert "expires_at" in session_schema["properties"]
    assert "user" in session_schema["properties"]

    status_schema = AuthBootstrapStatusResponse.model_json_schema()
    assert "available" in status_schema["properties"]

    error_schema = AuthErrorResponse.model_json_schema()
    assert "detail" in error_schema["properties"]


@pytest.mark.parametrize("fail_on_call", [1, 2])
def test_review_timezone_callback_failure_does_not_escape_or_leak(fail_on_call):
    canary = "PRIVATE_DTO_TIMEZONE_CANARY"

    class BrokenTimezone(tzinfo):
        def __init__(self):
            self.calls = 0

        def utcoffset(self, value):
            self.calls += 1
            if self.calls == fail_on_call:
                raise RuntimeError(canary)
            return timedelta(hours=1)

        def dst(self, value):
            return timedelta(0)

    expires = datetime(2026, 11, 13, 12, tzinfo=BrokenTimezone())
    with pytest.raises(ValidationError) as captured:
        AuthSessionResponse(
            access_token=VALID_TOKEN_43, expires_at=expires,
            user=AuthPrincipalResponse(user_id=uuid4(), username=VALID_USERNAME),
        )
    assert canary not in "".join(traceback.format_exception(captured.value))
    assert AUTH_REQUEST_ERROR_MESSAGE in str(captured.value)


def test_review_response_json_roundtrip_and_request_secret_masking():
    uid = uuid4()
    payload = {
        "access_token": VALID_TOKEN_43, "token_type": "bearer",
        "expires_at": "2026-11-13T12:00:00+01:00",
        "user": {"user_id": str(uid), "username": VALID_USERNAME},
    }
    response = AuthSessionResponse.model_validate_json(json.dumps(payload))
    assert response.expires_at == datetime(2026, 11, 13, 11, tzinfo=timezone.utc)
    assert response.user.user_id == uid
    assert response.model_dump(mode="json")["access_token"] == VALID_TOKEN_43
    assert isinstance(response.model_dump()["access_token"], SecretStr)
    request = AuthBootstrapRequest.model_validate_json(json.dumps({
        "username": VALID_USERNAME, "password": VALID_PASSWORD,
        "bootstrap_token": VALID_TOKEN_43,
    }))
    serialized = request.model_dump(mode="json")
    assert serialized["password"] == "**********"
    assert serialized["bootstrap_token"] == "**********"


@pytest.mark.parametrize("model", [AuthLoginRequest, AuthBootstrapRequest])
def test_review_json_request_validation_preserves_secret_values(model):
    payload = {"username": VALID_USERNAME, "password": VALID_PASSWORD}
    if model is AuthBootstrapRequest:
        payload["bootstrap_token"] = VALID_TOKEN_43
    request = model.model_validate_json(json.dumps(payload))
    assert request.password.get_secret_value() == VALID_PASSWORD
    assert VALID_PASSWORD not in request.model_dump_json()
    if model is AuthBootstrapRequest:
        assert request.bootstrap_token.get_secret_value() == VALID_TOKEN_43
        assert VALID_TOKEN_43 not in request.model_dump_json()


@pytest.mark.parametrize("expires", ["2026-11-13T12:00:00", "PRIVATE_JSON_TIME_CANARY"])
def test_review_json_expiration_rejects_naive_or_invalid_strings_without_leak(expires):
    payload = {
        "access_token": VALID_TOKEN_43, "expires_at": expires,
        "user": {"user_id": str(uuid4()), "username": VALID_USERNAME},
    }
    with pytest.raises(ValidationError) as captured:
        AuthSessionResponse.model_validate_json(json.dumps(payload))
    assert "PRIVATE_JSON_TIME_CANARY" not in str(captured.value)
    assert VALID_TOKEN_43 not in str(captured.value)


@pytest.mark.parametrize(
    "iso_str",
    [
        "2026-11-13T16:00:00Z",
        "2026-11-13T16:00:00+00:00",
        "2026-11-13T11:00:00-05:00",
    ],
)
def test_auth_session_response_python_rejects_string_expires_at(iso_str: str) -> None:
    """Verify Python validation strictly rejects string expires_at even when valid ISO."""
    uid = uuid4()
    principal = AuthPrincipalResponse(user_id=uid, username=VALID_USERNAME)
    with pytest.raises(ValidationError) as exc_info:
        AuthSessionResponse(
            access_token=VALID_TOKEN_43,
            expires_at=iso_str,  # type: ignore[arg-type]
            user=principal,
        )
    assert AUTH_REQUEST_ERROR_MESSAGE in str(exc_info.value)


def test_auth_session_response_json_normalizes_aware_offsets() -> None:
    """Verify JSON validation normalizes aware non-UTC offsets to UTC."""
    uid = uuid4()
    payload = {
        "access_token": VALID_TOKEN_43,
        "token_type": "bearer",
        "expires_at": "2026-11-13T11:00:00-05:00",
        "user": {"user_id": str(uid), "username": VALID_USERNAME},
    }
    resp = AuthSessionResponse.model_validate_json(json.dumps(payload))
    assert resp.expires_at.tzinfo == timezone.utc
    assert resp.expires_at == datetime(2026, 11, 13, 16, 0, 0, tzinfo=timezone.utc)


def test_json_unknown_fields_rejected_without_canary_leakage() -> None:
    """Verify unknown fields in JSON payload are rejected without leaking canary keys or values."""
    payload = {
        "username": VALID_USERNAME,
        "password": VALID_PASSWORD,
        CANARY_MALICIOUS_KEY: CANARY_MALICIOUS_VAL,
    }
    with pytest.raises(ValidationError) as exc_info:
        AuthLoginRequest.model_validate_json(json.dumps(payload))
    err_str = str(exc_info.value)
    assert CANARY_MALICIOUS_KEY not in err_str
    assert CANARY_MALICIOUS_VAL not in err_str
    assert AUTH_REQUEST_ERROR_MESSAGE in err_str
