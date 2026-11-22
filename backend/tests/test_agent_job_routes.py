"""Tests for Saraswati agent job control-plane routes against isolated PostgreSQL schemas."""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Final
from unittest.mock import MagicMock
import uuid
from uuid import UUID

from fastapi import FastAPI
from fastapi.testclient import TestClient
from pydantic import SecretStr
import pytest
from sqlalchemy import text
from sqlalchemy.orm import Session, sessionmaker

from saraswati_api.agent_job_routes import create_agent_job_router
from saraswati_api.auth.config import AuthSettings
from saraswati_api.auth.database import create_auth_engine, create_auth_session_factory
from saraswati_api.auth.routes import build_auth_dependency
from saraswati_api.auth.schemas import AuthBootstrapRequest
from saraswati_api.auth.security import generate_session_token, hash_password, session_token_digest
from saraswati_api.auth.service import AuthService
from saraswati_api.graph_cursors import encode_graph_cursor
from saraswati_db.agent_job_repository import (
    AgentJobRepository,
    AgentJobStatus,
    AgentJobValidationError,
)
from saraswati_db.auth_models import (
    AuthBootstrapState,
    AuthCredential,
    AuthSession,
)
from saraswati_db.auth_rate_models import AuthRateLimitBucket
from saraswati_db.auth_repository import AuthRepository
from saraswati_db.models import AgentJob, Base, User

BOOTSTRAP: Final[str] = "B" * 43
PASSWORD: Final[str] = "LearningPassword!42"
CANARY: Final[str] = "PRIVATE_AGENT_JOB_CANARY_SECRET_12345"

TABLES = [
    User.__table__,
    AuthCredential.__table__,
    AuthSession.__table__,
    AuthBootstrapState.__table__,
    AuthRateLimitBucket.__table__,
    AgentJob.__table__,
]


@dataclass(frozen=True)
class UserAuthData:
    user_id: UUID
    username: str
    token: str


@dataclass(frozen=True)
class SeedData:
    user1: UserAuthData
    user2: UserAuthData
    user3_empty: UserAuthData


@pytest.fixture
def store():
    engine = create_auth_engine()
    schema = "test_agent_job_routes_" + uuid.uuid4().hex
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

    # 3. Seed User 3 (empty jobs)
    token3 = generate_session_token()
    user3_id = uuid.uuid4()
    with store.begin() as session:
        user3_orm = User(id=user3_id)
        session.add(user3_orm)
        cred3 = AuthCredential(
            user_id=user3_id,
            username="learner3",
            password_hash=hash_password(PASSWORD),
        )
        session.add(cred3)
        session.flush()
        auth_repo = AuthRepository(session)
        auth_repo.create_session(
            user_id=user3_id,
            token_digest=session_token_digest(token3),
            expires_at=datetime.now(timezone.utc) + timedelta(hours=24),
        )
    user3_empty = UserAuthData(
        user_id=user3_id,
        username="learner3",
        token=token3,
    )

    return SeedData(
        user1=user1,
        user2=user2,
        user3_empty=user3_empty,
    )


def make_client(
    store: sessionmaker[Session],
    *,
    factory_getter=None,
    principal_dep=None,
) -> tuple[TestClient, FastAPI]:
    service = AuthService(store, AuthSettings(bootstrap_token=SecretStr(BOOTSTRAP)))
    p_dep = principal_dep or build_auth_dependency(lambda: service)
    f_getter = factory_getter or (lambda: store)
    router = create_agent_job_router(
        require_principal=p_dep,
        get_session_factory=f_getter,
    )
    app = FastAPI()
    app.include_router(router)
    return TestClient(app, client=("127.0.0.1", 50000)), app


def assert_safe(response, status_code: int, detail: str | None = None) -> None:
    assert response.status_code == status_code
    assert response.headers.get("cache-control") == "no-store"
    assert response.headers.get("pragma") == "no-cache"
    assert "set-cookie" not in response.headers
    assert CANARY not in response.text
    if detail is not None:
        assert response.json() == {"detail": detail}
    if status_code == 401:
        assert response.headers.get("www-authenticate") == "Bearer"


