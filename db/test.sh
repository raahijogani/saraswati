#!/usr/bin/env bash
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
cd "${SCRIPT_DIR}"

# Generate unique run ID and names with prefix saraswati-schema-foundation
RUN_ID="saraswati-schema-foundation-$(date +%s%N | cut -b1-16)"
NETWORK_NAME="${RUN_ID}-net"
PG_CONTAINER="${RUN_ID}-pg"
IMAGE_NAME="${RUN_ID}-img"

cleanup() {
    echo "==> Cleaning up Docker resources..."
    docker rm -f "${PG_CONTAINER}" 2>/dev/null || true
    docker network rm "${NETWORK_NAME}" 2>/dev/null || true
    docker rmi -f "${IMAGE_NAME}" 2>/dev/null || true
}
trap cleanup EXIT INT TERM

echo "==> Creating disposable Docker network: ${NETWORK_NAME}"
docker network create "${NETWORK_NAME}"

echo "==> Starting PostgreSQL 16 container: ${PG_CONTAINER}"
docker run -d \
    --name "${PG_CONTAINER}" \
    --network "${NETWORK_NAME}" \
    -e POSTGRES_USER=saraswati \
    -e POSTGRES_PASSWORD=saraswati \
    -e POSTGRES_DB=saraswati \
    postgres:16-alpine

echo "==> Waiting for PostgreSQL readiness..."
READY=0
for i in {1..30}; do
    if docker exec "${PG_CONTAINER}" pg_isready -U saraswati -d saraswati >/dev/null 2>&1; then
        READY=1
        break
    fi
    sleep 1
done

if [ "$READY" -ne 1 ]; then
    echo "ERROR: PostgreSQL failed to become ready in 30 seconds."
    exit 1
fi
echo "==> PostgreSQL is ready."

echo "==> Building test Docker image: ${IMAGE_NAME}"
docker build -t "${IMAGE_NAME}" -f Dockerfile.test .

DATABASE_URL="postgresql+psycopg://saraswati:saraswati@${PG_CONTAINER}:5432/saraswati"

echo "==> Running Alembic migration UPGRADE (head)..."
docker run --rm \
    --network "${NETWORK_NAME}" \
    -e DATABASE_URL="${DATABASE_URL}" \
    "${IMAGE_NAME}" \
    alembic upgrade head

echo "==> Running Alembic migration DOWNGRADE (base)..."
docker run --rm \
    --network "${NETWORK_NAME}" \
    -e DATABASE_URL="${DATABASE_URL}" \
    "${IMAGE_NAME}" \
    alembic downgrade base

echo "==> Running Alembic migration RE-UPGRADE (head)..."
docker run --rm \
    --network "${NETWORK_NAME}" \
    -e DATABASE_URL="${DATABASE_URL}" \
    "${IMAGE_NAME}" \
    alembic upgrade head

echo "==> Running integrity tests..."
docker run --rm \
    --network "${NETWORK_NAME}" \
    -e DATABASE_URL="${DATABASE_URL}" \
    "${IMAGE_NAME}" \
    pytest -v

echo "==> All schema, migration, and integrity tests passed successfully!"
