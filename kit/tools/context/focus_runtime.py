"""Advisory semantic retrieval. No sockets, model server or application adapters required."""

import hashlib
import json
from pathlib import Path
import os
import sys
import time

import semantic_index as si
from retrieval_metrics import measure


def key(data):
    return hashlib.sha256(
        json.dumps(data, sort_keys=True, default=str).encode()
    ).hexdigest()


def identity():
    name = si.settings()["model"]
    profile = si.encoder_profile(name)
    if not profile.get("revision") and not profile.get("local"):
        return None  # Mutable, unverified model names must never hit disk caches.
    return key(
        [name, profile, si.EMBED_VERSION, si.settings()["query_prefix"], "focus-v2"]
    )


def index_id():
    return key(
        [
            (p.name, si.stamp(p))
            for p in (
                si.INDEX_DIR / n for n in ("meta.json", "docs.jsonl", "index.faiss")
            )
            if p.is_file()
        ]
    )


_active = None


def refresh(encoder, index):
    global _active
    if index is None:
        return
    if not encoder or not _active or encoder != _active[0]:
        si.model.cache_clear()
    if not encoder or _active != (encoder, index):
        si._loaded.cache_clear()
    _active = (encoder, index)


def vectors(snapshot, inputs, factory=None):
    """Cache only hash keys and normalized f32 vectors, never source text."""
    import numpy as np

    db = getattr(snapshot, "db", None)
    fingerprint = getattr(snapshot, "encoder_key", None)
    if not fingerprint or factory:
        db = None
    keys = [key([fingerprint, part]) for part in inputs]
    known = {}
    if db is not None:
        db.execute(
            "CREATE TABLE IF NOT EXISTS focus_vectors (id TEXT PRIMARY KEY, data BLOB, checksum TEXT)"
        )
        for k in keys:
            row = db.execute(
                "SELECT data,checksum FROM focus_vectors WHERE id=?", (k,)
            ).fetchone()
            if (
                row
                and row[0]
                and len(row[0]) % 4 == 0
                and hashlib.sha256(row[0]).hexdigest() == row[1]
            ):
                vec = np.frombuffer(row[0], dtype="<f4")
                if np.isfinite(vec).all():
                    known[k] = vec
    misses = {}
    for k, part in zip(keys, inputs):
        if k not in known:
            misses[k] = part
    if misses:
        with measure("encoder_load"):
            encoder = factory() if factory else si.model(si.settings()["model"])
        for prefix in dict.fromkeys(item[0] for item in misses.values()):
            group = [k for k, part in misses.items() if part[0] == prefix]
            matrix, _ = si.encode_texts(
                encoder, [misses[k][1] for k in group], prefix, batch_size=4
            )
            for k, v in zip(group, matrix):
                known[k] = np.asarray(v, dtype="<f4")
                if db is not None:
                    data = known[k].tobytes()
                    db.execute(
                        "INSERT OR REPLACE INTO focus_vectors VALUES(?,?,?)",
                        (k, data, hashlib.sha256(data).hexdigest()),
                    )
        if db is not None:
            db.execute(
                "DELETE FROM focus_vectors WHERE rowid IN (SELECT rowid FROM focus_vectors ORDER BY rowid DESC LIMIT -1 OFFSET 8192)"
            )
    snapshot.vector_stats = {"hits": len(keys) - len(misses), "encoded": len(misses)}
    return np.stack([known[k] for k in keys])


def rerank(snapshot, query, pool, proof, factory, limit):
    def excerpt(path):
        n = proof[path][1]
        return (
            Path(path).stem
            + "\n"
            + "\n".join(snapshot.docs[path].splitlines()[max(0, n - 3) : n + 4])[:500]
        )

    items = [(si.settings()["query_prefix"], query, "query")]
    for path in pool:
        items.append(
            (
                "",
                excerpt(path),
                [path, proof[path][1], getattr(snapshot, "hashes", {}).get(path)],
            )
        )
    vec = vectors(snapshot, items, factory)
    hits = []
    if si.available():
        # Search the complete semantic corpus independently of the lexical pool.
        hits, _ = si.seed_search(query, k=limit, query_vector=vec[0])
    return vec[1:] @ vec[0], hits


def request(data):
    """One bounded focus query per JSON line. No arbitrary CLI arguments."""
    import contextlib, io, re
    import common, manifest

    task = data["task"]
    ident = data["id"]
    mode = data.get("semantic", "auto")
    if (
        not isinstance(task, str)
        or not task.strip()
        or not re.fullmatch(r"[A-Za-z0-9][\w.-]{0,127}", ident)
        or mode not in ("auto", "off", "on")
    ):
        raise ValueError("invalid focus request")
    for fn in vars(common).values():
        if getattr(fn, "__module__", None) == common.__name__ and hasattr(
            fn, "cache_clear"
        ):
            fn.cache_clear()
    old = sys.argv
    out = io.StringIO()
    try:
        sys.argv = [
            "manifest.py",
            "--focus",
            "2",
            "--task",
            task,
            "--id",
            ident,
            "--semantic",
            mode,
        ]
        if data.get("details"):
            sys.argv.append("--focus-details")
        if data.get("strict"):
            sys.argv.append("--strict-index")
        if data.get("budget") is not None:
            sys.argv.extend(["--source-budget", str(int(data["budget"]))])
        if data.get("session"):
            sys.argv.extend(["--focus-session", str(data["session"])])
        with contextlib.redirect_stdout(out), measure("retrieval"):
            status = manifest.main()
        return dict(status=status, result=json.loads(out.getvalue()))
    finally:
        sys.argv = old


def serve():
    for line in sys.stdin:
        try:
            data = json.loads(line)
            if not isinstance(data, dict):
                raise ValueError()
            begin = time.perf_counter()
            old = os.environ.get("BROWNFIELD_TASK_ID")
            try:
                os.environ["BROWNFIELD_TASK_ID"] = str(data["id"])
                result = request(data)
            finally:
                if old is None:
                    os.environ.pop("BROWNFIELD_TASK_ID", None)
                else:
                    os.environ["BROWNFIELD_TASK_ID"] = old
            result["seconds"] = round(time.perf_counter() - begin, 4)
        except (Exception, SystemExit) as exc:
            result = dict(status=1, error=type(exc).__name__)
        print(json.dumps(result), flush=True)


if __name__ == "__main__":
    serve()
