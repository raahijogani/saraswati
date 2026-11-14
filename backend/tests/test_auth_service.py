"""Tests for AuthService and AuthServiceError bounded authentication service.

Validates:
- Exact public API exports (__all__) and typed AuthServiceError behavior.
- Constant repr with no credential, factory, or secret leakage.
- fail-closed bootstrap_status without database when disabled.
- Advisory and locking bootstrap availability checks and atomic account+session commit.
- Immediate fail-closed on wrong or disabled bootstrap token before hashing or DB writes.
- Argon2id password hashing and constant-time token verification outside DB transactions.
- Rejection of invalid request types with unavailable (no loose dict coercion).
- Masked Python reprs for DTOs while preserving plaintext JSON serialization.
- Login authentication, uniform unknown/wrong error responses, and single dummy verify.
- Fail-closed stale credential recheck before minting login session.
- Session authentication against database clock with strict token format validation before SQL.
- Idempotent logout without account existence oracle, revoking only the targeted session.
- Process-local concurrency saturation mapped to Authentication busy.
- Canary redaction across all exception traces and boundaries.
- Propagation of BaseException (e.g. KeyboardInterrupt) without swallowing.
- Private UUID schema isolation on PostgreSQL.
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
import os
import traceback
from typing import Any
import uuid

from pydantic import SecretStr
import pytest
from sqlalchemy import func, select, text
from sqlalchemy.orm import Session, sessionmaker

from saraswati_api.auth.config import AuthSettings
from saraswati_api.auth.database import (
    create_auth_engine,
    create_auth_session_factory,
)
from saraswati_api.auth.schemas import (
    AuthBootstrapRequest,
    AuthBootstrapStatusResponse,
    AuthLoginRequest,
    AuthPrincipalResponse,
    AuthSessionResponse,
)
from saraswati_api.auth.security import (
    AUTH_BUSY_MESSAGE,
    AUTH_SEMAPHORE,
    DUMMY_PASSWORD_HASH,
    AuthSecurityError,
    session_token_digest,
)
from saraswati_api.auth.service import (
    AuthService,
    AuthServiceError,
    _get_db_now,
)
from saraswati_db.auth_models import (
    AuthBootstrapState,
    AuthCredential,
    AuthSession,
)
from saraswati_db.auth_repository import (
    AuthBootstrapClosedError,
    AuthPrincipal,
    AuthRepository,
    AuthStateError,
)
from saraswati_db.models import Base, User


AUTH_TABLES = [
    User.__table__,
    AuthCredential.__table__,
    AuthSession.__table__,
    AuthBootstrapState.__table__,
]

VALID_BOOTSTRAP_TOKEN_STR = "A" * 43
VALID_BOOTSTRAP_TOKEN = SecretStr(VALID_BOOTSTRAP_TOKEN_STR)
VALID_PASSWORD_STR = "SecurePass123!@#"
VALID_PASSWORD = SecretStr(VALID_PASSWORD_STR)
VALID_USERNAME = "testuser"


@pytest.fixture
def isolated_db():
    """Provide an isolated PostgreSQL schema per test with seeded singleton id=1."""
    db_url = os.environ.get("DATABASE_URL")
    if not db_url:
        pytest.skip("DATABASE_URL not set; skipping real PostgreSQL test")

    engine = create_auth_engine()
    schema_name = f"test_svc_{uuid.uuid4().hex}"
    try:
        with engine.connect() as conn:
            conn.execute(text(f'CREATE SCHEMA "{schema_name}"'))
            conn.commit()

        translated_engine = engine.execution_options(
            schema_translate_map={None: schema_name}
        )
        Base.metadata.create_all(bind=translated_engine, tables=AUTH_TABLES)

        factory = create_auth_session_factory(translated_engine)
        with factory.begin() as seed_session:
            seed_session.add(AuthBootstrapState(id=1, completed_at=None))

        yield translated_engine, factory, schema_name
    finally:
        try:
            with engine.connect() as conn:
                conn.execute(text(f'DROP SCHEMA IF EXISTS "{schema_name}" CASCADE'))
                conn.commit()
        finally:
            engine.dispose()


# =============================================================================
# 1. Public API exports & AuthServiceError behavior
# =============================================================================

def test_public_api_exports() -> None:
    """Verify exact public exports and class inheritance."""
    import saraswati_api.auth.service as service_mod

    assert sorted(service_mod.__all__) == sorted(["AuthService", "AuthServiceError"])
    assert issubclass(AuthServiceError, RuntimeError)


def test_auth_service_error_whitelist_and_details() -> None:
    """Verify code whitelist, mapped details, and fallback to unavailable."""
    code_map = {
        "credentials": "Invalid credentials",
        "bootstrap": "Bootstrap unavailable",
        "required": "Authentication required",
        "busy": "Authentication busy",
        "unavailable": "Authentication unavailable",
    }
    for code, expected_detail in code_map.items():
        err = AuthServiceError(code)
        assert err.code == code
        assert err.detail == expected_detail
        assert str(err) == expected_detail
        assert repr(err) == f"AuthServiceError({expected_detail!r})"
        assert err.args == (expected_detail,)
        assert err.__cause__ is None

    # Default constructor code is unavailable
    default_err = AuthServiceError()
    assert default_err.code == "unavailable"
    assert default_err.detail == "Authentication unavailable"
    assert str(default_err) == "Authentication unavailable"

    # Whitelist enforcement: any non-whitelisted code falls back to unavailable
    for invalid_code in ["unknown", "other", "", "CREDENTIALS", 123, None, object()]:
        err = AuthServiceError(invalid_code)  # type: ignore[arg-type]
        assert err.code == "unavailable"
        assert err.detail == "Authentication unavailable"
        assert str(err) == "Authentication unavailable"
        assert repr(err) == "AuthServiceError('Authentication unavailable')"
        assert err.args == ("Authentication unavailable",)


def test_auth_service_error_args_repr_suppress_user_input() -> None:
    """Verify extra args or injected strings are ignored and never appear in args/repr."""
    canary = "MALICIOUS_CANARY_USER_INPUT_SECRET"
    err = AuthServiceError("credentials", canary, 999)  # type: ignore[arg-type]
    assert err.code == "credentials"
    assert err.detail == "Invalid credentials"
    assert canary not in str(err)
    assert canary not in repr(err)
    assert canary not in str(err.args)
    assert err.args == ("Invalid credentials",)
    assert repr(err) == "AuthServiceError('Invalid credentials')"


def test_auth_service_error_readonly_properties() -> None:
    """Verify code and detail properties are readonly."""
    err = AuthServiceError("required")
    with pytest.raises(AttributeError):
        err.code = "busy"  # type: ignore[misc]
    with pytest.raises(AttributeError):
        err.detail = "Other"  # type: ignore[misc]


def test_auth_service_error_no_diagnostic_payloads() -> None:
    """Verify absence of Pydantic-like .errors() or diagnostic JSON methods."""
    err = AuthServiceError("required")
    assert not hasattr(err, "errors")
    assert not hasattr(err, "json")


# =============================================================================
# 2. AuthService constructor & repr
# =============================================================================

def test_auth_service_constructor_validation(isolated_db) -> None:
    """Verify AuthService validates session_factory and settings types."""
    _, factory, _ = isolated_db
    settings = AuthSettings(bootstrap_token=VALID_BOOTSTRAP_TOKEN)

    # Valid construction
    service = AuthService(session_factory=factory, settings=settings)
    assert repr(service) == "AuthService()"

    # Invalid session_factory raises AuthServiceError('unavailable')
    for invalid_factory in [None, "not_factory", 123, object(), True]:
        with pytest.raises(AuthServiceError) as exc_info:
            AuthService(session_factory=invalid_factory, settings=settings)  # type: ignore[arg-type]
        assert exc_info.value.code == "unavailable"

    # Invalid settings raises AuthServiceError('unavailable')
    for invalid_settings in [None, "not_settings", {}, 123, object()]:
        with pytest.raises(AuthServiceError) as exc_info:
            AuthService(session_factory=factory, settings=invalid_settings)  # type: ignore[arg-type]
        assert exc_info.value.code == "unavailable"


def test_auth_service_repr_constant() -> None:
    """Verify AuthService repr contains no factory, settings, or secret."""
    engine = create_auth_engine()
    try:
        factory = create_auth_session_factory(engine)
        secret_token = "SECRET_CANARY_TOKEN_ABCDEF_123456789012345678"
        settings = AuthSettings(bootstrap_token=SecretStr(secret_token))
        service = AuthService(session_factory=factory, settings=settings)
        rep = repr(service)
        assert rep == "AuthService()"
        assert secret_token not in rep
        assert "factory" not in rep.lower()
        assert "settings" not in rep.lower()
    finally:
        engine.dispose()


# =============================================================================
# 3. bootstrap_status
# =============================================================================

def test_bootstrap_status_disabled_no_db(isolated_db, monkeypatch: pytest.MonkeyPatch) -> None:
    """Verify bootstrap_status returns available=False WITHOUT DB when token is None."""
    _, factory, _ = isolated_db
    settings = AuthSettings(bootstrap_token=None)

    service = AuthService(
        session_factory=factory,
        settings=settings,
    )

    def mock_forbidden_factory(*args: Any, **kwargs: Any) -> Any:
        raise AssertionError("Database session factory was unexpectedly invoked!")

    monkeypatch.setattr(service, "_session_factory", mock_forbidden_factory)

    status = service.bootstrap_status()
    assert isinstance(status, AuthBootstrapStatusResponse)
    assert status.available is False


def test_bootstrap_status_configured_open(isolated_db) -> None:
    """Verify bootstrap_status returns available=True when singleton is open."""
    _, factory, _ = isolated_db
    settings = AuthSettings(bootstrap_token=VALID_BOOTSTRAP_TOKEN)
    service = AuthService(session_factory=factory, settings=settings)

    status = service.bootstrap_status()
    assert isinstance(status, AuthBootstrapStatusResponse)
    assert status.available is True


def test_bootstrap_status_configured_closed(isolated_db) -> None:
    """Verify bootstrap_status returns available=False when completed_at is set."""
    _, factory, schema_name = isolated_db
    with factory.begin() as session:
        session.execute(
            text(f'UPDATE "{schema_name}".auth_bootstrap_state SET completed_at = clock_timestamp() WHERE id = 1')
        )

    settings = AuthSettings(bootstrap_token=VALID_BOOTSTRAP_TOKEN)
    service = AuthService(session_factory=factory, settings=settings)

    status = service.bootstrap_status()
    assert isinstance(status, AuthBootstrapStatusResponse)
    assert status.available is False


def test_bootstrap_status_missing_state_fails_closed(isolated_db) -> None:
    """Verify bootstrap_status raises unavailable when singleton row is missing."""
    _, factory, schema_name = isolated_db
    with factory.begin() as session:
        session.execute(text(f'DELETE FROM "{schema_name}".auth_bootstrap_state WHERE id = 1'))

    settings = AuthSettings(bootstrap_token=VALID_BOOTSTRAP_TOKEN)
    service = AuthService(session_factory=factory, settings=settings)

    with pytest.raises(AuthServiceError) as exc_info:
        service.bootstrap_status()
    assert exc_info.value.code == "unavailable"
    assert exc_info.value.detail == "Authentication unavailable"


def test_bootstrap_status_inconsistent_state_fails_closed(isolated_db) -> None:
    """Verify bootstrap_status raises unavailable when credentials exist while open."""
    _, factory, schema_name = isolated_db
    user_id = uuid.uuid4()
    with factory.begin() as session:
        session.execute(text(f'INSERT INTO "{schema_name}".users (id) VALUES (:u)'), {"u": user_id})
        session.execute(
            text(
                f'INSERT INTO "{schema_name}".auth_credentials (user_id, username, password_hash) '
                f"VALUES (:u, 'inconsistent', :h)"
            ),
            {"u": user_id, "h": DUMMY_PASSWORD_HASH},
        )

    settings = AuthSettings(bootstrap_token=VALID_BOOTSTRAP_TOKEN)
    service = AuthService(session_factory=factory, settings=settings)

    status = service.bootstrap_status()
    # has_credentials check causes repo.is_bootstrap_available() to return False
    assert status.available is False


def test_bootstrap_status_db_failure_fails_unavailable(isolated_db, monkeypatch: pytest.MonkeyPatch) -> None:
    """Verify DB failure during bootstrap_status raises unavailable."""
    _, factory, _ = isolated_db
    settings = AuthSettings(bootstrap_token=VALID_BOOTSTRAP_TOKEN)
    service = AuthService(session_factory=factory, settings=settings)

    def mock_is_avail(self_repo: Any) -> bool:
        raise RuntimeError("DB connection failure")

    monkeypatch.setattr(AuthRepository, "is_bootstrap_available", mock_is_avail)

    with pytest.raises(AuthServiceError) as exc_info:
        service.bootstrap_status()
    assert exc_info.value.code == "unavailable"


# =============================================================================
# 4. bootstrap
# =============================================================================

def test_bootstrap_disabled_token_fails_before_hash_or_writes(isolated_db, monkeypatch: pytest.MonkeyPatch) -> None:
    """Verify disabled bootstrap token fails with code bootstrap without hashing or writes."""
    _, factory, schema_name = isolated_db
    settings = AuthSettings(bootstrap_token=None)
    service = AuthService(session_factory=factory, settings=settings)

    def mock_hash(pwd: str) -> str:
        raise AssertionError("hash_password was invoked when bootstrap is disabled!")

    monkeypatch.setattr("saraswati_api.auth.service.hash_password", mock_hash)

    request = AuthBootstrapRequest(
        username=VALID_USERNAME,
        password=VALID_PASSWORD,
        bootstrap_token=VALID_BOOTSTRAP_TOKEN,
    )
    with pytest.raises(AuthServiceError) as exc_info:
        service.bootstrap(request)
    assert exc_info.value.code == "bootstrap"
    assert exc_info.value.detail == "Bootstrap unavailable"

    # Confirm no state changes
    with factory() as session:
        count = session.execute(text(f'SELECT count(*) FROM "{schema_name}".users')).scalar_one()
        assert count == 0


def test_bootstrap_wrong_token_fails_before_hash_or_writes(isolated_db, monkeypatch: pytest.MonkeyPatch) -> None:
    """Verify wrong candidate token fails with code bootstrap without hashing or writes."""
    _, factory, schema_name = isolated_db
    settings = AuthSettings(bootstrap_token=VALID_BOOTSTRAP_TOKEN)
    service = AuthService(session_factory=factory, settings=settings)

    def mock_hash(pwd: str) -> str:
        raise AssertionError("hash_password was invoked with wrong token!")

    monkeypatch.setattr("saraswati_api.auth.service.hash_password", mock_hash)

    wrong_token = SecretStr("B" * 43)
    request = AuthBootstrapRequest(
        username=VALID_USERNAME,
        password=VALID_PASSWORD,
        bootstrap_token=wrong_token,
    )
    with pytest.raises(AuthServiceError) as exc_info:
        service.bootstrap(request)
    assert exc_info.value.code == "bootstrap"
    assert exc_info.value.detail == "Bootstrap unavailable"

    with factory() as session:
        count = session.execute(text(f'SELECT count(*) FROM "{schema_name}".users')).scalar_one()
        assert count == 0


def test_bootstrap_already_closed_fails_before_argon(isolated_db, monkeypatch: pytest.MonkeyPatch) -> None:
    """Verify closed bootstrap state fails advisory check with code bootstrap before Argon."""
    _, factory, schema_name = isolated_db
    with factory.begin() as session:
        session.execute(
            text(f'UPDATE "{schema_name}".auth_bootstrap_state SET completed_at = clock_timestamp() WHERE id = 1')
        )

    settings = AuthSettings(bootstrap_token=VALID_BOOTSTRAP_TOKEN)
    service = AuthService(session_factory=factory, settings=settings)

    def mock_hash(pwd: str) -> str:
        raise AssertionError("hash_password was invoked when bootstrap was already closed!")

    monkeypatch.setattr("saraswati_api.auth.service.hash_password", mock_hash)

    request = AuthBootstrapRequest(
        username=VALID_USERNAME,
        password=VALID_PASSWORD,
        bootstrap_token=VALID_BOOTSTRAP_TOKEN,
    )
    with pytest.raises(AuthServiceError) as exc_info:
        service.bootstrap(request)
    assert exc_info.value.code == "bootstrap"


def test_bootstrap_success_and_redaction(isolated_db) -> None:
    """Verify successful bootstrap creates account, session, sets completed_at, and masks token."""
    _, factory, schema_name = isolated_db
    settings = AuthSettings(session_ttl_seconds=3600, bootstrap_token=VALID_BOOTSTRAP_TOKEN)
    service = AuthService(session_factory=factory, settings=settings)

    request = AuthBootstrapRequest(
        username=VALID_USERNAME,
        password=VALID_PASSWORD,
        bootstrap_token=VALID_BOOTSTRAP_TOKEN,
    )
    response = service.bootstrap(request)

    assert isinstance(response, AuthSessionResponse)
    assert response.token_type == "bearer"
    assert response.user.username == VALID_USERNAME
    assert isinstance(response.user.user_id, uuid.UUID)
    assert response.expires_at.tzinfo == timezone.utc

    # Plaintext token accessible via SecretStr or JSON serialization
    plaintext_token = response.access_token.get_secret_value()
    assert len(plaintext_token) == 43
    json_serialized = response.model_dump_json()
    assert plaintext_token in json_serialized

    # Plaintext token masked in python repr
    rep = repr(response)
    assert plaintext_token not in rep
    assert VALID_PASSWORD_STR not in rep

    # Verify database persistence in isolated schema
    with factory() as session:
        # Completed_at is now set
        completed_at = session.execute(
            text(f'SELECT completed_at FROM "{schema_name}".auth_bootstrap_state WHERE id = 1')
        ).scalar_one()
        assert completed_at is not None

        # User row exists
        user_row = session.execute(
            text(f'SELECT id FROM "{schema_name}".users WHERE id = :u'),
            {"u": response.user.user_id},
        ).first()
        assert user_row is not None

        # AuthCredential stores Argon2 hash, NOT plaintext password
        cred_row = session.execute(
            text(f'SELECT username, password_hash FROM "{schema_name}".auth_credentials WHERE user_id = :u'),
            {"u": response.user.user_id},
        ).first()
        assert cred_row is not None
        assert cred_row.username == VALID_USERNAME
        assert cred_row.password_hash.startswith("$argon2id$")
        assert VALID_PASSWORD_STR not in cred_row.password_hash

        # AuthSession stores SHA-256 digest, NOT plaintext token
        sess_row = session.execute(
            text(f'SELECT user_id, token_digest, expires_at FROM "{schema_name}".auth_sessions WHERE user_id = :u'),
            {"u": response.user.user_id},
        ).first()
        assert sess_row is not None
        expected_digest = session_token_digest(plaintext_token)
        assert sess_row.token_digest == expected_digest
        assert plaintext_token not in sess_row.token_digest


def test_bootstrap_closed_forever_after_delete_own_users(isolated_db) -> None:
    """Verify bootstrap remains closed forever after deleting all users."""
    _, factory, schema_name = isolated_db
    settings = AuthSettings(bootstrap_token=VALID_BOOTSTRAP_TOKEN)
    service = AuthService(session_factory=factory, settings=settings)

    request = AuthBootstrapRequest(
        username=VALID_USERNAME,
        password=VALID_PASSWORD,
        bootstrap_token=VALID_BOOTSTRAP_TOKEN,
    )
    service.bootstrap(request)

    # Delete all users/credentials from private schema
    with factory.begin() as session:
        session.execute(text(f'DELETE FROM "{schema_name}".users'))

    # bootstrap_status still reports available=False
    status = service.bootstrap_status()
    assert status.available is False

    # bootstrap attempt still raises code bootstrap
    with pytest.raises(AuthServiceError) as exc_info:
        service.bootstrap(request)
    assert exc_info.value.code == "bootstrap"


def test_bootstrap_forced_failure_rolls_back_atomic(isolated_db, monkeypatch: pytest.MonkeyPatch) -> None:
    """Verify failure during transaction rolls back user, credentials, state, and session."""
    _, factory, schema_name = isolated_db
    settings = AuthSettings(bootstrap_token=VALID_BOOTSTRAP_TOKEN)
    service = AuthService(session_factory=factory, settings=settings)

    # Force create_session to fail inside the transaction
    def mock_create_session(self_repo: Any, *args: Any, **kwargs: Any) -> Any:
        raise RuntimeError("Simulated create_session failure")

    monkeypatch.setattr(AuthRepository, "create_session", mock_create_session)

    request = AuthBootstrapRequest(
        username=VALID_USERNAME,
        password=VALID_PASSWORD,
        bootstrap_token=VALID_BOOTSTRAP_TOKEN,
    )
    with pytest.raises(AuthServiceError) as exc_info:
        service.bootstrap(request)
    assert exc_info.value.code == "unavailable"

    # Confirm complete atomic rollback
    with factory() as session:
        completed_at = session.execute(
            text(f'SELECT completed_at FROM "{schema_name}".auth_bootstrap_state WHERE id = 1')
        ).scalar_one()
        assert completed_at is None
        users_count = session.execute(text(f'SELECT count(*) FROM "{schema_name}".users')).scalar_one()
        assert users_count == 0
        creds_count = session.execute(text(f'SELECT count(*) FROM "{schema_name}".auth_credentials')).scalar_one()
        assert creds_count == 0
        sess_count = session.execute(text(f'SELECT count(*) FROM "{schema_name}".auth_sessions')).scalar_one()
        assert sess_count == 0


def test_bootstrap_rejects_invalid_request_type(isolated_db) -> None:
    """Verify passing non-AuthBootstrapRequest raises unavailable."""
    _, factory, _ = isolated_db
    settings = AuthSettings(bootstrap_token=VALID_BOOTSTRAP_TOKEN)
    service = AuthService(session_factory=factory, settings=settings)

    for invalid_req in [
        {"username": VALID_USERNAME, "password": VALID_PASSWORD_STR, "bootstrap_token": VALID_BOOTSTRAP_TOKEN_STR},
        None,
        123,
        "request",
    ]:
        with pytest.raises(AuthServiceError) as exc_info:
            service.bootstrap(invalid_req)  # type: ignore[arg-type]
        assert exc_info.value.code == "unavailable"


# =============================================================================
# 5. login
# =============================================================================

def test_login_success(isolated_db) -> None:
    """Verify successful login returns session response with TTL-based expiration."""
    _, factory, schema_name = isolated_db
    settings = AuthSettings(session_ttl_seconds=7200, bootstrap_token=VALID_BOOTSTRAP_TOKEN)
    service = AuthService(session_factory=factory, settings=settings)

    # Bootstrap initial user
    boot_req = AuthBootstrapRequest(
        username=VALID_USERNAME,
        password=VALID_PASSWORD,
        bootstrap_token=VALID_BOOTSTRAP_TOKEN,
    )
    boot_resp = service.bootstrap(boot_req)

    # Login
    login_req = AuthLoginRequest(username=VALID_USERNAME, password=VALID_PASSWORD)
    login_resp = service.login(login_req)

    assert isinstance(login_resp, AuthSessionResponse)
    assert login_resp.user.user_id == boot_resp.user.user_id
    assert login_resp.user.username == VALID_USERNAME
    assert login_resp.expires_at.tzinfo == timezone.utc

    # Fresh session token distinct from bootstrap session
    assert (
        login_resp.access_token.get_secret_value()
        != boot_resp.access_token.get_secret_value()
    )


def test_login_wrong_password_and_unknown_user_same_error(isolated_db) -> None:
    """Verify wrong password and unknown user return exact same code credentials."""
    _, factory, _ = isolated_db
    settings = AuthSettings(bootstrap_token=VALID_BOOTSTRAP_TOKEN)
    service = AuthService(session_factory=factory, settings=settings)

    boot_req = AuthBootstrapRequest(
        username=VALID_USERNAME,
        password=VALID_PASSWORD,
        bootstrap_token=VALID_BOOTSTRAP_TOKEN,
    )
    service.bootstrap(boot_req)

    # 1. Wrong password
    wrong_req = AuthLoginRequest(username=VALID_USERNAME, password=SecretStr("WrongPassword123!"))
    with pytest.raises(AuthServiceError) as exc_wrong:
        service.login(wrong_req)
    assert exc_wrong.value.code == "credentials"
    assert exc_wrong.value.detail == "Invalid credentials"

    # 2. Unknown user
    unknown_req = AuthLoginRequest(username="unknownuser", password=VALID_PASSWORD)
    with pytest.raises(AuthServiceError) as exc_unknown:
        service.login(unknown_req)
    assert exc_unknown.value.code == "credentials"
    assert exc_unknown.value.detail == "Invalid credentials"

    assert exc_wrong.value.code == exc_unknown.value.code
    assert exc_wrong.value.detail == exc_unknown.value.detail


def test_login_unknown_user_denied_even_if_verify_returns_true(isolated_db, monkeypatch: pytest.MonkeyPatch) -> None:
    """Verify unknown user login is denied even if verify_password spy returns True."""
    _, factory, _ = isolated_db
    settings = AuthSettings(bootstrap_token=VALID_BOOTSTRAP_TOKEN)
    service = AuthService(session_factory=factory, settings=settings)

    calls: list[tuple[str, str | None]] = []

    def spy_verify(password: str, password_hash: str | None) -> bool:
        calls.append((password, password_hash))
        return True  # Spy incorrectly returns True for unknown user

    monkeypatch.setattr("saraswati_api.auth.service.verify_password", spy_verify)

    unknown_req = AuthLoginRequest(username="unknownuser", password=VALID_PASSWORD)
    with pytest.raises(AuthServiceError) as exc_info:
        service.login(unknown_req)

    assert exc_info.value.code == "credentials"
    assert exc_info.value.detail == "Invalid credentials"
    assert len(calls) == 1
    assert calls[0][1] is None  # Candidate hash was None for unknown user


def test_login_stale_credential_recheck_fails_closed(isolated_db, monkeypatch: pytest.MonkeyPatch) -> None:
    """Verify intervening credential mutation between read and session write fails closed."""
    _, factory, schema_name = isolated_db
    settings = AuthSettings(bootstrap_token=VALID_BOOTSTRAP_TOKEN)
    service = AuthService(session_factory=factory, settings=settings)

    boot_req = AuthBootstrapRequest(
        username=VALID_USERNAME,
        password=VALID_PASSWORD,
        bootstrap_token=VALID_BOOTSTRAP_TOKEN,
    )
    service.bootstrap(boot_req)

    # Intercept verify_password to mutate the password_hash in DB before step 3
    def mutating_verify(password: str, password_hash: str | None) -> bool:
        # Mutate the credential in the DB during verification
        with factory.begin() as session:
            session.execute(
                text(
                    f'UPDATE "{schema_name}".auth_credentials '
                    f"SET password_hash = :new_hash WHERE username = :u"
                ),
                {"new_hash": DUMMY_PASSWORD_HASH, "u": VALID_USERNAME},
            )
        return True

    monkeypatch.setattr("saraswati_api.auth.service.verify_password", mutating_verify)

    login_req = AuthLoginRequest(username=VALID_USERNAME, password=VALID_PASSWORD)
    with pytest.raises(AuthServiceError) as exc_info:
        service.login(login_req)
    assert exc_info.value.code == "credentials"


def test_login_rejects_invalid_request_type(isolated_db) -> None:
    """Verify passing non-AuthLoginRequest raises unavailable."""
    _, factory, _ = isolated_db
    settings = AuthSettings(bootstrap_token=VALID_BOOTSTRAP_TOKEN)
    service = AuthService(session_factory=factory, settings=settings)

    for invalid_req in [{"username": VALID_USERNAME, "password": VALID_PASSWORD_STR}, None, 123]:
        with pytest.raises(AuthServiceError) as exc_info:
            service.login(invalid_req)  # type: ignore[arg-type]
        assert exc_info.value.code == "unavailable"


# =============================================================================
# 6. authenticate
# =============================================================================

def test_authenticate_valid(isolated_db) -> None:
    """Verify authenticate returns valid AuthPrincipalResponse."""
    _, factory, _ = isolated_db
    settings = AuthSettings(bootstrap_token=VALID_BOOTSTRAP_TOKEN)
    service = AuthService(session_factory=factory, settings=settings)

    boot_req = AuthBootstrapRequest(
        username=VALID_USERNAME,
        password=VALID_PASSWORD,
        bootstrap_token=VALID_BOOTSTRAP_TOKEN,
    )
    boot_resp = service.bootstrap(boot_req)
    token = boot_resp.access_token.get_secret_value()

    principal = service.authenticate(token)
    assert isinstance(principal, AuthPrincipalResponse)
    assert principal.user_id == boot_resp.user.user_id
    assert principal.username == VALID_USERNAME
    assert not hasattr(principal, "password_hash")


def test_authenticate_token_format_before_sql(isolated_db, monkeypatch: pytest.MonkeyPatch) -> None:
    """Verify malformed tokens raise code required without SQL execution."""
    _, factory, _ = isolated_db
    settings = AuthSettings(bootstrap_token=VALID_BOOTSTRAP_TOKEN)
    service = AuthService(session_factory=factory, settings=settings)

    def mock_factory() -> Any:
        raise AssertionError("Session factory was invoked for invalid token format!")

    monkeypatch.setattr(service, "_session_factory", mock_factory)

    for invalid_token in ["short", "a" * 42, "invalid chars!!@@##$$%%^^&&**(())", 123, None]:
        with pytest.raises(AuthServiceError) as exc_info:
            service.authenticate(invalid_token)  # type: ignore[arg-type]
        assert exc_info.value.code == "required"
        assert exc_info.value.detail == "Authentication required"


def test_authenticate_missing_token_raises_required(isolated_db) -> None:
    """Verify unknown valid-format token raises code required."""
    _, factory, _ = isolated_db
    settings = AuthSettings(bootstrap_token=VALID_BOOTSTRAP_TOKEN)
    service = AuthService(session_factory=factory, settings=settings)

    unknown_token = "u" * 43
    with pytest.raises(AuthServiceError) as exc_info:
        service.authenticate(unknown_token)
    assert exc_info.value.code == "required"


def test_authenticate_expired_session_raises_required(isolated_db) -> None:
    """Verify expired session raises code required."""
    _, factory, schema_name = isolated_db
    settings = AuthSettings(bootstrap_token=VALID_BOOTSTRAP_TOKEN)
    service = AuthService(session_factory=factory, settings=settings)

    boot_resp = service.bootstrap(
        AuthBootstrapRequest(
            username=VALID_USERNAME,
            password=VALID_PASSWORD,
            bootstrap_token=VALID_BOOTSTRAP_TOKEN,
        )
    )
    token = boot_resp.access_token.get_secret_value()
    digest = session_token_digest(token)

    # Force session expiry in the past (keeping created_at before expires_at)
    with factory.begin() as session:
        session.execute(
            text(
                f'UPDATE "{schema_name}".auth_sessions '
                f"SET created_at = clock_timestamp() - interval '2 hour', "
                f"    expires_at = clock_timestamp() - interval '1 hour' "
                f"WHERE token_digest = :d"
            ),
            {"d": digest},
        )

    with pytest.raises(AuthServiceError) as exc_info:
        service.authenticate(token)
    assert exc_info.value.code == "required"


def test_authenticate_revoked_session_raises_required(isolated_db) -> None:
    """Verify revoked session raises code required."""
    _, factory, schema_name = isolated_db
    settings = AuthSettings(bootstrap_token=VALID_BOOTSTRAP_TOKEN)
    service = AuthService(session_factory=factory, settings=settings)

    boot_resp = service.bootstrap(
        AuthBootstrapRequest(
            username=VALID_USERNAME,
            password=VALID_PASSWORD,
            bootstrap_token=VALID_BOOTSTRAP_TOKEN,
        )
    )
    token = boot_resp.access_token.get_secret_value()
    digest = session_token_digest(token)

    with factory.begin() as session:
        session.execute(
            text(
                f'UPDATE "{schema_name}".auth_sessions '
                f"SET revoked_at = clock_timestamp() "
                f"WHERE token_digest = :d"
            ),
            {"d": digest},
        )

    with pytest.raises(AuthServiceError) as exc_info:
        service.authenticate(token)
    assert exc_info.value.code == "required"


def test_authenticate_missing_credential_raises_required(isolated_db) -> None:
    """Verify deleted credential for existing session raises code required."""
    _, factory, schema_name = isolated_db
    settings = AuthSettings(bootstrap_token=VALID_BOOTSTRAP_TOKEN)
    service = AuthService(session_factory=factory, settings=settings)

    boot_resp = service.bootstrap(
        AuthBootstrapRequest(
            username=VALID_USERNAME,
            password=VALID_PASSWORD,
            bootstrap_token=VALID_BOOTSTRAP_TOKEN,
        )
    )
    token = boot_resp.access_token.get_secret_value()

    # Delete credential
    with factory.begin() as session:
        session.execute(
            text(f'DELETE FROM "{schema_name}".auth_credentials WHERE user_id = :u'),
            {"u": boot_resp.user.user_id},
        )

    with pytest.raises(AuthServiceError) as exc_info:
        service.authenticate(token)
    assert exc_info.value.code == "required"


def test_authenticate_db_failure_raises_unavailable(isolated_db, monkeypatch: pytest.MonkeyPatch) -> None:
    """Verify DB failure raises code unavailable without fallback identity."""
    _, factory, _ = isolated_db
    settings = AuthSettings(bootstrap_token=VALID_BOOTSTRAP_TOKEN)
    service = AuthService(session_factory=factory, settings=settings)

    def mock_resolve(self_repo: Any, digest: str) -> Any:
        raise RuntimeError("Database query failed")

    monkeypatch.setattr(AuthRepository, "resolve_session", mock_resolve)

    with pytest.raises(AuthServiceError) as exc_info:
        service.authenticate("A" * 43)
    assert exc_info.value.code == "unavailable"


# =============================================================================
# 7. logout
# =============================================================================

def test_logout_valid(isolated_db) -> None:
    """Verify logout revokes active session."""
    _, factory, schema_name = isolated_db
    settings = AuthSettings(bootstrap_token=VALID_BOOTSTRAP_TOKEN)
    service = AuthService(session_factory=factory, settings=settings)

    boot_resp = service.bootstrap(
        AuthBootstrapRequest(
            username=VALID_USERNAME,
            password=VALID_PASSWORD,
            bootstrap_token=VALID_BOOTSTRAP_TOKEN,
        )
    )
    token = boot_resp.access_token.get_secret_value()
    digest = session_token_digest(token)

    res = service.logout(token)
    assert res is None

    # Check revoked_at is set in DB
    with factory() as session:
        revoked_at = session.execute(
            text(f'SELECT revoked_at FROM "{schema_name}".auth_sessions WHERE token_digest = :d'),
            {"d": digest},
        ).scalar_one()
        assert revoked_at is not None

    # Subsequent authenticate raises required
    with pytest.raises(AuthServiceError) as exc_info:
        service.authenticate(token)
    assert exc_info.value.code == "required"


def test_logout_token_format_before_sql(isolated_db, monkeypatch: pytest.MonkeyPatch) -> None:
    """Verify malformed tokens raise code required without SQL execution in logout."""
    _, factory, _ = isolated_db
    settings = AuthSettings(bootstrap_token=VALID_BOOTSTRAP_TOKEN)
    service = AuthService(session_factory=factory, settings=settings)

    def mock_factory() -> Any:
        raise AssertionError("Session factory was invoked during logout for invalid token format!")

    monkeypatch.setattr(service, "_session_factory", mock_factory)

    for invalid_token in ["bad", "a" * 10, "invalid!!", 123, None]:
        with pytest.raises(AuthServiceError) as exc_info:
            service.logout(invalid_token)  # type: ignore[arg-type]
        assert exc_info.value.code == "required"


def test_logout_idempotent_and_no_oracle(isolated_db) -> None:
    """Verify logout returns None for repeat, unknown, and expired tokens (no oracle)."""
    _, factory, _ = isolated_db
    settings = AuthSettings(bootstrap_token=VALID_BOOTSTRAP_TOKEN)
    service = AuthService(session_factory=factory, settings=settings)

    boot_resp = service.bootstrap(
        AuthBootstrapRequest(
            username=VALID_USERNAME,
            password=VALID_PASSWORD,
            bootstrap_token=VALID_BOOTSTRAP_TOKEN,
        )
    )
    token = boot_resp.access_token.get_secret_value()

    # 1. First logout returns None
    assert service.logout(token) is None

    # 2. Second logout returns None (idempotent)
    assert service.logout(token) is None

    # 3. Unknown token (syntactically valid) returns None
    assert service.logout("x" * 43) is None


def test_logout_only_revokes_current_session(isolated_db) -> None:
    """Verify logout revokes only the supplied session, leaving other sessions active."""
    _, factory, _ = isolated_db
    settings = AuthSettings(bootstrap_token=VALID_BOOTSTRAP_TOKEN)
    service = AuthService(session_factory=factory, settings=settings)

    boot_resp = service.bootstrap(
        AuthBootstrapRequest(
            username=VALID_USERNAME,
            password=VALID_PASSWORD,
            bootstrap_token=VALID_BOOTSTRAP_TOKEN,
        )
    )
    token1 = boot_resp.access_token.get_secret_value()

    login_resp = service.login(
        AuthLoginRequest(username=VALID_USERNAME, password=VALID_PASSWORD)
    )
    token2 = login_resp.access_token.get_secret_value()

    # Logout session 1
    service.logout(token1)

    # Session 1 is revoked
    with pytest.raises(AuthServiceError) as exc_info:
        service.authenticate(token1)
    assert exc_info.value.code == "required"

    # Session 2 is still active and valid
    principal2 = service.authenticate(token2)
    assert principal2.username == VALID_USERNAME


def test_logout_db_failure_raises_unavailable(isolated_db, monkeypatch: pytest.MonkeyPatch) -> None:
    """Verify DB failure during logout raises code unavailable."""
    _, factory, _ = isolated_db
    settings = AuthSettings(bootstrap_token=VALID_BOOTSTRAP_TOKEN)
    service = AuthService(session_factory=factory, settings=settings)

    def mock_revoke(self_repo: Any, digest: str) -> Any:
        raise RuntimeError("DB revoke failed")

    monkeypatch.setattr(AuthRepository, "revoke_session", mock_revoke)

    with pytest.raises(AuthServiceError) as exc_info:
        service.logout("A" * 43)
    assert exc_info.value.code == "unavailable"


# =============================================================================
# 8. Concurrency saturation (AUTH_SEMAPHORE)
# =============================================================================

def test_busy_via_shared_semaphore(isolated_db, monkeypatch: pytest.MonkeyPatch) -> None:
    """Verify saturated AUTH_SEMAPHORE maps to code busy, not credentials or unavailable."""
    import saraswati_api.auth.security as security_module

    monkeypatch.setattr(security_module, "AUTH_TIMEOUT_SECONDS", 0.0)

    _, factory, _ = isolated_db
    settings = AuthSettings(bootstrap_token=VALID_BOOTSTRAP_TOKEN)
    service = AuthService(session_factory=factory, settings=settings)

    boot_req = AuthBootstrapRequest(
        username=VALID_USERNAME,
        password=VALID_PASSWORD,
        bootstrap_token=VALID_BOOTSTRAP_TOKEN,
    )
    service.bootstrap(boot_req)

    # Saturate both slots of AUTH_SEMAPHORE
    acquired1 = AUTH_SEMAPHORE.acquire(blocking=False)
    acquired2 = AUTH_SEMAPHORE.acquire(blocking=False)
    assert acquired1 is True
    assert acquired2 is True
    try:
        login_req = AuthLoginRequest(username=VALID_USERNAME, password=VALID_PASSWORD)
        with pytest.raises(AuthServiceError) as exc_info:
            service.login(login_req)
        assert exc_info.value.code == "busy"
        assert exc_info.value.detail == "Authentication busy"
    finally:
        AUTH_SEMAPHORE.release()
        AUTH_SEMAPHORE.release()


# =============================================================================
# 9. Canary redaction & BaseException preservation
# =============================================================================

def test_db_and_crypto_canary_absent_from_errors(isolated_db, monkeypatch: pytest.MonkeyPatch) -> None:
    """Verify injected canaries in DB or crypto errors do not leak into strings or traces."""
    _, factory, _ = isolated_db
    settings = AuthSettings(bootstrap_token=VALID_BOOTSTRAP_TOKEN)
    service = AuthService(session_factory=factory, settings=settings)

    canary = "SUPER_SECRET_CANARY_DB_LEAK_999"

    def mock_get_cred(self_repo: Any, username: str) -> Any:
        raise RuntimeError(canary)

    monkeypatch.setattr(AuthRepository, "get_credential", mock_get_cred)

    login_req = AuthLoginRequest(username=VALID_USERNAME, password=VALID_PASSWORD)
    with pytest.raises(AuthServiceError) as exc_info:
        service.login(login_req)

    assert exc_info.value.code == "unavailable"
    assert canary not in str(exc_info.value)
    assert canary not in repr(exc_info.value)
    assert exc_info.value.__cause__ is None
    trace = "".join(traceback.format_exception(exc_info.value))
    assert canary not in trace


def test_base_exception_not_caught(isolated_db, monkeypatch: pytest.MonkeyPatch) -> None:
    """Verify BaseException (e.g. KeyboardInterrupt) is not swallowed by service."""
    _, factory, _ = isolated_db
    settings = AuthSettings(bootstrap_token=VALID_BOOTSTRAP_TOKEN)
    service = AuthService(session_factory=factory, settings=settings)

    def mock_get_cred(self_repo: Any, username: str) -> Any:
        raise KeyboardInterrupt()

    monkeypatch.setattr(AuthRepository, "get_credential", mock_get_cred)

    login_req = AuthLoginRequest(username=VALID_USERNAME, password=VALID_PASSWORD)
    with pytest.raises(KeyboardInterrupt):
        service.login(login_req)


# =============================================================================
# 10. Database clock & wall-clock helper validation
# =============================================================================

def test_db_clock_naive_or_malformed_fails_unavailable(isolated_db, monkeypatch: pytest.MonkeyPatch) -> None:
    """Verify _get_db_now rejects naive datetimes, non-datetimes, and invalid timezones."""
    _, factory, _ = isolated_db

    with factory() as session:
        # 1. Normal aware UTC clock timestamp succeeds
        db_now = _get_db_now(session)
        assert isinstance(db_now, datetime)
        assert db_now.tzinfo == timezone.utc

        # 2. Naive datetime raises unavailable
        def mock_naive(*args: Any, **kwargs: Any) -> Any:
            return datetime(2026, 1, 1, 12, 0, 0)

        monkeypatch.setattr(session, "scalar", mock_naive)
        with pytest.raises(AuthServiceError) as exc_naive:
            _get_db_now(session)
        assert exc_naive.value.code == "unavailable"

        # 3. Non-datetime (e.g. None or bool) raises unavailable
        def mock_none(*args: Any, **kwargs: Any) -> Any:
            return None

        monkeypatch.setattr(session, "scalar", mock_none)
        with pytest.raises(AuthServiceError) as exc_none:
            _get_db_now(session)
        assert exc_none.value.code == "unavailable"

        def mock_bool(*args: Any, **kwargs: Any) -> Any:
            return True

        monkeypatch.setattr(session, "scalar", mock_bool)
        with pytest.raises(AuthServiceError) as exc_bool:
            _get_db_now(session)
        assert exc_bool.value.code == "unavailable"


# =============================================================================
# 11. Additional targeted error handling & lifecycle coverage
# =============================================================================

@pytest.mark.parametrize("operation,dependency", [
    ("bootstrap", "hash_password"),
    ("login", "verify_password"),
])
def test_crypto_hash_and_verify_backend_failure_is_redacted_unavailable(
    isolated_db, monkeypatch: pytest.MonkeyPatch, operation: str, dependency: str
) -> None:
    """Verify RuntimeError in hash_password or verify_password maps to unavailable and redacts canary."""
    import saraswati_api.auth.service as service_module

    _, factory, _ = isolated_db
    settings = AuthSettings(bootstrap_token=VALID_BOOTSTRAP_TOKEN)
    service = AuthService(session_factory=factory, settings=settings)

    bootstrap_req = AuthBootstrapRequest(
        username=VALID_USERNAME,
        password=VALID_PASSWORD,
        bootstrap_token=VALID_BOOTSTRAP_TOKEN,
    )
    if operation == "login":
        service.bootstrap(bootstrap_req)

    canary = "PRIVATE_CRYPTO_RUNTIME_CANARY_VALUE_123"

    def broken_crypto(*args: Any, **kwargs: Any) -> Any:
        raise RuntimeError(canary)

    monkeypatch.setattr(service_module, dependency, broken_crypto)

    request = (
        bootstrap_req
        if operation == "bootstrap"
        else AuthLoginRequest(username=VALID_USERNAME, password=VALID_PASSWORD)
    )
    with pytest.raises(AuthServiceError) as exc_info:
        getattr(service, operation)(request)

    assert exc_info.value.code == "unavailable"
    assert canary not in "".join(traceback.format_exception(exc_info.value))


@pytest.mark.parametrize("operation", ["bootstrap_status", "bootstrap", "login", "authenticate"])
def test_readonly_session_close_failure_is_unavailable(
    isolated_db, monkeypatch: pytest.MonkeyPatch, operation: str
) -> None:
    """Verify readonly Session.close failure in status, bootstrap, login, authenticate maps to unavailable."""
    _, factory, _ = isolated_db
    settings = AuthSettings(bootstrap_token=VALID_BOOTSTRAP_TOKEN)
    service = AuthService(session_factory=factory, settings=settings)

    boot_req = AuthBootstrapRequest(
        username=VALID_USERNAME,
        password=VALID_PASSWORD,
        bootstrap_token=VALID_BOOTSTRAP_TOKEN,
    )
    valid_token: str | None = None
    if operation in ("login", "authenticate"):
        boot_resp = service.bootstrap(boot_req)
        valid_token = boot_resp.access_token.get_secret_value()

    canary = "PRIVATE_SESSION_CLOSE_CANARY_456"
    original_close = Session.close

    def broken_close(self_session: Any) -> None:
        original_close(self_session)
        raise RuntimeError(canary)

    monkeypatch.setattr(Session, "close", broken_close)

    with pytest.raises(AuthServiceError) as exc_info:
        if operation == "bootstrap_status":
            service.bootstrap_status()
        elif operation == "bootstrap":
            service.bootstrap(boot_req)
        elif operation == "login":
            service.login(AuthLoginRequest(username=VALID_USERNAME, password=VALID_PASSWORD))
        elif operation == "authenticate":
            assert valid_token is not None
            service.authenticate(valid_token)

    assert exc_info.value.code == "unavailable"
    assert canary not in "".join(traceback.format_exception(exc_info.value))


def test_logout_commit_failure_raises_unavailable(
    isolated_db, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Verify commit failure during logout does not return None and raises unavailable."""
    from sqlalchemy.orm import SessionTransaction

    _, factory, _ = isolated_db
    settings = AuthSettings(bootstrap_token=VALID_BOOTSTRAP_TOKEN)
    service = AuthService(session_factory=factory, settings=settings)

    canary = "PRIVATE_LOGOUT_COMMIT_FAILURE_CANARY"

    def broken_commit(*args: Any, **kwargs: Any) -> None:
        raise RuntimeError(canary)

    monkeypatch.setattr(SessionTransaction, "commit", broken_commit)

    with pytest.raises(AuthServiceError) as exc_info:
        service.logout("A" * 43)

    assert exc_info.value.code == "unavailable"
    assert canary not in "".join(traceback.format_exception(exc_info.value))


