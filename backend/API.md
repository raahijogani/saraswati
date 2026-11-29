# Saraswati Backend API Contract

This document provides a concise contract reference for backend and client developers.

## Implemented v1 contract

The local backend implements a liveness health probe, versioned authentication endpoints mounted under `/api/v1/auth`, owner-scoped knowledge graph read endpoints mounted under `/api/v1/graph`, and owner-scoped lesson-plan read endpoints mounted under `/api/v1/lesson-plans`.

| Method | Endpoint | Success Status | Auth Header | Description and Credentials |
| --- | --- | --- | --- | --- |
| `GET` | `/health` | `200 OK` | None | Service liveness probe returning `{"status": "ok"}`. |
| `GET` | `/api/v1/auth/bootstrap` | `200 OK` | None | Returns an `available` boolean indicating whether first-account setup is open. |
| `POST` | `/api/v1/auth/bootstrap` | `201 Created` | None | Creates the first account with username, password, and the configured bootstrap secret. Returns a session. |
| `POST` | `/api/v1/auth/login` | `200 OK` | None | Authenticates username and password; returns fresh session. |
| `GET` | `/api/v1/auth/me` | `200 OK` | `Bearer` only | Returns current authenticated principal (`user_id`, `username`). |
| `POST` | `/api/v1/auth/logout` | `204 No Content` | `Bearer` only | Revokes current session token; idempotent; empty body. |
| `GET` | `/api/v1/graph/concepts` | `200 OK` | `Bearer` only | Owner-scoped keyset-paginated concept summaries (`id`, `title`). |
| `GET` | `/api/v1/graph/concepts/{concept_id}` | `200 OK` | `Bearer` only | Owner-scoped concept detail (`id`, `title`, `description`). |
| `GET` | `/api/v1/graph/concepts/{concept_id}/neighborhood` | `200 OK` | `Bearer` only | Owner-scoped bounded directed graph traversal (`nodes`, `edges`, `truncated`). |
| `GET` | `/api/v1/graph/concepts/{concept_id}/learner` | `200 OK` | `Bearer` only | Owner-scoped qualitative learner state across five dimensions (`concept_id`, `dimensions`). |
| `GET` | `/api/v1/lesson-plans` | `200 OK` | `Bearer` only | Owner-scoped keyset-paginated lesson-plan catalog summaries (`id`, `title`, `target_concept_id`). |
| `GET` | `/api/v1/lesson-plans/{plan_id}/subgraph` | `200 OK` | `Bearer` only | Owner-scoped bounded induced subgraph of plan target and explicit members (`plan`, `nodes`, `edges`, `truncated`). |

### Knowledge graph reads

All four reads require a valid Bearer session and use only its owner ID. Success
and handler-generated errors include `Cache-Control: no-store` and
`Pragma: no-cache`; authentication errors use the same headers.

#### Concept Listing (`GET /api/v1/graph/concepts`)

Returns a keyset-paginated collection of lightweight concept summaries owned by the authenticated caller.

- **Query Parameters**:
  - `limit` (default `100`): `1`–`500`, in ASCII decimal without leading zeros.
  - `cursor` (*string*, optional): Keyset boundary cursor from a prior page (`v1.` prefix followed by 22 base64url characters).
- **Query Handling**: Permits only `limit` and `cursor`. Raw query string length must not exceed 256 bytes. Duplicate keys, unknown parameters, non-numeric or out-of-range limits, and malformed cursors return `400 Bad Request` with `{"detail": "Invalid graph request"}`.
- **Cursor Semantics**: Cursors are caller-opaque strings encoding an ascending UUID keyset boundary (`after_id`). They are reversible positions, not authorization tokens, secrets, or signatures; cursor decoding verifies syntax only and provides no authentication, record existence guarantee, or snapshot isolation across concurrent updates. When no further pages exist, `next_cursor` is `null`.
- **Response Shape (`200 OK`)**:
  ```json
  {
    "items": [
      {
        "id": "11111111-1111-4111-8111-111111111111",
        "title": "Calculus"
      }
    ],
    "next_cursor": "v1.ERERERERQRGBEREREREREQ"
  }
  ```
  Concept items are lightweight summaries containing only `id` and `title`. Descriptions and learner state tracking are omitted.

