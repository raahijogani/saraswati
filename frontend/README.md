# Saraswati Desktop Frontend

Minimal Tauri v2 / React desktop shell with strict visual tokens and Computer Modern typography.

## Architecture and Design Tokens

- **Palette**:
  - Background: `#1a1b26`
  - Foreground: `#c0caf5`
  - Accent / Focus: `#ff9e64`
  - Correct Answer (Reserved for evaluation): `#9ece6a`
  - Incorrect Answer (Reserved for evaluation): `#f7768e`
- **Typography**:
  - Bundled Computer Modern (`CMU Serif`, `CMU Typewriter Text`).
  - Assets licensed under SIL Open Font License 1.1 (`src/assets/fonts/LICENSE-OFL.txt`).
- **Capabilities & Security**:
  - Conservative Tauri v2 capability configuration without shell or filesystem plugins.
  - Strict Content Security Policy in `index.html` and `src-tauri/tauri.conf.json`; `connect-src` allows the app's own origin and the local Vite dev addresses. In desktop mode, network operations route through the Tauri native IPC command (`backend_request`), delegating requests to the native Rust HTTP client and bypassing webview `connect-src` restrictions against external backends.

## Developer Checks

Run the verified frontend checks from the **repository root**:

```bash
make check-frontend
# or equivalently:
./scripts/check.sh frontend
```

This check target executes:
1. `npm ci` — Installs pinned frontend dependencies cleanly.
2. `npm test` — Runs the Vitest unit and integration test suite.
3. `npm run build` — Validates OpenAPI type parity, checks TypeScript types, and builds the web bundle (`npm run api:check && tsc && vite build`).
4. `cargo fmt --manifest-path src-tauri/Cargo.toml --check` — Verifies Rust formatting for the Tauri desktop wrapper.

### Host Tools and Docker Separation

In accordance with [AGENTS.md](../AGENTS.md), frontend tools (`node`, `npm`, `cargo`) run directly on the host development machine, whereas backend dependencies (FastAPI, PostgreSQL, Alembic migrations) run strictly inside isolated Docker containers. Do not run backend services or database engines directly on the host.

### Local Frontend Directory Commands

When working directly inside `frontend/`, the following verified individual commands may be used:

```bash
npm ci                                                    # Clean dependency install
npm run dev                                               # Start Vite local development server
npm test                                                  # Run Vitest test suite
npm run build                                             # Drift check, TypeScript check, and Vite production build
npm run api:check                                         # Verify generated TypeScript matches OpenAPI fixture
npm run api:generate                                      # Regenerate src/api/generated/v1.ts from OpenAPI fixture
cargo fmt --manifest-path src-tauri/Cargo.toml --check    # Check Rust formatting
```

> **Note**: Full native desktop application builds (`npm run tauri build` or OS installer packages) require additional system dependencies and are not yet validated in the repository check suite. Development validation relies on the web test suite, web bundle compilation, and Rust code formatting.

The native Rust desktop wrapper includes:
- **Standalone loopback test suite**: `cargo test --locked --manifest-path src-tauri/Cargo.toml --test backend_http`. On Linux it uses system OpenSSL; the locked build supports OpenSSL 3, not OpenSSL 4. If your system defaults to OpenSSL 4, set `OPENSSL_INCLUDE_DIR` and `OPENSSL_LIB_DIR` to the matching OpenSSL 3 headers and libraries installed by your distribution.
- **Native operation and IPC unit tests**: `cargo test --locked --manifest-path src-tauri/Cargo.toml --lib` validates `backend_ipc` and `backend_operation` route policy and serialization.
- **Disposable native smoke backend fixture**: Run commands against an ephemeral, seeded Docker Compose backend on loopback via [../deploy/with-native-smoke-backend.sh](../deploy/with-native-smoke-backend.sh).

## OpenAPI Type Generation and Drift Gate

The frontend includes compile-time TypeScript types generated from the backend's checked OpenAPI snapshot:
- **Snapshot input**: `../backend/tests/fixtures/openapi-v1.json`
- **Generated types**: `src/api/generated/v1.ts`

The generated types describe paths, operation parameters, and request and response shapes. They are used by typed API client adapters (`src/api/`) for compile-time route typings, but do not validate runtime data or enforce authorization on their own.

