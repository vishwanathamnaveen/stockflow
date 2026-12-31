# Brownfield starter kit 2.16.0-rc.4

See the [development history](CHANGELOG.md) for the reasons behind each change, affected files and verification steps.

The release branch is [codex/brownfield-pilot-rc4](https://github.com/vishwanathamnaveen/stockflow/tree/codex/brownfield-pilot-rc4). The installer records `2.16.0-rc.4`. Use the tested commit in the **RC4** worksheet to distinguish this build from the original pilot at `4699103`.

RC4 extends the supervised pilot with native rollout checks for Windows, macOS and Linux. Use the [testing guide](P0-CHANGES-AND-TESTING.txt) and [test results](audit/Brownfield-Test-Metrics.xlsx) to check each platform separately. The [dependency inventory](audit/PILOT-INVENTORY.md) covers the earlier Linux verification of the same lock.

## Changes since the initial RC4 pilot

- **Installer and recovery** — Preserve the original line endings and local instructions around the managed section. Leave unfamiliar dashboard settings untouched. Redirected output tolerates checkout names outside the active code page. The installation stamp uses a consistent file order across systems.
- **Toolchain** — Preserve spaces and Unicode characters in local model and certificate paths. Check the Windows fallback environment path using UTF-16 units. Allow a wheelhouse beneath a directory alias while still rejecting linked bundles or files.
- **Test reports** — Resolve report globs relative to the actual service folder, including names with square brackets. Keep arguments intact when converting the Windows executable path. Match Windows drive paths and equivalent Unicode spellings of coverage paths. Review any unmatched or ambiguous reports before accepting coverage.
- **Release checks** — The existing upgrade and recovery drill now runs automatically for six pinned predecessors through the initial RC4 pilot. The test requires a full clone. A restore that encounters a conflicting edit must stop for that specific reason.
- **Cold builds** — Service and overall graphs reuse symbol facts within one refresh. CPU encoding limits thread contention and reports checkpoint progress. Use section 14.4 for a matched application comparison.
- **Search on Apple silicon** — Setup now verifies a query against the local FAISS index. Both search paths use a single-query kernel on this host.

## Rollout scope

Run section 13 on each target operating system. The full GitHub Actions matrix runs source, installed, audit and Node checks on each host, including installation, upgrades and recovery. It verifies BGE, FAISS and Graphify again offline. Check the RC4 and P0 worksheets. Section 14 covers repeatable routing trials and the separate private benchmark for real provider usage. Qualify the team's network, package mirror and application tests in the intended environment before expanding the pilot. The historical DolphinScheduler comparison is separate.

## Installation and recovery

Follow sections 1 and 3 of the guide. Preview the installation and use a new private backup directory outside each application. Review the discovered owners, registry and commands. For recovery, preview the restore with the same installer and backup, reconcile later edits and follow section 12.6.
