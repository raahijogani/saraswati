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
  a health probe, PostgreSQL persistence, and Alembic migrations, tested locally
  with Docker Compose.
- **Authentication**: Backend bootstrap, login, session lookup, and logout under
  `/api/v1/auth`, with Argon2id passwords, revocable opaque sessions, and shared
  PostgreSQL rate limits. These routes are not yet connected to the desktop UI.
- **Knowledge graph read slice**: Authenticated, owner-scoped concept listing,
  detail retrieval, bounded neighborhood traversal, and qualitative learner
  state reads mounted under `/api/v1/graph`. Graph mutations/writes and learner
  state write endpoints are not mounted.
- **Lesson-plan reads**: Authenticated, owner-scoped catalog listing at
  `/api/v1/lesson-plans` (paginated summaries) and bounded induced subgraph
  retrieval at `/api/v1/lesson-plans/{plan_id}/subgraph` (target concept first,
  explicit plan members, induced directed edges, bounds `max_nodes` 1..500
  default 100 and `max_edges` 1..2000 default 200, truncation tracking, and
  indistinguishable 404 responses for absent or foreign plans). The endpoint
  serves an induced graph of explicit members rather than an automatic
  prerequisite traversal. The desktop does not display this subgraph yet.
- **Frontend shell and graph workspace**: Minimal Tauri v2 / React desktop shell
  featuring Vim-style panel and target focus navigation, uniform hint jumps, and
  an accessible command palette styled with Computer Modern typography and the
  specified palette. Includes a reusable standalone knowledge graph workspace
  (concept catalog, detail pane, and neighborhood view) verified by DOM tests.
  Typed API adapters and generated OpenAPI types are also available.

These foundations provide structural scaffolding rather than a working learning
application:
- Desktop account and keyring integration, frontend-to-backend UI connectivity,
  graph write/mutation endpoints, learner state write endpoints and learner UI
  integration, lesson-plan detail and write endpoints, lesson planning and
  lesson-subgraph generation, teaching loops, document uploads, and online
  search remain unfinished.
- The main desktop `App` shell displays static placeholders (including a placeholder
  graph canvas and a read-only request input) rather than the standalone graph
  workspace or an active curriculum.
- Host web unit tests, production web builds enforcing the offline OpenAPI schema
  drift gate (`npm run build`), and Rust formatting are verified; full native
  Tauri desktop compilation and release installers are not yet validated.
- Remote deployment behind an Nginx TLS reverse proxy, reachable only through
  Tailscale, is a design target per [SPECS.md](SPECS.md), not a deployment already
  configured or tested. Initial integration targets a local Docker
  backend and a local desktop app.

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
