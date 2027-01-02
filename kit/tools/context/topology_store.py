"""Local, generation-checked graph snapshots. One refresh writer, multiple readers.

The caller holds the kit writer lock through publication or quarantine. SQLite
protects readers across a crash. A generation binds the complete graph, its
file receipts, provider metadata and original row order, including multiedges.
"""
from __future__ import annotations

from collections import Counter, defaultdict
from contextlib import closing
from functools import lru_cache
import hashlib
import json
from operator import itemgetter
from pathlib import Path, PureWindowsPath
import sqlite3
from uuid import uuid4


_TABLES = {"files": ("owner", "digest"), "nodes": ("source_file", "label"),
           "edges": ("source", "target")}


def changes(previous_files, current_files):
    """File stamps permit cached reads. A new inode with identical input facts is a no-op."""
    def identity(row):
        return {k: v for k, v in row.items() if k != "stamp"}

    return (previous_files.keys() ^ current_files.keys()) | {
        p for p in previous_files.keys() & current_files.keys()
        if identity(previous_files[p]) != identity(current_files[p])
    }


def affected(snapshot, changed_paths):
    """Prior reverse closure only. A new definition may also resolve previously missing links."""
    owners = {n["id"]: n.get("source_file") for n in snapshot["nodes"]}
    callers = defaultdict(set)
    for edge in snapshot["edges"]:
        callee = owners[edge["target"]]
        caller = owners[edge["source"]] or edge.get("source_file")
        if caller and callee:
            callers[callee].add(caller)
    result = set(changed_paths)
    queue = list(result)
    while queue:
        for path in callers.get(queue.pop(), ()):
            if path not in result:
                result.add(path)
                queue.append(path)
    return result


def _local(path):
    path = Path(path).absolute()
    for suffix in ("", "-journal", "-shm", "-wal"):
        p = path.with_name(path.name + suffix)
        if (p.is_symlink() or p.resolve() != p or
                (p.exists() and (not p.is_file() or p.stat().st_nlink != 1))):
            raise ValueError("topology database and journals must be local, unlinked files")
    return path


def _open(path, mode):
    db = sqlite3.connect(path.as_uri() + "?mode=" + mode, uri=True, timeout=2)
    db.execute("PRAGMA trusted_schema=OFF")
    return db


def _create(db):
    # executescript implicitly commits. Keep DDL and the first snapshot in one transaction.
    for table, (a, b) in _TABLES.items():
        db.execute(f"""CREATE TABLE {table}(id INTEGER PRIMARY KEY, key TEXT UNIQUE NOT NULL,
                   {a} TEXT, {b} TEXT, data BLOB NOT NULL, stamp BLOB NOT NULL)""")
        for column in (a, b):
            db.execute(f"CREATE INDEX {table}_{column} ON {table}({column})")
    db.execute("CREATE TABLE receipt(id INTEGER PRIMARY KEY CHECK(id=1), data BLOB, checksum BLOB)")
    db.execute("PRAGMA user_version=1")


_encode = json.JSONEncoder(sort_keys=True, allow_nan=False, separators=(",", ":")).encode
_decode = json.JSONDecoder().decode


def _json(data):
    return _encode(data).encode()


class _Verified(dict):
    """Ordinary snapshot plus transient hints from the last verified read."""
    __slots__ = ("generation", "hints")


@lru_cache(maxsize=64)
def _projection(fields):
    ordered = tuple(sorted(fields))
    return ordered, itemgetter(*ordered)


def _identity(row):
    # Only immutable scalar facts can reuse a verified stamp. Mutable/nested values
    # and numbers (including 0 == False) must take the complete serialization path.
    for value in row.values():
        if type(value) is not str and value is not None and type(value) is not bool:
            return None
    fields, values = _projection(tuple(row))
    return fields, values(row)


def _stamp(key, a, b, data):
    return hashlib.sha256(_json([key, a, b]) + data).digest()


