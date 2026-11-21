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
    create_graph_neighborhood_router,
    create_graph_read_router,
)
from saraswati_api.graph_schemas import GraphTraversalResponse
from saraswati_db.auth_models import (
    AuthBootstrapState,
    AuthCredential,
    AuthSession,
)
from saraswati_db.auth_rate_models import AuthRateLimitBucket
from saraswati_db.auth_repository import AuthRepository
from saraswati_db.graph_repository import GraphNotFoundError, GraphRepository
from saraswati_db.models import Base, Concept, ConceptEdge, EdgeType, User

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


# =============================================================================
# Concept Neighborhood Router Tests
# =============================================================================

def make_neighborhood_client(
    store: sessionmaker[Session],
    *,
    factory_getter=None,
    principal_dep=None,
) -> tuple[TestClient, FastAPI]:
    service = AuthService(store, AuthSettings(bootstrap_token=SecretStr(BOOTSTRAP)))
    p_dep = principal_dep or build_auth_dependency(lambda: service)
    f_getter = factory_getter or (lambda: store)
    router = create_graph_neighborhood_router(
        require_principal=p_dep,
        get_session_factory=f_getter,
    )
    app = FastAPI()
    app.include_router(router)
    return TestClient(app, client=("127.0.0.1", 50000)), app


@dataclass(frozen=True)
class NeighborhoodGraphData:
    user1: UserAuthData
    user2: UserAuthData
    node_a: UUID
    node_b: UUID
    node_c: UUID
    node_d: UUID
    node_e: UUID
    edges: dict[str, UUID]


@pytest.fixture
def neighborhood_graph_data(
    store: sessionmaker[Session],
    seed_data: SeedData,
) -> NeighborhoodGraphData:
    with store.begin() as session:
        schema = session.connection().get_execution_options().get("schema_translate_map", {}).get(None)
        if schema:
            session.execute(
                text(
                    f"""
                    DO $$
                    BEGIN
                        IF NOT EXISTS (
                            SELECT 1 FROM pg_type t
                            JOIN pg_namespace n ON n.oid = t.typnamespace
                            WHERE t.typname = 'edge_type' AND n.nspname = '{schema}'
                        ) THEN
                            CREATE TYPE "{schema}"."edge_type" AS ENUM (
                                'prerequisite_of', 'implies', 'derived_from',
                                'generalizes', 'analogous_to', 'applied_in'
                            );
                        END IF;
                    END$$;
                    """
                )
            )
        Base.metadata.create_all(session.connection(), tables=[ConceptEdge.__table__])

    with store.begin() as session:
        repo1 = GraphRepository(session, owner_id=seed_data.user1.user_id)
        node_a = repo1.create_concept(title="Concept A", description="Desc A").id
        node_b = repo1.create_concept(title="Concept B", description="Desc B").id
        node_c = repo1.create_concept(title="Concept C", description="Desc C").id
        node_d = repo1.create_concept(title="Concept D", description="Desc D").id
        node_e = repo1.create_concept(title="Concept E", description="Desc E").id

        edge_ab = repo1.add_edge(node_a, node_b, EdgeType.PREREQUISITE_OF).id
        edge_bc = repo1.add_edge(node_b, node_c, EdgeType.PREREQUISITE_OF).id
        edge_cd = repo1.add_edge(node_c, node_d, EdgeType.PREREQUISITE_OF).id
        edge_ac = repo1.add_edge(node_a, node_c, EdgeType.IMPLIES).id
        edge_be = repo1.add_edge(node_b, node_e, EdgeType.DERIVED_FROM).id

    return NeighborhoodGraphData(
        user1=seed_data.user1,
        user2=seed_data.user2,
        node_a=node_a,
        node_b=node_b,
        node_c=node_c,
        node_d=node_d,
        node_e=node_e,
        edges={
            "ab": edge_ab,
            "bc": edge_bc,
            "cd": edge_cd,
            "ac": edge_ac,
            "be": edge_be,
        },
    )


