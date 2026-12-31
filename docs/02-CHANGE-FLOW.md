# 2. One change request, end to end

For every engineer. Every requirement, bug fix, feature or refactor on existing code follows this flow (rule 40).
"Small" changes too: the fast-track workflow is the cheap path for those.

```
/build-context "<request>"   ─►  artifacts/changes/<id>/  ─►  goldfish review  ─►  GATE (by workflow)  ─►  /implement-change <id>
                                                                                  fast-track: no gate, the run continues by itself
```

## Step 1: `/build-context` builds the evidence

```
/build-context "Customers can cancel an order until it ships"            # new id CR-<date>-<slug>
/build-context "JIRA-123: invoice tax is rounded wrong" id=JIRA-123
/build-context "What would renaming Order.status touch?" mode=analyze     # estimate / triage only, never code
```

What happens, and who does it:

| # | Step | Done by | Result |
|---|---|---|---|
| 1 | Intake, safety scan, product questions before refresh | task-intake-classifier and `manifest.py --triage` | `change.md` and `clarifications.yaml` |
| 2 | `refresh.py --check --analysis` on every service | tool | Refresh stale artifacts and list gaps in test coverage. |
| 3 | Discovery run: lexical + semantic seeds, graph expansion | `manifest.py --discover` (tool) | a compact seed report with line numbers and up to five inspection leads |
| 4 | Seed refinement: check the cited methods, resolve service disagreements and confirm the landing points (`--seed svc:symbol`), max 3 runs | context-manifest-builder | `context-manifest.yaml` + `change.md` blocks with `explicit_seeds`, written once |
| 5 | Impact: direct, transitive, runtime, data, regression, plus the consumer effect per edge | impact-analyzer | `change.md` impact block + builder assessment |
| 6 | Risk + workflow confirmed or **escalated** (never relaxed) | risk-workflow-selector | `builder_notes` |
| 7 | Plan + ledger, then the mechanical plan check (files exist and are in scope, every acceptance criterion has a step) | context-builder-agent, `manifest.py --check-plan` | `change.md` Decision + Change plan (`Status: Ready`, `Pending Approval` or `Clarify`), `### Plan check`, `decision-ledger.md` |
| 8 | Goldfish review: a reviewer that has seen none of the conversation reads the plan against the code | goldfish-reviewer; a fix round by context-builder-agent only for a blocking or major finding | `## Goldfish review` in `change.md`: every finding and what was done about it |

The goldfish reviewer is given the document path and the task id, nothing else. It checks, in order: does the plan
fit the code, can someone with no background follow it, could it be built without asking a question. It never
approves. It starts from the tool's plan check instead of repeating it, and on `fast-track` it skips the
comprehension check (no person reads that plan before the code). A `blocking` or `major` finding gets one fix
round by the builder, continued in the run that wrote the plan; `minor` findings are only listed for you. A
`blocking` finding means a person must approve the plan, even on a change that scored as fast-track.

Explicit seeds matter: the post-change scope check (`--verify-scope`) re-runs them, so a manifest built from lexical
seeds only cannot be scope-checked.

**Read the result.** Open `change.md` and read it top to bottom: summary and decision, task, impact analysis, change
plan. It is the only file a reviewer needs; the evidence details are folded at the end of its impact section. In the
manifest, look at:

- `confidence.components` and `confidence.critical_gaps`, not just `overall`. Overall is a heuristic, not a probability.
- `unknowns`: `blocking` means `clarify`; `major` items must be answered in the plan. `answerable: true` marks a
  question a person can settle; the others need evidence.
- `confidence.next_actions` (in `change.md`: *What to do next*): what raises each weak dimension, who does it and
  how much the score can gain.
- `services.impacted` and `dependencies.cross_service`: who else is affected.
- `risk.mandatory_gates`: contract, destructive data change, security-sensitive code.
- `## Goldfish review` in `change.md`: findings marked `open` are yours to judge before you approve.

## Step 2: the gate (chosen by the workflow, not by you)

| Workflow | Selected when | Before code | After code |
|---|---|---|---|
| `analyze-only` | `mode=analyze`, or `brownfield.enabled_services` is set and does not list a must-change service | no code: split the task or add the service to the list | none |
| `clarify` | confidence below `confidence.plan` (0.60), or a blocking unknown | no code: follow *What to do next* in `change.md` (below), then rerun `/build-context` | none |
| `fast-track` | confidence ≥ 0.80, risk low, no mandatory gate, no critical gap, no blocking goldfish finding | none: `/build-context` goes straight on to implement the change | human reviews the diff |
| `plan-approve-execute` | anything else up to medium risk | human writes `Approved by <name> <YYYY-MM-DD>` in the **Approval** row of `change.md` → Decision | human reviews the diff |
| `guarded` | high / critical risk, or a guarded gate | plan approved + **owner sign-off of every impacted service** (the **Owner sign-off** row of `change.md` → Decision: `<service>: <owner> <date>`) | security review + human diff review |

