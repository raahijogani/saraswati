"""Database engine and session factory for Saraswati authentication.

This module provides lazy SQLAlchemy engine and sessionmaker factories for the
authentication subsystem. It supports PostgreSQL connections using the psycopg (v3)
driver.

Architectural and runtime characteristics:
- Initial runtime supports only query-free PostgreSQL+psycopg URLs and private-Docker
  database connectivity.
- Remote frontend clients connect to the backend API over Nginx TLS + Tailscale,
  never directly to the database.
- Session factories returned by this module do NOT own transactions or lifecycle.
  Callers manage transaction boundaries (commit, rollback, close) explicitly.
- The bounded per-process connection pool (pool_size=5, max_overflow=0) is a local
  resource boundary, not a distributed admission policy. Shared rate limiting is
  supplied separately.
- Engines and sessions belong entirely to the caller. Callers are responsible for
  closing sessions and calling `engine.dispose()`.
- No application startup, health check, forwarded header, or HTTP behavior is
  defined or claimed by this module.
"""

from __future__ import annotations

from collections.abc import Mapping
import os
from typing import Any, Final

from sqlalchemy import Engine, create_engine
from sqlalchemy.engine import make_url
from sqlalchemy.orm import Session, sessionmaker


__all__ = [
    "AuthDatabaseConfigurationError",
    "AuthDatabaseError",
    "create_auth_engine",
    "create_auth_session_factory",
]

AUTH_DB_CONFIG_ERROR_MESSAGE: Final[str] = "Invalid authentication database configuration"
AUTH_DB_ERROR_MESSAGE: Final[str] = "Authentication database unavailable"

FIXED_POOL_SIZE: Final[int] = 5
FIXED_MAX_OVERFLOW: Final[int] = 0
FIXED_POOL_TIMEOUT: Final[int] = 1
FIXED_POOL_PRE_PING: Final[bool] = True
FIXED_POOL_RECYCLE: Final[int] = 300
FIXED_ECHO: Final[bool] = False
FIXED_HIDE_PARAMETERS: Final[bool] = True
FIXED_CONNECT_TIMEOUT_SECONDS: Final[int] = 3
FIXED_POSTGRES_OPTIONS: Final[str] = (
    "-c statement_timeout=2000 -c lock_timeout=1000 -c idle_in_transaction_session_timeout=5000"
)


class AuthDatabaseConfigurationError(ValueError):
    """Raised when authentication database configuration is invalid or unsupported."""

    def __init__(self, message: str = AUTH_DB_CONFIG_ERROR_MESSAGE, *args: object) -> None:
        super().__init__(AUTH_DB_CONFIG_ERROR_MESSAGE)


class AuthDatabaseError(RuntimeError):
    """Raised when authentication database construction or factory initialization fails."""

    def __init__(self, message: str = AUTH_DB_ERROR_MESSAGE, *args: object) -> None:
        super().__init__(AUTH_DB_ERROR_MESSAGE)


def create_auth_engine(env: Mapping[str, str] | None = None) -> Engine:
    """Create a lazy SQLAlchemy Engine for authentication database access.

    Args:
        env: Optional mapping of environment variables. When None, reads
            os.environ at call time. An explicit mapping is isolated and not
            merged with os.environ.

    Returns:
        A configured SQLAlchemy Engine instance. The engine is owned by the
        caller and must be explicitly disposed.

    Raises:
        AuthDatabaseConfigurationError: If the DSN is missing, malformed, or
            violates configuration constraints.
        AuthDatabaseError: If engine construction fails.
    """
    try:
        source_env: Mapping[str, Any]
        if env is None:
            source_env = os.environ
        else:
            if not isinstance(env, Mapping) or isinstance(env, bool):
                raise AuthDatabaseConfigurationError()
            source_env = env

        if "DATABASE_URL" not in source_env:
            raise AuthDatabaseConfigurationError()

        raw_dsn = source_env["DATABASE_URL"]
        if type(raw_dsn) is not str:
            raise AuthDatabaseConfigurationError()

        if raw_dsn == "":
            raise AuthDatabaseConfigurationError()

        # Reject leading/trailing whitespace and control characters.
        # No stripping or normalization is permitted.
        if (
            raw_dsn != raw_dsn.strip()
            or ord(raw_dsn[0]) < 32
            or ord(raw_dsn[0]) == 127
            or ord(raw_dsn[-1]) < 32
            or ord(raw_dsn[-1]) == 127
        ):
            raise AuthDatabaseConfigurationError()

        url = make_url(raw_dsn)

        if url.drivername != "postgresql+psycopg":
            raise AuthDatabaseConfigurationError()

        if not isinstance(url.username, str) or url.username == "":
            raise AuthDatabaseConfigurationError()

        if not isinstance(url.password, str) or url.password == "":
            raise AuthDatabaseConfigurationError()

        if not isinstance(url.host, str) or url.host == "":
            raise AuthDatabaseConfigurationError()

        if "/" in url.host or any(c.isspace() or ord(c) < 32 or ord(c) == 127 for c in url.host):
            raise AuthDatabaseConfigurationError()

        if not isinstance(url.database, str) or url.database == "":
            raise AuthDatabaseConfigurationError()

        if "/" in url.database or any(c.isspace() or ord(c) < 32 or ord(c) == 127 for c in url.database):
            raise AuthDatabaseConfigurationError()

        if url.port is not None:
            if type(url.port) is not int or isinstance(url.port, bool) or not (1 <= url.port <= 65535):
                raise AuthDatabaseConfigurationError()

        # Initially reject all query parameters to prevent option or timeout overrides.
        if bool(url.query) or "?" in raw_dsn:
            raise AuthDatabaseConfigurationError()

    except Exception:
        raise AuthDatabaseConfigurationError() from None

    try:
        return create_engine(
            url,
            pool_size=FIXED_POOL_SIZE,
            max_overflow=FIXED_MAX_OVERFLOW,
            pool_timeout=FIXED_POOL_TIMEOUT,
            pool_pre_ping=FIXED_POOL_PRE_PING,
            pool_recycle=FIXED_POOL_RECYCLE,
            echo=FIXED_ECHO,
            hide_parameters=FIXED_HIDE_PARAMETERS,
            connect_args={
                "connect_timeout": FIXED_CONNECT_TIMEOUT_SECONDS,
                "options": FIXED_POSTGRES_OPTIONS,
            },
        )
    except Exception:
        raise AuthDatabaseError() from None


def create_auth_session_factory(engine: Engine) -> sessionmaker[Session]:
    """Create a sessionmaker factory bound to the provided Engine.

    The returned sessionmaker produces standard Session instances with
    autoflush=False and expire_on_commit=False. It does NOT own transactions
    or perform any SQL queries during construction.

    Args:
        engine: A configured SQLAlchemy Engine instance.

    Returns:
        A SQLAlchemy sessionmaker factory.

    Raises:
        AuthDatabaseConfigurationError: If the provided engine is not an
            instance of sqlalchemy.Engine.
        AuthDatabaseError: If sessionmaker creation fails.
    """
    if not isinstance(engine, Engine):
        raise AuthDatabaseConfigurationError() from None

    try:
        return sessionmaker(
            bind=engine,
            autoflush=False,
            expire_on_commit=False,
        )
    except Exception:
        raise AuthDatabaseError() from None
