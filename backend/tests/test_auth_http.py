"""Tests for authentication HTTP boundary protection, route wrapper, and bearer parser.

Validates that build_auth_route_class and parse_bearer_token enforce strict rate limiting,
synchronous callback offloading, peer-only admission, header safety, bounded streaming,
safe request reconstruction, and exception mapping to prevent information disclosure.
"""

from __future__ import annotations

import asyncio
import json
import threading
import time
from typing import Any
import anyio
from fastapi import APIRouter, Depends, FastAPI, HTTPException
from fastapi.responses import Response
from pydantic import BaseModel, field_validator
import pytest
from starlette.requests import ClientDisconnect, Request
from starlette.testclient import TestClient

from saraswati_api.auth.http import (
    AUTH_BODY_LIMIT_BYTES,
    AUTH_BODY_TIMEOUT_SECONDS,
    build_auth_route_class,
    parse_bearer_token,
)
from saraswati_api.auth.schemas import AuthLoginRequest
from saraswati_db.auth_rate_repository import RateLimitDecision


VALID_PEER: str = "127.0.0.1"
CANARY_SECRET: str = "CANARY_ATTACKER_SECRET_KEY_999"
CANARY_PAYLOAD: str = "CANARY_SENSITIVE_DATA_BLOB"

_ORDERING_EVENTS: list[str] = []


class _OrderingPayload(BaseModel):
    user: str

    @field_validator("user")
    @classmethod
    def _validate_user(cls, v: str) -> str:
        _ORDERING_EVENTS.append("body")
        return v


def _make_allowed_admit(
    events: list[str] | None = None,
    threads: list[threading.Thread] | None = None,
    called_peers: list[str] | None = None,
) -> Any:
    def admit_peer(peer: str) -> RateLimitDecision:
        if threads is not None:
            threads.append(threading.current_thread())
        if events is not None:
            events.append("admit_peer")
        if called_peers is not None:
            called_peers.append(peer)
        return RateLimitDecision(allowed=True, retry_after_seconds=0)

    return admit_peer


def _make_denied_admit(retry_after: int = 60, events: list[str] | None = None) -> Any:
    def admit_peer(peer: str) -> RateLimitDecision:
        if events is not None:
            events.append("admit_peer")
        return RateLimitDecision(allowed=False, retry_after_seconds=retry_after)

    return admit_peer


def _create_test_app(route_class: type) -> FastAPI:
    app = FastAPI()
    router = APIRouter(route_class=route_class)

    @router.post("/login")
    async def login_endpoint(payload: AuthLoginRequest) -> dict[str, str]:
        return {"status": "ok", "user": payload.username}

    @router.post("/raw")
    async def raw_endpoint(request: Request) -> dict[str, str]:
        data = await request.json()
        return {"status": "ok", "echo": data.get("echo", "")}

    @router.post("/no-content")
    async def no_content_endpoint() -> Response:
        return Response(status_code=204)

    @router.post("/raise-exc/{status_code}")
    async def raise_exc_endpoint(status_code: int, request: Request) -> None:
        query = request.scope.get("path")
        if status_code == 400:
            raise HTTPException(status_code=400, detail=f"Unsafe error {CANARY_SECRET}")
        elif status_code == 401:
            # Check custom query or header
            raw = request.headers.get("x-test-error", "")
            if raw == "invalid_credentials":
                raise HTTPException(status_code=401, detail="Invalid credentials")
            elif raw == "custom_leak":
                raise HTTPException(status_code=401, detail=f"Custom leak {CANARY_SECRET}")
            else:
                raise HTTPException(status_code=401, detail="Authentication required")
        elif status_code == 403:
            raise HTTPException(status_code=403, detail=f"Forbidden {CANARY_SECRET}")
        elif status_code == 408:
            raise HTTPException(status_code=408, detail=f"Timeout {CANARY_SECRET}")
        elif status_code == 409:
            raise HTTPException(status_code=409, detail=f"Conflict {CANARY_SECRET}")
        elif status_code == 413:
            raise HTTPException(status_code=413, detail=f"Too large {CANARY_SECRET}")
        elif status_code == 415:
            raise HTTPException(status_code=415, detail=f"Unsupported {CANARY_SECRET}")
        elif status_code == 429:
            retry_header = request.headers.get("x-test-retry-after")
            headers = {"Retry-After": retry_header, "X-Leaked": CANARY_SECRET} if retry_header else {"X-Leaked": CANARY_SECRET}
            raise HTTPException(status_code=429, detail=f"Rate limit {CANARY_SECRET}", headers=headers)
        elif status_code == 503:
            raw = request.headers.get("x-test-error", "")
            if raw == "busy":
                raise HTTPException(status_code=503, detail="Authentication busy")
            else:
                raise HTTPException(status_code=503, detail=f"Unavailable {CANARY_SECRET}")
        elif status_code == 500:
            raise HTTPException(status_code=500, detail=f"Internal {CANARY_SECRET}")
        else:
            raise HTTPException(status_code=status_code, detail=f"Other {CANARY_SECRET}")

    @router.post("/raise-unexpected")
    async def unexpected_error_endpoint() -> None:
        raise RuntimeError(f"Unexpected crash {CANARY_SECRET}")

    @router.post("/bearer-extract")
    async def bearer_extract_endpoint(request: Request) -> dict[str, str]:
        token = parse_bearer_token(request)
        return {"token": token}

    app.include_router(router, prefix="/auth")
    return app


async def _run_direct_asgi(
    app: FastAPI,
    scope: dict[str, Any],
    receive: Any = None,
) -> tuple[int, list[tuple[bytes, bytes]], bytes]:
    if receive is None:
        async def receive() -> dict[str, Any]:
            return {"type": "http.request", "body": b"", "more_body": False}

    messages: list[dict[str, Any]] = []

    async def send(msg: dict[str, Any]) -> None:
        messages.append(msg)

    await app(scope, receive, send)

    start_msg = next((m for m in messages if m["type"] == "http.response.start"), None)
    assert start_msg is not None, f"No http.response.start found in ASGI messages: {messages}"
    status = start_msg["status"]
    headers = start_msg.get("headers", [])
    body_parts = [m.get("body", b"") for m in messages if m["type"] == "http.response.body"]
    return status, headers, b"".join(body_parts)


def _get_header(headers: list[tuple[bytes, bytes]], name: str) -> str | None:
    target = name.lower().encode("ascii")
    for k, v in headers:
        if k.lower() == target:
            return v.decode("latin-1")
    return None


def _get_headers_list(headers: list[tuple[bytes, bytes]], name: str) -> list[str]:
    target = name.lower().encode("ascii")
    return [v.decode("latin-1") for k, v in headers if k.lower() == target]


# ===========================================================================
# 1. Factory Configuration and Validation
# ===========================================================================


def test_build_auth_route_class_rejects_non_callable() -> None:
    for invalid in [None, "invalid", 123, [], {}, object()]:
        with pytest.raises(ValueError, match="^Invalid authentication HTTP configuration$"):
            build_auth_route_class(invalid)  # type: ignore[arg-type]


