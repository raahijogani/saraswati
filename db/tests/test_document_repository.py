"""PostgreSQL integration tests for DocumentRepository and document metadata schema."""

from dataclasses import FrozenInstanceError
from datetime import datetime, timezone
from unittest.mock import patch
import uuid
import pytest
from sqlalchemy import text
from sqlalchemy.exc import IntegrityError

from saraswati_db.document_repository import (
    DEFAULT_LIST_LIMIT,
    DocumentDuplicateNameError,
    DocumentNotFoundError,
    DocumentRepository,
    DocumentRepositoryError,
    DocumentSnapshot,
    DocumentValidationError,
    ERROR_DOCUMENT_NOT_FOUND,
    ERROR_DUPLICATE_DISPLAY_NAME,
    ERROR_INVALID_BYTE_SIZE,
    ERROR_INVALID_DISPLAY_NAME,
    ERROR_INVALID_DOCUMENT_ID,
    ERROR_INVALID_LIMIT,
    ERROR_INVALID_MEDIA_TYPE,
    ERROR_INVALID_OWNER_ID,
    ERROR_INVALID_SHA256_DIGEST,
    ERROR_INVALID_STORAGE_KEY,
    MAX_DOCUMENT_BYTE_SIZE,
    MAX_LIST_LIMIT,
    MIN_DOCUMENT_BYTE_SIZE,
    VALID_MEDIA_TYPES,
)
from saraswati_db.models import Document, User

VALID_SHA256 = "e3b0c44298fc1c149afbf4c8996fb92427ae41e4649b934ca495991b7852b855"
VALID_STORAGE_KEY = "cas/sha256/e3b0c44298fc1c149afbf4c8996fb92427ae41e4649b934ca495991b7852b855"


def create_user(db_session) -> User:
    """Helper to create a user in the test database."""
    user = User(id=uuid.uuid4())
    db_session.add(user)
    db_session.flush()
    return user


# =============================================================================
# 1. Basic CRUD, Defaults, and Snapshot Immutability
# =============================================================================

def test_create_and_get_document_success(db_session):
    """Verify document creation returns immutable snapshot and matches get."""
    user = create_user(db_session)
    repo = DocumentRepository(db_session, user.id)

    snapshot = repo.create(
        display_name="lecture-notes.pdf",
        media_type="application/pdf",
        byte_size=1024,
        sha256_digest=VALID_SHA256,
        storage_key=VALID_STORAGE_KEY,
    )

    assert isinstance(snapshot.id, uuid.UUID)
    assert snapshot.owner_id == user.id
    assert snapshot.display_name == "lecture-notes.pdf"
    assert snapshot.media_type == "application/pdf"
    assert snapshot.byte_size == 1024
    assert snapshot.sha256_digest == VALID_SHA256
    assert snapshot.storage_key == VALID_STORAGE_KEY
    assert isinstance(snapshot.created_at, datetime)
    assert snapshot.created_at.tzinfo is not None
    assert isinstance(snapshot.updated_at, datetime)
    assert snapshot.updated_at.tzinfo is not None

    # Retrieve through get
    fetched = repo.get(snapshot.id)
    assert fetched.id == snapshot.id
    assert fetched.owner_id == user.id
    assert fetched.display_name == "lecture-notes.pdf"
    assert fetched.media_type == "application/pdf"
    assert fetched.byte_size == 1024
    assert fetched.sha256_digest == VALID_SHA256
    assert fetched.storage_key == VALID_STORAGE_KEY


def test_create_forbids_caller_supplied_id(db_session):
    """Verify create does not accept caller-supplied IDs."""
    user = create_user(db_session)
    repo = DocumentRepository(db_session, user.id)

    with pytest.raises(TypeError):
        repo.create(
            document_id=uuid.uuid4(),  # type: ignore[call-arg]
            display_name="test.txt",
            media_type="text/plain",
            byte_size=10,
            sha256_digest=VALID_SHA256,
            storage_key="test-key",
        )

    with pytest.raises(TypeError):
        repo.create(
            id=uuid.uuid4(),  # type: ignore[call-arg]
            display_name="test.txt",
            media_type="text/plain",
            byte_size=10,
            sha256_digest=VALID_SHA256,
            storage_key="test-key",
        )


