"""Provider-backed structural graph for opt-in analysis. No clustering or viewer writes.

The caller owns the refresh lock. Never treat this local index as release evidence.
"""
from __future__ import annotations

from collections import Counter
from contextlib import redirect_stdout
from contextvars import Context
from functools import cache
import hashlib
from importlib import metadata
import os
from pathlib import Path
import re
import sys
import tempfile
import time

from graph_state import DOC_EXCLUDES, POLICY
from retrieval import _stamp as source_stamp
import topology_store as store

DB = "topology.sqlite3"
FORMAT = 4


def _fingerprint(path):
    # Graphify can bind an edited reference to a file outside the old neighborhood.
    # A different identifier sequence forces global resolution even if a subset
    # extractor would emit no edges for the newly referenced name.
    data = path.read_bytes()
    words = re.findall(rb"[A-Za-z_\x80-\xff][A-Za-z_0-9\x80-\xff]*", data)
    return dict(digest=hashlib.sha256(data).hexdigest(),
                identifiers=hashlib.sha256(b"\0".join(words)).hexdigest())


class _Progress:
    """Count provider work when reported and forward output without buffering the run."""
    def __init__(self):
        self.stream = sys.stdout
        self.cache = None

    def write(self, line):
        if "AST cache:" in line:
            self.cache = re.search(r"AST cache: (\d+)/(\d+) files served .*?; (\d+) to extract", line)
        return self.stream.write(line)

    def flush(self):
        self.stream.flush()


def _provider():
    packages = {}
    for dist in metadata.distributions():
        # On PathDistribution this reads the directory name. Avoid opening
        # every unrelated METADATA file on each independent evidence check.
        name = (getattr(dist, "_normalized_name", None) or dist.metadata.get("Name") or "").lower().replace("_", "-")
        if name == "graphifyy" or name.startswith("tree-sitter"):
            packages[name] = dist.version
    return packages


def _relative(root, raw):
    path = root / raw
    if not path.is_relative_to(root) or path.resolve() != path or path.is_symlink():
        raise ValueError("non-local topology input")
    return path.relative_to(root).as_posix()


def inventory(root, cache, owners, previous):
    from graphify.detect import detect, is_resolution_input
    scan = detect(root, follow_symlinks=False, extra_excludes=list(DOC_EXCLUDES), cache_root=cache)
    paths = {_relative(root, p) for p in scan["files"]["code"]}
    policy = {_relative(root, p) for p in scan.get("resolution_inputs", ())}
    policy.update(p for p in paths if is_resolution_input(root / p))
    # Nested ignore files can change graph membership without touching any source.
    for directory, folders, names in os.walk(root):
        folders[:] = [f for f in folders if f not in {".git", "graphify-out"}
                      and Path(directory) / f != cache]
        for name in POLICY.intersection(names):
            policy.add(_relative(root, Path(directory) / name))
    if (root / ".git/info/exclude").is_file():
        policy.add(_relative(root, ".git/info/exclude"))
    files = {}
    for name in sorted(paths | policy):
        parts = name.split("/")
        owner = next((owners[prefix] for i in range(len(parts)-1, -1, -1)
                      if (prefix := "/".join(parts[:i])) in owners), "overall")
        path = root / name
        stamp = source_stamp(path)
        prior = previous.get(name)
        # Windows creation time is insufficient. The existing retrieval helper
        # returns None without an independent change indicator, forcing a read.
        if stamp and prior and stamp == prior.get("stamp"):
            facts = {k: prior[k] for k in ("digest", "identifiers")}
        else:
            facts = _fingerprint(path)
            if stamp and stamp != source_stamp(path):
                raise ValueError("source changed while reading topology facts")
        files[name] = dict(**facts, stamp=stamp, owner=owner, code=name in paths,
                           resolution=name in policy)
    return files