# =============================================================================
# 1. Construction and Configuration Validation
# =============================================================================

def test_router_construction_validation() -> None:
    def dummy_principal(request):
        return None

    def dummy_factory():
        return None

    with pytest.raises(ValueError, match="Invalid agent job router configuration"):
        create_agent_job_router(
            require_principal="not-callable",  # type: ignore[arg-type]
            get_session_factory=dummy_factory,
        )

    with pytest.raises(ValueError, match="Invalid agent job router configuration"):
        create_agent_job_router(
            require_principal=dummy_principal,
            get_session_factory="not-callable",  # type: ignore[arg-type]
        )

    def fail_principal(request):
        pytest.fail("require_principal was invoked at construction")

    def fail_factory():
        pytest.fail("get_session_factory was invoked at construction")

    router = create_agent_job_router(
        require_principal=fail_principal,
        get_session_factory=fail_factory,
    )
    assert router is not None


# =============================================================================
# 2. Authentication Requirement
# =============================================================================

def test_authentication_required_for_all_endpoints(
    store: sessionmaker[Session],
) -> None:
    factory_calls = 0

    def tracked_factory():
        nonlocal factory_calls
        factory_calls += 1
        return store

    client, _ = make_client(store, factory_getter=tracked_factory)
    some_id = str(uuid.uuid4())

    # 1. POST /agent-jobs without auth
    res = client.post("/api/v1/agent-jobs", json={"role": "planner", "max_turns": 10, "max_requested_output_tokens": 100})
    assert_safe(res, 401, "Authentication required")

    # 2. GET /agent-jobs without auth
    res = client.get("/api/v1/agent-jobs")
    assert_safe(res, 401, "Authentication required")

    # 3. GET /agent-jobs/{job_id} without auth
    res = client.get(f"/api/v1/agent-jobs/{some_id}")
    assert_safe(res, 401, "Authentication required")

    # 4. POST /agent-jobs/{job_id}/cancel without auth
    res = client.post(f"/api/v1/agent-jobs/{some_id}/cancel")
    assert_safe(res, 401, "Authentication required")

    # 5. Invalid bearer token format
    res = client.get("/api/v1/agent-jobs", headers={"Authorization": "Bearer bad-token"})
    assert_safe(res, 401, "Authentication required")

    # 6. Session factory is never invoked for unauthenticated requests
    assert factory_calls == 0


# =============================================================================
# 3. Create Validation & 201 Projection
# =============================================================================

def test_create_job_success_and_201_projection(
    store: sessionmaker[Session],
    seed_data: SeedData,
) -> None:
    client, _ = make_client(store)
    headers = {"Authorization": f"Bearer {seed_data.user1.token}"}

    payload = {
        "role": "planner",
        "max_turns": 10,
        "max_requested_output_tokens": 2048,
    }
    res = client.post("/api/v1/agent-jobs", json=payload, headers=headers)
    assert_safe(res, 201)

    data = res.json()
    job_id = UUID(data["id"])
    assert data["role"] == "planner"
    assert data["status"] == "queued"
    assert data["max_turns"] == 10
    assert data["max_requested_output_tokens"] == 2048
    assert data["turns_reserved"] == 0
    assert data["requested_output_tokens_reserved"] == 0
    assert data["remaining_turns"] == 10
    assert data["remaining_requested_output_tokens"] == 2048
    assert data["cancel_requested"] is False
    assert data["started_at"] is None
    assert data["finished_at"] is None
    assert data["error_code"] is None
    assert "created_at" in data
    assert "updated_at" in data

    # Safe bounded projection: sensitive fields MUST NOT be present
    assert "result_metadata" not in data
    assert "owner_id" not in data
    assert "prompts" not in data
    assert "token" not in data
    assert "secret" not in data

    # Verify directly in the database
    with store() as session:
        job = session.get(AgentJob, job_id)
        assert job is not None
        assert job.owner_id == seed_data.user1.user_id
        assert job.role == "planner"
        assert job.status == "queued"
        assert job.result_metadata is None


