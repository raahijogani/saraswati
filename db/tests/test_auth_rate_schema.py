"""Tests for authentication rate limit schema, constraints, and migration."""

import hashlib
import subprocess
import uuid
from datetime import datetime, timedelta, timezone

import pytest
import sqlalchemy as sa
from sqlalchemy import inspect, text
from sqlalchemy.exc import DataError, IntegrityError

from saraswati_db import AuthRateLimitBucket, User


def test_auth_rate_limit_table_inspector(engine):
    """Verify table, composite PK, columns, nullability, defaults, checks, index, and NO FKs."""
    inspector = inspect(engine)
    tables = set(inspector.get_table_names())
    assert "auth_rate_limit_buckets" in tables

    # Explicitly NO foreign keys
    fks = inspector.get_foreign_keys("auth_rate_limit_buckets")
    assert fks == []

    # Composite primary key
    pk = inspector.get_pk_constraint("auth_rate_limit_buckets")
    assert pk["name"] == "pk_auth_rate_limit_buckets"
    assert set(pk["constrained_columns"]) == {"kind", "subject_digest"}

    # Columns
    cols = {col["name"]: col for col in inspector.get_columns("auth_rate_limit_buckets")}
    expected_cols = {"kind", "subject_digest", "attempt_count", "window_started_at", "expires_at"}
    assert expected_cols.issubset(cols.keys())

    # Nullability: all columns NOT NULL
    for col_name in expected_cols:
        assert cols[col_name]["nullable"] is False, f"Column {col_name} should not be nullable"

    # Exact column types
    assert isinstance(cols["kind"]["type"], sa.String)
    assert cols["kind"]["type"].length == 16
    assert isinstance(cols["subject_digest"]["type"], sa.String)
    assert cols["subject_digest"]["type"].length == 64
    assert isinstance(cols["attempt_count"]["type"], sa.Integer)
    assert isinstance(cols["window_started_at"]["type"], sa.DateTime)
    assert cols["window_started_at"]["type"].timezone is True
    assert isinstance(cols["expires_at"]["type"], sa.DateTime)
    assert cols["expires_at"]["type"].timezone is True

    # Server defaults
    attempt_default = str(cols["attempt_count"]["default"])
    assert "1" in attempt_default
    window_default = str(cols["window_started_at"]["default"])
    assert "clock_timestamp()" in window_default
    assert cols["expires_at"]["default"] is None

    # Check constraints
    checks = {ck["name"] for ck in inspector.get_check_constraints("auth_rate_limit_buckets")}
    assert "ck_auth_rate_limit_buckets_kind" in checks
    assert "ck_auth_rate_limit_buckets_subject_digest_format" in checks
    assert "ck_auth_rate_limit_buckets_attempt_count_range" in checks
    assert "ck_auth_rate_limit_buckets_expires_at_after_window_started_at" in checks

    # Nonunique B-tree expiry index on expires_at
    indexes = {ix["name"]: ix for ix in inspector.get_indexes("auth_rate_limit_buckets")}
    assert "ix_auth_rate_limit_buckets_expires_at" in indexes
    expiry_index = indexes["ix_auth_rate_limit_buckets_expires_at"]
    assert expiry_index["column_names"] == ["expires_at"]
    assert expiry_index["unique"] is False


def test_auth_rate_limit_valid_kinds_and_digest_bounds(db_session):
    """Test all three valid kinds ('global', 'peer', 'username') and digest hex bounds."""
    now = datetime.now(timezone.utc)
    future = now + timedelta(minutes=5)

    # Digest hex bounds: minimum '0'*64, maximum 'f'*64, and standard sha256 hex
    min_hex = "0" * 64
    max_hex = "f" * 64
    sample_hex = hashlib.sha256(b"sample_subject").hexdigest()

    b_global = AuthRateLimitBucket(
        kind="global",
        subject_digest=min_hex,
        expires_at=future,
    )
    b_peer = AuthRateLimitBucket(
        kind="peer",
        subject_digest=max_hex,
        expires_at=future,
    )
    b_username = AuthRateLimitBucket(
        kind="username",
        subject_digest=sample_hex,
        expires_at=future,
    )

    db_session.add_all([b_global, b_peer, b_username])
    db_session.flush()

    assert db_session.get(AuthRateLimitBucket, ("global", min_hex)) is not None
    assert db_session.get(AuthRateLimitBucket, ("peer", max_hex)) is not None
    assert db_session.get(AuthRateLimitBucket, ("username", sample_hex)) is not None


