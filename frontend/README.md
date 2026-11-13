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
3. `npm run build` — Validates TypeScript types and builds the web bundle (`tsc && vite build`).
4. `cargo fmt --manifest-path src-tauri/Cargo.toml --check` — Verifies Rust formatting for the Tauri desktop wrapper.

### Host Tools and Docker Separation

In accordance with [AGENTS.md](../AGENTS.md), frontend tools (`node`, `npm`, `cargo`) run directly on the host development machine, whereas backend dependencies (FastAPI, PostgreSQL, Alembic migrations) run strictly inside isolated Docker containers. Do not run backend services or database engines directly on the host.

### Local Frontend Directory Commands

When working directly inside `frontend/`, the following verified individual commands may be used:

```bash
npm ci                                                    # Clean dependency install
npm test                                                  # Run Vitest test suite
npm run build                                             # TypeScript check and Vite production build
cargo fmt --manifest-path src-tauri/Cargo.toml --check    # Check Rust formatting
```

> **Note**: Full native desktop application builds (`npm run tauri build` or OS installer packages) require additional system dependencies and are not yet validated in the repository check suite. Development validation relies on the web test suite, web bundle compilation, and Rust code formatting.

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

The desktop shell is an initial user interface foundation, not a connected learning application:

- **Command palette actions**: The palette currently supports navigation focus shortcuts (`Focus Lesson Plans Panel`, `Focus Knowledge Graph Panel`, and `Focus Lesson Plan Request Input`). Domain actions (`Create Request`, `Select Lesson Plan`, and `Current Lesson`) are listed but explicitly disabled pending backend API integration.
- **Placeholder views**: The lesson plans list and knowledge graph canvas display empty placeholder states. The lesson plan request input is read-only, and the document upload input is disabled.
- **No mock learning state**: The shell does not generate synthetic graph nodes, mock progress metrics, or fake success states, and makes no false claims about pending background loading spinners.
- **Source verification**: Keyboard navigation, hints, and palette behavior have local DOM test coverage in `src/keyboard/`, `src/commands/`, and `src/App.test.tsx`; this is not a native desktop GUI test.
