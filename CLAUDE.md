# CLAUDE.md — brownfield starter kit (this folder is the kit, not an application)

This folder is the **source** of the kit. Nothing here is analysed or changed by the context engine; it is copied
into an application by `install.py`. Never run the context tools (`tools/context/*.py`, `scripts/*.py`) with this
folder as the repo root, and never point `install.py` at a folder inside it.

## Commands available when Claude Code is opened here

| Command | Does |
|---|---|
| `/install-kit <application folder> [upgrade]` | dry run + the manual commands to install or upgrade the kit and toolchain; verifies once you ran them |
| `/toolchain-doctor <application folder>` | diagnose certificate / Python / package / Hugging Face model problems; gives you the manual fix |

Installation is manual (team decision): the human runs `install.py --apply` and `scripts/setup_toolchain.py` in a
terminal (behind a TLS-inspecting proxy, after installing the company certificates: [README.md, Corporate proxy](README.md#corporate-proxy-windows-behind-zscaler)).
No command or agent runs `install.py --apply`, `setup_toolchain.py` without `--check`, `pip install`, `uv pip
install` or `uv venv`.

The change commands (`/build-context`, `/implement-change`, `/refresh-context`, `/evaluate-change`,
`/evaluate-pilot`, `/setup-context`), the greenfield commands and the read-only `/build-wiki` and `/ask-codebase` are **not** run from here. Their definitions live in `kit/.claude/commands/` and become active in an
application after installation: open the application folder in Claude Code and run them there.

## Layout

| Path | What |
|---|---|
| `install.py` | copies `kit/` into an application; dry run by default, never overwrites |
| `kit/.claude/` | what the application gets: commands, agents, subagents, rules, skills, templates |
| `kit/tools/context/`, `kit/scripts/` | the context engine and scripts (incl. `setup_toolchain.py`) |
| `kit/scaffold/` | inputs created only when missing; `requirements-context.txt` + `constraints-context.txt` (the toolchain lock) |
| `docs/` | team guides, copied to `docs/context-engine/starter-kit/` in the application |
| `checklists/` | onboarding and per-change checklists; stay in the kit (`install.py` does not copy them) |

## Editing the kit
- The toolchain lock (`kit/scaffold/constraints-context.txt`) changes only after the whole toolchain was re-verified
  together (setup_toolchain.py in a fresh venv, reference tests); bump `KIT_VERSION` in `install.py` with it.
- Changes under `kit/tools/context/` or `kit/scripts/` need the kit self-test (`docs/03-EVALUATION.md` section 4).
