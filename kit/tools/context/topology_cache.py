"""Checkout-local, pre-resolution facts for inputs skipped by the provider cache.

Only the provider's per-file phase is adapted. The normal first cache
lookup, symbol resolution, warnings and failure reporting still run. The
caller must force changed sources and affected importers, including shadows
and previously unresolved imports. A clean comparison never uses this cache.
"""
from __future__ import annotations

from contextlib import closing
from functools import cache
import hashlib
import importlib.util
import inspect
import json
from pathlib import Path
import sqlite3
from types import FunctionType

import topology_store as store


DB = "parse-facts.sqlite3"
_CACHE_ERRORS = (OSError, sqlite3.Error, ValueError)
_ENCODE_ERRORS = (KeyError, TypeError, AttributeError, ValueError, RecursionError, OSError)


def _bind(function, **hooks):
    # Bind hooks only to this invocation. Never alter provider module globals,
    # including while another extractor is running or a parser raises.
    bound = FunctionType(function.__code__, {**function.__globals__, **hooks},
                         function.__name__, function.__defaults__, function.__closure__)
    bound.__kwdefaults__ = function.__kwdefaults__
    return bound


def _tag(value):
    # Some parsers return tuples (for example, source spans). Keep them
    # distinct from lists without allowing arbitrary object deserialization.
    if isinstance(value, tuple):
        return {"#tuple": [_tag(v) for v in value]}
    if isinstance(value, list):
        return [_tag(v) for v in value]
    if isinstance(value, dict):
        return {k: _tag(v) for k, v in value.items()}
    return value


def _restore(value):
    return tuple(value["#tuple"]) if value.keys() == {"#tuple"} else value


def _stamp(policy, files, name, payload, data):
    # Some raw edges already carry a resolved import path. Its contents can
    # change a binding even when the importing source remains byte identical.
    # Missing / external dependency facts cannot certify a reusable result.
    deps = {}
    for edge in payload["edges"]:
        for field, target in edge.items():
            if not target or not field.endswith("target_file"):
                continue
            root = Path(policy[0])
            path = root / target
            key = path.relative_to(root).as_posix()
            if key in files:
                deps[key] = files[key]["digest"]
            elif key not in deps:
                # Non-code assets may have no inventory row. Verify only
                # regular, in-checkout targets, never arbitrary linked paths.
                if ".." in path.parts or path.resolve() != path or not path.is_file():
                    raise ValueError("unverified dependency")
                with path.open("rb") as stream:
                    deps[key] = hashlib.file_digest(stream, "sha256").hexdigest()
    identity = [policy, name, files[name]["digest"], deps]
    return hashlib.sha256(store._json(identity) + data).digest()


def _read(db, name, policy, files, missing):
    row = db.execute("SELECT data,stamp FROM facts WHERE name=?", (name,)).fetchone()
    if row is None:
        return None
    data, stamp = row
    try:
        payload = json.loads(data, object_hook=_restore)
        if _stamp(policy, files, name, payload, data) != stamp:
            return None
        if payload.get("error") and not missing(payload["error"]):
            return None
        return payload
    except _ENCODE_ERRORS:
        return None


def _save(db, name, policy, files, payload):
    try:
        data = json.dumps(_tag(payload), allow_nan=False, separators=(",", ":")).encode()
        if json.loads(data, object_hook=_restore) != payload:
            return  # Avoid lossy coercions on a new provider result schema.
        stamp = _stamp(policy, files, name, payload, data)
    except _ENCODE_ERRORS:
        return
    db.execute("INSERT OR REPLACE INTO facts VALUES(?,?,?)", (name, data, stamp))


