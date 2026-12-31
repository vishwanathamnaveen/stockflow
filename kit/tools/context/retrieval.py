"""Local, disposable source indexes and scoped read receipts. Never confer edit authority."""

from collections import defaultdict
from contextlib import closing, contextmanager
import hashlib
import json
import os
from pathlib import Path
import re
import sqlite3
from functools import lru_cache

import focus

VERSION = 5


def digest(data):
    return hashlib.sha256(data).hexdigest()


def _key(items):
    return digest(
        json.dumps(items, sort_keys=True, separators=(",", ":"), default=str).encode()
    )


def _directory(root):
    folder = root / "var/context/retrieval"
    if folder.resolve() != root.resolve() / "var/context/retrieval":
        raise ValueError("retrieval cache must be local and not redirected")
    folder.mkdir(parents=True, exist_ok=True, mode=0o700)
    return folder


def _links(graph, prefix, docs):
    """Retain only located, source-backed relationships, in both traversal directions."""
    nodes = {}
    for node in graph.get("nodes", []):
        path = (Path(prefix) / str(node.get("source_file") or "")).as_posix()
        label = (node.get("qualname") or node.get("label") or "").split(".")[-1]
        hit = re.match(r"L?(\d+)", str(node.get("source_location", "")))
        if path in docs and hit and label and node.get("id"):
            nodes[node["id"]] = (path, int(hit[1]), label)
    for link in graph.get("links", graph.get("edges", [])):
        kind = link.get("relation")
        if kind not in {
            "implements",
            "inherits",
            "calls",
            "dispatches_to",
            "indirect_call",
            "overrides",
        }:
            continue
        a, b = nodes.get(link.get("source")), nodes.get(link.get("target"))
        if a and b and a[0] != b[0]:
            yield a, b, kind


def _service_links(graph, docs):
    def endpoint(location, name):
        path, _, line = (location or "").rpartition(":")
        if path in docs and line.isdigit() and name:
            return path, int(line), name.split(".")[-1]

    apis = {api["id"]: api for api in graph.get("apis", []) if api.get("id")}
    for edge in graph.get("edges", []):
        api = apis.get(edge.get("api"), {})
        a = endpoint(edge.get("location"), edge.get("client"))
        b = endpoint(api.get("location"), api.get("operation_id"))
        if a and b:
            yield a, b, "consumer"


class _Postings:
    def __init__(self, db, kind):
        self.db, self.kind = db, kind

    def __getitem__(self, key):
        if self.kind == "edge":
            return [
                json.loads(r[0])
                for r in self.db.execute(
                    "SELECT data FROM links WHERE path=? ORDER BY data", (key,)
                )
            ]
        rows = self.db.execute(
            "SELECT files.path,postings.data FROM postings JOIN files ON files.rowid=postings.path WHERE kind=? AND name=? ORDER BY files.path",
            (self.kind, key),
        )
        if self.kind == "ref":
            rows = rows.fetchmany(17)
            if not 2 <= len(rows) <= 16:
                return {}
        return {path: json.loads(value) for path, value in rows}

    def __contains__(self, key):
        return bool(self[key])


class _Frequency:
    def __init__(self, db):
        self.db = db

    def __getitem__(self, key):
        return self.db.execute(
            "SELECT count(*) FROM postings WHERE kind='term' AND name=?", (key,)
        ).fetchone()[0]


@lru_cache(maxsize=1)
def _windows_journal_api():
    """Bind once, including pointer-sized handles on 64-bit Windows."""
    import ctypes as c

    kernel = c.WinDLL("kernel32", use_last_error=True)
    create = kernel.CreateFileW
    create.argtypes = [c.c_wchar_p, c.c_uint32, c.c_uint32, c.c_void_p, c.c_uint32, c.c_uint32, c.c_void_p]
    create.restype = c.c_void_p
    query = kernel.DeviceIoControl
    query.argtypes = [c.c_void_p, c.c_uint32, c.c_void_p, c.c_uint32,
                      c.c_void_p, c.c_uint32, c.POINTER(c.c_uint32), c.c_void_p]
    query.restype = c.c_int
    close = kernel.CloseHandle
    close.argtypes = [c.c_void_p]
    close.restype = c.c_int
    return create, query, close