@pytest.mark.parametrize("role", ["planner", "prober", "teacher", "assessor"])
def test_create_job_all_valid_roles(
    store: sessionmaker[Session],
    seed_data: SeedData,
    role: str,
) -> None:
    client, _ = make_client(store)
    headers = {"Authorization": f"Bearer {seed_data.user1.token}"}

    res = client.post(
        "/api/v1/agent-jobs",
        json={"role": role, "max_turns": 5, "max_requested_output_tokens": 1000},
        headers=headers,
    )
    assert_safe(res, 201)
    assert res.json()["role"] == role


def test_create_job_validation_errors_and_fixed_400(
    store: sessionmaker[Session],
    seed_data: SeedData,
) -> None:
    client, _ = make_client(store)
    headers = {"Authorization": f"Bearer {seed_data.user1.token}"}

    # 1. Invalid role
    res = client.post(
        "/api/v1/agent-jobs",
        json={"role": "superadmin", "max_turns": 10, "max_requested_output_tokens": 100},
        headers=headers,
    )
    assert_safe(res, 400, "Invalid agent-job request")

    # 2. Extra fields forbidden
    res = client.post(
        "/api/v1/agent-jobs",
        json={"role": "planner", "max_turns": 10, "max_requested_output_tokens": 100, "extra_field": "disallowed"},
        headers=headers,
    )
    assert_safe(res, 400, "Invalid agent-job request")

    # 3. Missing fields
    res = client.post(
        "/api/v1/agent-jobs",
        json={"role": "planner", "max_turns": 10},
        headers=headers,
    )
    assert_safe(res, 400, "Invalid agent-job request")

    # 4. Out of bounds max_turns (< 1 or > 10000)
    res = client.post(
        "/api/v1/agent-jobs",
        json={"role": "planner", "max_turns": 0, "max_requested_output_tokens": 100},
        headers=headers,
    )
    assert_safe(res, 400, "Invalid agent-job request")

    res = client.post(
        "/api/v1/agent-jobs",
        json={"role": "planner", "max_turns": 10001, "max_requested_output_tokens": 100},
        headers=headers,
    )
    assert_safe(res, 400, "Invalid agent-job request")

    # 5. Out of bounds max_requested_output_tokens (< 1 or > 10000000)
    res = client.post(
        "/api/v1/agent-jobs",
        json={"role": "planner", "max_turns": 10, "max_requested_output_tokens": 0},
        headers=headers,
    )
    assert_safe(res, 400, "Invalid agent-job request")

    res = client.post(
        "/api/v1/agent-jobs",
        json={"role": "planner", "max_turns": 10, "max_requested_output_tokens": 10000001},
        headers=headers,
    )
    assert_safe(res, 400, "Invalid agent-job request")

    # 6. Type mismatch: boolean rejected where int expected
    res = client.post(
        "/api/v1/agent-jobs",
        json={"role": "planner", "max_turns": True, "max_requested_output_tokens": 100},
        headers=headers,
    )
    assert_safe(res, 400, "Invalid agent-job request")

    # 7. Type mismatch: string rejected where int expected
    res = client.post(
        "/api/v1/agent-jobs",
        json={"role": "planner", "max_turns": "10", "max_requested_output_tokens": 100},
        headers=headers,
    )
    assert_safe(res, 400, "Invalid agent-job request")

    # 8. Query parameter rejected on POST
    res = client.post(
        "/api/v1/agent-jobs?foo=bar",
        json={"role": "planner", "max_turns": 10, "max_requested_output_tokens": 100},
        headers=headers,
    )
    assert_safe(res, 400, "Invalid agent-job request")

    # 9. Malformed JSON
    res = client.post(
        "/api/v1/agent-jobs",
        content=b"{bad json",
        headers={**headers, "Content-Type": "application/json"},
    )
    assert_safe(res, 400, "Invalid agent-job request")


# =============================================================================
# 4. Owner Isolation (Read, List, Cancel)
# =============================================================================

