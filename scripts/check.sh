#!/usr/bin/env bash
set -euo pipefail

# Resolve repository root directory independent of caller location
SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO_ROOT="$(cd "${SCRIPT_DIR}/.." && pwd)"

show_help() {
    cat << 'EOF'
Usage: scripts/check.sh <target>

Repeatable root check runner for Saraswati repository.

Available targets:
  frontend       Run frontend checks (npm ci, test, build, cargo fmt) inside frontend/
  api            Run backend API tests inside isolated Docker container
  db             Run database schema migrations and integrity tests inside Docker
  compose        Run Docker Compose lifecycle, health, and persistence tests
  orchestration  Run development worker orchestration tests (Node and Python)
  all            Run all checks sequentially (stops on first failure)
  --help, -h     Show this help message
EOF
}

cleanup() {
    local exit_code=$?
    exit "${exit_code}"
}

trap cleanup EXIT
trap 'exit 130' INT
trap 'exit 143' TERM

check_frontend() {
    echo "========================================================================"
    echo "==> [check: frontend] Running frontend checks..."
    echo "========================================================================"
    (
        cd "${REPO_ROOT}/frontend"
        npm ci
        npm test
        npm run build
        cargo fmt --manifest-path src-tauri/Cargo.toml --check
    )
}

check_api() {
    echo "========================================================================"
    echo "==> [check: api] Running backend API tests in Docker..."
    echo "========================================================================"
    bash "${REPO_ROOT}/backend/test.sh"
}

check_db() {
    echo "========================================================================"
    echo "==> [check: db] Running database checks..."
    echo "========================================================================"
    (
        cd "${REPO_ROOT}/db"
        ./test.sh
    )
}

check_compose() {
    echo "========================================================================"
    echo "==> [check: compose] Running Compose integration checks..."
    echo "========================================================================"
    "${REPO_ROOT}/deploy/test-compose.sh"
}

check_orchestration() {
    echo "========================================================================"
    echo "==> [check: orchestration] Running development worker orchestration tests..."
    echo "========================================================================"
    (
        cd "${REPO_ROOT}"
        node --test "${REPO_ROOT}/scripts/tests/"*.test.mjs
        PYTHONDONTWRITEBYTECODE=1 python3 -m unittest discover -s "${REPO_ROOT}/scripts/tests" -p 'test_*.py'
    )
}

check_all() {
    echo "========================================================================"
    echo "==> Running all checks sequentially..."
    echo "========================================================================"
    check_frontend
    check_api
    check_db
    check_compose
    check_orchestration
    echo "========================================================================"
    echo "==> All checks completed successfully."
    echo "========================================================================"
}

if [ "$#" -ne 1 ]; then
    echo "Error: Expected exactly 1 argument, got $#" >&2
    echo "Usage: $0 {--help|frontend|api|db|compose|orchestration|all}" >&2
    exit 2
fi

case "$1" in
    --help|-h)
        show_help
        exit 0
        ;;
    frontend)
        check_frontend
        ;;
    api)
        check_api
        ;;
    db)
        check_db
        ;;
    compose)
        check_compose
        ;;
    orchestration)
        check_orchestration
        ;;
    all)
        check_all
        ;;
    *)
        echo "Error: Unknown argument '$1'" >&2
        echo "Usage: $0 {--help|frontend|api|db|compose|orchestration|all}" >&2
        exit 2
        ;;
esac
