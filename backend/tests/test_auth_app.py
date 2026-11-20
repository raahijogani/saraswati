"""Integration tests for application-level authentication wiring."""

from unittest.mock import MagicMock
import uuid

import saraswati_api.auth.runtime as auth_runtime_module

from fastapi import Depends
from fastapi.testclient import TestClient
from pydantic import SecretStr
import pytest
from sqlalchemy import func, select, text
from sqlalchemy.engine import Engine
from sqlalchemy.exc import OperationalError
from sqlalchemy.orm import Session, sessionmaker
from saraswati_db.auth_models import AuthBootstrapState, AuthCredential, AuthSession
from saraswati_db.auth_rate_models import AuthRateLimitBucket
from saraswati_db.models import Base, User

from saraswati_api.auth.config import (
    AUTH_CONFIG_ERROR_MESSAGE,
    AuthConfigurationError,
    AuthSettings,
)
from saraswati_api.auth.database import (
    AUTH_DB_CONFIG_ERROR_MESSAGE,
    AuthDatabaseConfigurationError,
    create_auth_engine,
    create_auth_session_factory,
)
from saraswati_api.auth.runtime import AuthRuntime
from saraswati_api.auth.schemas import AuthPrincipalResponse
from saraswati_api.main import create_app

BOOTSTRAP_TOKEN = "B" * 43
TEST_PASSWORD = "IntegrationTestPassword!42"
CANARY = "TEST_AUTH_APP_CANARY_VALUE_SECRET_98765"
TABLES = [
    User.__table__,
    AuthCredential.__table__,
    AuthSession.__table__,
    AuthBootstrapState.__table__,
    AuthRateLimitBucket.__table__,
]


@pytest.fixture
def auth_db_fixture():
    """Full independent private PostgreSQL schema fixture for mounted routes."""
    engine = create_auth_engine()
    schema = "test_app_" + uuid.uuid4().hex
    schema_created = False
    try:
        with engine.begin() as connection:
            connection.execute(text(f'CREATE SCHEMA "{schema}"'))
        schema_created = True
        scoped = engine.execution_options(schema_translate_map={None: schema})
        Base.metadata.create_all(scoped, tables=TABLES)
        factory = create_auth_session_factory(scoped)
        with factory.begin() as session:
            session.add(AuthBootstrapState(id=1, completed_at=None))
        yield factory
    finally:
        try:
            if schema_created:
                with engine.begin() as connection:
                    connection.execute(text(f'DROP SCHEMA IF EXISTS "{schema}" CASCADE'))
        finally:
            engine.dispose()


def test_auth_setup_deferred_until_lifespan_entry() -> None:
    """Prove auth setup is deferred until lifespan entry."""
    app = create_app()
    assert app.state.auth_runtime is None
    assert callable(app.state.auth_principal_dependency)

    client = TestClient(app, client=("127.0.0.1", 50000))
    health_resp = client.get("/health")
    assert health_resp.status_code == 200
    assert health_resp.json() == {"status": "ok"}
    assert app.state.auth_runtime is None

    auth_resp = client.get("/api/v1/auth/bootstrap")
    assert auth_resp.status_code == 503
    assert auth_resp.headers["cache-control"] == "no-store"
    assert auth_resp.headers["pragma"] == "no-cache"
    assert auth_resp.headers["retry-after"] == "1"
    assert auth_resp.json() == {"detail": "Authentication unavailable"}
    assert app.state.auth_runtime is None

    with TestClient(app, client=("127.0.0.1", 50000)) as entered_client:
        assert isinstance(app.state.auth_runtime, AuthRuntime)
        entered_health = entered_client.get("/health")
        assert entered_health.status_code == 200

    assert app.state.auth_runtime is None


