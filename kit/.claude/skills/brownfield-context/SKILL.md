---
name: brownfield-context
description: Build and refine a Context Manifest (code graph + service graph + tests + knowledge + config + history + runtime + memory) for a task on existing code; used by /build-context and checked by /implement-change.
---

# Brownfield context

## When to use

- `/build-context` — context-builder-agent and its subagents, for every requirement, bug fix, feature or refactor.
- `/implement-change` — change-agent re-checks freshness and scope drift against the manifest.

> Examples use a hypothetical order system: a Python service (`orders`, `domain.update_order`) and a Java/Spring one
> (`OrderServiceImpl.approve`); substitute your own. The code can be in any language the kit reads (Python, Java, Kotlin, C#,
> TypeScript, JavaScript, Go, Ruby, PHP, Rust, Scala, Swift, Groovy, C/C++); seeds are written the same way for all.

## System intelligence (what each graph answers)

| Graph | Question | Source | Tool |
|---|---|---|---|
| Code graph | If this code changes, what else in the service is affected? | `<service path>/graphify-out/graph.json` (graphify) + symbol index (lang_python.py / lang_treesitter.py) | `tools/context/manifest.py`; `graphify explain/affected <graph_node> --graph …` |
| Overall code graph | Which shared code (`brownfield.layout.common_root`) links services? | `graphify-out/graph.json` | `graphify affected <SharedClient>` (unique label) |
| Service graph | Which other services call or subscribe to it? | `graphs/service-graph.json` (services.yaml, OpenAPI or code routes, events.yaml, REST clients / publishers / handlers found by the convention presets, traces) | `tools/context/service_graph.py`; presets: `tools/context/conventions.py` |
| Quality / test graph | Which tests execute the affected lines? | `var/quality/<svc>-coverage.json` (coverage.py / JaCoCo / lcov / Cobertura / Go / Istanbul; per-test where recorded) | `scripts/run_tests.py <svc>` |
| QA test cases | Which manual / BDD test cases cover it? | `brownfield.test_cases` (Zephyr / Xray JSON, Gherkin, CSV; `Covers` field or endpoints in steps) | manifest `tests.test_cases`; `tools/context/test_cases.py --covers <symbol>` |
| Knowledge | Which rules/ADRs/runbooks govern it? | `docs/**`, `README.md`, `contracts/events.yaml` | manifest `knowledge` |
| Configuration | Which flags, env vars, routes apply? | `config/services.yaml`, application config, optional `config/flags.json` / `config/subscriptions.yaml` | manifest `config` |
| Git / history | How often and how recently did it change? | `git log` | manifest `history` |
| Runtime | Is the dependency real in traffic? | `var/traces/*.jsonl` | service graph `runtime` |
| Memory | What happened last time we touched it? | `artifacts/memory/episodes.jsonl` | manifest `memory` |
| Knowledge base | What do policies, specs and spreadsheets say about it? | `knowledge/**` (pdf, xlsx, csv, md, txt) → `graphs/kb/` (own FAISS + BM25 index, separate from the code index) | manifest `knowledge.documents`; `tools/context/knowledge_base.py search "…"` (cite `KB:<source>#<locator>`; context, never scope) |
| Semantic index | Where does a task in *business* wording land? | `graphs/semantic/` (FAISS + BM25 over enriched nodes, rules, APIs, topics, docs) | `tools/context/semantic_index.py search "…" --expand "…" --seeds` |

Code nodes in every `graph.json` are enriched by `tools/context/enrich_graph.py` with `signature`, `docstring`,
`fields`, `route`, `publishes`/`handles`, `business_rules`, `tests`, `line_coverage`, `summary` — read them before
opening the file.

## Phases

