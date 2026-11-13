"""Tests for authentication schema models, constraints, and migration."""

import hashlib
import subprocess
import uuid
from datetime import datetime, timedelta, timezone

import pytest
from sqlalchemy import inspect, select, text
from sqlalchemy.exc import DataError, IntegrityError

from saraswati_db import (
    AuthBootstrapState,
    AuthCredential,
    AuthSession,
    User,
)


def _sha256_hex(val: str) -> str:
    return hashlib.sha256(val.encode("utf-8")).hexdigest()


def _create_user(db_session) -> User:
    user = User(id=uuid.uuid4())
    db_session.add(user)
    db_session.commit()
    return user


def test_auth_schema_tables_and_indexes_exist(engine):
    """Verify auth schema tables, columns, and indexes are created by migration."""
    inspector = inspect(engine)
    tables = set(inspector.get_table_names())
    expected_tables = {"auth_credentials", "auth_sessions", "auth_bootstrap_state"}
    assert expected_tables.issubset(tables)
    assert not inspector.get_foreign_keys("auth_bootstrap_state")

    # Check columns on auth_credentials
    cred_cols = {col["name"] for col in inspector.get_columns("auth_credentials")}
    assert {"user_id", "username", "password_hash", "created_at", "updated_at"}.issubset(cred_cols)

    # Check columns on auth_sessions
    session_cols = {col["name"] for col in inspector.get_columns("auth_sessions")}
    assert {"id", "user_id", "token_digest", "created_at", "expires_at", "revoked_at"}.issubset(session_cols)

    # Check columns on auth_bootstrap_state
    bootstrap_cols = {col["name"] for col in inspector.get_columns("auth_bootstrap_state")}
    assert {"id", "completed_at"}.issubset(bootstrap_cols)

    # Check indexes on auth_sessions
    session_indexes = {ix["name"] for ix in inspector.get_indexes("auth_sessions")}
    assert "ix_auth_sessions_user_id" in session_indexes
    assert "ix_auth_sessions_expires_at" in session_indexes


def test_auth_bootstrap_seeded_row_and_singleton(db_session):
    """Verify migration seeds row id=1 with completed_at NULL, and enforces id=1 singleton."""
    bootstrap = db_session.scalar(select(AuthBootstrapState).where(AuthBootstrapState.id == 1))
    assert bootstrap is not None
    assert bootstrap.id == 1

    # Attempt to insert a second row with id=2 (violates ck_auth_bootstrap_state_single_row)
    invalid_second = AuthBootstrapState(id=2, completed_at=None)
    db_session.add(invalid_second)
    with pytest.raises(IntegrityError):
        db_session.flush()
    db_session.rollback()

    # Attempt to insert another row with id=1 (violates primary key) via direct SQL
    with pytest.raises(IntegrityError):
        db_session.execute(
            text("INSERT INTO auth_bootstrap_state (id, completed_at) VALUES (1, NULL)")
        )
        db_session.flush()
    db_session.rollback()


def test_auth_bootstrap_durable_after_user_deletion(db_session):
    """Consumed bootstrap state survives deletion of its account (no FK to users)."""
    bootstrap = db_session.get(AuthBootstrapState, 1)
    original_completed = bootstrap.completed_at
    consumed_at = datetime.now(timezone.utc)
    bootstrap.completed_at = consumed_at
    db_session.commit()
    user = _create_user(db_session)
    user_id = user.id

    cred = AuthCredential(
        user_id=user_id,
        username="bootstrap_survivor",
        password_hash="x" * 64,
    )
    db_session.add(cred)

    sess = AuthSession(
        id=uuid.uuid4(),
        user_id=user_id,
        token_digest=_sha256_hex("sess-token-survive"),
        expires_at=datetime.now(timezone.utc) + timedelta(hours=1),
    )
    db_session.add(sess)
    db_session.commit()
    sess_id = sess.id

    # Delete the user; credentials and sessions must cascade-delete
    db_session.delete(user)
    db_session.commit()
    db_session.expunge_all()

    assert db_session.get(AuthCredential, user_id) is None
    assert db_session.get(AuthSession, sess_id) is None

    # The consumed marker MUST remain intact, not merely the singleton row.
    bootstrap = db_session.get(AuthBootstrapState, 1)
    assert bootstrap is not None
    assert bootstrap.id == 1
    assert bootstrap.completed_at == consumed_at
    bootstrap.completed_at = original_completed
    db_session.commit()


