// Shared token-usage parser for the status line, the Stop hook and tools/token-report.mjs.
//
// Reads Claude Code session transcripts (JSONL) and returns exact per-prompt,
// per-API-call and per-subagent token counts taken from the API's own `usage`
// objects. Nothing here calls a model, so measuring costs zero tokens.
//
// Transcript facts this relies on:
// - One API response is written as several `assistant` lines (one per content
//   block) that share `message.id` and repeat the same `usage`: dedupe by id.
// - Real user prompts are `user` lines whose content is text (not tool_result)
//   and that are not `isMeta`; lines of one prompt share `promptId`.
// - Subagents write their own transcript to <session>/subagents/agent-*.jsonl
//   with a sibling agent-*.meta.json that names the parent's `toolUseId`.

import fs from 'node:fs';
import { createHash } from 'node:crypto';
import path from 'node:path';
import { fileURLToPath } from 'node:url';

const HERE = path.dirname(fileURLToPath(import.meta.url));
const DEFAULT_PRICING_FILE = path.resolve(HERE, '..', '..', 'token-pricing.json');

// ---------- pricing ----------

let pricingCache = null;

export function loadPricing(file = DEFAULT_PRICING_FILE) {
  if (pricingCache && pricingCache.file === file) return pricingCache.data;
  let data;
  try {
    data = JSON.parse(fs.readFileSync(file, 'utf8'));
  } catch {
    data = { models: [], fallback: { label: 'unpriced', input: 0, output: 0, cache_write_5m: 0, cache_write_1h: 0, cache_read: 0 } };
  }
  data.models = (data.models || []).slice().sort((a, b) => b.match.length - a.match.length);
  pricingCache = { file, data };
  return data;
}

export function priceFor(model, pricing = loadPricing()) {
  const id = String(model || '').toLowerCase();
  return pricing.models.find((m) => id.startsWith(m.match)) || pricing.fallback;
}

export function modelLabel(model, pricing = loadPricing()) {
  const p = pricing.models.find((m) => String(model || '').toLowerCase().startsWith(m.match));
  return p ? p.label : String(model || 'unknown');
}

// ---------- token math ----------

export function emptyTotals() {
  return { input: 0, cache_write: 0, cache_read: 0, output: 0, thinking: 0, calls: 0, cost: 0 };
}

export function addTotals(into, t) {
  for (const k of Object.keys(into)) into[k] += t[k] || 0;
  return into;
}

export function totalTokens(t) {
  return t.input + t.cache_write + t.cache_read + t.output;
}

function usageToTotals(usage, model, pricing) {
  const u = usage || {};
  const input = u.input_tokens || 0;
  const cacheWrite = u.cache_creation_input_tokens || 0;
  const cacheRead = u.cache_read_input_tokens || 0;
  const output = u.output_tokens || 0;
  const cw1h = u.cache_creation?.ephemeral_1h_input_tokens ?? 0;
  const cw5m = u.cache_creation ? (u.cache_creation.ephemeral_5m_input_tokens ?? 0) : cacheWrite;
  const p = priceFor(model, pricing);
  const cost =
    (input * p.input + cw5m * p.cache_write_5m + cw1h * p.cache_write_1h + cacheRead * p.cache_read + output * p.output) / 1e6;
  return {
    input,
    cache_write: cacheWrite,
    cache_read: cacheRead,
    output,
    thinking: u.output_tokens_details?.thinking_tokens || 0,
    calls: 1,
    cost,
  };
}

// ---------- transcript reading ----------

// Count payloads before redaction. No payload, path or system digest leaves this closure.
function fingerprint(value) {
  return value ? createHash('sha256').update(value).digest('hex') : null;
}

function phaseOf(block) {
  if (['Read', 'Glob', 'Grep'].includes(block.name)) return 'investigation';
  if (['Edit', 'Write', 'MultiEdit', 'NotebookEdit'].includes(block.name)) return 'edit';
  const command = String(block.input?.command || '');
  if (/\bmanifest\.py\b/.test(command)) return command.includes('--focus') ? 'retrieval' : 'manifest';
  if (/\bevaluate\.py\b/.test(command)) return 'validation';
  return 'other';
}

