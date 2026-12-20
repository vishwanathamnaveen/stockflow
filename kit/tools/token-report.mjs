#!/usr/bin/env node
// Token report: how many tokens (and dollars) each prompt / command took,
// combined and broken down inside it (steps, tools, subagents).
//
// Runs as plain Node, so reading the report costs zero tokens.
//
// Usage:
//   node tools/token-report.mjs                      latest session, per prompt + breakdown
//   node tools/token-report.mjs --watch [secs]       LIVE view of the running session (default every 3s)
//   node tools/token-report.mjs --sessions           one line per recorded session
//   node tools/token-report.mjs --by-command         totals per slash command, all sessions
//   node tools/token-report.mjs --session <id>       a given session (id prefix is enough)
//   node tools/token-report.mjs --prompt 3           only prompt #3, every step listed
//   node tools/token-report.mjs --steps              list every step (default: top 10 per prompt)
//   node tools/token-report.mjs --transcript <file>  read a transcript directly (no hook needed)
//   node tools/token-report.mjs --html [out.html]    write the HTML report now (the Stop hook also
//                                                    rewrites artifacts/metrics/token-report.html)
//   node tools/token-report.mjs --json               print the data as JSON
//   --dir <folder>      where the Stop hook writes (default artifacts/metrics/token-usage)
//   --project <folder>  project to watch (default: the folder above tools/)

import fs from 'node:fs';
import os from 'node:os';
import path from 'node:path';
import { fileURLToPath } from 'node:url';
import { parseSession, toRecord, fmtTokens, fmtCost, modelLabel } from '../.claude/hooks/lib/token-usage.mjs';
import { loadRecords, refresh, commandRollup, writeHtmlReport, tok, when } from '../.claude/hooks/lib/token-report-html.mjs';

const KIT_ROOT = path.resolve(path.dirname(fileURLToPath(import.meta.url)), '..');

// ---------- args ----------

function parseArgs(argv) {
  const a = { steps: false };
  for (let i = 0; i < argv.length; i++) {
    const k = argv[i];
    const next = () => (argv[i + 1] && !argv[i + 1].startsWith('--') ? argv[++i] : null);
    if (k === '--sessions') a.sessions = true;
    else if (k === '--by-command') a.byCommand = true;
    else if (k === '--session') a.session = next();
    else if (k === '--prompt') a.prompt = Number(next());
    else if (k === '--steps') a.steps = true;
    else if (k === '--transcript') a.transcript = next();
    else if (k === '--html') a.html = next() || path.join(KIT_ROOT, 'artifacts', 'metrics', 'token-report.html');
    else if (k === '--json') a.json = true;
    else if (k === '--dir') a.dir = next();
    else if (k === '--project') a.project = next();
    else if (k === '--watch') a.watch = Math.max(1, Number(next()) || 3);
    else if (k === '-h' || k === '--help') a.help = true;
    else {
      console.error(`Unknown option: ${k}`);
      a.help = true;
    }
  }
  return a;
}

// ---------- text formatting ----------

const pad = (s, n, right = false) => {
  s = String(s);
  if (s.length > n) s = s.slice(0, n - 1) + '…';
  return right ? s.padStart(n) : s.padEnd(n);
};

function table(cols, rows) {
  const line = (cells) => cells.map((v, i) => pad(v, cols[i].w, cols[i].right)).join('  ');
  const out = [line(cols.map((c) => c.h)), cols.map((c) => '-'.repeat(c.w)).join('  ')];
  for (const r of rows) out.push(line(r));
  return out.join('\n');
}

const promptTitle = (p) => (p.command ? `${p.command}  ${p.text.replace(p.command, '').trim()}` : p.text);

function printSessionList(records) {
  console.log(`\nRecorded sessions: ${records.length}\n`);
  console.log(
    table(
      [
        { h: 'Session', w: 10 },
        { h: 'Last activity', w: 22 },
        { h: 'Prompts', w: 7, right: true },
        { h: 'Tokens', w: 9, right: true },
        { h: 'Output', w: 8, right: true },
        { h: 'Cost', w: 9, right: true },
        { h: 'Project', w: 40 },
      ],
      records.map((r) => [r.sessionId.slice(0, 8), when(r.updatedAt), r.prompts.length, tok(r.totals), fmtTokens(r.totals.output), fmtCost(r.totals.cost), r.project || '']),
    ),
  );
}

function printByCommand(records) {
  const rows = commandRollup(records);
  console.log(`\nBy command (${records.length} sessions)\n`);
  console.log(
    table(
      [
        { h: 'Command', w: 26 },
        { h: 'Runs', w: 5, right: true },
        { h: 'Tokens', w: 9, right: true },
        { h: 'Output', w: 8, right: true },
        { h: 'Cost', w: 9, right: true },
        { h: 'Cost/run', w: 9, right: true },
      ],
      rows.map((e) => [e.command, e.runs, tok(e.totals), fmtTokens(e.totals.output), fmtCost(e.totals.cost), fmtCost(e.totals.cost / e.runs)]),
    ),
  );
}

