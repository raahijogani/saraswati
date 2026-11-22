#!/usr/bin/env bash
set -euo pipefail

# =============================================================================
# Saraswati Docker Compose Integration and Lifecycle Test
#
# Validates:
# 1. Clean build and startup using Compose.
# 2. Sequential migration execution before API service readiness.
# 3. In-container API health check via Python urllib (no host dependencies).
# 4. In-container authentication configuration environment variables match expected defaults.
# 5. Database schema migration version and table existence.
# 6. Service restart and persistent named volume data retention.
# 7. Isolated teardown of project-specific resources only.
# =============================================================================

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO_ROOT="$(cd "${SCRIPT_DIR}/.." && pwd)"

# Ensure we operate relative to repository root
cd "${REPO_ROOT}"

# Generate a unique Compose project name and project-specific image tag for complete isolation
RUN_ID="$(date +%s%N | cut -b1-16)"
COMPOSE_PROJECT="saraswati_test_${RUN_ID}"
export SARASWATI_IMAGE="saraswati-api:test-${RUN_ID}"

# Explicitly isolate test environment from developer/host state:
# Prevent inheriting caller's database credentials, remote DSNs, or compose profiles
export POSTGRES_USER="saraswati"
export POSTGRES_PASSWORD="saraswati"
export POSTGRES_DB="saraswati"
export DATABASE_URL="postgresql+psycopg://saraswati:saraswati@db:5432/saraswati"
export API_PORT=0
export API_BIND_IP="127.0.0.1"
export SARASWATI_AUTH_SESSION_TTL_SECONDS="604800"
export SARASWATI_AUTH_BOOTSTRAP_TOKEN=""
export COMPOSE_PROFILES=""
unset COMPOSE_FILE

# Compose wrapper invoking Docker Compose in strict isolation
compose() {
    docker compose --env-file /dev/null -f "${REPO_ROOT}/compose.yaml" -p "${COMPOSE_PROJECT}" "$@"
}

echo "========================================================================"
echo "Saraswati Compose Test Runner"
echo "Project Name: ${COMPOSE_PROJECT}"
echo "Image Tag:    ${SARASWATI_IMAGE}"
echo "Repository Root: ${REPO_ROOT}"
echo "========================================================================"

# Cleanup trap to remove ONLY this test run's containers, networks, volumes, and unique image tag
cleanup() {
    local exit_code=$?
    echo ""
    echo "==> [CLEANUP] Tearing down isolated test resources for: ${COMPOSE_PROJECT}"
    compose down -v --remove-orphans 2>/dev/null || true
    if [ -n "${SARASWATI_IMAGE:-}" ] && [ "${SARASWATI_IMAGE}" != "saraswati-api:local" ]; then
        docker rmi "${SARASWATI_IMAGE}" 2>/dev/null || true
    fi
    echo "==> [CLEANUP] Done."
    exit "${exit_code}"
}
trap cleanup EXIT INT TERM

# -----------------------------------------------------------------------------
# 1. Build and Start Services
# -----------------------------------------------------------------------------
echo "==> Building images and launching containers..."
if ! compose up -d --build; then
    echo "ERROR: 'compose up -d --build' failed. Check Docker registry or build errors above."
    exit 1
fi

# -----------------------------------------------------------------------------
# 2. Bounded Readiness Wait for PostgreSQL (db)
# -----------------------------------------------------------------------------
echo "==> Waiting for 'db' service healthcheck..."
DB_READY=0
for i in $(seq 1 30); do
    HEALTH=$(compose ps --format '{{.Health}}' db 2>/dev/null || true)
    if [ "${HEALTH}" = "healthy" ]; then
        DB_READY=1
        break
    fi
    sleep 1
done

if [ "${DB_READY}" -ne 1 ]; then
    echo "ERROR: 'db' service did not become healthy within 30 seconds."
    compose logs db
    exit 1
fi
echo "==> 'db' service is healthy."