def test_logout_positive_expired_session_is_idempotent(isolated_db) -> None:
    """Verify logout returns None for an actual expired session (idempotent, no oracle)."""
    _, factory, schema_name = isolated_db
    settings = AuthSettings(bootstrap_token=VALID_BOOTSTRAP_TOKEN)
    service = AuthService(session_factory=factory, settings=settings)

    boot_resp = service.bootstrap(
        AuthBootstrapRequest(
            username=VALID_USERNAME,
            password=VALID_PASSWORD,
            bootstrap_token=VALID_BOOTSTRAP_TOKEN,
        )
    )
    token = boot_resp.access_token.get_secret_value()

    # Expire the session in database (keeping created_at before expires_at)
    with factory.begin() as session:
        session.execute(
            text(
                f'UPDATE "{schema_name}".auth_sessions '
                f"SET created_at = clock_timestamp() - interval '2 hour', "
                f"    expires_at = clock_timestamp() - interval '1 hour'"
            )
        )

    # Calling logout on expired session must return None (idempotent)
    assert service.logout(token) is None

    # Subsequent logout still returns None
    assert service.logout(token) is None


@pytest.mark.parametrize("operation", ["bootstrap", "login"])
@pytest.mark.parametrize("dependency", ["generate_session_token", "session_token_digest"])
def test_review_token_mint_failures_are_redacted_unavailable(
    isolated_db, monkeypatch, operation, dependency
):
    import saraswati_api.auth.service as service_module

    _, factory, schema = isolated_db
    service = AuthService(factory, AuthSettings(bootstrap_token=VALID_BOOTSTRAP_TOKEN))
    bootstrap_request = AuthBootstrapRequest(
        username=VALID_USERNAME, password=VALID_PASSWORD,
        bootstrap_token=VALID_BOOTSTRAP_TOKEN,
    )
    if operation == "login":
        service.bootstrap(bootstrap_request)
    request = (
        bootstrap_request if operation == "bootstrap"
        else AuthLoginRequest(username=VALID_USERNAME, password=VALID_PASSWORD)
    )
    canary = "PRIVATE_SERVICE_TOKEN_BACKEND_CANARY"

    def broken(*args, **kwargs):
        raise RuntimeError(canary)

    monkeypatch.setattr(service_module, dependency, broken)
    with pytest.raises(AuthServiceError) as caught:
        getattr(service, operation)(request)
    assert caught.value.code == "unavailable"
    assert canary not in "".join(traceback.format_exception(caught.value))
    with factory() as session:
        for table in ("users", "auth_credentials", "auth_sessions"):
            count = session.scalar(text(f'SELECT count(*) FROM "{schema}".{table}'))
            assert count == (1 if operation == "login" else 0)


