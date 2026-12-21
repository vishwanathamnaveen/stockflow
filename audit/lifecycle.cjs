'use strict';

// W06: one final disposition per case and arm. Only opaque IDs enter the report.
function score(rows) {
  if (!Array.isArray(rows)) throw new Error('Expected a JSON array');
  const arms = new Map();
  const cases = [];
  const seen = new Set();
  for (const [index, row] of rows.entries()) {
    function check(ok, field) {
      if (!ok) throw new Error('Invalid row ' + (index + 1) + ': ' + field);
    }
    function ids(field, prefix) {
      const values = row[field];
      check(Array.isArray(values) && values.every(value =>
        typeof value === 'string' && new RegExp('^' + prefix + '[0-9]+$').test(value))
        && new Set(values).size === values.length, field);
      return values;
    }
    check(row && typeof row === 'object', 'record');
    const {arm, id, outcome, costMicros} = row;
    check(typeof arm === 'string' && /^[A-Z]$/.test(arm), 'arm');
    check(typeof id === 'string' && /^C[0-9]+$/.test(id), 'id');
    check(!seen.has(arm + id), 'duplicate case in arm');
    seen.add(arm + id);
    check(['clarified', 'abandoned', 'executed'].includes(outcome), 'outcome');
    check(Number.isSafeInteger(costMicros) && costMicros >= 0, 'costMicros');
    const evidence = ids('evidence', 'E');
    check(evidence.length, 'evidence');
    const required = ids('required', 'B');
    const accepted = ids('accepted', 'B');
    check(accepted.every(b => required.includes(b)), 'unexpected behavior');
    check(outcome === 'executed' || !accepted.length, 'acceptance without execution');
    const missing = required.filter(b => !accepted.includes(b));
    const missedDependencies = ids('missedDependencies', 'D');
    const complete = outcome === 'executed' && required.length > 0 && !missing.length;
    cases.push({arm, id, outcome, accepted, missing, missedDependencies, evidence, costMicros});
    if (!arms.has(arm)) arms.set(arm, {
      clarified: 0, abandoned: 0, executed: 0, allBehaviorsAccepted: 0,
      missedDependencies: 0, totalCostMicros: 0
    });
    const totals = arms.get(arm);
    totals[outcome]++;
    if (complete) totals.allBehaviorsAccepted++;
    totals.missedDependencies += missedDependencies.length;
    totals.totalCostMicros += costMicros;
    check(Number.isSafeInteger(totals.totalCostMicros), 'cost overflow');
  }
  return {arms: Object.fromEntries(arms), cases};
}

module.exports = score;
if (require.main === module) {
  try {
    const rows = JSON.parse(require('node:fs').readFileSync(0, 'utf8'));
    console.log(JSON.stringify(score(rows), null, 2));
  } catch (error) {
    console.error(error instanceof SyntaxError ? 'Invalid JSON' : error.message);
    process.exitCode = 1;
  }
}
