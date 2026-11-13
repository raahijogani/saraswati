"""Tests for AuthRateLimitRepository and rate limiting persistence primitives."""

from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone, tzinfo
from types import SimpleNamespace
import math
import threading
import traceback
from typing import Any
import uuid

import pytest
from sqlalchemy import event, func, inspect, select, text
from sqlalchemy.exc import DBAPIError, IntegrityError, OperationalError
from sqlalchemy.orm import Session, sessionmaker

from saraswati_db.auth_models import (
    AuthBootstrapState,
    AuthCredential,
    AuthSession,
)
from saraswati_db.auth_rate_models import AuthRateLimitBucket
from saraswati_db.auth_rate_repository import (
    AuthRateKind,
    AuthRateLimitError,
    AuthRateLimitRepository,
    AuthRateStateError,
    RateLimitDecision,
    __all__ as repo_all,
)
from saraswati_db.models import Base, User


@pytest.fixture
def rate_limit_db(engine):
    """Provide an isolated PostgreSQL schema per test containing ONLY AuthRateLimitBucket."""
    schema_name = f"test_rate_{uuid.uuid4().hex}"
    with engine.connect() as conn:
        conn.execute(text(f'CREATE SCHEMA "{schema_name}"'))
        conn.commit()

    translated_engine = engine.execution_options(
        schema_translate_map={None: schema_name}
    )
    try:
        Base.metadata.create_all(bind=translated_engine, tables=[AuthRateLimitBucket.__table__])
        SessionLocal = sessionmaker(bind=translated_engine)
        yield translated_engine, SessionLocal, schema_name
    finally:
        with engine.connect() as conn:
            conn.execute(text(f'DROP SCHEMA "{schema_name}" CASCADE'))
            conn.commit()


@pytest.fixture
def rate_session(rate_limit_db):
    """Provide a single session bound to the isolated rate limit schema."""
    _, SessionLocal, _ = rate_limit_db
    session = SessionLocal()
    try:
        yield session
    finally:
        session.rollback()
        session.close()


@pytest.fixture
def no_sql_session(rate_session, monkeypatch):
    def unexpected_sql(*args, **kwargs):
        pytest.fail("Invalid input attempted SQL")
    monkeypatch.setattr(rate_session, "execute", unexpected_sql)
    return rate_session


# =============================================================================
# 1) Module Exports and Exception Hierarchy
# =============================================================================

def test_module_exports_and_exception_hierarchy():
    """Verify exact public surface, inheritance, and constant messages."""
    expected_exports = {
        "AuthRateKind",
        "AuthRateLimitError",
        "AuthRateStateError",
        "RateLimitDecision",
        "AuthRateLimitRepository",
    }
    assert set(repo_all) == expected_exports

    # AuthRateLimitError subclasses ValueError with constant message
    err = AuthRateLimitError("canary_ignored")
    assert isinstance(err, ValueError)
    assert str(err) == "Invalid authentication rate-limit request"

    # AuthRateStateError subclasses RuntimeError with constant message
    state_err = AuthRateStateError("canary_ignored")
    assert isinstance(state_err, RuntimeError)
    assert str(state_err) == "Invalid authentication rate-limit state"

    # RateLimitDecision frozen and slots
    dec = RateLimitDecision(allowed=True, retry_after_seconds=0)
    with pytest.raises(Exception):
        dec.allowed = False  # type: ignore[misc]
    assert not hasattr(dec, "subject_digest")
    assert not hasattr(dec, "kind")
    assert "digest" not in repr(dec)


# =============================================================================
# 2) Pre-SQL Input Validation and Canary Leakage Prevention
# =============================================================================

