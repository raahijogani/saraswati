"""Tests for authentication database engine and session factory.

Validates that create_auth_engine and create_auth_session_factory enforce strict
URL validation, exact driver restrictions, isolated mapping lookups, caller-owned
lifecycles, fixed engine options, canary redaction in error traces, lazy
connections, and reliable rollback semantics on PostgreSQL.
"""

from __future__ import annotations

from collections.abc import Mapping
import os
import subprocess
import sys
import traceback
from typing import Any
import uuid

import pytest
from sqlalchemy import Engine, event, text
from sqlalchemy.engine import URL

from saraswati_api.auth.database import (
    AUTH_DB_CONFIG_ERROR_MESSAGE,
    AUTH_DB_ERROR_MESSAGE,
    AuthDatabaseConfigurationError,
    AuthDatabaseError,
    create_auth_engine,
    create_auth_session_factory,
)


VALID_TEST_DSN: str = "postgresql+psycopg://saraswati:saraswati@127.0.0.1:5432/saraswati"


def test_public_api_exports() -> None:
    """Verify exact public API exports in __all__."""
    import saraswati_api.auth.database as auth_db

    assert sorted(auth_db.__all__) == sorted(
        [
            "AuthDatabaseConfigurationError",
            "AuthDatabaseError",
            "create_auth_engine",
            "create_auth_session_factory",
        ]
    )

    assert issubclass(AuthDatabaseConfigurationError, ValueError)
    assert issubclass(AuthDatabaseError, RuntimeError)

    # Constant message verification even when constructor is passed custom arguments
    err_config = AuthDatabaseConfigurationError("attacker canary injected")
    assert str(err_config) == AUTH_DB_CONFIG_ERROR_MESSAGE
    assert str(err_config) == "Invalid authentication database configuration"
    assert repr(err_config) == "AuthDatabaseConfigurationError('Invalid authentication database configuration')"

    err_runtime = AuthDatabaseError("attacker canary injected")
    assert str(err_runtime) == AUTH_DB_ERROR_MESSAGE
    assert str(err_runtime) == "Authentication database unavailable"
    assert repr(err_runtime) == "AuthDatabaseError('Authentication database unavailable')"


def test_create_auth_engine_missing_dsn_ambient(monkeypatch: pytest.MonkeyPatch) -> None:
    """Verify failure when DATABASE_URL is missing in os.environ."""
    monkeypatch.delenv("DATABASE_URL", raising=False)
    with pytest.raises(AuthDatabaseConfigurationError) as exc_info:
        create_auth_engine()
    assert str(exc_info.value) == AUTH_DB_CONFIG_ERROR_MESSAGE
    assert exc_info.value.__cause__ is None


def test_create_auth_engine_missing_dsn_explicit_mapping() -> None:
    """Verify failure when DATABASE_URL is missing in an explicit mapping."""
    with pytest.raises(AuthDatabaseConfigurationError) as exc_info:
        create_auth_engine(env={})
    assert str(exc_info.value) == AUTH_DB_CONFIG_ERROR_MESSAGE
    assert exc_info.value.__cause__ is None


def test_create_auth_engine_explicit_mapping_ignores_ambient(monkeypatch: pytest.MonkeyPatch) -> None:
    """Verify explicit mapping is isolated and does not fall back to os.environ."""
    monkeypatch.setenv("DATABASE_URL", VALID_TEST_DSN)
    # Explicit mapping missing DATABASE_URL must fail despite valid ambient env
    with pytest.raises(AuthDatabaseConfigurationError) as exc_info:
        create_auth_engine(env={"OTHER_VAR": "value"})
    assert str(exc_info.value) == AUTH_DB_CONFIG_ERROR_MESSAGE
    assert exc_info.value.__cause__ is None

    # Explicit mapping with valid DSN must succeed even if ambient is invalid
    monkeypatch.setenv("DATABASE_URL", "malicious_ambient_value")
    captured_url: list[URL] = []

    def mock_create_engine(url: URL, **kwargs: Any) -> Engine:
        captured_url.append(url)
        return Engine.__new__(Engine)

    monkeypatch.setattr("saraswati_api.auth.database.create_engine", mock_create_engine)
    engine = create_auth_engine(env={"DATABASE_URL": "postgresql+psycopg://user:pass@host:5432/explicit_db"})
    assert isinstance(engine, Engine)
    assert len(captured_url) == 1
    assert captured_url[0].database == "explicit_db"


