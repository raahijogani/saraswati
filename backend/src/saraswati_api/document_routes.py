"""Versioned owner-scoped router for uploaded document metadata and private content."""

from __future__ import annotations

import asyncio
from collections.abc import Callable, Coroutine
from datetime import datetime
import re
from typing import Any, Final, Literal
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Request, Response
from fastapi.exceptions import RequestValidationError
from fastapi.routing import APIRoute
from pydantic import BaseModel, ConfigDict
from sqlalchemy.orm import Session, sessionmaker
from starlette.responses import JSONResponse

from saraswati_api.auth.schemas import AuthPrincipalResponse
from saraswati_api.document_media_type import DocumentMediaTypeError
from saraswati_api.document_names import (
    DocumentDisplayNameError,
    validate_document_display_name,
)
from saraswati_api.document_storage import (
    MAX_DOCUMENT_UPLOAD_BYTES,
    DocumentStorageError,
    DocumentStorageNotFoundError,
    DocumentStorageReceipt,
    DocumentStorageService,
    DocumentStorageTooLargeError,
    DocumentStorageValidationError,
)
from saraswati_api.document_upload_admission import (
    DocumentUploadDeclarationError,
    admit_document_upload,
)
from saraswati_api.document_upload_stream import UploadStreamTooLargeError
from saraswati_api.graph_cursors import (
    GraphCursorError,
    decode_graph_cursor,
    encode_graph_cursor,
)
from saraswati_db.document_repository import (
    DEFAULT_LIST_LIMIT,
    DocumentDuplicateNameError,
    DocumentNotFoundError,
    DocumentRepository,
    DocumentSnapshot,
    DocumentValidationError,
)

_INVALID_REQUEST_MESSAGE: Final[str] = "Invalid document request"
_AUTH_REQUIRED_MESSAGE: Final[str] = "Authentication required"
_AUTH_UNAVAILABLE_MESSAGE: Final[str] = "Authentication unavailable"
_NOT_FOUND_MESSAGE: Final[str] = "Document not found"
_DUPLICATE_NAME_MESSAGE: Final[str] = "Document already exists"
_UNAVAILABLE_MESSAGE: Final[str] = "Document unavailable"
_CONFIG_ERROR_MESSAGE: Final[str] = "Invalid document router configuration"

_NO_CACHE: Final[dict[str, str]] = {
    "Cache-Control": "no-store",
    "Pragma": "no-cache",
}

_LIMIT_RE: Final[re.Pattern[str]] = re.compile(r"^[1-9][0-9]{0,2}\Z", re.ASCII)

DOCUMENT_ERROR_DETAIL = Literal[
    "Invalid document request",
    "Authentication required",
    "Authentication unavailable",
    "Document not found",
    "Document already exists",
    "Document unavailable",
]

__all__ = [
    "DOCUMENT_ERROR_DETAIL",
    "DocumentErrorResponse",
    "DocumentMetadataResponse",
    "DocumentPageResponse",
    "DocumentRoute",
    "create_document_router",
]


class DocumentErrorResponse(BaseModel):
    """Structured error response for document endpoints."""

    model_config = ConfigDict(
        strict=True,
        frozen=True,
        extra="forbid",
        hide_input_in_errors=True,
    )

    detail: DOCUMENT_ERROR_DETAIL


class DocumentMetadataResponse(BaseModel):
    """Safe public projection of document metadata."""

    model_config = ConfigDict(
        strict=True,
        frozen=True,
        extra="forbid",
        hide_input_in_errors=True,
    )

    id: UUID
    display_name: str
    media_type: str
    byte_size: int
    sha256_digest: str
    created_at: datetime
    updated_at: datetime


class DocumentPageResponse(BaseModel):
    """Paginated collection of document metadata projections."""

    model_config = ConfigDict(
        strict=True,
        frozen=True,
        extra="forbid",
        hide_input_in_errors=True,
    )

    items: tuple[DocumentMetadataResponse, ...]
    next_cursor: str | None = None


def _to_projection(snapshot: DocumentSnapshot) -> DocumentMetadataResponse:
    """Project a repository snapshot into a strict public response model."""
    return DocumentMetadataResponse(
        id=snapshot.id,
        display_name=snapshot.display_name,
        media_type=snapshot.media_type,
        byte_size=snapshot.byte_size,
        sha256_digest=snapshot.sha256_digest,
        created_at=snapshot.created_at,
        updated_at=snapshot.updated_at,
    )


