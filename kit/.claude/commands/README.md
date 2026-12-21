# Commands (21)

One kit covers both stages of an application: the greenfield commands build it from requirements, and from then on
every change to the existing code goes through the brownfield commands.

## Existing code (brownfield, 9)

| Command | When | Primary |
|---------|------|---------|
| `/prepare-story "<request>"` | optional clarification and a testable story before code search | main session |
| `/build-context "<request>"` | every requirement, bug or refactor: task → Context Manifest, impact, risk, workflow, plan; a fresh-context review of the plan; on `fast-track` the implementation too | context-builder-agent, then goldfish-reviewer |
| `/implement-change <id>` | after a person approved the plan (`fast-track` needs no command: `/build-context` continues): manifest-bounded code change, regression, reviewers, ledger, scorecard | change-agent, then the independent reviewers change-judge, code-review-agent, security-agent (guarded) |
| `/evaluate-pilot` | end of the pilot: scorecard against the exit gates, go / extend / stop | main session (tool scorecard) |
| `/setup-context` | once per repo, only when the install preview shows a wrong layout: guided layout check and first build | context-bootstrap-agent |
| `/refresh-context` | graphs and indexes are stale; `/implement-change` runs it itself after the last edit | whoever runs it |
| `/evaluate-change <id>` | a request that ended in `clarify` or was abandoned, or to score a change again | main session (tool scorecard) |
| `/build-wiki [level=simple\|detailed]` | read-only HTML wiki of the code, every fact cited | main session, role file documentation-agent (wiki) |
| `/ask-codebase "<question>"` | read-only answer to a code question, with citations and unknowns | main session, role file documentation-agent (wiki) |

The path of one change (rule 40): `/build-context <task>` → goldfish review → [gate per workflow; none on
`fast-track`] → `/implement-change <task-id>`.
`/implement-change` refreshes the graphs after the last edit and writes the scorecard at its end. At the end of the
pilot: `/evaluate-pilot`. Orientation, never part of a change's evidence: `/build-wiki`, `/ask-codebase`.

## New application (greenfield, 12)

| Command | Phase | Primary |
|---------|-------|---------|
| `/generate-brd` | Intake | requirements-agent |
| `/propose-architecture` | Architecture (satellite) | planner-agent |
| `/plan-sprint` | Plan | planner-agent |
| `/generate-ui-design` | UI mockup from website reference | frontend-agent |
| `/implement-api` | Backend | backend-agent |
| `/implement-ui` | Frontend + wiring | frontend-agent |
| `/expand-test-coverage` | Test design | quality-agent |
| `/run-tests` | Test execution | quality-agent |
| `/run-eval` | Product AI eval | quality-agent |
| `/close-eval-gaps` | Eval fix loop (inner spine) | orchestrator-agent |
| `/review-changes` | Review | code-review-agent |
| `/application-summary` | Summary | documentation-agent |

`/close-eval-gaps` is invoked from `/run-eval` when `fix-queue.json` has open `auto_fix: true` items. May also be run
directly to resume the queue. These commands assume Spring Boot and Next.js.

## How the commands run in Claude Code

The main session plays the orchestrator role and launches the registered agents (`.claude/agents/` files with
frontmatter: context-bootstrap-agent, context-builder-agent, goldfish-reviewer, change-agent, change-judge,
code-review-agent, security-agent). A subagent cannot launch subagents, so the files in `.claude/subagents/` are role instructions the
launched agent reads and carries out itself, and the reviewers of `/implement-change` are launched by the main
session, never by change-agent.

**Authors and reviewers.** The agent that writes a document or code holds the whole conversation. Every reviewer
(goldfish-reviewer before the gate; change-judge, code-review-agent and security-agent after code) starts in a
fresh context and is given only the task id or document path, never the author's summary.

Guide: `docs/context-engine/starter-kit/` (copied by the installer).