function payloadMeter() {
  const requests = new Map(), calls = [];
  const task = fingerprint(process.env.BROWNFIELD_TASK_ID);
  const run = fingerprint(process.env.BROWNFIELD_SESSION_ID);
  const tools = new Map(), systems = new Set();
  const counts = {toolInputBytes: 0, toolResultBytes: 0, systemEvents: 0,
    systemBytes: 0, repeatedSystemBytes: 0, incomplete: false};
  return {
    counts,
    calls,
    finish() {
      const seen = new Set();
      let repeatedReadRequests = 0;
      const resultBytesByPhase = {};
      for (const [id, {phase, range}] of requests) {
        if (range && seen.has(range)) repeatedReadRequests++;
        if (range) seen.add(range);
        resultBytesByPhase[phase] = (resultBytesByPhase[phase] || 0) + (tools.get('tool_result/' + id) || 0);
      }
      Object.assign(counts, {task, run, repeatedReadRequests, resultBytesByPhase, calls});
      for (const key of tools.keys()) {
        const [type, ...id] = key.split('/');
        const other = type === 'tool_use' ? 'tool_result' : 'tool_use';
        if (!tools.has(other + '/' + id.join('/'))) counts.incomplete = true;
      }
      return counts;
    },
    observe(entry) {
      const message = entry?.message;
      if (message?.role === 'system' && message.content != null) {
        const text = JSON.stringify(message.content);
        const key = createHash('sha256').update(text).digest('hex');
        const bytes = Buffer.byteLength(text);
        counts.systemEvents++;
        counts.systemBytes += bytes;
        if (systems.has(key)) counts.repeatedSystemBytes += bytes;
        systems.add(key);
      }
      if (!Array.isArray(message?.content)) return;
      for (const block of message.content) {
        if (!['tool_use', 'tool_result'].includes(block?.type)) continue;
        const input = block.type === 'tool_use';
        const id = input ? block.id : block.tool_use_id;
        const payload = input ? block.input : block.content;
        if (!id || payload === undefined) { counts.incomplete = true; continue; }
        if (input) {
          const range = block.name === 'Read' && payload?.file_path ?
            fingerprint(JSON.stringify([payload.file_path, payload.offset, payload.limit, payload.pages])) : null;
          requests.set(id, {phase: phaseOf(block), range});
        }
        const key = block.type + '/' + id;
        const bytes = Buffer.byteLength(JSON.stringify(payload));
        const field = input ? 'toolInputBytes' : 'toolResultBytes';
        // Later transcript snapshots of the same tool replace the earlier version.
        counts[field] += bytes - (tools.get(key) || 0);
        tools.set(key, bytes);
      }
    },
  };
}

function readJsonl(file, meter) {
  let text;
  try {
    text = fs.readFileSync(file, 'utf8');
  } catch {
    meter.counts.incomplete = true;
    return [];
  }
  const out = [];
  for (const line of text.split('\n')) {
    if (!line.trim()) continue;
    try {
      const entry = JSON.parse(line);
      meter.observe(entry);
      out.push(entry);
    } catch {
      meter.counts.incomplete = true; // a partial live record cannot substantiate a final bill
    }
  }
  return out;
}

function textOf(content) {
  if (typeof content === 'string') return content;
  if (!Array.isArray(content)) return '';
  return content
    .filter((c) => c && c.type === 'text')
    .map((c) => c.text || '')
    .join('\n');
}

function isRealPrompt(entry) {
  if (entry.type !== 'user' || entry.isMeta || entry.isSidechain) return false;
  const c = entry.message?.content;
  if (Array.isArray(c) && c.some((b) => b && b.type === 'tool_result')) return false;
  const t = textOf(c).trim();
  if (!t) return false;
  // Expanded slash-command bodies and local command output are not typed prompts.
  if (t.startsWith('<local-command-stdout>') || t.startsWith('<local-command-caveat>')) return false;
  return true;
}

// Slash command named in a prompt: "/implement-api --java ..." or the older
// "<command-name>/implement-api</command-name>" form.
export function commandOf(promptText) {
  const tagged = /<command-name>\s*\/?([\w:.-]+)\s*<\/command-name>/.exec(promptText);
  if (tagged) return '/' + tagged[1];
  const m = /(?:^|\s)\/([a-z][\w:.-]*)(?=\s|$)/im.exec(promptText);
  return m ? '/' + m[1] : null;
}

