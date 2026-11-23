"""Tests for Saraswati agent job event routes against isolated PostgreSQL schemas."""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Any, Final
from unittest.mock import MagicMock
import uuid
from uuid import UUID

from fastapi import FastAPI
from fastapi.testclient import TestClient
from pydantic import SecretStr
import pytest
from sqlalchemy import text
from sqlalchemy.orm import Session, sessionmaker

from saraswati_api.agent_job_event_routes import (
    AgentJobEventPageResponse,
    AgentJobEventResponse,
    AgentTelemetryResponse,
    create_agent_job_event_router,
    decode_event_cursor,
    encode_event_cursor,
)
from saraswati_api.agent_job_routes import create_agent_job_router
from saraswati_api.ai.agent_telemetry import (
    MAX_SEQUENCE,
    MAX_TOKEN_COUNT,
    AgentJobEvent,
    AgentJobEventKind,
    AgentJobStatus,
    AgentTelemetry,
    create_agent_job_event,
)
from saraswati_api.auth.config import AuthSettings
from saraswati_api.auth.database import create_auth_engine, create_auth_session_factory
from saraswati_api.auth.routes import build_auth_dependency
from saraswati_api.auth.schemas import AuthBootstrapRequest
from saraswati_api.auth.security import generate_session_token, hash_password, session_token_digest
from saraswati_api.auth.service import AuthService
from saraswati_db.agent_job_repository import AgentJobRepository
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
CANARY: Final[str] = "PRIVATE_AGENT_JOB_EVENT_CANARY_SECRET_67890"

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
    schema = "test_agent_job_event_routes_" + uuid.uuid4().hex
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

    # 2. Seed User 2 and session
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

    # 3. Seed User 3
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
    event_source: Any = None,
    factory_getter=None,
    principal_dep=None,
) -> tuple[TestClient, FastAPI]:
    service = AuthService(store, AuthSettings(bootstrap_token=SecretStr(BOOTSTRAP)))
    p_dep = principal_dep or build_auth_dependency(lambda: service)
    f_getter = factory_getter or (lambda: store)
    events_router = create_agent_job_event_router(
        require_principal=p_dep,
        get_session_factory=f_getter,
        event_source=event_source,
    )
    jobs_router = create_agent_job_router(
        require_principal=p_dep,
        get_session_factory=f_getter,
    )
    app = FastAPI()
    app.include_router(jobs_router)
    app.include_router(events_router)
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
# 1. Router Construction and Configuration
# =============================================================================

def test_router_construction_validation() -> None:
    def dummy_principal(request):
        return None

    def dummy_factory():
        return None

    with pytest.raises(ValueError, match="Invalid agent job router configuration"):
        create_agent_job_event_router(
            require_principal="not-callable",  # type: ignore[arg-type]
            get_session_factory=dummy_factory,
        )

    with pytest.raises(ValueError, match="Invalid agent job router configuration"):
        create_agent_job_event_router(
            require_principal=dummy_principal,
            get_session_factory="not-callable",  # type: ignore[arg-type]
        )

    def fail_principal(request):
        pytest.fail("require_principal was invoked at construction")

    def fail_factory():
        pytest.fail("get_session_factory was invoked at construction")

    router = create_agent_job_event_router(
        require_principal=fail_principal,
        get_session_factory=fail_factory,
    )
    assert router is not None


# =============================================================================
# 2. Authentication Requirement
# =============================================================================

def test_authentication_required_and_no_store(
    store: sessionmaker[Session],
) -> None:
    client, _ = make_client(store)
    some_id = str(uuid.uuid4())

    # GET without auth
    resp = client.get(f"/api/v1/agent-jobs/{some_id}/events")
    assert_safe(resp, 401, "Authentication required")

    # GET with invalid token
    resp = client.get(
        f"/api/v1/agent-jobs/{some_id}/events",
        headers={"Authorization": "Bearer invalid_token_123"},
    )
    assert_safe(resp, 401, "Authentication required")


# =============================================================================
# 3. Path Parameter and Query Parameter Validation
# =============================================================================