def test_snapshot_immutability(db_session):
    """Verify DocumentSnapshot is frozen and cannot be modified."""
    user = create_user(db_session)
    repo = DocumentRepository(db_session, user.id)

    snapshot = repo.create(
        display_name="frozen.txt",
        media_type="text/plain",
        byte_size=50,
        sha256_digest=VALID_SHA256,
        storage_key="key-frozen",
    )

    with pytest.raises((FrozenInstanceError, AttributeError)):
        snapshot.display_name = "changed.txt"  # type: ignore[misc]

    with pytest.raises((FrozenInstanceError, AttributeError)):
        snapshot.byte_size = 999  # type: ignore[misc]


# =============================================================================
# 2. Caller Transaction Semantics
# =============================================================================

def test_caller_transaction_semantics_and_rollback(db_session):
    """Repository must flush changes but never commit or close the session."""
    user = create_user(db_session)
    repo = DocumentRepository(db_session, user.id)

    with patch.object(db_session, "commit") as mock_commit, \
         patch.object(db_session, "rollback") as mock_rollback, \
         patch.object(db_session, "close") as mock_close:

        doc = repo.create(
            display_name="transactional.md",
            media_type="text/markdown",
            byte_size=200,
            sha256_digest=VALID_SHA256,
            storage_key="key-tx",
        )

        mock_commit.assert_not_called()
        mock_rollback.assert_not_called()
        mock_close.assert_not_called()

        repo.get(doc.id)
        repo.list()
        repo.find_by_display_name("transactional.md")

        mock_commit.assert_not_called()
        mock_rollback.assert_not_called()
        mock_close.assert_not_called()

    # Caller rolls back: document should no longer exist
    db_session.rollback()
    with pytest.raises(DocumentNotFoundError):
        repo.get(doc.id)


# =============================================================================
# 3. Complete Owner Isolation
# =============================================================================

def test_owner_isolation_get_and_list(db_session):
    """Documents of user A must not be accessible or visible to user B."""
    user_a = create_user(db_session)
    user_b = create_user(db_session)
    repo_a = DocumentRepository(db_session, user_a.id)
    repo_b = DocumentRepository(db_session, user_b.id)

    doc_a = repo_a.create(
        display_name="user-a-doc.pdf",
        media_type="application/pdf",
        byte_size=100,
        sha256_digest=VALID_SHA256,
        storage_key="storage/a",
    )

    # User B cannot get User A's document
    with pytest.raises(DocumentNotFoundError) as exc_info:
        repo_b.get(doc_a.id)
    assert str(exc_info.value) == ERROR_DOCUMENT_NOT_FOUND

    # User B list does not include User A's document
    list_b = repo_b.list()
    assert len(list_b) == 0

    # User B find_by_display_name returns None
    assert repo_b.find_by_display_name("user-a-doc.pdf") is None

    # User B cannot delete User A's document
    with pytest.raises(DocumentNotFoundError):
        repo_b.delete(doc_a.id)

    # User A's document still exists
    assert repo_a.get(doc_a.id).id == doc_a.id


def test_nonexistent_id_indistinguishable_from_foreign(db_session):
    """Nonexistent UUIDs raise the exact same DocumentNotFoundError."""
    user = create_user(db_session)
    repo = DocumentRepository(db_session, user.id)

    random_id = uuid.uuid4()
    with pytest.raises(DocumentNotFoundError) as exc_info:
        repo.get(random_id)
    assert str(exc_info.value) == ERROR_DOCUMENT_NOT_FOUND

    with pytest.raises(DocumentNotFoundError) as exc_info:
        repo.delete(random_id)
    assert str(exc_info.value) == ERROR_DOCUMENT_NOT_FOUND


# =============================================================================
# 4. Deterministic Duplicate-Name Policy
# =============================================================================

def test_duplicate_display_name_rejected_for_same_owner(db_session):
    """Duplicate canonical display names are rejected for the same owner."""
    user = create_user(db_session)
    repo = DocumentRepository(db_session, user.id)

    repo.create(
        display_name="unique-name.txt",
        media_type="text/plain",
        byte_size=10,
        sha256_digest=VALID_SHA256,
        storage_key="key-1",
    )

    with pytest.raises(DocumentDuplicateNameError) as exc_info:
        repo.create(
            display_name="unique-name.txt",
            media_type="text/plain",
            byte_size=20,
            sha256_digest=VALID_SHA256,
            storage_key="key-2",
        )
    assert str(exc_info.value) == ERROR_DUPLICATE_DISPLAY_NAME


