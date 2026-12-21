'use strict';
const score = require('./lifecycle.cjs');
const sample = {
  arm: 'A', id: 'C1', outcome: 'executed', costMicros: 50,
  required: ['B1', 'B2'], accepted: ['B1'], missedDependencies: ['D1'],
  evidence: ['E1'], privateNote: 'sensitive'
};
const result = score([
  sample,
  {...sample, id: 'C2', outcome: 'clarified', accepted: []},
  {...sample, id: 'C3', outcome: 'abandoned', accepted: []},
  {...sample, arm: 'B', accepted: sample.required, missedDependencies: []},
  {...sample, arm: 'B', id: 'C2', required: [], accepted: []}
]);
function assert(ok) {
  if (!ok) throw new Error('Lifecycle regression');
}
const {A, B} = result.arms;
assert(A.executed === 1 && A.clarified === 1 && A.abandoned === 1);
assert(A.totalCostMicros === 150 && A.missedDependencies === 3);
assert(A.allBehaviorsAccepted === 0 && B.allBehaviorsAccepted === 1);
assert(result.cases[0].missing.join() === 'B2');
assert(!JSON.stringify(result).includes('sensitive'));
for (const invalid of [
  [sample, sample], null, [null],
  ...[{accepted: ['B3']}, {accepted: ['B1', 'B1']}, {outcome: 'abandoned'},
    {evidence: []}, {evidence: ['private/path']}, {costMicros: null},
    {costMicros: -1}, {outcome: 'unknown'}].map(edit => [{...sample, ...edit}]),
  [sample, {...sample, id: 'C2', costMicros: Number.MAX_SAFE_INTEGER}]
]) {
  let rejected = false;
  try { score(invalid); } catch { rejected = true; }
  assert(rejected);
}