#### Concept Detail (`GET /api/v1/graph/concepts/{concept_id}`)

Retrieves detailed information for a single concept owned by the authenticated caller.

- **Path Parameter**: `concept_id` (canonical 36-character lowercase hyphenated UUID; malformed UUIDs return `400 Bad Request`).
- **Query Handling**: Rejects any query string; any query parameters return `400 Bad Request` with `{"detail": "Invalid graph request"}`.
- **Response Shape (`200 OK`)**:
  ```json
  {
    "id": "11111111-1111-4111-8111-111111111111",
    "title": "Calculus",
    "description": "Qualitative description of the concept."
  }
  ```
  Learner state and history are omitted.

#### Concept Neighborhood (`GET /api/v1/graph/concepts/{concept_id}/neighborhood`)

Performs a cycle-safe, bounded directed traversal starting from a specified concept within the caller's knowledge graph.

- **Path Parameter**: `concept_id` (canonical 36-character lowercase hyphenated UUID).
- **Query Parameters**:
  - `direction` (*string*, optional, default `"predecessors"`): Traversal direction (`"predecessors"` for incoming edges or `"successors"` for outgoing edges).
  - `edge_types` (*string*, optional, default `"prerequisite_of"`): Comma-separated list of 1 to 6 unique edge types (`prerequisite_of`, `implies`, `derived_from`, `generalizes`, `analogous_to`, `applied_in`).
  - `max_depth` (*integer*, optional, default `3`): Maximum traversal depth from start concept, bounded from `0` to `20`.
  - `max_nodes` (*integer*, optional, default `100`): Maximum unique nodes to return, bounded from `1` to `500`.
  - `max_edges` (*integer*, optional, default `1000`): Maximum edges to return, bounded from `1` to `2000`.
- **Query Handling**: Permits only the five parameters above with a raw query string length <= 256 bytes. Duplicate keys, unrecognized parameters, out-of-range bounds, or invalid edge types return `400 Bad Request` with `{"detail": "Invalid graph request"}`.
- **Traversal Behavior**: Traversal is cycle-safe. `truncated` is `true` when the bounds exclude nodes or edges that would otherwise be reached. Nodes contain only `id` and `title`; both endpoints of each directed edge are in the returned nodes.
- **Response Shape (`200 OK`)**:
  ```json
  {
    "nodes": [
      {
        "id": "11111111-1111-4111-8111-111111111111",
        "title": "Calculus"
      },
      {
        "id": "22222222-2222-4222-8222-222222222222",
        "title": "Limits"
      }
    ],
    "edges": [
      {
        "id": "44444444-4444-4444-8444-444444444444",
        "source_concept_id": "22222222-2222-4222-8222-222222222222",
        "target_concept_id": "11111111-1111-4111-8111-111111111111",
        "edge_type": "prerequisite_of"
      }
    ],
    "truncated": false
  }
  ```

#### Concept Qualitative Learner State (`GET /api/v1/graph/concepts/{concept_id}/learner`)

Retrieves the qualitative learner state for a concept owned by the authenticated caller across the five dimensions: `recognition`, `conceptual_intuition`, `formal_derivation`, `problem_solving`, and `retention`.

- **Path Parameter**: `concept_id` (canonical 36-character lowercase hyphenated UUID; malformed UUIDs return `400 Bad Request` with `{"detail": "Invalid learner request"}`).
- **Query Handling**: Rejects any query string; any query parameters return `400 Bad Request` with `{"detail": "Invalid learner request"}`.
- **Ownership and Cache Policy**: Requires a valid Bearer session and uses only its owner ID. Success and error responses include `Cache-Control: no-store` and `Pragma: no-cache`.
- **Response Shape (`200 OK`)**:
  ```json
  {
    "concept_id": "11111111-1111-4111-8111-111111111111",
    "dimensions": {
      "recognition": {
        "state": "assessed",
        "description": "Understands limits via delta-epsilon reasoning."
      },
      "conceptual_intuition": {
        "state": "not_applicable",
        "description": null
      },
      "formal_derivation": {
        "state": "unknown",
        "description": null
      },
      "problem_solving": {
        "state": "unknown",
        "description": null
      },
      "retention": {
        "state": "unknown",
        "description": null
      }
    }
  }
  ```
  Uninitialized concepts return all five dimensions in state `"unknown"` with `null` descriptions. Learner history, evidence, notes, and numeric confidence or uncertainty scores are omitted.

