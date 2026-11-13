"""Authentication data transfer objects (schemas) and request payloads for Saraswati.

This module defines Pydantic DTO models for authentication requests and responses.
All models enforce strict typing, immutability, extra-field rejection without key leakage,
and credential redaction. No database, HTTP, state, or global registries are imported.
"""

from __future__ import annotations

from collections.abc import Mapping
from datetime import datetime, timezone
import re
from typing import Any, Final, Literal
from uuid import UUID

from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    SecretStr,
    StrictBool,
    ValidationInfo,
    field_serializer,
    field_validator,
    model_validator,
)

from saraswati_api.auth.security import session_token_digest, validate_password


AUTH_REQUEST_ERROR_MESSAGE: Final[str] = "Invalid authentication request"

AUTH_ERROR_DETAIL = Literal[
    "Invalid authentication request",
    "Invalid credentials",
    "Authentication required",
    "Bootstrap unavailable",
    "Authentication busy",
    "Authentication unavailable",
    "Too many authentication requests",
]

_USERNAME_PATTERN: Final[re.Pattern[str]] = re.compile(r"^[a-z0-9][a-z0-9_.-]{2,63}$")


class _AuthBaseModel(BaseModel):
    """Common base model for authentication schemas.

    Configured with extra='forbid', frozen=True, strict=True, and hide_input_in_errors=True.
    Rejects unknown dictionary keys in a before-validator with a constant error message
    so attacker-controlled extra field names cannot leak into ValidationError field locations.
    """

    model_config = ConfigDict(
        extra="forbid",
        frozen=True,
        strict=True,
        hide_input_in_errors=True,
    )

    @model_validator(mode="before")
    @classmethod
    def _check_no_extra_fields(cls, data: Any) -> Any:
        if isinstance(data, Mapping):
            allowed: set[str] = set()
            for name, field_info in cls.model_fields.items():
                allowed.add(name)
                if field_info.alias:
                    allowed.add(field_info.alias)
            for key in data.keys():
                if key not in allowed:
                    raise ValueError(AUTH_REQUEST_ERROR_MESSAGE)
        return data


def _validate_canonical_username(v: Any) -> str:
    """Validate canonical username format without trimming, lowercasing, or coercion."""
    if not isinstance(v, str) or isinstance(v, bool):
        raise ValueError(AUTH_REQUEST_ERROR_MESSAGE)
    if not v.isascii() or not _USERNAME_PATTERN.fullmatch(v):
        raise ValueError(AUTH_REQUEST_ERROR_MESSAGE)
    return v


def _validate_password_format(v: Any) -> str:
    """Validate password against security policy without Argon2 hashing, returning raw str."""
    if not isinstance(v, (str, SecretStr)) or isinstance(v, bool):
        raise ValueError(AUTH_REQUEST_ERROR_MESSAGE)
    raw = v.get_secret_value() if isinstance(v, SecretStr) else v
    try:
        validate_password(raw)
    except Exception:
        raise ValueError(AUTH_REQUEST_ERROR_MESSAGE) from None
    return raw


def _validate_token_format(v: Any) -> str:
    """Validate token format (43..128 URL-safe ASCII) using session_token_digest, returning raw str."""
    if not isinstance(v, (str, SecretStr)) or isinstance(v, bool):
        raise ValueError(AUTH_REQUEST_ERROR_MESSAGE)
    raw = v.get_secret_value() if isinstance(v, SecretStr) else v
    try:
        session_token_digest(raw)
    except Exception:
        raise ValueError(AUTH_REQUEST_ERROR_MESSAGE) from None
    return raw


def _validate_and_normalize_expires_at(v: Any) -> datetime:
    """Enforce timezone awareness and normalize datetime to UTC."""
    try:
        if not isinstance(v, datetime):
            raise ValueError(AUTH_REQUEST_ERROR_MESSAGE)
        if v.tzinfo is None:
            raise ValueError(AUTH_REQUEST_ERROR_MESSAGE)
        offset = v.tzinfo.utcoffset(v)
        if offset is None:
            raise ValueError(AUTH_REQUEST_ERROR_MESSAGE)
        return v.astimezone(timezone.utc)
    except Exception:
        raise ValueError(AUTH_REQUEST_ERROR_MESSAGE) from None


class AuthLoginRequest(_AuthBaseModel):
    """Request payload for user password authentication."""

    username: str
    password: SecretStr = Field(repr=False)

    @field_validator("username")
    @classmethod
    def _validate_username(cls, v: str) -> str:
        return _validate_canonical_username(v)

    @field_validator("password", mode="before")
    @classmethod
    def _validate_password(cls, v: Any) -> str:
        return _validate_password_format(v)


class AuthBootstrapRequest(AuthLoginRequest):
    """Request payload for initial administrative account bootstrap."""

    bootstrap_token: SecretStr = Field(repr=False)

    @field_validator("bootstrap_token", mode="before")
    @classmethod
    def _validate_bootstrap_token(cls, v: Any) -> str:
        return _validate_token_format(v)


class AuthPrincipalResponse(_AuthBaseModel):
    """Public principal identifier in authentication responses."""

    user_id: UUID
    username: str

    @field_validator("username")
    @classmethod
    def _validate_username(cls, v: str) -> str:
        return _validate_canonical_username(v)


class AuthSessionResponse(_AuthBaseModel):
    """Response payload returned upon successful session creation."""

    access_token: SecretStr = Field(repr=False)
    token_type: Literal["bearer"] = "bearer"
    expires_at: datetime
    user: AuthPrincipalResponse

    @field_validator("access_token", mode="before")
    @classmethod
    def _validate_access_token(cls, v: Any) -> str:
        return _validate_token_format(v)

    @field_validator("expires_at", mode="before")
    @classmethod
    def _validate_expires(cls, v: Any, info: ValidationInfo) -> datetime:
        try:
            if info.mode == "json" and isinstance(v, str):
                v = datetime.fromisoformat(v)
            return _validate_and_normalize_expires_at(v)
        except Exception:
            raise ValueError(AUTH_REQUEST_ERROR_MESSAGE) from None

    @field_serializer("access_token", when_used="json")
    def _serialize_access_token(self, v: SecretStr) -> str:
        return v.get_secret_value()


class AuthBootstrapStatusResponse(_AuthBaseModel):
    """Status indicating whether administrative bootstrap is currently available."""

    available: StrictBool


class AuthErrorResponse(_AuthBaseModel):
    """Structured error response containing only standardized error details."""

    detail: AUTH_ERROR_DETAIL


def invalid_auth_request_payload() -> dict[str, str]:
    """Return a new dictionary payload for invalid authentication requests.

    Returns a new constant {'detail': 'Invalid authentication request'} on each call
    without accepting or interpolating any exception arguments or user inputs.

    Future route handlers MUST use this payload instead of serializing Pydantic's
    ValidationError.errors() or ValidationError.errors.json(), because those
    diagnostic structures can expose raw input values or context even when
    hide_input_in_errors is enabled. Note that DTOs alone do not secure an HTTP
    endpoint; route-level exception handlers, request body limits, and rate control
    belong to later implementation tasks.
    """
    return {"detail": AUTH_REQUEST_ERROR_MESSAGE}


__all__ = [
    "AUTH_ERROR_DETAIL",
    "AUTH_REQUEST_ERROR_MESSAGE",
    "AuthBootstrapRequest",
    "AuthBootstrapStatusResponse",
    "AuthErrorResponse",
    "AuthLoginRequest",
    "AuthPrincipalResponse",
    "AuthSessionResponse",
    "invalid_auth_request_payload",
]
