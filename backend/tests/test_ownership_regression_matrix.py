"""Bounded Docker-backed cross-resource ownership and IDOR regression test matrix.

This test module verifies tenant boundary enforcement and Indirect Object Reference (IDOR)
prevention across all Saraswati resource domains:
1. Knowledge graph concept summaries, details, and cycle-safe neighborhood traversals
2. Learner model qualitative observations and dimension evaluations
3. Lesson plan catalog summaries and bounded induced subgraphs
4. Document metadata, private content streams, deletion, and display-name scoping
5. AgentJob lifecycle (create, read, list, cancel) and event telemetry streams
6. Artifact metadata persistence, versioning, cross-owner entity references, and redaction
   (NOTE: HTTP routes under /api/v1/artifacts are unmounted/unimplemented in the HTTP API;
    artifact ownership isolation is tested directly via ArtifactRepository).

Security guarantees verified:
- User B cannot read, list, traverse into, mutate, cancel, or delete User A's resources.
- Foreign and nonexistent resource identifiers produce identical, indistinguishable 404
  responses to prevent cross-account resource enumeration.
- Caller-opaque ascending cursors encode ordering boundaries, not authorization tokens,
  and never leak existence or data of foreign resources.
- Document display names are scoped to (owner_id, display_name), preventing cross-tenant
  filename enumeration or upload denial-of-service.
- Sensitive prompts, learner blobs, storage keys, private credentials, and canaries never leak.
- Every authenticated and unauthenticated response sets Cache-Control: no-store and Pragma: no-cache.
- Unauthenticated requests return 401 with WWW-Authenticate: Bearer.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
import hashlib
from pathlib import Path
from typing import Any, Final
import uuid
from uuid import UUID

from fastapi import FastAPI
from fastapi.testclient import TestClient
from pydantic import SecretStr
import pytest
from sqlalchemy import text
from sqlalchemy.orm import Session, sessionmaker

from saraswati_api.agent_job_routes import AgentJobRole
from saraswati_api.ai.agent_telemetry import (
    AgentJobEvent,
    AgentJobEventKind,
    AgentJobStatus,
    AgentTelemetry,
    create_agent_job_event,
)
from saraswati_api.auth.config import AuthSettings
from saraswati_api.auth.database import create_auth_engine, create_auth_session_factory
from saraswati_api.auth.schemas import AuthBootstrapRequest
from saraswati_api.auth.security import generate_session_token, hash_password, session_token_digest
from saraswati_api.auth.service import AuthService
from saraswati_api.document_storage import DocumentStorageService
from saraswati_api.graph_cursors import encode_graph_cursor
from saraswati_api.main import create_app
from saraswati_db.agent_job_repository import AgentJobRepository
from saraswati_db.artifact_repository import (
    ArtifactConceptNotFoundError,
    ArtifactKind,
    ArtifactNotFoundError,
    ArtifactRepository,
    ArtifactSnapshot,
    ArtifactSourceType,
    ArtifactValidationError,
)
from saraswati_db.auth_models import (
    AuthBootstrapState,
    AuthCredential,
    AuthSession,
)
from saraswati_db.auth_rate_models import AuthRateLimitBucket
from saraswati_db.auth_repository import AuthRepository
from saraswati_db.document_repository import DocumentRepository
from saraswati_db.graph_repository import GraphRepository
from saraswati_db.learner_repository import Evidence, LearnerRepository
from saraswati_db.models import (
    AgentJob,
    Artifact,
    Base,
    Concept,
    ConceptEdge,
    Document,
    DocumentChunk,
    DocumentExtractionJob,
    EdgeType,
    LearnerState,
    LessonPlan,
    LessonPlanMembership,
    User,
)

# Test secrets, canaries, and constants
BOOTSTRAP: Final[str] = "B" * 43
PASSWORD: Final[str] = "MatrixRegressionPassword!42"

CANARY_A_GRAPH: Final[str] = "CANARY_GRAPH_SECRET_A_11111"
CANARY_A_LEARNER: Final[str] = "CANARY_LEARNER_BLOB_A_22222"
CANARY_A_PLAN: Final[str] = "CANARY_PLAN_TITLE_A_33333"
CANARY_A_DOC: Final[str] = "CANARY_DOC_CONTENT_A_44444"
CANARY_A_STORAGE: Final[str] = "CANARY_STORAGE_KEY_A_55555"
CANARY_A_JOB: Final[str] = "CANARY_JOB_TELEMETRY_A_66666"
CANARY_A_ARTIFACT: Final[str] = "CANARY_ARTIFACT_METADATA_A_77777"

ALL_CANARIES: Final[tuple[str, ...]] = (
    CANARY_A_GRAPH,
    CANARY_A_LEARNER,
    CANARY_A_PLAN,
    CANARY_A_DOC,
    CANARY_A_STORAGE,
    CANARY_A_JOB,
    CANARY_A_ARTIFACT,
)

TABLES = [
    User.__table__,
    AuthCredential.__table__,
    AuthSession.__table__,
    AuthBootstrapState.__table__,
    AuthRateLimitBucket.__table__,
    Concept.__table__,
    ConceptEdge.__table__,
    LessonPlan.__table__,
    LessonPlanMembership.__table__,
    LearnerState.__table__,
    AgentJob.__table__,
    Document.__table__,
    DocumentExtractionJob.__table__,
    DocumentChunk.__table__,
    Artifact.__table__,
]


@dataclass(frozen=True)
class UserAuthData:
    user_id: UUID
    username: str
    token: str


@dataclass(frozen=True)
class UserAResources:
    auth: UserAuthData
    target_concept_id: UUID
    prereq_concept_id: UUID
    edge_id: UUID
    lesson_plan_id: UUID
    document_id: UUID
    document_display_name: str
    document_storage_key: str
    document_content: bytes
    job_id: UUID
    events: tuple[AgentJobEvent, ...]
    artifact_id: UUID


@dataclass(frozen=True)
class UserBResources:
    auth: UserAuthData
    target_concept_id: UUID
    prereq_concept_id: UUID
    edge_id: UUID
    lesson_plan_id: UUID
    document_id: UUID
    document_display_name: str
    document_storage_key: str
    document_content: bytes
    job_id: UUID
    events: tuple[AgentJobEvent, ...]
    artifact_id: UUID


@dataclass(frozen=True)
class OwnershipMatrixSeedData:
    user_a: UserAResources
    user_b: UserBResources
    user_c_empty: UserAuthData
    events_map: dict[tuple[UUID, UUID], tuple[AgentJobEvent, ...]]


@pytest.fixture
def store():
    """Create an isolated PostgreSQL schema for this test module and drop on exit."""
    engine = create_auth_engine()
    schema = "test_ownership_matrix_" + uuid.uuid4().hex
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
def storage(tmp_path: Path) -> DocumentStorageService:
    """Create a temporary isolated document storage service."""
    storage_root = tmp_path / "matrix_document_storage"
    return DocumentStorageService(storage_root)


@pytest.fixture
def seed_data(store: sessionmaker[Session], storage: DocumentStorageService) -> OwnershipMatrixSeedData:
    """Seed authenticated principals and domain resources for User A, User B, and User C."""
    service = AuthService(store, AuthSettings(bootstrap_token=SecretStr(BOOTSTRAP)))

    # 1. Bootstrap User A
    boot_resp = service.bootstrap(
        AuthBootstrapRequest(
            username="user_a",
            password=SecretStr(PASSWORD),
            bootstrap_token=SecretStr(BOOTSTRAP),
        )
    )
    user_a_auth = UserAuthData(
        user_id=boot_resp.user.user_id,
        username="user_a",
        token=boot_resp.access_token.get_secret_value(),
    )

    # 2. Directly seed User B and User C credentials & sessions
    def _create_user_and_session(username: str) -> UserAuthData:
        uid = uuid.uuid4()
        token = generate_session_token()
        with store.begin() as session:
            u_orm = User(id=uid)
            session.add(u_orm)
            cred = AuthCredential(
                user_id=uid,
                username=username,
                password_hash=hash_password(PASSWORD),
            )
            session.add(cred)
            session.flush()
            auth_repo = AuthRepository(session)
            auth_repo.create_session(
                user_id=uid,
                token_digest=session_token_digest(token),
                expires_at=datetime.now(timezone.utc) + timedelta(hours=24),
            )
        return UserAuthData(user_id=uid, username=username, token=token)

    user_b_auth = _create_user_and_session("user_b")
    user_c_auth = _create_user_and_session("user_c")

    now = datetime.now(timezone.utc)
    events_map: dict[tuple[UUID, UUID], tuple[AgentJobEvent, ...]] = {}

    # 3. Seed domain resources for User A
    with store.begin() as session:
        # Knowledge Graph
        graph_repo_a = GraphRepository(session, owner_id=user_a_auth.user_id)
        c_a1 = graph_repo_a.create_concept(
            title=f"User A Target Concept {CANARY_A_GRAPH}",
            description=f"Detailed target concept description containing {CANARY_A_GRAPH}",
        )
        c_a2 = graph_repo_a.create_concept(
            title=f"User A Prereq Concept {CANARY_A_GRAPH}",
            description=f"Prerequisite concept description containing {CANARY_A_GRAPH}",
        )
        edge_a = graph_repo_a.add_edge(
            source_id=c_a2.id,
            target_id=c_a1.id,
            edge_type=EdgeType.PREREQUISITE_OF,
        )

        # Learner State on Target Concept
        learner_repo_a = LearnerRepository(session, owner_id=user_a_auth.user_id)
        learner_repo_a.record_observation(
            concept_id=c_a1.id,
            dimension="recognition",
            state="assessed",
            description=f"Qualitative recognition understanding containing {CANARY_A_LEARNER}",
            evidence=[
                Evidence(
                    kind="assessment",
                    reasoning=f"Demonstrated calculus intuition {CANARY_A_LEARNER}",
                )
            ],
        )

        # Lesson Plan & Membership
        plan_a_id = uuid.uuid4()
        plan_a_orm = LessonPlan(
            id=plan_a_id,
            owner_id=user_a_auth.user_id,
            title=f"User A Foundations Plan {CANARY_A_PLAN}",
            target_concept_id=c_a1.id,
        )
        session.add(plan_a_orm)
        session.flush()
        graph_repo_a.add_plan_member(plan_id=plan_a_id, concept_id=c_a2.id)

        # Agent Job
        job_repo_a = AgentJobRepository(session, owner_id=user_a_auth.user_id)
        job_a_snap = job_repo_a.create(
            role="planner",
            max_turns=10,
            max_requested_output_tokens=5000,
        )

        # Artifact
        artifact_repo_a = ArtifactRepository(session, owner_id=user_a_auth.user_id)
        artifact_a_id = uuid.uuid4()
        artifact_repo_a.create(
            artifact_kind=ArtifactKind.DIAGRAM.value,
            media_type="image/svg+xml",
            byte_size=2048,
            sha256_digest="a" * 64,
            storage_key=f"artifacts/user_a/{CANARY_A_STORAGE}.svg",
            concept_id=c_a1.id,
            lesson_plan_id=plan_a_id,
            artifact_id=artifact_a_id,
            version=1,
            source_type=ArtifactSourceType.GENERATED.value,
            source_citation_ids=["citation-doc-a-1"],
            metadata={
                "title": f"Diagram A {CANARY_A_ARTIFACT}",
                "author": "user_a",
            },
        )

    # Document for User A
    doc_a_content = f"Confidential text for user A with canary {CANARY_A_DOC}".encode("utf-8")
    doc_a_digest = hashlib.sha256(doc_a_content).hexdigest()
    doc_a_receipt = storage.publish(user_a_auth.user_id, doc_a_content)
    with store.begin() as session:
        doc_repo_a = DocumentRepository(session, owner_id=user_a_auth.user_id)
        doc_a_snap = doc_repo_a.create(
            display_name="user_a_confidential.txt",
            media_type="text/plain",
            byte_size=len(doc_a_content),
            sha256_digest=doc_a_digest,
            storage_key=doc_a_receipt.storage_key,
        )

    # Events for User A Job
    ev_a1 = create_agent_job_event(
        sequence=1,
        job_id=job_a_snap.id,
        role="planner",
        kind=AgentJobEventKind.QUEUED,
        observed_at=now,
    )
    ev_a2 = create_agent_job_event(
        sequence=2,
        job_id=job_a_snap.id,
        role="planner",
        kind=AgentJobEventKind.RUNNING,
        observed_at=now + timedelta(seconds=1),
        telemetry=AgentTelemetry(
            input_tokens=100,
            output_tokens=200,
            total_tokens=300,
            context_tokens=1200,
            context_limit=4096,
            agent_count=2,
        ),
    )
    events_map[(job_a_snap.id, user_a_auth.user_id)] = (ev_a1, ev_a2)

    user_a_resources = UserAResources(
        auth=user_a_auth,
        target_concept_id=c_a1.id,
        prereq_concept_id=c_a2.id,
        edge_id=edge_a.id,
        lesson_plan_id=plan_a_id,
        document_id=doc_a_snap.id,
        document_display_name="user_a_confidential.txt",
        document_storage_key=doc_a_receipt.storage_key,
        document_content=doc_a_content,
        job_id=job_a_snap.id,
        events=(ev_a1, ev_a2),
        artifact_id=artifact_a_id,
    )

    # 4. Seed domain resources for User B
    with store.begin() as session:
        graph_repo_b = GraphRepository(session, owner_id=user_b_auth.user_id)
        c_b1 = graph_repo_b.create_concept(
            title="User B Target Concept",
            description="User B target concept description",
        )
        c_b2 = graph_repo_b.create_concept(
            title="User B Prereq Concept",
            description="User B prereq concept description",
        )
        edge_b = graph_repo_b.add_edge(
            source_id=c_b2.id,
            target_id=c_b1.id,
            edge_type=EdgeType.PREREQUISITE_OF,
        )

        learner_repo_b = LearnerRepository(session, owner_id=user_b_auth.user_id)
        learner_repo_b.record_observation(
            concept_id=c_b1.id,
            dimension="recognition",
            state="assessed",
            description="User B assessed recognition description",
            evidence=[
                Evidence(
                    kind="observation",
                    reasoning="User B demonstrated recognition",
                )
            ],
        )

        plan_b_id = uuid.uuid4()
        plan_b_orm = LessonPlan(
            id=plan_b_id,
            owner_id=user_b_auth.user_id,
            title="User B Foundations Plan",
            target_concept_id=c_b1.id,
        )
        session.add(plan_b_orm)
        session.flush()
        graph_repo_b.add_plan_member(plan_id=plan_b_id, concept_id=c_b2.id)

        job_repo_b = AgentJobRepository(session, owner_id=user_b_auth.user_id)
        job_b_snap = job_repo_b.create(
            role="planner",
            max_turns=5,
            max_requested_output_tokens=2500,
        )

        artifact_repo_b = ArtifactRepository(session, owner_id=user_b_auth.user_id)
        artifact_b_id = uuid.uuid4()
        artifact_repo_b.create(
            artifact_kind=ArtifactKind.DOCUMENT.value,
            media_type="text/plain",
            byte_size=1024,
            sha256_digest="b" * 64,
            storage_key="artifacts/user_b/doc.txt",
            concept_id=c_b1.id,
            lesson_plan_id=plan_b_id,
            artifact_id=artifact_b_id,
            version=1,
            source_type=ArtifactSourceType.GENERATED.value,
            metadata={"title": "Doc B"},
        )

    doc_b_content = b"Public text for user B"
    doc_b_digest = hashlib.sha256(doc_b_content).hexdigest()
    doc_b_receipt = storage.publish(user_b_auth.user_id, doc_b_content)
    with store.begin() as session:
        doc_repo_b = DocumentRepository(session, owner_id=user_b_auth.user_id)
        doc_b_snap = doc_repo_b.create(
            display_name="user_b_notes.txt",
            media_type="text/plain",
            byte_size=len(doc_b_content),
            sha256_digest=doc_b_digest,
            storage_key=doc_b_receipt.storage_key,
        )

    ev_b1 = create_agent_job_event(
        sequence=1,
        job_id=job_b_snap.id,
        role="planner",
        kind=AgentJobEventKind.QUEUED,
        observed_at=now,
    )
    events_map[(job_b_snap.id, user_b_auth.user_id)] = (ev_b1,)

    user_b_resources = UserBResources(
        auth=user_b_auth,
        target_concept_id=c_b1.id,
        prereq_concept_id=c_b2.id,
        edge_id=edge_b.id,
        lesson_plan_id=plan_b_id,
        document_id=doc_b_snap.id,
        document_display_name="user_b_notes.txt",
        document_storage_key=doc_b_receipt.storage_key,
        document_content=doc_b_content,
        job_id=job_b_snap.id,
        events=(ev_b1,),
        artifact_id=artifact_b_id,
    )

    return OwnershipMatrixSeedData(
        user_a=user_a_resources,
        user_b=user_b_resources,
        user_c_empty=user_c_auth,
        events_map=events_map,
    )


@pytest.fixture
def client_and_app(
    store: sessionmaker[Session],
    storage: DocumentStorageService,
    seed_data: OwnershipMatrixSeedData,
):
    """Initialize FastAPI application with database and storage dependencies."""
    settings = AuthSettings(bootstrap_token=SecretStr(BOOTSTRAP))
    application = create_app(
        auth_session_factory=store,
        auth_settings=settings,
        document_storage_service=storage,
    )

    def event_source(job_id: UUID, owner_id: UUID):
        return seed_data.events_map.get((job_id, owner_id), ())

    application.state.agent_job_event_source = event_source

    with TestClient(application, client=("127.0.0.1", 50000)) as client:
        yield client, application


def assert_safe_response(
    response,
    expected_status: int,
    expected_detail: str | None = None,
    *,
    allow_canaries: bool = False,
) -> None:
    """Verify headers and fixed errors; authorized owner responses may contain their own fixtures."""
    assert response.status_code == expected_status
    assert response.headers.get("cache-control") == "no-store"
    assert response.headers.get("pragma") == "no-cache"
    assert "set-cookie" not in response.headers

    if not allow_canaries:
        for canary in ALL_CANARIES:
            assert canary not in response.text, f"Information leakage detected: {canary} found in response body"
            for h_key, h_val in response.headers.items():
                assert canary not in h_val, f"Information leakage detected: {canary} found in header {h_key}"

    if expected_detail is not None:
        assert response.json() == {"detail": expected_detail}
    if expected_status == 401:
        assert response.headers.get("www-authenticate") == "Bearer"


# =============================================================================
# 1. Authentication & Principal Identity Isolation
# =============================================================================

def test_auth_me_principal_identity_isolation(
    client_and_app,
    seed_data: OwnershipMatrixSeedData,
) -> None:
    """Verify session tokens strictly resolve to their respective user identities."""
    client, _ = client_and_app

    # User A session
    resp_a = client.get("/api/v1/auth/me", headers={"Authorization": f"Bearer {seed_data.user_a.auth.token}"})
    assert_safe_response(resp_a, 200)
    data_a = resp_a.json()
    assert data_a["user_id"] == str(seed_data.user_a.auth.user_id)
    assert data_a["username"] == "user_a"

    # User B session
    resp_b = client.get("/api/v1/auth/me", headers={"Authorization": f"Bearer {seed_data.user_b.auth.token}"})
    assert_safe_response(resp_b, 200)
    data_b = resp_b.json()
    assert data_b["user_id"] == str(seed_data.user_b.auth.user_id)
    assert data_b["username"] == "user_b"

    # Unauthenticated / invalid token
    resp_unauth = client.get("/api/v1/auth/me")
    assert_safe_response(resp_unauth, 401, "Authentication required")

    resp_invalid = client.get("/api/v1/auth/me", headers={"Authorization": "Bearer invalid_session_token_12345"})
    assert_safe_response(resp_invalid, 401, "Authentication required")


# =============================================================================
# 2. Knowledge Graph Concepts & Neighborhood IDOR Regression
# =============================================================================

def test_graph_concept_detail_idor_foreign_and_nonexistent_indistinguishable(
    client_and_app,
    seed_data: OwnershipMatrixSeedData,
) -> None:
    """Assert User B cannot access User A concept detail; foreign and missing are indistinguishable."""
    client, _ = client_and_app
    headers_b = {"Authorization": f"Bearer {seed_data.user_b.auth.token}"}
    foreign_id = str(seed_data.user_a.target_concept_id)
    nonexistent_id = str(uuid.uuid4())

    # User A can access own concept
    resp_a = client.get(
        f"/api/v1/graph/concepts/{foreign_id}",
        headers={"Authorization": f"Bearer {seed_data.user_a.auth.token}"},
    )
    assert_safe_response(resp_a, 200, allow_canaries=True)
    assert resp_a.json()["id"] == foreign_id

    # User B requests User A's concept (foreign)
    resp_foreign = client.get(f"/api/v1/graph/concepts/{foreign_id}", headers=headers_b)
    assert_safe_response(resp_foreign, 404, "Graph concept not found")

    # User B requests nonexistent concept
    resp_missing = client.get(f"/api/v1/graph/concepts/{nonexistent_id}", headers=headers_b)
    assert_safe_response(resp_missing, 404, "Graph concept not found")

    # Strict indistinguishability
    assert resp_foreign.status_code == resp_missing.status_code
    assert resp_foreign.json() == resp_missing.json()
    assert resp_foreign.headers.get("cache-control") == resp_missing.headers.get("cache-control")


def test_graph_concepts_list_and_cursor_boundary_isolation(
    client_and_app,
    seed_data: OwnershipMatrixSeedData,
) -> None:
    """Assert User B only lists owned concepts; foreign cursor bounds caller items without leakage."""
    client, _ = client_and_app
    headers_b = {"Authorization": f"Bearer {seed_data.user_b.auth.token}"}
    headers_c = {"Authorization": f"Bearer {seed_data.user_c_empty.token}"}

    # User B lists concepts
    resp_b = client.get("/api/v1/graph/concepts", headers=headers_b)
    assert_safe_response(resp_b, 200)
    items_b = resp_b.json()["items"]
    b_ids = {it["id"] for it in items_b}
    assert str(seed_data.user_b.target_concept_id) in b_ids
    assert str(seed_data.user_b.prereq_concept_id) in b_ids
    assert str(seed_data.user_a.target_concept_id) not in b_ids
    assert str(seed_data.user_a.prereq_concept_id) not in b_ids

    # User C (empty) lists concepts
    resp_c = client.get("/api/v1/graph/concepts", headers=headers_c)
    assert_safe_response(resp_c, 200)
    assert resp_c.json() == {"items": [], "next_cursor": None}

    # Keyset boundary using foreign concept ID
    foreign_cursor = encode_graph_cursor(seed_data.user_a.target_concept_id)
    resp_cursor = client.get(f"/api/v1/graph/concepts?cursor={foreign_cursor}", headers=headers_b)
    assert_safe_response(resp_cursor, 200)
    for it in resp_cursor.json()["items"]:
        assert UUID(it["id"]) > seed_data.user_a.target_concept_id
        assert it["id"] != str(seed_data.user_a.target_concept_id)


def test_graph_concept_neighborhood_idor_and_cross_owner_boundary(
    client_and_app,
    seed_data: OwnershipMatrixSeedData,
) -> None:
    """Assert User B cannot traverse from User A concept; traversal never leaks cross-owner nodes."""
    client, _ = client_and_app
    headers_b = {"Authorization": f"Bearer {seed_data.user_b.auth.token}"}
    foreign_id = str(seed_data.user_a.target_concept_id)
    nonexistent_id = str(uuid.uuid4())

    # User A traverses own neighborhood
    resp_a = client.get(
        f"/api/v1/graph/concepts/{foreign_id}/neighborhood",
        headers={"Authorization": f"Bearer {seed_data.user_a.auth.token}"},
    )
    assert_safe_response(resp_a, 200, allow_canaries=True)
    a_node_ids = {n["id"] for n in resp_a.json()["nodes"]}
    assert foreign_id in a_node_ids
    assert str(seed_data.user_a.prereq_concept_id) in a_node_ids

    # User B requests neighborhood of User A's concept
    resp_foreign = client.get(f"/api/v1/graph/concepts/{foreign_id}/neighborhood", headers=headers_b)
    assert_safe_response(resp_foreign, 404, "Graph concept not found")

    # User B requests nonexistent neighborhood
    resp_missing = client.get(f"/api/v1/graph/concepts/{nonexistent_id}/neighborhood", headers=headers_b)
    assert_safe_response(resp_missing, 404, "Graph concept not found")

    assert resp_foreign.status_code == resp_missing.status_code
    assert resp_foreign.json() == resp_missing.json()

    # User B traverses own neighborhood - must contain ONLY User B nodes/edges
    b_start_id = str(seed_data.user_b.target_concept_id)
    resp_b_neigh = client.get(f"/api/v1/graph/concepts/{b_start_id}/neighborhood", headers=headers_b)
    assert_safe_response(resp_b_neigh, 200)
    b_nodes = resp_b_neigh.json()["nodes"]
    b_edges = resp_b_neigh.json()["edges"]
    for n in b_nodes:
        assert n["id"] not in a_node_ids
    for e in b_edges:
        assert e["id"] != str(seed_data.user_a.edge_id)


# =============================================================================
# 3. Learner Model Qualitative State IDOR Regression
# =============================================================================

def test_learner_state_idor_and_blob_protection(
    client_and_app,
    seed_data: OwnershipMatrixSeedData,
) -> None:
    """Assert User B cannot access User A's qualitative learner state or dimension descriptions."""
    client, _ = client_and_app
    headers_b = {"Authorization": f"Bearer {seed_data.user_b.auth.token}"}
    foreign_id = str(seed_data.user_a.target_concept_id)
    nonexistent_id = str(uuid.uuid4())

    # User A reads own learner state
    resp_a = client.get(
        f"/api/v1/graph/concepts/{foreign_id}/learner",
        headers={"Authorization": f"Bearer {seed_data.user_a.auth.token}"},
    )
    assert_safe_response(resp_a, 200, allow_canaries=True)
    rec_dim = resp_a.json()["dimensions"]["recognition"]
    assert rec_dim["state"] == "assessed"
    assert CANARY_A_LEARNER in rec_dim["description"]

    # User B requests User A's learner state
    resp_foreign = client.get(f"/api/v1/graph/concepts/{foreign_id}/learner", headers=headers_b)
    assert_safe_response(resp_foreign, 404, "Learner concept not found")

    # User B requests nonexistent concept learner state
    resp_missing = client.get(f"/api/v1/graph/concepts/{nonexistent_id}/learner", headers=headers_b)
    assert_safe_response(resp_missing, 404, "Learner concept not found")

    # Strict indistinguishability and zero canary leakage
    assert resp_foreign.status_code == resp_missing.status_code
    assert resp_foreign.json() == resp_missing.json()


