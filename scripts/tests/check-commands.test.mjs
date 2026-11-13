import { test } from 'node:test';
import assert from 'node:assert/strict';
import { spawnSync } from 'node:child_process';
import {
  mkdtempSync,
  mkdirSync,
  writeFileSync,
  chmodSync,
  rmSync,
  readFileSync,
  copyFileSync,
} from 'node:fs';
import { tmpdir } from 'node:os';
import { join, resolve } from 'node:path';
import { fileURLToPath } from 'node:url';

const CHECK_SCRIPT_PATH = resolve(fileURLToPath(import.meta.url), '../../check.sh');

function setupFixture(t) {
  // Use a base directory and repo directory with spaces to verify path quoting
  const baseDir = mkdtempSync(join(tmpdir(), 'saraswati check test-'));
  t.after(() => rmSync(baseDir, { recursive: true, force: true }));

  const repoDir = join(baseDir, 'repo with spaces');
  const binDir = join(baseDir, 'bin');
  const logFile = join(baseDir, 'commands.log');

  mkdirSync(repoDir, { recursive: true });
  mkdirSync(join(repoDir, 'scripts'), { recursive: true });
  mkdirSync(join(repoDir, 'scripts/tests'), { recursive: true });
  mkdirSync(join(repoDir, 'frontend'), { recursive: true });
  mkdirSync(join(repoDir, 'backend'), { recursive: true });
  mkdirSync(join(repoDir, 'db'), { recursive: true });
  mkdirSync(join(repoDir, 'deploy'), { recursive: true });
  mkdirSync(binDir, { recursive: true });

  // Copy real check.sh
  const checkScript = join(repoDir, 'scripts/check.sh');
  copyFileSync(CHECK_SCRIPT_PATH, checkScript);
  chmodSync(checkScript, 0o755);

  // Stub db/test.sh
  const dbScript = join(repoDir, 'db/test.sh');
  writeFileSync(dbScript, `#!/usr/bin/env bash\necho "db:pwd:$(pwd)" >> "${logFile}"\n`);
  chmodSync(dbScript, 0o755);

  // Stub deploy/test-compose.sh
  const composeScript = join(repoDir, 'deploy/test-compose.sh');
  writeFileSync(composeScript, `#!/usr/bin/env bash\necho "compose:invoked" >> "${logFile}"\n`);
  chmodSync(composeScript, 0o755);

  // Helper to write stub executable
  const writeStub = (name, script) => {
    const filePath = join(binDir, name);
    writeFileSync(filePath, `#!/usr/bin/env bash\n${script}\n`);
    chmodSync(filePath, 0o755);
  };

  const dockerLogFile = join(baseDir, 'docker-argv.jsonl');

  // Stub docker: logs invocations, handles mock failure on run, logs rmi
  // Logs both traditional line and JSON argv to distinguish arguments with spaces
  writeStub(
    'docker',
    `
echo "docker:$*" >> "${logFile}"
args_json="["
sep=""
for arg in "$@"; do
    escaped=$(printf '%s' "$arg" | sed 's/\\\\/\\\\\\\\/g; s/"/\\\\"/g')
    args_json="\${args_json}\${sep}\\"\${escaped}\\""
    sep=","
done
args_json="\${args_json}]"
echo "\${args_json}" >> "${dockerLogFile}"

if [ "$1" = "run" ] && [ "\${STUB_DOCKER_FAIL_RUN:-}" = "1" ]; then
    exit 1
fi
exit 0
`
  );

  // Stub npm: logs invocations with current working directory, supports failure injection
  writeStub(
    'npm',
    `
echo "npm:$*:pwd:$(pwd)" >> "${logFile}"
if [ "\${STUB_NPM_FAIL:-}" = "$1" ]; then
    exit 1
fi
exit 0
`
  );

  // Stub cargo: logs invocations with current working directory
  writeStub(
    'cargo',
    `
echo "cargo:$*:pwd:$(pwd)" >> "${logFile}"
if [ "\${STUB_CARGO_FAIL:-}" = "$1" ]; then
    exit 1
fi
exit 0
`
  );

  // Stub node: logs invocation without recursive test execution
  writeStub(
    'node',
    `
echo "node:$*" >> "${logFile}"
exit 0
`
  );

  // Stub python3: logs invocation
  writeStub(
    'python3',
    `
echo "python3:$*" >> "${logFile}"
exit 0
`
  );

  const runCheck = (args = [], options = {}) => {
    return spawnSync(checkScript, args, {
      cwd: options.cwd || baseDir,
      env: {
        PATH: `${binDir}:${process.env.PATH}`,
        ...options.env,
      },
      encoding: 'utf-8',
    });
  };

  const getLogLines = () => {
    try {
      return readFileSync(logFile, 'utf-8')
        .split('\n')
        .map((l) => l.trim())
        .filter(Boolean);
    } catch {
      return [];
    }
  };

  const getDockerCalls = () => {
    try {
      return readFileSync(dockerLogFile, 'utf-8')
        .split('\n')
        .map((l) => l.trim())
        .filter(Boolean)
        .map((l) => JSON.parse(l));
    } catch {
      return [];
    }
  };

  return { baseDir, repoDir, checkScript, logFile, dockerLogFile, runCheck, getLogLines, getDockerCalls };
}

