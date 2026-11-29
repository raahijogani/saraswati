from __future__ import annotations

import asyncio
import hashlib
from pathlib import Path
import sys
from typing import Any
from uuid import UUID

import pytest

import saraswati_api.planning_job_routes as planning_routes
from saraswati_api.manim_render_contract import (
    ERROR_RENDER_EXECUTION_FAILED,
    ERROR_RENDER_SECURITY_VIOLATION,
    ManimRenderErrorCode,
    ManimRenderStatus,
    ManimResourceLimits,
    create_manim_render_request,
)
import saraswati_api.main as main_module
from saraswati_api.manim_renderer import ManimRenderer, _run_subprocess

OWNER_ID = UUID("11111111-1111-4111-8111-111111111111")
ARTIFACT_ID = UUID("22222222-2222-4222-8222-222222222222")
JOB_ID = UUID("33333333-3333-4333-8333-333333333333")


def _box(name: bytes, content: bytes) -> bytes:
    return (len(content) + 8).to_bytes(4, "big") + name + content


def _valid_mp4(*, frames: int = 75) -> bytes:
    ftyp = _box(b"ftyp", b"isom\x00\x00\x02\x00isomiso2")
    mdhd = _box(
        b"mdhd",
        b"\x00\x00\x00\x00"
        + (0).to_bytes(4, "big")
        + (0).to_bytes(4, "big")
        + (15_000).to_bytes(4, "big")
        + (frames * 1_000).to_bytes(4, "big")
        + b"\x00\x00\x00\x00",
    )
    hdlr = _box(
        b"hdlr",
        b"\x00\x00\x00\x00"
        + (0).to_bytes(4, "big")
        + b"vide"
        + bytes(12),
    )
    stts = _box(
        b"stts",
        b"\x00\x00\x00\x00"
        + (1).to_bytes(4, "big")
        + frames.to_bytes(4, "big")
        + (1_000).to_bytes(4, "big"),
    )
    stbl = _box(b"stbl", stts)
    minf = _box(b"minf", stbl)
    mdia = _box(b"mdia", mdhd + hdlr + minf)
    trak = _box(b"trak", mdia)
    moov = _box(b"moov", trak)
    mdat = _box(b"mdat", b"bounded test video")
    return ftyp + moov + mdat


def _request(
    *,
    timeout: float = 15.0,
    output_bytes: int = 5_000_000,
) -> Any:
    return create_manim_render_request(
        job_id=JOB_ID,
        owner_id=OWNER_ID,
        artifact_id=ARTIFACT_ID,
        scene_kind="graph",
        title="Graph rendering test",
        scene_parameters={
            "nodes": ["source", "target"],
            "edges": [["source", "target"]],
            "directed": True,
            "labels": {"source": "Input", "target": "Output"},
        },
        resource_limits=ManimResourceLimits(
            duration_seconds=min(5.0, timeout),
            width=640,
            height=480,
            fps=15,
            frame_count=75,
            output_bytes=output_bytes,
            timeout_seconds=timeout,
        ),
        provenance=("cite-1",),
    )


class FakeProcess:
    def __init__(self, *, block: bool = False) -> None:
        self.pid = None
        self.returncode: int | None = 0
        self.block = block
        self.started = asyncio.Event()
        self.finished = asyncio.Event()
        self.killed = False
        self.wait_calls = 0

    def kill(self) -> None:
        self.killed = True
        self.returncode = -9
        self.finished.set()

    async def wait(self) -> int:
        self.wait_calls += 1
        self.started.set()
        if self.block:
            await self.finished.wait()
        return self.returncode or 0


class FakeRunner:
    def __init__(
        self,
        *,
        output: bytes | None = None,
        block: bool = False,
        fail: bool = False,
    ) -> None:
        self.output = output
        self.block = block
        self.fail = fail
        self.process = FakeProcess(block=block)
        self.call: tuple[str, tuple[str, ...], dict[str, Any]] | None = None
        self.scene_source: str | None = None
        self.scene_data: str | None = None

    async def __call__(
        self,
        executable: str,
        *args: str,
        cwd: str,
        env: dict[str, str],
    ) -> FakeProcess:
        self.call = (executable, args, {"cwd": cwd, "env": env})
        if self.fail:
            raise RuntimeError("PRIVATE_SUBPROCESS_CANARY")
        workspace = Path(cwd)
        self.scene_source = (workspace / "scene.py").read_text(encoding="utf-8")
        self.scene_data = (workspace / "scene.json").read_text(encoding="utf-8")
        media_arg = next(
            arg for arg in args if arg.startswith("--media_dir=")
        )
        media_dir = Path(media_arg.removeprefix("--media_dir="))
        output_file = media_dir / "videos" / "scene" / "quality" / "rendered.mp4"
        output_file.parent.mkdir(parents=True)
        if self.output is not None:
            output_file.write_bytes(self.output)
        return self.process


