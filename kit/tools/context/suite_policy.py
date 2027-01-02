"""Select suites for development. A release always runs the complete registry."""
from __future__ import annotations

import re
from collections import defaultdict

from common import (CHANGES, GRAPHS, code_targets, inspection, load_json, load_yaml,
                    product_files, service_prefix)


def dependents(selected, graph, known):
    """Follow reverse calls and producer → topic → consumer edges to a fixed point."""
    if not isinstance(graph.get("edges"), list):
        return sorted(known)
    downstream = defaultdict(set)
    for edge in graph["edges"]:
        kind, source, target = edge.get("type"), edge.get("source"), edge.get("target")
        if kind in ("rest", "calls_api", "service_call"):
            downstream[target].add(source)
        elif kind in ("publishes", "consumes"):
            downstream[source].add(target)
    seen, pending = set(), list(selected)
    while pending:
        name = pending.pop()
        if name in seen:
            continue
        if name == "common" or not isinstance(name, str) or (name not in known and not name.startswith("topic:")):
            return sorted(known)
        seen.add(name)
        pending.extend(downstream[name] - seen)
    return sorted(seen & known)


@inspection()
def task_suites(task):
    """Union the original scope with observed edits. Never shrink scope on stale or partial evidence."""
    if not re.fullmatch(r"[\w.-]+", task) or task in (".", ".."):
        raise ValueError("unsafe task identifier")
    folder = CHANGES / task
    manifest = folder / "context-manifest.yaml"
    baseline = folder / "baseline.json"
    if any(path.resolve() != path or not path.is_file() for path in (manifest, baseline)):
        raise ValueError("task requires an unlinked manifest and baseline")
    prior, original = load_yaml(manifest), load_json(baseline)
    if prior["task"]["id"] != task or not isinstance(original["files"], dict):
        raise ValueError("task does not match manifest or original baseline")
    known = set(code_targets())
    scope = prior["services"]
    selected = set(scope["must_change"]) | set(scope["impacted"])
    selected.update(prior.get("tests", {}).get("construction_candidates", {}))
    if not selected or selected - known or scope["primary"] not in selected:
        raise ValueError("manifest scope is empty or contains unknown suites")
    graph = GRAPHS / "service-graph.json"
    if not graph.is_file() or graph.resolve() != graph:
        return sorted(known)
    previous, current = original["files"], product_files()
    prefixes = {name: service_prefix(name) for name in known}
    for path in previous.keys() | current.keys():
        if previous.get(path) == current.get(path):
            continue
        if path.startswith(("config/", "contracts/")):
            return sorted(known)
        owners = [name for name, prefix in prefixes.items() if path.startswith(prefix)]
        if not owners:
            return sorted(known)
        selected.add(max(owners, key=lambda name: len(prefixes[name])))
    return dependents(selected, load_json(graph), known)


def comparison(previous, current):
    """Advisory comparison with a full run in the same checkout. Never grant a pass from history."""
    key = ("checkout", "commit")
    if (not previous or not previous.get("unchanged") or not current.get("unchanged")
            or any(previous["revision"].get(k) != current["revision"].get(k) for k in key)):
        return {"baseline": "unavailable"}
    old = previous["suites"]
    failed = {name for name, row in current["suites"].items() if row["status"] != "passed"}
    return {
        "baseline": previous["revision"].get("inputs"),
        "regressed": sorted(k for k in failed if old.get(k, {}).get("status") == "passed"),
        "previously_failing": sorted(k for k in failed if old.get(k, {}).get("status") == "failed"),
        "unverified": sorted(k for k in failed if old.get(k, {}).get("status") not in ("passed", "failed")),
        "outside_selection_previously_failing": sorted(k for k in old.keys() - current["suites"].keys()
                                                       if old[k].get("status") == "failed"),
    }