def _windows_usn(path, inode):
    """Read a per-file NTFS change number, without opening a volume or enabling a journal."""
    import ctypes as c
    import struct

    create, query, close = _windows_journal_api()
    # GENERIC_READ, share read only (no active writer), OPEN_EXISTING, OPEN_REPARSE_POINT.
    handle = create(str(path), 0x80000000, 1, None, 3, 0x00200000, None)
    if handle in (None, c.c_void_p(-1).value):
        return None
    try:
        data, count = c.create_string_buffer(4096), c.c_uint32()
        # FSCTL_READ_FILE_USN_DATA, USN_RECORD_V2. Other record layouts, missing
        # journals and unsupported volumes must use the content path.
        if not query(handle, 0x900EB, None, 0, data, len(data), c.byref(count), None):
            return None
        size, version, file_id, usn = struct.unpack_from("<IH2xQ8xq", data)
        if (version == 2 and 60 <= size <= count.value <= len(data)
                and inode and file_id == inode and usn > 0):
            return usn
    finally:
        close(handle)


def _stamp(path):
    st = path.stat()
    if os.name == "nt":
        # st_ctime on Windows is creation time. A same-size edit can restore
        # mtime. Only reuse when the OS can independently identify the change.
        try:
            usn = _windows_usn(path, st.st_ino)
        except (AttributeError, OSError):
            return None
        if usn is None:
            return None
        return str(("usn2", st.st_dev, st.st_ino, st.st_size, st.st_mtime_ns, usn))
    return str((st.st_dev, st.st_ino, st.st_size, st.st_mtime_ns, st.st_ctime_ns))


def _schema(db):
    if db.execute("PRAGMA user_version").fetchone()[0] != VERSION:
        # This database is disposable. Read receipts live in a different file.
        db.executescript("""
        BEGIN IMMEDIATE;
        DROP TABLE IF EXISTS entries;
        DROP TABLE IF EXISTS files;
        DROP TABLE IF EXISTS postings;
        DROP TABLE IF EXISTS links;
        DROP TABLE IF EXISTS definitions;
        DROP TABLE IF EXISTS graphs;
        DROP TABLE IF EXISTS packets;
        COMMIT;
        """)
        db.execute("PRAGMA user_version=" + str(VERSION))
        db.execute("VACUUM")
    db.executescript("""
    CREATE TABLE IF NOT EXISTS files(path TEXT PRIMARY KEY, stamp TEXT, sha TEXT, lines INTEGER);
    CREATE TABLE IF NOT EXISTS postings(kind TEXT,name TEXT,path INTEGER,data TEXT,
      PRIMARY KEY(kind,name,path)) WITHOUT ROWID;
    CREATE INDEX IF NOT EXISTS by_path ON postings(path);
    CREATE TABLE IF NOT EXISTS links(owner TEXT,path TEXT,data TEXT);
    CREATE INDEX IF NOT EXISTS by_source ON links(path);
    CREATE TABLE IF NOT EXISTS graphs(owner TEXT PRIMARY KEY,stamp TEXT,sha TEXT);
    CREATE TABLE IF NOT EXISTS packets(id TEXT PRIMARY KEY,data TEXT);
    """)


class _Sources(dict):
    def __init__(self, root, hashes, provided):
        super().__init__(dict.fromkeys(hashes))
        self.root, self.hashes, self.provided = root, hashes, provided

    def __getitem__(self, name):
        if name not in self:
            raise KeyError(name)
        if super().__getitem__(name) is None:
            if self.provided is None and not (
                self.root / name
            ).resolve().is_relative_to(self.root):
                raise ValueError("source moved outside checkout")
            value = (
                self.provided[name]
                if self.provided is not None
                else (self.root / name).read_text(encoding="utf8")
            )
            if digest(value.encode()) != self.hashes[name]:
                raise RuntimeError("source changed during retrieval; retry")
            self[name] = value
        return super().__getitem__(name)


