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
- **Backend and database infrastructure**: A containerized FastAPI health service,
  Docker Compose environment, PostgreSQL persistence, and Alembic migrations.
- **Graph and learner repositories**: Owner-scoped knowledge graph repository with
  bounded queries, cycle-safe traversal, and keyset pagination; qualitative
  five-dimension learner state tracking.
- **Authentication foundations**: Persistence helpers and cryptographic
  primitives for Argon2id passwords, opaque sessions, and a durable first-account
  bootstrap flag, but *not* login/auth HTTP routes or user-facing account provisioning.
- **Frontend desktop shell**: Minimal Tauri v2 / React shell featuring Vim-style
  panel and target focus navigation, uniform hint jumps, and an accessible command
  palette styled with Computer Modern typography and the specified palette.

These foundations provide structural scaffolding rather than a working learning
application:
- User-facing auth routes, frontend-to-backend feature integration, real graph
  APIs, lesson planning, teaching loops, document uploads, and online search
  remain unfinished.
- The desktop shell displays static placeholders (including a placeholder graph
  canvas and a read-only request input) rather than a functional knowledge graph
  or active curriculum.
- Host web unit tests, production web builds (`tsc && vite build`), and Rust
  formatting are verified; full native Tauri desktop compilation and installers
  are not yet validated.
- Remote deployment behind an Nginx TLS reverse proxy, reachable only through
  Tailscale, is a design target per [SPECS.md](SPECS.md), not a deployment already
  configured or tested. Initial integration targets a local Docker
  backend and a local desktop app.

## Documentation

- [Product specifications](SPECS.md): learning behavior, data model, AI integration,
  deployment, frontend stack, visual design, panels, and layouts.
- [Agent and contributor guidance](AGENTS.md): implementation constraints,
  autonomous development authority, and how to use these documents.
- [Frontend desktop shell](frontend/README.md): developer check entrypoints,
  keyboard navigation reference, and frontend architecture.
- [Development worker orchestration](scripts/README.md): Gemini worker execution,
  completion monitoring, and recovery. Project work is tracked with `bd`.