def _renderer(runner: FakeRunner) -> ManimRenderer:
    return ManimRenderer(sys.executable, runner=runner)


def test_unconfigured_or_missing_executable_returns_truthful_failed_outcome():
    unconfigured = asyncio.run(ManimRenderer().render(_request()))
    missing = asyncio.run(
        ManimRenderer("/a/nonexistent/manim/executable").render(_request())
    )
    for outcome in (unconfigured, missing):
        assert outcome.status is ManimRenderStatus.FAILED
        assert outcome.error_code is ManimRenderErrorCode.EXECUTION_FAILED
        assert outcome.error_message == ERROR_RENDER_EXECUTION_FAILED
        assert outcome.media is None


@pytest.mark.parametrize(
    "executable",
    ["manim\x00unexpected", "manim\nunexpected", "x" * 4_097],
)
def test_invalid_executable_configuration_is_rejected(executable: str):
    with pytest.raises(ValueError, match="Invalid Manim renderer configuration"):
        ManimRenderer(executable)


def test_success_checks_bounded_mp4_and_returns_digest_and_opaque_key():
    runner = FakeRunner(output=_valid_mp4())
    outcome = asyncio.run(_renderer(runner).render(_request()))

    assert outcome.status is ManimRenderStatus.COMPLETED
    assert outcome.media is not None
    assert outcome.media.media_type == "video/mp4"
    assert outcome.media.byte_size == len(_valid_mp4())
    assert outcome.media.frame_count == 75
    assert outcome.media.duration_seconds == 5.0
    assert outcome.media.sha256_digest == hashlib.sha256(_valid_mp4()).hexdigest()
    assert outcome.media.storage_key.startswith("renders/")
    assert ".." not in outcome.media.storage_key
    assert runner.call is not None
    assert runner.call[0] == sys.executable
    assert runner.call[2]["env"].keys() == {
        "HOME",
        "TMPDIR",
        "PATH",
        "LANG",
        "LC_ALL",
        "PYTHONHASHSEED",
        "PYTHONDONTWRITEBYTECODE",
        "MPLCONFIGDIR",
        "XDG_CACHE_HOME",
    }
    assert not Path(runner.call[2]["cwd"]).exists()


def test_graph_uses_fixed_template_and_serialized_data_not_request_code():
    runner = FakeRunner(output=_valid_mp4())
    outcome = asyncio.run(_renderer(runner).render(_request()))

    assert outcome.status is ManimRenderStatus.COMPLETED
    assert runner.scene_source is not None
    assert "class SaraswatiGraphScene(Scene):" in runner.scene_source
    assert "DiGraph if data[\"directed\"] else Graph" in runner.scene_source
    assert "__import__" not in runner.scene_source
    assert "Input" in (runner.scene_data or "")
    assert runner.call is not None
    arguments = runner.call[1]
    assert "SaraswatiGraphScene" in arguments
    assert "--format=mp4" in arguments
    assert "--renderer=cairo" in arguments
    assert "--shell" not in arguments
    assert "-c" not in arguments
    assert not any("PRIVATE_SUBPROCESS_CANARY" in arg for arg in arguments)


def test_default_runner_uses_exec_with_fixed_process_options(
    monkeypatch: pytest.MonkeyPatch,
):
    observed: dict[str, Any] = {}
    fake_process = object()

    async def fake_create_subprocess_exec(*args: object, **kwargs: object):
        observed["args"] = args
        observed["kwargs"] = kwargs
        return fake_process

    monkeypatch.setattr(
        asyncio, "create_subprocess_exec", fake_create_subprocess_exec
    )
    process = asyncio.run(
        _run_subprocess(
            "/configured/manim",
            "--renderer=cairo",
            "scene.py",
            cwd="/private/workspace",
            env={"PATH": "/usr/bin", "HOME": "/private/workspace"},
        )
    )
    assert process is fake_process
    assert observed["args"] == (
        "/configured/manim",
        "--renderer=cairo",
        "scene.py",
    )
    options = observed["kwargs"]
    assert options["cwd"] == "/private/workspace"
    assert options["env"] == {
        "PATH": "/usr/bin",
        "HOME": "/private/workspace",
    }
    assert options["start_new_session"] is True
    assert "shell" not in options


