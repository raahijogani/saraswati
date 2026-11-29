"""Bounded subprocess renderer for the closed Manim render contract."""

from __future__ import annotations

import asyncio
from collections.abc import Mapping
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import shutil
import signal
import stat
import tempfile
import time
from typing import Protocol
from uuid import uuid4

from saraswati_api.manim_render_contract import (
    ERROR_RENDER_EXECUTION_FAILED,
    ERROR_RENDER_SECURITY_VIOLATION,
    MAX_FRAME_COUNT,
    MAX_TIMEOUT_SECONDS,
    ManimRenderErrorCode,
    ManimRenderOutcome,
    ManimRenderRequest,
    ManimRenderValidationError,
    ManimSceneKind,
    SafeMediaMetadata,
    create_cancelled_outcome,
    create_completed_outcome,
    create_failed_outcome,
    create_timed_out_outcome,
)

_RENDER_RESOURCE_ERROR = "Render resource limit exceeded"
_SCENE_SOURCE = """\
from html import escape
import json
from pathlib import Path

from manim import Create, DiGraph, Graph, MarkupText, Scene


class SaraswatiGraphScene(Scene):
    def construct(self):
        data = json.loads(
            Path(__file__).with_name("scene.json").read_text(encoding="utf-8")
        )
        vertices = data["nodes"]
        edges = [tuple(edge) for edge in data["edges"]]
        labels = {
            node: MarkupText(escape(data["labels"].get(node, node)), font_size=20)
            for node in vertices
        }
        graph_type = DiGraph if data["directed"] else Graph
        graph = graph_type(
            vertices,
            edges,
            labels=labels,
            layout="spring",
            layout_scale=4,
        )
        self.play(Create(graph), run_time=data["duration_seconds"])
"""


class _Process(Protocol):
    pid: int | None
    returncode: int | None

    def kill(self) -> None: ...

    async def wait(self) -> int: ...


class _SubprocessRunner(Protocol):
    async def __call__(
        self,
        executable: str,
        *args: str,
        cwd: str,
        env: Mapping[str, str],
    ) -> _Process: ...


async def _run_subprocess(
    executable: str,
    *args: str,
    cwd: str,
    env: Mapping[str, str],
) -> _Process:
    return await asyncio.create_subprocess_exec(
        executable,
        *args,
        cwd=cwd,
        env=dict(env),
        stdin=asyncio.subprocess.DEVNULL,
        stdout=asyncio.subprocess.DEVNULL,
        stderr=asyncio.subprocess.DEVNULL,
        start_new_session=True,
    )


class _InvalidGraph(Exception):
    pass


class _UnsafeOutput(Exception):
    pass


class _ResourceLimit(Exception):
    pass


def _validated_graph_data(request: ManimRenderRequest) -> dict[str, object]:
    if type(request) is not ManimRenderRequest:
        raise _InvalidGraph
    if request.scene_kind is not ManimSceneKind.GRAPH:
        raise _InvalidGraph

    parameters = request.scene_parameters
    if set(parameters) - {"nodes", "edges", "directed", "labels"}:
        raise _InvalidGraph

    raw_nodes = parameters.get("nodes")
    if type(raw_nodes) not in (tuple, list) or not 1 <= len(raw_nodes) <= 50:
        raise _InvalidGraph
    nodes: list[str] = []
    for node in raw_nodes:
        if (
            type(node) is not str
            or not 1 <= len(node) <= 80
            or not node.strip()
            or any(not char.isprintable() for char in node)
        ):
            raise _InvalidGraph
        nodes.append(node)
    if len(set(nodes)) != len(nodes):
        raise _InvalidGraph

    raw_edges = parameters.get("edges", ())
    if type(raw_edges) not in (tuple, list) or len(raw_edges) > 100:
        raise _InvalidGraph
    edges: list[list[str]] = []
    for edge in raw_edges:
        if type(edge) not in (tuple, list) or len(edge) != 2:
            raise _InvalidGraph
        source, target = edge
        if (
            type(source) is not str
            or type(target) is not str
            or source not in nodes
            or target not in nodes
            or source == target
        ):
            raise _InvalidGraph
        edges.append([source, target])

    directed = parameters.get("directed", True)
    if type(directed) is not bool:
        raise _InvalidGraph

    raw_labels = parameters.get("labels", {})
    if not isinstance(raw_labels, Mapping) or len(raw_labels) > len(nodes):
        raise _InvalidGraph
    labels: dict[str, str] = {}
    for key, label in raw_labels.items():
        if (
            type(key) is not str
            or key not in nodes
            or type(label) is not str
            or len(label) > 80
            or any(not char.isprintable() for char in label)
        ):
            raise _InvalidGraph
        labels[key] = label

    limits = request.resource_limits
    return {
        "nodes": nodes,
        "edges": edges,
        "directed": directed,
        "labels": labels,
        "duration_seconds": limits.duration_seconds,
    }


