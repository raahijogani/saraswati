"""Tests for Saraswati lesson-plan subgraph read router."""

from __future__ import annotations

from collections.abc import Callable, Iterator
from contextlib import contextmanager
from typing import Any, Final
from uuid import UUID

from fastapi import FastAPI, HTTPException, Request, Response
from fastapi.testclient import TestClient
import pytest
from sqlalchemy.orm import Session, sessionmaker

from saraswati_api.auth.http import parse_bearer_token
from saraswati_api.auth.schemas import AuthPrincipalResponse
from saraswati_api.lesson_plan_routes import (
    LessonPlanErrorResponse,
    LessonPlanSummaryResponse,
    create_lesson_plan_read_router,
)
from saraswati_api.lesson_plan_subgraph_routes import (
    LessonPlanNotFoundErrorResponse,
    LessonPlanSubgraphResponse,
    create_lesson_plan_subgraph_router,
)
from saraswati_db.graph_repository import (
    ConceptSummary,
    EdgeSummary,
    GraphNotFoundError,
    GraphRepository,
    LessonPlanSubgraph,
    LessonPlanSummary,
)
from saraswati_db.models import EdgeType

CANARY: Final[str] = "PRIVATE_SUBGRAPH_CANARY_SECRET_12345"

VALID_TOKEN: Final[str] = "valid_test_token_abcdef123456789012345678901234567890"
OTHER_TOKEN: Final[str] = "other_test_token_abcdef123456789012345678901234567890"

VALID_USER_ID: Final[UUID] = UUID("11111111-1111-1111-1111-111111111111")
OTHER_USER_ID: Final[UUID] = UUID("22222222-2222-2222-2222-222222222222")

VALID_PLAN_ID: Final[UUID] = UUID("aaaaaaaa-aaaa-aaaa-aaaa-aaaaaaaaaaaa")
VALID_TARGET_ID: Final[UUID] = UUID("bbbbbbbb-bbbb-bbbb-bbbb-bbbbbbbbbbbb")
VALID_MEMBER_ID: Final[UUID] = UUID("cccccccc-cccc-cccc-cccc-cccccccccccc")
VALID_EDGE_ID: Final[UUID] = UUID("dddddddd-dddd-dddd-dddd-dddddddddddd")


class FakeSession:
    """Minimal typed fake session tracking lifecycle."""

    def __init__(self) -> None:
        self.closed = False

    def close(self) -> None:
        self.closed = True


class FakeSessionFactory:
    """Deterministic typed session factory for tests."""

    def __init__(self) -> None:
        self.call_count = 0
        self.sessions: list[FakeSession] = []

    @contextmanager
    def __call__(self) -> Iterator[FakeSession]:
        self.call_count += 1
        session = FakeSession()
        self.sessions.append(session)
        try:
            yield session
        finally:
            session.close()


def make_principal_dependency(
    principals_by_token: dict[str, AuthPrincipalResponse] | None = None,
) -> Callable[[Request], AuthPrincipalResponse]:
    """Create a deterministic principal dependency with standard bearer validation."""
    token_map = principals_by_token if principals_by_token is not None else {
        VALID_TOKEN: AuthPrincipalResponse(user_id=VALID_USER_ID, username="learner1"),
        OTHER_TOKEN: AuthPrincipalResponse(user_id=OTHER_USER_ID, username="learner2"),
    }

    def require_principal(request: Request) -> AuthPrincipalResponse:
        token = parse_bearer_token(request)
        principal = token_map.get(token)
        if principal is None:
            raise HTTPException(
                status_code=401,
                detail="Authentication required",
                headers={
                    "WWW-Authenticate": "Bearer",
                    "Cache-Control": "no-store",
                    "Pragma": "no-cache",
                },
            )
        return principal

    return require_principal


def make_valid_subgraph(
    plan_id: UUID = VALID_PLAN_ID,
    target_id: UUID = VALID_TARGET_ID,
    member_id: UUID = VALID_MEMBER_ID,
    edge_id: UUID = VALID_EDGE_ID,
    truncated: bool = False,
    max_nodes: int = 100,
    max_edges: int = 200,
) -> LessonPlanSubgraph:
    """Build a valid repository LessonPlanSubgraph projection respecting limits."""
    nodes = [ConceptSummary(id=target_id, title="Target Concept")]
    if max_nodes > 1:
        nodes.append(ConceptSummary(id=member_id, title="Prerequisite Concept"))

    edges = []
    if max_nodes > 1 and max_edges >= 1:
        edges.append(
            EdgeSummary(
                id=edge_id,
                source_concept_id=member_id,
                target_concept_id=target_id,
                edge_type=EdgeType.PREREQUISITE_OF,
            )
        )

    return LessonPlanSubgraph(
        plan=LessonPlanSummary(
            id=plan_id,
            title="Test Curriculum Plan",
            target_concept_id=target_id,
        ),
        nodes=tuple(nodes),
        edges=tuple(edges),
        truncated=truncated,
    )


