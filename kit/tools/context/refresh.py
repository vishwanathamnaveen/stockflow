"""Refresh system intelligence before building a manifest or after a change lands.

    python tools/context/refresh.py orders               # service graph + code graph (graphify + enrichment) + semantic index
    python tools/context/refresh.py orders --tests       # also re-run tests -> per-test coverage (quality graph)
    python tools/context/refresh.py --check orders       # report freshness only, change nothing (no names = every service)
    python tools/context/refresh.py --check --analysis   # all artifacts, report coverage gaps separately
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
the lock.
"""
from __future__ import annotations

import argparse
import hashlib
import time
import json
import os
import subprocess
import sys
from datetime import datetime, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import service_graph  # noqa: E402
from common import (CONTEXT_ENGINE_VERSION, LOCAL_STATE, QUALITY, ROOT, RefreshLocked, build_config_hash,  # noqa: E402
                    code_targets, load_json, refresh_lock, registry, rel, service_dir, source_state, source_state_files,
                    symbol_index, write_atomic, test_revision, file_digest, refresh_in_progress, inspection, shared_suite)
from manifest import graph_freshness  # noqa: E402
from suite_policy import task_suites  # noqa: E402

SNAPSHOT = LOCAL_STATE / "snapshot.json"
ATTEMPTS = 2
STAGES = []


def targets() -> list[str]:
    """Every per-target code graph: the services plus the shared library (the overall graph is rebuilt with them)."""
    return sorted(code_targets())


def _run(cmd: list[str]) -> bool:
    print("$", " ".join(cmd[1:]) if cmd[0] == sys.executable else " ".join(cmd), flush=True)
    start = time.monotonic()
    with subprocess.Popen(cmd, cwd=ROOT) as child:
        while True:
            try:
                result = child.wait(timeout=30)
                break
            except subprocess.TimeoutExpired:
                print(f"  running {Path(cmd[1]).name} elapsed={time.monotonic()-start:.1f}s", flush=True)
    peak = None
    try:
        import resource
        rss = resource.getrusage(resource.RUSAGE_CHILDREN).ru_maxrss
        peak = round(rss / (1024**2 if sys.platform == "darwin" else 1024), 2)
    except ImportError:  # Windows
        pass
    STAGES.append(dict(stage=Path(cmd[1]).name, seconds=round(time.monotonic()-start,3),
                       exit=result, children_peak_mib=peak))
    print(f"  {Path(cmd[1]).name} exit={result} elapsed={time.monotonic()-start:.2f}s", flush=True)
    return result == 0


def _index_freshness() -> dict:
    try:
        import semantic_index
    except ImportError as exc:
        return {"state": "unavailable", "reason": f"{exc.name} not installed"}
    return semantic_index.freshness()


def _kb_freshness() -> dict:
    """`absent` when there are no documents under the knowledge roots and no index: the stage is skipped."""
    try:
        import knowledge_base
        return knowledge_base.freshness()
    except ImportError as exc:
        return {"state": "unavailable", "reason": f"{exc.name} not installed"}


@inspection()
def status(services: list[str], *, committed_only: bool = False, skip_index: bool = False) -> dict[str, dict]:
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
    if not (skip_index or committed_only):
        report["semantic-index"] = _index_freshness()
        kb = _kb_freshness()
        if kb["state"] != "absent":
            report["knowledge-base"] = kb
    return report


def is_stale(report: dict[str, dict], *, coverage: bool = True) -> bool:
    """Source freshness drives analysis. Suite evidence is a distinct release gate."""
    for name, info in report.items():
        if name in ("service-graph", "semantic-index", "knowledge-base"):
            if info["state"] != "fresh":
                return True
        elif info["code_graph"] != "fresh" or (coverage and info.get("coverage") == "missing"):
            return True
    return False


