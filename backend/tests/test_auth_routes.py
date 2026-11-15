"""Auth HTTP composition against private PostgreSQL schemas, never public accounts."""

from datetime import timedelta
import uuid

from fastapi import Depends, FastAPI
from fastapi.testclient import TestClient
from pydantic import SecretStr
import pytest
from sqlalchemy import func, select, text
from saraswati_db.auth_models import AuthBootstrapState, AuthCredential, AuthSession
from saraswati_db.auth_rate_models import AuthRateLimitBucket
from saraswati_db.auth_rate_repository import RateLimitDecision
from saraswati_db.models import Base, User

from saraswati_api.auth import routes
from saraswati_api.auth.config import AuthSettings
from saraswati_api.auth.database import create_auth_engine, create_auth_session_factory
from saraswati_api.auth.schemas import AuthPrincipalResponse
from saraswati_api.auth.security import session_token_digest
from saraswati_api.auth.service import AuthService, AuthServiceError

BOOTSTRAP = "B" * 43
PASSWORD = "LearningPassword!42"
CANARY = "PRIVATE_ROUTER_BACKEND_CANARY"
TABLES = [User.__table__, AuthCredential.__table__, AuthSession.__table__, AuthBootstrapState.__table__, AuthRateLimitBucket.__table__]


@pytest.fixture
def store():
    engine = create_auth_engine()
    schema = "test_routes_" + uuid.uuid4().hex
    try:
        with engine.begin() as connection:
            connection.execute(text(f'CREATE SCHEMA "{schema}"'))
        scoped = engine.execution_options(schema_translate_map={None: schema})
        Base.metadata.create_all(scoped, tables=TABLES)
        factory = create_auth_session_factory(scoped)
        with factory.begin() as session:
            session.add(AuthBootstrapState(id=1, completed_at=None))
        yield factory
    finally:
        try:
            with engine.begin() as connection:
                connection.execute(text(f'DROP SCHEMA IF EXISTS "{schema}" CASCADE'))
        finally:
            engine.dispose()


def make_client(factory, service=None):
    service = service or AuthService(factory, AuthSettings(bootstrap_token=SecretStr(BOOTSTRAP)))
    app = FastAPI()
    app.include_router(routes.create_auth_router(get_service=lambda: service, get_session_factory=lambda: factory))
    return TestClient(app, client=("127.0.0.1", 50000)), service, app


def create_account(client, username="learner"):
    return client.post("/api/v1/auth/bootstrap", json={"username": username, "password": PASSWORD, "bootstrap_token": BOOTSTRAP})


def assert_safe(response, status, detail=None):
    assert response.status_code == status
    assert response.headers["cache-control"] == "no-store"
    assert response.headers["pragma"] == "no-cache"
    assert "set-cookie" not in response.headers
    assert CANARY not in response.text
    if detail:
        assert response.json() == {"detail": detail}
    if status == 401:
        assert response.headers["www-authenticate"] == "Bearer"
    if status == 503:
        assert response.headers["retry-after"] == "1"


def test_complete_session_flow_and_distinct_session_revocation(store):
    client, _, _ = make_client(store)
    assert client.get("/api/v1/auth/bootstrap").json() == {"available": True}
    created = create_account(client)
    assert_safe(created, 201)
    payload = created.json()
    token = payload["access_token"]
    assert payload["token_type"] == "bearer"
    assert payload["user"]["username"] == "learner"
    headers = {"Authorization": "Bearer " + token}
    assert client.get("/api/v1/auth/me", headers=headers).json() == payload["user"]
    logged_in = client.post("/api/v1/auth/login", json={"username": "learner", "password": PASSWORD})
    assert_safe(logged_in, 200)
    second = logged_in.json()["access_token"]
    assert token != second
    revoked = client.post("/api/v1/auth/logout", headers=headers)
    assert_safe(revoked, 204)
    assert revoked.content == b""
    assert_safe(client.get("/api/v1/auth/me", headers=headers), 401, "Authentication required")
    assert_safe(client.post("/api/v1/auth/logout", headers=headers), 204)
    assert client.get("/api/v1/auth/me", headers={"Authorization": "Bearer " + second}).status_code == 200
    with store() as session:
        assert session.scalar(select(func.count()).select_from(User)) == 1
        records = session.scalars(select(AuthSession)).all()
        assert len(records) == 2
        assert {record.token_digest for record in records} == {session_token_digest(token), session_token_digest(second)}
        assert token not in repr(records) and second not in repr(records)


