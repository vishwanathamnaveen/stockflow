"""Final evaluation of the brownfield path: one change, or the whole pilot.

    python tools/context/evaluate.py change CR-042                 # scorecard for one change request
    python tools/context/evaluate.py pilot                         # every recorded episode -> pilot scorecard
    python tools/context/evaluate.py pilot --since 2026-10-01 --out artifacts/evaluation/pilot.md

    python tools/context/evaluate.py change CR-042 --write         # ... recorded in its change.md (## Evaluation)
    python tools/context/evaluate.py replay [CR-042 ...]           # discovery re-run for recorded changes, scored

Deterministic: reads only what the other tools wrote (artifacts/changes/<id>/, artifacts/memory/episodes.jsonl,
artifacts/audit/). Since kit 2.8.0 a change keeps its verification, scope check and evaluation in change.md and
its command audit in decision-ledger.md; folders with the earlier separate files are read as they are. It judges the *evidence trail* and the *accuracy of the manifest's predictions*, not code quality
(that is the change-judge / code-review-agent's job).

Scope accuracy, per change (tests excluded on both sides: tests may always change, rule 40.4):
  recall           = fence ∩ changed / changed   did the manifest anticipate what really had to change? (safety)
  precision        = edit ∩ changed / edit       how many of the files it expected to be edited were edited?
  review_precision = fence ∩ changed / fence     how much of the review fence was edited (`precision` before 2.8.0)
fence = manifest `files` + `supporting_files`; edit = manifest `edit_candidates` (since kit 2.15.0 the files of the
seeds, of readers of exact task identifiers, of the constants and config keys the seeds read, and contracts and rules
only when the task changes them; before, every direct symbol's file + supporting files). A manifest without
`edit_candidates` has precision = review_precision.

Replay (the benchmark for a change to the context engine itself): for each recorded change, the task is analysed
again with no `--seed` and no `--expand`, as a first discovery run would, and scored against what is on record:
  seeds      discovered seeds vs the landing points the builder confirmed (the explicit seeds of the final manifest)
  semantic   how many confirmed landing points the semantic search (FAISS + BM25) lists among its candidates
  scope      review fence vs the files the change really edited (recall), edit candidates edited (precision)
  size       characters of the manifest, of the generated blocks of change.md and of the discovery report
Run it before and after an engine change and compare. It reads the code as it is now, which already holds the
recorded changes: names a change introduced are found by name, so the scores are an upper bound, comparable between
two engine versions on the same code. Nothing is written unless --out is given.

Exit codes: 0 PASS, 1 ATTENTION (warnings only), 2 FAIL (a required item is missing or a threshold is breached),
3 nothing to evaluate. `replay` reports only: 0, or 3.
"""
from __future__ import annotations

import argparse
import json
import re
import sys
from collections import Counter, defaultdict
from datetime import date
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from common import (CHANGE_DOC, CHANGES, EVALUATION_SECTION, MEMORY, ROOT, InvalidWorkflow,  # noqa: E402
                    brownfield_config, effective_workflow, is_test_path, ledger_audit_rows, load_yaml,
                    put_section_block, rel, verification_recorded, workflow_downgrade)

DEFAULTS = {                      # override in .claude/config.yaml -> brownfield.evaluation
    "min_scope_recall": 0.90,     # pilot: mean recall below this -> FAIL (manifests miss files that must change)
    "min_scope_precision": 0.50,  # pilot: mean precision below this -> ATTENTION (manifests over-scope)
    "max_fast_track_incidents": 0,  # fast-track changes that failed or touched unpredicted files
    "min_success_rate": 0.80,     # executed changes (not clarify/abandoned) that ended in success
    "min_episodes": 5,            # fewer recorded episodes -> pilot verdict is ATTENTION at best
}
REQUIRED = ["change.md", "context-manifest.yaml", "decision-ledger.md"]
CHANGE_SECTIONS = ["## Task text", "## Impact analysis", "## Change plan"]   # change.md must hold all three
LEGACY = ["task.md", "impact-analysis.md", "change-plan.md"]   # pre-change.md layout: accepted in place of change.md
EXECUTED = {"fast-track", "plan-approve-execute", "guarded"}   # workflows that write code (clarify/analyze-only do not)


