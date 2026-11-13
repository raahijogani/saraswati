"""Tests for AuthRepository and authentication persistence primitives."""

import threading
import traceback
import uuid
from datetime import datetime, timedelta, timezone, tzinfo
import pytest
from sqlalchemy import delete, event, func, select, text, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import sessionmaker

from saraswati_db.auth_models import (
    AuthBootstrapState,
    AuthCredential,
    AuthSession,
)
from saraswati_db.auth_repository import (
    AuthBootstrapClosedError,
    AuthPrincipal,
    AuthRepository,
    AuthRepositoryError,
    AuthStateError,
    CredentialSnapshot,
    SessionSnapshot,
)
from saraswati_db.models import Base, User


AUTH_TABLES = [
    User.__table__,
    AuthCredential.__table__,
    AuthSession.__table__,
    AuthBootstrapState.__table__,
]

VALID_HASH = "a" * 64
VALID_DIGEST = "b" * 64


@pytest.fixture
def isolated_db(engine):
    """Provide an isolated PostgreSQL schema per test with seeded singleton."""
    schema_name = f"test_auth_{uuid.uuid4().hex[:16]}"
    with engine.connect() as conn:
        conn.execute(text(f'CREATE SCHEMA "{schema_name}"'))
        conn.commit()

    translated_engine = engine.execution_options(
        schema_translate_map={None: schema_name}
    )
    Base.metadata.create_all(bind=translated_engine, tables=AUTH_TABLES)

    SessionLocal = sessionmaker(bind=translated_engine)
    with SessionLocal() as seed_session:
        seed_session.add(AuthBootstrapState(id=1, completed_at=None))
        seed_session.commit()

    try:
        yield translated_engine, SessionLocal
    finally:
        with engine.connect() as conn:
            conn.execute(text(f'DROP SCHEMA "{schema_name}" CASCADE'))
            conn.commit()


@pytest.fixture
def auth_session(isolated_db):
    """Provide a single session bound to the isolated schema."""
    _, SessionLocal = isolated_db
    session = SessionLocal()
    try:
        yield session
    finally:
        session.rollback()
        session.close()


# =============================================================================
# 1) Bootstrap advisory/closed/missing/inconsistent states & survivability
# =============================================================================

def test_bootstrap_advisory_availability(auth_session):
    """is_bootstrap_available returns True initially and is advisory/non-locking."""
    repo = AuthRepository(auth_session)
    assert repo.is_bootstrap_available() is True


def test_bootstrap_missing_singleton_fails_closed(auth_session):
    """Missing singleton id=1 raises AuthStateError and never auto-reseeds."""
    state = auth_session.scalar(
        select(AuthBootstrapState).where(AuthBootstrapState.id == 1)
    )
    auth_session.delete(state)
    auth_session.flush()

    repo = AuthRepository(auth_session)
    with pytest.raises(AuthStateError) as exc_info:
        repo.is_bootstrap_available()
    assert "missing" in str(exc_info.value).lower()

    with pytest.raises(AuthStateError) as exc_info2:
        repo.bootstrap_account("admin_user", VALID_HASH)
    assert "missing" in str(exc_info2.value).lower()


def test_bootstrap_inconsistent_credentials_exist_fails_closed(auth_session):
    """Inconsistent state (credentials exist while flag is open) fails closed."""
    user = User(id=uuid.uuid4())
    auth_session.add(user)
    cred = AuthCredential(
        user_id=user.id,
        username="existing_user",
        password_hash=VALID_HASH,
    )
    auth_session.add(cred)
    auth_session.flush()

    repo = AuthRepository(auth_session)
    # Advisory check sees credentials and returns False
    assert repo.is_bootstrap_available() is False

    # Bootstrap mutation under row lock detects inconsistent credentials and raises AuthStateError
    with pytest.raises(AuthStateError) as exc_info:
        repo.bootstrap_account("new_admin", VALID_HASH)
    assert "inconsistent" in str(exc_info.value).lower()


