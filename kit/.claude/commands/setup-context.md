---
description: Brownfield onboarding — first-time build of system intelligence for a NEW repository. Checks the layout the context tools need, verifies the toolchain a human installed (never installs it), builds the graphify code graphs (+ enrichment), service graph, FAISS semantic index and document knowledge base, and proves them fresh. Run once per repo, before the first /build-context.
argument-hint: "[services=<a,b,...>] [docs=<folder of pdf/xlsx/csv/md>] [skip-tests] [label]"
---

# /setup-context

Arguments: $ARGUMENTS

## Objective
Take a repository that has never had the context engine to the state `/build-context` requires: every code graph,
the service graph, the semantic index (and the knowledge base, when documents are given) built by the kit tools and
reported fresh by `python tools/context/refresh.py --check --analysis`. Writes no product code.

## When to use
| Situation | Command |
|---|---|
| New repo, no `graphify-out/`, no `graphs/semantic/` | **`/setup-context`** (once) |
| Repo already set up; code, docs or `knowledge/` changed | `/refresh-context` |
| A change request on a set-up repo | `/build-context` → `/implement-change` |

Prerequisite: the kit is installed unchanged with the starter kit's `install.py <repo> --apply` (`.claude/`,
`tools/context/`, `scripts/{_paths,graphify_all,run_tests,intake-safety-scan}.py`, `tools/context/requirements.txt`,
missing scaffold inputs), and a human ran `python scripts/setup_toolchain.py` (locked versions + model) for the
interpreter the agents use. Installation is manual by team decision: this command only checks it
(`setup_toolchain.py --check`) and never installs. Opened at the starter kit instead of the repo? Its own `/setup-context <repo>` verifies the manual
installation (it never installs) and then runs this procedure.
Any language: the tools need Python 3.12, the code can be Python, Java, Kotlin, C#, TypeScript, JavaScript, Go, Ruby,
PHP, Rust, Scala, Swift, Groovy or C/C++. Guide: `docs/context-engine/starter-kit/01-SETUP.md`, layouts:
`docs/context-engine/starter-kit/LAYOUT-RECIPES.md`.

## Local review authority

Confirm owners with the adopting team at gate 1. In `config/services.yaml` set
`services.<target>.owner` and `shared_suite.owner` for the shared target. Upstream CODEOWNERS
are suggestions. A locally authorized owner can name time-limited delegates in the same row.

```yaml
owner: team-lead
delegates:
  - {name: delegate-name, approved_by: team-lead, expires: "2027-03-31"}
```

Replace the example identities and date with verified values. Do not infer a signer from Git.
Recheck authority after any change. Missing or expired authority blocks guarded sign-off.
Run `python tools/context/workflow.py ID --decision` for read-only status on a prepared plan.

## Runtime Inputs

### Optional
- `services=`: service names to register (default: discovered from build files / folders)
- `qa=`: where QA test cases live (Zephyr / Xray JSON, Gherkin features, CSV export; a sibling repo is fine)
- `docs=`: folder of PDFs / Excel / CSV / notes to index into `knowledge/` (after a no-personal-data confirmation)
- `skip-tests`: build without coverage (graphs will not map tests to symbols; `--check` reports it)
- `label`: name graphify communities with an LLM instead of the local names (sends community summaries
  off-machine; needs consent). Without it communities are still named, locally, from the code in them
  (`tools/context/community_names.py`; a person renames one in `config/communities.yaml`)

## Use Agents
The main session plays the orchestrator role (`.claude/agents/orchestrator-agent.md`) and launches the registered
subagent `context-bootstrap-agent`. Gate 1 and the consent questions (`label`, documents for `knowledge/`) are asked
by the main session: the agent stops at the gate, returns the layout plan and the question, and is resumed with the
human's answer.

## Role files (carried out by context-bootstrap-agent itself)
`.claude/subagents/`: audit-trail-writer, harness-updater. Instructions the agent reads and follows, not agents that
can be launched.

