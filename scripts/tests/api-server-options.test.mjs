import { test } from 'node:test';
import assert from 'node:assert/strict';
import { readFileSync, existsSync } from 'node:fs';
import { dirname, resolve } from 'node:path';
import { fileURLToPath } from 'node:url';

const SCRIPT_DIR = dirname(fileURLToPath(import.meta.url));
const REPO_ROOT = resolve(SCRIPT_DIR, '../..');
const BACKEND_DOCKERFILE = resolve(REPO_ROOT, 'backend/Dockerfile');
const COMPOSE_DOCKERFILE = resolve(REPO_ROOT, 'backend/Dockerfile.compose');

const EXPECTED_RUNTIME_CMD = Object.freeze([
  'uvicorn',
  'saraswati_api.main:app',
  '--host',
  '0.0.0.0',
  '--port',
  '8000',
  '--no-proxy-headers',
  '--no-access-log',
]);

const EXPECTED_TEST_CMD = Object.freeze(['pytest', '-v']);

function extractCmdDirectives(content) {
  const matches = [...content.matchAll(/^CMD\s+(.*)$/gm)];
  assert.ok(matches.length > 0, 'Must contain at least one CMD directive');

  return matches.map((match) => {
    const raw = match[1].trim();
    assert.ok(
      raw.startsWith('[') && raw.endsWith(']'),
      `CMD must use JSON exec array syntax, found: ${raw}`
    );
    const parsed = JSON.parse(raw);
    assert.ok(Array.isArray(parsed), 'Parsed CMD must be an array');
    assert.ok(
      parsed.every((item) => typeof item === 'string'),
      'Parsed CMD items must all be strings'
    );
    return parsed;
  });
}

function extractStages(content) {
  const matches = [...content.matchAll(/^FROM\s+([^\s]+)(?:\s+[aA][sS]\s+([^\s]+))?/gm)];
  return matches.map((match) => ({
    base: match[1],
    alias: match[2] ? match[2].toLowerCase() : null,
  }));
}

test('both Dockerfiles exist and can be read relative to import.meta.url', () => {
  assert.ok(existsSync(BACKEND_DOCKERFILE), `backend/Dockerfile must exist at ${BACKEND_DOCKERFILE}`);
  assert.ok(existsSync(COMPOSE_DOCKERFILE), `backend/Dockerfile.compose must exist at ${COMPOSE_DOCKERFILE}`);

  const backendContent = readFileSync(BACKEND_DOCKERFILE, 'utf8');
  const composeContent = readFileSync(COMPOSE_DOCKERFILE, 'utf8');

  assert.ok(backendContent.trim().length > 0, 'backend/Dockerfile must not be empty');
  assert.ok(composeContent.trim().length > 0, 'backend/Dockerfile.compose must not be empty');
});

test('backend/Dockerfile defines exact final runtime CMD with --no-proxy-headers and --no-access-log', () => {
  const content = readFileSync(BACKEND_DOCKERFILE, 'utf8');
  const cmds = extractCmdDirectives(content);

  assert.equal(cmds.length, 2, 'backend/Dockerfile must define exactly 2 CMD directives (test and runtime)');
  const finalCmd = cmds[cmds.length - 1];

  assert.deepEqual(
    finalCmd,
    EXPECTED_RUNTIME_CMD,
    'backend/Dockerfile final runtime CMD must match expected arguments'
  );
});

test('backend/Dockerfile.compose defines exact final runtime CMD with --no-proxy-headers and --no-access-log', () => {
  const content = readFileSync(COMPOSE_DOCKERFILE, 'utf8');
  const cmds = extractCmdDirectives(content);

  assert.equal(cmds.length, 1, 'backend/Dockerfile.compose must define exactly 1 CMD directive');
  const finalCmd = cmds[cmds.length - 1];

  assert.deepEqual(
    finalCmd,
    EXPECTED_RUNTIME_CMD,
    'backend/Dockerfile.compose runtime CMD must match expected arguments'
  );
});

