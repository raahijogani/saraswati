"""Tests for authentication admission and rate-limiting enforcement.

Validates that admit_peer and admit_username enforce strict input validation,
domain-separated SHA256 digests, dedicated transaction boundaries, fixed-window
rate-limiting gates, expired bucket cleanups, error sanitization, and isolated
rollback survival against PostgreSQL.
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
import hashlib
import os
import re
import traceback
from typing import Any
from unittest.mock import MagicMock
import uuid

import pytest
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError, OperationalError
from sqlalchemy.orm import Session, sessionmaker
from sqlalchemy.orm.session import SessionTransaction

from saraswati_api.auth.admission import (
    AUTH_ADMISSION_ERROR_MESSAGE,
    GLOBAL_RATE_LIMIT,
    GLOBAL_RATE_WINDOW_SECONDS,
    GLOBAL_SUBJECT_DIGEST,
    PEER_CLEANUP_LIMIT,
    PEER_RATE_LIMIT,
    PEER_RATE_WINDOW_SECONDS,
    USERNAME_RATE_LIMIT,
    USERNAME_RATE_WINDOW_SECONDS,
    AuthAdmissionError,
    admit_peer,
    admit_username,
)
from saraswati_api.auth.database import create_auth_engine
from saraswati_db.auth_rate_models import AuthRateLimitBucket
from saraswati_db.auth_rate_repository import (
    AuthRateLimitRepository,
    RateLimitDecision,
)
from saraswati_db.models import Base


# =============================================================================
# Fixtures
# =============================================================================

@pytest.fixture
def rate_limit_db():
    """Provide an isolated PostgreSQL schema containing ONLY AuthRateLimitBucket."""
    db_url = os.environ.get("DATABASE_URL")
    if not db_url:
        pytest.skip("DATABASE_URL environment variable not provided; skipping PostgreSQL tests")

    schema_name = f"test_adm_{uuid.uuid4().hex}"
    engine = create_auth_engine()
    try:
        with engine.connect() as conn:
            conn.execute(text(f'CREATE SCHEMA "{schema_name}"'))
            conn.commit()

        translated_engine = engine.execution_options(
            schema_translate_map={None: schema_name}
        )
        Base.metadata.create_all(
            bind=translated_engine,
            tables=[AuthRateLimitBucket.__table__],
        )
        factory = sessionmaker(
            bind=translated_engine,
            autoflush=False,
            expire_on_commit=False,
        )
        yield translated_engine, factory, schema_name
    finally:
        try:
            with engine.connect() as conn:
                conn.execute(text(f'DROP SCHEMA IF EXISTS "{schema_name}" CASCADE'))
                conn.commit()
        finally:
            engine.dispose()


class DummyStr(str):
    """Subclass of str to verify exact type checks."""
    pass


# =============================================================================
# 1. Interface & Exception Hierarchy Tests
# =============================================================================

def test_public_api_exports() -> None:
    """Verify exact public exports in __all__."""
    import saraswati_api.auth.admission as admission_mod

    assert sorted(admission_mod.__all__) == sorted(
        [
            "AuthAdmissionError",
            "admit_peer",
            "admit_username",
        ]
    )


def test_auth_admission_error_constant_message_and_no_caller_exposure() -> None:
    """Verify AuthAdmissionError inherits from RuntimeError and never exposes caller messages."""
    assert issubclass(AuthAdmissionError, RuntimeError)

    # Default message
    err_default = AuthAdmissionError()
    assert str(err_default) == AUTH_ADMISSION_ERROR_MESSAGE
    assert str(err_default) == "Authentication unavailable"
    assert repr(err_default) == "AuthAdmissionError('Authentication unavailable')"

    # Caller canary message is completely ignored
    canary = "CANARY_ATTACKER_DATABASE_SECRET_12345"
    err_canary = AuthAdmissionError(canary, "extra_arg", 999)
    assert str(err_canary) == AUTH_ADMISSION_ERROR_MESSAGE
    assert repr(err_canary) == "AuthAdmissionError('Authentication unavailable')"
    assert canary not in str(err_canary)
    assert canary not in repr(err_canary)
    formatted_trace = "".join(traceback.format_exception(err_canary))
    assert canary not in formatted_trace


# =============================================================================
# 2. Input Validation Before Factory Invocation
# =============================================================================

@pytest.mark.parametrize(
    "invalid_factory",
    [
        None,
        False,
        True,
        12345,
        "sessionmaker",
        object(),
        Session,
    ],
)
def test_validate_factory_rejects_non_sessionmaker_before_calling(invalid_factory: Any) -> None:
    """Verify invalid session_factory fails closed with AuthAdmissionError before invocation."""
    with pytest.raises(AuthAdmissionError) as exc_peer:
        admit_peer(invalid_factory, peer="127.0.0.1")  # type: ignore[arg-type]
    assert str(exc_peer.value) == AUTH_ADMISSION_ERROR_MESSAGE
    assert exc_peer.value.__cause__ is None

    with pytest.raises(AuthAdmissionError) as exc_user:
        admit_username(invalid_factory, username="validuser")  # type: ignore[arg-type]
    assert str(exc_user.value) == AUTH_ADMISSION_ERROR_MESSAGE
    assert exc_user.value.__cause__ is None


@pytest.mark.parametrize(
    "invalid_peer",
    [
        None,
        False,
        True,
        127001,
        127.0,
        DummyStr("127.0.0.1"),
        "",
        "   ",
        " 127.0.0.1",
        "127.0.0.1 ",
        "127.0. 0.1",
        "\t127.0.0.1",
        "127.0.0.1\n",
        "fe80::1%eth0",
        "fe80::1%1",
        "%1",
        "127.0.0.1:80",
        "127.0.0.1:8080",
        "[::1]:8080",
        "[::1]",
        "localhost",
        "example.com",
        "10.0.0.1/24",
        "::1/128",
        "1.2.3.4.5",
        "999.999.999.999",
        "127.0.0.256",
        "127.0.0.1\uff11",
        "\u00e9",
        "127.0.0.1\x00",
        "1" * 10000,
    ],
)
def test_validate_peer_rejects_invalid_inputs_before_factory(invalid_peer: Any) -> None:
    """Verify invalid peer formats fail closed before session_factory is invoked."""
    mock_factory = MagicMock(spec=sessionmaker)

    with pytest.raises(AuthAdmissionError) as exc_info:
        admit_peer(mock_factory, peer=invalid_peer)  # type: ignore[arg-type]

    assert str(exc_info.value) == AUTH_ADMISSION_ERROR_MESSAGE
    assert exc_info.value.__cause__ is None
    # Factory was NEVER invoked
    assert mock_factory.begin.call_count == 0
    assert mock_factory.call_count == 0


@pytest.mark.parametrize(
    "invalid_username",
    [
        None,
        False,
        True,
        12345,
        DummyStr("validuser"),
        "",
        "a",
        "ab",
        "a" * 65,
        "a" * 10000,
        "User",
        "USER",
        "User123",
        " user ",
        "user\t",
        "user\n",
        "user@example",
        "user name",
        "user#1",
        "user/1",
        "-user",
        ".user",
        "_user",
        "user\u00e9",
        "caf\u00e9",
        "user\x00",
    ],
)
def test_validate_username_rejects_invalid_inputs_before_factory(invalid_username: Any) -> None:
    """Verify invalid usernames fail closed before session_factory is invoked."""
    mock_factory = MagicMock(spec=sessionmaker)

    with pytest.raises(AuthAdmissionError) as exc_info:
        admit_username(mock_factory, username=invalid_username)  # type: ignore[arg-type]

    assert str(exc_info.value) == AUTH_ADMISSION_ERROR_MESSAGE
    assert exc_info.value.__cause__ is None
    # Factory was NEVER invoked
    assert mock_factory.begin.call_count == 0
    assert mock_factory.call_count == 0


# =============================================================================
# 3. Canonicalization and IPv4-Mapped IPv6 Equivalence
# =============================================================================

def test_peer_ipv6_canonicalization_and_ipv4_mapped_same_bucket(rate_limit_db) -> None:
    """Verify IPv6 canonicalization and IPv4-mapped IPv6 normalization share identical buckets."""
    _, factory, schema_name = rate_limit_db

    # 1. IPv4-mapped IPv6 and standard IPv4 must normalize to the same canonical IP
    dec1 = admit_peer(factory, peer="192.0.2.1")
    assert dec1.allowed is True
    assert dec1.retry_after_seconds == 0

    dec2 = admit_peer(factory, peer="::ffff:192.0.2.1")
    assert dec2.allowed is True
    assert dec2.retry_after_seconds == 0

    expected_peer_digest = hashlib.sha256(b"saraswati-auth:peer:v1:192.0.2.1").hexdigest()

    with factory() as session:
        rows = session.execute(
            text(f'SELECT kind, subject_digest, attempt_count FROM "{schema_name}".auth_rate_limit_buckets WHERE kind = \'peer\'')
        ).all()
        # Exactly one peer row with attempt_count 2
        assert len(rows) == 1
        assert rows[0][0] == "peer"
        assert rows[0][1] == expected_peer_digest
        assert rows[0][2] == 2

    # 2. IPv6 uncompressed and compressed representations must normalize to canonical IPv6
    dec3 = admit_peer(factory, peer="2001:0db8:0000:0000:0000:0000:0000:0001")
    assert dec3.allowed is True

    dec4 = admit_peer(factory, peer="2001:db8::1")
    assert dec4.allowed is True

    expected_ipv6_digest = hashlib.sha256(b"saraswati-auth:peer:v1:2001:db8::1").hexdigest()

    with factory() as session:
        rows = session.execute(
            text(f'SELECT kind, subject_digest, attempt_count FROM "{schema_name}".auth_rate_limit_buckets WHERE kind = \'peer\' AND subject_digest = :d'),
            {"d": expected_ipv6_digest},
        ).all()
        assert len(rows) == 1
        assert rows[0][0] == "peer"
        assert rows[0][1] == expected_ipv6_digest
        assert rows[0][2] == 2


# =============================================================================
# 4. admit_peer Exact 60/61 Global Gate & No Peer Allocation After Denial
# =============================================================================

def test_admit_peer_exact_60_61_global_gate_and_no_peer_allocation(rate_limit_db) -> None:
    """Verify exact 60 allowed then 61st denied on global gate, with no peer key allocation on denial."""
    _, factory, schema_name = rate_limit_db

    # 60 calls with distinct peers
    for i in range(1, 61):
        peer_ip = f"10.0.1.{i}"
        decision = admit_peer(factory, peer=peer_ip)
        assert decision.allowed is True
        assert decision.retry_after_seconds == 0

    # 61st call with a new peer must hit global limit
    blocked_peer = "10.0.2.1"
    blocked_digest = hashlib.sha256(f"saraswati-auth:peer:v1:{blocked_peer}".encode("ascii")).hexdigest()

    decision_61 = admit_peer(factory, peer=blocked_peer)
    assert decision_61.allowed is False
    assert decision_61.retry_after_seconds >= 1

    # Inspect PostgreSQL state:
    with factory() as session:
        # Global counter must be committed at 61
        global_row = session.execute(
            text(f'SELECT attempt_count FROM "{schema_name}".auth_rate_limit_buckets WHERE kind = \'global\'')
        ).one()
        assert global_row[0] == 61

        # Blocked peer key must NOT exist at all (earlier denial doesn't allocate other keys)
        peer_row = session.execute(
            text(f'SELECT attempt_count FROM "{schema_name}".auth_rate_limit_buckets WHERE kind = \'peer\' AND subject_digest = :d'),
            {"d": blocked_digest},
        ).one_or_none()
        assert peer_row is None


# =============================================================================
# 5. admit_peer Exact 10/11 Peer Gate & Saturation
# =============================================================================

def test_admit_peer_exact_10_11_peer_gate_and_saturation(rate_limit_db) -> None:
    """Verify peer gate allows exactly 10 then denies on 11th, saturating at limit + 1 with unchanged expiry."""
    _, factory, schema_name = rate_limit_db
    target_peer = "198.51.100.77"
    peer_digest = hashlib.sha256(f"saraswati-auth:peer:v1:{target_peer}".encode("ascii")).hexdigest()

    for i in range(1, 11):
        decision = admit_peer(factory, peer=target_peer)
        assert decision.allowed is True
        assert decision.retry_after_seconds == 0

    with factory() as session:
        row_10 = session.execute(
            text(f'SELECT attempt_count, expires_at FROM "{schema_name}".auth_rate_limit_buckets WHERE kind = \'peer\' AND subject_digest = :d'),
            {"d": peer_digest},
        ).one()
        assert row_10[0] == 10
        expiry_10 = row_10[1]

    # 11th attempt is denied
    decision_11 = admit_peer(factory, peer=target_peer)
    assert decision_11.allowed is False
    assert decision_11.retry_after_seconds >= 1

    # 12th attempt is denied and saturated
    decision_12 = admit_peer(factory, peer=target_peer)
    assert decision_12.allowed is False
    assert decision_12.retry_after_seconds >= 1

    with factory() as session:
        row_12 = session.execute(
            text(f'SELECT attempt_count, expires_at FROM "{schema_name}".auth_rate_limit_buckets WHERE kind = \'peer\' AND subject_digest = :d'),
            {"d": peer_digest},
        ).one()
        # Saturated at limit + 1 = 11
        assert row_12[0] == 11
        # Expiry remains unchanged
        assert row_12[1] == expiry_10


# =============================================================================
# 6. admit_username Exact 10/11 Gate & Window Isolation
# =============================================================================

def test_admit_username_exact_10_11_gate_and_window_300(rate_limit_db) -> None:
    """Verify username gate enforces 10/11 attempts, 300s window, and creates no peer/global keys."""
    _, factory, schema_name = rate_limit_db
    test_user = "auth_tester-01"
    user_digest = hashlib.sha256(f"saraswati-auth:username:v1:{test_user}".encode("ascii")).hexdigest()

    for i in range(1, 11):
        decision = admit_username(factory, username=test_user)
        assert decision.allowed is True
        assert decision.retry_after_seconds == 0

    # 11th attempt is denied
    decision_11 = admit_username(factory, username=test_user)
    assert decision_11.allowed is False
    assert decision_11.retry_after_seconds >= 1

    # 12th attempt is denied and saturated
    decision_12 = admit_username(factory, username=test_user)
    assert decision_12.allowed is False
    assert decision_12.retry_after_seconds >= 1

    with factory() as session:
        row = session.execute(
            text(f'SELECT attempt_count, window_started_at, expires_at FROM "{schema_name}".auth_rate_limit_buckets WHERE kind = \'username\' AND subject_digest = :d'),
            {"d": user_digest},
        ).one()
        assert row[0] == 11
        # Window delta is exactly 300 seconds
        window_delta = row[2] - row[1]
        assert abs(window_delta.total_seconds() - 300.0) < 1.0

        # Verify NO peer or global keys were allocated
        other_kinds = session.execute(
            text(f'SELECT count(*) FROM "{schema_name}".auth_rate_limit_buckets WHERE kind != \'username\'')
        ).scalar_one()
        assert other_kinds == 0


# =============================================================================
# 7. Domain-Separated Digests & Raw Identity Omission
# =============================================================================

def test_no_raw_identities_stored_and_exact_domain_separated_digests(rate_limit_db) -> None:
    """Verify table contains only domain-separated sha256 digests and no raw identities."""
    _, factory, schema_name = rate_limit_db
    raw_ip = "192.168.99.123"
    raw_username = "sensitive-user-target"

    admit_peer(factory, peer=raw_ip)
    admit_username(factory, username=raw_username)

    expected_global = hashlib.sha256(b"saraswati-auth:global:v1").hexdigest()
    expected_peer = hashlib.sha256(f"saraswati-auth:peer:v1:{raw_ip}".encode("ascii")).hexdigest()
    expected_user = hashlib.sha256(f"saraswati-auth:username:v1:{raw_username}".encode("ascii")).hexdigest()

    with factory() as session:
        rows = session.execute(
            text(f'SELECT kind, subject_digest FROM "{schema_name}".auth_rate_limit_buckets')
        ).all()

        digests_by_kind = {r[0]: r[1] for r in rows}
        assert digests_by_kind["global"] == expected_global
        assert digests_by_kind["peer"] == expected_peer
        assert digests_by_kind["username"] == expected_user

        # Ensure raw IP and username strings never appear anywhere in the database table
        all_raw_text = session.execute(
            text(f'SELECT concat(kind, \':\', subject_digest, \':\', attempt_count) FROM "{schema_name}".auth_rate_limit_buckets')
        ).scalars().all()
        for entry in all_raw_text:
            assert raw_ip not in entry
            assert raw_username not in entry


# =============================================================================
# 8. Expired Cleanup Behavior (Limit 50 Only After Global Allow)
# =============================================================================

def test_cleanup_called_only_after_global_allow_with_limit_50(
    rate_limit_db,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Verify cleanup_expired(limit=50) is called after global allow and NOT called when global is denied."""
    _, factory, schema_name = rate_limit_db

    cleanup_calls: list[int] = []
    real_cleanup = AuthRateLimitRepository.cleanup_expired

    def spy_cleanup(self: AuthRateLimitRepository, *, limit: int = 100) -> int:
        cleanup_calls.append(limit)
        return real_cleanup(self, limit=limit)

    monkeypatch.setattr(AuthRateLimitRepository, "cleanup_expired", spy_cleanup)

    # 1. Successful peer admission calls cleanup_expired(limit=50) exactly once
    admit_peer(factory, peer="10.0.3.1")
    assert cleanup_calls == [50]
    cleanup_calls.clear()

    # 2. Saturate global limit
    for i in range(2, 61):
        admit_peer(factory, peer=f"10.0.3.{i}")
    assert len(cleanup_calls) == 59
    cleanup_calls.clear()

    # 3. Call 61 triggers global denial: cleanup must NOT be called
    decision_blocked = admit_peer(factory, peer="10.0.3.61")
    assert decision_blocked.allowed is False
    assert len(cleanup_calls) == 0


