"""Build graphify knowledge graphs: one per service, one for the shared library (brownfield.layout.common_root,
when the repo has one) and one for the whole application (repo root).

    python scripts/graphify_all.py                   # every service + common + overall
    python scripts/graphify_all.py orders overall    # a subset
    python scripts/graphify_all.py orders --sync-aggregate  # update topology and reuse unchanged facts
    python scripts/graphify_all.py --full            # full extraction even where an incremental update would do
    python scripts/graphify_all.py --label           # name communities with an LLM (claude CLI); implies --full

Run python scripts/graphify_all.py --viewers for optional exports after refresh.
Each target gets <target>/graphify-out/:
  graph.json             the knowledge graph (nodes, edges, communities), enriched by
                         tools/context/enrich_graph.py with signature, docstring, route, events, BRs, tests;
                         communities named by tools/context/community_names.py ("Shipment: persistence + services")
  GRAPH_REPORT.md        god nodes, surprising connections, communities, import cycles
  graph.html             interactive force-directed graph
  GRAPH_TREE.html        collapsible file -> symbol tree
  <name>-callflow.html   Mermaid architecture / call-flow diagrams
  wiki/index.md          graphify's Markdown wiki (communities, most connected classes, their relations): a
                         token-free map for agents, rewritten by --viewers

Extraction is local AST parsing with graphify's tree-sitter grammars (about 40 languages, no API key); with the
[sql] extra, .sql files add tables, views, routines, foreign keys and reads_from edges. A target whose graph was built
by this engine version is updated incrementally (`graphify update`: only changed files are re-parsed, same nodes and
edges as a full build; community numbers may differ, names do not); a first build, an engine upgrade, --full or
--label runs the full extraction. When a service lives at the repository root, its graph *is* the overall graph, so
`overall` is skipped. Communities are named locally from the code they hold (config/communities.yaml renames one);
--label instead sends community summaries to the configured LLM backend for the names.
Query a graph with e.g. `graphify query "how is an order approved?" --graph <target>/graphify-out/graph.json`.
"""
from __future__ import annotations

import argparse
from concurrent.futures import ThreadPoolExecutor
import importlib.util
import json
import os
import shutil
import sqlite3
import subprocess
import sys
import time
import tempfile
from pathlib import Path

import yaml

from _paths import COMMON, ROOT, has_common, registry, service_dir
from common import CONTEXT_ENGINE_VERSION, SKIP_PARTS, graph_root_matches, refresh_in_progress
from community_names import protect_labels
import graph_state

PROJECT = (yaml.safe_load((ROOT / ".claude" / "config.yaml").read_text(encoding="utf-8")) or {}).get("project", {}).get(
    "name", ROOT.name) if (ROOT / ".claude" / "config.yaml").exists() else ROOT.name


def targets() -> dict[str, Path]:
    found = {"common": COMMON} if has_common() else {}
    for name in registry():
        found[name] = service_dir(name)
    if not any(Path(d).resolve() == ROOT.resolve() for d in found.values()):
        found["overall"] = ROOT
    return found


def _graphify() -> str:
    exe = shutil.which("graphify", path=str(Path(sys.executable).parent)) or shutil.which("graphify")
    if exe is None:
        raise SystemExit("graphify is not installed in this environment: use the toolchain environment's python; "
                         "`python scripts/setup_toolchain.py --check` diagnoses it (a human runs the script "
                         "without --check to repair)")
    return exe


def _prior_graph(directory: Path) -> dict:
    path = directory / "graphify-out" / "graph.json"
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


def incremental(directory: Path, full: bool, graph: dict | None = None) -> bool:
    """Allow the standard provider update for graphs built with this engine version.
    Forced updates may still scan the entire selected target.
    """
    if full or not graph_root_matches(directory):
        return False
    if graph is None:
        graph = _prior_graph(directory)
    return ((graph.get("graph") or {}).get("context_enrichment") or {}).get("version") == CONTEXT_ENGINE_VERSION


def sql_files_without_grammar(directory: Path) -> int:
    """.sql files graphify will skip because tree-sitter-sql is not installed (it skips them silently)."""
    if importlib.util.find_spec("tree_sitter_sql") is not None:
        return 0
    count = 0
    for _root, dirs, files in os.walk(directory):
        dirs[:] = [d for d in dirs if d not in SKIP_PARTS]   # never walk node_modules, build output, venvs
        count += sum(1 for f in files if f.lower().endswith(".sql"))
    return count


