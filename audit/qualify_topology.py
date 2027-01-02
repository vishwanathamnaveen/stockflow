"""Replay the five private DolphinScheduler patches locally. No patch upload required.

From the kit checkout, in the graph environment:
    python audit/qualify_topology.py CHECKOUT PRIVATE_RESULTS_DIRECTORY

The optional --slice-graph PATH is a quick diagnostic on changed files and
their previous neighbors. Only the default run compares the entire checkout.
The application and its build scripts are never executed.
"""
from __future__ import annotations

import argparse
from collections import Counter
from contextlib import redirect_stdout, redirect_stderr
import json
import os
from pathlib import Path
import platform
import shutil
import subprocess
import sys
import tempfile
import time

BASE = "2422397970ed28d12c78e21eee9a3cf79df521bf"
STORIES = tuple(f"DS-{i}" for i in range(101, 106))


def git(root, *args, data=None):
    # Read the committed tree only, including when the input checkout has a kit installed.
    command = ["git", "-c", "protocol.allow=never", "-c", "protocol.file.allow=always",
               "-c", "core.autocrlf=false", "-c", "core.longpaths=true", "-c", "core.fsmonitor=false",
               "-c", "core.hooksPath=" + os.devnull, *args]
    result = subprocess.run(command, cwd=root, input=data, stdout=subprocess.PIPE,
                            stderr=subprocess.PIPE, timeout=240)
    if result.returncode:
        raise RuntimeError(f"git {args[0]} failed ({result.returncode})")
    return result.stdout


def slice_paths(graph, changed):
    nodes = {n["id"]: n.get("source_file") for n in graph["nodes"]}
    selected = set(changed)
    for edge in graph.get("links", graph.get("edges", [])):
        a, b = nodes.get(edge["source"]), nodes.get(edge["target"])
        if a in changed or b in changed:
            selected.update(p for p in (a, b) if p)
    return selected


def prepare(repo, root, patches, revision, slice_graph):
    git(root.parent, "clone", "--local", "--no-hardlinks", "--no-checkout", "--", repo, root)
    changed = {}
    for story, patch in patches.items():
        rows = git(root, "apply", "--numstat", "-z", patch).decode().strip("\0").split("\0")
        changed[story] = {row.split("\t", 2)[2] for row in rows}
    if slice_graph:
        names = slice_paths(json.loads(slice_graph.read_bytes()), set.union(*changed.values()))
        tracked = set(git(root, "ls-tree", "-r", "--name-only", "-z", revision).decode().split("\0"))
        # Exact names only. No shell or pattern expansion of paths from the graph.
        paths = sorted(names & tracked)
        git(root, "read-tree", revision)
        git(root, "checkout-index", "-z", "--stdin", data=b"".join(p.encode() + b"\0" for p in paths))
    else:
        git(root, "checkout", "--quiet", "--detach", revision)
    for story, patch in patches.items():
        try:
            git(root, "apply", "--check", patch)
        except RuntimeError as exc:
            raise RuntimeError(f"Patch preflight failed for {story}") from exc
    return changed


def facts(snapshot):
    def rows(items, columns):
        return Counter(tuple(item.get(k) for k in columns) for item in items)
    nodes = rows(snapshot["nodes"], ("id", "label", "source_file", "source_location"))
    links = rows(snapshot["edges"], ("source", "target", "relation", "source_file", "source_location"))
    if not nodes or not links or not snapshot["files"]:
        raise ValueError("Empty topology is insufficient qualification evidence")
    return dict(files=Counter(snapshot["files"].keys()), nodes=nodes, links=links)


def compare(reference, candidate):
    return {name: dict(expected=prior.total(), matched=(prior & candidate[name]).total(),
                       missing=(prior - candidate[name]).total(), extra=(candidate[name] - prior).total())
            for name, prior in reference.items()}


