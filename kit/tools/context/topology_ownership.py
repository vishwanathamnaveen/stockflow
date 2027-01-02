"""Track provider identities before merging and their surviving graph contributors.

Use the existing generation-bound reference index. A raw placeholder can be
split into multiple IDs, redirected to a definition, or merged with other
placeholders. A final node can also be synthesized by a resolver. Neither
its final source_file nor its degree alone is a reliable ownership record.
"""
from collections import Counter, defaultdict
from pathlib import Path

from topology_references import tokens

# Posting kinds 0 and 1 are the existing lexical and definition indexes.
STUB, USE, CONTRIBUTOR, UNANCHORED, CALL, SURVIVOR = range(2, 8)


class Capture:
    def __init__(self):
        self.rows = {}
        self.origins = {}

    def observe(self, name, row):
        defined = set()
        placeholders = set()
        unanchored = set()
        for node in row.get("nodes", ()):
            key = node.get("id")
            if not isinstance(key, str) or not key:
                continue
            if node.get("source_file"):
                defined.add(key)
            else:
                placeholders.add(key)
                if not node.get("origin_file"):
                    unanchored.add(key)
                # Keep the instance alive through the provider's in-place ID
                # rewrites. Never write kit metadata into a provider object.
                self.origins[id(node)] = (name, node, key)
        uses = {e["target"] for e in row.get("edges", ()) if isinstance(e.get("target"), str)}
        calls = {r["callee"].casefold() for r in row.get("raw_calls", ())
                 if isinstance(r.get("callee"), str)}
        self.rows[name] = (placeholders, uses - defined, set(), unanchored, calls, set())

    def finish(self, raw, root):
        for node in raw["nodes"]:
            item = self.origins.get(id(node))
            if item and not node.get("source_file"):
                self.rows[item[0]][CONTRIBUTOR - STUB].add(node["id"])
                self.rows[item[0]][SURVIVOR - STUB].add(item[2])
        self.origins.clear()
        # A resolver can mint new stubs after the per-file results are
        # combined. Each originating edge supplies an additional contributor.
        anonymous = {n["id"] for n in raw["nodes"] if not n.get("source_file")}
        for e in raw["edges"]:
            if not (e.get("source") in anonymous or e.get("target") in anonymous):
                continue
            name = e.get("source_file")
            if name:
                path = Path(name)
                if path.is_absolute() and path.is_relative_to(root):
                    path = path.relative_to(root)
                name = path.as_posix()
                if name in self.rows:
                    self.rows[name][CONTRIBUTOR - STUB].update(k for k in (e["source"], e["target"]) if k in anonymous)

    def begin(self):
        self.rows.clear()
        self.origins.clear()

    def complete(self, names):
        if self.rows.keys() != names:
            raise ValueError("incomplete pre-merge ownership capture")

    def terms(self, kind, paths):
        result = defaultdict(set)
        for p in paths:
            if p in self.rows:
                for key in self.rows[p][kind - STUB]:
                    result[key].add(p)
        return result


def overlay(index, capture, selected, kind):
    old = index.claims(kind, paths=selected)
    fresh = capture.terms(kind, selected)
    previous = index.claims(kind, terms=old.keys() | fresh.keys())
    updated = {k: (previous[k] - selected) | fresh[k] for k in old.keys() | fresh.keys()}
    return previous, updated


def partners(index, capture, changed):
    """A singleton gaining a peer or losing it can rebind unchanged users."""
    previous, updated = overlay(index, capture, changed, STUB)
    flipped = {k for k, paths in updated.items()
               if previous[k] != paths and min(len(previous[k]), len(paths)) < 2}
    parties = index.claims(USE, terms=flipped)
    return {p for k in flipped for p in previous[k] | parties[k]} - changed


def _current(index, capture, selected, kind):
    result = index.claims(kind, paths=selected - capture.rows.keys())
    for key, group in capture.terms(kind, selected).items():
        result[key].update(group)
    return result


