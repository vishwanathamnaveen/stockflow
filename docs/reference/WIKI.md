# The repository wiki: a DeepWiki-style map of an existing application

For anyone joining a brownfield codebase: engineers, testers, analysts, tech leads. The wiki is a set of HTML pages
you open from disk (`artifacts/wiki/index.html`). Each page explains part of the application, and every fact on it
links to the lines of code, configuration, contract, rule or document it came from.

It is built from what the context engine already computed (code graphs, service graph, registry, business rules,
documents, configuration, QA test cases, change manifests). It needs no hosted service, uploads nothing and adds no
graph database. Orientation only: changes still go through `/build-context` (rule 40.15).

## 1. Using it

```bash
python tools/context/refresh.py --check     # 0 = the engine is fresh (the wiki is built only from fresh evidence)
python tools/context/wiki.py build          # seconds; publishes artifacts/wiki/index.html (level simple)
python tools/context/wiki.py build --level detailed   # adds module and flow pages and the full tables
```

In Claude Code, `/build-wiki` runs the build; `/build-wiki explain=pending` also adds the AI-written explanations
(section 3), which cost model tokens and are off by default. `/build-wiki level=detailed` builds the detailed wiki.
Every graph build also writes graphify's own Markdown wiki (`<service>/graphify-out/wiki/index.md`: communities, the
most connected classes and their relations), a token-free map for agents. `/ask-codebase "<question>"` answers questions from the same
evidence (section 5).

| | **simple** (default) | **detailed** |
|---|---|---|
| Pages | Overview, Service, Tests, Configuration, Change history | all of simple + Module and Flow pages |
| Tables | first 10 rows (a note says how many more), no configuration-key tables, no topology edge table | every row up to the per-table limits |
| AI-written explanations (`explain=pending` only) | Overview and Service pages; at most 3 sections, 10 claims of 300 characters | the kinds in `narrative_kinds`; up to 8 sections, 40 claims |

Set the default in `config/wiki.yaml` (`level:`). `wiki.py status`, `pack` and `accept` follow the level the published
wiki was built with, so `refresh.py` reports freshness for the wiki you actually have.

| Page | What it shows |
|---|---|
| Overview | services and what each is for, the service topology (REST, events, gateway routes), the most connected classes, business rules, documents, known gaps |
| Service | purpose, entry points (APIs, events), modules, module dependencies, data model, configuration keys (secrets redacted), interactions with other services, business rules and the code implementing them, tests and linked QA cases, known gaps |
| Module (detailed) | each class and function with its signature, fields, routes, test count and coverage; what the module depends on and what uses it (for services with 8 or more source files) |
| Flows (detailed) | each HTTP route and event handler, with the code it reaches: calls, interface to implementation, and the REST call or event that leaves the service |
| Tests and quality | test files and coverage per service; QA test-case sources and cases not linked to any code |
| Configuration and contracts | OpenAPI contracts (or "routes from code"), configuration files, topics, rule tables |
| Change history | the change requests that went through `/build-context`: workflow, risk, services, evaluated or not |

Click a citation to see the captured lines in the side panel. The search box covers titles, headings and text.
A banner appears when the code has moved on since the wiki was built.

## 2. How a page is built

```
code, docs, config ──► context engine (graphs, indexes) ──► evidence records ──► pages ──► validate ──► publish
                                                               (wiki_evidence.py)  (wiki.py)  (wiki_store.py)
```

- **Evidence records.** Every fact is a record with a stable id (`code:<service>:<file>::<symbol>`, `api:<id>`,
  `rule:BR-12`, `config:<file>#<key>`, `qa:<case>`, `sg:<edge>`, `link:<relation>:<from>-><to>`, ...), its file and
  lines, how it was established (`parsed`, `static`, `inferred (name-based)`, `contract`, `config`, `runtime`, ...)
  and a hash of the cited text.
- **Diagrams** are drawn only from recorded edges. They say which edges are name-based inferences, and they are
  flowcharts: what an entry point can reach, not the order it runs in.
- **Validation before publication.** Every citation resolves; every cited span still hashes to what was captured
  (an edit during the build is caught); no path under `var/`, `.git/`, `.env`, keys or wiki output is cited; every
  diagram edge has evidence; ids and the page tree are consistent. A generation that fails is discarded. The
  previous one stays current.
- **Atomic publication.** A generation is written to a temporary folder, validated as a whole, renamed into
  `artifacts/wiki/generations/<id>/`, and `current.json` is switched. Readers keep the generation they opened. The
  last 3 generations are kept (`keep_generations`).

## 3. AI-written explanations