def test_create_auth_engine_call_time_env_respected(monkeypatch: pytest.MonkeyPatch) -> None:
    """Verify os.environ is evaluated at call time when env is None."""
    captured_databases: list[str | None] = []

    def mock_create_engine(url: URL, **kwargs: Any) -> Engine:
        captured_databases.append(url.database)
        return Engine.__new__(Engine)

    monkeypatch.setattr("saraswati_api.auth.database.create_engine", mock_create_engine)

    monkeypatch.setenv("DATABASE_URL", "postgresql+psycopg://user:pass@host:5432/db_one")
    create_auth_engine()

    monkeypatch.setenv("DATABASE_URL", "postgresql+psycopg://user:pass@host:5432/db_two")
    create_auth_engine()

    assert captured_databases == ["db_one", "db_two"]


@pytest.mark.parametrize(
    "invalid_dsn",
    [
        "",
        None,
        123,
        True,
        False,
        ["postgresql+psycopg://u:p@h:5432/db"],
        {"DATABASE_URL": "postgresql+psycopg://u:p@h:5432/db"},
        type("DSNSubclass", (str,), {})(VALID_TEST_DSN),
    ],
)
def test_create_auth_engine_rejects_empty_and_non_string_dsn(invalid_dsn: Any) -> None:
    """Verify non-string or empty DSN values are rejected."""
    with pytest.raises(AuthDatabaseConfigurationError) as exc_info:
        create_auth_engine(env={"DATABASE_URL": invalid_dsn})
    assert str(exc_info.value) == AUTH_DB_CONFIG_ERROR_MESSAGE
    assert exc_info.value.__cause__ is None


@pytest.mark.parametrize(
    "invalid_env",
    [
        123,
        "not-a-mapping",
        True,
        False,
        ["DATABASE_URL"],
        object(),
    ],
)
def test_create_auth_engine_rejects_invalid_env_type(invalid_env: Any) -> None:
    """Verify non-Mapping env argument is rejected."""
    with pytest.raises(AuthDatabaseConfigurationError) as exc_info:
        create_auth_engine(env=invalid_env)  # type: ignore[arg-type]
    assert str(exc_info.value) == AUTH_DB_CONFIG_ERROR_MESSAGE
    assert exc_info.value.__cause__ is None


@pytest.mark.parametrize(
    "invalid_dialect",
    [
        "postgresql://user:pass@host:5432/db",  # Missing +psycopg driver
        "postgresql+psycopg2://user:pass@host:5432/db",  # psycopg2 alias rejected
        "postgresql+asyncpg://user:pass@host:5432/db",  # asyncpg driver rejected
        "sqlite:///test.db",  # SQLite rejected
        "sqlite+pysqlite:///test.db",
        "mysql+pymysql://user:pass@host:5432/db",
        "oracle+oracledb://user:pass@host:5432/db",
    ],
)
def test_create_auth_engine_rejects_unsupported_dialect_and_driver(invalid_dialect: str) -> None:
    """Verify only exact postgresql+psycopg driver is accepted."""
    with pytest.raises(AuthDatabaseConfigurationError) as exc_info:
        create_auth_engine(env={"DATABASE_URL": invalid_dialect})
    assert str(exc_info.value) == AUTH_DB_CONFIG_ERROR_MESSAGE
    assert exc_info.value.__cause__ is None


