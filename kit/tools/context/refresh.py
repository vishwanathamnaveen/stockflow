"""Refresh system intelligence before building a manifest or after a change lands.

    python tools/context/refresh.py orders               # service graph + code graph (graphify + enrichment) + semantic index
    python tools/context/refresh.py orders --tests       # also re-run tests -> per-test coverage (quality graph)
    python tools/context/refresh.py --check orders       # report freshness only, change nothing (no names = every service)
    python tools/context/refresh.py --check --analysis   # all artifacts, report coverage gaps separately
    python tools/context/refresh.py --stale --incremental-topology   # local analysis, defer separate aggregate reports
    python tools/context/refresh.py --check --analysis --incremental-topology   # verify local analysis evidence
    python tools/context/refresh.py --stale --task CR-1  # scoped analysis without suite evidence
    python tools/context/refresh.py --stale --tests --task CR-1  # targeted development verification
    python tools/context/refresh.py --check --task CR-1  # all artifacts, current task suite evidence
    python tools/context/refresh.py --stale              # refresh only what changed (hooks / agents / CI)
    python tools/context/refresh.py --check --strict   # CI in a clean, isolated checkout after --stale --tests

What is stale, and what --stale rebuilds:
  code graph      a service source file changed / new / deleted, or tooling/config  -> graphify + enrichment
                  only business rules, coverage or published topics changed          -> enrichment only (seconds)
  service graph   config, contracts or service-package code changed (traces never)   -> service_graph.py
  semantic index  the corpus it would build now differs from the indexed one         -> re-embed changed docs only
  knowledge base  a document under knowledge/ is added, changed or removed          -> re-extract + re-embed that file
  wiki            (only when one is published) after success, `wiki.py status` marks affected pages stale; it is
                  reported on its own line, never rebuilt here and never a reason to fail (/build-wiki rebuilds it)

Guarantees: one refresh at a time (var/context/refresh.lock); stages stop at the first failure; the inputs are
digested before and after, and a refresh whose inputs moved underneath it is retried once, then fails; every
refreshed artifact is re-checked before success is reported. The result is recorded in var/context/snapshot.json
with the source-state digest, base commit and whether the working tree differed from it (pre-commit refreshes
have no SHA of their own).

Exit code 0 = fresh (or refreshed), 1 = a step failed, 2 = --check found stale artifacts, 3 = another refresh holds
the lock (also for --check, which reports the last completed snapshot without certifying it).
"""
from __future__ import annotations

import argparse
import hashlib
import time
import json
import os
import sqlite3
import subprocess
import tempfile
import math
import sys
from datetime import datetime, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import service_graph  # noqa: E402
import common  # noqa: E402
import graph_state  # noqa: E402
from common import (CONTEXT_ENGINE_VERSION, LOCAL_STATE, QUALITY, ROOT, RefreshLocked, build_config_hash,  # noqa: E402
                    code_targets, load_json, refresh_lock, registry, rel, service_dir, source_state, source_state_files,
                    symbol_index, write_atomic, test_revision, file_digest, refresh_in_progress, inspection, shared_suite)
from manifest import graph_freshness  # noqa: E402
from suite_policy import task_suites  # noqa: E402

SNAPSHOT = LOCAL_STATE / "snapshot.json"
ATTEMPTS = 2
STAGES = []
VERBOSE = False
STAGE_BUDGET = None
ATTEMPT = 0
GLOBAL_ARTIFACTS = ("service-graph", "semantic-index", "knowledge-base", "overall-graph", "analysis-topology")
TOPOLOGY_ERRORS = (ImportError, OSError, sqlite3.Error, ValueError, RuntimeError, TypeError, KeyError, AttributeError)


def _progress(stage, elapsed=0):
    marker = common.LOCK_PATH
    if marker.is_file() and marker.resolve() == marker:
        common.write_atomic(marker.with_name("refresh-progress.json"), json.dumps({
            "writer": marker.read_text(encoding="utf-8"), "attempt": ATTEMPT, "stage": stage,
            "elapsed": round(elapsed, 1), "observed_at": time.time()}))


def _busy():
    """Use only atomic metadata, never partially replaced graphs, indexes or suite files."""
    print("BLOCKED: refresh busy (exit 3). Last published state is historical only.")
    marker = common.LOCK_PATH
    try:
        progress = marker.with_name("refresh-progress.json")
        if progress.resolve() == progress and marker.resolve() == marker:
            data = load_json(progress)
            if data["writer"] == marker.read_text(encoding="utf-8"):
                age = max(0, time.time() - data["observed_at"])
                print(f"  writer attempt {data['attempt']}: {data['stage']} {data['elapsed']}s ({age:.0f}s ago)")
    except (KeyError, ValueError, OSError, TypeError):
        pass
    try:
        if SNAPSHOT.resolve() != SNAPSHOT:
            raise ValueError("linked snapshot")
        state = load_json(SNAPSHOT)
        age = max(0, time.time() - datetime.fromisoformat(state["refreshed_at"]).timestamp())
        print(f"  last complete snapshot {state['source_state_digest']} base {state['base_commit']} age {age:.0f}s")
        if VERBOSE:
            _print(state["status"])
    except (KeyError, ValueError, TypeError, OSError, OverflowError):
        print("  no readable complete snapshot")
    return 3


