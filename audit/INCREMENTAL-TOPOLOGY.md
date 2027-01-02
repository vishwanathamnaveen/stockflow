# Incremental graph refresh on Windows and macOS

This branch contains an experiment for the kit maintainers. RC4's installed refresh command, graph provider, search, release gates and version are unchanged. Windows and macOS are the primary release platforms for this work. Linux is a secondary regression check.

[Experiment branch](https://github.com/vishwanathamnaveen/stockflow/tree/codex/incremental-topology-win-mac) · [RC4 base](https://github.com/vishwanathamnaveen/stockflow/commit/fdb5d52f84e82bb701070ca403bfe3389119fff5) · [Native run](https://github.com/vishwanathamnaveen/stockflow/actions/runs/53259578474) · [Trial source](topology_trial.py)

## What the experiment established

A generated 120-file checkout has a four-file call chain. The edit switches a call in one file without changing its size or modification time and adds a function in the second file. The experiment then reverses both edits. In each direction, it selects four files from the prior graph, parses two and reuses two cached neighboring files. It skips Graphify on an unchanged checkout.

The candidate replaces nodes and outgoing edges owned by the two edited files in memory. It never invokes the Graphify update command. The trial compares the entire fixture against a warm all-file extraction and a separate all-file extraction that bypasses all cached parses. Both directions matched node IDs, labels, source files, source locations and directed relationship sets including relation and source location. The forward graph had 242 nodes and 133 edges. Reversal restored 241 nodes and 131 edges. The comparison also rejected an intentionally removed link.

### Measured on 2 January 2027

GitHub Actions tested [6e90ee6](https://github.com/vishwanathamnaveen/stockflow/commit/6e90ee6e7ddaa8e6a66059e84afd766387a4ad24) using Python 3.12 and Graphify 0.9.130. Each row is one observation in milliseconds.

| Runner | Change | Warm all files | Scoped | Uncached all files | Scoped time reduction vs warm | Graph match |
|---|---|---:|---:|---:|---:|---|
| [Windows x64](https://github.com/vishwanathamnaveen/stockflow/actions/runs/53259578474/job/164935265572) | Edit | 265.21 | 28.98 | 450.56 | 89.1% | Pass |
| Windows x64 | Revert | 269.74 | 27.94 | 393.15 | 89.6% | Pass |
| [macOS 15 arm64](https://github.com/vishwanathamnaveen/stockflow/actions/runs/53259578474/job/164935265954) | Edit | 102.88 | 13.08 | 152.66 | 87.3% | Pass |
| macOS 15 arm64 | Revert | 118.21 | 12.96 | 270.05 | 89.0% | Pass |

Scoped time includes content fingerprints, selection, extraction, graph normalization and the in-memory merge. The warm comparison supplies all paths and forces a fresh parse of the same two edited files. It runs second in the same process. Uncached extraction reparses all 120 files. These measurements exclude installation, persistent writes, community analysis, enrichment, semantic indexing, report generation and release verification. They cannot predict the duration of a full DolphinScheduler refresh. The earlier 89.4% figure described the share of one Linux graph run spent in the global command.

The fixture contains Python source, CRLF line endings and a workspace path containing spaces and Unicode. The selection algorithm has no repository or language rules. The trial explicitly declines file additions, deletions and case-only renames. It does not implement automatic recovery, general symbol resolution or a production storage format. An unchanged caller might need a new target after an edit. The prior DolphinScheduler trial matched all 232 outgoing relationships from the edited files, while links in other files differed. Matching the edited files alone cannot authorize publication.

## Work in priority order

Complete P0 on Windows and macOS independently before changing the default refresh command. The entries below extend existing RC4 behavior.

| Priority | Work | Evidence required to close |
|---|---|---|
| P0-1 | Identify changed paths and preserve evidence for each file. Extend the existing source fingerprints and aggregate receipt with file ownership, symbol definitions, references, parser versions and resolution inputs. | No-op parses zero files. Same-size edits, uncommitted changes, additions, deletions, renames, ignore rules and dependency changes are classified correctly. Missing or damaged records trigger recovery. |
| P0-2 | Reuse Graphify's parser cache and extract only affected files. Promote the trial's selection logic behind an opt-in path. | Record paths selected, parsed, reused, skipped and failed. Preserve the original source root and IDs. Report missing parser coverage and retry on relevant changes. No mandatory extra service or language-specific rules in the kit. |
| P0-3 | Recheck affected dependencies in both directions. Store incoming, outgoing, ambiguous and previously unresolved references. Expand the scope when a definition, import or shared contract changes. | Forward and reverse edits, duplicate names, new definitions, deleted symbols and changed contracts agree with a clean build across all services. The comparison must detect missing and extra edges, relocated symbols and stale callers. |
| P0-4 | Publish graph changes atomically and recover safely. Use the existing writer lock and freshness checks. Stage changes separately, verify generation and source identity, and commit one consistent snapshot. | An interrupted write, concurrent edit, locked file or corrupt cache preserves the last valid snapshot. Unsafe scope expands or requests a validated rebuild. A failed or incomplete refresh never passes strict checks. |
| P0-5 | Separate required topology from optional reporting. Defer clustering, viewers and reports only when their consumers do not need them. Reuse current enrichment and semantic indexing. | Analysis exposes outstanding work. Cross-service queries, exports, review and release checks require current evidence. Shared-root repositories remain safe. Avoid a second full update triggered by an agent's next check. |
| P0-6 | Qualify the full workflow on both native platforms. Compare the candidate to RC4 using the same checkout and machine. | Run the five DolphinScheduler stories forward and backward, no-op, two-file, multi-service, import, policy, interruption and recovery cases. Verify the full graph, retrieval and governance gates. Publish native results separately, including failures and fallback rates. |
| P1-1 | Reduce remaining cold setup and index costs after correctness is established. | Profile scan, extraction, enrichment, clustering, embedding, output and lock wait individually. Reuse already verified optimizations. |
| P1-2 | Run Linux compatibility and broaden fixture coverage. | Repeat the same parity checks on Linux and add mixed-language and larger repository cases. Report platform differences separately. |
| P1-3 | Prepare team rollout and rollback instructions. | Update the release testing guide, workbook and operating instructions only after native qualification. Preserve the existing refresh path as a recovery option. |

## Native qualification

- **Windows** — Exercise NTFS with and without reliable change records, equal-size edits with restored timestamps, case-only renames, CRLF, long paths, spaces, Unicode, file sharing violations and interrupted replacement.
- **macOS** — Exercise Apple silicon, APFS case-sensitive and case-insensitive volumes, Unicode normalization, symlink boundaries, spaces, permission failures and interrupted replacement. Record any untested configurations explicitly.
- **Timing** — Alternate RC4 and candidate runs on the same host with matching cache state, provider, BGE model and worker settings. Run at least five matched repetitions per scenario. Report median, maximum, wall time by stage, parsed files, embedding reuse, lock waiting, retries and fallback causes. Keep cold builds separate. Initial investigation targets are under five seconds for no change and under 30 seconds for a warm two-file analysis. Both targets await native application measurements.
- **Decision** — Require no unexplained differences in nodes, source locations, directed links or affected tests. Verify the full installed workflow and review approvals. A faster but incomplete graph fails qualification.

## Reproduce the isolated trial

Use Python 3.12 in a disposable environment from the repository root.

```sh
python -m pip install --only-binary=:all: -c kit/scaffold/constraints-context.txt "graphifyy[sql]"
python audit/topology_trial.py
```

Inspect the final `TOPOLOGY_RESULTS` record. The experiment uses a temporary checkout and does not read application code. The [experimental workflow](../.github/workflows/incremental-topology.yml) runs on changes to its script, dependency constraints or workflow on this branch only. The RC4 rollout workflow remains unchanged.