def assert_safe(response: Response, status_code: int, detail: str | None = None) -> None:
    """Assert standard security headers, canary absence, and optional error detail."""
    assert response.status_code == status_code
    assert response.headers.get("cache-control") == "no-store"
    assert response.headers.get("pragma") == "no-cache"
    assert "set-cookie" not in response.headers
    assert CANARY not in response.text
    if detail is not None:
        assert response.json() == {"detail": detail}
    if status_code == 401:
        assert response.headers.get("www-authenticate") == "Bearer"


def create_test_client(
    factory: FakeSessionFactory | None = None,
    *,
    principal_dep: Callable[[Request], AuthPrincipalResponse] | None = None,
    factory_getter: Callable[[], sessionmaker[Session]] | None = None,
) -> tuple[TestClient, FakeSessionFactory]:
    """Assemble an isolated FastAPI test app with the subgraph router."""
    active_factory = factory or FakeSessionFactory()
    p_dep = principal_dep or make_principal_dependency()
    f_getter = factory_getter or (lambda: active_factory)  # type: ignore[return-value]

    router = create_lesson_plan_subgraph_router(
        require_principal=p_dep,
        get_session_factory=f_getter,
    )
    app = FastAPI()
    app.include_router(router)
    return TestClient(app, client=("127.0.0.1", 50000)), active_factory


# -----------------------------------------------------------------------------
# Router Configuration Validation Tests
# -----------------------------------------------------------------------------


def test_router_construction_validation() -> None:
    """Validates constructor checks for callable arguments with fixed config error."""
    def dummy_principal(request: Request) -> AuthPrincipalResponse:
        return AuthPrincipalResponse(user_id=VALID_USER_ID, username="dummy")

    def dummy_factory() -> sessionmaker[Session]:
        return FakeSessionFactory()  # type: ignore[return-value]

    with pytest.raises(ValueError, match="Invalid lesson-plan router configuration"):
        create_lesson_plan_subgraph_router(
            require_principal="not-callable",  # type: ignore[arg-type]
            get_session_factory=dummy_factory,
        )

    with pytest.raises(ValueError, match="Invalid lesson-plan router configuration"):
        create_lesson_plan_subgraph_router(
            require_principal=dummy_principal,
            get_session_factory="not-callable",  # type: ignore[arg-type]
        )

    def fail_principal(request: Request) -> AuthPrincipalResponse:
        pytest.fail("require_principal was invoked at construction")

    def fail_factory() -> sessionmaker[Session]:
        pytest.fail("get_session_factory was invoked at construction")

    router = create_lesson_plan_subgraph_router(
        require_principal=fail_principal,
        get_session_factory=fail_factory,
    )
    assert router is not None


# -----------------------------------------------------------------------------
# OpenAPI Schema & Route Isolation Tests
# -----------------------------------------------------------------------------