@pytest.mark.parametrize(
    "invalid_kind",
    ["", "GLOBAL", "PEER", "USERNAME", "admin", "user", 123, None, True, False, "peer "],
)
def test_pre_sql_validation_invalid_kind(no_sql_session, invalid_kind):
    repo = AuthRateLimitRepository(no_sql_session)
    with pytest.raises(AuthRateLimitError) as exc_info:
        repo.consume(
            kind=invalid_kind,  # type: ignore[arg-type]
            subject_digest="a" * 64,
            limit=5,
            window_seconds=60,
        )
    assert str(exc_info.value) == "Invalid authentication rate-limit request"


@pytest.mark.parametrize(
    "invalid_digest",
    [
        None,
        123,
        b"a" * 64,
        True,
        False,
        "a" * 63,
        "a" * 65,
        "",
        "A" * 64,
        "0" * 63 + "F",
        "g" * 64,
        "z" * 64,
        "-" * 64,
        " " * 64,
        ("0" * 32) + "\n" + ("0" * 31),
    ],
)
def test_pre_sql_validation_invalid_digest(no_sql_session, invalid_digest):
    repo = AuthRateLimitRepository(no_sql_session)
    with pytest.raises(AuthRateLimitError) as exc_info:
        repo.consume(
            kind="peer",
            subject_digest=invalid_digest,  # type: ignore[arg-type]
            limit=5,
            window_seconds=60,
        )
    assert str(exc_info.value) == "Invalid authentication rate-limit request"


@pytest.mark.parametrize(
    "invalid_limit",
    [True, False, None, 1.5, "10", 0, -1, 10001, 10**18, float("nan"), float("inf")],
)
def test_pre_sql_validation_invalid_limit(no_sql_session, invalid_limit):
    repo = AuthRateLimitRepository(no_sql_session)
    with pytest.raises(AuthRateLimitError) as exc_info:
        repo.consume(
            kind="peer",
            subject_digest="a" * 64,
            limit=invalid_limit,  # type: ignore[arg-type]
            window_seconds=60,
        )
    assert str(exc_info.value) == "Invalid authentication rate-limit request"


@pytest.mark.parametrize(
    "invalid_window",
    [True, False, None, 1.0, "60", 0, -1, 3601, 10**18, float("nan")],
)
def test_pre_sql_validation_invalid_window_seconds(no_sql_session, invalid_window):
    repo = AuthRateLimitRepository(no_sql_session)
    with pytest.raises(AuthRateLimitError) as exc_info:
        repo.consume(
            kind="peer",
            subject_digest="a" * 64,
            limit=5,
            window_seconds=invalid_window,  # type: ignore[arg-type]
        )
    assert str(exc_info.value) == "Invalid authentication rate-limit request"


@pytest.mark.parametrize(
    "invalid_cleanup_limit",
    [True, False, None, 0, -1, 501, 10**18, 1.5, "100", float("nan")],
)
def test_pre_sql_validation_invalid_cleanup_limit(no_sql_session, invalid_cleanup_limit):
    repo = AuthRateLimitRepository(no_sql_session)
    with pytest.raises(AuthRateLimitError) as exc_info:
        repo.cleanup_expired(limit=invalid_cleanup_limit)  # type: ignore[arg-type]
    assert str(exc_info.value) == "Invalid authentication rate-limit request"


def test_invalid_session_constructor():
    with pytest.raises(AuthRateLimitError):
        AuthRateLimitRepository(None)  # type: ignore[arg-type]
    with pytest.raises(AuthRateLimitError):
        AuthRateLimitRepository("not_a_session")  # type: ignore[arg-type]


def test_canary_absent_from_formatted_traceback(rate_session):
    """Canary values in invalid inputs must not appear anywhere in formatted traceback."""
    repo = AuthRateLimitRepository(rate_session)
    canary_kind = "CANARY_SECRET_KIND_98765"
    canary_digest = "CANARY_SECRET_DIGEST_" + ("a" * 43)

    try:
        repo.consume(
            kind=canary_kind,  # type: ignore[arg-type]
            subject_digest="0" * 64,
            limit=5,
            window_seconds=60,
        )
    except AuthRateLimitError:
        tb = traceback.format_exc()
        assert canary_kind not in tb

    try:
        repo.consume(
            kind="peer",
            subject_digest=canary_digest,
            limit=5,
            window_seconds=60,
        )
    except AuthRateLimitError:
        tb = traceback.format_exc()
        assert canary_digest not in tb