def test_same_display_name_allowed_for_different_owners(db_session):
    """Different owners can use the same canonical display name."""
    user_a = create_user(db_session)
    user_b = create_user(db_session)
    repo_a = DocumentRepository(db_session, user_a.id)
    repo_b = DocumentRepository(db_session, user_b.id)

    doc_a = repo_a.create(
        display_name="shared-title.pdf",
        media_type="application/pdf",
        byte_size=500,
        sha256_digest=VALID_SHA256,
        storage_key="storage/user_a/doc",
    )
    doc_b = repo_b.create(
        display_name="shared-title.pdf",
        media_type="application/pdf",
        byte_size=600,
        sha256_digest=VALID_SHA256,
        storage_key="storage/user_b/doc",
    )

    assert doc_a.id != doc_b.id
    assert doc_a.display_name == doc_b.display_name
    assert repo_a.get(doc_a.id).byte_size == 500
    assert repo_b.get(doc_b.id).byte_size == 600


def test_reuse_display_name_after_delete(db_session):
    """Deleting a document allows reusing the display name for the same owner."""
    user = create_user(db_session)
    repo = DocumentRepository(db_session, user.id)

    doc = repo.create(
        display_name="ephemeral.txt",
        media_type="text/plain",
        byte_size=10,
        sha256_digest=VALID_SHA256,
        storage_key="key-eph-1",
    )

    repo.delete(doc.id)

    # Creating with the same display name should now succeed
    doc2 = repo.create(
        display_name="ephemeral.txt",
        media_type="text/plain",
        byte_size=20,
        sha256_digest=VALID_SHA256,
        storage_key="key-eph-2",
    )
    assert doc2.id != doc.id
    assert doc2.byte_size == 20


# =============================================================================
# 5. Keyset Pagination and Listing
# =============================================================================

def test_keyset_pagination(db_session):
    """Verify keyset pagination with limit and after_id ordered by id ascending."""
    user = create_user(db_session)
    repo = DocumentRepository(db_session, user.id)

    docs = []
    for i in range(5):
        d = repo.create(
            display_name=f"document-{i:02d}.txt",
            media_type="text/plain",
            byte_size=10 + i,
            sha256_digest=VALID_SHA256,
            storage_key=f"storage/key-{i}",
        )
        docs.append(d)

    sorted_docs = sorted(docs, key=lambda d: d.id)

    # First page
    page1 = repo.list(limit=2)
    assert len(page1) == 2
    assert page1[0].id == sorted_docs[0].id
    assert page1[1].id == sorted_docs[1].id

    # Second page
    page2 = repo.list(limit=2, after_id=page1[-1].id)
    assert len(page2) == 2
    assert page2[0].id == sorted_docs[2].id
    assert page2[1].id == sorted_docs[3].id

    # Third page
    page3 = repo.list(limit=2, after_id=page2[-1].id)
    assert len(page3) == 1
    assert page3[0].id == sorted_docs[4].id

    # Empty page after all
    page4 = repo.list(limit=2, after_id=page3[-1].id)
    assert len(page4) == 0


def test_list_with_display_name_filter(db_session):
    """Verify list supports optional display_name filtering."""
    user = create_user(db_session)
    repo = DocumentRepository(db_session, user.id)

    repo.create(
        display_name="alpha.pdf",
        media_type="application/pdf",
        byte_size=100,
        sha256_digest=VALID_SHA256,
        storage_key="key-alpha",
    )
    repo.create(
        display_name="beta.pdf",
        media_type="application/pdf",
        byte_size=200,
        sha256_digest=VALID_SHA256,
        storage_key="key-beta",
    )

    results = repo.list(display_name="alpha.pdf")
    assert len(results) == 1
    assert results[0].display_name == "alpha.pdf"

    results_missing = repo.list(display_name="gamma.pdf")
    assert len(results_missing) == 0


def test_list_limit_validation(db_session):
    """Verify limit boundary validation."""
    user = create_user(db_session)
    repo = DocumentRepository(db_session, user.id)

    for invalid_limit in (0, -1, 501, True, False, "10", None):
        with pytest.raises(DocumentValidationError) as exc_info:
            repo.list(limit=invalid_limit)  # type: ignore[arg-type]
        assert str(exc_info.value) == ERROR_INVALID_LIMIT


# =============================================================================
# 6. Canonical Validation & Redaction
# =============================================================================