def _refresh(db, root, paths, provided, graphs, strict):
    from common import is_test_path

    old = {p: (stamp, sha, n) for p, stamp, sha, n in db.execute("SELECT * FROM files")}
    changed = set(old).difference(paths)
    for name in changed:
        db.execute(
            "DELETE FROM postings WHERE path=(SELECT rowid FROM files WHERE path=?)",
            (name,),
        )
        db.execute("DELETE FROM files WHERE path=?", (name,))
    for name in paths:
        file = root / name
        stamp = _stamp(file) if provided is None else ""
        if not strict and stamp and old.get(name, (None,))[0] == stamp:
            continue
        text = (
            provided[name]
            if provided is not None
            else next((v for _, v in focus.corpus(root, [name])), None)
        )
        if provided is None and stamp != _stamp(file):
            raise RuntimeError("source changed during indexing; retry")
        sha = digest(text.encode()) if text is not None else None
        if name in old and sha == old[name][1]:
            db.execute("UPDATE files SET stamp=? WHERE path=?", (stamp, name))
            continue
        changed.add(name)
        db.execute(
            "DELETE FROM postings WHERE path=(SELECT rowid FROM files WHERE path=?)",
            (name,),
        )
        db.execute("DELETE FROM files WHERE path=?", (name,))
        if text is None:
            continue
        idx = focus.Focus([(name, text)])
        fid = db.execute(
            "INSERT INTO files VALUES(?,?,?,?)", (name, stamp, sha, idx.docs[name][1])
        ).lastrowid
        db.executemany(
            "INSERT INTO postings VALUES('term',?,?,?)",
            (
                (word, fid, json.dumps(v[name]))
                for word, v in idx.postings.items()
                if not is_test_path(name)
            ),
        )
        refs = {}
        for n, line in enumerate(text.splitlines(), 1):
            for key in focus._IDENTIFIER.findall(line):
                refs[key] = n
        db.executemany(
            "INSERT INTO postings VALUES('ref',?,?,?)",
            ((key, fid, json.dumps([line])) for key, line in refs.items()),
        )
    files = {
        p: (sha, n)
        for p, sha, n in db.execute("SELECT path,sha,lines FROM files ORDER BY path")
    }
    previous = dict((o, (s, h)) for o, s, h in db.execute("SELECT * FROM graphs"))
    current = {}
    for prefix, path in graphs:
        owner = _key([prefix, str(path)])
        stamp = _stamp(path)
        if not strict and stamp and previous.get(owner, (None,))[0] == stamp:
            current[owner] = previous[owner][1]
            continue
        data = path.read_bytes()
        if stamp != _stamp(path):
            raise RuntimeError("graph changed during indexing; retry")
        current[owner] = digest(data)
        db.execute(
            "INSERT OR REPLACE INTO graphs VALUES(?,?,?)",
            (owner, stamp, current[owner]),
        )
    # Graph shards are independently versioned. Source edits invalidate the
    # owning shard and cross-service links until refreshed graph data is present.
    dirty = {o for o in previous if o not in current or previous[o][1] != current[o]}
    dirty.update(set(current) - set(previous))
    for prefix, path in graphs:
        if changed and (
            not prefix
            or prefix == "."
            or any(p.startswith(prefix + "/") for p in changed)
        ):
            dirty.add(_key([prefix, str(path)]))
    if dirty:
        for owner in dirty:
            db.execute("DELETE FROM links WHERE owner=?", (owner,))
            if owner not in current:
                db.execute("DELETE FROM graphs WHERE owner=?", (owner,))
        # Definitions depend on the full set of shards. Keep them per owner.
        for owner in dirty:
            db.execute("DELETE FROM definitions WHERE owner=?", (owner,))
        for prefix, path in graphs:
            owner = _key([prefix, str(path)])
            if owner not in dirty:
                continue
            data = path.read_bytes()
            if digest(data) != current[owner]:
                raise RuntimeError("graph changed during retrieval; retry")
            graph = json.loads(data)
            if prefix is not None:
                for node in graph.get("nodes", []):
                    name = (
                        Path(prefix) / str(node.get("source_file") or "")
                    ).as_posix()
                    label = (node.get("qualname") or "").split(".")[-1]
                    hit = re.match(r"L?(\d+)", str(node.get("source_location", "")))
                    if name in files and hit and label:
                        db.execute(
                            "INSERT INTO definitions VALUES(?,?,?,?)",
                            (owner, label, name, int(hit[1])),
                        )
            edges = (
                _links(graph, prefix, files)
                if prefix is not None
                else _service_links(graph, files)
            )
            for a, b, kind in edges:
                for src, dst in ((a, b), (b, a)):
                    db.execute(
                        "INSERT INTO links VALUES(?,?,?)",
                        (
                            owner,
                            src[0],
                            json.dumps(
                                [
                                    src[1],
                                    src[2],
                                    *dst,
                                    ("out:" if src == a else "in:") + kind,
                                ]
                            ),
                        ),
                    )
    return files, current, changed, dirty


