#!/usr/bin/env bash
set -euo pipefail

if [ "$#" -ne 0 ]; then
    echo "Error: export-openapi.sh accepts no arguments, got $#" >&2
    exit 2
fi

# Resolve repository root independent of caller location
SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO_ROOT="$(cd "${SCRIPT_DIR}/.." && pwd)"

# Generate unique run ID and resource names
RUN_ID="saraswati-openapi-export-$(date +%s%N 2>/dev/null || date +%s)-$$"
CONTAINER_NAME="${RUN_ID}"
IMAGE_NAME="saraswati-openapi-export:${RUN_ID}"
CONTAINER_PID=

cleanup() {
    local exit_code=$?
    echo "==> Cleaning up Docker resources..." >&2
    # The client can forward TERM to a container that ignores it. Remove the
    # owned container before reaping the client, then stop only our tracked PID.
    docker rm -f -v "${CONTAINER_NAME}" >/dev/null 2>&1 || true
    if [ -n "${CONTAINER_PID:-}" ]; then
        kill -KILL "${CONTAINER_PID}" 2>/dev/null || true
        wait "${CONTAINER_PID}" 2>/dev/null || true
        CONTAINER_PID=
    fi
    docker rmi -f "${IMAGE_NAME}" >/dev/null 2>&1 || true
    exit "${exit_code}"
}

trap cleanup EXIT
trap 'exit 130' INT
trap 'exit 143' TERM

echo "==> Building OpenAPI export Docker image: ${IMAGE_NAME}" >&2
docker build \
    --target test \
    -t "${IMAGE_NAME}" \
    -f "${REPO_ROOT}/backend/Dockerfile" \
    "${REPO_ROOT}" >&2

echo "==> Exporting OpenAPI schema..." >&2
docker run \
    --name "${CONTAINER_NAME}" \
    --network none \
    --rm \
    "${IMAGE_NAME}" \
    python3 -c '
import json
from saraswati_api.main import create_app

app = create_app(allowed_origins=[])
schema = app.openapi()
print(json.dumps(schema, ensure_ascii=True, indent=2, sort_keys=True, allow_nan=False))
' &
CONTAINER_PID=$!

RUN_EXIT=0
wait "${CONTAINER_PID}" || RUN_EXIT=$?
CONTAINER_PID=

if [ "${RUN_EXIT}" -ne 0 ]; then
    exit "${RUN_EXIT}"
fi
