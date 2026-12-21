'use strict';
const assert = require('node:assert/strict');
const score = require('./pilot.cjs');

function sample() {
  const cases = [];
  for (let i = 1; i <= 3; i++) {
    for (const arm of ['A','C']) {
      cases.push({arm,id:'C'+i,group:'G'+i,outcome:'executed',required:['B1'],accepted:['B1'],
        missedDependencies:[],evidence:['E1'],topThree:arm==='C' || i !== 1,
        guardFired:i===1,wouldProceed:true,correctBaseline:true,newCriticalMiss:false,
        unauthorizedScope:false,incorrectContinuation:false,
        meter:{sessions:[{schema:2,sessionId:'sensitive-'+arm+i,totals:{
          input:10,output:20,cache_write:5,cache_read:7,calls:2,cost:0.00005}}],
          computeMicros:20,providerMicros:arm==='A'?50:60,reviewMinutes:3,
          setupMicros:500,retries:1,toolBytes:50,testMs:100,refreshMs:400,changeAccepted:true}});
    }
  }
  return {reviewerMicrosPerMinute:10,cases};
}

const result = score(sample());
assert.equal(result.cost.ratioUpper95, 1.1);
assert.equal(result.totals.C.setupMicros, 1500);
assert.equal(result.totals.C.perAcceptedMicros, 110);
assert.equal(result.hits.onlyC,1);
assert.equal(result.guard.wrongful,1);
assert.equal(result.totals.A.calls,6);
assert.equal(result.totals.A.cache_read,21);
assert(!JSON.stringify(result).includes('sensitive'));
assert.deepEqual(result,score(sample()));
const input = sample();
const first = input.cases[0];
first.outcome = 'abandoned';
first.meter.changeAccepted = false;
first.accepted = [];
const aborted = score(input);
assert.equal(aborted.totals.A.perAcceptedMicros,150);
assert.equal(aborted.cost.margin,'inconclusive');
input.cases[1].newCriticalMiss = true;
assert.equal(score(input).decision,'stop');
for (const mutate of [
  rows => rows.pop(),
  rows => rows[1].meter.sessions.push(rows[0].meter.sessions[0]),
  rows => delete rows[0].meter.testMs,
  rows => rows[0].accepted.pop(),
  rows => rows[1].required.push('B2'),
  rows => rows[0].meter.providerMicros = -1,
  rows => rows[0].meter.sessions = [],
  rows => rows[0].group = 'path/to/file',
  rows => rows[0].meter.sessions[0].totals.calls = NaN
]) {
  const broken = sample();
  mutate(broken.cases);
  assert.throws(() => score(broken));
}

assert.equal(result.cost.margin, 'inconclusive');
assert.equal(score({...sample(), minimumIndependentGroups:4}).cost.margin, 'inconclusive');
assert.equal(score({...sample(), minimumIndependentGroups:3}).cost.margin, 'within margin');
assert.throws(() => score({...sample(), minimumIndependentGroups:1}));
const incomplete = sample();
incomplete.cases[1].newCriticalMiss = true;
delete incomplete.cases[1].incorrectContinuation;
assert.throws(() => score(incomplete));
