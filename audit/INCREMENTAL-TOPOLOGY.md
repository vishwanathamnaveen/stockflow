# Incremental graph refresh on Windows and macOS

**Decision, 2 January 2027.** Keep the feature opt-in. Use the normal refresh when the next step needs the complete cross-service graph. During a sequence of small edits, local analysis can postpone one expensive aggregate build until the end. One edit followed immediately by synchronization pays for both operations.

[Experiment branch](https://github.com/vishwanathamnaveen/stockflow/tree/codex/incremental-topology-win-mac) · [RC4 base](https://github.com/vishwanathamnaveen/stockflow/commit/fdb5d52f84e82bb701070ca403bfe3389119fff5) · [Testing guide](../P0-CHANGES-AND-TESTING.txt) · [Native results](https://github.com/vishwanathamnaveen/stockflow/actions/runs/53265400291)

## Try the installed kit

Install this branch in a disposable checkout using the usual locked toolchain. Record the source Git commit since the version stays at RC4. Use Python 3.12 and the configured embedding model. Initialize the complete graphs and the local analysis cache before timing edits.

```sh
python tools/context/refresh.py --stale
python tools/context/refresh.py --stale --incremental-topology
```

After an edit, run the following pair. The second command is read-only. Repeat after another edit to postpone the aggregate work across both changes.

```sh
python tools/context/refresh.py --stale --incremental-topology
python tools/context/refresh.py --check --analysis --incremental-topology
```

Check coverage gaps and candidate affected services in the output. After an edit, inspect `refreshed.topology` and `stages` in `var/context/snapshot.json`. The per-pass metrics distinguish how many paths Graphify received, how many parses it reused, and how many inputs it scheduled for extraction. A selected neighborhood is an estimate. Read the actual passes to see whether the engine widened the search. Gaps count inputs without symbol evidence, even when the reference has the same limitation.

When the aggregate is pending, its reports are stale. An ordinary analysis check returns 2. Before relying on cross-service results, handing off an implementation plan, executing, reviewing or exporting, complete the ordinary synchronization and check.

```sh
python tools/context/refresh.py --stale
python tools/context/refresh.py --check --analysis
```

For release, use the existing `--stale --tests` and `--check --strict` process and all normal approval gates. The opt-in option cannot be combined with task selection, test execution or strict validation. On interruption, wait for the writer to finish or follow normal lock recovery. Run the ordinary commands to recover. Never remove a live lock, overwrite a receipt or clear the pending marker manually. Stop using the option to return to normal operation.

## What changed and why

| Priority | Code and behavior | Limit |
|---|---|---|
| P0-1 | [Topology store](../kit/tools/context/topology_store.py) persists file identities, owners, symbols, edges and a generation in checkout-local SQLite. Only changed rows are rewritten. | Snapshot validation reads the preceding generation. A filesystem without a reliable change indicator requires content checks. |
| P0-2 | [Extractor](../kit/tools/context/topology.py) calls the installed Graphify parser with a stable project root. Stable edits can parse only changed files and reuse neighboring parses. | Every changed leaf service still gets validated extraction and enrichment. The optimization targets the separate aggregate. A no-op reuses the local snapshot. |
| P0-3 | Reverse callers and direct dependencies define the candidate scope. Changed identifiers, uncertain boundaries, new or removed paths trigger wider resolution. Fresh imports and newly resolvable calls can affect unchanged files. | Repository-wide resolution may still process thousands of files. There is no guarantee that a two-file edit schedules only two parses. The store retains relationships emitted by the provider. Missing relationships cannot be inferred with certainty. |
| P0-4 | [Analysis receipts](../kit/tools/context/topology_analysis.py) bind the local database to graph outputs and the provider. The writer verifies input stability before SQLite commit. Prior-generation checks, integrity validation, rollback and quarantine protect the last valid data. | Atomicity applies to the database. A marker makes interrupted multi-file updates visible until repair. A local bootstrap preserves a verified, unchanged full suite snapshot. |
| P0-5 | [Refresh](../kit/tools/context/refresh.py) and [graph builder](../kit/scripts/graphify_all.py) refresh affected service graphs and semantic evidence. They defer the separate aggregate, its clustering and reports. [Workflow](../kit/tools/context/workflow.py) protects dispatch and phase changes. | Shared roots, missing baselines and unsafe changes use synchronization. No global forced update runs on the eligible fast path. The normal recovery path may rebuild. |
| P0-6 | [Native workflow](../.github/workflows/incremental-topology.yml) tests generated sources on Windows and macOS. The [private replay](qualify_topology.py) compares actual changes locally. | Native runs use generated inputs only. Native DolphinScheduler wall time, cold builds, agent token savings and the full filesystem matrix remain unqualified. |

## Qualification evidence

### Installed comparison against RC4 with BGE

The [tested revision](https://github.com/vishwanathamnaveen/stockflow/commit/0c8e15b84da82996c619300d2a5baf5f5a9e10e7) passed all four native jobs after retrying a macOS job cancelled in the runner queue. The [benchmark](test_topology_install.py) installs the original RC4 commit and the experimental kit at the same absolute path on each runner. It restores separate, warmed copies before each measurement and alternates the order across five pairs. The source tree has two services and 500 generated files. Two files in one service change. The experiment uses Graphify 0.9.130, FAISS 1.15.1 and the cached BAAI/bge-small-en-v1.5 model. No private checkout or patch is used.

Each cell gives **median / maximum seconds**. The last column aggregates the two commands within each pair before calculating the statistic. All comparisons exclude installation, first build, local cache initialization, review and product tests. The RC4 edit finishes with a synchronized aggregate. The local edit defers that work.

| Runner | RC4 edit | Local edit | RC4 no change | Local no change | Later sync | Local edit plus sync |
|---|---:|---:|---:|---:|---:|---:|
| [Windows x64](https://github.com/vishwanathamnaveen/stockflow/actions/runs/53265400291/job/164953605503) | 13.638 / 13.796 | 13.725 / 13.851 | 0.714 / 0.722 | 0.776 / 0.780 | 6.478 / 6.557 | 20.194 / 20.408 |
| [macOS 15 arm64](https://github.com/vishwanathamnaveen/stockflow/actions/runs/53265400291/job/164958477123) | 9.972 / 12.585 | 10.620 / 15.944 | 0.431 / 0.575 | 0.553 / 0.720 | 4.187 / 5.144 | 15.447 / 20.130 |

The table below breaks down the edited refresh by stage. Times are independent medians in seconds. The two local graph columns together show the cost of maintaining the affected service and the local topology. Command startup, input checks, service graph updates and validation also contribute to wall time.

| Runner | RC4 graph command | Local service graph extraction and enrichment | Local topology | RC4 semantic index | Local semantic index | Faster local edits |
|---|---:|---:|---:|---:|---:|---:|
| Windows x64 | 4 | 2.141 | 1.86 | 7.781 | 7.75 | 0/5 |
| macOS 15 arm64 | 2.523 | 1.534 | 0.894 | 5.67 | 7.196 | 2/5 |

Compared with RC4, median edit time rose by 0.6% on Windows and 6.5% on macOS. Including synchronization increased the median by 48.1% and 54.9%, respectively. Windows saved 1.86 seconds in the graph command and spent 1.86 seconds maintaining local topology. Both installations met the fixture targets of under five seconds for no change and under 30 seconds for the two-file edit. Neither platform demonstrated an overall speedup.

Each opt-in pass parsed two files. Each arm embedded two documents and reused 500. In the first pair on each platform the two generated hybrid queries returned the same ordered top three document IDs, model revision and corpus size. These are smoke checks. They cannot establish general recall, precision, end-to-end token savings or production performance.

### Additional checks

The [earlier native matrix with both timing fixtures](https://github.com/vishwanathamnaveen/stockflow/actions/runs/53265020566) ran at `822a5f6`. Both operating systems passed 675 source cases, 675 installed cases, 54 audit cases and 3 Node scripts each with no failures or skips. Source and installed runs exercise the same cases twice. The final Windows and macOS suites repeated these counts at `0c8e15b`. The Linux compatibility run also passed those counts plus 17 local field checks. The Linux reference runs produced 13 Graphify warnings about changing cache roots during independent clean comparisons.

The [generated checks](topology_scenarios.py) use 120 source files. Windows x64 and macOS 15 arm64 both passed 12 of 12 checks against uncached extraction. This includes initialization, no change, and five edits in both directions. The equal-size two-file change preserves modification times and parses just two files. Other cases cover an unrelated new caller, a new definition, callee deletion and a case-only rename. The comparison includes node IDs, labels, file paths, source locations, directed endpoints, relations and counts of duplicate relationships. It does not score product behavior.

The following five-pair medians in seconds isolate graph overhead with Graphify, real FAISS and an offline encoder substitute. Both arms use the same experimental installation at `822a5f6`. These measurements exclude BGE execution. The tiny case changes one file, the larger case changes two files in the same small service and leaves the second service untouched.

| OS | Source files | Ordinary edit | Local edit | Ordinary no change | Local no change | Later sync | Local edit plus sync |
|---|---:|---:|---:|---:|---:|---:|---:|
| Windows | 2 | 3.010 | 3.378 | 0.522 | 0.550 | 2.772 | 6.157 |
| Windows | 500 | 5.767 | 5.774 | 0.601 | 0.640 | 5.752 | 11.577 |
| macOS | 2 | 3.755 | 4.481 | 0.431 | 0.466 | 2.375 | 6.817 |
| macOS | 500 | 5.054 | 3.715 | 0.425 | 0.374 | 3.348 | 7.148 |

### Local private replay

The five exact changes were applied and reversed locally on Linux against a pinned DolphinScheduler checkout. All ten comparisons matched the independent references for file membership, symbol identity and location, and directed links with relation and location. The base had 3,587 provider code inputs. Each forward change used an independent uncached extraction. Each reversal used the initial clean reference after checking that the source was restored.

These are single observations in seconds. They measure the structural engine only. The clean arm has no persistent writes. The candidate includes verification and SQLite publication. Other work ran on the same machine. The comparison cannot establish Windows field times or predict the 119-target refresh.

| Local case | Paths in patch | Clean forward | Incremental forward | Incremental reverse | Parses forward | Cache hits forward | Graph comparisons |
|---|---:|---:|---:|---:|---:|---:|---:|
| 1 | 2 | 99.30 | 73.91 | 66.92 | 619 | 2,968 | 2/2 |
| 2 | 2 | 101.57 | 70.89 | 86.84 | 621 | 2,966 | 2/2 |
| 3 | 10 | 132.79 | 106.28 | 137.76 | 3,143 | 445 | 2/2 |
| 4 | 2 | 96.21 | 112.80 | 102.50 | 3,144 | 444 | 2/2 |
| 5 | 24 | 117.40 | 102.75 | 145.19 | 3,161 | 432 | 2/2 |

The median forward time was 101.57 s clean and 102.75 s incremental. Four forward edits were faster and one was slower. All ten directions needed repository-wide resolution. For the first two-file change, the provider scheduled 619 parses. In that checkout 592 inputs fell under the provider's own cache bypass policy and 25 had no symbol evidence because the optional HCL grammar was unavailable. Both references and candidates have those 25 gaps. Cases 3 to 5 changed membership and triggered broad importer checks.

The full replay started with the extractor from `2782f80` and the earlier store from `d12ff8f`. The earlier comparator counted restored paths with changed filesystem stamps even when their content matched. For example, it flagged eleven paths on the fourth two-file change. The shipped comparator ignores stamp-only differences after checking content and other facts. A second local replay of all five changes in both directions with the shipped code matched 10/10 on a smaller neighborhood of 384 code inputs at baseline. That rerun checks correctness on the subset. The full-checkout figures above are preliminary.

A separate full-checkout file-selection check using the final comparator counted 2, 2, 8, 2 and 24 changed graph inputs across the five edits. All 38 in-scope changes were detected with no extra paths. Two other paths were outside the graph inventory. Each reverse selection matched its forward selection and left zero outstanding changes.

Case 4 was also repeated alone on the full checkout with the final comparator. Both directions matched. The forward run correctly identified two changed files, yet Graphify scheduled 3,143 parses during importer revalidation. Local analysis took 138.74 s against 110.73 s for clean extraction. Reversal took 99.10 s. This reproduces the slowdown even after removing the stamp-only false positives.

No private patches, checkout files or raw replay logs are included. These measurements exclude application tests, service discovery, the semantic model, agent execution and overall report generation.

### Reproduction and outstanding evidence

Run the following from the kit source checkout in the locked environment. The generated checks need no private project input. The real-encoder trial needs the normal model cache and an unpacked, separate RC4 source checkout at `fdb5d52`. Results include stage times, edit and no-change medians and maxima, parse counts and embedding reuse. No application data is uploaded by these commands.

```sh
python audit/topology_scenarios.py
python audit/test_topology_install.py --pairs 5
python audit/test_topology_install.py --pairs 5 --scale
python audit/test_topology_install.py --pairs 5 --scale --release PATH_TO_RC4
```

The private operator can additionally run `python audit/qualify_topology.py LOCAL_CHECKOUT PRIVATE_RESULTS_DIRECTORY` locally. Keep all private inputs and raw logs outside the repository. Use a disposable local checkout. The harness applies and reverses each supplied change on the pinned revision, without executing application scripts.

### Remaining rollout checks

- Measure the actual 119-target workload on a Windows workstation and a Mac with the same project configuration, model and checkout. Include a series of edits followed by one synchronization. Check the five-second no-change and 30-second two-file targets on that application. A generated two-service fixture cannot establish those times.
- Investigate broad invalidation on additions, moves and deletions. Preserve complete comparisons for previously unresolved imports and unchanged callers before reducing the resolution scope.
- Verify restricted Windows file sharing and NTFS change-record availability. Test both case-sensitive and case-insensitive APFS and normalization variants. The hosted runs cover only the runner defaults. Measure contention independently.
- Keep production packaging and the RC4 release workbook separate from experimental evidence. Ordinary service ownership, product test coverage, approvals and release evidence remain required.

### Follow-up priorities

1. Limit importer checks after membership changes only where provider evidence can prove old bindings are unaffected. Retain full parity comparisons and a safe fallback.
2. Profile inventory, database validation and semantic model startup separately on Windows and macOS. Require a repeatable end-to-end gain before enabling the option by default.
3. Repeat on the intended workstation filesystems, then prepare rollout materials. Keep Linux as a compatibility check.

## Historical in-memory prototype, before P0

A generated 120-file checkout has a four-file call chain. The edit switches a call in one file without changing its size or modification time and adds a function in the second file. The experiment then reverses both edits. In each direction, it selects four files from the prior graph, parses two and reuses two cached neighboring files. It skips Graphify on an unchanged checkout.

The in-memory prototype replaces nodes and outgoing edges owned by the two edited files in memory. It never invokes the Graphify update command. The trial compares the entire fixture against a warm all-file extraction and a separate all-file extraction that bypasses all cached parses. Both directions matched node IDs, labels, source files, source locations and directed relationship sets including relation and source location. The forward graph had 242 nodes and 133 edges. Reversal restored 241 nodes and 131 edges. The comparison also rejected an intentionally removed link.

### Measured on 2 January 2027

GitHub Actions tested [6e90ee6](https://github.com/vishwanathamnaveen/stockflow/commit/6e90ee6e7ddaa8e6a66059e84afd766387a4ad24) using Python 3.12 and Graphify 0.9.130. Each row is one observation in milliseconds.

| Runner | Change | Warm all files | Scoped | Uncached all files | Scoped time reduction vs warm | Graph match |
|---|---|---:|---:|---:|---:|---|
| [Windows x64](https://github.com/vishwanathamnaveen/stockflow/actions/runs/53259578474/job/164935265572) | Edit | 265.21 | 28.98 | 450.56 | 89.1% | Pass |
| Windows x64 | Revert | 269.74 | 27.94 | 393.15 | 89.6% | Pass |
| [macOS 15 arm64](https://github.com/vishwanathamnaveen/stockflow/actions/runs/53259578474/job/164935265954) | Edit | 102.88 | 13.08 | 152.66 | 87.3% | Pass |
| macOS 15 arm64 | Revert | 118.21 | 12.96 | 270.05 | 89.0% | Pass |

Scoped time includes content fingerprints, selection, extraction, graph normalization and the in-memory merge. The warm comparison supplies all paths and forces a fresh parse of the same two edited files. It runs second in the same process. Uncached extraction reparses all 120 files. These measurements exclude installation, persistent writes, community analysis, enrichment, semantic indexing, report generation and release verification. They cannot predict the duration of a full DolphinScheduler refresh. The earlier 89.4% figure described the share of one Linux graph run spent in the global command.

The historical fixture contains Python source, CRLF line endings and a workspace path containing spaces and Unicode. The selection algorithm has no repository or language rules. The trial explicitly declines file additions, deletions and case-only renames. It does not implement automatic recovery, general symbol resolution or a production storage format. An unchanged caller might need a new target after an edit. The prior DolphinScheduler trial matched all 232 outgoing relationships from the edited files, while links in other files differed. Matching the edited files alone cannot authorize publication.

## Reproduce the isolated trial

Use Python 3.12 in a disposable environment from the repository root.

```sh
python -m pip install --only-binary=:all: -c kit/scaffold/constraints-context.txt "graphifyy[sql]"
python audit/topology_trial.py
```

Inspect the final `TOPOLOGY_RESULTS` record. The experiment uses a temporary checkout and does not read application code. The [experimental workflow](../.github/workflows/incremental-topology.yml) runs the newer generated scenarios, installed benchmarks and regression suites on changes to the kit, audit scripts, installer or workflow on this branch only. The RC4 rollout workflow remains unchanged.
