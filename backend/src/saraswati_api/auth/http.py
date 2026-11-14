"""HTTP boundary protection and authentication route wrappers for Saraswati.

This module provides standalone HTTP boundary guards and authentication route wrappers.
It enforces strict rate limiting, connection validation, header safety, bounded streaming,
safe request reconstruction, and exception mapping to prevent information disclosure.
"""

from __future__ import annotations

import asyncio
from collections.abc import Callable, Coroutine
import re
from typing import Any, Final

import anyio
from fastapi import HTTPException as FastAPIHTTPException
from fastapi.exceptions import RequestValidationError
from fastapi.routing import APIRoute
from saraswati_db.auth_rate_repository import RateLimitDecision
from starlette.concurrency import run_in_threadpool
from starlette.exceptions import HTTPException as StarletteHTTPException
from starlette.requests import ClientDisconnect, Request
from starlette.responses import JSONResponse, Response


__all__ = [
    "build_auth_route_class",
    "parse_bearer_token",
]

AUTH_BODY_LIMIT_BYTES: Final[int] = 16384
AUTH_BODY_TIMEOUT_SECONDS: float = 5.0

_CONFIG_ERROR_MESSAGE: Final[str] = "Invalid authentication HTTP configuration"
_REQUEST_ERROR_MESSAGE: Final[str] = "Invalid authentication request"
_UNAVAILABLE_ERROR_MESSAGE: Final[str] = "Authentication unavailable"
_BUSY_ERROR_MESSAGE: Final[str] = "Authentication busy"
_TOO_MANY_REQUESTS_MESSAGE: Final[str] = "Too many authentication requests"
_INVALID_CREDENTIALS_MESSAGE: Final[str] = "Invalid credentials"
_AUTH_REQUIRED_MESSAGE: Final[str] = "Authentication required"
_BOOTSTRAP_UNAVAILABLE_MESSAGE: Final[str] = "Bootstrap unavailable"

_BEARER_PATTERN: Final[re.Pattern[str]] = re.compile(
    r"^[Bb][Ee][Aa][Rr][Ee][Rr] ([A-Za-z0-9_-]{43,128})\Z"
)


def _error_response(
    status_code: int,
    detail: str,
    *,
    retry_after: str | None = None,
    www_authenticate: str | None = None,
) -> Response:
    headers: dict[str, str] = {
        "Cache-Control": "no-store",
        "Pragma": "no-cache",
    }
    if retry_after is not None:
        headers["Retry-After"] = retry_after
    if www_authenticate is not None:
        headers["WWW-Authenticate"] = www_authenticate
    return JSONResponse(
        status_code=status_code,
        content={"detail": detail},
        headers=headers,
    )


