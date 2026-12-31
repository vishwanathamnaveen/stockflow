"""Revision-bound graph queries. Imported references are never calls.

Import into the same local SQLite transaction as the source snapshot. The
digest-checked index owns immutable symbol postings. Only the validated links
depend on current source availability. No provider writes to the source tree.
"""

from collections import Counter, defaultdict
from hashlib import sha256
import json
import re
import sqlite3


# Changes to parsing, symbol identity or link validation require a new import.
_IMPORT_VERSION = 2
_NAME = re.compile(r"[^\W\d]\w*")


def _scip(data, descriptor):
    from google.protobuf import descriptor_pb2, descriptor_pool, message_factory
    from google.protobuf.message import DecodeError

    try:
        pool = descriptor_pool.DescriptorPool()
        for file in descriptor_pb2.FileDescriptorSet.FromString(descriptor).file:
            pool.Add(file)
        index = message_factory.GetMessageClass(
            pool.FindMessageTypeByName("scip.Index")
        ).FromString(data)
    except DecodeError as error:
        raise ValueError("invalid SCIP binary") from error
    for doc in index.documents:
        for occ in doc.occurrences:
            if not occ.symbol:
                continue
            if occ.HasField("single_line_range"):
                line = occ.single_line_range.line
            elif occ.HasField("multi_line_range"):
                line = occ.multi_line_range.start_line
            elif len(occ.range) in (3, 4):
                line = occ.range[0]
            else:
                continue
            yield doc.relative_path, line + 1, occ.symbol, bool(occ.symbol_roles & 1)


def _read(root, name):
    path = (root / name).resolve()
    if not path.is_relative_to(root.resolve()) or not path.is_file():
        raise ValueError("invalid provider path")
    return path.read_bytes()


def _verified(root, cfg):
    # A cached import never dispenses with verification of the supplied files.
    raw = _read(root, cfg["path"])
    meta = json.loads(_read(root, cfg["metadata"]))
    if (
        meta["version"] != 1
        or not cfg["toolchain"]
        or meta["toolchain"] != cfg["toolchain"]
        or meta["sha256"] != sha256(raw).hexdigest()
        or not isinstance(meta["files"], dict)
    ):
        raise ValueError("invalid provenance")
    descriptor = None
    if cfg["kind"] == "scip":
        descriptor = _read(root, cfg["descriptor"])
        if sha256(descriptor).hexdigest() != meta["descriptor_sha256"]:
            raise ValueError("descriptor changed")
    fingerprint = sha256(
        json.dumps([_IMPORT_VERSION, cfg["kind"], meta], sort_keys=True).encode()
    ).hexdigest()
    return fingerprint, meta["files"], raw, descriptor


def _schema(db):
    # executescript would commit the enclosing retrieval snapshot.
    if db.execute(
        "SELECT 1 FROM sqlite_master WHERE type='table' AND name='provider_state'"
    ).fetchone():
        return
    for ddl in (
        """CREATE TABLE IF NOT EXISTS provider_state(
           kind TEXT PRIMARY KEY, fingerprint TEXT, stats TEXT)""",
        """CREATE TABLE IF NOT EXISTS provider_docs(
           kind TEXT, file_id INTEGER, path TEXT, active INTEGER, symbols TEXT,
           PRIMARY KEY(kind,file_id)) WITHOUT ROWID""",
        """CREATE TABLE IF NOT EXISTS provider_symbols(
           id INTEGER PRIMARY KEY, kind TEXT, scope TEXT, symbol TEXT,
           postings TEXT, stats TEXT, UNIQUE(kind,scope,symbol))""",
        """CREATE TABLE IF NOT EXISTS provider_edges(
           kind TEXT, file_id INTEGER, line INTEGER, peer INTEGER, target INTEGER,
           label TEXT, incoming INTEGER, symbol_id INTEGER)""",
        """CREATE INDEX IF NOT EXISTS provider_source ON
           provider_edges(kind,file_id,line)""",
        """CREATE INDEX IF NOT EXISTS provider_symbol ON provider_edges(symbol_id)""",
    ):
        db.execute(ddl)


class _Reference(list):
    """The original six positional fields plus a provider-qualified identity."""

    def __init__(self, values, identity):
        super().__init__(values)
        self.identity = identity