def test_openapi_schema_structure_parameters_and_no_422() -> None:
    """Verify OpenAPI documentation, parameter specs, schema refs, and absence of 422."""
    factory = FakeSessionFactory()
    router = create_lesson_plan_subgraph_router(
        require_principal=make_principal_dependency(),
        get_session_factory=lambda: factory,  # type: ignore[return-value]
    )
    app = FastAPI()
    app.include_router(router)
    schema = app.openapi()

    exact_path = "/api/v1/lesson-plans/{plan_id}/subgraph"
    assert list(schema["paths"].keys()) == [exact_path]
    assert list(schema["paths"][exact_path].keys()) == ["get"]

    get_op = schema["paths"][exact_path]["get"]
    assert get_op["tags"] == ["lesson-plans"]
    assert "deterministic bounded induced view" in get_op["description"].lower()

    # Verify no 422 validation response
    assert "422" not in get_op["responses"]
    assert "200" in get_op["responses"]
    assert "default" in get_op["responses"]

    # Verify response schema references
    for code in ("400", "401", "503", "default"):
        assert code in get_op["responses"]
        ref = get_op["responses"][code]["content"]["application/json"]["schema"]["$ref"]
        assert ref.endswith("LessonPlanErrorResponse")

    assert "404" in get_op["responses"]
    ref_404 = get_op["responses"]["404"]["content"]["application/json"]["schema"]["$ref"]
    assert ref_404.endswith("LessonPlanNotFoundErrorResponse")

    ref_200 = get_op["responses"]["200"]["content"]["application/json"]["schema"]["$ref"]
    assert ref_200.endswith("LessonPlanSubgraphResponse")

    # Parameters documented without duplicates
    params = {p["name"]: p for p in get_op["parameters"]}
    assert set(params.keys()) == {"plan_id", "max_nodes", "max_edges"}

    assert params["plan_id"]["in"] == "path"
    assert params["plan_id"]["required"] is True
    assert params["plan_id"]["schema"]["type"] == "string"

    assert params["max_nodes"]["in"] == "query"
    assert params["max_nodes"]["required"] is False
    assert params["max_nodes"]["schema"]["type"] == "integer"
    assert params["max_nodes"]["schema"]["minimum"] == 1
    assert params["max_nodes"]["schema"]["maximum"] == 500
    assert params["max_nodes"]["schema"]["default"] == 100

    assert params["max_edges"]["in"] == "query"
    assert params["max_edges"]["required"] is False
    assert params["max_edges"]["schema"]["type"] == "integer"
    assert params["max_edges"]["schema"]["minimum"] == 1
    assert params["max_edges"]["schema"]["maximum"] == 2000
    assert params["max_edges"]["schema"]["default"] == 200

    schemas = schema["components"]["schemas"]
    assert "LessonPlanSubgraphResponse" in schemas
    assert "LessonPlanNotFoundErrorResponse" in schemas
    assert "LessonPlanSummaryResponse" in schemas
    assert "ConceptSummaryResponse" in schemas
    assert "EdgeSummaryResponse" in schemas
    assert "LessonPlanErrorResponse" in schemas

    assert set(schemas["LessonPlanSubgraphResponse"]["properties"].keys()) == {
        "plan",
        "nodes",
        "edges",
        "truncated",
    }
    assert set(schemas["LessonPlanSubgraphResponse"]["required"]) == {
        "plan",
        "nodes",
        "edges",
        "truncated",
    }


def test_openapi_isolation_from_catalog_routes() -> None:
    """Ensure catalog router and subgraph router do not leak into each other."""
    factory = FakeSessionFactory()
    cat_router = create_lesson_plan_read_router(
        require_principal=make_principal_dependency(),
        get_session_factory=lambda: factory,  # type: ignore[return-value]
    )
    cat_app = FastAPI()
    cat_app.include_router(cat_router)
    cat_schema = cat_app.openapi()
    assert list(cat_schema["paths"].keys()) == ["/api/v1/lesson-plans"]
    assert "/api/v1/lesson-plans/{plan_id}/subgraph" not in cat_schema["paths"]

    sub_router = create_lesson_plan_subgraph_router(
        require_principal=make_principal_dependency(),
        get_session_factory=lambda: factory,  # type: ignore[return-value]
    )
    sub_app = FastAPI()
    sub_app.include_router(sub_router)
    sub_schema = sub_app.openapi()
    assert list(sub_schema["paths"].keys()) == ["/api/v1/lesson-plans/{plan_id}/subgraph"]
    assert "/api/v1/lesson-plans" not in sub_schema["paths"]


# -----------------------------------------------------------------------------
# Authorization Tests
# -----------------------------------------------------------------------------


