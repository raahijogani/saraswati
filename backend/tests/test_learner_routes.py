"""Tests for Saraswati learner read router against isolated PostgreSQL schemas."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from typing import Final
import uuid
from uuid import UUID

from fastapi import FastAPI
from fastapi.testclient import TestClient
from pydantic import SecretStr
import pytest
from sqlalchemy import text
from sqlalchemy.orm import Session, sessionmaker

from saraswati_api.auth.config import AuthSettings
from saraswati_api.auth.database import create_auth_engine, create_auth_session_factory
from saraswati_api.auth.routes import build_auth_dependency
from saraswati_api.auth.schemas import AuthBootstrapRequest
from saraswati_api.auth.security import generate_session_token, hash_password, session_token_digest
from saraswati_api.auth.service import AuthService
from saraswati_api.learner_routes import create_learner_read_router
from saraswati_db.auth_models import (
    AuthBootstrapState,
    AuthCredential,
    AuthSession,
)
from saraswati_db.auth_repository import AuthRepository
from saraswati_db.learner_repository import (
    LearnerDimensionSummary,
    LearnerNotFoundError,
    LearnerQualitativeSummary,
    LearnerRepository,
)
from saraswati_db.models import Base, Concept, LEARNER_DIMENSIONS, LearnerState, User

BOOTSTRAP: Final[str] = "B" * 43
PASSWORD: Final[str] = "LearningPassword!42"
CANARY_SECRET: Final[str] = "PRIVATE_LEARNER_CANARY_EVIDENCE_98765"

TABLES = [
    User.__table__,
    Concept.__table__,
    LearnerState.__table__,
    AuthCredential.__table__,
    AuthSession.__table__,
    AuthBootstrapState.__table__,
]


@dataclass(frozen=True)
class UserAuthData:
    user_id: UUID
    username: str
    token: str = field(repr=False)


@dataclass(frozen=True)
class SeedData:
    user1: UserAuthData
    user2: UserAuthData
    u1_observed_concept_id: UUID
    u1_uninitialized_concept_id: UUID
    u2_observed_concept_id: UUID


@pytest.fixture
def store():
    engine = create_auth_engine()
    schema = "test_learner_routes_" + uuid.uuid4().hex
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


@pytest.fixture
def seed_data(store: sessionmaker[Session]) -> SeedData:
    service = AuthService(store, AuthSettings(bootstrap_token=SecretStr(BOOTSTRAP)))

    # 1. Bootstrap User 1
    boot_resp = service.bootstrap(
        AuthBootstrapRequest(
            username="learner1",
            password=SecretStr(PASSWORD),
            bootstrap_token=SecretStr(BOOTSTRAP),
        )
    )
    user1 = UserAuthData(
        user_id=boot_resp.user.user_id,
        username="learner1",
        token=boot_resp.access_token.get_secret_value(),
    )

    # 2. Directly seed User 2 and session
    token2 = generate_session_token()
    user2_id = uuid.uuid4()
    with store.begin() as session:
        user2_orm = User(id=user2_id)
        session.add(user2_orm)
        cred2 = AuthCredential(
            user_id=user2_id,
            username="learner2",
            password_hash=hash_password(PASSWORD),
        )
        session.add(cred2)
        session.flush()
        auth_repo = AuthRepository(session)
        auth_repo.create_session(
            user_id=user2_id,
            token_digest=session_token_digest(token2),
            expires_at=datetime.now(timezone.utc) + timedelta(hours=24),
        )
    user2 = UserAuthData(
        user_id=user2_id,
        username="learner2",
        token=token2,
    )

    # 3. Seed concepts and learner states
    u1_observed_cid = uuid.uuid4()
    u1_uninit_cid = uuid.uuid4()
    u2_observed_cid = uuid.uuid4()

    with store.begin() as session:
        # User 1 observed concept
        session.add(
            Concept(
                id=u1_observed_cid,
                owner_id=user1.user_id,
                title="Limits & Continuity",
                description="Introductory calculus concepts",
            )
        )
        u1_dims = {
            "recognition": {
                "state": "assessed",
                "description": "Understands limits via delta-epsilon reasoning.",
                "evidence": [{"canary": CANARY_SECRET}],
                "confidence": 0.85,
                "uncertainty": 0.15,
            },
            "conceptual_intuition": {
                "state": "not_applicable",
                "description": None,
                "evidence": [],
            },
            "formal_derivation": {
                "state": "unknown",
                "description": None,
                "evidence": [],
            },
            "problem_solving": {
                "state": "unknown",
                "description": None,
                "evidence": [],
            },
            "retention": {
                "state": "unknown",
                "description": None,
                "evidence": [],
            },
        }
        session.add(
            LearnerState(
                owner_id=user1.user_id,
                concept_id=u1_observed_cid,
                dimensions=u1_dims,
                notes=f"Private tutor notes: {CANARY_SECRET}",
                history=[{"event": "initial_assessment", "secret": CANARY_SECRET}],
            )
        )

        # User 1 uninitialized concept (no LearnerState row)
        session.add(
            Concept(
                id=u1_uninit_cid,
                owner_id=user1.user_id,
                title="Derivatives",
                description="Differential calculus",
            )
        )

        # User 2 observed concept
        session.add(
            Concept(
                id=u2_observed_cid,
                owner_id=user2.user_id,
                title="Integrals",
                description="Integral calculus",
            )
        )
        u2_dims = {dim: {"state": "unknown", "description": None} for dim in LEARNER_DIMENSIONS}
        session.add(
            LearnerState(
                owner_id=user2.user_id,
                concept_id=u2_observed_cid,
                dimensions=u2_dims,
            )
        )

    return SeedData(
        user1=user1,
        user2=user2,
        u1_observed_concept_id=u1_observed_cid,
        u1_uninitialized_concept_id=u1_uninit_cid,
        u2_observed_concept_id=u2_observed_cid,
    )


def make_client(
    store: sessionmaker[Session],
    *,
    factory_getter=None,
) -> tuple[TestClient, FastAPI]:
    service = AuthService(store, AuthSettings())
    p_dep = build_auth_dependency(lambda: service)
    f_getter = factory_getter or (lambda: store)
    router = create_learner_read_router(
        require_principal=p_dep,
        get_session_factory=f_getter,
    )
    app = FastAPI()
    app.include_router(router)
    return TestClient(app, raise_server_exceptions=False), app


def assert_no_cache_headers(res) -> None:
    assert res.headers.get("Cache-Control") == "no-store"
    assert res.headers.get("Pragma") == "no-cache"


# =============================================================================
# Router Configuration Tests
# =============================================================================


def test_router_configuration_validation() -> None:
    dummy_factory = lambda: None
    dummy_principal = lambda req: None

    with pytest.raises(ValueError, match="Invalid learner router configuration"):
        create_learner_read_router(
            require_principal="not-callable",  # type: ignore[arg-type]
            get_session_factory=dummy_factory,
        )

    with pytest.raises(ValueError, match="Invalid learner router configuration"):
        create_learner_read_router(
            require_principal=dummy_principal,
            get_session_factory="not-callable",  # type: ignore[arg-type]
        )


# =============================================================================
# Success Cases: Observed Text and Uninitialized Concept
# =============================================================================


def test_owned_observed_concept_success(
    store: sessionmaker[Session],
    seed_data: SeedData,
) -> None:
    client, _ = make_client(store)
    headers = {"Authorization": f"Bearer {seed_data.user1.token}"}
    res = client.get(
        f"/api/v1/graph/concepts/{seed_data.u1_observed_concept_id}/learner",
        headers=headers,
    )
    assert res.status_code == 200
    assert_no_cache_headers(res)

    data = res.json()
    assert data["concept_id"] == str(seed_data.u1_observed_concept_id)

    # Prove no private fields at root level
    assert set(data.keys()) == {"concept_id", "dimensions"}

    dims = data["dimensions"]
    assert tuple(dims.keys()) == LEARNER_DIMENSIONS

    # Prove each dimension has only state and description
    for dim_name, dim_val in dims.items():
        assert set(dim_val.keys()) == {"state", "description"}

    # Prove exact observed text
    assert dims["recognition"]["state"] == "assessed"
    assert dims["recognition"]["description"] == "Understands limits via delta-epsilon reasoning."
    assert dims["conceptual_intuition"]["state"] == "not_applicable"
    assert dims["conceptual_intuition"]["description"] is None
    assert dims["formal_derivation"]["state"] == "unknown"
    assert dims["formal_derivation"]["description"] is None
    assert dims["problem_solving"]["state"] == "unknown"
    assert dims["problem_solving"]["description"] is None
    assert dims["retention"]["state"] == "unknown"
    assert dims["retention"]["description"] is None

    # Prove canary secrets and private fields do not leak in raw text
    assert CANARY_SECRET not in res.text
    assert "notes" not in res.text
    assert "history" not in res.text
    assert "confidence" not in res.text
    assert "uncertainty" not in res.text


def test_owned_uninitialized_concept_returns_all_unknown(
    store: sessionmaker[Session],
    seed_data: SeedData,
) -> None:
    client, _ = make_client(store)
    headers = {"Authorization": f"Bearer {seed_data.user1.token}"}
    res = client.get(
        f"/api/v1/graph/concepts/{seed_data.u1_uninitialized_concept_id}/learner",
        headers=headers,
    )
    assert res.status_code == 200
    assert_no_cache_headers(res)

    data = res.json()
    assert data["concept_id"] == str(seed_data.u1_uninitialized_concept_id)
    assert set(data.keys()) == {"concept_id", "dimensions"}

    dims = data["dimensions"]
    assert tuple(dims.keys()) == LEARNER_DIMENSIONS
    for dim_name in LEARNER_DIMENSIONS:
        assert dims[dim_name]["state"] == "unknown"
        assert dims[dim_name]["description"] is None


# =============================================================================
# Authorization and Security Boundary Tests
# =============================================================================


def test_foreign_and_absent_concept_indistinguishable_404_both_accounts(
    store: sessionmaker[Session],
    seed_data: SeedData,
) -> None:
    client, _ = make_client(store)
    absent_id = uuid.uuid4()
    h1 = {"Authorization": f"Bearer {seed_data.user1.token}"}
    h2 = {"Authorization": f"Bearer {seed_data.user2.token}"}

    # User 1 requesting User 2's concept (foreign) vs absent concept
    res_u1_foreign = client.get(
        f"/api/v1/graph/concepts/{seed_data.u2_observed_concept_id}/learner",
        headers=h1,
    )
    res_u1_absent = client.get(
        f"/api/v1/graph/concepts/{absent_id}/learner",
        headers=h1,
    )

    # User 2 requesting User 1's concept (foreign) vs absent concept
    res_u2_foreign = client.get(
        f"/api/v1/graph/concepts/{seed_data.u1_observed_concept_id}/learner",
        headers=h2,
    )
    res_u2_absent = client.get(
        f"/api/v1/graph/concepts/{absent_id}/learner",
        headers=h2,
    )

    for res in (res_u1_foreign, res_u1_absent, res_u2_foreign, res_u2_absent):
        assert res.status_code == 404
        assert_no_cache_headers(res)
        assert res.json() == {"detail": "Learner concept not found"}


def test_auth_required_missing_revoked_and_before_validation(
    store: sessionmaker[Session],
    seed_data: SeedData,
) -> None:
    client, _ = make_client(store)
    cid = seed_data.u1_observed_concept_id

    # 1. Missing Authorization header
    res_missing = client.get(f"/api/v1/graph/concepts/{cid}/learner")
    assert res_missing.status_code == 401
    assert res_missing.json() == {"detail": "Authentication required"}

    # Revoke a real token and verify this read still runs the auth dependency.
    headers = {"Authorization": f"Bearer {seed_data.user1.token}"}
    url = f"/api/v1/graph/concepts/{cid}/learner"
    assert client.get(url, headers=headers).status_code == 200
    with store.begin() as session:
        assert AuthRepository(session).revoke_session(session_token_digest(seed_data.user1.token))
    revoked = client.get(url, headers=headers)
    assert revoked.status_code == 401
    assert revoked.json() == {"detail": "Authentication required"}
    assert revoked.headers["WWW-Authenticate"] == "Bearer"
    assert_no_cache_headers(revoked)

    # 3. Auth evaluated before validation: malformed UUID path without auth yields 401, not 400
    res_malformed_no_auth = client.get("/api/v1/graph/concepts/invalid-uuid/learner")
    assert res_malformed_no_auth.status_code == 401
    assert res_malformed_no_auth.json() == {"detail": "Authentication required"}

    # 4. Auth evaluated before validation: query string without auth yields 401, not 400
    res_query_no_auth = client.get(f"/api/v1/graph/concepts/{cid}/learner?foo=bar")
    assert res_query_no_auth.status_code == 401
    assert res_query_no_auth.json() == {"detail": "Authentication required"}

    # 5. Auth evaluated before validation: both malformed UUID and query without auth yields 401
    res_both_no_auth = client.get("/api/v1/graph/concepts/invalid-uuid/learner?foo=bar")
    assert res_both_no_auth.status_code == 401
    assert res_both_no_auth.json() == {"detail": "Authentication required"}


# =============================================================================
# Path and Query Validation Tests (400 before factory)
# =============================================================================


@pytest.mark.parametrize(
    "path,query",
    [
        ("not-a-uuid", ""),
        ("123", ""),
        (uuid.uuid4().hex, ""),  # 32 hex chars without hyphens
        ("AAAAAAAA-BBBB-4CCC-8DDD-EEEEEEEEEEEE", ""),  # uppercase
        ("{" + str(uuid.uuid4()) + "}", ""),  # braces
        (str(uuid.uuid4()) + "a", ""),  # 37 chars
        (str(uuid.uuid4())[:-1], ""),  # 35 chars
        (None, "foo=bar"),  # Valid UUID with query string
        (None, "owner=someone"),  # Owner query parameter attempt
        (None, "unknown=1"),  # Unknown query parameter
        (None, "anything"),  # Bare query
        (None, "limit=10"),  # Limit query attempt
    ],
)
def test_canonical_uuid_and_query_validation_before_factory(
    store: sessionmaker[Session],
    seed_data: SeedData,
    path: str | None,
    query: str,
) -> None:
    factory_calls = 0

    def tracked_factory():
        nonlocal factory_calls
        factory_calls += 1
        return store

    client, _ = make_client(store, factory_getter=tracked_factory)
    headers = {"Authorization": f"Bearer {seed_data.user1.token}"}

    target_path = path if path is not None else str(seed_data.u1_observed_concept_id)
    url = f"/api/v1/graph/concepts/{target_path}/learner"
    if query:
        url += f"?{query}"

    res = client.get(url, headers=headers)
    assert res.status_code == 400
    assert_no_cache_headers(res)
    assert res.json() == {"detail": "Invalid learner request"}
    assert factory_calls == 0


# =============================================================================
# 503 Sanitized Failure Tests (Factory, Session, Corruption, Mapper)
# =============================================================================


def test_503_on_factory_getter_failure(
    store: sessionmaker[Session],
    seed_data: SeedData,
) -> None:
    def failing_getter():
        raise RuntimeError("Database pool failure canary")

    client, _ = make_client(store, factory_getter=failing_getter)
    headers = {"Authorization": f"Bearer {seed_data.user1.token}"}
    res = client.get(
        f"/api/v1/graph/concepts/{seed_data.u1_observed_concept_id}/learner",
        headers=headers,
    )
    assert res.status_code == 503
    assert_no_cache_headers(res)
    assert res.json() == {"detail": "Learner state unavailable"}
    assert "Database pool failure canary" not in res.text


def test_503_when_factory_raises_learner_not_found_error(
    store: sessionmaker[Session],
    seed_data: SeedData,
) -> None:
    def not_found_raising_factory():
        raise LearnerNotFoundError("Simulated factory-level not found")

    client, _ = make_client(store, factory_getter=not_found_raising_factory)
    headers = {"Authorization": f"Bearer {seed_data.user1.token}"}
    res = client.get(
        f"/api/v1/graph/concepts/{seed_data.u1_observed_concept_id}/learner",
        headers=headers,
    )
    # Must yield 503, NOT 404!
    assert res.status_code == 503
    assert_no_cache_headers(res)
    assert res.json() == {"detail": "Learner state unavailable"}
    assert "Simulated factory-level not found" not in res.text


def test_503_on_session_context_failure(
    store: sessionmaker[Session],
    seed_data: SeedData,
) -> None:
    class FailingSession:
        def __enter__(self):
            raise RuntimeError("Session acquisition dropped")

        def __exit__(self, *args):
            pass

    client, _ = make_client(store, factory_getter=lambda: FailingSession)
    headers = {"Authorization": f"Bearer {seed_data.user1.token}"}
    res = client.get(
        f"/api/v1/graph/concepts/{seed_data.u1_observed_concept_id}/learner",
        headers=headers,
    )
    assert res.status_code == 503
    assert_no_cache_headers(res)
    assert res.json() == {"detail": "Learner state unavailable"}
    assert "Session acquisition dropped" not in res.text


def test_503_on_repository_data_corruption(
    store: sessionmaker[Session],
    seed_data: SeedData,
) -> None:
    # Corrupt dimensions JSON in DB to an invalid dimension state
    with store.begin() as session:
        state = session.query(LearnerState).filter_by(concept_id=seed_data.u1_observed_concept_id).one()
        corrupted = dict(state.dimensions)
        corrupted["recognition"] = {"state": "corrupted_state_canary", "description": "text"}
        state.dimensions = corrupted

    client, _ = make_client(store)
    headers = {"Authorization": f"Bearer {seed_data.user1.token}"}
    res = client.get(
        f"/api/v1/graph/concepts/{seed_data.u1_observed_concept_id}/learner",
        headers=headers,
    )
    assert res.status_code == 503
    assert_no_cache_headers(res)
    assert res.json() == {"detail": "Learner state unavailable"}
    assert "corrupted_state_canary" not in res.text


@pytest.mark.parametrize("invalid", ["missing-result", "wrong-concept", "wrong-order"])
def test_503_on_invalid_repository_projection(
    store: sessionmaker[Session],
    seed_data: SeedData,
    monkeypatch: pytest.MonkeyPatch,
    invalid: str,
) -> None:
    concept_id = seed_data.u1_observed_concept_id
    expected = tuple(LearnerDimensionSummary(name, "unknown", None) for name in LEARNER_DIMENSIONS)
    bad_summary = None if invalid == "missing-result" else LearnerQualitativeSummary(
        concept_id=seed_data.u2_observed_concept_id if invalid == "wrong-concept" else concept_id,
        dimensions=tuple(reversed(expected)) if invalid == "wrong-order" else expected,
    )
    monkeypatch.setattr(LearnerRepository, "get_qualitative_summary", lambda self, cid: bad_summary)

    client, _ = make_client(store)
    headers = {"Authorization": f"Bearer {seed_data.user1.token}"}
    res = client.get(
        f"/api/v1/graph/concepts/{seed_data.u1_observed_concept_id}/learner",
        headers=headers,
    )
    assert res.status_code == 503
    assert_no_cache_headers(res)
    assert res.json() == {"detail": "Learner state unavailable"}


# =============================================================================
# OpenAPI Schema & DTO Contract Tests
# =============================================================================


def test_openapi_schema_structure_three_dtos_and_no_security_scheme(
    store: sessionmaker[Session],
) -> None:
    _, app = make_client(store)
    schema = app.openapi()

    canonical_path = "/api/v1/graph/concepts/{concept_id}/learner"
    assert canonical_path in schema["paths"]
    op = schema["paths"][canonical_path]["get"]

    # No stock 422
    assert "422" not in op["responses"]

    # 200 response references LearnerQualitativeResponse
    assert "200" in op["responses"]
    resp_200_ref = op["responses"]["200"]["content"]["application/json"]["schema"]["$ref"]
    assert resp_200_ref.endswith("LearnerQualitativeResponse")

    # Error responses reference LearnerErrorResponse
    for code in ("400", "401", "404", "503", "default"):
        assert code in op["responses"]
        err_ref = op["responses"][code]["content"]["application/json"]["schema"]["$ref"]
        assert err_ref.endswith("LearnerErrorResponse")

    # Documented path parameter
    params = {p["name"]: p for p in op.get("parameters", [])}
    assert "concept_id" in params
    assert params["concept_id"]["in"] == "path"
    assert params["concept_id"]["required"] is True
    assert params["concept_id"]["schema"]["type"] == "string"

    # No query parameters
    query_params = [p for p in op.get("parameters", []) if p.get("in") == "query"]
    assert len(query_params) == 0

    # Three reusable DTOs in components.schemas
    schemas = schema["components"]["schemas"]
    assert "LearnerQualitativeResponse" in schemas
    assert "LearnerDimensionsResponse" in schemas
    assert "LearnerDimensionResponse" in schemas
    assert "LearnerErrorResponse" in schemas

    # No nonexistent security scheme declared
    security_schemes = schema.get("components", {}).get("securitySchemes", {})
    assert len(security_schemes) == 0
    assert "security" not in op