def test_no_sql_executed_on_validation_failure(rate_limit_db, rate_session):
    """Ensure no SQL statement reaches the database when validation fails."""
    translated_engine, _, _ = rate_limit_db
    statements: list[str] = []

    def listener(conn, cursor, statement, parameters, context, executemany):
        statements.append(statement)

    event.listen(translated_engine, "before_cursor_execute", listener)
    try:
        repo = AuthRateLimitRepository(rate_session)
        with pytest.raises(AuthRateLimitError):
            repo.consume(
                kind="invalid_kind",  # type: ignore[arg-type]
                subject_digest="a" * 64,
                limit=5,
                window_seconds=60,
            )
        assert len(statements) == 0
    finally:
        event.remove(translated_engine, "before_cursor_execute", listener)


# =============================================================================
# 3) Bounded Consume Behaviors: Limits, Saturation, Decisions, Expiry
# =============================================================================

def test_consume_limit_and_blocked_saturation(rate_session):
    """limit=2, 5 calls => 2 allowed, 3 denied, attempt_count saturated at 3, expiry unchanged."""
    repo = AuthRateLimitRepository(rate_session)
    digest = "a" * 64
    table = AuthRateLimitBucket.__table__

    # Call 1: Allowed, count 1
    d1 = repo.consume(kind="peer", subject_digest=digest, limit=2, window_seconds=60)
    assert d1.allowed is True
    assert d1.retry_after_seconds == 0

    # Call 2: Allowed, count 2 (exact limit reached)
    d2 = repo.consume(kind="peer", subject_digest=digest, limit=2, window_seconds=60)
    assert d2.allowed is True
    assert d2.retry_after_seconds == 0

    # Inspect DB after call 2
    row2 = rate_session.execute(
        select(table.c.attempt_count, table.c.window_started_at, table.c.expires_at).where(
            table.c.kind == "peer", table.c.subject_digest == digest
        )
    ).one()
    assert row2.attempt_count == 2
    initial_start = row2.window_started_at
    initial_expiry = row2.expires_at

    # Call 3: Denied, count 3 (limit + 1)
    d3 = repo.consume(kind="peer", subject_digest=digest, limit=2, window_seconds=60)
    assert d3.allowed is False
    assert 1 <= d3.retry_after_seconds <= 60

    # Call 4: Denied, count saturates safely at 3
    d4 = repo.consume(kind="peer", subject_digest=digest, limit=2, window_seconds=60)
    assert d4.allowed is False
    assert 1 <= d4.retry_after_seconds <= 60

    # Call 5: Denied, count still 3
    d5 = repo.consume(kind="peer", subject_digest=digest, limit=2, window_seconds=60)
    assert d5.allowed is False
    assert 1 <= d5.retry_after_seconds <= 60

    # Verify DB row: count saturated at 3, expiry and window start strictly unchanged
    row5 = rate_session.execute(
        select(table.c.attempt_count, table.c.window_started_at, table.c.expires_at).where(
            table.c.kind == "peer", table.c.subject_digest == digest
        )
    ).one()
    assert row5.attempt_count == 3
    assert row5.window_started_at == initial_start
    assert row5.expires_at == initial_expiry