def test_authorization_and_no_reader_invocation() -> None:
    """Ensure missing/invalid authentication rejects early without opening reader."""
    client, factory = create_test_client()

    # 1. Missing Authorization header
    res_no_auth = client.get(f"/api/v1/lesson-plans/{VALID_PLAN_ID}/subgraph")
    assert_safe(res_no_auth, 401, "Authentication required")
    assert factory.call_count == 0

    # 2. Invalid bearer token
    res_bad_token = client.get(
        f"/api/v1/lesson-plans/{VALID_PLAN_ID}/subgraph",
        headers={"Authorization": "Bearer bad_unknown_token_123456789012345678901234567890"},
    )
    assert_safe(res_bad_token, 401, "Authentication required")
    assert factory.call_count == 0

    # 3. Bad authorization scheme
    res_bad_scheme = client.get(
        f"/api/v1/lesson-plans/{VALID_PLAN_ID}/subgraph",
        headers={"Authorization": "Basic dXNlcjpwYXNz"},
    )
    assert_safe(res_bad_scheme, 401, "Authentication required")
    assert factory.call_count == 0

    # 4. Auth precedes path and query validation: malformed path still yields 401
    res_unauth_bad_path = client.get("/api/v1/lesson-plans/not-a-uuid/subgraph?max_nodes=0")
    assert_safe(res_unauth_bad_path, 401, "Authentication required")
    assert factory.call_count == 0


# -----------------------------------------------------------------------------
# Path and Query Validation Tests
# -----------------------------------------------------------------------------


def test_path_uuid_validation_precedes_reader() -> None:
    """Verify manual canonical lowercase hyphenated UUID requirement."""
    client, factory = create_test_client()
    headers = {"Authorization": f"Bearer {VALID_TOKEN}"}

    valid_uuid_str = str(VALID_PLAN_ID)

    malformed_paths = (
        "not-a-uuid",
        "12345",
        valid_uuid_str[:35],  # 35 chars
        valid_uuid_str + "1",  # 37 chars
        valid_uuid_str.upper(),  # Uppercase hex
        valid_uuid_str[:8].upper() + valid_uuid_str[8:],  # Mixed case
        valid_uuid_str.replace("-", ""),  # 32-char hex without hyphens
        "{" + valid_uuid_str + "}",  # Braces
        "urn:uuid:" + valid_uuid_str,  # URN prefix
    )

    for bad_path in malformed_paths:
        res = client.get(f"/api/v1/lesson-plans/{bad_path}/subgraph", headers=headers)
        assert_safe(res, 400, "Invalid lesson-plan request")
        assert factory.call_count == 0


def test_query_validation_precedes_reader() -> None:
    """Verify query key restrictions, single occurrence, decimal formatting, and bounds."""
    client, factory = create_test_client()
    headers = {"Authorization": f"Bearer {VALID_TOKEN}"}
    base = f"/api/v1/lesson-plans/{VALID_PLAN_ID}/subgraph"

    invalid_queries = (
        # Catalog / unknown query keys
        "limit=10",
        "cursor=abc",
        "unknown=1",
        "direction=predecessors",
        # Owner override attempts
        "owner_id=10",
        "owner%5Fid=10",
        "user_id=10",
        "owner=1",
        # Duplicate keys (raw and percent-encoded)
        "max_nodes=10&max_nodes=20",
        "%6Dax_nodes=10&max_nodes=20",
        "max_nodes=10&%6Dax_nodes=20",
        "max_edges=10&max_edges=20",
        "%6Dax_edges=10&max_edges=20",
        # Extra keys combined with valid keys
        "max_nodes=10&extra=1",
        "max_edges=20&foo=bar",
        # Empty values
        "max_nodes=",
        "max_edges=",
        # Non-decimal / malformed digits
        "max_nodes=0",
        "max_nodes=-1",
        "max_nodes=+1",
        "max_nodes=%2B1",
        "max_nodes=01",
        "max_nodes=1.0",
        "max_nodes=abc",
        "max_nodes=１０",
        "max_nodes=10%20",
        "max_edges=0",
        "max_edges=-5",
        "max_edges=+100",
        "max_edges=020",
        "max_edges=2.5",
        # Out of bounds
        "max_nodes=501",
        "max_nodes=1000",
        "max_nodes=10000",
        "max_edges=2001",
        "max_edges=5000",
        "max_edges=10000",
        # Nonempty raw query parsing no values
        "&&",
        "&",
    )

    for q in invalid_queries:
        res = client.get(f"{base}?{q}", headers=headers)
        assert_safe(res, 400, "Invalid lesson-plan request")
        assert factory.call_count == 0


