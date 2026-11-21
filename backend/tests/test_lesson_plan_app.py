"""Mounted lesson-plan catalog with the real auth runtime and PostgreSQL."""

from datetime import datetime, timedelta, timezone
from uuid import UUID, uuid4

from fastapi.testclient import TestClient
from httpx import Response
import pytest
from sqlalchemy import text
from sqlalchemy.orm import Session, sessionmaker

from saraswati_api.auth.config import AuthSettings
from saraswati_api.auth.database import create_auth_engine, create_auth_session_factory
from saraswati_api.auth.security import generate_session_token, hash_password, session_token_digest
from saraswati_api.graph_cursors import encode_graph_cursor
from saraswati_api.main import create_app
from saraswati_db.auth_models import AuthBootstrapState, AuthCredential, AuthSession
from saraswati_db.auth_rate_models import AuthRateLimitBucket
from saraswati_db.auth_repository import AuthRepository
from saraswati_db.models import Base, Concept, LessonPlan, User

PATH = "/api/v1/lesson-plans"
AUTH_ERROR = {"detail": "Authentication required"}


@pytest.fixture
def store():
    engine = create_auth_engine()
    schema = f"test_lesson_plan_app_{uuid4().hex}"
    created = False
    try:
        with engine.begin() as connection:
            connection.execute(text(f'CREATE SCHEMA "{schema}"'))
        created = True
        scoped = engine.execution_options(schema_translate_map={None: schema})
        Base.metadata.create_all(scoped, tables=[
            model.__table__ for model in (
                User, Concept, LessonPlan, AuthCredential, AuthSession,
                AuthBootstrapState, AuthRateLimitBucket,
            )
        ])
        factory = create_auth_session_factory(scoped)
        with factory.begin() as session:
            session.add(AuthBootstrapState(id=1, completed_at=None))
        yield factory
    finally:
        try:
            if created:
                with engine.begin() as connection:
                    connection.execute(text(f'DROP SCHEMA "{schema}" CASCADE'))
        finally:
            engine.dispose()


def assert_no_cache(response: Response, status: int) -> None:
    assert response.status_code == status
    assert response.headers["cache-control"] == "no-store"
    assert response.headers["pragma"] == "no-cache"


def assert_unauthorized(response: Response) -> None:
    assert_no_cache(response, 401)
    assert response.headers["www-authenticate"] == "Bearer"
    assert response.json() == AUTH_ERROR


def test_mount_exports_offline_and_auth_fails_closed_before_lifespan() -> None:
    app = create_app(allowed_origins=[])
    assert app.state.auth_runtime is None
    operation = app.openapi()["paths"][PATH]["get"]
    assert {parameter["name"] for parameter in operation["parameters"]} == {"limit", "cursor"}
    assert set(operation["responses"]) == {"200", "400", "401", "503", "default"}
    assert (
        operation["responses"]["200"]["content"]["application/json"]["schema"]["$ref"]
        == "#/components/schemas/LessonPlanPageResponse"
    )

    client = TestClient(app)
    assert_unauthorized(client.get(PATH))
    response = client.get(PATH, headers={"Authorization": f"Bearer {'T' * 43}"})
    assert_no_cache(response, 503)
    assert response.json() == {"detail": "Authentication unavailable"}
    assert app.state.auth_runtime is None


def test_mounted_catalog_isolates_owners_and_honors_revocation(store: sessionmaker[Session]) -> None:
    owner_a, owner_b, target_a, target_b = (uuid4() for _ in range(4))
    plan_a1, plan_b, plan_a2 = (UUID(int=value) for value in (100, 150, 200))
    token_a, token_b = generate_session_token(), generate_session_token()
    expires = datetime.now(timezone.utc) + timedelta(hours=1)
    password_hash = hash_password("SyntheticPlanTestPassword42!")
    rows = (
        (plan_a1, owner_a, target_a, "First A"),
        (plan_b, owner_b, target_b, "Only B"),
        (plan_a2, owner_a, target_a, "Second A"),
    )
    with store.begin() as session:
        session.add_all([User(id=owner_a), User(id=owner_b)])
        session.flush()
        auth = AuthRepository(session)
        for owner, target, username, token in (
            (owner_a, target_a, "owner_a", token_a),
            (owner_b, target_b, "owner_b", token_b),
        ):
            session.add(AuthCredential(user_id=owner, username=username, password_hash=password_hash))
            session.flush()
            auth.create_session(user_id=owner, token_digest=session_token_digest(token), expires_at=expires)
            session.add(Concept(id=target, owner_id=owner, title=f"Target of {username}", description="Private"))
        session.flush()
        session.add_all([
            LessonPlan(id=plan, owner_id=owner, target_concept_id=target, title=title, description="Private")
            for plan, owner, target, title in rows
        ])

    first_a, only_b, second_a = (
        {"id": str(plan), "title": title, "target_concept_id": str(target)}
        for plan, _, target, title in rows
    )
    app = create_app(auth_session_factory=store, auth_settings=AuthSettings())
    headers_a = {"Authorization": f"Bearer {token_a}"}
    headers_b = {"Authorization": f"Bearer {token_b}"}
    cursor = encode_graph_cursor(plan_a1)
    foreign = encode_graph_cursor(plan_b)
    with TestClient(app, client=("127.0.0.1", 50000)) as client:
        for headers, params, items, next_cursor in (
            (headers_a, {}, [first_a, second_a], None),
            (headers_b, {}, [only_b], None),
            (headers_a, {"limit": "1"}, [first_a], cursor),
            (headers_a, {"limit": "1", "cursor": cursor}, [second_a], None),
            (headers_a, {"cursor": foreign}, [second_a], None),
        ):
            response = client.get(PATH, headers=headers, params=params)
            assert_no_cache(response, 200)
            assert response.json() == {"items": items, "next_cursor": next_cursor}

        override = client.get(PATH, headers=headers_a, params={"owner_id": str(owner_b)})
        assert_no_cache(override, 400)
        assert override.json() == {"detail": "Invalid lesson-plan request"}

        assert_no_cache(client.post("/api/v1/auth/logout", headers=headers_a), 204)
        assert_unauthorized(client.get(PATH, headers=headers_a))
        unaffected = client.get(PATH, headers=headers_b)
        assert_no_cache(unaffected, 200)
        assert unaffected.json() == {"items": [only_b], "next_cursor": None}