def test_auth_rate_limit_composite_pk_and_same_digest_different_kinds(db_session):
    """Test duplicate composite pair rejected, while same digest with different kind is allowed."""
    now = datetime.now(timezone.utc)
    future = now + timedelta(minutes=10)
    digest = hashlib.sha256(b"shared_counter_subject").hexdigest()

    # Same digest across different kinds
    b_global = AuthRateLimitBucket(kind="global", subject_digest=digest, expires_at=future)
    b_peer = AuthRateLimitBucket(kind="peer", subject_digest=digest, expires_at=future)
    b_user = AuthRateLimitBucket(kind="username", subject_digest=digest, expires_at=future)
    db_session.add_all([b_global, b_peer, b_user])
    db_session.flush()

    # Duplicate composite pair (kind, subject_digest) must be rejected
    with pytest.raises(IntegrityError):
        db_session.execute(
            text(
                "INSERT INTO auth_rate_limit_buckets (kind, subject_digest, expires_at) "
                "VALUES ('peer', :digest, :expires_at)"
            ),
            {"digest": digest, "expires_at": future + timedelta(minutes=1)},
        )
        db_session.flush()
    db_session.rollback()


def test_auth_rate_limit_kind_check_constraint(db_session):
    """Reject kinds not in ('global', 'peer', 'username')."""
    now = datetime.now(timezone.utc)
    future = now + timedelta(minutes=5)
    digest = "a" * 64

    for invalid_kind in ["admin", "user", "GLOBAL", "PEER", "USERNAME", "", "unknown"]:
        bucket = AuthRateLimitBucket(kind=invalid_kind, subject_digest=digest, expires_at=future)
        db_session.add(bucket)
        with pytest.raises(IntegrityError):
            db_session.flush()
        db_session.rollback()


def test_auth_rate_limit_subject_digest_check_constraint(db_session):
    """Reject digest with wrong case, invalid length, or non-hex characters."""
    now = datetime.now(timezone.utc)
    future = now + timedelta(minutes=5)

    # Wrong case (uppercase)
    invalid_cases = [
        "A" * 64,
        ("0123456789abcdef" * 3) + "ABCDEF0123456789",
        "0" * 63 + "F",
    ]
    for inv in invalid_cases:
        bucket = AuthRateLimitBucket(kind="peer", subject_digest=inv, expires_at=future)
        db_session.add(bucket)
        with pytest.raises(IntegrityError):
            db_session.flush()
        db_session.rollback()

    # Wrong length
    invalid_lengths = [
        "0" * 63,
        "0" * 65,
        "",
        "abc123",
    ]
    for inv in invalid_lengths:
        bucket = AuthRateLimitBucket(kind="peer", subject_digest=inv, expires_at=future)
        db_session.add(bucket)
        with pytest.raises((IntegrityError, DataError)):
            db_session.flush()
        db_session.rollback()

    # Non-hex characters
    invalid_chars = [
        "g" * 64,
        "z" * 64,
        "-" * 64,
        ("0" * 63) + "g",
        ("0" * 32) + " " + ("0" * 31),
    ]
    for inv in invalid_chars:
        bucket = AuthRateLimitBucket(kind="peer", subject_digest=inv, expires_at=future)
        db_session.add(bucket)
        with pytest.raises(IntegrityError):
            db_session.flush()
        db_session.rollback()


def test_auth_rate_limit_attempt_count_bounds(db_session):
    """Accept count 1 and 10001; reject count 0, negative, and 10002."""
    now = datetime.now(timezone.utc)
    future = now + timedelta(minutes=5)

    # Valid boundary counts: 1 and 10001
    b_min = AuthRateLimitBucket(
        kind="peer",
        subject_digest="1" * 64,
        attempt_count=1,
        expires_at=future,
    )
    b_max = AuthRateLimitBucket(
        kind="peer",
        subject_digest="2" * 64,
        attempt_count=10001,
        expires_at=future,
    )
    db_session.add_all([b_min, b_max])
    db_session.flush()
    assert b_min.attempt_count == 1
    assert b_max.attempt_count == 10001
    db_session.rollback()

    # Reject 0
    b_zero = AuthRateLimitBucket(kind="peer", subject_digest="3" * 64, attempt_count=0, expires_at=future)
    db_session.add(b_zero)
    with pytest.raises(IntegrityError):
        db_session.flush()
    db_session.rollback()

    # Reject negative (-1)
    b_neg = AuthRateLimitBucket(kind="peer", subject_digest="4" * 64, attempt_count=-1, expires_at=future)
    db_session.add(b_neg)
    with pytest.raises(IntegrityError):
        db_session.flush()
    db_session.rollback()

    # Reject 10002
    b_too_large = AuthRateLimitBucket(kind="peer", subject_digest="5" * 64, attempt_count=10002, expires_at=future)
    db_session.add(b_too_large)
    with pytest.raises(IntegrityError):
        db_session.flush()
    db_session.rollback()