# Files kept out of the code graph. Excluded at extraction, where graphify records the patterns and every later
# `update` re-applies them.
# - Documents (Markdown headings): `extract --code-only` skips them but `update` included them before graphify 0.9.101
#   and still can through graphify's hooks; documents belong to the knowledge base.
# - YAML: graphify 0.9.95+ graphs it as code, so every CI-workflow and config key becomes a node. The kit reads
#   configuration through its own config reader (configuration keys in the manifest and wiki).
DOC_EXCLUDES = graph_state.DOC_EXCLUDES


def steps_for(graphify: str, name: str, *, update: bool, label: bool, backend: str) -> tuple[list[list[str]], set[int]]:
    """The commands a target's build runs, in order, and the indexes of the optional ones (viewers and exports: the
    graph, report and names are already written when they run, so a failure there only warns)."""
    naming = [f"--backend={backend}"] if label else ["--no-label"]
    excludes = [arg for pattern in DOC_EXCLUDES for arg in ("--exclude", pattern)]
    extract = ([[graphify, "update", ".", "--force"]] if update else   # --force: accept fewer nodes (deleted code)
               [[graphify, "extract", ".", "--code-only", "--force", *excludes],
                [graphify, "cluster-only", ".", *naming]])               # `update` clusters by itself (no LLM)
    steps = [
        *extract,
        # graphify stores no signatures/docstrings/end lines: add them (+ routes, events, BRs, tests) to graph.json
        [sys.executable, str(ROOT / "tools" / "context" / "enrich_graph.py"), name],
        # "Community N" -> a name from the enriched nodes (feature + layers); --label keeps the LLM names
        [sys.executable, str(ROOT / "tools" / "context" / "community_names.py"), name,
         *(["--keep-labels"] if label else [])],
    ]
    first_optional = len(steps)
    steps += [
        # graph.html again, now with the names (cluster-only / update wrote it before they existed)
        [graphify, "export", "html", "--graph", "graphify-out/graph.json", "--labels", "graphify-out/.graphify_labels.json"],
        [graphify, "tree", "--graph", "graphify-out/graph.json", "--output", "graphify-out/GRAPH_TREE.html",
         "--label", f"{PROJECT}-{name}"],
        [graphify, "export", "callflow-html", "."],
        [graphify, "export", "wiki", "--graph", "graphify-out/graph.json", "--labels", "graphify-out/.graphify_labels.json"],
    ]
    return steps, set(range(first_optional, len(steps)))


def _retired_placeholders(previous, ids, changed):
    """A missing pathless AST placeholder needs evidence from every prior incident link."""
    missing = {n["id"] for n in previous["nodes"] if n["id"] not in ids
               and n.get("_origin") == "ast" and not n.get("source_file") and not n.get("source_location")
               and (not n.get("origin_file") or n["origin_file"].replace("\\", "/") in changed)}
    if not missing:
        return set()
    from graphify.build import edge_evidence

    def accounted_for(edge):
        # Graphify folds duplicate sites and reciprocal calls onto one link.
        # A reverse import flag records no source for the other direction.
        if edge.get("reverse_import"):
            return False
        for row in (edge, edge["reverse_call"]) if "reverse_call" in edge else (edge,):
            if not isinstance(row, dict) or not isinstance(row.get("also_seen", []), list):
                return False
            sites = edge_evidence(row)
            if len(sites) != 1 + len(row.get("also_seen", [])):
                return False  # the provider skips malformed evidence
            for site in sites:
                path = site.get("source_file")
                if not isinstance(path, str) or path.replace("\\", "/") not in changed:
                    return False
        return True

    explained = set()
    for edge in previous["links"]:
        for key in (edge["source"], edge["target"]):
            if key not in missing:
                continue
            if accounted_for(edge):
                explained.add(key)
            else:
                # One unknown or unchanged contributor vetoes retirement.
                missing.remove(key)
    return explained & missing