@pytest.mark.parametrize(
    "missing_component_dsn",
    [
        "postgresql+psycopg://:password@host:5432/db",  # Empty username
        "postgresql+psycopg://host:5432/db",  # Missing user and password
        "postgresql+psycopg://username:@host:5432/db",  # Empty password
        "postgresql+psycopg://username@host:5432/db",  # Missing password
        "postgresql+psycopg://username:password@:5432/db",  # Empty host
        "postgresql+psycopg://username:password@host:5432/",  # Empty database
        "postgresql+psycopg://username:password@host:5432",  # Missing database
        "postgresql+psycopg:///db",  # Missing user, password, host
    ],
)
def test_create_auth_engine_rejects_missing_components(missing_component_dsn: str) -> None:
    """Verify username, password, host, and database must all be non-empty."""
    with pytest.raises(AuthDatabaseConfigurationError) as exc_info:
        create_auth_engine(env={"DATABASE_URL": missing_component_dsn})
    assert str(exc_info.value) == AUTH_DB_CONFIG_ERROR_MESSAGE
    assert exc_info.value.__cause__ is None


@pytest.mark.parametrize(
    "invalid_port_dsn",
    [
        "postgresql+psycopg://u:p@h:0/db",  # Port 0 rejected
        "postgresql+psycopg://u:p@h:65536/db",  # Port > 65535 rejected
        "postgresql+psycopg://u:p@h:-1/db",  # Negative port rejected
        "postgresql+psycopg://u:p@h:abc/db",  # Non-integer port rejected
        "postgresql+psycopg://u:p@h:/db",  # Trailing colon without port rejected
    ],
)
def test_create_auth_engine_rejects_invalid_port(invalid_port_dsn: str) -> None:
    """Verify port bounds between 1 and 65535."""
    with pytest.raises(AuthDatabaseConfigurationError) as exc_info:
        create_auth_engine(env={"DATABASE_URL": invalid_port_dsn})
    assert str(exc_info.value) == AUTH_DB_CONFIG_ERROR_MESSAGE
    assert exc_info.value.__cause__ is None


