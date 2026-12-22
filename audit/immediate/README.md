# Immediate backlog review

Keep HTTP story selection opt-in. This Linux replay reuses 16 constructed requests that informed the changes. Each has one expected server handler. The results measure whether a reviewer can see that handler among seeds or proposals. They cannot establish production accuracy, complete impact or lower cost per accepted change.

## What changed

| Discovery over the same 16 requests | Expected handler present | Of those, review proposals | Controller file present | Proposed file entries | Review paths | Paused for clarification | Output bytes |
|---|---:|---:|---:|---:|---:|---:|---:|
| Previous action pilot, 8ef836b | 14 | 9 | 15 | 178 | 77 | 12 | 47,065 |
| Updated action pilot | 16 | 11 | 16 | 153 | 78 | 16 | 46,239 |
| Updated compact pilot | 14 | 11 | 14 | 357 | 77 | 16 | 45,429 |

**Selection.** Five action cases already included the expected handler. The two gains were proposals. In case 04, separately ranked project service methods supported the paginated project handler. In 15, a ranked static UI caller supported the audit list handler. Matching a client name alone is insufficient. A tied shortlist asks about the distinguishing records or filters before expanding. In full analysis, ordinary inferred choices can also require confirmation. Cases 02, 03, 10 and 12 now pause. No reviewer timed these pauses. Compact input still misses 06 and 08 with conflicting service evidence. Keep those conflicts visible. The [earlier ranking study](../story/README.md) measured a different outcome, with 11 action hits in the first three ranks. No model or ranking change is claimed.

**Impact.** In the HTTP pilot a single proposed or explicitly seeded route can expose static callers and possible downstream XML statements. These paths are for inspection only. The check considers the entry and mapped methods within two hops, up to 16 methods in total. It tries direct imported Java receivers and one DAO implementation step for like-named methods in at most three adapter services. Inherited generic mapper dispatch remains inferred. Ambiguity, missing static calls, truncation and dynamic SQL can raise a major warning. At most five paths enter the review list. Check the manifest for additional detail and the original matches before editing.

Three source spot checks on the same fixture illustrate the limits.

- Case 01 has a UI function named `queryAccessTokenByUser` at `dolphinscheduler-ui/src/service/modules/token/index.ts:38`. It calls the global `GET /access-tokens`. The handler under review serves `GET /access-tokens/user/{userId}`. Treat the UI function as a conflict.
- Case 04 leads from `ProjectServiceImpl.queryProjectListPaging` through `ProjectDaoImpl` to `ProjectMapper.queryVisibleProjectListPaging`. Dynamic SQL still needs verification. A separate installed CLI shortlist and explicit-seed discovery surfaced the handler, one caller and three possible mapper statements.
- Case 15 leads from `AuditServiceImpl.queryLogListPaging` to `AuditLogMapper.queryAuditLog`. The mapper evidence does not establish all affected consumers or tests.

These checks are self-assessed. A smaller file count can hide missing work. No required-file set was independently labelled. Other stacks, runtime dispatch, generated SQL, external dependencies and native application behavior remain unqualified.

**Cost.** The action comparison dropped 25 proposed file entries and 826 UTF-8 discovery bytes (1.8%). Eight reports grew. One additional review path was displayed. Each analysis recorded one semantic query, with no extra embedding pass for tie resolution. Running a separate shortlist adds another search. Observed analysis and rendering times summed to 27.9 s before and 29.6 s after. Cache state and execution order varied. This is one timing sample. The CSV counts semantic queries under `calls` and excludes startup, refresh, implementation, review and tests. The updated [session meter](../lifecycle.md#reconcile-final-sessions-with-provider-charges) was tested with synthetic transcripts and receipts. No provider invoice, timed owner review or accepted changes were available. The paired cost decision remains inconclusive.

## Reproduce

Use [the isolated fixture](../story/README.md#verification) at DolphinScheduler `6670934236f7799bcdc5c60011672eb16f237225` with only API, DAO and UI. Linux used Graphify 0.9.130, FAISS CPU 1.16.1 and the experimental BGE-small int8 ONNX adapter with 256 tokens. It bypasses the shipping loader. Set `brownfield.semantic.story_entry: true` in the fixture, refresh stale indexes and keep the same corpus. Install 8ef836b and then the updated kit into the disposable fixture, using the updated replay script in both cases. Run from the updated checkout with the adapter environment active.

```sh
# With the previous pilot installed
python audit/immediate/replay.py "$APP" action > before.csv
# After upgrading the fixture and checking its snapshot
python audit/immediate/replay.py "$APP" action compact > after.csv
# Verify the committed CSVs and the metering controls
python audit/immediate/score.py
node audit/immediate/meter.test.mjs
node audit/pilot.test.cjs
```

The scorer reconciles [before](before.csv) with the [published selection replay](../selection/results.csv) and checks [after](after.csv) against the frozen handler labels and limits. The replay checks for unchanged source state. See [story intake](../../docs/STORY-INTAKE.md) for operator guidance and [the register](../Stockflow-Review-Register.csv) for remaining acceptance checks.