# -----------------------------------------------------------------------------
# 3. Bounded Wait for Migration One-Shot Completion
# -----------------------------------------------------------------------------
echo "==> Waiting for 'migration' service completion..."
MIGRATION_READY=0
for i in $(seq 1 40); do
    STATE=$(compose ps -a --format '{{.State}}' migration 2>/dev/null || true)
    EXIT_CODE=$(compose ps -a --format '{{.ExitCode}}' migration 2>/dev/null || true)
    if [ "${STATE}" = "exited" ]; then
        if [ "${EXIT_CODE}" = "0" ]; then
            MIGRATION_READY=1
            break
        else
            echo "ERROR: 'migration' container exited with failure code ${EXIT_CODE}."
            compose logs migration
            exit 1
        fi
    fi
    sleep 1
done

if [ "${MIGRATION_READY}" -ne 1 ]; then
    echo "ERROR: 'migration' service did not complete successfully within 40 seconds."
    compose logs migration
    exit 1
fi
echo "==> 'migration' service completed successfully."

# -----------------------------------------------------------------------------
# 4. Bounded Readiness Wait for FastAPI (api)
# -----------------------------------------------------------------------------
echo "==> Waiting for 'api' service healthcheck..."
API_READY=0
for i in $(seq 1 30); do
    HEALTH=$(compose ps --format '{{.Health}}' api 2>/dev/null || true)
    if [ "${HEALTH}" = "healthy" ]; then
        API_READY=1
        break
    fi
    sleep 1
done

if [ "${API_READY}" -ne 1 ]; then
    echo "ERROR: 'api' service did not become healthy within 30 seconds."
    compose logs api
    exit 1
fi
echo "==> 'api' service is healthy."

# -----------------------------------------------------------------------------
# 5. Check API Health via Python urllib INSIDE API Container
# -----------------------------------------------------------------------------
echo "==> Verifying GET /health inside the 'api' container using Python urllib..."
compose exec -T api python3 -c '
import urllib.request
import json
import sys

url = "http://localhost:8000/health"
try:
    req = urllib.request.Request(url, method="GET")
    with urllib.request.urlopen(req, timeout=5) as resp:
        if resp.status != 200:
            print(f"ERROR: Expected status 200, got {resp.status}", file=sys.stderr)
            sys.exit(1)
        body = json.loads(resp.read().decode("utf-8"))
        if body.get("status") != "ok":
            print(f"ERROR: Unexpected payload: {body}", file=sys.stderr)
            sys.exit(1)
        print(f"SUCCESS: Health endpoint returned HTTP {resp.status} - {body}")
except Exception as exc:
    print(f"ERROR: Health check request failed: {exc}", file=sys.stderr)
    sys.exit(1)
'

# -----------------------------------------------------------------------------
# 6. Verify Authentication Environment Configuration in API Container
# -----------------------------------------------------------------------------
echo "==> Verifying auth environment variables inside the 'api' container..."
compose exec -T api python3 -c '
import os
import sys

expected_ttl = "604800"
expected_bootstrap = ""

actual_ttl = os.environ.get("SARASWATI_AUTH_SESSION_TTL_SECONDS")
actual_bootstrap = os.environ.get("SARASWATI_AUTH_BOOTSTRAP_TOKEN")

if actual_ttl != expected_ttl or actual_bootstrap != expected_bootstrap:
    print("ERROR: Authentication environment variables mismatch.", file=sys.stderr)
    sys.exit(1)

print("SUCCESS: Authentication environment variables verified.")
'

