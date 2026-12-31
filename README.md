# Brownfield Starter Kit

Use Claude Code safely on an **existing** codebase. Before any code changes, the kit maps what a request touches
(code, services, tests, documents) into a **Context Manifest**. The manifest decides how much human approval is
needed, and every change ends with a scorecard.

```
 SETUP (once)              EVERY CHANGE                                        END OF PILOT
 install.py ─► refresh.py ─► /build-context ─► gate ─► /implement-change ─────► /evaluate-pilot
                             manifest + plan   human   tests + code + scorecard  go / extend / stop
                             + fresh review    (none on fast-track: the run goes straight on)
```

**[Development history and reasons for each change](CHANGELOG.md)** covers the original kit through RC4, with links to code, tests and commit diffs.

For **2.16.0-rc.4**, see the [release notes](RELEASE-NOTES.md) and
[testing guide](P0-CHANGES-AND-TESTING.txt). Section 13 covers Windows, macOS and Linux rollout checks.
Use [codex/brownfield-pilot-rc4](https://github.com/vishwanathamnaveen/stockflow/tree/codex/brownfield-pilot-rc4) for installation.
Check the **RC4** sheet in [the results workbook](audit/Brownfield-Test-Metrics.xlsx) for the platforms tested.

## 1. What you need

| Need | Notes |
|---|---|
| Python **3.12** | The locked package versions do not install on 3.10 / 3.11; 3.13+ may lack wheels. Your code can be in any supported language. |
| Node.js | For the token status line and dashboard. Without it the installer skips both and says so; everything else works. |
| Claude Code | Opened at the application folder. |
| git | Recommended. Without it, manifests carry no change history. |
| Your services' own build tools | Maven, Gradle, dotnet, npm, go, pytest: whatever runs their tests. |
| Package and model access | Use the approved mirror or [offline setup](docs/OPERATIONS.md#offline-setup). For a TLS-inspecting proxy, see [Corporate proxy](#corporate-proxy-windows-behind-zscaler). |

## 2. Make the folders and clone your code

```
<root>/
├── brownfield-starter-kit/      ← this kit
└── <app>/                       ← application folder: install the kit HERE
    ├── <repo-1>/                ← every repo / microservice cloned inside
    ├── <repo-2>/
    └── <qa-tests>/              ← test repo, if any
```

- Clone **before** installing (an empty folder gives `0 services`).
- One repo only? `<app>` is that repo's clone.
- On Windows use a short root such as `C:\src`, not Documents or Downloads.

## 3. Install and check the application

Run from `<root>`. Substitute the application path and a new private backup directory outside it. Review the
preview before applying. Initial indexing time depends on the repository, hardware and model cache.

```
python brownfield-starter-kit/install.py <app> --backup <backup>
python brownfield-starter-kit/install.py <app> --backup <backup> --apply
cd <app>
python scripts/setup_toolchain.py                       # packages + model
source .venv-context/bin/activate                       # Windows: .venv-context\Scripts\activate
python tools/context/discover.py --check                # read-only registry check
python scripts/run_tests.py --preflight                 # inspect suite settings without executing them
python tools/context/refresh.py --stale --tests         # after review, run the full baseline and build
python tools/context/refresh.py --readiness             # inspect freshness, inventory and suite results
```

1. Review the analysis targets and module groups against the application layout. Confirm deployment boundaries
   from the application's deployment configuration. After toolchain setup, run `python tools/context/discover.py --check`
   before building graphs. See [layout recipes](docs/LAYOUT-RECIPES.md) for registry checks and overrides.
2. Review the native commands and report paths before executing tests. Open `<app>` in Claude Code and run
   `/build-context "<request>"`. For analysis with test gaps, use the [analysis path](docs/01-SETUP.md#3-build-the-graphs-and-indexes).
   Use `refresh.py --check --task <id>` for an approved change and `refresh.py --check --strict` after the
   [full release run](docs/01-SETUP.md#clean-checkout-and-ci).

The installer preserves existing `config/services.yaml` and `.claude/config.yaml` files during installation
and upgrade. Review any `keep (yours)` entries and merge missing layout settings before building graphs.
See the [setup guide](docs/01-SETUP.md#clean-checkout-and-ci) for preserving edited community names.

Each target’s description is taken from its build file, OpenAPI file or
README, and its owner from a `CODEOWNERS` file when available. Confirm both in `config/services.yaml`.
An unknown owner permits analysis. Strict release checks require a named owner for every target, including shared code.

If the preview's layout is wrong and you cannot fix it by moving folders, run `/setup-context` in Claude Code instead
of the `refresh.py` line. It walks you through the layout and then does the same build.

**If something goes wrong**

| Problem | Fix |
|---|---|
| `0 services` | Repos are missing or elsewhere. Clone them into the application folder, run `python tools/context/discover.py --write`, then `refresh.py` again. |
| Wrong services or test commands | Correct `config/services.yaml`, repeat the registry check and preflight, then rerun the full baseline. |
| A test suite fails | Record the failure. For analysis only, refresh stale artifacts and run `refresh.py --check --analysis`. Required test failures still block execution and release. |
| Install fails on Python 3.13+ | Install 3.12, delete `.venv-context`, rerun `setup_toolchain.py` with the 3.12 interpreter (Windows: `py -3.12 scripts\setup_toolchain.py`). |
| Anything else | [TROUBLESHOOTING.md](docs/TROUBLESHOOTING.md), or `/toolchain-doctor <app>` in Claude Code opened at the kit folder. |

### Corporate proxy (Windows behind Zscaler)

Once per laptop, before section 3: in **Company Portal**, install **Python SSL certificate** and **Git Zscaler
certificate**, then reopen all terminals and VS Code. Other proxies: [TROUBLESHOOTING.md](docs/TROUBLESHOOTING.md).

## Commands

One or two commands per change, one at the end of the pilot:

| Command | When |
|---|---|
| `/prepare-story "<request>"` | optional for ambiguous requests. [Clarify the action](docs/STORY-INTAKE.md) and inspect likely operations before expanding scope. See [DolphinScheduler results](audit/story/README.md). |
| `/build-context "<request>"` | every requirement or bug: writes the plan to `artifacts/changes/<id>/change.md` and has it reviewed in a fresh context; a low-risk (`fast-track`) change is then implemented in the same run |
| `/implement-change <id>` | after you approved the plan: tests, code, reviews, and the scorecard |
| `/evaluate-pilot` | end of the pilot: go / extend / stop |

Used occasionally:

| Command | When |
|---|---|
| `/setup-context` | once, only when the install preview shows a wrong layout |
| `/evaluate-change <id>` | a request that ended in `clarify` or was abandoned, or to score a change again |
| `/refresh-context` | graphs are stale after edits made outside the flow |
| `/build-wiki`, `/ask-codebase "<question>"` | read-only: learn the code |

## Gates: who approves before code

`/build-context` picks the approval path from the confidence and risk it computed. You do not choose it, and the
agent can only make it stricter.

| Path | Selected when | Before code |
|---|---|---|
| `fast-track` | confidence ≥ 0.80, risk low, no critical gap, nothing blocking in the fresh-context review | nothing: the change is implemented in the same run |
| `plan-approve-execute` | anything else up to medium risk | a person approves the plan |
| `guarded` | high or critical risk | plan approved + sign-off from the owner of every impacted service |
| `clarify` | confidence below 0.60, or a blocking question | no code: answer the questions, run `/build-context` again |

- **To approve:** write `Approved by <name> <YYYY-MM-DD>` in the **Approval** row of `change.md` → Decision. For
  `guarded`, each owner also fills the **Owner sign-off** row (`<service>: <owner> <date>`). When a service has
  no owner recorded, the approver names who signs for it.
- **Always escalated, whatever the score:** an API or event contract change needs at least plan approval. A database
  change with no migration tooling, security-sensitive code, or an event change while
  `contracts/events.yaml` does not parse is `guarded`.
- **After code, on every path:** a person reviews the diff (`guarded` adds a security review). The agent never
  commits or pushes.
- **Reviewed in a fresh context:** before any gate, a reviewer that has seen none of the conversation reads the
  plan against the code and lists what is wrong, missing or assumed (`## Goldfish review` in `change.md`). The
  reviewers after code start the same way. A blocking finding always sends the plan to a person.
- **A plan with no code:** `/build-context "<request>" mode=analyze`.

Thresholds are in `.claude/config.yaml` (`brownfield.confidence`, `brownfield.risk_levels`). Full table and
examples: [docs/02-CHANGE-FLOW.md](docs/02-CHANGE-FLOW.md), step 2.

**Optional: limit which services may be changed.** By default any service in `config/services.yaml` can be changed
through the gates above. To restrict a pilot to named services, list them in `brownfield.enabled_services` in
`.claude/config.yaml`; a request that must touch a service outside the list then gets no code (`analyze-only`).

## What you get for your stack

Every listed language gets symbols (classes, functions, fields and who references them), which is what scope and
impact are built from. Framework facts (routes, events, tables, REST clients) need a convention preset.

| Language | Symbols | Built-in presets for framework facts |
|---|---|---|
| Python | yes | FastAPI, Flask |
| Java, Kotlin, Groovy | yes | Spring (web, messaging), JPA, JAX-RS, Micronaut |
| C# | yes | ASP.NET, EF Core |
| TypeScript, JavaScript | yes | NestJS, Express, TypeORM, Node messaging |
| Go | yes | net/http routes and clients |
| PHP | yes | Laravel, Symfony (routes only) |
| Ruby, Rust, Scala, Swift, C, C++ | yes | none |

- **No preset for your framework** (Django, Rails, front-end frameworks, mobile and others): impact analysis still
  works on symbols, but the service graph has no routes, events or tables for that service until you add a preset
  in `config/conventions.yaml`.
- **SQL evidence:** With the SQL grammar installed, Graphify extracts objects such as tables, views and routines
  from repository `.sql` files. Static references can link code to these definitions. Check dynamic SQL,
  external schemas and column-level impact independently.
- **Outside the symbol adapters:** shell, HTML and other templates, infrastructure files and unlisted languages.
- **Verified end to end** on Python and Spring Boot only. The other rows are covered by the kit's reference tests,
  not by a full pilot.
- **Limits:** impact is name-based (favours recall); routes built at run time are not detected; confidence is
  calibrated on one pilot.

## One kit for new and existing code

An application that starts as a new build becomes existing code as soon as its first version is written, so the kit
ships both sets of commands in one install:

- **Building a new application from requirements (greenfield):** `/generate-brd`, `/propose-architecture`,
  `/plan-sprint`, `/generate-ui-design`, `/implement-api`, `/implement-ui`, `/expand-test-coverage`, `/run-tests`,
  `/run-eval`, `/close-eval-gaps`, `/review-changes`, `/application-summary`. These assume Spring Boot and Next.js.
- **Changing existing code (brownfield):** the commands in the tables above. Once code exists, every requirement,
  bug or refactor goes through `/build-context` and `/implement-change`.

All 21 commands: `.claude/commands/README.md` in the application folder.

**Moving from the first set to the second.** When the first version of a new application is written, run
`python tools/context/refresh.py --stale --tests` once (after `python tools/context/discover.py --write` if no
service is registered yet). From then on, changes to that code start with `/build-context`.

## Token dashboard

Pass `--no-dashboard` to leave existing dashboard settings untouched. By default the installer wires two Claude Code features into `.claude/settings.json`, merging them with any settings already
there (both need Node.js):

- **Status line:** tokens and cost for the current prompt and the session, live, in the Claude Code status bar.
- **Stop / SessionEnd hook:** after each reply it records the session's exact token usage in
  `artifacts/metrics/token-usage/<session>.json` and rebuilds the dashboard `artifacts/metrics/token-report.html`
  (per prompt number, subagent and step). A one-line note in the chat shows the prompt's tokens and cost.

From the terminal (plain Node, costs no tokens): `node tools/token-report.mjs` (latest session),
`--watch` (live), `--sessions`, `--html`. Prices are in `.claude/token-pricing.json`; update it when
Anthropic prices change. Metrics omit prompt text, command strings, tool inputs, subagent descriptions and transcript paths. Existing raw files and source transcripts are unchanged. Review retention separately before sharing any output. Command rollups are unavailable for anonymized records. `artifacts/metrics/` stays local. Turn parts off with
`TOKEN_METRICS_NOTE=0`, `TOKEN_METRICS_HTML=0`; `TOKEN_METRICS_DIR` moves the output.

## Before release

[Operations](docs/OPERATIONS.md) covers recovery, offline setup and the optional workflow journal. [Backlog status](audit/backlog.md) separates implementation from production acceptance.

[Clean checkout and CI](docs/01-SETUP.md#clean-checkout-and-ci) covers Git inventory, independent test evidence, worktrees and rollback. Python dependencies and test settings live under `tools/context/`. Review native commands and configure JUnit XML and coverage before running the full test gate.

## Ground rules

- No manifest, no change. Graphs and manifests come only from the tools.
- No invented business rules, owners or tests.
- The wiki and `/ask-codebase` help you learn the code; they never justify a change.

## Learn more

| Guide | For |
|---|---|
| [GLOSSARY.md](docs/GLOSSARY.md) | everyone: the kit's terms on one page |
| [01-SETUP.md](docs/01-SETUP.md) | tech lead: install and pilot setup |
| [02-CHANGE-FLOW.md](docs/02-CHANGE-FLOW.md) | every engineer: one change end to end |
| [03-EVALUATION.md](docs/03-EVALUATION.md) | tech lead, QA: scorecards and pilot exit |
| [LAYOUT-RECIPES.md](docs/LAYOUT-RECIPES.md) | unusual repo shapes |
| [TROUBLESHOOTING.md](docs/TROUBLESHOOTING.md) | everyone |
| [reference/](docs/reference/) | how the engine and wiki work |
| [PLAYBOOK.html](docs/PLAYBOOK.html) | stakeholders: one-page overview |