// stepMode: 'all' | 'top' (10 most expensive) | 'latest' (10 most recent, for --watch)
function printPromptDetail(p, { stepMode = 'top' } = {}) {
  const t = p.totals;
  const models = p.models.map((m) => modelLabel(m)).join(', ');
  console.log(`\nPrompt #${p.index}: ${promptTitle(p)}`);
  console.log(`  ${when(p.timestamp)}  |  ${models || 'no model call'}  |  total ${tok(t)} tokens  |  ${fmtCost(t.cost)}`);
  console.log(`  ├─ Input (new)        ${pad(fmtTokens(t.input), 9, true)}`);
  console.log(`  ├─ Input (cache read) ${pad(fmtTokens(t.cache_read), 9, true)}   cheap: 2.5-10% of the input price`);
  console.log(`  ├─ Cache write        ${pad(fmtTokens(t.cache_write), 9, true)}`);
  console.log(`  └─ Output             ${pad(fmtTokens(t.output), 9, true)}${t.thinking ? `   (of which thinking ${fmtTokens(t.thinking)})` : ''}`);
  console.log(`     API calls: ${t.calls}`);

  if (p.byTool?.length) {
    const total = p.byTool.reduce((s, b) => s + b.cost, 0) || 1;
    console.log(`\n  By tool (approximate - a tool's result is billed on the next call):`);
    console.log('  ' + p.byTool.slice(0, 8).map((b) => `${b.name} ${Math.round((b.cost / total) * 100)}%`).join(' | '));
  }

  if (p.subagents?.length) {
    console.log(`\n  Subagents (exact):`);
    console.log(
      table(
        [
          { h: 'Subagent', w: 44 },
          { h: 'Model', w: 12 },
          { h: 'Calls', w: 5, right: true },
          { h: 'Tokens', w: 9, right: true },
          { h: 'Output', w: 8, right: true },
          { h: 'Cost', w: 9, right: true },
        ],
        p.subagents.map((a) => [a.description + (a.finished ? '' : ' (running)'), (a.models || []).map((m) => modelLabel(m)).join(','), a.calls, tok(a), fmtTokens(a.output), fmtCost(a.cost)]),
      ).replace(/^/gm, '  '),
    );
  }

  if (p.steps?.length) {
    let steps = p.steps;
    let title = 'Steps';
    if (stepMode === 'top' && p.steps.length > 10) {
      steps = [...p.steps].sort((a, b) => b.cost - a.cost).slice(0, 10).sort((a, b) => a.step - b.step);
      title = `Steps (10 most expensive of ${p.steps.length}; --steps for all)`;
    } else if (stepMode === 'latest' && p.steps.length > 10) {
      steps = p.steps.slice(-10);
      title = `Steps (latest 10 of ${p.steps.length})`;
    }
    console.log(`\n  ${title}:`);
    console.log(
      table(
        [
          { h: 'Step', w: 4, right: true },
          { h: 'What happened', w: 48 },
          { h: 'Input', w: 8, right: true },
          { h: 'Cached', w: 8, right: true },
          { h: 'Output', w: 7, right: true },
          { h: 'Cost', w: 8, right: true },
        ],
        steps.map((s) => [s.step, s.label, fmtTokens(s.input + s.cache_write), fmtTokens(s.cache_read), fmtTokens(s.output), fmtCost(s.cost)]),
      ).replace(/^/gm, '  '),
    );
  }
}

function printPromptTable(prompts) {
  console.log(
    table(
      [
        { h: '#', w: 3, right: true },
        { h: 'Prompt / command', w: 50 },
        { h: 'Tokens', w: 9, right: true },
        { h: 'Output', w: 8, right: true },
        { h: 'Calls', w: 5, right: true },
        { h: 'Subagents', w: 9, right: true },
        { h: 'Cost', w: 9, right: true },
      ],
      prompts.map((p) => [p.index, promptTitle(p), tok(p.totals), fmtTokens(p.totals.output), p.totals.calls, p.subagents.length, fmtCost(p.totals.cost)]),
    ),
  );
}

function printSession(rec, args) {
  console.log(`\nSession ${rec.sessionId}`);
  console.log(`${rec.project || ''}`);
  console.log(`${when(rec.startedAt)} → ${when(rec.updatedAt)}   models: ${rec.models.map((m) => modelLabel(m)).join(', ')}`);
  console.log(`TOTAL ${tok(rec.totals)} tokens  |  output ${fmtTokens(rec.totals.output)}  |  ${rec.totals.calls} API calls  |  ${fmtCost(rec.totals.cost)}\n`);
  printPromptTable(rec.prompts);

  const prompts = args.prompt ? rec.prompts.filter((p) => p.index === args.prompt) : rec.prompts;
  if (args.prompt && !prompts.length) console.log(`\nNo prompt #${args.prompt} in this session.`);
  for (const p of prompts) printPromptDetail(p, { stepMode: args.steps || args.prompt ? 'all' : 'top' });
  console.log('\nPrices from .claude/token-pricing.json. Token counts are exact (from the API); "By tool" is an estimate.');
}