def test_missing_and_invalid_dsn_fail_startup_and_leave_none(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Missing and invalid DSN fail startup with constant typed error and leave None."""
    monkeypatch.delenv("DATABASE_URL", raising=False)
    app_missing = create_app()
    assert app_missing.state.auth_runtime is None
    with pytest.raises(AuthDatabaseConfigurationError) as exc_missing:
        with TestClient(app_missing):
            pass
    assert str(exc_missing.value) == AUTH_DB_CONFIG_ERROR_MESSAGE
    assert app_missing.state.auth_runtime is None

    monkeypatch.setenv("DATABASE_URL", "invalid://bad-host:5432/bad_db")
    app_invalid = create_app()
    assert app_invalid.state.auth_runtime is None
    with pytest.raises(AuthDatabaseConfigurationError) as exc_invalid:
        with TestClient(app_invalid):
            pass
    assert str(exc_invalid.value) == AUTH_DB_CONFIG_ERROR_MESSAGE
    assert app_invalid.state.auth_runtime is None


def test_malformed_auth_settings_fail_startup_and_leave_none(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Malformed auth settings fail startup with constant typed error and leave None."""
    app_injected = create_app(auth_settings="not-a-valid-settings")  # type: ignore[arg-type]
    assert app_injected.state.auth_runtime is None
    with pytest.raises(AuthConfigurationError) as exc_injected:
        with TestClient(app_injected):
            pass
    assert str(exc_injected.value) == AUTH_CONFIG_ERROR_MESSAGE
    assert app_injected.state.auth_runtime is None

    monkeypatch.setenv("SARASWATI_AUTH_SESSION_TTL_SECONDS", "not-a-number")
    app_env = create_app()
    assert app_env.state.auth_runtime is None
    with pytest.raises(AuthConfigurationError) as exc_env:
        with TestClient(app_env):
            pass
    assert str(exc_env.value) == AUTH_CONFIG_ERROR_MESSAGE
    assert app_env.state.auth_runtime is None


def test_injected_settings_and_factory_bypass_env_and_are_caller_owned(
    monkeypatch: pytest.MonkeyPatch,
    auth_db_fixture: sessionmaker[Session],
) -> None:
    """Injected settings and factory bypass relevant env and remain caller-owned."""
    monkeypatch.delenv("DATABASE_URL", raising=False)
    monkeypatch.setenv("SARASWATI_AUTH_SESSION_TTL_SECONDS", "invalid_ttl")
    custom_settings = AuthSettings(bootstrap_token=SecretStr(BOOTSTRAP_TOKEN))

    app = create_app(
        auth_session_factory=auth_db_fixture,
        auth_settings=custom_settings,
    )
    assert app.state.auth_runtime is None

    real_dispose = Engine.dispose
    disposed: list[Engine] = []

    def tracked_dispose(self: Engine) -> None:
        disposed.append(self)
        real_dispose(self)

    with monkeypatch.context() as patch:
        patch.setattr(Engine, "dispose", tracked_dispose)
        with TestClient(app, client=("127.0.0.1", 50000)) as client:
            assert app.state.auth_runtime is not None
            assert app.state.auth_runtime.session_factory is auth_db_fixture
            assert app.state.auth_runtime.settings is custom_settings
            res = client.get("/api/v1/auth/bootstrap")
            assert res.status_code == 200
            assert res.json() == {"available": True}
        assert disposed == []

    assert app.state.auth_runtime is None
    with auth_db_fixture() as session:
        assert session.scalar(select(func.count()).select_from(AuthBootstrapState)) == 1


def test_app_clears_state_before_owned_cleanup_and_after_exit(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """App clears auth_runtime state before owned cleanup runs and after exit."""
    state_during_engine_dispose: list[object] = []
    def lazy_engine() -> Engine:
        engine = create_auth_engine()
        original_dispose = engine.dispose

        def tracked_dispose() -> None:
            state_during_engine_dispose.append(app.state.auth_runtime)
            original_dispose()

        def forbid_connect() -> None:
            pytest.fail("Application startup must not open a database connection")

        monkeypatch.setattr(engine, "dispose", tracked_dispose)
        monkeypatch.setattr(engine, "connect", forbid_connect)
        monkeypatch.setattr(engine, "raw_connection", forbid_connect)
        return engine

    monkeypatch.setattr(auth_runtime_module, "create_auth_engine", lazy_engine)

    app = create_app()
    assert app.state.auth_runtime is None
    with TestClient(app, client=("127.0.0.1", 50000)) as client:
        assert app.state.auth_runtime is not None
        assert client.get("/health").json() == {"status": "ok"}
        assert state_during_engine_dispose == []

    assert state_during_engine_dispose == [None]
    assert app.state.auth_runtime is None


def test_health_without_live_db_and_auth_redacted_503() -> None:
    """Health works without live DB, auth fails with redacted 503 and no-store."""
    failing_factory = MagicMock(spec=sessionmaker)
    failing_factory.side_effect = OperationalError(
        f"CANARY_DB_FAIL: {CANARY}", None, Exception("Connection refused")
    )
    failing_factory.begin.side_effect = OperationalError(
        f"CANARY_DB_FAIL: {CANARY}", None, Exception("Connection refused")
    )

    app = create_app(
        auth_session_factory=failing_factory,
        auth_settings=AuthSettings(),
    )

    with TestClient(app, client=("127.0.0.1", 50000)) as client:
        health_resp = client.get("/health")
        assert health_resp.status_code == 200
        assert health_resp.json() == {"status": "ok"}

        auth_resp = client.get("/api/v1/auth/bootstrap")
        assert auth_resp.status_code == 503
        assert auth_resp.headers["cache-control"] == "no-store"
        assert auth_resp.headers["pragma"] == "no-cache"
        assert auth_resp.headers["retry-after"] == "1"
        assert auth_resp.json() == {"detail": "Authentication unavailable"}
        assert CANARY not in auth_resp.text


def test_cors_preflight_bypasses_admission_and_is_allowlisted() -> None:
    """CORS preflight bypasses admission and respects origin allowlist."""
    app = create_app(allowed_origins=["http://localhost:5173"])
    client = TestClient(app)

    allowed = client.options(
        "/api/v1/auth/login",
        headers={
            "Origin": "http://localhost:5173",
            "Access-Control-Request-Method": "POST",
        },
    )
    assert allowed.status_code == 200
    assert allowed.headers.get("access-control-allow-origin") == "http://localhost:5173"
    assert allowed.headers.get("access-control-allow-credentials") == "true"

    denied = client.options(
        "/api/v1/auth/login",
        headers={
            "Origin": "http://malicious.example.com",
            "Access-Control-Request-Method": "POST",
        },
    )
    assert denied.headers.get("access-control-allow-origin") is None


def test_complete_auth_flow_bootstrap_me_logout_revocation(
    auth_db_fixture: sessionmaker[Session],
) -> None:
    """End-to-end bootstrap -> principal -> logout -> rejected revoked token."""
    settings = AuthSettings(bootstrap_token=SecretStr(BOOTSTRAP_TOKEN))
    app = create_app(
        auth_session_factory=auth_db_fixture,
        auth_settings=settings,
    )

    with TestClient(app, client=("127.0.0.1", 50000)) as client:
        status_resp = client.get("/api/v1/auth/bootstrap")
        assert status_resp.status_code == 200
        assert status_resp.json() == {"available": True}

        bootstrap_resp = client.post(
            "/api/v1/auth/bootstrap",
            json={
                "username": "learner",
                "password": TEST_PASSWORD,
                "bootstrap_token": BOOTSTRAP_TOKEN,
            },
        )
        assert bootstrap_resp.status_code == 201
        assert bootstrap_resp.headers["cache-control"] == "no-store"
        payload = bootstrap_resp.json()
        token = payload["access_token"]
        assert payload["token_type"] == "bearer"
        assert payload["user"]["username"] == "learner"

        cookie_only = client.get("/api/v1/auth/me", headers={"Cookie": f"access_token={token}"})
        assert cookie_only.status_code == 401
        assert cookie_only.json() == {"detail": "Authentication required"}

        auth_headers = {"Authorization": f"Bearer {token}"}
        me_resp = client.get("/api/v1/auth/me", headers=auth_headers)
        assert me_resp.status_code == 200
        assert me_resp.headers["cache-control"] == "no-store"
        assert me_resp.json()["username"] == "learner"

        logout_resp = client.post("/api/v1/auth/logout", headers=auth_headers)
        assert logout_resp.status_code == 204
        assert logout_resp.content == b""
        assert logout_resp.headers["cache-control"] == "no-store"

        revoked_resp = client.get("/api/v1/auth/me", headers=auth_headers)
        assert revoked_resp.status_code == 401
        assert revoked_resp.headers["cache-control"] == "no-store"
        assert revoked_resp.headers["www-authenticate"] == "Bearer"
        assert revoked_resp.json() == {"detail": "Authentication required"}

        login_resp = client.post(
            "/api/v1/auth/login", json={"username": "learner", "password": TEST_PASSWORD}
        )
        assert login_resp.status_code == 200
        assert login_resp.headers["cache-control"] == "no-store"
        assert login_resp.json()["user"] == payload["user"]
        fresh_token = login_resp.json()["access_token"]
        assert fresh_token != token
        me_again = client.get("/api/v1/auth/me", headers={"Authorization": f"Bearer {fresh_token}"})
        assert me_again.status_code == 200
        assert me_again.json() == payload["user"]


def test_no_default_fastapi_422_for_auth_dto_failures(
    auth_db_fixture: sessionmaker[Session],
) -> None:
    """Documented auth routes return 400 with no-store, never default FastAPI 422."""
    app = create_app(
        auth_session_factory=auth_db_fixture,
        auth_settings=AuthSettings(bootstrap_token=SecretStr(BOOTSTRAP_TOKEN)),
    )

    with TestClient(app, client=("127.0.0.1", 50000)) as client:
        login_fail = client.post("/api/v1/auth/login", json={})
        assert login_fail.status_code == 400
        assert login_fail.headers["cache-control"] == "no-store"
        assert login_fail.json() == {"detail": "Invalid authentication request"}

        bootstrap_fail = client.post(
            "/api/v1/auth/bootstrap",
            json={"bad_field": CANARY},
        )
        assert bootstrap_fail.status_code == 400
        assert bootstrap_fail.headers["cache-control"] == "no-store"
        assert bootstrap_fail.json() == {"detail": "Invalid authentication request"}
        assert CANARY not in bootstrap_fail.text


def test_reusable_principal_dependency_on_protected_route(
    auth_db_fixture: sessionmaker[Session],
) -> None:
    """Test app-level route protected by auth_principal_dependency."""
    settings = AuthSettings(bootstrap_token=SecretStr(BOOTSTRAP_TOKEN))
    app = create_app(
        auth_session_factory=auth_db_fixture,
        auth_settings=settings,
    )

    @app.get("/test/protected")
    def protected_route(
        principal: AuthPrincipalResponse = Depends(app.state.auth_principal_dependency),
    ) -> dict[str, str]:
        return {"user_id": str(principal.user_id), "username": principal.username}

    with TestClient(app, client=("127.0.0.1", 50000)) as client:
        no_auth = client.get("/test/protected")
        assert no_auth.status_code == 401
        assert no_auth.headers["www-authenticate"] == "Bearer"
        assert no_auth.headers["cache-control"] == "no-store"
        assert no_auth.json() == {"detail": "Authentication required"}

        bootstrap_resp = client.post(
            "/api/v1/auth/bootstrap",
            json={
                "username": "learner",
                "password": TEST_PASSWORD,
                "bootstrap_token": BOOTSTRAP_TOKEN,
            },
        )
        token = bootstrap_resp.json()["access_token"]
        headers = {"Authorization": f"Bearer {token}"}

        ok_resp = client.get("/test/protected", headers=headers)
        assert ok_resp.status_code == 200
        assert ok_resp.json()["username"] == "learner"

        client.post("/api/v1/auth/logout", headers=headers)

        revoked_resp = client.get("/test/protected", headers=headers)
        assert revoked_resp.status_code == 401
        assert revoked_resp.headers["cache-control"] == "no-store"


def test_missing_bootstrap_secret_disables_bootstrap(
    auth_db_fixture: sessionmaker[Session],
) -> None:
    """Missing bootstrap secret is valid and disables bootstrap endpoint."""
    settings = AuthSettings(bootstrap_token=None)
    app = create_app(
        auth_session_factory=auth_db_fixture,
        auth_settings=settings,
    )

    with TestClient(app, client=("127.0.0.1", 50000)) as client:
        status_resp = client.get("/api/v1/auth/bootstrap")
        assert status_resp.status_code == 200
        assert status_resp.json() == {"available": False}

        attempt_resp = client.post(
            "/api/v1/auth/bootstrap",
            json={
                "username": "learner",
                "password": TEST_PASSWORD,
                "bootstrap_token": BOOTSTRAP_TOKEN,
            },
        )
        assert attempt_resp.status_code == 409
        assert attempt_resp.headers["cache-control"] == "no-store"
        assert attempt_resp.json() == {"detail": "Bootstrap unavailable"}
