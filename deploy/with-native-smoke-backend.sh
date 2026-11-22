#!/usr/bin/env bash
set -euo pipefail

# =============================================================================
# Saraswati Isolated Native Smoke Backend Docker Fixture Helper
#
# Purpose:
# Launches an isolated, disposable Docker Compose instance of Saraswati backend
# services (db, migration, api) on loopback with dynamic port allocation and
# pre-seeded synthetic smoke fixtures (account and single concept), then invokes
# a bounded callback command with smoke environment variables and guarantees
# complete teardown of strictly project-specific resources.
#
# Boundaries and Limits:
# - Strictly local Docker Unix socket fixture helper only.
# - Rejects remote DOCKER_HOST and alternate Docker contexts.
# - No GUI, no Tauri runtime, no remote endpoints, TLS, or Tailscale verification.
# - Cleans strictly project-specific containers, volumes, networks, and unique image tags.
#
# Usage:
#   deploy/with-native-smoke-backend.sh -- <command> [args...]
# =============================================================================

# -----------------------------------------------------------------------------
# 1. CLI Argument Parsing and Early Validation (Before Any Resource Allocation)
# -----------------------------------------------------------------------------
if [ $# -lt 2 ]; then
    echo "Usage: $0 -- <command> [args...]" >&2
    exit 2
fi

if [ "$1" != "--" ]; then
    echo "ERROR: First argument must be '--'" >&2
    echo "Usage: $0 -- <command> [args...]" >&2
    exit 2
fi

shift # Remove '--'
CALLBACK_CMD=("$@")

# -----------------------------------------------------------------------------
# 2. Location-Independent Path Resolution
# -----------------------------------------------------------------------------
SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO_ROOT="$(cd "${SCRIPT_DIR}/.." && pwd)"
COMPOSE_CONFIG_FILE="${REPO_ROOT}/compose.yaml"

if [ ! -f "${COMPOSE_CONFIG_FILE}" ]; then
    echo "ERROR: Compose file not found at: ${COMPOSE_CONFIG_FILE}" >&2
    exit 1
fi

# -----------------------------------------------------------------------------
# 3. Local Docker Unix Socket Verification (Reject Remote/Unsafe Endpoints)
# -----------------------------------------------------------------------------
# Honor neither inherited remote DOCKER_HOST nor alternate Docker context
if [ -n "${DOCKER_HOST:-}" ]; then
    if [[ "${DOCKER_HOST}" != unix://* ]]; then
        echo "ERROR: Unsafe remote DOCKER_HOST rejected: '${DOCKER_HOST}'. Only local Docker Unix socket is allowed." >&2
        exit 1
    fi
fi

if [ -n "${DOCKER_CONTEXT:-}" ] && [ "${DOCKER_CONTEXT}" != "default" ]; then
    echo "ERROR: Unsafe alternate DOCKER_CONTEXT rejected: '${DOCKER_CONTEXT}'. Only 'default' context is allowed." >&2
    exit 1
fi

export DOCKER_CONTEXT="default"

DEFAULT_ENDPOINT="$(docker context inspect default --format '{{.Endpoints.docker.Host}}' 2>/dev/null || true)"
if [[ "${DEFAULT_ENDPOINT}" != unix://* ]]; then
    echo "ERROR: Docker default context host is not a local unix socket: '${DEFAULT_ENDPOINT}'" >&2
    exit 1
fi

SOCKET_PATH="${DEFAULT_ENDPOINT#unix://}"
if [ ! -S "${SOCKET_PATH}" ]; then
    echo "ERROR: Docker socket path does not exist or is not a socket: '${SOCKET_PATH}'" >&2
    exit 1
fi

if [ -n "${DOCKER_HOST:-}" ] && [ "${DOCKER_HOST}" != "${DEFAULT_ENDPOINT}" ]; then
    echo "ERROR: DOCKER_HOST must exactly match the default local Docker socket '${DEFAULT_ENDPOINT}'." >&2
    exit 1
fi
export DOCKER_HOST="${DEFAULT_ENDPOINT}"

if ! docker info >/dev/null 2>&1; then
    echo "ERROR: Cannot connect to local Docker daemon via socket '${DOCKER_HOST}'." >&2
    exit 1
fi

# -----------------------------------------------------------------------------
# 4. Disposable Isolation Configuration and Compose Parameterization
# -----------------------------------------------------------------------------
RUN_ID="$(date +%s%N 2>/dev/null | cut -b1-16 || date +%s)_$$"
COMPOSE_PROJECT="saraswati_smoke_${RUN_ID}"
export SARASWATI_IMAGE="saraswati-api:smoke-${RUN_ID}"

# Explicitly fix disposable PostgreSQL credentials and internal DSN
export POSTGRES_USER="saraswati_smoke"
export POSTGRES_PASSWORD="saraswati_smoke_password"
export POSTGRES_DB="saraswati_smoke"
export DATABASE_URL="postgresql+psycopg://${POSTGRES_USER}:${POSTGRES_PASSWORD}@db:5432/${POSTGRES_DB}"

# Explicitly fix loopback bind IP and dynamic port allocation (port 0)
export API_BIND_IP="127.0.0.1"
export API_PORT=0

# Explicitly disable HTTP bootstrap token and set fixed TTL / CORS
export SARASWATI_AUTH_BOOTSTRAP_TOKEN=""
export SARASWATI_AUTH_SESSION_TTL_SECONDS="604800"
export SARASWATI_ALLOWED_ORIGINS='["http://localhost:5173"]'

# Strip any inherited Compose profiles or overrides
export COMPOSE_PROFILES=""
unset COMPOSE_FILE_OVERRIDE
unset COMPOSE_FILE
unset COMPOSE_ENV_FILES

# Fixed local script variables for smoke seeding (never exported)
SMOKE_USERNAME="smoke_test_user"
SMOKE_PASSWORD="SmokeTestPassword123!"
SMOKE_CONCEPT_TITLE="Smoke Synthetic Concept"
SMOKE_CONCEPT_DESC="Synthetic concept seeded for native smoke verification"

# Exact Compose invocation helper
compose() {
    docker compose --env-file /dev/null -f "${COMPOSE_CONFIG_FILE}" -p "${COMPOSE_PROJECT}" "$@"
}

# -----------------------------------------------------------------------------
# 5. Process Tracking and Robust Isolated Teardown Cleanup Handlers
# -----------------------------------------------------------------------------
CURRENT_CHILD_PID=""
RESOURCES_CREATED=0
CLEANED_UP=0

cleanup_resources() {
    if [ "${CLEANED_UP}" -eq 1 ]; then
        return
    fi
    CLEANED_UP=1

    if [ -n "${CURRENT_CHILD_PID:-}" ]; then
        kill -TERM "${CURRENT_CHILD_PID}" 2>/dev/null || true
        for _ in 1 2 3 4 5; do
            if ! kill -0 "${CURRENT_CHILD_PID}" 2>/dev/null; then
                break
            fi
            sleep 0.1 2>/dev/null || sleep 1
        done
        kill -KILL "${CURRENT_CHILD_PID}" 2>/dev/null || true
        wait "${CURRENT_CHILD_PID}" 2>/dev/null || true
        CURRENT_CHILD_PID=""
    fi

    if [ "${RESOURCES_CREATED}" -eq 1 ]; then
        echo "==> [CLEANUP] Tearing down isolated smoke backend resources for: ${COMPOSE_PROJECT}" >&2
        compose down -v --remove-orphans 2>/dev/null || true
        if [ -n "${SARASWATI_IMAGE:-}" ] && [ "${SARASWATI_IMAGE}" != "saraswati-api:local" ]; then
            docker rmi "${SARASWATI_IMAGE}" 2>/dev/null || true
        fi
        echo "==> [CLEANUP] Teardown complete." >&2
    fi
}

on_signal() {
    local sig="$1"
    trap '' INT TERM HUP
    cleanup_resources
    case "${sig}" in
        INT)  exit 130 ;;
        TERM) exit 143 ;;
        HUP)  exit 129 ;;
        *)    exit 1 ;;
    esac
}

on_exit() {
    local exit_code=$?
    cleanup_resources
    exit "${exit_code}"
}

trap 'on_exit' EXIT
trap 'on_signal INT' INT
trap 'on_signal TERM' TERM
trap 'on_signal HUP' HUP

run_tracked() {
    "$@" <&0 &
    CURRENT_CHILD_PID=$!
    local status=0
    wait "${CURRENT_CHILD_PID}" || status=$?
    CURRENT_CHILD_PID=""
    return "${status}"
}

sleep_one() {
    sleep 1 &
    CURRENT_CHILD_PID=$!
    wait "${CURRENT_CHILD_PID}" 2>/dev/null || true
    CURRENT_CHILD_PID=""
}

# -----------------------------------------------------------------------------
# 6. Service Build and Startup
# -----------------------------------------------------------------------------
echo "==> Starting isolated smoke backend Compose project: ${COMPOSE_PROJECT}" >&2
RESOURCES_CREATED=1

if ! run_tracked compose up -d --build; then
    echo "ERROR: 'compose up -d --build' failed." >&2
    exit 1
fi

# -----------------------------------------------------------------------------
# 7. Bounded Readiness Checks (db, migration, api)
# -----------------------------------------------------------------------------
echo "==> Waiting for 'db' service healthcheck..." >&2
DB_READY=0
for _ in $(seq 1 60); do
    HEALTH="$(compose ps --format '{{.Health}}' db 2>/dev/null || true)"
    if [ "${HEALTH}" = "healthy" ]; then
        DB_READY=1
        break
    fi
    sleep_one
done

if [ "${DB_READY}" -ne 1 ]; then
    echo "ERROR: 'db' service did not become healthy within 60 seconds." >&2
    compose logs db >&2 || true
    exit 1
fi

echo "==> Waiting for 'migration' service completion..." >&2
MIGRATION_READY=0
for _ in $(seq 1 60); do
    STATE="$(compose ps -a --format '{{.State}}' migration 2>/dev/null || true)"
    EXIT_CODE="$(compose ps -a --format '{{.ExitCode}}' migration 2>/dev/null || true)"
    if [ "${STATE}" = "exited" ]; then
        if [ "${EXIT_CODE}" = "0" ]; then
            MIGRATION_READY=1
            break
        else
            echo "ERROR: 'migration' container exited with failure code ${EXIT_CODE}." >&2
            compose logs migration >&2 || true
            exit 1
        fi
    fi
    sleep_one
done

if [ "${MIGRATION_READY}" -ne 1 ]; then
    echo "ERROR: 'migration' service did not complete successfully within 60 seconds." >&2
    compose logs migration >&2 || true
    exit 1
fi

echo "==> Waiting for 'api' service healthcheck..." >&2
API_READY=0
for _ in $(seq 1 60); do
    HEALTH="$(compose ps --format '{{.Health}}' api 2>/dev/null || true)"
    if [ "${HEALTH}" = "healthy" ]; then
        API_READY=1
        break
    fi
    sleep_one
done

if [ "${API_READY}" -ne 1 ]; then
    echo "ERROR: 'api' service did not become healthy within 60 seconds." >&2
    compose logs api >&2 || true
    exit 1
fi

# -----------------------------------------------------------------------------
# 8. Dynamic Loopback Port Parsing and Validation
# -----------------------------------------------------------------------------
echo "==> Resolving assigned dynamic loopback API port..." >&2
PORT_OUTPUT="$(compose port api 8000 2>/dev/null || true)"
PORT_OUTPUT="$(echo "${PORT_OUTPUT}" | tr -d '\r')"

NON_EMPTY_LINES="$(echo "${PORT_OUTPUT}" | grep -v '^[[:space:]]*$' || true)"
LINE_COUNT="$(echo "${NON_EMPTY_LINES}" | wc -l)"
if [ -z "${NON_EMPTY_LINES}" ] || [ "${LINE_COUNT}" -ne 1 ]; then
    echo "ERROR: Expected single line from 'compose port api 8000', got: '${PORT_OUTPUT}'" >&2
    exit 1
fi

TRIMMED_PORT="$(echo "${NON_EMPTY_LINES}" | tr -d '[:space:]')"
if [[ ! "${TRIMMED_PORT}" =~ ^127\.0\.0\.1:([0-9]+)$ ]]; then
    echo "ERROR: Port output '${TRIMMED_PORT}' does not match expected single exact '127.0.0.1:<port>' format" >&2
    exit 1
fi

PORT_NUM="${BASH_REMATCH[1]}"
if [ "${PORT_NUM}" -lt 1 ] || [ "${PORT_NUM}" -gt 65535 ]; then
    echo "ERROR: Port '${PORT_NUM}' is out of range 1..65535" >&2
    exit 1
fi

SARASWATI_SMOKE_ORIGIN="http://127.0.0.1:${PORT_NUM}"

# -----------------------------------------------------------------------------
# 9. In-Container Synthetic Seeding (Accepted Repository Primitives)
# -----------------------------------------------------------------------------
echo "==> Seeding isolated smoke test account and synthetic concept in API container..." >&2
if ! run_tracked compose exec -T api python3 - <<EOF
import os
import sys
from sqlalchemy import create_engine
from sqlalchemy.orm import Session
from saraswati_api.auth.security import hash_password
from saraswati_db.auth_repository import AuthRepository
from saraswati_db.graph_repository import GraphRepository

db_url = os.environ.get("DATABASE_URL")
if not db_url:
    print("ERROR: DATABASE_URL not found in container environment", file=sys.stderr)
    sys.exit(1)

try:
    engine = create_engine(db_url)
    with Session(engine) as session:
        with session.begin():
            auth_repo = AuthRepository(session)
            pw_hash = hash_password("${SMOKE_PASSWORD}")
            principal = auth_repo.bootstrap_account("${SMOKE_USERNAME}", pw_hash)
            graph_repo = GraphRepository(session, principal.user_id)
            graph_repo.create_concept("${SMOKE_CONCEPT_TITLE}", "${SMOKE_CONCEPT_DESC}")
except Exception as exc:
    print(f"ERROR: Seeding failed: {exc}", file=sys.stderr)
    sys.exit(1)
EOF
then
    echo "ERROR: In-container database seeding failed." >&2
    exit 1
fi

# -----------------------------------------------------------------------------
# 10. Bounded Host Connectivity Verification
# -----------------------------------------------------------------------------
echo "==> Verifying host connectivity to API /health..." >&2
API_HOST_HEALTHY=0
for _ in $(seq 1 10); do
    if python3 -c "import urllib.request, sys; sys.exit(0 if urllib.request.urlopen('${SARASWATI_SMOKE_ORIGIN}/health', timeout=2).status == 200 else 1)" 2>/dev/null; then
        API_HOST_HEALTHY=1
        break
    fi
    sleep_one
done

if [ "${API_HOST_HEALTHY}" -ne 1 ]; then
    echo "ERROR: API health endpoint at ${SARASWATI_SMOKE_ORIGIN}/health is not reachable from host." >&2
    exit 1
fi

# -----------------------------------------------------------------------------
# 11. Bounded Callback Execution (Max 180s Timeout, Preserved Exit Code)
# -----------------------------------------------------------------------------
echo "==> Executing callback with isolated smoke environment..." >&2
CALLBACK_ENV=(
    "SARASWATI_SMOKE_ORIGIN=${SARASWATI_SMOKE_ORIGIN}"
    "SARASWATI_SMOKE_USERNAME=${SMOKE_USERNAME}"
    "SARASWATI_SMOKE_PASSWORD=${SMOKE_PASSWORD}"
    "SARASWATI_SMOKE_CONCEPT_TITLE=${SMOKE_CONCEPT_TITLE}"
)

CALLBACK_STATUS=0
if command -v timeout >/dev/null 2>&1; then
    run_tracked timeout 180s env -i "${CALLBACK_ENV[@]}" "${CALLBACK_CMD[@]}" || CALLBACK_STATUS=$?
else
    # Fallback bounded watchdog
    env -i "${CALLBACK_ENV[@]}" "${CALLBACK_CMD[@]}" &
    CURRENT_CHILD_PID=$!
    CHILD_PID="${CURRENT_CHILD_PID}"
    (
        sleep 180
        kill -TERM "${CHILD_PID}" 2>/dev/null || true
        sleep 2
        kill -KILL "${CHILD_PID}" 2>/dev/null || true
    ) &
    TIMER_PID=$!
    wait "${CHILD_PID}" || CALLBACK_STATUS=$?
    CURRENT_CHILD_PID=""
    kill -TERM "${TIMER_PID}" 2>/dev/null || true
    wait "${TIMER_PID}" 2>/dev/null || true
fi

exit "${CALLBACK_STATUS}"