#### Graph and Learner Error Responses

The implemented graph and learner request and authentication errors use `{"detail": "..."}`:

- **400 Bad Request** (`{"detail": "Invalid graph request"}` or `{"detail": "Invalid learner request"}`): Malformed path UUIDs, raw query strings exceeding 256 bytes (graph) or any query string (learner), unexpected or duplicate query keys, out-of-range numerical bounds, or malformed/invalid cursors.
- **401 Unauthorized** (`{"detail": "Authentication required"}`): Missing, invalid, or revoked session token; includes `WWW-Authenticate: Bearer`.
- **404 Not Found** (`{"detail": "Graph concept not found"}` or `{"detail": "Learner concept not found"}`): Requested concept ID does not exist or is owned by another user. Absent and foreign concepts return identical 404 responses to prevent cross-account concept enumeration.
- **503 Service Unavailable** (`{"detail": "Graph unavailable"}`, `{"detail": "Learner state unavailable"}`, or `{"detail": "Authentication unavailable"}`): Database disconnection or transient backend outage.

Tested contracts: [tests/test_graph_app.py](tests/test_graph_app.py), [tests/test_graph_routes.py](tests/test_graph_routes.py), [tests/test_learner_routes.py](tests/test_learner_routes.py), and [tests/test_graph_cursors.py](tests/test_graph_cursors.py).

### Planning jobs and lesson plan reads

`POST /api/v1/planning-jobs` and the related job-read/control endpoints require a valid Bearer session and use only its owner ID. The backend supports two explicit execution modes:

- `SARASWATI_ENABLE_LOCAL_PLANNING_EXECUTOR=1` creates an explicitly labelled deterministic placeholder plan and owner-scoped graph records without providers, source text, or instructional content.
- `SARASWATI_ENABLE_AI_PLANNING_EXECUTOR=1` uses the configured OpenAI-compatible `SARASWATI_AI_*` provider settings, validates a bounded strict-JSON plan response, and persists owner-scoped AI-proposed concepts/edges and plan metadata.
- `SARASWATI_ENABLE_AI_TEACHING_EXECUTOR=1` additionally enables owner-scoped grounded teaching sessions, strict provider turn validation, deterministic quiz evaluation, and bounded learner observations. It requires AI planning and pauses truthfully when approved document evidence is unavailable.

All executor flags default to `0`; planning, teaching, and artifact flags cannot be enabled inconsistently. The default remains queued-only when neither is enabled. Artifact generation currently supports only validated declarative plot/diagram metadata; source-grounded web retrieval and configured Manim animation execution remain unavailable follow-up runtime slices.

The lesson-plan catalog and subgraph endpoints require a valid Bearer session and use only its owner ID. Success and handler-generated error responses include `Cache-Control: no-store` and `Pragma: no-cache`; authentication errors use the same headers.

#### Lesson Plan Catalog Listing (`GET /api/v1/lesson-plans`)

Returns a keyset-paginated collection of lightweight lesson plan summaries owned by the authenticated caller.

- **Query Parameters**:
  - `limit` (default `100`): Bounded between `1` and `500`, formatted in canonical ASCII decimal without leading zeros.
  - `cursor` (*string*, optional): Keyset boundary cursor from a prior page (`v1.` prefix followed by 22 base64url characters).
