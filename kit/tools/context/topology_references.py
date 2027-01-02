"""Generation-bound symbol and lexical candidate lookups for local topology.

Only the provider resolves links. The lexical superset also covers mentions
that had no edge (or several possible targets) in the previous generation.
This derived cache is never evidence of a successful graph publication.
"""
from __future__ import annotations

from collections import defaultdict
from contextlib import closing
from dataclasses import dataclass
import hashlib
import os
from pathlib import Path, PureWindowsPath
import re
import sqlite3
import tempfile
import unicodedata

from common import write_atomic
from graph_state import digest
import topology_store as store

DB = "references.sqlite3"
_VERSION = 5
# Kinds 0 and 1 are lexical postings. Kinds 2 through 7 are ownership facts.
ALIAS = 8
_WORD = re.compile(rb"[A-Za-z_\x80-\xff][A-Za-z_0-9\x80-\xff]*")
_ERRORS = (OSError, sqlite3.Error, ValueError, RuntimeError, TypeError, KeyError)


def words(data: bytes) -> list[bytes]:
    """Ordered lexical identifiers from the source bytes."""
    return _WORD.findall(data)


def _key(value):
    value = unicodedata.normalize("NFC", value.casefold())
    # Bound postings even for generated sources containing an entire encoded asset.
    if len(value) > 128:
        return "@" + hashlib.sha256(value.encode()).hexdigest()
    return value


def tokens(data: bytes) -> set[str]:
    terms = set()
    for raw in set(words(data)):
        if raw.isascii():
            terms.add(_key(raw.decode()))
        else:
            # Unicode punctuation can border a use with no whitespace.
            text = unicodedata.normalize("NFC", raw.decode("utf-8", errors="replace"))
            terms.update(_key(part) for part in re.findall(r"\w+", text))
    return terms


def path_symbols(paths):
    return {key for path in paths for key in tokens(Path(path).stem.encode())}


def symbols(nodes):
    """Provider labels and leaf names, without signature parameters or file types."""
    result = set()
    for node in nodes:
        label = node.get("label") or ""
        source = node.get("source_file")
        if source and label in (source, Path(source).name):
            result.update(path_symbols([source]))
        else:
            result.update(tokens(label.partition("(")[0].encode()))
        qualified = node.get("qualified_name")
        if qualified:
            atoms = words(qualified.partition("(")[0].encode())
            if atoms:
                result.update(tokens(atoms[-1]))
    return result


def _keys(names):
    # Accept raw Graphify labels and already normalized terms alike.
    return {_key(name) for name in names} | symbols({"label": name} for name in names)


def _check(db, generation):
    if db.execute("SELECT version,generation FROM receipt").fetchall() != [(_VERSION, generation)]:
        raise ValueError("reference generation changed")


@dataclass(frozen=True)
class Index:
    path: Path
    generation: str
    checksum: str

    def _lookup(self, values, definitions, by_path):
        values = tuple(values)
        if not values:
            return set()
        # Select file IDs before returning paths so a common term set still
        # sends each matching file to Python at most once per batch.
        query = ("SELECT term FROM postings WHERE kind=? AND file IN (SELECT id FROM files WHERE path IN "
                 if by_path else
                 "SELECT path FROM files WHERE id IN (SELECT file FROM postings WHERE kind=? AND term IN ")
        matches = set()
        try:
            with closing(store._open(store._local(self.path), "ro")) as db:
                db.execute("BEGIN")
                _check(db, self.generation)
                # Keep parameter counts below older platform SQLite limits.
                for i in range(0, len(values), 400):
                    batch = values[i:i+400]
                    args = ",".join("?" for _ in batch)
                    matches.update(row[0] for row in db.execute(query + f"({args}))", (definitions, *batch)))
        except _ERRORS as exc:
            raise ValueError("reference index unavailable") from exc
        return matches

    def claims(self, kind, *, paths=None, terms=None):
        """Exact provider identities must never go through lexical normalization."""
        reverse = paths is None
        values = tuple(terms if reverse else paths)
        column = "term" if reverse else "path"
        result = defaultdict(set)
        try:
            with closing(store._open(store._local(self.path), "ro")) as db:
                db.execute("BEGIN")
                _check(db, self.generation)
                for i in range(0, len(values), 400):
                    batch = values[i:i+400]
                    sql = ("SELECT term,path FROM postings JOIN files ON files.id=postings.file "
                           f"WHERE kind=? AND {column} IN ({','.join('?' * len(batch))})")
                    for term, path in db.execute(sql, (kind, *batch)):
                        result[term].add(path)
        except _ERRORS as exc:
            raise ValueError("ownership index unavailable") from exc
        return result

    def alias_paths(self, keys):
        return self._lookup(keys, ALIAS, False)

    def names(self, paths):
        return self._lookup(paths, True, True)

    def words(self, paths):
        return self._lookup(paths, False, True)

    def users(self, names):
        return self._lookup(_keys(set(names)), False, False)

    def definers(self, names):
        return self._lookup(_keys(set(names)), True, False)


