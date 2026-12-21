---
description: Brownfield context builder — turn a requirement, bug fix, feature or refactor into a Context Manifest and one change document (task, impact analysis, risk-based workflow, change plan) for change-agent, reviewed in a fresh context before anyone approves it. Writes no code itself; a fast-track result continues into /implement-change.
argument-hint: "<task text | path/to/task-file> [id=<task-id>] [service=<name>] [mode=analyze] [story=action|compact] [seed=<symbol|field|topic> ...]"
---

# /build-context

Task: $ARGUMENTS

## Objective
Build the evidence-backed context for **one** task on existing code: Context Manifest → impact analysis (Direct,
Transitive, Runtime, Data, Regression) → risk → workflow → change plan, all in one review document `change.md`
(the manifest YAML beside it is the tools' evidence). A fresh-context reviewer reads the document before a person
does. Hands off to `/implement-change`: on `fast-track` in the same run, on every other workflow after the human gate.
Does **not** write product code, tests, contracts or config itself.

## When to use
Every requirement, bug fix, feature or refactor on an existing service, before any code change (rule 40).
`mode=analyze` for "what would this touch?", estimation and triage: same analysis, no code path.

## Runtime Inputs
- Required: task text, or a path to a file containing it.
- Optional: `id` (ticket id; default `CR-<YYYYMMDD>-<slug>`), `service` (default: inferred), `mode=analyze`,
  `seed=` known symbols/fields/topics (e.g. `seed=domain.update_order seed=discount_cents`).

- After `/prepare-story`, pass the same task ID and change file. Use `story=action` or `story=compact` only on request. The story option selects the search text. Keep the original request and all accepted decisions.

## Use Agents
The main session plays the orchestrator role (`.claude/agents/orchestrator-agent.md`, brownfield rows) and runs the
steps below. Everything inside step 1 (intake, freshness, manifest runs, seed refinement, impact, risk, plan, DoD)
is defined once, in `.claude/agents/context-builder-agent.md`; this file does not repeat it.

1. Launch the registered subagent `context-builder-agent` with the task, `id`, `service`, `mode`, optional `story` and `seed`s.
   `clarify` questions and anything else that needs the user come back to the main session, which asks.
2. **Goldfish review** (below) when the effective workflow is `fast-track`, `plan-approve-execute` or `guarded`.
3. `fast-track` and no `blocking` goldfish finding → continue with `/implement-change <id>` in this run (below).
   Every other case → report (Next command) and stop at the gate.

## Enforce Rules
40 (change governance; 40.8 is this command's intake-safety procedure) and 22 (provenance). Of rule 10 only this
applies, so it need not be loaded: the audit is one row under `## Command audit` in `decision-ledger.md`, and
harness-updater runs because the command is phase-changing. No secrets or PII in any artifact.

## Execution Policy
Plan → Act → Observe → Reflect, max 3, inside context-builder-agent. Stop after iteration 1 if its DoD passes.

## Clarification Protocol
Resolve before ask (code, graphs, docs). Remaining gaps → manifest `unknowns`. Workflow `clarify` → finish with
`Status: Clarify` and a numbered question list for the requester; do not guess.

What the user is told when confidence is low is computed by the tool (`confidence.next_actions`, rendered in
`change.md` → *What to do next*); never improvise another list.

| Unknown | How it closes | Who |
|---|---|---|
| `answerable: true` (new concept, new query parameter, field lineage) | the person answers; the answer, `answered_by` and `date` go in `artifacts/changes/<id>/clarifications.yaml` (the tool creates the file with one empty entry per question) | requester |
| every other unknown | evidence only: characterisation tests + `scripts/run_tests.py`, `/refresh-context`, a narrower `seed=`, a fixed contract. The unknown's text names the fix | developer |

The main session asks the answerable questions (one per `key`), writes each answer into `clarifications.yaml` in
the person's own words with their name, and runs `/build-context <id>` again with the same seeds. It never fills
an answer the person did not give, and never answers an evidence-type unknown (rule 40.2).

## Goldfish review (fresh context, before the gate)
Why and what it may change: rule 40.16. The main session's part:

1. **Launch** the registered subagent `goldfish-reviewer` with exactly this launch text and nothing else:

       Document: artifacts/changes/<id>/change.md
       Task id: <id>

   No summary, no opinion, no hint of what to look for. Not launched for `clarify` and `analyze-only`.
2. **Fix round, once, only for a `blocking` or `major` finding.** Send the reviewer's output, verbatim, as a message
   to the `context-builder-agent` run of step 1 (it still holds the manifest, plan and code, so it reads nothing
   again); if that run can no longer be continued, launch `context-builder-agent` again with the task id and the
   output (its *fix round* mode). The reviewer is not launched again on the corrected document.
3. **No fix round** (verdict `CLEAR`, or `minor` findings only): the main session fills `## Goldfish review` in
   `change.md` from the template, copying the verdict, the `Read` line and each finding verbatim with the resolution
   `open: minor, for the approver`.

## Fast-track continues into implementation
When the effective workflow is `fast-track` after the goldfish review (no `blocking` finding, plan `Status: Ready`),
the main session reports the result in one line and carries out `/implement-change <id>` (read
`.claude/commands/implement-change.md` and follow it) in the same run. A person still reviews the diff afterwards,
and nothing is committed. To get a plan with no code, run `/build-context ... mode=analyze`.

## Definition of Done
- [ ] context-builder-agent's Definition of Done met (`change.md`, `context-manifest.yaml`, `decision-ledger.md`)
- [ ] Goldfish review run with the fixed launch text (not for `clarify` / `analyze-only`); every finding and its
      resolution under `## Goldfish review` in `change.md`
- [ ] User told the Next command

## Required Output
`artifacts/changes/<id>/`: `change.md`, `context-manifest.yaml`, `decision-ledger.md` (the command audit is a ledger
row). Preserve any `clarifications.yaml` from intake. The initial manifest creates `baseline.json` in every checkout.

## Next command

Report to the user: primary + impacted services, confidence, risk, workflow, top unknowns, and the gate:

> ✅ `/build-context` complete — `<id>`: confidence **<x>**, risk **<level>**, workflow **<workflow>**.
> **Next command:**
> - `fast-track` → nothing to type: the run continues with `/implement-change <id>`
> - `plan-approve-execute` / `guarded` → human writes `Approved by <name> <YYYY-MM-DD>` in the **Approval** row of `change.md` → Decision (`guarded`: also the **Owner sign-off** row, every impacted service), then `/implement-change <id>`
> - plan `Status: Pending Approval` → human approves the listed assumptions with the plan (rule 40.9)
> - `clarify` → the steps in `change.md` → *What to do next*, most valuable first: answer the open questions (recorded in `clarifications.yaml`), supply the evidence the other unknowns name, then `/build-context <id> …` again
> - `analyze-only` → no code path: the run used `mode=analyze`, or `brownfield.enabled_services` is set and does not list a must-change service (split the task per service, or a human adds the service)
