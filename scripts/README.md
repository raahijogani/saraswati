# Development worker orchestration

This tooling supervises development workers, not the application's runtime AI.
The coordinator owns Beads assignments, architecture, review, tests and local
integration. Workers use explicit Gemini models through the installed `agy` CLI.

## Completion monitoring

Pi loads `.pi/extensions/worker-completions.ts` on startup or `/reload`. The
extension scans local status files every two seconds without calling any model.
Only a completed run (or a missing result after its deadline) queues a coordinator
turn. It sends structured status, never instructions copied from worker logs.

The ignored `.pi/worker-state/manifest.json` has this shape:

```json
{
  "version": 1,
  "coordinatorSessionId": "the-owning-pi-session-id",
  "jobs": [{
    "id": "unique-run-id",
    "bead": "saraswati-example",
    "branch": "task-branch",
    "worktree": "/absolute/path/to/task-worktree",
    "model": "gemini-3.8-flash-high",
    "scopes": ["backend/src/saraswati_api/example/**"],
    "timeoutSeconds": 900,
    "deadlineMs": 2000000000000,
    "reviewed": false
  }]
}
```

Before launching, write a self-contained prompt to
`.pi/worker-state/prompts/<run-id>.txt` in the main checkout. From the matching
worktree, `python3 scripts/agy_worker.py` resolves the shared manifest through
Git's common directory. Each run gets a command-enabled session-local AGY
settings file, scoped direct-edit permissions, a log, a lock and an atomic
structured result. Worktrees are **not security sandboxes**: shell access can
write outside the direct-edit scope, so review workers and never provide secrets.
Workers must not commit, push, change Beads, or broaden their assigned scope.

The coordinator initially launches at most three disjoint tasks, reviews actual
diffs and runs checks, commits/integrates accepted work, closes the corresponding
Beads, then dispatches newly unblocked tasks from the updated baseline. A zero
exit code is not approval. Permission denials, empty AGY results and model
mismatches count as failures. A retry needs a fresh run ID and a reviewed plan.

Monitoring works only while the host and Pi are running. Results survive Pi
restarts; recover assignments from Beads, then use `/worker-monitor claim` to
transfer notification ownership to the current session. Explicit claim replays
unreviewed completed jobs even if previously notified (normal reload does not
reset acknowledgments). Review integration must check each job's `reviewed` and
`disposition` in `manifest.jobs` before repeating app actions: recovery provides at-least-once delivery,
not exactly-once across crashes. `/worker-monitor` shows monitor ownership and scans
immediately. Mark reviewed runs in the manifest to avoid unnecessary notifications.
Logs, prompts and settings are local and ignored by Git; record durable task outcomes
and recovery pointers in Beads.

## Orchestration checks

Run from the repository root (no model calls):

```bash
node --test scripts/tests/*.test.mjs
PYTHONDONTWRITEBYTECODE=1 python3 -m unittest discover -s scripts/tests -p 'test_*.py'
```

These are host orchestration tests. Application backend/database code and its
tests must still run inside Docker.

## Developer check runner

A location-independent check script is available at `scripts/check.sh`, also
accessible via the root `Makefile`.

```bash
# Run all checks sequentially (stops on first failure)
make check
# or: ./scripts/check.sh all

# Show available check targets
make help
# or: ./scripts/check.sh --help
```

### Targets and environments

- `frontend` (`make check-frontend`): Runs host `npm ci`, `npm test`, and
  `npm run build` inside `frontend/`, and verifies Rust formatting with
  `cargo fmt --manifest-path src-tauri/Cargo.toml --check`.
  *Note:* This validates frontend web assets, unit tests, and Rust source format.
  A full native Tauri desktop application build is not yet verified in these checks.
- `orchestration` (`make check-orchestration`): Runs development worker orchestration
  unit tests (`node --test` and host Python `unittest` on `scripts/tests/`).
  Host Python is used strictly for these development tooling tests.
- `api` (`make check-api`): Delegates to `backend/test.sh`, which builds the
  `test` stage of `backend/Dockerfile` from the repository root, starts disposable
  PostgreSQL 16 on a unique private Docker network, applies Alembic migrations,
  then runs `pytest` in a named API container. It uses explicit disposable database
  credentials rather than an inherited `DATABASE_URL`, publishes no ports, and
  keeps PostgreSQL data in ephemeral tmpfs storage. Exit and signal cleanup removes
  only that invocation's containers, network and uniquely tagged image. Backend
  Python and its dependencies never run on the host.
- `db` (`make check-db`): Invokes `db/test.sh` inside `db/`, which runs PostgreSQL
  16 in an ephemeral container, applies Alembic migrations up/down/up, and runs
  database schema integrity tests inside Docker.
- `compose` (`make check-compose`): Invokes `deploy/test-compose.sh`, which exercises
  full Docker Compose lifecycle, health check readiness, migrations, in-container
  API health verification, and data persistence across service restarts in strict
  isolation.
- `all` (`make check`): Runs `frontend`, `api`, `db`, `compose`, and `orchestration`
  sequentially, stopping on the first failure.

*Note:* Learning workflows remain under development and are not implemented.
