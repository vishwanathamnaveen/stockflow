"""Provider-backed structural graph for opt-in analysis. No clustering or viewer writes.

The caller owns the refresh lock. Never treat this local index as release evidence.
"""
from __future__ import annotations

from collections import Counter
from contextlib import redirect_stdout
from contextvars import Context
from functools import cache
from importlib import metadata
import os
from pathlib import Path
import re
import sys
import tempfile
import time

from graph_state import DOC_EXCLUDES, POLICY, digest
from common import write_atomic
import topology_references as refs
from retrieval import _stamp as source_stamp
import topology_store as store
import topology_cache
import topology_ownership as ownership

DB = "topology.sqlite3"
# Older generations can contain links resolved against an incomplete namespace.
FORMAT = 8
# Bound the amount of neighborhood data decoded before using wider evidence.
_REGION_LIMIT = 128
_MAX_EXPANSIONS = 4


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
            facts = {"digest": prior["digest"]}
        else:
            facts = {"digest": digest(path)}
            if stamp and stamp != source_stamp(path):
                raise ValueError("source changed while reading topology facts")
        files[name] = dict(**facts, stamp=stamp, owner=owner, code=name in paths,
                           resolution=name in policy)
    return files


def _provider_identities(root):
    """Use the same absolute checkout anchor for fresh and retained resolver inputs."""
    @cache
    def identity(raw):
        if not raw:
            return None
        path = root / raw
        if not path.is_relative_to(root) or ".." in path.parts:
            raise ValueError("non-local provider identity")
        return path.as_posix()
    return identity


def _restore_endpoints(raw, context, index, names, before, cache, files):
    """An endpoint that looks unique in a partial graph may have other claimants."""
    from graphify.build import _is_external_stub, _normalize_id
    fresh = {n["id"] for n in raw["nodes"]}
    needed = {e[k] for e in raw["edges"] for k in ("source", "target")} - fresh
    keys = {_normalize_id(key) for key in needed if key not in context or _is_external_stub(context[key])}
    borrowed = {key for key in needed if key in context}
    if keys:
        if index is None:
            candidates = context.values()
        else:
            # Look up only unresolved names. Unchanged candidate definitions
            # supply evidence, never additional provider parse requests.
            paths = index.alias_paths(keys) - names
            if files is not None:
                paths.intersection_update(files)
            extra = paths - before["region_paths"] if "region_paths" in before else set()
            if extra:
                view = store.region(cache / DB, extra, expected=index.generation)
                context.update((n["id"], n) for n in view["nodes"] if n.get("source_file") in extra)
            candidates = (n for n in context.values() if n.get("source_file") in paths)
        borrowed.update(n["id"] for n in candidates if n["id"] not in fresh and keys & refs.aliases(n))
    raw["nodes"].extend(dict(context[key]) for key in sorted(borrowed))
    return borrowed