A contract, event payload, persistence or business-rule change is never fast-track, and a change that breaks a
consumer is always `guarded`: the builder escalates them (rule 40.3) on top of the tool's mandatory gates (rule 40.5).
`Status: Pending Approval` means the plan rests on assumptions: a human approves them with the plan (rule 40.9). Writing
`Approved by <name> <YYYY-MM-DD>` in the Approval row is enough; `/implement-change` then treats the plan as `Ready`.

## Step 3: `/implement-change <id>`

```
/implement-change CR-20261009-cancel-order
```

The change-agent:

1. **Refuses** if there is no manifest, the plan is not `Ready`, the approval is missing, any service that must
   change is not enabled, or the manifest is stale. Verify the [task checks](#keeping-context-fresh) before editing.
2. Writes **tests first**: failing tests for each acceptance criterion, plus characterisation tests for touched code
   that has no coverage. A test that passes before the change proves nothing, so it gets strengthened.
3. Implements the plan, editing only the manifest's `files` (+ `supporting_files` where the plan says) and their
   tests.
4. Runs **`/refresh-context <id> --tests`** to test affected suites and refresh changed artifacts, then
   `manifest.py --verify-scope <id>`. Exit 4 means the change grew beyond the manifest (a new consumer, file or gate);
   the agent then files a scope change (`manifest.py --amend <id> --add-seed ... --reason ...`), which recomputes risk
   and may need a new approval.
5. Runs every `workflow.required_checks` command and records the results under `## Verification` in `change.md`
   (the scope check of step 4 is already there, written by the tool).
6. Independent review: the change-agent hands over, and Claude Code's main session launches change-judge (diff vs
   manifest) + code-review-agent (+ security-agent if guarded) as separate agents, so the agent that wrote the change
   does not pass it. Findings go back to the change-agent; at most 3 repair iterations, then `needs_human`.
7. Records the episode: `record_episode.py <id> --outcome success --lessons "..."`. Future manifests that touch the
   same files show this lesson.
8. Close the change only when `refresh.py --check --task <id>` exits 0.
9. Scorecard: `evaluate.py change <id> --write` writes `## Evaluation` in `change.md`, and the agent adds a cause,
   an owner and a fix for every finding.

You then review the diff. The agent never commits or pushes.

## The scorecard

The last step of `/implement-change` writes it under `## Evaluation` in `artifacts/changes/<id>/change.md`:
evidence trail complete? scope recall/precision? fast-track incident? 
### What a change leaves behind

| Kind | Files | Keep? |
|---|---|---|
| The record of the change | `artifacts/changes/<id>/change.md`, `context-manifest.yaml`, `decision-ledger.md`; one line in `artifacts/memory/episodes.jsonl` | Yes. Commit them with the code, in the same pull request |
| A person's answers | `artifacts/changes/<id>/clarifications.yaml`, only when the change had questions for a person | Yes, with the record |
| Original baseline | `artifacts/changes/<id>/baseline.json` holds source hashes and dependencies for every task, including in Git checkouts | Preserve the original through scope review, amendments and protected release checks |
| Rebuilt by the tools | `graphs/`, `**/graphify-out/`, `var/`, `artifacts/wiki/`, `artifacts/metrics/` | No. Never edit them; most are gitignored; `refresh.py` and `/build-wiki` rebuild them |

Reviews, QA test-case proposals, the verification and the scorecard are sections of `change.md`, not files of their
own, and each command's audit is a row in `decision-ledger.md`.
See [03-EVALUATION.md](03-EVALUATION.md).

Run `/evaluate-change <id>` yourself in two cases: a request that ended in `clarify` or was abandoned (record the
episode with `--outcome clarify` or `abandoned` first), and a change whose episode or lesson you corrected
afterwards.

## Keeping context fresh

Nothing refreshes on its own. Run `/refresh-context` (or `python tools/context/refresh.py --stale`):

- after pulling or switching branches
- after editing code, `docs/business-rules.md`, `contracts/**`, `config/**` or `knowledge/**` outside `/implement-change`
- when `refresh.py --check --analysis` reports stale artifacts

