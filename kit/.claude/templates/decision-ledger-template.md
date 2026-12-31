# Decision ledger — {{TASK_ID}}

Append-only. One row per decision; supersede with a new row, never edit an old one. No secrets or PII.

| # | Date | Phase | Decision | Reason / evidence | By |
|---|---|---|---|---|---|
| 1 | {{YYYY-MM-DD}} | intake | Task typed `{{type}}`, primary service `{{service}}` | change.md Task text, service_scores | context-builder-agent |
| 2 | | context | Seed `{{symbol}}` kept / dropped / added | {{file:line, reason}} | context-builder-agent |
| 3 | | risk | Workflow `{{selected}}` (computed `{{computed}}`) | {{factors / escalation reason}} | risk-workflow-selector |
| 4 | | gate | change.md **Approved** | — | {{human name}} |
| 5 | | gate | Owner sign-off for `{{service}}` (guarded only; one row per impacted service) | change.md Decision → Owner sign-off | {{owner name}} |
| 6 | | implement | {{step done / scope drift / unknown resolved}} | {{diff, test id}} | change-agent |
| 7 | | verify | Judge {{PASS/FAIL}}, checks {{green/red}}, repair iteration {{n}}/3 | change.md → Verification | change-judge |
| 8 | | close | Outcome `{{success/failed/abandoned/clarify}}`; episode recorded; graphs refreshed | episodes.jsonl | decision-ledger-writer |

## Command audit

One row per command run on this change (`/build-context`, `/implement-change`, `/evaluate-change`). It replaces the
separate `artifacts/audit/` file for these commands (rule 10). Append-only.

| Date | Command | What and why | Validation (commands + exit codes) | Open items | Next command | By |
|---|---|---|---|---|---|---|
| {{YYYY-MM-DD}} | {{/build-context}} | {{what was produced and why}} | {{refresh.py --check --analysis 0, manifest.py 0}} | {{none}} | {{/implement-change <id>}} | {{agent}} |

## Lessons for the next change in these files

- {{e.g. a consumer service caches this entity; any change to a cached field must publish <entity>.updated}}