test('help and unknown argument dispatch handling', (t) => {
  const { runCheck } = setupFixture(t);

  const helpRes = runCheck(['--help'], { cwd: tmpdir() });
  assert.equal(helpRes.status, 0);
  assert.match(helpRes.stdout, /Usage: scripts\/check\.sh <target>/);

  const shortHelpRes = runCheck(['-h'], { cwd: tmpdir() });
  assert.equal(shortHelpRes.status, 0);
  assert.match(shortHelpRes.stdout, /Available targets:/);

  const unknownRes = runCheck(['invalid-command']);
  assert.equal(unknownRes.status, 2);
  assert.match(unknownRes.stderr, /Unknown argument 'invalid-command'/);

  const noArgRes = runCheck([]);
  assert.equal(noArgRes.status, 2);
  assert.match(noArgRes.stderr, /Expected exactly 1 argument/);

  const extraArgRes = runCheck(['frontend', 'extra']);
  assert.equal(extraArgRes.status, 2);
});

test('frontend check dispatch and execution inside frontend/ with spaces in path', (t) => {
  const { repoDir, runCheck, getLogLines } = setupFixture(t);

  const res = runCheck(['frontend'], { cwd: tmpdir() });
  assert.equal(res.status, 0);

  const lines = getLogLines();
  const frontendDir = join(repoDir, 'frontend');

  assert.equal(lines[0], `npm:ci:pwd:${frontendDir}`);
  assert.equal(lines[1], `npm:test:pwd:${frontendDir}`);
  assert.equal(lines[2], `npm:run build:pwd:${frontendDir}`);
  assert.equal(
    lines[3],
    `cargo:fmt --manifest-path src-tauri/Cargo.toml --check:pwd:${frontendDir}`
  );
});

test('api check builds and runs test target, cleaning up only owned unique image tag', (t) => {
  const { repoDir, runCheck, getLogLines, getDockerCalls } = setupFixture(t);

  const res = runCheck(['api'], { cwd: tmpdir() });
  assert.equal(res.status, 0);

  const lines = getLogLines();
  assert.equal(lines.length, 3);

  // Line 0: docker build
  const buildLine = lines[0];
  assert.match(buildLine, /^docker:build --target test -t (saraswati-api:check-[^\s]+) -f /);

  const tagMatch = buildLine.match(/-t (saraswati-api:check-[^\s]+)/);
  assert.ok(tagMatch, 'Image tag must follow saraswati-api:check-* pattern');
  const ownedTag = tagMatch[1];

  // Robust argv assertions distinguishing arguments with spaces
  const dockerCalls = getDockerCalls();
  assert.equal(dockerCalls.length, 3);

  const buildArgs = dockerCalls[0];
  assert.equal(buildArgs[0], 'build');
  assert.equal(buildArgs[1], '--target');
  assert.equal(buildArgs[2], 'test');
  assert.equal(buildArgs[3], '-t');
  assert.equal(buildArgs[4], ownedTag);
  assert.equal(buildArgs[5], '-f');
  assert.equal(buildArgs[6], join(repoDir, 'backend/Dockerfile'));
  assert.equal(buildArgs[7], repoDir);
  assert.equal(buildArgs.length, 8);

  // Line 1: docker run --rm
  assert.equal(lines[1], `docker:run --rm ${ownedTag}`);
  assert.deepEqual(dockerCalls[1], ['run', '--rm', ownedTag]);

  // Line 2: docker rmi
  assert.equal(lines[2], `docker:rmi ${ownedTag}`);
  assert.deepEqual(dockerCalls[2], ['rmi', ownedTag]);
});