def test_cleanup_expired_deletes_expired_rows_in_real_pg(rate_limit_db) -> None:
    """Verify cleanup_expired actually removes expired rows from PostgreSQL."""
    _, factory, schema_name = rate_limit_db

    past_time = datetime.now(timezone.utc) - timedelta(minutes=5)
    expired_digest = hashlib.sha256(b"saraswati-auth:peer:v1:10.9.9.9").hexdigest()

    # Manually insert an expired row
    with factory() as session:
        session.execute(
            text(
                f'INSERT INTO "{schema_name}".auth_rate_limit_buckets '
                f"(kind, subject_digest, attempt_count, window_started_at, expires_at) "
                f"VALUES ('peer', :d, 1, :w, :e)"
            ),
            {"d": expired_digest, "w": past_time, "e": past_time + timedelta(seconds=60)},
        )
        session.commit()

    # admit_username must NOT run cleanup (expired row remains)
    admit_username(factory, username="bob-cleanup")
    with factory() as session:
        count = session.execute(
            text(f'SELECT count(*) FROM "{schema_name}".auth_rate_limit_buckets WHERE subject_digest = :d'),
            {"d": expired_digest},
        ).scalar_one()
        assert count == 1

    # admit_peer with global allow runs cleanup (expired row is removed)
    admit_peer(factory, peer="10.9.9.1")
    with factory() as session:
        count = session.execute(
            text(f'SELECT count(*) FROM "{schema_name}".auth_rate_limit_buckets WHERE subject_digest = :d'),
            {"d": expired_digest},
        ).scalar_one()
        assert count == 0