def settings() -> dict:
    return {**DEFAULTS, **(brownfield_config().get("evaluation") or {})}


def is_test(path: str) -> bool:
    """Test files by brownfield.tests.patterns (any ecosystem: tests/, src/test/, *Test.java, *_test.go, *.spec.ts ...)."""
    name = Path(path).name
    return is_test_path(path) or name.startswith("test_")


def episodes() -> list[dict]:
    if not MEMORY.exists():
        return []
    rows = [json.loads(line) for line in MEMORY.read_text(encoding="utf-8").splitlines() if line.strip()]
    latest = {}
    for row in rows:              # an id can be re-recorded (e.g. clarify, then success): the last line wins
        latest[row["task_id"]] = row
    return list(latest.values())


def scope_accuracy(manifest: dict, episode: dict) -> dict:
    """Recall is the safety metric: it is always measured on the review fence (`files` + `supporting_files`).
    Precision is measured on `edit_candidates` (kit 2.8.0: the files expected to be edited) when the manifest has
    them; `review_precision` is the measure on the whole fence, which is what `precision` meant before 2.8.0 and
    still means for a manifest without `edit_candidates`."""
    predicted = {f for f in set(manifest.get("files", [])) | set(manifest.get("supporting_files") or []) if not is_test(f)}
    changed = {f for f in episode.get("files_changed", []) if not is_test(f)}
    hit = predicted & changed
    review_precision = round(len(hit) / len(predicted), 2) if predicted and changed else None
    out = {"predicted": len(predicted), "changed": len(changed), "hit": len(hit),
           "recall": round(len(hit) / len(changed), 2) if changed else None,
           "precision": review_precision, "review_precision": review_precision, "precision_basis": "files",
           "missed": sorted(changed - predicted)}
    if manifest.get("edit_candidates") is not None:
        edit = {f for f in manifest["edit_candidates"] if not is_test(f)}
        out.update({"edit_candidates": len(edit), "edit_hit": len(edit & changed), "precision_basis": "edit_candidates",
                    "precision": round(len(edit & changed) / len(edit), 2) if edit and changed else None})
    return out


