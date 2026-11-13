import { test } from 'node:test';
import assert from 'node:assert/strict';
import { readFileSync, existsSync } from 'node:fs';
import { resolve } from 'node:path';
import { fileURLToPath } from 'node:url';
import { spawnSync } from 'node:child_process';

const WORKFLOW_PATH = resolve(
  fileURLToPath(import.meta.url),
  '../../../.github/workflows/checks.yml'
);

function readWorkflow() {
  assert.ok(existsSync(WORKFLOW_PATH), `Workflow file must exist at ${WORKFLOW_PATH}`);
  const content = readFileSync(WORKFLOW_PATH, 'utf8');
  assert.ok(content.trim().length > 0, 'Workflow file must not be empty');
  return content;
}

test('workflow file exists and triggers on pull_request, push to main, and workflow_dispatch', () => {
  const content = readWorkflow();

  // Validate triggers
  assert.match(content, /\bon:\s*/, 'Must declare "on" trigger section');
  assert.match(content, /pull_request:\s*/, 'Must trigger on pull_request');
  assert.match(content, /push:\s*\n\s+branches:\s*\n\s+-\s+main/, 'Must trigger on push to main branch only');
  assert.match(content, /workflow_dispatch:\s*/, 'Must trigger on workflow_dispatch');

  // Must not include dangerous or unintended triggers
  assert.doesNotMatch(content, /pull_request_target/, 'Must not use pull_request_target trigger');
  assert.doesNotMatch(content, /schedule:\s*/, 'Must not include scheduled cron triggers');
});

test('workflow restricts permissions to contents: read only', () => {
  const content = readWorkflow();

  assert.match(content, /permissions:\s*\n\s+contents:\s+read/, 'Permissions must be restricted to contents: read');
  assert.doesNotMatch(content, /permissions:\s*write-all/, 'Must not grant write-all permissions');
  assert.doesNotMatch(content, /:\s*write\b/, 'Must not grant any write permissions');
});

test('workflow configures safe concurrency and cancels superseded runs', () => {
  const content = readWorkflow();

  assert.match(content, /concurrency:\s*/, 'Must define concurrency block');
  assert.match(content, /group:\s*\$\{\{\s*github\.workflow\s*\}\}-\$\{\{\s*github\.ref\s*\}\}/, 'Must group by workflow and ref');
  assert.match(
    content,
    /cancel-in-progress:\s*\$\{\{\s*github\.ref\s*!=\s*'refs\/heads\/main'\s*\}\}/,
    'Must cancel in progress superseded runs while protecting main'
  );
});

test('workflow defines a single job on ubuntu-24.04 with 20 minute timeout', () => {
  const content = readWorkflow();

  // Extract jobs section
  const jobsSectionMatch = content.match(/^jobs:\s*\n([\s\S]*)$/m);
  assert.ok(jobsSectionMatch, 'Must define a jobs block');
  const jobsContent = jobsSectionMatch[1];

  // Match 2-space indented job names (e.g., "  checks:")
  const jobNames = [...jobsContent.matchAll(/^ {2}([a-zA-Z0-9_-]+):\s*$/gm)].map(m => m[1]);
  assert.equal(jobNames.length, 1, `Workflow must contain exactly one job under jobs: but found ${jobNames.join(', ')}`);
  assert.equal(jobNames[0], 'checks', 'Job name should be "checks"');

  assert.match(content, /runs-on:\s*ubuntu-24\.04/, 'Job must run on ubuntu-24.04');
  assert.match(content, /timeout-minutes:\s*20/, 'Job timeout must be set to 20 minutes');
});