def test_path_and_query_validation(
    store: sessionmaker[Session],
    seed_data: SeedData,
) -> None:
    client, _ = make_client(store)
    headers = {"Authorization": f"Bearer {seed_data.user1.token}"}
    valid_id = str(uuid.uuid4())

    # Invalid UUID paths
    for bad_id in ("123", "not-a-uuid", valid_id + "-extra", " " + valid_id):
        resp = client.get(f"/api/v1/agent-jobs/{bad_id}/events", headers=headers)
        assert_safe(resp, 400, "Invalid agent-job request")

    # FastAPI's canonical UUID path converter rejects uppercase UUID text before
    # the handler, so this is a router-level not-found response.
    resp = client.get(f"/api/v1/agent-jobs/{valid_id.upper()}/events", headers=headers)
    assert_safe(resp, 404)

    # Oversized query string (> 256 bytes)
    oversized_query = "x=" + "a" * 260
    resp = client.get(f"/api/v1/agent-jobs/{valid_id}/events?{oversized_query}", headers=headers)
    assert_safe(resp, 400, "Invalid agent-job request")

    # Unknown query parameters
    resp = client.get(f"/api/v1/agent-jobs/{valid_id}/events?foreign_param=1", headers=headers)
    assert_safe(resp, 400, "Invalid agent-job request")

    # Duplicate query parameters
    resp = client.get(f"/api/v1/agent-jobs/{valid_id}/events?limit=10&limit=20", headers=headers)
    assert_safe(resp, 400, "Invalid agent-job request")

    # TestClient/HTTPX drops a bare trailing '?', so the router sees no query.
    resp = client.get(f"/api/v1/agent-jobs/{valid_id}/events?", headers=headers)
    assert_safe(resp, 404)

    # Invalid limits
    for bad_limit in ("0", "-1", "501", "abc", "10.5", " 10", "+10", "1000"):
        resp = client.get(f"/api/v1/agent-jobs/{valid_id}/events?limit={bad_limit}", headers=headers)
        assert_safe(resp, 400, "Invalid agent-job request")

    # Invalid cursor
    for bad_cursor in ("", "abc", "-1", "c1.invalid_base64!", "c1.AAAAAAAAAA_"):
        resp = client.get(f"/api/v1/agent-jobs/{valid_id}/events?cursor={bad_cursor}", headers=headers)
        assert_safe(resp, 400, "Invalid agent-job request")

    # Invalid after_sequence
    for bad_seq in ("-1", "abc", "1.5", "+5", " 5", "9999999999999999999999999"):
        resp = client.get(f"/api/v1/agent-jobs/{valid_id}/events?after_sequence={bad_seq}", headers=headers)
        assert_safe(resp, 400, "Invalid agent-job request")

    # Conflicting cursor and after_sequence
    resp = client.get(
        f"/api/v1/agent-jobs/{valid_id}/events?cursor=c1.AAAAAAAAAAE&after_sequence=1",
        headers=headers,
    )
    assert_safe(resp, 400, "Invalid agent-job request")

    # Invalid boolean queries
    for bad_bool in ("maybe", "2", "True!", "none"):
        resp = client.get(f"/api/v1/agent-jobs/{valid_id}/events?terminal={bad_bool}", headers=headers)
        assert_safe(resp, 400, "Invalid agent-job request")
        resp = client.get(f"/api/v1/agent-jobs/{valid_id}/events?replay={bad_bool}", headers=headers)
        assert_safe(resp, 400, "Invalid agent-job request")


# =============================================================================
# 4. Owner Scoping and Indistinguishable 404 for Foreign/Missing Jobs
# =============================================================================

