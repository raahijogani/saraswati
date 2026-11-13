"""Authentication configuration settings and loader for Saraswati.

This module provides frozen, bounded configuration for authentication sessions
and bootstrap tokens, loaded from environment variables or explicit mappings.
All error messages are constant and redacted to prevent leaking environment
variables or secret values.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field
import os
import re
from typing import Final

from pydantic import SecretStr

from saraswati_api.auth.security import session_token_digest


DEFAULT_SESSION_TTL_SECONDS: Final[int] = 604800
MIN_SESSION_TTL_SECONDS: Final[int] = 3600
MAX_SESSION_TTL_SECONDS: Final[int] = 2592000

ENV_SESSION_TTL: Final[str] = "SARASWATI_AUTH_SESSION_TTL_SECONDS"
ENV_BOOTSTRAP_TOKEN: Final[str] = "SARASWATI_AUTH_BOOTSTRAP_TOKEN"

AUTH_CONFIG_ERROR_MESSAGE: Final[str] = "Invalid authentication configuration"

_TTL_CANONICAL_PATTERN: Final[re.Pattern[str]] = re.compile(r"^[1-9][0-9]{0,6}$")


class AuthConfigurationError(ValueError):
    """Raised when authentication configuration is invalid or out of bounds.

    Uses a constant, redacted message to prevent exposing secret values or
    internal diagnostic details.
    """


@dataclass(frozen=True, slots=True)
class AuthSettings:
    """Immutable, validated authentication settings container."""

    session_ttl_seconds: int = DEFAULT_SESSION_TTL_SECONDS
    bootstrap_token: SecretStr | None = field(default=None, repr=False)

    def __post_init__(self) -> None:
        if type(self.session_ttl_seconds) is not int or isinstance(self.session_ttl_seconds, bool):
            raise AuthConfigurationError(AUTH_CONFIG_ERROR_MESSAGE) from None

        if not (MIN_SESSION_TTL_SECONDS <= self.session_ttl_seconds <= MAX_SESSION_TTL_SECONDS):
            raise AuthConfigurationError(AUTH_CONFIG_ERROR_MESSAGE) from None

        if self.bootstrap_token is not None:
            if not isinstance(self.bootstrap_token, SecretStr):
                raise AuthConfigurationError(AUTH_CONFIG_ERROR_MESSAGE) from None
            try:
                session_token_digest(self.bootstrap_token.get_secret_value())
            except Exception:
                raise AuthConfigurationError(AUTH_CONFIG_ERROR_MESSAGE) from None


def load_auth_settings(env: Mapping[str, str] | None = None) -> AuthSettings:
    """Load and validate authentication settings from an explicit mapping or os.environ.

    When env is None, reads os.environ at call time only.
    When an explicit mapping is supplied, it is treated as a self-contained source:
    it ignores unrelated keys and does not fall back to os.environ for missing keys.
    """
    try:
        source_env: Mapping[str, str]
        if env is None:
            source_env = os.environ
        else:
            if not isinstance(env, Mapping):
                raise AuthConfigurationError(AUTH_CONFIG_ERROR_MESSAGE)
            source_env = env

        ttl: int = DEFAULT_SESSION_TTL_SECONDS
        if ENV_SESSION_TTL in source_env:
            raw_ttl = source_env[ENV_SESSION_TTL]
            if not isinstance(raw_ttl, str) or isinstance(raw_ttl, bool):
                raise AuthConfigurationError(AUTH_CONFIG_ERROR_MESSAGE)
            if not raw_ttl.isascii() or not _TTL_CANONICAL_PATTERN.fullmatch(raw_ttl):
                raise AuthConfigurationError(AUTH_CONFIG_ERROR_MESSAGE)
            ttl = int(raw_ttl)

        bootstrap_token: SecretStr | None = None
        if ENV_BOOTSTRAP_TOKEN in source_env:
            raw_token = source_env[ENV_BOOTSTRAP_TOKEN]
            if not isinstance(raw_token, str) or isinstance(raw_token, bool):
                raise AuthConfigurationError(AUTH_CONFIG_ERROR_MESSAGE)
            if raw_token != "":
                bootstrap_token = SecretStr(raw_token)

        return AuthSettings(session_ttl_seconds=ttl, bootstrap_token=bootstrap_token)
    except Exception:
        raise AuthConfigurationError(AUTH_CONFIG_ERROR_MESSAGE) from None


__all__ = [
    "AUTH_CONFIG_ERROR_MESSAGE",
    "AuthConfigurationError",
    "AuthSettings",
    "DEFAULT_SESSION_TTL_SECONDS",
    "ENV_BOOTSTRAP_TOKEN",
    "ENV_SESSION_TTL",
    "MAX_SESSION_TTL_SECONDS",
    "MIN_SESSION_TTL_SECONDS",
    "load_auth_settings",
]
