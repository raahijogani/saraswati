from collections.abc import AsyncIterator, Sequence
from contextlib import asynccontextmanager
import json
import os
from pathlib import Path
import tempfile

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from sqlalchemy.orm import Session, sessionmaker

from saraswati_api.agent_job_event_routes import create_agent_job_event_router
from saraswati_api.agent_job_routes import create_agent_job_router
from saraswati_api.artifact_routes import create_artifact_router
from saraswati_api.auth.config import AuthSettings
from saraswati_api.auth.routes import build_auth_dependency, create_auth_router
from saraswati_api.auth.runtime import AuthRuntime, auth_runtime_context
from saraswati_api.auth.service import AuthService, AuthServiceError
from saraswati_api.document_routes import create_document_router
from saraswati_api.document_storage import DocumentStorageService
from saraswati_api.graph_routes import (
    create_graph_neighborhood_router,
    create_graph_read_router,
)
from saraswati_api.learner_routes import create_learner_read_router
from saraswati_api.lesson_plan_routes import create_lesson_plan_read_router
from saraswati_api.lesson_plan_subgraph_routes import (
    create_lesson_plan_subgraph_router,
)
from saraswati_api.planning_job_routes import create_planning_job_router

DEFAULT_ALLOWED_ORIGINS: list[str] = ["http://localhost:5173"]


def parse_allowed_origins(env_val: str | None) -> list[str]:
    """Parse and validate CORS allowed origins from JSON string or return defaults.

    Wildcard origins ('*') are rejected to ensure credentials safety.
    """
    if env_val is None or env_val.strip() == "":
        return list(DEFAULT_ALLOWED_ORIGINS)

    try:
        parsed = json.loads(env_val)
    except json.JSONDecodeError as exc:
        raise ValueError(
            f"Invalid JSON format for SARASWATI_ALLOWED_ORIGINS: {exc.msg}"
        ) from exc

    if not isinstance(parsed, list) or not all(isinstance(item, str) for item in parsed):
        raise ValueError(
            "SARASWATI_ALLOWED_ORIGINS must be a JSON array of origin strings"
        )

    if "*" in parsed:
        raise ValueError(
            "Wildcard origin '*' is not allowed when credentials support is enabled"
        )

    return parsed


def create_app(
    allowed_origins: Sequence[str] | None = None,
    *,
    auth_session_factory: sessionmaker[Session] | None = None,
    auth_settings: AuthSettings | None = None,
    document_storage_service: DocumentStorageService | None = None,
) -> FastAPI:
    """Application factory initializing FastAPI with configured CORS and routes."""
    if allowed_origins is None:
        origins = parse_allowed_origins(os.getenv("SARASWATI_ALLOWED_ORIGINS"))
    else:
        origins = list(allowed_origins)
        if "*" in origins:
            raise ValueError(
                "Wildcard origin '*' is not allowed when credentials support is enabled"
            )

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        async with auth_runtime_context(
            session_factory=auth_session_factory,
            settings=auth_settings,
        ) as runtime:
            app.state.auth_runtime = runtime
            try:
                yield
            finally:
                app.state.auth_runtime = None

    application = FastAPI(
        title="Saraswati API",
        version="0.1.0",
        lifespan=lifespan,
    )

    application.state.auth_runtime = None

    application.add_middleware(
        CORSMiddleware,
        allow_origins=origins,
        allow_credentials=True,
        allow_methods=["*"],
        allow_headers=["*"],
    )

    def get_runtime() -> AuthRuntime:
        runtime = getattr(application.state, "auth_runtime", None)
        if not isinstance(runtime, AuthRuntime):
            raise AuthServiceError("unavailable")
        return runtime

    def get_service() -> AuthService:
        return get_runtime().service

    def get_session_factory() -> sessionmaker[Session]:
        return get_runtime().session_factory

    application.include_router(
        create_auth_router(
            get_service=get_service,
            get_session_factory=get_session_factory,
        )
    )
    application.state.auth_principal_dependency = build_auth_dependency(get_service)
    application.include_router(
        create_graph_read_router(
            require_principal=application.state.auth_principal_dependency,
            get_session_factory=get_session_factory,
        )
    )
    application.include_router(
        create_graph_neighborhood_router(
            require_principal=application.state.auth_principal_dependency,
            get_session_factory=get_session_factory,
        )
    )
    application.include_router(
        create_learner_read_router(
            require_principal=application.state.auth_principal_dependency,
            get_session_factory=get_session_factory,
        )
    )
    application.include_router(
        create_lesson_plan_read_router(
            require_principal=application.state.auth_principal_dependency,
            get_session_factory=get_session_factory,
        )
    )
    application.include_router(
        create_lesson_plan_subgraph_router(
            require_principal=application.state.auth_principal_dependency,
            get_session_factory=get_session_factory,
        )
    )
    _storage_service: DocumentStorageService | None = document_storage_service

    def get_storage_service() -> DocumentStorageService:
        nonlocal _storage_service
        if _storage_service is None:
            root_env = os.getenv("SARASWATI_DOCUMENT_STORAGE_ROOT")
            if root_env and root_env.strip():
                storage_root = Path(root_env.strip())
            else:
                storage_root = Path(tempfile.gettempdir()) / "saraswati_document_storage"
            _storage_service = DocumentStorageService(storage_root)
        return _storage_service

    application.include_router(
        create_agent_job_router(
            require_principal=application.state.auth_principal_dependency,
            get_session_factory=get_session_factory,
        )
    )
    application.include_router(
        create_agent_job_event_router(
            require_principal=application.state.auth_principal_dependency,
            get_session_factory=get_session_factory,
        )
    )
    application.include_router(
        create_planning_job_router(
            require_principal=application.state.auth_principal_dependency,
            get_session_factory=get_session_factory,
        )
    )
    application.include_router(
        create_document_router(
            require_principal=application.state.auth_principal_dependency,
            get_session_factory=get_session_factory,
            get_storage_service=get_storage_service,
        )
    )
    application.include_router(
        create_artifact_router(
            require_principal=application.state.auth_principal_dependency,
            get_session_factory=get_session_factory,
        )
    )

    @application.get("/health")
    async def health() -> dict[str, str]:
        return {"status": "ok"}

    return application


app = create_app()
