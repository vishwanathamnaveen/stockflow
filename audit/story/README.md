# Does clarifying a story improve retrieval?

**Try one question first.** For a vague request, ask which action should change and for whom. Keep the confirmed story for planning. Search with the title and confirmed action, inspect the shortlist and check the code before expanding dependencies. The [intake guide](../../docs/STORY-INTAKE.md) shows the template. This remains opt-in.

See the [subsequent selection experiment](../selection/README.md) for the opt-in HTTP rule and its separate confirmation gate. The figures here describe the original pipeline.

## Search results

The [protocol](protocol.md) and [16 cases](cases.csv) were committed in `81e4f5e` before scoring. Each case has one expected API handler. The author used known routes to construct examples. The experiment assumes useful, accurate answers. It did not test whether people supply them, measure authoring time or establish which files actually need edits.

| Arm | Top 1 | Top 3 | Top 10 | Gained vs A | Lost vs A | Queries | Input tokens |
|---|---:|---:|---:|---|---|---:|---:|
| A | 1 | 2 | 8 | – | – | 16 | 232 |
| B | 0 | 4 | 10 | 01, 03 | – | 16 | 360 |
| C | 7 | 11 | 16 | 03, 06, 07, 08, 09, 10, 11, 12, 15 | – | 16 | 710 |
| D | 6 | 12 | 16 | 02, 03, 05, 07, 08, 09, 10, 11, 12, 15 | – | 16 | 1206 |
| E | 6 | 12 | 16 | 01, 03, 06, 08, 09, 10, 11, 12, 15, 16 | – | 16 | 608 |
| F | 4 | 9 | 16 | 03, 07, 09, 10, 11, 12, 15 | – | 48 | 928 |
| G | 4 | 11 | 15 | 01, 06, 07, 09, 10, 11, 12, 15, 16 | – | 16 | 347 |

A is title only. B wraps it in a template. C adds all facts without formatting. D formats the same facts as a story. E uses the title, action, location and acceptance criteria. F divides that content into three queries. G adds just the action to the title. Numbers are totals over 16 requests. Gains and losses are paired top-three case IDs relative to A.

- Wrapping the original text alone gained two matches. Adding raw facts gained nine. Formatting those facts changed the total by one, with different successes on individual cases.
- E and D tied on top-three count. E used 49.6% fewer embedding input tokens. F spent three times as many queries and lost three matches compared with E. The compact single query wins the prespecified tie-break for further ranking tests.
- G used 347 tokens, 115 more than A and 859 fewer than D. It recovered nine additional top-three matches and had the strongest downstream result. None of these comparisons measures provider spend, review time or cost per accepted change.

## Downstream diagnostic

This follow-up was added after the ranking experiment. It ran the installed manifest analysis 64 times, with semantic search enabled, no explicit seed and no service hint. H passes all accepted fields to the existing intake without a query override. G supplies only the action. E keeps all confirmed facts in the task and uses compact semantic text. The tasks differ in both lexical and semantic inputs. D was tested for ranking only.

| Arm | Exact seed | Controller file | All seeds | All files | Clarify |
|---|---:|---:|---:|---:|---:|
| A | 0 | 2 | 43 | 741 | 13 |
| G | 5 | 10 | 41 | 852 | 13 |
| E | 3 | 7 | 43 | 1101 | 16 |
| H | 3 | 7 | 41 | 1101 | 16 |

Exact seed counts requests where the expected handler survived reconciliation. Controller file counts scopes containing that controller filename, including other methods. All seeds and files sum proposed entries across requests, including paused ones. Clarify counts requests routed back for clarification. Timings are incidental, sequential and cache dependent.

The action answer helped selection, but 11 of 16 requests still missed the intended seed. Compact search exposed more handlers early and proposed 360 more file entries than title alone. Do not auto-promote a shortlist candidate. Investigate selection and service conflicts with owners before changing the model or default. The [pilot rules](../pilot.md) still apply. No edit, rollout, safety or cost outcome was measured.

## Verification

Run `python audit/story/score.py` to recalculate both tables from [ranks](results.csv) and [pipeline records](pipeline.csv). All 112 ranking rows matched after rebuilding Graphify outputs and reusing the 4,207 unchanged vectors. The recorded pipeline used that refreshed snapshot.

The disposable Linux fixture used only the API, DAO and UI directories from Apache DolphinScheduler revision `6670934236f7799bcdc5c60011672eb16f237225`, with the three corresponding registry entries and no Git history, coverage or external knowledge. Graphify 0.9.130, Python 3.12, FAISS CPU 1.16.1, NumPy 2.5.5, ONNX Runtime 1.32.0 and tokenizers 0.21.4 were used. The audit-only BGE-small-en-v1.5 int8 CPU adapter uses 256 tokens and batches of 24. This bypasses the standard loader. Do not mix these indexes with a regular installation. A different configuration or hardware may change rankings.

To repeat with an isolated installed fixture and matching approved assets, use a disposable shell from the kit root. Build the fixture index with the same adapter. Do not put this adapter on the application import path outside the experiment.

```sh
export STORY_FIXTURE_ASSETS=/path/to/verified-assets
export PYTHONPATH="$PWD/audit/story/adapter${PYTHONPATH:+:$PYTHONPATH}"
export OMP_NUM_THREADS=1 OPENBLAS_NUM_THREADS=1
(cd "$APP" && python tools/context/refresh.py --stale)
python audit/story/replay.py "$APP" > ranks.csv
python audit/story/pipeline.py "$APP" > pipeline.csv
python audit/story/score.py ranks.csv pipeline.csv
```

| Asset | SHA-256 |
|---|---|
| int8.onnx | `6c9c6101a956d62dfb5e7190c538226c0c5bb9cb27b651234b6df063ee7dbfe4` |
| tokenizer.json | `d241a60d5e8f04cc1b2b3e9ef7a4921b27bf526d9f6050ab90f9267a1f9e5c66` |