test('api check cleans up owned image tag on failure and preserves failure code', (t) => {
  const { repoDir, runCheck, getLogLines, getDockerCalls } = setupFixture(t);

  const res = runCheck(['api'], {
    cwd: tmpdir(),
    env: { STUB_DOCKER_FAIL_RUN: '1' },
  });
  assert.equal(res.status, 1);

  const lines = getLogLines();
  assert.equal(lines.length, 3);

  const buildLine = lines[0];
  const tagMatch = buildLine.match(/-t (saraswati-api:check-[^\s]+)/);
  assert.ok(tagMatch);
  const ownedTag = tagMatch[1];

  const dockerCalls = getDockerCalls();
  assert.equal(dockerCalls.length, 3);

  const buildArgs = dockerCalls[0];
  assert.equal(buildArgs[0], 'build');
  assert.equal(buildArgs[1], '--target');
  assert.equal(buildArgs[2], 'test');
  assert.equal(buildArgs[3], '-t');
  assert.equal(buildArgs[4], ownedTag);
  assert.equal(buildArgs[5], '-f');
  assert.equal(buildArgs[6], join(repoDir, 'backend/Dockerfile'));
  assert.equal(buildArgs[7], repoDir);
  assert.equal(buildArgs.length, 8);

  assert.equal(lines[1], `docker:run --rm ${ownedTag}`);
  assert.deepEqual(dockerCalls[1], ['run', '--rm', ownedTag]);

  assert.equal(lines[2], `docker:rmi ${ownedTag}`);
  assert.deepEqual(dockerCalls[2], ['rmi', ownedTag]);
});

test('db and compose checks dispatch to respective scripts', (t) => {
  const { repoDir, runCheck, getLogLines } = setupFixture(t);

  const dbRes = runCheck(['db'], { cwd: tmpdir() });
  assert.equal(dbRes.status, 0);

  const composeRes = runCheck(['compose'], { cwd: tmpdir() });
  assert.equal(composeRes.status, 0);

  const lines = getLogLines();
  assert.equal(lines[0], `db:pwd:${join(repoDir, 'db')}`);
  assert.equal(lines[1], 'compose:invoked');
});

test('orchestration check dispatch runs node and python without recursive execution', (t) => {
  const { runCheck, getLogLines } = setupFixture(t);

  const res = runCheck(['orchestration'], { cwd: tmpdir() });
  assert.equal(res.status, 0);

  const lines = getLogLines();
  assert.equal(lines.length, 2);
  assert.match(lines[0], /^node:--test /);
  assert.match(lines[1], /^python3:-m unittest discover -s /);
});

test('all check stops on first failure and executes sequentially', (t) => {
  const { runCheck, getLogLines } = setupFixture(t);

  // When npm test fails, execution must halt immediately
  const failRes = runCheck(['all'], {
    cwd: tmpdir(),
    env: { STUB_NPM_FAIL: 'test' },
  });
  assert.equal(failRes.status, 1);

  const failLines = getLogLines();
  assert.ok(failLines.length >= 2);
  assert.match(failLines[0], /^npm:ci:/);
  assert.match(failLines[1], /^npm:test:/);
  // Must NOT have run build or subsequent api/db/compose/orchestration checks
  assert.ok(!failLines.some((l) => l.startsWith('npm:run build')));
  assert.ok(!failLines.some((l) => l.startsWith('docker:')));
  assert.ok(!failLines.some((l) => l.startsWith('db:')));
  assert.ok(!failLines.some((l) => l.startsWith('compose:')));
});
