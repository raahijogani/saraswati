"""Integration and security tests for Saraswati planning job API routes against isolated PostgreSQL schemas."""

from __future__ import annotations

from collections.abc import Callable, Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Any, Final
from unittest.mock import MagicMock
import uuid
from uuid import UUID

import httpx
from fastapi import FastAPI, Request
from fastapi.testclient import TestClient
from pydantic import SecretStr
import pytest
from sqlalchemy import select, text
from sqlalchemy.orm import Session, sessionmaker

from saraswati_api.ai.client import ChatCompletionClient
from saraswati_api.ai.config import ChatConfig
from saraswati_api.auth.config import AuthSettings
from saraswati_api.auth.database import create_auth_engine, create_auth_session_factory
from saraswati_api.auth.routes import build_auth_dependency
from saraswati_api.auth.schemas import AuthBootstrapRequest, AuthPrincipalResponse
from saraswati_api.auth.security import generate_session_token, hash_password, session_token_digest
from saraswati_api.auth.service import AuthService, AuthServiceError
from saraswati_api.graph_cursors import encode_graph_cursor
from saraswati_api.main import create_app
from saraswati_api.planning_job_contract import (
    ERROR_PLANNING_JOB_CANCELLED,
    PlanningJobCancellationError,
    PlanningJobEvent,
    PlanningJobEventKind,
    PlanningJobSecurityError,
    PlanningJobState,
    PlanningJobStatus,
    PlanningJobValidationError,
    PlanningStage,
    PlanningStopReason,
    SafePlanningEventPayload,
    SafeProbeDescriptor,
    SafeProgressSnapshot,
    STAGE_ORDER_INDEX,
    create_checkpoint,
    create_planning_job,
    start_planning_job,
    transition_to_stage,
)
from saraswati_api.planning_job_runner import (
    LocalDeterministicPlanningExecutor,
    PlanningExecutionPaused,
    PlanningRequest,
    ProviderPlanningService,
)
from saraswati_api.planning_job_routes import (
    create_planning_job_router,
    decode_event_cursor,
    encode_event_cursor,
    PlanningJobErrorResponse,
    PlanningJobEventPageResponse,
    PlanningJobEventResponse,
    PlanningJobPageResponse,
    PlanningJobResponse,
)
from saraswati_db.agent_job_repository import AgentJobRepository
from saraswati_db.auth_models import (
    AuthBootstrapState,
    AuthCredential,
    AuthSession,
)
from saraswati_db.auth_rate_models import AuthRateLimitBucket
from saraswati_db.auth_repository import AuthRepository
from saraswati_db.models import (
    AgentJob,
    Base,
    Concept,
    ConceptEdge,
    LessonPlan,
    LessonPlanMembership,
    PlanningJobState as DBPlanningJobState,
    User,
)
from saraswati_db.planning_job_state_repository import (
    PlanningJobStateConflictError,
    PlanningJobStateNotFoundError,
    PlanningJobStateRepository,
    PlanningJobStateSnapshot,
)

BOOTSTRAP: Final[str] = "B" * 43
PASSWORD: Final[str] = "LearningPassword!42"
CANARY: Final[str] = "PRIVATE_PLANNING_JOB_CANARY_SECRET_778899"

TABLES = [
    User.__table__,
    AuthCredential.__table__,
    AuthSession.__table__,
    AuthBootstrapState.__table__,
    AuthRateLimitBucket.__table__,
    AgentJob.__table__,
    DBPlanningJobState.__table__,
    Concept.__table__,
    ConceptEdge.__table__,
    LessonPlan.__table__,
    LessonPlanMembership.__table__,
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
    schema = "test_planning_job_routes_" + uuid.uuid4().hex
    try:
        with engine.begin() as connection:
            connection.execute(text(f'CREATE SCHEMA "{schema}"'))
            connection.execute(
                text(
                    f"""
                    CREATE TYPE "{schema}"."edge_type" AS ENUM (
                        'prerequisite_of', 'implies', 'derived_from',
                        'generalizes', 'analogous_to', 'applied_in'
                    )
                    """
                )
            )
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
            username="planner_user1",
            password=SecretStr(PASSWORD),
            bootstrap_token=SecretStr(BOOTSTRAP),
        )
    )
    user1 = UserAuthData(
        user_id=boot_resp.user.user_id,
        username="planner_user1",
        token=boot_resp.access_token.get_secret_value(),
    )

    # 2. Seed User 2
    token2 = generate_session_token()
    user2_id = uuid.uuid4()
    with store.begin() as session:
        user2_orm = User(id=user2_id)
        session.add(user2_orm)
        cred2 = AuthCredential(
            user_id=user2_id,
            username="planner_user2",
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
        username="planner_user2",
        token=token2,
    )

    # 3. Seed User 3 (no jobs)
    token3 = generate_session_token()
    user3_id = uuid.uuid4()
    with store.begin() as session:
        user3_orm = User(id=user3_id)
        session.add(user3_orm)
        cred3 = AuthCredential(
            user_id=user3_id,
            username="planner_user3",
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
        username="planner_user3",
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
    factory_getter: Callable[[], sessionmaker[Session]] | None = None,
    principal_dep: Callable[[Request], AuthPrincipalResponse] | None = None,
    event_source: Callable[..., Sequence[Any]] | None = None,
) -> tuple[TestClient, FastAPI]:
    service = AuthService(store, AuthSettings(bootstrap_token=SecretStr(BOOTSTRAP)))
    p_dep = principal_dep or build_auth_dependency(lambda: service)
    f_getter = factory_getter or (lambda: store)
    router = create_planning_job_router(
        require_principal=p_dep,
        get_session_factory=f_getter,
        event_source=event_source,
    )
    app = FastAPI()
    app.include_router(router)
    return TestClient(app, client=("127.0.0.1", 50000)), app


def assert_safe(response: Any, status_code: int, detail: str | None = None) -> None:
    assert response.status_code == status_code
    assert response.headers.get("cache-control") == "no-store"
    assert response.headers.get("pragma") == "no-cache"
    assert "set-cookie" not in response.headers
    assert CANARY not in response.text
    if detail is not None:
        assert response.json() == {"detail": detail}
    if status_code == 401:
        assert response.headers.get("www-authenticate") == "Bearer"