def test_query_cap_boundary_at_256_bytes(monkeypatch: pytest.MonkeyPatch) -> None:
    """Verify raw query string cap of 256 bytes with trailing separators and boundary."""
    client, factory = create_test_client()
    headers = {"Authorization": f"Bearer {VALID_TOKEN}"}
    base = f"/api/v1/lesson-plans/{VALID_PLAN_ID}/subgraph"

    def mock_get_subgraph(self: Any, plan_id: UUID, *, max_nodes: int = 100, max_edges: int = 200) -> LessonPlanSubgraph:
        assert plan_id == VALID_PLAN_ID
        assert max_nodes == 1
        assert max_edges == 200
        return make_valid_subgraph(max_nodes=max_nodes, max_edges=max_edges)

    monkeypatch.setattr(GraphRepository, "get_lesson_plan_subgraph", mock_get_subgraph)

    # Exactly 256 bytes raw query string length
    boundary_256 = "max_nodes=1" + "&" * (256 - len("max_nodes=1"))
    assert len(boundary_256.encode("ascii")) == 256

    res_allowed = client.get(f"{base}?{boundary_256}", headers=headers)
    assert_safe(res_allowed, 200)
    assert factory.call_count == 1

    # Exactly 257 bytes raw query string length (rejected before parsing or opening reader)
    boundary_257 = boundary_256 + "&"
    assert len(boundary_257.encode("ascii")) == 257

    res_rejected = client.get(f"{base}?{boundary_257}", headers=headers)
    assert_safe(res_rejected, 400, "Invalid lesson-plan request")
    assert factory.call_count == 1


# -----------------------------------------------------------------------------
# Parameter Mapping, Defaults, and Success Response Tests
# -----------------------------------------------------------------------------


def test_defaults_and_explicit_values_passed_to_repository(monkeypatch: pytest.MonkeyPatch) -> None:
    """Verify default (100, 200) and explicit query parameters passed to repository."""
    client, factory = create_test_client()
    headers = {"Authorization": f"Bearer {VALID_TOKEN}"}
    base = f"/api/v1/lesson-plans/{VALID_PLAN_ID}/subgraph"

    recorded_calls: list[tuple[UUID, int, int]] = []

    def mock_get_subgraph(self: Any, plan_id: UUID, *, max_nodes: int = 100, max_edges: int = 200) -> LessonPlanSubgraph:
        recorded_calls.append((plan_id, max_nodes, max_edges))
        return make_valid_subgraph(plan_id=plan_id, max_nodes=max_nodes, max_edges=max_edges)

    monkeypatch.setattr(GraphRepository, "get_lesson_plan_subgraph", mock_get_subgraph)

    # 1. Defaults when no query string is provided
    res_default = client.get(base, headers=headers)
    assert_safe(res_default, 200)
    assert recorded_calls[-1] == (VALID_PLAN_ID, 100, 200)

    # 2. Explicit values
    res_explicit = client.get(f"{base}?max_nodes=42&max_edges=84", headers=headers)
    assert_safe(res_explicit, 200)
    assert recorded_calls[-1] == (VALID_PLAN_ID, 42, 84)

    # 3. Minimum boundary (1, 1)
    res_min = client.get(f"{base}?max_nodes=1&max_edges=1", headers=headers)
    assert_safe(res_min, 200)
    assert recorded_calls[-1] == (VALID_PLAN_ID, 1, 1)

    # 4. Maximum boundary (500, 2000)
    res_max = client.get(f"{base}?max_nodes=500&max_edges=2000", headers=headers)
    assert_safe(res_max, 200)
    assert recorded_calls[-1] == (VALID_PLAN_ID, 500, 2000)

    assert factory.call_count == 4


def test_no_store_and_exact_success_fields_from_public_dtos(monkeypatch: pytest.MonkeyPatch) -> None:
    """Verify response mapping into strict LessonPlanSubgraphResponse with no-store headers."""
    client, _ = create_test_client()
    headers = {"Authorization": f"Bearer {VALID_TOKEN}"}
    base = f"/api/v1/lesson-plans/{VALID_PLAN_ID}/subgraph"

    expected_subgraph = make_valid_subgraph(truncated=True)

    def mock_get_subgraph(self: Any, plan_id: UUID, *, max_nodes: int = 100, max_edges: int = 200) -> LessonPlanSubgraph:
        return expected_subgraph

    monkeypatch.setattr(GraphRepository, "get_lesson_plan_subgraph", mock_get_subgraph)

    res = client.get(base, headers=headers)
    assert_safe(res, 200)

    body = res.json()
    assert set(body.keys()) == {"plan", "nodes", "edges", "truncated"}

    assert set(body["plan"].keys()) == {"id", "title", "target_concept_id"}
    assert body["plan"]["id"] == str(VALID_PLAN_ID)
    assert body["plan"]["title"] == "Test Curriculum Plan"
    assert body["plan"]["target_concept_id"] == str(VALID_TARGET_ID)

    assert len(body["nodes"]) == 2
    assert body["nodes"][0] == {"id": str(VALID_TARGET_ID), "title": "Target Concept"}
    assert body["nodes"][1] == {"id": str(VALID_MEMBER_ID), "title": "Prerequisite Concept"}

    assert len(body["edges"]) == 1
    assert body["edges"][0] == {
        "id": str(VALID_EDGE_ID),
        "source_concept_id": str(VALID_MEMBER_ID),
        "target_concept_id": str(VALID_TARGET_ID),
        "edge_type": "prerequisite_of",
    }

    assert body["truncated"] is True


