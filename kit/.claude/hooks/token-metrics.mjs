#!/usr/bin/env node
// Stop / SessionEnd hook: records exact token usage for the session.
//
// Re-reads the whole session transcript (plus subagent transcripts) and writes
// one summary file per session:
//   <project>/artifacts/metrics/token-usage/<session-id>.json
// Overwriting per session keeps the data current (background subagents that
// finish later are picked up on the next Stop) without an ever-growing log.
//
// It then rebuilds the HTML report for all recorded sessions:
//   <project>/artifacts/metrics/token-report.html
// (set TOKEN_METRICS_HTML=0 to skip it).
//
// After each reply (Stop) it shows a one-line token note in the chat:
//   Tokens this prompt: 1.24M (output 42k) · $0.95 | session 1.99M · $1.40 | report: artifacts/metrics/token-report.html
// (set TOKEN_METRICS_NOTE=0 to turn it off). The note goes to the user only,
// not to the model, so it costs no tokens.
//
// Never blocks Claude from stopping and always exits 0. Override the output
// folder with TOKEN_METRICS_DIR (absolute, or relative to the project).

import fs from 'node:fs';
import path from 'node:path';
import { parseSession, toRecord, fmtTokens, fmtCost } from './lib/token-usage.mjs';
import { loadRecords, writeHtmlReport, tok } from './lib/token-report-html.mjs';

function readStdin() {
  return new Promise((resolve) => {
    let data = '';
    process.stdin.setEncoding('utf8');
    process.stdin.on('data', (d) => (data += d));
    process.stdin.on('end', () => resolve(data));
    setTimeout(() => resolve(data), 3000);
  });
}

async function main() {
  const input = JSON.parse((await readStdin()) || '{}');
  const transcript = input.transcript_path;
  if (!transcript || !fs.existsSync(transcript)) return;

  const projectDir = process.env.CLAUDE_PROJECT_DIR || input.cwd || process.cwd();
  const outDir = path.resolve(projectDir, process.env.TOKEN_METRICS_DIR || path.join('artifacts', 'metrics', 'token-usage'));
  fs.mkdirSync(outDir, { recursive: true });

  const record = toRecord(parseSession(transcript));
  record.recordedAt = new Date().toISOString();
  record.hookEvent = input.hook_event_name || null;

  const file = path.join(outDir, `${record.sessionId}.json`);
  const tmp = `${file}.${process.pid}.tmp`;
  fs.writeFileSync(tmp, JSON.stringify(record, null, 2));
  fs.renameSync(tmp, file); // atomic replace so the report never reads half a file

  // Rebuild the HTML report (all recorded sessions) next to the JSON folder:
  //   <project>/artifacts/metrics/token-report.html
  const htmlFile = path.join(path.dirname(outDir), 'token-report.html');
  if (process.env.TOKEN_METRICS_HTML !== '0') {
    try {
      writeHtmlReport(loadRecords(outDir), htmlFile);
    } catch (err) {
      if (process.env.TOKEN_METRICS_DEBUG) process.stderr.write(`token-metrics html: ${err.stack || err}\n`);
    }
  }

  // Token note shown in the chat after each reply (Stop only, not SessionEnd).
  // Claude Code shows `systemMessage` to the user. It is not sent to the model,
  // so the note adds no tokens. Set TOKEN_METRICS_NOTE=0 to turn it off.
  if (input.hook_event_name === 'SessionEnd' || process.env.TOKEN_METRICS_NOTE === '0') return null;
  const prompt = record.prompts.at(-1);
  if (!prompt || !prompt.totals.calls) return null;
  const rel = path.relative(projectDir, htmlFile).split(path.sep).join('/');
  const reportPart = process.env.TOKEN_METRICS_HTML !== '0' ? ` | report: ${rel}` : '';
  return (
    `Tokens this prompt: ${tok(prompt.totals)} (output ${fmtTokens(prompt.totals.output)}) · ${fmtCost(prompt.totals.cost)}` +
    ` | session ${tok(record.totals)} · ${fmtCost(record.totals.cost)}${reportPart}`
  );
}

let note = null;
main()
  .then((n) => (note = n))
  .catch((err) => {
    if (process.env.TOKEN_METRICS_DEBUG) process.stderr.write(`token-metrics: ${err.stack || err}\n`);
  })
  .finally(() => {
    // No `decision` field, so the hook never blocks Claude from stopping.
    if (note) process.stdout.write(JSON.stringify({ systemMessage: note }) + '\n', () => process.exit(0));
    else process.exit(0);
  });