def _extract(root, cache, names, changed, stats, before=None, *, files=None, config=None, capture=None, index=None):
    from graphify.build import build_from_json
    from graphify.extract import extract
    out = _Progress()
    start = time.monotonic()
    paths = [root / p for p in sorted(names)]
    reuse = None
    if files is not None:
        extract, reuse = topology_cache.wrap(
            extract, root, cache, files, config, changed & names,
            observe=capture.observe if capture is not None else None)
    context = {}
    if before:
        context = {n["id"]: n for n in before["nodes"] if n.get("source_file") not in names
                   and (not n.get("source_file") or files is None or n["source_file"] in files)}
    # Path proximity is resolved before Graphify relativizes the fresh rows.
    # Give the resolver anchored copies only. The stored rows and any endpoints
    # restored below must retain their checkout-relative paths and identities.
    identity = _provider_identities(root)

    def anchored(row):
        return dict(row, source_file=identity(row["source_file"])) if row.get("source_file") else row

    context_edges = [anchored(e) for e in before["edges"] if e["source"] in context and
                     e["target"] in context and e.get("source_file") not in names] if context else []
    with redirect_stdout(out):
        # A generation must not inherit Graphify's last pre-read source buffer
        # from another extraction in this process, especially after a reversal.
        raw = Context().run(extract, paths, root=root, cache_root=cache, parallel=False,
                      refresh_paths=[root / p for p in changed & names],
                      resolution_context_nodes=[anchored(n) for n in context.values() if not n.get("external")] or None,
                      resolution_context_edges=context_edges or None)
    if capture is not None:
        capture.finish(raw, root)
    borrowed = _restore_endpoints(raw, context, index, names, before, cache, files) if before else set()
    match = out.cache
    counts = dict(requested=len(paths), forced=len(changed & names), parsed=int(match[3]) if match else None,
                  reused=int(match[1]) if match else None)
    topology_cache.adjust(counts, reuse)
    counts["extraction_s"] = round(time.monotonic() - start, 4)
    start = time.monotonic()
    graph = build_from_json(raw, root=root)
    # Preserve the complete provider payload for resolution and aggregate
    # exports. Only the internal edge direction markers are consumed here.
    nodes = [dict(row, id=key) for key, row in graph.nodes(data=True)
             if key not in borrowed or graph.degree(key)]
    edges = []
    for a, b, row in graph.edges(data=True):
        edge = dict(row)
        edge["source"] = edge.pop("_src", a)
        edge["target"] = edge.pop("_tgt", b)
        edges.append(edge)
    for rows in (nodes, edges):
        for row in rows:
            if row.get("source_file"):
                row["source_file"] = row["source_file"].replace("\\", "/")
    failed = {_relative(root, p) for p in raw.get("failed_sources", ())}
    skipped = {_relative(root, p) for p in raw.get("skipped_sources", ())}
    covered = {n.get("source_file") for n in nodes}
    gaps = (names - covered - skipped) | failed
    counts.update(normalize_s=round(time.monotonic() - start, 4), skipped=len(skipped),
                  empty_sources=sorted(skipped), hyperedges=len(raw.get("hyperedges") or []),
                  gaps=len(gaps), failed=len(failed))
    stats["passes"].append(counts)
    return nodes, edges, gaps


def _membership_inputs(root, before, changed, names, stats):
    """Ask the installed provider which cached imports need to be parsed again.

    Keep the full path inventory available to the provider. Missing hooks
    require a conservative reparse to avoid pre-bound imports.
    """
    try:
        from graphify.watch import _incremental_partners, _deleted_import_partners
        live = {name: root / name for name in names}
        corpus = list(live.values())
        targets = [live[name] for name in sorted(changed & names)]
        deleted = {(root / name).as_posix() for name in changed - names}

        identity = _provider_identities(root)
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


def _definitions(nodes, paths):
    # A changed comment, a new local variable and shifted line numbers do
    # not by themselves create a new binding for a caller in another file.
    return {(n["id"], n.get("label"), n.get("source_file"),
             store._json([n.get(k) for k in ("signature", "kind", "qualified_name", "_callable", "metadata")])): n
            for n in nodes if n.get("source_file") in paths}


def _boundary(nodes, edges, paths):
    owners = {n["id"]: n.get("source_file") for n in nodes}
    return Counter((e["source"], e["target"], e["relation"]) for e in edges
                   if (owners.get(e["source"]) in paths or e.get("source_file") in paths)
                   and (owners.get(e["source"]) != owners.get(e["target"]) or e["relation"] != "calls"))


def _importers(graph, changed):
    # Exports can change without altering either endpoint of an import.
    owners = {n["id"]: n.get("source_file") for n in graph["nodes"]}
    return {e.get("source_file") or owners.get(e["source"]) for e in graph["edges"]
            if e["relation"] in {"imports", "imports_from", "re_exports"}
            and owners.get(e["target"]) in changed} - {None, ""} - changed


def _reexports(edges, changed):
    # An alias can change with identical module endpoints and definition IDs.
    return {e["source_file"] for e in edges if e.get("source_file") in changed
            and e["relation"] == "re_exports"}