@pytest.mark.parametrize("kind", ["unknown", "expired", "revoked"])
def test_well_formed_logout_is_idempotent_for_inactive_tokens(store, kind):
    client, _, _ = make_client(store)
    token = "Z" * 43
    if kind != "unknown":
        token = create_account(client).json()["access_token"]
        with store.begin() as session:
            record = session.scalar(select(AuthSession))
            if kind == "expired":
                record.created_at = session.scalar(select(func.clock_timestamp())) - timedelta(hours=2)
                record.expires_at = record.created_at + timedelta(hours=1)
            else:
                record.revoked_at = session.scalar(select(func.clock_timestamp()))
    response = client.post("/api/v1/auth/logout", headers={"Authorization": "Bearer " + token})
    assert_safe(response, 204)
    assert response.content == b""


@pytest.mark.parametrize("headers", [{}, {"Cookie": "access_token=" + "Z" * 43}, {"Authorization": "Bearer bad"}, [("Authorization", "Bearer " + "Z" * 43), ("Authorization", "Bearer " + "Y" * 43)]])
def test_me_requires_one_header_only_bearer(store, headers):
    client, _, _ = make_client(store)
    assert_safe(client.get("/api/v1/auth/me", headers=headers), 401, "Authentication required")


def test_wrong_unknown_credentials_uniform_and_no_new_account(store):
    client, _, _ = make_client(store)
    create_account(client)
    for username in ("learner", "unknown_user"):
        response = client.post("/api/v1/auth/login", json={"username": username, "password": "IncorrectPassword!42"})
        assert_safe(response, 401, "Invalid credentials")
    with store() as session:
        assert session.scalar(select(func.count()).select_from(User)) == 1
        assert session.scalar(select(func.count()).select_from(AuthSession)) == 1
        assert session.scalar(select(func.count()).select_from(AuthRateLimitBucket).where(AuthRateLimitBucket.kind == "username")) == 2


def test_bootstrap_stays_closed_after_account_deletion(store):
    client, _, _ = make_client(store)
    assert create_account(client).status_code == 201
    with store.begin() as session:
        session.execute(User.__table__.delete())
    assert client.get("/api/v1/auth/bootstrap").json() == {"available": False}
    assert_safe(create_account(client, "another"), 409, "Bootstrap unavailable")


def test_peer_denial_precedes_body_and_service(store, monkeypatch):
    client, service, _ = make_client(store)
    monkeypatch.setattr(routes, "admit_peer", lambda *a, **kw: RateLimitDecision(False, 17))
    monkeypatch.setattr(service, "login", lambda *a: pytest.fail("denied request reached service"))
    response = client.post("/api/v1/auth/login", content=b"not json", headers={"Content-Type": "application/json"})
    assert_safe(response, 429, "Too many authentication requests")
    assert response.headers["retry-after"] == "17"


def test_invalid_dto_precedes_username_admission(store, monkeypatch):
    client, _, _ = make_client(store)
    monkeypatch.setattr(routes, "admit_username", lambda *a, **kw: pytest.fail("invalid DTO reached username admission"))
    assert_safe(client.post("/api/v1/auth/login", json={"username": "UPPER", "password": PASSWORD}), 400, "Invalid authentication request")


def test_username_denial_precedes_credentials(store, monkeypatch):
    client, service, _ = make_client(store)
    monkeypatch.setattr(routes, "admit_username", lambda *a, **kw: RateLimitDecision(False, 21))
    monkeypatch.setattr(service, "login", lambda *a: pytest.fail("username denial reached credentials"))
    response = client.post("/api/v1/auth/login", json={"username": "learner", "password": PASSWORD})
    assert_safe(response, 429, "Too many authentication requests")
    assert response.headers["retry-after"] == "21"


@pytest.mark.parametrize("decision", [None, RateLimitDecision(True, 1), RateLimitDecision(False, 0), RateLimitDecision(True, False)])
def test_bad_username_decision_fails_closed(store, monkeypatch, decision):
    client, _, _ = make_client(store)
    monkeypatch.setattr(routes, "admit_username", lambda *a, **kw: decision)
    assert_safe(client.post("/api/v1/auth/login", json={"username": "learner", "password": PASSWORD}), 503, "Authentication unavailable")


