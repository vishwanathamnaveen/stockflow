# Operating the brownfield kit

## Release candidate and recovery

Install from `codex/brownfield-pilot-rc4`. The candidate version is `2.16.0-rc.4`. Record the commit and the kit digest in `.claude/brownfield-kit.json` when comparing installations with the same version. The installer records manifest schema 2, workflow policy 2, adapter schema 1 and embedding format 2. Run the dry preview first. Place a private backup outside the client checkout. A backup may include local settings, hooks and client-specific data. Retain and remove it under the same access rules as the source.

```sh
python install.py APP --upgrade
python install.py APP --apply --upgrade --backup PRIVATE_NEW_DIRECTORY
python install.py APP --restore PRIVATE_NEW_DIRECTORY
python install.py APP --restore PRIVATE_NEW_DIRECTORY --apply
```

The last two commands preview and perform recovery. Recovery compares the expected post-installation state before changing any file. Reconcile later edits separately. With --backup the installer stages managed files and records the old and new hashes before publishing any changes. After an interruption use --restore with the same backup. It skips unchanged files and refuses conflicting edits. Without a recovery record the staged installation has not begun writing the application. Keep a separate copy of any unmanaged changes. Restore the matching toolchain, rebuild incompatible indexes, and repeat the application tests. Never infer a missing legacy baseline from modified sources.

### Index compatibility and ownership changes

After upgrading, run `python tools/context/refresh.py --stale` with the approved environment and model cache. Budget for one complete embedding pass on older indexes that lack encoder metadata. The kit compares loader, library versions and the local Hub revision when available. Keep model files immutable. If local weights were replaced under the same name without a revision change, run `python tools/context/semantic_index.py build --full` and, for projects with document sources, `python tools/context/knowledge_base.py build --full`. Refresh again and check freshness. Use only trusted local artifacts. Checksums can identify interrupted writes but cannot verify who created a cache.

Inspect `refreshed.registry_changes` in the refresh snapshot for changes to service owners or descriptions. Owner changes require a new approved record and sign-off from the current owner in the protected qualification process. A local refresh does not grant authorization.

## Refresh and agent settings

Use one checkout per writer. A running refresh holds an OS lock on
`var/context/refresh.guard` for the entire operation. The guard file stays in place.
The separate `refresh.lock` marker blocks readers until publication. After a crash,
rerun `python tools/context/refresh.py --stale` to reclaim the marker. Exit 3 means
the writer is busy or ownership cannot be established. Finish older refreshes
before upgrading. For an unrecognized legacy marker use a clean checkout.
Never remove a lock or share mutable cache directories between worktrees.

For disjoint targets set `BROWNFIELD_GRAPH_JOBS` to 1 through 4 or pass
`--jobs` to `scripts/graphify_all.py`. Start with 1. CPU and memory can lower the
effective count. Read the printed count and measure each runner. Overlapping
targets still run in separate passes. Keep `brownfield.semantic.batch_size` at 32,
`checkpoint_windows` at 128 and `build_device` at `cpu` for the reference run.
For CPU builds the encoder uses up to four of the existing Torch threads.
Set `brownfield.semantic.cpu_threads` to a positive integer up to 256 to override
the cap on a measured runner. Test one setting at a time and check memory,
recovery and ranking. The original thread count returns after encoding.
Progress reports symbol indexing, graph writes and completed or resumed
semantic windows. A single large checkpoint can still take several minutes.
Source
verification falls back to full reads when Windows change metadata is unavailable.
Strict verification always uses content. A baseline restore still requires identical
source bytes, so match checkout line endings across the publishing and receiving hosts.

Before launching a builder, run `python tools/context/workflow.py TASK --dispatch context-builder-agent`.
Answer pending product questions before retrying. The first approved model for each
role in `brownfield.phase_policy.models` overrides that role's default if configured.
The host applies these settings and checks receipts. The execution journal is optional.
Use a separate session ID for each independent review. When a brief lists
`review_only_count`, verify those leads in the full manifest before approving scope.
Keep the original `baseline.json` until review and recovery obligations are complete.

## Checkout choices

| Layout | Action |
|---|---|
| Single clone | Install once at its root. Keep generated artifacts untracked. |
| Parent of multiple repositories | Register sibling paths relative to the parent. Review each independent Git root and command working directory. |
| Monorepo | Group related build units with `module_group`. Keep separate test, owner and deployment records. |
| Worktrees | Install into each worktree. Share only an approved read-only tool environment. Create a second checkout, change and delete a test file there, rebuild, then verify the first checkout's hashes and outputs remain unchanged. |
| Nested kit | Keep kit sources outside the target whenever possible. If the installation root is nested, run the Git inventory on the containing repository and review relative output paths there. |
| Submodule | Check out the approved submodule commit. Inventory and review both repositories separately. Never untrack the gitlink. |
| No Git | Use an isolated copy, content snapshots and writer reservations. History is unavailable. |
| Windows | Prefer a short checkout such as `C:\src\app` and an explicit short external `--venv`. Quote paths. Run the locked smoke and native suites on Windows before qualification. |
| macOS | Use the interpreter for the target architecture. Quote model and wheelhouse paths. Run the native installer and toolchain checks separately. |
| No Node | Install with `--no-dashboard`. Preserve the client's existing settings. Use Python checks and record provider spend externally. |

