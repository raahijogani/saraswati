# Development worker orchestration

This tooling supervises development workers, not the application's runtime AI.
The coordinator owns Beads assignments, architecture, review, tests and local
integration. Workers use explicit Gemini models through the installed `agy` CLI. New implementation workers default to `gemini-4-hydrogen-high`; use `gemini-4-hydrogen-xhigh` only for unusually difficult security, concurrency or architecture work, and lower Hydrogen tiers for mechanical tasks. An authenticated GitHub Copilot CLI account may be used as a fallback with `scripts/copilot_worker.py` and manifest model `copilot-auto`; Student accounts generally expose automatic routing rather than a selectable hosted model.

## Completion monitoring

Pi loads `.pi/extensions/worker-completions.ts` on startup or `/reload`. The
extension scans local status files every two seconds without calling any model.
A completed run, a missing result after its deadline, or a confirmed five-hour
quota reset can queue a coordinator turn. The extension sends structured status,
never instructions copied from worker logs.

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
    "model": "gemini-4-hydrogen-high",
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

### Automatic quota pause and resume

The owning Pi session needs the local `~/.pi/agent/extensions/codex-usage.ts`
publisher. It shares numeric usage snapshots from its existing read-only poll
with the project monitor; the monitor does not make quota requests. At a reported
98% five-hour usage, the monitor records a pause in ignored
`.pi/worker-state/quota-pause.json`, stops queuing turns, and stops the coordinator
at the next model/tool boundary. It does not kill an active shell command or
independent Gemini workers. Usage reporting is periodic and can lag; this is a
guard on observed usage, not a hard provider-side cap.

After the recorded reset time, a fresh reading below 98% with a later reset time
wakes the coordinator and replays unreviewed completions. Missing or stale five-hour telemetry still blocks work. `/worker-monitor pause`
disables automatic resumption; `/worker-monitor claim` removes the manual pause
but does not bypass quota checks. Keep the host and Pi running for automatic
wakeups. A reload or restart of the same Pi session preserves the pause record.

## Optional Pi ACP provider trial

The project declares `fdkevin0/pi-agy-acp` at commit
`19f4c26b09d78266f94fbd85740a6edc5ca3df00` in `.pi/settings.json`.
Its resource lists are intentionally empty: normal coordinator sessions do not
load the provider or change their model/cache-warming behavior. A trial worker
must explicitly load `.pi/git/github.com/fdkevin0/pi-agy-acp/index.ts` with
`pi --no-extensions -e <absolute-extension-path>`, select provider
`antigravity-acp`, model `gemini-3.8-flash`, and thinking level `high`.
The Git checkout is a local dependency cache, not versioned source.

This is **not yet an active worker backend**. The existing `agy_worker.py`
runner and manifest remain unchanged. An isolated live probe reached the ACP
server but failed authentication; no implementation workers have been relaunched
through this provider. A successful model listing or process exit code does not
prove inference: inspect the final assistant `stopReason` and actual response.

Set `PI_AGY_COMMAND=/usr/sbin/agy` and a separate, absolute `PI_AGY_HOME` under
ignored `.pi/worker-state/` for **each** concurrent Pi worker. Copilot workers use the authenticated `copilot` CLI profile instead; never copy tokens into worker prompts, manifests or logs. Create the home
with private directory permissions and use a restrictive umask. Never reuse the
normal AGY profile: the extension cleans conversation artifacts inside its home.
Its documented authentication setup may copy an existing OAuth token into that
private cache; this trial was explicitly approved by the operator. Never commit
or print the cache, tokens, login URLs, or raw authentication logs.

If the isolated profile needs authentication, the operator can run this in a
local terminal after setting `PI_AGY_HOME` to that worker's private home:

```bash
/usr/sbin/agy acp --login --gemini-dir "$PI_AGY_HOME" --app-data-dir agy
```

Keep real-task dispatch blocked until a bounded Gemini-only response succeeds
and tool permissions/cancellation are verified. ACP and Pi tools are not a
security sandbox. Do not enable YOLO permissions or use another provider as an
automatic authentication fallback.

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
  Python and its dependencies never run on the host. Exercises backend test suites
  covering authentication, graph reads, lesson-plan catalog/subgraphs, document
  upload/storage, text and PDF extraction, multi-source retrieval, claim evidence
  grounding, and agent job control plane/telemetry.
- `db` (`make check-db`): Invokes `db/test.sh` inside `db/`, which runs PostgreSQL
  16 in an ephemeral container, applies Alembic migrations up/down/up, and runs
  database schema integrity tests inside Docker.
- `compose` (`make check-compose`): Invokes `deploy/test-compose.sh`, which exercises
  full Docker Compose lifecycle, health check readiness, migrations, in-container
  API health verification, and data persistence across service restarts in strict
  isolation (confirming both PostgreSQL row and private document volume marker retention).
- `all` (`make check`): Runs `frontend`, `api`, `db`, `compose`, and `orchestration`
  sequentially, stopping on the first failure.

### Additional developer checks and fixtures

- **Standalone native desktop HTTP client loopback test**:
  ```bash
  cargo test --locked --manifest-path frontend/src-tauri/Cargo.toml --test backend_http
  ```
  *Note:* Uses system OpenSSL on Linux (supports OpenSSL 3; see [frontend/README.md](../frontend/README.md) if your system defaults to OpenSSL 4).
- **Native operation and IPC unit tests**:
  ```bash
  cargo test --locked --manifest-path frontend/src-tauri/Cargo.toml --lib
  ```
- **Isolated native smoke backend fixture helper**:
  ```bash
  deploy/with-native-smoke-backend.sh -- <command> [args...]
  ```
  Spawns an isolated, dynamic-port Compose backend on loopback, seeds synthetic test user and concept fixtures, verifies `/health`, executes the callback command with `SARASWATI_SMOKE_*` environment variables, and tears down all isolated resources cleanly on exit (see [deploy/README.md](../deploy/README.md)).
- **OpenAPI schema export and drift verification**:
  ```bash
  ./backend/export-openapi.sh > /tmp/openapi-v1.json
  npm run api:check --prefix frontend
  ```

*Note:* Planning supports two explicit modes: the deterministic smoke path
(`SARASWATI_ENABLE_LOCAL_PLANNING_EXECUTOR=1`) and provider-backed strict-JSON
planning (`SARASWATI_ENABLE_AI_PLANNING_EXECUTOR=1` plus `SARASWATI_AI_*`
settings). The provider mode is now wired and tested against mocked responses;
source-grounded teaching, assessment, artifact generation, and live search remain
follow-up runtime slices.