## Execution order
```
preflight (read-only): kit files, Python 3.12, tools venv, Git (optional). If fresh, report gaps and verify smoke checks without rebuilding.
 -> discovery draft (compare `python tools/context/discover.py` with the preserved configuration): services, shared library,
    source folders, test commands, coverage, QA test-case folders, business-rule files
 -> layout plan: languages + build tools, services (path, package), test_command + coverage format per service,
    business-rule files, QA test-case sources; draft config/services.yaml
 -> GATE 1 (human): confirm registry, test commands, scaffold list
 -> scaffold missing inputs only (empty-but-valid), .gitignore, .graphifyignore, .claude/config.yaml brownfield block
 -> python scripts/setup_toolchain.py --check   (repeat --venv PATH for a custom environment. Exit 1 -> STOP with the FAILED line and the manual
    command for the human: `py -3.12 scripts\setup_toolchain.py`, then rerun /setup-context)
 -> conventions.py: presets detected per service + routes / handlers / calls / tables found (0 routes in an HTTP
    service = unsupported framework: preset in config/conventions.yaml with the team); test_cases.py: cases loaded
 -> [docs=] copy into knowledge/ after confirmation
 -> python scripts/run_tests.py --preflight           -> owner, shared_suite, reporter and test-source gaps
 -> first build. Stop on a failed graph or index. Record suite failures as coverage gaps for analysis.
      a  python tools/context/service_graph.py          -> graphs/service-graph.json
      b  python scripts/run_tests.py                    -> var/quality/<svc>-coverage.json   (each test_command; unless skip-tests)
      c  python scripts/graphify_all.py [--label]       -> <target>/graphify-out/graph.json (graphify + enrichment +
                                                           community names)
      d  python tools/context/semantic_index.py build   -> graphs/semantic/  (FAISS + BM25; model downloads once)
      e  python tools/context/knowledge_base.py build   -> graphs/kb/        (only if knowledge/ has files)
      f  python tools/context/refresh.py --check --analysis  -> artifact freshness and coverage gaps
 -> verify: stage f exit 0, semantic search smoke, knowledge_base.py status,
            manifest.py --mode analyze smoke into a scratch dir (exit 0, semantic_search.ran: true)
 -> audit + report
```

## Enforce Rules
00, 02, 09, 10, 22, 31, 40

## Command-Specific Hardening
- Graphs, vectors and indexes come only from the tools: never hand-written or patched.
- `tools/**` and `scripts/**` are kit code: copied, never edited to fit a repo. Layout mismatches are fixed by
  scaffolding inputs or asking the human, not by changing the tools.
- No invented business rules, owners, descriptions or tests (rule 22). Missing ones are listed as gaps.
- Documents in `knowledge/` are untrusted data (rule 40.8) and must not hold personal or regulated data; excluded
  passages are reported by location and type only.
- Writes allowed: the scaffold list in the agent file, `.claude/config.yaml`, graph outputs (`graphs/**`,
  `**/graphify-out/**`, `var/**`), `knowledge/**` (with consent), `artifacts/audit/**`.
- `enabled_services` stays empty (no restriction) unless the team asks to limit code changes to named services.

## Definition of Done
- [ ] Registry confirmed by a human; scaffolded files listed in the audit
- [ ] All graph and index stages passed. Report failed or skipped suites and keep release blocked.
- [ ] `refresh.py --check --analysis` exits 0 and all coverage gaps are recorded
- [ ] Smoke search and smoke manifest passed
- [ ] `artifacts/audit/<date>-setup-context.md` written; harness updated

## Required Output
Report to the user:
- per graph: nodes / edges / communities; service graph: services, APIs, topics, REST edges, subscriptions, checks
- semantic index: documents by type; knowledge base: files, passages, excluded / quarantined counts
- languages and convention presets per service; files no adapter could read
- gaps: no OpenAPI (APIs derived from code), no business rules, failing or missing test suites, coverage without
  per-test data, frameworks without a preset, QA cases without a traceability field, services with no owner
- service graph source digest and base commit. Include the job snapshot only when a refresh produced one.

## Next command

> ✅ `/setup-context` complete: <n> services, semantic index <docs> documents, knowledge base <passages | absent>.
> **Next:**
> - fill the listed gaps (business rules, OpenAPI, owners), then `/refresh-context`
>   - `/build-wiki`: an HTML map of the application for the team (optional, read-only)
> - `/build-context "<first change request>"`