def evaluate_change(task_id: str, episode: dict | None = None) -> dict:
    folder = CHANGES / task_id
    findings: list[tuple[str, str]] = []          # (severity FAIL|WARN|INFO, text)
    if not (folder / "context-manifest.yaml").exists():
        return {"task_id": task_id, "verdict": "FAIL", "findings": [("FAIL", f"no manifest at {rel(folder)}/")]}
    manifest = load_yaml(folder / "context-manifest.yaml")
    try:
        workflow = effective_workflow(manifest)      # same policy as manifest.py and record_episode.py
        downgrade = workflow_downgrade(manifest)
    except InvalidWorkflow as exc:
        return {"task_id": task_id, "verdict": "FAIL", "findings": [("FAIL", f"invalid workflow in manifest: {exc}")]}
    if downgrade:
        findings.append(("WARN", f"builder_notes.final_workflow '{downgrade}' is weaker than the generated "
                                 f"'{manifest['workflow']['selected']}': a downgrade is ignored, '{workflow}' applies"))
    episode = episode or next((e for e in episodes() if e["task_id"] == task_id), None)

    legacy = not (folder / "change.md").exists() and all((folder / name).exists() for name in LEGACY)
    for name in REQUIRED:
        if not (folder / name).exists() and not (legacy and name == "change.md"):
            findings.append(("FAIL", f"missing {name}"))
    if legacy:
        findings.append(("INFO", f"legacy layout ({', '.join(LEGACY)}) in place of change.md"))
    elif (folder / "change.md").exists():
        doc = (folder / "change.md").read_text(encoding="utf-8")
        findings += [("FAIL", f"change.md has no '{s}' section") for s in CHANGE_SECTIONS if not re.search(
            rf"^{re.escape(s)}", doc, re.M)]
    audits = sorted(p.name for p in (ROOT / "artifacts" / "audit").glob(f"*{task_id}*.md"))
    ledger_rows = ledger_audit_rows(folder)
    if ledger_rows:
        audits.append(f"decision-ledger.md ({ledger_rows} command audit row(s))")
    if not audits:
        findings.append(("WARN", "no command audit: no row under '## Command audit' in decision-ledger.md and no "
                                 "file in artifacts/audit/ that names this task id"))

    semantic = (manifest.get("seeds") or {}).get("semantic_search")
    if semantic is None:
        findings.append(("WARN", "manifest has no seeds.semantic_search (built before the semantic gate): rebuild it"))
    elif not semantic.get("ran"):
        findings.append(("FAIL", "semantic search did not run for this manifest"))
    critical = (manifest.get("confidence") or {}).get("critical_gaps") or []
    if critical and workflow == "fast-track":
        findings.append(("FAIL", f"fast-track despite critical gaps: {', '.join(map(str, critical))}"))
    blocking = [u["id"] for u in manifest.get("unknowns", []) if u.get("severity") in ("blocking", "major")]
    if blocking:
        findings.append(("INFO", f"major/blocking unknowns recorded: {', '.join(blocking)}"))

    accuracy = None
    evidence = (episode or {}).get("verification") or {}
    verification = evidence.get("verification", "unrecorded")
    attribution = (episode or {}).get("attribution") or {}
    if workflow in EXECUTED:
        if not verification_recorded(folder):
            findings.append(("FAIL" if episode and episode["outcome"] == "success" else "WARN",
                             "no verification recorded: change.md has no filled '## Verification' section and there "
                             "is no verification.md (tests-first evidence, required checks, judge verdict)"))
        if episode is None:
            findings.append(("WARN", "no episode recorded: run tools/context/record_episode.py after the change"))
        else:
            if episode["outcome"] == "success" and "verification" in episode and verification != "passed":
                findings.append(("FAIL", f"no verified success, suite evidence is {verification}"))
            elif verification != "passed" and evidence:
                findings.append(("WARN", f"verification at recording: {verification}, rerun before release"))
            if attribution.get("other_writers"):
                findings.append(("FAIL", "resolve other writers before scoring: " +
                                 ", ".join(sorted(attribution["other_writers"]))))
            else:
                accuracy = scope_accuracy(manifest, episode)
            if accuracy and accuracy["missed"]:
                sev = "FAIL" if workflow == "fast-track" else "WARN"
                findings.append((sev, f"changed outside the predicted scope: {', '.join(accuracy['missed'])}"
                                      + (" (fast-track incident)" if sev == "FAIL" else "")))
            if episode["outcome"] == "failed":
                findings.append(("FAIL" if workflow == "fast-track" else "WARN", "outcome: failed"))
            if episode.get("repair_iterations", 0) >= 3:
                findings.append(("WARN", "needed the maximum repair iterations"))
    severities = {s for s, _ in findings}
    verdict = "FAIL" if "FAIL" in severities else "ATTENTION" if "WARN" in severities else "PASS"
    return {"task_id": task_id, "objective": manifest["task"]["objective"], "workflow": workflow,
            "confidence": manifest["confidence"]["overall"], "risk": manifest["risk"]["level"],
            "revision": manifest.get("revision", 0), "outcome": episode["outcome"] if episode else None,
            "repair_iterations": episode.get("repair_iterations") if episode else None,
            "verification": verification, "attribution": attribution,
            "accuracy": accuracy, "audits": audits, "verdict": verdict, "findings": findings}


def mean(values: list[float]) -> float | None:
    values = [v for v in values if v is not None]
    return round(sum(values) / len(values), 2) if values else None