class _Definitions:
    def __init__(self, db):
        self.db = db

    def __getitem__(self, key):
        return dict(
            self.db.execute(
                "SELECT path,min(line) FROM definitions WHERE name=? GROUP BY path",
                (key,),
            )
        )

    def __contains__(self, key):
        return bool(self[key])

    def ambiguous(self, key):
        locations = self.db.execute(
            "SELECT DISTINCT path,line FROM definitions WHERE name=? LIMIT 2", (key,)
        )
        return len(locations.fetchall()) > 1

    def locations(self, key, limit=-1):
        """Keep different overloads, even when they share one source path."""
        return self.db.execute(
            "SELECT DISTINCT path,line FROM definitions WHERE name=? ORDER BY path,line LIMIT ?",
            (key, limit),
        ).fetchall()


@contextmanager
def snapshot(root, sources, graphs=(), *, paths=None, revision="", strict=False):
    root = root.resolve()
    supplied = dict(sources) if paths is None else None

    @lru_cache(maxsize=None)
    def local(directory):
        return directory == root or (
            directory != directory.parent
            and not directory.is_symlink()
            and local(directory.parent)
        )

    def safe(path):
        return (
            not path.is_absolute()
            and ".." not in path.parts
            and local((root / path).parent)
            and not (root / path).is_symlink()
            and (root / path).is_file()
        )

    names = (
        set(supplied) if supplied is not None else {p for p in paths if safe(Path(p))}
    )
    graphs = [
        (prefix, path)
        for prefix, path in graphs
        if path.is_file() and path.resolve().is_relative_to(root)
    ]
    path = _directory(root) / "index.sqlite"
    if path.is_symlink():
        raise ValueError("refusing redirected index")
    with closing(sqlite3.connect(path, timeout=30)) as db:
        db.execute("PRAGMA trusted_schema=OFF")
        try:
            db.execute("PRAGMA journal_mode=WAL")
        except sqlite3.DatabaseError as e:
            if getattr(e, "sqlite_errorcode", None) != sqlite3.SQLITE_NOTADB:
                raise
            db.close()
            path.unlink()
            with snapshot(
                root,
                supplied.items() if supplied is not None else (),
                graphs,
                paths=None if supplied is not None else names,
                revision=revision,
                strict=strict,
            ) as snap:
                yield snap
            return
        _schema(db)
        db.execute(
            "CREATE TABLE IF NOT EXISTS definitions(owner TEXT,name TEXT,path TEXT,line INTEGER)"
        )
        db.execute("CREATE INDEX IF NOT EXISTS by_symbol ON definitions(name)")
        db.execute("BEGIN IMMEDIATE")
        files, graph_hashes, changed, dirty = _refresh(
            db, root, names, supplied, graphs, strict
        )
        snap = object.__new__(focus.SourceSnapshot)
        snap.hashes = {p: v[0] for p, v in files.items()}
        snap.epoch = _key([VERSION, revision, snap.hashes, graph_hashes])
        snap.docs = _Sources(root, snap.hashes, supplied)
        snap.index = focus.Focus([])
        snap.index.docs = {
            p: (set(focus.words(Path(p).stem)), n) for p, (_, n) in files.items()
        }
        snap.index.df = _Frequency(db)
        snap.index.postings = _Postings(db, "term")
        snap.references = _Postings(db, "ref")
        snap.edges = _Postings(db, "edge")
        snap.definitions = _Definitions(db)
        snap.changed = sorted(changed)
        snap.reused = not changed and not dirty
        snap.db = db
        if changed or dirty:
            db.execute("DELETE FROM packets")
        yield snap
        if supplied is None:
            for name, stamp in db.execute("SELECT path,stamp FROM files"):
                path = root / name
                if _stamp(path) != stamp or (not stamp and (
                        not path.resolve().is_relative_to(root)
                        or digest(path.read_text(encoding="utf8").encode()) != snap.hashes[name])):
                    raise RuntimeError("source changed during retrieval; retry")
        for prefix, file in graphs:
            owner = _key([prefix, str(file)])
            stamp = _stamp(file)
            if db.execute(
                "SELECT stamp FROM graphs WHERE owner=?", (owner,)
            ).fetchone() != (stamp,) or (not stamp and (
                    not file.resolve().is_relative_to(root) or digest(file.read_bytes()) != graph_hashes[owner])):
                raise RuntimeError("graph changed during retrieval; retry")
        db.commit()