def test_canonical_display_name_validation(db_session):
    """Strict validation of canonical display names."""
    user = create_user(db_session)
    repo = DocumentRepository(db_session, user.id)

    invalid_names = [
        "",                     # empty
        "   ",                  # whitespace only
        " leading.txt",         # leading space
        "trailing.txt ",        # trailing space
        ".hidden",              # leading dot
        "name.",                # trailing dot
        "a/b.txt",              # forbidden slash
        "a\\b.txt",             # forbidden backslash
        "a:b.txt",              # forbidden colon
        "a*b.txt",              # forbidden star
        "a?b.txt",              # forbidden question mark
        'a"b.txt',              # forbidden quote
        "a<b.txt",              # forbidden angle bracket
        "a>b.txt",              # forbidden angle bracket
        "a|b.txt",              # forbidden pipe
        "CON",                  # reserved stem
        "prn.txt",              # reserved stem lower
        "aux.pdf",              # reserved stem
        "NUL",                  # reserved stem
        "COM1.dat",             # reserved stem
        "LPT9.txt",             # reserved stem
        "com¹.txt",             # reserved stem superscript
        "a" * 256,              # too long
        "ctrl\x00name.txt",     # control char / category Cc
        True,                   # bool type
        123,                    # int type
        None,                   # None type
    ]

    for name in invalid_names:
        with pytest.raises(DocumentValidationError) as exc_info:
            repo.create(
                display_name=name,  # type: ignore[arg-type]
                media_type="text/plain",
                byte_size=10,
                sha256_digest=VALID_SHA256,
                storage_key="test-key",
            )
        assert str(exc_info.value) == ERROR_INVALID_DISPLAY_NAME


def test_canonical_media_type_validation(db_session):
    """Strict validation against closed supported media types."""
    user = create_user(db_session)
    repo = DocumentRepository(db_session, user.id)

    for valid_media in VALID_MEDIA_TYPES:
        doc = repo.create(
            display_name=f"test-{valid_media.replace('/', '-')}.txt",
            media_type=valid_media,
            byte_size=10,
            sha256_digest=VALID_SHA256,
            storage_key=f"key-{valid_media.replace('/', '-')}",
        )
        assert doc.media_type == valid_media

    invalid_media_types = [
        "image/png",
        "application/json",
        "text/html",
        "application/octet-stream",
        "text/plain; charset=utf-8",  # raw MIME with charset is rejected; DB expects canonical
        "APPLICATION/PDF",            # must be lowercase canonical
        "",
        True,
        123,
        None,
    ]

    for media in invalid_media_types:
        with pytest.raises(DocumentValidationError) as exc_info:
            repo.create(
                display_name="valid-name.txt",
                media_type=media,  # type: ignore[arg-type]
                byte_size=10,
                sha256_digest=VALID_SHA256,
                storage_key="key",
            )
        assert str(exc_info.value) == ERROR_INVALID_MEDIA_TYPE


def test_byte_size_validation(db_session):
    """Validation of byte_size within positive 64-bit integer range."""
    user = create_user(db_session)
    repo = DocumentRepository(db_session, user.id)

    # Valid boundary sizes
    doc_min = repo.create(
        display_name="min-size.txt",
        media_type="text/plain",
        byte_size=MIN_DOCUMENT_BYTE_SIZE,
        sha256_digest=VALID_SHA256,
        storage_key="key-min",
    )
    assert doc_min.byte_size == 1

    doc_max = repo.create(
        display_name="max-size.txt",
        media_type="text/plain",
        byte_size=MAX_DOCUMENT_BYTE_SIZE,
        sha256_digest=VALID_SHA256,
        storage_key="key-max",
    )
    assert doc_max.byte_size == MAX_DOCUMENT_BYTE_SIZE

    invalid_sizes = [
        0,
        -1,
        -100,
        MAX_DOCUMENT_BYTE_SIZE + 1,
        True,   # bool-as-int must be rejected
        False,  # bool-as-int must be rejected
        "1024",
        1.5,
        None,
    ]

    for size in invalid_sizes:
        with pytest.raises(DocumentValidationError) as exc_info:
            repo.create(
                display_name=f"test-size-{size}.txt",
                media_type="text/plain",
                byte_size=size,  # type: ignore[arg-type]
                sha256_digest=VALID_SHA256,
                storage_key="key",
            )
        assert str(exc_info.value) == ERROR_INVALID_BYTE_SIZE


