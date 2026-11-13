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