def _facts(table, rows, hints):
    if table == "files":
        for path, row in rows.items():
            if (not path or PureWindowsPath(path).anchor or "\\" in path or
                    set(path.split("/")) & {"", ".", ".."} or
                    not isinstance(row.get("owner"), str) or not isinstance(row.get("digest"), str)
                    or not row["digest"]):
                raise ValueError("invalid topology file receipt")
            yield path, row["owner"], row["digest"], _json(row), None
        return
    counts = Counter()
    first, second = _TABLES[table]
    for row in rows:
        known = hints.get(_identity(row)) if hints else None
        data = None if known else _json(row)
        if table == "nodes":
            key = row["id"]
        else:
            identity = known[0].partition(":")[0] if known else hashlib.sha256(data).hexdigest()
            counts[identity] += 1
            key = f"{identity}:{counts[identity]}"
        # A second occurrence of an identical multiedge needs its own stamp.
        if known and known[0] != key:
            known, data = None, _json(row)
        yield key, row.get(first), row.get(second), data, known[1] if known else None


def _validate(snapshot):
    if not isinstance(snapshot["meta"], dict):
        raise ValueError("invalid topology metadata")
    ids = {n.get("id") for n in snapshot["nodes"]}
    if len(ids) != len(snapshot["nodes"]) or any(not isinstance(i, str) or not i for i in ids):
        raise ValueError("invalid or duplicate topology node")
    for e in snapshot["edges"]:
        if e.get("source") not in ids or e.get("target") not in ids or not e.get("relation"):
            raise ValueError("incomplete topology edge")


# A block commits to row identities and their stamps. Updating a neighborhood
# only recomputes affected blocks. Original row order stays in the header.
_BLOCK = 512


