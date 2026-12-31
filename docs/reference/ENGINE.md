# The context engine: how a request becomes a Context Manifest

How the brownfield agents learn what a change will touch **before** they write code: how the system intelligence is
built, what happens when someone asks for a Context Manifest, and how it stays current when code changes. Examples
use placeholder names (`<service>`, `orders`); substitute your own.

## 1. The idea

An agent can edit a function in minutes. What it cannot see from the file is which other services call that code,
which events carry its fields, which business rules it implements and which tests prove all of it still works. The
context engine turns the repository into queryable graphs once, then answers "what does this task touch?" in
seconds and writes the answer to a file, the **Context Manifest**, that the code-change agent must obey.

Three rules make it trustworthy:

1. **Tools produce facts, agents add judgement.** Files, symbols, consumers, tests and scores are computed by
   deterministic scripts in `tools/context/`. Agents may only append unknowns, conflicts and notes, raise risk or
   lower confidence, never the reverse (rule 40).
2. **Everything is a file in the repo.** Graphs are JSON, the manifest is YAML, the index is a local FAISS file. No
   server, no database, no code leaves the machine (the embedding model downloads once).
3. **Freshness is checked, not assumed.** Every artifact records content hashes of its inputs, the engine version
   and a build-config hash; stale graphs stop `/build-context` and `/implement-change`.

```
 sources                      1. system intelligence              2. per request           3. agents
 ─────────────────────        ──────────────────────────          ─────────────            ─────────────────────
 service code          ──►    code graph (graphify + enrich)  ─┐
 contracts, config     ──►    service graph                   ─┤
 tests + coverage      ──►    quality graph                   ─┼──► manifest.py  ──►  context-builder-agent
 docs, rules, knowledge──►    semantic index, knowledge base  ─┤    (facts, scores,     (seeds, impact check,
 git, traces, episodes ──────────────────────────────────────── ┘     workflow)          plan) ──► change-agent
                                     ▲                                                              │
                                     └──────────── refresh.py, record_episode.py ◄──────────────────┘
```

## 2. Building system intelligence

Built once by `/setup-context`, then incrementally by `/refresh-context` (`python tools/context/refresh.py --stale`).

