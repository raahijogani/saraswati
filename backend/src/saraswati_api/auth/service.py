"""Authentication service providing bounded core auth operations.

This module implements AuthService and AuthServiceError, managing credentials,
sessions, and bootstrap states with caller-owned session factories and strict
transaction boundaries.
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
import hmac
from typing import Final

from pydantic import SecretStr
from sqlalchemy import func, select
from sqlalchemy.orm import Session, sessionmaker

from saraswati_api.auth.config import AuthSettings
from saraswati_api.auth.schemas import (
    AuthBootstrapRequest,
    AuthBootstrapStatusResponse,
    AuthLoginRequest,
    AuthPrincipalResponse,
    AuthSessionResponse,
)
from saraswati_api.auth.security import (
    AUTH_BUSY_MESSAGE,
    AuthSecurityError,
    generate_session_token,
    hash_password,
    session_token_digest,
    verify_bootstrap_token,
    verify_password,
)
from saraswati_db.auth_repository import (
    AuthBootstrapClosedError,
    AuthPrincipal,
    AuthRepository,
    CredentialSnapshot,
    SessionSnapshot,
)

_CODE_TO_DETAIL: Final[dict[str, str]] = {
    "credentials": "Invalid credentials",
    "bootstrap": "Bootstrap unavailable",
    "required": "Authentication required",
    "busy": "Authentication busy",
    "unavailable": "Authentication unavailable",
}
_VALID_CODES: Final[frozenset[str]] = frozenset(_CODE_TO_DETAIL.keys())
_DEFAULT_CODE: Final[str] = "unavailable"


class AuthServiceError(RuntimeError):
    """Raised when authentication service operations fail.

    Always uses constant, redacted error messages to prevent sensitive data leakage.
    Exception args and repr contain only the mapped constant detail.
    """

    def __init__(self, code: str = _DEFAULT_CODE, *args: object) -> None:
        if type(code) is not str or code not in _VALID_CODES:
            validated_code = _DEFAULT_CODE
        else:
            validated_code = code

        self._code: str = validated_code
        self._detail: str = _CODE_TO_DETAIL[validated_code]
        self.__cause__ = None
        super().__init__(self._detail)

    @property
    def code(self) -> str:
        return self._code

    @property
    def detail(self) -> str:
        return self._detail

    def __repr__(self) -> str:
        return f"AuthServiceError({self._detail!r})"


def _get_db_now(session: Session) -> datetime:
    """Retrieve database wall-clock time in UTC with defensive validation."""
    try:
        raw_dt = session.scalar(select(func.clock_timestamp()))
        if type(raw_dt) is bool or not isinstance(raw_dt, datetime):
            raise AuthServiceError("unavailable") from None
        if raw_dt.tzinfo is None:
            raise AuthServiceError("unavailable") from None
        offset = raw_dt.tzinfo.utcoffset(raw_dt)
        if offset is None:
            raise AuthServiceError("unavailable") from None
        return raw_dt.astimezone(timezone.utc)
    except AuthServiceError:
        raise
    except Exception:
        raise AuthServiceError("unavailable") from None


class AuthService:
    """Core authentication service managing bootstrap, credentials, and sessions."""

    def __init__(
        self,
        session_factory: sessionmaker[Session],
        settings: AuthSettings,
    ) -> None:
        if not isinstance(session_factory, sessionmaker):
            raise AuthServiceError("unavailable") from None
        if not isinstance(settings, AuthSettings):
            raise AuthServiceError("unavailable") from None

        self._session_factory: sessionmaker[Session] = session_factory
        self._settings: AuthSettings = settings

    def __repr__(self) -> str:
        return "AuthService()"

    def bootstrap_status(self) -> AuthBootstrapStatusResponse:
        """Check whether operator bootstrap is currently available."""
        if self._settings.bootstrap_token is None:
            return AuthBootstrapStatusResponse(available=False)

        session: Session | None = None
        try:
            session = self._session_factory()
            repo = AuthRepository(session)
            available = bool(repo.is_bootstrap_available())
            session.rollback()
            return AuthBootstrapStatusResponse(available=available)
        except AuthServiceError:
            raise
        except Exception:
            raise AuthServiceError("unavailable") from None
        finally:
            if session is not None:
                try:
                    session.close()
                except Exception:
                    raise AuthServiceError("unavailable") from None

    def bootstrap(self, request: AuthBootstrapRequest) -> AuthSessionResponse:
        """Bootstrap initial administrative operator account and session."""
        if not isinstance(request, AuthBootstrapRequest):
            raise AuthServiceError("unavailable") from None

        try:
            candidate_token = request.bootstrap_token.get_secret_value()
            configured_token = (
                self._settings.bootstrap_token.get_secret_value()
                if self._settings.bootstrap_token is not None
                else None
            )
            token_valid = verify_bootstrap_token(candidate_token, configured_token)
        except AuthServiceError:
            raise
        except Exception:
            raise AuthServiceError("unavailable") from None

        if not token_valid:
            raise AuthServiceError("bootstrap") from None

        session: Session | None = None
        try:
            session = self._session_factory()
            repo = AuthRepository(session)
            is_avail = repo.is_bootstrap_available()
            session.rollback()
        except AuthServiceError:
            raise
        except Exception:
            raise AuthServiceError("unavailable") from None
        finally:
            if session is not None:
                try:
                    session.close()
                except Exception:
                    raise AuthServiceError("unavailable") from None

        if not is_avail:
            raise AuthServiceError("bootstrap") from None

        try:
            raw_password = request.password.get_secret_value()
            password_hash = hash_password(raw_password)
        except AuthServiceError:
            raise
        except Exception as exc:
            if isinstance(exc, AuthSecurityError) and str(exc) == AUTH_BUSY_MESSAGE:
                raise AuthServiceError("busy") from None
            raise AuthServiceError("unavailable") from None

        try:
            token = generate_session_token()
            digest = session_token_digest(token)
        except AuthServiceError:
            raise
        except Exception:
            raise AuthServiceError("unavailable") from None

        try:
            with self._session_factory.begin() as session:
                repo = AuthRepository(session)
                principal = repo.bootstrap_account(request.username, password_hash)
                db_now = _get_db_now(session)
                expires_at = db_now + timedelta(seconds=self._settings.session_ttl_seconds)
                session_snapshot = repo.create_session(principal.user_id, digest, expires_at)
                response = AuthSessionResponse(
                    access_token=SecretStr(token),
                    expires_at=session_snapshot.expires_at,
                    user=AuthPrincipalResponse(
                        user_id=principal.user_id,
                        username=principal.username,
                    ),
                )
            return response
        except AuthServiceError:
            raise
        except AuthBootstrapClosedError:
            raise AuthServiceError("bootstrap") from None
        except Exception:
            raise AuthServiceError("unavailable") from None

    def login(self, request: AuthLoginRequest) -> AuthSessionResponse:
        """Authenticate user by username and password, creating an active session."""
        if not isinstance(request, AuthLoginRequest):
            raise AuthServiceError("unavailable") from None

        credential: CredentialSnapshot | None = None
        session: Session | None = None
        try:
            session = self._session_factory()
            repo = AuthRepository(session)
            credential = repo.get_credential(request.username)
            session.rollback()
        except AuthServiceError:
            raise
        except Exception:
            raise AuthServiceError("unavailable") from None
        finally:
            if session is not None:
                try:
                    session.close()
                except Exception:
                    raise AuthServiceError("unavailable") from None

        try:
            raw_password = request.password.get_secret_value()
            candidate_hash = credential.password_hash if credential is not None else None
            verified = verify_password(raw_password, candidate_hash)
        except AuthServiceError:
            raise
        except Exception as exc:
            if isinstance(exc, AuthSecurityError) and str(exc) == AUTH_BUSY_MESSAGE:
                raise AuthServiceError("busy") from None
            raise AuthServiceError("unavailable") from None

        if credential is None or not verified:
            raise AuthServiceError("credentials") from None

        try:
            token = generate_session_token()
            digest = session_token_digest(token)
        except AuthServiceError:
            raise
        except Exception:
            raise AuthServiceError("unavailable") from None

        try:
            with self._session_factory.begin() as session:
                repo = AuthRepository(session)
                current_cred = repo.get_credential(request.username)
                if (
                    current_cred is None
                    or current_cred.user_id != credential.user_id
                    or not hmac.compare_digest(current_cred.password_hash, credential.password_hash)
                ):
                    raise AuthServiceError("credentials") from None

                db_now = _get_db_now(session)
                expires_at = db_now + timedelta(seconds=self._settings.session_ttl_seconds)
                session_snapshot = repo.create_session(current_cred.user_id, digest, expires_at)
                response = AuthSessionResponse(
                    access_token=SecretStr(token),
                    expires_at=session_snapshot.expires_at,
                    user=AuthPrincipalResponse(
                        user_id=current_cred.user_id,
                        username=current_cred.username,
                    ),
                )
            return response
        except AuthServiceError:
            raise
        except Exception:
            raise AuthServiceError("unavailable") from None

    def authenticate(self, token: str) -> AuthPrincipalResponse:
        """Authenticate a session token and return the associated principal identity."""
        try:
            digest = session_token_digest(token)
        except AuthSecurityError:
            raise AuthServiceError("required") from None
        except AuthServiceError:
            raise
        except Exception:
            raise AuthServiceError("unavailable") from None

        principal: AuthPrincipal | None = None
        session: Session | None = None
        try:
            session = self._session_factory()
            repo = AuthRepository(session)
            principal = repo.resolve_session(digest)
            session.rollback()
        except AuthServiceError:
            raise
        except Exception:
            raise AuthServiceError("unavailable") from None
        finally:
            if session is not None:
                try:
                    session.close()
                except Exception:
                    raise AuthServiceError("unavailable") from None

        if principal is None:
            raise AuthServiceError("required") from None

        try:
            return AuthPrincipalResponse(
                user_id=principal.user_id,
                username=principal.username,
            )
        except Exception:
            raise AuthServiceError("unavailable") from None

    def logout(self, token: str) -> None:
        """Revoke the session associated with the provided token."""
        try:
            digest = session_token_digest(token)
        except AuthSecurityError:
            raise AuthServiceError("required") from None
        except AuthServiceError:
            raise
        except Exception:
            raise AuthServiceError("unavailable") from None

        try:
            with self._session_factory.begin() as session:
                repo = AuthRepository(session)
                repo.revoke_session(digest)
            return None
        except AuthServiceError:
            raise
        except Exception:
            raise AuthServiceError("unavailable") from None


__all__ = [
    "AuthService",
    "AuthServiceError",
]
