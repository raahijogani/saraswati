"""HTTP integration tests for the owner-scoped teaching-session vertical slice."""

from __future__ import annotations

from contextlib import contextmanager
from datetime import datetime, timezone
import json
from types import SimpleNamespace
from typing import Any
from uuid import UUID, uuid4

from fastapi import FastAPI, HTTPException, Request
from fastapi.testclient import TestClient
import pytest
from sqlalchemy import delete, inspect
from sqlalchemy.orm import Session, sessionmaker

import saraswati_api.teaching_session_routes as routes
from saraswati_api.ai.models import ChatCompletionResult
from saraswati_api.artifact_spec_service import ArtifactSpec, ArtifactSpecResult
from saraswati_api.auth.http import parse_bearer_token
from saraswati_api.auth.schemas import AuthPrincipalResponse
from saraswati_api.auth.database import create_auth_engine, create_auth_session_factory
from saraswati_api.source_retrieval import (
    SourceCitation,
    SourceKind,
    SourceRetrievalResult,
)
from saraswati_db.graph_repository import (
    ConceptSummary,
    LessonPlanSubgraph,
    LessonPlanSummary,
)
from saraswati_db.models import Concept, LessonPlan, TeachingSession, User
from saraswati_db.teaching_session_repository import (
    TeachingSessionConflictError,
    TeachingSessionNotFoundError,
    TeachingSessionRepository,
)
from saraswati_api.teaching_session import (
    TeachingSessionStatus,
    create_checkpoint,
    create_teaching_session,
    serialize_checkpoint,
    serialize_teaching_session,
)

OWNER_ID = UUID("11111111-1111-4111-8111-111111111111")
OTHER_OWNER_ID = UUID("22222222-2222-4222-8222-222222222222")
PLAN_ID = UUID("aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa")
NODE_ID = UUID("bbbbbbbb-bbbb-4bbb-8bbb-bbbbbbbbbbbb")
CANARY = "PRIVATE_PROVIDER_AND_ANSWER_CANARY_99127"
TOKEN_OWNER = "valid_test_token_abcdef123456789012345678901234567890"
TOKEN_OTHER = "other_test_token_abcdef123456789012345678901234567890"
SOURCE = SourceCitation(
    citation_id="chunk-1",
    source_kind=SourceKind.DOCUMENT_CHUNKS,
    source_id="document-1",
    locator="chunk:0;page:1",
    text="Energy can move between forms while the total amount is conserved.",
    provenance="Uploaded document",
)


class FakeSessionContext:
    def __enter__(self):
        return object()

    def __exit__(self, *_: object) -> None:
        return None


class FakeSessionFactory:
    def __call__(self):
        return FakeSessionContext()

    def begin(self):
        return FakeSessionContext()


class FakeGraphRepository:
    def __init__(self, _session: object, owner_id: UUID):
        self.owner_id = owner_id

    def get_lesson_plan_subgraph(self, plan_id: UUID, **_: Any) -> LessonPlanSubgraph:
        if self.owner_id != OWNER_ID or plan_id != PLAN_ID:
            from saraswati_db.graph_repository import GraphNotFoundError

            raise GraphNotFoundError("not found")
        return LessonPlanSubgraph(
            plan=LessonPlanSummary(PLAN_ID, "Energy Plan", NODE_ID),
            nodes=(ConceptSummary(NODE_ID, "Energy Conservation"),),
            edges=(),
            truncated=False,
        )