@contextmanager
def checkout(root, *, strict=False):
    from common import (
        code_targets,
        service_dir,
        rel,
        product_paths,
        has_git,
        git,
        head_commit,
    )

    graphs = [
        (rel(service_dir(k)), service_dir(k) / "graphify-out/graph.json")
        for k in code_targets()
    ]
    graphs.append((None, root / "graphs/service-graph.json"))
    from common import build_config_hash, registry, brownfield_config, write_atomic

    rev = head_commit()
    if has_git():

        def inventory():
            flags = ["--cached"]
            if (brownfield_config().get("retrieval") or {}).get(
                "include_untracked"
            ) is True:
                flags += ["--others", "--exclude-standard"]
            raw = git("ls-files", "-z", *flags)
            if not raw:
                raise RuntimeError("empty repository inventory; check Git access")
            return raw

        listing = inventory()
        key = _key(
            [
                VERSION,
                rev,
                listing,
                build_config_hash(),
                registry(),
                brownfield_config(),
            ]
        )
        cache = _directory(root) / "inventory.json"
        try:
            saved = (
                json.loads(cache.read_text(encoding="utf8"))
                if not cache.is_symlink()
                else {}
            )
        except (OSError, ValueError):
            saved = {}
        allowed = set(listing.split("\0")) - {""}
        if (
            not strict
            and saved.get("key") == key
            and saved.get("digest") == _key(saved.get("paths"))
        ):
            names = allowed.intersection(saved["paths"])
        else:
            names = product_paths(include_service_config=False) & allowed
            ordered = sorted(names)
            write_atomic(
                cache, json.dumps(dict(key=key, paths=ordered, digest=_key(ordered)))
            )
    else:
        names = product_paths(include_service_config=False)
    with snapshot(root, (), graphs, paths=names, revision=rev, strict=strict) as snap:
        configs = (brownfield_config().get("retrieval") or {}).get("providers", [])
        configure(snap, root, configs)
        yield snap
        if head_commit() != rev or (has_git() and inventory() != listing):
            raise RuntimeError("revision changed during retrieval; retry")


def configure(snap, root, configs):
    """Leave conditional indexes completely unopened until there is a concrete gap."""
    import providers
    entries = configs if isinstance(configs, list) else [None]
    snap.deferred = [c for c in entries if isinstance(c, dict)
                     and c.get("activation") == "conditional"]
    snap.eager = [c for c in entries if c not in snap.deferred]
    snap.provider_root = root
    providers.attach(snap, root, snap.eager)
    snap.local_provider = snap.provider


def _gap(snap, rows):
    """A reference can disambiguate a named anchor or supply a missing link."""
    if not rows:
        return None  # No source anchor from which to resolve a symbol.
    from common import is_test_path
    for row in focus.locations(rows[:4]):
        symbol = row.get("via")
        if not symbol:
            continue
        if hasattr(snap.definitions, "locations"):
            declarations = snap.definitions.locations(symbol, 33)
        else:
            declarations = list(snap.definitions.get(symbol, {}).items())
        # Test doubles do not create production ambiguity. If every concrete
        # peer is already surfaced and independently corroborated, avoid
        # opening the optional graph. Same-file overloads still need identity.
        prod = [p for p, _ in declarations if not is_test_path(p)]
        if len(prod) <= 1 and len(declarations) < 33:
            continue
        covered = {r.get("file") for r in rows if any(
            tag in {"definition:" + symbol, "operation:" + symbol, "endpoint:" + symbol}
            for tag in r.get("evidence", []))}
        if len(declarations) >= 33 or len(set(prod)) < len(prod) or not set(prod) <= covered:
            return "ambiguous definition"
    peers = defaultdict(set)
    for row in rows:
        for tag in row.get("evidence", []):
            if tag.startswith(("graph:", "endpoint:", "shared:")):
                return None
            if tag.startswith(("exchange:", "operation:")):
                peers[tag].add(row.get("file"))
                if len(peers[tag]) >= 2:
                    return None
    return "missing dependency evidence"