class _Index:
    def __init__(self, snap, kind):
        self.snap, self.db, self.kind = snap, snap.db, kind
        self.names = []
        self.ids = {}
        self.active = set()

    def _build_links(self, sid, symbol, postings, sources):
        """Validate both endpoints. Never turn a stale ambiguity into a match."""
        stats = Counter()
        definitions, uses = set(), set()
        for fid, line, definition in postings:
            if definition:
                definitions.add((fid, line))
            if fid not in self.active:
                stats["skipped"] += 1
                continue
            if not 1 <= line <= self.snap.index.docs[self.names[fid]][1]:
                raise ValueError("invalid location")
            stats["definitions" if definition else "references"] += 1
            if not definition:
                uses.add((fid, line))
        if not uses:
            return stats
        if len(definitions) != 1 or next(iter(definitions))[0] not in self.active:
            stats["unresolved"] += len(uses)
            return stats

        def tokens(fid, line):
            if fid not in sources:
                sources[fid] = self.snap.docs[self.names[fid]].splitlines()
            return set(_NAME.findall(sources[fid][line - 1]))

        home, origin = next(iter(definitions))
        names = tokens(home, origin)
        label = next((s for s in reversed(_NAME.findall(symbol)) if s in names), None)
        if not label:
            stats["unresolved"] += len(uses)
            return stats
        # Preserve located occurrences in the index. Budget distinct peers
        # at query time, so a frequently referenced symbol stays discoverable.
        edges = []
        for peer, n in sorted(uses):
            if peer == home:
                stats["same_file"] += 1
                continue
            if label not in tokens(peer, n):
                stats["unresolved"] += 1
                continue
            edges.append((self.kind, home, origin, peer, n, label, 1, sid))
            edges.append((self.kind, peer, n, home, origin, label, 0, sid))
        if edges:
            self.db.executemany(
                "INSERT INTO provider_edges VALUES(?,?,?,?,?,?,?,?)", edges
            )
            stats["linked"] += len(edges) // 2
        return stats

    def _import(self, rows, valid):
        db = self.db
        for table in ("provider_edges", "provider_symbols", "provider_docs"):
            db.execute(f"DELETE FROM {table} WHERE kind=?", (self.kind,))
        by_symbol = defaultdict(list)
        for path, line, identity, definition in rows:
            if (
                not isinstance(identity, str)
                or not identity
                or type(line) is not int
                or type(definition) is not bool
                or not isinstance(path, str)
            ):
                raise ValueError("invalid occurrence")
            fid = self.ids.setdefault(path, len(self.ids))
            scope = path if identity.startswith("local ") else ""
            by_symbol[scope, identity].append((fid, line, definition))
        self.names = list(self.ids)
        self.active = {fid for path, fid in self.ids.items() if path in valid}
        sources, members, stats = {}, defaultdict(list), Counter()
        for (scope, symbol), postings in by_symbol.items():
            sid = db.execute(
                "INSERT INTO provider_symbols(kind,scope,symbol,postings) VALUES(?,?,?,?)",
                (self.kind, scope, symbol, json.dumps(postings)),
            ).lastrowid
            for fid in {row[0] for row in postings}:
                members[fid].append(sid)
            counts = self._build_links(sid, symbol, postings, sources)
            stats.update(counts)
            db.execute(
                "UPDATE provider_symbols SET stats=? WHERE id=?", (json.dumps(counts), sid)
            )
        db.executemany(
            "INSERT INTO provider_docs VALUES(?,?,?,?,?)",
            (
                (self.kind, fid, name, fid in self.active, json.dumps(members[fid]))
                for name, fid in self.ids.items()
            ),
        )
        return stats

    def _refresh(self, valid, stats):
        """Rebuild only identities touching changed, removed or restored endpoints."""
        db, dirty, sources = self.db, set(), {}
        documents = db.execute(
            "SELECT file_id,path,active FROM provider_docs WHERE kind=? ORDER BY file_id",
            (self.kind,),
        ).fetchall()
        for fid, path, active in documents:
            if fid != len(self.names):
                raise ValueError("invalid provider documents")
            self.ids[path] = fid
            self.names.append(path)
            if path in valid:
                self.active.add(fid)
            if active != (path in valid):
                (symbols,) = db.execute(
                    "SELECT symbols FROM provider_docs WHERE kind=? AND file_id=?",
                    (self.kind, fid),
                ).fetchone()
                dirty.update(json.loads(symbols))
                db.execute(
                    "UPDATE provider_docs SET active=? WHERE kind=? AND file_id=?",
                    (path in valid, self.kind, fid),
                )
        for sid in sorted(dirty):
            symbol, postings, previous = db.execute(
                "SELECT symbol,postings,stats FROM provider_symbols WHERE kind=? AND id=?",
                (self.kind, sid),
            ).fetchone()
            db.execute("DELETE FROM provider_edges WHERE symbol_id=?", (sid,))
            counts = self._build_links(sid, symbol, json.loads(postings), sources)
            stats.subtract(json.loads(previous))
            stats.update(counts)
            db.execute(
                "UPDATE provider_symbols SET stats=? WHERE id=?", (json.dumps(counts), sid)
            )
        return len(dirty)

    def load(self, root, cfg):
        fingerprint, files, raw, descriptor = _verified(root, cfg)
        valid = {
            p for p, digest in self.snap.hashes.items() if files.get(p) == digest
        }
        _schema(self.db)
        found = self.db.execute(
            "SELECT stats FROM provider_state WHERE kind=? AND fingerprint=?",
            (self.kind, fingerprint),
        ).fetchone()
        if found:
            stats = Counter(json.loads(found[0]))
            changed = self._refresh(valid, stats)
        else:
            rows = (
                _scip(raw, descriptor)
                if self.kind == "scip"
                else json.loads(raw)["occurrences"]
            )
            stats = self._import(rows, valid)
            changed = None
        if not found or changed:
            self.db.execute(
                "INSERT OR REPLACE INTO provider_state VALUES(?,?,?)",
                (self.kind, fingerprint, json.dumps(stats)),
            )
        coverage = dict(
            kind=self.kind,
            capabilities=["definitions", "references"],
            cached=bool(found),
            revalidated_symbols=changed,
        )
        for name in ("definitions", "references", "skipped", "unresolved", "linked", "same_file"):
            coverage[name] = stats[name]
        return fingerprint, coverage

    def locations(self, scope, symbol, definition):
        data = self.db.execute(
            "SELECT postings FROM provider_symbols WHERE kind=? AND scope=? AND symbol=?",
            (self.kind, scope, symbol),
        ).fetchone()
        if not data:
            return []
        return [
            (self.names[fid], n)
            for fid, n, is_def in json.loads(data[0])
            if is_def == definition and fid in self.active
        ]

    def edges(self, path, line=None, radius=12, budget=None, direction=None):
        fid = self.ids.get(path)
        if fid not in self.active:
            return
        query = """SELECT line,label,peer,target,incoming,symbol_id,
                          abs(line - ?) AS distance
                   FROM provider_edges WHERE kind=? AND file_id=?"""
        args = [line or 0, self.kind, fid]
        if line is not None:
            query += " AND line BETWEEN ? AND ?"
            args.extend([line - radius, line + radius])
        if direction:
            if direction not in ("in", "out"):
                return
            query += " AND incoming=?"
            args.append(direction == "in")
        order = "distance,line,peer,target,symbol_id"
        if budget is not None:
            # Filter by line and direction first. Fetch one nearest location
            # per identity, then serve distinct peers before additional symbols.
            # Join the full identities only for the bounded result.
            query = f"""
                WITH nearby AS ({query}),
                     per_symbol AS (
                         SELECT *, ROW_NUMBER() OVER (
                             PARTITION BY peer,symbol_id,incoming ORDER BY {order}
                         ) AS occurrence FROM nearby
                     ),
                     per_peer AS (
                         SELECT *, ROW_NUMBER() OVER (
                             PARTITION BY peer ORDER BY {order}
                         ) AS position FROM per_symbol WHERE occurrence=1
                     )
                SELECT * FROM per_peer ORDER BY position,{order} LIMIT ?"""
            args.append(budget)
            order = "position," + order
        query = f"""SELECT e.line,e.label,e.peer,e.target,e.incoming,s.scope,s.symbol
                    FROM ({query}) AS e JOIN provider_symbols s ON e.symbol_id=s.id
                    ORDER BY {order}"""
        for n, label, peer, target, incoming, scope, symbol in self.db.execute(query, args):
            if peer in self.active:
                kind = ("in:" if incoming else "out:") + self.kind + "_reference"
                yield _Reference(
                    [n, label, self.names[peer], target, label, kind],
                    (self.kind, scope, symbol),
                )