def test_review_bootstrap_verifier_backend_failure_is_not_bad_secret(
    isolated_db, monkeypatch
):
    import saraswati_api.auth.service as service_module

    _, factory, _ = isolated_db
    service = AuthService(factory, AuthSettings(bootstrap_token=VALID_BOOTSTRAP_TOKEN))
    canary = "PRIVATE_BOOTSTRAP_VERIFIER_CANARY"
    calls = []

    def broken_verifier(*args, **kwargs):
        raise RuntimeError(canary)

    def unexpected_factory(*args, **kwargs):
        calls.append("database")
        raise AssertionError("Unexpected database invocation")

    monkeypatch.setattr(service_module, "verify_bootstrap_token", broken_verifier)
    monkeypatch.setattr(service, "_session_factory", unexpected_factory)
    with pytest.raises(AuthServiceError) as caught:
        service.bootstrap(AuthBootstrapRequest(
            username=VALID_USERNAME, password=VALID_PASSWORD,
            bootstrap_token=VALID_BOOTSTRAP_TOKEN,
        ))
    assert caught.value.code == "unavailable"
    assert canary not in "".join(traceback.format_exception(caught.value))
    assert calls == []


@pytest.mark.parametrize("operation", ["authenticate", "logout"])
def test_review_digest_backend_failure_is_not_invalid_token(
    isolated_db, monkeypatch, operation
):
    import saraswati_api.auth.service as service_module

    _, factory, _ = isolated_db
    service = AuthService(factory, AuthSettings(bootstrap_token=VALID_BOOTSTRAP_TOKEN))
    canary = "PRIVATE_SESSION_DIGEST_BACKEND_CANARY"

    def broken_digest(*args, **kwargs):
        raise RuntimeError(canary)

    monkeypatch.setattr(service_module, "session_token_digest", broken_digest)
    with pytest.raises(AuthServiceError) as caught:
        getattr(service, operation)("A" * 43)
    assert caught.value.code == "unavailable"
    assert canary not in "".join(traceback.format_exception(caught.value))


