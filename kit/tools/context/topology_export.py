"""Publish a verified, deferred analysis with the provider's normal graph and report formats.

No re-extraction or global symbol resolution. Graphify still owns deduplication,
clustering and report generation. Nothing in the staging area is a freshness receipt.
"""
from __future__ import annotations

import json
import os
from pathlib import Path
import subprocess

import graph_state
import topology
import topology_analysis as analysis
from common import ROOT, code_targets, load_json, refresh_in_progress, rel, service_dir, write_atomic


def _changes(base, current):
    # Only the pending leaf outputs may have changed. Configuration, the
    # previous aggregate, inventory outside the leaves, and roots must match.
    if ({k: v for k, v in base.items() if k != "leaves"} !=
            {k: v for k, v in current.items() if k != "leaves"} or
            base["leaves"].keys() != current["leaves"].keys() or
            any(base["leaves"][s][0] != row[0] for s, row in current["leaves"].items())):
        raise ValueError("aggregate base or registry changed")
    return sorted(s for s, row in current["leaves"].items() if base["leaves"][s] != row)


def _snapshot():
    if not refresh_in_progress() or not graph_state.pending() or analysis.freshness()["state"] != "fresh":
        raise ValueError("no verified pending generation")
    record = load_json(analysis.RECORD)
    snapshot = topology.store.load(analysis.STATE / topology.DB)
    if (not snapshot or snapshot["generation"] != record["generation"]
            or snapshot["meta"]["evidence"] != record["evidence"]):
        raise ValueError("local graph generation changed")
    meta, files = snapshot["meta"], snapshot["files"]
    if meta.get("hyperedges", True) or "empty_sources" not in meta:
        raise ValueError("incomplete provider export metadata")
    # Existing parser gaps are safe only if the same inputs were already
    # omitted at the start of deferral. Never bless a newly unparsed source.
    marker = load_json(graph_state.PENDING)
    if analysis.omitted(snapshot) != marker.get("omitted"):
        raise ValueError("provider coverage changed")
    changed = _changes(load_json(graph_state.RECEIPT), record["evidence"]["graph"])
    return snapshot, changed


def _manifest(stage, snapshot):
    from graphify.detect import save_manifest

    meta, files = snapshot["meta"], snapshot["files"]
    code = {name for name, info in files.items() if info["code"]} - set(meta["gaps"])
    # Keep provider resolution inputs, but do not stamp the kit's additional
    # ignore-policy files as code. They are covered by the topology inventory.
    policy = {name for name, info in files.items() if info["resolution"]
              and Path(name).name not in topology.POLICY and name != ".git/info/exclude"}
    def absolute(names):
        return [str(ROOT / name) for name in sorted(names)]
    save_manifest({"code": absolute(code), "resolution_inputs": absolute(policy)},
                  manifest_path=str(stage / "manifest.json"), root=ROOT, kind="both",
                  ast_empty=absolute(set(meta["empty_sources"]) & code))


def prepare(graphify, scratch, validate):
    """Assemble in isolation. Callers may use the ordinary path if staging fails."""
    from graphify.build import build
    from graphify.export import to_json
    from graphify.watch import _git_head
    from community_names import protect_labels

    out = ROOT / "graphify-out"
    if (out.resolve() != out or (out / ".graphify_semantic_marker").exists()
            or os.environ.get("GRAPHIFY_OUT", "graphify-out") != "graphify-out"):
        raise ValueError("protected or nonlocal graph output")
    snapshot, changed = _snapshot()
    previous = load_json(out / "graph.json")
    protect_labels(ROOT, previous)
    if (previous.get("graph", {}).get("context_enrichment") or {}).get("tool") != "tools/context/enrich_graph.py":
        raise ValueError("unverified prior aggregate")
    stage = scratch / "graphify-out"
    stage.mkdir()
    old_files = load_json(out / "manifest.json")
    if set(snapshot["meta"]["gaps"]) & set(old_files):
        raise ValueError("native aggregate previously included an omitted input")
    _manifest(stage, snapshot)
    new_files = load_json(stage / "manifest.json")
    if any((ROOT / n).exists() for n in old_files.keys() - new_files.keys()):
        raise ValueError("native input unexpectedly excluded")
    # Pass through the same public build/export boundary as graphify extract.
    # The database contains provider facts, never kit-enriched node payloads.
    graph = build([dict(nodes=snapshot.pop("nodes"), edges=snapshot.pop("edges"))], root=ROOT)
    target = stage / "graph.json"
    if not to_json(graph, {}, str(target), built_at_commit=_git_head(cwd=ROOT)):
        raise ValueError("provider refused the staged graph")
    del graph
    validate(previous, load_json(target), old_files, new_files)
    del previous
    result = subprocess.run([graphify, "cluster-only", ".", "--no-label", "--graph", str(target)],
                            cwd=ROOT, capture_output=True, text=True, encoding="utf-8", errors="replace")
    if result.returncode or not all((stage / name).is_file() for name in
                                   ("graph.json", ".graphify_analysis.json", "GRAPH_REPORT.md")):
        raise ValueError("provider did not complete the staged report")
    # The original checkout must still be the one represented by the staged files.
    owners = {rel(service_dir(s)): s for s in code_targets()}
    files = snapshot["files"]
    if (topology.inventory(ROOT, analysis.STATE, owners, files) != files
            or analysis.freshness()["state"] != "fresh"):
        raise ValueError("aggregate inputs moved during export")
    return stage, changed


def publish(stage):
    """Keep the pending marker until enrichment, naming and final receipt publication succeed."""
    from graphify.export import backup_if_protected

    out = ROOT / "graphify-out"
    backup = graph_state.backup_candidate(out, load_json(out / "graph.json"))
    backup_if_protected(out)
    for name in ("manifest.json", ".graphify_analysis.json", ".graphify_partition_cache.json",
                 ".graphify_labels.json", "GRAPH_REPORT.md", "graph.html", "graph.json"):
        path = stage / name
        if path.is_file():
            write_atomic(out / name, path.read_bytes())
    graph_state.remember_backup(backup)
