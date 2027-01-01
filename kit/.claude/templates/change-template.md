# Change — {{TASK_ID}}

<!-- One review document per change: artifacts/changes/{{TASK_ID}}/change.md. Read top to bottom: decision, task,
     impact, plan. The two `generated:` blocks are written by tools/context/manifest.py on every run (never edit them;
     write your judgement outside them). context-manifest.yaml stays beside this file as the machine evidence.
     Two sections are added after approval, never by /build-context:
       ## Verification  change-agent: tests-first evidence, required checks with results, reviewers' verdicts,
                        repair iterations. `manifest.py --verify-scope` writes its generated scope-check block here.
       ## Evaluation    `evaluate.py change <id> --write` writes the generated scorecard; judgement goes below it. -->

<!-- generated:summary:start — rewritten by tools/context/manifest.py on every run; write outside it -->
{{type · must change · impacted services · confidence · risk · workflow · scope · mandatory gates · unknowns · commit}}
<!-- generated:summary:end -->

## Decision

| Field | Value |
|---|---|
| **Status** | {{Ready \| Pending Approval \| Clarify}} |
| **Approval** | {{Not required (fast-track) \| Pending — a human replaces this cell with `Approved by <name> <YYYY-MM-DD>`}} |
| **Implementer** | |
| **Approval expires** | |
| **Review digest** | |
| **Owner sign-off** | |
| **Workflow** | {{effective workflow (rule 40.3)}} — {{reason; escalation from builder_notes.final_workflow, if any}} |
| **Change nature** | {{additive \| behavioural \| breaking}} — {{one line: what changes for callers, event consumers, stored data}} |
| **Human gates** | {{workflow.human_gates}} |

<!-- Fill Implementer before review for guarded work. Approval expires is an optional YYYY-MM-DD.
     A human enters the Review digest from workflow.py ID --decision with their dated approval.
     Each guarded target's owner or authorized delegate records <target>: <name> <YYYY-MM-DD>.
     Separate entries with <br>. A typed proposal also needs external review of its plan-check digest. -->

{{Status: Clarify → numbered questions for the requester here, one per `answerable` unknown with its `key` (answers are recorded in clarifications.yaml), then the evidence steps from confidence.next_actions. Pending Approval → the assumptions to approve.}}

## Task text

> {{task verbatim — nothing else in this section; manifest.py reads only this section}}

## Intake classification

| Field | Value |
|---|---|
| Type | {{feature \| bug \| refactor \| config \| change}} |
| Primary service guess | {{service}} — {{evidence}} |
| Explicit identifiers | {{fields, endpoints, topics, BR ids from the text}} |
| Safety scan | {{intake-safety-scan.py result}} |
| Assumptions | {{e.g. no acceptance criteria given}} |

## Impact analysis

<!-- generated:impact:start — rewritten by tools/context/manifest.py on every run; write outside it -->
{{five dimensions, risk, unknowns, conflicts, workflow; evidence details collapsed}}
<!-- generated:impact:end -->

### Builder assessment

| Dimension | Finding | Consumer effect (breaks / behaviour / none) | Evidence (file:line) |
|---|---|---|---|
| {{Direct \| Transitive \| Runtime \| Data \| Regression}} | | | |

## Change plan

### Behavior and constraints

| Current behavior | Requested behavior | Must preserve | Evidence or open question |
|---|---|---|---|
| {{before}} | {{after}} | {{constraints}} | {{source}} |

### Acceptance criteria

| AC | Statement | Source |
|---|---|---|
| AC-1 | {{quoted from task, or ASSUMPTION-<id>}} | {{Task text / BR-xxx / ASSUMPTION}} |

### Steps (only manifest files)

| # | File | Change | Cites |
|---|---|---|---|
| 1 | {{tests file}} | characterisation / failing test for AC-1 | tests.uncovered_symbols / AC-1 |
| 2 | {{file}} | {{change}} | dependencies.direct[...] |

### Evidence review

<!-- For a manifest with evidence_review, account for every required file. Use the AC numbers
     from the refined story. Add sources for uncovered criteria. A review lead never grants scope. -->

| Source | Decision | AC | Reason |
|---|---|---|---|
| {{repository/path:line}} | {{edit / review / excluded / unresolved}} | {{AC-1, AC-2}} | {{what the cited code establishes}} |

### Behavior evidence

<!-- For each behavior-sensitive call listed in Plan check, cite a nonblank repository
     line in the source, pinned API specification or contract test. Hash the UTF-8
     text with LF endings. Give the actual outcome for the stated edge case.
     The independent reviewer checks its meaning. Leave the table empty if unused. -->

| Step | Symbol | Source | SHA256 | Outcome |
|---|---|---|---|---|

### Consumers and compatibility

| Service | Channel | Effect | Action |
|---|---|---|---|
| {{consumer service}} | {{rest GET /<resource>/{id}}} | {{none — additive field}} | {{run that service's suite}} |

### Data and rollout

- Migration: {{none \| reset local DBs \| migration script}} (manifest `data.notes`)
- Contracts: {{regenerate the OpenAPI contract with the repo's own tool; check with `brownfield.checks.contracts`}} / events.yaml payload update
- Flags: {{flag gating, if any}}

### Required checks

{{workflow.required_checks as a checklist, plus the tests the builder assessment added}}

### Unknowns resolved / deferred

| Id | Resolution | Owner |
|---|---|---|
| U-1 | {{answer + source, or deferred to <owner>}} | |

## Goldfish review

<!-- Keep the generated Plan check separate. The main session records one independent verdict
     per reviewed revision, including CLEAR. Preserve prior records. Include any builder resolutions
     in the original findings. Use Not run for clarify or analyze-only. -->

Revision {{revision}} · Reviewer {{identity}} · Date {{YYYY-MM-DD}} · Repair rounds {{0 or 1}}

Verdict: {{CLEAR | FINDINGS | BLOCKING | Not run}}. The reviewer read: {{the files it reported}}

| Id | Check | Severity | Finding (where in this document; evidence path:line) | Resolution |
|---|---|---|---|---|
| G-1 | {{fit \| comprehension \| readiness}} | {{blocking \| major \| minor}} | {{finding}} | {{fixed: what changed \| open: why, for the approver \| partly fixed: what changed; open: what is left}} |

Could not verify (reviewer): {{the reviewer's list, with what was done about each, or "nothing"}}
