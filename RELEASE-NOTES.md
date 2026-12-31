# Brownfield starter kit 2.16.0-rc.3

**Scope** · Supervised pilot on Linux x86-64 with Python 3.12. This is a source release. The application keeps its own build system, test runner, service ownership and approval process.

[Testing guide](P0-CHANGES-AND-TESTING.txt) · [Test results](audit/Brownfield-Test-Metrics.xlsx) · [Dependency inventory](audit/PILOT-INVENTORY.md)

## Changes since rc.2

- Aligned onboarding, installed prompts and evaluation guidance with the existing analysis, targeted development and strict validation paths. A missing test report remains visible during analysis and still blocks required verification.
- Added one missing dependency pin to the existing toolchain constraints. The previous offline wheel list could omit a transitive requirement of the CPU runtime.
- Kept Graphify build state and pending labels out of new Git changes. Existing curated labels remain reviewable. Upgrading never untracks previously committed files automatically.
- Extended the existing installation and inventory tests to cover these cases. No application-specific retrieval rule, additional graph provider or mandatory service was introduced.

The pilot also includes the local retrieval work after the published incremental branch at `314e72f`. It reuses unchanged semantic groups, provides bounded evidence handoffs and supports conditional SCIP. Existing Graphify and BGE hybrid retrieval remain the default.

## Evidence and limits

| Check | Observed result |
|---|---|
| Independent application smoke | 26 expected outcomes, including a failing boundary test before the fix. Baseline 4/4, targeted 3/3, final 5/5. Both strict checks passed. |
| Incremental refresh | One of two service graphs refreshed. One of four documents was embedded. The next full run reused all four. No unexpected product files were changed. |
| Installation and rollback | Linux covered seven layouts, interrupted recovery, guide consistency and upgrades from four revisions. Windows and macOS need native runs before support is advertised. |
| Offline installation | The clean Linux environment loaded the local model, added two vectors to FAISS and started Graphify. The wrong inventory digest was rejected. |
| Distribution | Model weights, wheel files, application checkouts, transcripts, private indexes and signed approvals are excluded. Each organisation must approve its own artifacts, mirrors and execution controls. |

The smoke used an explicitly identified symbol in a synthetic two-service repository. It does not establish accuracy on unseen stories or savings per accepted change. Earlier DolphinScheduler measurements in the workbook only describe that application.

## Installation and recovery

Follow sections 1 and 3 of the testing guide. Preview the installation and use a new private backup directory for each application. Review detected owners and test commands before running them. For recovery, preview the restore using the same installer and backup. Resolve later edits independently before applying the restore. Section 12.6 covers rollback.
