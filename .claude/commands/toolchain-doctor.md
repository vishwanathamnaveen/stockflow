---
description: Diagnose an application's context-engine toolchain — certificates, Python version, locked package versions, imports, pip check, the embedding model in the local cache, offline embedding + FAISS smoke, graphify — and give the manual command that repairs it. Use when installs fail with SSL, Hugging Face, torch, numpy or other package errors.
argument-hint: "<application folder> [model-cache=<zip>] [export-model=<zip>]"
---

# /toolchain-doctor

Arguments: $ARGUMENTS

## Objective
Tell the team exactly what is wrong with a toolchain and the one manual command that fixes it, using the target's
`scripts/setup_toolchain.py` (installed by the kit), so nobody pins, upgrades or uninstalls packages by hand.
Installation and repair are manual by team decision: the human runs every command that installs.

## Execution order
```
resolve target; <target>/scripts/setup_toolchain.py missing -> the kit is not installed (or older than 2.2.0):
    suggest /install-kit <target> [upgrade]; STOP
 -> python scripts/setup_toolchain.py --check                 (run from <target>; installs nothing)
 -> exit 0: report "ready" + the python to use
 -> exit 1: explain the FAILED line in plain words, with the manual command that fixes it. Common ones:
      - SSL / CERTIFICATE_VERIFY_FAILED / UnknownIssuer        -> README section 0 (certificates); missing
                                                                 Zscaler root -> Company Portal (Python SSL certificate,
                                                                 Git Zscaler certificate), reopen the terminal
      - Python other than 3.12 + "No matching distribution"    -> delete the venv, `py -3.12 scripts\setup_toolchain.py`
      - drift against the lock / pip check broken             -> `py -3.12 scripts\setup_toolchain.py` (reinstalls
                                                                 from the lock)
      - model not in the cache, download blocked              -> HTTPS_PROXY, HF_ENDPOINT mirror, or a teammate's
                                                                 export (export-model= on their machine, model-cache= here)
 -> hand the command to the human; after they report it ran, --check again
 -> [export-model=<zip>] python scripts/setup_toolchain.py --export-model <zip>  (read-only for the toolchain: zips the
    cached model to share it)
```

## Command-Specific Hardening
- `--check` first, always. Never run `setup_toolchain.py` without `--check` / `--export-model`, `pip install`, `uv pip
  install` or `uv venv`: give the human the command.
- Never `--no-lock`, never `pip install --upgrade <pkg>` by hand, never switch semantic search off, never
  `--trusted-host`, `--allow-insecure-host`, `http.sslVerify false` or disabled certificate checks. Proxy and CA
  problems are fixed with the company proxy, mirror or certificate store (Company Portal).
- Never print tokens, proxy passwords or credentials found in the environment.