def test_auth_rate_limit_expires_at_after_window_check(db_session):
    """Reject expires_at <= window_started_at."""
    now = datetime.now(timezone.utc)

    # expires_at == window_started_at
    b_equal = AuthRateLimitBucket(
        kind="peer",
        subject_digest="6" * 64,
        window_started_at=now,
        expires_at=now,
    )
    db_session.add(b_equal)
    with pytest.raises(IntegrityError):
        db_session.flush()
    db_session.rollback()

    # expires_at < window_started_at
    b_before = AuthRateLimitBucket(
        kind="peer",
        subject_digest="7" * 64,
        window_started_at=now,
        expires_at=now - timedelta(seconds=1),
    )
    db_session.add(b_before)
    with pytest.raises(IntegrityError):
        db_session.flush()
    db_session.rollback()


def test_auth_rate_limit_timestamps_aware_and_safe_repr(db_session):
    """Returned timestamps are timezone-aware, and safe repr hides obvious subject canary."""
    canary = "deadbeefcafebabe" * 4
    future = datetime.now(timezone.utc) + timedelta(minutes=15)

    bucket = AuthRateLimitBucket(
        kind="username",
        subject_digest=canary,
        expires_at=future,
    )
    db_session.add(bucket)
    db_session.flush()
    db_session.expire(bucket)

    reloaded = db_session.get(AuthRateLimitBucket, ("username", canary))
    assert reloaded is not None
    assert reloaded.window_started_at.tzinfo is not None
    assert reloaded.expires_at.tzinfo is not None

    # Safe repr verification
    repr_str = repr(reloaded)
    assert canary not in repr_str
    assert "deadbeef" not in repr_str
    assert "cafebabe" not in repr_str
    assert "subject_digest" not in repr_str
    assert repr_str == "<AuthRateLimitBucket>"
    # The db_session fixture rolls back the whole ordinary row test.


def test_review_unflushed_bucket_repr_never_echoes_any_inputs():
    canary = "PRIVATE_UNFLUSHED_RATE_INPUT"
    bucket = AuthRateLimitBucket(
        kind=canary, subject_digest=canary, attempt_count=canary,
        window_started_at=canary, expires_at=canary,
    )
    assert repr(bucket) == "<AuthRateLimitBucket>"
    assert canary not in repr(bucket)


def test_auth_rate_limit_independent_of_user_lifecycle(db_session):
    """Rate limit row is independent of users and persists after deleting a test user."""
    test_user = User(id=uuid.uuid4())
    db_session.add(test_user)
    db_session.flush()

    digest = hashlib.sha256(f"user-bound-{test_user.id}".encode("utf-8")).hexdigest()
    future = datetime.now(timezone.utc) + timedelta(minutes=30)
    bucket = AuthRateLimitBucket(
        kind="username",
        subject_digest=digest,
        expires_at=future,
    )
    db_session.add(bucket)
    db_session.flush()

    # Delete the user, then query actual rows rather than a cached ORM instance.
    db_session.delete(test_user)
    db_session.flush()
    surviving = db_session.scalar(
        sa.select(AuthRateLimitBucket).where(
            AuthRateLimitBucket.kind == "username",
            AuthRateLimitBucket.subject_digest == digest,
        ).execution_options(populate_existing=True)
    )
    assert surviving is not None
    assert surviving.attempt_count == 1
    # The fixture rolls back all inserts/deletions, including on assertion failure.