def _receipt(path):
    return store._local(path.with_suffix(".sha256"))


def load(state, generation):
    """A missing, damaged or stale reference cache cannot narrow resolution."""
    try:
        path = store._local(state / DB)
        if not generation or not path.is_file():
            return None
        checksum = _receipt(path).read_text(encoding="ascii")
        if digest(path) != checksum:
            return None
        with closing(store._open(path, "ro")) as db:
            _check(db, generation)
        return Index(path, generation, checksum)
    except _ERRORS:
        return None


def _create(db):
    db.execute("CREATE TABLE receipt(version INTEGER, generation TEXT)")
    db.execute("CREATE TABLE files(id INTEGER PRIMARY KEY, path TEXT NOT NULL UNIQUE)")
    db.execute("""CREATE TABLE postings(file INTEGER, kind INTEGER, term TEXT,
                  PRIMARY KEY(file,kind,term)) WITHOUT ROWID""")


def aliases(node):
    """Index every claimant before Graphify removes ambiguous aliases."""
    from graphify.build import _alias_index, _normalize_id
    key = node.get("id")
    if not key or not node.get("source_file"):
        return set()
    return {_normalize_id(key), *_alias_index([(key, node)])}


def _update(db, root, files, nodes, selected, claims):
    definitions = defaultdict(set)
    spellings = defaultdict(set)
    for node in nodes:
        name = node.get("source_file")
        if name in selected:
            definitions[name].update(symbols([node]))
            spellings[name].update(aliases(node))
    for name in sorted(selected):
        db.execute("DELETE FROM postings WHERE file=(SELECT id FROM files WHERE path=?)", (name,))
        db.execute("DELETE FROM files WHERE path=?", (name,))
        if name not in files or not files[name]["code"]:
            continue
        path = root / name
        if (PureWindowsPath(name).anchor or "\\" in name or set(name.split("/")) & {"", ".", ".."}
                or path.resolve() != path):
            raise ValueError("non-local reference source")
        data = path.read_bytes()
        if hashlib.sha256(data).hexdigest() != files[name]["digest"]:
            raise ValueError("source changed while indexing references")
        key = db.execute("INSERT INTO files(path) VALUES(?)", (name,)).lastrowid
        labels = definitions[name] | path_symbols([name])
        extra = () if claims is None else claims[name]
        for kind, terms in enumerate((tokens(data), labels, *extra)):
            db.executemany("INSERT INTO postings VALUES(?,?,?)", ((key, kind, t) for t in sorted(terms)))
        db.executemany("INSERT INTO postings VALUES(?,?,?)", ((key, ALIAS, t) for t in sorted(spellings[name])))


def publish(root, state, generation, files, nodes, *, previous=None, changed=None, claims=None):
    """Publish after graph commit under the same writer lock.

    A patch supplies every replaced/deleted path and all new nodes for those
    paths. A rebuild supplies all nodes. If interrupted between transactions,
    generation and checksum checks force a full resolution on the next edit.
    """
    temp = None
    try:
        state.mkdir(parents=True, exist_ok=True)
        path = store._local(state / DB)
        receipt = _receipt(path)
        if not generation or any(path.with_name(path.name + suffix).exists()
                                 for suffix in ("-journal", "-wal", "-shm")):
            return False
        if changed is None:
            handle, name = tempfile.mkstemp(dir=state, prefix=DB + ".")
            temp = Path(name)
            os.close(handle)
        elif previous is None or previous.path != path or digest(path) != previous.checksum:
            return False
        with closing(store._open(temp or path, "rw")) as db, db:
            db.execute("BEGIN IMMEDIATE")
            if temp:
                _create(db)
            else:
                _check(db, previous.generation)
            _update(db, root, files, nodes, set(files if temp else changed), claims)
            if temp:
                # A leading kind column can turn a lookup for even five paths
                # into a scan of every occurrence in that category.
                db.execute("CREATE INDEX by_name ON postings(term,kind,file)")
            db.execute("DELETE FROM receipt")
            db.execute("INSERT INTO receipt VALUES(?,?)", (_VERSION, generation))
        if temp:
            os.replace(temp, path)
        write_atomic(receipt, digest(path))
        return True
    except _ERRORS:
        return False
    finally:
        if temp:
            temp.unlink(missing_ok=True)
