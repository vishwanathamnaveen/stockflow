# Review of seed retrieval and change impact

**Current recommendation** — Run an [exploratory pilot](pilot.md) with a proposed cap of 24 fresh cases or 12 hours of owner labeling. No production adoption decision follows from this sample. The pilot document supersedes the earlier experiment rules, shadow-mode wording and shared-file proposal below. The ranking, guard, registry and scope changes discussed here remain recommendations unless explicitly recorded as implemented.

See the [implementation review](implementation.md) for subsequent changes, checks and remaining limits.

## Evidence and corrections at the prior review

- [Current register](Stockflow-Review-Register.csv) · [Validation data and scripts](Review-Validation-Evidence.zip) · [Original E1 to E4 evidence](Stockflow-Audit-Evidence.zip)
- **R01 moved from Tested to Partial.** At that point, missing targets could block unrelated work and unregistered units lacked reviewed exclusions. The other seven formerly Tested rows are labeled **Fixture only**. The totals at that review were **7 fixture only, 23 partial and 17 open**. F1 still requires human false-link checks.
- Before the implementation pass the top-level CSV matched the corrected register in the validation archive. The [earlier register](https://github.com/vishwanathamnaveen/stockflow/blob/13cbf7a/audit/Stockflow-Review-Register.csv), original PDF, Word file and E1 to E4 archive are historical snapshots. No acceptance or reviewer signature has been inferred.

| Question | Where to check in the validation archive |
|---|---|
| Did the ranking preferences help at an equal budget? | `analysis/ablation.csv` compares the four strategies. `analysis/cases.csv` and `analysis/leads.csv` show the individual tradeoffs. |
| Where does 22 of 36 come from? | In `analysis/ablation.csv`, use the combined split and service only strategy. Compare the last two columns. |
| Did the weak-word guard change the decision? | Pair the 12 rows in `analysis/guard.csv` by query. One warning condition fired. All six workflows already required clarification with the guard off. |
| How were the 31 route selections checked? | `analysis/ties.csv` links each client and handler to upstream source. Human disposition is pending. |

The archive contains a README, the historical ranked pools, scripts and SHA256SUMS. Replaying the ranking calculations needs the kit and its Python dependencies. Regenerating live graphs and source checks additionally requires the original fixtures. The historical 45-file count refers to the comparison before this publication.

## Decision changes after feasibility review

- **Labels and cost.** The pilot looks for harm and estimates effort. The [power calculation](pilot.md#what-a-larger-study-would-cost-in-labels) explains the limits of the budget. The proposed cost margin is 10% using a one-sided 95% upper confidence bound.
- **Query control.** Compare identical short stories in single and split form. The all-case result measures context and processing together.
- **Shadow mode.** The 135-file read-only expansion would run with a warning. Existing edit gates remain in force. Estimate the eligible fraction before budgeting a blocking study.
- **W05.** One open writer may reserve a file at a time in a shared checkout. Concurrent reads are allowed. File hashes alone cannot attribute edits.

## Does retrieval need a different model

**Keep the current model for the first comparison.** Graphify’s [refactor recipe](https://docs.graphify.com/cookbooks/plan-a-refactor) starts with a named function. Its [PR recipe](https://docs.graphify.com/cookbooks/pr-blast-radius) starts with a diff. Both supply a starting point. Its [reuse recipe](https://docs.graphify.com/cookbooks/reuse-existing-code) uses name search and plain-language ranking to find candidates, then inspects the node and callers. The [impact documentation](https://docs.graphify.com/concepts/check-impact) describes limits on direct and dynamic calls. Hosted examples do not establish the behavior of the local CLI.

I compared two stages in the existing three-target DolphinScheduler fixture. [Download the results, measurement script and input checksums](Retrieval-Diagnostic.zip). The direct resolver received the API service. Hybrid search ranked across all three targets. These are intermediate outputs, before the final scope decision.

| Input | Direct resolver before the guard | First admitted hybrid result |
|---|---|---|
| Modify access token listing for a specific user | `AlertGroupController.list` via “listing” | `AccessTokenMapper` |
| `GET /access-tokens` | `AccessTokenController.queryAccessTokenList` | Same controller method |
| `GET /access-tokens/user/{userId}` | `AccessTokenController.queryAccessTokenByUser` | `AccessTokenMapper.listAuthorizedAccessToken`. The controller ranked second. |

The hybrid results were identical on three runs per query, including a fourth query using the qualified method name. The kit uses [exact FAISS inner product search](../kit/tools/context/semantic_index.py#L366) over normalized vectors. Reproducible nearest neighbors cannot decide which business behavior is intended. The weak-word guard in the reviewed branch stops expansion of the unrelated alert seed. Proposed shadow mode is a separate evaluation design.

The [UI function](https://github.com/apache/dolphinscheduler/blob/6670934236f7799bcdc5c60011672eb16f237225/dolphinscheduler-ui/src/service/modules/token/index.ts#L37-L43) named `queryAccessTokenByUser` calls the paginated list route. The [controller](https://github.com/apache/dolphinscheduler/blob/6670934236f7799bcdc5c60011672eb16f237225/dolphinscheduler-api/src/main/java/org/apache/dolphinscheduler/api/controller/AccessTokenController.java#L123-L155) also defines a distinct route taking a user ID in the path. Verify the active caller or ask which behavior should change. A name alone cannot prove the request mapping.

The [document builder](../kit/tools/context/enrich_graph.py#L148-L168) includes the summary, signature and first 700 source characters. Of 3,895 code documents, 2,592 included an Apache license line as module context and 1,080 exceeded the 256-token adapter limit. These groups overlap. The numbers describe the live fixture, not the 96-token file replay. They show noise and truncation risk without proving that either caused a particular miss.

**Next comparison.** Give verified unique routes and qualified identifiers precedence over weak words. Use Graphify to check callers and the service graph to verify cross-service bindings. When two behaviors remain plausible, ask one targeted question. Test cleaner index text with the same model first. Exclude license boilerplate from search summaries while preserving source notices, put routes and behavior first, and respect the actual tokenizer limit. Compare a second model only with documents, labels and budgets held fixed. A missing graph link needs a separate extraction or contract fix.

## Review record

The three entries below retain the submitted comments and earlier proposal. The [current pilot design](pilot.md) takes precedence.


### Initial review

The new ranking rule is not supported by the held-out cases. On the 24 comparison cases, simply taking more ranked results found the same 39 files (52.99% mean recall against 52.74%). The gain exists only on the 48 cases that informed the design (92 against 86). E1 showed the same pattern earlier (35 against 37). The leads do help in one place: multi-directory coverage is 21/36 against 16/36 for the wider ranking. I would make the wider ranking the default, keep only the HTTP and mapper leads, and ablate hits per lead type before keeping the rest.

The weak-seed guard (da58f03) rests on two anecdotes. The 72-case replay never exercised it, because the replay did not run the live pipeline. There is no firing rate and no wrongful-pause rate. Measure both before it stays on by default, and move its thresholds into config next to confirm_band.

Everything is validated on DolphinScheduler only. Axios object requests, MyBatis-Plus, plugin grouping and deployment-hint matching were all shaped by that one repository. From the diff, the hint matching even tries a "-server" suffix. E3 itself says to repeat on a second stack before generalizing, and that has not happened.

"Tested" overstates several P0 items. F1 is marked Tested, but the plan's acceptance requires manual false-link checks, and the 31 tie decisions are unverified. The 219/222 figure also comes from a scanner that shares the matcher's route inventory. I would rename the status "Fixture only" and add an "acceptance met" column.

R01 contradicts its own acceptance wording (from the diff). The plan says independent work continues while a missing target stays flagged. The branch raises a blocking unknown on every task for any registry issue, and --check blocks on every unregistered unit with no way to accept one deliberately.

The scope check (W05) is the strongest piece, with three design gaps (from the diff).

Repo-wide comparison: it needs a dedicated worktree, which a no-Git install such as Casper cannot have. Attributing added dependencies to files changed since the baseline would fix that.

Amendments: an amendment resets the dependency baseline without showing the reviewer which dependencies it accepts.

Upgrade: changes opened under 2.15.0 in Git repos have no baseline.json and will fail verification after upgrade.

Retrieval numbers come from a non-shipping configuration. The runs used an ONNX adapter with a 256-token limit that bypassed the standard loader, on Linux only. Windows is listed as unqualified, and it is your actual environment.

Cost is unproven. Displayed text fell 3.6%, two of six outputs grew, and review lists grew by 67 paths. The real cost levers (W01 triage, W03 metering) are still open.

a6935a6 bundles several independent controls in 24 files. The plan asks for independent delivery with a replay after each. Split it before merging.

The audit is self-assessed. It rechecked arithmetic only, and all four decision columns in the register are empty.

Suggested focus, in order

Fresh owner-labelled cases (B04). All 72 cases are now used up. Casper already has user stories and QA cases, and you are the owner, so it fits the story experiment on page 7 directly.

Second-stack check of the HTTP and mapper linking on Casper and Stockflow.

End-to-end metering (W03) before any further cost work.

Guard firing rate and lead ablation, to decide comments 1 and 2.

For the page 7 experiment, fix the decision threshold before running it. Also decide how a long story is embedded, since a 256-token limit will truncate variants B and C.

Fetching the branch added its objects to your local stockflow clone; no branches or files there changed. The branch applies cleanly on the pushed kit-graphify, differing from it only by the review file.

### Original design response and validation addendum

Decision proposed for review — Retain supervised discovery. Use the wider ranking as the comparison default for the next pilot. Show verified HTTP and mapper links as supporting evidence within the same file budget. Keep the other preferences experimental. No production settings, history or application code changed in this review.

This addendum covers the change set through da58f03 and review 80b1ac8. The latter adds only the review file relative to 13cbf7a. The full branch differs from kit-graphify in 45 files. This review did not test merge behavior in another checkout.

#### Which ranking choices earned their place

I regenerated the 30-hit lists for the same 72 parent revisions. The automatic candidates, current suggestions and wider rankings matched the archived lists in order on all 72 cases. I kept each request’s existing file budget, removed one preference at a time and filled available slots in rank order. All 72 are now regression cases. They cannot serve as fresh acceptance evidence.

| Preference on the 24 comparison cases | Hits out of 103 | Mean recall per request | All files found | All affected directories covered |
|---|---|---|---|---|
| Wider ranking | 39 | 52.99% | 8 of 24 | 7 of 12 |
| Shared filename words only | 38 | 52.39% | 9 of 24 | 7 of 12 |
| Underrepresented services only | 38 | 51.13% | 7 of 24 | 9 of 12 |
| Both preferences as implemented | 39 | 52.74% | 9 of 24 | 9 of 12 |

All four variants showed 349 paths. The two 39-hit lists shared 35 changed-file occurrences. Four were unique to each strategy. The current rule found all scored files for one more request. Its mean recall was slightly lower. Neither result establishes superiority.

On the 48 development cases the combined rule found 92 files versus 86 with wider ranking. Across all 72 cases the service preference alone covered every affected top-level directory in 22 of 36 multi-directory requests, compared with 21 for both preferences and 16 for wider ranking. That makes service diversity worth testing separately for cross-directory work. A directory hit does not mean the right file was found.

Of the 109 additional paths selected on the 24 cases, filename similarity supplied 55 paths with four hits. Service diversity supplied 54 paths with three hits. Only one of those four filename hits and three of the service hits were absent from wider ranking. These overlapping results describe attribution. The controlled removal results in the table estimate the effect of each preference.

Limit. The replay substitutes file records for graph nodes. It cannot test shared calls, HTTP or mapper leads, seed confirmation or downstream traversal. The historical harness set a 96-token cap for model inputs. The six live checks used a different ONNX adapter with a 256-token cap. Neither used the default end-to-end loader. The 72-case result cannot justify retaining or dropping a particular graph lead. In the next pilot compare wider ranking alone, then separately enable HTTP, mapper and shared-call evidence. Record both gained and displaced correct paths.

#### What the guard actually changed

I reran the six saved live requests through the three-target DolphinScheduler fixture with only the weak-word guard toggled in memory. Each request supplied a service. The enabled run reproduced the recorded seed lists. The guard fired once in six prompts. For the access-token request it removed AlertGroupController.list and reduced the selected file list from 135 to zero pending confirmation. The workflow already selected clarification on all six requests with the guard off. It selected clarification on all six with it on.

No additional workflow pauses occurred. The wrongful-pause rate is unknown. There were zero otherwise proceeding cases, and no independent correctness labels. The workflow-sorting prompt did not trigger this particular guard. Do not use 1/6 as a production rate.

Proposed change. Initially log the guard in shadow mode next to the existing semantic confirm_band setting. Expose mode, minimum distinct ranked hits, files and shared terms, initially 3, 2 and 2. Keep explicit seed precedence. Continue requiring review of disputed scope before edits. Measure guard firings per eligible request, additional pauses per previously proceeding request, and wrongful additional pauses per owner-confirmed correct request that otherwise would proceed. Keep the existing cross-service guard separate.

#### What the route review established

A second source check read the Axios expressions and Spring GET annotations directly for all 31 previously flagged ties, without loading the kit route inventory. It matched the selected path, controller file and handler name in all 31 cases. The 16 participating source files matched the pinned revision byte for byte. Six apparent alternatives used a numeric ID constraint that excludes the literal path. Two alert-plugin routes use the same method name, so the route and source line matter.

The list of sites came from the original sample. This automated cross-check does not establish the completeness of that sample, runtime behavior or human acceptance. The evidence bundle includes ties.csv with links for manual disposition. F1 stays at Fixture only. The 219 of 222 figure measures static coverage within that sample. MyBatis, deployment hints and grouping still have only one application’s evidence. The “-server” fallback should remain a hint and never confirm a deployment. Keep broader stack qualification open and outside this pass.

#### Changes required before wider use

| Item | Verified issue | Proposed correction and regression test |
|---|---|---|
| R01 | The manifest treats any incomplete registered target as blocking. Discovery separately flags unregistered units. | Continue independent read-only analysis with visible gaps. Block touched targets, unresolved shared boundaries and uncertain scope. Allow explicit path exclusions with reason, owner and expiry. Test an unrelated missing target, an affected consumer, an approved exclusion and an expired exclusion. Strict release checks still require all expected targets. |
| W05 scope | Dependency counts are global. Filtering those counts alone also leaves the global unplanned-file check. | Use per-task file hashes with or without Git. Attribute both file and edge changes to declared work and affected endpoints, contracts, config and SQL. Report unrelated drift separately. Escalate uncertain ownership. Test another task’s edit, a changed provider with unchanged callers, a deletion and two tasks editing the same file. |
| W05 amendments | The current amendment retains original product hashes but replaces dependency counts. | Keep the original snapshot immutable. Present added and removed dependencies by source and endpoint. Link each revision to its parent and advance the accepted set only after independent approval. Test rejection, partial approval and a later unapproved change. |
| W05 upgrades | A missing baseline reaches verification as an empty object and blocks even in a Git checkout. | Rebuild only from a verifiable original revision, complete initial inputs and compatible configuration. Show migration differences for review. If the initial state is uncertain, preserve the old artifacts and require explicit replanning. Never silently accept the edited state. |
| W03 and W01 | Six previews saved 119 displayed tokens in total. Two grew. Showing 67 extra paths compares the earlier and later branch versions, while the ranking experiment holds the budget constant. | Implement W03 first. Record input, output, cache reads and writes, retries, tool payloads, indexing time, test time, reviewer minutes and final outcome using anonymous task IDs. Reconcile usage with provider records. Track setup separately and include abandoned work in total spend. Only then evaluate early triage. |
| Build and release | Linux with adapter substitutions gives no evidence of a shipping Windows install. a6935a6 changed 24 files. | Rebuild with locked dependencies and standard loader on approved Windows and Linux runners. For merge review, reconstruct setup, privacy, Git, batching, suite checks and scope controls as separate commits on a new branch. Compare final trees, run relevant regression tests after each and repeat the full suite before merge. Preserve published history. |

#### Proposed experiment rules to freeze before collecting results

1. B04 first. Have owners label the intended starting methods, critical consumers, allowed variants and tests on fresh pre-change revisions before inspecting retrieval output. Keep solution diffs hidden. Include single-service, cross-service, ambiguous and deliberately out-of-scope cases. Require an independent adjudicator for disputed labels. Predeclare sample size from a paired power analysis. The six examples and all 72 historical cases are excluded from acceptance.

2. Keep the comparison fair. Use the same cases, snapshot, model, 30 ranked candidates, at most 10 admitted hits and at most five distinct review paths. Compare title, story, acceptance criteria, one decision-changing answer and one bounded gap search in that order. Use the story plus criteria versus title as the primary comparison. Report the other variants as exploratory. Randomize presentation for human reviewers.

3. Preserve the whole story. Tokenize with the actual model after reserving the query prefix and special tokens. Preserve the title and split by criterion, then sentence, then token boundary if necessary. Use a 192-token content ceiling or the smaller usable model limit. Retain criterion IDs, batch chunks and fuse ranks with equal total weight per criterion. Log chunk count, tokens and uncovered criteria. Never silently truncate. If a budget runs out, flag remaining criteria and stop for review.

4. Proposed adoption rule. Require at least a five percentage point improvement in the fraction of requests with a correct owner-labelled seed in the top three. Require a paired 95% interval for that gain above zero, no newly missed critical consumer, and no increase in mean total cost per accepted change or reviewer minutes under the agreed accounting. Treat missing or inconclusive evidence as a reason to continue evaluation. These thresholds are proposals, not measured outcomes.

5. Guard rule. Before changing the default, require a demonstrated reduction in wrong expansions and a one-sided 95% upper bound below 2% for wrongful pauses among independently correct, otherwise proceeding requests. With zero wrongful pauses, at least 149 independent eligible cases are needed under an exact binomial calculation. Report clustered or repeated requests separately.

6. Review integrity. Record the frozen protocol and its revision before running fresh cases. Keep the original audit unchanged. The revised register has seven fixture-only items, 23 partial and 17 open. No item has recorded acceptance. The four independent decision fields are intentionally blank until reviewers complete them. The assessment source column identifies the supporting record separately.

The companion evidence archive contains the per-request comparisons, lead attribution, guard runs, route review links, corrected register and scripts used for this assessment. This is an engineering reassessment. Independent review and release authorization are still outstanding.

### Follow-up on feasibility

The addendum handles my comments well, and every figure I could check against files I already had is correct. My main concern now is feasibility: the frozen rules ask for far more owner-labelled cases than a pilot is likely to produce.

What I checked. The branch now ends at dc66f7e. The two new commits (80b1ac8 and dc66f7e) only add audit/review, which is this addendum. That bears out its claim that 80b1ac8 adds only the review file, and the 45-file count matches.

#### The figures match

The wider-ranking row (39, 52.99%, 8 of 24, 7 of 12) and the combined row (39, 52.74%, 9 of 24, 9 of 12) agree with replay-check.csv.

The 109 extra paths are 349 − 240, and their 7 hits are 39 − 32.

The 119-token saving is 3,283 − 3,164.

The 149-case figure is right: the smallest n with 0.98ⁿ ≤ 0.05 is 149.

What I couldn't check. The addendum's new numbers have no data on the branch: the per-preference removals, 22 of 36 for service diversity alone, the guard reruns and the 31-tie source check. It cites a companion archive and a corrected register, but neither was pushed. Stockflow-Review-Register.csv and the evidence ZIP are unchanged, so the published register still says 8 Tested / 22 Partial / 17 Open and still marks F1 as Tested.

Corrections I accept. My point about the extra 67 paths was unfair. That number compares two branch versions, while your ranking experiment holds the path budget constant. Making wider ranking the default, the per-preference ablation and the shadow mode for the guard all settle my comments 1 and 2. The R01, W05 and commit-split corrections answer comments 5, 6 and 9.

#### What is still open

Push the evidence archive and the corrected register. Until then, nobody else can check the addendum's new numbers. Also name the item that moved: fixture-only went from 8 to 7 and Partial from 22 to 23, but the addendum doesn't say which item changed.

Rule 4 is probably not affordable. A paired test of whether one variant puts a correct seed in the top three more often needs roughly 300–470 owner-labelled cases to detect 5 points with 80% power. I assumed 10–15% of cases come out differently between the two variants (the McNemar paired-test calculation). Fresh labelled cases on unseen revisions are costly, so fix the labelling budget first and work out the smallest detectable gain from it. A 10-point threshold needs roughly 80–120 cases. Otherwise, declare the pilot exploratory with a no-harm rule.

Rule 5 needs far more than 149 requests. The 149 count only covers requests that would otherwise proceed. In your six live runs, none did, because all six went to clarification with or without the guard. Estimate how often requests proceed before committing to this rule.

"No increase in cost" needs a margin. Cost per accepted change is noisy, so the rule will almost never pass as worded. Set a non-inferiority margin, for example at most 10% higher with 95% confidence.

Rule 3 changes two things at once. Variants B and C add business context and also switch from one query to several chunked queries whose ranks are merged. Variant A changes neither. Add a control, or report that the comparison measures the two together.

Define shadow mode. The addendum says to log the guard only, but also to "continue requiring review of disputed scope before edits." Say whether, in shadow mode, the 135-file expansion goes ahead with a visible warning, or is still held for review.

Per-file hashes can't separate two tasks editing the same file. This is one of W05's proposed tests. It needs attribution at the line or edge level, or a rule that two open tasks can't share a file. Choose one before writing the test.

The second stack is still deferred. Casper is already installed here and has user stories and QA cases. Running the HTTP and mapper linking against it is the cheapest second data point you have. It doesn't qualify a stack on its own and shouldn't drive design choices, but it would show whether the parsers work beyond DolphinScheduler.

Minor: rename audit/review to audit/review.md so GitHub renders it.

The remaining weakness from my comment 10 still applies: this is still your own reassessment. Assigning the independent reviewer named in the register would close that gap.
