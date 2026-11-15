"""Lazy authentication runtime with explicit ownership of database resources."""

from __future__ import annotations

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from dataclasses import dataclass, field

from sqlalchemy import Engine
from sqlalchemy.orm import Session, sessionmaker

from saraswati_api.auth.config import (
    AUTH_CONFIG_ERROR_MESSAGE,
    AuthConfigurationError,
    AuthSettings,
    load_auth_settings,
)
from saraswati_api.auth.database import (
    AuthDatabaseConfigurationError,
    AuthDatabaseError,
    create_auth_engine,
    create_auth_session_factory,
)
from saraswati_api.auth.service import AuthService

__all__ = ["AuthRuntime", "auth_runtime_context"]


@dataclass(frozen=True, slots=True, repr=False)
class AuthRuntime:
    """One immutable service binding; constructing it never opens a connection."""

    session_factory: sessionmaker[Session]
    settings: AuthSettings
    service: AuthService = field(init=False)

    def __post_init__(self) -> None:
        try:
            if not isinstance(self.settings, AuthSettings):
                raise AuthConfigurationError(AUTH_CONFIG_ERROR_MESSAGE)
            if not isinstance(self.session_factory, sessionmaker):
                raise AuthDatabaseError()
            object.__setattr__(
                self, "service", AuthService(self.session_factory, self.settings)
            )
        except AuthConfigurationError:
            raise AuthConfigurationError(AUTH_CONFIG_ERROR_MESSAGE) from None
        except Exception:
            raise AuthDatabaseError() from None

    def __repr__(self) -> str:
        return "AuthRuntime()"


@asynccontextmanager
async def auth_runtime_context(
    *,
    session_factory: sessionmaker[Session] | None = None,
    settings: AuthSettings | None = None,
) -> AsyncIterator[AuthRuntime]:
    """Initialize at entry, then dispose only the engine created by this context.

    Setup errors are redacted. Exceptions from the caller's body are deliberately
    outside that guard and propagate unchanged after successful cleanup. Injected
    factories and their engines always remain owned by their caller.
    """
    owned_engine: Engine | None = None
    try:
        try:
            selected_settings = load_auth_settings() if settings is None else settings
            if not isinstance(selected_settings, AuthSettings):
                raise AuthConfigurationError(AUTH_CONFIG_ERROR_MESSAGE)
            if session_factory is None:
                owned_engine = create_auth_engine()
                selected_factory = create_auth_session_factory(owned_engine)
            else:
                selected_factory = session_factory
            runtime = AuthRuntime(selected_factory, selected_settings)
        except AuthConfigurationError:
            raise AuthConfigurationError(AUTH_CONFIG_ERROR_MESSAGE) from None
        except AuthDatabaseConfigurationError:
            raise AuthDatabaseConfigurationError() from None
        except Exception:
            raise AuthDatabaseError() from None

        yield runtime
    finally:
        if owned_engine is not None:
            try:
                owned_engine.dispose()
            except Exception:
                raise AuthDatabaseError() from None