def _validate_clean(previous, current, old_files, new_files):
    """A fresh native extraction must explain each lost source or symbol.

    Graphify update can retain two separate dependency nodes after reversing an
    edit that formerly split one shared dependency. Preserve only provable merges.
    """
    if not current.get("nodes") or not new_files:
        raise ValueError("empty native extraction")
    if previous.get("hyperedges") or any(e.get("_origin") != "ast" for e in previous["links"]):
        raise ValueError("graph contains non-AST relationships")
    ids = {n["id"] for n in current["nodes"]}
    if len(ids) != len(current["nodes"]) or any(
            e["source"] not in ids or e["target"] not in ids for e in current["links"]):
        raise ValueError("duplicate identities or dangling relationships")
    # A clean graph with no dangling endpoints confirms the reference really
    # disappeared. A metadata-only change cannot explain a lost contributor.
    changed = {name for name, old in old_files.items() if name and old.get("ast_hash")
               and (name not in new_files or (new_files[name].get("ast_hash")
                    and old["ast_hash"] != new_files[name]["ast_hash"]))}
    retired = _retired_placeholders(previous, ids, changed)
    identities = {(n.get("label"), n.get("file_type"), n.get("_origin")) for n in current["nodes"]}
    for node in previous["nodes"]:
        if node.get("_origin") != "ast":
            if node.get("external") and not node.get("source_file") and not node.get("_origin"):
                continue  # Graphify regenerates external import stubs from the current links
            raise ValueError("graph contains non-AST nodes")
        if node["id"] in ids or node["id"] in retired:
            continue
        source = (node.get("source_file") or "").replace("\\", "/")
        if source in changed:
            continue
        if (node.get("label"), node.get("file_type"), "ast") not in identities:
            raise ValueError(f"unexplained symbol loss in unchanged source {source}")


def _clean_extract(cmd, directory, env, policy):
    """Recompute provider-only changes from source without merging a previous AST.

    Never override the native shrink guard. Preserve protected labels separately,
    reject semantic layers, and check provenance before publishing the new graph.
    """
    from graphify.export import backup_if_protected
    from common import load_json
    out = directory / "graphify-out"
    if (out / ".graphify_semantic_marker").exists():
        raise ValueError("semantic layer requires a reviewed rebuild")
    previous = load_json(out / "graph.json")
    if (previous.get("graph", {}).get("context_enrichment") or {}).get("tool") != "tools/context/enrich_graph.py":
        raise ValueError("cannot verify graph ownership")
    with tempfile.TemporaryDirectory(prefix="graph-extract-") as tmp:
        result = subprocess.run([*cmd, "--out", tmp], cwd=directory, env=env, capture_output=True,
                                text=True, encoding="utf-8", errors="replace")
        if result.returncode:
            return result
        stage = Path(tmp) / "graphify-out"
        if not (stage / ".graphify_root").exists() or Path((stage / ".graphify_root").read_text(
                encoding="utf-8").strip()).resolve() != directory.resolve():
            raise ValueError("wrong extraction root")
        old_files, new_files = graph_state.manifest(out), graph_state.manifest(stage)
        for name in old_files.keys() - new_files.keys():
            if not policy and (directory / name).exists():
                raise ValueError(f"file unexpectedly excluded: {name}")
        _validate_clean(previous, load_json(stage / "graph.json"), old_files, new_files)
        backup_if_protected(out)
        graph_state.publish_staged(out, stage, (".graphify_root", ".graphify_build.json", ".graphify_analysis.json",
                                                ".graphify_partition_cache.json", "manifest.json"))
        return result