class Graph:
    """Composite provider. The local graph remains available for partial coverage."""

    def __init__(self, snap):
        self.snap = snap
        self.local = snap.edges.local if isinstance(snap.edges, Graph) else snap.edges
        self.base = snap.edges.base if isinstance(snap.edges, Graph) else snap.epoch
        self.coverage = []
        self.indexes = {}
        self.revision = self.base

    def _locations(self, symbol, definition):
        if len(symbol) != 3 or symbol[0] not in self.indexes:
            return []
        return self.indexes[symbol[0]].locations(symbol[1], symbol[2], definition)

    def resolve(self, symbol):
        if isinstance(symbol, tuple):
            return self._locations(symbol, True)
        if hasattr(self.snap.definitions, "locations"):
            return self.snap.definitions.locations(symbol)
        return list(self.snap.definitions[symbol].items())

    def refs(self, symbol):
        if isinstance(symbol, tuple):
            return self._locations(symbol, False)
        return [(p, n) for p, ns in self.snap.references[symbol].items() for n in ns]

    def source_spans(self, path, line, symbol):
        from retrieval import _span

        return _span(path, self.snap.docs[path].splitlines(), line, symbol)

    def _edges(self, path, line=None, radius=12, budget=None, direction=None, kinds=None):
        for edge in self.local[path]:
            if line is None or abs(edge[0] - line) <= radius:
                yield edge
        for kind, index in self.indexes.items():
            if kinds is None or kind + "_reference" in kinds:
                yield from index.edges(path, line, radius, budget, direction)

    def neighbors(self, path, direction=None, kinds=None, budget=64, *, line=None, radius=12):
        """Prefer typed local edges and distinct peers over repeated references."""
        if budget <= 0:
            return []
        result, remaining, peers = [], [], set()
        for edge in self._edges(path, line, radius, budget, direction, kinds):
            if direction and not edge[-1].startswith(direction + ":"):
                continue
            if kinds is not None and edge[-1].split(":", 1)[-1] not in kinds:
                continue
            if edge[2] in peers:
                if len(remaining) < budget:
                    remaining.append(edge)
                continue
            peers.add(edge[2])
            result.append(edge)
            if len(result) == budget:
                return result
        return result + remaining[:budget - len(result)]

    def __getitem__(self, path):
        return list(self._edges(path))

    def __contains__(self, path):
        return next(self._edges(path), None) is not None