def test_independent_kinds_and_subjects(rate_session):
    """Same digest across different kinds and different digests within same kind are independent."""
    repo = AuthRateLimitRepository(rate_session)
    shared_digest = "b" * 64

    # Consume limit=1 on kind 'global'
    g1 = repo.consume(kind="global", subject_digest=shared_digest, limit=1, window_seconds=60)
    g2 = repo.consume(kind="global", subject_digest=shared_digest, limit=1, window_seconds=60)
    assert g1.allowed is True
    assert g2.allowed is False

    # Same digest on 'peer' is independent and allowed
    p1 = repo.consume(kind="peer", subject_digest=shared_digest, limit=1, window_seconds=60)
    assert p1.allowed is True

    # Same digest on 'username' is independent and allowed
    u1 = repo.consume(kind="username", subject_digest=shared_digest, limit=1, window_seconds=60)
    assert u1.allowed is True

    # Different digest on 'peer' is independent
    diff_digest = "c" * 64
    p_diff = repo.consume(kind="peer", subject_digest=diff_digest, limit=1, window_seconds=60)
    assert p_diff.allowed is True


def test_process_restart_independence(rate_limit_db):
    """A new repository and Session instance sees committed counters (process independence)."""
    _, SessionLocal, _ = rate_limit_db
    digest = "d" * 64

    # Session 1 consumes 1 attempt and commits
    with SessionLocal() as session1:
        repo1 = AuthRateLimitRepository(session1)
        d1 = repo1.consume(kind="username", subject_digest=digest, limit=2, window_seconds=60)
        assert d1.allowed is True
        session1.commit()

    # Session 2 (simulating restart / different worker process) consumes next attempt
    with SessionLocal() as session2:
        repo2 = AuthRateLimitRepository(session2)
        d2 = repo2.consume(kind="username", subject_digest=digest, limit=2, window_seconds=60)
        assert d2.allowed is True
        d3 = repo2.consume(kind="username", subject_digest=digest, limit=2, window_seconds=60)
        assert d3.allowed is False
        session2.commit()


def test_repository_never_commits_or_closes_caller_session(rate_limit_db):
    """Repository leaves caller session active; uncommitted state invisible until committed."""
    _, SessionLocal, _ = rate_limit_db
    digest = "e" * 64
    table = AuthRateLimitBucket.__table__

    with SessionLocal() as session1:
        repo1 = AuthRateLimitRepository(session1)
        repo1.consume(kind="peer", subject_digest=digest, limit=1, window_seconds=60)
        assert session1.is_active is True

        # Second session cannot see uncommitted row
        with SessionLocal() as session2:
            row = session2.execute(
                select(table.c.attempt_count).where(
                    table.c.kind == "peer", table.c.subject_digest == digest
                )
            ).one_or_none()
            assert row is None

        # Rollback in session1 completely undos the attempt
        session1.rollback()

    with SessionLocal() as session3:
        row = session3.execute(
            select(table.c.attempt_count).where(
                table.c.kind == "peer", table.c.subject_digest == digest
            )
        ).one_or_none()
        assert row is None


def test_caller_pending_objects_not_flushed(rate_session):
    """Unrelated dirty or invalid pending objects in caller session are not flushed."""
    # Add an unflushable bucket that violates check constraint
    invalid_pending = AuthRateLimitBucket(
        kind="invalid_kind",
        subject_digest="0" * 64,
        attempt_count=1,
        expires_at=datetime.now(timezone.utc) + timedelta(minutes=1),
    )
    rate_session.add(invalid_pending)
    assert invalid_pending in rate_session.new

    repo = AuthRateLimitRepository(rate_session)
    digest = "1" * 64
    decision = repo.consume(kind="global", subject_digest=digest, limit=5, window_seconds=60)
    assert decision.allowed is True

    # Assert pending object is STILL in session.new and was NOT flushed to DB
    assert invalid_pending in rate_session.new

    # Cleanup expired also does not flush pending objects
    deleted = repo.cleanup_expired(limit=10)
    assert deleted == 0
    assert invalid_pending in rate_session.new

    # Expunge to leave session clean
    rate_session.expunge(invalid_pending)


# =============================================================================
# 4) DB Wall Clock vs Transaction Start Time (func.clock_timestamp)
# =============================================================================