def test_bootstrap_atomicity_and_caller_rollback(auth_session):
    """Bootstrap changes are flushed; caller rollback undoes everything cleanly."""
    repo = AuthRepository(auth_session)

    principal = repo.bootstrap_account("admin_user", VALID_HASH)
    assert isinstance(principal, AuthPrincipal)
    assert principal.username == "admin_user"
    assert isinstance(principal.user_id, uuid.UUID)

    # In uncommitted transaction: user and credential exist, completed_at is set
    state = auth_session.scalar(
        select(AuthBootstrapState).where(AuthBootstrapState.id == 1)
    )
    assert state.completed_at is not None

    # Caller rolls back
    auth_session.rollback()

    # After rollback: completed_at is None, user and cred are gone, bootstrap open again
    state_after = auth_session.scalar(
        select(AuthBootstrapState).where(AuthBootstrapState.id == 1)
    )
    assert state_after.completed_at is None
    assert repo.is_bootstrap_available() is True
    assert repo.get_credential("admin_user") is None

    # Retry succeeds
    principal2 = repo.bootstrap_account("admin_user", VALID_HASH)
    auth_session.commit()
    assert principal2.username == "admin_user"

    # Now closed
    assert repo.is_bootstrap_available() is False
    with pytest.raises(AuthBootstrapClosedError):
        repo.bootstrap_account("admin2", VALID_HASH)


def test_bootstrap_completed_flag_survives_deleting_all_accounts(auth_session):
    """Completed flag survives deleting all accounts and permanently blocks re-bootstrap."""
    repo = AuthRepository(auth_session)
    principal = repo.bootstrap_account("admin_user", VALID_HASH)
    auth_session.commit()

    # Delete all sessions, credentials, and users via ORM constructs (honors schema mapping)
    auth_session.execute(delete(AuthSession))
    auth_session.execute(delete(AuthCredential))
    auth_session.execute(delete(User))
    auth_session.commit()

    # Verify zero accounts exist
    user_count = auth_session.scalar(select(func.count(User.id)))
    cred_count = auth_session.scalar(select(func.count(AuthCredential.user_id)))
    assert user_count == 0
    assert cred_count == 0

    # is_bootstrap_available must still be False because completed_at is NOT None
    assert repo.is_bootstrap_available() is False

    # Attempting bootstrap must raise AuthBootstrapClosedError, not reopen
    with pytest.raises(AuthBootstrapClosedError):
        repo.bootstrap_account("new_admin", VALID_HASH)


# =============================================================================
# 2) Two REAL concurrent Sessions & populate_existing cache refresh
# =============================================================================

def test_concurrent_bootstrap_two_real_sessions(isolated_db):
    """Two concurrent sessions race bootstrap: row lock serializes, exactly one wins."""
    _, SessionLocal = isolated_db
    barrier = threading.Barrier(2)
    results = {}
    exceptions = {}

    def worker(worker_id: str, username: str):
        session = SessionLocal()
        try:
            session.execute(text("SET lock_timeout = '5s'"))
            repo = AuthRepository(session)
            barrier.wait(timeout=5.0)
            principal = repo.bootstrap_account(username, VALID_HASH)
            session.commit()
            results[worker_id] = principal
        except Exception as exc:
            session.rollback()
            exceptions[worker_id] = exc
        finally:
            session.close()

    t1 = threading.Thread(target=worker, args=("w1", "worker_alpha"))
    t2 = threading.Thread(target=worker, args=("w2", "worker_beta"))
    t1.start()
    t2.start()
    t1.join(timeout=6.0)
    t2.join(timeout=6.0)

    assert not t1.is_alive()
    assert not t2.is_alive()

    # Exactly one thread succeeds, the other gets AuthBootstrapClosedError
    assert len(results) == 1
    assert len(exceptions) == 1
    failed_worker = list(exceptions.keys())[0]
    assert isinstance(exceptions[failed_worker], AuthBootstrapClosedError)

    # Verify database has exactly one user and one credential
    verify_session = SessionLocal()
    try:
        user_count = verify_session.scalar(select(func.count(User.id)))
        cred_count = verify_session.scalar(select(func.count(AuthCredential.user_id)))
        assert user_count == 1
        assert cred_count == 1
    finally:
        verify_session.close()