def test_neighborhood_router_construction_validation() -> None:
    def dummy_principal(request):
        return None

    def dummy_factory():
        return None

    with pytest.raises(ValueError, match="Invalid graph router configuration"):
        create_graph_neighborhood_router(
            require_principal="not-callable",  # type: ignore[arg-type]
            get_session_factory=dummy_factory,
        )

    with pytest.raises(ValueError, match="Invalid graph router configuration"):
        create_graph_neighborhood_router(
            require_principal=dummy_principal,
            get_session_factory="not-callable",  # type: ignore[arg-type]
        )

    def fail_principal(request):
        pytest.fail("require_principal was invoked at construction")

    def fail_factory():
        pytest.fail("get_session_factory was invoked at construction")

    router = create_graph_neighborhood_router(
        require_principal=fail_principal,
        get_session_factory=fail_factory,
    )
    assert router.prefix == "/api/v1/graph"


def test_neighborhood_auth_required_header_only_bearer_and_no_graph_factory_call(
    store: sessionmaker[Session],
    seed_data: SeedData,
) -> None:
    factory_calls = 0

    def tracked_factory():
        nonlocal factory_calls
        factory_calls += 1
        return store

    client, _ = make_neighborhood_client(store, factory_getter=tracked_factory)
    target_id = seed_data.user1_concept_ids[0]

    # 1. Missing Authorization header
    res = client.get(f"/api/v1/graph/concepts/{target_id}/neighborhood")
    assert_safe(res, 401, "Authentication required")

    # 2. Non-Bearer header
    res = client.get(
        f"/api/v1/graph/concepts/{target_id}/neighborhood",
        headers={"Authorization": f"Basic {seed_data.user1.token}"},
    )
    assert_safe(res, 401, "Authentication required")

    # 3. Invalid token
    res = client.get(
        f"/api/v1/graph/concepts/{target_id}/neighborhood",
        headers={"Authorization": "Bearer invalid_token_12345"},
    )
    assert_safe(res, 401, "Authentication required")

    assert factory_calls == 0


