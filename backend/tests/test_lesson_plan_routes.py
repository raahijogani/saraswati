"""Tests for Saraswati lesson-plan read router against isolated PostgreSQL schemas."""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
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
from saraswati_api.graph_cursors import encode_graph_cursor
from saraswati_api.lesson_plan_routes import create_lesson_plan_read_router
from saraswati_db.auth_models import (
    AuthBootstrapState,
    AuthCredential,
    AuthSession,
)
from saraswati_db.auth_rate_models import AuthRateLimitBucket
from saraswati_db.auth_repository import AuthRepository
from saraswati_db.graph_repository import GraphRepository
from saraswati_db.models import Base, Concept, LessonPlan, User

BOOTSTRAP: Final[str] = "B" * 43
PASSWORD: Final[str] = "LearningPassword!42"
CANARY: Final[str] = "PRIVATE_LESSON_PLAN_CANARY_SECRET_12345"

TABLES = [
    User.__table__,
    Concept.__table__,
    LessonPlan.__table__,
    AuthCredential.__table__,
    AuthSession.__table__,
    AuthBootstrapState.__table__,
    AuthRateLimitBucket.__table__,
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
    user1_target_id: UUID
    user2_target_id: UUID
    user1_plan_ids: list[UUID]
    user2_plan_ids: list[UUID]


@pytest.fixture
def store():
    engine = create_auth_engine()
    schema = "test_lesson_plan_routes_" + uuid.uuid4().hex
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

    # 3. Seed User 3 (empty catalog)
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

    # 4. Seed concepts and deterministic lesson plans
    u1_target = uuid.uuid4()
    u2_target = uuid.uuid4()
    u1_plan_ids = [UUID(int=10), UUID(int=30), UUID(int=50)]
    u2_plan_ids = [UUID(int=20), UUID(int=40)]

    with store.begin() as session:
        session.add(Concept(id=u1_target, owner_id=user1.user_id, title="Target 1", description="User 1 Target"))
        session.add(Concept(id=u2_target, owner_id=user2.user_id, title="Target 2", description="User 2 Target"))
        session.flush()

        for pid in u1_plan_ids:
            session.add(
                LessonPlan(
                    id=pid,
                    owner_id=user1.user_id,
                    target_concept_id=u1_target,
                    title=f"Plan {pid.int}",
                    description="Private curriculum details",
                )
            )
        for pid in u2_plan_ids:
            session.add(
                LessonPlan(
                    id=pid,
                    owner_id=user2.user_id,
                    target_concept_id=u2_target,
                    title=f"Plan {pid.int}",
                    description="Private curriculum details",
                )
            )

    return SeedData(
        user1=user1,
        user2=user2,
        user3_empty=user3_empty,
        user1_target_id=u1_target,
        user2_target_id=u2_target,
        user1_plan_ids=u1_plan_ids,
        user2_plan_ids=u2_plan_ids,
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
    router = create_lesson_plan_read_router(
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


def test_router_construction_validation() -> None:
    def dummy_principal(request):
        return None

    def dummy_factory():
        return None

    # Invalid require_principal
    with pytest.raises(ValueError, match="Invalid lesson-plan router configuration"):
        create_lesson_plan_read_router(
            require_principal="not-callable",  # type: ignore[arg-type]
            get_session_factory=dummy_factory,
        )

    # Invalid get_session_factory
    with pytest.raises(ValueError, match="Invalid lesson-plan router configuration"):
        create_lesson_plan_read_router(
            require_principal=dummy_principal,
            get_session_factory="not-callable",  # type: ignore[arg-type]
        )

    # Callbacks are not invoked at construction
    def fail_principal(request):
        pytest.fail("require_principal was invoked at construction")

    def fail_factory():
        pytest.fail("get_session_factory was invoked at construction")

    router = create_lesson_plan_read_router(
        require_principal=fail_principal,
        get_session_factory=fail_factory,
    )
    assert router is not None


def test_openapi_schema_structure(store: sessionmaker[Session]) -> None:
    _, app = make_client(store)
    schema = app.openapi()

    # Router documents exactly the single intended route
    assert list(schema["paths"].keys()) == ["/api/v1/lesson-plans"]
    assert list(schema["paths"]["/api/v1/lesson-plans"].keys()) == ["get"]

    get_op = schema["paths"]["/api/v1/lesson-plans"]["get"]

    # No 422 validation error
    assert "422" not in get_op["responses"]
    assert "200" in get_op["responses"]
    assert "default" in get_op["responses"]

    # Declared error responses reference LessonPlanErrorResponse
    for code in ("400", "401", "503", "default"):
        assert code in get_op["responses"]
        ref = get_op["responses"][code]["content"]["application/json"]["schema"]["$ref"]
        assert ref.endswith("LessonPlanErrorResponse")

    # Parameters documented via openapi_extra without implicit query validation
    params = {p["name"]: p for p in get_op["parameters"]}
    assert set(params.keys()) == {"limit", "cursor"}

    assert params["limit"]["in"] == "query"
    assert params["limit"]["required"] is False
    assert params["limit"]["schema"]["type"] == "integer"
    assert params["limit"]["schema"]["minimum"] == 1
    assert params["limit"]["schema"]["maximum"] == 500
    assert params["limit"]["schema"]["default"] == 100

    assert params["cursor"]["in"] == "query"
    assert params["cursor"]["required"] is False
    assert params["cursor"]["schema"]["type"] == "string"

    # Schema components and exact required fields
    schemas = schema["components"]["schemas"]
    assert "LessonPlanErrorResponse" in schemas
    assert "LessonPlanSummaryResponse" in schemas
    assert "LessonPlanPageResponse" in schemas

    assert set(schemas["LessonPlanSummaryResponse"]["properties"].keys()) == {"id", "title", "target_concept_id"}
    assert set(schemas["LessonPlanSummaryResponse"]["required"]) == {"id", "title", "target_concept_id"}

    assert set(schemas["LessonPlanPageResponse"]["properties"].keys()) == {"items", "next_cursor"}
    assert set(schemas["LessonPlanPageResponse"]["required"]) == {"items", "next_cursor"}


def test_authorization_and_no_reader_invocation(
    store: sessionmaker[Session],
) -> None:
    factory_calls = 0

    def tracked_factory():
        nonlocal factory_calls
        factory_calls += 1
        return store

    client, _ = make_client(store, factory_getter=tracked_factory)

    # 1. Missing Authorization header
    res_no_auth = client.get("/api/v1/lesson-plans")
    assert_safe(res_no_auth, 401, "Authentication required")
    assert factory_calls == 0

    # 2. Invalid bearer token
    res_bad_token = client.get(
        "/api/v1/lesson-plans",
        headers={"Authorization": "Bearer invalid_token_123"},
    )
    assert_safe(res_bad_token, 401, "Authentication required")
    assert factory_calls == 0

    # 3. Bad authorization scheme
    res_bad_scheme = client.get(
        "/api/v1/lesson-plans",
        headers={"Authorization": "Basic dXNlcjpwYXNz"},
    )
    assert_safe(res_bad_scheme, 401, "Authentication required")
    assert factory_calls == 0


def test_query_validation_precedes_opening_reader(
    store: sessionmaker[Session], seed_data: SeedData,
) -> None:
    factory_calls = 0

    def tracked_factory():
        nonlocal factory_calls
        factory_calls += 1
        return store

    client, _ = make_client(store, factory_getter=tracked_factory)
    headers = {"Authorization": f"Bearer {seed_data.user1.token}"}

    cursor = encode_graph_cursor(UUID(int=10))
    boundary = "limit=1" + "&" * 249
    for query in (
        "owner%5Fid=10", "limit=1&extra=val", "limit=1&%6Cimit=2",
        f"cursor={cursor}&cursor={cursor}", "limit=", "limit=0", "limit=501",
        "limit=1000", "limit=-1", "limit=%2B1", "limit=01", "limit=1.0",
        "limit=abc", "limit=+1", "limit=1%20", "limit=１０", "cursor=",
        "cursor=v1.invalid", "&&", boundary + "&",
    ):
        res = client.get(f"/api/v1/lesson-plans?{query}", headers=headers)
        assert_safe(res, 400, "Invalid lesson-plan request")
        assert factory_calls == 0

    unauthorized = client.get("/api/v1/lesson-plans?limit=0")
    assert_safe(unauthorized, 401, "Authentication required")
    assert factory_calls == 0

    allowed = client.get(f"/api/v1/lesson-plans?{boundary}", headers=headers)
    assert_safe(allowed, 200)
    assert len(allowed.json()["items"]) == 1
    assert factory_calls == 1


def test_owner_isolation_exact_keys_and_pagination(
    store: sessionmaker[Session],
    seed_data: SeedData,
) -> None:
    client, _ = make_client(store)
    headers1 = {"Authorization": f"Bearer {seed_data.user1.token}"}
    headers2 = {"Authorization": f"Bearer {seed_data.user2.token}"}

    # 1. User 1 default catalog: exact items and exact response projection keys
    res1 = client.get("/api/v1/lesson-plans", headers=headers1)
    assert_safe(res1, 200)
    body1 = res1.json()
    assert len(body1["items"]) == 3
    assert body1["next_cursor"] is None
    for item in body1["items"]:
        assert set(item.keys()) == {"id", "title", "target_concept_id"}
        assert item["target_concept_id"] == str(seed_data.user1_target_id)
    assert [UUID(item["id"]) for item in body1["items"]] == seed_data.user1_plan_ids

    # 2. User 2 default catalog: cross-owner isolation
    res2 = client.get("/api/v1/lesson-plans", headers=headers2)
    assert_safe(res2, 200)
    body2 = res2.json()
    assert len(body2["items"]) == 2
    assert body2["next_cursor"] is None
    for item in body2["items"]:
        assert set(item.keys()) == {"id", "title", "target_concept_id"}
        assert item["target_concept_id"] == str(seed_data.user2_target_id)
    assert [UUID(item["id"]) for item in body2["items"]] == seed_data.user2_plan_ids

    # 3. Pagination with limit=1 across User 1 items
    res_p1 = client.get("/api/v1/lesson-plans?limit=1", headers=headers1)
    assert_safe(res_p1, 200)
    p1 = res_p1.json()
    assert len(p1["items"]) == 1
    assert UUID(p1["items"][0]["id"]) == seed_data.user1_plan_ids[0]
    cursor1 = p1["next_cursor"]
    assert cursor1 is not None and cursor1.startswith("v1.")

    res_p2 = client.get(f"/api/v1/lesson-plans?limit=1&cursor={cursor1}", headers=headers1)
    assert_safe(res_p2, 200)
    p2 = res_p2.json()
    assert len(p2["items"]) == 1
    assert UUID(p2["items"][0]["id"]) == seed_data.user1_plan_ids[1]
    cursor2 = p2["next_cursor"]
    assert cursor2 is not None and cursor2 != cursor1

    res_p3 = client.get(f"/api/v1/lesson-plans?limit=1&cursor={cursor2}", headers=headers1)
    assert_safe(res_p3, 200)
    p3 = res_p3.json()
    assert len(p3["items"]) == 1
    assert UUID(p3["items"][0]["id"]) == seed_data.user1_plan_ids[2]
    assert p3["next_cursor"] is None

    # Exhaustion past last item returns empty page, not 404
    cursor3 = encode_graph_cursor(seed_data.user1_plan_ids[2])
    res_p4 = client.get(f"/api/v1/lesson-plans?cursor={cursor3}", headers=headers1)
    assert_safe(res_p4, 200)
    assert res_p4.json() == {"items": [], "next_cursor": None}

    with store.begin() as session:
        assert AuthRepository(session).revoke_session(session_token_digest(seed_data.user1.token))
    assert_safe(client.get("/api/v1/lesson-plans", headers=headers1), 401, "Authentication required")
    assert_safe(client.get("/api/v1/lesson-plans", headers=headers2), 200)


def test_absent_and_foreign_cursor_boundaries_and_empty_page(
    store: sessionmaker[Session],
    seed_data: SeedData,
) -> None:
    client, _ = make_client(store)
    headers1 = {"Authorization": f"Bearer {seed_data.user1.token}"}
    headers3 = {"Authorization": f"Bearer {seed_data.user3_empty.token}"}

    # 1. Foreign cursor boundary (UUID 20 is owned by User 2, falling between User 1's 10 and 30)
    foreign_cursor = encode_graph_cursor(UUID(int=20))
    res_foreign = client.get(f"/api/v1/lesson-plans?cursor={foreign_cursor}", headers=headers1)
    assert_safe(res_foreign, 200)
    assert [UUID(item["id"]) for item in res_foreign.json()["items"]] == [UUID(int=30), UUID(int=50)]
    assert res_foreign.json()["next_cursor"] is None

    # 2. Absent cursor boundary (UUID 21 is unassigned, falling between User 1's 10 and 30)
    absent_cursor = encode_graph_cursor(UUID(int=21))
    res_absent = client.get(f"/api/v1/lesson-plans?cursor={absent_cursor}", headers=headers1)
    assert_safe(res_absent, 200)
    assert [UUID(item["id"]) for item in res_absent.json()["items"]] == [UUID(int=30), UUID(int=50)]
    assert res_absent.json()["next_cursor"] is None

    # 3. Cursor beyond all items returns empty page without 404
    beyond_cursor = encode_graph_cursor(UUID(int=100))
    res_beyond = client.get(f"/api/v1/lesson-plans?cursor={beyond_cursor}", headers=headers1)
    assert_safe(res_beyond, 200)
    assert res_beyond.json() == {"items": [], "next_cursor": None}

    # 4. User 3 with empty catalog returns empty page without 404
    res_empty_user = client.get("/api/v1/lesson-plans", headers=headers3)
    assert_safe(res_empty_user, 200)
    assert res_empty_user.json() == {"items": [], "next_cursor": None}


def test_sanitized_503_on_factory_session_or_read_failure(
    store: sessionmaker[Session], seed_data: SeedData, monkeypatch: pytest.MonkeyPatch,
) -> None:
    headers = {"Authorization": f"Bearer {seed_data.user1.token}"}

    # 1. Factory failure with private canary
    def failing_factory():
        raise RuntimeError(f"Factory failure: {CANARY}")

    client_failing_factory, _ = make_client(store, factory_getter=failing_factory)
    res_factory = client_failing_factory.get("/api/v1/lesson-plans", headers=headers)
    assert_safe(res_factory, 503, "Lesson plans unavailable")

    # 2. Session context enter failure with private canary
    class FailingSessionContext:
        def __enter__(self):
            raise RuntimeError(f"Session enter failure: {CANARY}")

        def __exit__(self, exc_type, exc_val, exc_tb):
            return False

    client_failing_session, _ = make_client(
        store,
        factory_getter=lambda: FailingSessionContext,
    )
    res_session = client_failing_session.get("/api/v1/lesson-plans", headers=headers)
    assert_safe(res_session, 503, "Lesson plans unavailable")

    # 3. Session context exit failure with private canary
    @contextmanager
    def failing_exit_session() -> Iterator[Session]:
        with store() as session:
            yield session
            raise RuntimeError(f"Session exit cleanup failure: {CANARY}")

    client_failing_exit, _ = make_client(
        store,
        factory_getter=lambda: failing_exit_session,
    )
    res_exit = client_failing_exit.get("/api/v1/lesson-plans", headers=headers)
    assert_safe(res_exit, 503, "Lesson plans unavailable")

    seen = []

    def failing_read(self, **kwargs):
        seen.append((self.owner_id, kwargs))
        raise RuntimeError(CANARY)

    client, _ = make_client(store)
    with monkeypatch.context() as patch:
        patch.setattr(GraphRepository, "list_lesson_plans", failing_read)
        assert_safe(client.get("/api/v1/lesson-plans", headers=headers), 503, "Lesson plans unavailable")
    assert seen == [(seed_data.user1.user_id, {"limit": 100, "after_id": None})]
