// Shared report helpers: load stored session records, roll up by command,
// and render the self-contained HTML report. Used by the Stop hook (which
// rewrites artifacts/metrics/token-report.html after every prompt) and by
// tools/token-report.mjs.

import fs from 'node:fs';
import path from 'node:path';
import { parseSession, toRecord, fmtTokens, fmtCost, totalTokens, modelLabel, emptyTotals, addTotals } from './token-usage.mjs';

export const tok = (t) => fmtTokens(totalTokens(t));
export const when = (iso) => (iso ? new Date(iso).toLocaleString() : '');
const esc = (s) => String(s ?? '').replace(/[&<>"]/g, (ch) => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;' })[ch]);

export function loadRecords(dir) {
  let files = [];
  try {
    files = fs.readdirSync(dir).filter((f) => f.endsWith('.json'));
  } catch {
    return [];
  }
  const out = [];
  for (const f of files) {
    try {
      out.push(toRecord(JSON.parse(fs.readFileSync(path.join(dir, f), 'utf8'))));
    } catch {
      /* skip unreadable file */
    }
  }
  return out.sort((x, y) => String(x.updatedAt || '').localeCompare(String(y.updatedAt || '')));
}

// Prefer the live transcript when it still exists (it may have newer turns).
export function refresh(rec) {
  if (rec.transcriptPath && fs.existsSync(rec.transcriptPath)) return toRecord(parseSession(rec.transcriptPath));
  return toRecord(rec);
}

export function commandRollup(records) {
  const map = new Map();
  for (const r of records)
    for (const p of r.prompts) {
      const key = p.command || '(plain prompt)';
      const e = map.get(key) || { command: key, runs: 0, totals: emptyTotals() };
      e.runs += 1;
      addTotals(e.totals, p.totals);
      map.set(key, e);
    }
  return [...map.values()].sort((a, b) => b.totals.cost - a.totals.cost);
}

export function writeHtmlReport(records, outFile) {
  fs.mkdirSync(path.dirname(outFile), { recursive: true });
  const tmp = `${outFile}.${process.pid}.tmp`;
  fs.writeFileSync(tmp, htmlReport(records));
  fs.renameSync(tmp, outFile);
  return outFile;
}

export function htmlReport(records) {
  records = records.map(toRecord);
  const all = records.reduce((t, r) => addTotals(t, r.totals), emptyTotals());
  const cmds = commandRollup(records);
  const sessionBlocks = [...records]
    .reverse()
    .map((r) => {
      const prompts = r.prompts
        .map((p) => {
          const t = p.totals;
          const toolTotal = (p.byTool || []).reduce((s, b) => s + b.cost, 0) || 1;
          const bars = (p.byTool || [])
            .slice(0, 8)
            .map((b) => `<div class="bar"><span class="bl">${esc(b.name)}</span><span class="bt"><i style="width:${((b.cost / toolTotal) * 100).toFixed(1)}%"></i></span><span class="bv">${Math.round((b.cost / toolTotal) * 100)}%</span></div>`)
            .join('');
          const subs = (p.subagents || []).length
            ? `<h4>Subagents</h4><div class="tablewrap"><table><tr><th>Subagent</th><th>Model</th><th class="n">Calls</th><th class="n">Tokens</th><th class="n">Output</th><th class="n">Cost</th></tr>${p.subagents
                .map((a) => `<tr><td>${esc(a.description)}</td><td>${esc((a.models || []).map((m) => modelLabel(m)).join(', '))}</td><td class="n">${a.calls}</td><td class="n">${tok(a)}</td><td class="n">${fmtTokens(a.output)}</td><td class="n">${fmtCost(a.cost)}</td></tr>`)
                .join('')}</table></div>`
            : '';
          const steps = (p.steps || [])
            .map((s) => `<tr><td class="n">${s.step}</td><td>${esc(s.label)}</td><td>${esc(modelLabel(s.model))}</td><td class="n">${fmtTokens(s.input + s.cache_write)}</td><td class="n">${fmtTokens(s.cache_read)}</td><td class="n">${fmtTokens(s.output)}</td><td class="n">${fmtCost(s.cost)}</td></tr>`)
            .join('');
          const id = `${r.sessionId.slice(0, 8)}-${p.index}`;
          return `<details class="prompt" id="p-${esc(id)}"><summary><span class="pi">#${p.index}</span><span class="pt">${p.command ? `<b>${esc(p.command)}</b> ` : ''}${esc(p.text.replace(p.command || '', '').trim())}</span><span class="pn">${tok(t)}</span><span class="pc">${fmtCost(t.cost)}</span></summary>
<div class="grid">
<div class="kv"><div><span>Input (new)</span><b>${fmtTokens(t.input)}</b></div><div><span>Cache read</span><b>${fmtTokens(t.cache_read)}</b></div><div><span>Cache write</span><b>${fmtTokens(t.cache_write)}</b></div><div><span>Output</span><b>${fmtTokens(t.output)}</b></div><div><span>API calls</span><b>${t.calls}</b></div><div><span>Cost</span><b>${fmtCost(t.cost)}</b></div></div>
<div><h4>By tool <small>(approximate)</small></h4>${bars || '<p class="muted">No tool calls.</p>'}</div>
</div>${subs}
${steps ? `<h4>Steps</h4><div class="tablewrap"><table><tr><th class="n">#</th><th>What happened</th><th>Model</th><th class="n">Input</th><th class="n">Cached</th><th class="n">Output</th><th class="n">Cost</th></tr>${steps}</table></div>` : ''}
</details>`;
        })
        .join('\n');
      return `<section class="session"><h2>Session ${esc(r.sessionId.slice(0, 8))} <small>${esc(when(r.updatedAt))}</small></h2>
<p class="muted">${esc(r.project || '')} · ${esc(r.models.map((m) => modelLabel(m)).join(', '))}</p>
<p class="tot"><b>${tok(r.totals)}</b> tokens · output <b>${fmtTokens(r.totals.output)}</b> · <b>${r.totals.calls}</b> API calls · <b>${fmtCost(r.totals.cost)}</b></p>
${prompts}</section>`;
    })
    .join('\n');

  return `<!doctype html><html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1"><title>Token Usage Report</title>
<style>
:root{--bg:#fff;--fg:#1b1f24;--muted:#5e6672;--line:#e3e6ea;--card:#f6f8fa;--accent:#0b7285}
@media (prefers-color-scheme:dark){:root{--bg:#14171a;--fg:#e6e8eb;--muted:#9aa3ad;--line:#2b3036;--card:#1c2025;--accent:#4fc3d4}}
*{box-sizing:border-box}body{margin:0;background:var(--bg);color:var(--fg);font:14px/1.45 system-ui,Segoe UI,Roboto,sans-serif}
main{max-width:1100px;margin:0 auto;padding:24px 16px}h1{margin:0 0 4px;font-size:22px}h2{font-size:17px;margin:28px 0 4px}h2 small{font-weight:400;color:var(--muted);font-size:13px}
h4{margin:14px 0 6px;font-size:13px}.muted{color:var(--muted)}small{color:var(--muted);font-weight:400}
.cards{display:grid;grid-template-columns:repeat(auto-fit,minmax(150px,1fr));gap:10px;margin:16px 0}.card{background:var(--card);border:1px solid var(--line);border-radius:8px;padding:10px 12px}.card span{display:block;color:var(--muted);font-size:12px}.card b{font-size:20px}
table{width:100%;border-collapse:collapse;font-size:13px;margin:4px 0 8px}th,td{text-align:left;padding:5px 8px;border-bottom:1px solid var(--line)}th{color:var(--muted);font-weight:600}.n{text-align:right;font-variant-numeric:tabular-nums}
.tablewrap{overflow-x:auto}
details.prompt{border:1px solid var(--line);border-radius:8px;margin:8px 0;background:var(--card)}details.prompt>summary{display:flex;gap:10px;align-items:center;padding:9px 12px;cursor:pointer;list-style:none}
.pi{color:var(--muted);min-width:28px}.pt{flex:1;overflow:hidden;text-overflow:ellipsis;white-space:nowrap}.pn,.pc{font-variant-numeric:tabular-nums;min-width:70px;text-align:right}.pc{color:var(--accent);font-weight:600}
details.prompt>*:not(summary){margin-left:12px;margin-right:12px}.grid{display:grid;grid-template-columns:1fr 1fr;gap:16px}@media(max-width:700px){.grid{grid-template-columns:1fr}.pn{display:none}}
.kv{display:grid;grid-template-columns:1fr 1fr 1fr;gap:8px;margin-top:10px}.kv div{background:var(--bg);border:1px solid var(--line);border-radius:6px;padding:6px 8px}.kv span{display:block;font-size:11px;color:var(--muted)}
.bar{display:flex;align-items:center;gap:8px;font-size:12px;margin:3px 0}.bl{width:140px;overflow:hidden;text-overflow:ellipsis;white-space:nowrap}.bt{flex:1;height:8px;background:var(--line);border-radius:4px;overflow:hidden}.bt i{display:block;height:100%;background:var(--accent)}.bv{width:36px;text-align:right}
.tot{margin:4px 0 10px}details.prompt table{background:var(--bg)}
.auto{float:right;font-size:12px;color:var(--muted)}
</style></head><body><main>
<label class="auto"><input type="checkbox" id="auto"> Auto-refresh every 15s</label>
<h1>Token usage report</h1><p class="muted">Updated ${esc(new Date().toLocaleString())} after each prompt · ${records.length} session(s). Token counts are exact API usage, and costs come from .claude/token-pricing.json. "By tool" is an estimate.</p>
<div class="cards"><div class="card"><span>Total tokens</span><b>${tok(all)}</b></div><div class="card"><span>Output tokens</span><b>${fmtTokens(all.output)}</b></div><div class="card"><span>Cache read</span><b>${fmtTokens(all.cache_read)}</b></div><div class="card"><span>API calls</span><b>${all.calls}</b></div><div class="card"><span>Cost</span><b>${fmtCost(all.cost)}</b></div></div>
<h2>By command</h2><div class="tablewrap"><table><tr><th>Command</th><th class="n">Runs</th><th class="n">Tokens</th><th class="n">Output</th><th class="n">Cost</th><th class="n">Cost/run</th></tr>
${cmds.map((e) => `<tr><td>${esc(e.command)}</td><td class="n">${e.runs}</td><td class="n">${tok(e.totals)}</td><td class="n">${fmtTokens(e.totals.output)}</td><td class="n">${fmtCost(e.totals.cost)}</td><td class="n">${fmtCost(e.totals.cost / e.runs)}</td></tr>`).join('')}</table></div>
${sessionBlocks}
</main>
<script>
(function(){
  var K='token-report-open', A='token-report-auto', open=[];
  try{open=JSON.parse(sessionStorage.getItem(K)||'[]')}catch(e){}
  open.forEach(function(id){var d=document.getElementById(id);if(d)d.open=true});
  document.querySelectorAll('details.prompt').forEach(function(d){d.addEventListener('toggle',function(){
    var ids=[].map.call(document.querySelectorAll('details.prompt[open]'),function(x){return x.id});
    try{sessionStorage.setItem(K,JSON.stringify(ids))}catch(e){}
  })});
  var box=document.getElementById('auto'),t=null;
  try{box.checked=localStorage.getItem(A)==='1'}catch(e){}
  function arm(){clearInterval(t);if(box.checked)t=setInterval(function(){location.reload()},15000)}
  box.addEventListener('change',function(){try{localStorage.setItem(A,box.checked?'1':'0')}catch(e){}arm()});
  arm();
})();
</script>
</body></html>`;
}
