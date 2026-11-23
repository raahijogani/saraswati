# Saraswati Deployment & Docker Compose Infrastructure

This directory documents and validates the containerized backend topology for Saraswati.

## Architecture Overview

The local Docker Compose setup (`compose.yaml` at repository root) defines a resilient, keyboard-first, learning-application backend environment consisting of three interdependent services:

```
+-------------------------------------------------------------+
|                      Docker Compose                         |
|                                                             |
|   +-------------------+                                     |
|   |        db         | (PostgreSQL 16-alpine)              |
|   |  Named volume:    | Internal-only (no published port)   |
|   |     db_data       | pg_isready healthcheck              |
|   +---------+---------+                                     |
|             ^                                               |
|             | healthy                                       |
|   +---------+---------+                                     |
|   |     migration     | (Alembic upgrade head)              |
|   | One-shot service  | Uses backend/Dockerfile.compose     |
|   | working_dir /app/db Runs BEFORE api service             |
|   +---------+---------+                                     |
|             ^                                               |
|             | completed successfully                        |
|   +---------+---------+                                     |
|   |        api        | (FastAPI + Uvicorn)                 |
|   | Port 127.0.0.1:8000 Uses backend/Dockerfile.compose     |
|   | GET /health check | Non-root runtime user (appuser)     |
|   +-------------------+                                     |
+-------------------------------------------------------------+
```

### 1. Database (`db`)
- **Base image**: `postgres:16-alpine`.
- **Isolation**: Port `5432` is intentionally **not published** to the host. Services communicate exclusively over the internal Docker network.
- **Persistence**: Relies on a named persistent volume (`db_data`) mounted at `/var/lib/postgresql/data`.
- **Healthcheck**: Uses `pg_isready -U <user> -d <db>` to ensure the database engine is accepting connections before dependent services start.

### 2. Schema Migration (`migration`)
- **Execution model**: One-shot ephemeral service (`restart: "no"`).
- **Image**: Built from `backend/Dockerfile.compose` (installing both `saraswati-db` and `saraswati-api`).
- **Working directory**: `/app/db`, resolving Alembic configuration (`alembic.ini` and `alembic/` migration scripts) directly.
- **Command**: `alembic upgrade head`.
- **Ordering**: Runs only after `db` reports `service_healthy`. The API service strictly depends on `migration` completing with `service_completed_successfully`.

### 3. Backend API (`api`)
- **Base image**: Built from `backend/Dockerfile.compose` (`python:3.12-slim`).
- **Security**: Runs as unprivileged non-root user `appuser` (UID 10001).
- **Port binding**: Defaults to `127.0.0.1:8000` to prevent unintended exposure to the local area network. Can be customized via `API_BIND_IP` and `API_PORT`.
- **Healthcheck**: Built-in container healthcheck querying `GET /health` with Python standard library `urllib` (no external host dependencies).

---

## Configuration & Environment Variables

Copy `.env.example` to `.env` in the repository root to configure local defaults:

```bash
cp .env.example .env
```

| Variable | Default (Local Compose) | Purpose |
| :--- | :--- | :--- |
| `POSTGRES_USER` | `saraswati` | PostgreSQL database superuser. |
| `POSTGRES_PASSWORD` | `saraswati` | PostgreSQL database password (dummy local default). |
| `POSTGRES_DB` | `saraswati` | Default PostgreSQL database name. |
| `DATABASE_URL` | `postgresql+psycopg://saraswati:saraswati@db:5432/saraswati` | Connection URL used by API and Alembic. |
| `SARASWATI_IMAGE` | `saraswati-api:local` | Configurable Docker image tag for API and migration services. |
| `API_BIND_IP` | `127.0.0.1` | Host interface IP for the API service. |
| `API_PORT` | `8000` | Host port mapped to API container port 8000. |
| `SARASWATI_ALLOWED_ORIGINS` | `'["http://localhost:5173"]'` | JSON array string of permitted CORS origins. |

### Security & Integration Rules

1. **Local vs. Remote Credentials**:
   - The default credentials (`saraswati`/`saraswati`) are **insecure dummy placeholders** meant solely for local containerized development and automated testing.
   - For remote or production deployments, generate strong, cryptographically random credentials and supply them via a secret manager or protected environment variables.
   - Never commit populated `.env` files with real credentials to source control.
2. **Credential Isolation**:
   - Database credentials and `DATABASE_URL` must **never** be transmitted to or bundled inside the desktop/frontend client.
   - Database connection logs must not expose credentials.
3. **CORS Restrictions**:
   - `SARASWATI_ALLOWED_ORIGINS` strictly requires a JSON array format (e.g. `'["http://localhost:5173"]'`).
   - Wildcard (`*`) origins are rejected by the API backend because credentials support is enabled.

---

## Development Operations

### Starting the Stack

Build images and launch all services in detached mode:

```bash
docker compose up -d --build
```

Compose handles startup ordering automatically:
1. `db` starts and initializes data in `db_data`.
2. Once `db` is healthy, `migration` runs `alembic upgrade head` and exits with code 0.
3. Once migrations succeed, `api` starts up uvicorn and responds on `http://127.0.0.1:8000`.

### Verifying Service Status

```bash
docker compose ps
```

Expected status:
- `db`: `Up (healthy)`
- `migration`: `Exited (0)`
- `api`: `Up (healthy)`

### Viewing Logs

```bash
# View API server logs
docker compose logs -f api

# View migration logs
docker compose logs migration

# View database logs
docker compose logs -f db
```

### Stopping the Stack

```bash
# Stop containers without destroying volume data
docker compose down

# Stop containers and remove persistent volume data (fresh reset)
docker compose down -v
```

---

## Automated Lifecycle & Integration Testing

The automated test script `deploy/test-compose.sh` validates the complete Compose lifecycle:

```bash
bash deploy/test-compose.sh
```

Key guarantees provided by `test-compose.sh`:
- **Location agnostic**: Can be executed from any working directory.
- **Isolated execution**: Generates a unique Compose project name (`saraswati_test_<run_id>`) and unique image tag (`saraswati-api:test-<run_id>`) with its own containers, networks, and named volumes.
- **Isolated environment**: Overrides `DATABASE_URL`, `POSTGRES_*`, `API_PORT=0`, `COMPOSE_PROFILES=""`, unsets inherited `COMPOSE_FILE`, and isolates Compose configuration (`--env-file /dev/null`) via a `compose()` wrapper to ensure no host or external developer state leaks into test services.
- **No port collisions**: Sets `API_PORT=0` so Docker allocates an ephemeral kernel port without colliding with a developer's running instance on port 8000.
- **Bounded readiness**: Polls health checks with strict 30-40 second timeouts.
- **In-container health probe**: Queries `GET /health` inside the `api` container using Python standard library `urllib` without requiring Python, curl, or httpx on the host.
- **Schema verification**: Inspects `alembic_version` (verifying `20261123_0007`) and confirms the presence of core schema tables (`users`, `concepts`, `concept_edges`, `lesson_plans`, `lesson_plan_memberships`, `learner_states`) via `psql` inside the `db` container.
- **Volume persistence across restarts**: Inserts a test row, issues `compose restart`, waits for services to recover healthy status, and confirms the test row persists in PostgreSQL.
- **Safe cleanup trap**: Cleans up only the test run's isolated resources (`compose down -v --remove-orphans`) and unique project image tag upon exit, error, or interruption. Never touches shared images or any other container, volume, network on the host.