def test_actual_owner_passed_from_dependency(monkeypatch: pytest.MonkeyPatch) -> None:
    """Verify owner_id passed to GraphRepository is obtained strictly from principal."""
    client, _ = create_test_client()
    base = f"/api/v1/lesson-plans/{VALID_PLAN_ID}/subgraph"

    recorded_owners: list[UUID] = []

    def mock_init(self: Any, session: Session, owner_id: UUID) -> None:
        recorded_owners.append(owner_id)
        self.session = session
        self.owner_id = owner_id

    def mock_get_subgraph(self: Any, plan_id: UUID, *, max_nodes: int = 100, max_edges: int = 200) -> LessonPlanSubgraph:
        return make_valid_subgraph(plan_id=plan_id)

    monkeypatch.setattr(GraphRepository, "__init__", mock_init)
    monkeypatch.setattr(GraphRepository, "get_lesson_plan_subgraph", mock_get_subgraph)

    # Request as User 1
    res1 = client.get(base, headers={"Authorization": f"Bearer {VALID_TOKEN}"})
    assert_safe(res1, 200)
    assert recorded_owners[-1] == VALID_USER_ID

    # Request as User 2
    res2 = client.get(base, headers={"Authorization": f"Bearer {OTHER_TOKEN}"})
    assert_safe(res2, 200)
    assert recorded_owners[-1] == OTHER_USER_ID


# -----------------------------------------------------------------------------
# Error Handling: 404 and 503 Tests
# -----------------------------------------------------------------------------


def test_same_fixed_404_for_mocked_absent_and_foreign(monkeypatch: pytest.MonkeyPatch) -> None:
    """Verify GraphNotFoundError raised by get_lesson_plan_subgraph translates to fixed 404."""
    client, factory = create_test_client()
    headers = {"Authorization": f"Bearer {VALID_TOKEN}"}
    base = f"/api/v1/lesson-plans/{VALID_PLAN_ID}/subgraph"

    # 1. Standard absent/foreign error
    def mock_not_found(self: Any, plan_id: UUID, **kwargs: Any) -> LessonPlanSubgraph:
        raise GraphNotFoundError("Lesson plan not found")

    monkeypatch.setattr(GraphRepository, "get_lesson_plan_subgraph", mock_not_found)
    res1 = client.get(base, headers=headers)
    assert_safe(res1, 404, "Lesson plan not found")
    assert factory.sessions[-1].closed is True

    # 2. Indistinguishable for foreign owner or different message
    def mock_foreign_not_found(self: Any, plan_id: UUID, **kwargs: Any) -> LessonPlanSubgraph:
        raise GraphNotFoundError("Foreign plan secret internal details")

    monkeypatch.setattr(GraphRepository, "get_lesson_plan_subgraph", mock_foreign_not_found)
    res2 = client.get(base, headers=headers)
    assert_safe(res2, 404, "Lesson plan not found")
    assert factory.sessions[-1].closed is True


