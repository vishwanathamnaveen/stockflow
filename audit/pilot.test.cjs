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

function metered() {
  const data = sample();
  data.providerCharges = data.cases.map(({meter}) => {
    const s = meter.sessions[0];
    s.hookEvent = 'SessionEnd';
    s.payload = {incomplete:false, toolInputBytes:10, toolResultBytes:40, systemEvents:2,
      systemBytes:100, repeatedSystemBytes:50};
    const providerMicros = meter.providerMicros;
    delete meter.providerMicros;
    delete meter.toolBytes;
    return {sessionId:s.sessionId, providerMicros};
  });
  return data;
}
const billed = score(metered());
assert.equal(billed.cost.source, 'session ledger');
assert.equal(billed.totals.C.providerMicros,180);
assert.equal(billed.totals.C.estimatedMicros,150);
assert.equal(billed.totals.C.toolBytes,150);
assert.equal(billed.totals.A.repeatedSystemBytes,150);
assert(!JSON.stringify(billed).includes('sensitive'));
for (const mutate of [
  data => data.providerCharges.pop(),
  data => data.providerCharges.push(data.providerCharges[0]),
  data => data.providerCharges.push({sessionId:'extra',providerMicros:0}),
  data => data.providerCharges[0].providerMicros = -1,
  (_,meter) => meter.providerMicros = 1,
  (_,meter) => meter.toolBytes = 0,
  (_,meter) => meter.sessions[0].hookEvent = 'Stop',
  (_,meter) => meter.sessions[0].payload.incomplete = true,
  (_,meter) => meter.sessions[0].payload.repeatedSystemBytes = 101,
  (_,meter) => meter.sessions[0].totals.calls = 0,
]) {
  const data = metered();
  mutate(data, data.cases[0].meter);
  assert.throws(() => score(data));
}

function controlledSample() {
  const data = sample();
  data.cases = data.cases.concat(data.cases.map(r => ({...r,id:'C'+(+r.id.slice(1)+3),group:'G'+(+r.id.slice(1)+3)})));
  data.cases.push(...data.cases.filter(r => r.arm === 'C').map(r => ({...r,arm:'S'})));
  data.providerCharges = [];
  for (const row of data.cases) {
    row.meter = JSON.parse(JSON.stringify(row.meter));
    row.control = {stack:+row.id.slice(1) <= 3 ? 'one':'two',revision:'pin',model:'fixed',
      labels:'c'.repeat(64),isolated:true,unseen:true};
    const s = row.meter.sessions[0];
    s.sessionId = 'private-'+row.arm+row.id;
    s.hookEvent = 'SessionEnd';
    s.payload = {incomplete:false,toolInputBytes:30,toolResultBytes:20,systemBytes:0,systemEvents:0,repeatedSystemBytes:0};
    row.meter.investigationMs = row.arm==='A'?200:150;
    data.providerCharges.push({sessionId:s.sessionId,providerMicros:row.meter.providerMicros});
  }
  return data;
}
const paired = score.controlled(controlledSample());
assert.equal(paired.arms.A.tokens,252);
assert.equal(paired.arms.S.accepted,6);
assert.equal(paired.savings.C.investigation,0.25);
assert.equal(paired.savings.S.tokens,0);
assert.ok(!JSON.stringify(paired).includes('private-'));
for (const op of [x=>x.cases.pop(),x=>x.providerCharges.pop(),x=>x.cases[0].control.unseen=false,
  x=>x.cases[1].control.model='other',x=>x.cases[0].meter.investigationMs=0]) {
  const data = controlledSample();
  op(data);
  assert.throws(()=>score.controlled(data));
}
const noEvidence = controlledSample();
for (const r of noEvidence.cases) r.meter.changeAccepted = false;
assert.equal(score.controlled(noEvidence).savings.C.investigation,null);
assert.equal(score.controlled(noEvidence).decision,'inconclusive');