def test_owner_isolation_and_foreign_missing_indistinguishable(
    store: sessionmaker[Session],
    seed_data: SeedData,
) -> None:
    client, _ = make_client(store)
    h1 = {"Authorization": f"Bearer {seed_data.user1.token}"}
    h2 = {"Authorization": f"Bearer {seed_data.user2.token}"}

    # User 1 creates a job
    create_resp = client.post(
        "/api/v1/agent-jobs",
        json={"role": "planner", "max_turns": 5, "max_requested_output_tokens": 1000},
        headers=h1,
    )
    assert create_resp.status_code == 201
    job1_id = create_resp.json()["id"]

    # User 2 creates a job
    create_resp2 = client.post(
        "/api/v1/agent-jobs",
        json={"role": "prober", "max_turns": 3, "max_requested_output_tokens": 500},
        headers=h2,
    )
    assert create_resp2.status_code == 201
    job2_id = create_resp2.json()["id"]

    # User 1 accesses User 1's job -> 200 (empty stream by default)
    resp = client.get(f"/api/v1/agent-jobs/{job1_id}/events", headers=h1)
    assert_safe(resp, 200)
    assert resp.json() == {"items": [], "next_cursor": None}

    # User 2 accesses User 1's job -> 404
    resp_foreign = client.get(f"/api/v1/agent-jobs/{job1_id}/events", headers=h2)
    assert_safe(resp_foreign, 404, "Agent job not found")

    # User 1 accesses non-existent job -> 404
    non_existent_id = str(uuid.uuid4())
    resp_missing = client.get(f"/api/v1/agent-jobs/{non_existent_id}/events", headers=h1)
    assert_safe(resp_missing, 404, "Agent job not found")

    # Verify foreign and missing responses are indistinguishable
    assert resp_foreign.status_code == resp_missing.status_code
    assert resp_foreign.json() == resp_missing.json()
    assert resp_foreign.headers.get("cache-control") == resp_missing.headers.get("cache-control")
    assert resp_foreign.headers.get("pragma") == resp_missing.headers.get("pragma")


# =============================================================================
# 5. Terminal States (Completed, Failed, Cancelled) and Reconnect Cursors
# =============================================================================