class FakeTeachingSessionRepository:
    records: dict[tuple[UUID, UUID], SimpleNamespace] = {}

    def __init__(self, _session: object, owner_id: UUID):
        self.owner_id = owner_id

    def _get(self, session_id: UUID) -> SimpleNamespace:
        record = self.records.get((self.owner_id, session_id))
        if record is None:
            raise TeachingSessionNotFoundError()
        return record

    def create(self, **values: Any) -> SimpleNamespace:
        sid = values["session_id"]
        record = SimpleNamespace(
            id=sid,
            owner_id=self.owner_id,
            plan_id=values["plan_id"],
            version=1,
            status=values["status"],
            state_json=values["state_json"],
            checkpoint_data=values.get("checkpoint_data"),
            session_metadata=dict(values.get("session_metadata") or {}),
        )
        self.records[(self.owner_id, sid)] = record
        return record

    def get(self, session_id: UUID) -> SimpleNamespace:
        return self._get(session_id)

    def update(self, session_id: UUID, *, expected_version: int, **values: Any) -> SimpleNamespace:
        record = self._get(session_id)
        if record.version != expected_version:
            raise TeachingSessionConflictError()
        record.version += 1
        record.status = values["status"]
        record.state_json = values["state_json"]
        record.checkpoint_data = values["checkpoint_data"]
        record.session_metadata = dict(values["session_metadata"])
        return record


class FakeSourceFacade:
    citations: tuple[SourceCitation, ...] = (SOURCE,)

    def __init__(self, **_: Any):
        pass

    async def retrieve(self, _request: object) -> SourceRetrievalResult:
        return SourceRetrievalResult(
            citations=self.citations,
            sources_queried=(SourceKind.DOCUMENT_CHUNKS,),
            total_results=len(self.citations),
            total_context_chars=sum(len(item.text) for item in self.citations),
            total_tokens=20 if self.citations else 0,
        )


class FakeChatClient:
    def __init__(self, content: str | None = None, *, fail: bool = False):
        self.content = content
        self.fail = fail
        self.calls = 0
        self.messages = ()

    async def complete(self, messages, *, max_tokens: int, temperature: float = 0.2):
        self.calls += 1
        self.messages = tuple(messages)
        if self.fail:
            raise RuntimeError(CANARY)
        return ChatCompletionResult(content=self.content or "")


class FakeLearnerRepository:
    observations: list[dict[str, Any]] = []

    def __init__(self, _session: object, owner_id: UUID):
        self.owner_id = owner_id

    def record_observation(self, **values: Any) -> None:
        self.observations.append(values)


class FakeArtifactSpecService:
    def __init__(self):
        self.context = None
        self.calls = 0

    async def generate(self, context, *, render_animation=False):
        self.calls += 1
        self.context = context
        assert render_animation is False
        return ArtifactSpecResult(
            spec=ArtifactSpec(
                kind="plot",
                title="Energy transfer",
                description="A bounded example.",
                media_type="application/json",
                plot={
                    "type": "line",
                    "title": "Energy transfer",
                    "description": "A bounded example.",
                    "series": [{"points": [{"x": 0, "y": 1}, {"x": 1, "y": 2}]}],
                    "provenance": [{"id": "chunk-1", "label": "chunk-1"}],
                },
                citation_ids=("chunk-1",),
            ),
            status="completed",
            reason="none",
        )


class FakeArtifactRepository:
    records: list[dict[str, Any]] = []

    def __init__(self, _session: object, owner_id: UUID):
        self.owner_id = owner_id

    def create(self, **values: Any):
        self.records.append(dict(values))
        now = datetime.now(timezone.utc)
        return SimpleNamespace(
            id=uuid4(),
            artifact_id=values.get("artifact_id", uuid4()),
            version=values.get("version", 1),
            artifact_kind=values["artifact_kind"],
            media_type=values["media_type"],
            byte_size=values["byte_size"],
            source_type=values["source_type"],
            concept_id=values["concept_id"],
            session_id=values["session_id"],
            lesson_plan_id=values["lesson_plan_id"],
            created_at=now,
            updated_at=now,
        )


