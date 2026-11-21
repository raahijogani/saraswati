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
- **Desktop application shell and account controls**: Minimal Tauri v2 / React
  desktop shell featuring Vim-style panel and target focus navigation, uniform
  hint jumps, an accessible command palette, Computer Modern typography, and
  strict color tokens. Desktop account controls are mounted: users explicitly
  check and adopt a backend origin, then sign in or out with an in-memory session
  handle. There is no OS keyring integration, no durable session storage, and
  no implicit backend network calls on load or draft edit.
- **Signed-in graph and lesson-plan catalog views**: When signed in, the read-only
  concept graph and lesson-plan catalog open independently, only on user action.
  Users can inspect concepts and their qualitative learner dimensions. Choosing a
  lesson plan changes local selection only; it does not open the graph or start
  a lesson. The lesson request input remains read-only.

This is a read-only workflow, not yet a working learning application. Plan
creation and generation, teaching and assessment, document uploads, and online
search are not integrated end to end.

Verification includes DOM tests with fake network responses, a same-origin
browser smoke test with mocked responses, and separate Docker integration tests.
The web preview's Content Security Policy can block requests to a separate
backend. Native transport, end-to-end native connectivity, and release packages
are not yet verified. Remote deployment behind Nginx TLS and reachable only
through Tailscale remains a design target in [SPECS.md](SPECS.md).

## Documentation

- [Product specifications](SPECS.md): learning behavior, data model, AI integration,
  deployment, frontend stack, visual design, panels, and layouts.
- [Agent and contributor guidance](AGENTS.md): implementation constraints,
  autonomous development authority, and how to use these documents.
- [Backend API contract](backend/API.md): implemented v1 endpoints, auth error formats,
  and upcoming API conventions.
- [Frontend desktop shell](frontend/README.md): developer check entrypoints,
  keyboard navigation reference, and frontend architecture.
- [Development worker orchestration](scripts/README.md): Gemini worker execution,
  completion monitoring, and recovery. Project work is tracked with `bd`.