# =============================================================================
# 4. Lesson Plan Catalog & Subgraph IDOR Regression
# =============================================================================

def test_lesson_plan_catalog_list_and_cursor_boundary_isolation(
    client_and_app,
    seed_data: OwnershipMatrixSeedData,
) -> None:
    """Assert User B only lists owned plans; foreign cursor bounds caller items without leakage."""
    client, _ = client_and_app
    headers_b = {"Authorization": f"Bearer {seed_data.user_b.auth.token}"}
    headers_c = {"Authorization": f"Bearer {seed_data.user_c_empty.token}"}

    # User B lists plans
    resp_b = client.get("/api/v1/lesson-plans", headers=headers_b)
    assert_safe_response(resp_b, 200)
    items_b = resp_b.json()["items"]
    b_plan_ids = {it["id"] for it in items_b}
    assert str(seed_data.user_b.lesson_plan_id) in b_plan_ids
    assert str(seed_data.user_a.lesson_plan_id) not in b_plan_ids

    # User C (empty) lists plans
    resp_c = client.get("/api/v1/lesson-plans", headers=headers_c)
    assert_safe_response(resp_c, 200)
    assert resp_c.json() == {"items": [], "next_cursor": None}

    # Keyset boundary using foreign plan ID
    foreign_cursor = encode_graph_cursor(seed_data.user_a.lesson_plan_id)
    resp_cursor = client.get(f"/api/v1/lesson-plans?cursor={foreign_cursor}", headers=headers_b)
    assert_safe_response(resp_cursor, 200)
    for it in resp_cursor.json()["items"]:
        assert UUID(it["id"]) > seed_data.user_a.lesson_plan_id
        assert it["id"] != str(seed_data.user_a.lesson_plan_id)