Preview Git state with `python tools/context/git_inventory.py .`. After proving clean CI and reviewing ignore policy, preview exact paths using `--untrack PATH ...`. Rerun with `--approved-digest HASH` only for an authorized migration. Verify the staged change. Before committing, undo it with `git restore --staged -- PATH`. No branch rewriting is required.

Use `python tools/context/wiki_store.py` to see generation ages and sizes. `--quarantine GENERATION --days 30` moves an expired, untracked, inactive generation into local `var/wiki/quarantine`. Use `--restore GENERATION` to recover it. A conflict or lock blocks the move. Quarantine retains bytes until the approved deletion process removes them. Active vector stores, curated narratives and Git history are excluded. Use `python tools/context/wiki.py query "QUESTION" --refresh` to rebuild stale inputs and publish before reading.

## Offline setup

Prepare one read-only wheelhouse per approved OS and Python 3.12 architecture through the internal package mirror. Include the entire locked dependency closure as wheels, one `model.zip` from `--export-model` containing the pinned refs/main revision and snapshot, and `licenses.json` mapping normalized distribution names and the exact model ID to reviewed licenses. Review the binary sources, model license, notices and inventory independently. Generate the inventory with `python scripts/setup_toolchain.py --bundle DIR --inventory`. Publish its digest through the protected release channel. Never derive the approval from an untrusted download.

Set `HF_HOME` to a new private cache. Use the same setting in subsequent shells. With outbound access disabled, run `python scripts/setup_toolchain.py --bundle DIR --bundle-digest APPROVED_SHA256 --venv NEW_ENV --diagnostics`. This path requires a fresh environment and wheelhouse. It does not contact a package index. Recreate a failed installation in a new directory. Use `python scripts/setup_toolchain.py --check --venv NEW_ENV --diagnostics` with the same path for separate Torch-first, semantic and knowledge import checks. These checks cannot certify the platform or a supplier signature.

## Registry and readiness

`python tools/context/discover.py --check --json` includes resolved groups and a proposed ID mapping. Existing IDs stay in place. Review collisions, aliases, history references, workflows and allowlists before a separate migration. Example registry fragment follows.

```yaml
module_defaults:
  orders:
    description: Manage customer orders.
    conventions: [spring]
services:
  orders-api:
    module_group: orders
    path: orders/api
    description: Validate submissions.
    owner: checkout-team
  orders-ui:
    module_group: orders
    path: orders/ui
    conventions: [auto]
    description: Show the confirmation screen.
    owner: web-team
```

Only descriptions and conventions can be shared this way. Add native commands, JUnit and coverage for each required target. A missing owner blocks strict checks. A missing or stale suite remains visible separately from graph freshness in `python tools/context/refresh.py --readiness`. This command cannot grant release approval. Monitor refresh stages under `var/context/snapshot.json`. Memory is the running peak for completed child processes where available.

For `brownfield.external_catalog`, use a reviewed local inventory. A boundary by itself cannot establish coverage. Include a real owner and current validity dates. The following example uses placeholder dates and is intentionally incomplete.

```yaml
boundary: Production services and native clients
owner: platform
as_of: YYYY-MM-DD
expires: YYYY-MM-DD
complete: false
channels: [api, event, configuration, data, third_party, native]
consumers:
  - {provider: orders-api, consumer: mobile-app, channel: native, owner: mobile-team, critical: true, evidence: APP-42}
```

Set `complete` only after owners confirm the stated boundary. Critical consumer gaps block execution. An absent catalog leaves external consumers unknown. Attestations about unobservable channels still depend on owners.

## Optional workflow journal

In `.claude/config.yaml`, add `phase_policy` under `brownfield` for a managed pilot. Example only.

```yaml
brownfield:
  harness: false
  phase_policy:
    repair_budget: 3
    limit_micros: 2000000
    models:
      change-agent: [sonnet]
      change-judge: [opus]
      orchestrator-agent: [inherit]
```

Use `python tools/context/workflow.py ID --view lite`, `standard` or `full`. Compare the decision digest across views. Follow the journal steps in `/implement-change` after normal approval. Record costs in millionths of the agreed currency. The first model in each list is the requested default. Any explicit fallback must also appear in the approved list. Actual provider selection, spend ceilings and reviewer independence require host enforcement. The journal blocks duplicate claims and fourth repairs. On changed plans, revisions or unexpected inputs reconcile with the owner and replan. A pending token alone cannot prove a phase succeeded.