function cleanPromptText(t) {
  return t
    .replace(/<command-(message|args)>[\s\S]*?<\/command-\1>/g, ' ')
    .replace(/<command-name>\s*(\/?[\w:.-]+)\s*<\/command-name>/g, '$1 ')
    .replace(/<[^>]+>/g, ' ')
    .replace(/\s+/g, ' ')
    .trim();
}

function shorten(s, n) {
  s = String(s || '').replace(/\s+/g, ' ').trim();
  return s.length > n ? s.slice(0, n - 1) + '…' : s;
}

// "mcp__server__tool" -> "tool (server)" so MCP tools read like the built-ins.
export function toolDisplayName(name) {
  const m = /^mcp__(.+?)__(.+)$/.exec(String(name || ''));
  return m ? `${m[2]} (${m[1].replace(/^ccd_/, '')})` : String(name || 'tool');
}

function describeToolUse(b) {
  const i = b.input || {};
  const name = toolDisplayName(b.name);
  const file = i.file_path || i.path || i.notebook_path;
  if (file) return `${name}: ${path.basename(String(file))}`;
  if (i.command && i.description) return `${name}: ${shorten(i.description, 48)}`;
  if (i.command) return `${name}: ${shorten(String(i.command).replace(/^\s*cd\s+("[^"]*"|'[^']*'|\S+)\s*(&&|;)\s*/, ''), 48)}`;
  if (i.pattern) return `${name}: ${shorten(i.pattern, 40)}`;
  if (i.skill) return `${name}: ${i.skill}`;
  if (i.description) return `${name}: ${shorten(i.description, 48)}`;
  if (i.url) return `${name}: ${shorten(i.url, 48)}`;
  if (i.query) return `${name}: ${shorten(i.query, 40)}`;
  return name;
}

// Collapse streamed assistant lines into one record per API call.
function collectCalls(entries, pricing, meter, agent = 'main') {
  const byId = new Map();
  const order = [];
  for (const e of entries) {
    if (e.type !== 'assistant' || !e.message) continue;
    const m = e.message;
    if (m.model === '<synthetic>') continue;
    const id = m.id || e.requestId || e.uuid;
    let call = byId.get(id);
    if (!call) {
      call = { id, model: m.model, promptId: e.promptId, timestamp: e.timestamp, sidechain: !!e.isSidechain, phases: new Set(), tools: [], toolUseIds: [], hasText: false, usage: null };
      byId.set(id, call);
      order.push(call);
    }
    if (m.usage) call.usage = m.usage; // last write wins; values are repeated per block
    if (!call.promptId && e.promptId) call.promptId = e.promptId;
    for (const b of m.content || []) {
      if (!b) continue;
      if (b.type === 'tool_use') {
        call.phases.add(phaseOf(b));
        call.tools.push({ name: toolDisplayName(b.name), label: describeToolUse(b) });
        call.toolUseIds.push(b.id);
      } else if (b.type === 'text' && b.text && b.text.trim()) {
        call.hasText = true;
      }
    }
  }
  for (const c of order) {
    if (!c.id || !c.usage || !Number.isSafeInteger(c.usage.input_tokens)
        || !Number.isSafeInteger(c.usage.output_tokens)) meter.counts.incomplete = true;
    const u = c.usage;
    const count = n => Number.isSafeInteger(n) && n >= 0 ? n : null;
    meter.calls.push({
      agent, timestamp: c.timestamp,
      phase: c.phases.size > 1 ? 'mixed' : [...c.phases][0] || 'model',
      input: count(u?.input_tokens), output: count(u?.output_tokens),
      cacheRead: count(u?.cache_read_input_tokens), cacheWrite: count(u?.cache_creation_input_tokens),
      reasoning: count(u?.output_tokens_details?.reasoning_tokens ?? u?.output_tokens_details?.thinking_tokens),
    });
    c.totals = usageToTotals(c.usage, c.model, pricing);
    c.label = c.tools.length ? c.tools.map((t) => t.label).join(', ') : c.hasText ? 'Reply' : 'Thinking';
  }
  return order.filter((c) => c.usage);
}

