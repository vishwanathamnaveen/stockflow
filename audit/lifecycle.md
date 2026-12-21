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

## Meter paired requests

For the [exploratory pilot](pilot.md), run `node audit/pilot.cjs < private-cases.json` on the kit checkout. Run `node audit/pilot.test.cjs` for synthetic checks. The paired report reuses the lifecycle validation and replaces its supplied cost with a measured total. Keep inputs and the ID mapping outside Git.

Use a dedicated session per attempt. For every final disposition, supply the last schema 2 JSON from `artifacts/metrics/token-usage/` for each distinct session, including retries. Do not include earlier snapshots or count subagents twice. Only the totals and session ID are needed. A session cannot be reused across either arm. Provider charges must include retries and cache usage. Compare the session estimates against provider records before interpreting differences. Never substitute a fallback price for measured spend. If a task made no model calls, provide an empty session array, `noModel: true` and zero provider spend.

The input object has one `reviewerMicrosPerMinute` rate and a `cases` array. Each case extends the W06 row above. A and C must use the same case ID, group ID and required behaviors. Group related requests by change. Use these additional fields, illustrated with synthetic data.

```json
{
  "group": "G1", "topThree": true,
  "wouldProceed": true, "guardFired": false, "correctBaseline": true,
  "newCriticalMiss": false, "unauthorizedScope": false, "incorrectContinuation": false,
  "meter": {
    "sessions": [{"schema":2,"sessionId":"local-only-1","totals":{
      "input":10,"output":20,"cache_write":5,"cache_read":7,"calls":2,"cost":0.00005}}],
    "providerMicros":50,"computeMicros":20,"reviewMinutes":3,"setupMicros":500,
    "retries":1,"toolBytes":50,"testMs":100,"refreshMs":400,"changeAccepted":true
  }
}
```

Use an owner-scored `topThree` boolean or null for unanswerable tasks. A supplies the unassisted guard decisions. C records any new critical miss, unauthorized scope or incorrect continuation. `changeAccepted` requires an explicit acceptance decision. Use integer millionths of one currency throughout, with session estimates in whole currency units. Record tool payload bytes, refresh and test milliseconds, reviewer minutes, retries and recurring compute from the run evidence. The report excludes setup, counts abandoned costs and uses 10,000 paired bootstrap draws by group (seed 731). Undefined ratios are inconclusive. This is descriptive even when a bound falls within the margin. Tiny samples, incomplete source records or non-independent labels cannot support adoption.

Before collecting pilot outcomes, record the minimum number of independent groups justified by the study design.
Supply it as `minimumIndependentGroups` in the input object. Without that predeclared minimum, or below it,
the margin stays inconclusive even if a descriptive percentile can be computed. The fixture only tests arithmetic.