def test_timeout_kills_and_reaps_child():
    runner = FakeRunner(block=True)
    outcome = asyncio.run(
        _renderer(runner).render(_request(timeout=1.0))
    )
    assert outcome.status is ManimRenderStatus.TIMED_OUT
    assert outcome.error_message == "Animation render execution timed out"
    assert runner.process.killed
    assert runner.process.wait_calls >= 2
    assert runner.call is not None
    assert not Path(runner.call[2]["cwd"]).exists()


def test_cancellation_kills_and_reaps_child_and_returns_sanitized_outcome():
    runner = FakeRunner(block=True)

    async def cancel_render():
        task = asyncio.create_task(_renderer(runner).render(_request()))
        while not runner.process.started.is_set():
            await asyncio.sleep(0)
        task.cancel()
        return await task

    outcome = asyncio.run(cancel_render())
    assert outcome.status is ManimRenderStatus.CANCELLED
    assert outcome.error_message == "Animation render execution was cancelled"
    assert runner.process.killed
    assert runner.process.wait_calls >= 2
    assert runner.call is not None
    assert not Path(runner.call[2]["cwd"]).exists()


@pytest.mark.parametrize(
    ("output", "maximum", "expected_code", "expected_message"),
    [
        (
            b"not an mp4",
            5_000_000,
            ManimRenderErrorCode.SECURITY_VIOLATION,
            ERROR_RENDER_SECURITY_VIOLATION,
        ),
        (
            _valid_mp4(frames=76),
            5_000_000,
            ManimRenderErrorCode.RESOURCE_LIMIT_EXCEEDED,
            "Render resource limit exceeded",
        ),
        (
            _valid_mp4(),
            16,
            ManimRenderErrorCode.RESOURCE_LIMIT_EXCEEDED,
            "Render resource limit exceeded",
        ),
    ],
)
def test_invalid_or_over_limit_output_fails_without_media(
    output: bytes,
    maximum: int,
    expected_code: ManimRenderErrorCode,
    expected_message: str,
):
    outcome = asyncio.run(
        _renderer(FakeRunner(output=output)).render(
            _request(output_bytes=maximum)
        )
    )
    assert outcome.status is ManimRenderStatus.FAILED
    assert outcome.error_code is expected_code
    assert outcome.error_message == expected_message
    assert outcome.media is None


def test_subprocess_failure_is_redacted():
    outcome = asyncio.run(_renderer(FakeRunner(fail=True)).render(_request()))
    assert outcome.status is ManimRenderStatus.FAILED
    assert outcome.error_message == ERROR_RENDER_EXECUTION_FAILED
    assert "PRIVATE_SUBPROCESS_CANARY" not in str(outcome)
    assert "PRIVATE_SUBPROCESS_CANARY" not in repr(outcome)


def test_main_configures_renderer_only_with_enabled_artifacts_and_explicit_executable(
    monkeypatch: pytest.MonkeyPatch,
):
    observed: list[object] = []

    class ConfiguredPlanningService:
        async def aclose(self) -> None:
            return None

    class ConfiguredRenderer:
        def __init__(self, executable: str):
            observed.append(executable)

    class ConfiguredArtifactService:
        def __init__(self, client: object, *, renderer: object = None):
            observed.append(renderer)

        def generate(self, *args: object, **kwargs: object) -> None:
            return None

    monkeypatch.setattr(main_module, "ManimRenderer", ConfiguredRenderer)
    monkeypatch.setattr(
        main_module, "ProviderArtifactSpecService", ConfiguredArtifactService
    )
    monkeypatch.setattr(
        planning_routes, "ProviderPlanningService", ConfiguredPlanningService
    )
    monkeypatch.setenv("SARASWATI_MANIM_EXECUTABLE", "/configured/manim")

    def create_configured_app(*, enable_artifacts: bool):
        return main_module.create_app(
            enable_ai_planning_executor=True,
            provider_planning_service=ConfiguredPlanningService(),
            enable_ai_teaching_executor=True,
            teaching_client=object(),
            enable_ai_artifact_executor=enable_artifacts,
        )

    create_configured_app(enable_artifacts=False)
    assert observed == []

    monkeypatch.delenv("SARASWATI_MANIM_EXECUTABLE")
    create_configured_app(enable_artifacts=True)
    assert observed == [None]

    observed.clear()
    monkeypatch.setenv("SARASWATI_MANIM_EXECUTABLE", "/configured/manim")
    create_configured_app(enable_artifacts=True)
    assert len(observed) == 2
    assert observed[0] == "/configured/manim"
    assert observed[1] is not None
