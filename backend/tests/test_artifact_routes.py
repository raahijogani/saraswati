"""Integration tests for owner-scoped artifact metadata routes."""

from __future__ import annotations

from dataclasses import dataclass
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
from saraswati_api.auth.schemas import AuthBootstrapRequest
from saraswati_api.auth.security import generate_session_token, hash_password, session_token_digest
from saraswati_api.auth.service import AuthService
from saraswati_api.main import create_app
from saraswati_db.artifact_repository import ArtifactRepository
from saraswati_db.auth_models import AuthBootstrapState, AuthCredential, AuthSession
from saraswati_db.auth_rate_models import AuthRateLimitBucket
from saraswati_db.auth_repository import AuthRepository
from saraswati_db.models import Artifact, Base, Concept, LessonPlan, User

BOOTSTRAP: Final[str] = "B" * 43
PASSWORD: Final[str] = "ArtifactMetadataPassword!42"
STORAGE_CANARY: Final[str] = "PRIVATE_STORAGE_KEY_CANARY_12345"
METADATA_CANARY: Final[str] = "PRIVATE_METADATA_CANARY_67890"
CITATION_CANARY: Final[str] = "PRIVATE_CITATION_CANARY_24680"

TABLES = [
    User.__table__,
    AuthCredential.__table__,
    AuthSession.__table__,
    AuthBootstrapState.__table__,
    AuthRateLimitBucket.__table__,
    Concept.__table__,
    LessonPlan.__table__,
    Artifact.__table__,
]


@dataclass(frozen=True)
class UserAuthData:
    user_id: UUID
    token: str


@dataclass(frozen=True)
class SeedData:
    user1: UserAuthData
    user2: UserAuthData
    user1_rows: tuple[UUID, UUID]
    user2_row: UUID
    series_id: UUID


@pytest.fixture
def store():
    engine = create_auth_engine()
    schema = "test_artifact_routes_" + uuid.uuid4().hex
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
    bootstrap_response = service.bootstrap(
        AuthBootstrapRequest(
            username="artifactuser1",
            password=SecretStr(PASSWORD),
            bootstrap_token=SecretStr(BOOTSTRAP),
        )
    )
    user1 = UserAuthData(
        user_id=bootstrap_response.user.user_id,
        token=bootstrap_response.access_token.get_secret_value(),
    )

    token2 = generate_session_token()
    user2_id = uuid.uuid4()
    with store.begin() as session:
        session.add(User(id=user2_id))
        session.add(
            AuthCredential(
                user_id=user2_id,
                username="artifactuser2",
                password_hash=hash_password(PASSWORD),
            )
        )
        session.flush()
        AuthRepository(session).create_session(
            user_id=user2_id,
            token_digest=session_token_digest(token2),
            expires_at=datetime.now(timezone.utc) + timedelta(hours=24),
        )
    user2 = UserAuthData(user_id=user2_id, token=token2)

    series_id = uuid.uuid4()
    with store.begin() as session:
        repo1 = ArtifactRepository(session, owner_id=user1.user_id)
        row1 = repo1.create(
            artifact_kind="diagram",
            media_type="image/svg+xml",
            byte_size=2048,
            sha256_digest="a" * 64,
            storage_key=f"artifacts/private/{STORAGE_CANARY}.svg",
            artifact_id=series_id,
            version=1,
            source_type="generated",
            source_citation_ids=[CITATION_CANARY],
            metadata={"title": METADATA_CANARY},
        )
        row2 = repo1.create(
            artifact_kind="diagram",
            media_type="image/svg+xml",
            byte_size=3072,
            sha256_digest="b" * 64,
            storage_key="artifacts/private/version-2.svg",
            artifact_id=series_id,
            version=2,
            source_type="uploaded",
            metadata={"title": "second version"},
        )
        repo2 = ArtifactRepository(session, owner_id=user2.user_id)
        row_b = repo2.create(
            artifact_kind="document",
            media_type="text/plain",
            byte_size=12,
            sha256_digest="c" * 64,
            storage_key="artifacts/user-2/document.txt",
            source_type="uploaded",
        )

    return SeedData(
        user1=user1,
        user2=user2,
        user1_rows=(row1.id, row2.id),
        user2_row=row_b.id,
        series_id=series_id,
    )