def test_owner_isolation_read_list_and_cancel(
    store: sessionmaker[Session],
    seed_data: SeedData,
) -> None:
    client, _ = make_client(store)
    h1 = {"Authorization": f"Bearer {seed_data.user1.token}"}
    h2 = {"Authorization": f"Bearer {seed_data.user2.token}"}

    # User 1 creates 2 jobs
    res1_a = client.post("/api/v1/agent-jobs", json={"role": "planner", "max_turns": 10, "max_requested_output_tokens": 100}, headers=h1)
    res1_b = client.post("/api/v1/agent-jobs", json={"role": "prober", "max_turns": 5, "max_requested_output_tokens": 50}, headers=h1)
    u1_job_a = res1_a.json()["id"]
    u1_job_b = res1_b.json()["id"]

    # User 2 creates 1 job
    res2 = client.post("/api/v1/agent-jobs", json={"role": "teacher", "max_turns": 8, "max_requested_output_tokens": 80}, headers=h2)
    u2_job = res2.json()["id"]

    # User 1 list only sees User 1's jobs
    list1 = client.get("/api/v1/agent-jobs", headers=h1).json()
    u1_ids = {item["id"] for item in list1["items"]}
    assert u1_ids == {u1_job_a, u1_job_b}
    assert u2_job not in u1_ids

    # User 2 list only sees User 2's jobs
    list2 = client.get("/api/v1/agent-jobs", headers=h2).json()
    u2_ids = {item["id"] for item in list2["items"]}
    assert u2_ids == {u2_job}
    assert u1_job_a not in u2_ids
    assert u1_job_b not in u2_ids

    # User 1 trying to read User 2's job -> 404
    foreign_get = client.get(f"/api/v1/agent-jobs/{u2_job}", headers=h1)
    assert_safe(foreign_get, 404, "Agent job not found")

    # User 1 trying to read nonexistent job -> 404
    nonexistent_id = str(uuid.uuid4())
    nonexistent_get = client.get(f"/api/v1/agent-jobs/{nonexistent_id}", headers=h1)
    assert_safe(nonexistent_get, 404, "Agent job not found")

    # Both 404 responses are indistinguishable
    assert foreign_get.status_code == nonexistent_get.status_code
    assert foreign_get.json() == nonexistent_get.json()
    assert foreign_get.headers.get("cache-control") == nonexistent_get.headers.get("cache-control")

    # User 1 trying to cancel User 2's job -> 404
    foreign_cancel = client.post(f"/api/v1/agent-jobs/{u2_job}/cancel", headers=h1)
    assert_safe(foreign_cancel, 404, "Agent job not found")

    # User 1 trying to cancel nonexistent job -> 404
    nonexistent_cancel = client.post(f"/api/v1/agent-jobs/{nonexistent_id}/cancel", headers=h1)
    assert_safe(nonexistent_cancel, 404, "Agent job not found")

    # Both cancel 404 responses are indistinguishable
    assert foreign_cancel.status_code == nonexistent_cancel.status_code
    assert foreign_cancel.json() == nonexistent_cancel.json()


# =============================================================================
# 5. List Filters, Limits, and Bounded Keyset Pagination
# =============================================================================