def _extract(root, cache, names, changed, stats, before=None):
    from graphify.build import build_from_json
    from graphify.extract import extract
    out = _Progress()
    start = time.monotonic()
    paths = [root / p for p in sorted(names)]
    context = {}
    if before:
        context = {n["id"]: n for n in before["nodes"] if n.get("source_file") not in names}
    context_edges = [e for e in before["edges"] if e["source"] in context and
                     e["target"] in context and e.get("source_file") not in names] if context else []
    with redirect_stdout(out):
        # A generation must not inherit Graphify's last pre-read source buffer
        # from another extraction in this process, especially after a reversal.
        raw = Context().run(extract, paths, root=root, cache_root=cache, parallel=False,
                      refresh_paths=[root / p for p in changed & names],
                      resolution_context_nodes=list(context.values()) or None,
                      resolution_context_edges=context_edges or None)
    if context:
        # build_from_json drops a link when either endpoint is absent. Restore
        # only endpoints used by this selection, with the original identities.
        endpoints = {e[k] for e in raw["edges"] for k in ("source", "target")}
        new_ids = {n["id"] for n in raw["nodes"]}
        raw["nodes"].extend(context[k] for k in sorted(endpoints - new_ids) if k in context)
    match = out.cache
    counts = dict(requested=len(paths), forced=len(changed & names), parsed=int(match[3]) if match else None,
                  reused=int(match[1]) if match else None)
    counts["extraction_s"] = round(time.monotonic() - start, 4)
    start = time.monotonic()
    graph = build_from_json(raw, root=root)
    nodes = []
    for key, row in graph.nodes(data=True):
        # Preserve provider resolver markers (including future grammars) rather
        # than encoding a list of language-specific fields in this kit.
        node = {k: v for k, v in row.items() if k.startswith("_") or k == "metadata"}
        node["id"] = key
        for k in ("label", "source_file", "source_location", "file_type", "kind", "signature",
                  "external", "_origin", "qualified_name"):
            if k in row:
                node[k] = row[k]
        if node.get("source_file"):
            node["source_file"] = node["source_file"].replace("\\", "/")
        nodes.append(node)
    edges = []
    for a, b, row in graph.edges(data=True):
        edge = dict(source=row.get("_src", a), target=row.get("_tgt", b), relation=row["relation"])
        edge.update({k: v for k, v in row.items()
                     if (k.startswith("_") and k not in ("_src", "_tgt")) or k == "metadata"})
        for k in ("source_file", "source_location", "confidence"):
            if k in row:
                edge[k] = row[k]
        if edge.get("source_file"):
            edge["source_file"] = edge["source_file"].replace("\\", "/")
        edges.append(edge)
    failed = {_relative(root, p) for p in raw.get("failed_sources", ())}
    skipped = {_relative(root, p) for p in raw.get("skipped_sources", ())}
    covered = {n.get("source_file") for n in nodes}
    gaps = (names - covered - skipped) | failed
    counts.update(normalize_s=round(time.monotonic() - start, 4), skipped=len(skipped),
                  gaps=len(gaps), failed=len(failed))
    stats["passes"].append(counts)
    return nodes, edges, gaps


def _scope(before, changed, names):
    # Start with prior reverse references. Resolve each caller in the presence
    # of its direct dependencies, including targets outside its own service.
    impacted = store.affected(before, changed) & names
    files = {n["id"]: n.get("source_file") for n in before["nodes"]}
    neighbors = {files[e["target"]] for e in before["edges"] if files[e["source"]] in impacted}
    return impacted, impacted | (neighbors & names)


def _membership_inputs(root, before, changed, names, stats):
    """Ask the installed provider which cached imports need to be parsed again.

    Keep the complete corpus in the resolution pass. Only the forced AST
    invalidations are narrowed. A provider without this capability must not
    silently reuse pre-bound imports.
    """
    try:
        from graphify.watch import _incremental_partners, _deleted_import_partners
        live = {name: root / name for name in names}
        corpus = list(live.values())
        targets = [live[name] for name in sorted(changed & names)]
        deleted = {(root / name).as_posix() for name in changed - names}

        @cache
        def identity(raw):
            if not raw:
                return None
            path = root / raw
            if not path.is_relative_to(root) or ".." in path.parts:
                raise ValueError("non-local provider identity")
            return path.as_posix()

        partners = _incremental_partners(targets, deleted, corpus, before, identity, root, set())
        # Follow importers of removed paths even after collision/shadow widening.
        if deleted:
            partners += _deleted_import_partners(targets + partners, deleted, corpus,
                                                 before["nodes"], before["edges"], identity, set())
        extra = {path.relative_to(root).as_posix() for path in partners}
        if not extra <= names:
            raise ValueError("provider selected a path outside the live inventory")
        stats["import_partners"] = len(extra)
        return (changed & names) | extra
    except (AttributeError, ImportError, KeyError, OSError, TypeError, ValueError) as exc:
        stats["partner_fallback"] = type(exc).__name__
        return names