def _blocks(stamps):
    checks = {}
    for idx in sorted(stamps):
        block = str(idx // _BLOCK)
        if block not in checks:
            checks[block] = hashlib.sha256()
        checks[block].update(idx.to_bytes(8, "big") + stamps[idx])
    return {k: v.hexdigest() for k, v in checks.items()}


def _save_rows(db, table, rows, hints=None, old=None):
    a, b = _TABLES[table]
    if old is None:
        old = {key: (i, stamp) for key, i, stamp in db.execute(f"SELECT key,id,stamp FROM {table}")}
    stamps = {}
    for key, first, second, data, verified in _facts(table, rows, hints):
        stamp = verified or _stamp(key, first, second, data)
        idx, previous = old.pop(key, (None, None))
        if verified and previous != verified:
            raise ValueError("verified topology row changed during refresh")
        if idx is None:
            idx = db.execute(f"INSERT INTO {table}(key,{a},{b},data,stamp) VALUES(?,?,?,?,?)",
                             (key, first, second, data, stamp)).lastrowid
        elif previous != stamp:
            db.execute(f"UPDATE {table} SET {a}=?,{b}=?,data=?,stamp=? WHERE id=?",
                       (first, second, data, stamp, idx))
        stamps[idx] = stamp
    db.executemany(f"DELETE FROM {table} WHERE id=?", ((idx,) for idx, _ in old.values()))
    return stamps


def _head(db):
    if db.execute("PRAGMA user_version").fetchone()[0] != 1:
        raise ValueError("unrecognized topology format")
    row = db.execute("SELECT data,checksum FROM receipt WHERE id=1").fetchone()
    if not row:
        raise ValueError("missing topology receipt")
    header = json.loads(row[0])
    if not header.get("generation"):
        raise ValueError("missing topology generation")
    if "blocks" in header and hashlib.sha256(row[0]).digest() != row[1]:
        raise ValueError("topology receipt mismatch")
    return header, row[1]


def _read(db):
    header, expected = _head(db)
    out = _Verified(meta=header["meta"], generation=header["generation"])
    out.generation, out.hints = header["generation"], {}
    checksum = hashlib.sha256()
    for table, (a, b) in _TABLES.items():
        by_id = {}
        hints = out.hints[table] = {}
        for idx, key, first, second, data, stamp in db.execute(
                f"SELECT id,key,{a},{b},data,stamp FROM {table}"):
            if stamp != _stamp(key, first, second, data):
                raise ValueError("damaged topology row")
            value = _decode(data.decode("utf-8"))
            by_id[idx] = key, value, stamp
            if table != "files" and (identity := _identity(value)) is not None:
                hints.setdefault(identity, (key, stamp))
        if "blocks" in header and _blocks({i: r[2] for i, r in by_id.items()}) != header["blocks"][table]:
            raise ValueError("damaged topology block")
        rows = []
        for idx in header[table]:
            key, value, stamp = by_id.pop(idx)
            checksum.update(stamp)
            rows.append((key, value) if table == "files" else value)
        if by_id:
            raise ValueError("orphaned topology rows")
        out[table] = dict(rows) if table == "files" else rows
    if "blocks" not in header:  # previous flat receipts upgrade on full publication
        checksum.update(_json(header))
        if checksum.digest() != expected:
            raise ValueError("topology receipt mismatch")
    _validate(out)
    return out


def load(path: Path) -> dict | None:
    """A missing, inaccessible or inconsistent snapshot never proves freshness."""
    try:
        path = _local(path)
        if path.is_file():
            with closing(_open(path, "ro")) as db:
                db.execute("BEGIN")
                return _read(db)
    except (sqlite3.Error, OSError, ValueError, KeyError, TypeError, AttributeError, RuntimeError):
        return None
    return None


def publish(path: Path, snapshot: dict, *, expected: str | None, verify, previous=None) -> str:
    """Only a verified, current writer may replace the last complete generation."""
    _validate(snapshot)
    path = _local(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    if expected is not None and not path.exists():
        raise ValueError("missing prior topology generation")
    with closing(_open(path, "rwc" if expected is None else "rw")) as db, db:
        db.execute("PRAGMA synchronous=FULL")
        db.execute("BEGIN IMMEDIATE")
        if not db.execute("SELECT 1 FROM sqlite_master LIMIT 1").fetchone() and expected is None:
            _create(db)
        elif _head(db)[0]["generation"] != expected:
            raise ValueError("topology generation changed")
        hints = previous.hints if isinstance(previous, _Verified) and previous.generation == expected else {}
        header = dict(blocks={}, provenance={})
        for table in _TABLES:
            stamps = _save_rows(db, table, snapshot[table], hints.get(table))
            header[table] = list(stamps)
            header["blocks"][table] = _blocks(stamps)
        owners = {n["id"]: n.get("source_file") for n in snapshot["nodes"]}
        _provenance(header, header["edges"], snapshot["edges"], owners)
        _commit(db, header, snapshot["meta"], verify)
    return header["generation"]


def quarantine(path: Path) -> Path | None:
    """Under the refresh writer lock, preserve an invalid cache before a clean rebuild.

    Busy databases, healthy stores and linked paths are never moved. A hot
    rollback journal needs SQLite's own recovery before any rename.
    """
    path = _local(path)
    if not path.exists():
        return None
    try:
        with closing(_open(path, "rw")) as db, db:
            db.execute("BEGIN IMMEDIATE")
            if db.execute("PRAGMA user_version").fetchone()[0] == 1:
                _read(db)
            elif db.execute("SELECT 1 FROM sqlite_master LIMIT 1").fetchone():
                raise sqlite3.OperationalError("unrecognized database at topology path")
            else:
                raise ValueError("empty database")
    except sqlite3.OperationalError:
        raise
    except (sqlite3.DatabaseError, ValueError, KeyError, TypeError, AttributeError):
        if any(path.with_name(path.name + s).exists() for s in ("-wal", "-shm", "-journal")):
            raise ValueError("outstanding topology journal")
        return path.rename(path.with_name(path.name + ".corrupt-" + uuid4().hex))
    raise ValueError("refusing to quarantine a valid topology generation")


def _commit(db, header, meta, verify):
    if not isinstance(meta, dict):
        raise ValueError("invalid topology metadata")
    header.update(meta=meta, generation=uuid4().hex)
    data = _json(header)
    db.execute("INSERT OR REPLACE INTO receipt VALUES(1,?,?)", (data, hashlib.sha256(data).digest()))
    if verify() is not True:
        raise ValueError("topology inputs changed during refresh")


def _provenance(header, ids, edges, owners):
    # Most edges belong to their source node. Index exceptional provenance
    # separately so a file-owned edge from a synthetic node is still found.
    for idx, edge in zip(ids, edges):
        path = edge.get("source_file")
        if path and path != owners.get(edge["source"]):
            header["provenance"].setdefault(path, []).append(idx)


def _rows(db, table, field=None, values=None):
    """Read checked rows selected through a bounded number of SQLite parameters."""
    a, b = _TABLES[table]
    query = f"SELECT id,key,{a},{b},data,stamp FROM {table}"
    keys = list(set(values)) if field else [None]
    for start in range(0, len(keys), 400):
        batch = keys[start:start + 400]
        sql = query + f" WHERE {field} IN ({','.join('?' * len(batch))})" if field else query
        for idx, key, first, second, data, stamp in db.execute(sql, batch if field else ()):
            if stamp != _stamp(key, first, second, data):
                raise ValueError("damaged topology row")
            yield idx, (key, _decode(data.decode("utf-8")), stamp)


def _current(db, expected):
    header, _ = _head(db)
    if header["generation"] != expected:
        raise ValueError("topology generation changed")
    if "blocks" not in header:
        raise ValueError("topology requires receipt upgrade")
    return header


def _summary(header, files):
    return dict(meta=header["meta"], generation=header["generation"], files=files,
                node_count=len(header["nodes"]), edge_count=len(header["edges"]))


def _files(db, header):
    rows = dict(_rows(db, "files"))
    if _blocks({i: row[2] for i, row in rows.items()}) != header["blocks"]["files"]:
        raise ValueError("damaged topology file block")
    return {rows[i][0]: rows[i][1] for i in header["files"]}


def summary(path: Path):
    """Read receipts only. The caller binds the prior database digest before local reuse."""
    try:
        path = _local(path)
        if path.is_file():
            with closing(_open(path, "ro")) as db:
                db.execute("BEGIN")
                header, _ = _head(db)
                if "blocks" not in header:
                    return _summary(header, _read(db)["files"])
                return _summary(header, _files(db, header))
    except (sqlite3.Error, OSError, ValueError, KeyError, TypeError, AttributeError, RuntimeError):
        return None
    return None


def _region(db, header, paths):
    owned = dict(_rows(db, "nodes", "source_file", paths))
    ids = {row[0] for row in owned.values()}
    extra = {i for p in paths for i in header["provenance"].get(p, ())}
    edges = dict(_rows(db, "edges", "id", extra))
    for field in ("source", "target"):
        edges.update(_rows(db, "edges", field, ids))
    endpoints = {row[1][k] for row in edges.values() for k in ("source", "target")}
    neighbors = dict(_rows(db, "nodes", "key", endpoints - ids))
    if len(neighbors) != len(endpoints - ids):
        raise ValueError("unresolved topology endpoint")
    return owned, neighbors, edges


def region(path: Path, paths, *, expected):
    """A closed view of incident edges, the selected nodes and their boundary endpoints."""
    with closing(_open(_local(path), "ro")) as db:
        db.execute("BEGIN")
        header = _current(db, expected)
        owned, neighbors, edges = _region(db, header, set(paths))
        nodes = owned | neighbors
        return dict(meta=header["meta"], generation=expected, files=_files(db, header),
                    nodes=[nodes[i][1] for i in header["nodes"] if i in nodes],
                    edges=[edges[i][1] for i in header["edges"] if i in edges])


def reverse(path: Path, paths, *, expected):
    """Follow incoming links through the existing target and source-file indices."""
    with closing(_open(_local(path), "ro")) as db:
        db.execute("BEGIN")
        header = _current(db, expected)
        provenance = {i: name for name, rows in header["provenance"].items() for i in rows}
        result = set(paths)
        pending = list(result)
        # Even a single changed input can have thousands of callers. Walk
        # the indexed ownership columns, without decoding their AST facts.
        while pending:
            batch = pending[-400:]
            del pending[-400:]
            sql = f"""SELECT DISTINCT src.source_file,
                        CASE WHEN coalesce(src.source_file,'')='' THEN e.id END
                      FROM nodes dest
                      CROSS JOIN edges e ON e.target=dest.key
                      CROSS JOIN nodes src ON src.key=e.source
                      WHERE dest.source_file IN ({','.join('?' * len(batch))})"""
            callers = {owner or provenance.get(idx) for owner, idx in db.execute(sql, batch)}
            fresh = callers - result - {None, ""}
            pending.extend(fresh)
            result.update(fresh)
        return result


def _replace(db, header, table, prior, rows):
    old = {key: (i, stamp) for i, (key, _, stamp) in prior.items()}
    stamps = _save_rows(db, table, rows, old=old)
    removed = prior.keys() - stamps.keys()
    # Fill existing positions first. Changed edge facts have new identity
    # keys even when their position within a source is unchanged.
    slots = iter(stamps)
    ordered = [next(slots, None) if i in prior else i for i in header[table]]
    header[table] = [i for i in ordered if i is not None]
    header[table].extend(slots)
    dirty = removed | {i for i, stamp in stamps.items() if i not in prior or prior[i][2] != stamp}
    checks = header["blocks"][table]
    for block in {i // _BLOCK for i in dirty}:
        start = block * _BLOCK
        updated = dict(db.execute(f"SELECT id,stamp FROM {table} WHERE id>=? AND id<?",
                                  (start, start + _BLOCK)))
        # Verify old block digests before accepting the edited block. Never
        # absorb a concurrent missing row or damaged neighboring stamp.
        original = {i: stamp for i, stamp in updated.items() if i not in dirty}
        original.update((i, prior[i][2]) for i in dirty & prior.keys() if i // _BLOCK == block)
        if checks.get(str(block)) != _blocks(original).get(str(block)):
            raise ValueError("damaged prior topology block")
        checks.pop(str(block), None)
        checks.update(_blocks(updated))
    return stamps


def _origin_edges(edges, prior, outgoing, before, after, paths):
    """Allow the provider to emit a link from a foreign node on behalf of its target."""
    def local(edge, owners):
        source = owners.get(edge["source"])
        origin = edge.get("source_file")
        if source and origin and source != origin and not {source, origin} <= paths:
            if origin != owners.get(edge["target"]):
                raise ValueError("mixed topology edge ownership")
            return origin in paths
        return True

    # Some providers project both directions onto a single pair. A delta
    # cannot choose a different winner over a retained foreign relationship.
    prior = {i: row for i, row in prior.items() if local(row[1], before)}
    retained = defaultdict(list)
    for i, (_, edge, _) in edges.items():
        if i not in prior:
            retained[frozenset((edge["source"], edge["target"]))].append(edge)
    result = []
    for edge in outgoing:
        pair = frozenset((edge["source"], edge["target"]))
        if not local(edge, after):
            if edge not in retained.get(pair, ()):
                raise ValueError("changed foreign topology edge")
            # Context can repeat a retained multiedge, but cannot silently
            # increase its multiplicity. Keep the pair reserved even at zero.
            retained[pair].remove(edge)
            continue
        if pair in retained:
            raise ValueError("conflicting foreign topology edge")
        result.append(edge)
    return prior, result


def patch(path: Path, snapshot: dict, paths, *, expected, verify, ownership=None):
    """Atomically replace file-owned facts. Ambiguous deltas need wider extraction.

    The caller holds the refresh lock and supplies a generation bound to the
    prior database digest. Context rows are read-only. Never turn a partial
    provider result into a tombstone for a different caller's relationships.
    When supplied, ownership maps affected sourceless IDs to their complete
    surviving contributor sets. Some such IDs have no incident edges at all.
    """
    paths = set(paths)
    files = snapshot["files"]
    contributors = ownership or {}
    if any(not isinstance(key, str) or not key or not isinstance(group, (set, frozenset))
           or not group <= files.keys() for key, group in contributors.items()):
        raise ValueError("invalid topology contributors")
    active = {key for key, group in contributors.items() if group}
    with closing(_open(_local(path), "rw")) as db, db:
        db.execute("PRAGMA synchronous=FULL")
        db.execute("BEGIN IMMEDIATE")
        header = _current(db, expected)
        prior_files = dict(_rows(db, "files"))
        if changes({k: row for k, row, _ in prior_files.values()}, files) - paths:
            raise ValueError("topology scope misses changed files")
        owned, neighbors, edges = _region(db, header, paths)
        prior_ids = {n[0] for n in owned.values()}
        nodes = [n for n in snapshot["nodes"] if n.get("source_file") in paths]
        ids = {n.get("id") for n in nodes}
        _validate(dict(nodes=nodes, edges=[], meta=snapshot["meta"]))
        if any(n["source_file"] not in files for n in nodes):
            raise ValueError("topology node belongs to deleted file")
        # A formerly missing module can now have a real definition under
        # the same ID. All holders must participate in this transaction.
        promoted = {i: row for i, row in _rows(db, "nodes", "key", ids - prior_ids)}
        if any(n.get("source_file") for _, n, _ in promoted.values()):
            raise ValueError("foreign topology node collision")

        prior_edges = {i: row for i, row in edges.items()
                       if row[1]["source"] in prior_ids or row[1].get("source_file") in paths}
        outgoing = [e for e in snapshot["edges"] if e.get("source") in ids or e.get("source_file") in paths]
        endpoints = {e.get(k) for e in outgoing for k in ("source", "target")}
        # Include prior isolated stubs, which an incident-edge lookup misses.
        external = {}
        for i, row in _rows(db, "nodes", "key", (endpoints | contributors.keys()) - ids):
            key, n, _ = row
            external[key] = n
            if key in contributors and not n.get("source_file"):
                neighbors[i] = row
        # A new external endpoint needs its own provider fact. Existing context
        # identities are read-only even if the new provider result uses the
        # same id for a stub and a formerly source-owned node.
        added = []
        demoted = set()
        rebound = set()
        for n in snapshot["nodes"]:
            key = n.get("id")
            if (key not in endpoints and key not in active) or n.get("source_file"):
                continue
            if key in prior_ids - ids and (n.get("external") or key in active):
                demoted.add(key)
                added.append(n)
                continue
            if (key in contributors and key in external and not external[key].get("source_file")
                    and bool(external[key].get("external")) != bool(n.get("external"))
                    and contributors[key] <= paths and bool(contributors[key]) != bool(n.get("external"))):
                # The provider can replace a minted import endpoint with a
                # real declaration under the same ID, or undo that change.
                # All incident records must be replaced in this transaction.
                rebound.add(key)
                added.append(n)
                continue
            if key in ids or (key in external and external[key] != n):
                raise ValueError("foreign topology stub collision")
            if key not in external:
                added.append(n)
        _validate(dict(nodes=added, edges=[], meta=snapshot["meta"]))
        owners = {k: n.get("source_file") for k, n in external.items()}
        owners.update((n["id"], n.get("source_file")) for n in nodes + added)
        if any(key not in owners or owners[key] for key in active):
            raise ValueError("missing or conflicting topology contributor fact")
        removed = prior_ids - ids - demoted
        if (endpoints - owners.keys() or endpoints & removed
                or any(not e.get("relation") for e in outgoing)):
            raise ValueError("incomplete topology edge")
        prior_owners = {key: n.get("source_file") for key, n, _ in (*owned.values(), *neighbors.values())}
        if ownership is not None:
            prior_edges, outgoing = _origin_edges(edges, prior_edges, outgoing, prior_owners, owners, paths)
        elif (any(owners[e["source"]] and owners[e["source"]] not in paths for e in outgoing)
                or any(prior_owners[e["source"]] and prior_owners[e["source"]] not in paths
                       for _, e, _ in prior_edges.values())):
            raise ValueError("mixed topology edge ownership")
        # Atomic stub transitions require a complete set of prior callers.
        owned.update({i: row for i, row in neighbors.items() if row[0] in rebound})
        transitions = demoted | rebound | {row[0] for row in promoted.values()}
        for field in ("target", "source"):
            if any(i not in prior_edges for i, _ in _rows(db, "edges", field, transitions)):
                raise ValueError("unrefreshed caller of a changed stub")
        owned.update(promoted)
        moved = {n["id"] for n in nodes if n["id"] in prior_ids and prior_owners[n["id"]] != n["source_file"]}
        displaced = removed | moved
        if any(e["target"] in displaced or e["source"] in displaced
               for i, (_, e, _) in edges.items() if i not in prior_edges):
            raise ValueError("unrefreshed caller of a moved or deleted topology node")

        _replace(db, header, "files", prior_files, files)
        edge_ids = _replace(db, header, "edges", prior_edges, outgoing)
        header["provenance"] = {p: kept for p, old in header["provenance"].items()
                                if (kept := [i for i in old if i not in prior_edges])}
        _provenance(header, edge_ids, outgoing, owners)

        # Only stubs which actually lost their last reference may disappear.
        stubs = {key for key, n, _ in neighbors.values() if not n.get("source_file")} - active
        for field in ("target", "source"):
            stubs -= {e[field] for _, (_, e, _) in _rows(db, "edges", field, stubs)}
        owned.update({i: row for i, row in neighbors.items() if row[0] in stubs})
        _replace(db, header, "nodes", owned, nodes + added)
        _commit(db, header, snapshot["meta"], verify)
        return _summary(header, files)