1. **Intake.** Start `artifacts/changes/<task-id>/change.md` from `.claude/templates/change-template.md`: the task
   verbatim under `## Task text`, classification under `## Intake classification` (`--task-file` reads only the
   task-text section; `manifest.py` rewrites only the two `generated:` blocks, so everything else you write stays). Run
   `python scripts/intake-safety-scan.py artifacts/changes/<task-id>` (rule 31). Task id: ticket id if given, else
   `CR-<YYYYMMDD>-<slug>`.
   Before freshness, identify unresolved product choices that change the requested behavior or scope.
   Only the main session writes product rows in `clarifications.yaml`. Builders return each missing
   `product:<key>`, question and decision it affects to the main session. Reuse attributed answers and
   leave technical evidence questions for discovery. Never invent answers or speakers.
   Run `python tools/context/manifest.py --triage --id <id> --task-file artifacts/changes/<id>/change.md`.
   Exit 3 or a new unresolved choice stops discovery before refresh. The main session asks the requester
   once per key, records the exact decision, speaker and date, then reruns intake with the same ID.
   Exit 0 checks only recorded questions.
   The manifest adds accepted statements to the objective and preserves the original task text in change.md.
   If decisions change after baselining, replan from clean sources under a new ID.
2. **Freshness.** `python tools/context/refresh.py --check --analysis` — every service, not only the primary (the manifest reads
   impacted services' graphs, but records freshness for the primary only). It compares content hashes of the source
   files and of the non-code inputs enrichment used (business rules, coverage, published topics), the service-graph
   input digest, the semantic corpus vs the index, and `knowledge/` vs the knowledge base. Exit 2 → `/refresh-context`
   (`refresh.py --stale`: graphify only where code changed, enrichment only where rules/coverage changed, only
   changed documents re-embedded). Missing test evidence alone does not trigger another refresh. Retain all
   gaps and reduced confidence in the manifest. An analysis result cannot authorize execution or release.
   From `--stale`: exit 3 = a refresh is running: wait;
   exit 1 = a stage failed: STOP and report it. Nothing refreshes on its own (hooks do not run in Claude Code), so
   check even when you changed nothing yourself.
   When the user opts into incremental topology for local analysis, add `--incremental-topology`
   to both `refresh.py --stale` and `refresh.py --check --analysis`. Keep every service in scope.
   Read the pending and coverage indicators. The local index reports candidate affected targets.
   Never use a pending overall graph or its reports. Before relying on shared dependencies, generating
   a final implementation plan, approving, dispatching execution, reviewing or exporting, run ordinary
   `refresh.py --stale` and verify with `refresh.py --check --analysis` without the incremental option.
   Existing test, approval and release checks still apply.
3. **Discovery run.** Check `python tools/context/manifest.py --focus-status --id ID --task-file artifacts/changes/ID/change.md`.
   Stop on pending questions. When `eligible` is true, run the builder's `--focus 2` step after freshness.
   When false with only missing optional facts, keep ordinary discovery. A ticket listing criteria alone
   need not qualify. Record executed, skipped or blocked with the reason in the command audit.
   When a prepared story has an explicit search mode and focus did not run, inspect
   `python tools/context/manifest.py --task-file artifacts/changes/<id>/change.md --id <id> --story-query action --shortlist`.
   Use `compact` in place of `action` when requested. Verify the intended operation in source. Replace `--shortlist`
   with `--discover` for the report and retain the same story mode in phase 4. Omit expansions in both runs.
   With no story option, write 1–3 **query expansions**: the task restated in the system's own vocabulary (entity,
   operation, rule and event words from `GRAPH_REPORT.md` community names, `docs/business-rules.md`,
   `graphs/SERVICE_GRAPH.md`) — e.g. "prevent overselling" → `--expand "reserve stock for an order all-or-nothing"
   --expand "insufficient stock rejects the order"`. Expansions must restate the task, never add scope. Then run
   `python tools/context/manifest.py --task-file artifacts/changes/<id>/change.md --id <id> --discover --expand "…" [--expand "…"]`.
   `--discover` runs the full analysis but writes nothing: it prints the scope size, risk, workflow, every seed with
   its file and what matched it, the *semantic candidates* (score + the rule/API/topic/code hit that led there), the
   one-word matches set aside and the blocking/major unknowns. That report (a few KB) is all you read from this run;
   the manifest and `change.md` are written once, by the run in phase 4.
   In the optional HTTP pilot, `Seeds (source story)` is a proposed entry. Compare its binding and all previous
   matches in `seeds.story_entry` against the request. Inspect the handler, client and possible delegates in source.
   Check `dependencies.entry_check` for route conflicts, mapper leads and truncated results. A missing static
   caller leaves coverage unknown. The pilot preview omits duplicate rankings. For unresolved shortlist ties
   (exit 3), clarify the affected records or filters before expansion. Resolve `verify_story_scope` in source.
   Return ambiguity to the requester. Never auto-copy the proposed symbol into `--seed`. Confirm all required
   services explicitly before implementation. The proposal cannot authorize edits.
   `Seeds (source semantic)` means no name matched: treat every landing point as a hypothesis until you read it.
   Semantic search is **required** (`brownfield.semantic.required`): every run, including the final `--seed` run,
   searches FAISS + BM25 and the knowledge base and records `seeds.semantic_search.ran: true`. Exit 5 means the
   packages or the index are missing: STOP, `python scripts/setup_toolchain.py --check` for the same `python` (the
   repair is manual: ask the human to run the script without `--check`; never run it or `pip install` yourself), then
   `refresh.py --stale`. Do not switch interpreter or pass `--semantic off` (refused).