# =============================================================================
# 9. Rollback Isolation: Unrelated Credential Rollback Does Not Undo Admission
# =============================================================================

def test_unrelated_credential_rollback_does_not_undo_committed_admission(rate_limit_db) -> None:
    """Verify committed rate-limit decisions survive subsequent rolled-back credential transactions."""
    _, factory, schema_name = rate_limit_db

    # Create an owned credential probe table in the test schema (do not touch public tables)
    with factory() as setup_session:
        setup_session.execute(
            text(f'CREATE TABLE "{schema_name}".credential_probe (id int primary key, username text)')
        )
        setup_session.commit()

    test_user = "user-rollback-test"
    decision = admit_username(factory, username=test_user)
    assert decision.allowed is True

    # Simulate subsequent failed credential check in a separate transaction that rolls back
    with factory() as session:
        session.execute(
            text(f'INSERT INTO "{schema_name}".credential_probe (id, username) VALUES (1, :u)'),
            {"u": test_user},
        )
        session.rollback()

    # Verify credential_probe insert was rolled back, but admission bucket remains committed
    user_digest = hashlib.sha256(f"saraswati-auth:username:v1:{test_user}".encode("ascii")).hexdigest()
    with factory() as session:
        probe_count = session.execute(
            text(f'SELECT count(*) FROM "{schema_name}".credential_probe')
        ).scalar_one()
        assert probe_count == 0

        bucket_count = session.execute(
            text(f'SELECT attempt_count FROM "{schema_name}".auth_rate_limit_buckets WHERE kind = \'username\' AND subject_digest = :d'),
            {"d": user_digest},
        ).scalar_one()
        assert bucket_count == 1