def test_db_wall_clock_not_transaction_start(rate_session):
    """Ensure clock_timestamp() is used, not func.now().

    Pins transaction func.now(), sleeps, reads clock_timestamp(), seeds bucket
    with expires_at strictly BETWEEN func.now() and clock_timestamp().
    Repository must evaluate bucket as expired and reset counter to 1.
    """
    repo = AuthRateLimitRepository(rate_session)
    digest = "2" * 64
    table = AuthRateLimitBucket.__table__

    # 1. Pin transaction start timestamp
    tx_start = rate_session.scalar(select(func.now()))
    assert tx_start is not None

    # 2. Advance DB wall clock past tx_start
    rate_session.execute(text("SELECT pg_sleep(0.05)"))
    later_clock = rate_session.scalar(select(func.clock_timestamp()))
    assert later_clock is not None
    assert later_clock > tx_start

    # 3. Seed bucket with expiry strictly BETWEEN tx_start and later_clock
    seed_expiry = tx_start + (later_clock - tx_start) / 2
    assert tx_start < seed_expiry < later_clock

    seed_window_start = tx_start - timedelta(seconds=60)
    rate_session.execute(
        table.insert().values(
            kind="peer",
            subject_digest=digest,
            attempt_count=5,  # Exceeded limit
            window_started_at=seed_window_start,
            expires_at=seed_expiry,
        )
    )

    # 4. In the SAME transaction (where func.now() is still tx_start < seed_expiry),
    # consume with limit=2. If func.now() were used, it would be treated as unexpired
    # and denied. With clock_timestamp(), it is expired and reset to count 1!
    decision = repo.consume(kind="peer", subject_digest=digest, limit=2, window_seconds=60)
    assert decision.allowed is True
    assert decision.retry_after_seconds == 0

    # 5. Verify row count was reset to 1 and window was updated
    row = rate_session.execute(
        select(table.c.attempt_count, table.c.window_started_at, table.c.expires_at).where(
            table.c.kind == "peer", table.c.subject_digest == digest
        )
    ).one()
    assert row.attempt_count == 1
    assert row.window_started_at >= later_clock
    assert row.expires_at > row.window_started_at


# =============================================================================
# 5) Concurrency: Missing Key and Expired Bucket Resets
# =============================================================================

