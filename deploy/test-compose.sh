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
# 7. Loopback-only API/database exposure and disposable HTTPS proxy origin.
# 8. Rejection of unsafe forwarded headers and TLS-only proxy access.
# 9. PostgreSQL backup/restore preserves owner-scoped data.
# 10. Isolated teardown of project-specific resources only.
# =============================================================================

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO_ROOT="$(cd "${SCRIPT_DIR}/.." && pwd)"

# Ensure we operate relative to repository root
cd "${REPO_ROOT}"

# Refuse remote Docker endpoints and alternate contexts before creating resources.
if [ -n "${DOCKER_HOST:-}" ] && [[ "${DOCKER_HOST}" != unix://* ]]; then
    echo "ERROR: Remote DOCKER_HOST is not allowed for local deployment checks." >&2
    exit 1
fi
if [ -n "${DOCKER_CONTEXT:-}" ] && [ "${DOCKER_CONTEXT}" != "default" ]; then
    echo "ERROR: Alternate Docker contexts are not allowed for local deployment checks." >&2
    exit 1
fi
export DOCKER_CONTEXT="default"
DEFAULT_DOCKER_ENDPOINT="$(docker context inspect default --format '{{.Endpoints.docker.Host}}' 2>/dev/null || true)"
if [[ "${DEFAULT_DOCKER_ENDPOINT}" != unix://* ]]; then
    echo "ERROR: The default Docker context is not a local Unix socket." >&2
    exit 1
fi
DOCKER_SOCKET_PATH="${DEFAULT_DOCKER_ENDPOINT#unix://}"
if [ ! -S "${DOCKER_SOCKET_PATH}" ]; then
    echo "ERROR: The default local Docker socket is unavailable." >&2
    exit 1
fi
if [ -n "${DOCKER_HOST:-}" ] && [ "${DOCKER_HOST}" != "${DEFAULT_DOCKER_ENDPOINT}" ]; then
    echo "ERROR: DOCKER_HOST must match the default local Docker socket." >&2
    exit 1
fi
export DOCKER_HOST="${DEFAULT_DOCKER_ENDPOINT}"
if ! docker info >/dev/null 2>&1; then
    echo "ERROR: Cannot connect to the default local Docker daemon." >&2
    exit 1
fi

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
export SARASWATI_DOCKER_TARGET="default"
export SARASWATI_AUTH_SESSION_TTL_SECONDS="604800"
export SARASWATI_AUTH_BOOTSTRAP_TOKEN=""
export COMPOSE_PROFILES=""
unset COMPOSE_FILE

TEST_TMP_DIR="$(mktemp -d "${TMPDIR:-/tmp}/saraswati-compose-test.XXXXXX")"
export REMOTE_PROXY_CONFIG_FILE="${TEST_TMP_DIR}/nginx.conf"
export REMOTE_PROXY_TLS_CERT_FILE="${TEST_TMP_DIR}/server.crt"
export REMOTE_PROXY_TLS_KEY_FILE="${TEST_TMP_DIR}/server.key"
BACKUP_FILE="${TEST_TMP_DIR}/database.dump"

# Compose wrapper invoking Docker Compose in strict isolation
compose() {
    docker compose --env-file /dev/null -f "${REPO_ROOT}/compose.yaml" -p "${COMPOSE_PROJECT}" "$@"
}

compose_remote_like() {
    compose --profile remote-like "$@"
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
    compose_remote_like down -v --remove-orphans 2>/dev/null || true
    if [ -n "${SARASWATI_IMAGE:-}" ] && [ "${SARASWATI_IMAGE}" != "saraswati-api:local" ]; then
        docker rmi "${SARASWATI_IMAGE}" 2>/dev/null || true
    fi
    rm -rf "${TEST_TMP_DIR}"
    echo "==> [CLEANUP] Done."
    exit "${exit_code}"
}
trap cleanup EXIT INT TERM

openssl req -x509 -newkey rsa:2048 -nodes -days 1 \
    -keyout "${REMOTE_PROXY_TLS_KEY_FILE}" \
    -out "${REMOTE_PROXY_TLS_CERT_FILE}" \
    -subj "/CN=remote-like.test" \
    -addext "subjectAltName=DNS:remote-like.test" >/dev/null 2>&1
chmod 600 "${REMOTE_PROXY_TLS_KEY_FILE}"
cat >"${REMOTE_PROXY_CONFIG_FILE}" <<'NGINX'
server {
    listen 443 ssl;
    server_name remote-like.test;

    ssl_certificate /etc/nginx/server.crt;
    ssl_certificate_key /etc/nginx/server.key;
    ssl_protocols TLSv1.2 TLSv1.3;

    location / {
        proxy_pass http://api:8000;
        proxy_set_header Host $host;
        proxy_set_header X-Real-IP $remote_addr;
        proxy_set_header X-Forwarded-For $remote_addr;
        proxy_set_header X-Forwarded-Proto $scheme;
        proxy_set_header Forwarded "";
    }
}
NGINX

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
import shutil
import sys

expected_ttl = "604800"
expected_bootstrap = ""

actual_ttl = os.environ.get("SARASWATI_AUTH_SESSION_TTL_SECONDS")
actual_bootstrap = os.environ.get("SARASWATI_AUTH_BOOTSTRAP_TOKEN")
manim_executable = os.environ.get("SARASWATI_MANIM_EXECUTABLE")

if (
    actual_ttl != expected_ttl
    or actual_bootstrap != expected_bootstrap
    or manim_executable is not None
    or shutil.which("manim") is not None
):
    print("ERROR: Authentication or default renderer configuration mismatch.", file=sys.stderr)
    sys.exit(1)

print("SUCCESS: Authentication and default renderer-disabled configuration verified.")
'

# -----------------------------------------------------------------------------
# 7. Verify Migration Revision & Schema Tables in PostgreSQL
# -----------------------------------------------------------------------------
echo "==> Verifying Alembic migration revision in PostgreSQL..."
VERSION_NUM=$(compose exec -T db psql -U saraswati -d saraswati -t -A -c "
SELECT version_num FROM alembic_version;
")
echo "Observed Alembic revision: ${VERSION_NUM}"

EXPECTED_VERSION="20261129_0010"
if [ "${VERSION_NUM}" != "${EXPECTED_VERSION}" ]; then
    echo "ERROR: Expected migration version '${EXPECTED_VERSION}', found '${VERSION_NUM}'."
    exit 1
fi

echo "==> Verifying core schema tables in PostgreSQL..."
TABLE_COUNT=$(compose exec -T db psql -U saraswati -d saraswati -t -A -c "
SELECT count(*) FROM information_schema.tables
WHERE table_schema = 'public'
  AND table_name IN ('users', 'concepts', 'concept_edges', 'lesson_plans', 'lesson_plan_memberships', 'learner_states', 'teaching_sessions');
")
echo "Core schema tables found: ${TABLE_COUNT} / 7"
if [ "${TABLE_COUNT}" -lt 7 ]; then
    echo "ERROR: Expected at least 7 core schema tables, found ${TABLE_COUNT}."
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

# -----------------------------------------------------------------------------
# 9. Verify Loopback-Only API and Unpublished Database Ports
# -----------------------------------------------------------------------------
echo "==> Verifying API is published only on loopback and database has no host port..."
API_PORT_OUTPUT="$(compose port api 8000 | tr -d '\r')"
if [[ ! "${API_PORT_OUTPUT}" =~ ^127\.0\.0\.1:[0-9]+$ ]]; then
    echo "ERROR: API published outside loopback or has an invalid mapping: '${API_PORT_OUTPUT}'."
    exit 1
fi

DB_CONTAINER_ID="$(compose ps -q db)"
DB_PUBLISHED_PORTS="$(docker inspect --format '{{json .NetworkSettings.Ports}}' "${DB_CONTAINER_ID}")"
if [[ "${DB_PUBLISHED_PORTS}" != *'"5432/tcp":null'* ]]; then
    echo "ERROR: Database port is published to the host: ${DB_PUBLISHED_PORTS}"
    exit 1
fi

# -----------------------------------------------------------------------------
# 10. Verify HTTPS-Only Local Proxy and Unsafe Forwarded Header Rejection
# -----------------------------------------------------------------------------
echo "==> Starting disposable loopback TLS proxy..."
compose_remote_like up -d remote_proxy
PROXY_PORT_OUTPUT="$(compose_remote_like port remote_proxy 443 | tr -d '\r')"
if [[ ! "${PROXY_PORT_OUTPUT}" =~ ^127\.0\.0\.1:([0-9]+)$ ]]; then
    echo "ERROR: TLS proxy is not published only on loopback: '${PROXY_PORT_OUTPUT}'."
    exit 1
fi
PROXY_PORT="${BASH_REMATCH[1]}"

PROXY_READY=0
for _ in $(seq 1 20); do
    if curl --silent --show-error --fail --max-time 2 \
        --cacert "${REMOTE_PROXY_TLS_CERT_FILE}" \
        --resolve "remote-like.test:${PROXY_PORT}:127.0.0.1" \
        "https://remote-like.test:${PROXY_PORT}/health" >/dev/null 2>&1; then
        PROXY_READY=1
        break
    fi
    sleep 1
done
if [ "${PROXY_READY}" -ne 1 ]; then
    echo "ERROR: Local TLS proxy did not serve a certificate-verified HTTPS health response."
    compose_remote_like logs remote_proxy
    exit 1
fi

# Bringing up the optional proxy may cause Compose to reconcile/recreate the API
# service. Refresh the ephemeral host port before issuing direct API requests.
API_PORT_OUTPUT="$(compose port api 8000 | tr -d '\r')"
if [[ ! "${API_PORT_OUTPUT}" =~ ^127\.0\.0\.1:[0-9]+$ ]]; then
    echo "ERROR: API lost its loopback-only host mapping after starting the TLS proxy: '${API_PORT_OUTPUT}'."
    exit 1
fi

echo "==> Verifying plaintext HTTP cannot use the HTTPS-only proxy listener..."
if curl --silent --show-error --fail --max-time 3 \
    --resolve "remote-like.test:${PROXY_PORT}:127.0.0.1" \
    "http://remote-like.test:${PROXY_PORT}/health" >/dev/null 2>&1; then
    echo "ERROR: Plaintext HTTP unexpectedly succeeded on the TLS-only proxy port."
    exit 1
fi

echo "==> Verifying forged forwarded headers do not control API peer rate limiting..."
FORGED_PEER_ONE="198.51.100.71"
FORGED_PEER_TWO="198.51.100.72"
FORGED_DIGEST_ONE="$(printf 'saraswati-auth:peer:v1:%s' "${FORGED_PEER_ONE}" | sha256sum | cut -d' ' -f1)"
FORGED_DIGEST_TWO="$(printf 'saraswati-auth:peer:v1:%s' "${FORGED_PEER_TWO}" | sha256sum | cut -d' ' -f1)"
for forged_peer in "${FORGED_PEER_ONE}" "${FORGED_PEER_TWO}"; do
    LOGIN_STATUS="$(curl --silent --show-error --output /dev/null --write-out '%{http_code}' \
        --max-time 5 \
        -H "X-Forwarded-For: ${forged_peer}" \
        -H "X-Real-IP: ${forged_peer}" \
        -H "X-Forwarded-Proto: https" \
        -H "Forwarded: for=${forged_peer};proto=https" \
        -H "Content-Type: application/json" \
        --data '{"username":"header_fixture","password":"InvalidFixturePassword123!"}' \
        "http://${API_PORT_OUTPUT}/api/v1/auth/login")"
    if [ "${LOGIN_STATUS}" != "401" ]; then
        echo "ERROR: Expected synthetic invalid login to return 401, got ${LOGIN_STATUS}."
        exit 1
    fi

    PROXY_LOGIN_STATUS="$(curl --silent --show-error --output /dev/null --write-out '%{http_code}' \
        --max-time 5 \
        --cacert "${REMOTE_PROXY_TLS_CERT_FILE}" \
        --resolve "remote-like.test:${PROXY_PORT}:127.0.0.1" \
        -H "X-Forwarded-For: ${forged_peer}" \
        -H "X-Real-IP: ${forged_peer}" \
        -H "X-Forwarded-Proto: http" \
        -H "Forwarded: for=${forged_peer};proto=http" \
        -H "Content-Type: application/json" \
        --data '{"username":"header_fixture","password":"InvalidFixturePassword123!"}' \
        "https://remote-like.test:${PROXY_PORT}/api/v1/auth/login")"
    if [ "${PROXY_LOGIN_STATUS}" != "401" ]; then
        echo "ERROR: Expected proxied synthetic invalid login to return 401, got ${PROXY_LOGIN_STATUS}."
        exit 1
    fi
done

FORGED_PEER_BUCKETS="$(compose exec -T db psql -U saraswati -d saraswati -t -A -c "
SELECT count(*) FROM auth_rate_limit_buckets
WHERE kind = 'peer'
  AND subject_digest IN ('${FORGED_DIGEST_ONE}', '${FORGED_DIGEST_TWO}');
")"
if [ "${FORGED_PEER_BUCKETS}" != "0" ]; then
    echo "ERROR: Forged forwarded peer addresses created authentication rate-limit buckets."
    exit 1
fi

# -----------------------------------------------------------------------------
# 11. Verify PostgreSQL Backup and Restore Preserve Owner-Scoped Rows
# -----------------------------------------------------------------------------
OWNER_ONE="00000000-0000-0000-0000-000000000051"
OWNER_TWO="00000000-0000-0000-0000-000000000052"
CONCEPT_ONE="00000000-0000-0000-0000-000000000061"
CONCEPT_TWO="00000000-0000-0000-0000-000000000062"
echo "==> Seeding disposable concepts for two distinct owners..."
compose exec -T db psql -v ON_ERROR_STOP=1 -U saraswati -d saraswati -c "
INSERT INTO users (id) VALUES ('${OWNER_ONE}'), ('${OWNER_TWO}');
INSERT INTO concepts (id, owner_id, title) VALUES
    ('${CONCEPT_ONE}', '${OWNER_ONE}', 'backup-owner-one'),
    ('${CONCEPT_TWO}', '${OWNER_TWO}', 'backup-owner-two');
"

EXPECTED_OWNER_COUNTS="${OWNER_ONE}:1
${OWNER_TWO}:1"
OWNER_COUNTS="$(compose exec -T db psql -U saraswati -d saraswati -t -A -c "
SELECT owner_id::text || ':' || count(*)
FROM concepts
WHERE owner_id IN ('${OWNER_ONE}', '${OWNER_TWO}')
GROUP BY owner_id ORDER BY owner_id;
")"
if [ "${OWNER_COUNTS}" != "${EXPECTED_OWNER_COUNTS}" ]; then
    echo "ERROR: Owner-scoped fixture rows were not stored as expected."
    exit 1
fi

echo "==> Backing up and restoring disposable PostgreSQL data..."
compose exec -T db pg_dump -U saraswati -d saraswati --format=custom >"${BACKUP_FILE}"
compose exec -T db createdb -U saraswati saraswati_restore
compose exec -T db pg_restore -U saraswati -d saraswati_restore <"${BACKUP_FILE}"
RESTORED_OWNER_COUNTS="$(compose exec -T db psql -U saraswati -d saraswati_restore -t -A -c "
SELECT owner_id::text || ':' || count(*)
FROM concepts
WHERE owner_id IN ('${OWNER_ONE}', '${OWNER_TWO}')
GROUP BY owner_id ORDER BY owner_id;
")"
if [ "${RESTORED_OWNER_COUNTS}" != "${EXPECTED_OWNER_COUNTS}" ]; then
    echo "ERROR: Backup/restore did not preserve owner-scoped concept rows."
    exit 1
fi

echo "========================================================================"
echo "All local Compose lifecycle, origin, exposure, backup, and recovery checks PASSED!"
echo "========================================================================"
