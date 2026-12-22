# F3 and W07 — from ranked candidates to proposed starting points

**Decision** — Keep the HTTP experiment off by default. On 16 constructed DolphinScheduler requests the expected handler appeared in 14 action-based discovery results. Five were already selected. Nine more are **unconfirmed proposals** and all nine stopped for review. This test does not establish automatic accuracy, safe edits, cost savings or production readiness. See the [pilot setup](../../docs/STORY-INTAKE.md#optional-http-entry-experiment).

## Results

Every row covers the same 16 requests. G uses title and confirmed action. E uses title, action, surface and examples. The clean control removes generated intake labels from lexical matching and prevents phrases crossing separate answers. The route arm adds code-backed entry selection and bounded inspection of possible callees.

| Input and procedure | Expected handler among seeds or proposals | Requests containing controller file | Proposed file entries | Clarify |
|---|---:|---:|---:|---:|
| G existing | 5 | 10 | 852 | 13 |
| G clean control | 5 | 9 | 701 | 8 |
| G route pilot | 14 | 15 | 178 | 12 |
| E existing | 3 | 7 | 1,101 | 16 |
| E clean control | 3 | 7 | 1,095 | 16 |
| E route pilot | 11 | 11 | 623 | 16 |

- G gained cases 01, 06, 07, 08, 09, 11, 13, 14 and 16. No existing expected seed was lost. Case 04 (project pagination) and 15 (audit filtering) remain unresolved. Inspect the pagination and filter requirements before choosing among similar operations. Both still clarify.
- E gained eight and lost none. Cases 02, 04, 06, 08 and 15 missed. More confirmed text still affects lexical matching and cross-service disagreement. Use G first for the next supervised experiment.
- G had 79.1% fewer proposed file entries than the existing arm and 74.6% fewer than the clean control. The figures sum manifest file counts across requests including paused runs. Review-only paths are separate. G showed 77 review slots in total including 17 possible callees. E showed 76 including 16 possible callees. Every new proposal had at least one callee to inspect. No more than five inspection slots were used per request. No owner has validated the required dependency set. A smaller list may hide misses.
- Relative to existing G, cases 03 and 12 moved from clarification to plan approval, and 11 moved in the other direction. None went to fast-track. Check these workflow changes against owner intent before expansion. The clean control alone missed a controller previously present and changed clarification rates. It is also confined to the opt-in pilot.

## What changed

A lexical hit could keep a stronger service out of consideration. An intake key such as `accept_1` could turn into a new technical identifier. Removing all labels in an early trial also joined “queue” and “list” across a field boundary. Another early rule chose a global token listing instead of a single user's because it ignored “user”. These cases informed the implementation and cannot serve as independent validation.

The experiment considers at most ten existing candidate records. It requires a matching definition, file, line range, source route and operation, sufficient word overlap with the action including method evidence, and a unique best result. It retains qualifiers ahead of generic verbs, skips conflicting HTTP actions and rejects duplicate source bindings. Explicit seeds, service hints, named technical anchors and existing blocking service disagreements take precedence. No repository-specific service suffix or controller class name is required. The matching heuristics assume English and code-derived HTTP routes. Other stacks and request types remain unqualified.

If the proposal would change the starting point, the kit runs a focused analysis, preserves old matches for comparison, and blocks editing pending confirmation. The reviewer must check the full request and other affected layers. Graphify call paths can surface at most two implementation candidates within the existing five inspection slots. They must already be ranked or share the method name. This uses at most three call hops. Treat inferred calls as leads.

## Reproduction and limitations

The [original cases](../story/cases.csv), [default records](../story/pipeline.csv), [new records](results.csv) and [test output](checks.txt) are available. Run `python audit/selection/score.py` from the repository root to check balance, gates and paired outcomes. The single expected handler per case favors server-side work. Inspect false positives on UI-only, event and database changes with new labels.

Use the [isolated Linux fixture instructions](../story/README.md#verification) with the same 256-token int8 adapter, model, Graphify and FAISS. Enable `brownfield.semantic.story_entry: true` in that fixture only. Refresh after changing configuration. The actual route run uses the installed analysis. The clean control stubs only the proposal function. Setup and native application suites are separate from the replay.

```sh
(cd "$APP" && python tools/context/refresh.py --stale)
python audit/selection/replay.py "$APP" clean route > paired.csv
python audit/selection/score.py paired.csv
python audit/story/replay.py "$APP" > ranks.csv
cmp ranks.csv audit/story/results.csv
```

The refreshed three-target graph reused 4,207 vectors. All 112 original search rows matched. With the pilot off, all 64 original pipeline rows matched except for elapsed time. In a separate installed CLI exercise, discovery proposed `AccessTokenController.queryAccessTokenByUser` at rank two and kept the original DAO match visible. Discovery wrote no baseline. The initial manifest required clarification. An explicit service and seed then preserved the baseline, the four-file scope and the security gate, routing the task to guarded review. This assisted check is excluded from automatic scoring.

Before adoption, use the [owner pilot](../pilot.md) with untouched requests, real service boundaries, required consumers, reviewer time and provider charges. Keep a changed workflow that bypasses needed clarification or any newly missed critical dependency as a stop condition.
