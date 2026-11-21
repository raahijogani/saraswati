"""Integration tests for mounted graph concept routes in Saraswati application."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from typing import Final
import uuid
from uuid import UUID

from fastapi.testclient import TestClient
from pydantic import SecretStr
import pytest
from sqlalchemy import text
from sqlalchemy.orm import Session, sessionmaker

from saraswati_api.auth.config import AuthSettings
from saraswati_api.auth.database import create_auth_engine, create_auth_session_factory
from saraswati_api.auth.security import generate_session_token, hash_password, session_token_digest
from saraswati_api.main import create_app
from saraswati_db.auth_models import (
    AuthBootstrapState,
    AuthCredential,
    AuthSession,
)
from saraswati_db.auth_rate_models import AuthRateLimitBucket
from saraswati_db.auth_repository import AuthRepository
from saraswati_db.graph_repository import GraphRepository
from saraswati_db.models import Base, Concept, ConceptEdge, EdgeType, LearnerState, User

BOOTSTRAP_TOKEN: Final[str] = "B" * 43
TEST_PASSWORD: Final[str] = "IntegrationTestPassword!42"

TABLES = [
    User.__table__,
    Concept.__table__,
    LearnerState.__table__,
    AuthCredential.__table__,
    AuthSession.__table__,
    AuthBootstrapState.__table__,
    AuthRateLimitBucket.__table__,
]


@pytest.fixture
def auth_graph_db_fixture():
    """Independent private PostgreSQL schema fixture for mounted graph routes."""
    engine = create_auth_engine()
    schema = "test_graph_app_" + uuid.uuid4().hex
    schema_created = False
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
        schema_created = True
        scoped = engine.execution_options(schema_translate_map={None: schema})
        Base.metadata.create_all(scoped, tables=TABLES + [ConceptEdge.__table__])
        factory = create_auth_session_factory(scoped)
        with factory.begin() as session:
            session.add(AuthBootstrapState(id=1, completed_at=None))
        yield factory
    finally:
        try:
            if schema_created:
                with engine.begin() as connection:
                    connection.execute(text(f'DROP SCHEMA IF EXISTS "{schema}" CASCADE'))
        finally:
            engine.dispose()


def test_graph_routes_present_before_lifespan_and_openapi_schema_export() -> None:
    """Graph routes are mounted before lifespan and exportable without DB connection."""
    app = create_app()
    assert app.state.auth_runtime is None
    assert callable(app.state.auth_principal_dependency)

    # Schema export succeeds completely offline without database connection
    schema = app.openapi()
    paths = schema.get("paths", {})
    assert "/api/v1/graph/concepts" in paths
    assert "/api/v1/graph/concepts/{concept_id}" in paths
    assert "/api/v1/graph/concepts/{concept_id}/neighborhood" in paths
    assert "/api/v1/graph/concepts/{concept_id}/learner" in paths

    # Verify advertised error/content structures and parameters for list endpoint
    list_op = paths["/api/v1/graph/concepts"]["get"]
    assert "200" in list_op["responses"]
    assert "400" in list_op["responses"]
    assert "401" in list_op["responses"]
    assert "404" in list_op["responses"]
    assert "503" in list_op["responses"]
    param_names = [p["name"] for p in list_op.get("parameters", [])]
    assert "limit" in param_names
    assert "cursor" in param_names

    # Verify advertised error/content structures and parameters for detail endpoint
    detail_op = paths["/api/v1/graph/concepts/{concept_id}"]["get"]
    assert "200" in detail_op["responses"]
    assert "400" in detail_op["responses"]
    assert "401" in detail_op["responses"]
    assert "404" in detail_op["responses"]
    assert "503" in detail_op["responses"]
    path_param_names = [p["name"] for p in detail_op.get("parameters", [])]
    assert "concept_id" in path_param_names

    # Verify advertised error/content structures and parameters for neighborhood endpoint
    neighborhood_op = paths["/api/v1/graph/concepts/{concept_id}/neighborhood"]["get"]
    assert "200" in neighborhood_op["responses"]
    assert "400" in neighborhood_op["responses"]
    assert "401" in neighborhood_op["responses"]
    assert "404" in neighborhood_op["responses"]
    assert "503" in neighborhood_op["responses"]
    assert "default" in neighborhood_op["responses"]
    assert "422" not in neighborhood_op["responses"]
    assert (
        neighborhood_op["responses"]["200"]["content"]["application/json"]["schema"]["$ref"]
        == "#/components/schemas/GraphTraversalResponse"
    )

    neigh_params = {p["name"]: p for p in neighborhood_op.get("parameters", [])}
    assert "concept_id" in neigh_params
    assert neigh_params["concept_id"]["in"] == "path"
    assert neigh_params["concept_id"]["required"] is True

    assert "direction" in neigh_params
    assert neigh_params["direction"]["in"] == "query"
    assert neigh_params["direction"]["required"] is False
    assert neigh_params["direction"]["schema"]["default"] == "predecessors"
    assert neigh_params["direction"]["schema"]["enum"] == ["predecessors", "successors"]

    assert "edge_types" in neigh_params
    assert neigh_params["edge_types"]["in"] == "query"
    assert neigh_params["edge_types"]["required"] is False
    assert neigh_params["edge_types"]["schema"]["default"] == "prerequisite_of"

    assert "max_depth" in neigh_params
    assert neigh_params["max_depth"]["in"] == "query"
    assert neigh_params["max_depth"]["required"] is False
    assert neigh_params["max_depth"]["schema"]["default"] == 3
    assert neigh_params["max_depth"]["schema"]["minimum"] == 0
    assert neigh_params["max_depth"]["schema"]["maximum"] == 20

    assert "max_nodes" in neigh_params
    assert neigh_params["max_nodes"]["in"] == "query"
    assert neigh_params["max_nodes"]["required"] is False
    assert neigh_params["max_nodes"]["schema"]["default"] == 100
    assert neigh_params["max_nodes"]["schema"]["minimum"] == 1
    assert neigh_params["max_nodes"]["schema"]["maximum"] == 500

    assert "max_edges" in neigh_params
    assert neigh_params["max_edges"]["in"] == "query"
    assert neigh_params["max_edges"]["required"] is False
    assert neigh_params["max_edges"]["schema"]["default"] == 1000
    assert neigh_params["max_edges"]["schema"]["minimum"] == 1
    assert neigh_params["max_edges"]["schema"]["maximum"] == 2000

    # Verify advertised error/content structures and parameters for learner endpoint
    learner_op = paths["/api/v1/graph/concepts/{concept_id}/learner"]["get"]
    assert "200" in learner_op["responses"]
    assert "400" in learner_op["responses"]
    assert "401" in learner_op["responses"]
    assert "404" in learner_op["responses"]
    assert "503" in learner_op["responses"]
    assert "default" in learner_op["responses"]
    assert "422" not in learner_op["responses"]
    assert (
        learner_op["responses"]["200"]["content"]["application/json"]["schema"]["$ref"]
        == "#/components/schemas/LearnerQualitativeResponse"
    )
    learner_params = {p["name"]: p for p in learner_op.get("parameters", [])}
    assert "concept_id" in learner_params
    assert learner_params["concept_id"]["in"] == "path"
    assert learner_params["concept_id"]["required"] is True

    # Verify component schemas defined by router
    schemas = schema.get("components", {}).get("schemas", {})
    assert "ConceptPageResponse" in schemas
    assert "ConceptSummaryResponse" in schemas
    assert "ConceptDetailResponse" in schemas
    assert "GraphErrorResponse" in schemas
    assert "GraphTraversalResponse" in schemas
    assert "EdgeSummaryResponse" in schemas
    assert "EdgeType" in schemas
    assert "LearnerDimensionResponse" in schemas
    assert "LearnerDimensionsResponse" in schemas
    assert "LearnerQualitativeResponse" in schemas
    assert "LearnerErrorResponse" in schemas

    # Verify no new security scheme introduced
    assert "securitySchemes" not in schema.get("components", {})

    # Call routes before entering lifespan
    client = TestClient(app, client=("127.0.0.1", 50000))

    # Unauthenticated call rejected with 401 and WWW-Authenticate: Bearer
    unauth_resp = client.get("/api/v1/graph/concepts")
    assert unauth_resp.status_code == 401
    assert unauth_resp.headers["www-authenticate"] == "Bearer"
    assert unauth_resp.headers["cache-control"] == "no-store"
    assert unauth_resp.headers["pragma"] == "no-cache"
    assert unauth_resp.json() == {"detail": "Authentication required"}

    unauth_neigh = client.get(f"/api/v1/graph/concepts/{uuid.uuid4()}/neighborhood")
    assert unauth_neigh.status_code == 401
    assert unauth_neigh.headers["www-authenticate"] == "Bearer"
    assert unauth_neigh.headers["cache-control"] == "no-store"
    assert unauth_neigh.headers["pragma"] == "no-cache"
    assert unauth_neigh.json() == {"detail": "Authentication required"}

    unauth_learner = client.get(f"/api/v1/graph/concepts/{uuid.uuid4()}/learner")
    assert unauth_learner.status_code == 401
    assert unauth_learner.headers["www-authenticate"] == "Bearer"
    assert unauth_learner.headers["cache-control"] == "no-store"
    assert unauth_learner.headers["pragma"] == "no-cache"
    assert unauth_learner.json() == {"detail": "Authentication required"}

    # Authenticated call before lifespan fails with 503 unavailable because runtime is None
    pre_lifespan_token = "T" * 43
    auth_resp = client.get(
        "/api/v1/graph/concepts",
        headers={"Authorization": f"Bearer {pre_lifespan_token}"},
    )
    assert auth_resp.status_code == 503
    assert auth_resp.headers["cache-control"] == "no-store"
    assert auth_resp.headers["pragma"] == "no-cache"
    assert auth_resp.headers["retry-after"] == "1"
    assert auth_resp.json() == {"detail": "Authentication unavailable"}

    auth_neigh = client.get(
        f"/api/v1/graph/concepts/{uuid.uuid4()}/neighborhood",
        headers={"Authorization": f"Bearer {pre_lifespan_token}"},
    )
    assert auth_neigh.status_code == 503
    assert auth_neigh.headers["cache-control"] == "no-store"
    assert auth_neigh.headers["pragma"] == "no-cache"
    assert auth_neigh.headers["retry-after"] == "1"
    assert auth_neigh.json() == {"detail": "Authentication unavailable"}

    auth_learner = client.get(
        f"/api/v1/graph/concepts/{uuid.uuid4()}/learner",
        headers={"Authorization": f"Bearer {pre_lifespan_token}"},
    )
    assert auth_learner.status_code == 503
    assert auth_learner.headers["cache-control"] == "no-store"
    assert auth_learner.headers["pragma"] == "no-cache"
    assert auth_learner.headers["retry-after"] == "1"
    assert auth_learner.json() == {"detail": "Authentication unavailable"}
    assert app.state.auth_runtime is None


def test_mounted_graph_app_e2e_lifecycle(
    auth_graph_db_fixture: sessionmaker[Session],
) -> None:
    """Mounted graph app tests unauthenticated, bootstrap, seed, isolation, detail, 404, revocation."""
    settings = AuthSettings(bootstrap_token=SecretStr(BOOTSTRAP_TOKEN))
    app = create_app(
        auth_session_factory=auth_graph_db_fixture,
        auth_settings=settings,
    )

    with TestClient(app, client=("127.0.0.1", 50000)) as client:
        # 1. Unauthenticated requests on both endpoints return 401 with no-store
        absent_id = uuid.uuid4()
        unauth_list = client.get("/api/v1/graph/concepts")
        assert unauth_list.status_code == 401
        assert unauth_list.headers["cache-control"] == "no-store"
        assert unauth_list.headers["pragma"] == "no-cache"
        assert unauth_list.headers["www-authenticate"] == "Bearer"
        assert unauth_list.json() == {"detail": "Authentication required"}

        unauth_detail = client.get(f"/api/v1/graph/concepts/{absent_id}")
        assert unauth_detail.status_code == 401
        assert unauth_detail.headers["cache-control"] == "no-store"
        assert unauth_detail.headers["pragma"] == "no-cache"
        assert unauth_detail.headers["www-authenticate"] == "Bearer"
        assert unauth_detail.json() == {"detail": "Authentication required"}

        unauth_neigh = client.get(f"/api/v1/graph/concepts/{absent_id}/neighborhood")
        assert unauth_neigh.status_code == 401
        assert unauth_neigh.headers["cache-control"] == "no-store"
        assert unauth_neigh.headers["pragma"] == "no-cache"
        assert unauth_neigh.headers["www-authenticate"] == "Bearer"
        assert unauth_neigh.json() == {"detail": "Authentication required"}

        # 2. Bootstrap User 1 (authenticated bootstrap principal)
        boot_resp = client.post(
            "/api/v1/auth/bootstrap",
            json={
                "username": "learner1",
                "password": TEST_PASSWORD,
                "bootstrap_token": BOOTSTRAP_TOKEN,
            },
        )
        assert boot_resp.status_code == 201
        user1_id = UUID(boot_resp.json()["user"]["user_id"])
        token1 = boot_resp.json()["access_token"]
        auth1_headers = {"Authorization": f"Bearer {token1}"}

        # 3. Directly seed User 2 and session (authenticated seeded principal)
        token2 = generate_session_token()
        user2_id = uuid.uuid4()
        with auth_graph_db_fixture.begin() as session:
            user2_orm = User(id=user2_id)
            session.add(user2_orm)
            cred2 = AuthCredential(
                user_id=user2_id,
                username="learner2",
                password_hash=hash_password(TEST_PASSWORD),
            )
            session.add(cred2)
            session.flush()
            auth_repo = AuthRepository(session)
            auth_repo.create_session(
                user_id=user2_id,
                token_digest=session_token_digest(token2),
                expires_at=datetime.now(timezone.utc) + timedelta(hours=24),
            )
        auth2_headers = {"Authorization": f"Bearer {token2}"}

        # 4. Seed concepts and edges for User 1 (2 concepts, 1 edge) and User 2 (1 concept)
        with auth_graph_db_fixture.begin() as session:
            repo1 = GraphRepository(session, owner_id=user1_id)
            u1_c1 = repo1.create_concept(
                title="User 1 Concept Alpha",
                description="Alpha description",
            )
            u1_c2 = repo1.create_concept(
                title="User 1 Concept Beta",
                description="Beta description",
            )
            u1_edge = repo1.add_edge(
                source_id=u1_c1.id,
                target_id=u1_c2.id,
                edge_type=EdgeType.PREREQUISITE_OF,
            )
            repo2 = GraphRepository(session, owner_id=user2_id)
            u2_c1 = repo2.create_concept(
                title="User 2 Concept Foreign",
                description="Foreign description",
            )

        u1_c1_id = u1_c1.id
        u1_c2_id = u1_c2.id
        u1_edge_id = u1_edge.id
        u2_c1_id = u2_c1.id

        # 5. Owner-only compact list for User 1
        list_resp1 = client.get("/api/v1/graph/concepts", headers=auth1_headers)
        assert list_resp1.status_code == 200
        assert list_resp1.headers["cache-control"] == "no-store"
        assert list_resp1.headers["pragma"] == "no-cache"
        data1 = list_resp1.json()
        returned_ids1 = [item["id"] for item in data1["items"]]
        assert len(returned_ids1) == 2
        assert str(u1_c1_id) in returned_ids1
        assert str(u1_c2_id) in returned_ids1
        assert str(u2_c1_id) not in returned_ids1  # Foreign concept excluded

        # Verify compact summary shapes (id and title only)
        for item in data1["items"]:
            assert set(item.keys()) == {"id", "title"}

        # Owner-only compact list for User 2 (seeded session)
        list_resp2 = client.get("/api/v1/graph/concepts", headers=auth2_headers)
        assert list_resp2.status_code == 200
        assert list_resp2.headers["cache-control"] == "no-store"
        assert list_resp2.headers["pragma"] == "no-cache"
        data2 = list_resp2.json()
        returned_ids2 = [item["id"] for item in data2["items"]]
        assert len(returned_ids2) == 1
        assert str(u2_c1_id) in returned_ids2
        assert str(u1_c1_id) not in returned_ids2

        # 6. Concept detail retrieval
        detail_resp = client.get(
            f"/api/v1/graph/concepts/{u1_c1_id}",
            headers=auth1_headers,
        )
        assert detail_resp.status_code == 200
        assert detail_resp.headers["cache-control"] == "no-store"
        assert detail_resp.headers["pragma"] == "no-cache"
        detail_data = detail_resp.json()
        assert detail_data["id"] == str(u1_c1_id)
        assert detail_data["title"] == "User 1 Concept Alpha"
        assert detail_data["description"] == "Alpha description"

        # 7. Concept neighborhood retrieval (bounded prerequisite projection)
        neigh_resp = client.get(
            f"/api/v1/graph/concepts/{u1_c2_id}/neighborhood",
            headers=auth1_headers,
        )
        assert neigh_resp.status_code == 200
        assert neigh_resp.headers["cache-control"] == "no-store"
        assert neigh_resp.headers["pragma"] == "no-cache"
        neigh_data = neigh_resp.json()
        assert set(neigh_data.keys()) == {"nodes", "edges", "truncated"}
        assert neigh_data["truncated"] is False

        # Nodes contain bounded projection of start node and neighbor node with no learner payload
        assert len(neigh_data["nodes"]) == 2
        for node in neigh_data["nodes"]:
            assert set(node) == {"id", "title"}
        assert {node["id"]: node["title"] for node in neigh_data["nodes"]} == {
            str(u1_c1_id): "User 1 Concept Alpha",
            str(u1_c2_id): "User 1 Concept Beta",
        }

        # Edges contain bounded projection of own edge with no learner payload
        assert len(neigh_data["edges"]) == 1
        edge_data = neigh_data["edges"][0]
        assert set(edge_data.keys()) == {"id", "source_concept_id", "target_concept_id", "edge_type"}
        assert edge_data["id"] == str(u1_edge_id)
        assert edge_data["source_concept_id"] == str(u1_c1_id)
        assert edge_data["target_concept_id"] == str(u1_c2_id)
        assert edge_data["edge_type"] == "prerequisite_of"

        # A valid bound reaches the repository, not just the route validator.
        limited_neigh = client.get(
            f"/api/v1/graph/concepts/{u1_c2_id}/neighborhood?max_depth=0",
            headers=auth1_headers,
        )
        assert limited_neigh.status_code == 200
        assert limited_neigh.headers["cache-control"] == "no-store"
        assert limited_neigh.json() == {
            "nodes": [{"id": str(u1_c2_id), "title": "User 1 Concept Beta"}],
            "edges": [],
            "truncated": True,
        }

        # Explicit query bounds validation with no-store on rejection
        invalid_query_resp = client.get(
            f"/api/v1/graph/concepts/{u1_c2_id}/neighborhood?unknown_param=1",
            headers=auth1_headers,
        )
        assert invalid_query_resp.status_code == 400
        assert invalid_query_resp.headers["cache-control"] == "no-store"
        assert invalid_query_resp.headers["pragma"] == "no-cache"
        assert invalid_query_resp.json() == {"detail": "Invalid graph request"}

        bounds_exceeded_resp = client.get(
            f"/api/v1/graph/concepts/{u1_c2_id}/neighborhood?max_depth=25",
            headers=auth1_headers,
        )
        assert bounds_exceeded_resp.status_code == 400
        assert bounds_exceeded_resp.headers["cache-control"] == "no-store"
        assert bounds_exceeded_resp.headers["pragma"] == "no-cache"
        assert bounds_exceeded_resp.json() == {"detail": "Invalid graph request"}

        # 8. Foreign vs absent concept: indistinguishable 404 with no-store
        foreign_resp = client.get(
            f"/api/v1/graph/concepts/{u2_c1_id}",
            headers=auth1_headers,
        )
        assert foreign_resp.status_code == 404
        assert foreign_resp.headers["cache-control"] == "no-store"
        assert foreign_resp.headers["pragma"] == "no-cache"
        assert foreign_resp.json() == {"detail": "Graph concept not found"}

        absent_resp = client.get(
            f"/api/v1/graph/concepts/{absent_id}",
            headers=auth1_headers,
        )
        assert absent_resp.status_code == 404
        assert absent_resp.headers["cache-control"] == "no-store"
        assert absent_resp.headers["pragma"] == "no-cache"
        assert absent_resp.json() == {"detail": "Graph concept not found"}

        # Responses must be completely identical
        assert foreign_resp.status_code == absent_resp.status_code
        assert foreign_resp.json() == absent_resp.json()
        assert foreign_resp.headers["cache-control"] == absent_resp.headers["cache-control"]
        assert foreign_resp.headers["pragma"] == absent_resp.headers["pragma"]

        # Indistinguishable 404 with no-store on neighborhood endpoint
        foreign_neigh = client.get(
            f"/api/v1/graph/concepts/{u2_c1_id}/neighborhood",
            headers=auth1_headers,
        )
        assert foreign_neigh.status_code == 404
        assert foreign_neigh.headers["cache-control"] == "no-store"
        assert foreign_neigh.headers["pragma"] == "no-cache"
        assert foreign_neigh.json() == {"detail": "Graph concept not found"}

        absent_neigh = client.get(
            f"/api/v1/graph/concepts/{absent_id}/neighborhood",
            headers=auth1_headers,
        )
        assert absent_neigh.status_code == 404
        assert absent_neigh.headers["cache-control"] == "no-store"
        assert absent_neigh.headers["pragma"] == "no-cache"
        assert absent_neigh.json() == {"detail": "Graph concept not found"}

        assert foreign_neigh.status_code == absent_neigh.status_code
        assert foreign_neigh.json() == absent_neigh.json()
        assert foreign_neigh.headers["cache-control"] == absent_neigh.headers["cache-control"]
        assert foreign_neigh.headers["pragma"] == absent_neigh.headers["pragma"]

        # 9. Revocation then graph 401
        logout_resp = client.post("/api/v1/auth/logout", headers=auth1_headers)
        assert logout_resp.status_code == 204
        assert logout_resp.headers["cache-control"] == "no-store"

        revoked_list = client.get("/api/v1/graph/concepts", headers=auth1_headers)
        assert revoked_list.status_code == 401
        assert revoked_list.headers["cache-control"] == "no-store"
        assert revoked_list.headers["pragma"] == "no-cache"
        assert revoked_list.headers["www-authenticate"] == "Bearer"
        assert revoked_list.json() == {"detail": "Authentication required"}

        revoked_detail = client.get(
            f"/api/v1/graph/concepts/{u1_c1_id}",
            headers=auth1_headers,
        )
        assert revoked_detail.status_code == 401
        assert revoked_detail.headers["cache-control"] == "no-store"
        assert revoked_detail.headers["pragma"] == "no-cache"
        assert revoked_detail.headers["www-authenticate"] == "Bearer"
        assert revoked_detail.json() == {"detail": "Authentication required"}

        revoked_neigh = client.get(
            f"/api/v1/graph/concepts/{u1_c2_id}/neighborhood",
            headers=auth1_headers,
        )
        assert revoked_neigh.status_code == 401
        assert revoked_neigh.headers["cache-control"] == "no-store"
        assert revoked_neigh.headers["pragma"] == "no-cache"
        assert revoked_neigh.headers["www-authenticate"] == "Bearer"
        assert revoked_neigh.json() == {"detail": "Authentication required"}


def test_mounted_learner_route_lifecycle(
    auth_graph_db_fixture: sessionmaker[Session],
) -> None:
    """Mounted learner route lifecycle: bootstrap, seed, observed/uninitialized, isolation, 404, revocation."""
    settings = AuthSettings(bootstrap_token=SecretStr(BOOTSTRAP_TOKEN))
    app = create_app(
        auth_session_factory=auth_graph_db_fixture,
        auth_settings=settings,
    )

    with TestClient(app, client=("127.0.0.1", 50000)) as client:
        absent_id = uuid.uuid4()

        # 1. Unauthenticated request returns 401 with no-store
        unauth_resp = client.get(f"/api/v1/graph/concepts/{absent_id}/learner")
        assert unauth_resp.status_code == 401
        assert unauth_resp.headers["cache-control"] == "no-store"
        assert unauth_resp.headers["pragma"] == "no-cache"
        assert unauth_resp.headers["www-authenticate"] == "Bearer"
        assert unauth_resp.json() == {"detail": "Authentication required"}

        # 2. Bootstrap User 1 (authenticated bootstrap principal)
        boot_resp = client.post(
            "/api/v1/auth/bootstrap",
            json={
                "username": "learner1",
                "password": TEST_PASSWORD,
                "bootstrap_token": BOOTSTRAP_TOKEN,
            },
        )
        assert boot_resp.status_code == 201
        user1_id = UUID(boot_resp.json()["user"]["user_id"])
        token1 = boot_resp.json()["access_token"]
        auth1_headers = {"Authorization": f"Bearer {token1}"}

        # 3. Directly seed User 2 and session (authenticated seeded principal)
        token2 = generate_session_token()
        user2_id = uuid.uuid4()
        with auth_graph_db_fixture.begin() as session:
            user2_orm = User(id=user2_id)
            session.add(user2_orm)
            cred2 = AuthCredential(
                user_id=user2_id,
                username="learner2",
                password_hash=hash_password(TEST_PASSWORD),
            )
            session.add(cred2)
            session.flush()
            auth_repo = AuthRepository(session)
            auth_repo.create_session(
                user_id=user2_id,
                token_digest=session_token_digest(token2),
                expires_at=datetime.now(timezone.utc) + timedelta(hours=24),
            )
        auth2_headers = {"Authorization": f"Bearer {token2}"}

        # 4. Seed concepts and learner state:
        #    User 1 observed concept (has LearnerState with observed text & private fields)
        #    User 1 uninitialized concept (no LearnerState row)
        #    User 2 concept (foreign to User 1)
        u1_observed_id = uuid.uuid4()
        u1_uninit_id = uuid.uuid4()
        u2_concept_id = uuid.uuid4()
        canary_secret = "CANARY_SECRET_EVIDENCE_99999"

        with auth_graph_db_fixture.begin() as session:
            session.add(
                Concept(
                    id=u1_observed_id,
                    owner_id=user1_id,
                    title="User 1 Observed Concept",
                    description="Observed description",
                )
            )
            u1_dims = {
                "recognition": {
                    "state": "assessed",
                    "description": "Understands limits via delta-epsilon reasoning.",
                    "evidence": [{"kind": "observation", "reasoning": "Observed", "quote": canary_secret}],
                    "confidence": 0.85,
                    "uncertainty": "Uncertain about corner cases",
                    "last_assessed_at": datetime.now(timezone.utc).isoformat(),
                },
                "conceptual_intuition": {
                    "state": "not_applicable",
                    "description": None,
                    "evidence": [],
                    "last_assessed_at": None,
                },
                "formal_derivation": {
                    "state": "unknown",
                    "description": None,
                    "evidence": [],
                    "last_assessed_at": None,
                },
                "problem_solving": {
                    "state": "unknown",
                    "description": None,
                    "evidence": [],
                    "last_assessed_at": None,
                },
                "retention": {
                    "state": "unknown",
                    "description": None,
                    "evidence": [],
                    "last_assessed_at": None,
                },
            }
            session.add(
                LearnerState(
                    owner_id=user1_id,
                    concept_id=u1_observed_id,
                    dimensions=u1_dims,
                    notes=f"Private tutor notes: {canary_secret}",
                    history=[
                        {
                            "id": str(uuid.uuid4()),
                            "dimension": "recognition",
                            "state": "assessed",
                            "description": "Observed",
                            "evidence": [],
                            "observed_at": datetime.now(timezone.utc).isoformat(),
                        }
                    ],
                )
            )
            session.add(
                Concept(
                    id=u1_uninit_id,
                    owner_id=user1_id,
                    title="User 1 Uninitialized Concept",
                    description="Uninitialized description",
                )
            )
            session.add(
                Concept(
                    id=u2_concept_id,
                    owner_id=user2_id,
                    title="User 2 Foreign Concept",
                    description="Foreign description",
                )
            )

        # 5. Observed concept: owner-only exact five fields, no evidence/notes/scores
        obs_resp = client.get(
            f"/api/v1/graph/concepts/{u1_observed_id}/learner",
            headers=auth1_headers,
        )
        assert obs_resp.status_code == 200
        assert obs_resp.headers["cache-control"] == "no-store"
        assert obs_resp.headers["pragma"] == "no-cache"
        obs_data = obs_resp.json()
        assert set(obs_data.keys()) == {"concept_id", "dimensions"}
        assert obs_data["concept_id"] == str(u1_observed_id)

        dims = obs_data["dimensions"]
        expected_dims = {
            "recognition",
            "conceptual_intuition",
            "formal_derivation",
            "problem_solving",
            "retention",
        }
        assert set(dims.keys()) == expected_dims
        for dim_name in expected_dims:
            assert set(dims[dim_name].keys()) == {"state", "description"}

        assert dims["recognition"] == {
            "state": "assessed",
            "description": "Understands limits via delta-epsilon reasoning.",
        }
        assert dims["conceptual_intuition"] == {
            "state": "not_applicable",
            "description": None,
        }
        assert dims["formal_derivation"] == {
            "state": "unknown",
            "description": None,
        }
        assert dims["problem_solving"] == {
            "state": "unknown",
            "description": None,
        }
        assert dims["retention"] == {
            "state": "unknown",
            "description": None,
        }

        # Verify no evidence, notes, history, or scores leak
        assert canary_secret not in obs_resp.text
        assert "evidence" not in obs_resp.text
        assert "notes" not in obs_resp.text
        assert "confidence" not in obs_resp.text
        assert "uncertainty" not in obs_resp.text
        assert "history" not in obs_resp.text

        # 6. Uninitialized concept: all five dimensions unknown with null description
        uninit_resp = client.get(
            f"/api/v1/graph/concepts/{u1_uninit_id}/learner",
            headers=auth1_headers,
        )
        assert uninit_resp.status_code == 200
        assert uninit_resp.headers["cache-control"] == "no-store"
        assert uninit_resp.headers["pragma"] == "no-cache"
        uninit_data = uninit_resp.json()
        assert set(uninit_data.keys()) == {"concept_id", "dimensions"}
        assert uninit_data["concept_id"] == str(u1_uninit_id)
        uninit_dims = uninit_data["dimensions"]
        assert set(uninit_dims.keys()) == expected_dims
        for dim_name in expected_dims:
            assert uninit_dims[dim_name] == {
                "state": "unknown",
                "description": None,
            }

        # 7. Equal absent vs foreign 404
        foreign_resp = client.get(
            f"/api/v1/graph/concepts/{u2_concept_id}/learner",
            headers=auth1_headers,
        )
        assert foreign_resp.status_code == 404
        assert foreign_resp.headers["cache-control"] == "no-store"
        assert foreign_resp.headers["pragma"] == "no-cache"
        assert foreign_resp.json() == {"detail": "Learner concept not found"}

        absent_resp = client.get(
            f"/api/v1/graph/concepts/{absent_id}/learner",
            headers=auth1_headers,
        )
        assert absent_resp.status_code == 404
        assert absent_resp.headers["cache-control"] == "no-store"
        assert absent_resp.headers["pragma"] == "no-cache"
        assert absent_resp.json() == {"detail": "Learner concept not found"}

        # The second session can read its own concept, but not the first owner's.
        own_resp = client.get(
            f"/api/v1/graph/concepts/{u2_concept_id}/learner", headers=auth2_headers,
        )
        assert own_resp.status_code == 200
        assert own_resp.json() == {
            "concept_id": str(u2_concept_id), "dimensions": uninit_dims,
        }
        reverse_foreign = client.get(
            f"/api/v1/graph/concepts/{u1_observed_id}/learner", headers=auth2_headers,
        )
        assert reverse_foreign.status_code == absent_resp.status_code
        assert reverse_foreign.content == absent_resp.content
        assert reverse_foreign.headers["cache-control"] == "no-store"
        assert reverse_foreign.headers["pragma"] == "no-cache"

        # 8. Real logout/revocation then 401
        logout_resp = client.post("/api/v1/auth/logout", headers=auth1_headers)
        assert logout_resp.status_code == 204
        assert logout_resp.headers["cache-control"] == "no-store"

        revoked_resp = client.get(
            f"/api/v1/graph/concepts/{u1_observed_id}/learner",
            headers=auth1_headers,
        )
        assert revoked_resp.status_code == 401
        assert revoked_resp.headers["cache-control"] == "no-store"
        assert revoked_resp.headers["pragma"] == "no-cache"
        assert revoked_resp.headers["www-authenticate"] == "Bearer"
        assert revoked_resp.json() == {"detail": "Authentication required"}
