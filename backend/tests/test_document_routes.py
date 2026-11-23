"""Integration tests for owner-scoped document upload/download metadata routes."""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Final
from unittest.mock import MagicMock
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
from saraswati_api.document_routes import create_document_router
from saraswati_api.document_storage import (
    MAX_DOCUMENT_UPLOAD_BYTES,
    DocumentStorageFailure,
    DocumentStorageService,
)
from saraswati_api.graph_cursors import encode_graph_cursor
from saraswati_api.main import create_app
from saraswati_db.auth_models import (
    AuthBootstrapState,
    AuthCredential,
    AuthSession,
)
from saraswati_db.auth_rate_models import AuthRateLimitBucket
from saraswati_db.auth_repository import AuthRepository
from saraswati_db.document_repository import DocumentRepository
from saraswati_db.models import Base, Document, DocumentChunk, DocumentExtractionJob, User

BOOTSTRAP: Final[str] = "B" * 43
PASSWORD: Final[str] = "LearningPassword!42"
CANARY: Final[str] = "PRIVATE_DOC_CANARY_SECRET_67890"

TABLES = [
    User.__table__,
    AuthCredential.__table__,
    AuthSession.__table__,
    AuthBootstrapState.__table__,
    AuthRateLimitBucket.__table__,
    Document.__table__,
    DocumentExtractionJob.__table__,
    DocumentChunk.__table__,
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
    schema = "test_document_routes_" + uuid.uuid4().hex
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
def storage(tmp_path: Path) -> DocumentStorageService:
    storage_root = tmp_path / "private_document_storage"
    return DocumentStorageService(storage_root)


@pytest.fixture
def seed_data(store: sessionmaker[Session]) -> SeedData:
    service = AuthService(store, AuthSettings(bootstrap_token=SecretStr(BOOTSTRAP)))

    boot_resp = service.bootstrap(
        AuthBootstrapRequest(
            username="docuser1",
            password=SecretStr(PASSWORD),
            bootstrap_token=SecretStr(BOOTSTRAP),
        )
    )
    user1 = UserAuthData(
        user_id=boot_resp.user.user_id,
        username="docuser1",
        token=boot_resp.access_token.get_secret_value(),
    )

    token2 = generate_session_token()
    user2_id = uuid.uuid4()
    with store.begin() as session:
        user2_orm = User(id=user2_id)
        session.add(user2_orm)
        cred2 = AuthCredential(
            user_id=user2_id,
            username="docuser2",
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
        username="docuser2",
        token=token2,
    )

    token3 = generate_session_token()
    user3_id = uuid.uuid4()
    with store.begin() as session:
        user3_orm = User(id=user3_id)
        session.add(user3_orm)
        cred3 = AuthCredential(
            user_id=user3_id,
            username="docuser3",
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
        username="docuser3",
        token=token3,
    )

    return SeedData(
        user1=user1,
        user2=user2,
        user3_empty=user3_empty,
    )


def make_client(
    store: sessionmaker[Session],
    storage: DocumentStorageService,
    *,
    factory_getter=None,
    principal_dep=None,
    storage_getter=None,
) -> tuple[TestClient, FastAPI]:
    service = AuthService(store, AuthSettings(bootstrap_token=SecretStr(BOOTSTRAP)))
    p_dep = principal_dep or build_auth_dependency(lambda: service)
    f_getter = factory_getter or (lambda: store)
    s_getter = storage_getter or (lambda: storage)
    router = create_document_router(
        require_principal=p_dep,
        get_session_factory=f_getter,
        get_storage_service=s_getter,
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


# =============================================================================
# 1. Construction and Configuration Validation
# =============================================================================

def test_router_construction_validation(storage: DocumentStorageService) -> None:
    def dummy_principal(request):
        return None

    def dummy_factory():
        return None

    with pytest.raises(ValueError, match="Invalid document router configuration"):
        create_document_router(
            require_principal="not-callable",  # type: ignore[arg-type]
            get_session_factory=dummy_factory,
            get_storage_service=storage,
        )

    with pytest.raises(ValueError, match="Invalid document router configuration"):
        create_document_router(
            require_principal=dummy_principal,
            get_session_factory="not-callable",  # type: ignore[arg-type]
            get_storage_service=storage,
        )

    with pytest.raises(ValueError, match="Invalid document router configuration"):
        create_document_router(
            require_principal=dummy_principal,
            get_session_factory=dummy_factory,
            get_storage_service="not-storage-and-not-callable",  # type: ignore[arg-type]
        )


# =============================================================================
# 2. Unauthenticated Access
# =============================================================================

def test_unauthenticated_endpoints(
    store: sessionmaker[Session],
    storage: DocumentStorageService,
) -> None:
    client, _ = make_client(store, storage)
    dummy_id = str(uuid.uuid4())

    r = client.post("/api/v1/documents?display_name=test.txt", content=b"hello", headers={"Content-Type": "text/plain", "Content-Length": "5"})
    assert_safe(r, 401, "Authentication required")

    r = client.get("/api/v1/documents")
    assert_safe(r, 401, "Authentication required")

    r = client.get(f"/api/v1/documents/{dummy_id}")
    assert_safe(r, 401, "Authentication required")

    r = client.get(f"/api/v1/documents/{dummy_id}/content")
    assert_safe(r, 401, "Authentication required")

    r = client.delete(f"/api/v1/documents/{dummy_id}")
    assert_safe(r, 401, "Authentication required")


# =============================================================================
# 3. Upload Validation & Header/Query Checks (Before DB/Storage)
# =============================================================================

def test_upload_query_and_name_validation(
    store: sessionmaker[Session],
    storage: DocumentStorageService,
    seed_data: SeedData,
) -> None:
    client, _ = make_client(store, storage)
    headers = {
        "Authorization": f"Bearer {seed_data.user1.token}",
        "Content-Type": "text/plain",
        "Content-Length": "5",
    }

    # Missing query param
    r = client.post("/api/v1/documents", content=b"hello", headers=headers)
    assert_safe(r, 400, "Invalid document request")

    # Unexpected query key
    r = client.post("/api/v1/documents?display_name=valid.txt&foo=bar", content=b"hello", headers=headers)
    assert_safe(r, 400, "Invalid document request")

    # Duplicate query key
    r = client.post("/api/v1/documents?display_name=a.txt&display_name=b.txt", content=b"hello", headers=headers)
    assert_safe(r, 400, "Invalid document request")

    # Oversized query string
    long_query = "display_name=" + "a" * 1050
    r = client.post(f"/api/v1/documents?{long_query}", content=b"hello", headers=headers)
    assert_safe(r, 400, "Invalid document request")

    # Empty display name
    r = client.post("/api/v1/documents?display_name=", content=b"hello", headers=headers)
    assert_safe(r, 400, "Invalid document request")

    # Invalid characters in display name
    for bad_char in ('/', '\\', ':', '*', '?', '"', '<', '>', '|'):
        r = client.post(f"/api/v1/documents?display_name=bad{bad_char}name.txt", content=b"hello", headers=headers)
        assert_safe(r, 400, "Invalid document request")

    # Leading or trailing dots/spaces
    for bad_name in (" leading.txt", "trailing.txt ", ".leading_dot.txt", "trailing_dot.txt."):
        r = client.post(f"/api/v1/documents?display_name={bad_name}", content=b"hello", headers=headers)
        assert_safe(r, 400, "Invalid document request")

    # Reserved device names
    for stem in ("CON", "PRN", "AUX", "NUL", "COM1", "LPT1"):
        r = client.post(f"/api/v1/documents?display_name={stem}.txt", content=b"hello", headers=headers)
        assert_safe(r, 400, "Invalid document request")


def test_upload_header_validation(
    store: sessionmaker[Session],
    storage: DocumentStorageService,
    seed_data: SeedData,
) -> None:
    client, _ = make_client(store, storage)
    auth = f"Bearer {seed_data.user1.token}"

    # Unsupported media types
    for media_type in ("image/png", "application/octet-stream", "text/html", "application/json"):
        r = client.post(
            "/api/v1/documents?display_name=doc.txt",
            content=b"hello",
            headers={"Authorization": auth, "Content-Type": media_type, "Content-Length": "5"},
        )
        assert_safe(r, 400, "Invalid document request")

    # Invalid Content-Length values
    for bad_len in ("-1", "0", "abc", "10.5", "999999999999999999999999999999"):
        r = client.post(
            "/api/v1/documents?display_name=doc.txt",
            content=b"hello",
            headers={"Authorization": auth, "Content-Type": "text/plain", "Content-Length": bad_len},
        )
        assert_safe(r, 400, "Invalid document request")


# =============================================================================
# 4. Successful Uploads & Media Type Normalization
# =============================================================================

def test_upload_text_plain_success(
    store: sessionmaker[Session],
    storage: DocumentStorageService,
    seed_data: SeedData,
) -> None:
    client, _ = make_client(store, storage)
    content = b"Knowledge is power. Saraswati learning system.\n"
    byte_size = len(content)

    r = client.post(
        "/api/v1/documents?display_name=intro.txt",
        content=content,
        headers={
            "Authorization": f"Bearer {seed_data.user1.token}",
            "Content-Type": "text/plain",
            "Content-Length": str(byte_size),
        },
    )
    assert r.status_code == 201
    assert r.headers["cache-control"] == "no-store"
    assert r.headers["pragma"] == "no-cache"

    data = r.json()
    assert "id" in data
    doc_id = UUID(data["id"])
    assert data["display_name"] == "intro.txt"
    assert data["media_type"] == "text/plain"
    assert data["byte_size"] == byte_size
    assert len(data["sha256_digest"]) == 64
    assert "storage_key" not in data
    assert "owner_id" not in data

    # Verify storage exists
    with store() as session:
        repo = DocumentRepository(session, seed_data.user1.user_id)
        snap = repo.get(doc_id)
        assert snap.display_name == "intro.txt"
        assert storage.exists(seed_data.user1.user_id, snap.storage_key)
        assert storage.read(seed_data.user1.user_id, snap.storage_key) == content


def test_upload_markdown_and_pdf_success(
    store: sessionmaker[Session],
    storage: DocumentStorageService,
    seed_data: SeedData,
) -> None:
    client, _ = make_client(store, storage)
    auth = f"Bearer {seed_data.user1.token}"

    # Markdown with charset
    md_content = b"# Notes\n- item 1\n- item 2\n"
    r = client.post(
        "/api/v1/documents?display_name=notes.md",
        content=md_content,
        headers={
            "Authorization": auth,
            "Content-Type": "text/markdown; charset=utf-8",
            "Content-Length": str(len(md_content)),
        },
    )
    assert r.status_code == 201
    assert r.json()["media_type"] == "text/markdown"

    # Application/pdf
    pdf_content = b"%PDF-1.4\n1 0 obj\n<<>>\nendobj\ntrailer\n<<>>\n%%EOF"
    r = client.post(
        "/api/v1/documents?display_name=sample.pdf",
        content=pdf_content,
        headers={
            "Authorization": auth,
            "Content-Type": "application/pdf",
            "Content-Length": str(len(pdf_content)),
        },
    )
    assert r.status_code == 201
    assert r.json()["media_type"] == "application/pdf"


# =============================================================================
# 5. Size Bounds & Length Mismatch Rejection
# =============================================================================

def test_upload_exact_1mib_and_oversized_rejection(
    store: sessionmaker[Session],
    storage: DocumentStorageService,
    seed_data: SeedData,
) -> None:
    client, _ = make_client(store, storage)
    auth = f"Bearer {seed_data.user1.token}"

    # Exact 1MiB upload succeeds
    one_mib = b"X" * MAX_DOCUMENT_UPLOAD_BYTES
    r = client.post(
        "/api/v1/documents?display_name=max_size.txt",
        content=one_mib,
        headers={
            "Authorization": auth,
            "Content-Type": "text/plain",
            "Content-Length": str(MAX_DOCUMENT_UPLOAD_BYTES),
        },
    )
    assert r.status_code == 201
    assert r.json()["byte_size"] == MAX_DOCUMENT_UPLOAD_BYTES

    # 1MiB + 1 byte declared -> rejected 400
    r = client.post(
        "/api/v1/documents?display_name=oversized.txt",
        content=b"X" * 10,
        headers={
            "Authorization": auth,
            "Content-Type": "text/plain",
            "Content-Length": str(MAX_DOCUMENT_UPLOAD_BYTES + 1),
        },
    )
    assert_safe(r, 400, "Invalid document request")


def test_upload_length_mismatch_rejection(
    store: sessionmaker[Session],
    storage: DocumentStorageService,
    seed_data: SeedData,
) -> None:
    client, _ = make_client(store, storage)
    auth = f"Bearer {seed_data.user1.token}"

    # Declared 100 bytes, but actually sent 10 bytes
    r = client.post(
        "/api/v1/documents?display_name=mismatch.txt",
        content=b"short",
        headers={
            "Authorization": auth,
            "Content-Type": "text/plain",
            "Content-Length": "100",
        },
    )
    assert_safe(r, 400, "Invalid document request")


# =============================================================================
# 6. Duplicate Display Name Handling & Storage Cleanup
# =============================================================================

def test_duplicate_name_rejection_and_storage_cleanup(
    store: sessionmaker[Session],
    storage: DocumentStorageService,
    seed_data: SeedData,
) -> None:
    client, _ = make_client(store, storage)
    auth = f"Bearer {seed_data.user1.token}"
    content = b"original file content"

    r1 = client.post(
        "/api/v1/documents?display_name=unique.txt",
        content=content,
        headers={"Authorization": auth, "Content-Type": "text/plain", "Content-Length": str(len(content))},
    )
    assert r1.status_code == 201

    # Second upload with same name for user 1 fails with 409
    dup_content = b"different content"
    r2 = client.post(
        "/api/v1/documents?display_name=unique.txt",
        content=dup_content,
        headers={"Authorization": auth, "Content-Type": "text/plain", "Content-Length": str(len(dup_content))},
    )
    assert_safe(r2, 409, "Document already exists")

    # Ensure no orphaned files exist for the failed second upload
    # Owner 1 directory should only have exactly 1 file (the first upload)
    owner1_dir = storage.root_dir / str(seed_data.user1.user_id)
    files = [f for f in owner1_dir.iterdir() if f.is_file() and not f.name.startswith(".tmp")]
    assert len(files) == 1


# =============================================================================
# 7. Owner Isolation
# =============================================================================

def test_owner_isolation(
    store: sessionmaker[Session],
    storage: DocumentStorageService,
    seed_data: SeedData,
) -> None:
    client, _ = make_client(store, storage)
    auth1 = f"Bearer {seed_data.user1.token}"
    auth2 = f"Bearer {seed_data.user2.token}"

    content1 = b"User 1 private research document"
    r1 = client.post(
        "/api/v1/documents?display_name=shared_name.txt",
        content=content1,
        headers={"Authorization": auth1, "Content-Type": "text/plain", "Content-Length": str(len(content1))},
    )
    assert r1.status_code == 201
    doc1_id = r1.json()["id"]

    # User 2 listing should NOT see doc1
    r_list2 = client.get("/api/v1/documents", headers={"Authorization": auth2})
    assert r_list2.status_code == 200
    assert len(r_list2.json()["items"]) == 0

    # User 2 getting doc1 metadata should return 404
    r_get2 = client.get(f"/api/v1/documents/{doc1_id}", headers={"Authorization": auth2})
    assert_safe(r_get2, 404, "Document not found")

    # User 2 getting doc1 content should return 404
    r_content2 = client.get(f"/api/v1/documents/{doc1_id}/content", headers={"Authorization": auth2})
    assert_safe(r_content2, 404, "Document not found")

    # User 2 deleting doc1 should return 404
    r_del2 = client.delete(f"/api/v1/documents/{doc1_id}", headers={"Authorization": auth2})
    assert_safe(r_del2, 404, "Document not found")

    # User 2 CAN upload with the same display name without collision
    content2 = b"User 2 different document"
    r2 = client.post(
        "/api/v1/documents?display_name=shared_name.txt",
        content=content2,
        headers={"Authorization": auth2, "Content-Type": "text/plain", "Content-Length": str(len(content2))},
    )
    assert r2.status_code == 201
    doc2_id = r2.json()["id"]
    assert doc1_id != doc2_id


# =============================================================================
# 8. Listing & Keyset Pagination
# =============================================================================

def test_list_query_validation(
    store: sessionmaker[Session],
    storage: DocumentStorageService,
    seed_data: SeedData,
) -> None:
    client, _ = make_client(store, storage)
    auth = f"Bearer {seed_data.user1.token}"

    # Oversized query string
    r = client.get(f"/api/v1/documents?limit={'1' * 300}", headers={"Authorization": auth})
    assert_safe(r, 400, "Invalid document request")

    # Unexpected query parameter
    r = client.get("/api/v1/documents?unknown=val", headers={"Authorization": auth})
    assert_safe(r, 400, "Invalid document request")

    # Duplicate limit
    r = client.get("/api/v1/documents?limit=10&limit=20", headers={"Authorization": auth})
    assert_safe(r, 400, "Invalid document request")

    # Both cursor and after_id
    r = client.get(f"/api/v1/documents?cursor=v1.abc&after_id={uuid.uuid4()}", headers={"Authorization": auth})
    assert_safe(r, 400, "Invalid document request")

    # Invalid limits
    for bad_limit in ("0", "-5", "501", "abc", "10.5", "010"):
        r = client.get(f"/api/v1/documents?limit={bad_limit}", headers={"Authorization": auth})
        assert_safe(r, 400, "Invalid document request")

    # Invalid cursor
    r = client.get("/api/v1/documents?cursor=invalid_cursor", headers={"Authorization": auth})
    assert_safe(r, 400, "Invalid document request")


def test_list_pagination_flow(
    store: sessionmaker[Session],
    storage: DocumentStorageService,
    seed_data: SeedData,
) -> None:
    client, _ = make_client(store, storage)
    auth = f"Bearer {seed_data.user1.token}"

    # Seed 5 documents for user 1
    created_ids = []
    for i in range(5):
        body = f"content {i}".encode("utf-8")
        r = client.post(
            f"/api/v1/documents?display_name=file_{i}.txt",
            content=body,
            headers={"Authorization": auth, "Content-Type": "text/plain", "Content-Length": str(len(body))},
        )
        assert r.status_code == 201
        created_ids.append(r.json()["id"])

    # Page 1: limit 2
    r_p1 = client.get("/api/v1/documents?limit=2", headers={"Authorization": auth})
    assert r_p1.status_code == 200
    p1_data = r_p1.json()
    assert len(p1_data["items"]) == 2
    assert p1_data["next_cursor"] is not None

    # Page 2: limit 2
    r_p2 = client.get(f"/api/v1/documents?limit=2&cursor={p1_data['next_cursor']}", headers={"Authorization": auth})
    assert r_p2.status_code == 200
    p2_data = r_p2.json()
    assert len(p2_data["items"]) == 2
    assert p2_data["next_cursor"] is not None

    # Page 3: limit 2
    r_p3 = client.get(f"/api/v1/documents?limit=2&cursor={p2_data['next_cursor']}", headers={"Authorization": auth})
    assert r_p3.status_code == 200
    p3_data = r_p3.json()
    assert len(p3_data["items"]) == 1
    assert p3_data["next_cursor"] is None

    # Collect all items and ensure order is ascending
    all_returned_ids = [item["id"] for item in p1_data["items"] + p2_data["items"] + p3_data["items"]]
    assert len(all_returned_ids) == 5
    assert all_returned_ids == sorted(all_returned_ids)


# =============================================================================
# 9. Detail & Content Download Endpoints
# =============================================================================

def test_detail_and_content_endpoints(
    store: sessionmaker[Session],
    storage: DocumentStorageService,
    seed_data: SeedData,
) -> None:
    client, _ = make_client(store, storage)
    auth = f"Bearer {seed_data.user1.token}"
    content = b"Binary download test payload with special chars!@#$\n"

    r_up = client.post(
        "/api/v1/documents?display_name=report_2026.txt",
        content=content,
        headers={"Authorization": auth, "Content-Type": "text/plain", "Content-Length": str(len(content))},
    )
    assert r_up.status_code == 201
    doc_id = r_up.json()["id"]

    # Reject query strings on detail & content
    r = client.get(f"/api/v1/documents/{doc_id}?foo=bar", headers={"Authorization": auth})
    assert_safe(r, 400, "Invalid document request")

    r = client.get(f"/api/v1/documents/{doc_id}/content?foo=bar", headers={"Authorization": auth})
    assert_safe(r, 400, "Invalid document request")

    # Malformed UUIDs reach the handler; uppercase UUIDs do not match the
    # lowercase path converter and therefore produce the router-level 404.
    for bad_id in ("123", "not-a-uuid"):
        r = client.get(f"/api/v1/documents/{bad_id}", headers={"Authorization": auth})
        assert_safe(r, 400, "Invalid document request")
        r = client.get(f"/api/v1/documents/{bad_id}/content", headers={"Authorization": auth})
        assert_safe(r, 400, "Invalid document request")
    uppercase_id = str(uuid.uuid4()).upper()
    assert client.get(f"/api/v1/documents/{uppercase_id}", headers={"Authorization": auth}).status_code == 404
    assert client.get(f"/api/v1/documents/{uppercase_id}/content", headers={"Authorization": auth}).status_code == 404

    # Successful detail
    r_detail = client.get(f"/api/v1/documents/{doc_id}", headers={"Authorization": auth})
    assert r_detail.status_code == 200
    assert r_detail.headers["cache-control"] == "no-store"
    assert r_detail.headers["pragma"] == "no-cache"
    detail_data = r_detail.json()
    assert detail_data["id"] == doc_id
    assert detail_data["display_name"] == "report_2026.txt"
    assert detail_data["byte_size"] == len(content)

    # Successful content download
    r_content = client.get(f"/api/v1/documents/{doc_id}/content", headers={"Authorization": auth})
    assert r_content.status_code == 200
    assert r_content.content == content
    assert r_content.headers["content-type"] == "text/plain"
    assert r_content.headers["content-length"] == str(len(content))
    assert r_content.headers["cache-control"] == "no-store"
    assert r_content.headers["pragma"] == "no-cache"
    assert r_content.headers["x-content-type-options"] == "nosniff"
    assert 'attachment; filename="report_2026.txt"' in r_content.headers["content-disposition"]


def test_content_download_storage_missing_maps_to_404(
    store: sessionmaker[Session],
    storage: DocumentStorageService,
    seed_data: SeedData,
) -> None:
    client, _ = make_client(store, storage)
    auth = f"Bearer {seed_data.user1.token}"

    r_up = client.post(
        "/api/v1/documents?display_name=to_delete_on_disk.txt",
        content=b"hello",
        headers={"Authorization": auth, "Content-Type": "text/plain", "Content-Length": "5"},
    )
    assert r_up.status_code == 201
    doc_id = UUID(r_up.json()["id"])

    # Remove storage file behind the scenes
    with store() as session:
        repo = DocumentRepository(session, seed_data.user1.user_id)
        snap = repo.get(doc_id)
        storage.delete(seed_data.user1.user_id, snap.storage_key)

    # Content download should return 404 Document not found
    r = client.get(f"/api/v1/documents/{doc_id}/content", headers={"Authorization": auth})
    assert_safe(r, 404, "Document not found")


# =============================================================================
# 10. Deletion & Cleanup
# =============================================================================

def test_delete_endpoint(
    store: sessionmaker[Session],
    storage: DocumentStorageService,
    seed_data: SeedData,
) -> None:
    client, _ = make_client(store, storage)
    auth = f"Bearer {seed_data.user1.token}"
    content = b"content to be permanently deleted"

    r_up = client.post(
        "/api/v1/documents?display_name=deleteme.txt",
        content=content,
        headers={"Authorization": auth, "Content-Type": "text/plain", "Content-Length": str(len(content))},
    )
    assert r_up.status_code == 201
    doc_id = r_up.json()["id"]

    # Reject query string on delete
    r = client.delete(f"/api/v1/documents/{doc_id}?extra=1", headers={"Authorization": auth})
    assert_safe(r, 400, "Invalid document request")

    # Reject invalid UUID
    r = client.delete("/api/v1/documents/invalid-uuid", headers={"Authorization": auth})
    assert_safe(r, 400, "Invalid document request")

    # Successful delete -> 204
    r_del = client.delete(f"/api/v1/documents/{doc_id}", headers={"Authorization": auth})
    assert r_del.status_code == 204
    assert r_del.headers["cache-control"] == "no-store"
    assert r_del.headers["pragma"] == "no-cache"

    # Subsequent GET returns 404
    r_get = client.get(f"/api/v1/documents/{doc_id}", headers={"Authorization": auth})
    assert_safe(r_get, 404, "Document not found")

    # Subsequent DELETE returns 404
    r_del2 = client.delete(f"/api/v1/documents/{doc_id}", headers={"Authorization": auth})
    assert_safe(r_del2, 404, "Document not found")


# =============================================================================
# 11. DB & Storage Failure Compensation and Rollback
# =============================================================================

def test_db_failure_compensation_on_upload(
    store: sessionmaker[Session],
    storage: DocumentStorageService,
    seed_data: SeedData,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    client, _ = make_client(store, storage)
    auth = f"Bearer {seed_data.user1.token}"

    # Mock session.commit to fail during upload
    orig_commit = Session.commit

    def failing_commit(self):
        raise RuntimeError("Simulated DB connection drop")

    monkeypatch.setattr(Session, "commit", failing_commit)

    r = client.post(
        "/api/v1/documents?display_name=will_fail.txt",
        content=b"test data",
        headers={"Authorization": auth, "Content-Type": "text/plain", "Content-Length": "9"},
    )
    assert_safe(r, 503, "Document unavailable")

    monkeypatch.undo()

    # Verify no file remains in storage
    owner1_dir = storage.root_dir / str(seed_data.user1.user_id)
    if owner1_dir.exists():
        files = [f for f in owner1_dir.iterdir() if f.is_file() and not f.name.startswith(".tmp")]
        assert len(files) == 0


def test_storage_delete_failure_compensates_delete(
    store: sessionmaker[Session],
    storage: DocumentStorageService,
    seed_data: SeedData,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    client, _ = make_client(store, storage)
    auth = f"Bearer {seed_data.user1.token}"

    r_up = client.post(
        "/api/v1/documents?display_name=cannot_delete_storage.txt",
        content=b"test data",
        headers={"Authorization": auth, "Content-Type": "text/plain", "Content-Length": "9"},
    )
    assert r_up.status_code == 201
    doc_id = r_up.json()["id"]

    # Mock storage.delete to fail
    def failing_delete(*args, **kwargs):
        raise DocumentStorageFailure("Disk failure")

    monkeypatch.setattr(storage, "delete", failing_delete)

    r_del = client.delete(f"/api/v1/documents/{doc_id}", headers={"Authorization": auth})
    assert_safe(r_del, 503, "Document unavailable")

    monkeypatch.undo()

    # Document must still exist in DB because delete transaction was rolled back!
    r_get = client.get(f"/api/v1/documents/{doc_id}", headers={"Authorization": auth})
    assert r_get.status_code == 200


# =============================================================================
# 12. Canary & Path Redaction Leakage Tests
# =============================================================================

def test_no_canary_or_path_leakage(
    store: sessionmaker[Session],
    storage: DocumentStorageService,
    seed_data: SeedData,
) -> None:
    client, _ = make_client(store, storage)
    auth = f"Bearer {seed_data.user1.token}"

    # Canary in invalid query
    r = client.post(f"/api/v1/documents?display_name=doc.txt&canary={CANARY}", content=b"123", headers={"Authorization": auth})
    assert CANARY not in r.text
    assert str(storage.root_dir) not in r.text

    # Canary in bad header
    r = client.post("/api/v1/documents?display_name=doc.txt", content=b"123", headers={"Authorization": auth, "X-Canary": CANARY})
    assert CANARY not in r.text
    assert str(storage.root_dir) not in r.text

    # Canary in body
    r = client.post(
        "/api/v1/documents?display_name=doc.txt",
        content=f"payload {CANARY}".encode("utf-8"),
        headers={"Authorization": auth, "Content-Type": "text/plain", "Content-Length": "5"},  # mismatch
    )
    assert CANARY not in r.text
    assert str(storage.root_dir) not in r.text


# =============================================================================
# 13. OpenAPI Route Contract
# =============================================================================

def test_openapi_document_route_contract() -> None:
    app = create_app(allowed_origins=[])
    schema = app.openapi()
    paths = schema.get("paths", {})

    # Check routes exist
    assert "/api/v1/documents" in paths
    assert "/api/v1/documents/{document_id}" in paths
    assert "/api/v1/documents/{document_id}/content" in paths

    doc_root = paths["/api/v1/documents"]
    assert "get" in doc_root
    assert "post" in doc_root

    doc_item = paths["/api/v1/documents/{document_id}"]
    assert "get" in doc_item
    assert "delete" in doc_item

    doc_content = paths["/api/v1/documents/{document_id}/content"]
    assert "get" in doc_content

    # Ensure no stock 422 in any documents operations
    for path in ("/api/v1/documents", "/api/v1/documents/{document_id}", "/api/v1/documents/{document_id}/content"):
        for method, op in paths[path].items():
            assert "422" not in op.get("responses", {}), f"Stock 422 found in {method.upper()} {path}"
            assert op.get("tags") == ["documents"]
