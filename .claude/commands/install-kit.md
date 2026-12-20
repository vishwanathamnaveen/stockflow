---
description: Plan the starter kit installation into an application (or an upgrade) and hand the human the exact manual commands to install the kit and its locked toolchain. Runs only the read-only dry run and checks; installation itself is manual.
argument-hint: "<application folder> [upgrade] [model-cache=<zip>]"
---

# /install-kit

Arguments: $ARGUMENTS

## Objective
Prepare a manual installation: show what `install.py` would write into the application, then give the human the
commands to run in their own terminal (kit, then toolchain), and verify the result once they report back. Installation
is manual by team decision: the agent never runs `install.py --apply`, `setup_toolchain.py` without `--check`, `pip
install` or `uv pip install`. Graphs and indexes are built in the application afterwards (`python tools/context/refresh.py --stale --tests`).

## Execution order
```
resolve target (exists, a directory, not inside this kit)       -> else STOP with the reason
 -> python install.py <target> [--upgrade]                       (dry run, read-only: discovered layout + file list)
 -> show the plan: file list, `keep (differs)` rows, discovered services, languages, build tools;
    with `upgrade`, every file that would be overwritten
 -> hand over the manual commands (Windows PowerShell; README sections 0 to 2):
      0. certificates: README section 0 done (Company Portal: Python SSL certificate, Git Zscaler certificate;
         terminals and VS Code reopened)
      1. py -3.12 <kit>\install.py <target> --apply [--upgrade]
      2. cd <target>; py -3.12 scripts\setup_toolchain.py [--model-cache <zip>]
      3. activate the environment the script prints; python scripts\setup_toolchain.py --check   (exit 0)
 -> STOP and wait for the human to report the commands ran
 -> verify (read-only): <target>/.claude/brownfield-kit.json exists with this KIT_VERSION;
    python <target>/scripts/setup_toolchain.py --check  (run from <target>)
      exit 1 -> explain the FAILED line and the manual command that fixes it (TROUBLESHOOTING.md); STOP
 -> report + next steps, in <target> from the activated shell: `python tools/context/refresh.py --stale --tests`,
    then open <target> in Claude Code and run /build-context (/setup-context there only for a wrong layout)
```

## Command-Specific Hardening
- Never run `install.py --apply`, `setup_toolchain.py` without `--check`, `pip install`, `uv pip install` or `uv
  venv`: the human runs installation commands. The dry run and `--check` are the only commands this command runs.
- Never suggest `--upgrade` unless asked; never suggest `--no-lock`, `--trusted-host`, `--allow-insecure-host`,
  `http.sslVerify false` or disabled certificate checks. Certificate problems are fixed through Company Portal / IT.
- Writes nothing.