def test_concurrent_missing_key_creation(rate_limit_db):
    """8 concurrent threads on missing key with limit=4: exactly 4 allowed, 4 denied, count 5."""
    _, SessionLocal, _ = rate_limit_db
    digest = "3" * 64
    table = AuthRateLimitBucket.__table__
    num_threads = 8
    limit = 4
    window = 60

    barrier = threading.Barrier(num_threads)
    results: list[RateLimitDecision] = []
    errors: list[Exception] = []

    def worker():
        try:
            with SessionLocal() as session:
                session.execute(text("SET LOCAL lock_timeout = '5s'"))
                session.execute(text("SET LOCAL statement_timeout = '5s'"))
                repo = AuthRateLimitRepository(session)
                barrier.wait(timeout=10.0)
                decision = repo.consume(
                    kind="peer",
                    subject_digest=digest,
                    limit=limit,
                    window_seconds=window,
                )
                session.commit()
                results.append(decision)
        except Exception as e:
            errors.append(e)

    threads = [threading.Thread(target=worker) for _ in range(num_threads)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(timeout=15.0)

    assert errors == []
    assert len(results) == num_threads

    allowed_count = sum(1 for r in results if r.allowed)
    denied_count = sum(1 for r in results if not r.allowed)
    assert allowed_count == limit
    assert denied_count == num_threads - limit

    # Exactly 1 row in table with attempt_count == limit + 1 == 5
    with SessionLocal() as verify_session:
        rows = verify_session.execute(
            select(table.c.attempt_count).where(
                table.c.kind == "peer", table.c.subject_digest == digest
            )
        ).all()
        assert len(rows) == 1
        assert rows[0][0] == limit + 1


def test_concurrent_expired_bucket_reset(rate_limit_db):
    """8 concurrent threads racing on an expired bucket: exactly 4 allowed, 4 denied, count 5."""
    _, SessionLocal, _ = rate_limit_db
    digest = "4" * 64
    table = AuthRateLimitBucket.__table__
    num_threads = 8
    limit = 4
    window = 60

    # Seed an already expired bucket
    with SessionLocal() as seed_session:
        past = datetime.now(timezone.utc) - timedelta(seconds=120)
        seed_session.execute(
            table.insert().values(
                kind="username",
                subject_digest=digest,
                attempt_count=5,
                window_started_at=past - timedelta(seconds=60),
                expires_at=past,
            )
        )
        seed_session.commit()

    barrier = threading.Barrier(num_threads)
    results: list[RateLimitDecision] = []
    errors: list[Exception] = []

    def worker():
        try:
            with SessionLocal() as session:
                session.execute(text("SET LOCAL lock_timeout = '5s'"))
                session.execute(text("SET LOCAL statement_timeout = '5s'"))
                repo = AuthRateLimitRepository(session)
                barrier.wait(timeout=10.0)
                decision = repo.consume(
                    kind="username",
                    subject_digest=digest,
                    limit=limit,
                    window_seconds=window,
                )
                session.commit()
                results.append(decision)
        except Exception as e:
            errors.append(e)

    threads = [threading.Thread(target=worker) for _ in range(num_threads)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(timeout=15.0)

    assert errors == []
    assert len(results) == num_threads

    allowed_count = sum(1 for r in results if r.allowed)
    denied_count = sum(1 for r in results if not r.allowed)
    assert allowed_count == limit
    assert denied_count == num_threads - limit

    with SessionLocal() as verify_session:
        rows = verify_session.execute(
            select(table.c.attempt_count).where(
                table.c.kind == "username", table.c.subject_digest == digest
            )
        ).all()
        assert len(rows) == 1
        assert rows[0][0] == limit + 1


# =============================================================================
# 6) Cleanup Expired: Batching, Skip Locked, Rollback, SQL Capture
# =============================================================================

def test_cleanup_expired_bounded_batching_and_active_untouched(rate_session):
    """cleanup_expired obeys limit batching, deletes only expired rows, active untouched."""
    repo = AuthRateLimitRepository(rate_session)
    table = AuthRateLimitBucket.__table__
    now = datetime.now(timezone.utc)

    # Seed 7 expired rows and 3 active unexpired rows
    for i in range(7):
        rate_session.execute(
            table.insert().values(
                kind="peer",
                subject_digest=f"{i:02x}" * 32,
                attempt_count=1,
                window_started_at=now - timedelta(seconds=120),
                expires_at=now - timedelta(seconds=60 + i),
            )
        )
    for i in range(7, 10):
        rate_session.execute(
            table.insert().values(
                kind="peer",
                subject_digest=f"{i:02x}" * 32,
                attempt_count=1,
                window_started_at=now,
                expires_at=now + timedelta(seconds=300),
            )
        )
    rate_session.flush()

    # Batch 1 with limit=3 deletes 3
    deleted_1 = repo.cleanup_expired(limit=3)
    assert deleted_1 == 3

    # Batch 2 with limit=3 deletes 3
    deleted_2 = repo.cleanup_expired(limit=3)
    assert deleted_2 == 3

    # Batch 3 with limit=3 deletes remaining 1 expired row
    deleted_3 = repo.cleanup_expired(limit=3)
    assert deleted_3 == 1

    # Batch 4: no more expired rows
    deleted_4 = repo.cleanup_expired(limit=3)
    assert deleted_4 == 0

    # The 3 active rows remain untouched
    remaining = rate_session.execute(select(table.c.subject_digest)).scalars().all()
    assert len(remaining) == 3


def test_cleanup_skip_locked_and_release(rate_limit_db):
    """Locked expired rows are skipped by SKIP LOCKED; eligible after lock released."""
    _, SessionLocal, _ = rate_limit_db
    table = AuthRateLimitBucket.__table__
    now = datetime.now(timezone.utc)
    d1 = "5" * 64
    d2 = "6" * 64

    with SessionLocal() as seed_session:
        seed_session.execute(
            table.insert().values(
                [
                    {
                        "kind": "peer",
                        "subject_digest": d1,
                        "attempt_count": 1,
                        "window_started_at": now - timedelta(seconds=120),
                        "expires_at": now - timedelta(seconds=60),
                    },
                    {
                        "kind": "peer",
                        "subject_digest": d2,
                        "attempt_count": 1,
                        "window_started_at": now - timedelta(seconds=120),
                        "expires_at": now - timedelta(seconds=30),
                    },
                ]
            )
        )
        seed_session.commit()

    # Session 1 locks d1 with FOR UPDATE
    with SessionLocal() as session1:
        session1.execute(
            select(table.c.kind, table.c.subject_digest)
            .where(table.c.subject_digest == d1)
            .with_for_update()
        )

        # Bound a regression that accidentally removes SKIP LOCKED.
        with SessionLocal() as session2:
            session2.execute(text("SET LOCAL statement_timeout = '2s'"))
            session2.execute(text("SET LOCAL lock_timeout = '1s'"))
            repo2 = AuthRateLimitRepository(session2)
            deleted = repo2.cleanup_expired(limit=10)
            assert deleted == 1
            session2.commit()

        # Session 1 rolls back, releasing lock on d1
        session1.rollback()

    # Session 3 now deletes d1
    with SessionLocal() as session3:
        repo3 = AuthRateLimitRepository(session3)
        deleted = repo3.cleanup_expired(limit=10)
        assert deleted == 1
        session3.commit()


def test_cleanup_rollback_restores_deletion(rate_limit_db):
    """Caller rollback restores deleted expired rows."""
    _, SessionLocal, _ = rate_limit_db
    table = AuthRateLimitBucket.__table__
    now = datetime.now(timezone.utc)
    digest = "7" * 64

    # 1. Seed an expired bucket and commit it so it is durable
    with SessionLocal() as seed_session:
        seed_session.execute(
            table.insert().values(
                kind="peer",
                subject_digest=digest,
                attempt_count=1,
                window_started_at=now - timedelta(seconds=120),
                expires_at=now - timedelta(seconds=60),
            )
        )
        seed_session.commit()

    # 2. In caller session, cleanup_expired deletes it, but rollback restores it
    with SessionLocal() as session:
        repo = AuthRateLimitRepository(session)
        deleted = repo.cleanup_expired(limit=10)
        assert deleted == 1

        row_deleted = session.execute(
            select(table.c.attempt_count).where(table.c.subject_digest == digest)
        ).one_or_none()
        assert row_deleted is None

        # Rollback restores row
        session.rollback()

        row_restored = session.execute(
            select(table.c.attempt_count).where(table.c.subject_digest == digest)
        ).one_or_none()
        assert row_restored is not None


def test_cleanup_sql_capture(rate_limit_db, rate_session):
    """Capture SQL during cleanup: verifies LIMIT, FOR UPDATE, SKIP LOCKED, and rate table only."""
    translated_engine, _, _ = rate_limit_db
    captured_statements: list[str] = []

    def listener(conn, cursor, statement, parameters, context, executemany):
        captured_statements.append(statement.upper())

    event.listen(translated_engine, "before_cursor_execute", listener)
    try:
        repo = AuthRateLimitRepository(rate_session)
        repo.cleanup_expired(limit=42)

        assert len(captured_statements) >= 1
        delete_sql = next((s for s in captured_statements if "DELETE" in s), None)
        assert delete_sql is not None

        # Verify key clauses
        assert "AUTH_RATE_LIMIT_BUCKETS" in delete_sql
        assert "LIMIT" in delete_sql
        assert "FOR UPDATE" in delete_sql
        assert "SKIP LOCKED" in delete_sql

        # No user, auth, or graph tables referenced
        for forbidden in ["USERS", "AUTH_CREDENTIALS", "AUTH_SESSIONS", "CONCEPTS", "EDGES"]:
            assert forbidden not in delete_sql
    finally:
        event.remove(translated_engine, "before_cursor_execute", listener)


# =============================================================================
# 7) Timezone Normalization and DB Failure Propagation
# =============================================================================

def test_session_timezone_normalization_to_utc(rate_session):
    """Session configured with non-UTC timezone normalizes cleanly to UTC without drift."""
    rate_session.execute(text("SET LOCAL timezone = 'America/New_York'"))
    repo = AuthRateLimitRepository(rate_session)
    digest = "8" * 64

    # Call 1: Allowed
    d1 = repo.consume(kind="peer", subject_digest=digest, limit=1, window_seconds=60)
    assert d1.allowed is True
    assert d1.retry_after_seconds == 0

    # Call 2: Denied with positive retry_after_seconds <= 60
    d2 = repo.consume(kind="peer", subject_digest=digest, limit=1, window_seconds=60)
    assert d2.allowed is False
    assert 1 <= d2.retry_after_seconds <= 60


def test_database_failures_propagate_not_masquerade(rate_limit_db, rate_session):
    """Database failures must propagate up to caller and never return allowed=True."""
    translated_engine, _, _ = rate_limit_db
    repo = AuthRateLimitRepository(rate_session)

    def fail_listener(conn, cursor, statement, parameters, context, executemany):
        raise OperationalError("Simulated DB connection error", None, Exception())

    event.listen(translated_engine, "before_cursor_execute", fail_listener)
    try:
        with pytest.raises(OperationalError) as exc_info:
            repo.consume(kind="peer", subject_digest="9" * 64, limit=5, window_seconds=60)
        assert "Simulated DB connection error" in str(exc_info.value)

        with pytest.raises(OperationalError) as exc_info:
            repo.cleanup_expired(limit=10)
        assert "Simulated DB connection error" in str(exc_info.value)
    finally:
        event.remove(translated_engine, "before_cursor_execute", fail_listener)


@pytest.mark.parametrize("field", ["clock", "expiry"])
@pytest.mark.parametrize("broken_offset", [False, True])
def test_review_malformed_state_timezone_is_typed_and_redacted(
    rate_session, monkeypatch, field, broken_offset,
):
    canary = "PRIVATE_RATE_STATE_CANARY"

    class InvalidTimezone(tzinfo):
        def utcoffset(self, dt):
            if broken_offset:
                raise RuntimeError(canary)
            return None

    good = datetime(2026, 11, 13, tzinfo=timezone.utc)
    malformed = good.replace(tzinfo=InvalidTimezone())
    clock = malformed if field == "clock" else good
    expiry = malformed if field == "expiry" else good + timedelta(seconds=60)
    results = [
        SimpleNamespace(scalar_one_or_none=lambda: clock),
        SimpleNamespace(one_or_none=lambda: (1, expiry)),
    ]
    monkeypatch.setattr(rate_session, "execute", lambda *a, **kw: results.pop(0))
    with pytest.raises(AuthRateStateError) as exc:
        AuthRateLimitRepository(rate_session).consume(
            kind="peer", subject_digest="a" * 64, limit=2, window_seconds=60,
        )
    assert str(exc.value) == "Invalid authentication rate-limit state"
    assert exc.value.__cause__ is None
    assert exc.value.__suppress_context__ is True
    assert canary not in "".join(traceback.format_exception(exc.value))