def test_sha256_digest_validation(db_session):
    """Validation of sha256 lowercase 64-character hex digest."""
    user = create_user(db_session)
    repo = DocumentRepository(db_session, user.id)

    invalid_hashes = [
        "",
        VALID_SHA256.upper(),             # uppercase rejected
        VALID_SHA256[:-1],               # 63 chars
        VALID_SHA256 + "a",              # 65 chars
        "z" * 64,                        # non-hex
        " " + VALID_SHA256,              # whitespace
        True,
        12345,
        None,
    ]

    for h in invalid_hashes:
        with pytest.raises(DocumentValidationError) as exc_info:
            repo.create(
                display_name="hash-test.txt",
                media_type="text/plain",
                byte_size=10,
                sha256_digest=h,  # type: ignore[arg-type]
                storage_key="key",
            )
        assert str(exc_info.value) == ERROR_INVALID_SHA256_DIGEST


def test_storage_key_validation(db_session):
    """Validation of opaque storage key identifiers."""
    user = create_user(db_session)
    repo = DocumentRepository(db_session, user.id)

    valid_keys = [
        "storage/key",
        "cas/sha256/abc123",
        "0193248c-7f2e-7411-925a-4b077c5c0b90",
        "opaque-token_123.dat",
        "a",
        "k" * 1024,
    ]
    for idx, key in enumerate(valid_keys):
        doc = repo.create(
            display_name=f"key-test-{idx}.txt",
            media_type="text/plain",
            byte_size=10,
            sha256_digest=VALID_SHA256,
            storage_key=key,
        )
        assert doc.storage_key == key

    invalid_keys = [
        "",                     # empty
        "/absolute/path",       # leading slash rejected
        "trailing/slash/",      # trailing slash rejected
        "path/../traversal",    # .. rejected
        "../key",               # .. rejected
        "key/..",               # .. rejected
        "key with spaces",      # whitespace rejected
        "key\x00null",          # control char / null rejected
        "key\nnewline",         # newline rejected
        "k" * 1025,             # exceeding max length
        "clé_non_ascii",        # non-ascii rejected
        True,                   # bool rejected
        123,                    # int rejected
        None,
    ]

    for key in invalid_keys:
        with pytest.raises(DocumentValidationError) as exc_info:
            repo.create(
                display_name="key-val-test.txt",
                media_type="text/plain",
                byte_size=10,
                sha256_digest=VALID_SHA256,
                storage_key=key,  # type: ignore[arg-type]
            )
        assert str(exc_info.value) == ERROR_INVALID_STORAGE_KEY


def test_error_redaction_constant_messages(db_session):
    """Verify that malicious or sensitive payload canaries are never reflected in errors."""
    user = create_user(db_session)
    repo = DocumentRepository(db_session, user.id)

    canary = "SECRET_CANARY_PAYLOAD_DO_NOT_LEAK_12345"

    # In display name
    with pytest.raises(DocumentValidationError) as exc_info:
        repo.create(
            display_name=f"bad/name/{canary}",
            media_type="text/plain",
            byte_size=10,
            sha256_digest=VALID_SHA256,
            storage_key="key",
        )
    assert canary not in str(exc_info.value)
    assert canary not in repr(exc_info.value)

    # In media type
    with pytest.raises(DocumentValidationError) as exc_info:
        repo.create(
            display_name="valid.txt",
            media_type=f"application/{canary}",
            byte_size=10,
            sha256_digest=VALID_SHA256,
            storage_key="key",
        )
    assert canary not in str(exc_info.value)
    assert canary not in repr(exc_info.value)

    # In storage key
    with pytest.raises(DocumentValidationError) as exc_info:
        repo.create(
            display_name="valid.txt",
            media_type="text/plain",
            byte_size=10,
            sha256_digest=VALID_SHA256,
            storage_key=f"/secret/{canary}",
        )
    assert canary not in str(exc_info.value)
    assert canary not in repr(exc_info.value)

    # In document ID for get
    with pytest.raises(DocumentValidationError) as exc_info:
        repo.get(f"malformed-id-{canary}")
    assert canary not in str(exc_info.value)
    assert canary not in repr(exc_info.value)


# =============================================================================
# 7. Direct SQL Constraints and Schema Integrity
# =============================================================================

def test_direct_sql_media_type_constraint(db_session):
    """Direct SQL insert violating ck_documents_media_type raises IntegrityError."""
    user = create_user(db_session)
    stmt = text("""
        INSERT INTO documents (owner_id, display_name, media_type, byte_size, sha256_digest, storage_key)
        VALUES (:owner_id, 'test.png', 'image/png', 100, :sha, 'key')
    """)
    with pytest.raises(IntegrityError) as exc_info:
        db_session.execute(stmt, {"owner_id": user.id, "sha": VALID_SHA256})
    assert "ck_documents_media_type" in str(exc_info.value)
    db_session.rollback()