def test_build_auth_route_class_returns_apiroute_subclass() -> None:
    admit = _make_allowed_admit()
    route_cls = build_auth_route_class(admit)
    assert isinstance(route_cls, type)
    from fastapi.routing import APIRoute
    assert issubclass(route_cls, APIRoute)


# ===========================================================================
# 2. Peer Rate Limiting & Concurrency / Threadpool Offloading
# ===========================================================================


def test_callback_called_before_body_and_validation_and_thread_offloaded() -> None:
    main_thread = threading.current_thread()
    events: list[str] = []
    threads: list[threading.Thread] = []
    called_peers: list[str] = []

    admit = _make_allowed_admit(events=events, threads=threads, called_peers=called_peers)
    route_cls = build_auth_route_class(admit)
    app = _create_test_app(route_cls)
    client = TestClient(app, client=(VALID_PEER, 50000))

    payload = {"username": "alice_01", "password": "ValidPassword123!"}
    resp = client.post("/auth/login", json=payload)
    assert resp.status_code == 200
    assert resp.json() == {"status": "ok", "user": "alice_01"}

    # Verify callback was offloaded to a separate threadpool worker thread
    assert len(threads) == 1
    assert threads[0] != main_thread
    # Verify peer passed to callback matches client host
    assert called_peers == [VALID_PEER]
    assert events == ["admit_peer"]


def test_callback_denied_returns_429_and_does_not_read_body_or_call_route() -> None:
    events: list[str] = []
    admit = _make_denied_admit(retry_after=42, events=events)
    route_cls = build_auth_route_class(admit)
    app = _create_test_app(route_cls)

    body_read = False

    async def custom_receive() -> dict[str, Any]:
        nonlocal body_read
        body_read = True
        return {"type": "http.request", "body": b'{"username":"alice_01","password":"ValidPassword123!"}', "more_body": False}

    scope = {
        "type": "http",
        "asgi": {"version": "3.0"},
        "http_version": "1.1",
        "method": "POST",
        "scheme": "http",
        "path": "/auth/login",
        "raw_path": b"/auth/login",
        "query_string": b"",
        "headers": [(b"host", b"testserver"), (b"content-type", b"application/json")],
        "client": (VALID_PEER, 50000),
        "server": ("testserver", 80),
    }

    status, headers, body = asyncio.run(_run_direct_asgi(app, scope, custom_receive))
    assert status == 429
    assert json.loads(body) == {"detail": "Too many authentication requests"}
    assert _get_header(headers, "Retry-After") == "42"
    assert _get_header(headers, "Cache-Control") == "no-store"
    assert _get_header(headers, "Pragma") == "no-cache"
    assert _get_header(headers, "WWW-Authenticate") is None

    # Crucial: body was NOT read!
    assert not body_read


def test_missing_client_host_returns_503_and_does_not_read_body() -> None:
    called = False

    def admit(peer: str) -> RateLimitDecision:
        nonlocal called
        called = True
        return RateLimitDecision(allowed=True, retry_after_seconds=0)

    route_cls = build_auth_route_class(admit)
    app = _create_test_app(route_cls)

    body_read = False

    async def custom_receive() -> dict[str, Any]:
        nonlocal body_read
        body_read = True
        return {"type": "http.request", "body": b'{"echo":"test"}', "more_body": False}

    for invalid_client in [None, ("", 50000)]:
        body_read = False
        scope = {
            "type": "http",
            "asgi": {"version": "3.0"},
            "http_version": "1.1",
            "method": "POST",
            "scheme": "http",
            "path": "/auth/raw",
            "raw_path": b"/auth/raw",
            "query_string": b"",
            "headers": [(b"host", b"testserver"), (b"content-type", b"application/json")],
            "client": invalid_client,
            "server": ("testserver", 80),
        }

        status, headers, body = asyncio.run(_run_direct_asgi(app, scope, custom_receive))
        assert status == 503
        assert json.loads(body) == {"detail": "Authentication unavailable"}
        assert _get_header(headers, "Retry-After") == "1"
        assert _get_header(headers, "Cache-Control") == "no-store"
        assert _get_header(headers, "Pragma") == "no-cache"
        assert not body_read
        assert not called


def test_callback_exception_fails_closed_returns_503_with_retry_after() -> None:
    def crashing_admit(peer: str) -> RateLimitDecision:
        raise RuntimeError(f"Database connection pool exhausted {CANARY_SECRET}")

    route_cls = build_auth_route_class(crashing_admit)
    app = _create_test_app(route_cls)
    client = TestClient(app, client=(VALID_PEER, 50000))

    resp = client.post("/auth/raw", json={"echo": "hello"})
    assert resp.status_code == 503
    assert resp.json() == {"detail": "Authentication unavailable"}
    assert resp.headers.get("Retry-After") == "1"
    assert resp.headers.get("Cache-Control") == "no-store"
    assert resp.headers.get("Pragma") == "no-cache"
    assert CANARY_SECRET not in resp.text


@pytest.mark.parametrize(
    "invalid_decision",
    [
        None,
        True,
        False,
        "allowed",
        RateLimitDecision(allowed=True, retry_after_seconds=1),  # allowed=True requires retry=0
        RateLimitDecision(allowed=True, retry_after_seconds=-1),
        RateLimitDecision(allowed=False, retry_after_seconds=0),  # allowed=False requires 1..3600
        RateLimitDecision(allowed=False, retry_after_seconds=-5),
        RateLimitDecision(allowed=False, retry_after_seconds=3601),
        RateLimitDecision(allowed=1, retry_after_seconds=0),  # type: ignore[arg-type] # bool exact
        RateLimitDecision(allowed=True, retry_after_seconds="0"),  # type: ignore[arg-type] # int exact
    ],
)
def test_invalid_callback_decision_fails_closed_returns_503(invalid_decision: Any) -> None:
    def bad_admit(peer: str) -> Any:
        return invalid_decision

    route_cls = build_auth_route_class(bad_admit)
    app = _create_test_app(route_cls)
    client = TestClient(app, client=(VALID_PEER, 50000))

    resp = client.post("/auth/raw", json={"echo": "hi"})
    assert resp.status_code == 503
    assert resp.json() == {"detail": "Authentication unavailable"}
    assert resp.headers.get("Retry-After") == "1"
    assert resp.headers.get("Cache-Control") == "no-store"


def test_no_forwarded_peer_rewrite() -> None:
    called_peers: list[str] = []
    admit = _make_allowed_admit(called_peers=called_peers)
    route_cls = build_auth_route_class(admit)
    app = _create_test_app(route_cls)
    client = TestClient(app, client=("192.168.1.100", 50000))

    headers = {
        "X-Forwarded-For": "10.0.0.1, 10.0.0.2",
        "Forwarded": "for=10.0.0.1;proto=https",
        "X-Real-IP": "10.0.0.1",
        "X-Client-IP": "10.0.0.1",
    }
    resp = client.post("/auth/raw", json={"echo": "test"}, headers=headers)
    assert resp.status_code == 200
    # Must use ONLY TCP socket peer (192.168.1.100), NEVER forwarded headers!
    assert called_peers == ["192.168.1.100"]