def test_every_terminal_state_and_reconnection(
    store: sessionmaker[Session],
    seed_data: SeedData,
) -> None:
    events_store: dict[UUID, list[AgentJobEvent]] = {}

    def event_source(jid: UUID, uid: UUID):
        return events_store.get(jid, ())

    client, _ = make_client(store, event_source=event_source)
    h1 = {"Authorization": f"Bearer {seed_data.user1.token}"}
    now = datetime.now(timezone.utc)

    # --- 1. Completed Job ---
    c_resp = client.post(
        "/api/v1/agent-jobs",
        json={"role": "planner", "max_turns": 10, "max_requested_output_tokens": 1000},
        headers=h1,
    )
    job_completed_id = UUID(c_resp.json()["id"])
    with store.begin() as session:
        repo = AgentJobRepository(session, owner_id=seed_data.user1.user_id)
        repo.update(job_completed_id, status="running")
        repo.update(job_completed_id, status="completed")

    events_store[job_completed_id] = [
        create_agent_job_event(
            sequence=1,
            job_id=job_completed_id,
            role="planner",
            kind=AgentJobEventKind.QUEUED,
            observed_at=now,
        ),
        create_agent_job_event(
            sequence=2,
            job_id=job_completed_id,
            role="planner",
            kind=AgentJobEventKind.RUNNING,
            observed_at=now + timedelta(seconds=1),
        ),
        create_agent_job_event(
            sequence=3,
            job_id=job_completed_id,
            role="planner",
            kind=AgentJobEventKind.PROGRESS,
            observed_at=now + timedelta(seconds=2),
        ),
        create_agent_job_event(
            sequence=4,
            job_id=job_completed_id,
            role="planner",
            kind=AgentJobEventKind.COMPLETED,
            observed_at=now + timedelta(seconds=3),
        ),
    ]

    resp = client.get(f"/api/v1/agent-jobs/{job_completed_id}/events", headers=h1)
    assert_safe(resp, 200)
    data = resp.json()
    assert len(data["items"]) == 4
    assert data["next_cursor"] is None
    assert data["items"][3]["kind"] == "completed"
    assert data["items"][3]["status"] == "completed"

    # Reconnect after sequence 4
    reconnect = client.get(
        f"/api/v1/agent-jobs/{job_completed_id}/events?after_sequence=4",
        headers=h1,
    )
    assert_safe(reconnect, 200)
    assert reconnect.json() == {"items": [], "next_cursor": None}

    # Terminal filter query
    term_resp = client.get(
        f"/api/v1/agent-jobs/{job_completed_id}/events?terminal=true",
        headers=h1,
    )
    assert_safe(term_resp, 200)
    term_data = term_resp.json()
    assert len(term_data["items"]) == 1
    assert term_data["items"][0]["kind"] == "completed"

    # --- 2. Failed Job ---
    f_resp = client.post(
        "/api/v1/agent-jobs",
        json={"role": "prober", "max_turns": 5, "max_requested_output_tokens": 500},
        headers=h1,
    )
    job_failed_id = UUID(f_resp.json()["id"])
    with store.begin() as session:
        repo = AgentJobRepository(session, owner_id=seed_data.user1.user_id)
        repo.update(job_failed_id, status="running")
        repo.update(job_failed_id, status="failed", error_code="turn_budget_exceeded")

    events_store[job_failed_id] = [
        create_agent_job_event(
            sequence=1,
            job_id=job_failed_id,
            role="prober",
            kind=AgentJobEventKind.QUEUED,
            observed_at=now,
        ),
        create_agent_job_event(
            sequence=2,
            job_id=job_failed_id,
            role="prober",
            kind=AgentJobEventKind.RUNNING,
            observed_at=now + timedelta(seconds=1),
        ),
        create_agent_job_event(
            sequence=3,
            job_id=job_failed_id,
            role="prober",
            kind=AgentJobEventKind.FAILED,
            observed_at=now + timedelta(seconds=2),
            error_code="turn_budget_exceeded",
        ),
    ]

    resp_f = client.get(f"/api/v1/agent-jobs/{job_failed_id}/events", headers=h1)
    assert_safe(resp_f, 200)
    data_f = resp_f.json()
    assert len(data_f["items"]) == 3
    assert data_f["next_cursor"] is None
    assert data_f["items"][2]["kind"] == "failed"
    assert data_f["items"][2]["status"] == "failed"
    assert data_f["items"][2]["error_code"] == "turn_budget_exceeded"

    # Reconnect after sequence 3
    reconnect_f = client.get(
        f"/api/v1/agent-jobs/{job_failed_id}/events?after_sequence=3",
        headers=h1,
    )
    assert_safe(reconnect_f, 200)
    assert reconnect_f.json() == {"items": [], "next_cursor": None}

    # --- 3. Cancelled Job ---
    can_resp = client.post(
        "/api/v1/agent-jobs",
        json={"role": "teacher", "max_turns": 8, "max_requested_output_tokens": 800},
        headers=h1,
    )
    job_cancelled_id = UUID(can_resp.json()["id"])
    with store.begin() as session:
        repo = AgentJobRepository(session, owner_id=seed_data.user1.user_id)
        repo.cancel(job_cancelled_id)

    events_store[job_cancelled_id] = [
        create_agent_job_event(
            sequence=1,
            job_id=job_cancelled_id,
            role="teacher",
            kind=AgentJobEventKind.QUEUED,
            observed_at=now,
        ),
        create_agent_job_event(
            sequence=2,
            job_id=job_cancelled_id,
            role="teacher",
            kind=AgentJobEventKind.RUNNING,
            observed_at=now + timedelta(seconds=1),
        ),
        create_agent_job_event(
            sequence=3,
            job_id=job_cancelled_id,
            role="teacher",
            kind=AgentJobEventKind.CANCELLED,
            observed_at=now + timedelta(seconds=2),
            error_code="user_cancelled",
        ),
    ]

    resp_c = client.get(f"/api/v1/agent-jobs/{job_cancelled_id}/events", headers=h1)
    assert_safe(resp_c, 200)
    data_c = resp_c.json()
    assert len(data_c["items"]) == 3
    assert data_c["next_cursor"] is None
    assert data_c["items"][2]["kind"] == "cancelled"
    assert data_c["items"][2]["status"] == "cancelled"
    assert data_c["items"][2]["error_code"] == "user_cancelled"


# =============================================================================
# 6. Bounded Replay and Keyset Cursor Pagination
# =============================================================================

