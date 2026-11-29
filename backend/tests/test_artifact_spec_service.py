from __future__ import annotations

import asyncio
import json
from uuid import UUID

import pytest

from saraswati_api.ai.models import ChatCompletionResult
from saraswati_api.artifact_spec_service import (
    ArtifactCitationContext,
    ArtifactSpecContext,
    ProviderArtifactSpecService,
)
from saraswati_api.manim_render_contract import (
    ManimRenderCancelledError,
    ManimRenderStatus,
)

OWNER_ID = UUID("11111111-1111-4111-8111-111111111111")
SESSION_ID = UUID("22222222-2222-4222-8222-222222222222")
TURN_ID = UUID("33333333-3333-4333-8333-333333333333")
PLAN_ID = UUID("44444444-4444-4444-8444-444444444444")
CONCEPT_ID = UUID("55555555-5555-4555-8555-555555555555")
CANARY = "PROVIDER_SECRET_CANARY_98765"


def valid_spec(**overrides):
    value = {
        "kind": "plot",
        "title": "Energy transfer",
        "description": "A source-grounded example.",
        "media_type": "application/json",
        "payload": {
            "type": "line",
            "series": [
                {
                    "name": "Energy",
                    "color": "accent",
                    "points": [{"x": 0, "y": 2}, {"x": 1, "y": 3}],
                }
            ],
        },
        "citation_ids": ["cite-1"],
    }
    value.update(overrides)
    return json.dumps(value)


class FakeClient:
    def __init__(self, content: str = valid_spec(), *, fail: bool = False):
        self.content = content
        self.fail = fail
        self.calls = 0
        self.messages = ()

    async def complete(self, messages, *, max_tokens, temperature=0.2):
        self.calls += 1
        self.messages = tuple(messages)
        if self.fail:
            raise RuntimeError(CANARY)
        return ChatCompletionResult(content=self.content)


class FakeRenderer:
    def __init__(self, mode: str = "timeout"):
        self.mode = mode
        self.request = None

    async def render(self, request):
        self.request = request
        if self.mode == "timeout":
            raise TimeoutError(CANARY)
        if self.mode == "cancelled":
            raise ManimRenderCancelledError(CANARY)
        raise AssertionError("renderer must only be exercised by the matching service test")


def context(*, citations=None, turn_text="Energy moves between forms.") -> ArtifactSpecContext:
    return ArtifactSpecContext(
        owner_id=OWNER_ID,
        session_id=SESSION_ID,
        turn_id=TURN_ID,
        lesson_plan_id=PLAN_ID,
        concept_id=CONCEPT_ID,
        concept_title="Energy",
        turn_text=turn_text,
        citations=(
            ArtifactCitationContext(
                citation_id="cite-1",
                text="Energy can move between forms.",
                locator="chunk:0",
                untrusted=True,
                is_approved=True,
            ),
        ) if citations is None else citations,
    )


def test_provider_strict_json_success_passes_only_bounded_grounded_context():
    client = FakeClient()
    result = asyncio.run(ProviderArtifactSpecService(client).generate(context()))
    assert result.status == "completed"
    assert result.spec is not None
    assert result.spec.plot["type"] == "line"
    assert result.spec.citation_ids == ("cite-1",)
    assert "cite-1" in client.messages[-1].content
    assert "Energy can move between forms." in client.messages[-1].content
    assert client.calls == 1


@pytest.mark.parametrize(
    "raw",
    [
        "not-json",
        '{"kind":"plot","kind":"diagram"}',
        valid_spec()[:-1] + ',"unexpected":"x"}',
        json.dumps({**json.loads(valid_spec()), "unexpected": "x"}),
    ],
)
def test_malformed_provider_output_is_unavailable_without_leaking(raw):
    result = asyncio.run(
        ProviderArtifactSpecService(FakeClient(raw)).generate(context())
    )
    assert result.status == "unavailable"
    assert result.spec is None
    assert CANARY not in repr(result)