def test_neutral_503_on_canary_failures(monkeypatch: pytest.MonkeyPatch) -> None:
    """Verify factory, enter, exit, and read exceptions yield 503 without leaking canary."""
    headers = {"Authorization": f"Bearer {VALID_TOKEN}"}
    base = f"/api/v1/lesson-plans/{VALID_PLAN_ID}/subgraph"

    # 1. Factory getter failure
    def failing_factory_getter() -> sessionmaker[Session]:
        raise RuntimeError(f"Factory failure: {CANARY}")

    client_factory, _ = create_test_client(factory_getter=failing_factory_getter)
    res_factory = client_factory.get(base, headers=headers)
    assert_safe(res_factory, 503, "Lesson plans unavailable")

    # 2. Factory getter raises GraphNotFoundError outside method -> 503, not 404
    def not_found_factory_getter() -> sessionmaker[Session]:
        raise GraphNotFoundError(f"Factory not found: {CANARY}")

    client_fnf, _ = create_test_client(factory_getter=not_found_factory_getter)
    res_fnf = client_fnf.get(base, headers=headers)
    assert_safe(res_fnf, 503, "Lesson plans unavailable")

    # 3. Session enter failure
    class FailingEnterContext:
        def __enter__(self) -> Session:
            raise RuntimeError(f"Session enter failure: {CANARY}")

        def __exit__(self, exc_type: Any, exc_val: Any, exc_tb: Any) -> bool:
            return False

    client_enter, _ = create_test_client(factory_getter=lambda: FailingEnterContext)  # type: ignore[return-value]
    res_enter = client_enter.get(base, headers=headers)
    assert_safe(res_enter, 503, "Lesson plans unavailable")

    # 4. Session enter raises GraphNotFoundError outside method -> 503, not 404
    class NotFoundEnterContext:
        def __enter__(self) -> Session:
            raise GraphNotFoundError(f"Enter not found: {CANARY}")

        def __exit__(self, exc_type: Any, exc_val: Any, exc_tb: Any) -> bool:
            return False

    client_enter_nf, _ = create_test_client(factory_getter=lambda: NotFoundEnterContext)  # type: ignore[return-value]
    res_enter_nf = client_enter_nf.get(base, headers=headers)
    assert_safe(res_enter_nf, 503, "Lesson plans unavailable")

    # 5. GraphRepository __init__ failure
    def failing_repo_init(self: Any, session: Session, owner_id: UUID) -> None:
        raise RuntimeError(f"Repo constructor failure: {CANARY}")

    monkeypatch.setattr(GraphRepository, "__init__", failing_repo_init)
    client_init, _ = create_test_client()
    res_init = client_init.get(base, headers=headers)
    assert_safe(res_init, 503, "Lesson plans unavailable")

    # 6. Read failure (generic exception, not GraphNotFoundError)
    monkeypatch.undo()

    def failing_read(self: Any, plan_id: UUID, **kwargs: Any) -> LessonPlanSubgraph:
        raise RuntimeError(f"Database query failure: {CANARY}")

    monkeypatch.setattr(GraphRepository, "get_lesson_plan_subgraph", failing_read)
    client_read, _ = create_test_client()
    res_read = client_read.get(base, headers=headers)
    assert_safe(res_read, 503, "Lesson plans unavailable")

    # 7. Session exit failure on successful read
    @contextmanager
    def failing_exit_session() -> Iterator[FakeSession]:
        session = FakeSession()
        try:
            yield session
        finally:
            session.close()
            raise RuntimeError(f"Session exit failure: {CANARY}")

    monkeypatch.setattr(GraphRepository, "get_lesson_plan_subgraph", lambda self, plan_id, **kw: make_valid_subgraph())
    client_exit, _ = create_test_client(factory_getter=lambda: failing_exit_session)  # type: ignore[return-value]
    res_exit = client_exit.get(base, headers=headers)
    assert_safe(res_exit, 503, "Lesson plans unavailable")

    # 8. Session exit failure even when read raised GraphNotFoundError -> must yield 503, NOT 404
    monkeypatch.setattr(GraphRepository, "get_lesson_plan_subgraph", lambda self, plan_id, **kw: (_ for _ in ()).throw(GraphNotFoundError(CANARY)))
    client_exit_nf, _ = create_test_client(factory_getter=lambda: failing_exit_session)  # type: ignore[return-value]
    res_exit_nf = client_exit_nf.get(base, headers=headers)
    assert_safe(res_exit_nf, 503, "Lesson plans unavailable")