def test_bounded_replay_and_cursor_pagination(
    store: sessionmaker[Session],
    seed_data: SeedData,
) -> None:
    now = datetime.now(timezone.utc)
    c_resp = None

    client, _ = make_client(store)
    h1 = {"Authorization": f"Bearer {seed_data.user1.token}"}

    create_resp = client.post(
        "/api/v1/agent-jobs",
        json={"role": "assessor", "max_turns": 10, "max_requested_output_tokens": 1000},
        headers=h1,
    )
    job_id = UUID(create_resp.json()["id"])

    # 5 contiguous non-terminal events
    events = [
        create_agent_job_event(
            sequence=i,
            job_id=job_id,
            role="assessor",
            kind=AgentJobEventKind.PROGRESS if i > 2 else (
                AgentJobEventKind.QUEUED if i == 1 else AgentJobEventKind.RUNNING
            ),
            observed_at=now + timedelta(seconds=i),
        )
        for i in range(1, 6)
    ]

    client, app = make_client(store, event_source=lambda jid: events if jid == job_id else ())

    # Page 1: limit 2
    p1 = client.get(f"/api/v1/agent-jobs/{job_id}/events?limit=2", headers=h1)
    assert_safe(p1, 200)
    d1 = p1.json()
    assert len(d1["items"]) == 2
    assert [e["sequence"] for e in d1["items"]] == [1, 2]
    c1 = d1["next_cursor"]
    assert c1 is not None
    assert decode_event_cursor(c1) == 2

    # Page 2: with cursor=c1, limit 2
    p2 = client.get(f"/api/v1/agent-jobs/{job_id}/events?limit=2&cursor={c1}", headers=h1)
    assert_safe(p2, 200)
    d2 = p2.json()
    assert len(d2["items"]) == 2
    assert [e["sequence"] for e in d2["items"]] == [3, 4]
    c2 = d2["next_cursor"]
    assert c2 is not None
    assert decode_event_cursor(c2) == 4

    # Page 3: with cursor=c2, limit 2
    p3 = client.get(f"/api/v1/agent-jobs/{job_id}/events?limit=2&cursor={c2}", headers=h1)
    assert_safe(p3, 200)
    d3 = p3.json()
    assert len(d3["items"]) == 1
    assert [e["sequence"] for e in d3["items"]] == [5]
    assert d3["next_cursor"] is None

    # Page 4: reconnect with after_sequence=5
    p4 = client.get(f"/api/v1/agent-jobs/{job_id}/events?after_sequence=5", headers=h1)
    assert_safe(p4, 200)
    assert p4.json() == {"items": [], "next_cursor": None}

    # Replay after sequence 2 without limit
    replay_p = client.get(f"/api/v1/agent-jobs/{job_id}/events?after_sequence=2", headers=h1)
    assert_safe(replay_p, 200)
    assert [e["sequence"] for e in replay_p.json()["items"]] == [3, 4, 5]


# =============================================================================
# 7. Unknown vs. Zero Telemetry Preservation
# =============================================================================

