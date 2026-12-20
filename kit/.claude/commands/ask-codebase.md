---
description: Brownfield codebase Q&A — answer a question about the existing application (explain, locate, possible impact) from current source evidence with citations, dependency paths and explicit unknowns. Read-only; never starts a change.
argument-hint: "\"<question>\" [service=<name>] [mode=explain|locate|impact]"
---

# /ask-codebase

Question: $ARGUMENTS

## Objective
Answer one question about the code as it is now, citing the original evidence: source spans, service-graph edges,
business rules, documents, configuration, tests. Wiki pages may be offered for orientation; behavioural statements
cite the source they point to. Read-only: no code, manifest, wiki or config is written (rule 40.15).

## When to use
| Situation | Command |
|---|---|
| "How does X work?", "Where is Y decided?", "What calls Z?" | **`/ask-codebase`** (mode `explain` / `locate`) |
| "What could change if we did W?" (orientation) | **`/ask-codebase … mode=impact`** |
| Decide scope, risk and gates for an actual change | `/build-context` (the only path to a change) |

## Use Agents
Runs in the main session, following `.claude/agents/documentation-agent.md` mode `wiki` (a role file the session
reads and carries out; it is not a registered subagent).

## Execution order
```
python tools/context/wiki.py query "<question>" [--service <s>] --out var/wiki/answer.json
  exit 2 -> context engine stale: run /refresh-context, then ask again (or answer with --allow-stale, and say so
            in the first line of the answer)
  exit 5 -> semantic search unavailable: python scripts/setup_toolchain.py --check; the human runs the manual
            command it names (`py -3.12 scripts\setup_toolchain.py`), then /refresh-context
read var/wiki/answer.json; open further source only through paths it cites (bounded: the cited files)
answer with templates/wiki-answer-template.md
```

## Answer rules
- Every statement about behaviour cites an evidence id (or file:line) from the result. What the evidence does not
  settle goes under **Unknowns**, with what would settle it.
- Report `dependency_paths` with their resolution: `static`, `inferred (name-based)`, service-graph sources
  (`config`, `contract`, `static`, `runtime`). A name-based hop is a lead, not a proven call.
- "No consumer found" means none was found in the declared boundary, never that none exists (rule 40.12).
- A list or filter in one service does not prove what another service does; follow the path or say it is unknown.
- `truncation.truncated: true` means the evidence was capped: say so and narrow the question.
- Never answer from a stale wiki page; `wiki_pages` only lists pages of a fresh generation.
- No numerical confidence. Report freshness (`snapshot_id`, `freshness.state`).
- If the question asks for a change, end with the `/build-context` invocation that would start it; suggested seeds
  are candidates for that workflow, not approved scope.

## Enforce Rules
00, 22, 31, 40

## Definition of Done
- [ ] `wiki.py query` exit 0 (or the stale / unavailable case reported)
- [ ] answer cites evidence for every behavioural statement; unknowns listed
- [ ] no file outside `var/wiki/` written
