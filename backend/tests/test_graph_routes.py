"""Tests for Saraswati graph read router against isolated PostgreSQL schemas."""

from __future__ import annotations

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
from saraswati_api.graph_routes import (
    ConceptPageResponse,
    GraphErrorResponse,
    create_graph_read_router,
)
from saraswati_db.auth_models import (
    AuthBootstrapState,
    AuthCredential,
    AuthSession,
)
from saraswati_db.auth_rate_models import AuthRateLimitBucket
from saraswati_db.auth_repository import AuthRepository
from saraswati_db.graph_repository import GraphNotFoundError, GraphRepository
from saraswati_db.models import Base, Concept, User

BOOTSTRAP: Final[str] = "B" * 43
PASSWORD: Final[str] = "LearningPassword!42"
CANARY: Final[str] = "PRIVATE_GRAPH_ROUTER_CANARY_SECRET_12345"

TABLES = [
    User.__table__,
    Concept.__table__,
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
    user1_concept_ids: list[UUID]
    user2_concept_ids: list[UUID]


@pytest.fixture
def store():
    engine = create_auth_engine()
    schema = "test_graph_routes_" + uuid.uuid4().hex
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

    # 3. Seed concepts for User 1 and User 2
    u1_ids: list[UUID] = []
    u2_ids: list[UUID] = []

    with store.begin() as session:
        repo1 = GraphRepository(session, owner_id=user1.user_id)
        for i in range(5):
            c = repo1.create_concept(
                title=f"User1 Concept {i}",
                description=f"Description for User1 Concept {i}",
            )
            u1_ids.append(c.id)

        repo2 = GraphRepository(session, owner_id=user2.user_id)
        for i in range(2):
            c = repo2.create_concept(
                title=f"User2 Concept {i}",
                description=f"Description for User2 Concept {i}",
            )
            u2_ids.append(c.id)

    # Sort seeded IDs to match ascending keyset pagination order
    u1_ids.sort()
    u2_ids.sort()

    return SeedData(
        user1=user1,
        user2=user2,
        user1_concept_ids=u1_ids,
        user2_concept_ids=u2_ids,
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
    router = create_graph_read_router(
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
    with pytest.raises(ValueError, match="Invalid graph router configuration"):
        create_graph_read_router(
            require_principal="not-callable",  # type: ignore[arg-type]
            get_session_factory=dummy_factory,
        )

    # Invalid get_session_factory
    with pytest.raises(ValueError, match="Invalid graph router configuration"):
        create_graph_read_router(
            require_principal=dummy_principal,
            get_session_factory="not-callable",  # type: ignore[arg-type]
        )

    # Callbacks are not invoked at construction
    def fail_principal(request):
        pytest.fail("require_principal was invoked at construction")

    def fail_factory():
        pytest.fail("get_session_factory was invoked at construction")

    router = create_graph_read_router(
        require_principal=fail_principal,
        get_session_factory=fail_factory,
    )
    assert router.prefix == "/api/v1/graph"


def test_auth_required_header_only_bearer_and_no_graph_factory_call(
    store: sessionmaker[Session],
    seed_data: SeedData,
) -> None:
    factory_calls = 0

    def tracked_factory():
        nonlocal factory_calls
        factory_calls += 1
        return store

    client, _ = make_client(store, factory_getter=tracked_factory)

    # 1. Missing Authorization header
    res = client.get("/api/v1/graph/concepts")
    assert_safe(res, 401, "Authentication required")

    # 2. Non-Bearer header
    res = client.get(
        "/api/v1/graph/concepts",
        headers={"Authorization": "Basic dXNlcjpwYXNz"},
    )
    assert_safe(res, 401, "Authentication required")

    # 3. Bad Bearer format
    res = client.get(
        "/api/v1/graph/concepts",
        headers={"Authorization": "Bearer bad"},
    )
    assert_safe(res, 401, "Authentication required")

    # 4. Bearer in Cookie instead of header
    res = client.get(
        "/api/v1/graph/concepts",
        headers={"Cookie": f"access_token={seed_data.user1.token}"},
    )
    assert_safe(res, 401, "Authentication required")

    # 5. Multiple Authorization headers
    res = client.get(
        "/api/v1/graph/concepts",
        headers=[
            ("Authorization", f"Bearer {seed_data.user1.token}"),
            ("Authorization", f"Bearer {seed_data.user2.token}"),
        ],
    )
    assert_safe(res, 401, "Authentication required")

    # 6. Detail endpoint with missing auth
    res = client.get(f"/api/v1/graph/concepts/{seed_data.user1_concept_ids[0]}")
    assert_safe(res, 401, "Authentication required")

    # Graph session factory was never called during rejected authentication
    assert factory_calls == 0


def test_concepts_pagination_uuid_order_default_and_opaque_cursor(
    store: sessionmaker[Session],
    seed_data: SeedData,
) -> None:
    client, _ = make_client(store)
    headers = {"Authorization": f"Bearer {seed_data.user1.token}"}

    # 1. Default pagination without limit or cursor (returns all 5 concepts, default limit=100)
    res = client.get("/api/v1/graph/concepts", headers=headers)
    assert_safe(res, 200)
    body = res.json()
    assert len(body["items"]) == 5
    assert body["next_cursor"] is None
    # Verify deterministic UUID ascending order
    returned_ids = [UUID(item["id"]) for item in body["items"]]
    assert returned_ids == seed_data.user1_concept_ids

    # 2. Pagination with limit=2
    res_page1 = client.get("/api/v1/graph/concepts?limit=2", headers=headers)
    assert_safe(res_page1, 200)
    page1 = res_page1.json()
    assert len(page1["items"]) == 2
    cursor1 = page1["next_cursor"]
    assert cursor1 is not None
    assert isinstance(cursor1, str)
    assert cursor1.startswith("v1.")
    assert len(cursor1) == 25
    assert [UUID(item["id"]) for item in page1["items"]] == seed_data.user1_concept_ids[:2]

    # Page 2
    res_page2 = client.get(f"/api/v1/graph/concepts?limit=2&cursor={cursor1}", headers=headers)
    assert_safe(res_page2, 200)
    page2 = res_page2.json()
    assert len(page2["items"]) == 2
    cursor2 = page2["next_cursor"]
    assert cursor2 is not None
    assert cursor2 != cursor1
    assert [UUID(item["id"]) for item in page2["items"]] == seed_data.user1_concept_ids[2:4]

    # Page 3 (final item)
    res_page3 = client.get(f"/api/v1/graph/concepts?limit=2&cursor={cursor2}", headers=headers)
    assert_safe(res_page3, 200)
    page3 = res_page3.json()
    assert len(page3["items"]) == 1
    assert page3["next_cursor"] is None
    assert [UUID(item["id"]) for item in page3["items"]] == [seed_data.user1_concept_ids[4]]

    # 3. Exhaustion: querying past the last item with an encoded cursor of the final item
    final_cursor = encode_graph_cursor(seed_data.user1_concept_ids[4])
    res_exhausted = client.get(f"/api/v1/graph/concepts?cursor={final_cursor}", headers=headers)
    assert_safe(res_exhausted, 200)
    exhausted_body = res_exhausted.json()
    assert exhausted_body["items"] == []
    assert exhausted_body["next_cursor"] is None


def test_compact_list_and_detail_response_shapes(
    store: sessionmaker[Session],
    seed_data: SeedData,
) -> None:
    client, _ = make_client(store)
    headers = {"Authorization": f"Bearer {seed_data.user1.token}"}

    # List items: id and title only
    res_list = client.get("/api/v1/graph/concepts?limit=1", headers=headers)
    assert_safe(res_list, 200)
    item = res_list.json()["items"][0]
    assert set(item.keys()) == {"id", "title"}
    assert "description" not in item
    assert "owner_id" not in item

    # Detail item: id, title, and description only
    cid = UUID(item["id"])
    res_detail = client.get(f"/api/v1/graph/concepts/{cid}", headers=headers)
    assert_safe(res_detail, 200)
    detail = res_detail.json()
    assert set(detail.keys()) == {"id", "title", "description"}
    assert detail["id"] == str(cid)
    assert detail["title"] == item["title"]
    assert detail["description"] == f"Description for {item['title']}"
    assert "owner_id" not in detail
    assert "learner_state" not in detail


def test_cross_owner_isolation_and_indistinguishable_404(
    store: sessionmaker[Session],
    seed_data: SeedData,
) -> None:
    client, _ = make_client(store)
    h1 = {"Authorization": f"Bearer {seed_data.user1.token}"}
    h2 = {"Authorization": f"Bearer {seed_data.user2.token}"}

    # User 1 list only contains User 1 concepts
    r1 = client.get("/api/v1/graph/concepts", headers=h1).json()
    r1_ids = {UUID(x["id"]) for x in r1["items"]}
    assert r1_ids == set(seed_data.user1_concept_ids)
    assert not (r1_ids & set(seed_data.user2_concept_ids))

    # User 2 list only contains User 2 concepts
    r2 = client.get("/api/v1/graph/concepts", headers=h2).json()
    r2_ids = {UUID(x["id"]) for x in r2["items"]}
    assert r2_ids == set(seed_data.user2_concept_ids)
    assert not (r2_ids & set(seed_data.user1_concept_ids))

    # User 1 attempting to read User 2's concept (foreign ID) -> 404
    u2_cid = seed_data.user2_concept_ids[0]
    foreign_res = client.get(f"/api/v1/graph/concepts/{u2_cid}", headers=h1)
    assert_safe(foreign_res, 404, "Graph concept not found")

    # User 1 attempting to read a nonexistent UUID -> 404
    nonexistent_id = uuid.uuid4()
    nonexistent_res = client.get(f"/api/v1/graph/concepts/{nonexistent_id}", headers=h1)
    assert_safe(nonexistent_res, 404, "Graph concept not found")

    # Responses are indistinguishable in status, headers, and body
    assert foreign_res.status_code == nonexistent_res.status_code
    assert foreign_res.json() == nonexistent_res.json()
    assert foreign_res.headers.get("cache-control") == nonexistent_res.headers.get("cache-control")


def test_query_owner_cannot_select_another_user(
    store: sessionmaker[Session],
    seed_data: SeedData,
) -> None:
    client, _ = make_client(store)
    headers = {"Authorization": f"Bearer {seed_data.user1.token}"}

    # Attempting to supply owner_id in query parameters is rejected with 400
    res = client.get(
        f"/api/v1/graph/concepts?owner_id={seed_data.user2.user_id}",
        headers=headers,
    )
    assert_safe(res, 400, "Invalid graph request")

    # Percent-encoded owner_id key is also rejected
    res_enc = client.get(
        f"/api/v1/graph/concepts?owner%5Fid={seed_data.user2.user_id}",
        headers=headers,
    )
    assert_safe(res_enc, 400, "Invalid graph request")


@pytest.mark.parametrize(
    "query",
    [
        "unknown=1",
        "limit=10&extra=val",
        "limit=10&limit=20",
        "cursor=v1.AAAA&cursor=v1.BBBB",
        "limit=",
        "limit=0",
        "limit=501",
        "limit=1000",
        "limit=-1",
        "limit=+10",
        "limit=010",
        "limit=10.0",
        "limit=abc",
        "limit= 10",
        "limit=10 ",
        "limit=１０",
        "cursor=",
        "cursor=bad_cursor",
        "cursor=v1.invalid",
        "&",
        "&&",
        "limit=10&" + "a" * 250,  # Raw query string > 256 bytes
    ],
)
def test_list_query_validation_before_graph_factory(
    store: sessionmaker[Session],
    seed_data: SeedData,
    query: str,
) -> None:
    factory_calls = 0

    def tracked_factory():
        nonlocal factory_calls
        factory_calls += 1
        return store

    client, _ = make_client(store, factory_getter=tracked_factory)
    headers = {"Authorization": f"Bearer {seed_data.user1.token}"}

    res = client.get(f"/api/v1/graph/concepts?{query}", headers=headers)
    assert_safe(res, 400, "Invalid graph request")
    assert factory_calls == 0


@pytest.mark.parametrize(
    "path,query",
    [
        ("not-a-uuid", ""),
        ("123", ""),
        (uuid.uuid4().hex, ""),  # 32 chars without hyphens
        (str(uuid.uuid4()).upper(), ""),  # uppercase
        ("{" + str(uuid.uuid4()) + "}", ""),  # braces
        (str(uuid.uuid4()) + "a", ""),  # 37 chars
        (str(uuid.uuid4())[:-1], ""),  # 35 chars
        (None, "foo=bar"),  # Valid UUID with query string
        (None, "limit=10"),  # Valid UUID with limit query
        (None, "cursor=v1.abc"),  # Valid UUID with cursor query
        (None, "anything"),  # Valid UUID with bare query
    ],
)
def test_detail_path_and_query_validation_before_graph_factory(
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

    target_path = path if path is not None else str(seed_data.user1_concept_ids[0])
    url = f"/api/v1/graph/concepts/{target_path}"
    if query:
        url += f"?{query}"

    res = client.get(url, headers=headers)
    assert_safe(res, 400, "Invalid graph request")
    assert factory_calls == 0


@pytest.mark.parametrize("failure_stage", ["factory", "read"])
def test_detail_only_maps_repository_absence_to_404(
    store: sessionmaker[Session],
    seed_data: SeedData,
    monkeypatch: pytest.MonkeyPatch,
    failure_stage: str,
) -> None:
    def failing_getter():
        raise GraphNotFoundError(CANARY)

    if failure_stage == "read":
        def failing_read(self, concept_id):
            raise RuntimeError(CANARY)

        monkeypatch.setattr(GraphRepository, "get_concept", failing_read)

    client, _ = make_client(store, factory_getter=failing_getter if failure_stage == "factory" else None)
    response = client.get(
        f"/api/v1/graph/concepts/{seed_data.user1_concept_ids[0]}",
        headers={"Authorization": f"Bearer {seed_data.user1.token}"},
    )
    assert_safe(response, 503, "Graph unavailable")
    assert CANARY not in response.text


def test_fresh_sanitized_503_on_factory_or_session_failure_without_canary(
    store: sessionmaker[Session],
    seed_data: SeedData,
) -> None:
    headers = {"Authorization": f"Bearer {seed_data.user1.token}"}

    # 1. get_session_factory getter raises an exception
    def failing_getter():
        raise RuntimeError(CANARY)

    client1, _ = make_client(store, factory_getter=failing_getter)
    res1 = client1.get("/api/v1/graph/concepts", headers=headers)
    assert_safe(res1, 503, "Graph unavailable")
    assert CANARY not in res1.text

    res1_detail = client1.get(
        f"/api/v1/graph/concepts/{seed_data.user1_concept_ids[0]}",
        headers=headers,
    )
    assert_safe(res1_detail, 503, "Graph unavailable")
    assert CANARY not in res1_detail.text

    # 2. session constructor factory() raises an exception
    def failing_factory():
        raise RuntimeError(CANARY)

    client2, _ = make_client(store, factory_getter=lambda: failing_factory)
    res2 = client2.get("/api/v1/graph/concepts", headers=headers)
    assert_safe(res2, 503, "Graph unavailable")
    assert CANARY not in res2.text

    # 3. Auth dependency service failure emits 503 Authentication unavailable
    def failing_service():
        raise RuntimeError(CANARY)

    client3, _ = make_client(store, principal_dep=build_auth_dependency(failing_service))
    res3 = client3.get("/api/v1/graph/concepts", headers=headers)
    assert_safe(res3, 503, "Authentication unavailable")
    assert res3.headers.get("retry-after") == "1"
    assert CANARY not in res3.text


def test_openapi_schema_structure_parameters_and_no_422(
    store: sessionmaker[Session],
) -> None:
    _, app = make_client(store)
    schema = app.openapi()

    assert "/api/v1/graph/concepts" in schema["paths"]
    assert "/api/v1/graph/concepts/{concept_id}" in schema["paths"]

    list_op = schema["paths"]["/api/v1/graph/concepts"]["get"]
    detail_op = schema["paths"]["/api/v1/graph/concepts/{concept_id}"]["get"]

    for op in (list_op, detail_op):
        # No 422 validation error
        assert "422" not in op["responses"]
        assert "default" in op["responses"]
        # Error responses reference GraphErrorResponse
        for code in ("400", "401", "404", "503", "default"):
            assert code in op["responses"]
            ref = op["responses"][code]["content"]["application/json"]["schema"]["$ref"]
            assert ref.endswith("GraphErrorResponse")

    # Check List query parameters documented via openapi_extra
    list_params = {p["name"]: p for p in list_op["parameters"]}
    assert "limit" in list_params
    assert list_params["limit"]["in"] == "query"
    assert list_params["limit"]["required"] is False
    assert list_params["limit"]["schema"]["type"] == "integer"
    assert list_params["limit"]["schema"]["minimum"] == 1
    assert list_params["limit"]["schema"]["maximum"] == 500
    assert list_params["limit"]["schema"]["default"] == 100

    assert "cursor" in list_params
    assert list_params["cursor"]["in"] == "query"
    assert list_params["cursor"]["required"] is False
    assert list_params["cursor"]["schema"]["type"] == "string"

    # Check Detail path parameter documented via openapi_extra
    detail_params = {p["name"]: p for p in detail_op["parameters"]}
    assert "concept_id" in detail_params
    assert detail_params["concept_id"]["in"] == "path"
    assert detail_params["concept_id"]["required"] is True

    # Check components
    schemas = schema["components"]["schemas"]
    assert "GraphErrorResponse" in schemas
    assert "ConceptPageResponse" in schemas
    assert "ConceptSummaryResponse" in schemas
    assert "ConceptDetailResponse" in schemas
    assert schemas["ConceptPageResponse"]["required"] == ["items", "next_cursor"]
