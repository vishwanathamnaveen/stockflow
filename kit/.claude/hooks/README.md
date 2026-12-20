# Hooks

> **Not active in this repo.** These hooks use the upstream kit's Cursor format (`hooks.json`, `CURSOR_PROMPT`);
> Claude Code does not run them, and `tools/check-artifacts.mjs` / `.githooks/` are not shipped. Kept for reference.

- `beforeSubmitPrompt` scaffolds sprint folders for known `/command`s (`failClosed: false`).
- `beforeShellExecution` on commit/push runs artifact policy (`failClosed: true`).
- Duplicate checker: `tools/check-artifacts.mjs` + `.githooks/pre-commit`.

## Active: token dashboard (Claude Code)

`token-metrics.mjs` (with `lib/token-usage.mjs`, `lib/token-report-html.mjs`) **is** active: `install.py` registers it
as a `Stop` and `SessionEnd` hook in `.claude/settings.json`, next to the `statusLine` (`../statusline.mjs`). Both need
Node.js on the PATH; without it the installer skips them.
It never blocks Claude and always exits 0. Output: `artifacts/metrics/token-usage/<session>.json` and
`artifacts/metrics/token-report.html`; viewer: `node tools/token-report.mjs`. Prices: `../token-pricing.json`.
Env: `TOKEN_METRICS_NOTE=0` (no chat note), `TOKEN_METRICS_HTML=0` (no HTML), `TOKEN_METRICS_DIR` (output folder),
`TOKEN_METRICS_DEBUG=1` (errors to stderr), `TOKEN_STATUSLINE_COLOR=0` / `NO_COLOR` (plain status line).