def evaluate_pilot(since: str | None) -> dict:
    cfg = settings()
    rows = [e for e in episodes() if not since or e["date"] >= since]
    ids = {e["task_id"] for e in rows}
    if not since:                 # all-time: also changes that never got an episode (clarify, abandoned, in flight)
        ids |= {p.name for p in CHANGES.glob("*") if (p / "context-manifest.yaml").exists()}
    ids = sorted(ids)
    by_id = {e["task_id"]: e for e in rows}
    changes = [evaluate_change(i, by_id.get(i)) for i in ids]
    executed = [c for c in changes if c.get("workflow") in EXECUTED and c.get("outcome") in ("success", "failed")]
    incidents = [c["task_id"] for c in changes if c.get("workflow") == "fast-track" and c.get("outcome") and (
        c["outcome"] == "failed" or (c["accuracy"] and c["accuracy"]["missed"]))]
    calibration = defaultdict(lambda: Counter())
    for c in executed:
        band = "≥0.80" if c["confidence"] >= 0.8 else "0.60–0.79" if c["confidence"] >= 0.6 else "<0.60"
        calibration[band][c["outcome"]] += 1
    metrics = {
        "changes": len(changes), "episodes": len(rows),
        "workflows": dict(Counter(c.get("workflow") for c in changes)),
        "outcomes": dict(Counter(c.get("outcome") or "not recorded" for c in changes)),
        "verification": dict(Counter(c.get("verification", "unrecorded") for c in changes)),
        "success_rate": round(sum(c["outcome"] == "success" and c["verification"] == "passed"
                                  for c in executed) / len(executed), 2) if executed else None,
        "scope_recall": mean([c["accuracy"]["recall"] for c in executed if c["accuracy"]]),
        "scope_precision": mean([c["accuracy"]["precision"] for c in executed if c["accuracy"]]),
        "scope_review_precision": mean([c["accuracy"]["review_precision"] for c in executed if c["accuracy"]]),
        "precision_basis": dict(Counter(c["accuracy"]["precision_basis"] for c in executed if c["accuracy"])),
        "fast_track_incidents": incidents,
        "mean_repair_iterations": mean([c["repair_iterations"] for c in executed]),
        "scope_amendments": sum(1 for c in changes if c.get("revision")),
        "calibration": {band: dict(counts) for band, counts in sorted(calibration.items())},
        "change_verdicts": dict(Counter(c["verdict"] for c in changes)),
    }
    gates = []

    def gate(name: str, value, ok: bool | None, severity: str = "FAIL") -> None:
        gates.append({"gate": name, "value": value, "result": "n/a" if ok is None else "pass" if ok else severity})

    gate(f"recorded episodes ≥ {cfg['min_episodes']}", len(rows), len(rows) >= cfg["min_episodes"], "WARN")
    gate(f"fast-track incidents ≤ {cfg['max_fast_track_incidents']}", len(incidents),
         len(incidents) <= cfg["max_fast_track_incidents"])
    gate(f"mean scope recall ≥ {cfg['min_scope_recall']}", metrics["scope_recall"],
         None if metrics["scope_recall"] is None else metrics["scope_recall"] >= cfg["min_scope_recall"])
    gate(f"mean scope precision ≥ {cfg['min_scope_precision']}", metrics["scope_precision"],
         None if metrics["scope_precision"] is None else metrics["scope_precision"] >= cfg["min_scope_precision"], "WARN")
    gate(f"success rate ≥ {cfg['min_success_rate']}", metrics["success_rate"],
         None if metrics["success_rate"] is None else metrics["success_rate"] >= cfg["min_success_rate"])
    unverified = sum(c.get("workflow") in EXECUTED and c.get("outcome") in ("success", "failed", "blocked", "deferred")
                     and c.get("verification") != "passed" for c in changes)
    gate("no unverified executions", unverified, not unverified)
    gate("no change scorecard FAIL", metrics["change_verdicts"].get("FAIL", 0), not metrics["change_verdicts"].get("FAIL"))
    results = {g["result"] for g in gates}
    verdict = "FAIL" if "FAIL" in results else "ATTENTION" if "WARN" in results or "n/a" in results else "PASS"
    return {"since": since, "metrics": metrics, "gates": gates, "changes": changes, "verdict": verdict}


# --------------------------------------------------------------------------- replay


def ratio(hit: int, total: int) -> float | None:
    return round(hit / total, 2) if total else None


