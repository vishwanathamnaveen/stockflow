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


def _save_rows(db, table, rows, checksum, hints):
    a, b = _TABLES[table]
    old = {key: (i, stamp) for key, i, stamp in db.execute(f"SELECT key,id,stamp FROM {table}")}
    order = []
    for key, first, second, data, verified in _facts(table, rows, hints):
        stamp = verified or _stamp(key, first, second, data)
        checksum.update(stamp)
        idx, previous = old.pop(key, (None, None))
        if verified and previous != verified:
            raise ValueError("verified topology row changed during refresh")
        if idx is None:
            idx = db.execute(f"INSERT INTO {table}(key,{a},{b},data,stamp) VALUES(?,?,?,?,?)",
                             (key, first, second, data, stamp)).lastrowid
        elif previous != stamp:
            db.execute(f"UPDATE {table} SET {a}=?,{b}=?,data=?,stamp=? WHERE id=?",
                       (first, second, data, stamp, idx))
        order.append(idx)
    db.executemany(f"DELETE FROM {table} WHERE id=?", ((idx,) for idx, _ in old.values()))
    return order


def _head(db):
    if db.execute("PRAGMA user_version").fetchone()[0] != 1:
        raise ValueError("unrecognized topology format")
    row = db.execute("SELECT data,checksum FROM receipt WHERE id=1").fetchone()
    if not row:
        raise ValueError("missing topology receipt")
    header = json.loads(row[0])
    if not header.get("generation"):
        raise ValueError("missing topology generation")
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
        rows = []
        for idx in header[table]:
            key, value, stamp = by_id.pop(idx)
            checksum.update(stamp)
            rows.append((key, value) if table == "files" else value)
        if by_id:
            raise ValueError("orphaned topology rows")
        out[table] = dict(rows) if table == "files" else rows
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
        checksum = hashlib.sha256()
        hints = previous.hints if isinstance(previous, _Verified) and previous.generation == expected else {}
        header = {table: _save_rows(db, table, snapshot[table], checksum, hints.get(table))
                  for table in _TABLES}
        header.update(meta=snapshot["meta"], generation=uuid4().hex)
        data = _json(header)
        checksum.update(data)
        db.execute("INSERT OR REPLACE INTO receipt VALUES(1,?,?)", (data, checksum.digest()))
        if verify() is not True:
            raise ValueError("topology inputs changed during refresh")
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
