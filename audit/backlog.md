# Brownfield kit implementation review

This is the archived assessment. For the current RC4 rollout, see the [release notes](../RELEASE-NOTES.md) and the **RC4** sheet in the [workbook](Brownfield-Test-Metrics.xlsx).

**Historical recommendation for 2.16.0-rc.1** — Continue a supervised pilot. Keep production approval pending. The [assessment register](Stockflow-Review-Register.csv) contains 48 entries, including W07. There are 31 partial items and 17 with fixture evidence only. All 48 still have acceptance work. The review is self-assessed. The original acceptance language and independent decision fields are preserved. [Previous assessment](implementation.md) and older archives describe earlier revisions.

## Highest priority findings

1. **W07, W01, B04, F3** — [Prepare a story](../docs/STORY-INTAKE.md) only when a gap affects the intended operation. Clarifying one action raised top-three matches from 2 to 11 of 16 constructed requests. With default selection 5 reached the final seeds. The [shipping loader replay](qualification/README.md) also found 11 top-three matches and surfaced 5 existing selections and 11 proposals after reconciliation. All 16 requests paused. Compact input missed three handlers, compared with two in the [earlier adapter pilot](immediate/README.md). The feature remains off by default. [Detailed results and raw data](story/README.md) explain why a reviewer still checks the source. In a separate installed CLI check, the expected token handler ranked second. Passing the confirmed method and service in analysis mode selected that seed, exposed DAO impact and retained the security gate. Repeating with the generated change file preserved the baseline and included the answer once. This assisted example is excluded from automatic scores.
2. **F7** — Keep the existing admission floor. On the same 72 historical pools, the trial used the highest dense score minus 0.10 with existing exact and lexical rules. Under historical caps, comparison hits fell from 39 on 349 paths to 37 on 335. Development hits fell from 86 on 713 to 85 on 671. These are changed-file matches, a different measure from story handler rank. Compare [current](ranked.csv) with [relative](relative.csv) using `python audit/replay_ranked.py` and its `--relative` option.
3. **W02–W06** — Views preserve decisions. The optional phase journal checks model allowlists, cost reservations, repair count and stale resumption. In a disposable no-Git DolphinScheduler copy, three views matched, a second phase start failed, and adding a REST caller inside a reserved UI file triggered scope review. An amendment preserved the baseline. The matching simulated review digest cleared the local check. No human approval or native deployment was simulated as an actual signoff. A digest alone cannot authenticate a person. A provider ledger can now be reconciled to final sessions with redacted tool and system byte counts. Measure actual provider, tool and review costs with the [lifecycle report](lifecycle.md).
4. **R01–R04, F1, F2, F9** — Service grouping shares descriptions and conventions. Keep separate owners, tests and IDs. Inspect the proposed mapping before any rename. Catalog gaps and test readiness are separate from extraction freshness. A separate Spring check matched all 219 linked sites and MyBatis rendered eight combinations for two dynamic queries. HTTP and mapper evidence remains specific to DolphinScheduler. A second stack, owner-validated ties and external boundaries remain outstanding.

## Performance decisions

| Items | Evidence | Decision |
|---|---|---|
| B03, P01–P04, F6 | Stage progress and available peak memory, shared lookups, batched Git status, optional wiki refresh | Profile per-file history and repeat full cold, incremental, removal and wiki-access checks on the approved hosts. |
| F4, F5, P08 | [Four probes](graph-results.json) reduced one project scope from 41 to 6 paths and test candidates from 24 to 3. Native callers and tests added no paths beyond the one-hop comparison. | Preserve depth three and inferred-edge confidence. No automatic extra commands. |
| F8, P06 | [Graph checks](graph-results.json) showed equivalent compact JSON at 36,863,865 versus 43,955,551 bytes. A single parse took 286.7 versus 216.4 ms. A raw union contained 11,193 IDs versus 10,713 in the full graph, with community and edge mismatches. | Use compact serialization for space. Retain full overall extraction. No read speed claim. |
| P05 | [Four disjoint modules](extraction-results.json) took 9.747, 5.409 and 6.501 seconds with one, two and four concurrent targets. Compared digests agreed. | Keep serial default. Single trials with a 4 GiB scheduling budget cannot establish memory safety. |
| P07 | [48-document CPU probe](embedding-results.json) changed rankings between batches of 16 and 32 with the int8 adapter. | No overlap or batch default change. Repeat with the shipping loader. |

## Installation and controls

See [operating instructions](../docs/OPERATIONS.md) for G01–G05, S01–S03 and D01–D03. No client Git cleanup or history changes were performed. Only inactive wiki generations have reversible quarantine. Offline inventory verification requires a separately supplied approved package set. An upgrade from 2.15.0 preserved client settings and dependency files and restored the original hashes after a conflict check. This does not cover interrupted installs.

For S04, use `KIT_TEST_MARKER` with a synthetic value in a disposable fixture and run `python audit/canary.py APP --staged`. Check accessible raw files and the Git index. ZIP and gzip contents have bounded checks. Review other formats, external endpoints, retention and deletion separately.

For S05–S07 and D04, run a pinned copy of [qualification.py](qualification.py) outside the application. The host must authenticate records, isolate untrusted builds, verify actual evidence contents and enforce merge permissions. Local JSON checks alone cannot do this.

```sh
python audit/qualification.py APP TASK
python audit/qualification.py APP TASK --approval /private/approved.json
python audit/qualification.py APP TASK --approval /private/approved.json --release --results /private/results.json --evidence /private/receipts
```

The first command captures review inputs and intentionally exits 2. Bind that object to `reviewed` in trusted records. See [fixture shapes](test_qualification.py) for scope, owner signoffs, runner policy, required evidence digests, risks and release authority. A build decision authorizes no deployment. Missing results require extension and contradictory evidence stops the check. No protected runner was provisioned.

## Verification and remaining gates

[Verification output](backlog-checks.txt) covers B01 and regression checks. B02 and G04 still need client-specific worktree and application drills.

- Run `python -m pytest -q kit/reference-tests` in the kit and `python -m pytest -q tools/context/reference-tests` in an installed copy. Both passed [311 tests in this revision](qualification/checks.txt) on Linux. Verify the shipping run with `python audit/qualification/check.py`. Run `python audit/immediate/score.py` for paired checks and `node audit/immediate/meter.test.mjs` for hook coverage.
- Run `python -m pytest -q audit/test_qualification.py`, `node audit/lifecycle.test.cjs`, `node audit/pilot.test.cjs`, and `python audit/upgrade_check.py PATH_TO_TRUSTED_2_15_0`. The upgrade check used revision `4dfcefa`.
- Before changing defaults, use the [frozen pilot rules](pilot.md) with untouched owner-labelled requests. Measure proceed and wrongful-pause rates, complete accepted changes, missed critical paths and cost. No cost or staffing reduction has been demonstrated.
- Before rollout, verify supported operating systems, approved model loader, licenses, sensitive-output handling, real native suites, authorization and rollback. A successful synthetic case cannot satisfy these gates.
