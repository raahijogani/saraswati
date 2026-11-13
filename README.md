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

Initial foundations are implemented and locally tested: a containerized FastAPI
health service, a PostgreSQL/SQLAlchemy graph schema with Alembic migrations, and
a static Tauri/React desktop shell using Computer Modern and the specified
palette. These are scaffolds, not a working learning application: accounts,
planning, teaching, graph APIs, and frontend/backend integration remain in Beads.
The frontend web build is verified; a complete native desktop release is not yet
validated. The initial integration target is a local Docker backend and a local
Tauri desktop app.

## Documentation

- [Product specifications](SPECS.md): learning behavior, data model, AI integration,
  deployment, frontend stack, visual design, panels, and layouts.
- [Agent and contributor guidance](AGENTS.md): implementation constraints,
  autonomous development authority, and how to use these documents.
- [Frontend scaffold](frontend/README.md): frontend build/test commands.
- [Development worker orchestration](scripts/README.md): Gemini worker execution,
  completion monitoring, and recovery. Project work is tracked with `bd`.