@pytest.mark.parametrize(
    "path,query",
    [
        ("not-a-uuid", ""),
        ("123", ""),
        (uuid.uuid4().hex, ""),
        (str(uuid.uuid4()).upper(), ""),
        ("{" + str(uuid.uuid4()) + "}", ""),
        (str(uuid.uuid4()) + "a", ""),
        (str(uuid.uuid4())[:-1], ""),
        (None, "direction=predecessors&" + "a" * 250),
        (None, "unknown=1"),
        (None, "foo=bar"),
        (None, "owner_id=" + str(uuid.uuid4())),
        (None, "owner%5Fid=123"),
        (None, "limit=10"),
        (None, "cursor=v1.abc"),
        (None, "direction=predecessors&direction=successors"),
        (None, "edge_types=prerequisite_of&edge_types=implies"),
        (None, "max_depth=1&max_depth=2"),
        (None, "max_nodes=10&max_nodes=20"),
        (None, "max_edges=10&max_edges=20"),
        (None, "&"),
        (None, "&&"),
        (None, "direction="),
        (None, "direction=invalid"),
        (None, "direction=Predecessors"),
        (None, "direction= predecessors"),
        (None, "direction=predecessors "),
        (None, "direction=both"),
        (None, "edge_types="),
        (None, "edge_types=,prerequisite_of"),
        (None, "edge_types=prerequisite_of,"),
        (None, "edge_types=prerequisite_of,,implies"),
        (None, "edge_types= prerequisite_of"),
        (None, "edge_types=prerequisite_of "),
        (None, "edge_types=prerequisite_of, implies"),
        (None, "edge_types=unknown_type"),
        (None, "edge_types=PREREQUISITE_OF"),
        (None, "edge_types=prerequisite_of,prerequisite_of"),
        (None, "edge_types=prerequisite_of,implies,derived_from,generalizes,analogous_to,applied_in,prerequisite_of"),
        (None, "max_depth="),
        (None, "max_depth=-1"),
        (None, "max_depth=+1"),
        (None, "max_depth=01"),
        (None, "max_depth=00"),
        (None, "max_depth=21"),
        (None, "max_depth=100"),
        (None, "max_depth=abc"),
        (None, "max_depth= 1"),
        (None, "max_depth=1 "),
        (None, "max_depth=１"),
        (None, "max_depth=1%0A"),
        (None, "max_depth=1.5"),
        (None, "max_nodes="),
        (None, "max_nodes=0"),
        (None, "max_nodes=501"),
        (None, "max_nodes=1000"),
        (None, "max_nodes=-1"),
        (None, "max_nodes=+10"),
        (None, "max_nodes=010"),
        (None, "max_nodes=001"),
        (None, "max_nodes=abc"),
        (None, "max_nodes= 10"),
        (None, "max_nodes=10 "),
        (None, "max_nodes=１０"),
        (None, "max_edges="),
        (None, "max_edges=0"),
        (None, "max_edges=2001"),
        (None, "max_edges=10000"),
        (None, "max_edges=-1"),
        (None, "max_edges=+10"),
        (None, "max_edges=0100"),
        (None, "max_edges=abc"),
        (None, "max_edges= 100"),
        (None, "max_edges=100 "),
        (None, "max_edges=１００"),
    ],
)
def test_neighborhood_path_and_query_validation_before_graph_factory(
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

    client, _ = make_neighborhood_client(store, factory_getter=tracked_factory)
    headers = {"Authorization": f"Bearer {seed_data.user1.token}"}

    target_path = path if path is not None else str(seed_data.user1_concept_ids[0])
    url = f"/api/v1/graph/concepts/{target_path}/neighborhood"
    if query:
        url += f"?{query}"

    res = client.get(url, headers=headers)
    assert_safe(res, 400, "Invalid graph request")
    assert factory_calls == 0


def test_neighborhood_absent_and_foreign_concept_indistinguishable(
    store: sessionmaker[Session],
    seed_data: SeedData,
) -> None:
    client, _ = make_neighborhood_client(store)
    headers = {"Authorization": f"Bearer {seed_data.user1.token}"}

    # 1. Non-existent concept UUID
    absent_id = uuid.uuid4()
    res_absent = client.get(
        f"/api/v1/graph/concepts/{absent_id}/neighborhood",
        headers=headers,
    )
    assert_safe(res_absent, 404, "Graph concept not found")

    # 2. Concept UUID owned by User 2
    foreign_id = seed_data.user2_concept_ids[0]
    res_foreign = client.get(
        f"/api/v1/graph/concepts/{foreign_id}/neighborhood",
        headers=headers,
    )
    assert_safe(res_foreign, 404, "Graph concept not found")

    assert res_absent.json() == res_foreign.json()


def test_neighborhood_canonical_request_and_real_traversal(
    store: sessionmaker[Session],
    neighborhood_graph_data: NeighborhoodGraphData,
) -> None:
    client, _ = make_neighborhood_client(store)
    headers = {"Authorization": f"Bearer {neighborhood_graph_data.user1.token}"}

    # 1. Canonical request (defaults: predecessors, prerequisite_of, max_depth=3, max_nodes=100, max_edges=1000)
    c_id = neighborhood_graph_data.node_c
    res = client.get(f"/api/v1/graph/concepts/{c_id}/neighborhood", headers=headers)
    assert_safe(res, 200)
    data = res.json()

    assert set(data.keys()) == {"nodes", "edges", "truncated"}
    assert data["truncated"] is False

    returned_node_ids = {UUID(n["id"]) for n in data["nodes"]}
    assert returned_node_ids == {
        neighborhood_graph_data.node_c,
        neighborhood_graph_data.node_b,
        neighborhood_graph_data.node_a,
    }
    for n in data["nodes"]:
        assert set(n.keys()) == {"id", "title"}

    returned_edges = {
        (UUID(e["source_concept_id"]), UUID(e["target_concept_id"]), e["edge_type"])
        for e in data["edges"]
    }
    assert returned_edges == {
        (neighborhood_graph_data.node_b, neighborhood_graph_data.node_c, "prerequisite_of"),
        (neighborhood_graph_data.node_a, neighborhood_graph_data.node_b, "prerequisite_of"),
    }
    for e in data["edges"]:
        assert set(e.keys()) == {"id", "source_concept_id", "target_concept_id", "edge_type"}

    parsed = GraphTraversalResponse.model_validate_json(res.text)
    assert len(parsed.nodes) == 3
    assert len(parsed.edges) == 2

    # 2. Explicit direction successors
    a_id = neighborhood_graph_data.node_a
    res_succ = client.get(
        f"/api/v1/graph/concepts/{a_id}/neighborhood?direction=successors",
        headers=headers,
    )
    assert_safe(res_succ, 200)
    data_succ = res_succ.json()
    assert {UUID(n["id"]) for n in data_succ["nodes"]} == {
        neighborhood_graph_data.node_a,
        neighborhood_graph_data.node_b,
        neighborhood_graph_data.node_c,
        neighborhood_graph_data.node_d,
    }
    assert {
        (UUID(e["source_concept_id"]), UUID(e["target_concept_id"]), e["edge_type"])
        for e in data_succ["edges"]
    } == {
        (neighborhood_graph_data.node_a, neighborhood_graph_data.node_b, "prerequisite_of"),
        (neighborhood_graph_data.node_b, neighborhood_graph_data.node_c, "prerequisite_of"),
        (neighborhood_graph_data.node_c, neighborhood_graph_data.node_d, "prerequisite_of"),
    }
    assert data_succ["truncated"] is False

    # 3. Explicit edge_types filtering (implies)
    res_implies = client.get(
        f"/api/v1/graph/concepts/{a_id}/neighborhood?direction=successors&edge_types=implies",
        headers=headers,
    )
    assert_safe(res_implies, 200)
    data_implies = res_implies.json()
    assert {UUID(n["id"]) for n in data_implies["nodes"]} == {
        neighborhood_graph_data.node_a,
        neighborhood_graph_data.node_c,
    }
    assert {
        (UUID(e["source_concept_id"]), UUID(e["target_concept_id"]), e["edge_type"])
        for e in data_implies["edges"]
    } == {
        (neighborhood_graph_data.node_a, neighborhood_graph_data.node_c, "implies"),
    }
    assert data_implies["truncated"] is False

    # 4. Multi-type filtering (prerequisite_of,derived_from)
    b_id = neighborhood_graph_data.node_b
    res_multi = client.get(
        f"/api/v1/graph/concepts/{b_id}/neighborhood?direction=successors&edge_types=prerequisite_of,derived_from",
        headers=headers,
    )
    assert_safe(res_multi, 200)
    data_multi = res_multi.json()
    assert {UUID(n["id"]) for n in data_multi["nodes"]} == {
        neighborhood_graph_data.node_b,
        neighborhood_graph_data.node_c,
        neighborhood_graph_data.node_d,
        neighborhood_graph_data.node_e,
    }
    assert {
        (UUID(e["source_concept_id"]), UUID(e["target_concept_id"]), e["edge_type"])
        for e in data_multi["edges"]
    } == {
        (neighborhood_graph_data.node_b, neighborhood_graph_data.node_c, "prerequisite_of"),
        (neighborhood_graph_data.node_b, neighborhood_graph_data.node_e, "derived_from"),
        (neighborhood_graph_data.node_c, neighborhood_graph_data.node_d, "prerequisite_of"),
    }
    assert data_multi["truncated"] is False

    # 5. Depth truncation (max_depth=1)
    res_trunc_depth = client.get(
        f"/api/v1/graph/concepts/{a_id}/neighborhood?direction=successors&max_depth=1",
        headers=headers,
    )
    assert_safe(res_trunc_depth, 200)
    data_trunc_depth = res_trunc_depth.json()
    assert data_trunc_depth["truncated"] is True
    assert {UUID(n["id"]) for n in data_trunc_depth["nodes"]} == {
        neighborhood_graph_data.node_a,
        neighborhood_graph_data.node_b,
    }
    assert len(data_trunc_depth["edges"]) == 1

    # 6. Nodes truncation (max_nodes=2)
    res_trunc_nodes = client.get(
        f"/api/v1/graph/concepts/{a_id}/neighborhood?direction=successors&max_nodes=2",
        headers=headers,
    )
    assert_safe(res_trunc_nodes, 200)
    data_trunc_nodes = res_trunc_nodes.json()
    assert data_trunc_nodes["truncated"] is True
    assert len(data_trunc_nodes["nodes"]) == 2

    # 7. Edge cap admits one edge and reports the omitted successor.
    response = client.get(
        f"/api/v1/graph/concepts/{a_id}/neighborhood?direction=successors&max_edges=1",
        headers=headers,
    )
    assert_safe(response, 200)
    limited = GraphTraversalResponse.model_validate_json(response.text)
    assert limited.truncated is True
    assert len(limited.edges) == 1
    assert limited.edges[0].id == neighborhood_graph_data.edges["ab"]

    # 8. Max depth 0 (start node only)
    res_depth_0 = client.get(
        f"/api/v1/graph/concepts/{a_id}/neighborhood?direction=successors&max_depth=0",
        headers=headers,
    )
    assert_safe(res_depth_0, 200)
    data_depth_0 = res_depth_0.json()
    assert {UUID(n["id"]) for n in data_depth_0["nodes"]} == {neighborhood_graph_data.node_a}
    assert len(data_depth_0["edges"]) == 0
    assert data_depth_0["truncated"] is True


def test_neighborhood_raw_query_cap_precedes_decoding(
    store: sessionmaker[Session],
    seed_data: SeedData,
) -> None:
    factory_calls = 0

    def tracked_factory():
        nonlocal factory_calls
        factory_calls += 1
        return store

    client, _ = make_neighborhood_client(store, factory_getter=tracked_factory)
    concept_id = seed_data.user2_concept_ids[0]
    headers = {"Authorization": f"Bearer {seed_data.user1.token}"}
    path = f"/api/v1/graph/concepts/{concept_id}/neighborhood"
    query = "max_depth=%30"
    # Both requests decode to the same valid parameters; only the raw size differs.
    query += "&" * (256 - len(query))
    assert_safe(client.get(f"{path}?{query}", headers=headers), 404, "Graph concept not found")
    assert_safe(client.get(f"{path}?{query}&", headers=headers), 400, "Invalid graph request")
    assert factory_calls == 1


def test_neighborhood_cleanup_failure_wins_over_absence(
    store: sessionmaker[Session],
    seed_data: SeedData,
) -> None:
    headers = {"Authorization": f"Bearer {seed_data.user1.token}"}

    class FailingCleanupSession:
        def __init__(self, real_session):
            self._real_session = real_session

        def __enter__(self):
            return self._real_session

        def __exit__(self, exc_type, exc_val, exc_tb):
            self._real_session.close()
            raise RuntimeError(CANARY)

    def failing_cleanup_factory():
        return FailingCleanupSession(store())

    client, _ = make_neighborhood_client(
        store, factory_getter=lambda: failing_cleanup_factory
    )

    # Request an absent concept UUID
    res = client.get(f"/api/v1/graph/concepts/{uuid.uuid4()}/neighborhood", headers=headers)
    assert_safe(res, 503, "Graph unavailable")
    assert CANARY not in res.text


@pytest.mark.parametrize("failure_stage", ["factory", "read", "projection"])
def test_neighborhood_only_maps_repository_absence_to_404(
    store: sessionmaker[Session],
    seed_data: SeedData,
    monkeypatch: pytest.MonkeyPatch,
    failure_stage: str,
) -> None:
    def failing_getter():
        raise GraphNotFoundError(CANARY)

    if failure_stage == "read":
        def failing_traverse(self, *args, **kwargs):
            raise RuntimeError(CANARY)

        monkeypatch.setattr(GraphRepository, "traverse", failing_traverse)
    elif failure_stage == "projection":
        traversal = object()
        monkeypatch.setattr(GraphRepository, "traverse", lambda *args, **kwargs: traversal)

        def failing_projection(value):
            assert value is traversal
            raise GraphNotFoundError(CANARY)

        monkeypatch.setattr("saraswati_api.graph_routes.graph_traversal_response", failing_projection)

    client, _ = make_neighborhood_client(
        store, factory_getter=failing_getter if failure_stage == "factory" else None
    )
    response = client.get(
        f"/api/v1/graph/concepts/{seed_data.user1_concept_ids[0]}/neighborhood",
        headers={"Authorization": f"Bearer {seed_data.user1.token}"},
    )
    assert_safe(response, 503, "Graph unavailable")
    assert CANARY not in response.text


def test_neighborhood_fresh_sanitized_503_on_factory_or_session_failure_without_canary(
    store: sessionmaker[Session],
    seed_data: SeedData,
) -> None:
    headers = {"Authorization": f"Bearer {seed_data.user1.token}"}

    # 1. get_session_factory getter raises an exception
    def failing_getter():
        raise RuntimeError(CANARY)

    client1, _ = make_neighborhood_client(store, factory_getter=failing_getter)
    res1 = client1.get(
        f"/api/v1/graph/concepts/{seed_data.user1_concept_ids[0]}/neighborhood",
        headers=headers,
    )
    assert_safe(res1, 503, "Graph unavailable")
    assert CANARY not in res1.text

    # 2. session constructor factory() raises an exception
    def failing_factory():
        raise RuntimeError(CANARY)

    client2, _ = make_neighborhood_client(store, factory_getter=lambda: failing_factory)
    res2 = client2.get(
        f"/api/v1/graph/concepts/{seed_data.user1_concept_ids[0]}/neighborhood",
        headers=headers,
    )
    assert_safe(res2, 503, "Graph unavailable")
    assert CANARY not in res2.text

    # 3. Auth dependency service failure emits 503 Authentication unavailable
    def failing_service():
        raise RuntimeError(CANARY)

    client3, _ = make_neighborhood_client(
        store, principal_dep=build_auth_dependency(failing_service)
    )
    res3 = client3.get(
        f"/api/v1/graph/concepts/{seed_data.user1_concept_ids[0]}/neighborhood",
        headers=headers,
    )
    assert_safe(res3, 503, "Authentication unavailable")
    assert res3.headers.get("retry-after") == "1"
    assert CANARY not in res3.text


def test_neighborhood_openapi_schema_structure_parameters_and_no_422(
    store: sessionmaker[Session],
) -> None:
    _, app = make_neighborhood_client(store)
    schema = app.openapi()

    assert "/api/v1/graph/concepts/{concept_id}/neighborhood" in schema["paths"]

    op = schema["paths"]["/api/v1/graph/concepts/{concept_id}/neighborhood"]["get"]

    # No 422 validation error
    assert "422" not in op["responses"]
    assert "default" in op["responses"]
    assert "200" in op["responses"]
    assert op["responses"]["200"]["content"]["application/json"]["schema"]["$ref"].endswith(
        "GraphTraversalResponse"
    )

    # Error responses reference GraphErrorResponse
    for code in ("400", "401", "404", "503", "default"):
        assert code in op["responses"]
        ref = op["responses"][code]["content"]["application/json"]["schema"]["$ref"]
        assert ref.endswith("GraphErrorResponse")

    # Check path and query parameters documented via openapi_extra
    params = {p["name"]: p for p in op["parameters"]}

    assert "concept_id" in params
    assert params["concept_id"]["in"] == "path"
    assert params["concept_id"]["required"] is True
    assert params["concept_id"]["schema"]["type"] == "string"

    assert "direction" in params
    assert params["direction"]["in"] == "query"
    assert params["direction"]["required"] is False
    assert params["direction"]["schema"]["type"] == "string"
    assert params["direction"]["schema"]["enum"] == ["predecessors", "successors"]
    assert params["direction"]["schema"]["default"] == "predecessors"

    assert "edge_types" in params
    assert params["edge_types"]["in"] == "query"
    assert params["edge_types"]["required"] is False
    assert params["edge_types"]["schema"]["type"] == "string"
    assert params["edge_types"]["schema"]["default"] == "prerequisite_of"

    assert "max_depth" in params
    assert params["max_depth"]["in"] == "query"
    assert params["max_depth"]["required"] is False
    assert params["max_depth"]["schema"]["type"] == "integer"
    assert params["max_depth"]["schema"]["minimum"] == 0
    assert params["max_depth"]["schema"]["maximum"] == 20
    assert params["max_depth"]["schema"]["default"] == 3

    assert "max_nodes" in params
    assert params["max_nodes"]["in"] == "query"
    assert params["max_nodes"]["required"] is False
    assert params["max_nodes"]["schema"]["type"] == "integer"
    assert params["max_nodes"]["schema"]["minimum"] == 1
    assert params["max_nodes"]["schema"]["maximum"] == 500
    assert params["max_nodes"]["schema"]["default"] == 100

    assert "max_edges" in params
    assert params["max_edges"]["in"] == "query"
    assert params["max_edges"]["required"] is False
    assert params["max_edges"]["schema"]["type"] == "integer"
    assert params["max_edges"]["schema"]["minimum"] == 1
    assert params["max_edges"]["schema"]["maximum"] == 2000
    assert params["max_edges"]["schema"]["default"] == 1000

    # Check components
    schemas = schema["components"]["schemas"]
    assert "GraphErrorResponse" in schemas
    assert "GraphTraversalResponse" in schemas
    assert "EdgeSummaryResponse" in schemas
    assert "ConceptSummaryResponse" in schemas
    assert set(schemas["GraphTraversalResponse"]["required"]) == {"nodes", "edges", "truncated"}
