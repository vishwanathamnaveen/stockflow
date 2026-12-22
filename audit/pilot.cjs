'use strict';
// Optional extension to lifecycle.cjs. Never echo a usage record, session ID or caller-supplied text.
const lifecycle = require('./lifecycle.cjs');
function check(ok, reason) {
  if (!ok) throw new Error('Invalid pilot input: ' + reason);
}
function count(n) {
  check(Number.isSafeInteger(n) && n >= 0, 'expected a nonnegative integer');
  return n;
}
function flag(value) {
  check(typeof value === 'boolean', 'missing decision');
  return value;
}
const fields = ['input', 'output', 'cache_read', 'cache_write', 'calls'];
const byteFields = ['toolInputBytes','toolResultBytes','systemEvents','systemBytes','repeatedSystemBytes'];
function providerLedger(receipts) {
  if (receipts === undefined) return null;
  check(Array.isArray(receipts), 'provider ledger');
  const ledger = new Map();
  for (const r of receipts) {
    check(r && typeof r.sessionId === 'string' && r.sessionId.trim()
      && !ledger.has(r.sessionId), 'invalid or duplicated receipt');
    ledger.set(r.sessionId, count(r.providerMicros));
  }
  return ledger;
}
function charge(row, sessions, rate, ledger) {
  const m = row.meter;
  check(m && Array.isArray(m.sessions), 'meter');
  const usage = Object.fromEntries(fields.map(k => [k, 0]));
  let estimate = 0, billed = 0;
  const measured = ledger && m.sessions.length;
  if (measured) for (const k of byteFields) usage[k] = 0;
  for (const s of m.sessions) {
    check(s && s.schema === 2 && typeof s.sessionId === 'string' && s.sessionId.trim()
      && s.totals && !sessions.has(s.sessionId), 'missing or duplicated final session');
    if (measured) {
      const p = s.payload;
      check(s.hookEvent === 'SessionEnd' && s.totals.calls > 0 && p && p.incomplete === false,
        'need a complete final session');
      for (const k of byteFields) usage[k] = count(usage[k] + count(p[k]));
      check(p.repeatedSystemBytes <= p.systemBytes && Boolean(p.systemEvents) === Boolean(p.systemBytes)
        && (!p.repeatedSystemBytes || p.systemEvents > 1), 'inconsistent system bytes');
      check(ledger.has(s.sessionId), 'missing receipt');
      billed = count(billed + ledger.get(s.sessionId));
      ledger.delete(s.sessionId);
    }
    sessions.add(s.sessionId);
    for (const k of fields) usage[k] = count(usage[k] + count(s.totals[k]));
    check(Number.isFinite(s.totals.cost) && s.totals.cost >= 0, 'estimated spend');
    estimate += s.totals.cost;
  }
  const model = measured ? billed : count(m.providerMicros);
  const toolBytes = measured ? count(usage.toolInputBytes + usage.toolResultBytes) : count(m.toolBytes);
  if (measured) {
    check(m.providerMicros === undefined || m.providerMicros === model, 'provider total mismatch');
    check(m.toolBytes === undefined || m.toolBytes === toolBytes, 'tool byte mismatch');
  }
  check(m.sessions.length || (!model && m.noModel === true), 'missing session');
  const labor = count(count(m.reviewMinutes) * rate);
  const recurring = count(model + labor + count(m.computeMicros));
  return {...usage, providerMicros: model, estimatedMicros: count(Math.round(estimate * 1e6)),
    computeMicros: m.computeMicros, reviewMinutes: m.reviewMinutes, laborMicros: labor,
    setupMicros: count(m.setupMicros), retries: count(m.retries), toolBytes,
    refreshMs: count(m.refreshMs), testMs: count(m.testMs), recurring, acceptedChanges: +flag(m.changeAccepted)};
}

function upperBound(groups) {
  // Paired resampling with replacement. One deterministic seed for the recorded protocol.
  if (groups.length < 2) return null;
  let seed = 731;
  const ratios = [];
  for (let i = 0; i < 10000; i++) {
    let a = 0, c = 0, na = 0, nc = 0;
    for (let j = 0; j < groups.length; j++) {
      seed = (Math.imul(1664525, seed) + 1013904223) >>> 0;
      const pair = groups[Math.floor(seed / 4294967296 * groups.length)];
      a += pair.A.recurring;
      c += pair.C.recurring;
      na += pair.A.acceptedChanges;
      nc += pair.C.acceptedChanges;
    }
    if (!a || !na || !nc) return null; // never silently discard an undefined draw
    ratios.push((c / nc) / (a / na));
  }
  return ratios.sort((a,b) => a - b)[9499];
}