def test_list_filters_and_bounded_pagination(
    store: sessionmaker[Session],
    seed_data: SeedData,
) -> None:
    client, _ = make_client(store)
    headers = {"Authorization": f"Bearer {seed_data.user1.token}"}

    # Seed 3 jobs for user 1 with different roles
    r1 = client.post("/api/v1/agent-jobs", json={"role": "planner", "max_turns": 10, "max_requested_output_tokens": 100}, headers=headers).json()
    r2 = client.post("/api/v1/agent-jobs", json={"role": "prober", "max_turns": 10, "max_requested_output_tokens": 100}, headers=headers).json()
    r3 = client.post("/api/v1/agent-jobs", json={"role": "teacher", "max_turns": 10, "max_requested_output_tokens": 100}, headers=headers).json()

    # Filter by role
    res = client.get("/api/v1/agent-jobs?role=planner", headers=headers)
    assert_safe(res, 200)
    items = res.json()["items"]
    assert len(items) == 1
    assert items[0]["id"] == r1["id"]

    # Filter by status
    res = client.get("/api/v1/agent-jobs?status=queued", headers=headers)
    assert_safe(res, 200)
    assert len(res.json()["items"]) == 3

    # Invalid role filter -> 400
    res = client.get("/api/v1/agent-jobs?role=invalid_role", headers=headers)
    assert_safe(res, 400, "Invalid agent-job request")

    # Invalid status filter -> 400
    res = client.get("/api/v1/agent-jobs?status=invalid_status", headers=headers)
    assert_safe(res, 400, "Invalid agent-job request")

    # Disallowed query parameters -> 400
    res = client.get("/api/v1/agent-jobs?unexpected=foo", headers=headers)
    assert_safe(res, 400, "Invalid agent-job request")

    # Duplicate query parameters -> 400
    res = client.get("/api/v1/agent-jobs?limit=10&limit=20", headers=headers)
    assert_safe(res, 400, "Invalid agent-job request")

    # Limit boundary tests
    res = client.get("/api/v1/agent-jobs?limit=0", headers=headers)
    assert_safe(res, 400, "Invalid agent-job request")

    res = client.get("/api/v1/agent-jobs?limit=501", headers=headers)
    assert_safe(res, 400, "Invalid agent-job request")

    res = client.get("/api/v1/agent-jobs?limit=abc", headers=headers)
    assert_safe(res, 400, "Invalid agent-job request")

    # Keyset pagination: page 1 with limit=2
    res_page1 = client.get("/api/v1/agent-jobs?limit=2", headers=headers)
    assert_safe(res_page1, 200)
    page1_data = res_page1.json()
    assert len(page1_data["items"]) == 2
    next_cursor = page1_data["next_cursor"]
    assert next_cursor is not None

    # Page 2 with cursor
    res_page2 = client.get(f"/api/v1/agent-jobs?limit=2&cursor={next_cursor}", headers=headers)
    assert_safe(res_page2, 200)
    page2_data = res_page2.json()
    assert len(page2_data["items"]) == 1
    assert page2_data["next_cursor"] is None

    # Keyset pagination with after_id (UUID)
    first_item_id = page1_data["items"][0]["id"]
    res_after = client.get(f"/api/v1/agent-jobs?after_id={first_item_id}", headers=headers)
    assert_safe(res_after, 200)
    assert len(res_after.json()["items"]) == 2

    # Reject both cursor and after_id
    res_both = client.get(f"/api/v1/agent-jobs?cursor={next_cursor}&after_id={first_item_id}", headers=headers)
    assert_safe(res_both, 400, "Invalid agent-job request")

    # Reject invalid cursor
    res_bad_cursor = client.get("/api/v1/agent-jobs?cursor=not-a-cursor", headers=headers)
    assert_safe(res_bad_cursor, 400, "Invalid agent-job request")

    # Query string length > 256 bytes -> 400
    long_query = "limit=10&" + "x" * 250
    res_long = client.get(f"/api/v1/agent-jobs?{long_query}", headers=headers)
    assert_safe(res_long, 400, "Invalid agent-job request")


# =============================================================================
# 6. Cancellation Idempotence & Terminal Conflict
# =============================================================================

