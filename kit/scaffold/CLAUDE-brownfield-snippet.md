## Brownfield change path (starter kit)

> Why this section is here: Claude Code reads `CLAUDE.md` at the start of every session in this repo. The kit's
> rules (`.claude/rules/*.mdc`) and hooks are in Cursor's format and are only read when a command points an agent at
> them, so this section is what tells *every* session, including a plain chat with no command, that existing code
> changes only through the commands below. The commands themselves are defined in `.claude/commands/`; the full
> rules are in `.claude/rules/40-brownfield-change-governance.mdc`. When a command or agent says "rule NN" or
> "Enforce Rules: NN", read `.claude/rules/NN-*.mdc` first: nothing loads those files for you. Added by the starter kit's `install.py`; refresh
> it with `install.py <repo> --apply --upgrade`, and keep it.

Every requirement, bug or refactor on existing code goes through the context engine (rule 40):

1. Setup once per repo: `python tools/context/refresh.py --stale --tests` (`/setup-context` is the guided form, for
   a layout the installer got wrong); afterwards `/refresh-context` keeps graphs and indexes fresh.
2. `/build-context "<request>"` -> `artifacts/changes/<id>/change.md` (task, impact analysis, change plan in one file) + manifest YAML,
   then a review of the plan by an agent in a fresh context (goldfish review).
3. Human gate per workflow (plan-approve-execute / guarded / clarify). `fast-track` has none: `/build-context` goes
   straight on to step 4 in the same run.
4. `/implement-change <id>` -> code + tests + verification + episode + scorecard.
5. At the end of the pilot: `/evaluate-pilot`.

To understand the code: `/build-wiki` (HTML wiki in `artifacts/wiki/index.html`, every fact linked to its source) and
`/ask-codebase "<question>"`. Both are read-only orientation, never evidence for a change (rule 40.15).

Rules that always apply here: tools in `tools/context/` and `scripts/` produce every graph, index and manifest
(never hand-write them); when `brownfield.enabled_services` lists services, only those may be changed; no invented business rules.
Toolchain: `python scripts/setup_toolchain.py` (locked versions + the embedding model); `--check` diagnoses it.