def _delta(root, state, old, idx, names, changed, stats, extract, invalidate, full, captured):
    """Return file-owned replacements. Widen on binding changes, never on text alone."""
    path = state / DB
    expected = old["generation"]
    membership = changed - {name for name in changed if name in old["files"] and name in names}
    if not changed:
        return set(), ([], [], set())
    if changed >= names:
        return None

    # Try the small path with only incident endpoints. If the source
    # mentions a new outside definition the resolver needs wider context.
    part = None
    if not membership:
        # Include every candidate, even a name previously seen only in a
        # comment. A token-set diff alone misses new calls to such names.
        mentions = set()
        for p in changed:
            mentions.update(refs.tokens((root / p).read_bytes()))
        context = changed | (idx.definers(mentions) & names)
        if len(context) <= _REGION_LIMIT:
            region = store.region(path, context, expected=expected)
            imports = _importers(region, changed) & names
            active = changed | imports
            if imports:
                context |= imports | (idx.definers(idx.words(imports)) & names)
                if len(context) <= _REGION_LIMIT:
                    region = store.region(path, context, expected=expected)
            if len(context) <= _REGION_LIMIT and not _reexports(region["edges"], active):
                old_defs = _definitions(region["nodes"], active)
                part = extract(active, changed, dict(region, region_paths=context))
                nodes, edges, gaps = part
                if (not gaps and not set(old["meta"]["gaps"]) & active
                        and not captured.terms(ownership.STUB, active)
                        and not idx.claims(ownership.STUB, paths=active)
                        and not any(not n.get("source_file") and not n.get("external") for n in nodes)
                        and not _reexports(edges, active)
                        and old_defs.keys() == _definitions(nodes, active).keys()
                        and _boundary(region["nodes"], region["edges"], active) ==
                            _boundary(nodes, edges, active)):
                    stats["context_nodes"] = len(region["nodes"])
                    return active, part

    # Reuse the previous graph as read-only provider context. Explicitly
    # exclude removed sources and let the provider supply collision partners.
    before = full()
    stats["context_nodes"] = len(before["nodes"])
    start = time.monotonic()
    forced = _membership_inputs(root, before, changed, names, stats)
    invalidate.update(forced)
    stats["partner_s"] = round(time.monotonic() - start, 4)
    stats["membership"] = bool(membership)
    if "partner_fallback" in stats:
        return None
    # Revisit unchanged importers with the fresh module in the same batch.
    # Their ordinary parses remain reusable unless binding evidence moved.
    selected = changed | forced
    importers = _importers(before, changed) & names
    if membership:
        # The provider qualifies file labels on basename collisions.
        stems = {Path(p).name.casefold() for p in membership}
        selected.update(p for p in names if Path(p).name.casefold() in stems)
    owners = {n["id"]: n.get("source_file") for n in before["nodes"]}
    # Recover identities from the provider's per-file phase. A preflight
    # pass warms only changed sources. It never publishes its partial graph.
    probe = forced & names
    if not probe:
        captured.begin()
        part = ([], [], set())
    elif captured.rows.keys() != probe or not part:
        part = extract(probe, forced)
    needs_owners = bool(idx.claims(ownership.STUB, paths=selected)
                        or captured.terms(ownership.STUB, selected))
    if not needs_owners:
        needs_owners = any((edge.get("source_file") in selected and
                            (not owners[edge["target"]] or owners[edge["source"]] != edge.get("source_file")))
                           for edge in before["edges"])
    if needs_owners:
        probe_nodes, probe_edges, gaps = part
        captured.complete(probe)
        if gaps:
            raise ValueError("incomplete ownership inputs")
        left = _definitions(before["nodes"], changed)
        right = _definitions(probe_nodes, changed)
        prior = {key[:3]: node for key, node in left.items()}
        current = {key[:3]: node for key, node in right.items()}
        symbols = refs.symbols([prior[k] for k in prior.keys() - current.keys()] +
                               [current[k] for k in current.keys() - prior.keys()])
        symbols.update(refs.path_symbols(membership))
        # A direct alias may change while its declaration stays put.
        # Compare per source so an unrelated addition cannot mask it.
        shifted = {k[2] for k in prior.keys() ^ current.keys()}
        stable_exports = (changed & names) - shifted
        if stable_exports:
            selected |= _importers(before, stable_exports) & names
        moved = {key[0] for key in prior.keys() - current.keys()}
        for e in before["edges"]:
            if e["target"] in moved:
                selected.add(owners[e["source"]] or e.get("source_file"))
        selected.discard(None)
        exports = _reexports(before["edges"], changed) | _reexports(probe_edges, changed)
        if exports:
            selected |= store.affected(before, exports) & names
        support, candidates = ownership.plan(root, idx, captured, changed, selected, names, before, owners, symbols)
        active = selected & names
        batch = active | support
        if batch >= names:
            stats["scope_fallback"] = "ownership spans live inventory"
            return None
        if not active:
            captured.begin()
            return selected, ([], [], set())
        # Replaced stubs cannot serve as context for their own removal.
        owned = idx.claims(ownership.CONTRIBUTOR, paths=selected)
        prior_claims = idx.claims(ownership.CONTRIBUTOR, terms=owned)
        retired = {k for k in owned if prior_claims[k] <= selected}
        view = dict(before, nodes=[n for n in before["nodes"] if n["id"] not in retired])
        nodes, edges, gaps = extract(batch, forced, view)
        captured.complete(batch)
        ownership.qualify_labels(before, nodes, batch, names)
        selected -= candidates - ownership.bound_callers(candidates, changed, before, nodes, edges, symbols)
        active = selected & names
        stats["support_files"] = len(batch - active)
        # The provider projects mutual relationships onto a single pair.
        # A newly visible reverse leg owned by a read-only dependency
        # cannot be committed as an edit to the original caller alone.
        prior_pairs = {(e["source"], e["target"]) for e in before["edges"]
                       if e.get("source_file") in selected}
        if any((e["target"], e["source"]) in prior_pairs
               and e.get("source_file") not in selected for e in edges):
            raise ValueError("reciprocal edge changed ownership")
        if gaps & active:
            raise ValueError("incomplete ownership inputs")
        stats["ownership_scoped"] = True
        return selected, (nodes, edges, gaps & active)

    selected |= importers
    for _ in range(_MAX_EXPANSIONS):
        active = selected & names
        if len(active) >= len(names):
            stats["wide_scope"] = True
            return None
        nodes, edges, gaps = extract(active, forced, before) if active else ([], [], set())
        if gaps or any(not n.get("source_file") and not n.get("external") for n in nodes):
            stats["scope_fallback"] = "incomplete provider ownership"
            return None
        left = _definitions(before["nodes"], selected)
        right = _definitions(nodes, selected)
        removed, added = left.keys() - right.keys(), right.keys() - left.keys()
        symbols = refs.symbols([left[k] for k in removed] + [right[k] for k in added])
        symbols.update(refs.path_symbols(membership))
        # Previously unresolved/ambiguous uses have no reliable reverse edge.
        required = idx.users(symbols) | idx.definers(symbols)
        prior = {left[k]["id"] for k in removed}
        touched = {n["id"] for n in nodes if n.get("source_file") in selected}
        for e in before["edges"]:
            if e["target"] in prior:
                required.add(owners[e["source"]] or e.get("source_file"))
        # The provider projects reciprocal edges onto a single pair. If the
        # retained leg disappears, the opposite direction may become visible.
        old_links = _boundary(before["nodes"], before["edges"], selected)
        new_links = _boundary(nodes, edges, selected)
        lost = old_links - new_links
        for _, target, _ in lost:
            required.add(owners.get(target))

        # Re-exporting a different definition can change a caller two or more
        # hops away even though the exporting file declares the same names.
        # Follow the actual incoming links and candidate uses of the module.
        changed_sources = {owners.get(source) for source, _, relation in
                           (lost + (new_links - old_links)) if relation != "calls"}
        changed_sources.update(_reexports(before["edges"], changed))
        changed_sources.update(_reexports(edges, changed))
        changed_sources.discard(None)
        if changed_sources:
            reroute = store.affected(before, changed_sources) | idx.users(refs.path_symbols(changed_sources))
            required |= reroute
            forced.update((reroute & names) - selected)
            invalidate.update(forced)

        # Also handle a new reciprocal edge against a retained incoming one.
        incoming = {(e["target"], e["source"]) for e in before["edges"]
                    if e["target"] in touched and owners[e["source"]] not in selected}
        for edge in edges:
            if (edge["source"], edge["target"]) in incoming:
                required.add(owners.get(edge["target"]))
        more = (required & names) - selected
        if not more:
            stats["binding_changes"] = len(removed) + len(added)
            return selected, (nodes, edges, gaps)
        selected |= more
    stats["wide_scope"] = True
    return None