def evidence(snap, task_id, functional, mode, config, *, lookup=False):
    """Advisory results only. Mandatory semantic checks always run independently."""
    if not getattr(snap, "deferred", None):
        return _packet(snap, task_id, functional, mode, config, lookup)
    import providers
    # Multiple tasks may reuse one open snapshot. Never use an earlier task's
    # optional graph to decide whether the next task needs that graph.
    snap.provider = snap.edges = snap.local_provider
    snap.epoch = snap.local_provider.revision
    base, hit = _packet(snap, task_id, functional, mode, config, lookup)
    if base is None:
        return None, False
    reason = _gap(snap, base["rows"])
    if not reason:
        return dict(base, activation="skipped"), hit
    providers.attach(snap, snap.provider_root, [*snap.eager, *snap.deferred])
    if not (set(snap.provider.indexes) - set(snap.local_provider.indexes)):
        snap.epoch = snap.local_provider.revision
        snap.provider.revision = snap.epoch
        return dict(base, activation="unavailable"), hit
    enriched, reused = _packet(snap, task_id, functional, mode, config, lookup, base)
    return (dict(enriched, activation=reason) if enriched else None), reused


def _packet(snap, task_id, functional, mode, config, lookup, base=None):
    import focus_runtime as runtime

    snap.encoder_key = runtime.identity() if mode != "off" else None
    index = runtime.index_id() if mode != "off" else None
    runtime.refresh(snap.encoder_key, index)
    key = _key(
        [
            "focus-v5",
            base["digest"] if base else None,
            snap.epoch,
            task_id,
            functional,
            mode,
            config,
            snap.encoder_key,
            index,
        ]
    )
    hit = snap.db.execute("SELECT data FROM packets WHERE id=?", (key,)).fetchone()
    if hit:
        try:
            entry = json.loads(hit[0])
            if entry["epoch"] == snap.epoch and entry["digest"] == _key(
                [key, entry["rows"], entry["search"]]
            ):
                return entry, True
        except (KeyError, TypeError, ValueError):
            pass
        snap.db.execute("DELETE FROM packets WHERE id=?", (key,))
    if lookup:
        return None, False
    if base is None:
        rows, reason = focus.shortlist(snap, functional, mode)
    else:
        # Keep the verified local ranking and vector results. Resolve only
        # missing links, without a second lexical scan or embedding pass.
        rows = focus.extend_references(snap, functional, base["rows"])
        reason = base["search"]
    data = dict(
        epoch=snap.epoch, rows=rows, search=reason, digest=_key([key, rows, reason])
    )
    if reason in ("lexical+links", "semantic off") or (
        snap.encoder_key
        and reason in ("semantic", "semantic index", "semantic rerank")
        and index == runtime.index_id()
    ):
        snap.db.execute(
            "INSERT OR REPLACE INTO packets VALUES(?,?)", (key, json.dumps(data))
        )
    return data, False


def _span(path, lines, n, symbol):
    from common import _adapters, language_of

    py, ts = _adapters()
    language = language_of(path)
    if language:
        try:
            symbols = (py if language == "python" else ts).extract(
                "\n".join(lines), language
            )["symbols"]
        except (SyntaxError, ts.Unsupported, ImportError):
            symbols = []
        matches = [s for s in symbols if s["start"] <= n <= s["end"]]
        if matches:
            s = min(
                matches, key=lambda s: (s["qualname"] != symbol, s["end"] - s["start"])
            )
            return s["start"], s["end"], s["qualname"], "symbol"
    return max(1, n - 3), min(len(lines), n + 6), symbol, "excerpt"


def render(data):
    return json.dumps(data, ensure_ascii=False, separators=(",", ":"))