def wrap(extract, root, state, files, config, forced, *, observe=None):
    """Return a scoped extractor and counters. Unknown provider APIs run unmodified.

    For sequential calls observe(name, row) sees each per-file result before
    the resolver can merge or rewrite it. Extract the needed values immediately.
    Rows belong to the provider and may be mutated after the callback returns.
    """
    stats = dict(facts_reused=0, failures_reused=0)
    namespace = getattr(extract, "__globals__", {})
    phase = namespace.get("_extract_sequential")
    marker = namespace.get("_DEP_MISSING_MARKER")
    if (not isinstance(extract, FunctionType) or not isinstance(phase, FunctionType)
            or not marker or "save_cached" not in phase.__globals__
            or tuple(inspect.signature(phase).parameters) !=
            ("uncached_work", "per_file", "root", "total_files", "cache_location")):
        stats["cache_fallback"] = "unsupported provider"
        return extract, stats

    # Bind missing grammars to the installed package set and retry immediately
    # if a formerly missing module becomes importable. Never cache I/O errors,
    # empty results, failed loads or transient exceptions.
    @cache
    def missing(message):
        package, found, _ = message.partition(" " + marker)
        module = package.replace("-", "_")
        if found and module.isidentifier():
            try:
                return importlib.util.find_spec(module) is None
            except (ValueError, ImportError, OSError):
                pass
        return False

    policy = (root.as_posix(), hashlib.sha256(store._json([
        1, config, {p: row["digest"] for p, row in files.items() if row.get("resolution")}
    ])).hexdigest())

    def cached(work, results, anchor, total, cache_location=None):
        if anchor != root:
            return phase(work, results, anchor, total, cache_location)
        saved = set()

        def native_save(path, *args, **kwargs):
            saved.add(path)
            return phase.__globals__["save_cached"](path, *args, **kwargs)

        # Only retain results the provider deliberately did not store. The
        # ordinary parse cache remains the only copy for normal inputs.
        parse = _bind(phase, save_cached=native_save)
        todo = []
        parsing = False
        names = {i: path.relative_to(root).as_posix() for i, path in work}
        try:
            with closing(store._open(store._local(state / DB), "rwc")) as db, db:
                db.execute("CREATE TABLE IF NOT EXISTS facts(name TEXT PRIMARY KEY, data BLOB, stamp BLOB)")
                for i, path in work:
                    name = names[i]
                    result = None if name in forced else _read(db, name, policy, files, missing)
                    if result is None:
                        todo.append((i, path))
                    else:
                        results[i] = result
                        stats["failures_reused" if result.get("error") else "facts_reused"] += 1
                stale = [(key,) for key, in db.execute("SELECT name FROM facts") if key not in files]
                if stale:
                    db.executemany("DELETE FROM facts WHERE name=?", stale)
                if not todo:
                    return
                parsing = True
                parse(todo, results, anchor, total, cache_location)
                parsing = False
                for i, path in todo:
                    row = results[i] or {}
                    if path in saved:
                        continue
                    db.execute("DELETE FROM facts WHERE name=?", (names[i],))
                    if row.get("error"):
                        if not missing(row["error"]):
                            continue
                        row = {"nodes": [], "edges": [], "error": row["error"]}
                    if row.get("error") or row.get("nodes"):
                        _save(db, names[i], policy, files, row)
        except _CACHE_ERRORS as exc:
            if parsing:
                raise  # A provider failure is not a cache failure.
            stats["cache_fallback"] = type(exc).__name__
            pending = [(i, p) for i, p in work if results[i] is None]
            if pending:
                phase(pending, results, anchor, total, cache_location)

    if observe is None:
        return _bind(extract, _extract_sequential=cached), stats

    lookup = namespace.get("load_cached")
    choose = namespace.get("_get_extractor")
    if not callable(lookup) or not callable(choose):
        stats["cache_fallback"] = "unsupported provider"
        return extract, stats

    def observing(*args, **kwargs):
        # A parallel pool doesn't expose every result at this boundary.
        # Leave it entirely alone so incomplete ownership cannot be trusted.
        if kwargs.get("parallel", True) or kwargs.get("root") != root:
            stats["cache_fallback"] = "unsupported capture mode"
            return extract(*args, **kwargs)
        seen = set()

        def record(path, row):
            if row is not None and path not in seen:
                seen.add(path)
                observe(path.relative_to(root).as_posix(), row)

        def native(path, *args, **kwargs):
            row = lookup(path, *args, **kwargs)
            record(path, row)
            return row

        def select(path, *args, **kwargs):
            parser = choose(path, *args, **kwargs)
            # The provider assigns an empty slot without calling either
            # cache for these paths. Later checks may repeat the lookup.
            if parser is None:
                record(path, {"nodes": [], "edges": []})
            return parser

        def sequential(work, results, anchor, total, cache_location=None):
            cached(work, results, anchor, total, cache_location)
            # Outside cache error handling so an observer exception never
            # masquerades as a recoverable cache miss or repeats parsing.
            for i, path in work:
                record(path, results[i])

        provider = _bind(extract, load_cached=native, _get_extractor=select,
                         _extract_sequential=sequential)
        return provider(*args, **kwargs)

    return observing, stats


def adjust(counts, stats):
    """Distinguish provider queue size, actual parses and still-visible gaps."""
    if stats is None:
        return
    counts.update(stats)
    hits = stats["facts_reused"] + stats["failures_reused"]
    if counts["parsed"] is not None and counts["parsed"] >= hits:
        counts["provider_queued"] = counts["parsed"]
        counts["parsed"] -= hits
        counts["reused"] += hits