def test_neutral_503_on_malformed_repository_results(monkeypatch: pytest.MonkeyPatch) -> None:
    """Verify malformed repository returns yield 503 instead of 404 or unhandled errors."""
    client, _ = create_test_client()
    headers = {"Authorization": f"Bearer {VALID_TOKEN}"}
    base = f"/api/v1/lesson-plans/{VALID_PLAN_ID}/subgraph"

    bad_results: list[Any] = [
        # None alone must not be used as absence sentinel (yields 503, not 404)
        None,
        # Plan id mismatch
        LessonPlanSubgraph(
            plan=LessonPlanSummary(id=UUID(int=999), title="Mismatch", target_concept_id=VALID_TARGET_ID),
            nodes=(ConceptSummary(id=VALID_TARGET_ID, title="Target"),),
            edges=(),
            truncated=False,
        ),
        # Target concept not at nodes[0]
        LessonPlanSubgraph(
            plan=LessonPlanSummary(id=VALID_PLAN_ID, title="Target misplaced", target_concept_id=VALID_TARGET_ID),
            nodes=(
                ConceptSummary(id=VALID_MEMBER_ID, title="Not Target"),
                ConceptSummary(id=VALID_TARGET_ID, title="Target"),
            ),
            edges=(),
            truncated=False,
        ),
        # Empty nodes sequence
        LessonPlanSubgraph(
            plan=LessonPlanSummary(id=VALID_PLAN_ID, title="Empty nodes", target_concept_id=VALID_TARGET_ID),
            nodes=(),
            edges=(),
            truncated=False,
        ),
        # Nodes count exceeds requested max_nodes
        LessonPlanSubgraph(
            plan=LessonPlanSummary(id=VALID_PLAN_ID, title="Too many nodes", target_concept_id=VALID_TARGET_ID),
            nodes=(
                ConceptSummary(id=VALID_TARGET_ID, title="Target"),
                ConceptSummary(id=VALID_MEMBER_ID, title="Member 1"),
                ConceptSummary(id=UUID(int=123), title="Member 2"),
            ),
            edges=(),
            truncated=False,
        ),
        # Duplicate node IDs
        LessonPlanSubgraph(
            plan=LessonPlanSummary(id=VALID_PLAN_ID, title="Duplicate nodes", target_concept_id=VALID_TARGET_ID),
            nodes=(
                ConceptSummary(id=VALID_TARGET_ID, title="Target"),
                ConceptSummary(id=VALID_TARGET_ID, title="Duplicate Target"),
            ),
            edges=(),
            truncated=False,
        ),
        # Duplicate edge IDs
        LessonPlanSubgraph(
            plan=LessonPlanSummary(id=VALID_PLAN_ID, title="Duplicate edges", target_concept_id=VALID_TARGET_ID),
            nodes=(
                ConceptSummary(id=VALID_TARGET_ID, title="Target"),
                ConceptSummary(id=VALID_MEMBER_ID, title="Member"),
            ),
            edges=(
                EdgeSummary(id=VALID_EDGE_ID, source_concept_id=VALID_TARGET_ID, target_concept_id=VALID_MEMBER_ID, edge_type=EdgeType.PREREQUISITE_OF),
                EdgeSummary(id=VALID_EDGE_ID, source_concept_id=VALID_MEMBER_ID, target_concept_id=VALID_TARGET_ID, edge_type=EdgeType.PREREQUISITE_OF),
            ),
            truncated=False,
        ),
        # Edge escapes returned nodes (source concept not in nodes)
        LessonPlanSubgraph(
            plan=LessonPlanSummary(id=VALID_PLAN_ID, title="Escaping edge", target_concept_id=VALID_TARGET_ID),
            nodes=(
                ConceptSummary(id=VALID_TARGET_ID, title="Target"),
            ),
            edges=(
                EdgeSummary(id=VALID_EDGE_ID, source_concept_id=VALID_MEMBER_ID, target_concept_id=VALID_TARGET_ID, edge_type=EdgeType.PREREQUISITE_OF),
            ),
            truncated=False,
        ),
        # Non-boolean truncated flag
        LessonPlanSubgraph(
            plan=LessonPlanSummary(id=VALID_PLAN_ID, title="Int truncated", target_concept_id=VALID_TARGET_ID),
            nodes=(
                ConceptSummary(id=VALID_TARGET_ID, title="Target"),
            ),
            edges=(),
            truncated=1,  # type: ignore[arg-type]
        ),
    ]

    for bad in bad_results:
        monkeypatch.setattr(GraphRepository, "get_lesson_plan_subgraph", lambda self, plan_id, **kw: bad)
        # When testing nodes count exceeding requested max_nodes, use max_nodes=2
        url = f"{base}?max_nodes=2" if getattr(bad, "plan", None) and bad.plan.title == "Too many nodes" else base
        res = client.get(url, headers=headers)
        assert_safe(res, 503, "Lesson plans unavailable")