# ===========================================================================
# 3. Scope Query String Rejection & Redaction
# ===========================================================================


@pytest.mark.parametrize(
    "query_string",
    [
        b"token=secret_canary_123",
        b"code=auth_code_xyz",
        b"foo=bar",
        b"?",
        b" ",
        b"a",
    ],
)
def test_reject_nonempty_query_string_with_400(query_string: bytes) -> None:
    admit = _make_allowed_admit()
    route_cls = build_auth_route_class(admit)
    app = _create_test_app(route_cls)

    scope = {
        "type": "http",
        "asgi": {"version": "3.0"},
        "http_version": "1.1",
        "method": "POST",
        "scheme": "http",
        "path": "/auth/raw",
        "raw_path": b"/auth/raw",
        "query_string": query_string,
        "headers": [(b"host", b"testserver"), (b"content-type", b"application/json")],
        "client": (VALID_PEER, 50000),
        "server": ("testserver", 80),
    }

    status, headers, body = asyncio.run(_run_direct_asgi(app, scope))
    assert status == 400
    assert json.loads(body) == {"detail": "Invalid authentication request"}
    assert _get_header(headers, "Cache-Control") == "no-store"
    assert _get_header(headers, "Pragma") == "no-cache"
    # Verify no query string or canary was echoed, exact constant body
    assert body == b'{"detail":"Invalid authentication request"}'
    assert b"canary" not in body


# ===========================================================================
# 4. Header Safety (Content-Length, Transfer-Encoding, Content-Encoding)
# ===========================================================================


def test_reject_duplicate_content_length() -> None:
    admit = _make_allowed_admit()
    route_cls = build_auth_route_class(admit)
    app = _create_test_app(route_cls)

    scope = {
        "type": "http",
        "asgi": {"version": "3.0"},
        "http_version": "1.1",
        "method": "POST",
        "scheme": "http",
        "path": "/auth/raw",
        "raw_path": b"/auth/raw",
        "query_string": b"",
        "headers": [
            (b"host", b"testserver"),
            (b"content-type", b"application/json"),
            (b"content-length", b"10"),
            (b"content-length", b"10"),
        ],
        "client": (VALID_PEER, 50000),
        "server": ("testserver", 80),
    }

    status, headers, body = asyncio.run(_run_direct_asgi(app, scope))
    assert status == 400
    assert json.loads(body) == {"detail": "Invalid authentication request"}


@pytest.mark.parametrize(
    "invalid_cl",
    [
        b"10, 10",
        b" 10",
        b"10 ",
        b"+10",
        b"-10",
        b"10.0",
        b"0x0A",
        b"1000000",  # 7 digits
        b"",
        b"\xd9\xa1\xd9\xa2",  # Unicode digits
    ],
)
def test_reject_invalid_content_length_format(invalid_cl: bytes) -> None:
    admit = _make_allowed_admit()
    route_cls = build_auth_route_class(admit)
    app = _create_test_app(route_cls)

    scope = {
        "type": "http",
        "asgi": {"version": "3.0"},
        "http_version": "1.1",
        "method": "POST",
        "scheme": "http",
        "path": "/auth/raw",
        "raw_path": b"/auth/raw",
        "query_string": b"",
        "headers": [
            (b"host", b"testserver"),
            (b"content-type", b"application/json"),
            (b"content-length", invalid_cl),
        ],
        "client": (VALID_PEER, 50000),
        "server": ("testserver", 80),
    }

    status, headers, body = asyncio.run(_run_direct_asgi(app, scope))
    assert status == 400
    assert json.loads(body) == {"detail": "Invalid authentication request"}


def test_reject_content_length_exceeding_limit_returns_413() -> None:
    admit = _make_allowed_admit()
    route_cls = build_auth_route_class(admit)
    app = _create_test_app(route_cls)

    scope = {
        "type": "http",
        "asgi": {"version": "3.0"},
        "http_version": "1.1",
        "method": "POST",
        "scheme": "http",
        "path": "/auth/raw",
        "raw_path": b"/auth/raw",
        "query_string": b"",
        "headers": [
            (b"host", b"testserver"),
            (b"content-type", b"application/json"),
            (b"content-length", b"16385"),
        ],
        "client": (VALID_PEER, 50000),
        "server": ("testserver", 80),
    }

    status, headers, body = asyncio.run(_run_direct_asgi(app, scope))
    assert status == 413
    assert json.loads(body) == {"detail": "Invalid authentication request"}


def test_reject_content_length_plus_transfer_encoding_smuggling() -> None:
    admit = _make_allowed_admit()
    route_cls = build_auth_route_class(admit)
    app = _create_test_app(route_cls)

    scope = {
        "type": "http",
        "asgi": {"version": "3.0"},
        "http_version": "1.1",
        "method": "POST",
        "scheme": "http",
        "path": "/auth/raw",
        "raw_path": b"/auth/raw",
        "query_string": b"",
        "headers": [
            (b"host", b"testserver"),
            (b"content-type", b"application/json"),
            (b"content-length", b"15"),
            (b"transfer-encoding", b"chunked"),
        ],
        "client": (VALID_PEER, 50000),
        "server": ("testserver", 80),
    }

    status, headers, body = asyncio.run(_run_direct_asgi(app, scope))
    assert status == 400
    assert json.loads(body) == {"detail": "Invalid authentication request"}


@pytest.mark.parametrize(
    "te_header",
    [
        b"gzip",
        b"deflate",
        b"identity",
        b"chunked, chunked",
        b"compress",
    ],
)
def test_reject_invalid_transfer_encoding(te_header: bytes) -> None:
    admit = _make_allowed_admit()
    route_cls = build_auth_route_class(admit)
    app = _create_test_app(route_cls)

    scope = {
        "type": "http",
        "asgi": {"version": "3.0"},
        "http_version": "1.1",
        "method": "POST",
        "scheme": "http",
        "path": "/auth/raw",
        "raw_path": b"/auth/raw",
        "query_string": b"",
        "headers": [
            (b"host", b"testserver"),
            (b"content-type", b"application/json"),
            (b"transfer-encoding", te_header),
        ],
        "client": (VALID_PEER, 50000),
        "server": ("testserver", 80),
    }

    status, headers, body = asyncio.run(_run_direct_asgi(app, scope))
    assert status == 400
    assert json.loads(body) == {"detail": "Invalid authentication request"}


@pytest.mark.parametrize(
    "ce_header",
    [
        b"gzip",
        b"br",
        b"deflate",
        b"compress",
        b"identity, gzip",
    ],
)
def test_reject_invalid_content_encoding_returns_415(ce_header: bytes) -> None:
    admit = _make_allowed_admit()
    route_cls = build_auth_route_class(admit)
    app = _create_test_app(route_cls)

    scope = {
        "type": "http",
        "asgi": {"version": "3.0"},
        "http_version": "1.1",
        "method": "POST",
        "scheme": "http",
        "path": "/auth/raw",
        "raw_path": b"/auth/raw",
        "query_string": b"",
        "headers": [
            (b"host", b"testserver"),
            (b"content-type", b"application/json"),
            (b"content-encoding", ce_header),
        ],
        "client": (VALID_PEER, 50000),
        "server": ("testserver", 80),
    }

    status, headers, body = asyncio.run(_run_direct_asgi(app, scope))
    assert status == 415
    assert json.loads(body) == {"detail": "Invalid authentication request"}