def test_lesson_plan_subgraph_idor_foreign_and_nonexistent_indistinguishable(
    client_and_app,
    seed_data: OwnershipMatrixSeedData,
) -> None:
    """Assert User B cannot access User A's lesson plan subgraph; foreign and missing are indistinguishable."""
    client, _ = client_and_app
    headers_b = {"Authorization": f"Bearer {seed_data.user_b.auth.token}"}
    foreign_id = str(seed_data.user_a.lesson_plan_id)
    nonexistent_id = str(uuid.uuid4())

    # User A reads own subgraph
    resp_a = client.get(
        f"/api/v1/lesson-plans/{foreign_id}/subgraph",
        headers={"Authorization": f"Bearer {seed_data.user_a.auth.token}"},
    )
    assert_safe_response(resp_a, 200, allow_canaries=True)
    subgraph = resp_a.json()
    assert subgraph["plan"]["id"] == foreign_id
    assert subgraph["plan"]["target_concept_id"] == str(seed_data.user_a.target_concept_id)

    # User B requests User A's subgraph
    resp_foreign = client.get(f"/api/v1/lesson-plans/{foreign_id}/subgraph", headers=headers_b)
    assert_safe_response(resp_foreign, 404, "Lesson plan not found")

    # User B requests nonexistent subgraph
    resp_missing = client.get(f"/api/v1/lesson-plans/{nonexistent_id}/subgraph", headers=headers_b)
    assert_safe_response(resp_missing, 404, "Lesson plan not found")

    assert resp_foreign.status_code == resp_missing.status_code
    assert resp_foreign.json() == resp_missing.json()


