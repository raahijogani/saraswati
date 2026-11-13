#!/usr/bin/env bash
set -euo pipefail

# Resolve repository root independent of caller location
SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO_ROOT="$(cd "${SCRIPT_DIR}/.." && pwd)"

# Generate unique run ID and resource names
RUN_ID="saraswati-api-test-$(date +%s%N 2>/dev/null || date +%s)-$$"
NETWORK_NAME="${RUN_ID}-net"
PG_CONTAINER="${RUN_ID}-pg"
API_CONTAINER="${RUN_ID}-api"
IMAGE_NAME="saraswati-api-test:${RUN_ID}"
API_PID=

# Ignore and do not inherit any host-provided database connection variables
unset DATABASE_URL PGHOST PGPORT PGUSER PGPASSWORD PGDATABASE PGCONNECT_TIMEOUT

PG_USER="saraswati"
PG_PASSWORD="saraswati"
PG_DB="saraswati"
DATABASE_URL="postgresql+psycopg://${PG_USER}:${PG_PASSWORD}@${PG_CONTAINER}:5432/${PG_DB}"

cleanup() {
    local exit_code=$?
    echo "==> Cleaning up Docker resources..."
    # The client can forward TERM to a container that ignores it. Remove the
    # owned containers before reaping the client, then stop only our tracked PID.
    docker rm -f -v "${API_CONTAINER}" >/dev/null 2>&1 || true
    docker rm -f -v "${PG_CONTAINER}" >/dev/null 2>&1 || true
    if [ -n "${API_PID:-}" ]; then
        kill -KILL "${API_PID}" 2>/dev/null || true
        wait "${API_PID}" 2>/dev/null || true
        API_PID=
    fi
    docker network rm "${NETWORK_NAME}" >/dev/null 2>&1 || true
    docker rmi -f "${IMAGE_NAME}" >/dev/null 2>&1 || true
    exit "${exit_code}"
}

trap cleanup EXIT
trap 'exit 130' INT
trap 'exit 143' TERM

echo "==> Building API test Docker image: ${IMAGE_NAME}"
docker build \
    --target test \
    -t "${IMAGE_NAME}" \
    -f "${REPO_ROOT}/backend/Dockerfile" \
    "${REPO_ROOT}"

echo "==> Creating disposable Docker network: ${NETWORK_NAME}"
docker network create "${NETWORK_NAME}"

echo "==> Starting PostgreSQL 16 container: ${PG_CONTAINER}"
docker run -d \
    --rm \
    --name "${PG_CONTAINER}" \
    --network "${NETWORK_NAME}" \
    --tmpfs /var/lib/postgresql/data \
    -e POSTGRES_USER="${PG_USER}" \
    -e POSTGRES_PASSWORD="${PG_PASSWORD}" \
    -e POSTGRES_DB="${PG_DB}" \
    postgres:16-alpine

echo "==> Waiting for PostgreSQL readiness..."
READY=0
for i in {1..40}; do
    if docker exec "${PG_CONTAINER}" pg_isready -U "${PG_USER}" -d "${PG_DB}" >/dev/null 2>&1; then
        READY=1
        break
    fi
    sleep 0.25
done

if [ "${READY}" -ne 1 ]; then
    echo "ERROR: PostgreSQL failed to become ready within timeout." >&2
    exit 1
fi
echo "==> PostgreSQL is ready."

echo "==> Running database migrations and API tests..."
docker run \
    --name "${API_CONTAINER}" \
    --network "${NETWORK_NAME}" \
    -e DATABASE_URL="${DATABASE_URL}" \
    "${IMAGE_NAME}" \
    sh -c 'cd /app/db && alembic upgrade head && cd /app/backend && pytest -v' &
API_PID=$!

API_EXIT=0
wait "${API_PID}" || API_EXIT=$?
API_PID=

if [ "${API_EXIT}" -ne 0 ]; then
    exit "${API_EXIT}"
fi

echo "==> All backend API tests and migrations passed successfully!"