4. **Seed refinement (the judgement step).** Read the seed symbols' source. Decide the true landing points:
   - Start with the cited method and line. Review plausible alternatives under **Inspect only**, including other
     linked callers, mapper statements and additional ranked files. Shadow warnings leave scope unchanged.
     Check their behavior in source before adding any with `--seed`. A shared call can be incidental.
   - If weak names disagree with the top three code hits across two or more files in another service, compare
     the competing implementations and confirm the service and symbol explicitly. Leave unresolved conflicts open.
     Search again only for a specific missing boundary or behavior. Record any remaining coverage gap.
   - Discovery previews six speculative fields and five service scores. The written manifest retains both lists
     in full. Check omitted fields when relevant before accepting the plan.
   - drop noise seeds (a word matched a name by accident). The tool has already set aside the one-word matches the
     semantic search does not rank (`seeds.unconfirmed_word_matches`, listed under *Seeds*): read them, and
     `--seed` any the task does touch;
   - Override the primary analysis target with `--service orders`. Use actual registry names.
     For the configured shared library use `--service common --seed common:formatting.safe_label`.
     A qualified seed can select a target even without an override. For several matching definitions,
     inspect their callers and supply the target and module or class. Quote namespace seeds such as
     `--seed "limits.request.*"`. They select active keys. Use an exact file proposal below for
     inactive templates. A shared target does not grant execution permission.
   - add missed ones: `--seed domain.update_order` / `--seed OrderServiceImpl.approve` (module or class + member),
     `--seed discount_cents` / `--seed rejectionReason` (field), `--seed ORDER_STATUS_APPROVED` (enum constant),
     `--seed order.updated` (topic), `--seed billing:domain.create_invoice` (other service); promote good *semantic
     candidates* and `seeds.candidate_fields` the same way. In camelCase code a one-word field the task mentions
     (`status`, `type`) is only a candidate: confirm it with `--seed` when it is really meant;
   - inspect a symbol with its **graph node id** from the manifest (`dependencies.direct[].graph_node`), e.g.
     `graphify explain orders_service_domain_update_order --graph services/orders/graphify-out/graph.json` and
     `graphify affected orders_service_domain_update_order --graph … --depth 2`. Labels such as `update_order()`
     are ambiguous (api + domain) and `module.function` is not a graphify name — use ids. `graphify query` is keyword
     BFS and noisy; treat its output as leads only. Set `PYTHONIOENCODING=utf-8` on Windows.
   - **New concepts** (a field/endpoint that does not exist yet): do not seed them — they are reported under
     `seeds.unresolved` from the task text. Seed where they will live (the entity model + its schemas, the function
     that must enforce them).
   - **Several services must change:** seed each (`--seed shipping:domain.schedule_shipment`); they appear in
     `services.must_change` and `dependencies.must_change_services` (rule 40.10).
   A field seed means *code that reads/writes the field* (getters / setters / record accessors count as the field);
   also seed the declaring class (`--seed schemas.OrderOut`, `--seed ApprovalRequest`) when the field's shape
   changes (add/rename/retype/remove). A business-rule id in the task (`BR-06`) seeds the symbols its rules table cites.
   - **QA test cases** (`tests.test_cases`): `direct` cases cover a changed symbol, endpoint or field: list in the
     change plan which assertions change and which new cases the new behaviour needs (judgement, not tool output);
     `transitive` cases are the regression set. Cases without a `Covers` field are matched only by endpoints in
     their steps: say so when the list looks short.
   Re-run with `--seed …` (explicit seeds replace heuristic ones) and without `--discover`: this run writes
   `context-manifest.yaml` and `change.md`. When you are still unsure of the seeds, add `--discover` to a refinement
   run as well and drop it only for the last one. When the discovery seeds are already right, run once more with
   the same arguments and no `--discover`. Max 3 refinement iterations; record each seed decision with a one-line
   reason in the ledger.
