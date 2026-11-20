# Saraswati Backend API Contract

This document provides a concise contract reference for backend and client developers.

## Implemented v1 contract

The local backend implements a liveness health probe and versioned authentication endpoints mounted under `/api/v1/auth`.

| Method | Endpoint | Success Status | Auth Header | Description and Credentials |
| --- | --- | --- | --- | --- |
| `GET` | `/health` | `200 OK` | None | Service liveness probe returning `{"status": "ok"}`. |
| `GET` | `/api/v1/auth/bootstrap` | `200 OK` | None | Returns an `available` boolean indicating whether first-account setup is open. |
| `POST` | `/api/v1/auth/bootstrap` | `201 Created` | None | Creates the first account with username, password, and the configured bootstrap secret. Returns a session. |
| `POST` | `/api/v1/auth/login` | `200 OK` | None | Authenticates username and password; returns fresh session. |
| `GET` | `/api/v1/auth/me` | `200 OK` | `Bearer` only | Returns current authenticated principal (`user_id`, `username`). |
| `POST` | `/api/v1/auth/logout` | `204 No Content` | `Bearer` only | Revokes current session token; idempotent; empty body. |

### Configuration and Schema Generation

Application startup requires a valid `DATABASE_URL` and auth settings unless the corresponding runtime inputs are injected. Leaving the bootstrap secret unset disables initial account setup. A transient database outage does not stop the liveness probe; auth operations that need database access fail closed. Schema export calls `create_app(allowed_origins=[]).openapi()` without starting the application lifespan or connecting to a database.

### Architecture and Metadata Boundaries

- **API and repository ownership**: Protected handlers derive caller identity from a validated Bearer session. The graph and learner repositories take an explicit `owner_id` and scope their queries to it. Future domain endpoints must supply that owner from the authenticated principal, not the request body or query.
- **OpenAPI Security Metadata**: Bearer token extraction and session authentication are enforced programmatically by HTTP route handlers and FastAPI dependencies (`parse_bearer_token`, `build_auth_dependency`). Bearer authentication is not declared as a `securitySchemes` component in checked OpenAPI schema metadata.

### Auth Error Responses

All authentication failure responses return a constant JSON object of shape `{"detail": "..."}` with `Cache-Control: no-store` and `Pragma: no-cache`:

- **400 Bad Request** (malformed JSON, unknown fields, or unexpected parameters):
  ```http
  HTTP/1.1 400 Bad Request
  Cache-Control: no-store
  Pragma: no-cache

  {"detail": "Invalid authentication request"}
  ```

- **401 Unauthorized** (missing, invalid, or revoked session; includes `WWW-Authenticate: Bearer`):
  ```http
  HTTP/1.1 401 Unauthorized
  Cache-Control: no-store
  Pragma: no-cache
  WWW-Authenticate: Bearer

  {"detail": "Authentication required"}
  ```

- **429 Too Many Requests** (rate limit exceeded; a `Retry-After` header, when present, gives a whole number of seconds):
  ```http
  HTTP/1.1 429 Too Many Requests
  Cache-Control: no-store
  Pragma: no-cache
  Retry-After: 17

  {"detail": "Too many authentication requests"}
  ```

- **503 Service Unavailable** (database disconnection or busy state; includes `Retry-After: 1`):
  ```http
  HTTP/1.1 503 Service Unavailable
  Cache-Control: no-store
  Pragma: no-cache
  Retry-After: 1

  {"detail": "Authentication unavailable"}
  ```
  *(or `{"detail": "Authentication busy"}`)*

Invalid login credentials also return `401` with `{"detail": "Invalid credentials"}`. A disabled or consumed bootstrap returns `409` with `{"detail": "Bootstrap unavailable"}`. See [route tests](tests/test_auth_routes.py) and [application tests](tests/test_auth_app.py) for the status, header, and body assertions.

### Schema Export and Drift Verification

- **Docker OpenAPI Export**: [export-openapi.sh](export-openapi.sh) generates the canonical OpenAPI schema inside Docker (`./backend/export-openapi.sh`).
- **Backend Drift Gate**: [tests/test_openapi_snapshot.py](tests/test_openapi_snapshot.py) compares the canonical schema against [the checked fixture](tests/fixtures/openapi-v1.json) (executed via [test.sh](test.sh)).
- **Frontend Type Generation**: Run `npm run api:generate` in `frontend/` (documented in [../frontend/README.md](../frontend/README.md)).
- **Frontend Build Drift Check**: Run `npm run api:check` in `frontend/` (configured in [../frontend/package.json](../frontend/package.json)).

## Conventions for upcoming endpoints (not available today)

Unimplemented endpoints will follow these shared design conventions (this section is not an API discovery guide):

- **Resource Routing**: Use named resource groups under `/api/v1`.
- **Bounded Inputs and Outputs**: Request payloads and response models enforce strict typing, size bounds, and forbidden extra fields, preventing internal ORM leakage.
- **Stable Public Error Details**: Errors return constant `{"detail": "..."}` messages without echoing internal server exceptions or unsanitized caller inputs.
- **Session-Derived Ownership**: Endpoints determine entity ownership strictly from the authenticated Bearer session, never from user-supplied query or body parameters.
- **Compact Lists vs. Node Details**: Graph collection endpoints return lightweight summaries (`id`, `title`). Node descriptions and extended attributes require dedicated detail lookups. Heavy learner state blobs are omitted from graph listings.
- **Keyset Pagination**: List responses use bounded limits and caller-opaque cursors formatted as `{"items": [...], "next_cursor": ...}`, where `next_cursor: null` indicates exhaustion. The underlying database repository currently implements an ascending UUID keyset; specific HTTP routes, default limits, persistence guarantees, and snapshot isolation levels are not promised here.
- **Asynchronous Operations**: Slow agent reasoning and lesson-plan generation operations return a server-issued opaque `job_id`.
- **Progress Envelope**: Progress updates use a typed envelope identifying the `job_id` and event kind with a kind-specific payload. Transport protocol, route paths, status enum variants, and replay semantics remain deferred.
- **Job Telemetry**: Progress counters distinguish unknown values from zero. Owner verification, job reattachment, and cancellation mechanisms will be specified in the runtime events task.