def test_cached_singleton_stale_refresh_with_populate_existing(isolated_db):
    """Pre-loaded singleton in identity map is refreshed by populate_existing=True."""
    _, SessionLocal = isolated_db

    # Session A loads singleton before bootstrap
    session_a = SessionLocal(expire_on_commit=False)
    state_a = session_a.scalar(
        select(AuthBootstrapState).where(AuthBootstrapState.id == 1)
    )
    assert state_a.completed_at is None
    repo_a = AuthRepository(session_a)

    # Session B performs bootstrap and commits
    session_b = SessionLocal()
    try:
        repo_b = AuthRepository(session_b)
        repo_b.bootstrap_account("winner_user", VALID_HASH)
        session_b.commit()
    finally:
        session_b.close()

    # Session A still holds state_a in memory where completed_at is None.
    # Calling bootstrap_account must re-query under lock with populate_existing=True,
    # updating state_a.completed_at and raising AuthBootstrapClosedError.
    try:
        with pytest.raises(AuthBootstrapClosedError):
            repo_a.bootstrap_account("loser_user", VALID_HASH)
    finally:
        session_a.close()


# =============================================================================
# 3) Credential lookup, strict validation before SQL, session creation
# =============================================================================

def test_credential_lookup_missing_and_redacted_repr(auth_session):
    """Credential lookup returns CredentialSnapshot with redacted password_hash in repr."""
    repo = AuthRepository(auth_session)
    principal = repo.bootstrap_account("alice_user", "my_secret_hash_value_12345678901234567890")
    auth_session.commit()

    cred = repo.get_credential("alice_user")
    assert cred is not None
    assert isinstance(cred, CredentialSnapshot)
    assert cred.user_id == principal.user_id
    assert cred.username == "alice_user"
    assert cred.password_hash == "my_secret_hash_value_12345678901234567890"

    # Sensitive password_hash must NOT appear in repr()
    cred_repr = repr(cred)
    assert "alice_user" in cred_repr
    assert "my_secret_hash_value" not in cred_repr
    assert "password_hash" not in cred_repr

    # Missing username lookup returns None
    assert repo.get_credential("bob_user") is None


def test_strict_validation_before_sql_capture(engine, auth_session):
    """Invalid arguments are rejected before SQL; zero queries sent to DB."""
    repo = AuthRepository(auth_session)

    captured_statements: list[str] = []

    def before_cursor_execute(conn, cursor, statement, parameters, context, executemany):
        captured_statements.append(statement)

    event.listen(engine, "before_cursor_execute", before_cursor_execute)

    invalid_usernames = [
        "", " ", "   ", "Alice", "alice!", "al", "a" * 65,
        None, 123, True, False, ["alice"], {"name": "alice"}, object()
    ]
    invalid_hashes = [
        "", "short", "a" * 31, "a" * 513, None, 123, True, False, ["hash"], object()
    ]
    invalid_digests = [
        "", "abc", "g" * 64, "A" * 64, "0" * 63, "0" * 65,
        None, 123, True, False, ["digest"], object()
    ]
    invalid_user_ids = [
        "not-a-uuid", str(uuid.uuid4()), None, 123, True, False, [uuid.uuid4()], object()
    ]
    invalid_datetimes = [
        datetime.now(),  # naive
        "2026-11-13T00:00:00Z", None, 123, True, False, [datetime.now(timezone.utc)], object()
    ]

    try:
        for bad_u in invalid_usernames:
            captured_statements.clear()
            with pytest.raises(AuthRepositoryError):
                repo.get_credential(bad_u)  # type: ignore
            assert len(captured_statements) == 0

        for bad_u in invalid_usernames:
            captured_statements.clear()
            with pytest.raises(AuthRepositoryError):
                repo.bootstrap_account(bad_u, VALID_HASH)  # type: ignore
            assert len(captured_statements) == 0

        for bad_h in invalid_hashes:
            captured_statements.clear()
            with pytest.raises(AuthRepositoryError):
                repo.bootstrap_account("valid_user", bad_h)  # type: ignore
            assert len(captured_statements) == 0

        for bad_d in invalid_digests:
            captured_statements.clear()
            with pytest.raises(AuthRepositoryError):
                repo.resolve_session(bad_d)  # type: ignore
            assert len(captured_statements) == 0

            captured_statements.clear()
            with pytest.raises(AuthRepositoryError):
                repo.revoke_session(bad_d)  # type: ignore
            assert len(captured_statements) == 0

        for bad_uid in invalid_user_ids:
            captured_statements.clear()
            with pytest.raises(AuthRepositoryError):
                repo.create_session(
                    bad_uid,  # type: ignore
                    VALID_DIGEST,
                    datetime.now(timezone.utc) + timedelta(hours=1),
                )
            assert len(captured_statements) == 0

        for bad_dt in invalid_datetimes:
            captured_statements.clear()
            with pytest.raises(AuthRepositoryError):
                repo.create_session(
                    uuid.uuid4(),
                    VALID_DIGEST,
                    bad_dt,  # type: ignore
                )
            assert len(captured_statements) == 0

    finally:
        event.remove(engine, "before_cursor_execute", before_cursor_execute)