def auth_header(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


def post_job(
    client: TestClient,
    token: str,
    topic: str = "Linear Algebra for Machine Learning",
    **kwargs: Any,
) -> Any:
    payload: dict[str, Any] = {"topic": topic, **kwargs}
    return client.post(
        "/api/v1/planning-jobs",
        json=payload,
        headers=auth_header(token),
    )


# =============================================================================
# 0. Direct Step-by-Step Diagnostic Test
# =============================================================================

def test_direct_create_diagnostic(
    store: sessionmaker[Session],
    seed_data: SeedData,
) -> None:
    session = store()
    try:
        agent_repo = AgentJobRepository(session, owner_id=seed_data.user1.user_id)
        agent_job = agent_repo.create(
            role="planner",
            max_turns=100,
            max_requested_output_tokens=32000,
            job_id=None,
        )
        contract_state, initial_event = create_planning_job(
            owner_id=seed_data.user1.user_id,
            topic="Foundations of Quantum Mechanics",
            job_id=agent_job.id,
        )
        checkpoint = create_checkpoint(contract_state)
        contract_state = PlanningJobState(
            job_id=contract_state.job_id,
            owner_id=contract_state.owner_id,
            topic=contract_state.topic,
            status=contract_state.status,
            current_stage=contract_state.current_stage,
            target_concept_id=None,
            target_concept_key=None,
            target_concept_title=None,
            progress=contract_state.progress,
            events=contract_state.events,
            checkpoint_ids=(checkpoint.checkpoint_id,),
            created_at_utc=contract_state.created_at_utc,
            updated_at_utc=contract_state.updated_at_utc,
        )
        state_repo = PlanningJobStateRepository(
            session, owner_id=seed_data.user1.user_id
        )
        state_snapshot = state_repo.create(
            job_id=agent_job.id,
            topic="Foundations of Quantum Mechanics",
            status="queued",
            current_stage="target_resolution",
            target_concept_id=None,
            target_concept_key=None,
            target_concept_title=None,
            progress=contract_state.progress.to_dict(),
            checkpoint_data=checkpoint.to_dict(),
            serialized_state=contract_state.to_json(),
            planning_metadata=None,
        )
        session.commit()
    finally:
        session.close()


# =============================================================================
# 1. Router Construction and Dependency Failures
# =============================================================================

def test_router_construction_validation() -> None:
    def dummy_principal(request: Request) -> Any:
        return None

    def dummy_factory() -> Any:
        return None

    with pytest.raises(ValueError, match="Invalid planning job router configuration"):
        create_planning_job_router(
            require_principal="not-callable",  # type: ignore[arg-type]
            get_session_factory=dummy_factory,
        )

    with pytest.raises(ValueError, match="Invalid planning job router configuration"):
        create_planning_job_router(
            require_principal=dummy_principal,
            get_session_factory="not-callable",  # type: ignore[arg-type]
        )


def test_auth_service_failure_returns_fixed_503(
    store: sessionmaker[Session],
    seed_data: SeedData,
) -> None:
    def broken_dep(request: Request) -> AuthPrincipalResponse:
        raise AuthServiceError("simulated_auth_failure")

    client, _ = make_client(store, principal_dep=broken_dep)
    resp = client.get("/api/v1/planning-jobs", headers=auth_header(seed_data.user1.token))
    assert_safe(resp, 503, "Authentication unavailable")


# =============================================================================
# 2. Authentication Required and No-Store Headers on All Endpoints
# =============================================================================

def test_authentication_required_and_no_store_headers_on_all_endpoints(
    store: sessionmaker[Session],
) -> None:
    client, _ = make_client(store)
    test_job_id = str(uuid.uuid4())

    endpoints = [
        ("POST", "/api/v1/planning-jobs", {"topic": "Linear Algebra"}),
        ("GET", "/api/v1/planning-jobs", None),
        ("GET", f"/api/v1/planning-jobs/{test_job_id}", None),
        ("POST", f"/api/v1/planning-jobs/{test_job_id}/cancel", {}),
        ("POST", f"/api/v1/planning-jobs/{test_job_id}/pause", {}),
        ("POST", f"/api/v1/planning-jobs/{test_job_id}/resume", {}),
        ("POST", f"/api/v1/planning-jobs/{test_job_id}/checkpoint", {}),
        ("GET", f"/api/v1/planning-jobs/{test_job_id}/events", None),
    ]

    for method, path, json_body in endpoints:
        # No Authorization header
        resp_no_auth = client.request(method, path, json=json_body)
        assert_safe(resp_no_auth, 401, "Authentication required")

        # Invalid Bearer token
        resp_invalid = client.request(
            method,
            path,
            json=json_body,
            headers={"Authorization": "Bearer invalid-token-12345"},
        )
        assert_safe(resp_invalid, 401, "Authentication required")


# =============================================================================
# 3. Create Planning Job: AgentJob.result_metadata NULL & Initial State
# =============================================================================

def test_create_job_success_and_agent_job_result_metadata_null(
    store: sessionmaker[Session],
    seed_data: SeedData,
) -> None:
    client, _ = make_client(store)
    concept_id = uuid.uuid4()

    resp = post_job(
        client,
        seed_data.user1.token,
        topic="Foundations of Quantum Mechanics",
        max_turns=50,
        max_requested_output_tokens=16000,
        target_concept_id=str(concept_id),
        target_concept_key="quantum-spin",
        target_concept_title="Quantum Spin",
        planning_metadata={"strategy": "iterative_backward"},
    )
    assert_safe(resp, 201)
    data = resp.json()

    # Projection checks
    assert data["topic"] == "Foundations of Quantum Mechanics"
    assert data["status"] == "queued"
    assert data["current_stage"] == "target_resolution"
    assert data["version"] == 1
    assert data["schema_version"] == 1
    assert data["target_concept_id"] == str(concept_id)
    assert data["target_concept_key"] == "quantum-spin"
    assert data["target_concept_title"] == "Quantum Spin"
    assert data["planning_metadata"] == {"strategy": "iterative_backward"}
    assert data["metadata"] == {"strategy": "iterative_backward"}
    assert data["stop_reason"] is None
    assert data["error_code"] is None
    assert data["error_message"] is None
    assert data["progress"]["iterations"] == 0
    assert data["progress"]["stage_progress_percent"] == 0
    assert data["checkpoint_data"] is not None
    assert data["checkpoint"] is not None

    job_uuid = UUID(data["job_id"])
    state_uuid = UUID(data["id"])

    # CRITICAL: Verify directly in PostgreSQL that AgentJob.result_metadata is strictly NULL
    with store() as session:
        agent_job = session.get(AgentJob, job_uuid)
        assert agent_job is not None
        assert agent_job.role == "planner"
        assert agent_job.owner_id == seed_data.user1.user_id
        assert agent_job.status == "queued"
        assert agent_job.max_turns == 50
        assert agent_job.max_requested_output_tokens == 16000
        # CRITICAL ASSERTION: result_metadata is NULL
        assert agent_job.result_metadata is None

        # Verify PlanningJobState in PostgreSQL
        state_row = session.get(DBPlanningJobState, state_uuid)
        assert state_row is not None
        assert state_row.job_id == job_uuid
        assert state_row.owner_id == seed_data.user1.user_id
        assert state_row.status == "queued"
        assert state_row.current_stage == "target_resolution"
        assert state_row.version == 1
        assert state_row.schema_version == 1
        assert state_row.planning_metadata == {"strategy": "iterative_backward"}
        assert state_row.serialized_state is not None


def test_create_job_with_explicit_job_id_and_conflict_handling(
    store: sessionmaker[Session],
    seed_data: SeedData,
) -> None:
    client, _ = make_client(store)
    chosen_id = uuid.uuid4()

    resp = post_job(
        client,
        seed_data.user1.token,
        topic="Abstract Algebra",
        job_id=str(chosen_id),
    )
    assert_safe(resp, 201)
    assert resp.json()["job_id"] == str(chosen_id)

    # Creating another job with the exact same job_id must fail with 409 Conflict
    resp_dup = post_job(
        client,
        seed_data.user1.token,
        topic="Duplicate Job Attempt",
        job_id=str(chosen_id),
    )
    assert_safe(resp_dup, 409, "Planning job conflict")


def test_create_job_validation_and_unknown_fields_rejection(
    store: sessionmaker[Session],
    seed_data: SeedData,
) -> None:
    client, _ = make_client(store)
    token = seed_data.user1.token

    # 1. Unknown extra field in body
    resp = client.post(
        "/api/v1/planning-jobs",
        json={"topic": "Quantum Computing", "unknown_field": "disallowed"},
        headers=auth_header(token),
    )
    assert_safe(resp, 400, "Invalid planning-job request")

    # 2. Query parameters on POST /planning-jobs are forbidden
    resp = client.post(
        "/api/v1/planning-jobs?unexpected=1",
        json={"topic": "Quantum Computing"},
        headers=auth_header(token),
    )
    assert_safe(resp, 400, "Invalid planning-job request")

    # 3. Topic bounds
    # Too short (< 3)
    resp = post_job(client, token, topic="ab")
    assert_safe(resp, 400, "Invalid planning-job request")
    # Too long (> 512)
    resp = post_job(client, token, topic="x" * 513)
    assert_safe(resp, 400, "Invalid planning-job request")
    # Newlines or carriage returns in topic
    resp = post_job(client, token, topic="Quantum\nComputing")
    assert_safe(resp, 400, "Invalid planning-job request")
    resp = post_job(client, token, topic="Quantum\rComputing")
    assert_safe(resp, 400, "Invalid planning-job request")

    # 4. Target concept title bounds
    resp = post_job(client, token, target_concept_title="ab")
    assert_safe(resp, 400, "Invalid planning-job request")
    resp = post_job(client, token, target_concept_title="x" * 257)
    assert_safe(resp, 400, "Invalid planning-job request")
    resp = post_job(client, token, target_concept_title="Title\nWith\nNewline")
    assert_safe(resp, 400, "Invalid planning-job request")

    # 5. Numeric bounds: max_turns and tokens
    resp = post_job(client, token, max_turns=0)
    assert_safe(resp, 400, "Invalid planning-job request")
    resp = post_job(client, token, max_turns=10001)
    assert_safe(resp, 400, "Invalid planning-job request")
    resp = post_job(client, token, max_requested_output_tokens=0)
    assert_safe(resp, 400, "Invalid planning-job request")
    resp = post_job(client, token, max_requested_output_tokens=10000001)
    assert_safe(resp, 400, "Invalid planning-job request")

    # 6. Forbidden metadata keys
    resp = post_job(
        client,
        token,
        planning_metadata={"api_key": "forbidden_key_123"},
    )
    assert_safe(resp, 400, "Invalid planning-job request")

    # 7. Canary / Injection in topic
    resp = post_job(client, token, topic=f"Topic with {CANARY}")
    assert_safe(resp, 400, "Invalid planning-job request")


# =============================================================================
# 4. Durable State Status and List Pagination
# =============================================================================

def test_durable_state_list_and_status_stage_filters(
    store: sessionmaker[Session],
    seed_data: SeedData,
) -> None:
    client, _ = make_client(store)
    token = seed_data.user1.token

    # Create 3 jobs
    r1 = post_job(client, token, topic="Topic One - Mathematics")
    r2 = post_job(client, token, topic="Topic Two - Physics")
    r3 = post_job(client, token, topic="Topic Three - Chemistry")
    assert r1.status_code == 201
    assert r2.status_code == 201
    assert r3.status_code == 201

    j1_id = r1.json()["job_id"]
    j2_id = r2.json()["job_id"]
    j3_id = r3.json()["job_id"]

    # Transition j2 to running via checkpoint
    r_cp2 = client.post(
        f"/api/v1/planning-jobs/{j2_id}/checkpoint",
        json={"status": "running", "expected_version": 1},
        headers=auth_header(token),
    )
    assert r_cp2.status_code == 200

    # Transition j3 to cancelled via cancel
    r_can3 = client.post(
        f"/api/v1/planning-jobs/{j3_id}/cancel",
        json={"expected_version": 1},
        headers=auth_header(token),
    )
    assert r_can3.status_code == 200

    # 1. Unfiltered list: returns all 3
    resp_all = client.get("/api/v1/planning-jobs", headers=auth_header(token))
    assert_safe(resp_all, 200)
    items = resp_all.json()["items"]
    assert len(items) == 3
    returned_ids = {it["job_id"] for it in items}
    assert returned_ids == {j1_id, j2_id, j3_id}

    # 2. Filter by status=queued
    resp_queued = client.get(
        "/api/v1/planning-jobs?status=queued", headers=auth_header(token)
    )
    assert_safe(resp_queued, 200)
    items_q = resp_queued.json()["items"]
    assert len(items_q) == 1
    assert items_q[0]["job_id"] == j1_id

    # 3. Filter by status=running
    resp_run = client.get(
        "/api/v1/planning-jobs?status=running", headers=auth_header(token)
    )
    assert_safe(resp_run, 200)
    items_r = resp_run.json()["items"]
    assert len(items_r) == 1
    assert items_r[0]["job_id"] == j2_id

    # 4. Filter by status=cancelled
    resp_can = client.get(
        "/api/v1/planning-jobs?status=cancelled", headers=auth_header(token)
    )
    assert_safe(resp_can, 200)
    items_c = resp_can.json()["items"]
    assert len(items_c) == 1
    assert items_c[0]["job_id"] == j3_id

    # 5. Filter by stage
    resp_stage = client.get(
        "/api/v1/planning-jobs?stage=target_resolution", headers=auth_header(token)
    )
    assert_safe(resp_stage, 200)
    assert len(resp_stage.json()["items"]) == 3

    resp_stage2 = client.get(
        "/api/v1/planning-jobs?current_stage=frontier_expansion",
        headers=auth_header(token),
    )
    assert_safe(resp_stage2, 200)
    assert len(resp_stage2.json()["items"]) == 0


def test_durable_state_list_cursor_pagination(
    store: sessionmaker[Session],
    seed_data: SeedData,
) -> None:
    client, _ = make_client(store)
    token = seed_data.user1.token

    job_ids: list[str] = []
    for i in range(5):
        r = post_job(client, token, topic=f"Topic Pagination {i:02d}")
        assert r.status_code == 201
        job_ids.append(r.json()["job_id"])

    # Page 1: limit=2
    resp_p1 = client.get("/api/v1/planning-jobs?limit=2", headers=auth_header(token))
    assert_safe(resp_p1, 200)
    data1 = resp_p1.json()
    assert len(data1["items"]) == 2
    cursor1 = data1["next_cursor"]
    assert cursor1 is not None

    # Page 2: cursor=cursor1, limit=2
    resp_p2 = client.get(
        f"/api/v1/planning-jobs?limit=2&cursor={cursor1}",
        headers=auth_header(token),
    )
    assert_safe(resp_p2, 200)
    data2 = resp_p2.json()
    assert len(data2["items"]) == 2
    cursor2 = data2["next_cursor"]
    assert cursor2 is not None

    # Verify items between pages are disjoint
    ids_p1 = {it["job_id"] for it in data1["items"]}
    ids_p2 = {it["job_id"] for it in data2["items"]}
    assert ids_p1.isdisjoint(ids_p2)

    # Page 3: cursor=cursor2, limit=2
    resp_p3 = client.get(
        f"/api/v1/planning-jobs?limit=2&cursor={cursor2}",
        headers=auth_header(token),
    )
    assert_safe(resp_p3, 200)
    data3 = resp_p3.json()
    assert len(data3["items"]) == 1
    assert data3["next_cursor"] is None

    # after_id alias works
    resp_after_id = client.get(
        f"/api/v1/planning-jobs?limit=2&after_id={cursor1}",
        headers=auth_header(token),
    )
    assert_safe(resp_after_id, 200)
    assert len(resp_after_id.json()["items"]) == 2


def test_durable_state_list_query_validation(
    store: sessionmaker[Session],
    seed_data: SeedData,
) -> None:
    client, _ = make_client(store)
    token = seed_data.user1.token

    invalid_queries = [
        "limit=0",
        "limit=501",
        "limit=-5",
        "limit=abc",
        "unknown_query=true",
        "limit=10&limit=20",  # duplicate
        "cursor=abc&after_id=def",  # mutual exclusion
        "stage=target_resolution&current_stage=target_resolution",  # mutual exclusion
        "status=invalid_status",
        "stage=invalid_stage",
        "cursor=not-a-valid-cursor",
        "a" * 257,  # query string > 256 bytes
    ]

    for q in invalid_queries:
        resp = client.get(f"/api/v1/planning-jobs?{q}", headers=auth_header(token))
        assert_safe(resp, 400, "Invalid planning-job request")


# =============================================================================
# 5. Owner Isolation and Missing/Foreign Indistinguishability
# =============================================================================

def test_owner_isolation_and_foreign_missing_indistinguishability(
    store: sessionmaker[Session],
    seed_data: SeedData,
) -> None:
    client, _ = make_client(store)

    # User 1 creates a job
    r1 = post_job(client, seed_data.user1.token, topic="User 1 Secret Architecture")
    assert r1.status_code == 201
    user1_job_id = r1.json()["job_id"]

    # User 2 creates a job
    r2 = post_job(client, seed_data.user2.token, topic="User 2 Public Philosophy")
    assert r2.status_code == 201
    user2_job_id = r2.json()["job_id"]

    # 1. List isolation: User 1 sees only user1_job_id
    list1 = client.get("/api/v1/planning-jobs", headers=auth_header(seed_data.user1.token))
    assert_safe(list1, 200)
    items1 = list1.json()["items"]
    assert len(items1) == 1
    assert items1[0]["job_id"] == user1_job_id

    # User 2 sees only user2_job_id
    list2 = client.get("/api/v1/planning-jobs", headers=auth_header(seed_data.user2.token))
    assert_safe(list2, 200)
    items2 = list2.json()["items"]
    assert len(items2) == 1
    assert items2[0]["job_id"] == user2_job_id

    # User 3 (empty) sees 0 jobs
    list3 = client.get("/api/v1/planning-jobs", headers=auth_header(seed_data.user3_empty.token))
    assert_safe(list3, 200)
    assert len(list3.json()["items"]) == 0

    # 2. Single-job endpoints: foreign vs missing indistinguishability
    missing_job_id = str(uuid.uuid4())

    sub_endpoints = [
        ("GET", f"/api/v1/planning-jobs/{{id}}", None),
        ("POST", f"/api/v1/planning-jobs/{{id}}/cancel", {}),
        ("POST", f"/api/v1/planning-jobs/{{id}}/pause", {}),
        ("POST", f"/api/v1/planning-jobs/{{id}}/resume", {}),
        ("POST", f"/api/v1/planning-jobs/{{id}}/checkpoint", {}),
        ("GET", f"/api/v1/planning-jobs/{{id}}/events", None),
    ]

    for method, path_tmpl, body in sub_endpoints:
        # Access User 1's job with User 2's token (foreign job)
        resp_foreign = client.request(
            method,
            path_tmpl.format(id=user1_job_id),
            json=body,
            headers=auth_header(seed_data.user2.token),
        )
        assert_safe(resp_foreign, 404, "Planning job not found")

        # Access non-existent UUID with User 2's token (missing job)
        resp_missing = client.request(
            method,
            path_tmpl.format(id=missing_job_id),
            json=body,
            headers=auth_header(seed_data.user2.token),
        )
        assert_safe(resp_missing, 404, "Planning job not found")

        # Verify foreign and missing responses are strictly identical
        assert resp_foreign.status_code == resp_missing.status_code
        assert resp_foreign.json() == resp_missing.json()
        assert resp_foreign.headers.get("cache-control") == resp_missing.headers.get("cache-control")


# =============================================================================
# 6. Cancel Lifecycle, Concurrency & Terminal Conflicts
# =============================================================================

def test_cancel_lifecycle_success_and_agent_job_cancellation(
    store: sessionmaker[Session],
    seed_data: SeedData,
) -> None:
    client, _ = make_client(store)
    token = seed_data.user1.token

    r = post_job(client, token, topic="Cancellable Planning Job")
    assert r.status_code == 201
    job_id = r.json()["job_id"]
    job_uuid = UUID(job_id)

    # Cancel with matching expected_version=1
    r_cancel = client.post(
        f"/api/v1/planning-jobs/{job_id}/cancel",
        json={"expected_version": 1, "reason": "user_cancelled_test"},
        headers=auth_header(token),
    )
    assert_safe(r_cancel, 200)
    data = r_cancel.json()
    assert data["status"] == "cancelled"
    assert data["stop_reason"] == "user_cancelled_test"
    assert data["error_code"] == "cancelled"
    assert data["error_message"] == ERROR_PLANNING_JOB_CANCELLED
    assert data["version"] == 2

    # Verify both AgentJob and PlanningJobState are cancelled in DB
    with store() as session:
        agent_job = session.get(AgentJob, job_uuid)
        assert agent_job is not None
        assert agent_job.status == "cancelled"

        state = session.scalars(
            select(DBPlanningJobState).where(DBPlanningJobState.job_id == job_uuid)
        ).first()
        assert state is not None
        assert state.status == "cancelled"
        assert state.stop_reason == "user_cancelled_test"


def test_cancel_idempotency_when_already_cancelled(
    store: sessionmaker[Session],
    seed_data: SeedData,
) -> None:
    client, _ = make_client(store)
    token = seed_data.user1.token

    r = post_job(client, token, topic="Idempotent Cancel Job")
    assert r.status_code == 201
    job_id = r.json()["job_id"]

    # First cancel
    r1 = client.post(
        f"/api/v1/planning-jobs/{job_id}/cancel",
        headers=auth_header(token),
    )
    assert_safe(r1, 200)
    assert r1.json()["status"] == "cancelled"

    # Second cancel: must be idempotent and return 200 OK
    r2 = client.post(
        f"/api/v1/planning-jobs/{job_id}/cancel",
        headers=auth_header(token),
    )
    assert_safe(r2, 200)
    assert r2.json()["status"] == "cancelled"


def test_cancel_expected_version_conflict_and_terminal_conflict(
    store: sessionmaker[Session],
    seed_data: SeedData,
) -> None:
    client, _ = make_client(store)
    token = seed_data.user1.token

    r = post_job(client, token, topic="Version Conflict Cancel Job")
    assert r.status_code == 201
    job_id = r.json()["job_id"]

    # 1. Cancel with wrong expected_version
    r_conflict = client.post(
        f"/api/v1/planning-jobs/{job_id}/cancel",
        json={"expected_version": 99},
        headers=auth_header(token),
    )
    assert_safe(r_conflict, 409, "Planning job conflict")

    # 2. Advance job to completed status via checkpoint
    r_cp = client.post(
        f"/api/v1/planning-jobs/{job_id}/checkpoint",
        json={"status": "completed", "expected_version": 1},
        headers=auth_header(token),
    )
    assert r_cp.status_code == 200

    # 3. Attempting to cancel a completed job must fail with 409 Conflict
    r_cancel_terminal = client.post(
        f"/api/v1/planning-jobs/{job_id}/cancel",
        headers=auth_header(token),
    )
    assert_safe(r_cancel_terminal, 409, "Planning job conflict")


# =============================================================================
# 7. Pause, Resume & Version Conflicts
# =============================================================================

def test_pause_resume_lifecycle_and_version_conflicts(
    store: sessionmaker[Session],
    seed_data: SeedData,
) -> None:
    client, _ = make_client(store)
    token = seed_data.user1.token

    r = post_job(client, token, topic="Pause and Resume Test Job")
    assert r.status_code == 201
    job_id = r.json()["job_id"]

    # 1. Calling pause on a 'queued' job must fail with 409 (pause requires running)
    r_pause_queued = client.post(
        f"/api/v1/planning-jobs/{job_id}/pause",
        headers=auth_header(token),
    )
    assert_safe(r_pause_queued, 409, "Planning job conflict")

    # 2. Advance job to 'running' via checkpoint
    r_run = client.post(
        f"/api/v1/planning-jobs/{job_id}/checkpoint",
        json={"status": "running", "expected_version": 1},
        headers=auth_header(token),
    )
    assert r_run.status_code == 200
    assert r_run.json()["status"] == "running"
    assert r_run.json()["version"] == 2

    # 3. Pause with wrong expected_version -> 409
    r_pause_wrong_ver = client.post(
        f"/api/v1/planning-jobs/{job_id}/pause",
        json={"expected_version": 1},  # current version is 2
        headers=auth_header(token),
    )
    assert_safe(r_pause_wrong_ver, 409, "Planning job conflict")

    # 4. Successful pause with expected_version=2
    r_pause_ok = client.post(
        f"/api/v1/planning-jobs/{job_id}/pause",
        json={"expected_version": 2, "reason": "diagnostic_probe_required"},
        headers=auth_header(token),
    )
    assert_safe(r_pause_ok, 200)
    data_paused = r_pause_ok.json()
    assert data_paused["status"] == "paused"
    assert data_paused["stop_reason"] == "diagnostic_probe_required"
    assert data_paused["version"] == 3

    # 5. Pausing an already paused job -> 409
    r_pause_again = client.post(
        f"/api/v1/planning-jobs/{job_id}/pause",
        headers=auth_header(token),
    )
    assert_safe(r_pause_again, 409, "Planning job conflict")

    # 6. Resume with wrong expected_version -> 409
    r_resume_wrong_ver = client.post(
        f"/api/v1/planning-jobs/{job_id}/resume",
        json={"expected_version": 2},  # current version is 3
        headers=auth_header(token),
    )
    assert_safe(r_resume_wrong_ver, 409, "Planning job conflict")

    # 7. Successful resume with expected_version=3
    r_resume_ok = client.post(
        f"/api/v1/planning-jobs/{job_id}/resume",
        json={"expected_version": 3},
        headers=auth_header(token),
    )
    assert_safe(r_resume_ok, 200)
    data_resumed = r_resume_ok.json()
    assert data_resumed["status"] == "running"
    assert data_resumed["stop_reason"] is None
    assert data_resumed["version"] == 4

    # 8. Calling resume on an already running job -> 409
    r_resume_running = client.post(
        f"/api/v1/planning-jobs/{job_id}/resume",
        headers=auth_header(token),
    )
    assert_safe(r_resume_running, 409, "Planning job conflict")


# =============================================================================
# 8. Checkpoint Lifecycle & Stage Transitions
# =============================================================================

def test_checkpoint_lifecycle_stage_transitions_and_version_conflicts(
    store: sessionmaker[Session],
    seed_data: SeedData,
) -> None:
    client, _ = make_client(store)
    token = seed_data.user1.token

    r = post_job(client, token, topic="Checkpoint Stage Test")
    assert r.status_code == 201
    job_id = r.json()["job_id"]
    assert r.json()["current_stage"] == "target_resolution"

    # 1. Attempting to advance stage while status is 'queued' -> 409 Conflict
    r_stage_queued = client.post(
        f"/api/v1/planning-jobs/{job_id}/checkpoint",
        json={"current_stage": "frontier_expansion", "expected_version": 1},
        headers=auth_header(token),
    )
    assert_safe(r_stage_queued, 409, "Planning job conflict")

    # 2. Advance status to 'running'
    r_run = client.post(
        f"/api/v1/planning-jobs/{job_id}/checkpoint",
        json={"status": "running", "expected_version": 1},
        headers=auth_header(token),
    )
    assert r_run.status_code == 200
    assert r_run.json()["version"] == 2

    # 3. Attempting to skip stage (target_resolution -> pruning) -> 409 Conflict
    r_skip = client.post(
        f"/api/v1/planning-jobs/{job_id}/checkpoint",
        json={"current_stage": "pruning", "expected_version": 2},
        headers=auth_header(token),
    )
    assert_safe(r_skip, 409, "Planning job conflict")

    # 4. Valid sequential stage transition: target_resolution -> frontier_expansion
    r_stage_ok = client.post(
        f"/api/v1/planning-jobs/{job_id}/checkpoint",
        json={
            "current_stage": "frontier_expansion",
            "progress": {"iterations": 5, "stage_progress_percent": 100},
            "expected_version": 2,
        },
        headers=auth_header(token),
    )
    assert_safe(r_stage_ok, 200)
    data_stage = r_stage_ok.json()
    assert data_stage["current_stage"] == "frontier_expansion"
    assert data_stage["progress"]["iterations"] == 5
    assert data_stage["version"] == 3

    # 5. Attempting to regress stage backwards -> 409 Conflict
    r_regress = client.post(
        f"/api/v1/planning-jobs/{job_id}/checkpoint",
        json={"current_stage": "target_resolution", "expected_version": 3},
        headers=auth_header(token),
    )
    assert_safe(r_regress, 409, "Planning job conflict")

    # 6. Version conflict check
    r_ver_conflict = client.post(
        f"/api/v1/planning-jobs/{job_id}/checkpoint",
        json={"expected_version": 1},  # current version is 3
        headers=auth_header(token),
    )
    assert_safe(r_ver_conflict, 409, "Planning job conflict")

    # 7. Checkpoints alias endpoint (/checkpoints) behaves identically
    r_alias = client.post(
        f"/api/v1/planning-jobs/{job_id}/checkpoints",
        json={"expected_version": 3},
        headers=auth_header(token),
    )
    assert_safe(r_alias, 200)
    assert r_alias.json()["version"] == 4


# =============================================================================
# 9. Bounded Event Pagination and Safe Projections
# =============================================================================

def test_bounded_event_pagination_and_safe_projections(
    store: sessionmaker[Session],
    seed_data: SeedData,
) -> None:
    client, _ = make_client(store)
    token = seed_data.user1.token

    r = post_job(client, token, topic="Event Pagination and Projections")
    assert r.status_code == 201
    job_id = r.json()["job_id"]

    # Newly created job has 1 initial event from serialized_state
    resp_ev = client.get(
        f"/api/v1/planning-jobs/{job_id}/events",
        headers=auth_header(token),
    )
    assert_safe(resp_ev, 200)
    ev_data = resp_ev.json()
    assert len(ev_data["items"]) == 1
    ev0 = ev_data["items"][0]
    assert ev0["job_id"] == job_id
    assert ev0["sequence_number"] == 1
    assert ev0["stage"] == "target_resolution"
    assert ev0["event_kind"] == "queued"
    assert ev0["status"] == "queued"
    assert ev0["payload"]["progress"]["iterations"] == 0
    assert ev_data["next_cursor"] is None

    # Injected event source test
    probe_id_1 = "probe-diag-001"
    node_id_1 = uuid.uuid4()
    owner_uuid = seed_data.user1.user_id
    job_uuid = UUID(job_id)

    def mock_event_source(job_id: UUID, owner_id: UUID) -> Sequence[PlanningJobEvent]:
        # Sequence of 4 synthetic contract events
        p0 = SafePlanningEventPayload(
            stage=PlanningStage.TARGET_RESOLUTION,
            status=PlanningJobStatus.RUNNING,
            progress=SafeProgressSnapshot(iterations=1),
        )
        e1 = PlanningJobEvent(
            event_id=uuid.uuid4(),
            job_id=job_uuid,
            owner_id=owner_uuid,
            sequence_number=1,
            stage=PlanningStage.TARGET_RESOLUTION,
            event_kind=PlanningJobEventKind.STARTED,
            status=PlanningJobStatus.RUNNING,
            payload=p0,
            created_at_utc=datetime.now(timezone.utc).isoformat(),
        )

        probe = SafeProbeDescriptor(
            probe_id=probe_id_1,
            node_id=node_id_1,
            format="mcq",
            requires_reasoning=True,
            target_dimension="depth",
        )
        p1 = SafePlanningEventPayload(
            stage=PlanningStage.KNOWLEDGE_BOUNDARY,
            status=PlanningJobStatus.PAUSED,
            progress=SafeProgressSnapshot(iterations=2),
            pending_probes=(probe,),
        )
        e2 = PlanningJobEvent(
            event_id=uuid.uuid4(),
            job_id=job_uuid,
            owner_id=owner_uuid,
            sequence_number=2,
            stage=PlanningStage.KNOWLEDGE_BOUNDARY,
            event_kind=PlanningJobEventKind.PAUSED,
            status=PlanningJobStatus.PAUSED,
            payload=p1,
            created_at_utc=datetime.now(timezone.utc).isoformat(),
        )

        p2 = SafePlanningEventPayload(
            stage=PlanningStage.FINALIZATION,
            status=PlanningJobStatus.COMPLETED,
            progress=SafeProgressSnapshot(iterations=3),
        )
        e3 = PlanningJobEvent(
            event_id=uuid.uuid4(),
            job_id=job_uuid,
            owner_id=owner_uuid,
            sequence_number=3,
            stage=PlanningStage.FINALIZATION,
            event_kind=PlanningJobEventKind.COMPLETED,
            status=PlanningJobStatus.COMPLETED,
            payload=p2,
            created_at_utc=datetime.now(timezone.utc).isoformat(),
        )
        return (e1, e2, e3)

    client_injected, _ = make_client(store, event_source=mock_event_source)

    # 1. Limit=1: pagination
    resp_p1 = client_injected.get(
        f"/api/v1/planning-jobs/{job_id}/events?limit=1",
        headers=auth_header(token),
    )
    assert_safe(resp_p1, 200)
    d1 = resp_p1.json()
    assert len(d1["items"]) == 1
    assert d1["items"][0]["sequence_number"] == 1
    c1 = d1["next_cursor"]
    assert c1 is not None
    assert c1.startswith("c1.")

    # 2. Limit=1 with cursor=c1
    resp_p2 = client_injected.get(
        f"/api/v1/planning-jobs/{job_id}/events?limit=1&cursor={c1}",
        headers=auth_header(token),
    )
    assert_safe(resp_p2, 200)
    d2 = resp_p2.json()
    assert len(d2["items"]) == 1
    ev_probe = d2["items"][0]
    assert ev_probe["sequence_number"] == 2
    assert ev_probe["stage"] == "knowledge_boundary"
    # Verify probe safe projection
    assert len(ev_probe["payload"]["pending_probes"]) == 1
    pr = ev_probe["payload"]["pending_probes"][0]
    assert pr["probe_id"] == probe_id_1
    assert pr["node_id"] == str(node_id_1)
    assert pr["requires_reasoning"] is True
    assert pr["target_dimension"] == "depth"

    # 3. Filter by stage
    resp_stage = client_injected.get(
        f"/api/v1/planning-jobs/{job_id}/events?stage=knowledge_boundary",
        headers=auth_header(token),
    )
    assert_safe(resp_stage, 200)
    assert len(resp_stage.json()["items"]) == 1
    assert resp_stage.json()["items"][0]["sequence_number"] == 2

    # 4. Filter by after_sequence
    resp_after = client_injected.get(
        f"/api/v1/planning-jobs/{job_id}/events?after_sequence=2",
        headers=auth_header(token),
    )
    assert_safe(resp_after, 200)
    assert len(resp_after.json()["items"]) == 1
    assert resp_after.json()["items"][0]["sequence_number"] == 3


def test_events_leak_protection_and_forbidden_content_redaction(
    store: sessionmaker[Session],
    seed_data: SeedData,
) -> None:
    client, _ = make_client(store)
    token = seed_data.user1.token

    r = post_job(client, token, topic="Security Leak Check")
    job_id = r.json()["job_id"]
    job_uuid = UUID(job_id)
    owner_uuid = seed_data.user1.user_id

    # Injected event with forbidden key in metadata
    def leaky_source(job_id: UUID, owner_id: UUID) -> Sequence[Any]:
        payload_dict = {
            "stage": "target_resolution",
            "status": "running",
            "progress": {"iterations": 1},
            "metadata": {"api_key": "secret_token_123"},
        }
        return [
            {
                "event_id": str(uuid.uuid4()),
                "job_id": str(job_uuid),
                "sequence_number": 1,
                "stage": "target_resolution",
                "event_kind": "progress",
                "status": "running",
                "payload": payload_dict,
                "created_at_utc": datetime.now(timezone.utc).isoformat(),
            }
        ]

    client_leaky, _ = make_client(store, event_source=leaky_source)
    resp = client_leaky.get(
        f"/api/v1/planning-jobs/{job_id}/events",
        headers=auth_header(token),
    )
    # Leak protection must reject with 503 unavailable
    assert_safe(resp, 503, "Planning jobs unavailable")


def test_events_query_validation(
    store: sessionmaker[Session],
    seed_data: SeedData,
) -> None:
    client, _ = make_client(store)
    token = seed_data.user1.token

    r = post_job(client, token, topic="Event Query Validation")
    job_id = r.json()["job_id"]

    invalid_queries = [
        "limit=0",
        "limit=501",
        "limit=-1",
        "limit=abc",
        "after_sequence=-1",
        "after_sequence=abc",
        "cursor=c1.invalid",
        "cursor=c1.AA&after_sequence=1",  # mutual exclusion
        "unknown_key=value",
        "stage=invalid_stage",
        "status=invalid_status",
    ]

    for q in invalid_queries:
        resp = client.get(
            f"/api/v1/planning-jobs/{job_id}/events?{q}",
            headers=auth_header(token),
        )
        assert_safe(resp, 400, "Invalid planning-job request")


# =============================================================================
# 10. Strict Path Validation & Query Forbidden Invariants
# =============================================================================

def test_job_id_path_syntax_and_query_forbidden_validation(
    store: sessionmaker[Session],
    seed_data: SeedData,
) -> None:
    client, _ = make_client(store)
    token = seed_data.user1.token

    r = post_job(client, token, topic="Path Syntax Invariant Job")
    assert r.status_code == 201
    valid_job_id = r.json()["job_id"]

    # 1. Invalid UUID formats (must be 36-char lowercase canonical UUID)
    invalid_job_ids = [
        valid_job_id.upper(),  # uppercase rejected
        "not-a-valid-uuid",
        str(uuid.uuid4())[:30],  # truncated
        str(uuid.uuid4()) + "extra",
        "00000000-0000-0000-0000-00000000000G",  # non-hex
    ]

    for bad_id in invalid_job_ids:
        for path_suffix in ("", "/cancel", "/pause", "/resume", "/checkpoint", "/events"):
            method = "GET" if path_suffix in ("", "/events") else "POST"
            resp = client.request(
                method,
                f"/api/v1/planning-jobs/{bad_id}{path_suffix}",
                headers=auth_header(token),
            )
            assert_safe(resp, 400, "Invalid planning-job request")

    # 2. Query parameters on endpoints that forbid query parameters
    query_forbidden_endpoints = [
        ("GET", f"/api/v1/planning-jobs/{valid_job_id}?extra=1", None),
        ("POST", f"/api/v1/planning-jobs/{valid_job_id}/cancel?extra=1", {}),
        ("POST", f"/api/v1/planning-jobs/{valid_job_id}/pause?extra=1", {}),
        ("POST", f"/api/v1/planning-jobs/{valid_job_id}/resume?extra=1", {}),
        ("POST", f"/api/v1/planning-jobs/{valid_job_id}/checkpoint?extra=1", {}),
    ]

    for method, path, body in query_forbidden_endpoints:
        resp = client.request(method, path, json=body, headers=auth_header(token))
        assert_safe(resp, 400, "Invalid planning-job request")


# =============================================================================
# 11. Fixed Error Redaction & Canary Protection
# =============================================================================

def test_canary_protection_and_fixed_error_redaction(
    store: sessionmaker[Session],
    seed_data: SeedData,
) -> None:
    client, _ = make_client(store)
    token = seed_data.user1.token

    # Inject canary in request body
    resp = client.post(
        "/api/v1/planning-jobs",
        json={"topic": f"Safe Topic {CANARY}"},
        headers=auth_header(token),
    )
    assert_safe(resp, 400, "Invalid planning-job request")

    # Inject canary in query string
    resp_q = client.get(
        f"/api/v1/planning-jobs?canary={CANARY}",
        headers=auth_header(token),
    )
    assert_safe(resp_q, 400, "Invalid planning-job request")


def test_database_failure_returns_fixed_503_without_leakage(
    store: sessionmaker[Session],
    seed_data: SeedData,
) -> None:
    def failing_factory() -> Any:
        raise RuntimeError(f"Database connection pool exhausted: {CANARY}")

    client, _ = make_client(store, factory_getter=failing_factory)
    resp = client.get("/api/v1/planning-jobs", headers=auth_header(seed_data.user1.token))
    assert_safe(resp, 503, "Planning jobs unavailable")


# =============================================================================
# 12. Restart-Safe Reads and State Deserialization
# =============================================================================

def test_restart_safe_reads_and_state_deserialization(
    store: sessionmaker[Session],
    seed_data: SeedData,
) -> None:
    client1, _ = make_client(store)
    token = seed_data.user1.token

    # 1. Create job in initial state
    r_create = post_job(
        client1,
        token,
        topic="Resilient State Across Restarts",
        target_concept_title="Resilient Graph Concept",
        planning_metadata={"persistent": True},
    )
    assert r_create.status_code == 201
    job_id = r_create.json()["job_id"]

    # 2. Advance to running with progress via checkpoint
    r_cp = client1.post(
        f"/api/v1/planning-jobs/{job_id}/checkpoint",
        json={
            "status": "running",
            "progress": {"iterations": 4, "stage_progress_percent": 80},
            "expected_version": 1,
        },
        headers=auth_header(token),
    )
    assert r_cp.status_code == 200
    assert r_cp.json()["version"] == 2

    # 3. Simulate application restart by discarding client1 and creating client2
    client2, _ = make_client(store)

    # 4. Read job after restart
    r_get = client2.get(
        f"/api/v1/planning-jobs/{job_id}",
        headers=auth_header(token),
    )
    assert_safe(r_get, 200)
    data = r_get.json()
    assert data["job_id"] == job_id
    assert data["status"] == "running"
    assert data["current_stage"] == "target_resolution"
    assert data["version"] == 2
    assert data["progress"]["iterations"] == 4
    assert data["progress"]["stage_progress_percent"] == 80
    assert data["planning_metadata"] == {"persistent": True}
    assert data["checkpoint_data"] is not None

    # 5. Read events after restart: replayed from persistent serialized_state
    r_ev = client2.get(
        f"/api/v1/planning-jobs/{job_id}/events",
        headers=auth_header(token),
    )
    assert_safe(r_ev, 200)
    ev_items = r_ev.json()["items"]
    assert len(ev_items) >= 1
    assert ev_items[0]["job_id"] == job_id
    assert ev_items[0]["sequence_number"] == 1


# =============================================================================
# 13. OpenAPI Route and Contract Verification
# =============================================================================

def test_openapi_route_contract(store: sessionmaker[Session]) -> None:
    _, app = make_client(store)
    schema = app.openapi()
    paths = schema.get("paths", {})

    expected_routes = {
        "/api/v1/planning-jobs": {"get", "post"},
        "/api/v1/planning-jobs/{job_id}": {"get"},
        "/api/v1/planning-jobs/{job_id}/cancel": {"post"},
        "/api/v1/planning-jobs/{job_id}/pause": {"post"},
        "/api/v1/planning-jobs/{job_id}/resume": {"post"},
        "/api/v1/planning-jobs/{job_id}/checkpoint": {"post"},
        "/api/v1/planning-jobs/{job_id}/events": {"get"},
    }

    for route_path, expected_methods in expected_routes.items():
        assert route_path in paths, f"Missing route {route_path} in OpenAPI schema"
        for method in expected_methods:
            assert method in paths[route_path], f"Missing method {method} on {route_path}"
            op = paths[route_path][method]
            responses = op.get("responses", {})

            # Must NEVER expose stock FastAPI 422
            assert "422" not in responses, f"Found 422 validation error in {method.upper()} {route_path}"

            # Must declare error responses
            for err_code in ("400", "401", "404", "409", "503"):
                if err_code in responses:
                    schema_ref = responses[err_code]["content"]["application/json"]["schema"]["$ref"]
                    assert schema_ref == "#/components/schemas/PlanningJobErrorResponse"


def _make_local_execution_client(
    store: sessionmaker[Session],
    executor: Any,
) -> TestClient:
    app = create_app(
        auth_session_factory=store,
        auth_settings=AuthSettings(),
        enable_local_planning_executor=True,
        local_planning_executor=executor,
    )
    return TestClient(app, client=("127.0.0.1", 50000))


def _make_provider_execution_client(
    store: sessionmaker[Session],
    handler: Callable[[httpx.Request], httpx.Response],
) -> TestClient:
    http_client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    service = ProviderPlanningService(
        ChatCompletionClient(
            ChatConfig(
                base_url="http://provider.test/v1",
                model="test-model",
                api_key="provider-test-secret-canary",
                max_retries=0,
            ),
            http_client=http_client,
        )
    )
    app = create_app(
        auth_session_factory=store,
        auth_settings=AuthSettings(),
        enable_ai_planning_executor=True,
        provider_planning_service=service,
    )
    return TestClient(app, client=("127.0.0.1", 50000))


def _completion_response(content: str) -> httpx.Response:
    return httpx.Response(
        200,
        json={
            "choices": [
                {
                    "message": {"role": "assistant", "content": content},
                    "finish_reason": "stop",
                }
            ]
        },
    )


def test_local_executor_completes_persisted_owner_scoped_plan(
    store: sessionmaker[Session],
    seed_data: SeedData,
) -> None:
    with _make_local_execution_client(
        store, LocalDeterministicPlanningExecutor()
    ) as client:
        created = post_job(
            client,
            seed_data.user1.token,
            topic="Vector spaces",
            target_concept_title="Vector spaces",
        )
        assert created.status_code == 201
        job_id = created.json()["job_id"]

        completed = client.get(
            f"/api/v1/planning-jobs/{job_id}",
            headers=auth_header(seed_data.user1.token),
        )
        assert_safe(completed, 200)
        job = completed.json()
        assert job["status"] == "completed"
        assert job["target_concept_id"]
        metadata = job["planning_metadata"]
        assert set(metadata) == {
            "execution_mode",
            "instructional_content_generated",
            "iterations",
            "lesson_plan_id",
        }
        assert metadata["execution_mode"] == "local_deterministic"
        assert metadata["instructional_content_generated"] is False
        assert metadata["iterations"] == 1

        plan_id = metadata["lesson_plan_id"]
        subgraph_path = f"/api/v1/lesson-plans/{plan_id}/subgraph"
        owned_plan = client.get(
            subgraph_path,
            headers=auth_header(seed_data.user1.token),
        )
        assert owned_plan.status_code == 200
        graph = owned_plan.json()
        assert graph["plan"]["target_concept_id"] == job["target_concept_id"]
        assert len(graph["nodes"]) == 2
        assert len(graph["edges"]) == 1
        assert graph["edges"][0]["edge_type"] == "prerequisite_of"
        assert {node["title"] for node in graph["nodes"]} == {
            "Prior knowledge check",
            "Vector spaces",
        }
        with store() as session:
            plan = session.get(LessonPlan, UUID(plan_id))
            assert plan is not None
            assert "not AI-generated" in plan.description

        foreign_job = client.get(
            f"/api/v1/planning-jobs/{job_id}",
            headers=auth_header(seed_data.user2.token),
        )
        assert_safe(foreign_job, 404, "Planning job not found")
        foreign_plan = client.get(
            subgraph_path,
            headers=auth_header(seed_data.user2.token),
        )
        assert foreign_plan.status_code == 404
        assert foreign_plan.json() == {"detail": "Lesson plan not found"}

        with store() as session:
            agent_job = session.get(AgentJob, UUID(job_id))
            assert agent_job is not None
            assert agent_job.result_metadata is None


def test_local_executor_is_disabled_by_default_and_job_remains_queued(
    store: sessionmaker[Session],
    seed_data: SeedData,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.delenv("SARASWATI_ENABLE_LOCAL_PLANNING_EXECUTOR", raising=False)
    monkeypatch.delenv("SARASWATI_ENABLE_AI_PLANNING_EXECUTOR", raising=False)
    monkeypatch.setenv("SARASWATI_AI_BASE_URL", "http://provider.invalid/v1")
    monkeypatch.setenv("SARASWATI_AI_MODEL", "test-model")
    app = create_app(auth_session_factory=store, auth_settings=AuthSettings())
    with TestClient(app, client=("127.0.0.1", 50000)) as client:
        created = post_job(client, seed_data.user1.token, topic="No local execution")
        assert created.status_code == 201
        job_id = created.json()["job_id"]
        read = client.get(
            f"/api/v1/planning-jobs/{job_id}",
            headers=auth_header(seed_data.user1.token),
        )
        assert_safe(read, 200)
        assert read.json()["status"] == "queued"
        assert read.json()["planning_metadata"] is None

        with store() as session:
            assert session.scalars(select(Concept.id)).all() == []
            assert session.scalars(select(LessonPlan.id)).all() == []


def test_provider_executor_persists_validated_plan_and_safe_metadata(
    store: sessionmaker[Session],
    seed_data: SeedData,
) -> None:
    response_content = (
        '{"target_title":"Vector spaces","prerequisites":["Linear combinations",'
        '"Span"],"edges":[{"prerequisite":"Linear combinations",'
        '"dependent":"Vector spaces","type":"prerequisite_of"},'
        '{"prerequisite":"Span","dependent":"Vector spaces",'
        '"type":"prerequisite_of"}],"plan_title":"Learning vector spaces",'
        '"plan_description":"Build the foundations for vector spaces."}'
    )
    seen_requests: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen_requests.append(request)
        return _completion_response(response_content)

    with _make_provider_execution_client(store, handler) as client:
        created = post_job(
            client,
            seed_data.user1.token,
            topic="Linear algebra",
            target_concept_title="Vector spaces",
        )
        assert created.status_code == 201
        job_id = created.json()["job_id"]
        response = client.get(
            f"/api/v1/planning-jobs/{job_id}",
            headers=auth_header(seed_data.user1.token),
        )
        assert_safe(response, 200)
        job = response.json()
        assert job["status"] == "completed"
        assert job["target_concept_title"] == "Vector spaces"
        assert job["planning_metadata"]["execution_mode"] == "ai_provider"
        assert job["planning_metadata"]["source_grounding_status"] == (
            "required_unavailable"
        )
        assert job["planning_metadata"]["instructional_content_generated"] is False
        assert "provider-test-secret-canary" not in response.text
        assert response_content not in str(job["planning_metadata"])

        plan_id = job["planning_metadata"]["lesson_plan_id"]
        graph_response = client.get(
            f"/api/v1/lesson-plans/{plan_id}/subgraph",
            headers=auth_header(seed_data.user1.token),
        )
        assert graph_response.status_code == 200
        graph = graph_response.json()
        assert graph["plan"]["title"] == "Learning vector spaces"
        assert len(graph["nodes"]) == 3
        assert len(graph["edges"]) == 2
        assert {node["title"] for node in graph["nodes"]} == {
            "Linear combinations",
            "Span",
            "Vector spaces",
        }
        assert all(
            edge["edge_type"] == "prerequisite_of" for edge in graph["edges"]
        )
        assert seen_requests[0].headers["authorization"] == (
            "Bearer provider-test-secret-canary"
        )


def test_provider_failure_is_sanitized_and_does_not_persist_graph(
    store: sessionmaker[Session],
    seed_data: SeedData,
) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(503, json={"error": "provider-test-secret-canary"})

    with _make_provider_execution_client(store, handler) as client:
        created = post_job(client, seed_data.user1.token, topic="Safe provider failure")
        assert created.status_code == 201
        job_id = created.json()["job_id"]
        response = client.get(
            f"/api/v1/planning-jobs/{job_id}",
            headers=auth_header(seed_data.user1.token),
        )
        assert_safe(response, 200)
        job = response.json()
        assert job["status"] == "failed"
        assert job["error_code"] == "provider_unavailable"
        assert job["planning_metadata"] is None
        assert "provider-test-secret-canary" not in response.text
        with store() as session:
            assert session.scalars(select(Concept.id)).all() == []
            assert session.scalars(select(LessonPlan.id)).all() == []


class FailingLocalExecutor:
    def step(self, request: PlanningRequest, iteration: int) -> None:
        raise RuntimeError(CANARY)


class PausingLocalExecutor:
    def step(self, request: PlanningRequest, iteration: int) -> None:
        raise PlanningExecutionPaused(CANARY)


@pytest.mark.parametrize(
    ("executor", "expected_status"),
    [(FailingLocalExecutor(), "failed"), (PausingLocalExecutor(), "paused")],
)
def test_local_execution_failure_and_pause_do_not_persist_exception_text_or_graph(
    store: sessionmaker[Session],
    seed_data: SeedData,
    executor: Any,
    expected_status: str,
) -> None:
    with _make_local_execution_client(store, executor) as client:
        created = post_job(client, seed_data.user1.token, topic="Safe failure handling")
        assert created.status_code == 201
        job_id = created.json()["job_id"]

        result = client.get(
            f"/api/v1/planning-jobs/{job_id}",
            headers=auth_header(seed_data.user1.token),
        )
        assert_safe(result, 200)
        assert result.json()["status"] == expected_status
        assert CANARY not in result.text
        assert result.json()["planning_metadata"] is None

        with store() as session:
            assert session.scalars(select(Concept.id)).all() == []
            assert session.scalars(select(LessonPlan.id)).all() == []
            agent_job = session.get(AgentJob, UUID(job_id))
            assert agent_job is not None
            assert agent_job.result_metadata is None
