"""Measure a cold semantic build on a deterministic sample in a disposable index.

Run once per installed checkout in a fresh process. No private source or
embeddings are exported. An existing index is never read, removed or published.
"""
from __future__ import annotations

import argparse
import hashlib
import json
from pathlib import Path
import sys
import tempfile
from time import perf_counter


def trial(app, sample):
    sys.path.insert(0, str(app / "tools/context"))
    import semantic_index as engine

    if engine.ROOT != app:
        raise ValueError("run against one installed kit per process")
    result = {"application_commit": engine.head_commit(), "scope": "sample"}
    assemble, encode, original = engine.corpus, engine.encode_texts, engine.INDEX_DIR

    def subset():
        start = perf_counter()
        documents = assemble()
        result["corpus_seconds"] = round(perf_counter() - start, 3)
        if not 1 <= sample <= len(documents):
            raise ValueError(f"choose a sample between 1 and {len(documents)}")
        picked = [documents[i * len(documents) // sample] for i in range(sample)]
        result["corpus_documents"] = len(documents)
        for name, rows in (("corpus", documents), ("sample", picked)):
            digest = hashlib.sha256()
            for d in rows:
                digest.update(json.dumps([d["id"], d["text"]]).encode() + b"\n")
            result[name + "_sha256"] = digest.hexdigest()
        return picked

    def measured(*args, **kwargs):
        import torch
        result["threads"] = torch.get_num_threads()
        start = perf_counter()
        vectors, windows = encode(*args, **kwargs)
        result["encoding_seconds"] = round(perf_counter() - start, 3)
        result["windows"] = windows
        return vectors, windows

    with tempfile.TemporaryDirectory(prefix="semantic-trial-") as tmp:
        try:
            engine.INDEX_DIR = Path(tmp)
            engine.corpus, engine.encode_texts = subset, measured
            start = perf_counter()
            meta = engine.build(full=True)
            result["sample_build_seconds"] = round(perf_counter() - start, 3)
            result["model_revision"] = meta["encoder"].get("revision")
            result.update({k: meta[k] for k in ("model", "dim", "documents", "build_device", "embedded_now",
                                                "windows_encoded", "windows_resumed", "vectors_sha", "index_sha")})
            if meta["documents"] != sample or meta["windows_resumed"]:
                raise RuntimeError("unexpected index reuse or sample size")
        finally:
            engine.corpus, engine.encode_texts, engine.INDEX_DIR = assemble, encode, original
    return result


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("checkout", type=Path)
    parser.add_argument("--sample", type=int, default=128)
    args = parser.parse_args()
    print(json.dumps(trial(args.checkout.resolve(), args.sample), indent=2))