def test_create_session_requires_auth_credential_not_bare_user(auth_session):
    """Creating a session for a bare User without AuthCredential raises AuthRepositoryError."""
    bare_user = User(id=uuid.uuid4())
    auth_session.add(bare_user)
    auth_session.flush()

    repo = AuthRepository(auth_session)
    expires_at = datetime.now(timezone.utc) + timedelta(hours=2)

    with pytest.raises(AuthRepositoryError) as exc_info:
        repo.create_session(bare_user.id, VALID_DIGEST, expires_at)
    assert "credential" in str(exc_info.value).lower()


def test_session_digest_uniqueness_and_caller_owned_transaction(auth_session):
    """Duplicate session token_digest causes flush IntegrityError; caller rolls back."""
    repo = AuthRepository(auth_session)
    principal = repo.bootstrap_account("session_owner", VALID_HASH)
    auth_session.commit()

    expires_at = datetime.now(timezone.utc) + timedelta(hours=1)
    sess1 = repo.create_session(principal.user_id, VALID_DIGEST, expires_at)
    assert not hasattr(sess1, "token_digest")
    auth_session.commit()

    # Attempt duplicate token_digest in next transaction
    with pytest.raises(IntegrityError):
        repo.create_session(principal.user_id, VALID_DIGEST, expires_at)

    # Caller catches and rolls back transaction
    auth_session.rollback()

    # Original session is still valid
    resolved = repo.resolve_session(VALID_DIGEST)
    assert resolved is not None
    assert resolved.user_id == principal.user_id


# =============================================================================
# 4) Resolve session, SQL projection, clock_timestamp wall-clock expiry, revocation
# =============================================================================

def test_resolve_multiple_users_and_states(auth_session):
    """Resolves distinct authenticated principals; missing/revoked/expired return None."""
    repo = AuthRepository(auth_session)
    p1 = repo.bootstrap_account("user_alpha", VALID_HASH)
    auth_session.commit()

    # Create a second user and credential manually
    user2 = User(id=uuid.uuid4())
    auth_session.add(user2)
    cred2 = AuthCredential(
        user_id=user2.id,
        username="user_beta",
        password_hash=VALID_HASH,
    )
    auth_session.add(cred2)
    auth_session.commit()

    digest1 = "1" * 64
    digest2 = "2" * 64
    digest_revoked = "3" * 64

    expires = datetime.now(timezone.utc) + timedelta(hours=1)
    repo.create_session(p1.user_id, digest1, expires)
    repo.create_session(user2.id, digest2, expires)
    repo.create_session(p1.user_id, digest_revoked, expires)
    auth_session.commit()

    # Initial resolution
    assert repo.resolve_session(digest1) == p1
    assert repo.resolve_session(digest2) == AuthPrincipal(user_id=user2.id, username="user_beta")
    assert repo.resolve_session("4" * 64) is None

    # Revoke third session
    revoked = repo.revoke_session(digest_revoked)
    assert revoked is True
    auth_session.commit()
    assert repo.resolve_session(digest_revoked) is None

    # First two remain valid
    assert repo.resolve_session(digest1) == p1
    assert repo.resolve_session(digest2) == AuthPrincipal(user_id=user2.id, username="user_beta")