function loadSubagents(transcriptPath, pricing, meter) {
  const dir = path.join(transcriptPath.replace(/\.jsonl$/i, ''), 'subagents');
  let files;
  try {
    files = fs.readdirSync(dir).filter((f) => /^agent-.*\.jsonl$/.test(f));
  } catch (err) {
    if (err.code !== 'ENOENT') meter.counts.incomplete = true;
    return [];
  }
  return files.map((f) => {
    const base = f.replace(/\.jsonl$/, '');
    let meta = {};
    try {
      meta = JSON.parse(fs.readFileSync(path.join(dir, base + '.meta.json'), 'utf8'));
    } catch (err) {
      if (err.code !== 'ENOENT') meter.counts.incomplete = true;
    }
    const entries = readJsonl(path.join(dir, f), meter);
    if (meta.finished === false) meter.counts.incomplete = true;
    const calls = collectCalls(entries, pricing, meter, fingerprint(base));
    const totals = calls.reduce((t, c) => addTotals(t, c.totals), emptyTotals());
    const first = entries.find((e) => e.promptId);
    return {
      agentId: base.replace(/^agent-/, ''),
      toolUseId: meta.toolUseId || null,
      promptId: first?.promptId || null,
      description: meta.description || meta.agentType || base,
      agentType: meta.agentType || null,
      finished: meta.finished !== false,
      models: [...new Set(calls.map((c) => c.model))],
      totals,
      calls,
    };
  });
}

/**
 * Parse one session transcript.
 * @returns {{sessionId, project, prompts: Array, totals, models, startedAt, updatedAt}}
 */
export function parseSession(transcriptPath, { pricing = loadPricing(), includeSubagents = true } = {}) {
  const meter = payloadMeter();
  if (!includeSubagents) meter.counts.incomplete = true;
  const entries = readJsonl(transcriptPath, meter);
  const sessionId = entries.find((e) => e.sessionId)?.sessionId || path.basename(transcriptPath, '.jsonl');
  const project = entries.find((e) => e.cwd)?.cwd || null;

  // 1. Prompts, in order. Group by promptId where present, otherwise by position.
  const prompts = [];
  const byPromptId = new Map();
  let seq = 0;
  let current = null;
  const promptKeyOf = new Map(); // entry index -> prompt
  entries.forEach((e, idx) => {
    if (isRealPrompt(e)) {
      const key = e.promptId || `seq-${++seq}`;
      let p = byPromptId.get(key);
      if (!p) {
        const raw = textOf(e.message.content);
        p = {
          index: prompts.length + 1,
          promptId: key,
          timestamp: e.timestamp,
          command: commandOf(raw),
          text: shorten(cleanPromptText(raw), 160),
          steps: [],
          subagents: [],
          totals: emptyTotals(),
          models: new Set(),
        };
        byPromptId.set(key, p);
        prompts.push(p);
      }
      current = p;
    }
    if (current) promptKeyOf.set(idx, current);
  });

  // 2. API calls of the main conversation, attributed to their prompt.
  const mainEntries = entries.filter((e) => !e.isSidechain);
  const calls = collectCalls(mainEntries, pricing, meter);
  const entryPrompt = new Map(); // message id -> prompt (positional fallback)
  entries.forEach((e, idx) => {
    if (e.type === 'assistant' && e.message?.id && !entryPrompt.has(e.message.id)) entryPrompt.set(e.message.id, promptKeyOf.get(idx));
  });
  const toolUseToPrompt = new Map();
  let orphan = null;
  for (const c of calls) {
    let p = (c.promptId && byPromptId.get(c.promptId)) || entryPrompt.get(c.id);
    if (!p) {
      if (!orphan) {
        orphan = { index: 0, promptId: 'startup', timestamp: c.timestamp, command: null, text: '(session start, before first prompt)', steps: [], subagents: [], totals: emptyTotals(), models: new Set() };
        prompts.unshift(orphan);
      }
      p = orphan;
    }
    p.steps.push({ step: p.steps.length + 1, label: c.label, tools: c.tools.map((t) => t.name), model: c.model, timestamp: c.timestamp, ...c.totals });
    addTotals(p.totals, c.totals);
    p.models.add(c.model);
    for (const id of c.toolUseIds) toolUseToPrompt.set(id, p);
  }

  // 3. Older transcripts keep subagent turns inline as isSidechain lines.
  const inlineSide = collectCalls(entries.filter((e) => e.isSidechain), pricing, meter, 'inline');
  if (inlineSide.length) {
    const t = inlineSide.reduce((acc, c) => addTotals(acc, c.totals), emptyTotals());
    const p = prompts[prompts.length - 1];
    if (p) {
      p.subagents.push({ description: 'Subagents (inline, older transcript format)', agentType: null, models: [...new Set(inlineSide.map((c) => c.model))], finished: true, ...t });
      addTotals(p.totals, t);
    }
  }

  // 4. Subagent transcripts, attributed to the prompt whose tool call launched them.
  if (includeSubagents) {
    for (const s of loadSubagents(transcriptPath, pricing, meter)) {
      const p = (s.toolUseId && toolUseToPrompt.get(s.toolUseId)) || (s.promptId && byPromptId.get(s.promptId)) || prompts[prompts.length - 1];
      if (!p) continue;
      p.subagents.push({ agentId: s.agentId, description: s.description, agentType: s.agentType, models: s.models, finished: s.finished, ...s.totals });
      addTotals(p.totals, s.totals);
      s.models.forEach((m) => p.models.add(m));
    }
  }

  const totals = prompts.reduce((t, p) => addTotals(t, p.totals), emptyTotals());
  const models = new Set();
  for (const p of prompts) {
    p.models = [...p.models].filter(Boolean);
    p.models.forEach((m) => models.add(m));
    p.byTool = byToolBreakdown(p);
  }
  const stamps = entries.map((e) => e.timestamp).filter(Boolean).sort();
  return {
    sessionId,
    project,
    transcriptPath,
    payload: meter.finish(),
    startedAt: stamps[0] || null,
    updatedAt: stamps[stamps.length - 1] || null,
    models: [...models],
    totals,
    prompts: prompts.filter((p) => p.totals.calls > 0 || p.promptId !== 'startup'),
  };
}

