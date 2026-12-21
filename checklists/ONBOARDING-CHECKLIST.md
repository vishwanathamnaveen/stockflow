# Onboarding checklist: day 0 to pilot exit

Repo: ____________  Tech lead: ____________  Pilot service: ____________  Start date: ____________

## Day 0: decide
- [ ] Review [checkout, recovery and offline setup](../docs/OPERATIONS.md) and rehearse rollback.
- [ ] Pilot service chosen: has tests, an owner, and changes coming up
- [ ] Who signs for each service on a `guarded` change is known (a `CODEOWNERS` file records it for the kit)
- [ ] Documents for `knowledge/` collected and confirmed free of personal / regulated data (or none)
- [ ] Repo layout matched to a recipe in `docs/LAYOUT-RECIPES.md`: ____

## Day 1: install and set up ([01-SETUP.md](../docs/01-SETUP.md))
- [ ] behind a TLS-inspecting proxy: company certificates installed on every engineer's laptop, terminals and editor
      reopened ([README, Corporate proxy](../README.md#corporate-proxy-windows-behind-zscaler))
- [ ] installation done by hand in a terminal (not by an agent), Python 3.12, short application path (`C:\src\<app>`)
- [ ] `install.py <repo>` dry run read; `--apply` run; `keep (differs)` files reviewed
- [ ] `python scripts/setup_toolchain.py` exits 0 (venv, locked packages, model, offline smoke); its python activated;
      `--check` exits 0
- [ ] discovered layout reviewed (`python tools/context/discover.py`): services, test commands, and the
      descriptions and owners it found (git is optional)
- [ ] each service's `test_command` + `coverage` agreed (Python: default pytest); `python scripts/run_tests.py` green
- [ ] `python tools/context/conventions.py`: languages and presets per service look right (routes, handlers, tables)
- [ ] QA test cases: `brownfield.test_cases` set when they live elsewhere; `python tools/context/test_cases.py` loads them
- [ ] Claude Code opened at the repo root; `/build-context` listed
- [ ] build: `python tools/context/refresh.py --stale --tests` exit 0 (wrong layout only: `/setup-context`, gate 1
      confirmed, failing suites listed, not "fixed", `artifacts/audit/<date>-setup-context.md` exists)
- [ ] `refresh.py --check` exit 0; smoke search and smoke manifest pass
- [ ] optional: `/build-wiki` run, `artifacts/wiki/index.html` shared with the team; if explanations were requested (`/build-wiki explain=pending`), a sample of them reviewed by a human

## Days 2–3: close gaps on the pilot service
- [ ] OpenAPI contract present (if it has an API)
- [ ] business rules a human confirmed, in `docs/business-rules.md`
- [ ] test suite green, with per-test coverage present
- [ ] `contracts/events.yaml` strict YAML (if it has events)
- [ ] `/refresh-context` after the gap fixes; `--check` exit 0
- [ ] optional: pilot limited to named services in `brownfield.enabled_services` (human edit; empty = no limit)
- [ ] verified a clean build with local graphs and `refresh.py --check --strict` in isolated CI

## Weeks 1–3: pilot ([02-CHANGE-FLOW.md](../docs/02-CHANGE-FLOW.md))
- [ ] team walked through one change together (fast-track)
- [ ] ≥ 5 change requests through `/build-context` → gate → `/implement-change` (scorecard written)
- [ ] at least one `clarify`, one `plan-approve-execute` and one `guarded` change, so every gate is exercised
- [ ] every episode recorded with a lesson where something surprised you

## Pilot exit ([03-EVALUATION.md](../docs/03-EVALUATION.md))
- [ ] `/evaluate-pilot` run: verdict ____  (GO / EXTEND / STOP)
- [ ] calibration table reviewed; `brownfield.confidence` re-tuned or kept, with a dated entry in `docs/harness/decisions.md`
- [ ] wider use decided; when `enabled_services` is set, next services to add: ____________ (human edit)
- [ ] retro: top 3 lessons shared with the next team