For an approved task, keep the reviewed manifest and original baseline. Before editing and at close, run
`python tools/context/refresh.py --check --task <id>`. This checks all artifacts and the affected suites.
After edits or if evidence is missing, run `python tools/context/refresh.py --stale --tests --task <id>`
and repeat the check. The selection includes dependents and widens to all suites for shared changes.
Failed, missing or stale selected results block the task. Use `--readiness` to diagnose broader gaps.
Only the [full CI run](01-SETUP.md#clean-checkout-and-ci) can supply the snapshot for `--check --strict`.

## Roles

| Role | Decides |
|---|---|
| Requester | the task text; answers `clarify` questions |
| Engineer | runs the commands; reviews every diff; records lessons |
| Service owner | approves `plan-approve-execute` / `guarded` plans for their service; signs off impacts on their service |
| Tech lead | thresholds in `brownfield.confidence` / `brownfield.evaluation`, runs `/evaluate-pilot` |

## CLI equivalents (no Claude Code, or debugging)

```bash
python tools/context/refresh.py --check --analysis                        # 0 fresh for analysis, 2 stale
python tools/context/refresh.py --stale                                   # rebuild stale artifacts
python tools/context/semantic_index.py search "cancel an order" -k 5      # where does this live?
python tools/context/manifest.py --task-file artifacts/changes/CR-1/change.md --id CR-1 --seed orders:domain.cancel_order
python tools/context/refresh.py --check --task CR-1                       # before approved edits
python tools/context/refresh.py --stale --tests --task CR-1               # after editing
python tools/context/manifest.py --verify-scope CR-1                      # 0 within scope, 4 grew
python tools/context/manifest.py --amend CR-1 --add-seed billing:invoice.void --reason "invoice must be voided"
python tools/context/record_episode.py CR-1 --outcome success --lessons "..."
python tools/context/refresh.py --check --task CR-1                       # at close
python tools/context/evaluate.py change CR-1                              # 0 PASS, 1 ATTENTION, 2 FAIL
graphify query "how is an order confirmed?" --graph <services_root>/orders/graphify-out/graph.json
```

The agents add what the tools cannot: seed judgement, impact verification against source, plan writing, tests-first
implementation, review. Running the tools by hand gives you the evidence, not the governance.

### Dependency amendments

Run `python tools/context/manifest.py --amend TASK_ID --reason "explain the change"` after refresh. Add `--add-seed` for new starting symbols. A dependency-only amendment can keep the existing confirmed seeds. The original `baseline.json` stays unchanged. Inspect the full added and removed dependency list in `change.md` and the revision history. Each proposal is cumulative against the original.

An independent reviewer records the accepted digest in the protected change system. For an amended task, verification requires `python tools/context/manifest.py --verify-scope TASK_ID --reviewed-scope SHA256` with that externally accepted digest. Do not infer approval from the locally printed digest. A changed proposal, stale graph, missing decision or out-of-scope edit still fails. Local comparison detects changes and cannot authenticate a reviewer. Revert rejected changes and submit a fresh proposal for any remaining changes.

For a legacy task with no original snapshot, restore the authentic pre-edit artifacts if available. Otherwise retain the old record, reproduce the original source and configuration in an isolated copy, and build a new reviewed task ID there before reapplying changes. Never initialize a legacy task's baseline from edited files.

### Intake before refresh

Record unresolved product choices with the existing answers in `artifacts/changes/TASK_ID/clarifications.yaml`.

```yaml
answers:
  - key: product:offline
    question: Should offline orders queue?
    answer: ""
    answered_by: ""
    date: ""
```

Run `python tools/context/manifest.py --triage --id TASK_ID --task-file artifacts/changes/TASK_ID/change.md`.
Exit 3 means stop and collect the missing answers before refresh. Record self-contained decisions in the
requester's words with attribution, then repeat under the same ID. Only recorded product questions are checked.
The regular discovery and build commands repeat this check.

### Shared checkout edits

After approval, before writing tests or source, run
`python tools/context/manifest.py --reserve-files TASK_ID --file relative/path --file another/path`.
Include both paths of renames and reserve only files you will edit. Read-only tasks can share files.
Conflicting claims fail together. Do not take over stale reservations. Reconcile with the owner first.
After closing the task run `python tools/context/manifest.py --release-files TASK_ID`.
Local reservations do not enforce access control or attribute edits outside the workflow.
Verification still reports unrelated changes across the checkout. Review those separately.