# =============================================================================
# 5. Document Metadata, Content, Deletion, and Name Scoping IDOR Regression
# =============================================================================

def test_document_metadata_and_content_idor_and_indistinguishability(
    client_and_app,
    seed_data: OwnershipMatrixSeedData,
) -> None:
    """Assert User B cannot read User A document metadata or private content bytes."""
    client, _ = client_and_app
    headers_b = {"Authorization": f"Bearer {seed_data.user_b.auth.token}"}
    foreign_id = str(seed_data.user_a.document_id)
    nonexistent_id = str(uuid.uuid4())

    # User A reads own document metadata & content
    resp_a_meta = client.get(
        f"/api/v1/documents/{foreign_id}",
        headers={"Authorization": f"Bearer {seed_data.user_a.auth.token}"},
    )
    assert_safe_response(resp_a_meta, 200, allow_canaries=True)
    assert resp_a_meta.json()["id"] == foreign_id

    resp_a_content = client.get(
        f"/api/v1/documents/{foreign_id}/content",
        headers={"Authorization": f"Bearer {seed_data.user_a.auth.token}"},
    )
    assert resp_a_content.status_code == 200
    assert resp_a_content.content == seed_data.user_a.document_content

    # User B requests User A's document metadata
    resp_meta_foreign = client.get(f"/api/v1/documents/{foreign_id}", headers=headers_b)
    assert_safe_response(resp_meta_foreign, 404, "Document not found")

    resp_meta_missing = client.get(f"/api/v1/documents/{nonexistent_id}", headers=headers_b)
    assert_safe_response(resp_meta_missing, 404, "Document not found")

    assert resp_meta_foreign.status_code == resp_meta_missing.status_code
    assert resp_meta_foreign.json() == resp_meta_missing.json()

    # User B requests User A's document content
    resp_content_foreign = client.get(f"/api/v1/documents/{foreign_id}/content", headers=headers_b)
    assert_safe_response(resp_content_foreign, 404, "Document not found")

    resp_content_missing = client.get(f"/api/v1/documents/{nonexistent_id}/content", headers=headers_b)
    assert_safe_response(resp_content_missing, 404, "Document not found")

    assert resp_content_foreign.status_code == resp_content_missing.status_code
    assert resp_content_foreign.json() == resp_content_missing.json()