- **Query Handling**: Permits strictly `limit` and `cursor`. Raw query string length must not exceed 256 bytes. Duplicate keys, unrecognized parameters (including caller-supplied `owner_id`), non-numeric or out-of-range limits, and malformed cursors return `400 Bad Request` with `{"detail": "Invalid lesson-plan request"}`.
- **Cursor Semantics**: Cursors are caller-opaque strings encoding an ascending UUID keyset boundary (`after_id`). Cursors are owner-neutral and reversible positions, not authorization tokens, secrets, or signatures; cursor decoding verifies syntax only and provides no record existence guarantee or snapshot isolation. A cursor whose UUID is unknown or belongs to another user still acts only as an ordering boundary for the caller's owned items (`WHERE id > cursor_id AND owner_id = principal.user_id`), not as an identifier lookup or existence check. When no further pages exist, `next_cursor` is `null`.
- **Response Shape (`200 OK`)**:
  ```json
  {
    "items": [
      {
        "id": "11111111-1111-4111-8111-111111111111",
        "title": "Calculus Foundations",
        "target_concept_id": "22222222-2222-4222-8222-222222222222"
      }
    ],
    "next_cursor": "v1.ERERERERQRGBEREREREREQ"
  }
  ```
  Lesson plan items are lightweight catalog summaries containing only `id`, `title`, and `target_concept_id`; teaching sessions are accessed through the dedicated opt-in teaching routes. General lesson-plan mutation endpoints remain unmounted. Provider-backed artifact requests return only validated declarative plot/diagram metadata, while configured Manim animation execution remains unavailable.
- **Error Responses**:
  - **400 Bad Request** (`{"detail": "Invalid lesson-plan request"}`): Malformed query strings, raw query strings exceeding 256 bytes, unexpected or duplicate query keys, non-canonical decimals or bounds violations on `limit`, or malformed/invalid cursors.
  - **401 Unauthorized** (`{"detail": "Authentication required"}`): Missing, invalid, or revoked session token; includes `WWW-Authenticate: Bearer`.
  - **503 Service Unavailable** (`{"detail": "Lesson plans unavailable"}` or `{"detail": "Authentication unavailable"}`): Database disconnection or backend outage.

#### Lesson Plan Subgraph (`GET /api/v1/lesson-plans/{plan_id}/subgraph`)

Returns a deterministic bounded induced view of the plan's target concept and explicitly registered member concepts owned by the authenticated caller. This endpoint does not perform an automatic prerequisite traversal or generate a dynamic curriculum.

- **Path Parameter**:
  - `plan_id` (*string*, required): Canonical 36-character lowercase hyphenated UUID lesson plan identifier. Malformed UUIDs, non-canonical casing, or length violations return `400 Bad Request` with `{"detail": "Invalid lesson-plan request"}`.
- **Query Parameters**:
  - `max_nodes` (*integer*, optional, default `100`): Maximum unique nodes to return, bounded from `1` to `500`, formatted in canonical ASCII decimal without leading zeros.
  - `max_edges` (*integer*, optional, default `200`): Maximum edges to return, bounded from `1` to `2000`, formatted in canonical ASCII decimal without leading zeros.
- **Query Handling**: Permits strictly `max_nodes` and `max_edges`. Raw query string length must not exceed 256 bytes. Duplicate keys, unrecognized parameters, non-canonical decimals, or out-of-range bounds return `400 Bad Request` with `{"detail": "Invalid lesson-plan request"}`.
- **Subgraph Semantics**:
  - **Explicit member induced graph**: Deterministic bounded induced view of the plan's target concept and explicitly registered members; this is an induced graph over explicit memberships, not a prerequisite traversal.
  - **Target first**: The target concept always occupies the first position in `nodes` (`nodes[0].id == plan.target_concept_id`).
  - **Induced edges**: Only directed typed edges whose source and target concepts are both present in the returned `nodes` collection are included.
  - **Truncation**: The `truncated` boolean indicates if additional explicit member concepts or induced edges were excluded due to the `max_nodes` or `max_edges` limits. When `max_nodes=1`, only the target concept is returned, all edges are omitted, and `truncated` is `true` if explicit members exist.
  - **Isolation and Error Masking**: Requesting a plan owned by another user returns `404 Not Found` with `{"detail": "Lesson plan not found"}`, identical to the response for a non-existent plan ID.