def test_auth_credential_username_valid_formats(db_session):
    """Verify allowed ASCII lowercase usernames matching ^[a-z0-9][a-z0-9_.-]{2,63}$."""
    valid_usernames = [
        "abc",                       # min length 3
        "user123",                   # alphanumeric
        "user_name",                 # underscore
        "user-name",                 # hyphen
        "user.name",                 # dot
        "a" + "0" * 63,              # max length 64
        "9start_with_number",        # starts with digit
    ]

    for uname in valid_usernames:
        u = _create_user(db_session)
        cred = AuthCredential(
            user_id=u.id,
            username=uname,
            password_hash="a" * 64,
        )
        db_session.add(cred)
        db_session.commit()

        stored = db_session.get(AuthCredential, u.id)
        assert stored is not None
        assert stored.username == uname


def test_auth_credential_username_invalid_formats(db_session):
    """Verify check constraint rejects usernames not conforming to format pattern."""
    invalid_usernames = [
        "ab",                        # too short (< 3 chars)
        "a" * 65,                    # too long (> 64 chars)
        "_start_with_under",         # starts with underscore
        "-start_with_hyphen",        # starts with hyphen
        ".start_with_dot",           # starts with dot
        "Uppercase",                 # contains uppercase letter
        "ALLCAPS",                   # all uppercase
        "space name",                # contains space
        "user@domain",               # contains forbidden char @
        "user$name",                 # contains forbidden char $
        "user!name",                 # contains forbidden char !
    ]

    for uname in invalid_usernames:
        u = _create_user(db_session)
        cred = AuthCredential(
            user_id=u.id,
            username=uname,
            password_hash="a" * 64,
        )
        db_session.add(cred)
        with pytest.raises((IntegrityError, DataError)):
            db_session.flush()
        db_session.rollback()


def test_auth_credential_username_unique_constraint(db_session):
    """Verify unique constraint on username."""
    u1 = _create_user(db_session)
    u2 = _create_user(db_session)

    cred1 = AuthCredential(
        user_id=u1.id,
        username="duplicate_check",
        password_hash="a" * 64,
    )
    db_session.add(cred1)
    db_session.commit()

    cred2 = AuthCredential(
        user_id=u2.id,
        username="duplicate_check",
        password_hash="b" * 64,
    )
    db_session.add(cred2)
    with pytest.raises(IntegrityError):
        db_session.commit()
    db_session.rollback()


def test_auth_credential_one_per_user_and_fk_cascade(db_session):
    """Verify exactly one credential per user (PK is user_id) and FK cascade on user deletion."""
    u = _create_user(db_session)
    u_id = u.id

    cred = AuthCredential(
        user_id=u_id,
        username="one_per_user",
        password_hash="a" * 64,
    )
    db_session.add(cred)
    db_session.commit()

    # Second credential for the same user_id must fail (PK violation)
    with pytest.raises(IntegrityError):
        db_session.execute(
            text(
                "INSERT INTO auth_credentials (user_id, username, password_hash) "
                "VALUES (:uid, 'different_username', :hash)"
            ),
            {"uid": u_id, "hash": "b" * 64},
        )
        db_session.flush()
    db_session.rollback()

    # Credential with non-existent user_id must fail FK
    orphan_cred = AuthCredential(
        user_id=uuid.uuid4(),
        username="orphan_user",
        password_hash="c" * 64,
    )
    db_session.add(orphan_cred)
    with pytest.raises(IntegrityError):
        db_session.commit()
    db_session.rollback()

    # User deletion cascades to credential
    user_to_delete = db_session.get(User, u_id)
    assert user_to_delete is not None
    db_session.delete(user_to_delete)
    db_session.commit()
    db_session.expunge_all()
    assert db_session.get(AuthCredential, u_id) is None