def attach(snap, root, configs):
    graph = Graph(snap)
    fingerprints = []
    for cfg in configs if isinstance(configs, list) else [None]:
        kind = cfg.get("kind") if isinstance(cfg, dict) else None
        if kind not in ("scip", "codegraph", "spannercg") or kind in graph.indexes:
            graph.coverage.append(dict(kind="unknown", unavailable=True))
            continue
        index = _Index(snap, kind)
        snap.db.execute("SAVEPOINT provider_import")
        try:
            fingerprint, coverage = index.load(root, cfg)
        except (
            OSError,
            ValueError,
            TypeError,
            KeyError,
            AttributeError,
            ImportError,
            OverflowError,
            sqlite3.DatabaseError,
        ):
            snap.db.execute("ROLLBACK TO provider_import")
            graph.coverage.append(dict(kind=kind, unavailable=True))
            fingerprints.append([kind, "unavailable"])
            continue
        finally:
            snap.db.execute("RELEASE provider_import")
        graph.indexes[kind] = index
        graph.coverage.append(coverage)
        fingerprints.append([kind, fingerprint])
    if fingerprints:
        # Source hashes already enter snap.epoch. Import timing, cache status
        # and mutation counters must never alter a repeat query's packet key.
        graph.revision = sha256(
            json.dumps([graph.base, fingerprints], sort_keys=True).encode()
        ).hexdigest()
    snap.epoch = graph.revision
    snap.provider = snap.edges = graph