def _snapshot_id():
    try:
        stat = SNAPSHOT.stat()
        return stat.st_ino, stat.st_mtime_ns, stat.st_size
    except OSError:
        return None


def targets() -> list[str]:
    """Per-target graphs, including a shared library when present."""
    return sorted(code_targets())


def _run(cmd: list[str]) -> bool:
    stage = Path(cmd[1]).name
    print("$", " ".join(cmd[1:]) if VERBOSE else stage, flush=True)
    _progress(stage)
    start = time.monotonic()
    warned = False
    # Bound console output without blocking a child writing a long list of targets.
    with tempfile.TemporaryDirectory(prefix="refresh-stage-") as tmp, (Path(tmp) / "output").open("w+b") as log:
        capture = not VERBOSE and stage != "run_tests.py"
        with subprocess.Popen(cmd, cwd=ROOT, stdout=log if capture else None,
                              stderr=subprocess.STDOUT if capture else None) as child:
            while True:
                try:
                    result = child.wait(timeout=30)
                    break
                except subprocess.TimeoutExpired:
                    elapsed = time.monotonic() - start
                    current = stage
                    if capture and stage == "graphify_all.py":
                        # Independent handle so reading progress never moves the child's write offset.
                        with open(log.name, "rb") as probe:
                            probe.seek(max(0, probe.seek(0, os.SEEK_END) - 2048))
                            recent = probe.read().decode("utf-8", errors="replace").splitlines()
                        last = next((line.strip() for line in reversed(recent) if line.strip()), "")
                        if last:
                            current = f"{stage} {last[:140]}"
                    _progress(current, elapsed)
                    if STAGE_BUDGET and elapsed > STAGE_BUDGET and not warned:
                        print(f"  warning: {stage} exceeded {STAGE_BUDGET:g}s budget", flush=True)
                        warned = True
                    print(f"  running {current} elapsed={elapsed:.1f}s", flush=True)
        if capture:
            log.seek(max(0, log.tell() - (8192 if result else 65536)))
            tail = log.read().decode("utf-8", errors="replace")
            if result:
                print(tail, flush=True)
            else:
                for line in tail.splitlines():
                    if line.startswith("Aggregate:") or "warn" in line.lower() or "overall " in line and "reused" in line:
                        print(line, flush=True)
    over = bool(STAGE_BUDGET and time.monotonic() - start > STAGE_BUDGET)
    if over and not warned:
        print(f"  warning: {stage} exceeded {STAGE_BUDGET:g}s budget", flush=True)
    peak = None
    try:
        import resource
        rss = resource.getrusage(resource.RUSAGE_CHILDREN).ru_maxrss
        peak = round(rss / (1024**2 if sys.platform == "darwin" else 1024), 2)
    except ImportError:  # Windows
        pass
    STAGES.append(dict(stage=Path(cmd[1]).name, seconds=round(time.monotonic()-start,3),
                       exit=result, children_peak_mib=peak, attempt=ATTEMPT, budget_s=STAGE_BUDGET, over_budget=over))
    print(f"  {Path(cmd[1]).name} exit={result} elapsed={time.monotonic()-start:.2f}s", flush=True)
    return result == 0


def _index_freshness() -> dict:
    try:
        import semantic_index
    except ImportError as exc:
        return {"state": "unavailable", "reason": f"{exc.name} not installed"}
    try:
        return semantic_index.freshness()
    except FileNotFoundError as exc:
        # Restoring the embedding cache alone does not restore its graph inputs.
        if exc.filename and Path(exc.filename) == service_graph.GRAPHS / "service-graph.json":
            return {"state": "stale", "reason": "missing service graph"}
        raise


def _kb_freshness() -> dict:
    """`absent` when there are no documents under the knowledge roots and no index: the stage is skipped."""
    try:
        import knowledge_base
        return knowledge_base.freshness()
    except ImportError as exc:
        return {"state": "unavailable", "reason": f"{exc.name} not installed"}