@pytest.mark.parametrize(
    "valid_port_dsn,expected_port",
    [
        ("postgresql+psycopg://u:p@h:5432/db", 5432),
        ("postgresql+psycopg://u:p@h:1/db", 1),
        ("postgresql+psycopg://u:p@h:65535/db", 65535),
        ("postgresql+psycopg://u:p@h/db", None),
    ],
)
def test_create_auth_engine_accepts_valid_ports(
    valid_port_dsn: str, expected_port: int | None, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Verify valid port values (1..65535 and None) are accepted."""
    captured_url: list[URL] = []

    def mock_create_engine(url: URL, **kwargs: Any) -> Engine:
        captured_url.append(url)
        return Engine.__new__(Engine)

    monkeypatch.setattr("saraswati_api.auth.database.create_engine", mock_create_engine)
    create_auth_engine(env={"DATABASE_URL": valid_port_dsn})
    assert len(captured_url) == 1
    assert captured_url[0].port == expected_port


@pytest.mark.parametrize(
    "query_dsn",
    [
        "postgresql+psycopg://u:p@h:5432/db?sslmode=disable",
        "postgresql+psycopg://u:p@h:5432/db?options=-c%20statement_timeout=1000",
        "postgresql+psycopg://u:p@h:5432/db?connect_timeout=10",
        "postgresql+psycopg://u:p@h:5432/db?custom_param=secret",
        "postgresql+psycopg://u:p@h:5432/db?",
    ],
)
def test_create_auth_engine_rejects_all_query_parameters(query_dsn: str) -> None:
    """Verify all query parameters and query strings are initially rejected."""
    with pytest.raises(AuthDatabaseConfigurationError) as exc_info:
        create_auth_engine(env={"DATABASE_URL": query_dsn})
    assert str(exc_info.value) == AUTH_DB_CONFIG_ERROR_MESSAGE
    assert exc_info.value.__cause__ is None


@pytest.mark.parametrize(
    "whitespace_dsn",
    [
        " postgresql+psycopg://u:p@h:5432/db",  # Leading space
        "postgresql+psycopg://u:p@h:5432/db ",  # Trailing space
        "\tpostgresql+psycopg://u:p@h:5432/db",  # Leading tab
        "postgresql+psycopg://u:p@h:5432/db\t",  # Trailing tab
        "\npostgresql+psycopg://u:p@h:5432/db",  # Leading newline
        "postgresql+psycopg://u:p@h:5432/db\n",  # Trailing newline
        "\x00postgresql+psycopg://u:p@h:5432/db",  # Leading control character
        "postgresql+psycopg://u:p@h:5432/db\x1f",  # Trailing control character
        "postgresql+psycopg://u:p@ho st:5432/db",  # Space in host
        "postgresql+psycopg://u:p@ho\tst:5432/db",  # Tab in host
        "postgresql+psycopg://u:p@ho\nst:5432/db",  # Newline in host
        "postgresql+psycopg://u:p@ho\x00st:5432/db",  # Control character in host
        "postgresql+psycopg://u:p@/var/run/postgresql/db",  # Unix socket path in host
        "postgresql+psycopg://u:p@h:5432/d b",  # Space in database name
        "postgresql+psycopg://u:p@h:5432/db/nested",  # Slash in database name
    ],
)
def test_create_auth_engine_rejects_whitespace_and_control_chars(whitespace_dsn: str) -> None:
    """Verify raw DSN whitespace prefixes/suffixes and control characters are rejected."""
    with pytest.raises(AuthDatabaseConfigurationError) as exc_info:
        create_auth_engine(env={"DATABASE_URL": whitespace_dsn})
    assert str(exc_info.value) == AUTH_DB_CONFIG_ERROR_MESSAGE
    assert exc_info.value.__cause__ is None


def test_create_auth_engine_accepts_url_encoded_credentials(monkeypatch: pytest.MonkeyPatch) -> None:
    """Verify valid URL-encoded username and password are accepted without manual concatenation."""
    captured_url: list[URL] = []

    def mock_create_engine(url: URL, **kwargs: Any) -> Engine:
        captured_url.append(url)
        return Engine.__new__(Engine)

    monkeypatch.setattr("saraswati_api.auth.database.create_engine", mock_create_engine)

    # %2B -> '+', %40 -> '@', %2F -> '/', %3F -> '?'
    dsn = "postgresql+psycopg://user%2Bname:p%40ss%2Fword%3F@dbhost:5432/authdb"
    create_auth_engine(env={"DATABASE_URL": dsn})

    assert len(captured_url) == 1
    parsed = captured_url[0]
    assert parsed.username == "user+name"
    assert parsed.password == "p@ss/word?"
    assert parsed.host == "dbhost"
    assert parsed.port == 5432
    assert parsed.database == "authdb"


def test_create_auth_engine_canary_redaction_in_callbacks() -> None:
    """Verify canary values in mapping callback exceptions are redacted from traces."""
    canary_contains = "CANARY_IN_CONTAINS_SECRET_98765"
    canary_getitem = "CANARY_IN_GETITEM_SECRET_43210"
    canary_foreign = "CANARY_FOREIGN_AUTH_ERROR_SECRET_11223"

    class PoisonedContains(dict[str, str]):
        def __contains__(self, key: object) -> bool:
            err_msg = canary_contains
            raise RuntimeError(err_msg)

    with pytest.raises(AuthDatabaseConfigurationError) as exc_info1:
        create_auth_engine(env=PoisonedContains())
    assert str(exc_info1.value) == AUTH_DB_CONFIG_ERROR_MESSAGE
    assert repr(exc_info1.value) == "AuthDatabaseConfigurationError('Invalid authentication database configuration')"
    assert exc_info1.value.__cause__ is None
    assert canary_contains not in str(exc_info1.value)
    assert canary_contains not in repr(exc_info1.value)
    formatted_trace1 = "".join(traceback.format_exception(exc_info1.value))
    assert canary_contains not in formatted_trace1

    class PoisonedGetitem(dict[str, str]):
        def __getitem__(self, key: str) -> str:
            err_msg = canary_getitem
            raise KeyError(err_msg)

    with pytest.raises(AuthDatabaseConfigurationError) as exc_info2:
        create_auth_engine(env=PoisonedGetitem({"DATABASE_URL": VALID_TEST_DSN}))
    assert str(exc_info2.value) == AUTH_DB_CONFIG_ERROR_MESSAGE
    assert repr(exc_info2.value) == "AuthDatabaseConfigurationError('Invalid authentication database configuration')"
    assert exc_info2.value.__cause__ is None
    assert canary_getitem not in str(exc_info2.value)
    assert canary_getitem not in repr(exc_info2.value)
    formatted_trace2 = "".join(traceback.format_exception(exc_info2.value))
    assert canary_getitem not in formatted_trace2

    class PoisonedForeignError(dict[str, str]):
        def __getitem__(self, key: str) -> str:
            err_msg = canary_foreign
            raise AuthDatabaseConfigurationError(err_msg)

    with pytest.raises(AuthDatabaseConfigurationError) as exc_info3:
        create_auth_engine(env=PoisonedForeignError({"DATABASE_URL": VALID_TEST_DSN}))
    assert str(exc_info3.value) == AUTH_DB_CONFIG_ERROR_MESSAGE
    assert repr(exc_info3.value) == "AuthDatabaseConfigurationError('Invalid authentication database configuration')"
    assert exc_info3.value.__cause__ is None
    assert canary_foreign not in str(exc_info3.value)
    assert canary_foreign not in repr(exc_info3.value)
    formatted_trace3 = "".join(traceback.format_exception(exc_info3.value))
    assert canary_foreign not in formatted_trace3


def test_create_auth_engine_exact_fixed_options_captured(monkeypatch: pytest.MonkeyPatch) -> None:
    """Verify create_engine is invoked with exact parsed URL and fixed kwargs."""
    captured_args: list[Any] = []
    captured_kwargs: dict[str, Any] = {}

    def mock_create_engine(*args: Any, **kwargs: Any) -> Engine:
        captured_args.extend(args)
        captured_kwargs.update(kwargs)
        return Engine.__new__(Engine)

    monkeypatch.setattr("saraswati_api.auth.database.create_engine", mock_create_engine)

    dsn = "postgresql+psycopg://dbuser:dbpass@dbhost:5432/testdb"
    create_auth_engine(env={"DATABASE_URL": dsn})

    assert len(captured_args) == 1
    parsed_url = captured_args[0]
    assert isinstance(parsed_url, URL)
    assert parsed_url.drivername == "postgresql+psycopg"
    assert parsed_url.username == "dbuser"
    assert parsed_url.password == "dbpass"
    assert parsed_url.host == "dbhost"
    assert parsed_url.port == 5432
    assert parsed_url.database == "testdb"

    assert captured_kwargs == {
        "pool_size": 5,
        "max_overflow": 0,
        "pool_timeout": 1,
        "pool_pre_ping": True,
        "pool_recycle": 300,
        "echo": False,
        "hide_parameters": True,
        "connect_args": {
            "connect_timeout": 3,
            "options": "-c statement_timeout=2000 -c lock_timeout=1000 -c idle_in_transaction_session_timeout=5000",
        },
    }


def test_create_auth_engine_constructor_error_is_auth_database_error(monkeypatch: pytest.MonkeyPatch) -> None:
    """Verify create_engine construction errors become AuthDatabaseError with context suppressed."""
    canary_driver = "CANARY_DRIVER_NOT_FOUND_SECRET_888"

    def mock_create_engine_failure(*args: Any, **kwargs: Any) -> None:
        err_msg = canary_driver
        raise RuntimeError(err_msg)

    monkeypatch.setattr("saraswati_api.auth.database.create_engine", mock_create_engine_failure)

    with pytest.raises(AuthDatabaseError) as exc_info:
        create_auth_engine(env={"DATABASE_URL": VALID_TEST_DSN})

    assert str(exc_info.value) == AUTH_DB_ERROR_MESSAGE
    assert str(exc_info.value) == "Authentication database unavailable"
    assert repr(exc_info.value) == "AuthDatabaseError('Authentication database unavailable')"
    assert exc_info.value.__cause__ is None
    assert canary_driver not in str(exc_info.value)
    assert canary_driver not in repr(exc_info.value)
    formatted_trace = "".join(traceback.format_exception(exc_info.value))
    assert canary_driver not in formatted_trace


def test_create_auth_engine_does_not_swallow_base_exception(monkeypatch: pytest.MonkeyPatch) -> None:
    """Verify BaseException subclasses (KeyboardInterrupt, SystemExit) are not caught."""

    def mock_create_engine_kb(*args: Any, **kwargs: Any) -> None:
        raise KeyboardInterrupt()

    monkeypatch.setattr("saraswati_api.auth.database.create_engine", mock_create_engine_kb)

    with pytest.raises(KeyboardInterrupt):
        create_auth_engine(env={"DATABASE_URL": VALID_TEST_DSN})

    class KeyboardInterruptEnv(dict[str, str]):
        def __getitem__(self, key: str) -> str:
            raise KeyboardInterrupt()

    with pytest.raises(KeyboardInterrupt):
        create_auth_engine(env=KeyboardInterruptEnv({"DATABASE_URL": VALID_TEST_DSN}))


def test_no_creation_or_connect_at_import() -> None:
    """Prove module import performs no connection, creation, or env inspection."""
    code = (
        "import os, sys\n"
        "import sqlalchemy\n"
        "def fail(*args, **kwargs):\n"
        "    raise RuntimeError('create_engine was eagerly invoked during import!')\n"
        "sqlalchemy.create_engine = fail\n"
        "os.environ['DATABASE_URL'] = 'invalid-dsn-at-import'\n"
        "import saraswati_api.auth.database as auth_db\n"
        "assert 'create_auth_engine' in auth_db.__all__\n"
        "assert 'create_auth_session_factory' in auth_db.__all__\n"
    )
    res = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, timeout=10)
    assert res.returncode == 0, f"Subprocess import check failed: {res.stderr}"


def test_no_eager_connection_at_factory_or_session_creation() -> None:
    """Prove creating engine, session factory, and session makes no database connection."""
    # Provide a non-routable dummy host to prove no I/O occurs eagerly
    engine = create_auth_engine(env={"DATABASE_URL": "postgresql+psycopg://u:p@127.0.0.1:5432/d"})
    try:
        connect_events: list[object] = []

        @event.listens_for(engine.pool, "connect")
        def receive_connect(dbapi_connection: object, connection_record: object) -> None:
            connect_events.append(dbapi_connection)

        factory = create_auth_session_factory(engine)
        assert len(connect_events) == 0

        session = factory()
        assert len(connect_events) == 0

        session.close()
        assert len(connect_events) == 0
    finally:
        engine.dispose()


@pytest.mark.parametrize(
    "invalid_engine",
    [
        None,
        "not-an-engine",
        123,
        object(),
        True,
        False,
    ],
)
def test_create_auth_session_factory_rejects_invalid_engine(invalid_engine: Any) -> None:
    """Verify non-Engine arguments to create_auth_session_factory raise AuthDatabaseConfigurationError."""
    with pytest.raises(AuthDatabaseConfigurationError) as exc_info:
        create_auth_session_factory(invalid_engine)  # type: ignore[arg-type]
    assert str(exc_info.value) == AUTH_DB_CONFIG_ERROR_MESSAGE
    assert str(exc_info.value) == "Invalid authentication database configuration"
    assert exc_info.value.__cause__ is None


def test_create_auth_session_factory_error_is_auth_database_error(monkeypatch: pytest.MonkeyPatch) -> None:
    """Verify sessionmaker construction failures become AuthDatabaseError with canary redacted."""
    canary_sessionmaker = "CANARY_SESSIONMAKER_FAILED_SECRET_777"

    def mock_sessionmaker_failure(*args: Any, **kwargs: Any) -> None:
        err_msg = canary_sessionmaker
        raise RuntimeError(err_msg)

    monkeypatch.setattr("saraswati_api.auth.database.sessionmaker", mock_sessionmaker_failure)

    engine = create_auth_engine(env={"DATABASE_URL": VALID_TEST_DSN})
    try:
        with pytest.raises(AuthDatabaseError) as exc_info:
            create_auth_session_factory(engine)
        assert str(exc_info.value) == AUTH_DB_ERROR_MESSAGE
        assert str(exc_info.value) == "Authentication database unavailable"
        assert exc_info.value.__cause__ is None
        assert canary_sessionmaker not in str(exc_info.value)
        assert canary_sessionmaker not in repr(exc_info.value)
        formatted_trace = "".join(traceback.format_exception(exc_info.value))
        assert canary_sessionmaker not in formatted_trace
    finally:
        engine.dispose()


def test_create_auth_session_factory_does_not_swallow_base_exception(monkeypatch: pytest.MonkeyPatch) -> None:
    """Verify BaseException in sessionmaker construction is not swallowed."""

    def mock_sessionmaker_kb(*args: Any, **kwargs: Any) -> None:
        raise KeyboardInterrupt()

    monkeypatch.setattr("saraswati_api.auth.database.sessionmaker", mock_sessionmaker_kb)

    engine = create_auth_engine(env={"DATABASE_URL": VALID_TEST_DSN})
    try:
        with pytest.raises(KeyboardInterrupt):
            create_auth_session_factory(engine)
    finally:
        engine.dispose()


def test_create_auth_session_factory_flags_and_properties() -> None:
    """Verify sessionmaker configuration flags: autoflush=False, expire_on_commit=False, bind=engine."""
    engine = create_auth_engine(env={"DATABASE_URL": VALID_TEST_DSN})
    try:
        factory = create_auth_session_factory(engine)
        assert factory.kw.get("autoflush") is False
        assert factory.kw.get("expire_on_commit") is False
        assert factory.kw.get("bind") is engine

        session = factory()
        try:
            assert session.autoflush is False
            assert session.expire_on_commit is False
            assert session.bind is engine
        finally:
            session.close()
    finally:
        engine.dispose()


def test_real_pg_select_1_and_transaction_rollback() -> None:
    """Verify real PostgreSQL query, caller-managed session rollback, and engine usability.

    Reads DATABASE_URL only inside this test from the environment provided by
    the check-api throwaway container harness. Uses an owned UUID schema for isolation
    without modifying any public auth, bootstrap, or application tables.
    """
    db_url = os.environ.get("DATABASE_URL")
    if not db_url:
        pytest.skip("DATABASE_URL environment variable not provided; skipping real PostgreSQL test")

    engine = create_auth_engine()
    try:
        factory = create_auth_session_factory(engine)

        # 1. Real SELECT 1 execution
        with factory() as session:
            result = session.execute(text("SELECT 1")).scalar_one()
            assert result == 1

        # 2. Owned UUID schema for rollback verification without touching application tables
        schema_id = uuid.uuid4().hex
        schema_name = f"test_probe_{schema_id}"

        with engine.connect() as conn:
            conn.execute(text(f'CREATE SCHEMA "{schema_name}"'))
            conn.execute(text(f'CREATE TABLE "{schema_name}".probe (id int primary key, val text)'))
            conn.commit()

        try:
            # Session 1: insert row then perform explicit rollback (no commit)
            session1 = factory()
            try:
                session1.execute(
                    text(f'INSERT INTO "{schema_name}".probe (id, val) VALUES (1, :v)'),
                    {"v": "rollback_canary"},
                )
                session1.rollback()
            finally:
                session1.close()

            # Session 2: verify row count is 0 (rollback undid insert; no hidden commit occurred)
            session2 = factory()
            try:
                count = session2.execute(text(f'SELECT count(*) FROM "{schema_name}".probe')).scalar_one()
                assert count == 0
            finally:
                session2.close()

            # Session 3: verify engine remains fully usable across sessions until explicit dispose
            with factory() as session3:
                res = session3.execute(text("SELECT 1")).scalar_one()
                assert res == 1
        finally:
            with engine.connect() as conn:
                conn.execute(text(f'DROP SCHEMA IF EXISTS "{schema_name}" CASCADE'))
                conn.commit()

    finally:
        engine.dispose()