def test_document_list_and_cursor_boundary_isolation(
    client_and_app,
    seed_data: OwnershipMatrixSeedData,
) -> None:
    """Assert User B only lists owned documents; foreign cursor bounds caller items without leakage."""
    client, _ = client_and_app
    headers_b = {"Authorization": f"Bearer {seed_data.user_b.auth.token}"}
    headers_c = {"Authorization": f"Bearer {seed_data.user_c_empty.token}"}

    # User B lists documents
    resp_b = client.get("/api/v1/documents", headers=headers_b)
    assert_safe_response(resp_b, 200)
    items_b = resp_b.json()["items"]
    b_doc_ids = {it["id"] for it in items_b}
    assert str(seed_data.user_b.document_id) in b_doc_ids
    assert str(seed_data.user_a.document_id) not in b_doc_ids

    # User C (empty) lists documents
    resp_c = client.get("/api/v1/documents", headers=headers_c)
    assert_safe_response(resp_c, 200)
    assert resp_c.json() == {"items": [], "next_cursor": None}

    # Cursor boundary using foreign document ID
    foreign_cursor = encode_graph_cursor(seed_data.user_a.document_id)
    resp_cursor = client.get(f"/api/v1/documents?cursor={foreign_cursor}", headers=headers_b)
    assert_safe_response(resp_cursor, 200)
    for it in resp_cursor.json()["items"]:
        assert UUID(it["id"]) > seed_data.user_a.document_id
        assert it["id"] != str(seed_data.user_a.document_id)