@inspection()
def status(services: list[str], *, committed_only: bool = False, skip_index: bool = False,
           incremental_topology: bool = False, preflight: bool = False) -> dict[str, dict]:
    # An embedded caller can inspect more than once. Never reuse ASTs from
    # another revision when checking references in rules or semantic docs.
    symbol_index.cache_clear()
    report = {}
    for service in services:
        fresh = graph_freshness(service, include_local=not committed_only)
        report[service] = {"code_graph": fresh["code_graph"], "rebuild": fresh["rebuild"],
                           "stale_files": fresh["stale_files"]}
        if not committed_only:
            report[service]["coverage"] = "present" if (QUALITY / f"{service}-coverage.json").exists() else "missing"
    report["service-graph"] = service_graph.freshness()
    # An already stale leaf rules out the no-op path. Full validation still runs
    # under the writer lock, and read-only checks always return every component.
    if preflight and is_stale(report, coverage=False):
        return report
    if not committed_only and incremental_topology and graph_state.separate():
        try:
            import topology_analysis
            report["analysis-topology"] = topology_analysis.freshness()
        except TOPOLOGY_ERRORS as exc:
            report["analysis-topology"] = {"state": "stale", "reason": str(exc)}
    elif not committed_only and (overall := graph_state.freshness()):
        report["overall-graph"] = overall
    if not (skip_index or committed_only):
        report["semantic-index"] = _index_freshness()
        kb = _kb_freshness()
        if kb["state"] != "absent":
            report["knowledge-base"] = kb
    return report


def is_stale(report: dict[str, dict], *, coverage: bool = True) -> bool:
    """Source freshness drives analysis. Suite evidence is a distinct release gate."""
    for name, info in report.items():
        if name in GLOBAL_ARTIFACTS:
            if info["state"] != "fresh":
                return True
        elif info["code_graph"] != "fresh" or (coverage and info.get("coverage") == "missing"):
            return True
    return False


def _graph_command(done, mode):
    cmd = [sys.executable, "scripts/graphify_all.py", *done["graphify"], mode]
    for name in done["enrich"]:
        cmd.extend(["--enrich-only", name])
    return cmd


def _update_topology(done):
    """Refresh the local topology while the ordinary writer lock protects the source generation."""
    import topology_analysis
    stage = "topology_analysis"
    _progress(stage)
    print("Updating local topology", flush=True)
    start = time.monotonic()
    result = 1
    try:
        done["topology"] = topology_analysis.update()
        result = 0
    finally:
        elapsed = time.monotonic() - start
        over = bool(STAGE_BUDGET and elapsed > STAGE_BUDGET)
        STAGES.append(dict(stage=stage, seconds=round(elapsed, 3), exit=result, children_peak_mib=None,
                           attempt=ATTEMPT, budget_s=STAGE_BUDGET, over_budget=over))
        if over:
            print(f"  warning: {stage} exceeded {STAGE_BUDGET:g}s budget", flush=True)
        print(f"  {stage} exit={result} elapsed={elapsed:.2f}s", flush=True)


def _analysis_graphs(done, overall, retry):
    """Return True once local graphs are ready. Otherwise use the regular aggregate route."""
    if retry or not overall or overall.get("full") or overall.get("reconcile") or overall.get("native_changed"):
        return False
    try:
        import topology_analysis
        leaves = done["graphify"] or done["enrich"]
        with inspection():
            if not topology_analysis.suitable():
                return False
            if leaves or overall["state"] != "fresh":
                # Publish the marker before altering any leaf. Do not carry
                # this inspection's hashes across the first output change.
                topology_analysis.defer()
        if leaves and not _run(_graph_command(done, "--analysis-leaves")):
            raise RuntimeError("leaf extraction failed")
        _update_topology(done)
        return True
    except TOPOLOGY_ERRORS as exc:
        done["topology_fallback"] = str(exc)
        print("Local topology unavailable, synchronizing aggregate:", exc, flush=True)
        return False


