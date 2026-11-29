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
|   |  Named volume:    | Mount: /var/lib/saraswati/documents |
|   |   document_data   |                                     |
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
- **Base image**: Built from `backend/Dockerfile.compose` (`python:3.12-slim-bookworm`).
- **Security**: Runs as unprivileged non-root user `appuser` (UID 10001).
- **Port binding**: Defaults to `127.0.0.1:8000` to prevent unintended exposure to the local area network. Can be customized via `API_BIND_IP` and `API_PORT`.
- **Private document storage**: Uploaded document files are stored in a dedicated named volume (`document_data`) mounted at `/var/lib/saraswati/documents` (configurable via `SARASWATI_DOCUMENT_STORAGE_ROOT`).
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
| `SARASWATI_DOCKER_TARGET` | `default` | Compose build target. `manim-runtime` is an explicit opt-in image with pinned Manim CE 0.19.0; the default image has no Manim runtime or executable setting. |
| `API_BIND_IP` | `127.0.0.1` | Host interface IP for the API service. |
| `API_PORT` | `8000` | Host port mapped to API container port 8000. |
| `SARASWATI_ALLOWED_ORIGINS` | `'["http://localhost:5173"]'` | JSON array string of permitted CORS origins. |
| `SARASWATI_DOCUMENT_STORAGE_ROOT` | `/var/lib/saraswati/documents` | Filesystem storage path for private uploaded document content. |
| `SARASWATI_AUTH_SESSION_TTL_SECONDS` | `604800` | Opaque session lifetime in seconds (default 7 days). |
| `SARASWATI_AUTH_BOOTSTRAP_TOKEN` | `""` | Secret token required for initial account setup via `POST /api/v1/auth/bootstrap`. Leaving unset disables bootstrap. |
| `SARASWATI_ENABLE_LOCAL_PLANNING_EXECUTOR` | `0` | Set to `1` only for the bounded local deterministic planning smoke path; it does not enable provider-backed or source-grounded AI generation. |
| `SARASWATI_ENABLE_AI_PLANNING_EXECUTOR` | `0` | Set to `1` to enable provider-backed planning. Requires the `SARASWATI_AI_*` settings below and uses sanitized, bounded JSON validation. |
| `SARASWATI_ENABLE_AI_TEACHING_EXECUTOR` | `0` | Set to `1` to enable grounded teaching/assessment sessions. Requires AI planning plus approved owner-scoped document evidence; pauses when evidence is unavailable. |
| `SARASWATI_ENABLE_AI_ARTIFACT_EXECUTOR` | `0` | Set to `1` to enable validated declarative plot/diagram artifacts from grounded teaching turns. Requires AI teaching; animation rendering is unavailable in the default image. |
| `SARASWATI_AI_BASE_URL` | unset | OpenAI-compatible provider base URL, such as a private local ninfer endpoint; never expose credentials in the repository. |
| `SARASWATI_AI_MODEL` | unset | Provider model identifier. |
| `SARASWATI_AI_API_KEY` | unset | Optional provider credential; pass through deployment secrets only. |
| `SARASWATI_AI_TIMEOUT_SECONDS` | `30` | Maximum provider request timeout. |
| `SARASWATI_AI_MAX_RETRIES` | `2` | Bounded provider retry count. |

### Opt-in Manim image and renderer smoke

The normal Compose target is `default`; it does not install Manim, does not set
`SARASWATI_MANIM_EXECUTABLE`, and keeps animation rendering truthfully
unavailable. To build and run the opt-in image, use a distinct image tag and
select the target on every Compose build/up command:

```bash
SARASWATI_DOCKER_TARGET=manim-runtime SARASWATI_IMAGE=saraswati-api:manim \
  docker compose up -d --build
```

This target pins Manim Community Edition to `0.19.0`, installs its rendering
runtime (FFmpeg, fonts, Cairo and Pango libraries), and configures the executable
inside the image. It runs as the same non-root `appuser`; requests cannot supply
an executable or scene source. The build downloads pinned Manim from PyPI and
system packages from Debian Bookworm repositories. It adds a substantial
footprint (the renderer and native/media dependencies are expected to add
hundreds of MB); there are no runtime code downloads. Build and select the image
only where that disk, build-network, and package-install cost is acceptable.

Run the real, network-disabled renderer smoke against the image tag:

```bash
SARASWATI_IMAGE=saraswati-api:manim bash deploy/test-manim-renderer.sh
```

The smoke invokes only the fixed graph template with a synthetic validated
request, under Docker limits of 2 CPUs, 2 GiB memory, and 128 processes. It
requires a completed MP4 with digest, byte-size, resolution, frame-rate, frame
count, and duration metadata. When the selected image does not contain the
opt-in executable setting, the script prints `SKIP` and does not claim to render.
The API renderer itself remains additionally bounded by validated scene/resource
limits and a subprocess timeout. Enabling animation through the API still
requires the artifact executor and its normal provider/teaching configuration.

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