def test_document_delete_idor_and_tampering_prevention(
    client_and_app,
    store: sessionmaker[Session],
    storage: DocumentStorageService,
    seed_data: OwnershipMatrixSeedData,
) -> None:
    """Assert User B cannot delete User A's document; resource and stored bytes remain intact."""
    client, _ = client_and_app
    headers_b = {"Authorization": f"Bearer {seed_data.user_b.auth.token}"}
    foreign_id = str(seed_data.user_a.document_id)
    nonexistent_id = str(uuid.uuid4())

    # User B attempts to delete User A's document
    resp_del_foreign = client.delete(f"/api/v1/documents/{foreign_id}", headers=headers_b)
    assert_safe_response(resp_del_foreign, 404, "Document not found")

    resp_del_missing = client.delete(f"/api/v1/documents/{nonexistent_id}", headers=headers_b)
    assert_safe_response(resp_del_missing, 404, "Document not found")

    assert resp_del_foreign.status_code == resp_del_missing.status_code
    assert resp_del_foreign.json() == resp_del_missing.json()

    # Verify User A's document still exists in DB and storage
    with store() as session:
        repo_a = DocumentRepository(session, owner_id=seed_data.user_a.auth.user_id)
        snap_a = repo_a.get(seed_data.user_a.document_id)
        assert snap_a.display_name == seed_data.user_a.document_display_name
        assert storage.exists(seed_data.user_a.auth.user_id, snap_a.storage_key)
        assert storage.read(seed_data.user_a.auth.user_id, snap_a.storage_key) == seed_data.user_a.document_content


def test_document_display_name_owner_scoping_no_cross_tenant_enumeration(
    client_and_app,
    seed_data: OwnershipMatrixSeedData,
) -> None:
    """Assert document display names are scoped to owner_id; User B can upload same name without collision."""
    client, _ = client_and_app
    headers_b = {
        "Authorization": f"Bearer {seed_data.user_b.auth.token}",
        "Content-Type": "text/plain",
        "Content-Length": "12",
    }
    shared_display_name = seed_data.user_a.document_display_name

    # User B uploads document with the exact same display name as User A's document
    resp_upload_b = client.post(
        f"/api/v1/documents?display_name={shared_display_name}",
        content=b"hello user b",
        headers=headers_b,
    )
    assert_safe_response(resp_upload_b, 201)
    new_doc_b = resp_upload_b.json()
    assert new_doc_b["display_name"] == shared_display_name
    assert new_doc_b["id"] != str(seed_data.user_a.document_id)

    # User B attempting to upload a second document with User B's own existing display name returns 409
    resp_dup_b = client.post(
        f"/api/v1/documents?display_name={shared_display_name}",
        content=b"hello user b",
        headers=headers_b,
    )
    assert_safe_response(resp_dup_b, 409, "Document already exists")


