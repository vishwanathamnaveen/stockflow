# Brownfield starter kit 2.16.0-rc.4

**Scope** · Supervised pilot on Linux x86-64 with Python 3.12. This is a source release. The application keeps its own build system, test runner, service ownership and approval process.

[Testing guide](P0-CHANGES-AND-TESTING.txt) · [Test results](audit/Brownfield-Test-Metrics.xlsx) · [Dependency inventory](audit/PILOT-INVENTORY.md)

## Changes since RC3

- **K03 — Application configuration.** The installer uses one plan for preview and apply. It drafts fresh layout files and preserves existing `config/services.yaml` and `.claude/config.yaml` byte for byte, including during upgrades. Review the draft before merging changes into an existing configuration.
- **K02 — Community names.** Graph builds retain hand-edited names by group membership. Explicit names in `config/communities.yaml` take priority. A changed group triggers a review warning and keeps the old name in local recovery storage. If the kit cannot verify a hand edit, it stops before extraction. Follow the [recovery instructions](docs/01-SETUP.md#clean-checkout-and-ci) before retrying.
- **K05 — Reproducible upgrade checks.** The guide and workbook use the published revisions. The rollout suite checks that each abbreviated kit revision in the guide identifies a unique commit in the checkout's history. Use a full clone.

## Verification on Linux

| Check | Result |
|---|---|
| Source, clean install and explicit local model | 445 of 445 reference tests passed in each run with Node and the optional SCIP descriptor. |
| Python audit | 23 of 23 passed, including 16 rollout cases. |
| Node and historical replay | All three Node checks and the archived qualification replay passed. |
| Upgrades | All five upgrades from 2.15.0, incremental retrieval and RC1 through RC3 passed. Each rejected a conflicting restore and recovered the original files after reconciliation. |
| Graphify | The same manual label survived an incremental build, a full rebuild and another incremental build. |
| Offline installation | A new environment passed the dependency and import checks. BGE produced two 384-dimensional vectors for FAISS. Graphify started, and the installer rejected an incorrect digest before creating the environment. |

The Pilot tab records the RC4 measurements. Earlier DolphinScheduler data describes that application only. The synthetic checks do not establish productivity or authorize deployment. Windows and macOS require native runs before a support claim. Model files, dependency caches, application checkouts and private evidence remain outside the release.

## Installation and recovery

Follow sections 1 and 3 of the testing guide. Preview the installation and use a new private backup directory for each application. Review detected owners and test commands before running them. For recovery, preview the restore using the same installer and backup. Resolve later edits independently before applying the restore. Section 12.6 covers rollback.
