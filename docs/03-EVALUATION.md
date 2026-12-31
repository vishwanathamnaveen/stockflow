# 3. Evaluation: did the brownfield path work?

Evaluation happens at four levels. The first three are deterministic (`tools/context/evaluate.py`, the tests) and the
fourth is a human decision based on their numbers.

| Level | When | How | Output |
|---|---|---|---|
| 1. Setup | after the first `refresh.py` build (or `/setup-context`) | `refresh.py --check --analysis`, smoke search, smoke manifest | setup audit |
| 2. Each change | the last step of `/implement-change`; for a closed `clarify` or an abandoned request, `/evaluate-change <id>` | `evaluate.py change <id> --write` | `## Evaluation` in `artifacts/changes/<id>/change.md` |
| 3. The pilot | after ≥ 5 recorded changes, or at the end of the pilot window | `/evaluate-pilot` | `artifacts/evaluation/<date>-pilot-evaluation.md` + GO / EXTEND / STOP |
| 4. The kit itself | after upgrading the kit or editing `tools/context/` | reference tests + sample repo smoke | test report |

## 1. Setup evaluation

| Check | Pass |
|---|---|
| `python tools/context/refresh.py --check --analysis` | Exit 0 for fresh artifacts. List missing coverage separately. |
| `python tools/context/semantic_index.py search "<a service description in business words>" -k 3` | the right service in the top 3 |
| smoke `manifest.py ... --mode analyze --out <scratch>` | exit 0, `seeds.semantic_search.ran: true` |
| `knowledge_base.py status` (when documents exist) | `fresh`, excluded passages reported by location only |