def _map_error_to_response(
    status_code: Any,
    detail: Any = None,
    headers: Any = None,
) -> Response:
    try:
        # Status code must be exact int, not bool, not subclass
        if type(status_code) is not int or type(status_code) is bool:
            return _error_response(503, _UNAVAILABLE_ERROR_MESSAGE, retry_after="1")

        # Extract Retry-After if applicable (only 429 retains valid retry; 503 is always "1")
        retry_after: str | None = None
        if status_code == 429:
            retry_after = "1"
            if headers is not None:
                items = None
                if hasattr(headers, "items"):
                    items = headers.items()
                elif isinstance(headers, (list, tuple)):
                    items = headers
                if items is not None:
                    for item in items:
                        if type(item) is tuple and len(item) == 2:
                            k, v = item
                            if type(k) is str and k.lower() == "retry-after":
                                if (
                                    type(v) is str
                                    and 1 <= len(v) <= 4
                                    and all(c in "0123456789" for c in v)
                                ):
                                    val = int(v)
                                    if 1 <= val <= 3600:
                                        retry_after = str(val)
                                break

        if status_code in (400, 408, 413, 415):
            return _error_response(status_code, _REQUEST_ERROR_MESSAGE)
        elif status_code == 401:
            detail_msg = _AUTH_REQUIRED_MESSAGE
            if type(detail) is str and detail == _INVALID_CREDENTIALS_MESSAGE:
                detail_msg = _INVALID_CREDENTIALS_MESSAGE
            return _error_response(401, detail_msg, www_authenticate="Bearer")
        elif status_code in (403, 409):
            return _error_response(status_code, _BOOTSTRAP_UNAVAILABLE_MESSAGE)
        elif status_code == 429:
            return _error_response(429, _TOO_MANY_REQUESTS_MESSAGE, retry_after=retry_after)
        elif status_code == 503:
            detail_msg = _UNAVAILABLE_ERROR_MESSAGE
            if type(detail) is str and detail == _BUSY_ERROR_MESSAGE:
                detail_msg = _BUSY_ERROR_MESSAGE
            return _error_response(503, detail_msg, retry_after="1")
        else:
            return _error_response(503, _UNAVAILABLE_ERROR_MESSAGE, retry_after="1")
    except (anyio.get_cancelled_exc_class(), asyncio.CancelledError):
        raise
    except Exception:
        return _error_response(503, _UNAVAILABLE_ERROR_MESSAGE, retry_after="1")


def parse_bearer_token(request: Request) -> str:
    """Extract and validate bearer token from Authorization header.

    Enforces exactly one Authorization header with ASCII case-insensitive 'Bearer ',
    followed by 43..128 URL-safe ASCII characters. Rejects malformed, missing,
    or duplicate headers with 401 Authentication required.
    """
    auth_headers = request.headers.getlist("authorization")
    if len(auth_headers) != 1:
        raise FastAPIHTTPException(
            status_code=401,
            detail=_AUTH_REQUIRED_MESSAGE,
            headers={
                "WWW-Authenticate": "Bearer",
                "Cache-Control": "no-store",
                "Pragma": "no-cache",
            },
        )
    auth_header = auth_headers[0]
    if not (50 <= len(auth_header) <= 135):
        raise FastAPIHTTPException(
            status_code=401,
            detail=_AUTH_REQUIRED_MESSAGE,
            headers={
                "WWW-Authenticate": "Bearer",
                "Cache-Control": "no-store",
                "Pragma": "no-cache",
            },
        )
    if not auth_header.isascii():
        raise FastAPIHTTPException(
            status_code=401,
            detail=_AUTH_REQUIRED_MESSAGE,
            headers={
                "WWW-Authenticate": "Bearer",
                "Cache-Control": "no-store",
                "Pragma": "no-cache",
            },
        )
    match = _BEARER_PATTERN.fullmatch(auth_header)
    if match is None:
        raise FastAPIHTTPException(
            status_code=401,
            detail=_AUTH_REQUIRED_MESSAGE,
            headers={
                "WWW-Authenticate": "Bearer",
                "Cache-Control": "no-store",
                "Pragma": "no-cache",
            },
        )
    return match.group(1)