def build(graphify: str, name: str, directory: Path, label: bool, backend: str, full: bool,
          *, phase="all", serial_native=False, reconcile=False, policy=False) -> bool:
    if not directory.is_dir():
        print(f"  FAIL  {name:<13} missing target {directory}. Check config/services.yaml")
        return False
    env = os.environ.copy()
    env["PYTHONIOENCODING"] = "utf-8"
    if serial_native:
        for key in ("GRAPHIFY_MAX_WORKERS", "OMP_NUM_THREADS", "OPENBLAS_NUM_THREADS", "MKL_NUM_THREADS"):
            env[key] = "1"
    print(f"  START {name} ({phase})", flush=True)
    if (directory / "graphify-out").is_symlink() or env.get("GRAPHIFY_OUT", "graphify-out") != "graphify-out":
        print(f"  FAIL {name} requires a checkout-local graphify-out directory")
        return False
    update = False
    backup = None
    if phase != "viewers":
        graph = _prior_graph(directory)
        try:
            protect_labels(directory, graph)
        except (OSError, ValueError, KeyError, TypeError, AttributeError) as exc:
            print(f"  FAIL {name}: {exc}. Back up the labels and migrate reviewed names to "
                  "config/communities.yaml before removing the old labels and retrying.")
            return False
        backup = graph_state.backup_candidate(directory / "graphify-out", graph)
        update = incremental(directory, full or label or reconcile, graph)
        del graph
    skipped_sql = sql_files_without_grammar(directory)
    if skipped_sql:
        print(f"  warn  {name:<13} {skipped_sql} .sql file(s) left out of the graph: tree-sitter-sql is not installed "
              "(graphifyy[sql] in tools/context/requirements.txt; `python scripts/setup_toolchain.py --check`)")
    steps, optional = steps_for(graphify, name, update=update, label=label, backend=backend)
    started = time.monotonic()
    for i, cmd in enumerate(steps):
        if phase == "extract" and cmd[1] not in ("extract", "cluster-only", "update"):
            continue
        if phase == "viewers" and i not in optional:
            continue
        if cmd[1:3] == ["export", "wiki"]:   # graphify adds articles but never removes them: start from empty
            shutil.rmtree(directory / "graphify-out" / "wiki", ignore_errors=True)
        if reconcile and cmd[1] == "extract":
            print(f"  {name}: validating clean provider extraction", flush=True)
            try:
                result = _clean_extract(cmd, directory, env, policy)
            except (OSError, ValueError, TypeError, KeyError, AttributeError) as exc:
                print(f"  FAIL {name}: {exc}", flush=True)
                return False
        else:
            result = subprocess.run(cmd, cwd=directory, env=env, capture_output=True, text=True, encoding="utf-8",
                                    errors="replace")
        if result.returncode != 0 and i in optional:
            print(f"  warn  {name:<13} {' '.join(cmd[1:3])} failed (graph and names are written)\n"
                  f"{result.stdout}{result.stderr}")
            continue
        if result.returncode != 0:
            print(f"  FAIL  {name:<13} {' '.join(cmd[1:3])}\n{result.stdout}{result.stderr}")
            return False
    graph_state.remember_backup(backup)
    output = directory / "graphify-out"
    if not all((output / f).is_file() for f in ("graph.json", "GRAPH_REPORT.md")):
        print(f"  FAIL {name} missing graph or report", flush=True)
        return False
    report = (output / "GRAPH_REPORT.md").read_text(encoding="utf-8")
    summary = next((line[2:] for line in report.splitlines() if line.startswith("- ") and "nodes" in line), "")
    print(f"  OK    {name:<13} {summary.replace(' · ', ', ')} "
          f"({'incremental' if update else 'full'}, {time.monotonic() - started:.2f}s)", flush=True)
    return True


def _windows_available_memory():
    """Available physical bytes, using Windows' built-in memory probe."""
    import ctypes

    class MemoryStatus(ctypes.Structure):
        _fields_ = [("length", ctypes.c_uint32), ("load", ctypes.c_uint32),
                    ("total_physical", ctypes.c_uint64), ("available_physical", ctypes.c_uint64),
                    ("remaining", ctypes.c_uint64 * 5)]

    status = MemoryStatus()
    status.length = ctypes.sizeof(status)
    probe = ctypes.WinDLL("kernel32", use_last_error=True).GlobalMemoryStatusEx
    probe.argtypes = [ctypes.POINTER(MemoryStatus)]
    probe.restype = ctypes.c_int
    if not probe(ctypes.byref(status)):
        raise ctypes.WinError(ctypes.get_last_error())
    return status.available_physical


def _available_memory():
    if sys.platform == "win32":
        return _windows_available_memory()
    try:
        import psutil
    except ImportError:
        return os.sysconf("SC_AVPHYS_PAGES") * os.sysconf("SC_PAGE_SIZE")
    return psutil.virtual_memory().available