def refresh_once(explicit: list[str], stale: bool, scope=None, retry=(), overall=None,
                 *, incremental_topology: bool = False) -> tuple[bool, dict]:
    """One pass, in dependency order; stops at the first failed stage (later stages read earlier outputs)."""
    symbol_index.cache_clear()   # a retry must see the code as it is now, not as the previous attempt parsed it
    forced = set(retry) - {"overall"} | (set() if stale else set(explicit))
    if "overall" in retry:
        overall = {"state": "stale", "reason": "aggregate inputs moved during refresh"}
    done = {"graphify": [], "enrich": [], "causes": {s: "retry" if retry else "explicit" for s in forced}}
    # Capture field names before the service graph is replaced, without another source scan.
    changes = service_graph.registry_changes()
    if changes:
        done["registry_changes"] = changes
        print("Registry changes", changes if VERBOSE else sorted(changes))
        if changes.get("owner"):
            print("Renew owner authorization before execution for " + ", ".join(changes["owner"]))
    # first: enrichment reads its publish edges, and its freshness compares against them
    with inspection():
        rebuild_services = bool(forced) or service_graph.freshness()["state"] != "fresh"
    done["service_graph"] = "rebuilt" if rebuild_services else "reused"
    if rebuild_services and not _run([sys.executable, "tools/context/service_graph.py"]):
        return False, done
    graphify, enrich = forced, set()
    if stale or explicit:
        with inspection():
            for s in targets():
                f = graph_freshness(s)
                if f["code_graph"] != "fresh":
                    done["causes"][s] = {"state":f["code_graph"], "inputs":f.get("stale_files", [])[:5]}
                    (graphify if f["rebuild"] == "graphify" else enrich).add(s)
    if overall:
        for target in set(overall.get("native_changed", ())) & set(targets()):
            graphify.add(target)
            done["causes"].setdefault(target, {"state": "stale", "inputs": [overall["reason"]]})
    enrich -= graphify
    done["graphify"], done["enrich"] = sorted(graphify), sorted(enrich)
    if scope is not None and (outside := (graphify | enrich) - set(scope)):
        print(f"BLOCKED: {len(outside)} stale targets outside task. Run --stale before scoped analysis.")
        return False, done
    local = incremental_topology and graph_state.separate()
    if graphify or enrich or (overall and overall["state"] != "fresh") or local:
        done["aggregate"] = overall or {"state": "shared root"}
        if not (local and _analysis_graphs(done, overall, retry)):
            if not _run(_graph_command(done, "--sync-aggregate")):
                return False, done
            # A cold start or broad invalidation may need a full graph first.
            # If the local store failed, validate the freshly synced graph instead.
            if local and "topology_fallback" not in done:
                try:
                    _update_topology(done)
                except TOPOLOGY_ERRORS as exc:
                    done["topology_fallback"] = str(exc)
                    print("Local topology unavailable, using synchronized graph:", exc, flush=True)
    # A sidecar bootstrap or aggregate-only catch-up has no new leaf
    # documents. Verify the actual index (including model and integrity)
    # before avoiding its subprocess. Changed leaves always use normal build.
    if (not graphify and not enrich and not rebuild_services
            and (local or (overall and overall.get("pending")))
            and _index_freshness()["state"] == "fresh"):
        done["semantic_reused"] = True
    elif not _run([sys.executable, "tools/context/semantic_index.py", "build"]):
        return False, done
    if (_kb_freshness()["state"] not in ("absent", "fresh")
            and not _run([sys.executable, "tools/context/knowledge_base.py", "build"])):
        return False, done
    return True, done


def _counts(path: Path) -> dict:
    if not path.exists():
        return {}
    meta = load_json(path)
    return {k: meta.get(k) for k in ("documents", "embedded_now", "reused", "removed", "model")}


def _semantic_counts() -> dict:
    return _counts(ROOT / "graphs" / "semantic" / "meta.json")


def _kb_counts() -> dict:
    return _counts(ROOT / "graphs" / "kb" / "meta.json")


def _print(report: dict[str, dict]) -> None:
    if gaps := report.get("analysis-topology", {}).get("gaps"):
        print(f"Analysis coverage incomplete. {gaps} graph inputs have no extracted symbols.")
    if report.get("analysis-topology", {}).get("pending"):
        print("Analysis only. Overall graph and reports pending. Run --stale before shared queries or release.")
    if VERBOSE:
        for name, info in report.items():
            print(f"{name:<14} {info}", flush=True)
        return
    rows = [v for v in report.values() if "code_graph" in v]
    stale = [k for k, row in report.items() if row.get("state", row.get("code_graph")) != "fresh"]
    print(f"Targets {len(rows)}, fresh {sum(r['code_graph']=='fresh' for r in rows)}, "
          f"coverage missing {sum(r.get('coverage')=='missing' for r in rows)}, "
          f"stale/missing artifacts {len(stale)}" + (f" ({', '.join(stale[:5])})" if stale else ""))


def _plural(n: int, word: str) -> str:
    return f"{n:,} {word}" + ("" if n == 1 else "s")


