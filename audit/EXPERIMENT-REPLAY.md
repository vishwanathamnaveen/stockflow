# Experimental graph replay and verification

This report applies only to `codex/incremental-topology-win-mac`. The two public application changes exercise typed project reads (DS-106) and removal of direct namespace grants (DS-107). The [paired trial](https://github.com/vishwanathamnaveen/stockflow/actions/runs/53313091132) used the control at `f2f1d94` and the revised kit at `b5ee0a8`. Commit `9042efb` changed only the benchmark.

## What changed and why

- [Service routing](../kit/tools/context/analysis_evidence.py) now checks corroborated hits from several source locations when word scores are close and the original match is weak. Explicit choices and review gates remain in force.
- [Graph resolution](../kit/tools/context/topology.py) uses a consistent path root. The [reference index](../kit/tools/context/topology_references.py) records every claimant of a provider alias. Otherwise a name that is ambiguous in the full checkout can look unique in a partial build.
- [Reconciliation](../kit/scripts/graphify_all.py) checks evidence from each contributing location before retiring a symbol without a source path. Merged and reverse calls count. Unknown evidence still prevents retirement.
- [Publication](../kit/tools/context/topology_export.py) reuses a verified local generation. It derives external endpoints from import evidence to avoid a second fuzzy merge. It completes enrichment and naming before replacing the graph and restores companion files if a write fails.
- [CPU batching](../kit/tools/context/embedding_batches.py) limits padding at inference time and preserves window order, coverage and checkpoint recovery. The default `semantic.cpu_batch_tokens` is 2304. Zero selects backend batching.

## Refresh time

One observation per story includes the edited refresh, any recovery and publication. The two native versions ran in alternate order on the same runner with separate inputs restored at the same absolute path. Linux uses the previous measured control from a different run. The native jobs covered the API and DAO modules. Linux covered 118 registered targets. Setup, no-change checks and clean verification are separate.

| Location | DS-106 before → after | DS-107 before → after |
|---|---:|---:|
| Windows | 82.015 → 70.282 s (-14.3%) | 81.814 → 66.609 s (-18.6%) |
| macOS | 87.262 → 63.290 s (-27.5%) | 70.012 → 54.713 s (-21.9%) |
| Linux | 378.130 → 285.120 s (-24.6%) | 338.809 → 268.433 s (-20.8%) |

The [separate-run comparison](https://github.com/vishwanathamnaveen/stockflow/actions/runs/53311418446) also shows how hardware variability affects timing. Windows rose from 53.734 to 79.422 seconds and 53.218 to 77.000 seconds. macOS changed from 71.743 to 76.153 seconds and 77.764 to 65.025 seconds. No general latency guarantee follows from these observations.

The semantic stage used 13,743 documents and 2,343,403 BGE input tokens in both runs. It took 2,127.888 seconds versus 2,967.483 previously. Peak child memory fell from 1,168.03 to 871.51 MiB. Background CPU load differed and the service map was reused. This is a stage measurement.

## Repeat the checks

Run the reference and installation tests in the kit development environment.

```sh
python -m pytest -q kit/reference-tests audit/test_topology_install.py
```

With the installed kit and model ready, establish an ordinary shared graph and initialize the local store on a disposable checkout. Earlier graph formats require a one-time rebuild for format 8.

```sh
python tools/context/refresh.py --stale
python tools/context/refresh.py --stale --incremental-topology
python tools/context/refresh.py --check --analysis --incremental-topology
```

1. Freeze discovery and planned paths before applying a public change. Compare both automatic and independently reviewed scope to the edited paths.
2. Repeat the two incremental commands after the change. Record the passes in `var/context/snapshot.json`. Count actual parses separately from requested paths.
3. With a deferred aggregate, ordinary `--check --analysis` should report stale shared output. Confirm a second unchanged incremental run does no work. Then run ordinary `--stale` and `--check --analysis`. Expect verified local reuse when evidence is complete. Reconciliation may rebuild if the evidence is insufficient.
4. Use the [public comparison](qualification/public_stories.py) to check the local store against fresh resolution and the published graph against an independent native extraction. Compare paths, node identities, labels, locations and directed links with multiplicity. Confirm approval and coverage checks still apply.

## Results and limits

Both graphs matched clean references for both stories on all three systems. DS-106 lost the ten false links in the control. DS-107 avoided the full fallback. The full checkout parsed 13 and 4 files while consulting 580 and 77 paths respectively. The comparable module counts were 244 and 66 paths. Full-checkout no-change checks took 5.816 and 6.405 seconds. Inventory, clustering and reporting still cost time.

Automatic review found 11 of 15 changed product files, up from 3. Independent review remained at 13 of 15 with 13 correct edit suggestions. The two missed files did not exist during planning. Investigation time and agent-token savings remain unproven.

[Native checks](https://github.com/vishwanathamnaveen/stockflow/actions/runs/53311418216) and the local Linux rerun each passed 836 source tests, the same 836 tests on the installed kit, 54 audits and three Node checks. The public changes passed 32 and 50 targeted application tests.

The first patch exceeded its plan. The second lacked reserved paths and external review. The verifier also expects proposed files and seed symbols to survive, leaving intentionally reviewed deletions as a separate issue. No approval was simulated. The application checkout retained 25 parser gaps, missing coverage evidence for 118 targets and two missing owner assignments.
