---
description: Implement one approved brownfield plan with tests, scope checks, independent review, repair and human diff review.
argument-hint: "<task-id>"
---

# /implement-change

Task id: $ARGUMENTS

The main session follows the brownfield contract in `.claude/agents/orchestrator-agent.md`.
Use rules 00, 02, 05, 07, 09, 10, 22, 23 and 40. Follow the brownfield-context and plan-as-input
skills and the existing ledger, review, test and audit templates.

## Before implementation

Require the reviewed `artifacts/changes/<id>/` plan, manifest, original `baseline.json` and ledger.
Return missing or stale context to `/build-context`. Apply the stricter workflow (rule 40.3).
Refuse `clarify`, `analyze-only`, disabled must-change services and incomplete plan review.

Only `Status: Ready` is executable. A human's dated approval of the plan and its assumptions
releases `Pending Approval` under rule 40.9. For `plan-approve-execute` or `guarded`, require
`Approved by <name> <YYYY-MM-DD>` in the Decision **Approval** row. For `guarded` also require
a dated **Owner sign-off** for every must-change and impacted target, including shared code.
Record the **Implementer** before guarded review and set an optional **Approval expires** date
(`YYYY-MM-DD`) before requesting the digest. Never fill those rows or infer consent.
Read `python tools/context/workflow.py ID --decision` for current status. Where human approval is
required, the human enters the matching SHA256 under **Review digest** in Decision alongside
their dated approval. This command grants no permission. Verify local owner authority and
expiry against the approved project policy. Reject self-approval and stale or missing sign-offs.
Recheck whenever the scope, owner, implementer, expiry or plan changes. A status command
returning exit 0 means the record was read. It cannot grant approval or waive any check.
A fast-track continuation from `/build-context` still passes these checks.

For a typed file proposal also verify the externally approved `--check-plan` digest used with
`--reviewed-scope`. For a dependency-only amendment use the approved amendment digest.
Do not substitute a handoff hash, a recovery receipt or an unrelated approval.

## Execution and independent review

1. Check dispatch settings before every launch. Run `change-agent` with the ID. Its execution loop
   defines the gate, manifest freshness and semantic checks, write reservations, tests first,
   ordered implementation and validation. Require `/refresh-context <id> --tests` and scope verification
   after the last edit, every required check and evidence under `## Verification`.
   Require `python scripts/run_tests.py --verification --task ID` to return 0. Nonzero, deferred
   or missing evidence cannot count as passed. Without Git provide reviewers access to a trusted
   pre-edit source snapshot or a verifiable patch. Hashes alone leave a blocking comparison gap.
   Never weaken tests, coverage or contracts. Stop on a missing decision and ask the requester.
2. On "ready for review", launch `change-judge` and `code-review-agent` in separate fresh contexts
   with exactly `Task id: <id>`. For guarded changes also launch `security-agent` independently
   with the same line and `Mode: change` on the next line. Give no other context. Reviewers inspect
   the original artifacts and diff themselves and write no files. Only the main session launches them.
3. Send findings verbatim to the change agent. Require its `### Reviews` record. Repair only from
   failed checks or findings, at most three rounds or the lower requested `repair_budget`.
   Repeat refresh, validation and fresh reviews after each repair. Escalate unresolved gaps to
   `needs_human`. Scope drift stops work for amendment and independent approval of the cumulative
   dependency proposal. Use only its externally approved digest with `--reviewed-scope`.
   Stricter workflow or risk voids previous approvals.
4. Require judge PASS, no blocking code review findings, guarded security PASS and the full
   change-agent Definition of Done. Have the change agent close the ledger, record the episode
   and run `python tools/context/refresh.py --check --task <id>`. Require exit 0. On stale inputs
   repeat refresh and validation. Preserve the original baseline, clarifications and approvals.

## Closure

Run `python tools/context/evaluate.py change <id> --write` in the main session. Report exit
0 PASS, 1 ATTENTION or 2 FAIL. For each FAIL or WARN record cause, owner and fix under
`### Judgement` in `## Evaluation`. Never edit tool scores or backfill evidence. Verify the command
audit and harness. After closure, release reservations with
`python tools/context/manifest.py --release-files <id>`. Keep claims on interruption.
Reconcile abandoned edits with the owner before release. Other tasks recheck freshness and baseline.

Report the ID, checks, findings, scorecard, recall and precision. Require human diff review before
merge for every workflow. Never present a blocked or incomplete change as passed.

## Optional phase journal

When `brownfield.phase_policy` is configured, run `python tools/context/workflow.py <id> --status`
before work. After approval, use `--begin PHASE --reserve MICROS` before dispatch. Reconcile
pending attempts without replay. Require the actual model to match and enforce the smaller
of the approved reservation and provider cap. Record actual charges with
`--finish PHASE --token TOKEN --spent MICROS`. The order is baseline, implement, verify, review,
close. Finish review with `--repair` to insert repair, verify and fresh review. Stop on nonzero
exit. Keep the journal and sign-offs. Only explicit `brownfield.harness: false` disables the
optional harness update. The ledger, verification, evidence and human gates still apply.