def _boxes(data: bytes, start: int, end: int):
    offset = start
    box_count = 0
    while offset < end:
        box_count += 1
        if box_count > 4_096:
            raise _ResourceLimit
        if end - offset < 8:
            raise _UnsafeOutput
        size = int.from_bytes(data[offset : offset + 4], "big")
        box_type = data[offset + 4 : offset + 8]
        header_size = 8
        if size == 1:
            if end - offset < 16:
                raise _UnsafeOutput
            size = int.from_bytes(data[offset + 8 : offset + 16], "big")
            header_size = 16
        elif size == 0:
            size = end - offset
        if size < header_size or size > end - offset:
            raise _UnsafeOutput
        content_start = offset + header_size
        content_end = offset + size
        yield box_type, content_start, content_end
        offset = content_end
    if offset != end:
        raise _UnsafeOutput


def _find_box(data: bytes, start: int, end: int, name: bytes):
    return next(
        (box for box in _boxes(data, start, end) if box[0] == name),
        None,
    )


def _mp4_frame_metadata(data: bytes) -> tuple[int, float]:
    top_level = tuple(_boxes(data, 0, len(data)))
    file_type_boxes = tuple(item for item in top_level if item[0] == b"ftyp")
    movie_boxes = tuple(item for item in top_level if item[0] == b"moov")
    media_data_boxes = tuple(item for item in top_level if item[0] == b"mdat")
    if (
        len(file_type_boxes) != 1
        or len(movie_boxes) != 1
        or len(media_data_boxes) != 1
        or media_data_boxes[0][1] == media_data_boxes[0][2]
    ):
        raise _UnsafeOutput
    moov = movie_boxes[0]

    video_tracks = 0
    frame_count = 0
    duration = 0.0
    for box_type, trak_start, trak_end in _boxes(data, moov[1], moov[2]):
        if box_type != b"trak":
            continue
        mdia = _find_box(data, trak_start, trak_end, b"mdia")
        if mdia is None:
            continue
        handler = _find_box(data, mdia[1], mdia[2], b"hdlr")
        if handler is None or handler[2] - handler[1] < 12:
            continue
        if data[handler[1] + 8 : handler[1] + 12] != b"vide":
            continue
        video_tracks += 1
        mdhd = _find_box(data, mdia[1], mdia[2], b"mdhd")
        minf = _find_box(data, mdia[1], mdia[2], b"minf")
        if mdhd is None or minf is None or mdhd[2] - mdhd[1] < 20:
            raise _UnsafeOutput
        version = data[mdhd[1]]
        if version == 0:
            timescale_offset = mdhd[1] + 12
            duration_offset, duration_bytes = mdhd[1] + 16, 4
        elif version == 1 and mdhd[2] - mdhd[1] >= 32:
            timescale_offset = mdhd[1] + 20
            duration_offset, duration_bytes = mdhd[1] + 24, 8
        else:
            raise _UnsafeOutput
        timescale = int.from_bytes(data[timescale_offset : timescale_offset + 4], "big")
        track_duration = int.from_bytes(
            data[duration_offset : duration_offset + duration_bytes], "big"
        )
        stbl = _find_box(data, minf[1], minf[2], b"stbl")
        stts = None if stbl is None else _find_box(data, stbl[1], stbl[2], b"stts")
        if not timescale or stts is None or stts[2] - stts[1] < 8:
            raise _UnsafeOutput
        entries = int.from_bytes(data[stts[1] + 4 : stts[1] + 8], "big")
        if entries > MAX_FRAME_COUNT:
            raise _ResourceLimit
        if stts[2] - stts[1] != 8 + entries * 8:
            raise _UnsafeOutput
        track_frames = 0
        for index in range(entries):
            entry = stts[1] + 8 + index * 8
            samples = int.from_bytes(data[entry : entry + 4], "big")
            delta = int.from_bytes(data[entry + 4 : entry + 8], "big")
            if not samples or not delta:
                raise _UnsafeOutput
            track_frames += samples
            if track_frames > MAX_FRAME_COUNT:
                raise _ResourceLimit
        if not track_frames or not track_duration:
            raise _UnsafeOutput
        frame_count = track_frames
        duration = track_duration / timescale

    if video_tracks != 1:
        raise _UnsafeOutput
    return frame_count, duration