def replay_scores(prior: dict, fresh: dict, episode: dict | None, sizes: dict) -> dict:
    """One replay row: the discovery manifest `fresh` (no seeds, no expansions) against the recorded final manifest
    `prior` and the episode. Seeds are compared by symbol label; a prior manifest that was not built from explicit
    seeds has no confirmed landing points, so its seed columns are empty."""
    confirmed = ({s["symbol"] for s in prior["seeds"].get("symbols") or []}
                 if prior["seeds"].get("source") == "explicit" else set())
    found = {s["symbol"] for s in fresh["seeds"]["symbols"]}
    primary = fresh["services"]["primary"]
    ranked = {c["symbol"] for c in fresh["seeds"].get("semantic_candidates") or [] if c["service"] == primary}
    ranked |= {f"{c['service']}:{c['symbol']}" for c in fresh["seeds"].get("semantic_candidates") or []}
    owners = {r.split(".")[0] for r in ranked}      # a candidate method also points at its class
    out = {"task_id": prior["task"]["id"], "primary_matches": primary == prior["services"]["primary"],
           "confirmed": len(confirmed), "seeds": len(found), "seed_hit": len(found & confirmed),
           "seed_recall": ratio(len(found & confirmed), len(confirmed)),
           "seed_precision": ratio(len(found & confirmed), len(found)) if confirmed else None,
           "semantic_hit": sum(1 for c in confirmed if c in ranked or c.split(".")[0] in owners),
           "direct": len(fresh["dependencies"]["direct"]), "transitive": len(fresh["dependencies"]["transitive"]),
           "files": len(fresh["files"]), **sizes}
    out["semantic_recall"] = ratio(out["semantic_hit"], len(confirmed))
    if episode and episode.get("files_changed"):
        acc = scope_accuracy(fresh, episode)
        out.update({"scope_recall": acc["recall"], "scope_precision": acc["precision"], "changed": acc["changed"],
                    "missed": acc["missed"]})
    return out


def replay(ids: list[str]) -> list[dict]:
    import manifest as mf      # heavy (semantic search): only for a replay
    by_id = {e["task_id"]: e for e in episodes()}
    rows = []
    for folder in sorted(p for p in CHANGES.glob("*") if (p / "context-manifest.yaml").exists()):
        if ids and folder.name not in ids:
            continue
        prior = load_yaml(folder / "context-manifest.yaml")
        task = prior["task"]["objective"]
        fresh = mf.analyse(task, prior["task"]["id"], None, [], prior["task"].get("type"),
                           prior["task"].get("mode", "execute"))
        sizes = {"manifest_chars": len(mf.dump_manifest(fresh)),
                 "change_doc_chars": len(mf.render_summary(fresh)) + len(mf.render_impact(fresh)),
                 "discovery_chars": len(mf.discovery_report(fresh))}
        rows.append(replay_scores(prior, fresh, by_id.get(folder.name), sizes))
    return rows