def test_auth_rate_limit_migration_downgrade_and_upgrade_preservation(engine):
    """Actual Alembic downgrade to 20261113_0002 and upgrade to head preservation test."""
    sentinel_user_id = uuid.uuid4()
    sentinel_username = f"sentinel_{uuid.uuid4().hex[:12]}"
    sentinel_session_id = uuid.uuid4()
    sentinel_token_digest = hashlib.sha256(f"sentinel_token_{uuid.uuid4()}".encode("utf-8")).hexdigest()
    sentinel_password_hash = "y" * 64
    sentinel_expires_at = datetime.now(timezone.utc) + timedelta(hours=3)
    consumed_timestamp = datetime(2026, 11, 13, 12, 0, 0, tzinfo=timezone.utc)

    # 1. Snapshot original singleton bootstrap timestamp & insert sentinels before DDL
    with engine.begin() as connection:
        original_completed_at = connection.scalar(
            text("SELECT completed_at FROM auth_bootstrap_state WHERE id = 1")
        )
        connection.execute(
            text("UPDATE auth_bootstrap_state SET completed_at = :ts WHERE id = 1"),
            {"ts": consumed_timestamp},
        )
        connection.execute(
            text("INSERT INTO users (id) VALUES (:id)"),
            {"id": sentinel_user_id},
        )
        connection.execute(
            text(
                "INSERT INTO auth_credentials (user_id, username, password_hash) "
                "VALUES (:user_id, :username, :password_hash)"
            ),
            {
                "user_id": sentinel_user_id,
                "username": sentinel_username,
                "password_hash": sentinel_password_hash,
            },
        )
        connection.execute(
            text(
                "INSERT INTO auth_sessions (id, user_id, token_digest, expires_at) "
                "VALUES (:id, :user_id, :token_digest, :expires_at)"
            ),
            {
                "id": sentinel_session_id,
                "user_id": sentinel_user_id,
                "token_digest": sentinel_token_digest,
                "expires_at": sentinel_expires_at,
            },
        )

    try:
        # 2. Downgrade ONLY 0003: alembic downgrade 20261113_0002
        subprocess.run(
            ["alembic", "downgrade", "20261113_0002"],
            check=True,
            timeout=30,
            capture_output=True,
            text=True,
        )

        with engine.connect() as connection:
            tables = set(inspect(connection).get_table_names())
            assert "auth_rate_limit_buckets" not in tables
            # Previous auth/user rows and consumed bootstrap timestamp unchanged
            assert connection.scalar(
                text("SELECT id FROM users WHERE id = :id"),
                {"id": sentinel_user_id},
            ) == sentinel_user_id

            cred_row = connection.execute(
                text("SELECT username, password_hash FROM auth_credentials WHERE user_id = :id"),
                {"id": sentinel_user_id},
            ).one()
            assert cred_row == (sentinel_username, sentinel_password_hash)

            sess_row = connection.execute(
                text("SELECT token_digest FROM auth_sessions WHERE id = :id"),
                {"id": sentinel_session_id},
            ).one()
            assert sess_row == (sentinel_token_digest,)

            boot_ts = connection.scalar(
                text("SELECT completed_at FROM auth_bootstrap_state WHERE id = 1")
            )
            assert boot_ts == consumed_timestamp

        # 3. Upgrade head: alembic upgrade head
        subprocess.run(
            ["alembic", "upgrade", "head"],
            check=True,
            timeout=30,
            capture_output=True,
            text=True,
        )

        with engine.connect() as connection:
            tables = set(inspect(connection).get_table_names())
            assert "auth_rate_limit_buckets" in tables

            indexes = {ix["name"] for ix in inspect(connection).get_indexes("auth_rate_limit_buckets")}
            assert "ix_auth_rate_limit_buckets_expires_at" in indexes

            # Sentinels and consumed timestamp still unchanged
            assert connection.scalar(
                text("SELECT id FROM users WHERE id = :id"),
                {"id": sentinel_user_id},
            ) == sentinel_user_id

            cred_row = connection.execute(
                text("SELECT username, password_hash FROM auth_credentials WHERE user_id = :id"),
                {"id": sentinel_user_id},
            ).one()
            assert cred_row == (sentinel_username, sentinel_password_hash)

            sess_row = connection.execute(
                text("SELECT token_digest FROM auth_sessions WHERE id = :id"),
                {"id": sentinel_session_id},
            ).one()
            assert sess_row == (sentinel_token_digest,)

            boot_ts = connection.scalar(
                text("SELECT completed_at FROM auth_bootstrap_state WHERE id = 1")
            )
            assert boot_ts == consumed_timestamp

    finally:
        # In finally always restore head, restore ONLY original bootstrap timestamp, remove ONLY sentinel data
        try:
            subprocess.run(
                ["alembic", "upgrade", "head"],
                check=True,
                timeout=30,
                capture_output=True,
                text=True,
            )
        finally:
            with engine.begin() as connection:
                connection.execute(
                    text("UPDATE auth_bootstrap_state SET completed_at = :ts WHERE id = 1"),
                    {"ts": original_completed_at},
                )
                connection.execute(
                    text("DELETE FROM users WHERE id = :id"),
                    {"id": sentinel_user_id},
                )