# =============================================================================
# 6. AgentJob Lifecycle & Events Telemetry IDOR Regression
# =============================================================================

def test_agent_job_crud_idor_and_tampering_prevention(
    client_and_app,
    store: sessionmaker[Session],
    seed_data: OwnershipMatrixSeedData,
) -> None:
    """Assert User B cannot read or cancel User A's agent job; job state remains intact."""
    client, _ = client_and_app
    headers_b = {"Authorization": f"Bearer {seed_data.user_b.auth.token}"}
    foreign_id = str(seed_data.user_a.job_id)
    nonexistent_id = str(uuid.uuid4())

    # User A reads own job
    resp_a = client.get(
        f"/api/v1/agent-jobs/{foreign_id}",
        headers={"Authorization": f"Bearer {seed_data.user_a.auth.token}"},
    )
    assert_safe_response(resp_a, 200, allow_canaries=True)
    assert resp_a.json()["id"] == foreign_id

    # User B requests User A's job
    resp_foreign = client.get(f"/api/v1/agent-jobs/{foreign_id}", headers=headers_b)
    assert_safe_response(resp_foreign, 404, "Agent job not found")

    resp_missing = client.get(f"/api/v1/agent-jobs/{nonexistent_id}", headers=headers_b)
    assert_safe_response(resp_missing, 404, "Agent job not found")

    assert resp_foreign.status_code == resp_missing.status_code
    assert resp_foreign.json() == resp_missing.json()

    # User B attempts to cancel User A's job
    resp_cancel_foreign = client.post(f"/api/v1/agent-jobs/{foreign_id}/cancel", headers=headers_b)
    assert_safe_response(resp_cancel_foreign, 404, "Agent job not found")

    resp_cancel_missing = client.post(f"/api/v1/agent-jobs/{nonexistent_id}/cancel", headers=headers_b)
    assert_safe_response(resp_cancel_missing, 404, "Agent job not found")

    assert resp_cancel_foreign.status_code == resp_cancel_missing.status_code
    assert resp_cancel_foreign.json() == resp_cancel_missing.json()

    # Verify User A's job is not cancelled
    with store() as session:
        repo_a = AgentJobRepository(session, owner_id=seed_data.user_a.auth.user_id)
        snap_a = repo_a.get(seed_data.user_a.job_id)
        assert snap_a.cancel_requested is False

    # User B lists jobs - User A's job absent
    resp_list_b = client.get("/api/v1/agent-jobs", headers=headers_b)
    assert_safe_response(resp_list_b, 200)
    b_job_ids = {it["id"] for it in resp_list_b.json()["items"]}
    assert foreign_id not in b_job_ids
    assert str(seed_data.user_b.job_id) in b_job_ids

    # Keyset boundary using foreign job ID
    foreign_cursor = encode_graph_cursor(seed_data.user_a.job_id)
    resp_cursor = client.get(f"/api/v1/agent-jobs?cursor={foreign_cursor}", headers=headers_b)
    assert_safe_response(resp_cursor, 200)
    for it in resp_cursor.json()["items"]:
        assert UUID(it["id"]) > seed_data.user_a.job_id
        assert it["id"] != foreign_id


def test_agent_job_events_idor_and_telemetry_isolation(
    client_and_app,
    seed_data: OwnershipMatrixSeedData,
) -> None:
    """Assert User B cannot access events or telemetry from User A's agent job."""
    client, _ = client_and_app
    headers_b = {"Authorization": f"Bearer {seed_data.user_b.auth.token}"}
    foreign_id = str(seed_data.user_a.job_id)
    nonexistent_id = str(uuid.uuid4())

    # User A reads own job events
    resp_a = client.get(
        f"/api/v1/agent-jobs/{foreign_id}/events",
        headers={"Authorization": f"Bearer {seed_data.user_a.auth.token}"},
    )
    assert_safe_response(resp_a, 200, allow_canaries=True)
    events_a = resp_a.json()["items"]
    assert len(events_a) == 2
    assert events_a[1]["telemetry"]["context_tokens"] == 1200

    # User B queries events for User A's job
    resp_foreign = client.get(f"/api/v1/agent-jobs/{foreign_id}/events", headers=headers_b)
    assert_safe_response(resp_foreign, 404, "Agent job not found")

    resp_missing = client.get(f"/api/v1/agent-jobs/{nonexistent_id}/events", headers=headers_b)
    assert_safe_response(resp_missing, 404, "Agent job not found")

    assert resp_foreign.status_code == resp_missing.status_code
    assert resp_foreign.json() == resp_missing.json()

    # User B queries with replay / filter query parameters on User A's job
    for q in ("replay=true", "terminal=true", "after_sequence=0", "limit=10"):
        resp_q = client.get(f"/api/v1/agent-jobs/{foreign_id}/events?{q}", headers=headers_b)
        assert_safe_response(resp_q, 404, "Agent job not found")


# =============================================================================
# 7. Artifact Metadata Persistence & Cross-Owner Isolation
# =============================================================================