# ===========================================================================
# 5. Streamed Chunks Cap Before Copy & Direct Bounded ASGI Receive
# ===========================================================================


def test_streamed_chunks_total_cap_checked_before_copy() -> None:
    admit = _make_allowed_admit()
    route_cls = build_auth_route_class(admit)
    app = _create_test_app(route_cls)

    # 10,000 bytes chunk 1, then 7,000 bytes chunk 2. Total 17,000 > 16384 limit.
    chunks = [b"a" * 10000, b"b" * 7000, b"c" * 5000]
    chunk_index = 0

    async def streaming_receive() -> dict[str, Any]:
        nonlocal chunk_index
        if chunk_index < len(chunks):
            data = chunks[chunk_index]
            chunk_index += 1
            return {"type": "http.request", "body": data, "more_body": chunk_index < len(chunks)}
        return {"type": "http.request", "body": b"", "more_body": False}

    scope = {
        "type": "http",
        "asgi": {"version": "3.0"},
        "http_version": "1.1",
        "method": "POST",
        "scheme": "http",
        "path": "/auth/raw",
        "raw_path": b"/auth/raw",
        "query_string": b"",
        "headers": [
            (b"host", b"testserver"),
            (b"content-type", b"application/json"),
            (b"transfer-encoding", b"chunked"),
        ],
        "client": (VALID_PEER, 50000),
        "server": ("testserver", 80),
    }

    status, headers, body = asyncio.run(_run_direct_asgi(app, scope, streaming_receive))
    assert status == 413
    assert json.loads(body) == {"detail": "Invalid authentication request"}
    # Verifies early termination: chunk 3 was never even requested
    assert chunk_index == 2


# ===========================================================================
# 6. Stream Timeout, ClientDisconnect, and Cancellation
# ===========================================================================


