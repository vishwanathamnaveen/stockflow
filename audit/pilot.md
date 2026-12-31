# Exploratory pilot for finding change seeds

**Decision proposed for review.** Budget at most 24 fresh paired cases and 12 hours of owner labeling, whichever runs out first. This is a planning cap, not an approved allocation. Use the pilot to find failures and estimate effort. It cannot approve a new production default. If fewer cases are available, report the actual denominator.

This proposal replaces the earlier rules in the [review history](review.md). It does not change the kit. Freeze the budget, model, toolchain, unit prices, case selection and decision rules in a recorded revision before collecting outcomes.

## 1. Label each request once

Use consecutive eligible requests on unseen pre-change revisions. Keep related requests from the same change together. Time the first four labels against the same budget. When the cap is reached, report unfinished labels and stop. Keep solutions and retrieval results hidden until owners identify the acceptable starting symbols, required consumers, test obligations and any reason to clarify or decline. Record alternative correct symbols.

Use the same labels for every variant. Report ambiguous and out-of-scope tasks separately from tasks with a correct starting symbol. Include a missed answer or a budget stop as a miss on an answerable task. Never reuse the historical 72 requests or six live examples for acceptance.

## 2. Separate business context from query processing

Keep the revision, model, index, ranking, service hints and output limits identical. Use wider ranking as the baseline, with 30 ranked candidates, at most 10 admitted hits and five additional distinct paths. Record HTTP and mapper links separately and count any displayed paths against that budget. Randomize presentation for human review.

| Comparison | Fixed input or procedure | What it estimates |
|---|---|---|
| A title versus C story with criteria | Both use the same single-query procedure on cases where C fits | Contribution of the extra text on short cases |
| C single query versus C split by criterion | Exactly the same text on those short cases | Effect of splitting and combining ranks |
| A title versus C complete story across all cases | Same output budget, complete input for each variant | Primary operational comparison. It includes both business context and query processing. |

For the operational C variant, split by criterion, then sentence, then token boundary. Count the title, model prefix and special tokens against the actual model limit. Cap each content chunk at 192 tokens or the smaller remaining capacity. Divide each criterion’s weight equally among its chunks, then combine ranks with equal weight per criterion. Log tokens, queries and uncovered criteria. Flag any incomplete input. Never truncate a long C to manufacture a single-query control.

Record short-case eligibility before scoring. If none fit, make no claim about context alone. Story without criteria (B), one targeted clarification (D) and one bounded follow-up (E) are optional diagnostics using the same labels. Record their incremental time and model use separately.

## 3. Decide what warrants another pilot

A top-three hit means at least one of the first three distinct starting symbols matches an owner label. Count the requests that only A got right, only C got right, both got right and both missed. Report the paired percentage point change and every displaced correct result.

**Stop expansion of the pilot** on any newly missed critical consumer, unauthorized scope, or incorrect automatic continuation where the owner required clarification. Investigate each event. Keep the existing default if the candidate loses more correct top-three results than it gains, costs are inconclusive or labels are incomplete. With no observed harm and a favorable result, consider a separately funded study. No observed harm in a small sample cannot establish safety.

### What a larger study would cost in labels

The table gives the smallest number of independent answerable pairs reaching 80% power under a two-sided exact conditional McNemar test at 5% significance. The assumed disagreement rate is the share where exactly one variant gets a top-three hit. These are planning scenarios.

| Disagreement | Detect a 5 point gain | Detect a 10 point gain | Smallest detectable gain with 24 cases at 80% power |
|---|---:|---:|---|
| 10% | 337 | 78 | None feasible. Maximum power is 2.8%. |
| 15% | 498 | 122 | None feasible. Maximum power is 13.9%. |

For reproducibility, let the number of discordant pairs D follow a binomial distribution with sample size n and probability q. Given D, the number of C wins follows a binomial distribution with D trials and probability (1 + gain / q) / 2. Sum the probabilities of the two equal rejection tails under this alternative, weighted by the probability of each D. The rejection tails each have probability at most 0.025 under equal odds. At least six discordant pairs are needed even when every disagreement favors C. The upper bound on power at n = 24 is therefore the probability of six or more disagreements. If the observed pilot disagreement is unstable, plan over a range of plausible values.