def source_view(snap, rows, query, budget, ledger=None, offset=0):
    """Conservative UTF-8 byte ceiling for byte-based tokenizers. No silent clipping."""
    from common import is_test_path

    candidates = []
    for token in dict.fromkeys(re.findall(r"[^\W\d]\w*(?:\.\w+)*", query)):
        leaf = token.split(".")[-1]
        if (
            "." not in token
            and "_" not in token
            and not any(ch.isupper() for ch in leaf[1:])
        ):
            continue
        definitions = (snap.definitions.locations(leaf, 48) if hasattr(snap.definitions, "locations")
                       else snap.definitions[leaf].items())
        for path, line in definitions:
            candidates.append(dict(file=path, line=line, via=token, kind="named"))
    rows = list(focus.locations(rows))
    candidates.extend(rows)
    # Preserve the originating edge and direction, without inferring a call
    # from a plain identifier match.
    for row in rows:
        origin = row["file"]
        for line, label, peer, n, symbol, relation in focus.nearby(snap, origin, row["line"], 6):
            if (
                abs(line - row["line"]) <= 6
                and peer in snap.docs
                and label == row.get("via")
            ):
                candidates.append(
                    dict(
                        file=peer,
                        line=n,
                        via=symbol,
                        evidence=[relation, origin, line],
                        kind="test" if is_test_path(peer) else "boundary",
                    )
                )
                if len(candidates) >= 48:
                    break
        if len(candidates) >= 48:
            break
    for row in rows:
        symbol = row.get("via", "")
        if not symbol:
            continue
        for path, locs in snap.references[symbol].items():
            candidates.append(
                dict(
                    file=path,
                    line=locs[-1],
                    via=symbol,
                    evidence=["reference", row["file"], row["line"]],
                    kind="test" if is_test_path(path) else "reference",
                )
            )
    groups = defaultdict(list)
    seen = set()
    for row in candidates:
        p, n = row["file"], row["line"]
        if p not in snap.docs or not isinstance(n, int):
            continue
        lines = snap.docs[p].splitlines()
        if not 1 <= n <= len(lines):
            continue
        symbol = row.get("via", "")
        a, b, name, shape = _span(p, lines, n, symbol)
        if (p, a, b) in seen:
            continue
        kind = row.get("kind") or (
            "test" if is_test_path(p) else "boundary" if symbol else "support"
        )
        if kind not in ("named", "boundary", "support", "test", "reference"):
            kind = "support"
        if kind == "named" and (
            shape != "symbol" or (name != symbol and name.split(".")[-1] != symbol)
        ):
            continue
        seen.add((p, a, b))
        for lo, hi in ledger.unread(p, a, b, snap.hashes[p]) if ledger else [(a, b)]:
            groups[kind].append(
                dict(
                    file=p,
                    lines=[lo, hi],
                    symbol=name,
                    role=kind,
                    shape=shape if (a, b) == (lo, hi) else "remainder",
                    sha256=snap.hashes[p],
                    evidence=row.get("evidence", []),
                    text="\n".join(lines[lo - 1 : hi]),
                )
            )
    ordered = groups.pop("named", [])
    while any(groups.values()):
        for role in ("boundary", "test", "support", "reference"):
            if groups[role]:
                ordered.append(groups[role].pop(0))
    view = dict(
        advisory=True,
        epoch=snap.epoch,
        candidates=len(ordered),
        source=[],
        omitted=[],
        next=None,
    )

    def fits():
        return len(render(view).encode()) + 1 <= budget

    for i, entry in enumerate(ordered[offset:], offset):
        view["source"].append(entry)
        if len(render(view).encode()) + 48 <= budget:
            continue
        view["source"].pop()
        view["omitted"].append([i, entry["file"], entry["lines"]])
        if len(render(view).encode()) + 48 > budget:
            view["omitted"].pop()
            view["next"] = i if i > offset else i + 1
            if i == offset:
                view["omitted"].append(i)
            break
    if not fits():
        raise ValueError("increase the source budget")
    return view


