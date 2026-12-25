"""Local, disposable source indexes and scoped read receipts. Never confer edit authority."""
from collections import defaultdict
from contextlib import closing, contextmanager
import hashlib
import json
import os
from pathlib import Path
import re
import sqlite3
import tempfile

import focus

VERSION = 2


def digest(data):
    return hashlib.sha256(data).hexdigest()


def _key(items):
    return digest(json.dumps(items, sort_keys=True, separators=(",", ":")).encode())


def _directory(root):
    folder = root / "var/context/retrieval"
    if folder.resolve() != root.resolve() / "var/context/retrieval":
        raise ValueError("retrieval cache must be local and not redirected")
    folder.mkdir(parents=True, exist_ok=True, mode=0o700)
    return folder


class _Rows:
    def __init__(self, db, kind):
        self.db, self.kind = db, kind

    def __getitem__(self, key):
        row = self.db.execute("SELECT value FROM entries WHERE kind=? AND name=?",
                              (self.kind, key)).fetchone()
        return json.loads(row[0]) if row else {}

    def __contains__(self, key):
        return bool(self[key])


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
        if kind not in {"implements", "inherits", "calls", "dispatches_to", "indirect_call", "overrides"}:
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


def _build(db, docs, graphs, key):
    snap = focus.SourceSnapshot(docs.items())
    adj = defaultdict(list)
    declarations = defaultdict(dict)
    for prefix, path in graphs:
        try:
            graph = json.loads(path.read_bytes())
        except (ValueError, OSError):
            continue
        if not isinstance(graph, dict):
            continue
        if prefix is not None:
            for node in graph.get("nodes", []):
                path = (Path(prefix) / str(node.get("source_file") or "")).as_posix()
                label = (node.get("qualname") or "").split(".")[-1]
                hit = re.match(r"L?(\d+)", str(node.get("source_location", "")))
                if path in docs and hit and label and label in snap.references:
                    declarations[label][path] = int(hit[1])
        edges = _links(graph, prefix, docs) if prefix is not None else _service_links(graph, docs)
        for a, b, kind in edges:
            for src, dst in ((a, b), (b, a)):
                adj[src[0]].append((src[1], src[2], *dst, kind))
    db.execute("CREATE TABLE entries(kind TEXT,name TEXT,value TEXT,PRIMARY KEY(kind,name)) WITHOUT ROWID")
    for kind, data in (("term", snap.index.postings), ("ref", snap.references), ("edge", adj), ("definition", declarations),
                       ("meta", {"df": snap.index.df, "key": key})):
        db.executemany("INSERT INTO entries VALUES(?,?,?)",
                       ((kind, name, json.dumps(value, separators=(",", ":"))) for name, value in data.items()))
    db.commit()


@contextmanager
def snapshot(root, sources, graphs=()):
    """Reuse postings by exact corpus and graph content, including unstaged changes."""
    docs = dict(sources)
    graphs = [(prefix, path) for prefix, path in graphs if path.is_file()
              and path.resolve().is_relative_to(root.resolve())]
    key = _key([VERSION, sorted((p, digest(t.encode())) for p, t in docs.items()),
                [(prefix, str(path), digest(path.read_bytes())) for prefix, path in graphs]])
    folder = _directory(root)
    path = folder / "index.sqlite"
    if path.is_symlink():
        raise ValueError("refusing redirected index")
    for attempt in range(2):
        if path.is_file():
            with closing(sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True)) as db:
                db.execute("PRAGMA trusted_schema=OFF")
                meta = _Rows(db, "meta")
                try:
                    current = meta["key"] == key
                    frequencies = meta["df"] if current else {}
                except (sqlite3.DatabaseError, ValueError):
                    current = False
                if current:
                    snap = object.__new__(focus.SourceSnapshot)
                    snap.docs = docs
                    snap.index = focus.Focus([])
                    snap.index.docs = {p: (set(focus.words(Path(p).stem)), len(t.splitlines()))
                                       for p,t in docs.items()}
                    snap.index.df.update(frequencies)
                    snap.index.postings = _Rows(db, "term")
                    snap.references = _Rows(db, "ref")
                    snap.definitions = _Rows(db, "definition")
                    snap.edges = _Rows(db, "edge")
                    snap.reused = not attempt
                    yield snap
                    return
        if not attempt:
            fd, tmp = tempfile.mkstemp(dir=folder)
            os.close(fd)
            try:
                with closing(sqlite3.connect(tmp)) as db:
                    _build(db, docs, graphs, key)
                os.replace(tmp, path)
            finally:
                Path(tmp).unlink(missing_ok=True)
    raise RuntimeError("source index changed concurrently; retry")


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
            db.execute("CREATE TABLE IF NOT EXISTS reads(id TEXT PRIMARY KEY, hash TEXT)")
            db.commit()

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
        key = _key([self.session, None if instruction else self.task,
                    str(file.relative_to(self.root)), start, end, instruction])
        return key, digest(data), "".join(lines[start-1:end])

    def read(self, path, start=1, end=1, *, instruction=False, confirm=None, force=False):
        key, sha, text = self._entry(path, start, end, instruction)
        with closing(sqlite3.connect(self.path)) as db:
            if confirm is not None:
                if confirm != sha:
                    raise ValueError("file changed; review it again")
                db.execute("INSERT OR REPLACE INTO reads VALUES(?,?)", (key, sha))
                db.commit()
                return {"confirmed": True}
            if not force and db.execute("SELECT 1 FROM reads WHERE id=? AND hash=?", (key, sha)).fetchone():
                return {"unchanged": True}
        return {"sha256": sha, "text": text}


def main():
    import argparse
    from common import ROOT
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--session", required=True)
    parser.add_argument("--task", required=True)
    parser.add_argument("--confirm")
    parser.add_argument("--force", action="store_true")
    group = parser.add_mutually_exclusive_group(required=True)
    group.add_argument("--instruction", metavar="PATH")
    group.add_argument("--source", nargs=3, metavar=("PATH","FIRST","LAST"))
    args = parser.parse_args()
    ledger = Ledger(ROOT, args.session, args.task)
    path, start, end = args.source or (args.instruction, 1, 1)
    result = ledger.read(path, int(start), int(end), instruction=bool(args.instruction),
                         confirm=args.confirm, force=args.force)
    if "text" in result:
        print("sha256", result["sha256"])
        print(result["text"], end="")
    else:
        print(json.dumps(result))


if __name__ == "__main__":
    main()