def test_auth_credential_password_hash_length_and_repr_security(db_session):
    """Verify password_hash length 32..512 check and repr() omits secret hash value."""
    u = _create_user(db_session)

    # Valid min length 32
    cred_min = AuthCredential(
        user_id=u.id,
        username="hash_test_min",
        password_hash="x" * 32,
    )
    db_session.add(cred_min)
    db_session.commit()
    db_session.delete(cred_min)
    db_session.commit()

    # Valid max length 512
    cred_max = AuthCredential(
        user_id=u.id,
        username="hash_test_max",
        password_hash="y" * 512,
    )
    db_session.add(cred_max)
    db_session.commit()

    # Repr security: repr must not reveal password_hash
    repr_str = repr(cred_max)
    assert "y" * 32 not in repr_str
    assert "hash_test_max" in repr_str
    assert str(u.id) in repr_str

    db_session.delete(cred_max)
    db_session.commit()

    # Invalid: length 31 (too short)
    cred_short = AuthCredential(
        user_id=u.id,
        username="hash_too_short",
        password_hash="z" * 31,
    )
    db_session.add(cred_short)
    with pytest.raises(IntegrityError):
        db_session.flush()
    db_session.rollback()

    # Invalid: length 0 (empty)
    cred_empty = AuthCredential(
        user_id=u.id,
        username="hash_empty",
        password_hash="",
    )
    db_session.add(cred_empty)
    with pytest.raises(IntegrityError):
        db_session.flush()
    db_session.rollback()

    # Invalid: length 513 (too long)
    cred_long = AuthCredential(
        user_id=u.id,
        username="hash_too_long",
        password_hash="w" * 513,
    )
    db_session.add(cred_long)
    with pytest.raises((IntegrityError, DataError)):
        db_session.flush()
    db_session.rollback()


def test_auth_session_token_digest_format_and_uniqueness(db_session):
    """Verify token_digest enforces 64 lowercase hex and uniqueness."""
    u = _create_user(db_session)
    valid_digest1 = _sha256_hex("valid_raw_token_1")
    valid_digest2 = _sha256_hex("valid_raw_token_2")

    now = datetime.now(timezone.utc)
    sess1 = AuthSession(
        id=uuid.uuid4(),
        user_id=u.id,
        token_digest=valid_digest1,
        created_at=now,
        expires_at=now + timedelta(hours=1),
    )
    db_session.add(sess1)
    db_session.commit()

    # Duplicate token_digest must fail uniqueness
    sess_dup = AuthSession(
        id=uuid.uuid4(),
        user_id=u.id,
        token_digest=valid_digest1,
        created_at=now,
        expires_at=now + timedelta(hours=2),
    )
    db_session.add(sess_dup)
    with pytest.raises(IntegrityError):
        db_session.commit()
    db_session.rollback()

    # Invalid formats
    invalid_digests = [
        "a" * 63,                   # 63 chars (too short)
        "a" * 65,                   # 65 chars (too long)
        "A" * 64,                   # uppercase hex
        valid_digest2[:63] + "G",   # non-hex char 'G'
        str(uuid.uuid4()),          # raw UUID with hyphens
        "raw-unhashed-bearer-token-should-never-be-stored-directly-in-db-here",
    ]

    for inv_digest in invalid_digests:
        bad_sess = AuthSession(
            id=uuid.uuid4(),
            user_id=u.id,
            token_digest=inv_digest,
            created_at=now,
            expires_at=now + timedelta(hours=1),
        )
        db_session.add(bad_sess)
        with pytest.raises((IntegrityError, DataError)):
            db_session.flush()
        db_session.rollback()


def test_auth_session_expiry_check_constraint(db_session):
    """Verify ck_auth_sessions_expires_at_after_created_at enforces expires_at > created_at."""
    u = _create_user(db_session)
    now = datetime.now(timezone.utc)

    # expires_at == created_at must fail
    sess_equal = AuthSession(
        id=uuid.uuid4(),
        user_id=u.id,
        token_digest=_sha256_hex("equal_time_sess"),
        created_at=now,
        expires_at=now,
    )
    db_session.add(sess_equal)
    with pytest.raises(IntegrityError):
        db_session.flush()
    db_session.rollback()

    # expires_at < created_at must fail
    sess_past = AuthSession(
        id=uuid.uuid4(),
        user_id=u.id,
        token_digest=_sha256_hex("past_time_sess"),
        created_at=now,
        expires_at=now - timedelta(seconds=1),
    )
    db_session.add(sess_past)
    with pytest.raises(IntegrityError):
        db_session.flush()
    db_session.rollback()

    # expires_at > created_at succeeds
    sess_future = AuthSession(
        id=uuid.uuid4(),
        user_id=u.id,
        token_digest=_sha256_hex("future_time_sess"),
        created_at=now,
        expires_at=now + timedelta(seconds=1),
    )
    db_session.add(sess_future)
    db_session.commit()
    assert db_session.get(AuthSession, sess_future.id) is not None


