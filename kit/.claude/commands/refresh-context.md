---
description: Brownfield — bring system intelligence (code graphs, service graph, semantic index) up to date with the working tree using the deterministic tools, and, for a task, check the change stayed inside its approved scope. Run after the last code edit and before final validation.
argument-hint: "[<task-id>] [--tests]"
---

# /refresh-context

Arguments: $ARGUMENTS

## Objective
Make the context the agents read match the code as it is now, and prove it. All guarantees (lock, change detection,
fail-fast stages, retry when inputs move, post-refresh verification, source-state digest) live in
`tools/context/refresh.py`; this command only runs it and reports. **Never edit graph JSON, embeddings or index files
by hand** — a fact that a tool did not compute is not a fact.

## When to use
- Inside `/implement-change`: after the last code edit, **before** required checks and change-judge; again after any
  repair-loop edit.
- Before `/build-context` when `refresh.py --check --analysis` exits 2 (the builder skill already does this).
- After pulling or switching branches, when you are about to rely on search or a manifest.
- After editing anything the context is built from outside `/implement-change`: code, `docs/business-rules.md`,
  `contracts/**`, `config/**`, `knowledge/**`.

Nothing triggers a refresh on its own: the kit's hooks are Cursor-format and do not run in Claude Code, and CI does
not check freshness yet. A manual edit stays invisible to the graphs and index until the next `refresh.py --check`.

## Runtime Inputs

### Optional
- `task-id` — also run the post-change scope check for `artifacts/changes/<task-id>/`
- `--tests` — re-run the changed services' tests first (default **on** inside `/implement-change`: after a code edit the
  per-test coverage still describes the old line numbers, so enrichment would map tests to the wrong symbols)

## Execution order
```
python tools/context/refresh.py --stale [--tests [--task <task-id>]]
  exit 0 → continue          exit 1 → STOP: report the failed stage verbatim; never claim success
  exit 3 → another refresh holds the lock: wait for it, then run again (never delete the lock by hand)
[task-id] python tools/context/manifest.py --verify-scope <task-id> [--reviewed-scope <externally approved digest>]
  exit 0 → within approved scope
  exit 4 → STOP. Reconcile writer conflicts, stale evidence or missing baselines first.
           For a pending proposal obtain external review of the exact dependency delta and digest,
           then rerun verification with that digest. Never approve by copying a displayed digest.
           For new scope request an amendment (rule 40.4):
           python tools/context/manifest.py --amend <task-id> --add-seed <...> --reason "<scope check evidence>"
           a stricter amended workflow or risk voids earlier approvals
report (below)
```

For independent diagnostics run `python tools/context/manifest.py --verify-scope ID --read-only`
with the same reviewed digest when applicable. Read all `blocked` and `grew` entries in the JSON.
Exit 0 means within scope, 3 requests refresh, 4 signals growth and 6 requires reconciliation
of other blockers. The writing command above retains exits 0 and 4. Only actual growth needs
amendment. For typed paths use the externally approved plan-check digest.

Check `python scripts/run_tests.py --task ID --verification` after execution. This reads the current
evidence without rerunning tests. Exit 2 requires investigation. Never claim a pass for a missing
suite, environment block or deferral.

Use `--task` with the current change for development verification. The tool checks the manifest, the original
baseline and edits, adds dependent consumers, and falls back to all suites for shared or unassigned changes.
Prior failures are informational. A failing selected suite always blocks, including a previously failing one.
Missing reports remain explicit gaps during analysis. Run `--stale --tests` without a task for release, followed
by `--check --strict` in the same clean protected job. A task run cannot provide the release snapshot.

## What it rebuilds (decided by the tool, not by the agent)
| Changed | Rebuilt |
|---|---|
| a service source file in any language the kit reads (modified / new / deleted), engine version or build config | graphify + enrichment for that service + overall graph |
| only `docs/business-rules.md`, coverage, or the topics a service publishes | enrichment only (seconds) |
| config, contracts, service-package code | service graph when its inputs changed or an explicit rebuild was requested |
| any document the index would now build differently (or the embedding model) | changed/new documents re-embedded, removed ones dropped; the rest reused (model not loaded when nothing changed) |
| a file under `knowledge/` added / changed / removed | that file re-extracted and re-embedded (knowledge base, `graphs/kb/`) |
| anything, when a wiki is published (`artifacts/wiki/current.json`) | nothing rebuilt: `wiki.py status` marks affected pages stale and prints `wiki: fresh / stale` on its own line (`/build-wiki` rebuilds; a stale wiki never fails the refresh) |

Order: service graph → graphify → enrichment → semantic index → knowledge base; the first failing stage stops the
rest. Traces never make anything stale (runtime evidence proves presence, not absence). The semantic index and the
knowledge base are **required**: `unavailable` (faiss / sentence-transformers not installed) is stale, and the build
stage fails (exit 1) until a human runs `python scripts/setup_toolchain.py` for the same `python` (the agent runs
only `--check`, to diagnose, and hands over that manual command).

## Required Output (in the reply, and under `## Verification` in `change.md` inside `/implement-change`)
- snapshot digest, base commit, `working_tree` (from the tool's last lines; also `var/context/snapshot.json`)
- services rebuilt with graphify / enrich-only / tests run
- semantic index: documents, embedded, reused, removed
- scope check: within scope, or what grew (the `Scope check` block `--verify-scope` writes under `## Verification` in
  `change.md`)
- the `wiki:` status line, when a wiki is published

## Rules
- A pre-commit refresh has no commit SHA of its own: report `source_state_digest` + `base_commit` + `working_tree`.
  Do not amend commits to stamp a SHA into generated files.
- If code changes after this command (review, repair loop, manual edit), run it again before validating.
- Generated artifacts are not committed by this command. Policy: graph JSON may be committed; `graphs/semantic/`
  (FAISS, vectors) is a local build artifact (git-ignored). Shared snapshots are CI's job.

## Definition of Done
- [ ] `refresh.py --stale` exit 0 (post-refresh verification passed)
- [ ] Scope check exit 0, or a scope-change request raised
- [ ] Snapshot digest + counts reported
