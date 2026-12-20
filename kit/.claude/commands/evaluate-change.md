---
description: Brownfield final evaluation of ONE change request — scores the evidence trail (manifest, impact analysis, plan, ledger, verification, audit) and the manifest's prediction accuracy (scope recall/precision, fast-track incidents) with tools/context/evaluate.py. /implement-change runs this scorecard itself; use the command for a clarify / abandoned CR, or to score a change again.
argument-hint: "<task-id>"
---

# /evaluate-change

Task id: $ARGUMENTS

## Objective
Record under `## Evaluation` in `artifacts/changes/<task-id>/change.md` a deterministic scorecard from
`tools/context/evaluate.py change --write` plus a short judgement. Evaluates **how well the brownfield path worked for this change**, not the code itself (that
was change-judge / code-review-agent in `/implement-change`). Writes no product code.

## When to use
| Situation | Command |
|---|---|
| `/implement-change` finished | nothing: it wrote the scorecard as its last step |
| The episode was re-recorded, or a lesson was added, after `/implement-change` | **`/evaluate-change <id>`** (replaces the scorecard) |
| A CR ended in `clarify` or was abandoned | `record_episode.py <id> --outcome clarify` (or `abandoned`), then **`/evaluate-change <id>`** |
| End of a pilot / sprint, many CRs | `/evaluate-pilot` |

## Runtime Inputs
### Required
- `artifacts/changes/<task-id>/context-manifest.yaml`

### Expected (missing ones are findings, not blockers)
- `change.md` (with `## Task text`, `## Impact analysis`, `## Change plan`; the older `task.md` +
  `impact-analysis.md` + `change-plan.md` layout is accepted), `decision-ledger.md`, a filled `## Verification`
  section in `change.md` (executed workflows; a `verification.md` from an older kit is accepted)
- an episode line in `artifacts/memory/episodes.jsonl` (`tools/context/record_episode.py`)
- a command audit: rows under `## Command audit` in `decision-ledger.md` (or `artifacts/audit/*<task-id>*.md` from an
  older kit)

## Use Agents
Runs in the main session; no subagent is launched (the scorecard is tool output, the judgement is a few lines).
Write scope: the `evaluation` entry in `.claude/scope.yaml` (`artifacts/changes/*/change.md` and `decision-ledger.md`).

## Role files (carried out by the main session)
`.claude/subagents/audit-trail-writer.md`

## Execution order
```
python tools/context/evaluate.py change <id> --write      # scorecard -> change.md, ## Evaluation (generated block)
  exit 0 PASS | 1 ATTENTION | 2 FAIL
 -> read the scorecard; for every FAIL / WARN finding append one line under `### Judgement`, below the
    generated block: cause + owner + fix
    (e.g. "missed file X: seed missing from manifest -> next time --seed svc:sym; lesson recorded")
 -> if the scorecard shows a miss and the episode has no lesson: ask the human for one, then re-record the
    episode (record_episode.py appends; evaluate.py uses the last line per id)
 -> command audit row in decision-ledger.md (## Command audit)
```

## Enforce Rules
00, 09, 10, 22, 40

## Command-Specific Hardening
- The scorecard section is tool output: never hand-edit numbers or verdicts. The judgement is appended below it.
- A FAIL is not waived here. A fast-track incident (a fast-track change that failed or changed files outside the
  manifest) is reported to the human and recorded as a lesson; it counts against the pilot exit gate.
- Do not "fix" findings by back-filling artifacts after the fact (e.g. writing a Verification section for checks that were
  not run). Missing evidence stays missing.

## Definition of Done
- [ ] `## Evaluation` scorecard written by the tool, judgement appended below it, exit code reported
- [ ] Every FAIL / WARN has cause + owner + fix
- [ ] Command audit row in `decision-ledger.md`

## Next command
> ✅ `/evaluate-change <id>`: **<PASS | ATTENTION | FAIL>** (recall <r>, precision <p>, review precision <rp>).
> **Next:** the next `/build-context`, or `/evaluate-pilot` at the end of the pilot.