def refresh_once(explicit: list[str], stale: bool) -> tuple[bool, dict]:
    """One pass, in dependency order; stops at the first failed stage (later stages read earlier outputs)."""
    symbol_index.cache_clear()   # a retry must see the code as it is now, not as the previous attempt parsed it
    done = {"graphify": [], "enrich": [], "causes": {s:"explicit" for s in explicit}}
    # Capture field names before the service graph is replaced, without another source scan.
    changes = service_graph.registry_changes()
    if changes:
        done["registry_changes"] = changes
        print("Registry changes", changes)
        if changes.get("owner"):
            print("Renew owner authorization before execution for " + ", ".join(changes["owner"]))
    # first: enrichment reads its publish edges, and its freshness compares against them
    with inspection():
        rebuild_services = bool(explicit) or service_graph.freshness()["state"] != "fresh"
    done["service_graph"] = "rebuilt" if rebuild_services else "reused"
    if rebuild_services and not _run([sys.executable, "tools/context/service_graph.py"]):
        return False, done
    graphify, enrich = set(explicit), set()
    if stale:
        with inspection():
            for s in targets():
                f = graph_freshness(s)
                if f["code_graph"] != "fresh":
                    done["causes"][s] = {"state":f["code_graph"], "inputs":f.get("stale_files", [])[:5]}
                    (graphify if f["rebuild"] == "graphify" else enrich).add(s)
    enrich -= graphify
    if graphify:
        done["graphify"] = sorted(graphify)
        if not _run([sys.executable, "scripts/graphify_all.py", *done["graphify"], "overall"]):
            return False, done
    if enrich:   # the overall graph was already re-enriched by graphify_all when it ran
        done["enrich"] = sorted(enrich)
        if not _run([sys.executable, "tools/context/enrich_graph.py", *done["enrich"], *([] if graphify else ["overall"])]):
            return False, done
    if not _run([sys.executable, "tools/context/semantic_index.py", "build"]):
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
    for name, info in report.items():
        print(f"{name:<14} {info}", flush=True)


def _plural(n: int, word: str) -> str:
    return f"{n:,} {word}" + ("" if n == 1 else "s")


