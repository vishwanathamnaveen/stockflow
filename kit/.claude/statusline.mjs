#!/usr/bin/env node
// Live token status line for Claude Code.
//
//   Opus 5.5 | prompt 1.24M tok (out 24.8k) $2.41 | session 3.10M $5.87 | ctx 38%
//
// Claude Code pipes a JSON object on stdin (model, transcript_path, cost, ...).
// Prompt figures come from the session transcript (exact API usage, including
// subagents). Session cost prefers Claude Code's own cost.total_cost_usd.
// Never throws: on any error it prints a minimal line so the UI is not blank.

import { parseSession, fmtTokens, fmtCost, totalTokens, modelLabel } from './hooks/lib/token-usage.mjs';

const NO_COLOR = !!process.env.NO_COLOR || process.env.TOKEN_STATUSLINE_COLOR === '0';
const c = (code, s) => (NO_COLOR ? s : `\x1b[${code}m${s}\x1b[0m`);
const dim = (s) => c('2', s);
const bold = (s) => c('1', s);
const cyan = (s) => c('36', s);
const yellow = (s) => c('33', s);
const red = (s) => c('31', s);
const green = (s) => c('32', s);

function readStdin() {
  return new Promise((resolve) => {
    let data = '';
    process.stdin.setEncoding('utf8');
    process.stdin.on('data', (d) => (data += d));
    process.stdin.on('end', () => resolve(data));
    setTimeout(() => resolve(data), 1500); // never hang the UI
  });
}

function contextPercent(input, session) {
  const cw = input.context_window || {};
  if (typeof cw.used_percentage === 'number') return cw.used_percentage;
  // Fallback: size of the last main-conversation request vs the window.
  const last = session?.prompts?.at(-1)?.steps?.at(-1);
  if (!last) return null;
  const used = last.input + last.cache_read + last.cache_write;
  const modelId = String(input.model?.id || last.model || '');
  const size = cw.context_window_size || (/haiku-4|\b3[-.]/.test(modelId) ? 200_000 : 1_000_000);
  return Math.min(100, (used / size) * 100);
}

async function main() {
  let input = {};
  try {
    input = JSON.parse((await readStdin()) || '{}');
  } catch {
    /* keep defaults */
  }
  const model = input.model?.display_name || modelLabel(input.model?.id) || 'Claude';
  const parts = [bold(model)];

  let session = null;
  if (input.transcript_path) {
    try {
      session = parseSession(input.transcript_path);
    } catch {
      session = null;
    }
  }

  const prompt = session?.prompts?.at(-1);
  if (prompt && prompt.totals.calls) {
    const t = prompt.totals;
    parts.push(`${dim('prompt')} ${cyan(fmtTokens(totalTokens(t)) + ' tok')} ${dim('(out ' + fmtTokens(t.output) + ')')} ${yellow(fmtCost(t.cost))}`);
  } else {
    parts.push(dim('prompt —'));
  }

  const sessionCost = typeof input.cost?.total_cost_usd === 'number' ? input.cost.total_cost_usd : session?.totals.cost;
  if (session) {
    parts.push(`${dim('session')} ${cyan(fmtTokens(totalTokens(session.totals)))} ${yellow(fmtCost(sessionCost || 0))}`);
  } else if (typeof sessionCost === 'number') {
    parts.push(`${dim('session')} ${yellow(fmtCost(sessionCost))}`);
  }

  const pct = contextPercent(input, session);
  if (pct !== null) {
    const s = `ctx ${Math.round(pct)}%`;
    parts.push(pct >= 80 ? red(s) : pct >= 50 ? yellow(s) : green(s));
  }

  process.stdout.write(parts.join(dim(' | ')));
}

main().catch(() => process.stdout.write('tokens: n/a'));