def measured(refresh, root, state, clean=False):
    start = time.perf_counter()
    # The report contains counts only. Provider progress can include private paths.
    with open(os.devnull, "w") as sink, redirect_stdout(sink), redirect_stderr(sink):
        result = refresh(root, state, clean=clean)
    seconds = round(time.perf_counter() - start, 3)
    metrics = result.get("metrics", {})
    stats = {k: v for k, v in metrics.items() if type(v) in (int, float, bool)}
    mode = metrics.get("mode")
    timing = dict(seconds=seconds, counts=stats)
    if mode in ("clean", "reuse", "scoped", "bootstrap", "rebuild", "resolve"):
        timing["mode"] = mode
    if "passes" in metrics:
        passes = metrics["passes"]
        stats["passes"] = len(passes)
        for name in ("parsed", "reused", "requested", "forced", "facts_reused", "failures_reused", "skipped", "failed", "extraction_s", "normalize_s"):
            if passes and not any(name in row for row in passes):
                continue
            counts = [row.get(name) for row in passes]
            stats[name] = round(sum(counts), 4) if all(type(v) in (int, float) for v in counts) else None
    return facts(result["snapshot"]), timing


def replay(repo, patches, work, refresh, *, revision=BASE, slice_graph=None):
    root, state = work / "app", work / "state"
    changed = prepare(repo, root, patches, revision, slice_graph)
    # A single immutable reference for the exact base commit also checks every reversal.
    reference, clean_stats = measured(refresh, root, work / "base-ref", True)
    base, bootstrap = measured(refresh, root, state)
    if reference != base:
        raise RuntimeError("Bootstrap differs from independent clean graph")
    del base
    saved = work / "initial"
    if len(patches) > 1:
        shutil.copytree(state, saved)
    rows = []
    for order, (story, patch) in enumerate(patches.items()):
        if order:
            shutil.rmtree(state)
            shutil.copytree(saved, state)
        for direction in ("forward", "reverse"):
            reverse = direction == "reverse"
            git(root, "apply", *(["--reverse"] if reverse else []), patch)
            if reverse:
                # Also check formerly untracked files that a plain Git diff would miss.
                git(root, "diff", "--quiet", "--", *sorted(changed[story]))
                if git(root, "ls-files", "--others", "--", *sorted(changed[story])):
                    raise RuntimeError(f"Untracked patch files remain after {story}")
            observed, timing = measured(refresh, root, state)
            if reverse:
                expected, oracle = reference, None
            else:
                with tempfile.TemporaryDirectory(dir=work) as fresh:
                    expected, oracle = measured(refresh, root, Path(fresh), True)
            rows.append(dict(story=story, direction=direction, changed=len(changed[story]),
                             incremental=timing, clean=oracle, comparison=compare(expected, observed),
                             match=expected == observed))
            print("TOPOLOGY_CASE " + json.dumps(rows[-1]), flush=True)
            del observed, expected
    return dict(platform=platform.system(), architecture=platform.machine(), revision=revision,
                scope="slice" if slice_graph else "full", base_reference=clean_stats,
                bootstrap=bootstrap, runs=rows, passed=all(row["match"] for row in rows))


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("checkout", type=Path)
    parser.add_argument("private_results", type=Path)
    parser.add_argument("--slice-graph", type=Path)
    parser.add_argument("--stories", choices=STORIES, nargs="+", default=STORIES)
    args = parser.parse_args()
    patches = {sid: (args.private_results / (sid + ".patch")).resolve(strict=True) for sid in args.stories}
    sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "kit/tools/context"))
    from topology import refresh
    with tempfile.TemporaryDirectory(prefix="bf-") as tmp:
        result = replay(args.checkout.resolve(strict=True), patches, Path(tmp).resolve(), refresh,
                        slice_graph=args.slice_graph)
    print("TOPOLOGY_REPLAY " + json.dumps(result), flush=True)
    return int(not result["passed"])


if __name__ == "__main__":
    sys.exit(main())