Managed execution uses the [host protocol](../kit/.claude/commands/implement-change.md#managed-execution).
A run needs an approved plan, reserved edits, current scope evidence and a fresh full suite after
each implementation and repair. The host attests the required command results and distinct
reviewer sessions against the phase token. The journal validates their shape and freshness.
It cannot authenticate host identities or launch agents itself. A verified assertion failure can
return to repair. Missing, stale or incomplete evidence requires intervention. Use a repair budget
from zero through three. A successful managed episode requires closure of this same journal.
After upgrading, reconcile unfinished older journals and regenerate scope evidence before resuming.

For a bounded handoff, set `phase_policy.handoff.max_context_bytes` (default 131072 for the compact
JSON packet) and `phase_policy.handoff.max_output_tokens` (default 4096 per generation). These controls
cover different units. Include exact provider model IDs under `phase_policy.models` for receipt checks.
The workflow command cannot enforce a provider's generation cap by itself. Keep the provider receipt
in private storage. Never commit a transcript or raw prompt.

## Verification and review when a suite is blocked

Run `python scripts/run_tests.py --preflight` to inspect configured commands, working directories and report locations without running project code. Use the configured command and working directory. Resolve dependency, proxy and trust problems through the project owner. Keep certificate checks enabled. Use this sequence from the installed application root.

```sh
python scripts/run_tests.py --task CR-1
python scripts/run_tests.py --task CR-1 --verification
```

The second command only reads evidence. Its JSON `verification` field reports `passed` (exit 0) or a non-passing state (exit 2). The latest attempt, command exit codes, executed test counts, report digests and diagnoses are in `var/context/test-results.json`. Check the live command output for details. The runner retains no console transcript.

| Result | Required action |
|---|---|
| `environment_blocked` | Restore the executable, permissions, working directory, network or trusted certificates. Retry the configured command. |
| `assertion_failure` | Inspect errors or failed assertions in the new test report. Repair and rerun. |
| `build_failure` | Inspect the nonzero command exit and build output. This is also the conservative fallback for unrecognized failures. |
| `no_tests`, `missing`, `invalid`, `stale`, `failed` | Check suite selection and reporters, then rerun. Previously green files cannot replace current evidence. |
| `deferred` | Only independent review can continue. No implementation, merge, release or strict check is authorized. |

### Optional signed review

Review deferrals are disabled by default. For a blocked environment only, a trusted operator may provide an absolute `BROWNFIELD_VERIFICATION_POLICY` path to a JSON file outside the checkout. Restrict policy selection and write access to trusted operators. Bind `requester` to the authenticated developer, and configure a separate OpenSSH allowed signers file with exact independent human identities and public keys. Exclude agents, the requester, aliases of the requester and wildcard principals. Use absolute paths without symlinks.

```json
{"allow_deferred_review":true,"requester":"developer","allowed_signers":"/secure/allowed_signers"}
```

Use an actual future expiry with time zone and a specific rerun plan. The following request is unsigned and exits 2 even if saved.

```sh
python scripts/run_tests.py --task CR-1 --request-deferral --owner reviewer --reason "Dependency proxy unreachable" --expires "2030-01-02T12:00:00Z" --rerun "python scripts/run_tests.py --task CR-1"
```

The reviewer must independently inspect the task, diff, suite list, reason and expiry and sign the exact request on a trusted machine. Keep the private key outside the application and agent environment. Return only the detached signature to the adjacent `.json.sig` path.

```sh
ssh-keygen -Y sign -f PRIVATE_KEY -n brownfield-verification var/context/verification/CR-1.json
python scripts/run_tests.py --task CR-1 --verification
```

A missing signing tool, invalid signature, expiry, changed task revision, changed diff, changed suites or different attempt invalidates the deferral. A fresh passing run supersedes it. Use `record_episode.py --outcome blocked` for an environmental block or `--outcome deferred` for an authorized review. Record the real final outcome again after validation. Unverified executions prevent a pilot pass. Historical narrative scorecards remain readable. Strict release checks always require fresh full evidence.

## Setup files and episode attribution

Preview installation before applying it. The local ignored `var/context/installer-inventory.json` lists hashes of files created by the kit. Existing project files stay under team control. Use `python tools/context/harness.py --init` to create missing harness headers and audit directories. Bare invocation and `--help` are read-only. Review editable project rules, settings and decisions in Git. Keep disposable reports under the ignored `var/context/` and `var/quality/` directories.

Create the task manifest after installation and before editing. Episodes compare against that original baseline, including untracked additions, removals, both sides of renames and later edits to scaffolds. The local receipt identifies unchanged setup files. Unresolved edits reserved by another task prevent successful recording and scoring. Reconcile ownership first. Use an isolated checkout for concurrent work. For a legacy task without a baseline, inspect the Git fallback and use `--files` only for an independently verified list.