def _client(
    monkeypatch: pytest.MonkeyPatch,
    *,
    chat_client: FakeChatClient | None = None,
    citations: tuple[SourceCitation, ...] = (SOURCE,),
    artifact_spec_service: FakeArtifactSpecService | None = None,
    enable_ai_artifact_executor: bool = False,
) -> TestClient:
    FakeTeachingSessionRepository.records.clear()
    FakeLearnerRepository.observations.clear()
    FakeSourceFacade.citations = citations
    FakeArtifactRepository.records.clear()
    monkeypatch.setattr(routes, "GraphRepository", FakeGraphRepository)
    monkeypatch.setattr(routes, "TeachingSessionRepository", FakeTeachingSessionRepository)
    monkeypatch.setattr(routes, "SourceRetrievalFacade", FakeSourceFacade)
    monkeypatch.setattr(routes, "LearnerRepository", FakeLearnerRepository)
    monkeypatch.setattr(routes, "ArtifactRepository", FakeArtifactRepository)

    def principal(request: Request) -> AuthPrincipalResponse:
        token = parse_bearer_token(request)
        if token == TOKEN_OWNER:
            return AuthPrincipalResponse(user_id=OWNER_ID, username="learner")
        if token == TOKEN_OTHER:
            return AuthPrincipalResponse(user_id=OTHER_OWNER_ID, username="other")
        raise HTTPException(status_code=401, detail="Authentication required")

    app = FastAPI()
    app.include_router(
        routes.create_teaching_session_router(
            require_principal=principal,
            get_session_factory=lambda: FakeSessionFactory(),
            chat_client=chat_client,
            artifact_spec_service=artifact_spec_service,
            enable_ai_artifact_executor=enable_ai_artifact_executor,
        )
    )
    return TestClient(app, client=("127.0.0.1", 50000))


def _auth(token: str = TOKEN_OWNER) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


def _make_session(client: TestClient) -> str:
    response = client.post(
        "/api/v1/teaching-sessions",
        headers=_auth(),
        json={"plan_id": str(PLAN_ID)},
    )
    assert response.status_code == 201, response.text
    return response.json()["session_id"]


def test_owner_can_create_read_but_other_owner_cannot_read(monkeypatch):
    client = _client(monkeypatch)
    session_id = _make_session(client)
    foreign_create = client.post(
        "/api/v1/teaching-sessions",
        headers=_auth(TOKEN_OTHER),
        json={"plan_id": str(PLAN_ID)},
    )
    own = client.get(f"/api/v1/teaching-sessions/{session_id}", headers=_auth())
    foreign = client.get(
        f"/api/v1/teaching-sessions/{session_id}", headers=_auth(TOKEN_OTHER)
    )
    assert own.status_code == 200
    assert own.json()["plan_id"] == str(PLAN_ID)
    assert own.headers["cache-control"] == "no-store"
    assert foreign_create.status_code == 404
    assert foreign.status_code == 404
    assert foreign.json() == {"detail": "Teaching session not found"}


def test_missing_document_evidence_returns_sources_needed_without_provider_or_fake_citations(
    monkeypatch,
):
    provider = FakeChatClient('{"unexpected":"must not run"}')
    client = _client(monkeypatch, chat_client=provider, citations=())
    session_id = _make_session(client)
    response = client.post(
        f"/api/v1/teaching-sessions/{session_id}/turns",
        headers=_auth(),
        json={"turn_kind": "teaching"},
    )
    payload = response.json()
    assert response.status_code == 200
    assert payload["outcome"]["status"] == "sources_needed"
    assert payload["session"]["status"] == "paused"
    assert payload["session"]["turns"] == []
    assert provider.calls == 0
    assert "citations" not in response.text


def test_strict_provider_turn_is_grounded_and_raw_response_is_not_persisted(monkeypatch):
    raw_provider = json.dumps(
        {
            "kind": "teaching",
            "content": "The document describes conservation across energy transfers.",
            "citations": ["chunk-1"],
        }
    )
    provider = FakeChatClient(raw_provider)
    client = _client(monkeypatch, chat_client=provider)
    session_id = _make_session(client)
    response = client.post(
        f"/api/v1/teaching-sessions/{session_id}/turns",
        headers=_auth(),
        json={"turn_kind": "teaching"},
    )
    assert response.status_code == 200, response.text
    assert response.json()["outcome"]["status"] == "completed"
    assert response.json()["session"]["turns"][0]["citations"][0]["citation_id"] == "chunk-1"
    stored = FakeTeachingSessionRepository.records[(OWNER_ID, UUID(session_id))]
    assert raw_provider not in stored.state_json
    assert "prompt" not in stored.state_json
    assert CANARY not in response.text
    assert "Evidence JSON" in provider.messages[-1].content