def witnesses(index, capture, selected, names):
    """Supply evidence for both path-qualified and shared placeholder IDs."""
    fresh = _current(index, capture, selected, STUB)
    bare = _current(index, capture, selected, UNANCHORED)
    keys = fresh.keys() | _current(index, capture, selected, USE).keys()
    prior = index.claims(STUB, terms=keys)
    shared = index.claims(UNANCHORED, terms=keys)
    # Providers can fold several file-local placeholders into a single
    # surviving node. Restore its actual emitter, even when the edited
    # batch already contains enough participants to prove a collision.
    winners = index.claims(SURVIVOR, terms=keys)
    support = {p for group in winners.values() for p in group} - selected
    for key in sorted(keys):
        # A pathless declaration remains bare even when the provider gives
        # every file-local copy its own qualified ID.
        floating = (shared[key] - selected) & names
        if floating and not bare[key]:
            support.add(min(floating))
        candidates = ((prior[key] - shared[key]) - selected) & names
        need = 2 - len(fresh[key] - bare[key]) - bool(floating or bare[key])
        need -= len(candidates & support)
        if need > 0:
            support.update(sorted(candidates - support)[:need])
    return support


def plan(root, index, capture, changed, selected, names, before, owners, symbols):
    """Choose writers separately from provider inputs used only for resolution."""
    selected.update(partners(index, capture, changed) & names)
    # Look up raw calls and dangling references directly. A text occurrence
    # of a common member name is insufficient evidence of a caller.
    candidates = set()
    for kind in (USE, STUB, CALL):
        for key, group in index.claims(kind, terms=symbols).items():
            if len(index.definers({key}) - changed) <= 1:
                if kind == CALL:
                    candidates.update(group)
                else:
                    selected.update(group & names)
    candidates = (candidates & names) - selected
    selected.update(candidates)

    active = selected & names
    support = witnesses(index, capture, active, names) - changed
    # Include competing definitions for placeholders lacking a path.
    loose = _current(index, capture, active, UNANCHORED)
    if loose:
        support.update(index.definers(loose))
    # Some provider resolvers use only the current per-file batch. Supply
    # previously bound targets plus candidate new modules to that batch.
    introduced = set()
    for name in changed & names:
        introduced.update(tokens((root / name).read_bytes()) - index.words({name}))
    direct = {p for p in names if Path(p).stem.casefold() in introduced}
    for edge in before["edges"]:
        if edge.get("source_file") in active:
            direct.update((owners[edge["source"]], owners[edge["target"]]))
    direct.intersection_update(names)
    # Member dispatch can go through a dependency's own imports or calls.
    # Context-only paths never authorize replacement of their file facts.
    support.update(direct)
    support.update(owners[e["target"]] for e in before["edges"] if owners[e["source"]] in direct)
    return (support & names) - active, candidates


def bound_callers(candidates, changed, before, nodes, edges, symbols):
    """Compare the potentially affected bindings before promoting a caller."""
    def affected(ns, es):
        targets = {n["id"] for n in ns if n.get("source_file") in changed
                   or (n.get("label") or "").partition("(")[0].casefold() in symbols}
        return Counter((e.get("source_file"), e["source"], e["target"], e["relation"])
                       for e in es if e.get("source_file") in candidates and e["target"] in targets)
    if not candidates:
        return set()
    prior = affected(before["nodes"], before["edges"])
    fresh = affected(nodes, edges)
    return {p for p, *_ in (prior - fresh) + (fresh - prior)}


def qualify_labels(before, nodes, batch, names):
    # File labels depend on all matching basenames. Reuse the provider's
    # own collision policy with read-only file identities for absent peers.
    try:
        from graphify.build import _file_label_reassignments
    except ImportError as exc:
        raise ValueError("provider filename disambiguation unavailable") from exc
    outside = names - batch
    labels = _file_label_reassignments([
        (n["id"], n.get("label"), n.get("source_file"))
        for n in before["nodes"] if n.get("source_file") in outside
    ] + [(n["id"], n.get("label"), n.get("source_file")) for n in nodes
         if n.get("source_file") in batch])
    for n in nodes:
        if n["id"] in labels and n.get("source_file") in batch:
            n["label"] = labels[n["id"]]
