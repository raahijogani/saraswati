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
  - Strict Content Security Policy allowing local assets and Vite dev server.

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

## OpenAPI Type Generation and Drift Gate

The frontend includes compile-time TypeScript types generated from the backend's checked OpenAPI snapshot:
- **Snapshot input**: `../backend/tests/fixtures/openapi-v1.json`
- **Generated types**: `src/api/generated/v1.ts`

The generated types describe paths, operation parameters, and request and response shapes. They do not validate runtime data or enforce authorization, and the desktop UI does not yet use them to connect to the backend.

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

## Scaffold Scope and Placeholders

The standalone `ConceptGraphWorkspace` accepts graph API adapters and provides a
paginated concept catalog, detail pane, and bounded neighborhood view. The
Cytoscape canvas is noninteractive; native buttons in the outline let users
select a concept. The top-level `App` still displays placeholders: it does not
mount this workspace or connect to backend session state.

- **Command palette actions**: The palette currently supports navigation focus shortcuts (`Focus Lesson Plans Panel`, `Focus Knowledge Graph Panel`, and `Focus Lesson Plan Request Input`). Domain actions (`Create Request`, `Select Lesson Plan`, and `Current Lesson`) are listed but explicitly disabled pending backend API integration.
- **Placeholder views**: The lesson plans list and knowledge graph canvas display empty placeholder states. The lesson plan request input is read-only, and the document upload input is disabled.
- **No mock learning state**: The shell does not generate synthetic graph nodes, mock progress metrics, or fake success states, and makes no false claims about pending background loading spinners.
- **Source verification**: Keyboard navigation, hints, palette behavior, and the standalone graph workspace components have local DOM test coverage in `src/keyboard/`, `src/commands/`, `src/graph/`, and `src/App.test.tsx`; this verifies DOM behavior under Vitest/jsdom, not native desktop GUI execution.