def slots(requested: int) -> int:
    """Opt-in parallelism, subject to affinity and available memory.
    Fall back to serial extraction on hosts without a reliable memory estimate.
    """
    if requested <= 1:
        return 1
    try:
        cpu_count = os.cpu_count() or 1
        if hasattr(os, "sched_getaffinity"):
            cpu_count = min(cpu_count, len(os.sched_getaffinity(0)))
        cpu_quota = Path("/sys/fs/cgroup/cpu.max")
        if cpu_quota.is_file():
            quota, period = cpu_quota.read_text().split()
            if quota != "max":
                cpu_count = min(cpu_count, int(quota) // max(1, int(period)))
        if cpu_count <= 1:
            return 1
        available = _available_memory()
        limit, used = (Path("/sys/fs/cgroup") / name for name in ("memory.max", "memory.current"))
        if limit.is_file() and used.is_file() and limit.read_text().strip() != "max":
            available = min(available, int(limit.read_text()) - int(used.read_text()))
    except (AttributeError, ValueError, OSError) as exc:
        print(f"Graph worker resource check failed ({exc}). Using one worker.", file=sys.stderr)
        return 1
    return max(1, min(requested, cpu_count, available // (2 * 1024**3)))


def run_targets(selected, run, jobs):
    """Run overlapping targets in different passes to avoid concurrent graph writes."""
    if jobs == 1:
        return [name for name in selected if not run(name)]
    pending = {name: directory.resolve() for name, directory in selected.items()}
    failed = []
    with ThreadPoolExecutor(jobs) as pool:
        while pending:
            wave = {}
            for name, path in pending.items():
                if all(not path.is_relative_to(p) and not p.is_relative_to(path) for p in wave.values()):
                    wave[name] = path
            for name, ok in zip(wave, pool.map(run, wave)):
                del pending[name]
                if not ok:
                    failed.append(name)
    return failed


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("names", nargs="*", help="subset of targets (service names, 'common', 'overall')")
    parser.add_argument("--full", action="store_true", help="full extraction even where an incremental update would do")
    parser.add_argument("--label", action="store_true", help="name communities with an LLM backend (implies --full)")
    parser.add_argument("--backend", default="claude-cli", help="LLM backend for --label (default: claude-cli)")
    parser.add_argument("--viewers", action="store_true", help="only regenerate optional exports from existing graphs")
    parser.add_argument("--jobs", type=int, choices=range(1, 5),
                        help="concurrent disjoint graph targets (default 1, bounded by host resources)")
    parser.add_argument("--analysis-leaves", action="store_true", help=argparse.SUPPRESS)
    parser.add_argument("--sync-aggregate", action="store_true",
                        help="incrementally reconcile cross-service topology and reuse verified unchanged facts")
    parser.add_argument("--enrich-only", action="append", default=[], metavar="TARGET",
                        help="include this target in enrichment without extracting it again")
    parser.add_argument("--retain-archives", type=int, metavar="N",
                        help="keep the newest N verified kit backups per graph (default: do not prune)")
    args = parser.parse_args()
    if args.viewers and graph_state.pending():
        parser.error("aggregate deferred; run refresh.py --stale before exporting viewers")
    if args.analysis_leaves and (not (args.names or args.enrich_only) or args.sync_aggregate or args.viewers
            or args.label or args.full or "overall" in args.names + args.enrich_only
            or not graph_state.separate() or not graph_state.pending() or not refresh_in_progress()):
        parser.error("local graph updates require named leaves under an active incremental analysis")
    if args.retain_archives is not None and args.retain_archives < 0:
        parser.error("archive retention cannot be negative")
    if args.viewers and (args.sync_aggregate or args.enrich_only):
        parser.error("cannot refresh during a viewer export")
    if args.jobs is None:
        value = os.getenv("BROWNFIELD_GRAPH_JOBS", "1")
        if value not in ("1", "2", "3", "4"):
            parser.error("BROWNFIELD_GRAPH_JOBS must be an integer from 1 to 4")
        args.jobs = int(value)
    if args.viewers and (args.full or args.label):
        parser.error("--viewers uses current graphs and cannot rebuild or relabel them")

    with tempfile.TemporaryDirectory(prefix="graph-sync-") as scratch:
        return build_selected(args, Path(scratch))


def build_selected(args, scratch):
    available = targets()
    unknown = set(args.names + args.enrich_only) - set(available) - {"overall"}
    if unknown:
        raise SystemExit(f"unknown targets: {', '.join(sorted(unknown))}")
    requested = set(args.names) if args.names or args.sync_aggregate or args.enrich_only else set(available)
    extra = set(args.enrich_only) - requested
    prior = None
    fallback = False
    check = graph_state.freshness() if args.sync_aggregate else None
    if check:
        requested.update(set(check.get("native_changed", ())) & set(available))
        extra.difference_update(requested)
    force_native = bool(check and check.get("full"))
    local_only = getattr(args, "analysis_leaves", False)
    reconcile = (set(check["native_changed"]) | {"overall"}) if check and check.get("reconcile") else set()
    if check and check.get("pending"):
        reconcile.add("overall")
    if local_only:
        # Isolate modified leaves. The aggregate refresh and its reporting passes
        # are deferred until the next ordinary synchronization.
        reconcile.update(requested)
    promoted = None
    if (args.sync_aggregate and "overall" in available and check and check.get("pending")
            and not (args.full or args.label or requested or extra) and refresh_in_progress()):
        try:
            import topology_export
            promoted = topology_export.prepare(_graphify(), scratch, _validate_clean)
        except (OSError, ImportError, sqlite3.Error, ValueError, RuntimeError, TypeError, KeyError, AttributeError) as exc:
            # Incomplete local evidence is never a shared result. The ordinary
            # reconciler runs against the untouched previous graph.
            print(f"Aggregate: deferred export unavailable ({exc})", flush=True)
    if promoted:
        stage, changed, files = promoted
        topology_export.publish(stage, changed, files)
        graph_state.publish()
        print(f"Aggregate: verified local topology, {len(changed)} changed leaves, no extraction", flush=True)
    elif args.sync_aggregate and "overall" in available:
        fallback = not check or (check["state"] != "fresh" and not check.get("reuse")) or args.full or args.label
        if fallback:
            print("Aggregate: full refresh (" + ((check or {}).get("reason") or "full extraction requested") + ")",
                  flush=True)
        elif set(available) - requested - extra - {"overall"}:
            # Graphify still resolves imports/dependencies globally via its incremental
            # topology update. Only the old enrichment facts may cross this boundary.
            prior = scratch / "previous.json"
            shutil.copyfile(ROOT / "graphify-out/graph.json", prior)
            mode = "validated clean provider" if reconcile else "incremental"
            print(f"Aggregate: {mode} topology and unchanged symbol facts", flush=True)
        else:
            print("Aggregate: all targets selected for enrichment", flush=True)
        if requested or fallback or not extra:
            requested.add("overall")
        else:
            extra.add("overall")
    selected = {k: v for k, v in available.items() if k in requested}

    graphify = _graphify() if selected else None
    phase = "viewers" if args.viewers else "extract"
    jobs = 1 if args.label else slots(args.jobs)
    if args.jobs > 1:
        print(f"Graph worker limit: {jobs} ({args.jobs} requested)"
              + (" (serial labeling)" if args.label else " (CPU and memory limits)"), flush=True)

    def run(name):
        return build(graphify, name, selected[name], args.label, args.backend,
                     args.full or force_native or (fallback and name == "overall"), phase=phase,
                     serial_native=jobs > 1, reconcile=name in reconcile, policy=force_native)

    failed = run_targets(selected, run, jobs)
    if failed:
        print("FAILED: " + ", ".join(failed), flush=True)
        return 1
    ready = [name for name in available if name in selected or name in extra]
    if ready and not args.viewers:
        # Resolve changed symbols once for both leaf and repository mappings.
        for script in ("enrich_graph.py", "community_names.py"):
            cmd = [sys.executable, str(ROOT / "tools/context" / script), *ready]
            if prior and script == "enrich_graph.py":
                cmd.extend(["--previous-overall", str(prior)])
            if args.label and script == "community_names.py":
                cmd.append("--keep-labels")
            print(f"  {script} ({len(ready)} targets)", flush=True)
            if subprocess.call(cmd, cwd=ROOT):
                print(f"FAILED: {script}", flush=True)
                return 1
        if args.sync_aggregate or set(ready) == set(available):
            graph_state.publish()
    if (promoted or ready) and not args.viewers and args.retain_archives is not None:
        removed = sum(graph_state.retain(d / "graphify-out", args.retain_archives) for d in available.values())
        print(f"Removed {removed} verified graph archives", flush=True)
    print("\nall graphs built")
    return 0


if __name__ == "__main__":
    sys.exit(main())
