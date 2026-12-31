---
description: Brownfield code change — implement a task from its finalized Context Manifest and change plan (from /build-context), with risk-based gates, regression across impacted services, judge + repair loop, ledger and memory.
argument-hint: "<task-id>"
---

# /implement-change

Task id: $ARGUMENTS

## Objective
Implement the change plan in `artifacts/changes/<task-id>/change.md` inside the manifest's blast radius, prove it with the manifest's
regression set, and update system intelligence. Does **not** build context (that is `/build-context`).

## When to use
On `fast-track`, `/build-context` carries this command out itself in the same run (rule 40.16); nobody types it.
Otherwise: after `/build-context` produced `Status: Ready` (or `Pending Approval`, once a human approved it: rule 40.9), and — for `plan-approve-execute` / `guarded` — after a human wrote
`Approved by <name> <YYYY-MM-DD>` in the **Approval** row of `change.md` → Decision (`guarded`: also the
**Owner sign-off** row, one entry per impacted service).

## Runtime Inputs

### Required
- `task-id` with `artifacts/changes/<task-id>/{context-manifest.yaml, change.md}`

### Optional
- `repair_budget` (≤ 3)

At closure, after reviews and all repairs, release this task's local reservations with
`python tools/context/manifest.py --release-files <id>`. Keep claims during interruptions. For an abandoned
task reconcile edits with the owner before release. Another task must recheck freshness and its baseline first.

## Use Agents
The main session plays the orchestrator role (`.claude/agents/orchestrator-agent.md`, brownfield rows) and launches,
in this order:
1. `change-agent` — gate, freshness, tests first, implementation, refresh + scope check, required checks,
   `## Verification` in `change.md`; it returns "ready for review".
2. the independent reviewers, each as its own subagent in a fresh context: `change-judge`, `code-review-agent`,
   and `security-agent` (mode `change`) when the effective workflow is `guarded`. The launch text of each is
   exactly `Task id: <id>` (for security-agent `Task id: <id>` and `Mode: change`) and nothing else: never
   change-agent's summary, never an opinion about the diff. They find the artifacts and the diff from the id.
   They write no file: their verdicts and findings come back to the main session.
3. `change-agent` again — with the reviewers' findings (repair, max 3 rounds, reviewers re-run each round), or to
   close when every review gate is met.

A subagent cannot launch subagents, so change-agent never calls the reviewers and never judges its own diff. A human
gate or question reached inside a subagent is returned to the main session, which asks the user.

## Role files (carried out by change-agent itself)
`.claude/subagents/`: decision-ledger-writer → audit-trail-writer → harness-updater. These are instructions the agent
reads and follows, not agents that can be launched.

## Execution order
```
load manifest + plan (plan-as-input)
 → GATE: refuse unless rule 40 pre-code gate for workflow.selected is met
 → FRESHNESS: python tools/context/refresh.py --check --task <id> (all artifacts and affected tests, see change-agent step 2); refuse if manifest files changed since
             task.commit, or the manifest has no seeds.semantic_search.ran: true (rebuild it with /build-context)
 → reserve planned writes including tests and rename paths via manifest.py --reserve-files (change-agent step 2)
 → tests first (characterisation for touched uncovered symbols, failing tests for ACs)
 → implement plan steps (manifest files only; scope drift → stop, scope-change request:
     manifest.py --amend <id> --add-seed <...> --reason "<evidence>", rule 40.4; a stricter amended workflow or
     risk voids earlier approvals. For an amendment obtain independent approval of the cumulative
     dependency proposal and pass its externally recorded digest to --verify-scope with --reviewed-scope.
     A local proposal digest is never evidence that a reviewer accepted it.)
 → /refresh-context <id> --tests   (refresh.py --stale --tests --task <id>, then manifest.py --verify-scope <id>;
                                    exit 4 = scope grew → scope-change request via --amend before validating)
 → run workflow.required_checks → change.md `## Verification` (results + refresh snapshot; --verify-scope has
     already written the scope check block there)
 → change-agent returns "ready for review"; the main session launches change-judge + code-review-agent
     (+ security-agent if guarded) as separate subagents
 → repair loop from findings only (max 3) → needs_human; every repair edit → /refresh-context <id> again, then
     the reviewers again
 → decision-ledger-writer → python tools/context/record_episode.py <id> --outcome … --lessons "…"
 → CLOSE GATE: python tools/context/refresh.py --check --task <id>   (exit 0: nothing changed since the last refresh;
                                                            exit 2 → /refresh-context again, then re-validate)
 → SCORECARD (main session): python tools/context/evaluate.py change <id> --write   (exit 0 PASS | 1 ATTENTION |
     2 FAIL) → change.md `## Evaluation`; for every FAIL / WARN finding one line under `### Judgement`:
     cause + owner + fix. The numbers are tool output: never hand-edit them, never back-fill missing evidence