@pytest.fixture
def client(store: sessionmaker[Session], seed_data: SeedData):
    application = create_app(
        auth_session_factory=store,
        auth_settings=AuthSettings(bootstrap_token=SecretStr(BOOTSTRAP)),
    )
    with TestClient(application, client=("127.0.0.1", 50000)) as test_client:
        yield test_client


def _auth(user: UserAuthData) -> dict[str, str]:
    return {"Authorization": f"Bearer {user.token}"}


def assert_safe(response, status_code: int, detail: str | None = None) -> None:
    assert response.status_code == status_code
    assert response.headers.get("cache-control") == "no-store"
    assert response.headers.get("pragma") == "no-cache"
    assert "set-cookie" not in response.headers
    for canary in (STORAGE_CANARY, METADATA_CANARY, CITATION_CANARY):
        assert canary not in response.text
    if detail is not None:
        assert response.json() == {"detail": detail}
    if status_code == 401:
        assert response.headers.get("www-authenticate") == "Bearer"


def test_unauthenticated_artifact_reads_are_no_store(
    client: TestClient,
    seed_data: SeedData,
) -> None:
    for path in ("/api/v1/artifacts", f"/api/v1/artifacts/{seed_data.user1_rows[0]}"):
        assert_safe(
            client.get(path),
            401,
            "Authentication required",
        )


def test_owner_scoped_list_exact_row_read_and_private_field_redaction(
    client: TestClient,
    seed_data: SeedData,
) -> None:
    response_a = client.get("/api/v1/artifacts", headers=_auth(seed_data.user1))
    response_b = client.get("/api/v1/artifacts", headers=_auth(seed_data.user2))
    assert response_a.status_code == response_b.status_code == 200
    assert response_a.headers["cache-control"] == "no-store"
    assert response_a.headers["pragma"] == "no-cache"
    assert response_b.headers["cache-control"] == "no-store"
    assert response_b.headers["pragma"] == "no-cache"

    rows_a = response_a.json()["items"]
    rows_b = response_b.json()["items"]
    assert {row["id"] for row in rows_a} == {str(row_id) for row_id in seed_data.user1_rows}
    assert [row["id"] for row in rows_b] == [str(seed_data.user2_row)]
    assert {row["artifact_id"] for row in rows_a} == {str(seed_data.series_id)}
    assert sorted(row["version"] for row in rows_a) == [1, 2]

    expected_fields = {
        "id",
        "artifact_id",
        "version",
        "kind",
        "media_type",
        "byte_size",
        "source_type",
        "concept_id",
        "session_id",
        "lesson_plan_id",
        "created_at",
        "updated_at",
    }
    for row in rows_a:
        assert set(row) == expected_fields
        assert "owner_id" not in row
        assert "storage_key" not in row
        assert "metadata" not in row
        assert "source_citation_ids" not in row

    exact_v1 = client.get(
        f"/api/v1/artifacts/{seed_data.user1_rows[0]}",
        headers=_auth(seed_data.user1),
    )
    exact_v2 = client.get(
        f"/api/v1/artifacts/{seed_data.user1_rows[1]}",
        headers=_auth(seed_data.user1),
    )
    assert exact_v1.status_code == exact_v2.status_code == 200
    assert exact_v1.headers["cache-control"] == "no-store"
    assert exact_v1.headers["pragma"] == "no-cache"
    assert exact_v1.json()["id"] == str(seed_data.user1_rows[0])
    assert exact_v1.json()["version"] == 1
    assert exact_v2.json()["id"] == str(seed_data.user1_rows[1])
    assert exact_v2.json()["version"] == 2
    assert set(exact_v1.json()) == expected_fields
    for canary in (STORAGE_CANARY, METADATA_CANARY, CITATION_CANARY):
        assert canary not in exact_v1.text