def _merge(before, part, impacted, selected):
    """Only reuse a boundary whose definitions and external bindings are stable."""
    nodes, edges, gaps = part
    if gaps or set(before["meta"]["gaps"]) & selected:
        return None
    prior = {n["id"]: n for n in before["nodes"]}
    seen = {n["id"]: n for n in nodes}
    def signatures(rows):
        return {key: tuple(n.get(k) for k in ("label", "source_file", "signature", "kind", "qualified_name"))
                for key, n in rows.items() if n.get("source_file") in selected}
    if signatures(prior) != signatures(seen):
        return None  # New definitions can resolve previously missing or ambiguous calls anywhere.
    ids = {k for k, n in prior.items() if n.get("source_file") in impacted}
    if not ids or any(k not in prior for k in seen):
        return None
    def touched(rows):
        return [e for e in rows if e["source"] in ids or e.get("source_file") in impacted]
    old, fresh = touched(before["edges"]), touched(edges)
    # Changed cross-file bindings, imports or ambiguous stubs require provider-wide
    # resolution. Only edges entirely internal to the same file can change here.
    def boundary(links):
        return Counter((e["source"], e["target"], e["relation"]) for e in links
                       if not prior[e["source"]].get("source_file")
                       or prior[e["source"]].get("source_file") != prior[e["target"]].get("source_file")
                       or e["relation"] != "calls")
    if boundary(old) != boundary(fresh):
        return None
    retained = [e for e in before["edges"]
                if e["source"] not in ids and e.get("source_file") not in impacted]
    return ([seen[k] if k in ids else n for k, n in prior.items()],
            retained + fresh, set(before["meta"]["gaps"]))


def refresh(root: Path, state_dir: Path, *, clean=False, owners=None, evidence=None, verify=None):
    """Calculate and atomically publish one analysis generation, or an uncached test reference."""
    if clean:
        with tempfile.TemporaryDirectory(prefix="bf-ref-") as scratch:
            return _run(root.resolve(), Path(scratch).resolve(), True, owners or {}, {}, None)
    return _run(root.resolve(), state_dir.absolute(), False, owners or {}, evidence or {}, verify)


def _run(root, state, clean, owners, evidence, verify):
    started = time.monotonic()
    if state.resolve() != state or state.is_symlink() or (state / "graphify-out").is_symlink():
        raise ValueError("linked topology state")
    state.mkdir(parents=True, exist_ok=True)
    path = state / DB
    prev = None if clean else store.load(path)
    load_s = time.monotonic() - started
    if not clean and prev is None and path.exists():
        store.quarantine(path)
    config = dict(format=FORMAT, root=root.as_posix(), provider=_provider(), excludes=list(DOC_EXCLUDES))
    previous = prev["files"] if prev else {}
    files = inventory(root, state, owners, previous)
    names = {k for k, v in files.items() if v["code"]}
    changed = store.changes(previous, files)
    membership = files.keys() != previous.keys()
    reset = (not prev or prev["meta"].get("config") != config or
             any(files.get(k, {}).get("resolution") or previous.get(k, {}).get("resolution")
                 for k in changed))
    stats = dict(files=len(names), changed=len(changed), passes=[], load_s=round(load_s, 4),
                 scan_s=round(time.monotonic()-started, 4))
    def finish(snapshot):
        stats.update(seconds=round(time.monotonic()-started, 4), nodes=len(snapshot["nodes"]),
                     edges=len(snapshot["edges"]), gaps=len(snapshot["meta"]["gaps"]))
        return {"snapshot": snapshot, "metrics": stats}
    result = None
    attempted = False
    if not reset and not membership:
        if not changed:
            stats["mode"] = "reuse"
            if prev["meta"].get("evidence") == evidence:
                if verify is not None and not verify():
                    raise ValueError("source generation moved before topology reuse")
                return finish(prev)
            result = prev["nodes"], prev["edges"], prev["meta"]["gaps"]
        elif changed <= names and all(previous[p]["identifiers"] == files[p]["identifiers"] for p in changed):
            impacted, selected = _scope(prev, changed, names)
            stats.update(impacted=len(impacted), selected=len(selected))
            if selected < names:
                attempted = True
                part = _extract(root, state, selected, changed, stats, prev)
                result = _merge(prev, part, impacted, selected)
                if result:
                    stats["mode"] = "scoped"
    if result is None:
        stats["mode"] = "clean" if clean else "bootstrap" if not prev else "rebuild" if reset else "resolve"
        if reset:
            force = names
        elif membership:
            start = time.monotonic()
            force = _membership_inputs(root, prev, changed, names, stats)
            stats["partner_s"] = round(time.monotonic() - start, 4)
            stats["membership"] = True
        else:
            force = set() if attempted else changed
        result = _extract(root, state, names, force, stats)
    nodes, edges, gaps = result
    snapshot = dict(files=files, nodes=nodes, edges=edges,
                    meta=dict(config=config, evidence=evidence, gaps=sorted(gaps)))
    if not clean:
        if prev and changed:
            # Include callers of deleted symbols as well as new or newly bound callers.
            impacted = store.affected(prev, changed) | store.affected(snapshot, changed)
            stats["affected_targets"] = sorted({registry[p]["owner"] for p in impacted
                                                for registry in (previous, files) if p in registry})
        def stable():
            return inventory(root, state, owners, files) == files and (verify is None or verify())
        start = time.monotonic()
        snapshot["generation"] = store.publish(path, snapshot, expected=prev and prev["generation"],
                                               verify=stable, previous=prev)
        stats["publish_s"] = round(time.monotonic() - start, 4)
    return finish(snapshot)