5. **Judgement pass.** Add to the manifest under `unknowns` / `conflicts` (never delete generated entries):
   - behaviour the task implies but no source defines (rule 22 → `ASSUMPTION-<id>`);
   - doc vs code disagreements you found while reading (e.g. README says 3 retries, code retries 1);
   - additive vs breaking: a new optional response field is additive; renaming/removing/changing type is breaking.
   Record the outcome of risk-workflow-selector in `builder_notes.final_workflow` (the only override field;
   the effective workflow is the stricter of it and `workflow.selected`, rule 40.3). Plan status follows rule 40.9:
   `Ready` (nothing pending), `Pending Approval` (assumptions for the human), `Clarify` (blocking unknowns).
6. **Plan.** Fill `## Decision` and `## Change plan` in `change.md` (`.claude/templates/change-template.md`): steps per file, tests to add
   first (characterisation tests for uncovered symbols), consumer checks, rollout/migration notes, gates.
   When the manifest has `evidence_review`, fill the Evidence review table in the change plan.
   Keep the generated AC numbers and include one row per required candidate. Cite the exact repository
   path and a current source line, link the AC numbers with commas, and explain the observed behavior.
   Classify each file as `edit` for a plan step, `review` for a verified dependency without edits,
   `excluded` for an unrelated lead (AC may be —), or `unresolved` for a remaining gap.
   Each criterion and each listed service needs implementation evidence in scope. A test alone
   cannot establish implementation coverage. Inspect only the missing behavior or boundary. When
   evidence requires an outside edit, verify the landing point and re-seed before adding it to Steps.
   Keep unresolved questions visible and the plan pending until they are resolved. Run
   `python tools/context/manifest.py --check-plan <task-id>` (exit 4: a step names a file outside the manifest's
   scope or a missing non-test file, or an acceptance criterion has no step); its `### Plan check` block is what the
   goldfish reviewer starts from (rule 40.16).

## Proposing exact paths

Use `--scope-proposal artifacts/changes/ID/proposal.yaml` with the final manifest build or
`--amend ID --reason "AC-1 requires storage" --add-seed common:formatting.safe_label`.
Keep a confirmed existing seed. Use one entry per exact path, including proposed tests and
each upgrade script. Replace example paths and target names with repository evidence.