// Approximate split of one prompt's cost by tool. A tool's *result* is billed as
// input on the next call, so this splits each call's cost evenly across the
// tools it invoked; calls with no tool count as "Reply/Thinking". Subagents are
// exact and listed as their own bucket.
export function byToolBreakdown(prompt) {
  const buckets = {};
  const add = (name, cost, tokens) => {
    const b = (buckets[name] ||= { cost: 0, tokens: 0 });
    b.cost += cost;
    b.tokens += tokens;
  };
  for (const s of prompt.steps) {
    const tokens = s.input + s.cache_write + s.cache_read + s.output;
    const tools = s.tools.length ? s.tools : ['Reply/Thinking'];
    for (const t of tools) add(t === 'Agent' || t === 'Task' ? 'Agent (launch)' : t, s.cost / tools.length, tokens / tools.length);
  }
  for (const a of prompt.subagents) add('Subagents', a.cost, a.input + a.cache_write + a.cache_read + a.output);
  return Object.entries(buckets)
    .map(([name, v]) => ({ name, ...v }))
    .sort((a, b) => b.cost - a.cost);
}

// ---------- formatting ----------

export function fmtTokens(n) {
  if (n >= 1e6) return (n / 1e6).toFixed(n >= 1e7 ? 1 : 2) + 'M';
  if (n >= 1e3) return (n / 1e3).toFixed(n >= 1e5 ? 0 : 1) + 'k';
  return String(Math.round(n));
}

export function fmtCost(c) {
  if (c >= 100) return '$' + c.toFixed(0);
  if (c >= 1) return '$' + c.toFixed(2);
  return '$' + c.toFixed(c >= 0.01 ? 3 : 4);
}

// Compact, serialisable session summary (what the Stop hook stores).
export function toRecord(session) {
  return {
    schema: 2,
    sessionId: session.sessionId,
    project: null,
    startedAt: session.startedAt,
    updatedAt: session.updatedAt,
    models: session.models,
    totals: session.totals,
    payload: session.payload,
    prompts: session.prompts.map((p) => ({
      index: p.index,
      promptId: String(p.index),
      timestamp: p.timestamp,
      command: null,
      text: `Prompt ${p.index}`,
      models: p.models,
      totals: p.totals,
      byTool: p.byTool,
      subagents: (p.subagents || []).map(({ description, agentType, ...usage }) =>
        ({ ...usage, description: 'Subagent' })),
      steps: (p.steps || []).map((s) => ({ ...s, label: s.tools?.join(', ') || 'Model' })),
    })),
  };
}