def test_multiple_choice_provider_must_supply_exactly_one_valid_answer(monkeypatch):
    provider = FakeChatClient(
        json.dumps(
            {
                "kind": "quiz",
                "question": "Which option is supported?",
                "format": "multiple_choice",
                "options": ["unrelated A", "unrelated B"],
                "reference_answer": "not an option",
                "rubric": "",
                "citations": ["chunk-1"],
            }
        )
    )
    client = _client(monkeypatch, chat_client=provider)
    session_id = _make_session(client)
    response = client.post(
        f"/api/v1/teaching-sessions/{session_id}/turns",
        headers=_auth(),
        json={"turn_kind": "quiz", "assessment_format": "multiple_choice"},
    )
    assert response.status_code == 200
    assert response.json()["outcome"]["status"] == "provider_failure"
    assert response.json()["outcome"]["error_code"] == "invalid_provider_output"
    assert response.json()["session"]["turns"] == []


@pytest.mark.parametrize(
    ("provider", "expected_code"),
    [
        (FakeChatClient('{"kind":"teaching","content":"bad","citations":["forged"]}'), "invalid_provider_output"),
        (FakeChatClient(fail=True), "provider_unavailable"),
    ],
)
def test_malformed_or_failed_provider_is_sanitized_and_resumable(
    monkeypatch, provider: FakeChatClient, expected_code: str
):
    client = _client(monkeypatch, chat_client=provider)
    session_id = _make_session(client)
    response = client.post(
        f"/api/v1/teaching-sessions/{session_id}/turns",
        headers=_auth(),
        json={"turn_kind": "teaching"},
    )
    assert response.status_code == 200
    assert response.json()["outcome"]["status"] == "provider_failure"
    assert response.json()["session"]["status"] == "paused"
    assert response.json()["outcome"]["error_code"] in {
        "invalid_provider_output",
        "provider_unavailable",
    }
    assert response.json()["outcome"]["error_code"] == expected_code
    assert CANARY not in response.text
    resumed = client.post(
        f"/api/v1/teaching-sessions/{session_id}/resume", headers=_auth()
    )
    assert resumed.status_code == 200
    assert resumed.json()["status"] == "active"


def test_quiz_answer_uses_deterministic_evaluator_and_stores_only_bounded_observations(
    monkeypatch,
):
    response_json = json.dumps(
        {
            "kind": "quiz",
            "question": "What principle applies to energy transfers?",
            "format": "free_response",
            "options": [],
            "reference_answer": "energy conservation",
            "rubric": "Explain the conserved quantity.",
            "citations": ["chunk-1"],
        }
    )
    client = _client(monkeypatch, chat_client=FakeChatClient(response_json))
    session_id = _make_session(client)
    generated = client.post(
        f"/api/v1/teaching-sessions/{session_id}/turns",
        headers=_auth(),
        json={"turn_kind": "quiz", "assessment_format": "free_response"},
    )
    assert generated.status_code == 200, generated.text
    answer = client.post(
        f"/api/v1/teaching-sessions/{session_id}/answers",
        headers=_auth(),
        json={"answer": CANARY, "reasoning": "conservation of energy"},
    )
    assert answer.status_code == 200, answer.text
    assert answer.json()["learner_update"]["dimensions"]
    stored = FakeTeachingSessionRepository.records[(OWNER_ID, UUID(session_id))]
    serialized = stored.state_json + json.dumps(stored.session_metadata)
    assert CANARY not in serialized
    assert CANARY not in serialized
    assert FakeLearnerRepository.observations
    for observation in FakeLearnerRepository.observations:
        assert len(observation["description"]) <= 2048
        assert all(item.quote is None for item in observation["evidence"])