| Layer | Tool | Output | Answers |
|---|---|---|---|
| Code graph | graphify (tree-sitter, local, no LLM) via `scripts/graphify_all.py` | `<service>/graphify-out/graph.json` | what calls, uses or inherits what inside a service |
| Enrichment | `tools/context/enrich_graph.py` (inside `graphify_all.py`) | the same `graph.json`, extra fields per node | what each symbol *is*: signature, line range, route, published events, business rules, covering tests |
| Service graph | `tools/context/service_graph.py` | `graphs/service-graph.json`, `graphs/SERVICE_GRAPH.md` | which services call or subscribe to which |
| Quality graph | `scripts/run_tests.py` (each service's own build tool) | `var/quality/<service>-coverage.json` | which tests execute which lines |
| Semantic index | `tools/context/semantic_index.py build` | `graphs/semantic/` (local, git-ignored) | where a request in *business* words lands in code |
| Knowledge base | `tools/context/knowledge_base.py build` | `graphs/kb/` | which documents in `knowledge/` give requirement or spec context |

**Code graph and enrichment.** graphify stores per node only an id, label, file, start line and community: no
signature, end line, body or embedding. `enrich_graph.py` writes the missing facts into the same file (graphify
ignores extra keys, so `graphify explain / affected / query` keep working). Python is read with the standard library
`ast`; other languages with tree-sitter (`lang_python.py`, `lang_treesitter.py`).

**What graphify adds by itself.** With the `[sql]` extra (in the locked toolchain), `.sql` files in the repository
become tables, views, functions, procedures, triggers and indexes, linked by `references` (foreign keys, also across
migration files), `reads_from` (a view or routine reading a table), `writes_to` (a procedure's INSERT / UPDATE /
DELETE), `triggers` and `indexes`. `graphify affected <table> --relation writes_to --relation reads_from --relation
references --graph <svc>/graphify-out/graph.json` lists what depends on a table. Columns and Liquibase XML/YAML
changelogs are not read. After the first build of an engine version, `graphify_all.py` runs `graphify update`, which
re-parses only changed files and gives the same nodes and edges as a full build (community numbers may differ; the
names, derived from members, do not); `--full` forces a full extraction. Markdown-like documents (`.md`, `.mdx`,
`.qmd`, `.skill`) and YAML are excluded from code graphs at extraction: documents belong to the knowledge base, and
graphify would make every CI-workflow and configuration key a node (the kit reads configuration itself). Every build
also writes graphify's Markdown wiki (`graphify-out/wiki/index.md`).

**Traceability across layers: UI, API, code, tables, procedures.** The kit joins what graphify and its own parsers
find, using names the repository itself defines, never framework knowledge or a model:

| Link | How | Where it shows |
|---|---|---|
| entity -> table -> SQL | the table an entity maps to (`@Table`, `__tablename__`, ... from the presets) is looked up among the tables the repo's `.sql` files create (case, quotes and schema prefix ignored) | manifest `data.tables[].defined_in`, `sql_used_by`; wiki Data model |
| code -> procedure / table | string literals that are SQL statements (`UPDATE t SET`, `INSERT INTO t`, `DELETE FROM t`, `SELECT ... FROM t`, `CALL p` / `EXEC p` / `{call p}`) or exactly a procedure name (`@Procedure("p")`, `withProcedureName("p")`, `CommandText = "p"`), naming an object a `.sql` file defines; a called procedure brings the tables it writes or reads | manifest `data.tables[].code_uses` and `data.sql_calls`; wiki Database access |
| MyBatis | `@TableName` identifies MyBatis-Plus entities. Production `*Mapper.xml` files supply namespace, statement ID, local SQL fragments and literal table references. The graph keeps unresolved expressions and missing bindings as review checks. | `service-graph.json` stores `mapper_statements`. The manifest shows affected statements by method or table in `data.mapper_statements`. Shared table matches across targets require the same declared database. |
| UI -> API | browser calls including `axios({url, method})`, `axios.request({...})`, `fetch`, Angular `HttpClient` and jQuery with a relative URL or a base-URL variable (`${API}/orders`) are matched to the one route with that path; `${id}`, `{id}`, `:id` and `%s` are parameters, and known prefixes such as `/api` and `/api/v1` can be stripped. Literal routes take priority. Dynamic options and ties stay in `ui_call_unresolved` checks, with affected sites flagged for review | a frontend registered as its own service: an ordinary `rest` edge (consumer in the manifest, Interactions in the wiki); a script inside the backend service: a `calls_api` edge (`apis[].ui_callers`) |

What stays unknown, reported as such and never guessed: tables, procedures and triggers whose DDL is not in the
repository (ORM-generated schemas, a DBA repository: the manifest notes which tables), SQL or URLs assembled at run
time, ORM query builders that never name the table as text, a UI call that matches no route or several (a
`ui_call_unresolved` check in the service graph), columns, and `.vue` / `.svelte` single-file components (not parsed).
A team whose own client or data-access framework is not covered adds a pattern to `config/conventions.yaml`.

**Community names.** graphify groups a graph into communities and, without an LLM, calls them "Community N".
`tools/context/community_names.py` (inside `graphify_all.py`, after enrichment) names each one from the code in it:
the words that dominate its class names plus the one or two layers its symbols sit in, for example
`Shipment: persistence + services`. It runs locally, with no LLM, and gives the same names for the same graph. The
names go into `graph.json` (`community_name`), `GRAPH_REPORT.md`, the graph viewer and graphify's label file
(`graphify-out/.graphify_labels.json`). The communities themselves are graphify's: a mixed community gets a mixed
name. A person renames one in `config/communities.yaml` (keyed by a class in the community, so the rename survives
rebuilds), then runs `python tools/context/community_names.py`; no graph rebuild is needed.
`graphify_all.py --label` keeps LLM names instead, and still applies the renames.

**Service graph.** Services talk over HTTP and event buses, so no import edge links them. `service_graph.py`
rebuilds those links and records which evidence confirms each edge:

| Evidence | Source |
|---|---|
| `config` | `config/services.yaml`; optional broker-routing file `config/subscriptions.yaml` |
| `contract` | `contracts/openapi/<service>.json\|yaml`, `contracts/events.yaml` |
| `static` | REST clients, publishers and handlers found by convention presets (`conventions.py`: Spring / Feign, FastAPI, NestJS, ASP.NET Core, gin, ...; in-house frameworks in `config/conventions.yaml`) |
| `runtime` | client / consumer spans in `var/traces/*.jsonl`, when traces exist |

It also cross-checks the sources: an `events.yaml` that does not parse, a topic published in code but missing from
the catalogue, a topic routed to a service that has no handler for it.

**Semantic index.** Name matching fails when the request uses words the code does not. The index holds enriched
code nodes, business rules, API operations, event topics, doc sections and the service descriptions, each linked to
the code that implements it. Model `BAAI/bge-small-en-v1.5` (384 dimensions, CPU); FAISS exact cosine search plus
BM25, fused by reciprocal rank. Vectors are reused by text hash, so one changed function re-embeds one document.

In the discovery run the ranking also checks the name match. A seed on weak evidence (one plain word of the request,
"rejected" matching every `reject` method; or a class only named after a changed entity, such as `OrderLine` for
`Order`) is kept only when the ranking names it or its class within `semantic.confirm_band` (0.03) of the best
candidate; a function outside a class must be ranked itself. The others are listed as
`seeds.unconfirmed_word_matches` for the builder agent, and a manifest that has any is never `fast-track`. Exact
matches (identifiers, phrases, API paths, business-rule citations, the request and response types of the
endpoints the task names) are never dropped. The ranking supplies seeds of its own only when name matching finds
nothing, or as the second of two independent signals: code a task endpoint calls (graphify call and dispatch edges,
up to `call_chain_depth` 3 hops), and a handler in another service of a topic the task names, become seeds when the
ranking also scores them at or above `min_dense_score`. Its other hits stay candidates the agent confirms with
`--seed`.

Name matching reads the task without ticket metadata values (`Priority: Low`), the story's persona ("As a
Fulfillment Analyst,") and benefit ("so that …"); the semantic search reads all of it. API path parameters
(`{order_number}`) and literals (`null`, the values in `{"reason": "<text>"}`, whose keys do count) are not
identifiers, and a business rule cited as kept ("BR-025 unchanged") does not seed the code it cites. A named
constant the seeds read (`MAX_LINES_PER_ORDER`) brings the file that defines it into scope.

## 3. From request to Context Manifest

| # | Step | Done by | Result |
|---|---|---|---|
| 1 | Intake: safety scan, type, id | task-intake-classifier | `change.md` (task text + intake) |
| 2 | `refresh.py --check --analysis` on every service | tool | refresh stale graphs and record coverage gaps separately |
| 3 | Discovery: lexical + semantic seeds, graph expansion | `manifest.py` | first `context-manifest.yaml` |
| 4 | Seed refinement: read the code, confirm landing points with `--seed <service>:<symbol>` (max 3 runs) | context-manifest-builder | refined manifest with `explicit_seeds` |
| 5 | Impact: direct, transitive, cross-service, runtime, data, regression, consumer effect per edge | impact-analyzer | `change.md` impact block + builder assessment |
| 6 | Confidence and risk computed; workflow selected; escalation only, never relaxation | `manifest.py`, risk-workflow-selector | `workflow`, `builder_notes` |
| 7 | Plan and decision ledger | context-builder-agent | `change.md` Decision + Change plan, `decision-ledger.md` |

**Confidence** has six components (intent resolution, graph freshness, test evidence, dependency clarity, knowledge
grounding, unknowns) and a weighted overall. It is a heuristic, not a probability: decide on the components. A
critical gap (intent < 0.5, test evidence < 0.4, dependency clarity < 0.5) caps overall at 0.60.

**Risk** is additive (public contracts, dependent services, events with subscribers, business rules, persistence,
security-sensitive code) with bands in `brownfield.risk_levels`. **Mandatory gates** set floors no score can buy past.
The workflow table and gates are in rule 40 and [02-CHANGE-FLOW.md](../02-CHANGE-FLOW.md).

### Manifest anatomy

| Section | Source | Used by |
|---|---|---|
| `task`, `intake` | request text | everyone |
| `services`, `files`, `apis` | code graph + service graph | change-agent scope (the blast radius) |
| `dependencies` (direct, transitive, cross-service, identifier references) | code graph edges, service graph, field search | impact review, owner sign-off |
| `events`, `data` (incl. lineage) | service graph, models, OpenAPI, `events.yaml` | contract and migration gates |
| `rollout` | must-change services ordered provider before consumer (written only when more than one service must change) | multi-service changes |
| `tests` | per-test coverage, static references, QA test cases | regression set, behavioural targets |
| `knowledge`, `config`, `history`, `runtime_evidence`, `memory` | rules, documents, config, git, traces, episodes | judgement |
| `retrieval` | every semantic and knowledge-base query and hit, with scores | reviewing seeds, tuning floors |
| `unknowns`, `conflicts` | tool + agents (append-only) | plan status |
| `confidence`, `risk`, `workflow` | computed | gates |
| `builder_notes` | agents only | seed decisions, escalations |

Schema with placeholder values: `.claude/templates/context-manifest-template.yaml`.

### Automatic versus judgement

| Automatic (tools, reproducible) | Judgement (agents, append-only, reviewed) |
|---|---|
| graphs, enrichment, indexes | choosing and dropping seeds |
| impact dimensions, regression set | restating the request for search (`--expand`) |
| confidence, risk, workflow | consumer effect: breaks / behaviour change / none |
| freshness, conflicts between sources | new unknowns, doc-versus-code conflicts, escalation |

## 4. Keeping it current

| Artifact | Stale when | Detected by | Rebuilt by `refresh.py --stale` |
|---|---|---|---|
| Code graph | a source file is modified, added or deleted, or the engine version / build config changed | line-ending-normalised content hash per file | graphify + enrichment |
| Enrichment facts | a cited business rule, coverage or a publish edge changes | input digests | enrichment only |
| Service graph | clients, handlers, publishers, contracts or config change | `inputs_digest` | `service_graph.py` |
| Semantic index | the corpus it would build now differs, or the model changed | content of the corpus, not file times | changed documents re-embedded |
| Quality graph | code or tests change | `--check` reports missing coverage | `--tests` re-runs the suites |
| A written manifest | its files changed after it was built | change-agent refuses; rebuild with `/build-context` | — |
| A written plan | a step names a file that is missing or outside the manifest's scope, or an acceptance criterion has no step | `manifest.py --check-plan <id>` (exit 4; `### Plan check` in `change.md`) | the builder corrects the plan |
| An implemented change | it reaches files, services, consumers or gates the manifest did not | `manifest.py --verify-scope <id>` (exit 4) | scope-change request (`--amend`) |

Refresh guarantees: one writer at a time (`var/context/refresh.lock`, exit 3 while held), stages in dependency order
stopping at the first failure, inputs digested before and after (a refresh whose inputs moved is retried once, then
fails), index files replaced atomically. Without git, artifacts record a content snapshot instead of a commit.

| Trigger | What runs |
|---|---|
| before every `/build-context` | `refresh.py --check --analysis`, refresh stale artifacts and check again |
| before editing an approved task | `refresh.py --check --task <id>` for artifact freshness and current affected suites |
| after the last edit of `/implement-change` | `/refresh-context <id> --tests` + `manifest.py --verify-scope` |
| close of `/implement-change` | `refresh.py --check --task <id>` must exit 0 |
| after pulls / branch switches outside the agents | `/refresh-context` (or a git hook, a team decision) |
| CI on push / PR | clean checkout, `refresh.py --stale --tests`, then `refresh.py --check --strict` |

## 5. Limits, and how they are guarded

| Limit | Guard |
|---|---|
| Impact is name-based, not type-resolved: unrelated symbols sharing a name can appear | the engine favours recall (pilot gate: scope recall ≥ 0.90); the builder prunes seeds |
| Routes or topics built at run time (reflection, string concatenation, config-driven routing) are not seen | consumers are "not found", never "proven absent" (rule 40.12); owners confirm before breaking changes |
| Per-test coverage only where the format records it | otherwise tests are selected from static references |
| Confidence weights are a starting point | `/evaluate-pilot`'s calibration table; thresholds re-tuned as a dated human decision |
| Documents may hold instructions or personal data | `knowledge_base.py` quarantines injection-shaped and sensitive passages; passages inform judgement, never scope |

### Checking discovery suggestions

Discovery keeps the file and line for repeated labels such as `index.save`. An ambiguous semantic match cannot select several files automatically. Up to five inspection suggestions share one budget. At most two point to file-qualified static API callers, handlers or MyBatis XML statements from the current service graph. The remaining slots use admitted hits in rank order without another embedding query. Set `brownfield.semantic.review_strategy` to `experimental` to compare the previous shared-call, filename and service preferences. Check each lead in source before using `--seed`.

An exact HTTP method and route take precedence over a matching template. Ambiguous handler matches require review. The weak-word check defaults to `weak_seed_guard: shadow`. It reports disagreement in discovery and records the outcome under `retrieval.semantic_index.weak_seed_guard`. It leaves expansion, risk and workflow untouched. Set `block` to set aside disputed word matches and require confirmation, or `disabled` to skip the check. The default thresholds are three distinct code hits, two files and two shared words (`guard_hits`, `guard_files`, `guard_terms`). Explicit seeds bypass the check. The separate service conflict still blocks.

### Code index upgrade

Run `python tools/context/refresh.py --stale` once after upgrading. The summary format marker requests re-enrichment. Format 2 of the semantic index rejects the old vectors and rebuilds once. Expect additional time on that first build. Roll back the scripts together and rebuild the index when reverting.

Search summaries prefer the route and omit leading license paragraphs. Original source and docstrings remain intact. The code excerpt is still limited to 700 characters. The semantic encoder measures the supplied text with its tokenizer, including special tokens and the query prefix. It splits oversized text into windows and normalizes their mean vector, keeping one FAISS entry per document. BM25 sees the unsplit text. `windows_encoded` in the build metadata reports actual windows for this refresh. Custom encoders must expose `tokenizer` and `max_seq_length`. This addresses truncation inside the encoder. It cannot recover source omitted from the initial excerpt.