def test_direct_sql_byte_size_constraint(db_session):
    """Direct SQL insert violating ck_documents_byte_size_range raises IntegrityError."""
    user = create_user(db_session)
    stmt = text("""
        INSERT INTO documents (owner_id, display_name, media_type, byte_size, sha256_digest, storage_key)
        VALUES (:owner_id, 'test.txt', 'text/plain', 0, :sha, 'key')
    """)
    with pytest.raises(IntegrityError) as exc_info:
        db_session.execute(stmt, {"owner_id": user.id, "sha": VALID_SHA256})
    assert "ck_documents_byte_size_range" in str(exc_info.value)
    db_session.rollback()


def test_direct_sql_sha256_format_constraint(db_session):
    """Direct SQL insert violating ck_documents_sha256_digest_format raises IntegrityError."""
    user = create_user(db_session)
    stmt = text("""
        INSERT INTO documents (owner_id, display_name, media_type, byte_size, sha256_digest, storage_key)
        VALUES (:owner_id, 'test.txt', 'text/plain', 100, 'invalid_hash', 'key')
    """)
    with pytest.raises(IntegrityError) as exc_info:
        db_session.execute(stmt, {"owner_id": user.id})
    assert "ck_documents_sha256_digest_format" in str(exc_info.value)
    db_session.rollback()


def test_direct_sql_display_name_length_constraint(db_session):
    """Direct SQL insert violating ck_documents_display_name_length raises IntegrityError."""
    user = create_user(db_session)
    stmt = text("""
        INSERT INTO documents (owner_id, display_name, media_type, byte_size, sha256_digest, storage_key)
        VALUES (:owner_id, '', 'text/plain', 100, :sha, 'key')
    """)
    with pytest.raises(IntegrityError) as exc_info:
        db_session.execute(stmt, {"owner_id": user.id, "sha": VALID_SHA256})
    assert "ck_documents_display_name_length" in str(exc_info.value)
    db_session.rollback()


def test_direct_sql_unique_owner_display_name_constraint(db_session):
    """Direct SQL duplicate insert violating uq_documents_owner_id_display_name raises IntegrityError."""
    user = create_user(db_session)
    stmt = text("""
        INSERT INTO documents (owner_id, display_name, media_type, byte_size, sha256_digest, storage_key)
        VALUES (:owner_id, 'dup.txt', 'text/plain', 100, :sha, 'key')
    """)
    db_session.execute(stmt, {"owner_id": user.id, "sha": VALID_SHA256})
    with pytest.raises(IntegrityError) as exc_info:
        db_session.execute(stmt, {"owner_id": user.id, "sha": VALID_SHA256})
    assert "uq_documents_owner_id_display_name" in str(exc_info.value)
    db_session.rollback()


def test_direct_sql_server_defaults_for_id_and_timestamps(db_session):
    """Direct SQL insert relies on server-default gen_random_uuid() and now()."""
    user = create_user(db_session)
    stmt = text("""
        INSERT INTO documents (owner_id, display_name, media_type, byte_size, sha256_digest, storage_key)
        VALUES (:owner_id, 'defaults.txt', 'text/plain', 50, :sha, 'key-def')
        RETURNING id, created_at, updated_at
    """)
    result = db_session.execute(stmt, {"owner_id": user.id, "sha": VALID_SHA256}).one()
    doc_id, created_at, updated_at = result

    assert isinstance(doc_id, uuid.UUID)
    assert isinstance(created_at, datetime)
    assert created_at.tzinfo is not None
    assert isinstance(updated_at, datetime)
    assert updated_at.tzinfo is not None


def test_direct_sql_foreign_key_cascade_deletion(db_session):
    """Deleting a user cascades and deletes all associated document records."""
    user = create_user(db_session)
    repo = DocumentRepository(db_session, user.id)

    doc = repo.create(
        display_name="cascade-test.pdf",
        media_type="application/pdf",
        byte_size=100,
        sha256_digest=VALID_SHA256,
        storage_key="key-cascade",
    )

    # Delete the user directly
    db_session.delete(user)
    db_session.flush()

    # Document should be cascaded and deleted
    row = db_session.execute(
        text("SELECT COUNT(*) FROM documents WHERE id = :id"),
        {"id": doc.id},
    ).scalar_one()
    assert row == 0