def test_resolve_session_sql_projection_omits_sensitive_and_learner_data(engine, auth_session):
    """resolve_session projects user_id and username only; no password_hash or other payloads."""
    repo = AuthRepository(auth_session)
    p = repo.bootstrap_account("proj_user", VALID_HASH)
    repo.create_session(p.user_id, VALID_DIGEST, datetime.now(timezone.utc) + timedelta(hours=1))
    auth_session.commit()

    captured_statements: list[str] = []

    def before_cursor_execute(conn, cursor, statement, parameters, context, executemany):
        captured_statements.append(statement)

    event.listen(engine, "before_cursor_execute", before_cursor_execute)
    try:
        resolved = repo.resolve_session(VALID_DIGEST)
        assert resolved == p
        assert len(captured_statements) == 1
        stmt = captured_statements[0].upper()
        # Ensure password_hash is not in projection
        assert "PASSWORD_HASH" not in stmt
        assert "LEARNER" not in stmt
        assert "DESCRIPTION" not in stmt
        # Ensure clock_timestamp is used, not now()
        assert "CLOCK_TIMESTAMP()" in stmt
    finally:
        event.remove(engine, "before_cursor_execute", before_cursor_execute)


def test_resolve_session_missing_credential_fails(auth_session):
    """If AuthCredential is deleted, resolve_session fails (returns None)."""
    repo = AuthRepository(auth_session)
    p = repo.bootstrap_account("cred_user", VALID_HASH)
    repo.create_session(p.user_id, VALID_DIGEST, datetime.now(timezone.utc) + timedelta(hours=1))
    auth_session.commit()

    assert repo.resolve_session(VALID_DIGEST) is not None

    # Delete credential using ORM delete construct
    auth_session.execute(
        delete(AuthCredential).where(AuthCredential.user_id == p.user_id)
    )
    auth_session.commit()

    assert repo.resolve_session(VALID_DIGEST) is None


def test_resolve_session_wall_clock_expiry_in_same_transaction(auth_session):
    """Expiry evaluated against PostgreSQL clock_timestamp() even when transaction started before expiry."""
    repo = AuthRepository(auth_session)
    p = repo.bootstrap_account("clock_user", VALID_HASH)

    # Issue session with long-future deadline and commit
    snap = repo.create_session(
        p.user_id,
        VALID_DIGEST,
        datetime.now(timezone.utc) + timedelta(hours=1),
    )
    auth_session.commit()

    # Start a new transaction and pin func.now()
    tx_start = auth_session.scalar(select(func.now()))

    # Wait a small bounded pg_sleep(0.01) inside PostgreSQL
    auth_session.execute(text("SELECT pg_sleep(0.01)"))

    # Read func.clock_timestamp()
    wall_clock = auth_session.scalar(select(func.clock_timestamp()))

    # Calculate midpoint strictly between pinned transaction-start and already-later wall clock
    expiry = tx_start + (wall_clock - tx_start) / 2

    # Set test session expiry strictly between pinned transaction-start and wall clock
    auth_session.execute(
        update(AuthSession)
        .where(AuthSession.token_digest == VALID_DIGEST)
        .values(expires_at=expiry)
    )

    # Assert created_at < expiry, transaction-start < expiry < wall clock
    assert snap.created_at < expiry
    assert tx_start < expiry < wall_clock

    # resolve_session must return None
    resolved = repo.resolve_session(VALID_DIGEST)
    assert resolved is None


