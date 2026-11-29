# saraswati

A keyboard-driven, graph-based learning application with a separately hosted
backend. Inspired by [learningharness](https://github.com/amosblomqvist/learnharness).

## Vision

Tell Saraswati what you want to learn or upload documents you want to understand.
The system builds a lesson plan as a graph of concepts and their relationships
by working backwards from your target concept, iterating until it reaches the
edge of what you already know — checking your existing knowledge graph and
asking you questions where it is unsure — then pruning the graph to what is
necessary to teach you that target. It then probes your understanding to find
where teaching will be most useful.

Lessons aim to move you toward your learning goal with minimal repetition of
what you already know. Teaching content is grounded in uploaded documents and
online research. Assessment emphasizes your reasoning, not just whether your
answer is correct. Lesson plans can adapt when you request changes or when gaps
in understanding call for a detour.

## Planned experience

- A personal knowledge graph with lesson-plan subgraphs and a multidimensional
  model of your understanding of each concept.
- Grounded lessons with documents, diagrams, interactive demonstrations, and
  animated visualizations.
- A minimal, terminal-like desktop interface with Vim-style navigation, a
  command palette, and graphs for exploring concepts and tracking progress.
- A Docker-hosted backend that the desktop app can connect to locally or remotely.

## Project status

Initial foundations are implemented and locally tested:
- **Backend and database infrastructure**: A containerized FastAPI service with
  a `/health` probe, PostgreSQL persistence, and Alembic migrations, tested locally
  with Docker Compose.
- **Backend authentication and bootstrap**: First-account setup, login, session
  lookup, and logout under `/api/v1/auth`, with Argon2id passwords, revocable
  opaque sessions, and shared PostgreSQL rate limits. The backend supports
  first-account bootstrap, but the desktop application does not expose bootstrap.
- **Knowledge graph read slice**: Authenticated, owner-scoped concept listing,
  detail retrieval, bounded neighborhood traversal, and five qualitative learner
  dimensions under `/api/v1/graph`. No graph or learner-state write endpoints are
  mounted.
- **Lesson-plan reads**: Authenticated, owner-scoped catalog listing at
  `/api/v1/lesson-plans` and bounded subgraph reads for explicit plan members.
  The desktop does not display plan subgraphs yet; see the [API contract](backend/API.md)
  for limits and response shapes.
- **Backend document uploads and private storage**: Authenticated, owner-scoped
  document management under `/api/v1/documents` (`POST` streaming upload up to 1 MiB
  for `text/plain`, `text/markdown`, and `application/pdf`; `GET` keyset-paginated
  metadata catalog; `GET` metadata detail; `GET /content` binary stream download;
  `DELETE` document metadata and storage blob). Uploaded contents are persisted
  under `SARASWATI_DOCUMENT_STORAGE_ROOT`, mounted in Compose via the dedicated
  `document_data` persistent volume.
- **Document extraction, source retrieval, and grounding validation**: Pure,
  bounded extraction boundaries for UTF-8 text, Markdown, and PDF (page-aware
  chunking with deterministic citation identifiers, rejecting password-protected,
  scanned, or image-only PDFs without extractable text). A provider-neutral multi-source
  retrieval facade coordinates document chunks and web evidence with explicit owner
  scoping, strict per-source and context bounds, and all retrieved content treated
  as untrusted. Deterministic claim evidence grounding validation checks exact
  quotes and citation locators offline without generative truth claims.
- **Agent job control plane and tool contracts**: Authenticated job management
  under `/api/v1/agent-jobs` (`POST` job creation for planner, prober, teacher,
  and assessor roles; keyset-paginated job listing; detail retrieval; `POST /cancel`
  cancellation requests; `GET /events` cursor-paginated telemetry events). Pure,
  bounded educational subagent tool contracts enforce server-bound owner identity,
  closed tool allowlists, and payload separation between graph summaries and learner
  evidence.
- **Desktop application shell and native transport**: Minimal Tauri v2 / React
  desktop shell featuring Vim-style panel and target focus navigation, uniform
  hint jumps, an accessible command palette, Computer Modern typography, and
  strict color tokens. Desktop account controls are mounted: users explicitly
  check and adopt a backend origin, then sign in or out with an in-memory session
  handle. In Tauri desktop mode, the renderer's API client routes requests through
  the native Rust HTTP transport via Tauri IPC (`backend_request`), avoiding webview
  CSP restrictions against external backends. There is no OS keyring integration,
  no durable session storage, and no implicit backend network calls on load or draft edit.
- **Signed-in graph and lesson-plan catalog views**: When signed in, the read-only
  concept graph and lesson-plan catalog open independently, only on user action.
  Users can inspect concepts and their qualitative learner dimensions. Choosing a
  lesson plan changes local selection only; it does not open the graph or start
  a lesson. The lesson request input and document upload input in the footer
  remain read-only and disabled in the UI.

The desktop interface now supports authenticated bounded planning requests.
With `SARASWATI_ENABLE_AI_PLANNING_EXECUTOR=1` and valid `SARASWATI_AI_*`
settings, an OpenAI-compatible provider proposes a strictly validated lesson
plan and prerequisite graph, and the desktop polls until completion. The local
`SARASWATI_ENABLE_LOCAL_PLANNING_EXECUTOR=1` mode remains a deterministic smoke
fallback. With `SARASWATI_ENABLE_AI_TEACHING_EXECUTOR=1`, the app can also
start owner-scoped grounded teaching sessions, validate provider teaching turns,
evaluate bounded quizzes, and persist learner observations. With
`SARASWATI_ENABLE_AI_ARTIFACT_EXECUTOR=1`, a grounded turn can produce a validated
plot/diagram artifact using the validated declarative format. Optional bounded
graph animation rendering is available only in the explicit `manim-runtime`
Compose image target; the default image does not install Manim and leaves
animation rendering unavailable. See `deploy/README.md` for the opt-in build and
real-render smoke commands. Source-grounded web retrieval remains a follow-up
slice.

Verification includes host DOM tests with fake network responses, a same-origin
browser smoke test with mocked responses, native HTTP client loopback test suites,
an isolated Docker Compose native smoke backend helper (`deploy/with-native-smoke-backend.sh`),
and separate Docker integration tests. While native IPC transport is wired in
the desktop renderer, live end-to-end execution of a packaged desktop binary
against a remote backend and release packaging are not yet verified. Remote
deployment behind Nginx TLS and reachable only through Tailscale remains a
design target in [SPECS.md](SPECS.md).

## Documentation

- [Product specifications](SPECS.md): learning behavior, data model, AI integration,
  deployment, frontend stack, visual design, panels, and layouts.
- [Agent and contributor guidance](AGENTS.md): implementation constraints,
  autonomous development authority, and how to use these documents.
- [Backend API contract](backend/API.md): implemented v1 endpoints, auth error formats,
  and upcoming API conventions.
- [Frontend desktop shell](frontend/README.md): developer check entrypoints,
  keyboard navigation reference, and frontend architecture.
- [Deployment infrastructure](deploy/README.md): containerized backend topology,
  environment configuration, and Compose lifecycle and smoke verification.
- [Development worker orchestration](scripts/README.md): Gemini worker execution,
  completion monitoring, and recovery. Project work is tracked with `bd`.
