#!/usr/bin/env python3
"""Run one coordinator-assigned GitHub Copilot CLI task.

This is an optional worker backend for authenticated Copilot accounts. It keeps
Beads/manifest ownership and review in the coordinator; workers never commit,
push, or mutate Beads.
"""
import fcntl
import json
import os
from pathlib import Path
import re
import signal
import subprocess
import sys
import time
import urllib.error
import urllib.request


def write_json(path, value):
    temporary = path.with_suffix(path.suffix + f".{os.getpid()}.tmp")
    temporary.write_text(json.dumps(value, indent=2) + "\n")
    temporary.replace(path)


def notify_completion(result):
    endpoint = os.environ.get(
        "SARASWATI_WORKER_NTFY_URL", "https://ntfy.raahijogani.com/pi"
    )
    body = (
        f"Copilot worker {result['runId']} finished with status "
        f"{result['status']} (exit {result['exitCode']}). "
        f"Review result: {result['runId']}.json"
    ).encode()
    request = urllib.request.Request(
        endpoint,
        data=body,
        headers={"Title": f"Copilot worker {result['status']}"},
        method="POST",
    )
    try:
        with urllib.request.urlopen(request, timeout=5):
            pass
    except (OSError, urllib.error.URLError):
        # Completion persistence is authoritative; notification is best effort.
        pass


def main():
    cwd = Path.cwd().resolve()
    common = subprocess.check_output(["git", "rev-parse", "--git-common-dir"], text=True).strip()
    root = (cwd / common).resolve().parent
    state = root / ".pi" / "worker-state"
    manifest = json.loads((state / "manifest.json").read_text())
    branch = subprocess.check_output(["git", "branch", "--show-current"], text=True).strip()
    jobs = [j for j in manifest["jobs"] if j["branch"] == branch and not j.get("reviewed")]
    if len(jobs) != 1:
        raise ValueError("Expected exactly one unreviewed assignment for this branch")
    job = jobs[0]
    run_id = job["id"]
    if not re.fullmatch(r"[a-z0-9][a-z0-9.-]{0,80}", run_id):
        raise ValueError("Invalid run ID")
    if Path(job["worktree"]).resolve() != cwd:
        raise ValueError("Assignment does not match current worktree")
    model = job.get("model", "copilot-auto")
    if model not in ("copilot-auto", "auto"):
        raise ValueError("Copilot workers must use copilot-auto or auto")
    timeout = job.get("timeoutSeconds", 900)
    if not isinstance(timeout, int) or not 1 <= timeout <= 900:
        raise ValueError("Worker timeout must be between 1 and 900 seconds")
    scopes = job["scopes"]
    if not scopes or any(Path(s).is_absolute() or ".." in Path(s).parts for s in scopes):
        raise ValueError("Assignment scopes must be repository-relative")
    for directory in ("results", "logs", "locks"):
        (state / directory).mkdir(parents=True, exist_ok=True)
    result_path = state / "results" / f"{run_id}.json"
    if result_path.exists():
        raise ValueError("Run already finished; a retry needs a new run ID")
    lock = (state / "locks" / f"{run_id}.lock").open("w")
    fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
    prompt = (state / "prompts" / f"{run_id}.txt").read_text()
    log = state / "logs" / f"{run_id}.jsonl"
    command = [
        "copilot", "--model", "auto", "--autopilot", "--silent",
        "--output-format", "json", "--stream", "off", "-p", prompt,
        "--allow-tool", "shell(npm:*)", "--allow-tool", "shell(cargo:*)",
        "--allow-tool", "shell(python:*)", "--allow-tool", "shell(pytest:*)",
        "--allow-tool", "shell(git status)", "--allow-tool", "shell(git diff:*)",
        "--deny-tool", "shell(git commit)", "--deny-tool", "shell(git push)",
        "--deny-tool", "shell(bd)",
    ]
    for scope in scopes:
        command.extend(["--allow-tool", f"write({scope})"])
    started = time.time()
    code, status, error = 1, "failed", None
    process = None
    try:
        with log.open("w") as stream:
            process = subprocess.Popen(command, stdout=stream, stderr=subprocess.STDOUT,
                                       cwd=cwd, start_new_session=True)
            try:
                code = process.wait(timeout=timeout)
            except subprocess.TimeoutExpired:
                os.killpg(process.pid, signal.SIGTERM)
                try:
                    process.wait(timeout=10)
                except subprocess.TimeoutExpired:
                    os.killpg(process.pid, signal.SIGKILL)
                    process.wait()
                code = 124
        output = log.read_text(errors="replace")
        if code == 0 and output.strip() and not any(x in output for x in ("RESOURCE_EXHAUSTED", "AUTHENTICATION_REQUIRED", "Permission denied")):
            status = "needs_review"
        else:
            status = "failed"
            if code == 0:
                code = 3
    except BaseException as exc:
        error = str(exc)
        if process is not None and process.poll() is None:
            os.killpg(process.pid, signal.SIGTERM)
        code, status = 130 if isinstance(exc, KeyboardInterrupt) else 1, "failed"
    finally:
        result = {"runId": run_id, "bead": job["bead"], "model": model,
                  "exitCode": code, "status": status, "startedAt": started,
                  "finishedAt": time.time(), "error": error}
        write_json(result_path, result)
        notify_completion(result)
    print(json.dumps(result, sort_keys=True), flush=True)
    print(f"{run_id}: {status}; result={result_path}; log={log}", flush=True)
    return code


if __name__ == "__main__":
    sys.exit(main())
