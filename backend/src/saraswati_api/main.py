from collections.abc import AsyncIterator, Sequence
from contextlib import asynccontextmanager
import json
import os
from pathlib import Path
import tempfile

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from sqlalchemy.orm import Session, sessionmaker

from saraswati_api.ai.client import ChatCompletionClient
from saraswati_api.ai.config import load_chat_config_from_env
from saraswati_api.agent_job_event_routes import create_agent_job_event_router
from saraswati_api.agent_job_routes import create_agent_job_router
from saraswati_api.artifact_routes import create_artifact_router
from saraswati_api.artifact_spec_service import ProviderArtifactSpecService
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
from saraswati_api.manim_renderer import ManimRenderer
from saraswati_api.planning_job_routes import create_planning_job_router
from saraswati_api.planning_job_runner import (
    LocalDeterministicPlanningExecutor,
    PlanningExecutor,
    ProviderPlanningService,
)
from saraswati_api.teaching_session_routes import (
    TeachingClient,
    create_teaching_session_router,
)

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
    enable_local_planning_executor: bool | None = None,
    local_planning_executor: PlanningExecutor | None = None,
    enable_ai_planning_executor: bool | None = None,
    provider_planning_service: ProviderPlanningService | None = None,
    enable_ai_teaching_executor: bool | None = None,
    teaching_client: TeachingClient | None = None,
    enable_ai_artifact_executor: bool | None = None,
    artifact_spec_service: ProviderArtifactSpecService | None = None,
) -> FastAPI:
    """Application factory initializing FastAPI with configured CORS and routes."""
    if enable_local_planning_executor is None:
        local_executor_setting = os.getenv(
            "SARASWATI_ENABLE_LOCAL_PLANNING_EXECUTOR", "0"
        )
        if local_executor_setting not in ("0", "1"):
            raise ValueError(
                "SARASWATI_ENABLE_LOCAL_PLANNING_EXECUTOR must be 0 or 1"
            )
        local_executor_enabled = local_executor_setting == "1"
    elif type(enable_local_planning_executor) is bool:
        local_executor_enabled = enable_local_planning_executor
    else:
        raise ValueError("enable_local_planning_executor must be a bool")
    configured_local_executor: PlanningExecutor | None = None
    if local_executor_enabled:
        configured_local_executor = (
            local_planning_executor
            if local_planning_executor is not None
            else LocalDeterministicPlanningExecutor()
        )
    if enable_ai_planning_executor is None:
        ai_executor_setting = os.getenv("SARASWATI_ENABLE_AI_PLANNING_EXECUTOR", "0")
        if ai_executor_setting not in ("0", "1"):
            raise ValueError(
                "SARASWATI_ENABLE_AI_PLANNING_EXECUTOR must be 0 or 1"
            )
        ai_executor_enabled = ai_executor_setting == "1"
    elif type(enable_ai_planning_executor) is bool:
        ai_executor_enabled = enable_ai_planning_executor
    else:
        raise ValueError("enable_ai_planning_executor must be a bool")
    if local_executor_enabled and ai_executor_enabled:
        raise ValueError("Only one planning executor may be enabled")
    if ai_executor_enabled:
        configured_provider_service = (
            provider_planning_service
            if provider_planning_service is not None
            else ProviderPlanningService(
                ChatCompletionClient(load_chat_config_from_env())
            )
        )
    elif provider_planning_service is not None:
        raise ValueError("Provider planning service requires AI planning to be enabled")
    else:
        configured_provider_service = None

    if enable_ai_teaching_executor is None:
        teaching_setting = os.getenv("SARASWATI_ENABLE_AI_TEACHING_EXECUTOR", "0")
        if teaching_setting not in ("0", "1"):
            raise ValueError(
                "SARASWATI_ENABLE_AI_TEACHING_EXECUTOR must be 0 or 1"
            )
        teaching_enabled = teaching_setting == "1"
    elif type(enable_ai_teaching_executor) is bool:
        teaching_enabled = enable_ai_teaching_executor
    else:
        raise ValueError("enable_ai_teaching_executor must be a bool")
    if teaching_enabled and not ai_executor_enabled:
        raise ValueError("AI teaching requires AI planning to be enabled")
    owned_teaching_client: ChatCompletionClient | None = None
    configured_teaching_client: TeachingClient | None = teaching_client
    if teaching_enabled and configured_teaching_client is None:
        owned_teaching_client = ChatCompletionClient(load_chat_config_from_env())
        configured_teaching_client = owned_teaching_client

    if enable_ai_artifact_executor is None:
        artifact_setting = os.getenv("SARASWATI_ENABLE_AI_ARTIFACT_EXECUTOR", "0")
        if artifact_setting not in ("0", "1"):
            raise ValueError("SARASWATI_ENABLE_AI_ARTIFACT_EXECUTOR must be 0 or 1")
        artifact_enabled = artifact_setting == "1"
    elif type(enable_ai_artifact_executor) is bool:
        artifact_enabled = enable_ai_artifact_executor
    else:
        raise ValueError("enable_ai_artifact_executor must be a bool")
    if artifact_spec_service is not None and not artifact_enabled:
        raise ValueError("Artifact specification service requires AI artifact generation")
    if artifact_enabled and not teaching_enabled:
        raise ValueError("AI artifact generation requires AI teaching to be enabled")
    owned_artifact_client: ChatCompletionClient | None = None
    configured_artifact_service = artifact_spec_service
    if artifact_enabled and configured_artifact_service is None:
        artifact_client = configured_teaching_client
        if artifact_client is None:
            owned_artifact_client = ChatCompletionClient(load_chat_config_from_env())
            artifact_client = owned_artifact_client
        manim_executable = os.getenv("SARASWATI_MANIM_EXECUTABLE")
        renderer = (
            ManimRenderer(manim_executable)
            if manim_executable is not None and manim_executable.strip()
            else None
        )
        configured_artifact_service = ProviderArtifactSpecService(
            artifact_client,
            renderer=renderer,
        )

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
                if configured_provider_service is not None:
                    await configured_provider_service.aclose()
                if owned_teaching_client is not None:
                    await owned_teaching_client.aclose()
                if owned_artifact_client is not None:
                    await owned_artifact_client.aclose()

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
            local_executor=configured_local_executor,
            provider_planning_service=configured_provider_service,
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
    application.include_router(
        create_teaching_session_router(
            require_principal=application.state.auth_principal_dependency,
            get_session_factory=get_session_factory,
            chat_client=configured_teaching_client,
            artifact_spec_service=configured_artifact_service,
            enable_ai_artifact_executor=artifact_enabled,
        )
    )

    @application.get("/health")
    async def health() -> dict[str, str]:
        return {"status": "ok"}

    return application


app = create_app()
