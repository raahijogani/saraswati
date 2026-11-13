import { test } from 'node:test';
import assert from 'node:assert/strict';
import { spawnSync, spawn } from 'node:child_process';
import {
  mkdtempSync,
  mkdirSync,
  writeFileSync,
  chmodSync,
  rmSync,
  readFileSync,
  copyFileSync,
  existsSync,
} from 'node:fs';
import { tmpdir } from 'node:os';
import { join, resolve } from 'node:path';
import { fileURLToPath } from 'node:url';

const REAL_BACKEND_TEST_SH = resolve(
  fileURLToPath(import.meta.url),
  '../../../backend/test.sh'
);

function setupFixture(t) {
  // Use a base directory and repo directory with spaces to verify path quoting
  const baseDir = mkdtempSync(join(tmpdir(), 'saraswati api test-'));
  t.after(() => rmSync(baseDir, { recursive: true, force: true }));

  const repoDir = join(baseDir, 'repo with spaces');
  const binDir = join(baseDir, 'bin');
  const dockerLogFile = join(baseDir, 'docker-argv.jsonl');
  const sleepLogFile = join(baseDir, 'sleep-argv.jsonl');
  const counterFile = join(baseDir, 'pg-ready-counter.txt');
  const signalMarkerFile = join(baseDir, 'signal-marker.txt');

  mkdirSync(repoDir, { recursive: true });
  mkdirSync(join(repoDir, 'backend'), { recursive: true });
  mkdirSync(join(repoDir, 'db'), { recursive: true });
  mkdirSync(binDir, { recursive: true });

  // Copy real backend/test.sh
  const backendScript = join(repoDir, 'backend/test.sh');
  copyFileSync(REAL_BACKEND_TEST_SH, backendScript);
  chmodSync(backendScript, 0o755);

  // Provide dummy backend/Dockerfile so path exists
  writeFileSync(join(repoDir, 'backend/Dockerfile'), '# dummy Dockerfile\n');

  // Stub sleep executable: logs invocations and finishes immediately
  const sleepStub = join(binDir, 'sleep');
  writeFileSync(
    sleepStub,
    `#!/usr/bin/env bash
if [ -n "\${SLEEP_LOG_FILE:-}" ]; then
  echo "[\\"$1\\"]" >> "\${SLEEP_LOG_FILE}"
fi
exit 0
`
  );
  chmodSync(sleepStub, 0o755);

  // Stub docker executable: logs argv JSON preserving spaces and handles simulation modes
  const dockerStub = join(binDir, 'docker');
  writeFileSync(
    dockerStub,
    `#!/usr/bin/env node
import { appendFileSync, readFileSync, writeFileSync } from 'node:fs';

const logFile = process.env.DOCKER_LOG_FILE;
const args = process.argv.slice(2);
if (logFile) {
  appendFileSync(logFile, JSON.stringify(args) + '\\n');
}

const subcmd = args[0];

if (subcmd === 'build') {
  if (process.env.STUB_FAIL_BUILD === '1') {
    process.exit(Number(process.env.STUB_FAIL_BUILD_CODE) || 1);
  }
  process.exit(0);
}

if (subcmd === 'network') {
  process.exit(0);
}

if (subcmd === 'exec') {
  if (args.includes('pg_isready')) {
    if (process.env.STUB_SIGNAL_MARKER_FILE) {
      try { writeFileSync(process.env.STUB_SIGNAL_MARKER_FILE, 'ready\\n'); } catch {}
    }
    if (process.env.STUB_PG_READY_FAIL === '1') {
      process.exit(1);
    }
    const readyAfter = Number(process.env.STUB_PG_READY_AFTER || '1');
    const counterFile = process.env.STUB_PG_COUNTER_FILE;
    if (counterFile) {
      let count = 0;
      try { count = Number(readFileSync(counterFile, 'utf-8')) || 0; } catch {}
      count++;
      writeFileSync(counterFile, String(count));
      if (count < readyAfter) {
        process.exit(1);
      }
    }
    process.exit(0);
  }
  process.exit(0);
}

if (subcmd === 'run') {
  const isPgRun = args.includes('postgres:16-alpine') || args.includes('-d');
  if (isPgRun) {
    if (process.env.STUB_FAIL_PG_RUN === '1') {
      process.exit(Number(process.env.STUB_FAIL_PG_CODE) || 1);
    }
    process.exit(0);
  }

  // API container run
  if (process.env.STUB_BLOCK_API_RUN === '1') {
    // Docker forwards TERM/INT to its container; the client can remain waiting
    // when the container ignores them. Cleanup must not wait before force-removal.
    process.on('SIGTERM', () => {});
    process.on('SIGINT', () => {});
    writeFileSync(process.env.STUB_API_MARKER_FILE, 'api-running');
    setTimeout(() => process.exit(0), 15000);
    await new Promise(() => {});
  }
  if (process.env.STUB_FAIL_API_RUN === '1') {
    process.exit(Number(process.env.STUB_API_EXIT_CODE) || 42);
  }
  process.exit(0);
}

if (subcmd === 'rm' || subcmd === 'rmi') {
  process.exit(0);
}

process.exit(0);
`
  );
  chmodSync(dockerStub, 0o755);

  const runBackendTest = (options = {}) => {
    return spawnSync('bash', [backendScript], {
      cwd: options.cwd || baseDir,
      env: {
        PATH: `${binDir}:${process.env.PATH}`,
        DOCKER_LOG_FILE: dockerLogFile,
        SLEEP_LOG_FILE: sleepLogFile,
        STUB_PG_COUNTER_FILE: counterFile,
        ...options.env,
      },
      encoding: 'utf-8',
    });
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

  const getSleepCalls = () => {
    try {
      return readFileSync(sleepLogFile, 'utf-8')
        .split('\n')
        .map((l) => l.trim())
        .filter(Boolean)
        .map((l) => JSON.parse(l));
    } catch {
      return [];
    }
  };

  return {
    baseDir,
    repoDir,
    binDir,
    backendScript,
    dockerLogFile,
    sleepLogFile,
    counterFile,
    signalMarkerFile,
    runBackendTest,
    getDockerCalls,
    getSleepCalls,
  };
}

test('backend/test.sh builds test image, isolates PG and API on private bridge, runs migrations then pytest, and cleans up owned resources', (t) => {
  const { repoDir, runBackendTest, getDockerCalls, getSleepCalls } = setupFixture(t);

  // Provide hostile environment with host DSN and PG* variables
  const hostileEnv = {
    DATABASE_URL: 'postgresql://hostile_user:hostile_pw@hostile.invalid:5432/hostile_db',
    PGHOST: 'hostile.invalid',
    PGPORT: '9999',
    PGUSER: 'hostile_user',
    PGPASSWORD: 'hostile_password',
    PGDATABASE: 'hostile_db',
    PGCONNECT_TIMEOUT: '2',
  };

  const res = runBackendTest({ cwd: tmpdir(), env: hostileEnv });
  assert.equal(res.status, 0, `Expected 0, stderr: ${res.stderr}`);

  const calls = getDockerCalls();
  assert.ok(calls.length >= 8, `Expected at least 8 docker calls, got ${calls.length}`);

  // 1. Build test image
  const buildCall = calls.find((c) => c[0] === 'build');
  assert.ok(buildCall, 'Must invoke docker build');
  assert.equal(buildCall[1], '--target');
  assert.equal(buildCall[2], 'test');
  assert.equal(buildCall[3], '-t');
  const imageTag = buildCall[4];
  assert.match(imageTag, /^saraswati-api-test:/);
  assert.equal(buildCall[5], '-f');
  assert.equal(buildCall[6], join(repoDir, 'backend/Dockerfile'));
  assert.equal(buildCall[7], repoDir, 'Docker build context must be repository root');

  // 2. Network creation
  const netCall = calls.find((c) => c[0] === 'network' && c[1] === 'create');
  assert.ok(netCall, 'Must create private docker network');
  const networkName = netCall[2];
  assert.match(networkName, /^saraswati-api-test-.*-net$/);

  // 3. PostgreSQL container startup
  const pgRunCall = calls.find(
    (c) => c[0] === 'run' && c.includes('postgres:16-alpine')
  );
  assert.ok(pgRunCall, 'Must run postgres:16-alpine container');
  assert.ok(pgRunCall.includes('-d'), 'PostgreSQL container must run detached');
  assert.ok(pgRunCall.includes('--rm'), 'PostgreSQL container must request auto-removal (--rm)');
  assert.ok(pgRunCall.includes('--name'), 'PostgreSQL container must be named');
  const pgContainerName = pgRunCall[pgRunCall.indexOf('--name') + 1];
  assert.match(pgContainerName, /^saraswati-api-test-.*-pg$/);
  assert.ok(pgRunCall.includes('--network'), 'PostgreSQL must join private network');
  assert.equal(pgRunCall[pgRunCall.indexOf('--network') + 1], networkName);

  // Verify PG ephemeral tmpfs mount at /var/lib/postgresql/data
  assert.ok(pgRunCall.includes('--tmpfs'), 'PostgreSQL container must request tmpfs mount');
  assert.equal(
    pgRunCall[pgRunCall.indexOf('--tmpfs') + 1],
    '/var/lib/postgresql/data',
    'PostgreSQL tmpfs mount destination must be /var/lib/postgresql/data'
  );

  // Verify PG environment variables
  assert.ok(pgRunCall.includes('POSTGRES_USER=saraswati') || pgRunCall.includes('-e') && pgRunCall[pgRunCall.indexOf('-e') + 1] === 'POSTGRES_USER=saraswati');
  assert.ok(pgRunCall.some((arg) => arg.includes('POSTGRES_PASSWORD=saraswati')));
  assert.ok(pgRunCall.some((arg) => arg.includes('POSTGRES_DB=saraswati')));

  // Verify NO hostile mounts, ports, host network, or privileged mode on PG
  assert.ok(!pgRunCall.includes('-p') && !pgRunCall.includes('-P') && !pgRunCall.includes('--publish'));
  assert.ok(!pgRunCall.some((arg) => arg.startsWith('--net=host') || arg.startsWith('--network=host')));
  assert.ok(!pgRunCall.includes('--privileged'));
  assert.ok(!pgRunCall.includes('-v') && !pgRunCall.includes('--volume') && !pgRunCall.includes('--mount'), 'PostgreSQL must not use persistent volumes or host binds');

  // 4. Bounded readiness loop
  const execCalls = calls.filter((c) => c[0] === 'exec');
  assert.ok(execCalls.length >= 1, 'Must execute readiness check via docker exec');
  const readyCall = execCalls[0];
  assert.equal(readyCall[1], pgContainerName);
  assert.equal(readyCall[2], 'pg_isready');
  assert.equal(readyCall[3], '-U');
  assert.equal(readyCall[4], 'saraswati');
  assert.equal(readyCall[5], '-d');
  assert.equal(readyCall[6], 'saraswati');

  // 5. API container execution
  const apiRunCall = calls.find(
    (c) => c[0] === 'run' && c.includes(imageTag)
  );
  assert.ok(apiRunCall, 'Must run API test container with built image');
  assert.ok(apiRunCall.includes('--name'), 'API container must be named');
  const apiContainerName = apiRunCall[apiRunCall.indexOf('--name') + 1];
  assert.match(apiContainerName, /^saraswati-api-test-.*-api$/);
  assert.notEqual(apiContainerName, pgContainerName, 'API container name must differ from PG container name');
  assert.ok(apiRunCall.includes('--network'), 'API container must attach to private network');
  assert.equal(apiRunCall[apiRunCall.indexOf('--network') + 1], networkName);

  // Verify constructed DATABASE_URL ignores hostile host environment
  const expectedDsn = `postgresql+psycopg://saraswati:saraswati@${pgContainerName}:5432/saraswati`;
  const envDsnIndex = apiRunCall.indexOf('-e');
  assert.ok(envDsnIndex !== -1, 'Must pass -e to API test container');
  assert.equal(apiRunCall[envDsnIndex + 1], `DATABASE_URL=${expectedDsn}`);
  assert.ok(
    !apiRunCall.some((arg) => arg.includes('hostile')),
    'Hostile host database settings must NOT be passed to API test container'
  );

  // Verify command: migration head before pytest with &&
  const cmdArgIndex = apiRunCall.indexOf('sh');
  assert.ok(cmdArgIndex !== -1, 'Must invoke shell for chained commands');
  assert.equal(apiRunCall[cmdArgIndex + 1], '-c');
  const chainedCmd = apiRunCall[cmdArgIndex + 2];
  assert.match(chainedCmd, /alembic\s+upgrade\s+head/);
  assert.match(chainedCmd, /pytest\s+-v/);
  assert.match(chainedCmd, /&&/);
  const alembicIndex = chainedCmd.indexOf('alembic upgrade head');
  const pytestIndex = chainedCmd.indexOf('pytest -v');
  assert.ok(alembicIndex < pytestIndex, 'Alembic migration head must precede pytest -v');

  // Verify NO hostile mounts, ports, host network, or privileged mode on API container
  assert.ok(!apiRunCall.includes('-p') && !apiRunCall.includes('-P') && !apiRunCall.includes('--publish'));
  assert.ok(!apiRunCall.some((arg) => arg.startsWith('--net=host') || arg.startsWith('--network=host')));
  assert.ok(!apiRunCall.includes('--privileged'));
  assert.ok(!apiRunCall.includes('-v') && !apiRunCall.includes('--volume') && !apiRunCall.includes('--mount'));

  // 6. Cleanup of owned resources only
  const rmCalls = calls.filter((c) => c[0] === 'rm');
  const apiRmCall = rmCalls.find((c) => c.includes(apiContainerName));
  assert.ok(
    apiRmCall,
    'Must clean up owned API container'
  );
  assert.ok(
    apiRmCall.includes('-v'),
    'API container cleanup must be volume-aware (-v)'
  );
  const pgRmCall = rmCalls.find((c) => c.includes(pgContainerName));
  assert.ok(
    pgRmCall,
    'Must clean up owned PG container'
  );
  assert.ok(
    pgRmCall.includes('-v'),
    'PG container cleanup must be volume-aware (-v)'
  );

  const netRmCall = calls.find((c) => c[0] === 'network' && c[1] === 'rm');
  assert.ok(netRmCall, 'Must clean up owned network');
  assert.equal(netRmCall[2], networkName);

  const rmiCall = calls.find((c) => c[0] === 'rmi');
  assert.ok(rmiCall, 'Must clean up owned test image');
  assert.ok(rmiCall.includes(imageTag));

  // Verify NO unowned / global Docker cleanups
  assert.ok(!calls.some((c) => c.includes('prune')), 'Must not run docker prune');
});

test('backend/test.sh propagates image build failure and cleans up owned resources', (t) => {
  const { runBackendTest, getDockerCalls } = setupFixture(t);

  const res = runBackendTest({
    env: {
      STUB_FAIL_BUILD: '1',
      STUB_FAIL_BUILD_CODE: '19',
    },
  });

  assert.equal(res.status, 19, 'Must preserve build failure exit code');

  const calls = getDockerCalls();
  assert.equal(calls[0][0], 'build', 'First call must be build');

  // PG and API containers must not have been started
  assert.ok(!calls.some((c) => c.includes('postgres:16-alpine')));
  assert.ok(!calls.some((c) => c.includes('pg_isready')));

  // Cleanup must have executed for owned resources
  assert.ok(calls.some((c) => c[0] === 'rm'));
  assert.ok(calls.some((c) => c[0] === 'network' && c[1] === 'rm'));
  assert.ok(calls.some((c) => c[0] === 'rmi'));
});

test('backend/test.sh propagates PostgreSQL startup failure and cleans up owned resources', (t) => {
  const { runBackendTest, getDockerCalls } = setupFixture(t);

  const res = runBackendTest({
    env: {
      STUB_FAIL_PG_RUN: '1',
      STUB_FAIL_PG_CODE: '27',
    },
  });

  assert.equal(res.status, 27, 'Must preserve PG container start failure exit code');

  const calls = getDockerCalls();
  assert.ok(!calls.some((c) => c.includes('pg_isready')), 'Must not check readiness if PG run failed');
  assert.ok(!calls.some((c) => c.includes('alembic upgrade head')), 'Must not run migrations if PG run failed');

  // Cleanup must have executed
  assert.ok(calls.some((c) => c[0] === 'rm'));
  assert.ok(calls.some((c) => c[0] === 'network' && c[1] === 'rm'));
  assert.ok(calls.some((c) => c[0] === 'rmi'));
});

test('backend/test.sh exhausts bounded readiness loop, exits nonzero, and cleans up owned resources', (t) => {
  const { runBackendTest, getDockerCalls, getSleepCalls } = setupFixture(t);

  const res = runBackendTest({
    env: {
      STUB_PG_READY_FAIL: '1',
    },
  });

  assert.notEqual(res.status, 0, 'Must exit nonzero on readiness exhaustion');
  assert.match(res.stderr, /PostgreSQL failed to become ready/);

  const calls = getDockerCalls();
  const execCalls = calls.filter((c) => c[0] === 'exec');
  assert.equal(execCalls.length, 40, 'Readiness loop must be bounded to 40 attempts');

  const sleepCalls = getSleepCalls();
  assert.equal(sleepCalls.length, 40, 'Must sleep after each failed readiness attempt');
  assert.deepEqual(sleepCalls[0], ['0.25']);

  // Migration and API pytest must not run on readiness failure
  assert.ok(!calls.some((c) => c.includes('alembic upgrade head')));
  assert.ok(!calls.some((c) => c.includes('pytest -v')));

  // Cleanup must have executed
  assert.ok(calls.some((c) => c[0] === 'rm'));
  assert.ok(calls.some((c) => c[0] === 'network' && c[1] === 'rm'));
  assert.ok(calls.some((c) => c[0] === 'rmi'));
});

test('backend/test.sh propagates API test failure exit code and cleans up owned resources without masking exit code', (t) => {
  const { runBackendTest, getDockerCalls } = setupFixture(t);

  const res = runBackendTest({
    env: {
      STUB_FAIL_API_RUN: '1',
      STUB_API_EXIT_CODE: '77',
    },
  });

  assert.equal(res.status, 77, 'Must preserve API test container failure exit code (77)');

  const calls = getDockerCalls();
  // PG container started successfully
  assert.ok(calls.some((c) => c.includes('postgres:16-alpine')));
  // Readiness passed
  assert.ok(calls.some((c) => c.includes('pg_isready')));
  // API test container ran and failed
  assert.ok(calls.some((c) => c.some((arg) => arg.includes('alembic upgrade head'))));

  // Cleanup executed for owned resources
  assert.ok(calls.some((c) => c[0] === 'rm'));
  assert.ok(calls.some((c) => c[0] === 'network' && c[1] === 'rm'));
  assert.ok(calls.some((c) => c[0] === 'rmi'));
});

for (const [signal, expectedCode] of [['SIGINT', 130], ['SIGTERM', 143]]) {
  test(`review: ${signal} interrupts an active API test run promptly and cleans owned resources`, { timeout: 6000 }, async (t) => {
    const f = setupFixture(t);
    const child = spawn('bash', [f.backendScript], {
      cwd: f.baseDir,
      detached: true,
      stdio: 'ignore',
      env: {
        PATH: `${f.binDir}:${process.env.PATH}`,
        DOCKER_LOG_FILE: f.dockerLogFile,
        STUB_BLOCK_API_RUN: '1',
        STUB_API_MARKER_FILE: f.signalMarkerFile,
      },
    });
    const exited = new Promise((resolve) => child.once('exit', (code, exitSignal) => resolve({ code, exitSignal })));
    let timer;
    try {
      const deadline = Date.now() + 3000;
      while (!existsSync(f.signalMarkerFile) && Date.now() < deadline) {
        await new Promise((resolve) => setTimeout(resolve, 20));
      }
      assert.ok(existsSync(f.signalMarkerFile), 'API docker client must be actively waiting before signal');
      child.kill(signal);
      const result = await Promise.race([
        exited,
        new Promise((resolve) => { timer = setTimeout(() => resolve(null), 1500); }),
      ]);
      assert.notEqual(result, null, 'Signal must interrupt the active API wait, not wait for tests to finish');
      assert.equal(result.code, expectedCode);
      const calls = f.getDockerCalls();
      assert.ok(calls.some((c) => c[0] === 'rm'));
      assert.ok(calls.some((c) => c[0] === 'network' && c[1] === 'rm'));
      assert.ok(calls.some((c) => c[0] === 'rmi'));
    } finally {
      clearTimeout(timer);
      // Own detached process group only; never leave the deliberately blocked stub alive.
      try { process.kill(-child.pid, 'SIGKILL'); } catch {}
      await exited;
    }
  });
}

test('backend/test.sh cleans up owned resources and preserves exit code on SIGINT and SIGTERM', async (t) => {
  // Test SIGINT (exit code 130)
  {
    const { baseDir, binDir, backendScript, dockerLogFile, sleepLogFile, signalMarkerFile, getDockerCalls } = setupFixture(t);

    const child = spawn('bash', [backendScript], {
      cwd: baseDir,
      env: {
        PATH: `${binDir}:${process.env.PATH}`,
        DOCKER_LOG_FILE: dockerLogFile,
        SLEEP_LOG_FILE: sleepLogFile,
        STUB_SIGNAL_MARKER_FILE: signalMarkerFile,
        STUB_PG_READY_FAIL: '1',
      },
    });

    // Wait until docker exec is reached via marker file
    const start = Date.now();
    while (!existsSync(signalMarkerFile) && Date.now() - start < 3000) {
      await new Promise((resolve) => setTimeout(resolve, 20));
    }

    assert.ok(existsSync(signalMarkerFile), 'Should have started running readiness check');
    child.kill('SIGINT');

    const exitCode = await new Promise((resolve) => {
      child.on('close', (code) => resolve(code));
    });

    assert.equal(exitCode, 130, 'Must exit with 130 on SIGINT');

    const calls = getDockerCalls();
    assert.ok(calls.some((c) => c[0] === 'rm'), 'Must clean up containers on SIGINT');
    assert.ok(calls.some((c) => c[0] === 'network' && c[1] === 'rm'), 'Must clean up network on SIGINT');
    assert.ok(calls.some((c) => c[0] === 'rmi'), 'Must clean up test image on SIGINT');
  }

  // Test SIGTERM (exit code 143)
  {
    const { baseDir, binDir, backendScript, dockerLogFile, sleepLogFile, signalMarkerFile, getDockerCalls } = setupFixture(t);

    const child = spawn('bash', [backendScript], {
      cwd: baseDir,
      env: {
        PATH: `${binDir}:${process.env.PATH}`,
        DOCKER_LOG_FILE: dockerLogFile,
        SLEEP_LOG_FILE: sleepLogFile,
        STUB_SIGNAL_MARKER_FILE: signalMarkerFile,
        STUB_PG_READY_FAIL: '1',
      },
    });

    const start = Date.now();
    while (!existsSync(signalMarkerFile) && Date.now() - start < 3000) {
      await new Promise((resolve) => setTimeout(resolve, 20));
    }

    assert.ok(existsSync(signalMarkerFile), 'Should have started running readiness check');
    child.kill('SIGTERM');

    const exitCode = await new Promise((resolve) => {
      child.on('close', (code) => resolve(code));
    });

    assert.equal(exitCode, 143, 'Must exit with 143 on SIGTERM');

    const calls = getDockerCalls();
    assert.ok(calls.some((c) => c[0] === 'rm'), 'Must clean up containers on SIGTERM');
    assert.ok(calls.some((c) => c[0] === 'network' && c[1] === 'rm'), 'Must clean up network on SIGTERM');
    assert.ok(calls.some((c) => c[0] === 'rmi'), 'Must clean up test image on SIGTERM');
  }
});
