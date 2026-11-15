"""Versioned authentication routes composed from bounded, independent services."""

from collections.abc import Callable
from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Request, Response
from sqlalchemy.orm import Session, sessionmaker
from saraswati_db.auth_rate_repository import RateLimitDecision

from saraswati_api.auth.admission import admit_peer, admit_username
from saraswati_api.auth.http import build_auth_route_class, parse_bearer_token
from saraswati_api.auth.schemas import (
    AuthBootstrapRequest,
    AuthBootstrapStatusResponse,
    AuthErrorResponse,
    AuthLoginRequest,
    AuthPrincipalResponse,
    AuthSessionResponse,
)
from saraswati_api.auth.service import AuthService, AuthServiceError

__all__ = ["create_auth_router", "build_auth_dependency"]

_NO_CACHE = {"Cache-Control": "no-store", "Pragma": "no-cache"}
_ERROR_RESPONSES = {
    **{status: {"model": AuthErrorResponse} for status in (400, 401, 408, 409, 413, 415, 429, 503)},
    "default": {"model": AuthErrorResponse},
}


def _service_error(error: AuthServiceError) -> HTTPException:
    status = {"credentials": 401, "required": 401, "bootstrap": 409}.get(error.code, 503)
    headers = dict(_NO_CACHE)
    if status == 401:
        headers["WWW-Authenticate"] = "Bearer"
    if status == 503:
        headers["Retry-After"] = "1"
    return HTTPException(status, error.detail, headers=headers)


def _unavailable() -> HTTPException:
    return _service_error(AuthServiceError())


def _service(get_service: Callable[[], AuthService]) -> AuthService:
    value = get_service()
    if not isinstance(value, AuthService):
        raise AuthServiceError()
    return value


def build_auth_dependency(
    get_service: Callable[[], AuthService],
) -> Callable[[Request], AuthPrincipalResponse]:
    """Reusable sync dependency: identity comes only from the bearer session."""
    if not callable(get_service):
        raise ValueError("Invalid authentication router configuration") from None

    def require_principal(request: Request) -> AuthPrincipalResponse:
        token = parse_bearer_token(request)
        try:
            return _service(get_service).authenticate(token)
        except AuthServiceError as error:
            raise _service_error(error) from None
        except Exception:
            raise _unavailable() from None

    return require_principal


def create_auth_router(
    *,
    get_service: Callable[[], AuthService],
    get_session_factory: Callable[[], sessionmaker[Session]],
) -> APIRouter:
    """Create routes without reading configuration or connecting to a database."""
    if not callable(get_service) or not callable(get_session_factory):
        raise ValueError("Invalid authentication router configuration") from None

    def peer_admission(peer: str) -> RateLimitDecision:
        return admit_peer(get_session_factory(), peer=peer)

    def username_admission(username: str) -> None:
        try:
            decision = admit_username(get_session_factory(), username=username)
            if (
                not isinstance(decision, RateLimitDecision)
                or type(decision.allowed) is not bool
                or type(decision.retry_after_seconds) is not int
                or (decision.allowed and decision.retry_after_seconds != 0)
                or (not decision.allowed and not 1 <= decision.retry_after_seconds <= 3600)
            ):
                raise ValueError("Invalid admission decision")
        except Exception:
            raise _unavailable() from None
        if not decision.allowed:
            raise HTTPException(
                429,
                "Too many authentication requests",
                headers={**_NO_CACHE, "Retry-After": str(decision.retry_after_seconds)},
            ) from None

    def call(method: str, *args: Any) -> Any:
        try:
            return getattr(_service(get_service), method)(*args)
        except AuthServiceError as error:
            raise _service_error(error) from None
        except Exception:
            raise _unavailable() from None

    router = APIRouter(
        prefix="/api/v1/auth",
        tags=["authentication"],
        route_class=build_auth_route_class(peer_admission),
        responses=_ERROR_RESPONSES,
    )
    principal_dependency = build_auth_dependency(get_service)

    @router.get("/bootstrap", response_model=AuthBootstrapStatusResponse)
    def bootstrap_status() -> AuthBootstrapStatusResponse:
        return call("bootstrap_status")

    @router.post("/bootstrap", status_code=201, response_model=AuthSessionResponse)
    def bootstrap(request: AuthBootstrapRequest) -> AuthSessionResponse:
        username_admission(request.username)
        return call("bootstrap", request)

    @router.post("/login", response_model=AuthSessionResponse)
    def login(request: AuthLoginRequest) -> AuthSessionResponse:
        username_admission(request.username)
        return call("login", request)

    @router.get("/me", response_model=AuthPrincipalResponse)
    def me(principal: AuthPrincipalResponse = Depends(principal_dependency)) -> AuthPrincipalResponse:
        return principal

    @router.post("/logout", status_code=204, response_class=Response)
    def logout(request: Request) -> Response:
        token = parse_bearer_token(request)
        call("logout", token)
        return Response(status_code=204, headers=_NO_CACHE)

    return router