### Commands

```bash
npm run api:check     # Check that src/api/generated/v1.ts is up to date with the snapshot (exits non-zero on drift; does not modify files)
npm run api:generate  # Regenerate src/api/generated/v1.ts from the snapshot fixture
```

### Build Drift Gate

The production build (`npm run build`) runs `npm run api:check` before executing `tsc && vite build`. Any drift between the committed OpenAPI fixture and generated TypeScript types fails the build deterministically offline, without requiring a running backend or database.

### Updating the OpenAPI Schema

When intentional API changes are made in the backend:
1. Export the OpenAPI schema inside Docker using [../backend/export-openapi.sh](../backend/export-openapi.sh) into a temporary file (e.g. `/tmp/openapi-v1.json`) to verify export success before modifying committed files.
2. After the export succeeds, replace `backend/tests/fixtures/openapi-v1.json` with the temporary file.
3. Run `npm run api:generate` in `frontend/` to update `src/api/generated/v1.ts`.
4. Validate with `npm run api:check` and `npm run build`.

## Keyboard Navigation Reference

The desktop shell implements a minimal, Vim-inspired keyboard navigation model:

| Key | Context | Action |
| --- | --- | --- |
| `h` / `l` | Global | Cycle active panel focus backward / forward (Lesson Plans, Knowledge Graph, Learning Request footer). |
| `j` / `k` | Panel Focus | Cycle active focus target forward / backward within the current panel. |
| `f` | Global | Activate uniform hint mode. Overlays letter badges over all eligible focus targets for direct navigation. |
| `Escape` | Hint / Overlay | Cancel hint mode and restore prior focus; dismisses active overlays without unintended focus jumps. |
| `Ctrl+K` / `Meta+K` | Global | Toggle the accessible Command Palette. |

### Input Protection and Focus Safety

- **No input hijacking**: Navigation keys (`h`, `l`, `j`, `k`, `f`) never intercept keystrokes when focus is inside text inputs, textareas, `<select>`, or `contenteditable` elements.
- **IME and modifiers**: Vim navigation and hint keys are ignored during active IME composition (`isComposing` or keyCode 229) and with `Ctrl`, `Alt`, or `Meta`. The dedicated `Ctrl+K` / `Meta+K` palette shortcut remains available outside composition.
- **Iframe safety**: Shortcuts bypass iframe targets and do not inspect iframe contents.
- **Native Tab navigation**: Outside the command palette, browser-native `Tab` and `Shift+Tab` remain operational and exit hint mode without restoring stale targets.
- **Accessible modal trapping**: The Command Palette uses a Radix UI dialog (`@radix-ui/react-dialog`) that traps focus safely while open and restores focus to the prior element or trigger button upon dismissal.

## Current Mounted Desktop Functionality

The desktop shell (`src/App.tsx`) connects UI controls with reviewed API adapters and state machines:

- **Mounted Backend & Account Controls**:
  - Located in the application header inside a `<details className="backend-settings">` disclosure (`BackendAccountPanel`).
  - Users input a candidate backend origin, explicitly test liveness with **Check connection** (`GET /health`), and adopt the candidate with **Use this backend**.
  - Sign-in (`POST /api/v1/auth/login`) and sign-out (`POST /api/v1/auth/logout`) operate through an in-memory session handle (`useBackendSession` / `createSignedInBackend`). In desktop mode, requests route through `createBackendTransport` (`src/api/backendTransport.ts` / `src/api/nativeTransport.ts`), dispatching IPC calls to the native Rust HTTP client (`backend_request`). In browser preview mode, it uses standard browser `fetch`.
  - The password field is cleared on submission. The session token is kept in memory, cleared when sign-out settles, and not sent on new calls once expiry is detected. There is no durable session persistence or OS keyring integration.
  - Opening settings and editing the draft origin make no requests. Checking, signing in, and signing out require explicit actions.
  - The backend supports first-account bootstrap (`/api/v1/auth/bootstrap`), but the desktop application does not expose bootstrap controls.