class Ledger:
    """Receipts are private to one live context. Never infer a read from a suggestion."""

    def __init__(self, root, session, task):
        self.root = root.resolve()
        if not session or not session.strip():
            raise ValueError("a live session identifier is required")
        self.session = _key([str(self.root), session])
        self.task = task
        self.path = _directory(root) / "reads.sqlite"
        if self.path.is_symlink():
            raise ValueError("refusing redirected ledger")
        with closing(sqlite3.connect(self.path)) as db:
            db.execute(
                "CREATE TABLE IF NOT EXISTS spans(id TEXT,hash TEXT,lo INTEGER,hi INTEGER,PRIMARY KEY(id,hash,lo,hi))"
            )
            db.execute(
                "CREATE TABLE IF NOT EXISTS reads(id TEXT PRIMARY KEY, hash TEXT)"
            )
            db.commit()

    def unread(self, path, first, last, sha):
        key = _key([self.session, self.task, str(Path(path))])
        with closing(sqlite3.connect(self.path)) as db:
            intervals = db.execute(
                "SELECT lo,hi FROM spans WHERE id=? AND hash=? ORDER BY lo", (key, sha)
            ).fetchall()
        for a, b in intervals:
            if a > last:
                break
            if first < a:
                yield first, a - 1
            first = max(first, b + 1)
        if first <= last:
            yield first, last

    def _entry(self, path, start, end, instruction):
        file = (self.root / path).resolve(strict=True)
        if not file.is_relative_to(self.root) or not file.is_file():
            raise ValueError("expected a repository file")
        data = file.read_bytes()
        lines = data.decode().splitlines(keepends=True)
        if instruction:
            start, end = 1, len(lines)
        if start < 1 or end < start or end > len(lines):
            raise ValueError("invalid source range")
        key = _key(
            [
                self.session,
                None if instruction else self.task,
                str(file.relative_to(self.root)),
                start,
                end,
                instruction,
            ]
        )
        return (
            key,
            digest(
                data
                if instruction
                else data.replace(b"\r\n", b"\n").replace(b"\r", b"\n")
            ),
            "".join(lines[start - 1 : end]),
        )

    def read(
        self, path, start=1, end=1, *, instruction=False, confirm=None, force=False
    ):
        key, sha, text = self._entry(path, start, end, instruction)
        with closing(sqlite3.connect(self.path)) as db:
            if confirm is not None:
                if confirm != sha:
                    raise ValueError("file changed; review it again")
                if not instruction:
                    scope = _key([self.session, self.task, str(Path(path))])
                    db.execute(
                        "INSERT OR IGNORE INTO spans VALUES(?,?,?,?)",
                        (scope, sha, start, end),
                    )
                db.execute("INSERT OR REPLACE INTO reads VALUES(?,?)", (key, sha))
                db.commit()
                return {"confirmed": True}
            if (
                not force
                and db.execute(
                    "SELECT 1 FROM reads WHERE id=? AND hash=?", (key, sha)
                ).fetchone()
            ):
                return {"unchanged": True}
        return {"sha256": sha, "text": text}


def main():
    import argparse
    from common import ROOT, utf8_stdout

    utf8_stdout()
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--session", required=True)
    parser.add_argument("--task", required=True)
    parser.add_argument("--confirm")
    parser.add_argument("--force", action="store_true")
    group = parser.add_mutually_exclusive_group(required=True)
    group.add_argument("--instruction", metavar="PATH")
    group.add_argument("--source", nargs=3, metavar=("PATH", "FIRST", "LAST"))
    args = parser.parse_args()
    ledger = Ledger(ROOT, args.session, args.task)
    path, start, end = args.source or (args.instruction, 1, 1)
    result = ledger.read(
        path,
        int(start),
        int(end),
        instruction=bool(args.instruction),
        confirm=args.confirm,
        force=args.force,
    )
    if "text" in result:
        print("sha256", result["sha256"])
        print(result["text"], end="")
    else:
        print(json.dumps(result))


if __name__ == "__main__":
    main()


def review(packet, files):
    seen = set()
    locations = []
    for row in focus.locations(packet["rows"]):
        key = (row["file"], row["line"])
        if row["file"] in files and key not in seen:
            locations.append(dict(file=key[0], line=key[1], via=row.get("via", "")))
            seen.add(key)
    return dict(digest=packet["digest"], epoch=packet["epoch"], locations=locations)