def test_final_assessment_turn_can_be_answered_at_session_budget(monkeypatch):
    monkeypatch.setattr(routes, "DEFAULT_MAX_TURNS", 1)
    provider = FakeChatClient(
        json.dumps(
            {
                "kind": "quiz",
                "question": "What principle applies?",
                "format": "free_response",
                "options": [],
                "reference_answer": "energy conservation",
                "rubric": "",
                "citations": ["chunk-1"],
            }
        )
    )
    client = _client(monkeypatch, chat_client=provider)
    session_id = _make_session(client)
    generated = client.post(
        f"/api/v1/teaching-sessions/{session_id}/turns",
        headers=_auth(),
        json={"turn_kind": "quiz"},
    )
    assert generated.status_code == 200
    assert generated.json()["session"]["status"] == "completed"
    answered = client.post(
        f"/api/v1/teaching-sessions/{session_id}/answers",
        headers=_auth(),
        json={"answer": "energy conservation"},
    )
    assert answered.status_code == 200, answered.text
    assert answered.json()["session"]["status"] == "completed"


def test_cancel_is_terminal_and_cannot_be_resumed(monkeypatch):
    client = _client(monkeypatch)
    session_id = _make_session(client)
    cancelled = client.post(
        f"/api/v1/teaching-sessions/{session_id}/cancel", headers=_auth()
    )
    assert cancelled.status_code == 200
    assert cancelled.json()["outcome"]["status"] == "cancelled"
    assert cancelled.json()["session"]["status"] == "cancelled"
    assert client.post(
        f"/api/v1/teaching-sessions/{session_id}/resume", headers=_auth()
    ).status_code == 409


def _create_teaching_turn(client: TestClient) -> tuple[str, dict[str, Any]]:
    session_id = _make_session(client)
    response = client.post(
        f"/api/v1/teaching-sessions/{session_id}/turns",
        headers=_auth(),
        json={"turn_kind": "teaching"},
    )
    assert response.status_code == 200
    return session_id, response.json()


def test_artifact_generation_is_owner_scoped_and_persists_only_safe_spec_metadata(monkeypatch):
    service = FakeArtifactSpecService()
    provider = FakeChatClient(
        json.dumps(
            {
                "kind": "teaching",
                "content": "Energy moves between forms.",
                "citations": ["chunk-1"],
            }
        )
    )
    client = _client(
        monkeypatch,
        chat_client=provider,
        artifact_spec_service=service,
        enable_ai_artifact_executor=True,
    )
    session_id, turn_response = _create_teaching_turn(client)
    turn = turn_response["session"]["turns"][-1]
    request = {
        "turn_id": turn["turn_id"],
        "expected_session_version": turn_response["session"]["version"],
    }
    generated = client.post(
        f"/api/v1/teaching-sessions/{session_id}/turns/artifacts",
        headers=_auth(),
        json=request,
    )
    assert generated.status_code == 200, generated.text
    result = generated.json()
    assert result["status"] == "completed"
    assert result["artifact"]["kind"] == "visualization"
    assert result["artifact"]["session_id"] == session_id
    assert result["provenance"] == ["chunk-1"]
    assert result["plot"]["type"] == "line"
    assert service.calls == 1
    assert service.context.owner_id == OWNER_ID
    assert service.context.session_id == UUID(session_id)
    assert service.context.citations[0].citation_id == "chunk-1"
    assert len(FakeArtifactRepository.records) == 1
    stored = FakeArtifactRepository.records[0]
    assert stored["source_citation_ids"] == ("chunk-1",)
    assert stored["metadata"]["visualization"]["plot"]["type"] == "line"
    serialized = json.dumps(stored, default=str)
    assert "prompt" not in serialized
    assert "token" not in serialized
    assert "Energy moves between forms." not in serialized
    assert CANARY not in generated.text

    foreign = client.post(
        f"/api/v1/teaching-sessions/{session_id}/turns/artifacts",
        headers=_auth(TOKEN_OTHER),
        json=request,
    )
    assert foreign.status_code == 404
    assert foreign.json() == {"detail": "Teaching session not found"}
    assert service.calls == 1