def _safe_content_disposition(display_name: str, media_type: str) -> str:
    """Generate safe attachment Content-Disposition header value without active content risk."""
    clean_ascii = re.sub(r"[^a-zA-Z0-9._-]", "_", display_name).strip("._")
    if not clean_ascii:
        ext = ".pdf" if media_type == "application/pdf" else ".txt"
        clean_ascii = f"document{ext}"
    return f'attachment; filename="{clean_ascii}"'


def _parse_document_id_param(raw_id: str) -> UUID:
    """Validate 36-character canonical lowercase hyphenated UUID document_id path parameter."""
    if not isinstance(raw_id, str) or len(raw_id) != 36:
        raise HTTPException(status_code=400, detail=_INVALID_REQUEST_MESSAGE, headers=_NO_CACHE)
    try:
        parsed = UUID(raw_id)
    except Exception:
        raise HTTPException(status_code=400, detail=_INVALID_REQUEST_MESSAGE, headers=_NO_CACHE) from None
    if str(parsed) != raw_id.lower():
        raise HTTPException(status_code=400, detail=_INVALID_REQUEST_MESSAGE, headers=_NO_CACHE)
    return parsed


class DocumentRoute(APIRoute):
    """Route handler wrapping endpoints with strict error sanitation and headers."""

    def get_route_handler(self) -> Callable[[Request], Coroutine[Any, Any, Response]]:
        original_handler = super().get_route_handler()

        async def custom_handler(request: Request) -> Response:
            try:
                response: Response = await original_handler(request)
                for header, value in _NO_CACHE.items():
                    response.headers[header] = value
                return response
            except RequestValidationError:
                return JSONResponse(
                    status_code=400,
                    content={"detail": _INVALID_REQUEST_MESSAGE},
                    headers=_NO_CACHE,
                )
            except HTTPException as exc:
                headers = dict(_NO_CACHE)
                if exc.headers:
                    headers.update(exc.headers)
                detail = exc.detail
                if detail not in (
                    _INVALID_REQUEST_MESSAGE,
                    _AUTH_REQUIRED_MESSAGE,
                    _AUTH_UNAVAILABLE_MESSAGE,
                    _NOT_FOUND_MESSAGE,
                    _DUPLICATE_NAME_MESSAGE,
                    _UNAVAILABLE_MESSAGE,
                ):
                    detail = _INVALID_REQUEST_MESSAGE if exc.status_code == 400 else _UNAVAILABLE_MESSAGE
                return JSONResponse(
                    status_code=exc.status_code,
                    content={"detail": detail},
                    headers=headers,
                )
            except asyncio.CancelledError:
                raise
            except Exception:
                return JSONResponse(
                    status_code=503,
                    content={"detail": _UNAVAILABLE_MESSAGE},
                    headers=_NO_CACHE,
                )

        return custom_handler


_ERROR_RESPONSES: Final[dict[int | str, dict[str, type[BaseModel]]]] = {
    400: {"model": DocumentErrorResponse},
    401: {"model": DocumentErrorResponse},
    404: {"model": DocumentErrorResponse},
    409: {"model": DocumentErrorResponse},
    503: {"model": DocumentErrorResponse},
    "default": {"model": DocumentErrorResponse},
}


