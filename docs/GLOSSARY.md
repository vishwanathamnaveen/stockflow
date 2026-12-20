# Glossary

The terms the kit's guides, commands and files use, in the order you meet them.

## Setup

| Term | Meaning |
|---|---|
| Application folder | The folder the kit is installed into. It holds one repository, or several cloned side by side. |
| Service | One buildable unit the kit tracks: a microservice, an application or a library. Listed in `config/services.yaml` with its path, owner and test command. |
| Service registry | `config/services.yaml`. The installer writes it from what it finds, including each description (build file, OpenAPI file or README) and owner (`CODEOWNERS`). |
| Owner | The team named for a service in the registry, read from a `CODEOWNERS` file. An empty owner blocks nothing: on a `guarded` change the approver names who signs for that service. |
| Convention preset | The patterns that tell the engine how a framework declares routes, events, tables and REST clients. Built in for common frameworks; add your own in `config/conventions.yaml`. |
| Code graph | Per service: every symbol (class, function, field) and what references it. Built by `refresh.py`. |
| Service graph | Across services: which service calls which API, publishes or consumes which event, owns which table. |
| Semantic index | A local search index over code, rules and documents, used to find where a request lands when no name matches. |
| Knowledge base | Documents you drop into `knowledge/` (specs, PDFs, spreadsheets). Passages are context for judgement, never scope. |
| Refresh | `refresh.py --stale` or `/refresh-context`: rebuilds only the graphs and indexes whose inputs changed. |

## One change

| Term | Meaning |
|---|---|
| Change request (CR), task id | One requirement, bug or refactor. Its id names the folder `artifacts/changes/<id>/`. |
| Context Manifest | `context-manifest.yaml`: the machine-readable record of what the request touches, its risk, confidence and workflow. Written only by the tool. |
| `change.md` | The one document a person reads and approves: task, impact analysis, plan, then verification and evaluation. |
| Seed | A symbol the analysis starts from. Found from the request text, or given by hand with `--seed`. |
| Blast radius | Everything the seeds reach: the files to edit, the files that depend on them, the affected services, APIs and tests. |
| Edit candidates | The files the manifest expects to be edited. A subset of the review fence. |
| Review fence | All files the manifest lists (`files` plus `supporting_files`). A change outside it is scope drift. |
| Unknown | Something the evidence could not settle, with a severity. A `blocking` unknown stops the change until a person answers. |
| Confidence | A 0 to 1 score of how complete the evidence is. With risk, it selects the workflow. |
| Risk | A score, banded low / medium / high / critical, from what the change touches (contracts, data, security, other services). |
| Workflow | The approval path the manifest selects. See the next table. |
| Gate | A point where a person must act before the agent continues: approve the plan, sign off as owner, answer a question. |
| Goldfish review | A review by an agent that starts with none of the conversation: it is given only the document path and task id, reads the plan against the code, and lists what is wrong, missing or assumed. It never approves. The author (the "elephant", which holds the whole context) gets one round to fix blocking and major findings; minor ones are listed for the approver. |
| Scope check | After the code is written, the tool compares the files that changed with the manifest. |
| Scope amendment | When the change needs a file outside the manifest, the agent stops and files `manifest.py --amend`, which recomputes risk and may need a new approval. |
| change-judge | An independent agent that compares the finished diff with the manifest and plan and returns PASS or FAIL. |
| Decision ledger | `decision-ledger.md`: what was decided during the change and why, plus one audit row per command run. |
| Episode | One line in `artifacts/memory/episodes.jsonl` recording how a change ended and what was learned. Later manifests that touch the same files show the lesson. |

## Workflows

| Workflow | Meaning |
|---|---|
| `fast-track` | High confidence, low risk, nothing blocking in the goldfish review: `/build-context` implements the change in the same run, with no approval first. A person still reviews the diff. |
| `plan-approve-execute` | A person approves the plan in `change.md` before code. |
| `guarded` | Plan approval plus sign-off from the owner of every impacted service, and a security review after code. |
| `clarify` | Not enough evidence: no code until the open questions are answered and `/build-context` is run again. |
| `analyze-only` | No code. The request was run with `mode=analyze`, or `brownfield.enabled_services` is set and does not list a service the change must touch. |

## Evaluation

| Term | Meaning |
|---|---|
| Scorecard | The `## Evaluation` section of `change.md`, written by `evaluate.py` at the end of `/implement-change`. |
| Scope recall | Of the files that changed, the share the manifest predicted. The safety measure: a miss means the analysis did not see part of the change. |
| Scope precision | Of the edit candidates, the share that really changed. Low precision means the manifest asked people to review more than needed. |
| Review precision | The same measure on the whole review fence. |
| Fast-track incident | A fast-track change that failed or changed files outside its manifest. Counts against the pilot. |
| Pilot | The first weeks of use, ending with `/evaluate-pilot`. |
| Exit gates | The thresholds in `brownfield.evaluation` that the pilot scorecard is checked against. |
| GO / EXTEND / STOP | The pilot verdict: use it more widely, run more changes first, or fix the listed causes. |