def contents(report: dict[str, dict]) -> list[str]:
    """What the built artifacts hold, as lines for a person: files, symbols and links per code graph, the service
    graph's services / APIs / topics, the semantic index by document type. Read from the artifacts themselves, never
    recounted from source. Informative only: freshness is the content-hash verdict in `report`, and two different
    source states can have the same counts."""
    lines = []
    for name in report:
        if name in ("service-graph", "semantic-index", "knowledge-base"):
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
    """Printed below the status lines, which stay as they are (agents and CI read them). Never affects the exit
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
    problems = []
    path = LOCAL_STATE / "test-results.json"
    if path.resolve() != path or not path.is_file():
        return ["missing or linked suite evidence"]
    try:
        tests = load_json(path)
        if not isinstance(tests, dict) or not isinstance(tests.get("suites"), dict):
            return ["invalid suite evidence"]
    except (OSError, ValueError):
        return ["unreadable suite evidence"]
    if tests.get("revision") != test_revision() or tests.get("unchanged") is not True:
        problems.append("test revision differs from current inputs")
    for name in services:
        result = tests["suites"].get(name, {})
        if not isinstance(result, dict) or result.get("status") != "passed":
            problems.append(f"{name} has no passing suite")
            continue
        for key, suffix in (("junit", "junit.xml"), ("coverage", "coverage.json")):
            report = QUALITY / f"{name}-{suffix}"
            if not result.get(key) or report.resolve()!=report or not report.is_file() or result[key] != file_digest(report):
                problems.append(f"{name} missing or changed {key}")
    return problems


def readiness(services):
    import discover
    report = status(services)
    plan = discover.plan(ROOT)
    discover.check_registry(ROOT,plan)
    gaps = [f.get("issue") for f in plan["findings"] if f.get("blocking")]
    tests = test_problems(services)
    return {"freshness":"stale" if is_stale(report,coverage=False) else "fresh",
            "analysis":{"state":"partial" if gaps else "inventory checked", "gaps":gaps,
                        "external":"check per change against declared catalog"},
            "tests":{"state":"incomplete" if tests else "passed","problems":tests}, "targets":report}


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
    parser.add_argument("services", nargs="*", choices=targets() + [[]], default=[])
    parser.add_argument("--stale", action="store_true", help="select everything whose inputs changed")
    parser.add_argument("--tests", action="store_true", help="re-run test suites to refresh per-test coverage")
    parser.add_argument("--check", action="store_true", help="only report freshness (default: every service)")
    parser.add_argument("--analysis", action="store_true", help="with --check: missing coverage is an analysis gap")
    parser.add_argument("--task", help="development suite selection for --stale --tests or --check")
    parser.add_argument("--committed-only", action="store_true",
                        help="with --check: only artifacts reproducible from git (skip coverage and the semantic index)")
    parser.add_argument("--skip-index", action="store_true", help="with --check: do not check the semantic index")
    parser.add_argument("--readiness", action="store_true", help="separate freshness, inventory and test evidence")
    parser.add_argument("--strict", action="store_true", help="require full fresh graphs, matching reports and local job snapshot")
    args = parser.parse_args(argv)
    STAGES.clear()
    if args.analysis and (not args.check or args.strict or args.tests or args.task is not None or args.readiness
                          or args.committed_only or args.skip_index or args.stale or args.services):
        parser.error("--analysis requires --check on all targets and indexes")
    if args.task is not None:
        if (not args.task or args.services or args.strict or args.committed_only or args.skip_index or args.readiness
                or not ((args.check and not args.tests and not args.stale)
                        or (args.tests and args.stale and not args.check))):
            parser.error("--task requires --check or --stale --tests and cannot limit release checks")
        try:
            selected = task_suites(args.task)
        except (ValueError, KeyError, TypeError, OSError, AttributeError) as exc:
            parser.error(str(exc))
    if args.readiness:
        if args.strict or args.skip_index or args.committed_only or args.stale or args.tests or args.services:
            parser.error("--readiness reports all targets without running builds")
        data = readiness(targets())
        print(json.dumps(data,indent=2))
        return 2 if data["freshness"]!="fresh" or data["analysis"]["gaps"] or data["tests"]["problems"] else 0
    if args.strict and (not args.check or args.committed_only or args.skip_index or args.services or args.tests or args.stale):
        parser.error("--strict requires --check with all targets and indexes")
    if args.strict:
        errors = strict_errors(targets())
        for error in errors:
            print("BLOCKED:", error)
        if errors:
            return 2

    if args.check:
        if refresh_in_progress():
            print("BLOCKED: another refresh is in progress")
            return 3
        report = status(args.services or targets(), committed_only=args.committed_only,
                        skip_index=args.skip_index)
        if args.analysis:
            missing = [s for s, info in report.items() if info.get("coverage") == "missing"]
            stale = is_stale(report, coverage=False)
            print("Analysis freshness", "stale" if stale else "fresh",
                  "coverage missing", len(missing), "of", len(targets()), "release readiness unchecked")
            if missing:
                print("Coverage gaps", ", ".join(missing))
            _print({name: data for name, data in report.items() if data.get("code_graph") != "fresh"})
            return 2 if stale else 0
        if args.task is not None:
            problems = test_problems(selected)
            for problem in problems:
                print("BLOCKED:", problem)
            _print({n: d for n, d in report.items() if n in selected or d.get("code_graph") != "fresh"})
            return 2 if problems or is_stale(report, coverage=False) else 0
        _print(report)
        _print_contents(report)
        return 2 if is_stale(report) else 0
    if not (args.services or args.stale):
        parser.error("name at least one service, or use --stale")
    if args.stale and not args.services and not args.tests and not refresh_in_progress() \
            and not is_stale(status(targets()), coverage=False):
        print("all code graphs, the service graph, the semantic index and the knowledge base are fresh")
        _wiki_status()
        return 0

    if any(path.resolve() != path for path in (LOCAL_STATE, QUALITY, ROOT / "graphs")):
        print("BLOCKED: shared mutable state must be local to the checkout")
        return 3
    try:
        with refresh_lock():
            for attempt in range(1, ATTEMPTS + 1):
                tested = []
                if args.tests:  # coverage is an input. Repeat tests if sources moved during validation.
                    tested = selected if args.task else targets() if args.stale else sorted(set(args.services))
                    if tested and not _run([sys.executable, "scripts/run_tests.py", *tested]):
                        print("FAILED: tests failed; graphs and index were not refreshed")
                        return 1
                before = source_state_files()
                ok, done = refresh_once(args.services, args.stale)
                done["tests"] = tested
                if not ok:
                    print("FAILED: a refresh stage failed; artifacts after it were not rebuilt (see output above)")
                    return 1
                touched = sorted(set(args.services) | set(done["graphify"]) | set(done["enrich"])
                                 | (set(targets()) if args.stale else set()))
                report = status(touched)
                _print(report)
                stale = [n for n, i in report.items() if (i.get("state") or i.get("code_graph")) != "fresh"]
                state = source_state(before)
                snapshot = {**state, "job_identity":job_identity(), "stages":STAGES, "refreshed_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
                            "engine_version": CONTEXT_ENGINE_VERSION, "config_hash": build_config_hash(),
                            "refreshed": done, "semantic_index": _semantic_counts(),
                            "knowledge_base": _kb_counts(), "status": report}
                if args.task:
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
                after = source_state_files()
                if after == before:
                    break
                moved = sorted(k for k in set(before) | set(after) if before.get(k) != after.get(k))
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
            write_atomic(SNAPSHOT, json.dumps(snapshot, indent=2))
    except RefreshLocked as exc:
        print(f"BLOCKED: {exc}")
        return 3
    sem = snapshot["semantic_index"]
    print(f"\nsnapshot {state['source_state_digest']}  base {state['base_commit']}  working_tree={state['working_tree']}"
          f"\n  graphify: {done['graphify'] or '-'}  enrich-only: {done['enrich'] or '-'}  tests: {done['tests'] or '-'}"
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