def test_unknown_vs_zero_telemetry_preservation(
    store: sessionmaker[Session],
    seed_data: SeedData,
) -> None:
    client, _ = make_client(store)
    h1 = {"Authorization": f"Bearer {seed_data.user1.token}"}

    create_resp = client.post(
        "/api/v1/agent-jobs",
        json={"role": "planner", "max_turns": 10, "max_requested_output_tokens": 1000},
        headers=h1,
    )
    job_id = UUID(create_resp.json()["id"])
    now = datetime.now(timezone.utc)

    # 1. Event with unknown metrics (None)
    event_unknown = create_agent_job_event(
        sequence=1,
        job_id=job_id,
        role="planner",
        kind=AgentJobEventKind.RUNNING,
        observed_at=now,
        telemetry=AgentTelemetry(
            input_tokens=None,
            output_tokens=None,
            total_tokens=None,
            context_tokens=None,
            context_limit=4096,
            agent_count=1,
        ),
    )

    # 2. Event with explicit zero
    event_zero = create_agent_job_event(
        sequence=2,
        job_id=job_id,
        role="planner",
        kind=AgentJobEventKind.PROGRESS,
        observed_at=now + timedelta(seconds=1),
        telemetry=AgentTelemetry(
            input_tokens=0,
            output_tokens=0,
            total_tokens=0,
            context_tokens=0,
            context_limit=0,
            agent_count=0,
        ),
    )

    # 3. Event without telemetry
    event_none = create_agent_job_event(
        sequence=3,
        job_id=job_id,
        role="planner",
        kind=AgentJobEventKind.PROGRESS,
        observed_at=now + timedelta(seconds=2),
        telemetry=None,
    )

    client, _ = make_client(store, event_source=lambda jid: (event_unknown, event_zero, event_none))

    resp = client.get(f"/api/v1/agent-jobs/{job_id}/events", headers=h1)
    assert_safe(resp, 200)
    items = resp.json()["items"]
    assert len(items) == 3

    # Unknown metrics: None preserved as null, not fabricated as zero
    tel_unknown = items[0]["telemetry"]
    assert tel_unknown["input_tokens"] is None
    assert tel_unknown["output_tokens"] is None
    assert tel_unknown["total_tokens"] is None
    assert tel_unknown["context_tokens"] is None
    assert tel_unknown["context_limit"] == 4096
    assert tel_unknown["agent_count"] == 1
    assert tel_unknown["error_code"] is None

    # Explicit zero: preserved as 0, not converted to null
    tel_zero = items[1]["telemetry"]
    assert tel_zero["input_tokens"] == 0
    assert tel_zero["output_tokens"] == 0
    assert tel_zero["total_tokens"] == 0
    assert tel_zero["context_tokens"] == 0
    assert tel_zero["context_limit"] == 0
    assert tel_zero["agent_count"] == 0
    assert tel_zero["error_code"] is None

    # No telemetry: None
    assert items[2]["telemetry"] is None


# =============================================================================
# 8. Rejection of Corrupted, Duplicate, Out-of-Order, and Oversized Events
# =============================================================================

def test_corrupted_and_out_of_order_event_source_rejection(
    store: sessionmaker[Session],
    seed_data: SeedData,
) -> None:
    client, _ = make_client(store)
    h1 = {"Authorization": f"Bearer {seed_data.user1.token}"}

    create_resp = client.post(
        "/api/v1/agent-jobs",
        json={"role": "planner", "max_turns": 10, "max_requested_output_tokens": 1000},
        headers=h1,
    )
    job_id = UUID(create_resp.json()["id"])
    now = datetime.now(timezone.utc)

    # 1. Duplicate sequence numbers
    bad_duplicate = (
        create_agent_job_event(sequence=1, job_id=job_id, role="planner", kind=AgentJobEventKind.QUEUED, observed_at=now),
        create_agent_job_event(sequence=1, job_id=job_id, role="planner", kind=AgentJobEventKind.RUNNING, observed_at=now),
    )
    c_dup, _ = make_client(store, event_source=lambda jid: bad_duplicate)
    resp = c_dup.get(f"/api/v1/agent-jobs/{job_id}/events", headers=h1)
    assert_safe(resp, 503, "Agent jobs unavailable")

    # 2. Out-of-order sequence numbers
    bad_out_of_order = (
        create_agent_job_event(sequence=2, job_id=job_id, role="planner", kind=AgentJobEventKind.RUNNING, observed_at=now),
        create_agent_job_event(sequence=1, job_id=job_id, role="planner", kind=AgentJobEventKind.QUEUED, observed_at=now),
    )
    c_ooo, _ = make_client(store, event_source=lambda jid: bad_out_of_order)
    resp = c_ooo.get(f"/api/v1/agent-jobs/{job_id}/events", headers=h1)
    assert_safe(resp, 503, "Agent jobs unavailable")

    # 3. Sequence gap
    bad_gap = (
        create_agent_job_event(sequence=1, job_id=job_id, role="planner", kind=AgentJobEventKind.QUEUED, observed_at=now),
        create_agent_job_event(sequence=3, job_id=job_id, role="planner", kind=AgentJobEventKind.RUNNING, observed_at=now),
    )
    c_gap, _ = make_client(store, event_source=lambda jid: bad_gap)
    resp = c_gap.get(f"/api/v1/agent-jobs/{job_id}/events", headers=h1)
    assert_safe(resp, 503, "Agent jobs unavailable")

    # 4. Mismatched job_id
    foreign_job_id = uuid.uuid4()
    bad_jid = (
        create_agent_job_event(sequence=1, job_id=foreign_job_id, role="planner", kind=AgentJobEventKind.QUEUED, observed_at=now),
    )
    c_jid, _ = make_client(store, event_source=lambda jid: bad_jid)
    resp = c_jid.get(f"/api/v1/agent-jobs/{job_id}/events", headers=h1)
    assert_safe(resp, 503, "Agent jobs unavailable")

    # 5. Exception raised by event source with CANARY
    def exploding_source(jid, uid):
        raise RuntimeError(CANARY)

    c_exp, _ = make_client(store, event_source=exploding_source)
    resp = c_exp.get(f"/api/v1/agent-jobs/{job_id}/events", headers=h1)
    assert_safe(resp, 503, "Agent jobs unavailable")
    assert CANARY not in resp.text