```

## Enforce Rules
00, 02, 05, 07, 09, 10, 22, 23, 40

## Use Templates / Skills
`.claude/skills/brownfield-context/SKILL.md`, `.claude/skills/plan-as-input/SKILL.md`,
`.claude/templates/decision-ledger-template.md`, `.claude/templates/code-review-template.md`,
`.claude/templates/test-results-template.md`, `.claude/templates/audit-trail-template.md`

## Execution Policy
Plan → Act → Validate → Refine, max 3. Stop when iteration 1 Validate passes.

## Clarification Protocol
Unknowns the plan does not resolve → stop that step, ask, record in the ledger. Never guess business behaviour.

## Command-Specific Hardening
- **Refuse** when: no manifest; plan not `Ready` (`Pending Approval` with the **Approval** row filled by a human
  counts as `Ready`, rule 40.9); workflow `analyze-only` or `clarify`; approval missing for
  `plan-approve-execute`/`guarded`; `brownfield.enabled_services` lists services and a `services.must_change`
  service is not in it (rule 40.10); manifest stale.
- Only manifest `files` + their tests may change (change-judge enforces).
- Contracts regenerate only when the plan says so (the repo's contract tool, then `brownfield.checks.contracts`).
- Never weaken tests, coverage gates, or contracts to pass.

## Definition of Done
- [ ] Gate honoured (or refused with reason)
- [ ] Tests for every AC; characterisation tests for touched uncovered symbols
- [ ] All `workflow.required_checks` green, incl. impacted services' suites; e2e when cross-service
- [ ] change-judge PASS; code review no blocking findings; security PASS when guarded
- [ ] `/refresh-context` after the last edit: exit 0, scope check within scope (or amended); `refresh.py --check --task <id>` exit 0 at close
- [ ] `## Verification` in `change.md`, completed `decision-ledger.md`, episode appended
- [ ] `## Evaluation` scorecard in `change.md` written by the tool; every FAIL / WARN has cause + owner + fix
- [ ] Command audit row under `## Command audit` in `decision-ledger.md`; harness updated

## Required Output
Code + tests; `## Verification` (checks, scope check, and the reviewers' verdicts and findings under `### Reviews`),
`## QA test cases` when QA cases are configured, and `## Evaluation` in `artifacts/changes/<id>/change.md`; ledger
with its command audit row; `artifacts/memory/episodes.jsonl` line. No other file is written for the change: the
change folder stays `change.md`, `context-manifest.yaml`, `decision-ledger.md`.

## Next command

> ✅ `/implement-change` complete — `<id>` judged **PASS**, checks green, episode recorded, scorecard
> **<PASS | ATTENTION | FAIL>** (recall <r>, precision <p>).
> **Next:** human diff review, then the next `/build-context`.

## Resuming a journaled change

When `brownfield.phase_policy` is configured, the orchestrator uses `python tools/context/workflow.py <id>
--status` before work. After the existing approval gates and before dispatch, run the same command with
`--begin PHASE --reserve MICROS`. Check the returned model against the actual role. Stop on mismatch.
Use the smaller of the approved reservation and the provider's enforced cap. A pending phase means reconcile
the interrupted attempt, never rerun it automatically. On success record `--finish PHASE --token TOKEN
--spent MICROS` with actual charges. The order is baseline, implement, verify, review and close.
A review requesting fixes adds `--repair` at finish, followed by repair, verify and independent review.
Stop on nonzero exit. A journal does not authorize an edit or replace independent human approval.
If `brownfield.harness` is explicitly false, omit the optional harness update. Retain the decision ledger,
verification and evidence checks.

### Dispatch limits

Start each role with `python tools/context/workflow.py ID --handoff ROLE` for its decision and
review evidence. Keep the complete plan, manifest and diff independently accessible to each reviewer.
The host must apply the returned model and max_output_tokens before dispatch. If an explicit cap
cannot be enforced, stop and resolve with the operator. Match the per-call receipt using the same
command with `--usage RECEIPT_JSONL` and the exact configured provider model. A failed check stops
the next dispatch. Multiple calls require separate checks and reconciliation with the session total.
Keep the full phase journal and all sign-offs. Never pass a builder delta to an independent reviewer.
