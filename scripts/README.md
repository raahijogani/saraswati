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
transfer notification ownership to the current session. `/worker-monitor` shows
monitor ownership and scans immediately. Mark reviewed runs in the manifest to
avoid unnecessary notifications. Logs, prompts and settings are local and ignored
by Git; record durable task outcomes and recovery pointers in Beads.

## Orchestration checks

Run from the repository root (no model calls):

```bash
node --test scripts/tests/worker-state.test.mjs
PYTHONDONTWRITEBYTECODE=1 python3 -m unittest discover -s scripts/tests -p 'test_*.py'
```

These are host orchestration tests. Application backend/database code and its
tests must still run inside Docker.