def _read_bounded_output(path: Path, maximum: int) -> bytes:
    try:
        path_stat = path.lstat()
    except OSError:
        raise _UnsafeOutput from None
    if not stat.S_ISREG(path_stat.st_mode):
        raise _UnsafeOutput
    if path_stat.st_size <= 0:
        raise _UnsafeOutput
    if path_stat.st_size > maximum:
        raise _ResourceLimit
    flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0)
    try:
        descriptor = os.open(path, flags)
        with os.fdopen(descriptor, "rb") as stream:
            opened_stat = os.fstat(stream.fileno())
            if not stat.S_ISREG(opened_stat.st_mode) or opened_stat.st_size > maximum:
                raise _ResourceLimit
            content = stream.read(maximum + 1)
    except _ResourceLimit:
        raise
    except OSError:
        raise _UnsafeOutput from None
    if len(content) != opened_stat.st_size or len(content) > maximum:
        raise _ResourceLimit
    return content


class ManimRenderer:
    """Render approved graph scenes with a fixed internal Manim template.

    The executable is deployment configuration, never request data. With no
    configured or discoverable executable, rendering returns a failed outcome.
    """

    def __init__(
        self,
        executable: str | None = None,
        *,
        runner: _SubprocessRunner | None = None,
    ) -> None:
        if executable is not None and type(executable) is not str:
            raise ValueError("Invalid Manim renderer configuration") from None
        configured = executable.strip() if executable else None
        if configured and (
            len(configured) > 4_096
            or "\x00" in configured
            or any(ord(char) < 32 or ord(char) == 127 for char in configured)
        ):
            raise ValueError("Invalid Manim renderer configuration") from None
        if runner is not None and not callable(runner):
            raise ValueError("Invalid Manim renderer configuration") from None
        self.executable = configured
        self.runner = runner or _run_subprocess

    async def render(self, request: ManimRenderRequest) -> ManimRenderOutcome:
        if type(request) is not ManimRenderRequest:
            raise ManimRenderValidationError() from None

        started = datetime.now(timezone.utc)
        started_clock = time.monotonic()
        identity = {
            "job_id": request.job_id,
            "owner_id": request.owner_id,
            "artifact_id": request.artifact_id,
            "provenance": request.provenance,
            "started_at": started,
        }
        if request.scene_kind is not ManimSceneKind.GRAPH:
            return create_failed_outcome(
                **identity,
                error_code=ManimRenderErrorCode.SCENE_NOT_ALLOWED,
                error_message=ERROR_RENDER_SECURITY_VIOLATION,
                duration_seconds=0.0,
                completed_at=datetime.now(timezone.utc),
            )
        try:
            graph_data = _validated_graph_data(request)
        except _InvalidGraph:
            return create_failed_outcome(
                **identity,
                error_code=ManimRenderErrorCode.SECURITY_VIOLATION,
                error_message=ERROR_RENDER_SECURITY_VIOLATION,
                duration_seconds=0.0,
                completed_at=datetime.now(timezone.utc),
            )

        configured = self.executable
        if not configured:
            return create_failed_outcome(
                **identity,
                error_code=ManimRenderErrorCode.EXECUTION_FAILED,
                error_message=ERROR_RENDER_EXECUTION_FAILED,
                duration_seconds=0.0,
                completed_at=datetime.now(timezone.utc),
            )
        executable = (
            str(Path(configured))
            if os.path.isabs(configured) or os.sep in configured
            else shutil.which(configured)
        )
        if (
            not executable
            or not os.path.isfile(executable)
            or not os.access(executable, os.X_OK)
        ):
            return create_failed_outcome(
                **identity,
                error_code=ManimRenderErrorCode.EXECUTION_FAILED,
                error_message=ERROR_RENDER_EXECUTION_FAILED,
                duration_seconds=0.0,
                completed_at=datetime.now(timezone.utc),
            )

        process: _Process | None = None
        try:
            with tempfile.TemporaryDirectory(prefix="saraswati-manim-") as temporary:
                workspace = Path(temporary)
                workspace.chmod(0o700)
                source_path = workspace / "scene.py"
                source_path.write_text(_SCENE_SOURCE, encoding="utf-8")
                (workspace / "scene.json").write_text(
                    json.dumps(graph_data, ensure_ascii=True, separators=(",", ":")),
                    encoding="utf-8",
                )
                media_root = workspace / "media"
                environment = {
                    "HOME": temporary,
                    "TMPDIR": temporary,
                    "PATH": "/usr/local/bin:/usr/bin:/bin",
                    "LANG": "C.UTF-8",
                    "LC_ALL": "C.UTF-8",
                    "PYTHONHASHSEED": "0",
                    "PYTHONDONTWRITEBYTECODE": "1",
                    "MPLCONFIGDIR": str(workspace / "mpl"),
                    "XDG_CACHE_HOME": str(workspace / "cache"),
                }
                limits = request.resource_limits
                args = (
                    "--renderer=cairo",
                    "--disable_caching",
                    "--format=mp4",
                    f"--resolution={limits.width},{limits.height}",
                    f"--fps={limits.fps}",
                    f"--media_dir={media_root}",
                    "--output_file=rendered",
                    "--progress_bar=none",
                    str(source_path),
                    "SaraswatiGraphScene",
                )
                async with asyncio.timeout(limits.timeout_seconds):
                    process = await self.runner(
                        executable,
                        *args,
                        cwd=temporary,
                        env=environment,
                    )
                    try:
                        return_code = await process.wait()
                    except asyncio.CancelledError:
                        await self._kill_and_reap(process)
                        process = None
                        raise
                if return_code != 0:
                    return self._failed(identity, started_clock)

                media_root_resolved = media_root.resolve()
                output_files = tuple(media_root.rglob("rendered.mp4"))
                if len(output_files) != 1:
                    raise _UnsafeOutput
                output_path = output_files[0]
                if not output_path.resolve().is_relative_to(media_root_resolved):
                    raise _UnsafeOutput
                content = _read_bounded_output(
                    output_path, limits.output_bytes
                )
                frame_count, actual_duration = _mp4_frame_metadata(content)
                if (
                    frame_count > limits.frame_count
                    or frame_count > MAX_FRAME_COUNT
                    or actual_duration > limits.duration_seconds + 1 / limits.fps
                ):
                    raise _ResourceLimit
                media = SafeMediaMetadata(
                    media_type="video/mp4",
                    byte_size=len(content),
                    sha256_digest=hashlib.sha256(content).hexdigest(),
                    storage_key=f"renders/{uuid4().hex}.mp4",
                    width=limits.width,
                    height=limits.height,
                    fps=limits.fps,
                    duration_seconds=actual_duration,
                    frame_count=frame_count,
                )
                completed = datetime.now(timezone.utc)
                return create_completed_outcome(
                    **identity,
                    media=media,
                    duration_seconds=min(
                        time.monotonic() - started_clock,
                        limits.timeout_seconds,
                    ),
                    completed_at=completed,
                )
        except asyncio.CancelledError:
            if process is not None:
                await self._kill_and_reap(process)
            return create_cancelled_outcome(
                **identity,
                duration_seconds=min(
                    time.monotonic() - started_clock,
                    request.resource_limits.timeout_seconds,
                ),
                completed_at=datetime.now(timezone.utc),
            )
        except TimeoutError:
            if process is not None:
                await self._kill_and_reap(process)
            return create_timed_out_outcome(
                **identity,
                duration_seconds=min(
                    time.monotonic() - started_clock,
                    request.resource_limits.timeout_seconds,
                ),
                completed_at=datetime.now(timezone.utc),
            )
        except _ResourceLimit:
            return create_failed_outcome(
                **identity,
                error_code=ManimRenderErrorCode.RESOURCE_LIMIT_EXCEEDED,
                error_message=_RENDER_RESOURCE_ERROR,
                duration_seconds=min(
                    time.monotonic() - started_clock,
                    request.resource_limits.timeout_seconds,
                ),
                completed_at=datetime.now(timezone.utc),
            )
        except (_InvalidGraph, _UnsafeOutput):
            return create_failed_outcome(
                **identity,
                error_code=ManimRenderErrorCode.SECURITY_VIOLATION,
                error_message=ERROR_RENDER_SECURITY_VIOLATION,
                duration_seconds=min(
                    time.monotonic() - started_clock,
                    request.resource_limits.timeout_seconds,
                ),
                completed_at=datetime.now(timezone.utc),
            )
        except Exception:
            if process is not None and process.returncode is None:
                await self._kill_and_reap(process)
            return self._failed(identity, started_clock)

    @staticmethod
    async def _kill_and_reap(process: _Process) -> None:
        pid = getattr(process, "pid", None)
        group_killed = False
        if type(pid) is int and pid > 0:
            try:
                os.killpg(pid, signal.SIGKILL)
                group_killed = True
            except ProcessLookupError:
                group_killed = True
            except OSError:
                group_killed = False
        if not group_killed:
            try:
                process.kill()
            except ProcessLookupError:
                pass
        try:
            await process.wait()
        except (ProcessLookupError, ChildProcessError):
            if process.returncode is None:
                raise

    @staticmethod
    def _failed(
        identity: dict[str, object], started_clock: float
    ) -> ManimRenderOutcome:
        return create_failed_outcome(
            **identity,
            error_code=ManimRenderErrorCode.EXECUTION_FAILED,
            error_message=ERROR_RENDER_EXECUTION_FAILED,
            duration_seconds=min(
                time.monotonic() - started_clock, MAX_TIMEOUT_SECONDS
            ),
            completed_at=datetime.now(timezone.utc),
        )