// ---------- watch (live) ----------

// Claude Code stores transcripts in <config>/projects/<project path with every
// non-alphanumeric character replaced by "-">/<session-id>.jsonl
function transcriptDirFor(projectDir) {
  const config = process.env.CLAUDE_CONFIG_DIR || path.join(os.homedir(), '.claude');
  return path.join(config, 'projects', path.resolve(projectDir).replace(/[^a-zA-Z0-9]/g, '-'));
}

function newestTranscript(dir) {
  let best = null;
  try {
    for (const f of fs.readdirSync(dir)) {
      if (!f.endsWith('.jsonl')) continue;
      const full = path.join(dir, f);
      const m = fs.statSync(full).mtimeMs;
      if (!best || m > best.m) best = { full, m };
    }
  } catch {
    return null;
  }
  return best?.full || null;
}

function watch(args) {
  const projectDir = path.resolve(args.project || KIT_ROOT);
  const dir = transcriptDirFor(projectDir);
  const fixed = args.transcript ? path.resolve(args.transcript) : null;
  const tty = process.stdout.isTTY;

  const render = () => {
    const file = fixed || newestTranscript(dir);
    const out = [];
    const log = console.log;
    console.log = (...x) => out.push(x.join(' '));
    try {
      const now = new Date().toLocaleTimeString();
      if (!file) {
        console.log(`LIVE token usage  |  ${now}  |  waiting for a Claude Code session in\n  ${projectDir}\n  (looking in ${dir})`);
      } else {
        const s = parseSession(file);
        const rec = toRecord(s);
        const cur = rec.prompts.at(-1);
        const ageSec = s.updatedAt ? Math.round((Date.now() - Date.parse(s.updatedAt)) / 1000) : null;
        const state = ageSec !== null && ageSec < 20 ? 'working' : `idle${ageSec !== null ? ` ${ageSec < 120 ? ageSec + 's' : Math.round(ageSec / 60) + 'm'}` : ''}`;
        console.log(`LIVE token usage  |  ${now}  |  refresh ${args.watch}s  |  Ctrl+C to stop`);
        console.log(`Session ${rec.sessionId.slice(0, 8)}  ${rec.models.map((m) => modelLabel(m)).join(', ')}  |  ${state}`);
        console.log(`SESSION ${tok(rec.totals)} tokens  |  output ${fmtTokens(rec.totals.output)}  |  ${rec.totals.calls} calls  |  ${fmtCost(rec.totals.cost)}`);
        if (cur) printPromptDetail(cur, { stepMode: 'latest' });
        const earlier = rec.prompts.slice(0, -1).slice(-8);
        if (earlier.length) {
          console.log(`\nEarlier prompts${rec.prompts.length - 1 > 8 ? ` (last 8 of ${rec.prompts.length - 1})` : ''}:`);
          printPromptTable(earlier);
        }
      }
    } catch (e) {
      out.push(`(could not read transcript: ${e.message})`);
    } finally {
      console.log = log;
    }
    process.stdout.write((tty ? '\x1b[2J\x1b[H' : '\n') + out.join('\n') + '\n');
  };

  process.stdout.on('error', () => process.exit(0)); // output piped to a closed reader (e.g. | head)
  render();
  const timer = setInterval(render, args.watch * 1000);
  process.on('SIGINT', () => {
    clearInterval(timer);
    process.stdout.write('\n');
    process.exit(0);
  });
}

// ---------- main ----------

function main() {
  const args = parseArgs(process.argv.slice(2));
  if (args.help) {
    console.log(fs.readFileSync(fileURLToPath(import.meta.url), 'utf8').split('\n').slice(1, 22).map((l) => l.replace(/^\/\/ ?/, '')).join('\n'));
    return;
  }
  if (args.watch) return watch(args);

  let records;
  if (args.transcript) {
    records = [toRecord(parseSession(path.resolve(args.transcript)))];
  } else {
    const dir = path.resolve(args.dir || path.join(KIT_ROOT, 'artifacts', 'metrics', 'token-usage'));
    records = loadRecords(dir);
    if (!records.length) {
      console.log(`No token records in ${dir} yet.\nThey are written by the Stop hook after each prompt, or read one transcript directly with --transcript <file.jsonl>.`);
      return;
    }
  }

  if (args.session) {
    records = records.filter((r) => r.sessionId.startsWith(args.session));
    if (!records.length) return console.log(`No session starting with "${args.session}".`);
  }

  if (args.json) {
    console.log(JSON.stringify(records.map(refresh), null, 2));
    return;
  }

  if (args.sessions) printSessionList(records);
  else if (args.byCommand) printByCommand(records);
  else printSession(refresh(records[records.length - 1]), args);

  if (args.html) console.log(`\nHTML report: ${writeHtmlReport(records.map(refresh), path.resolve(args.html))}`);
}

main();