def test_artifact_metadata_ownership_isolation_and_redaction(
    store: sessionmaker[Session],
    seed_data: OwnershipMatrixSeedData,
) -> None:
    """Verify ArtifactRepository enforces cross-owner isolation, versioning, and sensitive redaction.

    NOTE ON API ARCHITECTURE:
    The Saraswati HTTP API does not currently expose an /api/v1/artifacts router.
    Artifact metadata persistence and ownership isolation are enforced at the repository
    boundary in saraswati_db.artifact_repository. This test exercises the complete
    cross-resource matrix directly against the PostgreSQL repository layer.
    """
    foreign_artifact_id = seed_data.user_a.artifact_id
    nonexistent_artifact_id = uuid.uuid4()

    with store.begin() as session:
        repo_a = ArtifactRepository(session, owner_id=seed_data.user_a.auth.user_id)
        repo_b = ArtifactRepository(session, owner_id=seed_data.user_b.auth.user_id)

        # 1. User A can retrieve own artifact
        snap_a = repo_a.get(foreign_artifact_id)
        assert snap_a.artifact_id == foreign_artifact_id
        assert snap_a.metadata is not None
        assert CANARY_A_ARTIFACT in snap_a.metadata["title"]

        # 2. User B cannot get User A artifact by artifact_id or row id
        with pytest.raises(ArtifactNotFoundError, match="^Artifact not found$"):
            repo_b.get(foreign_artifact_id)

        with pytest.raises(ArtifactNotFoundError, match="^Artifact not found$"):
            repo_b.get(nonexistent_artifact_id)

        with pytest.raises(ArtifactNotFoundError, match="^Artifact not found$"):
            repo_b.get_version(foreign_artifact_id, version=1)

        with pytest.raises(ArtifactNotFoundError, match="^Artifact not found$"):
            repo_b.get_latest_version(foreign_artifact_id)

        with pytest.raises(ArtifactNotFoundError, match="^Artifact not found$"):
            repo_b.list_versions(foreign_artifact_id)

        # 3. User B listing artifacts never includes User A artifacts
        items_b = repo_b.list()
        b_art_ids = {it.artifact_id for it in items_b}
        assert foreign_artifact_id not in b_art_ids
        assert seed_data.user_b.artifact_id in b_art_ids

        # 4. User B keyset listing with foreign after_id bounds only User B items
        bounded_b = repo_b.list(after_id=snap_a.id)
        for it in bounded_b:
            assert it.id > snap_a.id
            assert it.owner_id == seed_data.user_b.auth.user_id

        # 5. User B cannot delete User A's artifact
        with pytest.raises(ArtifactNotFoundError, match="^Artifact not found$"):
            repo_b.delete(foreign_artifact_id)

        # Confirm User A's artifact is intact
        assert repo_a.get(foreign_artifact_id).artifact_id == foreign_artifact_id

        # 6. Cross-owner entity references are strictly rejected
        # User A attempting to create artifact referencing User B's concept
        with pytest.raises(ArtifactConceptNotFoundError, match="^Concept not found$"):
            repo_a.create(
                artifact_kind=ArtifactKind.DIAGRAM.value,
                media_type="image/svg+xml",
                byte_size=100,
                sha256_digest="c" * 64,
                storage_key="artifacts/cross_concept.svg",
                concept_id=seed_data.user_b.target_concept_id,  # Foreign concept!
                source_type=ArtifactSourceType.GENERATED.value,
            )

        # User A attempting to create artifact referencing User B's lesson plan
        with pytest.raises(ArtifactNotFoundError, match="^Lesson plan not found$"):
            repo_a.create(
                artifact_kind=ArtifactKind.DIAGRAM.value,
                media_type="image/svg+xml",
                byte_size=100,
                sha256_digest="d" * 64,
                storage_key="artifacts/cross_plan.svg",
                lesson_plan_id=seed_data.user_b.lesson_plan_id,  # Foreign lesson plan!
                source_type=ArtifactSourceType.GENERATED.value,
            )

        # 7. Sensitive metadata leakage protection
        for bad_key in (
            "prompt",
            "system_prompt",
            "user_prompt",
            "bearer_token",
            "auth_token",
            "learner_blob",
            "storage_path",
            "secret_key",
        ):
            with pytest.raises(ArtifactValidationError, match="^Invalid artifact metadata$"):
                repo_a.create(
                    artifact_kind=ArtifactKind.DIAGRAM.value,
                    media_type="image/svg+xml",
                    byte_size=100,
                    sha256_digest="e" * 64,
                    storage_key="artifacts/bad_meta.svg",
                    source_type=ArtifactSourceType.GENERATED.value,
                    metadata={bad_key: "forbidden_payload"},
                )

        # Sensitive value patterns (bearer tokens, private keys)
        with pytest.raises(ArtifactValidationError, match="^Invalid artifact metadata$"):
            repo_a.create(
                artifact_kind=ArtifactKind.DIAGRAM.value,
                media_type="image/svg+xml",
                byte_size=100,
                sha256_digest="f" * 64,
                storage_key="artifacts/bad_val.svg",
                source_type=ArtifactSourceType.GENERATED.value,
                metadata={"info": "Bearer some_secret_session_token_123"},
            )


# =============================================================================
# 8. Cross-Cutting Fixed Error Responses & Header Conformance
# =============================================================================

def test_cross_cutting_no_store_and_auth_headers(
    client_and_app,
    seed_data: OwnershipMatrixSeedData,
) -> None:
    """Assert all protected endpoints enforce 401 with WWW-Authenticate and Cache-Control: no-store."""
    client, _ = client_and_app
    dummy_id = str(uuid.uuid4())

    endpoints = [
        ("GET", "/api/v1/graph/concepts"),
        ("GET", f"/api/v1/graph/concepts/{dummy_id}"),
        ("GET", f"/api/v1/graph/concepts/{dummy_id}/neighborhood"),
        ("GET", f"/api/v1/graph/concepts/{dummy_id}/learner"),
        ("GET", "/api/v1/lesson-plans"),
        ("GET", f"/api/v1/lesson-plans/{dummy_id}/subgraph"),
        ("GET", "/api/v1/documents"),
        ("GET", f"/api/v1/documents/{dummy_id}"),
        ("GET", f"/api/v1/documents/{dummy_id}/content"),
        ("DELETE", f"/api/v1/documents/{dummy_id}"),
        ("GET", "/api/v1/agent-jobs"),
        ("GET", f"/api/v1/agent-jobs/{dummy_id}"),
        ("POST", f"/api/v1/agent-jobs/{dummy_id}/cancel"),
        ("GET", f"/api/v1/agent-jobs/{dummy_id}/events"),
    ]

    for method, path in endpoints:
        resp = client.request(method, path)
        assert_safe_response(resp, 401, "Authentication required")
        assert resp.headers.get("www-authenticate") == "Bearer"