@pytest.mark.parametrize("operation", ["bootstrap", "login"])
@pytest.mark.parametrize("stage", ["response", "commit"])
def test_review_response_and_commit_failure_roll_back_all_new_rows(
    isolated_db, monkeypatch, operation, stage
):
    import saraswati_api.auth.service as service_module
    from sqlalchemy.orm import SessionTransaction

    _, factory, schema = isolated_db
    service = AuthService(factory, AuthSettings(bootstrap_token=VALID_BOOTSTRAP_TOKEN))
    bootstrap_request = AuthBootstrapRequest(
        username=VALID_USERNAME, password=VALID_PASSWORD,
        bootstrap_token=VALID_BOOTSTRAP_TOKEN,
    )
    if operation == "login":
        service.bootstrap(bootstrap_request)
    request = (
        bootstrap_request if operation == "bootstrap"
        else AuthLoginRequest(username=VALID_USERNAME, password=VALID_PASSWORD)
    )
    canary = "PRIVATE_SERVICE_ATOMIC_FAILURE_CANARY"

    def broken(*args, **kwargs):
        raise RuntimeError(canary)

    if stage == "response":
        monkeypatch.setattr(service_module, "AuthSessionResponse", broken)
    else:
        monkeypatch.setattr(SessionTransaction, "commit", broken)
    with pytest.raises(AuthServiceError) as caught:
        getattr(service, operation)(request)
    assert caught.value.code == "unavailable"
    assert canary not in "".join(traceback.format_exception(caught.value))
    with factory() as session:
        for table in ("users", "auth_credentials", "auth_sessions"):
            count = session.scalar(text(f'SELECT count(*) FROM "{schema}".{table}'))
            assert count == (1 if operation == "login" else 0)
        completed = session.scalar(text(
            f'SELECT completed_at FROM "{schema}".auth_bootstrap_state WHERE id=1'
        ))
        assert (completed is not None) == (operation == "login")


@pytest.mark.parametrize("operation", ["bootstrap", "login"])
def test_review_expiry_uses_database_clock_value_plus_configured_ttl(
    isolated_db, monkeypatch, operation
):
    import saraswati_api.auth.service as service_module

    _, factory, _ = isolated_db
    ttl = 3600
    service = AuthService(factory, AuthSettings(
        session_ttl_seconds=ttl, bootstrap_token=VALID_BOOTSTRAP_TOKEN,
    ))
    bootstrap_request = AuthBootstrapRequest(
        username=VALID_USERNAME, password=VALID_PASSWORD,
        bootstrap_token=VALID_BOOTSTRAP_TOKEN,
    )
    if operation == "login":
        service.bootstrap(bootstrap_request)
    with factory() as session:
        shifted_database_time = session.scalar(select(func.clock_timestamp())) + timedelta(hours=1)
    monkeypatch.setattr(service_module, "_get_db_now", lambda session: shifted_database_time)
    request = (
        bootstrap_request if operation == "bootstrap"
        else AuthLoginRequest(username=VALID_USERNAME, password=VALID_PASSWORD)
    )
    response = getattr(service, operation)(request)
    assert response.expires_at == shifted_database_time + timedelta(seconds=ttl)
