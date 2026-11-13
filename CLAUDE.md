# Project Instructions for AI Agents

Follow [AGENTS.md](AGENTS.md) for the authoritative contributor instructions,
including the **Autonomous development authority** policy. The coordinator owns
worker dispatch, routine approvals, verification, Beads updates, and local
commits/merges without asking for routine approval. Use AGY/Gemini implementation
workers and reserve OpenAI usage for substantial planning/review/integration.
This explicit authority overrides the conservative default below; public pushes,
deployments, destructive data operations, credential changes, and new paid
services still need explicit owner authorization.

<!-- BEGIN BEADS INTEGRATION v:1 profile:minimal hash:1105d646 -->
## Beads Issue Tracker

This project uses **bd (beads)** for issue tracking. Run `bd prime` to see full workflow context and commands.

### Quick Reference

```bash
bd ready              # Find available work
bd show <id>          # View issue details
bd update <id> --claim  # Claim work
bd close <id>         # Complete work
```

### Rules

- Use `bd` for ALL task tracking — do NOT use TodoWrite, TaskCreate, or markdown TODO lists
- Run `bd prime` for detailed command reference and session close protocol
- Use `bd remember` for persistent knowledge — do NOT use MEMORY.md files

**Architecture in one line:** issues live in a local Dolt DB; sync uses `refs/dolt/data` on your git remote; `.beads/issues.jsonl` is a passive export. See https://github.com/gastownhall/beads/blob/main/docs/core-concepts/sync-concepts.md for details and anti-patterns.

## Agent Context Profiles

The managed Beads block is task-tracking guidance, not permission to override repository, user, or orchestrator instructions.

- **Conservative (default)**: Use `bd` for task tracking. Do not run git commits, git pushes, or Dolt remote sync unless explicitly asked. At handoff, report changed files, validation, and suggested next commands.
- **Minimal**: Keep tool instruction files as pointers to `bd prime`; use the same conservative git policy unless active instructions say otherwise.
- **Team-maintainer**: Only when the repository explicitly opts in, agents may close beads, run quality gates, commit, and push as part of session close. A current "do not commit" or "do not push" instruction still wins.

## Session Completion

This protocol applies when ending a Beads implementation workflow. It is subordinate to explicit user, repository, and orchestrator instructions.

1. **File issues for remaining work** - Create beads for anything that needs follow-up
2. **Run quality gates** (if code changed) - Tests, linters, builds
3. **Update issue status** - Close finished work, update in-progress items
4. **Handle git/sync by active profile**:
   ```bash
   # Conservative/minimal/default: report status and proposed commands; wait for approval.
   git status

   # Team-maintainer opt-in only, unless current instructions forbid it:
   git pull --rebase
   git push
   git status
   ```
5. **Hand off** - Summarize changes, validation, issue status, and any blocked sync/commit/push step

**Critical rules:**
- Explicit user or orchestrator instructions override this Beads block.
- Do not commit or push without clear authority from the active profile or the current user request.
- If a required sync or push is blocked, stop and report the exact command and error.
<!-- END BEADS INTEGRATION -->


## Build & Test

Use [frontend/README.md](frontend/README.md) for frontend commands and
[scripts/README.md](scripts/README.md) for orchestration checks. Backend tests
run in Docker: `docker build --target test -t saraswati-api:test backend`, then
`docker run --rm saraswati-api:test`. Database checks run with
`cd db && bash test.sh`; the script creates isolated Docker resources. Do not
run backend dependencies or services on the host.

## Architecture Overview

_Foundations implemented; learning workflows remain planned — full requirements
in [SPECS.md](SPECS.md), verified status in [README.md](README.md)._ (Tauri/React frontend, Docker backend, per-user knowledge graph of concept nodes joined by typed directed edges, per-node learner model. Lesson-plan pipeline: pick the target node, expand backwards through prerequisite concepts until the user's existing knowledge is reached, then prune and merge the subgraph. AI tasks run as communicating subagents sharing learner and graph state.)

## Conventions & Patterns

Follow [AGENTS.md](AGENTS.md), keep work scoped to its Bead, and distinguish
worker-reported checks from coordinator-verified acceptance.