def test_artifact_endpoint_is_disabled_by_default_and_rejects_stale_session_version(monkeypatch):
    provider = FakeChatClient(
        json.dumps(
            {
                "kind": "teaching",
                "content": "Energy moves between forms.",
                "citations": ["chunk-1"],
            }
        )
    )
    client = _client(monkeypatch, chat_client=provider)
    session_id, turn_response = _create_teaching_turn(client)
    turn = turn_response["session"]["turns"][-1]
    path = f"/api/v1/teaching-sessions/{session_id}/turns/artifacts"
    disabled = client.post(
        path,
        headers=_auth(),
        json={
            "turn_id": turn["turn_id"],
            "expected_session_version": turn_response["session"]["version"],
        },
    )
    stale = client.post(
        path,
        headers=_auth(),
        json={
            "turn_id": turn["turn_id"],
            "expected_session_version": turn_response["session"]["version"] - 1,
        },
    )
    assert disabled.status_code == 200
    assert disabled.json()["status"] == "paused"
    assert disabled.json()["reason"] == "executor_disabled"
    assert disabled.json()["artifact"] is None
    assert stale.status_code == 409
    assert FakeArtifactRepository.records == []


def test_postgres_model_and_repository_enforce_owner_and_optimistic_version():
    engine = create_auth_engine()
    factory: sessionmaker[Session] = create_auth_session_factory(engine)
    owner_id, other_owner_id, concept_id, plan_id = (
        uuid4(),
        uuid4(),
        uuid4(),
        uuid4(),
    )
    try:
        with factory.begin() as session:
            owner = User(id=owner_id)
            other_owner = User(id=other_owner_id)
            concept = Concept(
                id=concept_id,
                owner_id=owner_id,
                title="Energy",
                description="",
            )
            plan = LessonPlan(
                id=plan_id,
                owner_id=owner_id,
                target_concept_id=concept_id,
                title="Energy plan",
                description="",
            )
            session.add_all([owner, other_owner, concept, plan])
            session.flush()
            state = create_teaching_session(
                owner_id=owner_id,
                node_id=concept_id,
                title="Energy plan",
                planned_node_sequence=(concept_id,),
                weak_dimension_focus="conceptual_intuition",
                plan_id=plan_id,
            )
            repository = TeachingSessionRepository(session, owner_id)
            created = repository.create(
                session_id=state.session_id,
                plan_id=plan_id,
                status=state.status.value,
                state_json=serialize_teaching_session(state),
            )
            assert created.version == 1
            with pytest.raises(TeachingSessionNotFoundError):
                TeachingSessionRepository(session, other_owner_id).get(state.session_id)

            paused = state.__class__(
                **{
                    **state.to_dict(),
                    "status": TeachingSessionStatus.PAUSED,
                }
            )
            checkpoint = create_checkpoint(paused)
            updated = repository.update(
                state.session_id,
                expected_version=1,
                status=paused.status.value,
                state_json=serialize_teaching_session(paused),
                checkpoint_data=json.loads(serialize_checkpoint(checkpoint)),
                session_metadata={"last_outcome": {"status": "provider_failure"}},
            )
            assert updated.version == 2
            assert updated.status == "paused"
            with pytest.raises(TeachingSessionConflictError):
                repository.update(
                    state.session_id,
                    expected_version=1,
                    status=paused.status.value,
                    state_json=serialize_teaching_session(paused),
                    checkpoint_data=None,
                    session_metadata={},
                )
            assert "teaching_sessions" in inspect(engine).get_table_names()
            constraints = {
                constraint.name for constraint in TeachingSession.__table__.constraints
            }
            assert "ck_teaching_sessions_version_range" in constraints
            assert "fk_teaching_sessions_plan" in constraints
    finally:
        with factory.begin() as session:
            session.execute(
                delete(User).where(User.id.in_((owner_id, other_owner_id)))
            )
        engine.dispose()