test('official actions are pinned to full 40-hex commit SHAs without third-party actions', () => {
  const content = readWorkflow();

  // Find all uses: directives
  const usesMatches = [...content.matchAll(/uses:\s*([^\s#]+)/g)];
  assert.ok(usesMatches.length >= 2, 'Must use official actions');

  const CHECKOUT_SHA = 'd23441a48e516b6c34aea4fa41551a30e30af803';
  const SETUP_NODE_SHA = '249970729cb0ef3589644e2896645e5dc5ba9c38';

  assert.match(
    content,
    new RegExp(`actions/checkout@${CHECKOUT_SHA}`),
    `actions/checkout must be pinned to full commit SHA ${CHECKOUT_SHA}`
  );
  assert.match(
    content,
    new RegExp(`actions/setup-node@${SETUP_NODE_SHA}`),
    `actions/setup-node must be pinned to full commit SHA ${SETUP_NODE_SHA}`
  );

  // Every action must be official actions/* and pinned to a 40-hex SHA
  for (const match of usesMatches) {
    const actionRef = match[1];
    assert.match(
      actionRef,
      /^actions\/(checkout|setup-node)@[0-9a-f]{40}$/,
      `Action ref ${actionRef} must be an official action pinned to a 40-character hex commit SHA`
    );
  }
});

test('checkout action disables credential persistence', () => {
  const content = readWorkflow();

  assert.match(
    content,
    /uses:\s*actions\/checkout@[0-9a-f]{40}[\s\S]*?persist-credentials:\s*false/,
    'Checkout step must set persist-credentials: false'
  );
});

test('setup-node uses Node 24 and caches ONLY the frontend package-lock.json', () => {
  const content = readWorkflow();

  assert.match(
    content,
    /uses:\s*actions\/setup-node@[0-9a-f]{40}[\s\S]*?node-version:\s*24/,
    'Setup-node step must specify node-version: 24'
  );
  assert.match(
    content,
    /cache:\s*npm/,
    'Setup-node step must enable npm caching'
  );
  assert.match(
    content,
    /cache-dependency-path:\s*frontend\/package-lock\.json/,
    'Cache dependency path must strictly point to frontend/package-lock.json'
  );

  // No Docker, private file, artifact cache or upload actions
  assert.doesNotMatch(content, /actions\/cache\b/, 'Must not use generic actions/cache');
  assert.doesNotMatch(content, /actions\/upload-artifact\b/, 'Must not upload artifacts');
  assert.doesNotMatch(content, /docker.*cache/i, 'Must not cache Docker layers');
});

test('installs Rust stable minimal and rustfmt via existing rustup without third-party actions', () => {
  const content = readWorkflow();

  assert.match(
    content,
    /rustup toolchain install stable --profile minimal --component rustfmt/,
    'Must install stable minimal Rust profile with rustfmt component'
  );
  assert.match(content, /rustup default stable/, 'Must set default toolchain to stable');

  // Verify no third-party rust actions
  assert.doesNotMatch(content, /actions-rs/, 'Must not use third-party actions-rs');
  assert.doesNotMatch(content, /dtolnay\/rust-toolchain/, 'Must not use third-party dtolnay/rust-toolchain');
});

test('checks Tauri cargo metadata and executes make check from root', () => {
  const content = readWorkflow();

  const cargoCmd = 'cargo metadata --no-deps --format-version 1 --manifest-path frontend/src-tauri/Cargo.toml >/dev/null';
  assert.ok(content.includes(cargoCmd), `Must verify cargo metadata: ${cargoCmd}`);

  assert.match(content, /run:\s*make check\b/, 'Must run make check from repository root');

  // Ensure cargo metadata check runs before make check
  const cargoIdx = content.indexOf(cargoCmd);
  const makeCheckIdx = content.indexOf('make check');
  assert.ok(cargoIdx > -1 && makeCheckIdx > cargoIdx, 'Cargo metadata check must precede make check');
});

test('failure propagation: no continue-on-error, error suppression, secrets, or privileged workarounds', () => {
  const content = readWorkflow();

  assert.doesNotMatch(content, /continue-on-error:\s*true/, 'Must not allow continue-on-error');
  assert.doesNotMatch(content, /\|\|\s*true/, 'Must not swallow failures with || true');
  assert.doesNotMatch(content, /\|\|\s*exit 0/, 'Must not swallow failures with || exit 0');
  assert.doesNotMatch(content, /\$\{\{\s*secrets\./, 'Must not reference secrets');
  assert.doesNotMatch(content, /--privileged/, 'Must not use Docker privileged mode');
  assert.doesNotMatch(content, /--network\s+host/, 'Must not use host network workaround');
});

test('actionlint syntax verification or documented coverage gap', (t) => {
  // Check if actionlint is available on host or in container
  const whichCheck = spawnSync('which', ['actionlint'], { encoding: 'utf8' });
  const hasBinary = whichCheck.status === 0 && Boolean(whichCheck.stdout.trim());

  if (hasBinary) {
    const lintResult = spawnSync('actionlint', [WORKFLOW_PATH], { encoding: 'utf8' });
    assert.equal(lintResult.status, 0, `actionlint failed: ${lintResult.stderr || lintResult.stdout}`);
  } else {
    t.skip(
      'No host actionlint binary: static contract tests do not replace YAML/Actions syntax linting. ' +
      'Run official actionlint separately (a network-disabled container can mount only the workflow directory).'
    );
  }
});