@pytest.mark.parametrize("code,status,detail", [("credentials", 401, "Invalid credentials"), ("required", 401, "Authentication required"), ("bootstrap", 409, "Bootstrap unavailable"), ("busy", 503, "Authentication busy"), ("unavailable", 503, "Authentication unavailable")])
def test_service_errors_map_to_constant_http(store, monkeypatch, code, status, detail):
    client, service, _ = make_client(store)
    def fail(*args):
        raise AuthServiceError(code)
    monkeypatch.setattr(service, "login", fail)
    assert_safe(client.post("/api/v1/auth/login", json={"username": "learner", "password": PASSWORD}), status, detail)


def test_unexpected_callback_failure_redacted_outside_auth_router(store):
    app = FastAPI()
    def fail():
        raise RuntimeError(CANARY)
    principal = routes.build_auth_dependency(fail)
    @app.get("/protected")
    def protected(user: AuthPrincipalResponse = Depends(principal)):
        return user
    client = TestClient(app)
    assert_safe(client.get("/protected", headers={"Authorization": "Bearer " + "Z" * 43}), 503, "Authentication unavailable")
    assert_safe(client.get("/protected"), 401, "Authentication required")


@pytest.mark.parametrize("boundary", ["peer", "username", "service"])
def test_unexpected_boundary_errors_are_redacted(store, monkeypatch, boundary):
    client, service, _ = make_client(store)
    def fail(*args, **kwargs):
        raise RuntimeError(CANARY)
    if boundary == "service":
        monkeypatch.setattr(service, "login", fail)
    else:
        monkeypatch.setattr(routes, "admit_" + boundary, fail)
    assert_safe(client.post("/api/v1/auth/login", json={"username": "learner", "password": PASSWORD}), 503, "Authentication unavailable")


def test_real_username_limits_commit_across_credential_failures(store, monkeypatch):
    client, service, _ = make_client(store)
    calls = []
    monkeypatch.setattr(routes, "admit_peer", lambda *a, **kw: RateLimitDecision(True, 0))
    def invalid_credentials(request):
        calls.append(request.username)
        raise AuthServiceError("credentials")
    monkeypatch.setattr(service, "login", invalid_credentials)
    for _ in range(10):
        assert_safe(client.post("/api/v1/auth/login", json={"username": "learner", "password": PASSWORD}), 401, "Invalid credentials")
    response = client.post("/api/v1/auth/login", json={"username": "learner", "password": PASSWORD})
    assert_safe(response, 429, "Too many authentication requests")
    assert 1 <= int(response.headers["retry-after"]) <= 300
    assert len(calls) == 10
    with store() as session:
        row = session.scalars(select(AuthRateLimitBucket)).one()
        assert row.kind == "username" and row.attempt_count == 11


def test_router_creation_does_not_resolve_callbacks():
    def fail():
        pytest.fail("Router creation resolved a runtime callback")
    app = FastAPI()
    app.include_router(routes.create_auth_router(get_service=fail, get_session_factory=fail))
    assert "/api/v1/auth/login" in app.openapi()["paths"]


def test_openapi_has_versioned_paths_error_schema_and_no_422(store):
    _, _, app = make_client(store)
    schema = app.openapi()
    assert set(schema["paths"]) == {"/api/v1/auth/bootstrap", "/api/v1/auth/login", "/api/v1/auth/me", "/api/v1/auth/logout"}
    for methods in schema["paths"].values():
        for operation in methods.values():
            assert "422" not in operation["responses"]
            assert "default" in operation["responses"]
            assert operation["responses"]["400"]["content"]["application/json"]["schema"]["$ref"].endswith("AuthErrorResponse")
    assert "content" not in schema["paths"]["/api/v1/auth/logout"]["post"]["responses"]["204"]


def test_real_peer_limits_persist_before_request_validation(store):
    client, _, _ = make_client(store)
    for _ in range(10):
        assert_safe(client.post("/api/v1/auth/login", json={}), 400, "Invalid authentication request")
    assert_safe(client.post("/api/v1/auth/login", json={}), 429, "Too many authentication requests")
    with store() as session:
        rows = session.scalars(select(AuthRateLimitBucket)).all()
        assert {(row.kind, row.attempt_count) for row in rows} == {("global", 11), ("peer", 11)}