test('neither Dockerfile contains affirmative proxy headers, forwarded-allow-ips, reload, or ENV trust overrides', () => {
  const files = [
    { name: 'backend/Dockerfile', content: readFileSync(BACKEND_DOCKERFILE, 'utf8') },
    { name: 'backend/Dockerfile.compose', content: readFileSync(COMPOSE_DOCKERFILE, 'utf8') },
  ];

  for (const { name, content } of files) {
    const cmds = extractCmdDirectives(content);
    for (const cmd of cmds) {
      assert.ok(
        !cmd.includes('--proxy-headers'),
        `${name} CMD must not include affirmative '--proxy-headers'`
      );
      assert.ok(
        !cmd.includes('--forwarded-allow-ips'),
        `${name} CMD must not include '--forwarded-allow-ips'`
      );
      assert.ok(
        !cmd.includes('--reload'),
        `${name} CMD must not include '--reload'`
      );
    }

    assert.doesNotMatch(
      content,
      /(?<!no-)--proxy-headers/,
      `${name} must not contain affirmative '--proxy-headers'`
    );
    assert.doesNotMatch(
      content,
      /--forwarded-allow-ips/,
      `${name} must not contain '--forwarded-allow-ips'`
    );
    assert.doesNotMatch(
      content,
      /\breload\b/,
      `${name} must not contain 'reload'`
    );
    assert.doesNotMatch(
      content,
      /FORWARDED_ALLOW_IPS/,
      `${name} must not configure FORWARDED_ALLOW_IPS environment variable`
    );
    assert.doesNotMatch(
      content,
      /UVICORN_PROXY_HEADERS/,
      `${name} must not configure UVICORN_PROXY_HEADERS environment variable`
    );
    assert.doesNotMatch(
      content,
      /UVICORN_ACCESS_LOG/,
      `${name} must not configure UVICORN_ACCESS_LOG environment variable`
    );
  }
});

test('backend/Dockerfile preserves standalone test stage pytest CMD, runtime as final stage, and nonroot user 10001', () => {
  const content = readFileSync(BACKEND_DOCKERFILE, 'utf8');

  // Verify standalone test stage CMD
  const cmds = extractCmdDirectives(content);
  assert.deepEqual(
    cmds[0],
    EXPECTED_TEST_CMD,
    'backend/Dockerfile test stage CMD must remain standalone pytest -v'
  );

  // Verify stages: runtime must be the final stage
  const stages = extractStages(content);
  assert.ok(stages.length >= 2, 'backend/Dockerfile must have multiple stages');
  const lastStage = stages[stages.length - 1];
  assert.equal(lastStage.alias, 'runtime', 'backend/Dockerfile last stage must be runtime');

  // Verify non-root user 10001
  assert.match(
    content,
    /groupadd\s+-r\s+-g\s+10001\s+appuser/,
    'backend/Dockerfile must create appuser group with GID 10001'
  );
  assert.match(
    content,
    /useradd\s+-r\s+-u\s+10001\s+-g\s+appuser/,
    'backend/Dockerfile must create appuser with UID 10001'
  );
  assert.match(
    content,
    /USER\s+appuser/,
    'backend/Dockerfile must switch to USER appuser'
  );
});

test('backend/Dockerfile.compose preserves nonroot user 10001 and JSON exec CMD format', () => {
  const content = readFileSync(COMPOSE_DOCKERFILE, 'utf8');

  assert.match(
    content,
    /groupadd\s+-r\s+-g\s+10001\s+appuser/,
    'backend/Dockerfile.compose must create appuser group with GID 10001'
  );
  assert.match(
    content,
    /useradd\s+-r\s+-u\s+10001\s+-g\s+appuser/,
    'backend/Dockerfile.compose must create appuser with UID 10001'
  );
  assert.match(
    content,
    /USER\s+appuser/,
    'backend/Dockerfile.compose must switch to USER appuser'
  );

  // The default image remains the lightweight runtime while the optional
  // manim-runtime target layers the renderer dependencies on top of it.
  const stages = extractStages(content);
  assert.deepEqual(
    stages.map(({ alias }) => alias),
    ['runtime', 'manim-runtime', 'default'],
    'backend/Dockerfile.compose must define runtime, manim-runtime, and default stages'
  );
  assert.equal(stages.at(-1)?.alias, 'default', 'backend/Dockerfile.compose final stage must be default');
  assert.equal(stages[1]?.base, 'runtime', 'manim-runtime must build from the runtime stage');
  assert.equal(stages[2]?.base, 'runtime', 'default must build from the runtime stage');
});