def test_cancellation_idempotence_and_terminal_conflict(
    store: sessionmaker[Session],
    seed_data: SeedData,
) -> None:
    client, _ = make_client(store)
    headers = {"Authorization": f"Bearer {seed_data.user1.token}"}

    # 1. Cancel queued job
    res_create = client.post(
        "/api/v1/agent-jobs",
        json={"role": "planner", "max_turns": 10, "max_requested_output_tokens": 100},
        headers=headers,
    )
    job_id = res_create.json()["id"]

    res_cancel1 = client.post(f"/api/v1/agent-jobs/{job_id}/cancel", headers=headers)
    assert_safe(res_cancel1, 200)
    data1 = res_cancel1.json()
    assert data1["status"] == "cancelled"
    assert data1["cancel_requested"] is True
    assert data1["finished_at"] is not None

    # 2. Idempotent cancel on already cancelled job
    res_cancel2 = client.post(f"/api/v1/agent-jobs/{job_id}/cancel", headers=headers)
    assert_safe(res_cancel2, 200)
    data2 = res_cancel2.json()
    assert data2["status"] == "cancelled"
    assert data2["cancel_requested"] is True
    assert data2["id"] == job_id

    # 3. Terminal completed conflict -> 409
    res_completed = client.post(
        "/api/v1/agent-jobs",
        json={"role": "planner", "max_turns": 10, "max_requested_output_tokens": 100},
        headers=headers,
    )
    comp_id = res_completed.json()["id"]
    with store() as session:
        repo = AgentJobRepository(session, seed_data.user1.user_id)
        repo.update(comp_id, status=AgentJobStatus.RUNNING.value)
        repo.update(comp_id, status=AgentJobStatus.COMPLETED.value)
        session.commit()

    res_comp_cancel = client.post(f"/api/v1/agent-jobs/{comp_id}/cancel", headers=headers)
    assert_safe(res_comp_cancel, 409, "Agent job conflict")

    # 4. Terminal failed conflict -> 409
    res_failed = client.post(
        "/api/v1/agent-jobs",
        json={"role": "prober", "max_turns": 10, "max_requested_output_tokens": 100},
        headers=headers,
    )
    fail_id = res_failed.json()["id"]
    with store() as session:
        repo = AgentJobRepository(session, seed_data.user1.user_id)
        repo.update(fail_id, status=AgentJobStatus.RUNNING.value)
        repo.update(fail_id, status=AgentJobStatus.FAILED.value, error_code="timeout_error")
        session.commit()

    res_fail_cancel = client.post(f"/api/v1/agent-jobs/{fail_id}/cancel", headers=headers)
    assert_safe(res_fail_cancel, 409, "Agent job conflict")


# =============================================================================
# 7. Get Job Detail & Syntax Validation
# =============================================================================

def test_get_job_detail_and_syntax_validation(
    store: sessionmaker[Session],
    seed_data: SeedData,
) -> None:
    client, _ = make_client(store)
    headers = {"Authorization": f"Bearer {seed_data.user1.token}"}

    res_create = client.post(
        "/api/v1/agent-jobs",
        json={"role": "planner", "max_turns": 10, "max_requested_output_tokens": 100},
        headers=headers,
    )
    job_id = res_create.json()["id"]

    # Valid get
    res_get = client.get(f"/api/v1/agent-jobs/{job_id}", headers=headers)
    assert_safe(res_get, 200)
    assert res_get.json()["id"] == job_id

    # Malformed job_id path parameter -> 400
    res_malformed = client.get("/api/v1/agent-jobs/not-a-uuid", headers=headers)
    assert_safe(res_malformed, 400, "Invalid agent-job request")

    # Non-empty query string on detail get -> 400
    res_query = client.get(f"/api/v1/agent-jobs/{job_id}?foo=bar", headers=headers)
    assert_safe(res_query, 400, "Invalid agent-job request")

    # Non-empty query string on cancel -> 400
    res_cancel_query = client.post(f"/api/v1/agent-jobs/{job_id}/cancel?foo=bar", headers=headers)
    assert_safe(res_cancel_query, 400, "Invalid agent-job request")


# =============================================================================
# 8. Database Failures Return Fixed 503 Without Leakage
# =============================================================================

@pytest.mark.parametrize("endpoint", ["create", "list", "get", "cancel"])
def test_storage_failure_returns_fixed_503_without_leakage(
    store: sessionmaker[Session],
    seed_data: SeedData,
    monkeypatch: pytest.MonkeyPatch,
    endpoint: str,
) -> None:
    client, _ = make_client(store)
    headers = {"Authorization": f"Bearer {seed_data.user1.token}"}

    res_create = client.post(
        "/api/v1/agent-jobs",
        json={"role": "planner", "max_turns": 10, "max_requested_output_tokens": 100},
        headers=headers,
    )
    job_id = res_create.json()["id"]

    def raising_method(*args, **kwargs):
        raise RuntimeError(f"Database crash with secret {CANARY}")

    if endpoint == "create":
        monkeypatch.setattr(AgentJobRepository, "create", raising_method)
        res = client.post(
            "/api/v1/agent-jobs",
            json={"role": "planner", "max_turns": 10, "max_requested_output_tokens": 100},
            headers=headers,
        )
    elif endpoint == "list":
        monkeypatch.setattr(AgentJobRepository, "list", raising_method)
        res = client.get("/api/v1/agent-jobs", headers=headers)
    elif endpoint == "get":
        monkeypatch.setattr(AgentJobRepository, "get", raising_method)
        res = client.get(f"/api/v1/agent-jobs/{job_id}", headers=headers)
    elif endpoint == "cancel":
        monkeypatch.setattr(AgentJobRepository, "cancel", raising_method)
        res = client.post(f"/api/v1/agent-jobs/{job_id}/cancel", headers=headers)

    assert_safe(res, 503, "Agent jobs unavailable")
    assert CANARY not in res.text


