# Backlog implementation review

This review covers the work after `02c3d98` through `9a0fb45`. At that revision the register tracked 47 items. See the [current assessment](backlog.md) for later changes. Eight have fixture evidence only, 26 are partial and 13 remain open. No item has been signed off. The [earlier review](review.md) and its archives record the prior assessment.

**Recommendation** — Keep the weak-seed warning advisory. Test the existing model with fresh, owner-labelled requests before replacing it. The replay confirms the ranking order. It cannot establish production accuracy, savings or staffing effects.

## What changed in retrieval

1. Resolve exact HTTP methods and routes before compatible route templates. Preserve ambiguity. A standalone exact route or qualified symbol also ranks ahead of fuzzy alternatives **if present in the retrieved pool**. Expansions cannot force that preference. Repeated labels retain file and line information.
2. Remove leading license boilerplate from summaries. Measure input windows with the encoder tokenizer, including the query prefix and special tokens. Normalize the mean of long-input windows to keep one FAISS vector per document. The existing 700-character excerpt still limits source coverage. Pooling can dilute a single important clause. This differs from the proposed per-criterion pilot in [pilot.md](pilot.md).
3. Use up to five extra inspection paths in rank order. Live discovery can use two of those positions for HTTP or mapper evidence. The old diversity preferences are opt-in. The warning records disagreements and leaves normal workflow gates in force.
4. Resolve symbols from file, name and module indexes. Python now includes methods inside nested classes. Overloads, duplicate names, mixed line endings and line disambiguation have fixture tests. No latency improvement has been measured.

## Historical replay

[Replay code](replay_ranked.py) reads the frozen 30-hit pools in [the validation archive](Review-Validation-Evidence.zip) and checks the current admission and review path order against every wider-ranking list. [Per-case counts](ranked.csv) distinguish matching the historical path budget from using all available ranked slots.

| Previously examined cases | Same path budget | Changed-file hits | Full ranked paths | Changed-file hits |
|---|---:|---:|---:|---:|
| Development, 48 | 713 | 86 | 720 | 87 |
| Comparison, 24 | 349 | 39 | 360 | 41 |
| Combined, 72 | 1,062 | 125 | 1,080 | 128 |

The three additional hit occurrences required 18 additional displayed paths. The comparison cases alone added two hits for 11 more paths. These are file overlaps with historical commits. A changed file is an imperfect proxy for a correct starting symbol. The replay bypasses embedding, live HTTP and mapper substitution, graph traversal and guard decisions. All 72 cases have already informed the design.

## DolphinScheduler checks

[Selected run output](implementation-checks.txt) covers the API, DAO and UI fixture at Apache DolphinScheduler `6670934236f7799bcdc5c60011672eb16f237225`. The [earlier diagnostic](Retrieval-Diagnostic.zip) identifies the tokenizer and ONNX model hashes. These Linux checks used an int8 adapter with a 256-token limit, FAISS 1.16.1 and Graphify 0.9.130. The shipping Torch loader, locked FAISS 1.15.1, Windows and Apple silicon remain unqualified.

- On the refreshed fixture the known license fallback went from 2,592 of 3,895 code documents to zero. The first rebuild encoded 5,278 windows for 4,207 documents. An unchanged rebuild reused all 4,207. An additional caller generated one new document and reused 4,207. Cold rebuild cost and provider spend remain unmeasured.
- Both access-token GET routes and the qualified list method resolved to exactly one intended method each with the API service supplied. The three standalone requests also ranked that method first in the hybrid results. Those are targeted regressions.
- Six handpicked questions ran through manifest analysis with semantic retrieval on. The warning fired on one, the access-token listing request. Shadow mode kept its 135-file expansion visible. The separate blocking check suppressed that expansion. All six already required clarification, so zero requests were eligible for the wrongful-pause calculation. The rate is undefined.
- Injecting an unrelated missing registry target in memory produced a major finding for explicit read-only API analysis and a blocking finding for execution. Shared databases, mapper tables, declared dependencies and an attempted shared-library exclusion have separate fixture checks. Unknown runtime dependencies still need review.
- A disposable checkout without Git paused at intake, resumed with an attributed fixture answer, reserved the UI file and added an `exportProjectPage` caller of `GET /projects`. The static REST edge count rose from 220 to 221. Scope verification returned 4 before amendment and 4 pending review afterward. The original baseline stayed byte-identical. Supplying the matching **synthetic** review digest returned 0. The task released its reservation. This exercise tested the kit, with no change to upstream DolphinScheduler and no native application acceptance run.

## Cost and scope controls

The intake check reads explicitly recorded product questions. It does not infer missing business rules. A mobile fixture paused on three pending decisions before source hashing or model setup. [Lifecycle and paired pilot reporting](lifecycle.md) charges retries, abandoned attempts, tooling compute and review, with setup separate. Its synthetic tests cover missing measurements, repeated sessions, undefined ratios and a predeclared independent-group minimum. Real provider reconciliation, role routing and budget enforcement remain outstanding.

Write reservations coordinate cooperating tasks in one checkout. They do not prevent outside edits. Scope verification conservatively flags unrelated changes and compares dependencies across the checkout. File ownership alone cannot prove who changed a dependency. Reconcile concurrent work before approval. Protect the original baseline and approval digest externally. Legacy tasks without a trustworthy baseline need recovery from clean sources.

Refresh now rechecks inputs after final validation. A concurrent source edit retried the test and refresh stages. Repeated edits prevented snapshot publication. A deterministic encoder with real FAISS produced identical document, vector and index checksums after an incremental edit, movement and deletion versus a clean build. Full graph equivalence and native release checks remain open.

## Repeatable checks

Python 3.12.14 passed 246 tests in the source tree and 246 in a separate upgraded installation with no client application. Node 24.22.3 passed both reporting suites. From the repository root, with the test dependencies available, run the following. Use a disposable installation for the installed-suite command.

```sh
python -m pytest -q kit/reference-tests
node audit/lifecycle.test.cjs
node audit/pilot.test.cjs
python audit/replay_ranked.py > /tmp/stockflow-ranked.csv
diff -u audit/ranked.csv /tmp/stockflow-ranked.csv
# In the installed application
python -m pytest -q tools/context/reference-tests
```

The archived replay needs no model download. Live fixture checks require the application source and model assets. Follow [the engine upgrade notes](../docs/reference/ENGINE.md#code-index-upgrade) before using existing indexes.
