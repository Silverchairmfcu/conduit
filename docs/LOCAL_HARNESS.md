# Local harness (built into the desktop app)

This fork ships the local harness inside the app. On first run the chooser
offers **Local Harness** next to the server backends; the user gives only the
model endpoint (anything OpenAI-compatible), its API key and the model name.
The app starts the bundled harness itself, saves it as the Hermes API-server
connection (runs mode) and routes to chat: streaming answers, tool rows,
approval cards (Allow Once / Deny) and the harness's skills (`SKILL.md`,
`CLAUDE.md`) all run on the user's machine, with nothing installed besides the
app.

## Pieces

| Piece | Where |
|---|---|
| Harness sources (vendored from `felix/harness`) | `desktop/packaging/harness/src` |
| Build scripts (one-file binary, no Python needed on the user's machine) | `desktop/packaging/harness/build.sh`, `build.ps1` |
| Child process: find binary, free port, key, env, stdin pipe, wait for ready | `desktop/crates/app/src/harness_child.rs` |
| Setup form (endpoint, key, model) | `desktop/crates/app/src/views/harness_setup.rs` |
| Chooser row, backend variant, strings | `components` (`Backend::Harness`, `harness`/`harness_detail`), `views/onboarding.rs`, ARB `desktopLocalHarness*` |

`build.sh` / `build.ps1` run PyInstaller (one file) from `src/shim_main.py`
and write `desktop/packaging/harness/dist/harness-shim(.exe)`. Debug builds of
the app look there too (`harness_child::shim_path`), or wherever
`CONDUIT_HARNESS_BIN` points.

## Flow on Connect

1. The form starts the shim with `--host 127.0.0.1 --port <free> --key <48 hex>
   --cwd <home> --exit-on-stdin-eof`, and passes the model endpoint, key and
   model through `HARNESS_BASE_URL`, `HARNESS_API_KEY`, `HARNESS_MODEL`,
   `HARNESS_HOME=<user data>/harness`.
2. `hermes.settings.saveSettings` saves `base_url = http://127.0.0.1:<port>`,
   `mode = responses`, `api_key = <key>`, `onboarding = true`; the daemon makes
   it the backend and the window moves to chat.
3. The shim leaves when the app leaves: the parent keeps its stdin open and
   the shim exits on EOF. Starting it again replaces the old child.

The key is generated per start (`getrandom`, 24 bytes hex). The model key
lives only in the child's environment; the shim config in
`<user data>/harness` is not written.

## Where the installers put the binary

| Package | Path (beside the app executable, what `shim_path` checks) |
|---|---|
| Linux `.deb` / `.rpm` | `/usr/lib/conduit/harness/harness-shim` (`packaging/linux/package.sh`) |
| Windows installer | `<install dir>\harness\harness-shim.exe` (`packaging/windows/build.ps1`) |
| macOS `Conduit.app` | `Contents/Resources/harness/harness-shim` (`packaging/macos/bundle.sh`) |

`winlinux.py layout` requires `harness/harness-shim` (its tests updated). CI
builds the shim before packaging: `release-desktop.yml` (macOS, Windows,
Linux jobs) and `desktop.yml` (release bundle rehearsal).

## Limits

- Runs mode only (like the shim): no image/file attachments through
  `/v1/responses`, no jobs, no clarify questions, no push WebSocket (Conduit
  polls the REST sessions).
- Tools run with the user's rights in the home directory; the approval cards
  in the app are the gate.
- The bundled binary is ~12-13 MB per platform.
