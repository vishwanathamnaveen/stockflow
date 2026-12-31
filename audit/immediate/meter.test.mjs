import assert from 'node:assert/strict';
import {mkdtempSync, mkdirSync, readFileSync, rmSync, writeFileSync} from 'node:fs';
import {tmpdir} from 'node:os';
import {join} from 'node:path';
import {fileURLToPath} from 'node:url';
import {spawnSync} from 'node:child_process';
import {parseSession} from '../../kit/.claude/hooks/lib/token-usage.mjs';

const root = mkdtempSync(join(tmpdir(), 'meter-'));
const transcript = join(root, 'session.jsonl');
const agents = join(root, 'session', 'subagents');
const payload = {file_path:'private-ä'};
const result = 'private-🌸';
const bytes = x => Buffer.byteLength(JSON.stringify(x));
const system = {type:'system',message:{role:'system',content:'private-system'}};
const call = id => ({type:'assistant', message:{role:'assistant', id, model:'claude-sonnet-4',
  usage:{input_tokens:10,output_tokens:4},content:[{type:'tool_use',name:'Read',id,input:payload}]}});
const response = id => ({type:'user',message:{role:'user',
  content:[{type:'tool_result',tool_use_id:id,content:result}]}});
const lines = rows => rows.map(r => JSON.stringify(r)).join('\n');
try {
  mkdirSync(agents, {recursive:true});
  const first = call('one');
  first.message.content[0].input = {};
  const body = lines([system,first,call('one'),response('one'),response('one')]);
  writeFileSync(transcript,body);
  writeFileSync(join(agents,'agent-x.jsonl'),lines([system,call('two'),response('two')]));
  const hook = fileURLToPath(new URL('../../kit/.claude/hooks/token-metrics.mjs',import.meta.url));
  const run = spawnSync(process.execPath,[hook],{input:JSON.stringify({cwd:root,
    hook_event_name:'SessionEnd',transcript_path:transcript}),
    env:{...process.env,BROWNFIELD_TASK_ID:"private-task",BROWNFIELD_SESSION_ID:"private-session",TOKEN_METRICS_DIR:root,TOKEN_METRICS_HTML:'0',TOKEN_METRICS_NOTE:'0'}});
  assert.equal(run.status,0);
  const saved = readFileSync(join(root,'session.json'),'utf8');
  assert(!saved.includes('private-'));
  const record = JSON.parse(saved);
  assert.equal(record.hookEvent,'SessionEnd');
  assert.equal(record.totals.calls,2);
  const {calls, task, run: runId, ...counts} = record.payload;
  for (const id of [task, runId, calls[1].agent]) assert.match(id, /^[a-f0-9]{64}$/);
  assert.equal(new Set([task, runId, calls[1].agent]).size, 3);
  assert.deepEqual(calls, ['main',calls[1].agent].map(agent => ({
    agent, phase:'investigation', input:10, output:4, cacheRead:null, cacheWrite:null, reasoning:null
  })));
  assert.deepEqual(counts,{repeatedReadRequests:1,resultBytesByPhase:{investigation:2*bytes(result)},
    toolInputBytes:2*bytes(payload),toolResultBytes:2*bytes(result),
    systemEvents:2,systemBytes:2*bytes(system.message.content),
    repeatedSystemBytes:bytes(system.message.content),incomplete:false});
  for (const bad of ['{',lines([call('unfinished')]),lines([{type:'assistant',message:{id:'no-usage'}}])]) {
    writeFileSync(transcript,body+'\n'+bad);
    assert.equal(parseSession(transcript).payload.incomplete,true);
  }
  writeFileSync(transcript, body);
  writeFileSync(join(agents,'agent-x.meta.json'),'{"finished":false}');
  assert.equal(parseSession(transcript).payload.incomplete,true);
} finally {
  rmSync(root,{recursive:true,force:true});
}