def test_revoke_session_twice_preserves_timestamp(auth_session):
    """Revoking twice returns False on second call and preserves the original revoked_at."""
    repo = AuthRepository(auth_session)
    p = repo.bootstrap_account("revoke_user", VALID_HASH)
    repo.create_session(p.user_id, VALID_DIGEST, datetime.now(timezone.utc) + timedelta(hours=1))
    auth_session.commit()

    first_revoked = repo.revoke_session(VALID_DIGEST)
    assert first_revoked is True
    auth_session.commit()

    # Query the recorded timestamp
    sess_row1 = auth_session.scalar(
        select(AuthSession).where(AuthSession.token_digest == VALID_DIGEST)
    )
    ts1 = sess_row1.revoked_at
    assert ts1 is not None

    # Wait a tiny moment
    auth_session.execute(text("SELECT pg_sleep(0.01)"))

    # Second revoke returns False
    second_revoked = repo.revoke_session(VALID_DIGEST)
    assert second_revoked is False
    auth_session.commit()

    sess_row2 = auth_session.scalar(
        select(AuthSession).where(AuthSession.token_digest == VALID_DIGEST)
    )
    assert sess_row2.revoked_at == ts1


def test_revocation_and_issuance_rollback_semantics(auth_session):
    """Revocation and session issuance obey caller rollback semantics."""
    repo = AuthRepository(auth_session)
    p = repo.bootstrap_account("rollback_user", VALID_HASH)
    auth_session.commit()

    # 1. Issuance rollback
    digest_iss = "5" * 64
    repo.create_session(p.user_id, digest_iss, datetime.now(timezone.utc) + timedelta(hours=1))
    auth_session.rollback()
    assert repo.resolve_session(digest_iss) is None

    # 2. Revocation rollback
    digest_rev = "6" * 64
    repo.create_session(p.user_id, digest_rev, datetime.now(timezone.utc) + timedelta(hours=1))
    auth_session.commit()
    assert repo.resolve_session(digest_rev) is not None

    repo.revoke_session(digest_rev)
    auth_session.rollback()
    # Revocation was rolled back; session is valid again
    assert repo.resolve_session(digest_rev) == p


# =============================================================================
# 5) Error redaction, aware UTC timestamps, snapshot detachment & safe repr
# =============================================================================

def test_error_messages_are_constant_and_redacted(auth_session):
    """Error messages never echo back sensitive or malformed input content."""
    repo = AuthRepository(auth_session)
    canary = "super_secret_canary_payload_12345"

    with pytest.raises(AuthRepositoryError) as exc1:
        repo.get_credential(f"bad {canary}!")
    assert canary not in str(exc1.value)

    with pytest.raises(AuthRepositoryError) as exc2:
        repo.bootstrap_account(f"bad {canary}!", VALID_HASH)
    assert canary not in str(exc2.value)

    with pytest.raises(AuthRepositoryError) as exc3:
        repo.bootstrap_account("valid_user", canary[:15])
    assert canary[:15] not in str(exc3.value)

    with pytest.raises(AuthRepositoryError) as exc3b:
        repo.bootstrap_account("valid_user", canary * 25)
    assert canary not in str(exc3b.value)

    with pytest.raises(AuthRepositoryError) as exc4:
        repo.resolve_session(f"invalid_digest_{canary}")
    assert canary not in str(exc4.value)

    with pytest.raises(AuthRepositoryError) as exc5:
        repo.revoke_session(f"invalid_digest_{canary}")
    assert canary not in str(exc5.value)