def contents(report: dict[str, dict]) -> list[str]:
    """What the built artifacts hold, as lines for a person: files, symbols and links per code graph, the service
    graph's services / APIs / topics, the semantic index by document type. Read from the artifacts themselves, never
    recounted from source. Informative only: freshness is the content-hash verdict in `report`, and two different
    source states can have the same counts."""
    lines = []
    for name in report:
        if name in GLOBAL_ARTIFACTS:
            continue
        path = service_dir(name) / "graphify-out" / "graph.json"
        if not path.exists():
            lines.append(f"  {name:<14} no code graph")
            continue
        graph = load_json(path)
        hashes = ((graph.get("graph") or {}).get("context_enrichment") or {}).get("source_hashes")
        parts = ([_plural(len(hashes), "file")] if hashes is not None else []) + [
            _plural(len(graph.get("nodes") or []), "symbol"),
            _plural(len(graph.get("links") or graph.get("edges") or []), "link")]
        coverage = QUALITY / f"{name}-coverage.json"
        if "coverage" in report[name] and coverage.exists():
            parts.append(f"coverage from {datetime.fromtimestamp(coverage.stat().st_mtime).date().isoformat()}")
        lines.append(f"  {name:<14} {', '.join(parts)}")
    graph_json = ROOT / "graphs" / "service-graph.json"
    if "service-graph" in report and graph_json.exists():
        graph = load_json(graph_json)
        lines.append(f"  {'service-graph':<14} {service_graph.inventory_summary(graph)}, " + ", ".join(
            _plural(len(graph.get(key) or []), word) for key, word in
            (("apis", "API"), ("topics", "topic"), ("edges", "cross-service link"))))
    for name, folder, one, many in (("semantic-index", "semantic", "entry", "entries"),
                                    ("knowledge-base", "kb", "passage", "passages")):
        meta_path = ROOT / "graphs" / folder / "meta.json"
        if name in report and meta_path.exists():
            meta = load_json(meta_path)
            total = meta.get("documents") or 0
            by_type = ", ".join(f"{count:,} {kind}" for kind, count in (meta.get("by_type") or {}).items())
            lines.append(f"  {name:<14} {total:,} {one if total == 1 else many}" + (f" ({by_type})" if by_type else ""))
    return lines


def _print_contents(report: dict[str, dict]) -> None:
    """Optional verbose inventory. Never affects the exit
    code: an artifact that cannot be read is skipped here and reported by the freshness check instead."""
    try:
        lines = contents(report)
    except (OSError, ValueError, AttributeError, TypeError):
        return
    if lines:
        print()
        print("map contents (what is indexed; freshness is decided by the content hashes above)")
        for line in lines:
            print(line)


def artifact_hashes(services):
    """Pin generated inputs to the job that built them. The snapshot itself must stay job-local."""
    paths = [service_dir(t) / "graphify-out/graph.json" for t in services] + [ROOT / "graphs/service-graph.json"]
    if graph_state.tracked():
        paths.append(graph_state.RECEIPT)
        if graph_state.separate():
            paths.append(ROOT / "graphify-out/graph.json")
    for name, docs in (("semantic", "docs.jsonl"), ("kb", "chunks.jsonl")):
        base = ROOT / "graphs" / name
        if name == "semantic" or (base / "meta.json").exists():
            paths.extend(base / f for f in (docs, "meta.json", "index.faiss", "vectors.npy"))
    hashes = {}
    for path in paths:
        if path.resolve() != path.absolute() or not path.is_file():
            raise ValueError(f"missing or linked artifact {path}")
        with path.open("rb") as stream:
            hashes[rel(path)] = hashlib.file_digest(stream, "sha256").hexdigest()
    return hashes


def job_identity():
    """Scope local evidence to one checkout, installed kit and optional protected CI run."""
    stamp = ROOT / ".claude/brownfield-kit.json"
    return hashlib.sha256(json.dumps([str(ROOT), os.environ.get("BROWNFIELD_JOB_ID"),
                          file_digest(stamp) if stamp.exists() else None]).encode()).hexdigest()


def test_problems(services):
    from verification import evidence
    return evidence(services, LOCAL_STATE, QUALITY, test_revision)[1]


def readiness(services):
    import discover
    report = status(services)
    plan = discover.plan(ROOT)
    discover.check_registry(ROOT,plan)
    findings = [f for f in plan["findings"] if f.get("blocking")]
    gaps = [f["issue"] for f in findings]
    tests = test_problems(services)
    return {"freshness":"stale" if is_stale(report,coverage=False) else "fresh",
            "analysis":{"state":"partial" if gaps else "inventory checked", "gaps":gaps, "findings":findings,
                        "external":"check per change against declared catalog"},
            "tests":{"state":"incomplete" if tests else "passed","problems":tests}, "targets":report}


def _sidecar_only(snapshot, services):
    """A verified local cache bootstrap must not displace unchanged suite evidence."""
    done = snapshot["refreshed"]
    if ("topology" not in done or done["graphify"] or done["enrich"]
            or done["service_graph"] != "reused" or done["aggregate"]["state"] != "fresh"
            or graph_state.pending() or SNAPSHOT.resolve() != SNAPSHOT):
        return False
    try:
        prior = load_json(SNAPSHOT)
        keys = ("source_state_digest", "base_commit", "working_tree", "job_identity",
                "config_hash", "engine_version")
        return (not prior.get("analysis_only") and bool(prior.get("artifact_hashes"))
                and all(prior[k] == snapshot[k] for k in keys)
                and prior["artifact_hashes"] == artifact_hashes(services))
    except (OSError, ValueError, AttributeError, TypeError, KeyError):
        return False