# -----------------------------------------------------------------------------
# 7. Verify Migration Revision & Schema Tables in PostgreSQL
# -----------------------------------------------------------------------------
echo "==> Verifying Alembic migration revision in PostgreSQL..."
VERSION_NUM=$(compose exec -T db psql -U saraswati -d saraswati -t -A -c "
SELECT version_num FROM alembic_version;
")
echo "Observed Alembic revision: ${VERSION_NUM}"

EXPECTED_VERSION="20261122_0005"
if [ "${VERSION_NUM}" != "${EXPECTED_VERSION}" ]; then
    echo "ERROR: Expected migration version '${EXPECTED_VERSION}', found '${VERSION_NUM}'."
    exit 1
fi

echo "==> Verifying core schema tables in PostgreSQL..."
TABLE_COUNT=$(compose exec -T db psql -U saraswati -d saraswati -t -A -c "
SELECT count(*) FROM information_schema.tables
WHERE table_schema = 'public'
  AND table_name IN ('users', 'concepts', 'concept_edges', 'lesson_plans', 'lesson_plan_memberships', 'learner_states');
")
echo "Core schema tables found: ${TABLE_COUNT} / 6"
if [ "${TABLE_COUNT}" -lt 6 ]; then
    echo "ERROR: Expected at least 6 core schema tables, found ${TABLE_COUNT}."
    exit 1
fi

# -----------------------------------------------------------------------------
# 8. Restart Persistence Test: Insert DB row and document-volume marker,
#    restart services, and verify both survive.
# -----------------------------------------------------------------------------
TEST_USER_ID="00000000-0000-0000-0000-000000000042"
echo "==> Writing a marker through the API container's private document volume..."
compose exec -T api python3 -c '
from pathlib import Path
import os

root = Path(os.environ["SARASWATI_DOCUMENT_STORAGE_ROOT"])
marker = root / ".compose-persistence-marker"
marker.write_text("compose-document-volume-marker", encoding="ascii")
if marker.read_text(encoding="ascii") != "compose-document-volume-marker":
    raise SystemExit("ERROR: document volume marker write/read failed")
print("SUCCESS: private document volume accepts writes as appuser.")
'
echo "==> Inserting test row into 'users' table (${TEST_USER_ID})..."
compose exec -T db psql -U saraswati -d saraswati -c "
INSERT INTO users (id) VALUES ('${TEST_USER_ID}');
"

echo "==> Restarting compose services..."
compose restart

echo "==> Waiting for 'db' to recover healthy status after restart..."
DB_RESTART_READY=0
for i in $(seq 1 30); do
    HEALTH=$(compose ps --format '{{.Health}}' db 2>/dev/null || true)
    if [ "${HEALTH}" = "healthy" ]; then
        DB_RESTART_READY=1
        break
    fi
    sleep 1
done

if [ "${DB_RESTART_READY}" -ne 1 ]; then
    echo "ERROR: 'db' service did not recover healthy state within 30s after restart."
    compose logs db
    exit 1
fi

echo "==> Waiting for 'api' to recover healthy status after restart..."
API_RESTART_READY=0
for i in $(seq 1 30); do
    HEALTH=$(compose ps --format '{{.Health}}' api 2>/dev/null || true)
    if [ "${HEALTH}" = "healthy" ]; then
        API_RESTART_READY=1
        break
    fi
    sleep 1
done

if [ "${API_RESTART_READY}" -ne 1 ]; then
    echo "ERROR: 'api' service did not recover healthy state within 30s after restart."
    compose logs api
    exit 1
fi

echo "==> Verifying test row persistence in PostgreSQL across restart..."
ROW_COUNT=$(compose exec -T db psql -U saraswati -d saraswati -t -A -c "
SELECT count(*) FROM users WHERE id = '${TEST_USER_ID}';
")
echo "Rows found for test user ID: ${ROW_COUNT}"

if [ "${ROW_COUNT}" != "1" ]; then
    echo "ERROR: Test row did not persist across restart! Count: ${ROW_COUNT}"
    exit 1
fi
echo "==> Persistence verified: test row survived service restart."
echo "==> Verifying private document volume marker survived service restart..."
compose exec -T api python3 -c '
from pathlib import Path
import os

marker = Path(os.environ["SARASWATI_DOCUMENT_STORAGE_ROOT"]) / ".compose-persistence-marker"
if marker.read_text(encoding="ascii") != "compose-document-volume-marker":
    raise SystemExit("ERROR: document volume marker did not persist across restart")
print("SUCCESS: private document volume marker survived service restart.")
'

echo "========================================================================"
echo "All Compose lifecycle, health, migration, and persistence checks PASSED!"
echo "========================================================================"