def test_timezone_aware_expiration_handling(auth_session):
    """create_session accepts non-UTC aware datetimes, normalizes to UTC, and rejects past/naive."""
    repo = AuthRepository(auth_session)
    p = repo.bootstrap_account("tz_user", VALID_HASH)
    auth_session.commit()

    # Aware non-UTC (e.g. UTC+5:30)
    tz_plus_530 = timezone(timedelta(hours=5, minutes=30))
    future_tz = datetime.now(tz_plus_530) + timedelta(hours=2)
    digest_tz = "7" * 64

    snapshot = repo.create_session(p.user_id, digest_tz, future_tz)
    assert isinstance(snapshot, SessionSnapshot)
    assert snapshot.expires_at.tzinfo is not None
    auth_session.commit()

    # Past datetime rejected
    past_dt = datetime.now(timezone.utc) - timedelta(minutes=10)
    with pytest.raises(AuthRepositoryError) as exc_past:
        repo.create_session(p.user_id, "8" * 64, past_dt)
    assert "future" in str(exc_past.value).lower()

    # Naive datetime rejected
    naive_dt = datetime.now() + timedelta(hours=1)
    with pytest.raises(AuthRepositoryError) as exc_naive:
        repo.create_session(p.user_id, "8" * 64, naive_dt)
    assert "timezone" in str(exc_naive.value).lower()


def test_snapshot_boundaries_and_no_token_digest(auth_session):
    """SessionSnapshot never exposes token_digest and CredentialSnapshot never leaks password_hash in repr."""
    repo = AuthRepository(auth_session)
    p = repo.bootstrap_account("snap_user", VALID_HASH)
    expires = datetime.now(timezone.utc) + timedelta(hours=1)
    snap = repo.create_session(p.user_id, VALID_DIGEST, expires)

    # SessionSnapshot field assertions
    assert hasattr(snap, "id")
    assert hasattr(snap, "user_id")
    assert hasattr(snap, "created_at")
    assert hasattr(snap, "expires_at")
    assert hasattr(snap, "revoked_at")
    assert not hasattr(snap, "token_digest")
    assert VALID_DIGEST not in repr(snap)

    # Principal assertions
    assert hasattr(p, "user_id")
    assert hasattr(p, "username")
    assert not hasattr(p, "password_hash")
    assert not hasattr(p, "token_digest")

    # CredentialSnapshot assertions
    cred = repo.get_credential("snap_user")
    assert cred is not None
    assert VALID_HASH not in repr(cred)


def test_repository_initialization_validation():
    """AuthRepository rejects None or invalid session objects."""
    with pytest.raises(AuthRepositoryError):
        AuthRepository(None)  # type: ignore

    with pytest.raises(AuthRepositoryError):
        AuthRepository("not-a-session")  # type: ignore

    with pytest.raises(AuthRepositoryError):
        AuthRepository(12345)  # type: ignore


def test_review_advisory_does_not_reopen_from_stale_cached_singleton(isolated_db):
    _, SessionLocal = isolated_db
    with SessionLocal(expire_on_commit=False) as reader, SessionLocal() as writer:
        cached = reader.get(AuthBootstrapState, 1)
        assert cached.completed_at is None
        AuthRepository(writer).bootstrap_account("first_operator", VALID_HASH)
        writer.commit()
        writer.execute(delete(User))
        writer.commit()
        assert writer.scalar(select(func.count(User.id))) == 0
        assert cached.completed_at is None  # Strong reference proves actual stale cache.
        assert AuthRepository(reader).is_bootstrap_available() is False


@pytest.mark.parametrize("fail_on_call", [1, 2])
def test_review_datetime_validation_is_typed_redacted_before_sql(engine, auth_session, fail_on_call):
    marker = "PRIVATE_TIMEZONE_INPUT_CANARY"

    class BrokenTimezone(tzinfo):
        def __init__(self):
            self.calls = 0

        def utcoffset(self, dt):
            self.calls += 1
            if self.calls >= fail_on_call:
                raise RuntimeError(marker)
            return timedelta(0)

    expiry = datetime(2030, 1, 1, tzinfo=BrokenTimezone())
    statements = []

    def capture(conn, cursor, statement, parameters, context, executemany):
        statements.append(statement)

    event.listen(engine, "before_cursor_execute", capture)
    try:
        with pytest.raises(AuthRepositoryError) as error:
            AuthRepository(auth_session).create_session(uuid.uuid4(), VALID_DIGEST, expiry)
        assert marker not in "".join(traceback.format_exception(error.value))
        assert not statements
    finally:
        event.remove(engine, "before_cursor_execute", capture)
