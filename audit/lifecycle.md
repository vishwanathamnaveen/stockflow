# W06 lifecycle report

Run `node audit/lifecycle.cjs < dispositions.json > report.json` with Node 18 or newer.
Run the synthetic checks with `node audit/lifecycle.test.cjs`.

Supply one final record per case per arm. Use the same case and behavior IDs
across arms. A clarification followed by execution counts once as executed.
Use clarified when clarification was the final action. Include retries and
abandoned work in recurring cost, in millionths of the agreed currency,
excluding initial indexing. Keep the original evidence and ID mapping private.

```json
[{"arm":"A","id":"C1","outcome":"executed","costMicros":120000,
  "required":["B1","B2"],"accepted":["B1"],"missedDependencies":["D1"],
  "evidence":["E1"]}]
```

This synthetic example leaves B2 outstanding. Use owner labels for required
behaviors and only verified decisions for accepted behaviors. Record known
misses with dependency IDs. Evidence IDs reference redacted records. The
report emits only defined fields and counts dependency misses per case.
Empty requirements never count as full acceptance. An empty list of recorded
misses does not establish that dependencies were checked.

This descriptive report does not verify labels, evidence, paired coverage,
or change approval. Do not use behavior counts as accepted change counts
for the [pilot cost comparison](pilot.md). Keep historical runs separate.