def replay_md(rows: list[dict]) -> str:
    def show(v) -> str:
        return "—" if v is None else str(v)

    lines = [f"# Discovery replay — {len(rows)} change(s)", "",
             f"Generated {date.today().isoformat()} by `tools/context/evaluate.py replay`: each task analysed again "
             "with no `--seed` and no `--expand`, on the code as it is now (it already holds these changes, so the "
             "scores are an upper bound; compare two engine versions on the same code).", "",
             "| Change | Seeds found / confirmed by the builder | Seed recall | Seed precision | Confirmed seeds "
             "among semantic candidates | Direct / transitive / files | Scope recall | Edit precision | Manifest "
             "chars | change.md generated chars | Discovery report chars |", "|---|---|---|---|---|---|---|---|---|---|---|"]
    for r in rows:
        lines.append(f"| {r['task_id']}{'' if r['primary_matches'] else ' (other primary service)'} | "
                     f"{r['seeds']} / {r['confirmed'] or '—'} | {show(r['seed_recall'])} | {show(r['seed_precision'])} | "
                     f"{r['semantic_hit']} of {r['confirmed']} | {r['direct']} / {r['transitive']} / {r['files']} | "
                     f"{show(r.get('scope_recall'))} | {show(r.get('scope_precision'))} | {r['manifest_chars']} | "
                     f"{r['change_doc_chars']} | {r['discovery_chars']} |")
    scored = [r for r in rows if r["confirmed"]]
    lines += ["", f"Mean seed recall {show(mean([r['seed_recall'] for r in scored]))}, seed precision "
                  f"{show(mean([r['seed_precision'] for r in scored]))}, semantic recall "
                  f"{show(mean([r['semantic_recall'] for r in scored]))} ({len(scored)} change(s) with confirmed seeds); "
                  f"scope recall {show(mean([r.get('scope_recall') for r in rows]))}, edit precision "
                  f"{show(mean([r.get('scope_precision') for r in rows]))}; manifest "
                  f"{sum(r['manifest_chars'] for r in rows)} chars, change.md generated "
                  f"{sum(r['change_doc_chars'] for r in rows)}, discovery reports {sum(r['discovery_chars'] for r in rows)}."]
    lines += [f"- {r['task_id']}: edited outside the discovery scope: {', '.join(r['missed'])}" for r in rows if r.get("missed")]
    return "\n".join(lines) + "\n"


# --------------------------------------------------------------------------- markdown


def change_md(c: dict) -> str:
    lines = [f"## {c['task_id']} — {c['verdict']}", ""]
    if "objective" in c:
        acc = c["accuracy"]
        lines += ["| Field | Value |", "|---|---|",
                  f"| Objective | {c['objective'].splitlines()[0][:160]} |",
                  f"| Workflow / confidence / risk | {c['workflow']} / {c['confidence']} / {c['risk']} |",
                  f"| Manifest revision (scope changes) | {c['revision']} |",
                  f"| Outcome / repair iterations | {c['outcome'] or 'not recorded'} / {c['repair_iterations']} |",
                  f"| Suite evidence at recording | {c.get('verification', 'unrecorded')} |",
                  f"| File attribution | {c.get('attribution', {}).get('basis', 'legacy')} "
                  f"({len(c.get('attribution', {}).get('unchanged_setup', []))} unchanged setup paths) |",
                  f"| Scope recall / precision | " + (f"{acc['recall']} / {acc['precision']} "
                                                       f"({acc['hit']} of {acc['changed']} changed files predicted, "
                                                       f"{acc['predicted']} predicted)" if acc else "n/a") + " |"]
        if acc and acc["precision_basis"] == "edit_candidates":
            lines += [f"| Precision basis | {acc['edit_hit']} of {acc['edit_candidates']} edit candidates were edited; "
                      f"review precision (whole fence, the measure before kit 2.8.0) {acc['review_precision']} |"]
        lines += [f"| Audit | {', '.join(c['audits']) or 'none'} |", ""]
    lines += [f"- **{s}** {t}" for s, t in c["findings"]] or ["- no findings"]
    return "\n".join(lines) + "\n"


def write_evaluation(task_id: str, result: dict) -> Path:
    """Record the scorecard in the change's own document: the generated `evaluation` block under `## Evaluation`
    in change.md (judgement is written below the block and kept). A folder without change.md, or one that already
    has an evaluation.md from an older kit, gets the separate file."""
    folder = CHANGES / task_id
    doc, legacy = folder / CHANGE_DOC, folder / "evaluation.md"
    if legacy.exists() or not doc.exists():
        legacy.write_text(change_md(result), encoding="utf-8")
        return legacy
    body = change_md(result).replace(f"## {task_id} — {result['verdict']}",
                                     f"### Scorecard — {result['verdict']}\n\nGenerated {date.today().isoformat()} "
                                     f"by `tools/context/evaluate.py change {task_id} --write`.", 1)
    doc.write_text(put_section_block(doc.read_text(encoding="utf-8"), EVALUATION_SECTION, "evaluation", body,
                                     "tools/context/evaluate.py change --write"), encoding="utf-8")
    return doc


