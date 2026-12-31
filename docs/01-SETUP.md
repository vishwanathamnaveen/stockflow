# 1. Setup: from an empty repo to the first change request

Owner: tech lead. Time: about half a day, including the human decisions. Do it once per repository.

## 0. Prerequisites

| Need | Why | Check |
|---|---|---|
| behind a TLS-inspecting proxy only: the company root certificates (Windows behind Zscaler: Company Portal → **Python SSL certificate** and **Git Zscaler certificate**) | pip, uv, the model download and git go through the inspecting proxy | both are installed (starter kit README, Corporate proxy), and terminals and the editor were reopened afterwards |
| Node.js | the token status line and dashboard; without it the installer skips both | `node --version` |
| Python 3.12 (the locked versions need ≥ 3.12; 3.13+ may lack wheels) | every tool (the code itself can be Java, C#, TypeScript, Go, ... see [LAYOUT-RECIPES.md](LAYOUT-RECIPES.md)) | `python --version` |
| the service's own build tool (Maven, Gradle, dotnet, npm, go, pytest) | tests + coverage (`test_command`) | it runs from the same shell |
| Git (recommended before the pilot) | Adds commit history to manifests. Content-based freshness works without Git. | `git rev-parse HEAD` |
| Claude Code, opened at the **repo root** | `.claude/commands` load only from the folder you open | `/build-context` appears in the command list |
| ~2 GB disk, CPU only | torch (CPU), sentence-transformers, FAISS | no GPU needed |
| Approved package and model source | Fetch the pinned packages and `BAAI/bge-small-en-v1.5` or use [offline setup](OPERATIONS.md#offline-setup) | `python scripts/setup_toolchain.py --check` |
| Windows: a short repo path, or long paths enabled | graphify cache paths can exceed 260 characters | see [TROUBLESHOOTING.md](TROUBLESHOOTING.md#windows-path-too-long) |

Decide up front: **which service is the pilot** (one service with decent tests and an owner who will review), and
**who owns each service**. Analysis can proceed with missing owners. Strict release checks require all owners.

## 1. Install the kit

```bash
python brownfield-starter-kit/install.py /path/to/application --backup /private/new-backup
python brownfield-starter-kit/install.py /path/to/application --backup /private/new-backup --apply
```

The path is the application folder: one service, a monorepo, or a folder holding several service folders, a shared
library and a QA test-case folder side by side. The installer discovers the layout from build files and folders
(`tools/context/discover.py`: Maven / Gradle modules, npm workspaces, .NET projects and their test projects, Go
modules, Python packages, shared libraries, QA folders, business-rule tables). On a fresh install the preview
marks new layout files as `draft`. It marks existing `config/services.yaml` and `.claude/config.yaml` as
`keep (yours)`. Installation and upgrade preserve those files byte for byte. If a registry already exists,
review the proposed layout and merge needed fields yourself. A newly copied configuration in this case
uses the template defaults. Each service's `description` comes from its build file, OpenAPI file or README, and its
`owner` from a `CODEOWNERS` file when there is one. Use `python tools/context/discover.py` for a preview.
After setup, run `python tools/context/discover.py --check` before building graphs and after a module moves.
Resolve blocking differences against the reviewed inventory. Use `--write --force` only to replace the registry
intentionally, since it can discard custom commands and overrides.

What it does:

| Action | Files |
|---|---|
| copy (kit-owned) | Kit commands, agents and hooks under `.claude/`, `tools/context/**`, `scripts/{_paths,graphify_all,run_tests,intake-safety-scan}.py`, `tools/context/reference-tests/`, `docs/context-engine/starter-kit/` |
| create only if missing | `.claude/config.yaml`, `config/services.yaml`, `config/conventions.yaml`, `contracts/events.yaml`, `docs/business-rules.md`, `.graphifyignore`, `knowledge/` |
| copy (toolchain) | `tools/context/requirements.txt`, `tools/context/constraints.txt` (the lock), `scripts/setup_toolchain.py` |
| append missing lines | `.gitignore` (generated artifacts) |
| append a section | `CLAUDE.md` (the brownfield flow, so every session knows it) |
| stamp | `.claude/brownfield-kit.json` (kit version) |

Choose a new private backup directory outside the checkout. Review the preview before applying, including
any appended configuration and `keep (differs)` entries. Follow [upgrade and recovery](OPERATIONS.md#release-candidate-and-recovery)
for existing installations. If your existing `.claude/config.yaml` lacks a `brownfield:` block, copy it from
`kit/.claude/config.yaml` or let `/setup-context` add it. Every task needs the original `baseline.json` for
suite selection and scope verification, including in Git checkouts.

## 2. Toolchain

```bash
cd /path/to/repo
python scripts/setup_toolchain.py                 # Windows with several Pythons: py -3.12 scripts/setup_toolchain.py
. .venv-context/bin/activate                      # Windows: .venv-context\Scripts\activate
python scripts/setup_toolchain.py --check         # any time later: verify only, installs nothing
```

The script creates `.venv-context` (or a separate environment selected with `--venv`), installs torch from the CPU index,
then `tools/context/requirements.txt` with `tools/context/constraints.txt`, the exact version of every transitive
package verified together. That lock is what stops the usual breakage: a bare `pip install -r requirements.txt`
resolves new `transformers`, `huggingface_hub`, `tokenizers` or `numpy` releases on every machine. It then downloads
the embedding model once (through the OS certificate store, retrying without Xet) and proves everything offline.

The script installs through [uv](https://docs.astral.sh/uv/), and pip-installs uv once (`--user`) when it is
missing: the same requirements, the same lock, the same packages, but parallel downloads, one shared cache (a second
environment takes seconds) and a conflict reported at once instead of hours of backtracking. It also creates the
environment from an installed Python 3.12 when this `python` is another version. Your pip settings (index-url,
extra-index-url, cert, proxy) are carried over to uv, and uv trusts the OS certificate store as pip does.
`--installer pip` forces pip; `--installer uv` fails instead of falling back to pip.

Windows with long paths off (the default): torch puts files 143 characters below the environment, and Python cannot
open a path over 260 characters. When `<repo>\.venv-context` would be too long, the script creates the environment at
`%LOCALAPPDATA%\bf-venvs\<repo>-<hash>` instead and prints that path; activate that one. It warns when the repo path
itself is over 130 characters (graphify, see [Troubleshooting](TROUBLESHOOTING.md#windows-path-too-long)).

No access to huggingface.co? One person who has the model runs `python scripts/setup_toolchain.py --export-model
bge.zip`; everyone else runs `python scripts/setup_toolchain.py --model-cache bge.zip`. Internal PyPI mirror: set
`PIP_INDEX_URL` and add `--torch-index default`. Problems: [TROUBLESHOOTING.md](TROUBLESHOOTING.md#toolchain-install).

### What the script runs, as plain commands

Installation is manual: you run `setup_toolchain.py` yourself, never an agent. The script is the recommended manual
command because it also applies the long-path, certificate and verification steps above. For review, or to run one
step at a time, these are the commands it stands for (Windows PowerShell, from the application root, uv path;
`<torch version>` is the `torch==` line of `tools/context/constraints.txt`):

```powershell
$env:UV_SYSTEM_CERTS = "1"                           # uv trusts the Windows store (Zscaler root); never set
                                                     # SSL_CERT_FILE to zcer.pem alone: pypi.org would then fail
uv venv --seed --python 3.12 .venv-context
$py = ".venv-context\Scripts\python.exe"

# torch alone, CPU build, no dependencies (they come next, pinned by the lock)
uv pip install --python $py --no-deps "torch==<torch version>" --default-index https://download.pytorch.org/whl/cpu

# the toolchain with the lock; the CPU index line is left out, torch is already in place
Get-Content tools\context\requirements.txt | Where-Object { $_ -notmatch '^\s*--(extra-)?index-url' } |
    Set-Content -Encoding utf8 "$env:TEMP\bf-requirements.txt"
uv pip install --python $py -r "$env:TEMP\bf-requirements.txt" -c tools\context\constraints.txt
uv pip check --python $py

# the embedding model, once (truststore: Python uses the Windows store for the download)
& $py -c "import truststore; truststore.inject_into_ssl(); from sentence_transformers import SentenceTransformer; SentenceTransformer('BAAI/bge-small-en-v1.5', device='cpu')"

# prove it: imports, pip check, lock drift, model offline, embedding + FAISS smoke, graphify
& $py scripts\setup_toolchain.py --check
```

With pip instead of uv: `py -3.12 -m venv .venv-context`, then the same two installs as
`& $py -m pip install --no-deps "torch==<torch version>" --index-url https://download.pytorch.org/whl/cpu` and
`& $py -m pip install -r "$env:TEMP\bf-requirements.txt" -c tools\context\constraints.txt`. The result is identical;
pip is slower and backtracks for a long time on a conflict. Use the setup script for deep repository paths. Keep application dependencies in the application environment. Never `pip install -r` without `-c` (the lock).

Every later command, and every agent, must use this same `python`. The service's build tool (for `test_command`)
must work from the same shell; behind a TLS-inspecting proxy the JDK / npm / NuGet may need the company root CA (see
[TROUBLESHOOTING.md](TROUBLESHOOTING.md)).

## 3. Build the graphs and indexes

```
python tools/context/discover.py --check            # verify the reviewed inventory
python scripts/run_tests.py --preflight             # inspect commands and reports without running suites
python tools/context/refresh.py --stale --tests      # run reviewed suites and build the full baseline
python tools/context/refresh.py --readiness          # inspect freshness, inventory and test evidence
```

Review native commands before execution. Resolve preflight gaps or use the analysis path below. A nonzero
readiness result identifies stale inputs, inventory gaps or incomplete suite evidence. A full baseline can
expose unrelated failures. Keep those visible when checking affected suites during development.

**Analysis only.** If tests are unavailable or fail, record the gaps. Build missing or stale artifacts with
`python tools/context/refresh.py --stale`, then run `python tools/context/refresh.py --check --analysis`.
Exit 0 allows analysis with missing coverage. Plain `--check` also checks coverage presence. Rebuilding fresh
graphs cannot supply missing reports. For development use the [task checks](02-CHANGE-FLOW.md#keeping-context-fresh).
Release requires [strict CI](#clean-checkout-and-ci).

**Only when the installer's layout is wrong** (services missing or merged, wrong test commands you cannot fix in
`config/services.yaml`): run `/setup-context` instead. It adds a layout plan you confirm (gate 1), the smoke checks,
the gap report and an audit file, then does the same build. The rest of this section describes it. Running it
after a successful build reuses current artifacts and verifies the smoke checks.

Open the repo root in Claude Code, from the shell where the toolchain is activated, and run the command below. Steps 1
and 2 must be done by hand first: `/setup-context` checks them (`setup_toolchain.py --check`) and stops with the
manual command when they are not.

```
/setup-context                                   # discover services under brownfield.layout.services_root
/setup-context docs=/path/to/specs               # also index PDFs / Excel / CSV / notes into knowledge/
```

The context-bootstrap-agent does the following:

1. **Preflight** (read-only): kit files, Python, interpreter.
2. **Layout plan**: maps your repo onto the layout the tools read ([LAYOUT-RECIPES.md](LAYOUT-RECIPES.md)) and drafts
   `config/services.yaml` from disk.
3. **Gate 1, you**: confirm module groups, deployment evidence, source folders, per-target test commands,
   coverage reports and QA locations. Review related descriptions together and keep target-specific exceptions.
   Descriptions feed the semantic index: the installer took each from the repository (build file, OpenAPI file,
   README); correct one here if it is wrong, and never let the agent guess one. Owners come from `CODEOWNERS`; a
   missing or placeholder owner blocks strict CI. Configure the actual service owner before release.
4. **Scaffold** missing inputs only, and set `brownfield.layout` in `.claude/config.yaml`.
5. **First build**. Stop on graph or index failure. For analysis, record any test gaps separately.

   | Stage | Command | Output |
   |---|---|---|
   | a | `python tools/context/service_graph.py` | `graphs/service-graph.json`, `SERVICE_GRAPH.md` |
   | b | `python scripts/run_tests.py` | `var/quality/<svc>-coverage.json` (each `test_command`; per-test where the format records it) |
   | c | `python scripts/graphify_all.py` | `<svc>/graphify-out/graph.json` (+ shared library, overall), communities named from their code (`config/communities.yaml` renames one) |
   | d | `python tools/context/semantic_index.py build` | `graphs/semantic/` (FAISS + BM25) |
   | e | `python tools/context/knowledge_base.py build` | `graphs/kb/` (only if `knowledge/` has files) |
   | f | `python tools/context/refresh.py --check --analysis` | Freshness and coverage gaps. Refresh stale inputs and repeat this check if needed. |

   Failing test suites are **not fixed** by the agent. They are listed, and their services get
   `coverage: missing`, which lowers test-evidence confidence.
6. **Verify** the stage f result, a smoke semantic search, and a smoke manifest in a scratch directory
   with `semantic_search.ran: true`.
7. **Audit**: `artifacts/audit/<date>-setup-context.md`.

Without Claude Code, you can run the same stages by hand in the order above. The agent adds the layout plan, gate 1
and the gap report.

## 4. Fill the gaps the report lists

Each gap lowers manifest confidence for the affected services. Close the ones on your pilot service first.

| Gap | Effect if left | Fix |
|---|---|---|
| no OpenAPI contract (`contracts/openapi/<svc>.json\|yaml`) | APIs come from the code's routes only; request / response shapes are read from signatures | export it from the framework (FastAPI `app.openapi()`, springdoc `/v3/api-docs`, Swashbuckle, `@nestjs/swagger`) |
| a framework without a preset (0 routes / handlers in `conventions.py`) | no API / event / client edges for that service | a preset in `config/conventions.yaml` ([LAYOUT-RECIPES.md](LAYOUT-RECIPES.md#i-a-framework-the-presets-do-not-know)) |
| coverage without per-test data (JaCoCo, Cobertura, Go) | tests to re-run come from static references | fine for a pilot; per-test needs lcov `TN:` or coverage.py contexts |
| QA test cases without a `Covers` field | linked only through endpoints in their steps | add traceability (endpoints, `Class.method`) in the test-management tool |
| empty `docs/business-rules.md` | manifests cannot link code to rules; rule-touching changes look riskier | add rules **a human confirms**, `\| BR-nnn \| rule \| <svc> \`symbol\` \|` |
| failing / missing test suites | `test_evidence` low, so no fast-track | fix the tests as normal work (through the change flow) |
| a service with no owner | strict release checks fail | confirm the owner in `config/services.yaml`, including `shared_suite` when present |
| unparsable `contracts/events.yaml` | every event-touching change is `clarify` | make it strict YAML (as a gated contract change) |
| no `knowledge/` documents | manifests carry no requirement / spec context | add specs with no personal data (see [reference/KNOWLEDGE-BASE.md](reference/KNOWLEDGE-BASE.md)) |

Refresh changed sources with `/refresh-context`. After fixing test gaps, repeat the full baseline and readiness checks.

## 5. Optional settings before the first change

- `brownfield.enabled_services`: empty by default, which restricts nothing: any service in `config/services.yaml`
  can be changed through the gates. To limit a pilot to named services, list them:

  ```yaml
  # .claude/config.yaml
  brownfield:
    enabled_services: [orders]        # only these can be changed by /implement-change
  ```

  A change that must touch a service outside the list then gets the `analyze-only` workflow. Split it, or add
  that service after review. For protected qualification, explicitly enable each service the task must change.
- Use a repository-relative export in `brownfield.external_catalog` for external consumers. Follow the
  [registry and readiness example](OPERATIONS.md#registry-and-readiness). An incomplete inventory leaves
  consumers unknown. Remote URLs are never fetched.

### Clean checkout and CI

Track source, tests, the reviewed registry, contracts, tooling, human narratives and configuration. Rebuild generated graphs locally. Keep reviewed community names in `config/communities.yaml`. After a successful refresh, run `python scripts/graphify_all.py --viewers` only when the extra HTML and Graphify wiki exports are needed.

Before a full or incremental graph build the kit saves hand edits from `.graphify_labels.json` using the
prior membership signatures. It restores a name only to a group with the same members, even if its number
changes. Explicit names in `config/communities.yaml` take precedence. If the members change, check the
warning for the recovery file under `var/context/community-labels/`. Review the new grouping and move
the name to the appropriate symbol in `config/communities.yaml`. Keep the recovery file private.
If the old graph or its signatures cannot verify an edit, the build stops before extraction. Back up the
labels, migrate the reviewed names and remove the obsolete label file only after verifying the migration.

Run each branch in its own checkout. Use an ephemeral, unprivileged runner with no deployment credentials. Registry commands and build scripts execute application code. Review changes to them and to CI independently before allowing any privileged job. The runner policy and protected merge checks must be maintained outside the change being tested. Use a clean checkout without restored generated outputs, with the approved tool environment and local model already available. Set a unique `BROWNFIELD_JOB_ID` for the whole job and run both refresh commands in that job.

```sh
python tools/context/discover.py --check
python scripts/setup_toolchain.py --check
python tools/context/refresh.py --stale --tests
python tools/context/refresh.py --check --strict
```

Stop on the first nonzero result. Use `--venv <path>` with setup if the same approved Python environment is installed outside the checkout. Keep writable indexes, test reports and snapshots local to one checkout. Never copy them between clients. When a worktree moves, run the full sequence again. The Graphify root can be relative or absolute. An outdated absolute root forces extraction.

- A discovery-only refresh uses `--stale`. Adding `--tests` requests every registered suite. A named subset can still run independently. A subset does not certify the whole checkout.
- External commands require a `junit` file pattern relative to the service directory. Configure a runner that emits JUnit XML with executed cases. Some generated command suggestions need a reporter added. For example, a Python application can run its own interpreter with `-m pytest --junitxml=reports/tests.xml --cov=app --cov-report=json:reports/coverage.json`. Declare `junit: reports/tests.xml` and `coverage: {format: coverage-py, path: reports/coverage.json}`. The local Python fallback uses the kit's test configuration under `tools/context/`. Legacy root files and previously appended dependency blocks require manual comparison with the pre-install revision.
- Strict mode checks registry drift, owners, checkout and input identity, suite outcomes, report digests, graph and index files, then freshness. Its local snapshot detects change after creation. It cannot authenticate an untrusted writer that controls the snapshot or replace a protected CI decision. `--committed-only` is a diagnostic for older repositories.
- After implementing an approved task, run `python tools/context/manifest.py --verify-scope TASK_ID` against the original reviewed artifacts. The change folder holds `baseline.json` with product hashes and static dependencies. New or removed HTTP clients, topic bindings and mapper table operations require review even within a previously approved file. Exit 4 means stop, investigate, amend the affected scope and obtain fresh approval. Refresh stale inputs first. Recreate legacy plans missing a baseline before execution. Preserve the original baseline and compare any amendment against it in review. The local check cannot prove who approved a change.

### Existing repositories

Run `python tools/context/discover.py --git-inventory` before migrating. Save the result outside the checkout. Review each Git root separately, including nested repositories, submodules and linked worktrees. The inventory lists generated and uncertain paths, status codes, bytes and a Git history estimate for graph paths. Check for operations, conflicts, staged changes and refresh locks. An ignore rule does not untrack a file.

Prove clean CI first. After reviewing each path and protecting hand-maintained labels, use `git rm --cached -- "exact/path/to/graph.json"` only on approved generated files. Check `git diff --cached --name-status` and verify the local file remains. Restore the index before commit with `git restore --staged -- "exact/path/to/graph.json"`. Roll back a committed migration by reverting the reviewed ignore and CI change together and rebuilding. Coordinate branches before switching between tracked and ignored outputs. No history rewrite is needed.

## 6. First change request

```
/build-context "Reject orders whose total is above 1,000,000 cents"
```

Continue with [02-CHANGE-FLOW.md](02-CHANGE-FLOW.md). For a first run, choose a small, low-risk change on the pilot
service, so the team sees the whole loop (manifest, fast-track, tests first, scope check, evaluation) before
anything risky.

## Analysis setup is done when

- [ ] `python tools/context/refresh.py --check --analysis` exits 0 and any coverage gaps are recorded
- [ ] smoke manifest exit 0 with `seeds.semantic_search.ran: true` (run the smoke line of
      [03-EVALUATION.md](03-EVALUATION.md) section 1 yourself)
- [ ] registry confirmed (services, paths, test commands)
- [ ] `artifacts/audit/<date>-setup-context.md` exists (only when `/setup-context` was used)
- [ ] the team has read [02-CHANGE-FLOW.md](02-CHANGE-FLOW.md)