Use `python tools/context/refresh.py --readiness` to distinguish inventory and suite gaps from stale artifacts.
Plain `--check` includes coverage presence. [Release validation](01-SETUP.md#clean-checkout-and-ci) requires
the full suite and `--check --strict`, even when analysis and task checks pass.

## 2. Per-change scorecard: `evaluate.py change <id>`

What it checks:

| Check | Severity if it fails |
|---|---|
| `change.md` (with Task text, Impact analysis, Change plan), `context-manifest.yaml`, `decision-ledger.md` exist | FAIL |
| semantic search ran for the manifest | FAIL (WARN for manifests older than the semantic gate) |
| fast-track despite `confidence.critical_gaps` | FAIL |
| executed workflows: `change.md` has a filled `## Verification` section (or a `verification.md` from before kit 2.8.0) | FAIL if the outcome was success, else WARN |
| an episode is recorded | WARN |
| files changed outside the predicted scope | **FAIL on fast-track** ("fast-track incident"), WARN otherwise |
| outcome `failed` | FAIL on fast-track, WARN otherwise |
| a command audit exists: a row under `## Command audit` in `decision-ledger.md` (or an `artifacts/audit/` file that names the task id) | WARN |
| maximum repair iterations used | WARN |
| major / blocking unknowns | INFO |

Verdict: any FAIL → **FAIL** (exit 2), any WARN → **ATTENTION** (exit 1), else **PASS** (exit 0).

**Scope accuracy.** Tests are excluded on both sides, since tests may always change:

- **recall** = fence ∩ changed / changed: did the manifest anticipate everything that had to change? A miss is
  the expensive error: the change touched code nobody had analysed. The fence is the manifest's `files` +
  `supporting_files`, the same set `--verify-scope` checks. Recall is the safety metric and is always measured on it.
- **precision** = edit ∩ changed / edit: how many of the files the manifest expected to be edited were edited?
  `edit` is the manifest's `edit_candidates`. Since kit 2.15.0: the files of the seeds (every must-change service)
  and of the code that reads an exact identifier the task names, the definitions of constants and config keys the
  seeds read, a contract only when the task changes it, and the rules file only when the task changes a rule
  (kit 2.8.0 to 2.14.0: the files of every direct symbol plus every supporting file).
  The fence also holds everything the change can reach, which is there to be reviewed, not edited, so a perfect
  impact analysis used to score a low precision.
- **review precision** = fence ∩ changed / fence: the measure `precision` had before kit 2.8.0, reported beside
  the new one so earlier results stay comparable. A manifest without `edit_candidates` has precision = review
  precision. Low precision of either kind costs review time, not safety.

The pilot report shows both means and how many changes were measured on each basis. The exit-gate thresholds are
unchanged; while a pilot mixes manifests from before and after 2.8.0, read the precision gate with the review
precision beside it, and re-set `brownfield.evaluation.min_scope_precision` only once the new measure has data.

The agent appends a cause, an owner and a fix for every FAIL / WARN. It never edits the numbers, and it never
back-fills missing evidence (writing a Verification section for checks that were not run is itself a FAIL of rule 10).

## 3. Pilot evaluation: `evaluate.py pilot [--since YYYY-MM-DD]`

It aggregates every manifest under `artifacts/changes/` and every episode in `artifacts/memory/episodes.jsonl`
(the latest line per task id wins), then applies the exit gates from `brownfield.evaluation` in `.claude/config.yaml`:

| Gate | Default | Fail means | Severity |
|---|---|---|---|
| recorded episodes | ≥ 5 | too little evidence to decide | WARN |
| fast-track incidents | ≤ 0 | the cheapest path let an unanalysed change through | FAIL |
| mean scope recall | ≥ 0.90 | manifests miss files that must change | FAIL |
| mean scope precision | ≥ 0.50 | manifests over-scope | WARN |
| success rate of executed changes | ≥ 0.80 | changes fail even with context | FAIL |
| change scorecards with FAIL | 0 | an evidence trail is broken | FAIL |

Other metrics in the report: workflow mix, outcomes, mean repair iterations, how many changes needed a scope
amendment, and **confidence calibration**, meaning the outcomes per confidence band (≥ 0.80, 0.60–0.79, < 0.60).
If the ≥ 0.80 band does not succeed clearly more often than the lower bands, the thresholds in
`brownfield.confidence` are not telling you anything for this repo. Re-tune them (a human decision, recorded in
`docs/harness/decisions.md`).

**Decision**, appended by `/evaluate-pilot`:

| Verdict | Recommendation | Then |
|---|---|---|
| PASS | **GO** | wider use; when `brownfield.enabled_services` lists services, a human adds the next ones |
| ATTENTION | **EXTEND** | run more changes; the report says which gate is short |
| FAIL | **STOP** | fix the causes (seeds, business rules, tests, contracts, thresholds), then re-evaluate |

Thresholds are changed only by a human, never to make a pilot pass.

### Suggested pilot plan

| Week | Do | Evaluate |
|---|---|---|
| 0 | setup, fill the pilot service's gaps | setup checks |
| 1 | 2–3 small changes (expect fast-track) | the scorecard of each |
| 2 | 2–3 medium changes (one touching a contract or another service) | the scorecard of each |
| 3 | at least one `clarify` and one `guarded` change, to exercise the gates | `/evaluate-pilot` → GO / EXTEND / STOP |

## 4. Kit self-test

Run this after upgrading the kit or changing anything under `tools/context/` or `scripts/`.

**Engine tests.** The suites in `tools/context/reference-tests/` use inline fixtures only and pass in any repo:
`test_languages.py` (language adapters, convention presets, coverage formats, QA test cases),
`test_knowledge_base.py` (documents, exclusion of unsafe passages), `test_discovery.py` (layout discovery), `test_intake.py` (task
classification, term extraction, owner gate), `test_manifest_output.py` (manifest output trims),
`test_scope_rules.py` (precision on edit candidates, the
one-document change layout and its older form), `test_plan_check.py` (the mechanical plan check),
`test_discovery_run.py` (the discovery run that writes nothing, the replay benchmark) and
`test_wiki.py` (repository wiki: evidence hashing, draft validation, safe rendering, generation validation and
publication, freshness, Q&A freshness, exclusion of generated output).

```bash
python -m pytest tools/context/reference-tests -q -rs    # review any optional skips
```

Integration tests that need one specific application's real graphs are kept with that application, never in the
kit; run them in a copy of that application after `install.py --apply --upgrade`.

**Discovery replay (engine benchmark).** Before and after a change to the context engine, replay the recorded
changes. Each task is analysed again with no `--seed` and no `--expand`, as a first discovery run would be, and
scored against the record: seeds found vs the landing points the builder confirmed, how many of those the semantic
search lists as candidates, scope recall and edit precision against the files the change edited, and the size of
the manifest, of `change.md`'s generated blocks and of the discovery report. The code already holds the recorded
changes, so the scores are an upper bound: compare two engine versions on the same code, not two applications.

```bash
python tools/context/evaluate.py replay                  # every change with a manifest; or: replay CR-1 CR-2
python tools/context/evaluate.py replay --out var/replay-before.md
```

**Portability smoke (any repo).** Run it in a throwaway clone of your repo, or in a small two-service repo, never in
the working copy the pilot is evaluated on. Smoke changes and episodes would be counted by `/evaluate-pilot`.

```bash
python tools/context/refresh.py --stale --tests                           # full baseline
python tools/context/refresh.py --readiness                               # inspect registry, artifact and test gaps
python tools/context/manifest.py --task "<small realistic change>" --id SMOKE-1 --seed <svc>:<module.function>
python tools/context/refresh.py --check --task SMOKE-1
# after review and required approval, add a test and implement the change
python tools/context/refresh.py --stale --tests --task SMOKE-1
python tools/context/manifest.py --verify-scope SMOKE-1                   # 0 within scope
python tools/context/refresh.py --check --task SMOKE-1                    # must pass at close
python tools/context/record_episode.py SMOKE-1 --outcome success
python tools/context/evaluate.py change SMOKE-1                           # findings only for artifacts you skipped
```

The tool writes only `context-manifest.yaml` and the generated blocks of `change.md`. The other sections come from the agents, so
a pure-CLI smoke reports them as missing. That is expected.

Kit 1.0.0 was verified this way on 2026-10-09 (later versions: the reference tests, plus this smoke when the
engine changes): the full loop (setup → manifest → change → refresh → scope check →
episode → PASS scorecard) ran on a two-service sample repo with a non-default services root and no shared library.