```yaml
- {action: edit, target: common, path: shared/application.yaml, owner: platform, reason: "AC-1 documents an inactive key", dependencies: [], migration: none}
- {action: create, target: orders, path: orders/src/new/item, owner: orders-team, reason: "AC-1 stores items", dependencies: [common], migration: compatible}
- action: create_table
  table: items
  target: common
  path: shared/upgrades/v2/items.sql
  owner: platform
  reason: "AC-1 needs durable items"
  dependencies: []
  migration: expand
  rollout:
    expand: Add the table before any dependent service starts.
    compatible: Check old and new readers against the expanded schema.
    cutover: Enable writes after both readers pass.
    rollback: Disable writes and revert code while retaining the table.
    cleanup: Remove obsolete fields only after the rollback window closes.
```

Use repository-relative paths, one owner and a reason tied to a criterion. Keep dormant keys
commented unless activation is approved. Record dependencies by target. Use `none` or a
rollout phase as the migration value. Configure additional migration roots in
`brownfield.migrations.paths`. Missing evidence means unknown compatibility. Test both client
versions against each supported schema, including restoration. Block unsafe transitions until
an owner reviews the fallback.

Name every proposed path in a step and each new table in a step or check. Run `--check-plan ID`.
Obtain external approval of the returned digest before editing. It binds the original baseline,
manifest and Change plan. Amend and renew approval after changes. New tables need evidence from
the refreshed schema catalog at the declared location. A passing check cannot approve the plan.

## Confidence (computed by the tool)

Components and weights are in the manifest (`confidence.components`, `confidence.weights`); 1.0 means: every task
term maps to code (intent), graphs built from the current source (freshness), seed symbols fully executed by tests
(test evidence), every cross-service edge confirmed by static + contract + runtime (dependency clarity), a business
rule governs the area (knowledge), no open unknowns (blocking −1.0, major −0.2, minor −0.05). Any `blocking` unknown
caps overall at 0.40; critical gaps cap it at 0.60 (rule 40.2).

## Risk score (computed by the tool)

public schema touched +2 · each other must-change service +2 · each impacted (read-only) service +1 (max 2) ·
event with subscribers +2 · persistence model +2 (+1 without migrations) · no coverage +2 / weak coverage +1 ·
business rule +1 · feature flag +1 · endpoint behaviour only +1. Bands from `brownfield.risk_levels` in
`.claude/config.yaml`.

## Must NOT

- Hand-write graph facts, or edit generated sections of `context-manifest.yaml` other than appending to
  `unknowns`, `conflicts`, and the `builder_notes` block. You do not need the full schema
  (`.claude/templates/context-manifest-template.yaml`, a reference for people); what you write has this shape:

  ```yaml
  unknowns:      # append after the generated ones, next free id; never delete or edit a generated entry
    - {id: U-<n>, severity: blocking | major | minor, text: "<what is unknown> (<path:line>)"}
  conflicts:
    - {text: "README says 3 retries, config says 1", sources: [README.md, <path/to/config-file>]}
  builder_notes:
    run_history: [{run: 1, args: "--discover --expand ...", result: "noisy seeds"}, {run: 2, args: "--seed ...", result: final}]
    seed_decisions: [{seed: <symbol>, decision: kept | dropped | added, reason: "...", source: "<path:line>"}]
    change_nature: additive | behavioural | breaking
    consumer_effects: [{service: <svc>, channel: "rest GET /<resource>/{id}", effect: breaks | behaviour | none, evidence: "<path:line>"}]
    assumptions: [{id: ASSUMPTION-1, statement: "...", status: pending}]   # pending -> Status: Pending Approval
    files_outside_manifest: []      # files the change needs that the tool did not list (-> re-seed)
    extra_required_checks: []       # appended to workflow.required_checks by change-agent
    risk_escalations: [{from: medium, to: high, reason: "..."}]
    final_workflow: {selected: <workflow>, reason: "...", confidence: <overall>, risk: <level>}   # effective = stricter of this and workflow.selected
  ```
- Lower `risk` or raise `confidence` (rule 40.2). Escalating is always allowed; de-escalating is a human decision,
  recorded as a dated row in `docs/harness/decisions.md`.
- Write product code — that is change-agent in `/implement-change`.