- **Response Shape (`200 OK`)**:
  ```json
  {
    "plan": {
      "id": "11111111-1111-4111-8111-111111111111",
      "title": "Calculus Foundations",
      "target_concept_id": "22222222-2222-4222-8222-222222222222"
    },
    "nodes": [
      {
        "id": "22222222-2222-4222-8222-222222222222",
        "title": "Calculus"
      },
      {
        "id": "33333333-3333-4333-8333-333333333333",
        "title": "Limits"
      }
    ],
    "edges": [
      {
        "id": "44444444-4444-4444-8444-444444444444",
        "source_concept_id": "33333333-3333-4333-8333-333333333333",
        "target_concept_id": "22222222-2222-4222-8222-222222222222",
        "edge_type": "prerequisite_of"
      }
    ],
    "truncated": false
  }
  ```
  Concept items in `nodes` contain only `id` and `title`. Edge items in `edges` contain only `id`, `source_concept_id`, `target_concept_id`, and `edge_type`. Concept descriptions, learner states, and heavier payloads are omitted.
- **Error Responses**:
  - **400 Bad Request** (`{"detail": "Invalid lesson-plan request"}`): Malformed UUIDs, raw query strings exceeding 256 bytes, unexpected or duplicate query keys, non-canonical decimals, or out-of-bounds `max_nodes`/`max_edges`.
  - **401 Unauthorized** (`{"detail": "Authentication required"}`): Missing, invalid, or revoked session token; includes `WWW-Authenticate: Bearer`.
  - **404 Not Found** (`{"detail": "Lesson plan not found"}`): The plan ID does not exist or belongs to another user.
  - **503 Service Unavailable** (`{"detail": "Lesson plans unavailable"}` or `{"detail": "Authentication unavailable"}`): Database disconnection or backend outage.

Tested contracts: [tests/test_lesson_plan_app.py](tests/test_lesson_plan_app.py), [tests/test_lesson_plan_routes.py](tests/test_lesson_plan_routes.py), and [tests/test_lesson_plan_subgraph_routes.py](tests/test_lesson_plan_subgraph_routes.py).

### Configuration and Schema Generation

Application startup requires a valid `DATABASE_URL` and auth settings unless the corresponding runtime inputs are injected. Leaving the bootstrap secret unset disables initial account setup. A transient database outage does not stop the liveness probe; auth operations that need database access fail closed. Schema export calls `create_app(allowed_origins=[]).openapi()` without starting the application lifespan or connecting to a database.

### Architecture and Metadata Boundaries

- **API and repository ownership**: Protected handlers derive caller identity from a validated Bearer session. The graph and learner repositories take an explicit `owner_id` and scope their queries to it. The lesson-plan catalog and subgraph endpoints use the graph repository. Mounted graph, learner, and lesson-plan read handlers supply that owner from `principal.user_id`. Future domain endpoints must likewise supply that owner from the authenticated principal, never from the request body or query.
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
- **Compact Lists vs. Detailed Entities**: Following the separation established by the graph read and lesson-plan catalog endpoints, future collection endpoints (e.g., sources, learner records) return lightweight summaries (`id`, `title` or status). Heavy entity descriptions, lesson plan structures, and learner state blobs require dedicated detail lookups.
- **Keyset Pagination for Future Collections**: Future collection endpoints will continue using bounded limits and caller-opaque ascending keyset cursors formatted as `{"items": [...], "next_cursor": ...}`, where `next_cursor: null` indicates page exhaustion.
- **Asynchronous Operations**: Slow agent reasoning and lesson-plan generation operations return a server-issued opaque `job_id`.
- **Progress Envelope**: Progress updates use a typed envelope identifying the `job_id` and event kind with a kind-specific payload. Transport protocol, route paths, status enum variants, and replay semantics remain deferred.
- **Job Telemetry**: Progress counters distinguish unknown values from zero. Owner verification, job reattachment, and cancellation mechanisms will be specified in the runtime events task.
