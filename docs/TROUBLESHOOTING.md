# Troubleshooting

## Exit codes

| Tool | 0 | 1 | 2 | 3 | 4 | 5 |
|---|---|---|---|---|---|---|
| `refresh.py --check` | fresh, coverage present | | stale artifacts or missing coverage | locked | | |
| `refresh.py --check --analysis` | fresh for analysis | | stale artifacts | locked | | |
| `refresh.py --readiness` | no reported gaps | | inspect freshness, inventory and suite results | | | |
| `refresh.py --check --task <id>` | current artifacts and selected suites | | review scope and rerun affected suites | locked | | |
| `refresh.py --check --strict` | full job checks passed | | review blockers, then repeat [clean CI](01-SETUP.md#clean-checkout-and-ci) | | | |
| `refresh.py --stale` | refreshed | a stage failed (see output) | | locked | | |
| `manifest.py` | manifest written / within scope | | bad arguments or input (message says why) | | `--verify-scope`: scope grew, so `--amend` | semantic stack / index missing: nothing written |
| `evaluate.py` | PASS | ATTENTION | FAIL | nothing to evaluate | | |
| `scripts/intake-safety-scan.py` | clean | personal / sensitive data, or a file that was not scanned: STOP until redacted, waived or scanned | injection-shaped text, or nothing scanned (wrong path): STOP | | | |
| `scripts/setup_toolchain.py --check` | toolchain ready | not ready: the `FAILED` line names the step and the manual fix | | | | |
| `wiki.py build` | published, or `wiki is current` | did not validate: previous generation stays current | engine stale: `/refresh-context` first | a wiki build or a refresh is running | | |
| `wiki.py status` | fresh | | stale (pages stale / moved / new / removed, or engine stale) or none published | | | |
| `wiki.py accept` | explanation accepted | rejected: fix the listed errors (or pack again if the evidence changed) | | | | |
| `wiki.py query` | evidence written | | engine stale | | | semantic search unavailable |

Never work around exit 5 (another interpreter, `--semantic off`) and never delete `var/context/refresh.lock` by hand.

## Common failures

| Symptom | Cause | Fix |
|---|---|---|
| `/build-context` is not in the command list | Claude Code opened at a parent folder | open the repo root (the folder that holds `.claude/`) |
| `graphify is not installed` | different interpreter than the one you installed into | activate the venv; check with `python -c "import graphify"` |
| `KeyError: '<service>'` | registry name differs from the folder name, or `package` is wrong | fix `config/services.yaml` (re-confirm with the owner) |
| `set brownfield.layout.common_package` | `common_root` has 0 or several packages | set `common_package`, or `common_root: null` |
| graphify `FAIL ... extract` with `No such file or directory ... graphify-out\cache\...tmp` | Windows path over 260 characters | see below |
| `pytest: error ... -c` | `pytest.ini` / `.coveragerc` missing under `tools/context/` (Python services) | rerun `install.py --apply` (it adds missing ones in Python repos) |
| Missing test command or reports | The runner lacks a command or mapped evidence. | Check `test_command`, `junit` and `coverage` in `config/services.yaml`. Run `python scripts/run_tests.py --preflight` before retrying. |
| `no coverage report written by this run` | wrong `coverage.path`, the coverage plugin did not run, or the tests failed before the report | fix the path / command; a report from an earlier run is never reused |
| coverage meta lists `unmatched` report paths | report paths do not end in the service's source paths | check `path` / `package`; exclude generated sources |
| Maven / Gradle `PKIX path building failed`, npm `UNABLE_TO_GET_ISSUER_CERT` | TLS-inspecting corporate proxy: the toolchain lacks the company root CA | use the team's truststore (`MAVEN_OPTS=-Djavax.net.ssl.trustStore=<file>`, `NODE_EXTRA_CA_CERTS`) or the internal mirror; never disable certificate checks |
| `conventions.py` shows 0 routes for a service with endpoints | its framework has no preset | write one in `config/conventions.yaml` ([LAYOUT-RECIPES.md](LAYOUT-RECIPES.md#i-a-framework-the-presets-do-not-know)) |
| `unknown convention preset` | a name in `conventions:` is neither built-in nor in `config/conventions.yaml` | `python tools/context/conventions.py --list` |
| a class is treated as a test | a `brownfield.tests.patterns` glob matches it (matching is case-sensitive on every OS) | narrow the pattern |
| QA test cases missing from manifests | `brownfield.test_cases` path wrong, or cases have no `Covers` field and no endpoints in their steps | `python tools/context/test_cases.py` shows what loads |
| `ModuleNotFoundError` for the service package in `run_tests.py` | package not importable from the service folder | check `package:`; for `src/` layouts use `package: src/<pkg>` ([LAYOUT-RECIPES.md](LAYOUT-RECIPES.md)) |
| `coverage: missing` in `--check` | the suite failed or has no tests | fix tests through the change flow; until then that service cannot fast-track |
| `semantic-index unavailable` / manifest exit 5 | faiss / sentence-transformers not in this `python`, or no index | `python scripts/setup_toolchain.py --check` (repair without `--check`); `semantic_index.py build` |
| model download fails | proxy / offline | see [Toolchain install](#toolchain-install) |
| `--verify-scope`: `manifest records no explicit_seeds` | manifest built from lexical seeds only | rerun `/build-context` and confirm the seeds (`--seed svc:symbol`) |
| a manifest is `analyze-only` | `brownfield.enabled_services` lists services and the change must touch one that is not listed | a human adds the service, or empties the list to remove the restriction (setup step 5) |
| every event-touching manifest is `clarify` | `contracts/events.yaml` is not strict YAML | fix the catalogue (as a gated contract change) |
| wiki diagrams do not render, the page shows Mermaid text | the page was opened outside `artifacts/wiki/generations/<id>/site/`, or `artifacts/wiki/assets/` was deleted | open `artifacts/wiki/index.html`; `wiki.py build --force` restores the assets |
| a wiki page says its AI-written explanation is hidden | the code it explained changed | `/build-wiki explain=pending` (re-packs and re-explains that page) |
| `graphify_all.py`: `.sql file(s) left out of the graph` | `tree-sitter-sql` is not installed in the toolchain environment | `python scripts/setup_toolchain.py --check`; a human reruns it without `--check` |
| a code graph looks wrong after an incremental build | graphify's incremental cache disagrees with the files | `python scripts/graphify_all.py --full <service>` |
| `wiki: stale ... with moved citations` | only line numbers moved | `/build-wiki` (or `wiki.py build`): citations corrected, explanations kept |
| `wiki.py accept`: an identifier "does not appear in the evidence it cites" | the claim names something its evidence does not contain | cite the evidence that contains it, or remove the name |
| manifest finds no symbols, `clarify` | the request uses words the code does not, or the files are in a language no adapter reads | add `seed=`; write service descriptions and business rules; `conventions.py` lists languages per service |
| `evaluate.py` reports `__pycache__` / `.pyc` as unpredicted | `.gitignore` lacks them and the files are tracked | `git rm -r --cached '**/__pycache__'`; the installer's `.gitignore` block ignores them |
| knowledge base passages "excluded" | ID- / card-shaped values or injection-like text | redact the source document; the excluded text is never printed |

## Toolchain install

Always install with `python scripts/setup_toolchain.py` and diagnose with `--check`; in Claude Code opened at the starter kit folder,
`/toolchain-doctor <repo>` does the same. The script names the failing step and its fix.

| Symptom | Cause | Fix |
|---|---|---|
| `No matching distribution found for torch==...` / `faiss-cpu==...` | Python version without wheels (often a brand-new Python) | recreate the venv with 3.12: delete `.venv-context`, `py -3.12 scripts/setup_toolchain.py` |
| `ImportError` / `AttributeError` inside `transformers`, `huggingface_hub`, `tokenizers` or numpy | transitive versions drifted (a bare `pip install -r`, or a hand upgrade) | `python scripts/setup_toolchain.py` (reinstalls from the lock); `--check` lists the drift |
| pip `ResolutionImpossible` in a Python repo | a repo pin disagrees with `tools/context/constraints.txt` | align that pin as a normal change, or ask the kit owner to re-verify the lock; never `--no-lock` |
| torch download of several GB (`nvidia-*` packages) | torch came from PyPI on Linux (CUDA build) | the script installs it from the CPU index; behind a mirror use `--torch-index <mirror>/whl/cpu` |
| `download.pytorch.org` blocked | corporate firewall | `--torch-index default` with `PIP_INDEX_URL` set to the internal mirror |
| `SSL: CERTIFICATE_VERIFY_FAILED` from pip or Hugging Face | TLS-inspecting proxy | pip >= 24.2 and the script's model download use the OS certificate store (`truststore`); make sure the company root CA is in it. Never `--trusted-host` or disabled verification |
| `huggingface.co` unreachable, `LocalEntryNotFoundError`, `OfflineModeIsEnabled` | no internet / proxy | `HTTPS_PROXY=<proxy>`, or `HF_ENDPOINT=<internal mirror>`, or a teammate's export: `--export-model bge.zip` on theirs, `--model-cache bge.zip` here |
| download stalls or fails in `hf_xet` | proxy breaks the Xet transfer protocol | the script retries with `HF_HUB_DISABLE_XET=1`; set it yourself for manual downloads |
| `401` / `429` from Hugging Face | rate limit on anonymous downloads behind a shared office IP | retry later, or use a teammate's export |
| install takes hours (pip `INFO: This is taking longer than usual`, or building wheels) | the run used pip: backtracking through versions, or compiling packages that have no wheel for this Python | the script pip-installs uv on its own; if that failed (`[installer] pip (uv is not available ...)`), install it (`python -m pip install uv`) and rerun |
| `[installer] uv not found: installing it with pip` fails | pip cannot reach PyPI or the mirror | the same fix as any pip download (`HTTPS_PROXY`, `PIP_INDEX_URL`); the script continues with pip meanwhile |
| uv: `invalid peer certificate: UnknownIssuer` | TLS-inspecting proxy, and uv run by hand without the OS certificate store | the script sets `UV_SYSTEM_CERTS=1`; by hand, add `--system-certs` (uv < 0.9: `--native-tls`). Never `--allow-insecure-host` |
| uv: `UnknownIssuer` for pypi.org only, while download.pytorch.org works | `SSL_CERT_FILE` points at the company CA alone; uv then trusts nothing else, and pypi.org is not intercepted (public certificate) | unset it: the script trusts the OS store and turns pip's `cert` into a bundle of public roots + that CA. By hand: append the company CA to a copy of a public bundle (`python -m certifi`) |
| uv cannot reach the index, but pip can | uv does not read pip settings the script does not carry over (for example `PIP_TRUSTED_HOST` or a per-user `pip.ini` section other than `global` / `install`) | set `UV_DEFAULT_INDEX` / `HTTPS_PROXY` / `SSL_CERT_FILE` yourself, or rerun with `--installer pip` |
| `[venv] ... is <n> characters and Windows long paths are off: using ...\bf-venvs\...` | the repo path is deep | expected: activate the printed environment. To keep `.venv-context` in the repo, enable long paths ([below](#windows-path-too-long)), delete the `bf-venvs` folder and rerun |
| `FAILED: --venv ... is <n> characters` | an explicit `--venv` deeper than 109 characters with long paths off | a shorter `--venv`, or enable long paths |
| `ImportError` / `FileNotFoundError` deep inside `transformers` (Windows) | an environment created before this check, or by hand, with a path over 260 characters | delete it and rerun the script, or enable long paths |
| works in your shell, fails in Claude Code or CI | a different `python` | activate `.venv-context` before starting Claude Code; CI runs `setup_toolchain.py`, then the tools with the venv's python |

## Windows: path too long

graphify writes cache files such as
`<repo>\<services_root>\<svc>\graphify-out\cache\ast\v0.9.130-s67-g<12 hex>\<64-char hash>.<random>.tmp`, which adds about
135 characters to the repo path. Keep the repo path under ~120 characters (for example `C:\src\<repo>`), or enable long
paths (admin, then reboot or sign in again):

```powershell
New-ItemProperty -Path HKLM:\SYSTEM\CurrentControlSet\Control\FileSystem -Name LongPathsEnabled -Value 1 -PropertyType DWORD -Force
git config --global core.longpaths true
```

## Line endings

Hashes fold CRLF to LF, so a Windows checkout (`core.autocrlf=true`) and a Linux CI checkout of the same commit agree
on freshness. graphify's own `manifest.json` hashes raw bytes and is not portable, but nothing in the kit reads it.