# =============================================================================
# 9. No Metadata or Prompt Leakage
# =============================================================================

def test_no_metadata_or_prompt_exposure(
    store: sessionmaker[Session],
    seed_data: SeedData,
) -> None:
    client, _ = make_client(store)
    headers = {"Authorization": f"Bearer {seed_data.user1.token}"}

    # 1. Create a job
    res = client.post(
        "/api/v1/agent-jobs",
        json={"role": "planner", "max_turns": 10, "max_requested_output_tokens": 100},
        headers=headers,
    )
    job_id = res.json()["id"]

    # 2. Directly populate result_metadata in the database with a canary
    with store() as session:
        job = session.get(AgentJob, UUID(job_id))
        assert job is not None
        job.result_metadata = {"step": 1, "canary": CANARY}
        session.commit()

    # 3. GET detail does not expose result_metadata or canary
    res_get = client.get(f"/api/v1/agent-jobs/{job_id}", headers=headers)
    assert_safe(res_get, 200)
    data = res_get.json()
    assert "result_metadata" not in data
    assert CANARY not in res_get.text

    # 4. GET list does not expose result_metadata or canary
    res_list = client.get("/api/v1/agent-jobs", headers=headers)
    assert_safe(res_list, 200)
    for item in res_list.json()["items"]:
        assert "result_metadata" not in item
    assert CANARY not in res_list.text


# =============================================================================
# 10. Commit and Rollback Behavior
# =============================================================================

def test_create_and_cancel_transaction_lifecycle(
    store: sessionmaker[Session],
    seed_data: SeedData,
) -> None:
    headers = {"Authorization": f"Bearer {seed_data.user1.token}"}

    active_session: Session | None = None
    commit_count = 0
    explicit_rollback_count = 0

    def tracking_factory() -> Session:
        nonlocal active_session
        s = store()
        active_session = s
        orig_commit = s.commit
        orig_rollback = s.rollback

        def tracked_commit():
            nonlocal commit_count
            commit_count += 1
            return orig_commit()

        def tracked_rollback():
            nonlocal explicit_rollback_count
            explicit_rollback_count += 1
            return orig_rollback()

        s.commit = tracked_commit  # type: ignore[method-assign]
        s.rollback = tracked_rollback  # type: ignore[method-assign]
        return s

    client, _ = make_client(store, factory_getter=lambda: tracking_factory)

    # 1. Successful create -> commit invoked exactly once.
    res = client.post(
        "/api/v1/agent-jobs",
        json={"role": "planner", "max_turns": 10, "max_requested_output_tokens": 100},
        headers=headers,
    )
    assert_safe(res, 201)
    job_id = res.json()["id"]
    assert commit_count == 1
    # The session context manager may issue a cleanup rollback after commit;
    # only the explicit route failure path is asserted below.
    commit_count = 0
    explicit_rollback_count = 0

    # 2. Failed cancel on nonexistent job -> rollback invoked, no commit
    res_bad = client.post(f"/api/v1/agent-jobs/{uuid.uuid4()}/cancel", headers=headers)
    assert_safe(res_bad, 404, "Agent job not found")
    assert commit_count == 0
    assert explicit_rollback_count == 1

    commit_count = 0
    explicit_rollback_count = 0

    # 3. Successful cancel -> commit invoked exactly once
    res_cancel = client.post(f"/api/v1/agent-jobs/{job_id}/cancel", headers=headers)
    assert_safe(res_cancel, 200)
    assert commit_count == 1
    assert explicit_rollback_count == 0