def test_foreign_and_missing_exact_rows_are_indistinguishable(
    client: TestClient,
    seed_data: SeedData,
) -> None:
    foreign = client.get(
        f"/api/v1/artifacts/{seed_data.user1_rows[0]}",
        headers=_auth(seed_data.user2),
    )
    missing = client.get(
        f"/api/v1/artifacts/{uuid.uuid4()}",
        headers=_auth(seed_data.user2),
    )
    assert_safe(foreign, 404, "Artifact not found")
    assert_safe(missing, 404, "Artifact not found")
    assert foreign.json() == missing.json()
    assert foreign.headers["cache-control"] == missing.headers["cache-control"]
    assert foreign.headers["pragma"] == missing.headers["pragma"]


def test_list_bounds_cursor_and_filters(
    client: TestClient,
    seed_data: SeedData,
) -> None:
    headers = _auth(seed_data.user1)
    first_page = client.get(
        "/api/v1/artifacts?limit=1&kind=diagram&media_type=image%2Fsvg%2Bxml",
        headers=headers,
    )
    assert first_page.status_code == 200
    assert len(first_page.json()["items"]) == 1
    assert first_page.json()["next_cursor"] is not None

    next_page = client.get(
        "/api/v1/artifacts?limit=1&kind=diagram&media_type=image%2Fsvg%2Bxml"
        f"&cursor={first_page.json()['next_cursor']}",
        headers=headers,
    )
    assert next_page.status_code == 200
    assert len(next_page.json()["items"]) == 1
    assert next_page.json()["items"][0]["id"] != first_page.json()["items"][0]["id"]

    filtered = client.get(
        f"/api/v1/artifacts?limit=500&source_type=uploaded&artifact_id={seed_data.series_id}",
        headers=headers,
    )
    assert filtered.status_code == 200
    assert [row["version"] for row in filtered.json()["items"]] == [2]


def test_invalid_list_query_and_path_are_rejected_before_repository_access(
    client: TestClient,
    seed_data: SeedData,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def unexpected_list(*args, **kwargs):
        raise AssertionError("invalid query reached ArtifactRepository.list")

    def unexpected_get(*args, **kwargs):
        raise AssertionError("invalid path reached ArtifactRepository.get_by_id")

    monkeypatch.setattr(ArtifactRepository, "list", unexpected_list)
    monkeypatch.setattr(ArtifactRepository, "get_by_id", unexpected_get)

    headers = _auth(seed_data.user1)
    invalid_queries = (
        "?limit=0",
        "?limit=501",
        "?limit=001",
        "?limit=" + "1" * 300,
        "?unknown=value",
        "?limit=1&limit=2",
        "?cursor=invalid",
        f"?cursor=v1.abc&after_id={uuid.uuid4()}",
        f"?after_id={str(uuid.uuid4()).upper()}",
        f"?artifact_id={str(uuid.uuid4()).upper()}",
        f"?concept_id={str(uuid.uuid4()).upper()}",
        f"?session_id={str(uuid.uuid4()).upper()}",
        f"?lesson_plan_id={str(uuid.uuid4()).upper()}",
        "?kind=diagram&kind=diagram",
        "?kind=unknown",
        "?media_type=application%2Fbad",
        "?source_type=external",
    )
    for query in invalid_queries:
        assert_safe(
            client.get(f"/api/v1/artifacts{query}", headers=headers),
            400,
            "Invalid artifact request",
        )

    assert_safe(
        client.get(f"/api/v1/artifacts/{str(seed_data.user1_rows[0]).upper()}", headers=headers),
        400,
        "Invalid artifact request",
    )
    assert_safe(
        client.get(f"/api/v1/artifacts/{seed_data.user1_rows[0]}?unexpected=1", headers=headers),
        400,
        "Invalid artifact request",
    )