def create_document_router(
    *,
    require_principal: Callable[[Request], AuthPrincipalResponse],
    get_session_factory: Callable[[], sessionmaker[Session]],
    get_storage_service: Callable[[], DocumentStorageService] | DocumentStorageService,
) -> APIRouter:
    """Create document upload, download, metadata, and deletion router."""
    if not callable(require_principal) or not callable(get_session_factory):
        raise ValueError(_CONFIG_ERROR_MESSAGE) from None
    if not callable(get_storage_service) and not isinstance(get_storage_service, DocumentStorageService):
        raise ValueError(_CONFIG_ERROR_MESSAGE) from None

    def _resolve_storage() -> DocumentStorageService:
        try:
            if callable(get_storage_service):
                service = get_storage_service()
            else:
                service = get_storage_service
            if not isinstance(service, DocumentStorageService):
                raise HTTPException(status_code=503, detail=_UNAVAILABLE_MESSAGE, headers=_NO_CACHE)
            return service
        except HTTPException:
            raise
        except Exception:
            raise HTTPException(status_code=503, detail=_UNAVAILABLE_MESSAGE, headers=_NO_CACHE) from None

    router = APIRouter(
        prefix="/api/v1/documents",
        tags=["documents"],
        route_class=DocumentRoute,
        responses=_ERROR_RESPONSES,
    )

    @router.post(
        "",
        status_code=201,
        response_model=DocumentMetadataResponse,
        openapi_extra={
            "parameters": [
                {
                    "name": "display_name",
                    "in": "query",
                    "required": True,
                    "schema": {
                        "type": "string",
                        "maxLength": 255,
                    },
                    "description": "Canonical document display name (1 to 255 code points/bytes).",
                }
            ],
            "requestBody": {
                "required": True,
                "content": {
                    "application/octet-stream": {
                        "schema": {
                            "type": "string",
                            "format": "binary",
                        }
                    }
                },
                "description": "Document raw bytes (max 1MiB).",
            },
        },
    )
    async def upload_document(
        request: Request,
        response: Response,
        principal: AuthPrincipalResponse = Depends(require_principal),
    ) -> DocumentMetadataResponse:
        raw_query = request.scope.get("query_string", b"")
        if isinstance(raw_query, (bytes, bytearray)):
            if len(raw_query) > 1024:
                raise HTTPException(status_code=400, detail=_INVALID_REQUEST_MESSAGE, headers=_NO_CACHE)
        elif isinstance(raw_query, str):
            if len(raw_query.encode("latin1", "replace")) > 1024:
                raise HTTPException(status_code=400, detail=_INVALID_REQUEST_MESSAGE, headers=_NO_CACHE)

        seen_keys: set[str] = set()
        raw_name: str | None = None
        for key, val in request.query_params.multi_items():
            if key != "display_name":
                raise HTTPException(status_code=400, detail=_INVALID_REQUEST_MESSAGE, headers=_NO_CACHE)
            if key in seen_keys:
                raise HTTPException(status_code=400, detail=_INVALID_REQUEST_MESSAGE, headers=_NO_CACHE)
            seen_keys.add(key)
            raw_name = val

        if raw_name is None:
            raise HTTPException(status_code=400, detail=_INVALID_REQUEST_MESSAGE, headers=_NO_CACHE)

        try:
            valid_display_name = validate_document_display_name(raw_name)
        except DocumentDisplayNameError:
            raise HTTPException(status_code=400, detail=_INVALID_REQUEST_MESSAGE, headers=_NO_CACHE) from None

        raw_headers = request.scope.get("headers", [])
        content_types = tuple(v for k, v in raw_headers if k.lower() == b"content-type")
        content_lengths = tuple(v for k, v in raw_headers if k.lower() == b"content-length")

        if len(content_lengths) != 1 or len(content_types) != 1:
            raise HTTPException(status_code=400, detail=_INVALID_REQUEST_MESSAGE, headers=_NO_CACHE)

        try:
            declaration = admit_document_upload(
                content_types=content_types,
                content_lengths=content_lengths,
                max_bytes=MAX_DOCUMENT_UPLOAD_BYTES,
            )
        except (DocumentUploadDeclarationError, DocumentMediaTypeError, UploadStreamTooLargeError, ValueError):
            raise HTTPException(status_code=400, detail=_INVALID_REQUEST_MESSAGE, headers=_NO_CACHE) from None

        if declaration.content_length is None or declaration.content_length < 1:
            raise HTTPException(status_code=400, detail=_INVALID_REQUEST_MESSAGE, headers=_NO_CACHE)

        storage = _resolve_storage()
        receipt: DocumentStorageReceipt | None = None
        try:
            receipt = await storage.publish_stream(
                owner_id=principal.user_id,
                chunks=request.stream(),
                expected_bytes=declaration.content_length,
            )
        except (DocumentStorageValidationError, DocumentStorageTooLargeError, UploadStreamTooLargeError):
            raise HTTPException(status_code=400, detail=_INVALID_REQUEST_MESSAGE, headers=_NO_CACHE) from None
        except DocumentStorageError:
            raise HTTPException(status_code=503, detail=_UNAVAILABLE_MESSAGE, headers=_NO_CACHE) from None
        except asyncio.CancelledError:
            raise
        except Exception:
            raise HTTPException(status_code=503, detail=_UNAVAILABLE_MESSAGE, headers=_NO_CACHE) from None

        factory = get_session_factory()
        session = factory()
        try:
            repo = DocumentRepository(session, owner_id=principal.user_id)
            snapshot = repo.create(
                display_name=valid_display_name,
                media_type=declaration.media_type,
                byte_size=receipt.byte_count,
                sha256_digest=receipt.sha256_hex,
                storage_key=receipt.storage_key,
            )
            session.commit()
            return _to_projection(snapshot)
        except DocumentDuplicateNameError:
            session.rollback()
            try:
                storage.delete(principal.user_id, receipt.storage_key, missing_ok=True)
            except Exception:
                pass
            raise HTTPException(status_code=409, detail=_DUPLICATE_NAME_MESSAGE, headers=_NO_CACHE) from None
        except DocumentValidationError:
            session.rollback()
            try:
                storage.delete(principal.user_id, receipt.storage_key, missing_ok=True)
            except Exception:
                pass
            raise HTTPException(status_code=400, detail=_INVALID_REQUEST_MESSAGE, headers=_NO_CACHE) from None
        except HTTPException:
            session.rollback()
            try:
                storage.delete(principal.user_id, receipt.storage_key, missing_ok=True)
            except Exception:
                pass
            raise
        except asyncio.CancelledError:
            session.rollback()
            try:
                storage.delete(principal.user_id, receipt.storage_key, missing_ok=True)
            except Exception:
                pass
            raise
        except Exception:
            session.rollback()
            try:
                storage.delete(principal.user_id, receipt.storage_key, missing_ok=True)
            except Exception:
                pass
            raise HTTPException(status_code=503, detail=_UNAVAILABLE_MESSAGE, headers=_NO_CACHE) from None
        finally:
            session.close()

    @router.get(
        "",
        response_model=DocumentPageResponse,
        openapi_extra={
            "parameters": [
                {
                    "name": "limit",
                    "in": "query",
                    "required": False,
                    "schema": {
                        "type": "integer",
                        "minimum": 1,
                        "maximum": 500,
                        "default": 50,
                    },
                    "description": "Maximum number of document projections to return (1 to 500).",
                },
                {
                    "name": "cursor",
                    "in": "query",
                    "required": False,
                    "schema": {
                        "type": "string",
                    },
                    "description": "Opaque pagination cursor from a previous page.",
                },
                {
                    "name": "after_id",
                    "in": "query",
                    "required": False,
                    "schema": {
                        "type": "string",
                    },
                    "description": "Optional UUID cursor boundary.",
                },
            ]
        },
    )
    def list_documents(
        request: Request,
        response: Response,
        principal: AuthPrincipalResponse = Depends(require_principal),
    ) -> DocumentPageResponse:
        raw_query = request.scope.get("query_string", b"")
        if isinstance(raw_query, (bytes, bytearray)):
            if len(raw_query) > 256:
                raise HTTPException(status_code=400, detail=_INVALID_REQUEST_MESSAGE, headers=_NO_CACHE)
        elif isinstance(raw_query, str):
            if len(raw_query.encode("latin1", "replace")) > 256:
                raise HTTPException(status_code=400, detail=_INVALID_REQUEST_MESSAGE, headers=_NO_CACHE)

        seen_keys: set[str] = set()
        raw_limit: str | None = None
        raw_cursor: str | None = None

        for key, val in request.query_params.multi_items():
            if key not in ("limit", "cursor", "after_id"):
                raise HTTPException(status_code=400, detail=_INVALID_REQUEST_MESSAGE, headers=_NO_CACHE)
            if key in seen_keys:
                raise HTTPException(status_code=400, detail=_INVALID_REQUEST_MESSAGE, headers=_NO_CACHE)
            seen_keys.add(key)
            if key == "limit":
                raw_limit = val
            elif key in ("cursor", "after_id"):
                raw_cursor = val

        if "cursor" in seen_keys and "after_id" in seen_keys:
            raise HTTPException(status_code=400, detail=_INVALID_REQUEST_MESSAGE, headers=_NO_CACHE)

        if raw_query and not seen_keys:
            raise HTTPException(status_code=400, detail=_INVALID_REQUEST_MESSAGE, headers=_NO_CACHE)

        limit = DEFAULT_LIST_LIMIT
        if raw_limit is not None:
            if not _LIMIT_RE.fullmatch(raw_limit):
                raise HTTPException(status_code=400, detail=_INVALID_REQUEST_MESSAGE, headers=_NO_CACHE)
            limit = int(raw_limit)
            if not 1 <= limit <= 500:
                raise HTTPException(status_code=400, detail=_INVALID_REQUEST_MESSAGE, headers=_NO_CACHE)

        after_id: UUID | None = None
        if raw_cursor is not None:
            if not raw_cursor:
                raise HTTPException(status_code=400, detail=_INVALID_REQUEST_MESSAGE, headers=_NO_CACHE)
            if raw_cursor.startswith("v1."):
                try:
                    after_id = decode_graph_cursor(raw_cursor)
                except GraphCursorError:
                    raise HTTPException(status_code=400, detail=_INVALID_REQUEST_MESSAGE, headers=_NO_CACHE) from None
            else:
                try:
                    parsed_uuid = UUID(raw_cursor)
                    if str(parsed_uuid) != raw_cursor.lower():
                        raise HTTPException(status_code=400, detail=_INVALID_REQUEST_MESSAGE, headers=_NO_CACHE)
                    after_id = parsed_uuid
                except Exception:
                    raise HTTPException(status_code=400, detail=_INVALID_REQUEST_MESSAGE, headers=_NO_CACHE) from None

        try:
            factory = get_session_factory()
            with factory() as session:
                repo = DocumentRepository(session, owner_id=principal.user_id)
                if limit < 500:
                    fetch_limit = limit + 1
                    snapshots = repo.list(limit=fetch_limit, after_id=after_id)
                    if len(snapshots) > limit:
                        items_snaps = snapshots[:limit]
                        next_cursor = encode_graph_cursor(items_snaps[-1].id)
                    else:
                        items_snaps = snapshots
                        next_cursor = None
                else:
                    snapshots = repo.list(limit=limit, after_id=after_id)
                    items_snaps = snapshots
                    if len(snapshots) == 500:
                        more = repo.list(limit=1, after_id=snapshots[-1].id)
                        next_cursor = encode_graph_cursor(snapshots[-1].id) if more else None
                    else:
                        next_cursor = None
                items = tuple(_to_projection(s) for s in items_snaps)
                return DocumentPageResponse(items=items, next_cursor=next_cursor)
        except HTTPException:
            raise
        except Exception:
            raise HTTPException(status_code=503, detail=_UNAVAILABLE_MESSAGE, headers=_NO_CACHE) from None

    @router.get(
        "/{document_id}",
        response_model=DocumentMetadataResponse,
        openapi_extra={
            "parameters": [
                {
                    "name": "document_id",
                    "in": "path",
                    "required": True,
                    "schema": {
                        "type": "string",
                    },
                    "description": "Canonical 36-character lowercase hyphenated UUID document identifier.",
                }
            ]
        },
    )
    def get_document(
        document_id: str,
        request: Request,
        response: Response,
        principal: AuthPrincipalResponse = Depends(require_principal),
    ) -> DocumentMetadataResponse:
        raw_query = request.scope.get("query_string", b"")
        if raw_query or len(request.query_params) > 0:
            raise HTTPException(status_code=400, detail=_INVALID_REQUEST_MESSAGE, headers=_NO_CACHE)

        parsed_id = _parse_document_id_param(document_id)

        try:
            factory = get_session_factory()
            with factory() as session:
                repo = DocumentRepository(session, owner_id=principal.user_id)
                try:
                    snapshot = repo.get(parsed_id)
                except DocumentNotFoundError:
                    raise HTTPException(status_code=404, detail=_NOT_FOUND_MESSAGE, headers=_NO_CACHE) from None
                return _to_projection(snapshot)
        except HTTPException:
            raise
        except Exception:
            raise HTTPException(status_code=503, detail=_UNAVAILABLE_MESSAGE, headers=_NO_CACHE) from None

    @router.get(
        "/{document_id}/content",
        openapi_extra={
            "parameters": [
                {
                    "name": "document_id",
                    "in": "path",
                    "required": True,
                    "schema": {
                        "type": "string",
                    },
                    "description": "Canonical 36-character lowercase hyphenated UUID document identifier.",
                }
            ],
            "responses": {
                "200": {
                    "description": "Document binary content",
                    "content": {
                        "application/octet-stream": {
                            "schema": {
                                "type": "string",
                                "format": "binary",
                            }
                        }
                    },
                }
            },
        },
    )
    def get_document_content(
        document_id: str,
        request: Request,
        response: Response,
        principal: AuthPrincipalResponse = Depends(require_principal),
    ) -> Response:
        raw_query = request.scope.get("query_string", b"")
        if raw_query or len(request.query_params) > 0:
            raise HTTPException(status_code=400, detail=_INVALID_REQUEST_MESSAGE, headers=_NO_CACHE)

        parsed_id = _parse_document_id_param(document_id)

        try:
            factory = get_session_factory()
            with factory() as session:
                repo = DocumentRepository(session, owner_id=principal.user_id)
                try:
                    snapshot = repo.get(parsed_id)
                except DocumentNotFoundError:
                    raise HTTPException(status_code=404, detail=_NOT_FOUND_MESSAGE, headers=_NO_CACHE) from None
        except HTTPException:
            raise
        except Exception:
            raise HTTPException(status_code=503, detail=_UNAVAILABLE_MESSAGE, headers=_NO_CACHE) from None

        storage = _resolve_storage()
        try:
            content_bytes = storage.read(principal.user_id, snapshot.storage_key, max_bytes=snapshot.byte_size)
        except DocumentStorageNotFoundError:
            raise HTTPException(status_code=404, detail=_NOT_FOUND_MESSAGE, headers=_NO_CACHE) from None
        except DocumentStorageError:
            raise HTTPException(status_code=503, detail=_UNAVAILABLE_MESSAGE, headers=_NO_CACHE) from None
        except Exception:
            raise HTTPException(status_code=503, detail=_UNAVAILABLE_MESSAGE, headers=_NO_CACHE) from None

        disposition = _safe_content_disposition(snapshot.display_name, snapshot.media_type)
        return Response(
            content=content_bytes,
            media_type=snapshot.media_type,
            headers={
                "Content-Type": snapshot.media_type,
                "Content-Length": str(len(content_bytes)),
                "Content-Disposition": disposition,
                "Cache-Control": "no-store",
                "Pragma": "no-cache",
                "X-Content-Type-Options": "nosniff",
            },
        )

    @router.delete(
        "/{document_id}",
        status_code=204,
        openapi_extra={
            "parameters": [
                {
                    "name": "document_id",
                    "in": "path",
                    "required": True,
                    "schema": {
                        "type": "string",
                    },
                    "description": "Canonical 36-character lowercase hyphenated UUID document identifier.",
                }
            ],
            "responses": {
                "204": {
                    "description": "Document successfully deleted",
                }
            },
        },
    )
    def delete_document(
        document_id: str,
        request: Request,
        response: Response,
        principal: AuthPrincipalResponse = Depends(require_principal),
    ) -> Response:
        raw_query = request.scope.get("query_string", b"")
        if raw_query or len(request.query_params) > 0:
            raise HTTPException(status_code=400, detail=_INVALID_REQUEST_MESSAGE, headers=_NO_CACHE)

        parsed_id = _parse_document_id_param(document_id)
        storage = _resolve_storage()

        factory = get_session_factory()
        session = factory()
        try:
            repo = DocumentRepository(session, owner_id=principal.user_id)
            try:
                snapshot = repo.get(parsed_id)
            except DocumentNotFoundError:
                raise HTTPException(status_code=404, detail=_NOT_FOUND_MESSAGE, headers=_NO_CACHE) from None

            repo.delete(parsed_id)

            try:
                storage.delete(principal.user_id, snapshot.storage_key, missing_ok=True)
            except DocumentStorageError:
                session.rollback()
                raise HTTPException(status_code=503, detail=_UNAVAILABLE_MESSAGE, headers=_NO_CACHE) from None
            except Exception:
                session.rollback()
                raise HTTPException(status_code=503, detail=_UNAVAILABLE_MESSAGE, headers=_NO_CACHE) from None

            session.commit()
            return Response(status_code=204, headers=_NO_CACHE)
        except DocumentNotFoundError:
            session.rollback()
            raise HTTPException(status_code=404, detail=_NOT_FOUND_MESSAGE, headers=_NO_CACHE) from None
        except HTTPException:
            session.rollback()
            raise
        except Exception:
            session.rollback()
            raise HTTPException(status_code=503, detail=_UNAVAILABLE_MESSAGE, headers=_NO_CACHE) from None
        finally:
            session.close()

    return router