def _previous(path):
    # Validate the compact receipt and on-disk bytes before trusting indexed
    # reads. No graph deserialization on an ordinary file-local edit.
    try:
        proof = store._local(path.with_suffix(".sha256"))
        if path.is_file() and digest(path) == proof.read_text(encoding="ascii"):
            prior = store.summary(path)
            if prior:
                return prior
    except (OSError, ValueError):
        pass
    return store.load(path)


def refresh(root: Path, state_dir: Path, *, clean=False, owners=None, evidence=None, verify=None,
            materialize=True):
    """The installed refresh consumes counts. Comparisons also read the complete graph."""
    if clean:
        with tempfile.TemporaryDirectory(prefix="bf-ref-") as scratch:
            return _run(root.resolve(), Path(scratch).resolve(), True, owners or {}, {}, None, True)
    return _run(root.resolve(), state_dir.absolute(), False, owners or {}, evidence or {}, verify, materialize)


def _run(root, state, clean, owners, evidence, verify, materialize):
    started = time.monotonic()
    if state.resolve() != state or state.is_symlink() or (state / "graphify-out").is_symlink():
        raise ValueError("linked topology state")
    state.mkdir(parents=True, exist_ok=True)
    path = state / DB
    prev = None if clean else _previous(path)
    load_s = time.monotonic() - started
    if not clean and prev is None and path.exists():
        store.quarantine(path)
    config = dict(format=FORMAT, root=root.as_posix(), provider=_provider(), excludes=list(DOC_EXCLUDES))
    previous = prev["files"] if prev else {}
    files = inventory(root, state, owners, previous)
    names = {k for k, v in files.items() if v["code"]}
    changed = store.changes(previous, files)
    reset = (not prev or prev["meta"].get("config") != config or
             any(files.get(k, {}).get("resolution") or previous.get(k, {}).get("resolution")
                 for k in changed))
    stats = dict(files=len(names), changed=len(changed), passes=[], load_s=round(load_s, 4),
                 scan_s=round(time.monotonic()-started, 4))

    def finish(snapshot):
        stats.update(seconds=round(time.monotonic()-started, 4), gaps=len(snapshot["meta"]["gaps"]),
                     nodes=snapshot.get("node_count", len(snapshot.get("nodes", ()))),
                     edges=snapshot.get("edge_count", len(snapshot.get("edges", ()))))
        if materialize and "nodes" not in snapshot:
            current = store.load(path)
            if not current or current["generation"] != snapshot["generation"]:
                raise ValueError("topology generation changed")
            snapshot = current
        return {"snapshot": snapshot, "metrics": stats}

    def stable():
        return inventory(root, state, owners, files) == files and (verify is None or verify())

    refreshed = set()
    captured = ownership.Capture()
    contributors = None
    # Preserve the provider's distinction between a successful empty parse
    # and a missing source. An omitted relationship kind cannot be exported.
    empty = set() if reset else set(prev["meta"].get("empty_sources", ())) & names
    hyperedges = False if reset else prev["meta"].get("hyperedges", False)

    def extract(selected, forced, before=None):
        nonlocal hyperedges
        captured.begin()
        result = _extract(root, state, selected, forced - refreshed, stats, before,
                          files=None if clean else files, config=config, capture=None if clean else captured, index=idx)
        if stats["passes"]:
            latest = stats["passes"][-1]
            empty.difference_update(selected)
            empty.update(latest.pop("empty_sources", ()))
            hyperedges = (hyperedges and selected != names) or bool(latest.get("hyperedges"))
        refreshed.update(selected & forced)
        return result

    if not reset and not changed and prev["meta"].get("evidence") == evidence:
        if verify is not None and not verify():
            raise ValueError("source generation moved before topology reuse")
        stats["mode"] = "reuse"
        return finish(prev)

    expected = prev and prev["generation"]
    idx = None if reset else refs.load(state, expected)
    context = None

    def full():
        nonlocal context
        if context is None:
            context = prev if "nodes" in prev else store.load(path)
            if not context or context["generation"] != expected:
                raise ValueError("topology generation changed")
        return context

    patch = None
    invalidate = set(changed)
    if idx:
        try:
            patch = _delta(root, state, prev, idx, names, changed, stats, extract, invalidate, full, captured)
            if patch and patch[0]:
                selected = patch[0]
                if not (selected & names) <= captured.rows.keys():
                    raise ValueError("incomplete pre-merge ownership capture")
                _, contributors = ownership.overlay(idx, captured, selected, ownership.CONTRIBUTOR)
        except ValueError as exc:
            patch = None
            invalidate = names
            stats["scope_fallback"] = str(exc)
    elif not reset:
        stats["scope_fallback"] = "missing or stale reference index"
    if patch:
        selected, (nodes, edges, gaps) = patch
        gaps = (set(prev["meta"]["gaps"]) - selected) | gaps
        stats.update(mode="scoped" if selected else "reuse", selected=len(selected))
    else:
        stats["mode"] = "clean" if clean else "bootstrap" if not prev else "rebuild" if reset else "resolve"
        nodes, edges, gaps = extract(names, names if reset or not idx or "partner_fallback" in stats else invalidate)
    snapshot = dict(files=files, nodes=nodes, edges=edges,
                    meta=dict(config=config, evidence=evidence, gaps=sorted(gaps),
                              empty_sources=sorted(empty), hyperedges=hyperedges))
    if clean:
        return finish(snapshot)
    impacted = set()
    roots = selected if patch else changed
    if prev and changed:
        if not reset:
            impacted = store.reverse(path, roots, expected=expected)
        else:
            impacted = store.affected(full(), changed)
    start = time.monotonic()
    if patch:
        try:
            published = store.patch(path, snapshot, selected, expected=expected, verify=stable,
                                    ownership=contributors)
        except ValueError as exc:
            if "inputs changed" in str(exc) or "generation changed" in str(exc):
                raise
            stats.update(mode="resolve", scope_fallback=str(exc))
            patch = None
            nodes, edges, gaps = extract(names, invalidate)
            start = time.monotonic()
            snapshot.update(nodes=nodes, edges=edges)
            snapshot["meta"].update(gaps=sorted(gaps), empty_sources=sorted(empty), hyperedges=hyperedges)
    if not patch:
        snapshot["generation"] = store.publish(path, snapshot, expected=expected, verify=stable,
                                               previous=context or prev)
        published = snapshot
    write_atomic(store._local(path.with_suffix(".sha256")), digest(path))
    stats["publish_s"] = round(time.monotonic()-start, 4)
    start = time.monotonic()
    postings = selected if patch else None
    # An unchanged definition may gain a shared identity when resolution
    # widens. A full result must also republish its complete ownership index.
    stats["indexed"] = refs.publish(root, state, published["generation"], files, nodes,
                                   previous=idx, changed=postings, claims=captured.rows)
    stats["ownership_files"] = len(captured.rows)
    stats["index_s"] = round(time.monotonic()-start, 4)
    if not patch:
        stats.pop("ownership_scoped", None)
    stats["delta"] = bool(patch)
    stats["repository_resolution"] = any(p["requested"] == len(names) for p in stats["passes"])
    if prev and changed:
        impacted |= store.reverse(path, roots, expected=published["generation"])
        stats.update(impacted=len(impacted), affected_targets=sorted({registry[p]["owner"] for p in impacted
                    for registry in (previous, files) if p in registry}))
    return finish(published)