def build_auth_route_class(
    admit_peer: Callable[[str], RateLimitDecision],
) -> type[APIRoute]:
    """Build a specialized APIRoute subclass that guards authentication endpoints."""
    if not callable(admit_peer):
        raise ValueError(_CONFIG_ERROR_MESSAGE) from None

    class AuthAPIRoute(APIRoute):
        def get_route_handler(self) -> Callable[[Request], Coroutine[Any, Any, Response]]:
            original_route_handler = super().get_route_handler()

            async def custom_route_handler(request: Request) -> Response:
                # 1. Client host verification
                if request.client is None or not request.client.host:
                    return _error_response(503, _UNAVAILABLE_ERROR_MESSAGE, retry_after="1")
                peer = request.client.host

                # 2. Synchronous admit_peer offloaded to threadpool
                try:
                    decision = await run_in_threadpool(admit_peer, peer)
                except (anyio.get_cancelled_exc_class(), asyncio.CancelledError):
                    raise
                except Exception:
                    return _error_response(503, _UNAVAILABLE_ERROR_MESSAGE, retry_after="1")

                # 3. Decision validation
                if not isinstance(decision, RateLimitDecision):
                    return _error_response(503, _UNAVAILABLE_ERROR_MESSAGE, retry_after="1")
                if type(decision.allowed) is not bool:
                    return _error_response(503, _UNAVAILABLE_ERROR_MESSAGE, retry_after="1")
                if type(decision.retry_after_seconds) is not int or type(decision.retry_after_seconds) is bool:
                    return _error_response(503, _UNAVAILABLE_ERROR_MESSAGE, retry_after="1")

                if decision.allowed is True:
                    if decision.retry_after_seconds != 0:
                        return _error_response(503, _UNAVAILABLE_ERROR_MESSAGE, retry_after="1")
                else:
                    if not (1 <= decision.retry_after_seconds <= 3600):
                        return _error_response(503, _UNAVAILABLE_ERROR_MESSAGE, retry_after="1")
                    return _error_response(
                        429,
                        _TOO_MANY_REQUESTS_MESSAGE,
                        retry_after=str(decision.retry_after_seconds),
                    )

                # 4. Reject any nonempty scope query_string
                query_string = request.scope.get("query_string")
                if query_string:
                    return _error_response(400, _REQUEST_ERROR_MESSAGE)

                # 5. Header safety: Content-Length, Transfer-Encoding, Content-Encoding
                raw_headers: list[tuple[bytes, bytes]] = request.scope.get("headers", [])

                cl_headers = [v for k, v in raw_headers if k.lower() == b"content-length"]
                if len(cl_headers) > 1:
                    return _error_response(400, _REQUEST_ERROR_MESSAGE)
                if len(cl_headers) == 1:
                    try:
                        cl_str = cl_headers[0].decode("ascii")
                    except UnicodeDecodeError:
                        return _error_response(400, _REQUEST_ERROR_MESSAGE)
                    if not (1 <= len(cl_str) <= 6 and all(c in "0123456789" for c in cl_str)):
                        return _error_response(400, _REQUEST_ERROR_MESSAGE)
                    cl_val = int(cl_str)
                    if cl_val > AUTH_BODY_LIMIT_BYTES:
                        return _error_response(413, _REQUEST_ERROR_MESSAGE)

                te_headers = [v for k, v in raw_headers if k.lower() == b"transfer-encoding"]
                if cl_headers and te_headers:
                    return _error_response(400, _REQUEST_ERROR_MESSAGE)
                if te_headers:
                    if len(te_headers) != 1 or b"," in te_headers[0]:
                        return _error_response(400, _REQUEST_ERROR_MESSAGE)
                    try:
                        te_str = te_headers[0].decode("ascii").strip()
                    except UnicodeDecodeError:
                        return _error_response(400, _REQUEST_ERROR_MESSAGE)
                    if te_str.lower() != "chunked":
                        return _error_response(400, _REQUEST_ERROR_MESSAGE)

                ce_headers = [v for k, v in raw_headers if k.lower() == b"content-encoding"]
                if ce_headers:
                    if len(ce_headers) != 1 or b"," in ce_headers[0]:
                        return _error_response(415, _REQUEST_ERROR_MESSAGE)
                    try:
                        ce_str = ce_headers[0].decode("ascii").strip()
                    except UnicodeDecodeError:
                        return _error_response(415, _REQUEST_ERROR_MESSAGE)
                    if ce_str.lower() != "identity":
                        return _error_response(415, _REQUEST_ERROR_MESSAGE)

                # 6. Incremental body reading with anyio.fail_after
                body_buffer = bytearray()
                try:
                    with anyio.fail_after(AUTH_BODY_TIMEOUT_SECONDS):
                        async for chunk in request.stream():
                            if not chunk:
                                continue
                            if len(body_buffer) + len(chunk) > AUTH_BODY_LIMIT_BYTES:
                                return _error_response(413, _REQUEST_ERROR_MESSAGE)
                            body_buffer.extend(chunk)
                except TimeoutError:
                    return _error_response(408, _REQUEST_ERROR_MESSAGE)
                except ClientDisconnect:
                    return _error_response(400, _REQUEST_ERROR_MESSAGE)
                except (anyio.get_cancelled_exc_class(), asyncio.CancelledError):
                    raise
                except Exception:
                    return _error_response(503, _UNAVAILABLE_ERROR_MESSAGE, retry_after="1")

                # 7. Content-Type requirement for nonempty body
                if len(body_buffer) > 0:
                    ct_headers = [v for k, v in raw_headers if k.lower() == b"content-type"]
                    if len(ct_headers) != 1:
                        return _error_response(415, _REQUEST_ERROR_MESSAGE)
                    try:
                        ct_str = ct_headers[0].decode("latin-1")
                    except UnicodeDecodeError:
                        return _error_response(415, _REQUEST_ERROR_MESSAGE)
                    media_type = ct_str.split(";", 1)[0].strip().lower()
                    if media_type != "application/json":
                        return _error_response(415, _REQUEST_ERROR_MESSAGE)

                # 8. Reconstruct Request with replay_receive
                buffered_bytes = bytes(body_buffer)
                original_receive = request.receive
                has_replayed = False

                async def replay_receive() -> dict[str, Any]:
                    nonlocal has_replayed
                    if not has_replayed:
                        has_replayed = True
                        return {
                            "type": "http.request",
                            "body": buffered_bytes,
                            "more_body": False,
                        }
                    return await original_receive()

                reconstructed_request = Request(request.scope, replay_receive)

                # 9. Call handler and map exceptions via whitelist
                try:
                    response = await original_route_handler(reconstructed_request)
                except RequestValidationError:
                    return _map_error_to_response(400, _REQUEST_ERROR_MESSAGE)
                except ClientDisconnect:
                    return _map_error_to_response(400, _REQUEST_ERROR_MESSAGE)
                except (FastAPIHTTPException, StarletteHTTPException) as exc:
                    return _map_error_to_response(exc.status_code, exc.detail, exc.headers)
                except (anyio.get_cancelled_exc_class(), asyncio.CancelledError):
                    raise
                except Exception:
                    return _error_response(503, _UNAVAILABLE_ERROR_MESSAGE, retry_after="1")

                # 10. Check returned response status code
                try:
                    status = getattr(response, "status_code", None)
                except (anyio.get_cancelled_exc_class(), asyncio.CancelledError):
                    raise
                except Exception:
                    return _error_response(503, _UNAVAILABLE_ERROR_MESSAGE, retry_after="1")

                if type(status) is not int or type(status) is bool:
                    return _error_response(503, _UNAVAILABLE_ERROR_MESSAGE, retry_after="1")

                if status >= 400:
                    try:
                        resp_headers = getattr(response, "headers", None)
                    except (anyio.get_cancelled_exc_class(), asyncio.CancelledError):
                        raise
                    except Exception:
                        return _error_response(503, _UNAVAILABLE_ERROR_MESSAGE, retry_after="1")
                    return _map_error_to_response(status, None, resp_headers)

                # Required response protections must succeed or fail closed.
                try:
                    response.headers["Cache-Control"] = "no-store"
                    response.headers["Pragma"] = "no-cache"
                    response.raw_headers = [
                        (k, v)
                        for k, v in response.raw_headers
                        if k.lower() not in (b"www-authenticate", b"retry-after")
                    ]
                except Exception:
                    return _error_response(503, _UNAVAILABLE_ERROR_MESSAGE, retry_after="1")
                return response

            return custom_route_handler

    return AuthAPIRoute
