#!/usr/bin/env bash
set -euo pipefail

IMAGE="${SARASWATI_IMAGE:-saraswati-api:local}"

if ! docker image inspect "${IMAGE}" >/dev/null 2>&1; then
    echo "ERROR: image '${IMAGE}' is not present; build the selected Compose image first." >&2
    exit 1
fi

IMAGE_ENV="$(docker image inspect --format '{{range .Config.Env}}{{println .}}{{end}}' "${IMAGE}")"
if ! grep -Fxq "SARASWATI_MANIM_EXECUTABLE=/opt/saraswati-manim/bin/manim" <<<"${IMAGE_ENV}"; then
    echo "SKIP: image '${IMAGE}' is the default renderer-disabled image; no Manim render was attempted."
    exit 0
fi

echo "==> Rendering a synthetic validated graph with '${IMAGE}'..."
docker run --rm -i \
    --network none \
    --memory 2g \
    --cpus 2 \
    --pids-limit 128 \
    --entrypoint python3 \
    "${IMAGE}" - <<'PY'
import asyncio
import hashlib
import json
import os
import re
from uuid import UUID

from saraswati_api.manim_render_contract import (
    ManimRenderStatus,
    ManimResourceLimits,
    create_manim_render_request,
)
from saraswati_api.manim_renderer import ManimRenderer

assert os.geteuid() != 0, "Manim smoke must run as a non-root user"
executable = os.environ.get("SARASWATI_MANIM_EXECUTABLE")
assert executable == "/opt/saraswati-manim/bin/manim"
assert os.path.isfile(executable) and os.access(executable, os.X_OK)

request = create_manim_render_request(
    job_id=UUID("33333333-3333-4333-8333-333333333333"),
    owner_id=UUID("11111111-1111-4111-8111-111111111111"),
    artifact_id=UUID("22222222-2222-4222-8222-222222222222"),
    scene_kind="graph",
    title="Synthetic graph renderer smoke",
    description="A fixed-template renderer smoke test.",
    scene_parameters={
        "nodes": ["input", "output"],
        "edges": [["input", "output"]],
        "directed": True,
        "labels": {"input": "Input", "output": "Output"},
    },
    resource_limits=ManimResourceLimits(
        duration_seconds=2.0,
        width=640,
        height=360,
        fps=15,
        frame_count=30,
        output_bytes=5_000_000,
        timeout_seconds=30.0,
    ),
    provenance=("synthetic-smoke",),
)
outcome = asyncio.run(ManimRenderer(executable).render(request))
assert outcome.status is ManimRenderStatus.COMPLETED, outcome.error_message
media = outcome.media
assert media is not None
assert media.media_type == "video/mp4"
assert 0 < media.byte_size <= request.resource_limits.output_bytes
assert re.fullmatch(r"[0-9a-f]{64}", media.sha256_digest)
assert media.sha256_digest != hashlib.sha256(b"").hexdigest()
assert (media.width, media.height, media.fps) == (640, 360, 15)
assert 0 < media.frame_count <= request.resource_limits.frame_count
assert 0 < media.duration_seconds <= request.resource_limits.duration_seconds + 1 / media.fps
print(json.dumps(media.to_dict(), sort_keys=True))
PY

echo "==> Real Manim MP4 smoke passed."