def strict_errors(services):
    """Separate registry coverage, suite readiness and artifact integrity from source freshness."""
    import discover
    problems = []
    if not services or refresh_in_progress():
        problems.append("no targets or refresh active")
    plan = discover.plan(ROOT)
    discover.check_registry(ROOT, plan)
    problems.extend(f"{r['issue']} {r.get('path', '')}" for r in plan["findings"] if r.get("blocking"))
    required = dict(registry())
    if "common" in services:
        required["common"] = shared_suite()
    for name, cfg in required.items():
        if str(cfg.get("owner") or "").strip().upper() in ("", "TBD", "UNKNOWN"):
            problems.append(f"{name} needs a named owner in config/services.yaml")
    if problems:
        return problems
    try:
        if LOCAL_STATE.resolve() != LOCAL_STATE or QUALITY.resolve() != QUALITY:
            return ["linked local evidence directory"]
        if SNAPSHOT.resolve() != SNAPSHOT:
            return ["linked refresh snapshot"]
        snapshot = load_json(SNAPSHOT)
        if snapshot.get("analysis_only"):
            problems.append("task analysis is not suite evidence")
        if snapshot.get("job_identity") != job_identity():
            problems.append("snapshot belongs to another installation or CI run")
        if snapshot.get("artifact_hashes") != artifact_hashes(services):
            problems.append("generated artifacts differ from this job's snapshot")
        problems.extend(test_problems(services))
    except (OSError, ValueError, KeyError, TypeError, AttributeError) as exc:
        problems.append(f"incomplete evidence ({exc})")
    return problems


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("services", nargs="*", metavar="SERVICE", help="force refresh unless --stale selects changed inputs")
    parser.add_argument("--verbose", action="store_true", help="show child output and per-target details")
    parser.add_argument("--stage-budget", type=float, metavar="SECONDS", help="warn on each stage exceeding this duration")
    parser.add_argument("--stale", action="store_true", help="select everything whose inputs changed")
    parser.add_argument("--incremental-topology", action="store_true",
                        help="opt in to local analysis with --stale or --check --analysis only")
    parser.add_argument("--tests", action="store_true", help="re-run test suites to refresh per-test coverage")
    parser.add_argument("--check", action="store_true", help="only report freshness (default: every service)")
    parser.add_argument("--analysis", action="store_true", help="with --check: missing coverage is an analysis gap")
    parser.add_argument("--task", help="scope --stale analysis, --stale --tests or --check to a task")
    parser.add_argument("--committed-only", action="store_true",
                        help="with --check: only artifacts reproducible from git (skip coverage and the semantic index)")
    parser.add_argument("--skip-index", action="store_true", help="with --check: do not check the semantic index")
    parser.add_argument("--readiness", action="store_true", help="separate freshness, inventory and test evidence")
    parser.add_argument("--strict", action="store_true", help="require full fresh graphs, matching reports and local job snapshot")
    global VERBOSE, STAGE_BUDGET, ATTEMPT
    args = parser.parse_args(argv)
    VERBOSE, STAGE_BUDGET = args.verbose, args.stage_budget
    if STAGE_BUDGET is not None and (not math.isfinite(STAGE_BUDGET) or STAGE_BUDGET <= 0):
        parser.error("--stage-budget must be finite and positive")
    if args.services and (unknown := set(args.services) - set(targets())):
        parser.error(f"unknown services: {', '.join(sorted(unknown))}")
    if args.incremental_topology and (
            args.services or args.tests or args.task is not None or args.strict or args.readiness
            or args.committed_only or args.skip_index
            or not ((args.stale and not args.check and not args.analysis)
                    or (args.check and args.analysis and not args.stale))):
        parser.error("--incremental-topology requires --stale or --check --analysis on all targets")
    checking = args.check or args.readiness
    initial = _snapshot_id() if checking else None
    if checking and refresh_in_progress():
        return _busy()
    STAGES.clear()
    if args.analysis and (not args.check or args.strict or args.tests or args.task is not None or args.readiness
                          or args.committed_only or args.skip_index or args.stale or args.services):
        parser.error("--analysis requires --check on all targets and indexes")
    if args.task is not None:
        if (not args.task or args.services or args.strict or args.committed_only or args.skip_index or args.readiness
                or not ((args.check and not args.tests and not args.stale)
                        or (args.stale and not args.check))):
            parser.error("--task requires --check or --stale [--tests] and cannot limit release checks")
        try:
            selected = task_suites(args.task)
        except (ValueError, KeyError, TypeError, OSError, AttributeError) as exc:
            parser.error(str(exc))
    if args.readiness:
        if args.strict or args.skip_index or args.committed_only or args.stale or args.tests or args.services:
            parser.error("--readiness reports all targets without running builds")
        data = readiness(targets())
        if refresh_in_progress() or initial != _snapshot_id():
            return _busy()
        if VERBOSE:
            print(json.dumps(data,indent=2))
        else:
            _print(data["targets"])
            print(f"Inventory gaps {len(data['analysis']['gaps'])}, suite problems {len(data['tests']['problems'])}")
            for finding in data["analysis"]["findings"][:5]:
                print("Inventory:", finding["issue"], finding.get("path", ""))
        return 2 if data["freshness"]!="fresh" or data["analysis"]["gaps"] or data["tests"]["problems"] else 0
    if args.strict and (not args.check or args.committed_only or args.skip_index or args.services or args.tests or args.stale):
        parser.error("--strict requires --check with all targets and indexes")
    if args.strict:
        errors = strict_errors(targets())
        for error in errors if VERBOSE else errors[:5]:
            print("BLOCKED:", error)
        if errors:
            return 2

    if args.check:
        report = status(args.services or targets(), committed_only=args.committed_only,
                        skip_index=args.skip_index, incremental_topology=args.incremental_topology)
        if refresh_in_progress() or initial != _snapshot_id():
            return _busy()
        if args.analysis:
            missing = [s for s, info in report.items() if info.get("coverage") == "missing"]
            stale = is_stale(report, coverage=False)
            print("Analysis freshness", "stale" if stale else "fresh",
                  "coverage missing", len(missing), "of", len(targets()), "inventory and release readiness unchecked")
            if missing and VERBOSE:
                print("Coverage gaps", ", ".join(missing))
            _print(report)
            return 2 if stale else 0
        if args.task is not None:
            problems = test_problems(selected)
            if refresh_in_progress() or initial != _snapshot_id():
                return _busy()
            for problem in problems if VERBOSE else problems[:5]:
                print("BLOCKED:", problem)
            _print({n: d for n, d in report.items() if n in selected or d.get("code_graph") != "fresh"})
            return 2 if problems or is_stale(report, coverage=False) else 0
        _print(report)
        if VERBOSE:
            _print_contents(report)
        return 2 if is_stale(report) else 0
    if not (args.services or args.stale):
        parser.error("name at least one service, or use --stale")
    mode = {"incremental_topology": True} if args.incremental_topology else {}
    if args.stale and not args.tests and not args.task and not refresh_in_progress():
        initial = _snapshot_id()
        current = status(targets(), preflight=True, **mode) if mode else status(targets())
        if refresh_in_progress() or initial != _snapshot_id():
            return _busy()
        if not is_stale(current, coverage=False):
            _print(current)
            print(f"Changed 0, reused {len(targets())}, failed 0. No refresh needed.")
            _wiki_status()
            return 0

    if any(path.resolve() != path for path in (LOCAL_STATE, QUALITY, ROOT / "graphs")):
        print("BLOCKED: shared mutable state must be local to the checkout")
        return 3
    try:
        with refresh_lock():
            attempts, retry = [], []
            for attempt in range(1, ATTEMPTS + 1):
                ATTEMPT = attempt
                _progress("selecting targets")
                print(f"Refresh attempt {attempt}/{ATTEMPTS}", flush=True)
                tested = []
                if args.tests:  # coverage is an input. Repeat tests if sources moved during validation.
                    tested = selected if args.task else targets() if args.stale else sorted(set(args.services))
                    if tested and not _run([sys.executable, "scripts/run_tests.py", *tested]):
                        print("FAILED: tests failed; graphs and index were not refreshed")
                        return 1
                with inspection():
                    before = source_state_files()
                    native_before = graph_state.native_inputs() if graph_state.tracked() else {}
                    overall = graph_state.freshness()
                scope = selected if args.task and not args.tests else None
                ok, done = refresh_once(args.services, args.stale, scope, retry, overall, **mode)
                attempts.append({"attempt": attempt, "changes": done.get("causes", {})})
                done["tests"] = tested
                if not ok:
                    print("FAILED: a refresh stage failed; artifacts after it were not rebuilt (see output above)")
                    return 1
                touched = sorted(set(args.services) | set(done["graphify"]) | set(done["enrich"])
                                 | (set(targets()) if args.stale else set()))
                _progress("validating")
                report = status(touched, **mode) if "topology" in done else status(touched)
                _print(report)
                stale = [n for n, i in report.items() if (i.get("state") or i.get("code_graph")) != "fresh"]
                state = source_state(before)
                snapshot = {**state, "job_identity":job_identity(), "stages":STAGES, "refreshed_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
                            "attempts": attempts, "engine_version": CONTEXT_ENGINE_VERSION, "config_hash": build_config_hash(),
                            "refreshed": done, "semantic_index": _semantic_counts(),
                            "knowledge_base": _kb_counts(), "status": report}
                if done.get("semantic_reused"):
                    # The on-disk metadata describes its last actual build.
                    sem = snapshot["semantic_index"]
                    sem.update(embedded_now=0, reused=sem.get("documents", 0), removed=0)
                if args.incremental_topology:
                    snapshot["analysis_only"] = True
                elif args.task and not args.tests:
                    try:
                        required = task_suites(args.task)
                    except (ValueError, KeyError, TypeError, OSError, AttributeError) as exc:
                        print("FAILED: cannot revalidate task scope", exc)
                        return 1
                    if set(required) - set(selected):
                        print("FAILED: task scope expanded. Recheck scope and rerun.")
                        return 1
                    snapshot.update(task=args.task, analysis_only=True, scope=selected)
                elif args.task:
                    try:
                        required = task_suites(args.task)
                        problems = test_problems(sorted(set(required) | set(tested)))
                    except (ValueError, KeyError, TypeError, OSError, AttributeError) as exc:
                        problems = [str(exc)]
                    if problems:
                        print("FAILED: required suites changed or incomplete. Recheck scope and rerun.", problems)
                        return 1
                    snapshot["task"] = args.task
                elif args.tests and set(tested) == set(targets()):
                    snapshot["artifact_hashes"] = artifact_hashes(targets())
                with inspection():
                    after = source_state_files()
                    native_after = graph_state.native_inputs() if graph_state.tracked() else {}
                if after == before and native_before == native_after:
                    break
                if native_after.get("policy") != native_before.get("policy"):
                    print("FAILED: graph scan policy changed during refresh. Restart with the new inputs.")
                    return 1
                old, new = native_before.get("groups", {}), native_after.get("groups", {})
                dirty = {name for name in old.keys() | new.keys() if old.get(name) != new.get(name)}
                moved = sorted(k for k in set(before) | set(after) if before.get(k) != after.get(k))
                moved.extend("graph inputs for " + name for name in sorted(dirty))
                attempts[-1]["moved"] = moved
                # Extraction may have raced the edit before enrichment stamped new hashes.
                # Never trust those newly stamped graphs on the recovery pass.
                retry = sorted(set(done["graphify"]) | set(done["enrich"]) | dirty)
                if any(k.startswith(("config/", ".claude/", "tools/", "scripts/")) for k in moved):
                    print("FAILED: configuration or tooling changed. Restart refresh with the new inputs.")
                    return 1
                print(f"inputs changed during refresh (attempt {attempt}/{ATTEMPTS}): {', '.join(moved[:5])}")
            else:
                print("FAILED: inputs kept changing during the refresh; stop editing and run it again")
                return 1
            if stale:
                print(f"FAILED: still stale after refresh: {', '.join(stale)}")
                return 1
            if args.incremental_topology and _sidecar_only(snapshot, touched):
                print("Local topology updated. Existing suite snapshot preserved.")
                return 0
            write_atomic(SNAPSHOT, json.dumps(snapshot, indent=2))
    except RefreshLocked as exc:
        print(f"BLOCKED: {exc}")
        return 3
    if local_stats := done.get("topology"):
        print("Local topology", local_stats.get("mode"), "changed inputs", local_stats.get("changed"),
              "affected targets", ", ".join(local_stats.get("affected_targets", ())) or "none recorded")
    changed = len(done["graphify"]) + len(done["enrich"])
    print(f"Changed {changed}, reused {len(touched)-changed}, tests run {len(tested)}, failed 0")
    if args.task and not args.tests:
        print(f"Task {args.task}: analysis only, no test or release evidence")
    sem = snapshot["semantic_index"]
    print(f"\nsnapshot {state['source_state_digest']}  base {state['base_commit']}  working_tree={state['working_tree']}"
          f"\n  graphify: {len(done['graphify'])}  enrich-only: {len(done['enrich'])}"
          f"\n  semantic index: {sem.get('documents')} docs ({sem.get('embedded_now')} embedded, "
          f"{sem.get('reused')} reused, {sem.get('removed')} removed)")
    kb = snapshot["knowledge_base"]
    if kb:
        print(f"  knowledge base: {kb.get('documents')} passages ({kb.get('embedded_now')} embedded, "
              f"{kb.get('reused')} reused, {kb.get('removed')} removed)")
    print(f"  -> {rel(SNAPSHOT)}")
    _wiki_status()
    return 0


def _wiki_status() -> None:
    """After a successful refresh, mark the published repository wiki fresh or stale (tools/context/wiki.py). Its
    own status line: a stale wiki, or a failed check, never fails the refresh."""
    if not (ROOT / "artifacts" / "wiki" / "current.json").exists():
        return
    out = subprocess.run([sys.executable, "tools/context/wiki.py", "status", "--quiet"], cwd=ROOT,
                         capture_output=True, text=True, encoding="utf-8")
    lines = out.stdout.strip().splitlines()
    print(f"  {lines[-1] if lines and out.returncode in (0, 2) else f'wiki: status check failed (exit {out.returncode})'}")


if __name__ == "__main__":
    sys.exit(main())