def test_provider_failure_and_missing_evidence_are_truthfully_reported():
    failed_client = FakeClient(fail=True)
    failed = asyncio.run(ProviderArtifactSpecService(failed_client).generate(context()))
    paused = asyncio.run(
        ProviderArtifactSpecService(FakeClient()).generate(context(citations=()))
    )
    assert failed.status == "unavailable"
    assert failed.reason == "provider_unavailable"
    assert paused.status == "paused"
    assert paused.reason == "sources_needed"
    assert failed_client.calls == 1


def test_unapproved_or_trusted_citation_context_is_rejected_before_provider_call():
    citation = ArtifactCitationContext(
        citation_id="cite-1",
        text="Energy can move between forms.",
        locator="chunk:0",
        untrusted=True,
        is_approved=False,
    )
    client = FakeClient()
    result = asyncio.run(
        ProviderArtifactSpecService(client).generate(context(citations=(citation,)))
    )
    assert result.status == "unavailable"
    assert result.reason == "invalid_provider_output"
    assert client.calls == 0


@pytest.mark.parametrize(
    "changes",
    [
        {"citation_ids": ["forged-source"]},
        {"payload": {"type": "line", "series": [{"points": [{"x": True, "y": 2}]}]}},
        {"payload": {"type": "line", "series": [{"points": [{"x": 1, "y": 1e20}]}]}},
        {"payload": {"type": "line", "series": [{"points": [{"x": 1, "y": 2}]}], "code": "exec(1)"}},
        {"payload": {"type": "diagram", "nodes": [{"id": "a", "label": "A"}], "edges": [{"from": "a", "to": "missing"}]}},
        {"payload": {"type": "line", "series": [{"color": "#ffffff", "points": [{"x": 1, "y": 2}]}]}},
    ],
)
def test_unsafe_bounds_and_unapproved_provenance_are_rejected(changes):
    data = json.loads(valid_spec())
    data.update(changes)
    result = asyncio.run(
        ProviderArtifactSpecService(FakeClient(json.dumps(data))).generate(context())
    )
    assert result.status == "unavailable"
    assert result.spec is None


def diagram_spec():
    return valid_spec(
        kind="diagram",
        payload={
            "type": "diagram",
            "nodes": [{"id": "source", "label": "Input"}, {"id": "result", "label": "Output"}],
            "edges": [{"from": "source", "to": "result", "directed": True}],
        },
    )


def test_renderer_unavailable_and_timeout_keep_only_validated_declarative_result():
    renderer = FakeRenderer("timeout")
    unavailable = asyncio.run(
        ProviderArtifactSpecService(FakeClient(diagram_spec())).generate(
            context(), render_animation=True
        )
    )
    timed_out = asyncio.run(
        ProviderArtifactSpecService(
            FakeClient(diagram_spec()), renderer=renderer
        ).generate(context(), render_animation=True)
    )
    assert unavailable.spec is not None
    assert unavailable.render_status == "unavailable"
    assert timed_out.spec is not None
    assert timed_out.render_status == "timed_out"
    assert timed_out.render_outcome is not None
    assert timed_out.render_outcome.status is ManimRenderStatus.TIMED_OUT
    assert renderer.request is not None
    assert renderer.request.scene_parameters["labels"] == {
        "source": "Input",
        "result": "Output",
    }


def test_renderer_cancellation_is_sanitized_and_does_not_return_artifact():
    result = asyncio.run(
        ProviderArtifactSpecService(
            FakeClient(diagram_spec()), renderer=FakeRenderer("cancelled")
        ).generate(context(), render_animation=True)
    )
    assert result.status == "cancelled"
    assert result.spec is None
    assert result.render_status == "cancelled"
    assert result.render_outcome is not None
    assert result.render_outcome.status is ManimRenderStatus.CANCELLED
    assert CANARY not in repr(result)