def test_auth_session_fk_cascade(db_session):
    """Verify user deletion cascades to delete all associated auth sessions."""
    u = _create_user(db_session)
    u_id = u.id
    now = datetime.now(timezone.utc)

    sess = AuthSession(
        id=uuid.uuid4(),
        user_id=u_id,
        token_digest=_sha256_hex("cascade_sess_token"),
        created_at=now,
        expires_at=now + timedelta(days=7),
        revoked_at=None,
    )
    db_session.add(sess)
    db_session.commit()
    sess_id = sess.id

    user_to_delete = db_session.get(User, u_id)
    assert user_to_delete is not None
    db_session.delete(user_to_delete)
    db_session.commit()
    db_session.expunge_all()

    assert db_session.get(AuthSession, sess_id) is None


def test_auth_timestamps_timezone_aware(db_session):
    """Verify created_at, updated_at, expires_at, and completed_at are timezone-aware."""
    u = _create_user(db_session)
    now = datetime.now(timezone.utc)

    cred = AuthCredential(
        user_id=u.id,
        username="tz_aware_user",
        password_hash="x" * 64,
    )
    db_session.add(cred)

    sess = AuthSession(
        id=uuid.uuid4(),
        user_id=u.id,
        token_digest=_sha256_hex("tz_token"),
        expires_at=now + timedelta(days=1),
        revoked_at=now + timedelta(hours=1),
    )
    db_session.add(sess)

    bootstrap = db_session.get(AuthBootstrapState, 1)
    assert bootstrap is not None
    original_completed = bootstrap.completed_at
    bootstrap.completed_at = now

    db_session.commit()

    # Reload and verify tzinfo is present
    reloaded_cred = db_session.get(AuthCredential, u.id)
    assert reloaded_cred.created_at.tzinfo is not None
    assert reloaded_cred.updated_at.tzinfo is not None

    reloaded_sess = db_session.get(AuthSession, sess.id)
    assert reloaded_sess.created_at.tzinfo is not None
    assert reloaded_sess.expires_at.tzinfo is not None
    assert reloaded_sess.revoked_at.tzinfo is not None

    reloaded_boot = db_session.get(AuthBootstrapState, 1)
    assert reloaded_boot.completed_at.tzinfo is not None

    # Reset completed_at to original value
    reloaded_boot.completed_at = original_completed
    db_session.commit()


def test_caller_transaction_rollback_preserves_state(db_session):
    """Verify caller owns transactions and rollback completely undoes flush."""
    u = _create_user(db_session)
    cred = AuthCredential(
        user_id=u.id,
        username="rollback_checker",
        password_hash="x" * 64,
    )
    db_session.add(cred)
    db_session.flush()

    assert db_session.get(AuthCredential, u.id) is not None

    db_session.rollback()
    assert db_session.get(AuthCredential, u.id) is None


def test_auth_migration_preserves_existing_user_and_concept(engine):
    """Exercise ONLY the disposable Docker test DB; never an application DB."""
    user_id, concept_id = uuid.uuid4(), uuid.uuid4()
    with engine.begin() as connection:
        connection.execute(text("INSERT INTO users (id) VALUES (:id)"), {"id": user_id})
        connection.execute(
            text("INSERT INTO concepts (id, owner_id, title, description) "
                 "VALUES (:id, :owner, 'migration sentinel', 'preserve this content')"),
            {"id": concept_id, "owner": user_id},
        )
    try:
        for operation, revision in [("downgrade", "20261112_0001"), ("upgrade", "head")]:
            subprocess.run(
                ["alembic", operation, revision], check=True, timeout=30,
                capture_output=True, text=True,
            )
            with engine.connect() as connection:
                assert connection.scalar(
                    text("SELECT id FROM users WHERE id = :id"), {"id": user_id}
                ) == user_id
                row = connection.execute(
                    text("SELECT owner_id, title, description FROM concepts WHERE id = :id"),
                    {"id": concept_id},
                ).one()
                assert tuple(row) == (user_id, "migration sentinel", "preserve this content")
                auth_tables = {"auth_credentials", "auth_sessions", "auth_bootstrap_state"}
                tables = set(inspect(connection).get_table_names())
                if operation == "downgrade":
                    assert not (auth_tables & tables)
                else:
                    assert auth_tables <= tables
    finally:
        try:
            subprocess.run(
                ["alembic", "upgrade", "head"], check=True, timeout=30,
                capture_output=True, text=True,
            )
        finally:
            with engine.begin() as connection:
                connection.execute(text("DELETE FROM users WHERE id = :id"), {"id": user_id})
