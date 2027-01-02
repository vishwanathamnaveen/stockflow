# Incremental graph refresh on Windows and macOS

**Decision, 2 January 2027.** Keep the feature opt-in. Use the normal refresh when the next step needs the complete cross-service graph. During a sequence of small edits, local analysis can postpone one expensive aggregate build until the end. One edit followed immediately by synchronization pays for both operations.

[Experiment branch](https://github.com/vishwanathamnaveen/stockflow/tree/codex/incremental-topology-win-mac) · [RC4 base](https://github.com/vishwanathamnaveen/stockflow/commit/fdb5d52f84e82bb701070ca403bfe3389119fff5) · [Testing guide](../P0-CHANGES-AND-TESTING.txt) · [Tested code](https://github.com/vishwanathamnaveen/stockflow/commit/1d632962786330551e833a9aa19ee8d964b273d5) · [Native results](https://github.com/vishwanathamnaveen/stockflow/actions/runs/53282173462)

## P0-3 follow-up at 1d63296

Graphify previously merged symbols before the kit knew which files contributed them. All ten local refreshes then had to resolve the entire checkout. Capturing those file identities first let all ten refreshes limit resolution to a smaller batch.

### How ownership survives a merge

| Step | Change and reason |
|---|---|
| Capture raw symbols | [Extraction](../kit/tools/context/topology_cache.py) observes each per-file result before the provider combines them, including native cache hits, supplemental results and fresh parses. It leaves the provider's global functions and cached objects untouched. |
| Track contributors | [Ownership](../kit/tools/context/topology_ownership.py) connects the original placeholder ID and emitting path to the surviving node. A resolver can rename a placeholder, redirect a call or fold several placeholders into one node. A missing source path on the final node alone no longer requires a full pass. |
| Find changed bindings | [The existing SQLite reference index](../kit/tools/context/topology_references.py) now records raw identities, uses, calls, contributors and surviving emitters for the same graph generation. When a single holder gains or loses a peer, unchanged files may also need new node IDs. |
| Resolve a limited batch | [Refresh](../kit/tools/context/topology.py) passes relevant definitions, import targets and competing holders to Graphify. Some resolvers require actual per-file facts, even when the previous graph is available. The kit keeps filenames distinct even when a matching file is outside the batch. |
| Publish a checked change | [SQLite publication](../kit/tools/context/topology_store.py) distinguishes files allowed to change from dependencies supplied for context. It verifies external placeholder transitions and retains shared symbols while another file supplies them. The kit widens resolution if evidence is missing, ownership conflicts or a reversal cannot be verified. |

**Upgrade cost.** The first opt-in refresh rebuilds the earlier cache once. The command, model and approval gates are unchanged. There are no repository or language rules in the runtime selection logic. The generated tests use examples from different languages.

### How to read a refresh

Read `refreshed.topology` in `var/context/snapshot.json`. Check `mode`, `delta`, `repository_resolution` and any `scope_fallback` first. For an ownership-aware update, `selected` counts files whose graph facts can be replaced, including removals. `support_files` counts read-only paths in the resolving batch. `ownership_files` counts observations in the most recent pass.

The preliminary pass warms changed sources. The final pass can reuse those results. Adding `requested` across passes can count a path twice. `parsed` measures per-file extraction work after cache reuse. Provider resolution can still open or process other inputs. Inventory checks, reading the cached graph, validating receipts and deferred aggregate synchronization have separate costs. The experiment runs no forced aggregate update on the scoped path.

### Five local DolphinScheduler replays at 1d63296

All five edits and five reversals matched the independent uncached reference graphs. The previous build resolved the whole checkout 10/10 times. This build used scoped resolution and delta publication 10/10 times. It preserved the 25 known parser gaps. Agreement with Graphify covers what the available parsers can extract.

The table compares the earlier run on `06ad069` (same runtime as `1ed2e68`) with `1d63296`. The resolution column counts paths in the final edit batch. The next column separates paths eligible for replacement from those used only for context.

| Case | Edit parses on both builds | Resolution paths | Selected + support | Edit (s) | Undo (s) |
|---|---:|---:|---:|---:|---:|
| 1 | 2 | 3587 → 225 | 5 + 220 | 59.079 → 33.108 | 63.438 → 29.864 |
| 2 | 2 | 3587 → 21 | 2 + 19 | 60.131 → 29.336 | 59.799 → 30.325 |
| 3 | 8 | 3588 → 615 | 46 + 569 | 61.154 → 36.031 | 73.952 → 37.632 |
| 4 | 2 | 3588 → 509 | 39 + 470 | 68.174 → 32.914 | 75.002 → 32.689 |
| 5 | 24 | 3593 → 798 | 38 + 760 | 70.272 → 41.506 | 70.072 → 42.364 |
| **Median** | **2** | **3588 → 509** | — | **61.154 → 33.108** | **70.072 → 32.689** |

Median edit time fell 45.9% and the median resolution batch shrank 85.8%. The previous parser optimization still accounts for the drop from 619 parses to two on a two-file edit. This change reduced the work after parsing. Undo batches contained 217, 19, 584, 483 and 805 paths respectively. Undo parse counts stayed at 2, 2, 7, 1 and 34.

Only one of the three two-file edits finished within 30 seconds. Two missed by 3.108 and 2.914 seconds. Across all five edits, median provider extraction and resolution fell from 34.694 to 10.651 seconds. The median inventory scan took 7.548 seconds, finding import partners took 3.487 seconds and publication took 5.360 seconds. Stage medians come from different runs and do not add up to a single edit time.

Each observation timed just the topology engine with `materialize=False` on a shared Linux host. Each story started from the same warmed state on the full checkout at `2422397`. After timing we reloaded the persisted generation and compared file records, node identities, labels, source locations, directed links, relation types and multiplicities against saved uncached results for the same revisions. Zero records were missing or extra. Patches and raw results stayed local. These are single observations from separate runs. They exclude other service graphs, semantic indexing, deferred aggregate synchronization and application tests.

### Generated checks on Windows and macOS at 1d63296

[Windows graph checks](https://github.com/vishwanathamnaveen/stockflow/actions/runs/53282173462/job/165007165168) and [macOS graph checks](https://github.com/vishwanathamnaveen/stockflow/actions/runs/53282173462/job/165012373562) each passed 14/14 comparisons against a clean extraction on a generated 122-file checkout. The [scenarios](topology_scenarios.py) cover initialization, reuse, six edits and their reversals. In the new shared-name case, adding a second use changes the identity of an untouched symbol. Both directions used scoped resolution and delta publication. GitHub cancelled the initial macOS graph job before it ran any steps. The retry passed on the same commit.

Each OS passed 773 source tests, the same 773 installed tests, 54 audit tests and all three Node suites. Local Linux checks also passed those suites, the 14 generated comparisons and 17 field tests.

The [installed benchmark](test_topology_install.py) used five alternating pairs on each hosted OS. Both versions used the same warm CPU session with BAAI/bge-small-en-v1.5, Graphify 0.9.130 and FAISS 1.15.1. This control edits two files in one service out of 500 files across two services. Both versions already resolve just two inputs here. Use the private replay table above for changes involving shared symbols.

| Runner | Median edit (s) | Median topology stage (s) | Median no change (s) | Median edit + synchronization (s) |
|---|---:|---:|---:|---:|
| [Windows](https://github.com/vishwanathamnaveen/stockflow/actions/runs/53282173462/job/165007165541) | 6.186 → 6.174 | 1.437 → 1.422 | 0.776 → 0.772 | 12.326 → 12.318 |
| [macOS](https://github.com/vishwanathamnaveen/stockflow/actions/runs/53282173462/job/165007165651) | 5.246 → 5.090 | 0.586 → 0.585 | 0.459 → 0.475 | 8.749 → 8.901 |

Values compare `1ed2e68` with `1d63296`. The topology stage is included in edit time. The last column takes the median of paired sums. The newer edit was faster in three of five pairs on each OS. With synchronization included, the macOS median increased by 0.152 seconds. These controls show no consistent end-to-end speedup.

Each edit parsed two files, embedded two documents and reused 500. Every pair matched all 502 vectors exactly. Two hybrid queries returned the same ordered top three results on the first pair per OS. Both sessions served all ten encoding requests. The hosted runners received only generated cases.

### Repeat the ownership checks

Use Python 3.12, the locked dependencies, the cached kit model and a separate checkout of [1ed2e68](https://github.com/vishwanathamnaveen/stockflow/commit/1ed2e68fa8d4855a93583cc498ce4e564b3fc706) for `PATH_TO_PREVIOUS`. The [workflow](../.github/workflows/incremental-topology.yml) and [matrix driver](full_matrix.py) set up the generated runs.

```sh
python -m pytest -q kit/reference-tests -k topology
python audit/topology_scenarios.py
python kit/tools/context/semantic_index.py session -- python audit/test_topology_install.py --scale --pairs 5 --release PATH_TO_PREVIOUS --previous-local
```

Run `python audit/qualify_topology.py LOCAL_CHECKOUT PRIVATE_RESULTS_DIRECTORY` only on the local benchmark machine with the private patches. Omit `--slice-graph` so every comparison covers the full checkout. Check both directions for equality, scoped publication and the size of the final resolution batch. For these ownership-aware runs, `incremental.counts.ownership_files` gives the batch size. The harness sums `requested` across all passes. The standard replay materializes the graph in its wall time. Use `incremental.counts.seconds` to isolate the interval before optional materialization. For the local edit table above we called the engine with the installed configuration and loaded the complete graph afterward.

## Historical results for the six optimisations at 06ad069

[Code changes](https://github.com/vishwanathamnaveen/stockflow/compare/e5e9af1...06ad069) · [Native matrix](https://github.com/vishwanathamnaveen/stockflow/actions/runs/53275948591)

The new logic lives inside the existing opt-in refresh. There is no new server, index service or application configuration. The first local run after upgrading rebuilds any earlier cache in the new format. Keep this cache private in the application checkout.

| Priority | Implementation | Verification |
|---|---|---|
| P0-1 | [Compare definitions and relationships](../kit/tools/context/topology.py) after extraction. A comment change can stay local when the symbol bindings are stable. | A comment-only edit and a real call replacing an identical word sequence must both match clean output. |
| P0-2 | [Index definition names and source mentions](../kit/tools/context/topology_references.py) in local SQLite. Names without an existing edge can still identify possible callers. | Tests cover ambiguous references, missing definitions, stale generations, corrupt indexes and deletion. Text matches are only candidates. Graphify determines the actual links. |
| P0-3 | Expand from changes to importers, affected callers and new bindings. Include the previous graph as read-only context when needed. | Check renamed exports, unchanged consumers, both directions of reciprocal calls, deletes, case renames and reversals. Fall back when ownership is unclear, evidence is unavailable or expansion does not settle. |
| P0-4 | [Retain eligible pre-resolution facts](../kit/tools/context/topology_cache.py) only when the provider skipped its own cache. Check the source, policy, provider and dependency fingerprints. | Replay a mixed corpus and check actual parser calls. Changing a dependency must invalidate its facts. An incompatible provider can use its ordinary extraction path. |
| P0-5 | Remember a missing parser dependency while the same module remains unavailable. Preserve coverage gaps and retry after relevant changes. | A missing grammar stays visible. Transient exceptions and I/O errors are retried. |
| P0-6 | [Read the affected SQLite rows and patch their records](../kit/tools/context/topology_store.py) within one transaction. The installed path can return counts without materializing the graph. | Exercise missing endpoints, duplicate edges, stale generations, rollback, corruption and an edit that forbids a whole-graph read. Integrity checks still read the database bytes. |

### Read the measurements

Start with [the installed commands](#try-the-installed-kit). For an edited refresh inspect `refreshed.topology` in `var/context/snapshot.json`. The provider's initial “to extract” message gives its queue size before supplemental reuse.

- `changed` counts changed inputs. `requested` counts the paths submitted for resolution in each pass. One path can occur in more than one pass.
- `provider_queued` is the count after the native cache lookup. `facts_reused` and `failures_reused` count supplemental hits. `parsed` reports the remaining work. A cached failure supplies no symbols.
- `delta` records whether publication used the local patch path. `repository_resolution` indicates a pass over all live source paths. Read `scope_fallback` when available. Neither local publication nor a small parse count implies that the aggregate report is ready.

Inventory and integrity checks take time on every edit. Qualification also compares the full graph, and ordinary synchronization is timed separately. Full graph resolution can still run over cached facts. A smaller parse count therefore does not guarantee a proportionate reduction in time.

### Five private DolphinScheduler replays

All five edits and all five reversals matched independent uncached graphs on the full local Linux checkout at `2422397`. We restored the same warmed baseline per story. After each refresh we reloaded the committed snapshot and compared the file inventory, node IDs, labels, source paths and locations, directed links, relation types and multiplicities. We found zero missing or extra records. Application patches and raw logs stayed local.

**At 06ad069 resolution spanned the checkout in all ten cases.** The base graph has 669 code nodes without an owning file or an external marker. Of these, 366 have links associated with more than one file. All five edits touch such nodes. An early narrow trial added five spurious nodes, lost 15 links and added seven spurious links in one case. That revision therefore resolved the full inventory using reusable facts. See the P0-3 follow-up above for the newer behavior.

| Case | Changed inputs | Edit parses | Undo parses | Edit paths submitted | Edit (s) | Undo (s) |
|---|---:|---:|---:|---:|---:|---:|
| 1 | 2 | 619 → 2 | 619 → 2 | 3587 | 94.375 → 59.079 | 72.034 → 63.438 |
| 2 | 2 | 619 → 2 | 619 → 2 | 3587 | 72.324 → 60.131 | 73.673 → 59.799 |
| 3 | 8 | 625 → 8 | 624 → 7 | 3588 | 77.068 → 61.154 | 75.952 → 73.952 |
| 4 | 2 | 619 → 2 | 618 → 1 | 3588 | 73.989 → 68.174 | 83.659 → 75.002 |
| 5 | 24 | 641 → 24 | 651 → 34 | 3593 | 92.599 → 70.272 | 97.535 → 70.072 |
| **Median** | **2** | **619 → 2** | **619 → 2** | **3588** | **77.068 → 61.154** | **75.952 → 70.072** |

Across the five edits, parser work fell from 3,123 to 38 inputs (98.8%). Median topology time fell 20.6%. All three two-file edits still exceeded 30 seconds for topology alone on this host. The old two-file queue of 619 included 592 unchanged inputs outside the provider cache and 25 inputs with an unavailable parser dependency. Those 25 inputs still have reported gaps. Deleted paths need no new parse. A reversal can invalidate additional importers. Two paths in the third patch were outside the code inventory.

The first value in each pair comes from the historical local run at `fb496b2`, whose code is identical to `e5e9af1`. Each value is one observation on a shared machine. The new run timed the engine in the installed configuration with `materialize=False` and verified the complete persisted graph separately. For comparison, the internal median edit interval, measured before optional materialization on both builds, was 76.815 → 60.674 seconds. Median provider extraction and resolution was 50.630 → 34.694 seconds. Neither interval includes the other service graphs, semantic indexing, reporting or application tests. These observations alone cannot predict end-to-end latency.

### Windows and macOS on generated repositories

Both hosted runners passed 12/12 [graph checks](topology_scenarios.py) on a 120-file fixture. The bootstrap matched clean extraction, the unchanged check skipped extraction and all five edits and five reversals used scoped resolution with delta publication. At most 7 paths were requested per edit or reversal. The kit identified possible callers and Graphify resolved the links.

[Installed tests](test_topology_install.py) alternated five pairs of warmed checkouts on each OS. The table shows medians in seconds from `e5e9af1` to `06ad069`. Both arms used the same cached CPU session with BAAI/bge-small-en-v1.5, Graphify 0.9.130 and FAISS 1.15.1. Each edit touched two of 500 files in one of two services. The topology stage is part of edit time. The last column sums each edit and its later ordinary synchronization before taking the median. Startup and test setup are excluded.

| Runner | Edit (s) | Faster edits | Topology (s) | Unchanged (s) | Edit plus sync (s) |
|---|---:|---:|---:|---:|---:|
| [Windows](https://github.com/vishwanathamnaveen/stockflow/actions/runs/53275948591/job/164987283862) | 5.591 → 5.219 | 5/5 | 1.500 → 1.219 | 0.650 → 0.654 | 10.975 → 10.470 |
| [macOS](https://github.com/vishwanathamnaveen/stockflow/actions/runs/53275948591/job/164987283780) | 5.606 → 4.980 | 5/5 | 0.970 → 0.633 | 0.487 → 0.432 | 8.923 → 8.449 |

Each timed edit parsed two files, embedded two documents and reused 500. Each session handled ten requests with zero declines. Median edit time fell 6.7% on Windows and 11.2% on macOS. With synchronization included, the reductions were 4.6% and 5.3% respectively. In every pair all 502 document vectors matched exactly. The two hybrid probes also returned the same ordered top three identifiers on the first pair per platform. These checks measure consistency on generated inputs. They cannot establish real-world recall, agent token savings or performance on a 119-target application.

The separate [SQLite test](topology_store_trial.py) used five alternating pairs with one changed file among 1,000 files, 10,000 nodes and 40,000 directed links. It includes integrity checks, with a complete graph comparison after timing. Total medians are computed from each pair of read and publish operations. Only eligible scoped updates use this path.

| Runner | Read (ms) | Publish (ms) | Total (ms) | Total reduction |
|---|---:|---:|---:|---:|
| Windows | 416.74 → 38.71 | 323.56 → 166.04 | 728.71 → 204.72 | 71.9% |
| macOS | 350.05 → 30.65 | 166.84 → 42.12 | 509.22 → 78.00 | 84.7% |

Each hosted OS passed 743 source tests, the same 743 after installation, 54 audit tests and three Node suites. Linux passed these checks plus 17 field tests locally. Its 76 focused topology tests are part of the 743. Local comparisons triggered Graphify warnings about switching cache roots between the persistent and independent clean checkouts.

### Reproduce the new comparison

Use Python 3.12 with the locked dependencies and the cached kit model. Substitute a separate checkout or unpacked archive of `e5e9af1` for `PATH_TO_PREVIOUS`. For repeatable timing use the [native workflow](../.github/workflows/incremental-topology.yml) and [benchmark environment](full_matrix.py). The generated checks can run on hosted runners.

```sh
python -m pytest -q kit/reference-tests -k topology
python audit/topology_scenarios.py
python audit/topology_store_trial.py PATH_TO_PREVIOUS
python kit/tools/context/semantic_index.py session -- python audit/test_topology_install.py --scale --pairs 5 --release PATH_TO_PREVIOUS --previous-local
```

For the private replay, run `python audit/qualify_topology.py LOCAL_CHECKOUT PRIVATE_RESULTS_DIRECTORY` locally. Do not pass `--slice-graph` when qualifying the whole checkout. Compare the graph counts, missing and extra records, mode, pass sizes and wall times in each direction. The standard replay includes full snapshot materialization in its wall time. Compare `incremental.counts.seconds` for the interval before optional materialization. The installed refresh reads counts and skips full materialization.

## Try the installed kit

Install this branch in a disposable checkout using the usual locked toolchain. Record the source Git commit since the version stays at RC4. Use Python 3.12 and the configured embedding model. Initialize the complete graphs and the local analysis cache before timing edits.

```sh
python tools/context/refresh.py --stale
python tools/context/refresh.py --stale --incremental-topology
```

For a series of small edits, you can share one offline CPU encoder. With the installed kit environment active and the configured model already cached, start **one** trusted local shell. Choose the command for your operating system.

Windows PowerShell

```powershell
python tools/context/semantic_index.py session -- powershell.exe -NoLogo -NoProfile
```

macOS

```sh
python tools/context/semantic_index.py session -- /bin/zsh -f
```

Wait for `ENCODER_SESSION_READY`. The startup cost is paid once per shell. Descendants inherit offline model settings and access to the encoder. Use only trusted commands in this shell. Without a verified offline model or local transport, the launcher prints a warning and continues with ordinary builds. Launching a separate session for every edit loses the startup benefit.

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

If you started a session, type `exit` to end it and check `ENCODER_SESSION_RESULTS` for the number of requests served and declined. A request counts one batch, regardless of the document count. The model and local endpoint close with the launcher.

For release, use the existing `--stale --tests` and `--check --strict` process and all normal approval gates. The opt-in option cannot be combined with task selection, test execution or strict validation. On interruption, wait for the writer to finish or follow normal lock recovery. Run the ordinary commands to recover. Never remove a live lock, overwrite a receipt or clear the pending marker manually. Stop using the option to return to normal operation.

## Original experimental design before these six changes

| Priority | Code and behavior | Limit |
|---|---|---|
| P0-1 | [Topology store](../kit/tools/context/topology_store.py) persists file identities, owners, symbols, edges and a generation in checkout-local SQLite. Only changed rows are rewritten. | Snapshot validation reads the preceding generation. A filesystem without a reliable change indicator requires content checks. |
| P0-2 | [Extractor](../kit/tools/context/topology.py) calls the installed Graphify parser with a stable project root. Stable edits can parse only changed files and reuse neighboring parses. | Every changed leaf service still gets validated extraction and enrichment. The optimization targets the separate aggregate. A no-op reuses the local snapshot. |
| P0-3 | Reverse callers and direct dependencies define the candidate scope. Changed identifiers, uncertain boundaries, new or removed paths trigger wider resolution. Fresh imports and newly resolvable calls can affect unchanged files. | Repository-wide resolution may still process thousands of files. There is no guarantee that a two-file edit schedules only two parses. The store retains relationships emitted by the provider. Missing relationships cannot be inferred with certainty. |
| P0-4 | [Analysis receipts](../kit/tools/context/topology_analysis.py) bind the local database to graph outputs and the provider. The writer verifies input stability before SQLite commit. Prior-generation checks, integrity validation, rollback and quarantine protect the last valid data. | Atomicity applies to the database. A marker makes interrupted multi-file updates visible until repair. A local bootstrap preserves a verified, unchanged full suite snapshot. |
| P0-5 | [Refresh](../kit/tools/context/refresh.py) and [graph builder](../kit/scripts/graphify_all.py) refresh affected service graphs and semantic evidence. They defer the separate aggregate, its clustering and reports. [Workflow](../kit/tools/context/workflow.py) protects dispatch and phase changes. | Shared roots, missing baselines and unsafe changes use synchronization. No global forced update runs on the eligible fast path. The normal recovery path may rebuild. |
| P0-6 | [Native workflow](../.github/workflows/incremental-topology.yml) tests generated sources on Windows and macOS. The [private replay](qualify_topology.py) compares actual changes locally. | Native runs use generated inputs only. Native DolphinScheduler wall time, cold builds, agent token savings and the full filesystem matrix remain unqualified. |

## Three performance changes at fb496b2

1. **Dependency resolution.** [Topology extraction](../kit/tools/context/topology.py) keeps the provider's binding metadata in the local snapshot. When files appear, move or disappear, it asks the installed provider for affected importers, including callers of deleted targets. It invalidates those parses and changed live inputs. The full inventory remains available to resolve new bindings. Missing or incompatible provider hooks cause a conservative reparse. The snapshot format change requires a one-time rebuild of the local cache.
2. **Topology maintenance.** [SQLite storage](../kit/tools/context/topology_store.py) reuses verified stamps for unchanged scalar facts from the same generation. Nested or ambiguous rows take the full serialization path. Integrity checks, duplicate edges, source validation and transaction rollback still apply. Provider discovery also skips reading unrelated package metadata where possible. [Refresh](../kit/tools/context/refresh.py) can skip a redundant semantic build when only the initial local snapshot or the aggregate is due and the semantic index verifies as fresh.
3. **Repeated model loading.** The [encoder session](../kit/tools/context/embedding_session.py) reuses the existing encoder and batching code through an authenticated local pipe or socket. It handles at most 32 changed documents in one bounded CPU batch. Full builds, other devices, pending checkpoints, incompatible model identities and oversized requests use the existing build path. It does not accelerate the initial full embedding pass.

## Historical native results for fb496b2

[All four jobs passed](https://github.com/vishwanathamnaveen/stockflow/actions/runs/53269109242). The [Windows x64](https://github.com/vishwanathamnaveen/stockflow/actions/runs/53269109242/job/164965342140) and [macOS 15 arm64](https://github.com/vishwanathamnaveen/stockflow/actions/runs/53269109242/job/164965341979) jobs compared [22ea128](https://github.com/vishwanathamnaveen/stockflow/commit/22ea12881f9f3219c1fc8a2c831dc9189d6f1254) with [fb496b2](https://github.com/vishwanathamnaveen/stockflow/commit/fb496b211a91958e15a630777b495e32f815eb2f). Both revisions ran the installed incremental mode with Graphify 0.9.130, FAISS 1.15.1 and BAAI/bge-small-en-v1.5 on CPU. The new revision shared one encoder session. The previous revision loaded its encoder for each edit.

The [installed benchmark](test_topology_install.py) alternated the order of five pairs, restoring separate warmed checkouts at the same path. Each run changed two of 500 generated files in one of two services. Times below are medians in seconds. Each cell shows **previous → current**. The last column sums the edit and subsequent aggregate synchronization within each observation before taking the median.

| Platform | Two-file edit | No change | Later sync | Edit plus sync |
|---|---:|---:|---:|---:|
| Windows | 12.671 → 6.030 | 0.673 → 0.645 | 6.073 → 5.943 | 18.746 → 12.006 |
| macOS | 14.248 → 7.067 | 0.615 → 0.549 | 4.740 → 4.711 | 19.797 → 11.854 |

All five warm edits were faster on each OS. The median fell 52.4% on Windows and 50.4% on macOS. These figures exclude one-time session startup. For the totals below, we added the measured session load once to the sum of the five new runs. Each run started from the same warm state. The totals exclude setup, cache initialization, restoring the checkout, unchanged checks and test harness overhead.

| Platform | Session load (s) | Five edits (s) | Saved | Five edits with five syncs (s) | Saved |
|---|---:|---:|---:|---:|---:|
| Windows | 5.594 | 63.993 → 35.824 | 44.0% | 94.334 → 66.124 | 29.9% |
| macOS | 7.761 | 71.954 → 41.847 | 41.8% | 95.736 → 65.256 | 31.8% |

Most of the improvement came from the semantic stage. The component medians below are independent and omit other subprocess and verification costs. The affected service graph step got slightly slower on Windows.

| Platform | Service graph extraction and enrichment (s) | Local topology (s) | Semantic index (s) |
|---|---:|---:|---:|
| Windows | 1.875 → 2.016 | 1.782 → 1.672 | 7.140 → 0.531 |
| macOS | 2.110 → 1.877 | 1.363 → 1.153 | 9.001 → 2.619 |

Each arm parsed two files, re-embedded two documents and reused 500. All 502 vectors matched by document ID in every pair on both systems, with a maximum absolute difference of zero. Both hybrid queries returned the same ordered top three IDs in the first pair on each platform. Each session served five requests and declined zero. These checks cover the generated corpus only. They do not establish retrieval recall or agent token savings.

The [storage trial](topology_store_trial.py) ran five alternating pairs against the same 1,000-file, 10,000-node, 40,000-link snapshot. Reads include integrity verification. The new reader spends more time preparing reusable stamps. The lower publication cost reduced the median total on both hosted systems.

| Platform | Read (ms) | Publish (ms) | Read plus publish (ms) | Total saved |
|---|---:|---:|---:|---:|
| Windows | 431.38 → 434.23 | 523.81 → 278.89 | 970.56 → 736.22 | 24.1% |
| macOS | 407.01 → 464.36 | 551.91 → 217.41 | 933.51 → 678.67 | 27.3% |

On the secondary Linux host the same store trial was sensitive to load. While other runs were active, the median total rose from 2,408.52 to 2,556.48 ms. After the replay ended it fell from 1,850.33 to 1,642.76 ms. Keep both the verification and the publication time in workstation measurements.

Each native runner passed 699 source tests, the same 699 tests after installation, 54 audit tests and three Node suites. Separate [Windows](https://github.com/vishwanathamnaveen/stockflow/actions/runs/53269109242/job/164965342215) and [macOS](https://github.com/vishwanathamnaveen/stockflow/actions/runs/53269109242/job/164965342259) jobs passed 12/12 generated graph checks each, including additions, deletions, case-only renames and reversals. Their 500-file timing control used a substitute encoder and compared ordinary with local refresh on the same new installation. The difference was small on both systems (7.309 → 7.252 s on Windows and 4.601 → 4.539 s on macOS).

### Repeat the historical comparison at fb496b2

Use the locked environment and cached kit model. Set `OMP_NUM_THREADS`, `OPENBLAS_NUM_THREADS`, `MKL_NUM_THREADS` and `GRAPHIFY_MAX_WORKERS` to 1 and `PYTHONHASHSEED` to 0, as in [the native matrix](full_matrix.py). Replace `PATH_TO_PREVIOUS` with a separate source checkout or unpacked Git archive of `22ea128`. Run from the repository root at the historical revision `fb496b2`. With the current baseline both revisions share one encoder session.

```sh
python audit/topology_store_trial.py PATH_TO_PREVIOUS
python kit/tools/context/semantic_index.py session -- python audit/test_topology_install.py --scale --pairs 5 --release PATH_TO_PREVIOUS --previous-local
```

Check `STORE_TIMING`, `ENCODER_SESSION_READY`, `BGE_SEARCH_MATCH`, `INSTALLED_TIMING` and `ENCODER_SESSION_RESULTS`. Keep startup separate from each edit. The paired test requires a real encoder session and fails if it falls back.

## Five private stories on the full checkout at fb496b2

The Linux replay used the exact five patches locally on DolphinScheduler at `2422397`. Each started from the same baseline of 3,587 code inputs. Each edit was compared with an independent uncached graph, and its reversal with the clean base after checking that the source was restored. All ten comparisons matched. There were zero missing or extra file entries, nodes or directed links, including relation, location and multiplicity. Only generated application inputs went to the hosted jobs.

Times are single observations in seconds. Counts apply to the forward edit. “Forced” counts live paths explicitly sent for reparse. “Parsed” includes additional provider cache misses. Two paths in case 3 were outside the graph inventory.

| Case | Patch paths | Changed inputs | Forced | Parsed | Reused | Clean edit | Incremental edit | Incremental undo |
|---|---:|---:|---:|---:|---:|---:|---:|---:|
| 1 | 2 | 2 | 2 | 619 | 2,968 | 110.862 | 94.375 | 72.034 |
| 2 | 2 | 2 | 2 | 619 | 2,968 | 99.590 | 72.324 | 73.673 |
| 3 | 10 | 8 | 8 | 625 | 2,963 | 103.332 | 77.068 | 75.952 |
| 4 | 2 | 2 | 2 | 619 | 2,969 | 102.228 | 73.989 | 83.659 |
| 5 | 24 | 24 | 24 | 641 | 2,952 | 139.709 | 92.599 | 97.535 |

The median forward time was **77.068 s incremental versus 103.332 s clean**, a 25.4% reduction. All five incremental edits finished faster than their clean references. The candidate includes SQLite publication and verification. The clean reference does not write a persistent snapshot. This is a structural comparison on a shared host. The timing excludes leaf service refresh, the model, application tests, report generation and agent work.

In the earlier isolated run of case 4, the same two changed inputs triggered 3,143 parses. The new run scheduled **619 parses**, 80.3% fewer, and reused 2,969. The provider excluded 592 inputs from parse caching and 25 inputs lacked the optional HCL grammar. The latter gaps were present in both arms of every comparison. All ten directions still required repository-wide resolution. The largest reversal selected 16 additional importer paths and forced 34 live inputs in total. The importer checks can widen the work even when the patch is small.

### Local regression and consecutive edits

Linux passed 699 source tests, the same 699 installed tests, 54 audit tests, 17 field checks and three Node suites. Both 699-test runs emitted 37 warnings from the provider switching cache roots during independent reference comparisons. The local sandbox disallows the session socket, so the real shared BGE transport was verified on the hosted Windows and macOS runners.

A separate local installation check used the 500-file generated fixture and a substitute encoder. It applied five successive two-file edits without restoring the checkout between edits. Each refresh parsed two inputs, embedded two documents, reused 500 and kept the aggregate pending. Each unchanged repeat left the snapshot and database generation intact. Local analysis passed, while ordinary analysis returned 2 until a single final synchronization restored a fresh aggregate and reused all 502 documents. This check covers sequencing only.

## Historical measurements before fb496b2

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

## Reference runs and rollout checks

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
- Profile the remaining inventory and publication checks. Measure whether fewer read-only inputs can preserve the same graph on unseen changes. Track the 25 missing parser results separately.
- Verify restricted Windows file sharing and NTFS change-record availability. Test both case-sensitive and case-insensitive APFS and normalization variants. The hosted runs cover only the runner defaults. Measure contention independently.
- Keep production packaging and the RC4 release workbook separate from experimental evidence. Ordinary service ownership, product test coverage, approvals and release evidence remain required.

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