# =============================================================================
# 9. Injected Event Source Variations
# =============================================================================

def test_injected_event_source_variations(
    store: sessionmaker[Session],
    seed_data: SeedData,
) -> None:
    client, _ = make_client(store)
    h1 = {"Authorization": f"Bearer {seed_data.user1.token}"}

    create_resp = client.post(
        "/api/v1/agent-jobs",
        json={"role": "planner", "max_turns": 10, "max_requested_output_tokens": 1000},
        headers=h1,
    )
    job_id = UUID(create_resp.json()["id"])
    now = datetime.now(timezone.utc)
    ev = create_agent_job_event(sequence=1, job_id=job_id, role="planner", kind=AgentJobEventKind.QUEUED, observed_at=now)

    # 1. 1-arg callable (job_id)
    c1, _ = make_client(store, event_source=lambda jid: (ev,) if jid == job_id else ())
    r1 = c1.get(f"/api/v1/agent-jobs/{job_id}/events", headers=h1)
    assert_safe(r1, 200)
    assert len(r1.json()["items"]) == 1

    # 2. 2-arg callable (job_id, owner_id)
    c2, _ = make_client(store, event_source=lambda jid, uid: (ev,) if jid == job_id and uid == seed_data.user1.user_id else ())
    r2 = c2.get(f"/api/v1/agent-jobs/{job_id}/events", headers=h1)
    assert_safe(r2, 200)
    assert len(r2.json()["items"]) == 1

    # 3. Via app.state.agent_job_event_source
    c3, app3 = make_client(store)
    app3.state.agent_job_event_source = {job_id: (ev,)}
    r3 = c3.get(f"/api/v1/agent-jobs/{job_id}/events", headers=h1)
    assert_safe(r3, 200)
    assert len(r3.json()["items"]) == 1


# =============================================================================
# 10. OpenAPI Contract Inspection
# =============================================================================

def test_openapi_route_contract(store: sessionmaker[Session]) -> None:
    _, app = make_client(store)
    schema = app.openapi()
    paths = schema.get("paths", {})
    route_path = "/api/v1/agent-jobs/{job_id}/events"

    assert route_path in paths
    assert "get" in paths[route_path]
    get_op = paths[route_path]["get"]

    # Must NOT have 422 in responses
    responses = get_op.get("responses", {})
    assert "422" not in responses

    # Must have 200, 400, 401, 404, 503
    for code in ("200", "400", "401", "404", "503"):
        assert code in responses

    # Check 200 schema
    schema_200 = responses["200"]["content"]["application/json"]["schema"]
    assert schema_200["$ref"] == "#/components/schemas/AgentJobEventPageResponse"

    # Check parameters
    param_names = {p["name"] for p in get_op.get("parameters", [])}
    assert {"job_id", "limit", "cursor", "after_sequence", "terminal", "replay"} <= param_names