def test_fresh_session_sees_committed_denial(rate_limit_db) -> None:
    """Verify denied attempts are committed and visible to a subsequent fresh Session."""
    _, factory, schema_name = rate_limit_db
    target_peer = "172.16.0.50"
    peer_digest = hashlib.sha256(f"saraswati-auth:peer:v1:{target_peer}".encode("ascii")).hexdigest()

    # Exhaust peer limit of 10
    for _ in range(10):
        admit_peer(factory, peer=target_peer)

    # 11th attempt is denied
    decision = admit_peer(factory, peer=target_peer)
    assert decision.allowed is False

    # Fresh session must see the committed denial counter (11)
    with factory() as session:
        count = session.execute(
            text(f'SELECT attempt_count FROM "{schema_name}".auth_rate_limit_buckets WHERE kind = \'peer\' AND subject_digest = :d'),
            {"d": peer_digest},
        ).scalar_one()
        assert count == 11


# =============================================================================
# 10. Database and Commit Exceptions Sanitized
# =============================================================================

def test_database_exceptions_sanitized_and_no_decision_returned(
    rate_limit_db,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Verify exceptions during database operations are converted to AuthAdmissionError with no leaks."""
    _, factory, _ = rate_limit_db
    canary = "CANARY_DATABASE_CONNECTION_LEAK_SECRET_42"

    def mock_broken_consume(*args: Any, **kwargs: Any) -> None:
        raise OperationalError(canary, {}, Exception(canary))

    monkeypatch.setattr(AuthRateLimitRepository, "consume", mock_broken_consume)

    with pytest.raises(AuthAdmissionError) as exc_peer:
        admit_peer(factory, peer="127.0.0.1")
    assert str(exc_peer.value) == AUTH_ADMISSION_ERROR_MESSAGE
    assert exc_peer.value.__cause__ is None
    assert canary not in str(exc_peer.value)
    assert canary not in repr(exc_peer.value)
    assert canary not in "".join(traceback.format_exception(exc_peer.value))

    with pytest.raises(AuthAdmissionError) as exc_user:
        admit_username(factory, username="bobuser")
    assert str(exc_user.value) == AUTH_ADMISSION_ERROR_MESSAGE
    assert exc_user.value.__cause__ is None
    assert canary not in str(exc_user.value)
    assert canary not in repr(exc_user.value)
    assert canary not in "".join(traceback.format_exception(exc_user.value))


def test_commit_failure_sanitized_and_no_decision_returned(
    rate_limit_db,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Verify commit failure during session.begin() exit is sanitized and returns no decision."""
    _, factory, _ = rate_limit_db
    canary = "CANARY_COMMIT_CALLBACK_FAILED_99"

    def mock_broken_commit(self: SessionTransaction) -> None:
        raise DBAPIError(canary, {}, Exception(canary))

    monkeypatch.setattr(SessionTransaction, "commit", mock_broken_commit)

    with pytest.raises(AuthAdmissionError) as exc_peer:
        admit_peer(factory, peer="127.0.0.1")
    assert str(exc_peer.value) == AUTH_ADMISSION_ERROR_MESSAGE
    assert exc_peer.value.__cause__ is None
    assert canary not in str(exc_peer.value)
    assert canary not in "".join(traceback.format_exception(exc_peer.value))

    with pytest.raises(AuthAdmissionError) as exc_user:
        admit_username(factory, username="bobuser")
    assert str(exc_user.value) == AUTH_ADMISSION_ERROR_MESSAGE
    assert exc_user.value.__cause__ is None
    assert canary not in str(exc_user.value)
    assert canary not in "".join(traceback.format_exception(exc_user.value))


# =============================================================================
# 11. BaseException Not Swallowed
# =============================================================================

def test_base_exception_not_swallowed_in_admit_peer(
    rate_limit_db,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Verify BaseException (KeyboardInterrupt, SystemExit) is not caught in admit_peer."""
    _, factory, _ = rate_limit_db

    def mock_kb(*args: Any, **kwargs: Any) -> None:
        raise KeyboardInterrupt()

    monkeypatch.setattr(AuthRateLimitRepository, "consume", mock_kb)

    with pytest.raises(KeyboardInterrupt):
        admit_peer(factory, peer="127.0.0.1")

    def mock_exit(*args: Any, **kwargs: Any) -> None:
        raise SystemExit(1)

    monkeypatch.setattr(AuthRateLimitRepository, "consume", mock_exit)

    with pytest.raises(SystemExit):
        admit_peer(factory, peer="127.0.0.1")


def test_base_exception_not_swallowed_in_admit_username(
    rate_limit_db,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Verify BaseException (KeyboardInterrupt, SystemExit) is not caught in admit_username."""
    _, factory, _ = rate_limit_db

    def mock_kb(*args: Any, **kwargs: Any) -> None:
        raise KeyboardInterrupt()

    monkeypatch.setattr(AuthRateLimitRepository, "consume", mock_kb)

    with pytest.raises(KeyboardInterrupt):
        admit_username(factory, username="bobuser")

    def mock_exit(*args: Any, **kwargs: Any) -> None:
        raise SystemExit(1)

    monkeypatch.setattr(AuthRateLimitRepository, "consume", mock_exit)

    with pytest.raises(SystemExit):
        admit_username(factory, username="bobuser")


@pytest.mark.parametrize("subject", ["peer", "username"])
def test_review_digest_failure_has_constant_public_boundary(monkeypatch, subject):
    import saraswati_api.auth.admission as admission

    canary = "PRIVATE_ADMISSION_DIGEST_CANARY"
    factory = MagicMock(spec=sessionmaker)

    def broken_digest(*args, **kwargs):
        raise RuntimeError(canary)

    monkeypatch.setattr(admission, f"_compute_{subject}_digest", broken_digest)
    helper, arguments = (
        (admit_peer, {"peer": "127.0.0.1"})
        if subject == "peer"
        else (admit_username, {"username": "review-user"})
    )
    with pytest.raises(AuthAdmissionError) as caught:
        helper(factory, **arguments)
    assert str(caught.value) == "Authentication unavailable"
    assert canary not in "".join(traceback.format_exception(caught.value))
    factory.begin.assert_not_called()


@pytest.mark.parametrize("subject", ["peer", "username"])
@pytest.mark.parametrize("stage", ["factory", "close"])
def test_review_factory_and_close_failures_return_no_decision(
    rate_limit_db, monkeypatch, subject, stage
):
    _, factory, _ = rate_limit_db
    canary = "PRIVATE_ADMISSION_CONTEXT_CANARY"

    if stage == "factory":
        def broken_begin(*args, **kwargs):
            raise RuntimeError(canary)
        monkeypatch.setattr(factory, "begin", broken_begin)
    else:
        original_close = Session.close

        def broken_close(self):
            original_close(self)
            raise RuntimeError(canary)
        monkeypatch.setattr(Session, "close", broken_close)

    helper, arguments = (
        (admit_peer, {"peer": "127.0.0.1"})
        if subject == "peer"
        else (admit_username, {"username": "review-user"})
    )
    with pytest.raises(AuthAdmissionError) as caught:
        helper(factory, **arguments)
    assert str(caught.value) == "Authentication unavailable"
    assert canary not in "".join(traceback.format_exception(caught.value))