# Stop containers and remove persistent volume data (db_data and document_data fresh reset)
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
- **Local daemon only**: Rejects remote `DOCKER_HOST` values and alternate Docker contexts; requires a reachable default Unix socket before allocating test resources.
- **Isolated execution**: Generates a unique Compose project name (`saraswati_test_<run_id>`) and unique image tag (`saraswati-api:test-<run_id>`) with its own containers, networks, and named volumes.
- **Isolated environment**: Overrides `DATABASE_URL`, `POSTGRES_*`, `API_PORT=0`, `COMPOSE_PROFILES=""`, unsets inherited `COMPOSE_FILE`, and isolates Compose configuration (`--env-file /dev/null`) via a `compose()` wrapper to ensure no host or external developer state leaks into test services.
- **No port collisions**: Sets `API_PORT=0` so Docker allocates an ephemeral kernel port without colliding with a developer's running instance on port 8000.
- **Bounded readiness**: Polls health checks with strict 30-40 second timeouts.
- **In-container health probe**: Queries `GET /health` inside the `api` container using Python standard library `urllib` without requiring Python, curl, or httpx on the host.
- **Schema verification**: Inspects `alembic_version` (verifying `20261129_0010`) and confirms the presence of core schema tables (`users`, `concepts`, `concept_edges`, `lesson_plans`, `lesson_plan_memberships`, `learner_states`, `teaching_sessions`) via `psql` inside the `db` container.
- **Volume persistence across restarts**: Writes `.compose-persistence-marker` through the API container into `SARASWATI_DOCUMENT_STORAGE_ROOT`, inserts a test row into `users`, issues `compose restart`, waits for services to recover healthy status, and confirms both the PostgreSQL test row and the private document volume marker persist across service restart.
- **Local remote-like origin fixture**: Creates a one-day, self-signed certificate and temporary Nginx configuration outside the repository. The opt-in `remote-like` profile publishes a TLS-only proxy on loopback; the test verifies certificate-checked HTTPS, rejects plaintext HTTP on that listener, verifies the API is loopback-only and PostgreSQL has no published host port, and confirms forged forwarded IP headers do not control the API authentication peer limiter. All generated test material and Docker resources are removed by the test cleanup trap.
- **PostgreSQL backup and restore**: Seeds synthetic concepts for two distinct owners, creates a custom-format `pg_dump`, restores it into a disposable database in the test container, and verifies each owner retains only its own fixture row. The entire database and all fixtures are discarded with the isolated Compose project.
- **Safe cleanup trap**: Cleans up only the test run's isolated resources (`compose down -v --remove-orphans`) and unique project image tag upon exit, error, or interruption. Never touches shared images or any other container, volume, network on the host.

These are deterministic local checks only. The generated certificate, `.test` origin, and loopback proxy do not validate Tailscale DNS, tailnet membership, a production certificate chain, public exposure, or deployment on a live server. No external host or real tailnet credential is used.

---

## Isolated Native Smoke Backend Fixture Helper

The helper script `deploy/with-native-smoke-backend.sh` launches an ephemeral Docker Compose environment for running verification commands against a live, pre-seeded backend on loopback:

```bash
deploy/with-native-smoke-backend.sh -- <command> [args...]
```

Key features and boundaries:
- **Location agnostic**: Can be executed from any working directory.
- **Strict socket isolation**: Strictly requires the default local Docker Unix socket (`unix:///var/run/docker.sock`); rejects remote `DOCKER_HOST` configurations and non-default Docker contexts.
- **Isolated execution**: Allocates a unique Compose project name (`saraswati_smoke_<run_id>`) and unique image tag (`saraswati-api:smoke-<run_id>`) with its own containers, networks, and named volumes (`db_data`, `document_data`).
- **Dynamic port allocation**: Sets `API_PORT=0` and loopback bind (`127.0.0.1`), eliminating host port conflicts with development services.
- **Synthetic smoke seeding**: Automatically applies migrations, seeds a synthetic smoke test user account (`smoke_test_user` / `SmokeTestPassword123!`), and creates an initial test concept fixture directly in the database.
- **Host reachability verification**: Bounded readiness check confirming `GET /health` is reachable from the host before invoking the callback.
- **Injected environment**: Executes the callback command under a 180-second timeout with the following environment variables:
  - `SARASWATI_SMOKE_ORIGIN`: Allocated loopback base URL (e.g. `http://127.0.0.1:<ephemeral-port>`).
  - `SARASWATI_SMOKE_USERNAME`: Pre-seeded user account username.
  - `SARASWATI_SMOKE_PASSWORD`: Pre-seeded user account password.
  - `SARASWATI_SMOKE_CONCEPT_TITLE`: Seeded concept fixture title.
- **Guaranteed teardown**: Traps exit and termination signals (`EXIT`, `INT`, `TERM`) to cleanly remove only the ephemeral project's containers, networks, volumes, and temporary image tags, preserving the callback's exact exit status.