function summarize(input) {
  check(input && Array.isArray(input.cases) && input.cases.length, 'no paired cases');
  const ledger = providerLedger(input.providerCharges);
  const rate = count(input.reviewerMicrosPerMinute);
  const minimum = input.minimumIndependentGroups;
  if (minimum !== undefined) check(count(minimum) >= 2, 'independent group minimum');
  const sessions = new Set(), pairs = new Map(), groups = new Map();
  const totals = {A: {}, C: {}};
  const sum = (target, row) => {
    for (const [key,value] of Object.entries(row)) target[key] = count((target[key] || 0) + value);
  };
  const rows = input.cases.map(r => {
    check(r && ['A','C'].includes(r.arm) && typeof r.group === 'string' && /^G[0-9]+$/.test(r.group), 'arm or group');
    const usage = charge(r, sessions, rate, ledger);
    if (!pairs.has(r.id)) pairs.set(r.id, {});
    pairs.get(r.id)[r.arm] = r;
    if (!groups.has(r.group)) groups.set(r.group, {A:{}, C:{}});
    sum(groups.get(r.group)[r.arm], usage);
    sum(totals[r.arm], usage);
    return {...r, costMicros: usage.recurring};
  });
  check(!ledger || !ledger.size, 'unused receipt');
  const report = lifecycle(rows);
  const hits = {both:0, onlyA:0, onlyC:0, neither:0, notAnswerable:0};
  const guard = {requests:0, fired:0, wouldProceed:0, eligible:0, wrongful:0};
  let harm = 0;
  for (const {A,C} of pairs.values()) {
    check(A && C && A.group === C.group &&
      [...A.required].sort().join() === [...C.required].sort().join(), 'unpaired case or behavior labels');
    for (const r of [A,C]) {
      check(!r.meter.changeAccepted || (r.outcome === 'executed' && r.required.length &&
        r.accepted.length === r.required.length && !r.missedDependencies.length), 'unsupported change acceptance');
    }
    check((A.topThree === null) === (C.topThree === null), 'inconsistent answerability');
    if (A.topThree === null) hits.notAnswerable++;
    else {
      const a = flag(A.topThree), c = flag(C.topThree);
      hits[a ? (c ? 'both' : 'onlyA') : (c ? 'onlyC' : 'neither')]++;
    }
    if ([C.newCriticalMiss, C.unauthorizedScope, C.incorrectContinuation].map(flag).some(Boolean)) harm++;
    guard.requests++;
    const fired = flag(A.guardFired), proceed = flag(A.wouldProceed);
    guard.fired += +fired;
    guard.wouldProceed += +proceed;
    const correct = flag(A.correctBaseline);
    if (proceed && correct) {
      guard.eligible++;
      guard.wrongful += +fired;
    }
  }
  const answerable = pairs.size - hits.notAnswerable;
  const ordered = [...groups.keys()].sort().map(id => groups.get(id));
  const bound = upperBound(ordered);
  for (const arm of Object.values(totals)) {
    arm.perAcceptedMicros = arm.acceptedChanges ? arm.recurring / arm.acceptedChanges : null;
  }
  const margin = minimum === undefined || groups.size < minimum || bound === null
    ? 'inconclusive' : bound <= 1.10 ? 'within margin' : 'above margin';
  return {lifecycle:report, totals, independentGroups:groups.size, hits, harm,
    deltaPoints:answerable ? 100 * (hits.onlyC - hits.onlyA) / answerable : null,
    guard:{...guard, zeroEventUpper95:guard.eligible && !guard.wrongful ? 1 - 0.05 ** (1/guard.eligible) : null},
    cost:{source:ledger ? 'session ledger' : 'declared totals', ratioUpper95:bound, minimumIndependentGroups:minimum ?? null, margin}, decision:harm ? 'stop' : 'exploratory only'};
}
module.exports = summarize;
if (require.main === module) {
  try {
    console.log(JSON.stringify(summarize(JSON.parse(require('node:fs').readFileSync(0, 'utf8'))), null, 2));
  } catch (error) {
    console.error(error.message.startsWith('Invalid pilot input:') ? error.message : 'Invalid pilot evidence');
    process.exitCode = 1;
  }
}