The generated layer shows facts. The explanation layer says what they mean ("the util module holds the date and
status helpers the services call before changing a project"). It is written by the documentation agent and checked
by the tool before it can appear:

1. `wiki.py pack <page>` writes the page's evidence pack: purpose, the generated Markdown, every evidence record with
   its excerpt.
2. The agent writes a draft: sections of short claims, each citing evidence ids from the pack, marked `direct` or
   `inference`, plus `unknowns` (template `wiki-page-draft-template.md`).
3. `wiki.py accept <draft>` rejects a claim without evidence, evidence outside the pack, a backticked identifier
   that the cited evidence does not contain, a rule id without that rule's evidence, and links, HTML or diagrams in
   claim text. A draft written for evidence that has since changed is rejected too.
4. The next `wiki.py build` shows the explanation under **AI-written**, with *Inferred* claims marked.

A valid citation proves the source exists, not that the sentence is right: review a sample of explanations by hand
during the pilot. Accepted explanations live in `artifacts/wiki/narrative/` (commit them; the rest of
`artifacts/wiki/` is rebuilt in seconds and is git-ignored).

## 4. Keeping it current

Each page has two digests:

| | Covers | When it changes |
|---|---|---|
| `input_fingerprint` | evidence ids + the hash of their text, the page's discovery selectors (every API, module member, config key, case it was planned from), policy, renderer | what the page says changed: its explanation is hidden until rewritten |
| `markdown_digest` | the generated page, including line numbers | only lines moved: a rebuild corrects the citations and keeps the explanation |

After every successful refresh, `refresh.py` runs `wiki.py status`. It prints `wiki: fresh`, or how many pages are
stale, have moved citations, are new or were removed. That status line is separate: a stale wiki never fails a
refresh. `/build-wiki` then republishes only what changed. When nothing changed, `wiki.py build` says
`wiki is current` and writes nothing.

| Change | Wiki response |
|---|---|
| a function's body changes | pages citing it are stale; their explanations are hidden |
| a new API, module, config key or QA case | the selector digest changes: the page that lists it is stale (even with no citation yet) |
| a symbol is renamed or removed | pages citing it are stale or removed; navigation updates |
| lines move, text unchanged | citations moved: republished with new lines, explanations kept |
| `config/wiki.yaml` or the renderer changes | every page's fingerprint changes (policy digest) |
| nothing changed | `wiki is current`, no new generation |

Generated wiki output is never an engine input. `artifacts/`, `var/` and `graphs/` are excluded from the document
corpus, the knowledge base and the source state, even when `docs.roots` or `knowledge_base.roots` are widened
(`common.is_generated_output`). So a generated page can never count as independent grounding for the facts it was
generated from.

## 5. Questions: `/ask-codebase`

`wiki.py query "<question>"` collects evidence. It does not answer. The agent answers from the result.

1. checks the engine is fresh (exit 2 when stale), resolves the snapshot
2. hybrid search (FAISS + BM25) over code, rules, APIs, topics, documents and configuration
3. maps each hit to evidence and expands a bounded set of relationships: callers and callees, the API a handler
   serves, outbound REST calls and events (a client called through an unresolved attribute such as
   `clients.catalog.get_product` is marked `inferred (name-based)`), cited rules, tests
4. reads the spans from the working tree, so citations are current
5. adds wiki pages that cite the same evidence, only from a fresh generation, marked `derived`

The result carries `citations`, `related_entities`, `dependency_paths` (each with its resolution), `wiki_pages`,
`unknowns` (for example "no consumers found in the declared boundary"), `freshness` and `truncation`. There is no
numerical confidence.

## 6. Steering: `config/wiki.yaml`

Optional (scaffold installed with defaults): `level` (`simple` or `detailed`, section 1), `title`, `exclude_pages`
(globs), `purposes` (per page, given to the agent), `module_pages_min_files`, `flow_depth`, `max_flow_nodes`,
`max_flow_pages` (these four apply at level detailed), `keep_generations`, `exclude_paths`, `narrative_kinds`. It
selects and bounds pages; it cannot add facts.

## 7. Limits

- Edges are as good as the extraction: name-based call edges can point at the wrong same-named method, and a call
  through an unresolved receiver has no edge (flows say so; the REST hop is matched by method name and labelled).
- Static HTML: no server, so no in-page chat. Questions go through `/ask-codebase`. A local server and an MCP
  adapter over the same functions are possible later.
- Explanations need the Claude Code workflow (or a configured model). The generated layer needs no model.
- Large services: pages are bounded (tables cap rows and say how many were left out, diagrams cap at 40 nodes).
- Mermaid 11.17.2 is bundled (`wiki_assets/`, MIT licence) so pages render offline.