- **Signed-Out State & Placeholders**:
  - When signed out, the left panel displays a static placeholder ("No lesson plans yet. Request a topic below to begin.").
  - The center panel displays an empty placeholder state and placeholder graph canvas ("[ Graph canvas placeholder ]").
  - When signed out, the footer lesson-plan request input is read-only and document upload is disabled. When signed in, users can submit a bounded planning request and upload a supporting document. The backend may run provider-backed planning or the deterministic smoke fallback depending on explicit configuration; upload readiness/source processing is still not reported by the backend.
- **Signed-In Workspace Views**:
  - When signed in, the read-only concept graph workspace (`ConceptGraphWorkspace`) and lesson-plan catalog (`LessonPlanCatalogPanel`) open explicitly and independently via toggle buttons ("Open concept graph" / "Open lesson plans"). Closing either view unmounts the workspace and retains button focus.
  - **Concept Graph Workspace**: Fetches paginated concept summaries (`GET /api/v1/graph/concepts`). When a concept is explicitly chosen, it loads the bounded directed neighborhood (`GET /api/v1/graph/concepts/{id}/neighborhood`), concept details (`GET /api/v1/graph/concepts/{id}`), and five qualitative learner dimensions (`GET /api/v1/graph/concepts/{id}/learner`: `recognition`, `conceptual_intuition`, `formal_derivation`, `problem_solving`, `retention`) for explicit selection.
  - **Lesson-Plan Catalog**: Displays keyset-paginated catalog summaries (`GET /api/v1/lesson-plans`). After a planning request, it polls the owner-scoped job until a terminal status and refreshes on completion. Provider-backed planning can populate an AI-proposed prerequisite graph, while deterministic mode creates only a labelled smoke graph. Selecting a plan remains local UI state; when teaching and artifact execution are enabled, the teaching panel can report sources-needed/provider-paused states and display validated plot/diagram artifacts truthfully.
  - **Lesson-Plan Subgraph**: Mounted only on the backend (`GET /api/v1/lesson-plans/{plan_id}/subgraph`); the desktop frontend does not display this subgraph, nor does it support lesson-plan write, creation, or generation.
- **Command Palette Actions**:
  - Navigation focus shortcuts are active (`Focus Lesson Plans Panel`, `Focus Knowledge Graph Panel`, `Focus Lesson Plan Request Input`).
  - The footer submit action is enabled for signed-in users. Command-palette domain actions (`Create Request`, `Select Lesson Plan`, `Current Lesson`) remain disabled until the interactive learning workflow is integrated.

## Verification Scope and Runtime Boundaries

- **Test Coverage**:
  - Host DOM unit and integration tests (Vitest/jsdom) with fake/mocked API transports cover keyboard navigation, hints, command palette, account settings, graph workspace, lesson-plan catalog, and native IPC transport mapping (`src/keyboard/`, `src/commands/`, `src/graph/`, `src/settings/`, `src/lessonPlans/`, `src/App.test.tsx`, `src/App.account.test.tsx`, `src/App.graph.test.tsx`, `src/App.lessonPlans.test.tsx`, and `src/App.nativeBackend.test.tsx`).
  - An actual browser same-origin mocked workflow has been verified.
  - Rust native HTTP client loopback tests (`cargo test --locked --manifest-path src-tauri/Cargo.toml --test backend_http`) and library route-policy tests (`cargo test --locked --manifest-path src-tauri/Cargo.toml --lib`).
  - Backend API, database, and compose integration tests run separately in isolated Docker containers (`make check-api`, `make check-db`, `make check-compose`).
- **Unverified & Runtime Limitations**:
  - A packaged debug desktop binary has been verified against the disposable local Docker smoke backend, including health, sign-in, protected concept access, and sign-out. Packaged release builds and execution against a separate remote backend are not yet verified in the quality gates.
  - In a standalone browser preview (outside Tauri), the Content Security Policy blocks requests to a separate backend origin before they reach the network. Desktop Tauri builds route through native IPC (`backend_request`) to avoid this restriction.
  - The Rust operation policy and native HTTP client are tested against local loopback fixtures, and the packaged debug binary has a local Docker smoke result. These checks do not verify remote TLS certificate validation, Tailscale/Nginx deployment, or network proxies.
  - Remote deployment behind Nginx TLS, reachable only through Tailscale, remains a design target in [SPECS.md](../SPECS.md).