def test_stream_timeout_with_monkeypatched_timeout(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("saraswati_api.auth.http.AUTH_BODY_TIMEOUT_SECONDS", 0.02)

    admit = _make_allowed_admit()
    route_cls = build_auth_route_class(admit)
    app = _create_test_app(route_cls)

    async def slow_receive() -> dict[str, Any]:
        await asyncio.sleep(0.08)
        return {"type": "http.request", "body": b'{"echo":"slow"}', "more_body": False}

    scope = {
        "type": "http",
        "asgi": {"version": "3.0"},
        "http_version": "1.1",
        "method": "POST",
        "scheme": "http",
        "path": "/auth/raw",
        "raw_path": b"/auth/raw",
        "query_string": b"",
        "headers": [(b"host", b"testserver"), (b"content-type", b"application/json")],
        "client": (VALID_PEER, 50000),
        "server": ("testserver", 80),
    }

    start_time = time.monotonic()
    status, headers, body = asyncio.run(_run_direct_asgi(app, scope, slow_receive))
    elapsed = time.monotonic() - start_time

    assert status == 408
    assert json.loads(body) == {"detail": "Invalid authentication request"}
    # Assert timeout triggered fast (< 0.5s), not default 5s
    assert elapsed < 0.5


def test_client_disconnect_during_stream_returns_400() -> None:
    admit = _make_allowed_admit()
    route_cls = build_auth_route_class(admit)
    app = _create_test_app(route_cls)

    async def disconnecting_receive() -> dict[str, Any]:
        return {"type": "http.disconnect"}

    scope = {
        "type": "http",
        "asgi": {"version": "3.0"},
        "http_version": "1.1",
        "method": "POST",
        "scheme": "http",
        "path": "/auth/raw",
        "raw_path": b"/auth/raw",
        "query_string": b"",
        "headers": [(b"host", b"testserver"), (b"content-type", b"application/json")],
        "client": (VALID_PEER, 50000),
        "server": ("testserver", 80),
    }

    status, headers, body = asyncio.run(_run_direct_asgi(app, scope, disconnecting_receive))
    assert status == 400
    assert json.loads(body) == {"detail": "Invalid authentication request"}


def test_cancellation_propagates_unhandled() -> None:
    admit = _make_allowed_admit()
    route_cls = build_auth_route_class(admit)
    app = _create_test_app(route_cls)

    async def cancelling_receive() -> dict[str, Any]:
        task = asyncio.current_task()
        if task is not None:
            task.cancel()
        await asyncio.sleep(0)
        return {"type": "http.request", "body": b"", "more_body": False}

    scope = {
        "type": "http",
        "asgi": {"version": "3.0"},
        "http_version": "1.1",
        "method": "POST",
        "scheme": "http",
        "path": "/auth/raw",
        "raw_path": b"/auth/raw",
        "query_string": b"",
        "headers": [(b"host", b"testserver"), (b"content-type", b"application/json")],
        "client": (VALID_PEER, 50000),
        "server": ("testserver", 80),
    }

    with pytest.raises(asyncio.CancelledError):
        asyncio.run(_run_direct_asgi(app, scope, cancelling_receive))


# ===========================================================================
# 7. Content-Type Validation (Non-Empty vs Empty Body) & 204 No Content
# ===========================================================================


@pytest.mark.parametrize(
    "content_type",
    [
        "application/json",
        "APPLICATION/JSON",
        "application/json; charset=utf-8",
        "application/json;charset=utf-8",
        "application/json; charset=UTF-8; boundary=something",
    ],
)
def test_valid_json_content_type_accepted(content_type: str) -> None:
    admit = _make_allowed_admit()
    route_cls = build_auth_route_class(admit)
    app = _create_test_app(route_cls)
    client = TestClient(app, client=(VALID_PEER, 50000))

    headers = {"Content-Type": content_type}
    resp = client.post("/auth/raw", content=b'{"echo":"good"}', headers=headers)
    assert resp.status_code == 200
    assert resp.json() == {"status": "ok", "echo": "good"}


@pytest.mark.parametrize(
    "content_type",
    [
        "text/plain",
        "application/xml",
        "text/html",
        "application/x-www-form-urlencoded",
        "multipart/form-data",
        "application/problem+json",
    ],
)
def test_invalid_content_type_nonempty_body_rejected_415(content_type: str) -> None:
    admit = _make_allowed_admit()
    route_cls = build_auth_route_class(admit)
    app = _create_test_app(route_cls)
    client = TestClient(app, client=(VALID_PEER, 50000))

    headers = {"Content-Type": content_type}
    resp = client.post("/auth/raw", content=b'{"echo":"bad"}', headers=headers)
    assert resp.status_code == 415
    assert resp.json() == {"detail": "Invalid authentication request"}


def test_missing_content_type_nonempty_body_rejected_415() -> None:
    admit = _make_allowed_admit()
    route_cls = build_auth_route_class(admit)
    app = _create_test_app(route_cls)

    scope = {
        "type": "http",
        "asgi": {"version": "3.0"},
        "http_version": "1.1",
        "method": "POST",
        "scheme": "http",
        "path": "/auth/raw",
        "raw_path": b"/auth/raw",
        "query_string": b"",
        "headers": [(b"host", b"testserver")],
        "client": (VALID_PEER, 50000),
        "server": ("testserver", 80),
    }

    async def receive() -> dict[str, Any]:
        return {"type": "http.request", "body": b'{"echo":"test"}', "more_body": False}

    status, headers, body = asyncio.run(_run_direct_asgi(app, scope, receive))
    assert status == 415
    assert json.loads(body) == {"detail": "Invalid authentication request"}


def test_empty_body_success_204_and_nocache_headers() -> None:
    admit = _make_allowed_admit()
    route_cls = build_auth_route_class(admit)
    app = _create_test_app(route_cls)
    client = TestClient(app, client=(VALID_PEER, 50000))

    resp = client.post("/auth/no-content", content=b"")
    assert resp.status_code == 204
    assert resp.headers.get("Cache-Control") == "no-store"
    assert resp.headers.get("Pragma") == "no-cache"


# ===========================================================================
# 8. Request Reconstruction, DTO Validation, and Canary Leakage Prevention
# ===========================================================================


def test_valid_json_reaches_endpoint_unchanged() -> None:
    admit = _make_allowed_admit()
    route_cls = build_auth_route_class(admit)
    app = _create_test_app(route_cls)
    client = TestClient(app, client=(VALID_PEER, 50000))

    payload = {"username": "alice_01", "password": "ValidPassword123!"}
    resp = client.post("/auth/login", json=payload)
    assert resp.status_code == 200
    assert resp.json() == {"status": "ok", "user": "alice_01"}


def test_invalid_json_body_returns_400_constant_no_stack() -> None:
    admit = _make_allowed_admit()
    route_cls = build_auth_route_class(admit)
    app = _create_test_app(route_cls)
    client = TestClient(app, client=(VALID_PEER, 50000))

    headers = {"Content-Type": "application/json"}
    resp = client.post("/auth/login", content=b"{malformed json here", headers=headers)
    assert resp.status_code == 400
    assert resp.json() == {"detail": "Invalid authentication request"}
    # Assert no traceback or JSON decode error message in body
    assert "JSONDecodeError" not in resp.text
    assert "traceback" not in resp.text.lower()


def test_extra_key_or_input_canary_validation_failure_returns_400_no_leak() -> None:
    admit = _make_allowed_admit()
    route_cls = build_auth_route_class(admit)
    app = _create_test_app(route_cls)
    client = TestClient(app, client=(VALID_PEER, 50000))

    malicious_payload = {
        "username": "alice_01",
        "password": "ValidPassword123!",
        CANARY_SECRET: CANARY_PAYLOAD,
    }
    resp = client.post("/auth/login", json=malicious_payload)
    assert resp.status_code == 400
    assert resp.json() == {"detail": "Invalid authentication request"}
    # Verify neither canary key nor canary value appears anywhere in response
    assert CANARY_SECRET not in resp.text
    assert CANARY_PAYLOAD not in resp.text
    assert "ValidationError" not in resp.text


# ===========================================================================
# 9. Whitelist Exception Mapping & Header Normalization
# ===========================================================================


@pytest.mark.parametrize(
    "status_code,expected_detail",
    [
        (400, "Invalid authentication request"),
        (408, "Invalid authentication request"),
        (413, "Invalid authentication request"),
        (415, "Invalid authentication request"),
        (403, "Bootstrap unavailable"),
        (409, "Bootstrap unavailable"),
    ],
)
def test_whitelisted_http_exceptions_redact_unsafe_details(
    status_code: int, expected_detail: str
) -> None:
    admit = _make_allowed_admit()
    route_cls = build_auth_route_class(admit)
    app = _create_test_app(route_cls)
    client = TestClient(app, client=(VALID_PEER, 50000))

    resp = client.post(f"/auth/raise-exc/{status_code}", json={"echo": "test"})
    assert resp.status_code == status_code
    assert resp.json() == {"detail": expected_detail}
    assert resp.headers.get("Cache-Control") == "no-store"
    assert resp.headers.get("Pragma") == "no-cache"
    assert CANARY_SECRET not in resp.text
    # No WWW-Authenticate on these status codes
    assert "WWW-Authenticate" not in resp.headers


def test_401_exception_mapping() -> None:
    admit = _make_allowed_admit()
    route_cls = build_auth_route_class(admit)
    app = _create_test_app(route_cls)
    client = TestClient(app, client=(VALID_PEER, 50000))

    # Exact 'Invalid credentials' preserved
    resp1 = client.post(
        "/auth/raise-exc/401",
        json={"echo": "test"},
        headers={"x-test-error": "invalid_credentials"},
    )
    assert resp1.status_code == 401
    assert resp1.json() == {"detail": "Invalid credentials"}
    assert resp1.headers.get("WWW-Authenticate") == "Bearer"
    assert resp1.headers.get("Cache-Control") == "no-store"
    assert resp1.headers.get("Pragma") == "no-cache"

    # Any other detail mapped to 'Authentication required'
    resp2 = client.post(
        "/auth/raise-exc/401",
        json={"echo": "test"},
        headers={"x-test-error": "custom_leak"},
    )
    assert resp2.status_code == 401
    assert resp2.json() == {"detail": "Authentication required"}
    assert resp2.headers.get("WWW-Authenticate") == "Bearer"
    assert CANARY_SECRET not in resp2.text


def test_429_exception_mapping_and_retry_after_bounds() -> None:
    admit = _make_allowed_admit()
    route_cls = build_auth_route_class(admit)
    app = _create_test_app(route_cls)
    client = TestClient(app, client=(VALID_PEER, 50000))

    # Valid retry-after 1..3600
    resp1 = client.post(
        "/auth/raise-exc/429",
        json={"echo": "test"},
        headers={"x-test-retry-after": "120"},
    )
    assert resp1.status_code == 429
    assert resp1.json() == {"detail": "Too many authentication requests"}
    assert resp1.headers.get("Retry-After") == "120"
    assert "X-Leaked" not in resp1.headers
    assert CANARY_SECRET not in resp1.text

    # Invalid retry-after (e.g. 99999 or abc) falls back to '1'
    for bad_retry in ["99999", "abc", "-5", "0"]:
        resp2 = client.post(
            "/auth/raise-exc/429",
            json={"echo": "test"},
            headers={"x-test-retry-after": bad_retry},
        )
        assert resp2.status_code == 429
        assert resp2.headers.get("Retry-After") == "1"


def test_503_exception_mapping() -> None:
    admit = _make_allowed_admit()
    route_cls = build_auth_route_class(admit)
    app = _create_test_app(route_cls)
    client = TestClient(app, client=(VALID_PEER, 50000))

    # Exact 'Authentication busy' preserved
    resp1 = client.post(
        "/auth/raise-exc/503",
        json={"echo": "test"},
        headers={"x-test-error": "busy"},
    )
    assert resp1.status_code == 503
    assert resp1.json() == {"detail": "Authentication busy"}
    assert resp1.headers.get("Retry-After") == "1"

    # Any other detail mapped to 'Authentication unavailable'
    resp2 = client.post("/auth/raise-exc/503", json={"echo": "test"})
    assert resp2.status_code == 503
    assert resp2.json() == {"detail": "Authentication unavailable"}
    assert resp2.headers.get("Retry-After") == "1"
    assert CANARY_SECRET not in resp2.text


def test_unexpected_exceptions_and_unmapped_http_status_map_to_503() -> None:
    admit = _make_allowed_admit()
    route_cls = build_auth_route_class(admit)
    app = _create_test_app(route_cls)
    client = TestClient(app, client=(VALID_PEER, 50000))

    # 500 maps to 503 Authentication unavailable + Retry-After: 1
    resp1 = client.post("/auth/raise-exc/500", json={"echo": "test"})
    assert resp1.status_code == 503
    assert resp1.json() == {"detail": "Authentication unavailable"}
    assert resp1.headers.get("Retry-After") == "1"
    assert CANARY_SECRET not in resp1.text

    # Unexpected Exception maps to 503 Authentication unavailable + Retry-After: 1
    resp2 = client.post("/auth/raise-unexpected", json={"echo": "test"})
    assert resp2.status_code == 503
    assert resp2.json() == {"detail": "Authentication unavailable"}
    assert resp2.headers.get("Retry-After") == "1"
    assert CANARY_SECRET not in resp2.text


# ===========================================================================
# 10. parse_bearer_token Strict Formatting, Length, Alphabet, and Duplicate Tests
# ===========================================================================


def test_parse_bearer_token_valid_tokens() -> None:
    admit = _make_allowed_admit()
    route_cls = build_auth_route_class(admit)
    app = _create_test_app(route_cls)
    client = TestClient(app, client=(VALID_PEER, 50000))

    # Minimum length 43
    token_43 = "A" * 43
    resp1 = client.post(
        "/auth/bearer-extract",
        json={"echo": "test"},
        headers={"Authorization": f"Bearer {token_43}"},
    )
    assert resp1.status_code == 200
    assert resp1.json() == {"token": token_43}

    # Maximum length 128
    token_128 = "Z" * 128
    resp2 = client.post(
        "/auth/bearer-extract",
        json={"echo": "test"},
        headers={"Authorization": f"Bearer {token_128}"},
    )
    assert resp2.status_code == 200
    assert resp2.json() == {"token": token_128}

    # Case-insensitive Bearer prefix
    resp3 = client.post(
        "/auth/bearer-extract",
        json={"echo": "test"},
        headers={"Authorization": f"bearer {token_43}"},
    )
    assert resp3.status_code == 200
    assert resp3.json() == {"token": token_43}

    resp4 = client.post(
        "/auth/bearer-extract",
        json={"echo": "test"},
        headers={"Authorization": f"BEARER {token_43}"},
    )
    assert resp4.status_code == 200
    assert resp4.json() == {"token": token_43}

    # Valid alphabet [A-Za-z0-9_-]
    token_alphabet = "abcABC-123_xyzXYZ-789_000000000000000000000"
    assert len(token_alphabet) == 43
    resp5 = client.post(
        "/auth/bearer-extract",
        json={"echo": "test"},
        headers={"Authorization": f"Bearer {token_alphabet}"},
    )
    assert resp5.status_code == 200
    assert resp5.json() == {"token": token_alphabet}


@pytest.mark.parametrize(
    "invalid_header",
    [
        "Basic dXNlcjpwYXNz",
        "Bearer",
        "Bearer ",
        f"Bearer  {'A' * 43}",  # Two spaces
        f" Bearer {'A' * 43}",  # Leading space
        f"Bearer {'A' * 43} ",  # Trailing space
        f"Bearer\t{'A' * 43}",  # Tab
        f"Bearer {'A' * 42}",  # Length 42 (too short)
        f"Bearer {'A' * 129}",  # Length 129 (too long)
        f"Bearer {'A' * 42}!",  # Invalid character !
        f"Bearer {'A' * 42}+",  # Invalid character +
        f"Bearer {'A' * 42}=",  # Invalid character =
        f"Bearer {'A' * 42}/",  # Invalid character /
        f"Bearer {'A' * 42}?",  # Invalid character ?
    ],
)
def test_parse_bearer_token_malformed_rejected_401(invalid_header: str) -> None:
    admit = _make_allowed_admit()
    route_cls = build_auth_route_class(admit)
    app = _create_test_app(route_cls)
    client = TestClient(app, client=(VALID_PEER, 50000))

    resp = client.post(
        "/auth/bearer-extract",
        json={"echo": "test"},
        headers={"Authorization": invalid_header},
    )
    assert resp.status_code == 401
    assert resp.json() == {"detail": "Authentication required"}
    assert resp.headers.get("WWW-Authenticate") == "Bearer"
    assert resp.headers.get("Cache-Control") == "no-store"
    assert resp.headers.get("Pragma") == "no-cache"


def test_parse_bearer_token_non_ascii_rejected_401() -> None:
    # Direct ASGI / Request test for raw non-ASCII byte headers that httpx refuses to serialize
    raw_header = f"Bearer {'A' * 42}".encode("ascii") + b"\xd9\xa1"
    req = Request(
        scope={
            "type": "http",
            "headers": [(b"authorization", raw_header)],
        }
    )
    with pytest.raises(HTTPException) as exc_info:
        parse_bearer_token(req)
    assert exc_info.value.status_code == 401
    assert exc_info.value.detail == "Authentication required"
    assert exc_info.value.headers.get("WWW-Authenticate") == "Bearer"
    assert exc_info.value.headers.get("Cache-Control") == "no-store"
    assert exc_info.value.headers.get("Pragma") == "no-cache"


def test_parse_bearer_token_missing_header_rejected_401() -> None:
    admit = _make_allowed_admit()
    route_cls = build_auth_route_class(admit)
    app = _create_test_app(route_cls)
    client = TestClient(app, client=(VALID_PEER, 50000))

    resp = client.post("/auth/bearer-extract", json={"echo": "test"})
    assert resp.status_code == 401
    assert resp.json() == {"detail": "Authentication required"}
    assert resp.headers.get("WWW-Authenticate") == "Bearer"


def test_parse_bearer_token_duplicate_headers_rejected_401() -> None:
    admit = _make_allowed_admit()
    route_cls = build_auth_route_class(admit)
    app = _create_test_app(route_cls)

    token = "A" * 43
    scope = {
        "type": "http",
        "asgi": {"version": "3.0"},
        "http_version": "1.1",
        "method": "POST",
        "scheme": "http",
        "path": "/auth/bearer-extract",
        "raw_path": b"/auth/bearer-extract",
        "query_string": b"",
        "headers": [
            (b"host", b"testserver"),
            (b"content-type", b"application/json"),
            (b"authorization", f"Bearer {token}".encode("ascii")),
            (b"authorization", f"Bearer {token}".encode("ascii")),
        ],
        "client": (VALID_PEER, 50000),
        "server": ("testserver", 80),
    }

    async def receive() -> dict[str, Any]:
        return {"type": "http.request", "body": b'{"echo":"test"}', "more_body": False}

    status, headers, body = asyncio.run(_run_direct_asgi(app, scope, receive))
    assert status == 401
    assert json.loads(body) == {"detail": "Authentication required"}
    assert _get_header(headers, "WWW-Authenticate") == "Bearer"


def test_parse_bearer_token_ignores_forwarded_identity_and_query() -> None:
    admit = _make_allowed_admit()
    route_cls = build_auth_route_class(admit)
    app = _create_test_app(route_cls)
    client = TestClient(app, client=(VALID_PEER, 50000))

    token = "A" * 43
    headers = {
        "X-API-Key": token,
        "Forwarded-User": "admin",
        "X-Forwarded-Identity": token,
    }
    # No Authorization header provided, only alternative headers
    resp = client.post("/auth/bearer-extract", json={"echo": "test"}, headers=headers)
    assert resp.status_code == 401
    assert resp.json() == {"detail": "Authentication required"}


def _review_response_app(*, error=None, response=None):
    app = FastAPI()
    router = APIRouter(route_class=build_auth_route_class(_make_allowed_admit()))

    @router.post("/review")
    async def review_endpoint():
        if error is not None:
            raise error
        return response

    app.include_router(router)
    return app


@pytest.mark.parametrize("status", [401, 503])
def test_review_only_exact_string_details_may_be_compared(status):
    class HostileDetail(str):
        def __eq__(self, other):
            raise RuntimeError("PRIVATE_HTTP_DETAIL_CALLBACK_CANARY")

    error = HTTPException(status_code=status, detail=HostileDetail("unsafe"))
    with TestClient(_review_response_app(error=error), client=(VALID_PEER, 1234)) as client:
        response = client.post("/review")
    assert response.status_code == status
    expected = "Authentication required" if status == 401 else "Authentication unavailable"
    assert response.json() == {"detail": expected}
    assert "PRIVATE_HTTP" not in response.text


@pytest.mark.parametrize("retry", [120, " 120 ", "\u00a0120\u00a0"])
def test_review_retry_header_requires_exact_ascii_decimal_string(retry):
    error = HTTPException(status_code=429, detail=CANARY_SECRET, headers={"Retry-After": retry})
    with TestClient(_review_response_app(error=error), client=(VALID_PEER, 1234)) as client:
        response = client.post("/review")
    assert response.status_code == 429
    assert response.headers["Retry-After"] == "1"
    assert CANARY_SECRET not in response.text


def test_review_retry_header_never_stringifies_arbitrary_number():
    class HostileInt(int):
        def __str__(self):
            raise RuntimeError("PRIVATE_HTTP_HEADER_CALLBACK_CANARY")

    error = HTTPException(status_code=429, detail=CANARY_SECRET, headers={"Retry-After": HostileInt(120)})
    with TestClient(_review_response_app(error=error), client=(VALID_PEER, 1234)) as client:
        response = client.post("/review")
    assert response.status_code == 429
    assert response.headers["Retry-After"] == "1"
    assert CANARY_SECRET not in response.text


def test_review_invalid_exception_mapping_cannot_escape_boundary():
    class BrokenHeaders(dict):
        def items(self):
            raise RuntimeError("PRIVATE_HTTP_MAPPING_CANARY")

    error = HTTPException(status_code=429, detail=CANARY_SECRET, headers=BrokenHeaders({"Retry-After": "120"}))
    with TestClient(_review_response_app(error=error), client=(VALID_PEER, 1234)) as client:
        response = client.post("/review")
    assert response.status_code == 503
    assert response.json() == {"detail": "Authentication unavailable"}
    assert response.headers["Retry-After"] == "1"
    assert "PRIVATE_HTTP" not in response.text


@pytest.mark.parametrize("status, detail", [
    (401, "Authentication required"),
    (429, "Too many authentication requests"),
    (503, "Authentication unavailable"),
])
def test_review_returned_error_responses_cannot_bypass_redaction(status, detail):
    unsafe = Response(
        content=CANARY_SECRET, status_code=status,
        headers={"Set-Cookie": CANARY_SECRET, "WWW-Authenticate": CANARY_SECRET, "Retry-After": CANARY_SECRET},
    )
    with TestClient(_review_response_app(response=unsafe), client=(VALID_PEER, 1234)) as client:
        response = client.post("/review")
    assert response.status_code == status
    assert response.json() == {"detail": detail}
    assert "Set-Cookie" not in response.headers
    assert CANARY_SECRET not in str(response.headers)
    if status == 401:
        assert response.headers["WWW-Authenticate"] == "Bearer"
    else:
        assert "WWW-Authenticate" not in response.headers
        assert response.headers["Retry-After"] == "1"


def test_review_replay_delegates_followup_receive_to_real_connection():
    app = FastAPI()
    router = APIRouter(route_class=build_auth_route_class(_make_allowed_admit()))

    @router.post("/review")
    async def review_endpoint(request: Request, payload: AuthLoginRequest):
        message = await request.receive()
        return {"message_type": message["type"], "username": payload.username}

    app.include_router(router)
    receives = 0

    async def receive():
        nonlocal receives
        receives += 1
        if receives == 1:
            return {"type": "http.request", "body": b'{"username":"alice_01","password":"ValidPassword123!"}', "more_body": False}
        assert receives == 2, "Unexpected extra receive"
        return {"type": "http.disconnect"}

    scope = {"type": "http", "asgi": {"version": "3.0"}, "http_version": "1.1", "method": "POST", "scheme": "http", "path": "/review", "raw_path": b"/review", "query_string": b"", "headers": [(b"content-type", b"application/json")], "client": (VALID_PEER, 1234), "server": ("testserver", 80)}
    status, headers, body = asyncio.run(_run_direct_asgi(app, scope, receive))
    assert status == 200
    assert json.loads(body) == {"message_type": "http.disconnect", "username": "alice_01"}
    assert receives == 2


@pytest.mark.parametrize("status", [200, 429])
def test_review_response_header_access_failure_fails_closed(status):
    class BrokenHeadersResponse(Response):
        @property
        def headers(self):
            raise RuntimeError("PRIVATE_RESPONSE_HEADER_ACCESS_CANARY")

    unsafe = BrokenHeadersResponse(content=CANARY_SECRET, status_code=status)
    with TestClient(_review_response_app(response=unsafe), client=(VALID_PEER, 1234)) as client:
        response = client.post("/review")
    assert response.status_code == 503
    assert response.json() == {"detail": "Authentication unavailable"}
    assert response.headers["Cache-Control"] == "no-store"
    assert response.headers["Retry-After"] == "1"
    assert CANARY_SECRET not in response.text


def test_returned_error_status_default_mappings_and_valid_retry() -> None:
    # 400 returned Response maps to 400 with default request error detail
    resp_400 = Response(
        content=CANARY_SECRET,
        status_code=400,
        headers={"Set-Cookie": CANARY_SECRET, "X-Custom": CANARY_SECRET},
    )
    with TestClient(_review_response_app(response=resp_400), client=(VALID_PEER, 1234)) as client:
        r400 = client.post("/review")
    assert r400.status_code == 400
    assert r400.json() == {"detail": "Invalid authentication request"}
    assert "Set-Cookie" not in r400.headers
    assert "X-Custom" not in r400.headers
    assert CANARY_SECRET not in r400.text

    # 500 returned Response maps to 503 unavailable with Retry-After: 1
    resp_500 = Response(
        content=CANARY_SECRET,
        status_code=500,
        headers={"Set-Cookie": CANARY_SECRET, "X-Custom": CANARY_SECRET},
    )
    with TestClient(_review_response_app(response=resp_500), client=(VALID_PEER, 1234)) as client:
        r500 = client.post("/review")
    assert r500.status_code == 503
    assert r500.json() == {"detail": "Authentication unavailable"}
    assert r500.headers.get("Retry-After") == "1"
    assert "Set-Cookie" not in r500.headers
    assert "X-Custom" not in r500.headers
    assert CANARY_SECRET not in r500.text

    # 429 returned Response with valid Retry-After: 120 preserves Retry-After
    resp_429 = Response(
        content=CANARY_SECRET,
        status_code=429,
        headers={"Retry-After": "120", "Set-Cookie": CANARY_SECRET, "X-Custom": CANARY_SECRET},
    )
    with TestClient(_review_response_app(response=resp_429), client=(VALID_PEER, 1234)) as client:
        r429 = client.post("/review")
    assert r429.status_code == 429
    assert r429.json() == {"detail": "Too many authentication requests"}
    assert r429.headers.get("Retry-After") == "120"
    assert "Set-Cookie" not in r429.headers
    assert "X-Custom" not in r429.headers
    assert CANARY_SECRET not in r429.text


def test_hostile_http_status_subclass_or_equality_cannot_escape() -> None:
    class HostileStatusInt(int):
        def __eq__(self, other: Any) -> bool:
            raise RuntimeError("PRIVATE_HTTP_STATUS_CALLBACK_CANARY")

        def __ge__(self, other: Any) -> bool:
            raise RuntimeError("PRIVATE_HTTP_STATUS_CALLBACK_CANARY")

    class HostileStatusStr(str):
        def __eq__(self, other: Any) -> bool:
            raise RuntimeError("PRIVATE_HTTP_STATUS_CALLBACK_CANARY")

    # Hostile int subclass status on returned Response
    hostile_resp = Response(content="unsafe")
    hostile_resp.status_code = HostileStatusInt(400)
    with TestClient(_review_response_app(response=hostile_resp), client=(VALID_PEER, 1234)) as client:
        resp1 = client.post("/review")
    assert resp1.status_code == 503
    assert resp1.json() == {"detail": "Authentication unavailable"}
    assert resp1.headers.get("Retry-After") == "1"
    assert "PRIVATE_HTTP" not in resp1.text

    # Hostile str subclass status on raised HTTPException
    hostile_exc = HTTPException(status_code=HostileStatusStr("401"), detail="unsafe")  # type: ignore[arg-type]
    with TestClient(_review_response_app(error=hostile_exc), client=(VALID_PEER, 1234)) as client:
        resp2 = client.post("/review")
    assert resp2.status_code == 503
    assert resp2.json() == {"detail": "Authentication unavailable"}
    assert resp2.headers.get("Retry-After") == "1"
    assert "PRIVATE_HTTP" not in resp2.text


def test_positive_admission_before_dependency_body_and_endpoint_ordering() -> None:
    _ORDERING_EVENTS.clear()

    def tracking_admit(peer: str) -> RateLimitDecision:
        _ORDERING_EVENTS.append("admission")
        return RateLimitDecision(allowed=True, retry_after_seconds=0)

    def sample_dependency() -> str:
        _ORDERING_EVENTS.append("dependency")
        return "dep_value"

    app = FastAPI()
    router = APIRouter(route_class=build_auth_route_class(tracking_admit))

    @router.post("/ordered-test")
    async def ordered_endpoint(
        payload: _OrderingPayload,
        dep: str = Depends(sample_dependency),
    ) -> dict[str, str]:
        _ORDERING_EVENTS.append("endpoint")
        return {"status": "ok", "user": payload.user, "dep": dep}

    app.include_router(router)

    with TestClient(app, client=(VALID_PEER, 1234)) as client:
        resp = client.post("/ordered-test", json={"user": "alice"})
    assert resp.status_code == 200
    assert resp.json() == {"status": "ok", "user": "alice", "dep": "dep_value"}
    assert _ORDERING_EVENTS[0] == "admission"
    assert "dependency" in _ORDERING_EVENTS
    assert "body" in _ORDERING_EVENTS
    assert _ORDERING_EVENTS[-1] == "endpoint"

    # When admission is denied, dependency, body validation, and endpoint must not run
    _ORDERING_EVENTS.clear()

    def denied_admit(peer: str) -> RateLimitDecision:
        _ORDERING_EVENTS.append("admission")
        return RateLimitDecision(allowed=False, retry_after_seconds=30)

    app_denied = FastAPI()
    router_denied = APIRouter(route_class=build_auth_route_class(denied_admit))

    @router_denied.post("/ordered-test")
    async def denied_endpoint(
        payload: _OrderingPayload,
        dep: str = Depends(sample_dependency),
    ) -> dict[str, str]:
        _ORDERING_EVENTS.append("endpoint")
        return {"status": "ok"}

    app_denied.include_router(router_denied)

    with TestClient(app_denied, client=(VALID_PEER, 1234)) as client:
        resp_denied = client.post("/ordered-test", json={"user": "alice"})
    assert resp_denied.status_code == 429
    assert _ORDERING_EVENTS == ["admission"]


def test_callback_and_handler_cancellation_propagates() -> None:
    # 1. Admit callback raises CancelledError
    def cancelling_admit(peer: str) -> RateLimitDecision:
        raise asyncio.CancelledError()

    route_cls_1 = build_auth_route_class(cancelling_admit)
    app_1 = _create_test_app(route_cls_1)

    scope_1 = {
        "type": "http",
        "asgi": {"version": "3.0"},
        "http_version": "1.1",
        "method": "POST",
        "scheme": "http",
        "path": "/auth/raw",
        "raw_path": b"/auth/raw",
        "query_string": b"",
        "headers": [(b"host", b"testserver"), (b"content-type", b"application/json")],
        "client": (VALID_PEER, 50000),
        "server": ("testserver", 80),
    }

    async def dummy_receive() -> dict[str, Any]:
        return {"type": "http.request", "body": b'{"echo":"hi"}', "more_body": False}

    with pytest.raises(asyncio.CancelledError):
        asyncio.run(_run_direct_asgi(app_1, scope_1, dummy_receive))

    # 2. Route handler raises CancelledError
    admit_ok = _make_allowed_admit()
    app_2 = FastAPI()
    router_2 = APIRouter(route_class=build_auth_route_class(admit_ok))

    @router_2.post("/cancel-handler")
    async def cancelling_handler() -> None:
        raise asyncio.CancelledError()

    app_2.include_router(router_2, prefix="/auth")

    scope_2 = dict(scope_1)
    scope_2["path"] = "/auth/cancel-handler"
    scope_2["raw_path"] = b"/auth/cancel-handler"

    with pytest.raises(asyncio.CancelledError):
        asyncio.run(_run_direct_asgi(app_2, scope_2, dummy_receive))