def pilot_md(p: dict) -> str:
    m = p["metrics"]
    lines = [f"# Brownfield pilot evaluation — {p['verdict']}", "",
             f"Generated {date.today().isoformat()} by `tools/context/evaluate.py pilot`"
             + (f" (episodes since {p['since']})" if p["since"] else ""), "", "## Exit gates", "",
             "| Gate | Value | Result |", "|---|---|---|"]
    lines += [f"| {g['gate']} | {g['value']} | {g['result']} |" for g in p["gates"]]
    lines += ["", "## Metrics", "", "| Metric | Value |", "|---|---|",
              f"| Change requests / recorded episodes | {m['changes']} / {m['episodes']} |",
              f"| Workflows | {m['workflows']} |", f"| Outcomes | {m['outcomes']} |",
              f"| Suite evidence at recording | {m['verification']} |",
              f"| Success rate (executed) | {m['success_rate']} |",
              f"| Mean scope recall / precision | {m['scope_recall']} / {m['scope_precision']} |",
              f"| Mean review precision (whole fence; precision before kit 2.8.0) | {m['scope_review_precision']} |",
              f"| Precision measured on (changes) | {m['precision_basis'] or 'n/a'} |",
              f"| Fast-track incidents | {', '.join(m['fast_track_incidents']) or 'none'} |",
              f"| Mean repair iterations | {m['mean_repair_iterations']} |",
              f"| Changes that needed a scope amendment | {m['scope_amendments']} |",
              f"| Confidence calibration (band → outcomes) | {m['calibration'] or 'n/a'} |",
              f"| Change scorecards | {m['change_verdicts']} |", "", "# Per-change scorecards", ""]
    lines += [change_md(c) for c in p["changes"]]
    return "\n".join(lines)


def main() -> int:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = parser.add_subparsers(dest="cmd", required=True)
    one = sub.add_parser("change", help="scorecard for one change request")
    one.add_argument("task_id")
    one.add_argument("--write", action="store_true",
                     help="record the scorecard under '## Evaluation' in artifacts/changes/<id>/change.md")
    allp = sub.add_parser("pilot", help="aggregate scorecard over every change / episode")
    allp.add_argument("--since", help="only episodes on or after this date (YYYY-MM-DD)")
    rep = sub.add_parser("replay", help="re-run discovery for recorded changes and score it (engine benchmark)")
    rep.add_argument("task_ids", nargs="*", help="change ids (default: every change with a manifest)")
    for p in (one, allp, rep):
        p.add_argument("--out", type=Path, help="write the markdown report here (default: stdout)")
        p.add_argument("--json", action="store_true", help="print JSON instead of markdown")
    args = parser.parse_args()

    if args.cmd == "replay":
        rows = replay(args.task_ids)
        if not rows:
            print("nothing to replay: no manifest under artifacts/changes/ for the given ids")
            return 3
        text = json.dumps(rows, indent=2, default=str) if args.json else replay_md(rows)
        if args.out:
            args.out.parent.mkdir(parents=True, exist_ok=True)
            args.out.write_text(text, encoding="utf-8")
            print(f"replay of {len(rows)} change(s) -> {rel(args.out)}")
        else:
            print(text)
        return 0
    if args.cmd == "change":
        result = evaluate_change(args.task_id)
        text = json.dumps(result, indent=2, default=str) if args.json else change_md(result)
    else:
        result = evaluate_pilot(args.since)
        if not result["changes"]:
            print("nothing to evaluate: no manifests under artifacts/changes/ and no episodes")
            return 3
        text = json.dumps(result, indent=2, default=str) if args.json else pilot_md(result)
    if args.cmd == "change" and args.write and "objective" in result:
        print(f"{result['verdict']} -> {rel(write_evaluation(args.task_id, result))}")
    elif args.out:
        args.out.parent.mkdir(parents=True, exist_ok=True)
        args.out.write_text(text, encoding="utf-8")
        print(f"{result['verdict']} -> {rel(args.out)}")
    else:
        print(text)
    return {"PASS": 0, "ATTENTION": 1, "FAIL": 2}[result["verdict"]]


if __name__ == "__main__":
    sys.exit(main())
