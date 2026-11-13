#!/usr/bin/env python3
"""Run one coordinator-assigned AGY task; persist completion for Pi's watcher.

This is host orchestration tooling, not backend application execution. The
coordinator owns dispatch, review, checks and integration; this runner does not
mark issues done, commit code, or infer that model output is trustworthy.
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


def write_json(path, value):
    temporary = path.with_suffix(path.suffix + f'.{os.getpid()}.tmp')
    temporary.write_text(json.dumps(value, indent=2) + '\n')
    temporary.replace(path)


def classify(log, model, returncode):
    if returncode != 0:
        return returncode, 'failed'
    events = []
    for line in log.read_text(errors='replace').splitlines():
        try:
            events.append(json.loads(line))
        except ValueError:
            pass
    initial = next((e.get('init', {}) for e in events if e.get('event') == 'init'), {})
    result = next((e.get('result', {}) for e in reversed(events) if e.get('event') == 'result'), {})
    valid = (initial.get('model') == model and result.get('status') == 'SUCCESS'
             and bool(result.get('response', '').strip()) and not result.get('denied_actions'))
    return (0, 'needs_review') if valid else (3, 'failed')


def main():
    cwd = Path.cwd().resolve()
    common = subprocess.check_output(['git', 'rev-parse', '--git-common-dir'], text=True).strip()
    root = (cwd / common).resolve().parent
    state = root / '.pi' / 'worker-state'
    manifest = json.loads((state / 'manifest.json').read_text())
    branch = subprocess.check_output(['git', 'branch', '--show-current'], text=True).strip()
    jobs = [j for j in manifest['jobs'] if j['branch'] == branch and not j.get('reviewed')]
    if len(jobs) != 1:
        raise ValueError('Expected exactly one unreviewed assignment for this branch')
    job = jobs[0]
    run_id = job['id']
    if not re.fullmatch(r'[a-z0-9][a-z0-9.-]{0,80}', run_id):
        raise ValueError('Invalid run ID')
    if Path(job['worktree']).resolve() != cwd:
        raise ValueError('Assignment does not match current worktree')
    model = job['model']
    if not model.startswith('gemini-'):
        raise ValueError('Only explicit Gemini models are authorized for workers')
    timeout = job.get('timeoutSeconds', 900)
    if not isinstance(timeout, int) or not 1 <= timeout <= 900:
        raise ValueError('Worker timeout must be between 1 and 900 seconds')
    scopes = job['scopes']
    if not scopes or any(Path(s).is_absolute() or '..' in Path(s).parts for s in scopes):
        raise ValueError('Assignment scopes must be repository-relative')
    for directory in ('results', 'logs', 'settings', 'locks'):
        (state / directory).mkdir(parents=True, exist_ok=True)
    result_path = state / 'results' / f'{run_id}.json'
    if result_path.exists():
        raise ValueError('Run already finished; a retry needs a new run ID')
    lock = (state / 'locks' / f'{run_id}.lock').open('w')
    fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
    settings = state / 'settings' / f'{run_id}.json'
    write_json(settings, {'permissions': {'allow': ['command(*)'] +
        [f'write_file({cwd}/{scope})' for scope in scopes]}})
    settings.chmod(0o600)
    prompt = (state / 'prompts' / f'{run_id}.txt').read_text()
    log = state / 'logs' / f'{run_id}.jsonl'
    command = ['agy', '--model', model, '--settings', str(settings),
               '--print-timeout', f'{max(1, timeout - 30)}s', '--output-format', 'stream-json',
               '--print', prompt]
    started = time.time()
    code, status, error = 1, 'failed', None
    process = None
    try:
        with log.open('w') as stream:
            process = subprocess.Popen(command, stdout=stream, stderr=subprocess.STDOUT,
                                       start_new_session=True)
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
        code, status = classify(log, model, code)
    except BaseException as exc:
        error = str(exc)
        if process is not None and process.poll() is None:
            os.killpg(process.pid, signal.SIGTERM)
        code, status = 130 if isinstance(exc, KeyboardInterrupt) else 1, 'failed'
    finally:
        write_json(result_path, {'runId': run_id, 'bead': job['bead'], 'model': model,
                   'exitCode': code, 'status': status, 'startedAt': started,
                   'finishedAt': time.time(), 'error': error})
    print(f'{run_id}: {status}; result={result_path}; log={log}', flush=True)
    return code


if __name__ == '__main__':
    sys.exit(main())
