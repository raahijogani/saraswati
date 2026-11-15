# Agent and contributor guidance

## Project context

Saraswati is a keyboard-driven, graph-based learning application with a separate,
remotely hostable backend. Initial API, database, and desktop scaffolds are
implemented; the learning workflows remain under development. See README.md
for verified status rather than assuming every specification is implemented.

- Read [README.md](README.md) for the project overview.
- Read [SPECS.md](SPECS.md) for detailed product requirements and the planned stack.
- Keep the README focused on orientation; put detailed product requirements in
  SPECS.md and contributor instructions in this file.
- Do not describe planned features as implemented or document setup commands
  that do not exist.

## Implementation constraints

- Keep the backend and its supporting services inside Docker. Initially test
  against a local container, while preserving remote frontend connectivity to a
  server-hosted backend.
- Use Tauri, React, and the frontend technologies listed in SPECS.md.
- Preserve the minimal, keyboard-first interface, Vim-style navigation, hint-based
  focus jumps, Computer Modern typography, and the specified color palette.
- Ground teaching content in uploaded documents and online searches rather than
  relying on ungrounded generation.
- Preserve the emphasis on learner reasoning and multidimensional understanding,
  rather than tracking only correct or incorrect answers.

## AI implementation direction

- Begin with support for a simple chat-completion API. Support for signing in
  with an OpenAI subscription, possibly through OAuth, is a later goal, not an
  initial requirement.
- Separate application AI tasks into subagents to limit the context consumed by
  any one session.
- Enable those subagents to communicate and share information about the learner
  and knowledge graph.
- Provide efficient graph queries: learner-model data associated with individual
  nodes may be substantial.
- Give relevant application subagents access to uploaded documents and online
  search results.
- Lesson-plan generation is iterative: work backwards from the user's target
  concept (an explicit request or one extracted from uploaded documents), adding
  prerequisite concepts until the subgraph reaches the edge of the user's
  existing knowledge, then prune and merge the subgraph. See the plan generation
  pipeline in SPECS.md.

These subagent requirements describe the application's runtime AI architecture,
not a requirement to delegate repository development work.

## Build and test guidance

- Run `make check` for the repository quality gates, or `make check-api` and
  `make check-db` for targeted container-only backend/database checks.
- See [frontend/README.md](frontend/README.md) for frontend commands and
  [scripts/README.md](scripts/README.md) for all check targets and orchestration.
- Database checks create isolated Docker resources. Do not run backend
  dependencies or services on the host.
- Keep changes scoped to their Bead and distinguish worker-reported checks from
  coordinator-verified acceptance.

## Autonomous development authority

The project owner authorized the coordinator to own autonomous development,
worker management, routine approvals, validation, and local integration. This
explicit project policy overrides the conservative Git default below:

- The coordinator may create worktrees, assign and review tasks, run checks,
  update/close Beads, and make local development commits and merges without
  asking for routine approval. Keep changes attributable to their task.
- Prefer Antigravity (`agy`) with explicit Gemini models for implementation
  workers. The owner temporarily authorized OpenAI-backed implementation to
  unblock application development while AGY authentication is deferred. Keep
  those tasks narrow and honor the existing usage limits (50% weekly ceiling
  or five-hour allowance exhaustion, whichever comes first). Do not spend more
  time on AGY setup unless the owner asks; do not introduce paid API services.
  OpenAI remains responsible for substantial planning, review, and integration,
  not polling.
- Initially run at most three implementation workers concurrently, each owning
  a disjoint scope and a bounded task with a 15-minute execution limit. Review
  failures before one targeted retry; do not retry indefinitely or silently
  switch to a paid/fallback model.
- Verify actual diffs and relevant checks before integration or closing work.
  Worker exit code zero alone is not evidence of success. Commit reviewed
  changes before dispatching dependent work from the new baseline.
- Persist assignments and recovery information in Beads. A deterministic
  completion watcher should wake the coordinator; an idle chat is not itself
  a supervisor. Completion monitoring requires Pi and the host to remain
  running; on restart, recover unfinished/completed runs from persisted state.
- Public pushes/deployments, destructive data operations, credential changes,
  and new paid services still require explicit owner authorization. Stop and
  report genuine architectural or safety blockers rather than guessing.

<!-- BEGIN BEADS INTEGRATION v:1 profile:minimal hash:46cd31e7 -->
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
   bd dolt push
   git push
   git status
   ```
5. **Hand off** - Summarize changes, validation, issue status, and any blocked sync/commit/push step

**Critical rules:**
- Explicit user or orchestrator instructions override this Beads block.
- Do not commit or push without clear authority from the active profile or the current user request.
- If a required sync or push is blocked, stop and report the exact command and error.
<!-- END BEADS INTEGRATION -->

<!-- BEGIN BEADS CODEX SETUP: generated by bd setup codex -->
## Beads Issue Tracker

Use Beads (`bd`) for durable task tracking in repositories that include it. Use the `beads` skill at `.agents/skills/beads/SKILL.md` (project install) or `~/.agents/skills/beads/SKILL.md` (global install) for Beads workflow guidance, then use the `bd` CLI for issue operations.

### Quick Reference

```bash
bd ready                # Find available work
bd show <id>            # View issue details
bd update <id> --claim  # Claim work
bd close <id>           # Complete work
bd prime                # Refresh Beads context
```

### Rules

- Use `bd` for all task tracking; do not create markdown TODO lists.
- Run `bd prime` when Beads context is missing or stale. Codex 0.129.0+ can load Beads context automatically through native hooks; use `/hooks` to inspect or toggle them.
- Keep persistent project memory in Beads via `bd remember`; do not create ad hoc memory files.

**Architecture in one line:** issues live in a local Dolt DB; sync uses `refs/dolt/data` on your git remote; `.beads/issues.jsonl` is a passive export. See https://github.com/gastownhall/beads/blob/main/docs/core-concepts/sync-concepts.md for details and anti-patterns.
<!-- END BEADS CODEX SETUP -->