## 4. Measure the guard without changing decisions

**Shadow mode allows read-only expansion.** In the 135-file example the analysis would proceed and display a warning beside the normal result. Log the proposed pause, original seed, file count and baseline workflow. The warning does not suppress candidates, add a blocking unknown, change authorization or trigger a new approval gate. Existing scope, clarification and human approval rules still apply. That example already required clarification. Record the unassisted decision before showing a warning to anyone adjudicating correctness.

First count baseline proceed decisions among all consecutive pilot requests. Then count the subset with an independently correct baseline seed. Report both fractions with their denominators. The six selected examples yielded 0 of 6 proceeds, so they provide no usable traffic forecast. Keep the guard advisory if there are no eligible cases.

For a later safety study, count a wrongful pause when the guard would stop an otherwise proceeding, independently correct request. With zero such events, the exact one-sided 95% upper bound is 1 − 0.05^(1/n). It falls below 2% at 149 **eligible** independent requests. This is outside the exploratory pilot. With any events, recalculate the exact bound using their count.

| Share of all requests eligible | Expected requests to collect 149 eligible cases |
|---|---:|
| 10% | 1,490 |
| 25% | 596 |
| 50% | 298 |

Estimate the eligible share from actual traffic before funding that study. These are expected volumes, not a guarantee. A decision to enable blocking would also require evidence of fewer wrong expansions.

## 5. Set a cost margin before measuring

Use W03 to record all attempts, retries, cache traffic, tool calls, compute, verification and reviewer minutes. Report initial indexing separately. Charge abandoned attempts to the same arm. Apply one agreed price schedule and labor rate to both arms. Divide total recurring cost by accepted changes in each arm.

The proposed non-inferiority margin is **10%**. The upper one-sided 95% confidence bound for C cost per accepted change divided by A cost per accepted change must be at most 1.10. Resample whole paired tasks together, grouping related tasks by change, and recompute the ratio in each of 10,000 bootstrap replicates with a recorded seed. Report the 95th percentile, raw totals, acceptance counts and reviewer time. Treat missing metering, zero denominators, too few independent groups for stable inference or retrieval-only runs as inconclusive. Do not discard undefined replicates to claim a pass. This margin limits tolerated overhead. It does not demonstrate savings.

## 6. Resolve shared file ownership before testing W05

**One open editing task per file in a shared checkout.** Two tasks may read the same file. Before allowing a write, reserve its canonical repository-relative path for one task in an atomic operation. Apply the same rule without Git. Track both paths on rename. Block the second writer before editing. It must wait, then refresh its baseline and obtain any required review. If a reservation is stale or a file changes outside its owner, pause for reconciliation. Never infer authorship from a hash.

Test that an unrelated file remains writable, the second writer is refused even on different lines, and a completed task releases its reservation. Recheck provider, contract and dependency changes even when a caller’s file is unchanged. Preserve the original snapshot and show added and removed dependencies on amendment. Do not accept edited contents as the original baseline during an upgrade.

### Comparing ordinary work, the kit and conditional SCIP

Use `node audit/pilot.cjs --controlled < records.json` for the three-arm
comparison. Keep the existing lifecycle schema. In this mode only, A identifies
ordinary development, C the default kit and S the conditional provider. Submit
one row for each arm of each case with unique complete session records and
a provider charge ledger. See `controlledSample()` in pilot.test.cjs for a
synthetic schema example. Every case must bind the same stack, revision,
model and label digest across all arms. The host verifies those facts, unseen
status, isolation and human acceptance. Include the complete investigation
duration in meter.investigationMs and count all attempts, including retries.

At least six independent stories across two stacks are required for this
comparison. Report aggregate tokens and investigation time divided by accepted
changes in each arm. Zero accepted changes or missing controls cannot support a
savings claim. Harm stops the comparison. A complete calculation remains subject
to the release owner's review. Keep earlier pilot controls and their arm names
separate from this experiment.
