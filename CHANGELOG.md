# Brownfield Starter Kit change history

**2.15.0 through 2.16.0-rc.4 · 1 January 2027**

Start with [RC4](#rc4) for the current fixes or [the upgrade guide](#upgrading) if a team already uses the kit. The [earlier milestones](#earlier-milestones) explain the retrieval and release changes. The [commit index](#commit-index) links each change to its full diff, including tests, configuration, documentation and audit evidence.

This history follows the Brownfield branch back to its original 2.15.0 commit. The repository's separate `main` history is outside this release. Each row explains the reason for the change. The [results workbook](audit/Brownfield-Test-Metrics.xlsx) records what was actually tested. Use the **RC4** worksheet for this release, **Pilot** for the initial RC4 baseline at `4699103` and the earlier sheets for the historical comparison.

## RC4

The kit and rollout workflow now use `codex/brownfield-pilot-rc4` and the installer writes `2.16.0-rc.4`. Use the commit ID to distinguish this release from the earlier RC4 pilot. A release test checks the installer version, team guides, workbook and workflow together.

The release addresses failures seen when the same kit runs on machines with different filesystems, shell conventions and character encodings. The fixes use the existing installer, test runner and model setup. They introduce no new application language requirement or graph service.

### Field findings K-01 through K-39

The comparison starts at `f077ac3`. Section 15 of the testing guide and the
**K register** worksheet map findings to tests and distinguish kit controls
from downstream application evidence.

| Findings | Problem and change | Regression coverage |
|---|---|---|
| 01, 02, 15, 29, 30 | A leaf edit repeated aggregate symbol work. Graph receipts now bind generated outputs, target inventory, extra provider inputs and scan policy. Reuse verified mappings while refreshing global topology. Report busy writers and retain unverified archives. | `test_graph_sync.py` |
| 03–05, 28, 35, 38 | Environment failures and installer files distorted verification and scoring. Use the configured runner, current suite evidence and a pre-edit snapshot. Keep help read-only, isolate other writers and limit signed deferrals to review. | `test_verification.py`, `test_episode_install.py` |
| 06–08, 13, 22, 23, 31 | Shared code, dormant settings and new files lacked a uniform path to approval. Validate typed proposals and ordered schema rollout against the original baseline. Bind reservations and checks to the exact reviewed scope. Separate stale inputs and ownership from genuine growth. | `test_scope_proposals.py`, `test_field_evidence.py` |
| 09–12, 14, 16–19, 37 | Ambiguous references, inferred targets and missing coverage obscured the work. Separate discovery from safety floors, distinguish edit and review roles, find constructor tests, check sensitive intent and require source-bound behavior evidence. Batch Git history and show discovery progress. | `test_field_evidence.py` |
| 20, 21, 24–27, 32–34, 36, 39 | Conflicting agent instructions and stale decisions could cause repeated work. One session records answers and independent verdicts. Show current approval evidence, preserve notes and line endings, page large packets, invalidate stale deltas and audit role contracts on each platform. | `test_field_workflow.py`, `test_field_evidence.py`, native rollout matrix |

A native two-target test also reproduced a stale dependency node when a
dependency edit was reversed. `graphify_all.py` now uses a staged extraction
for verified changes to provider inputs or ignore policy. It checks the
root, symbol loss, links and ownership before publishing. The round trip
restored the original 47 nodes and 64 links and preserved the unrelated leaf.

### Six RC4 follow-ups

| Area | Why it changed | Implementation and verification |
|---|---|---|
| P0-1 | A long refresh could lose its lock and a check could write to the index. | `common.py` holds an OS lock for the writer lifetime. `semantic_index.py` reserves map writes for builds. Contention, interrupted writes and recovery run in `test_refresh_ownership.py`. |
| P0-2 | A short service name could match part of a word. Uncertain graph paths crowded out stronger evidence. | `manifest.py` matches complete service IDs and honors explicit choices first. Briefs distinguish weak paths while retaining the complete impact record. See `test_manifest_routing.py`. |
| P0-3 | The previous rollout subset missed a real Windows line-ending failure. | The matrix runs source, installed, audit and Node suites. Both newline forms, redirected text, restricted links and native import order have regression tests. |
| P0-4 | Repeated scoring, enrichment and indexing read unchanged inputs. | Reuse parsed text, verified vectors and NTFS change records where supported. The graph worker budget now checks environment values and host memory. See `test_incremental_corpus.py` and `test_retrieval.py`. |
| P0-5 | Product questions and repeated instructions consumed builder time. | `workflow.py` checks pending intake before dispatch. Commands reuse confirmed evidence. Reviewers receive fresh contexts. See `test_dispatch_preflight.py`. |
| P0-6 | Byte estimates and overlapping call logs could misstate savings. | `benchmark.py compare` pairs private provider receipts and host timing. `audit/routing_trial.py` measures service selection separately. See section 14 of the testing guide. |

### Cold builds and native search

- The full rollout at `64b0005` exposed a Windows newline failure and an Apple silicon abort during search. The test changes in `89c0619` fixed Windows. Torch-first imports alone still left the Apple search failure. At `103d511`, both the semantic and knowledge searches use FAISS's single-query inner-product routine on Apple silicon. This avoids the failing parallel region and preserves every row, including the tie order. Setup now adds vectors and checks a real query. See `test_flat_search.py`.
- `enrich_graph.py` indexes service prefixes and events once per batch. Matching service and overall nodes reuse facts from the same parsed symbol. The cache holds at most 16,384 symbols and ends with the batch. Each graph keeps its own rationale, source identity and links. The CLI flushes progress while parsing, mapping and writing. See `test_batch_facts.py`.
- The measured CPU encoder spent more time with eight threads than four on a local tuning sample. `embedding_batches.py` caps the existing Torch pool at four during CPU builds unless configured otherwise, then restores it even on failure. Checkpoint progress reports completed and resumed windows. `semantic_index.py` also checks vector shape before reusing an intact index. The tests cover thread restoration, recovery, corrupt metadata and complete window coverage. No text, model, dimensionality or pooling policy changed.
- `audit/cold_trial.py` measures a repeatable sample in a temporary index. It reports separate corpus and encoding times and content digests. The P0 sheet distinguishes that sample from the Windows observations and from the complete Linux enrichment run.

### Installation and recovery

| Problem | Change | How to check |
|---|---|---|
| A redirected console could abort installation while printing a checkout name outside its code page. | The installer escapes characters that the console cannot print. File operations still use the original path. | Preview, install and restore in a Unicode path under a restricted output encoding. |
| Adding rules to an existing file could rewrite line endings or remove trailing blank lines. | The installer appends to the original bytes and follows the existing newline style in `.gitignore` and `CLAUDE.md`. | Compare original prefixes in CRLF and LF files, then check the restored hashes. |
| A mention of the kit heading in prose could trigger a replacement. A following client heading could disappear. | Only a standalone kit heading starts replacement. The next top-level or second-level heading ends it. | Upgrade a document containing both a literal mention and client sections. |
| Windows and POSIX could stamp different digests for the same files. | The installer sorts file components consistently before hashing. | Compare file order for mixed-case names under both path conventions. |
| An unfamiliar hook structure could crash the preview or merge. | The installer leaves those settings untouched and reports the manual step. | Review the installer output and compare the original settings byte for byte. |
| An upgrade drill could count an unrelated restore error as a successful conflict check. | The drill checks for the specific conflict message, preserves local customizations and verifies all original hashes after reconciliation. | Run all six upgrade cases from a full clone. |

**Code** · [install.py](install.py) · [upgrade drill](audit/upgrade_check.py) · [installer tests](audit/test_rollout.py) · [published revision tests](audit/test_upgrades.py)

### Model setup and test evidence

| Problem | Change | How to check |
|---|---|---|
| A quoted local model directory could be cut off at the first space or a comment character. | Setup reads quoted paths and Unicode text before optional YAML packages are available. | Try a path with spaces, a quoted `#` and non-ASCII characters. Check the selected model in diagnostics. |
| Child process output or a certificate path could be corrupted. | Captured Python output uses UTF-8. Setup preserves internal spaces in certificate paths and honors pip's command-specific settings. | Run the redirected output and pip configuration regression tests. |
| A Windows fallback environment could itself exceed the path limit. | Setup checks the fallback before installation and counts UTF-16 units, including supplementary characters. | Choose a short explicit `--venv` if setup flags the fallback. |
| A valid wheelhouse under an aliased parent directory could fail validation. A leading byte order mark could break license parsing. | Setup resolves the parent, reads UTF-8 license files with or without a byte order mark and still rejects linked bundle inputs. | Compare inventories through both paths and try a deliberately wrong digest in a disposable environment. |
| The test runner could pick up a sibling's reports when a folder contained brackets. | Only the configured report pattern is expanded. The service directory is literal. | Put different reports under `service [A]` and `service A`. Only the selected service should contribute evidence. |
| Rewriting a Windows launcher could also change slash characters in arguments. | The runner converts the executable path and leaves arguments intact, including quoted or tab-separated input. | Compare the executable and arguments before and after conversion. |
| Reports could miss a source because of Windows casing or macOS Unicode spelling. Ties could select a file arbitrarily. | Coverage matching normalizes comparison keys, preserves the source spelling and reports unresolved paths. | Inspect `meta.unmatched`. Check duplicate file names before relying on coverage. |

**Code** · [setup_toolchain.py](kit/scripts/setup_toolchain.py) · [run_tests.py](kit/scripts/run_tests.py) · [coverage_formats.py](kit/tools/context/coverage_formats.py) · [setup tests](kit/reference-tests/test_toolchain_portability.py) · [report and inventory tests](kit/reference-tests/test_release_controls.py)

### Release checks

Earlier releases used a POSIX shell loop for upgrades. RC4 runs the existing recovery drill through pytest on temporary detached worktrees. The six inputs are 2.15.0, incremental retrieval and RC1 through the initial RC4 baseline. This checks the same upgrade behavior on Windows, macOS and Linux without moving the source branches.

The [GitHub Actions workflow](.github/workflows/rc4-rollout.yml) runs on pushes to `codex/brownfield-pilot-rc4` only. A workbook-only results commit does not start a second run. The full source and installed suites, audit suite and Node scripts run on each platform. A skipped test blocks success. The runner verifies the locked toolchain and repeats startup with model and package downloads disabled. Review the [native rollout and toolchain logs](https://github.com/vishwanathamnaveen/stockflow/actions?query=branch%3Acodex%2Fbrownfield-pilot-rc4) for the tested code. See [section 13 of the testing guide](P0-CHANGES-AND-TESTING.txt) for the local commands. An application team still needs to check its own proxy, approved packages, native tests and service ownership.

## Upgrading

1. Start with a full clone. Preview the install with `--upgrade` and a new private backup path outside the application. Review every file the installer proposes to keep or change.
2. Retain the application's registry, layout and approved community names. Merge desired settings by hand. Review any saved labels whose membership changed before reusing them.
3. Use the [setup guide](docs/01-SETUP.md) to check the environment and the native test commands. Confirm any unmatched coverage paths. Rebuild stale indexes and run the full strict check before release.
4. If a restore reports a later edit, preserve and reconcile that edit before retrying. Follow the [recovery procedure](docs/OPERATIONS.md) with the original installer and backup.

## Earlier milestones

| Milestone | Why it changed | What teams received |
|---|---|---|
| **Initial RC4** (`4699103`) | Installation could alter client configuration. Rebuilding Graphify could lose a reviewed name. Some upgrade examples referenced unpublished commits. | Preview and apply share one plan. Existing configuration survives. [Community names](kit/tools/context/community_names.py) follow verified membership, explicit overrides win and changed groups require review. The guide and workbook use published history. |
| **RC3** | Setup advice conflicted across guides, generated Graphify files appeared as edits and an offline installation needed an unlisted Torch dependency. | Consistent analysis, task and strict checks. Generated-file rules preserve hand edits. The lock includes the missing setuptools pin. The [dependency inventory](audit/PILOT-INVENTORY.md) records the Linux evidence. |
| **RC2** | Routine refreshes repeated expensive graph and embedding work. Partial evidence could be mistaken for release evidence. | [Refresh](kit/tools/context/refresh.py) separates analysis, task and strict checks. [Corpus updates](kit/tools/context/semantic_corpus.py), [batch checkpoints](kit/tools/context/embedding_batches.py) and [verified baseline transfer](kit/tools/context/index_baseline.py) reuse valid work. Handoffs carry explicit limits. Recovery records precede writes. |
| **RC1 baseline** | A retrieved dependency could disappear from the proposed plan, and graph expansion could produce more leads than an agent could verify. | [Evidence review](kit/tools/context/evidence_review.py) reconciles source-backed leads with the plan. [Provider lookups](kit/tools/context/providers.py) are bounded and conditional, with source and provenance checks on persisted indexes. |
| **Incremental retrieval** | Warm searches repeated scans, source reads, model loading and graph traversal. Token estimates could be confused with actual use. | [Retrieval](kit/tools/context/retrieval.py) updates changed files, combines overlapping ranges and reuses valid packets. [The advisory runtime](kit/tools/context/focus_runtime.py) reuses the model. [Metrics](kit/tools/context/retrieval_metrics.py) separate delivery sizes from provider receipts. |
| **Clean retrieval** | Vague stories expanded too early. Repeated reading used more agent context than necessary. | [Story refinement](kit/tools/context/story.py) separates product decisions from technical investigation. [Focus](kit/tools/context/focus.py) returns ranked leads and reuses acknowledged evidence under the same task and session constraints. |
| **2.15.0 to the seed accuracy and cost work** | Similar names, weak routes, missing owners, stale indexes and incomplete tests could mislead a reviewer. | Stronger source matching, registry checks, approval and scope controls, recovery checks, usage accounting and replay fixtures. See the commit index for each change. |
| **2.15.0 starting point** | Teams needed to inspect existing applications before changing them. | The original kit already included Graphify, lexical and BGE/FAISS search, vector reuse, manifests, a knowledge base, tests and scorecards. Later releases extend those components. |

### Reading earlier claims

- **Graph engines.** Graphify remains the baseline. Optional SCIP data can help disambiguate symbols. CodeGraph and SpannerCG support offline imports. Teams can use the kit without a hosted graph service.
- **Application support.** The core flow operates on discovered services and generic evidence. Earlier adapters include framework-specific handling such as HTTP client patterns and MyBatis mappings. The DolphinScheduler probes under `audit/` are examples of application evidence.
- **Performance.** A warm retrieval time, a smaller packet and a successful synthetic workflow each measure different things. Actual model savings require matched requests and provider receipts. Historical runs do not establish universal recall, token savings or production approval.
- **Backlog numbers.** Earlier investigations reused P0 numbers for different work. Use the release and commit together. The [audit register](audit/backlog.md) records the assessment at that point in development.

## Commit index

The following 86 commits cover the original kit through the rollout evidence merged into RC4. The change history and results workbook document that work. Expand a group to see the reason for each change. Select a revision to open its exact code and file diff. Review notes and benchmark-only commits are included so that evidence updates are easy to distinguish from behavior changes.

<details>
<summary>Initial kit, discovery and review</summary>

| Revision | Change and reason |
|---|---|
| [4dfcefa](https://github.com/vishwanathamnaveen/stockflow/commit/4dfcefac003992fae8c9e54742bd3d10c89b8abe) | Established the installer, Graphify, hybrid retrieval, change gates and evaluation so teams could start from a shared baseline. |
| [ef05a55](https://github.com/vishwanathamnaveen/stockflow/commit/ef05a551db366f17545af27793081ed7fb9665df) | Recorded initial review feedback so requested changes could be traced to their origin. |
| [a80faeb](https://github.com/vishwanathamnaveen/stockflow/commit/a80faebbb51ecf36c1482a705479a30b671b405c) | Exposed cross-service starting points and shortened discovery reports so reviewers could find related code sooner. |
| [242a4d2](https://github.com/vishwanathamnaveen/stockflow/commit/242a4d2e9dba5874b6ef07fa2c5872a6ff526218) | Separated analysis targets from deployments and detected registry drift so a folder would not imply a running service. |
| [150616e](https://github.com/vishwanathamnaveen/stockflow/commit/150616e75938efdf7b16a9ca51c0df0a80fd8161) | Recognized additional Axios calls and filtered Java map operations that looked like HTTP clients. |
| [d89b9da](https://github.com/vishwanathamnaveen/stockflow/commit/d89b9da2be8cd70798e7e137a603167e0885018a) | Linked MyBatis-Plus entities and mapped SQL statements so impact reports could follow persistence changes. |
| [c0d19db](https://github.com/vishwanathamnaveen/stockflow/commit/c0d19db228ef578b9338be6d6da8b1da068c8ec6) | Used source locations to separate repeated symbol names and showed linked files for verification. |
| [a6935a6](https://github.com/vishwanathamnaveen/stockflow/commit/a6935a6cdb77d0ddcce815e88cba2ce2670a119f) | Verified edits and fresh test evidence in clean worktrees, isolated setup and batched graph enrichment to reduce repeated work. |
| [da58f03](https://github.com/vishwanathamnaveen/stockflow/commit/da58f03a6d5fe6a24c02d48246d2df229475379d) | Stopped unsupported single-word starting points from expanding into unrelated files. |
| [13cbf7a](https://github.com/vishwanathamnaveen/stockflow/commit/13cbf7a16a3d2a6fd402c74991107dcf998f9a0d) | Archived design findings, validation records and a review register so later work could be checked against the original assessment. |
| [80b1ac8](https://github.com/vishwanathamnaveen/stockflow/commit/80b1ac8b8c0c62e800bdd43b05ea6fcd1039cc12) | Added reviewer input for the next design review. |
| [dc66f7e](https://github.com/vishwanathamnaveen/stockflow/commit/dc66f7e27f33b0f3349ed6c539c892e57b9afd05) | Recorded the design response and follow-up validation so teams could distinguish answers from open questions. |
| [c18c710](https://github.com/vishwanathamnaveen/stockflow/commit/c18c710e8ef5d3ab2e33dc35392764409311f83e) | Updated the review notes to preserve the latest feedback. |
| [5c0fd2d](https://github.com/vishwanathamnaveen/stockflow/commit/5c0fd2d122d2d5c7122e07cc0fe3c0a5bb22a602) | Corrected the 47-item assessment and published its evidence for independent review. |
| [eda6689](https://github.com/vishwanathamnaveen/stockflow/commit/eda6689809a5f8b155e9a3f43c760b49296c7102) | Made the assessment readable in Markdown and defined a bounded exploratory pilot. |

</details>

<details>
<summary>Ranking, measurement and change controls</summary>

| Revision | Change and reason |
|---|---|
| [50d01c9](https://github.com/vishwanathamnaveen/stockflow/commit/50d01c930cf2e9443cc2fbdfc429f2fbf73b9d9f) | Reported accepted and rejected outcomes, behavioral gaps and recurring cost by comparison group. |
| [4ced71e](https://github.com/vishwanathamnaveen/stockflow/commit/4ced71e146fe212856a3e2dbb6ab02e311f9b78f) | Tested lifecycle accounting with invalid evidence to prevent unsupported comparisons. |
| [02c3d98](https://github.com/vishwanathamnaveen/stockflow/commit/02c3d9803f038a3bc6ef0e5a859ae934d290b910) | Documented the inputs and limits of the cost report so teams could reproduce it. |
| [eb657e5](https://github.com/vishwanathamnaveen/stockflow/commit/eb657e5176fb50f1ea3fa0d62fd71573cab19489) | Preferred exact routes, preserved review order and measured weak starting points without automatically blocking them. |
| [8e7ee2f](https://github.com/vishwanathamnaveen/stockflow/commit/8e7ee2fc69417e7b8989a2ed56bf7beb561d4dd0) | Removed license noise and split long encoder inputs into token windows so content near the end could contribute. |
| [dc0c827](https://github.com/vishwanathamnaveen/stockflow/commit/dc0c827661146ea857ccc4da6641bd31f7edd013) | Reported registry gaps without writing files and checked exemption expiry so exclusions could not silently persist. |
| [e7bd904](https://github.com/vishwanathamnaveen/stockflow/commit/e7bd90413295f2b2acd063e70699ae9b67b28bbf) | Kept the original scope baseline and required review when cumulative dependency changes expanded the work. |
| [709af8d](https://github.com/vishwanathamnaveen/stockflow/commit/709af8d5572bc2fea06c581614ac0169a37472f7) | Paired owner decisions with metered attempts so the pilot could account for unsuccessful work and estimate cost margins. |
| [7c2ee35](https://github.com/vishwanathamnaveen/stockflow/commit/7c2ee350779f9dd37a2eabd4c9a97ce14f7718c4) | Promoted a named handler over fuzzy alternatives already in the candidate pool. |
| [f0918f0](https://github.com/vishwanathamnaveen/stockflow/commit/f0918f0c5474f1145a4f53faf8508fa71c6b8493) | Paused unresolved product decisions before refresh or model loading to avoid unnecessary investigation. |
| [dd75d8c](https://github.com/vishwanathamnaveen/stockflow/commit/dd75d8c23304e8a2e5efb7d014261e37fdfdb2c6) | Replayed 72 archived candidate pools at comparable budgets to evaluate ranking changes. |
| [8a20da4](https://github.com/vishwanathamnaveen/stockflow/commit/8a20da4044c031e4d05a15ba8c7e55e20233ce09) | Reserved shared-checkout edits atomically and rejected substituted amendment baselines to prevent competing writes. |
| [174ee6e](https://github.com/vishwanathamnaveen/stockflow/commit/174ee6ed12d9951944ac91d997f6b81b2edd069b) | Indexed owner and symbol lookups and included nested methods so repeated searches could find them directly. |
| [a2e8d61](https://github.com/vishwanathamnaveen/stockflow/commit/a2e8d617be8b4d93934f66cfe26d6af89c004c71) | Rechecked source hashes after validation and retried when concurrent edits made the evidence stale. |
| [fffc8a9](https://github.com/vishwanathamnaveen/stockflow/commit/fffc8a93a342713ed7892ebbf19738f40341df43) | Kept cost conclusions inconclusive when the comparison lacked a declared minimum sample size. |
| [6aead90](https://github.com/vishwanathamnaveen/stockflow/commit/6aead905a5641965cc42266503aa3425eb391f13) | Compared clean and incremental FAISS artifacts after changes to detect stale vectors. |
| [9a0fb45](https://github.com/vishwanathamnaveen/stockflow/commit/9a0fb452834bea21a74d1902b176670d5643081d) | Kept shared libraries and persistence peers in registry checks so indirect dependencies would remain visible. |
| [b4a898f](https://github.com/vishwanathamnaveen/stockflow/commit/b4a898f471527e5c91687fd104f635f6c37afcf0) | Updated eleven assessment records, published application checks and explained intake and edit reservations. |

</details>

<details>
<summary>Graph work, recovery and release evidence</summary>

| Revision | Change and reason |
|---|---|
| [97d0b36](https://github.com/vishwanathamnaveen/stockflow/commit/97d0b36b5bdee8d54722128b698915a1a1b78037) | Reduced graph JSON size while retaining the same parsed content. |
| [42b89ad](https://github.com/vishwanathamnaveen/stockflow/commit/42b89ad7e3dc42450672a5a317b0d64322062891) | Preserved confidence on reverse paths, reused mapped graphs and batched status reads to reduce repeated work. |
| [c749033](https://github.com/vishwanathamnaveen/stockflow/commit/c7490331785885a80cfcaebc925f9ef9a49996bf) | Recorded extraction, traversal, serialization and embedding trials so experimental results could be reviewed separately. |
| [61e381a](https://github.com/vishwanathamnaveen/stockflow/commit/61e381a552bd7f56c6665f3a507f9d0bb5e1362a) | Provided consistent scope views and resumable phase and budget checks so a resumed task could detect stale state. |
| [be698fc](https://github.com/vishwanathamnaveen/stockflow/commit/be698fca950a790071c616594fbe69d7a5230f40) | Checked offline wheel and model inventories before setup and isolated native import diagnostics to identify failures. |
| [b2366b8](https://github.com/vishwanathamnaveen/stockflow/commit/b2366b829dba9cf66f4b66442d3d01afec9229c7) | Required a matching approved preview before removing ignored generated files from the Git index. |
| [7beeb81](https://github.com/vishwanathamnaveen/stockflow/commit/7beeb81ac1ee3af948a15c47efd446a211ac530d) | Added preview, quarantine and restore for inactive wiki generations to make cleanup reversible. |
| [2d02cea](https://github.com/vishwanathamnaveen/stockflow/commit/2d02cea219bd134ca91540047fd93635e0b24b75) | Shared module context, staged identifier reviews and surfaced catalog gaps without merging ownership. |
| [23f12ef](https://github.com/vishwanathamnaveen/stockflow/commit/23f12ef60cff4696bfb728a6d70d3b5d2bb72019) | Stamped schema versions and added verified private backups so upgrades could be reversed. This was the first RC1 version stamp. |
| [b04cd3b](https://github.com/vishwanathamnaveen/stockflow/commit/b04cd3b01aae8f490a297e858a863d7e4aeafacf) | Checked reviewer, owner, runner and release evidence independently of application code. |
| [81e4f5e](https://github.com/vishwanathamnaveen/stockflow/commit/81e4f5e4982e952d328446cc04557d6fe0fa0a8c) | Froze seven story controls and sixteen API probes before scoring to reduce evaluation bias. |
| [bb4d715](https://github.com/vishwanathamnaveen/stockflow/commit/bb4d715004f646f60991e6d634d1e964a7bac66b) | Used attributed answers to generate stories and offered compact or action-focused discovery to reduce unnecessary queries. |
| [e5fb509](https://github.com/vishwanathamnaveen/stockflow/commit/e5fb5092ef5b27a75acb4b3efb7e1cfe4c85e7ca) | Recorded refresh stages and job-specific evidence and separated readiness from freshness so missing tests remained visible. |
| [6f93736](https://github.com/vishwanathamnaveen/stockflow/commit/6f93736ed333c3cd942c49ee47952dc6443c437b) | Refreshed wiki inputs on demand and stopped queries after a failed build to avoid stale answers. |
| [c229075](https://github.com/vishwanathamnaveen/stockflow/commit/c2290755e2dd9d020858c31aeee4a23e6e273802) | Inspected distinct candidate operations before dependency traversal to reduce commitment to the first guess. |
| [02b72e4](https://github.com/vishwanathamnaveen/stockflow/commit/02b72e4094daf49edbd83a17735650c9df958c5b) | Checked exported files and the Git index for synthetic markers without printing their contents. |
| [185a963](https://github.com/vishwanathamnaveen/stockflow/commit/185a9637a9d4299ebbb155de30f3915ad7f173d9) | Excluded unresolved answers from search and documented which intake details were required. |
| [112407e](https://github.com/vishwanathamnaveen/stockflow/commit/112407ec4c41f416eb97039f5b8d489a8fe9b602) | Compared a relative ranking threshold on archived candidate pools to assess its trade-offs. |
| [bbf7871](https://github.com/vishwanathamnaveen/stockflow/commit/bbf7871b0a8f08402514ba9a8d04372d68e19a4e) | Published paired ranking and downstream selection records with a replay adapter for reproducibility. |
| [8a19f26](https://github.com/vishwanathamnaveen/stockflow/commit/8a19f26446cd62d02a4bb37b8a344e375079ad3f) | Excluded local wiki state and clarified the approval boundary for migrating tracked generated files. |
| [00c97d0](https://github.com/vishwanathamnaveen/stockflow/commit/00c97d005266ba2276f8c99058bc9f691b24a11e) | Retained raw requests during story regeneration and propagated the chosen search mode. |
| [46b2a15](https://github.com/vishwanathamnaveen/stockflow/commit/46b2a15053783ce82a7640f030276f0e49aff2f9) | Reconciled the 48-item assessment with recovery guidance and outstanding acceptance evidence. |

</details>

<details>
<summary>Story selection, provider cost and index integrity</summary>

| Revision | Change and reason |
|---|---|
| [3bf6ef1](https://github.com/vishwanathamnaveen/stockflow/commit/3bf6ef1eea419b24a158b5f01044ed04a0a6a822) | Excluded intake field labels from matching to keep form wording from dominating code search. |
| [0010f66](https://github.com/vishwanathamnaveen/stockflow/commit/0010f66f802eaee33cf5de323920e9e3c3321738) | Trialed a single code-backed story starting point with mandatory confirmation. |
| [2ccdc0c](https://github.com/vishwanathamnaveen/stockflow/commit/2ccdc0cceae7b86a4e1f5f55268c449b6ba245e0) | Stopped text from separate fields combining into invented code phrases. |
| [6eea9da](https://github.com/vishwanathamnaveen/stockflow/commit/6eea9da9de03cd818ec568f6eeb93580be49183d) | Isolated the optional pilot, rejected conflicting HTTP actions and limited graph exploration. |
| [ec0573c](https://github.com/vishwanathamnaveen/stockflow/commit/ec0573cb5019d1863a7c1dcfe09fbefc2bb821d5) | Documented how to enable the pilot and verify proposed entry points against source. |
| [8ef836b](https://github.com/vishwanathamnaveen/stockflow/commit/8ef836b0f968316849434292d69b396bd556bbfc) | Published paired discovery outcomes and remaining misses so proposed handlers could be evaluated separately. |
| [270a80a](https://github.com/vishwanathamnaveen/stockflow/commit/270a80a3d14135a032fc8dd6f2b897a5071e8c0b) | Used callers and callees to resolve route ties while keeping inferred choices subject to review. |
| [7f4c178](https://github.com/vishwanathamnaveen/stockflow/commit/7f4c178fc6e271b287314964e5578e59bbdc0af9) | Recorded redacted transcript sizes and reconciled final sessions with provider receipts for cost attribution. |
| [5f122d5](https://github.com/vishwanathamnaveen/stockflow/commit/5f122d5fdaef9fc11d6b40d036d8933d77a5a677) | Flagged conflicting clients, limited mapper leads and requested clarification for unresolved route ties. |
| [ee5a5ce](https://github.com/vishwanathamnaveen/stockflow/commit/ee5a5ce47ad68faeff894b8fd62f05500b84c3c0) | Updated the acceptance register with paired application results and known metering limits. |
| [46817a5](https://github.com/vishwanathamnaveen/stockflow/commit/46817a55b47e910d9657be898f25a1ff15248212) | Separated encoder caches and checked FAISS bytes and freshness before loading to prevent incompatible index reuse. |
| [05d1d59](https://github.com/vishwanathamnaveen/stockflow/commit/05d1d59fbac9a0d5308fe68932fafa5b6dc50c5b) | Kept conditional SQL effects visible and distinguished missing, ambiguous and duplicate mapper bindings. |
| [5d126f8](https://github.com/vishwanathamnaveen/stockflow/commit/5d126f8105c2a7dd2508bc65339b0b19fcb94552) | Recorded registry field changes on refresh and checked renewed approval when ownership changed. |
| [8dac215](https://github.com/vishwanathamnaveen/stockflow/commit/8dac215badbcf9827778ace7e7299fa48900c6c6) | Recovered incomplete index files while retaining healthy embeddings to reduce repeat work. |
| [dd287f8](https://github.com/vishwanathamnaveen/stockflow/commit/dd287f81fe382e0ff04cbd8971b29b22d1c1ff44) | Published shipping-loader replay, Spring route checks and MyBatis evidence to show what the application probes actually covered. |
| [1c99fea](https://github.com/vishwanathamnaveen/stockflow/commit/1c99feae3a2482e3a8154598bde7740fdf611d0f) | Updated the review record at the seed accuracy and cost milestone. |

</details>

<details>
<summary>Clean retrieval, incremental retrieval and release candidates</summary>

| Revision | Change and reason |
|---|---|
| [f16cc6a](https://github.com/vishwanathamnaveen/stockflow/commit/f16cc6a413d701b07dea3a9025e91331f78a7091) | Split story refinement into two layers, ranked source evidence and reused verified reads to constrain context size. |
| [08819af](https://github.com/vishwanathamnaveen/stockflow/commit/08819af64e8e85a2abe2815be3d312707a3c8c17) | Recorded a proposed application story for review. No engine behavior changed. |
| [854a7d7](https://github.com/vishwanathamnaveen/stockflow/commit/854a7d780cd0864db5faf706953ad125f4f21f89) | Preserved the explicit current-directory prefix for Windows test commands so local launchers could be found. |
| [a8c84bb](https://github.com/vishwanathamnaveen/stockflow/commit/a8c84bba4bd4252efb6cf2df967ee8d2f328193f) | Updated retrieval by changed file, delivered bounded source ranges, shared evidence packets and added usage hooks and optional graph imports. |
| [314e72f](https://github.com/vishwanathamnaveen/stockflow/commit/314e72f1a56d8ed83603fb11c59cdfcaab540888) | Reused loaded models and matching vectors, expanded cross-service leads and checked usage inputs before comparing runs. |
| [ab17ec9](https://github.com/vishwanathamnaveen/stockflow/commit/ab17ec9b3ed4ab500d8dc72ae69854eb12f1bf4b) | Bounded optional graph traversal, persisted verified symbol lookups and reconciled proposed edits with evidence. This is the published RC1 comparison revision. |
| [3cd4ac9](https://github.com/vishwanathamnaveen/stockflow/commit/3cd4ac9788f532c87b5f2282304db2c9866f89eb) | Added incremental corpus updates, resumable embedding batches, baseline transfer, bounded handoffs and stronger validation and recovery for RC2. |
| [d0bb6a3](https://github.com/vishwanathamnaveen/stockflow/commit/d0bb6a3ce449fd3b74b4a8d2aa2db5b46ddeca3e) | Aligned onboarding and validation instructions, distinguished generated Graphify files and completed the offline package lock for RC3. |
| [8925035](https://github.com/vishwanathamnaveen/stockflow/commit/89250352a4cf29a13397dd3bf2a5db11dd40059b) | Recorded RC3 pilot checks in the workbook while preserving the historical comparison. |
| [2d4606f](https://github.com/vishwanathamnaveen/stockflow/commit/2d4606feeab64b131197a4a0a42199ab703365e4) | Preserved client configuration and verified graph labels and replaced unpublished upgrade references for RC4. |
| [4699103](https://github.com/vishwanathamnaveen/stockflow/commit/4699103e813b846ba38e83062e0488ccba87ff02) | Attached the RC4 measurements to their tested source revision so the release could be independently reproduced. |
| [78b303a](https://github.com/vishwanathamnaveen/stockflow/commit/78b303a219b0743486e9cea16a82a006db1a9bf4) | Fixed installer, toolchain and report portability issues and automated six historical upgrades on the native runner matrix. |
| [7e0aa76](https://github.com/vishwanathamnaveen/stockflow/commit/7e0aa766fa35b27befc30c259128229cd17e14d8) | Selected a macOS 15 runner and added a live locked installation and offline startup check because passing installer tests alone does not exercise native libraries. |
| [6010653](https://github.com/vishwanathamnaveen/stockflow/commit/60106537a6a7f079b59d5884051b968aba5d75fc) | Linked the release history, rationale and test locations so teams could trace each change. |
| [69dd555](https://github.com/vishwanathamnaveen/stockflow/commit/69dd5555d127fff960cd72a6c814a71a1904f830) | Recorded the portability checks and regression comparison before consolidating the release under RC4. |

</details>

### Keeping this history current

For each release, add the user-visible effect, the reason, the affected code and a verification step. Link the tested commit and record the outcome in the workbook. A documentation or workbook update belongs with the release it describes.
