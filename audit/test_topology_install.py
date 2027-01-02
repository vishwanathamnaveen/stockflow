"""Compare installed refreshes. The native release comparison requires the cached kit encoder."""
from __future__ import annotations

import argparse
from importlib.metadata import version
import json
import os
from pathlib import Path
import platform
import shutil
from statistics import median
import subprocess
import sys
import tempfile
import time


ROOT = Path(__file__).resolve().parents[1]
ENCODER = """
from types import SimpleNamespace
import numpy as np

class SentenceTransformer:
    max_seq_length = 512
    tokenizer = SimpleNamespace(encode=lambda text, **kw: text.split())

    def __init__(self, name, **kwargs):
        pass

    def encode(self, texts, **kwargs):
        return np.tile(np.array([[1, 0, 0]], dtype="float32"), (len(texts), 1))
"""


PROBE = """
import json,sys
sys.path.insert(0, "tools/context")
import semantic_index as si
index, docs, meta, lex = si._loaded()
assert index.d == 384 and index.ntotal == len(docs) and lex
assert meta['model'] == 'BAAI/bge-small-en-v1.5'
top = []
for query in ('billing total', 'billing fee'):
    hits = si.search(query, k=3, types={'code'})
    assert hits and any(h['service'] == 'billing' for h in hits)
    top.append([h['id'] for h in hits])
print('PROBE ' + json.dumps([meta['model'], meta['encoder'].get('revision'), len(docs), top]))
"""


def _exercise(pairs=0, *, scale=False, release=None, previous_local=False):
    """Zero runs the regression alone. Timed pairs restore the same complete warm checkout."""
    with tempfile.TemporaryDirectory(prefix="bf-local-") as work:
        folder = Path(work).resolve()
        app = folder / "Team space"
        app.mkdir()
        offline = folder / "encoder"
        if not release:
            offline.mkdir()
            (offline / "sentence_transformers.py").write_text(ENCODER, encoding="utf-8")
        env = dict(os.environ, PYTHONUTF8="1", HF_HUB_OFFLINE="1", TRANSFORMERS_OFFLINE="1",
                   GRAPHIFY_MAX_WORKERS="1", PYTHONDONTWRITEBYTECODE="1", PYTHONHASHSEED="0",
                   OMP_NUM_THREADS="1", OPENBLAS_NUM_THREADS="1", MKL_NUM_THREADS="1",
                   PYTHONPATH=os.pathsep.join(filter(None, (str(offline), os.getenv("PYTHONPATH")))))

        def run(*args, expected=0):
            proc = subprocess.run([sys.executable, *args], env=env, cwd=app, capture_output=True,
                                  text=True, encoding="utf-8", errors="replace", timeout=180)
            output = proc.stdout + proc.stderr
            assert proc.returncode == expected, (args, output[-5000:])
            return output

        (app / "config").mkdir()
        config = app / "config/services.yaml"
        config.write_text("services:\n  billing:\n    path: billing\n    owner: commerce\n"
                          "  profiles:\n    path: profiles\n    owner: identity\n", encoding="utf-8")
        billing = app / "billing" / "totals.py"
        profiles = app / "profiles" / "users.py"
        for source, function in ((billing, "total"), (profiles, "count")):
            source.parent.mkdir()
            source.write_text(f"def {function}(n):\n    return n + 1\n", encoding="utf-8")

        if scale:
            # Keep the edited service small while growing the untouched service.
            # A second changed source exercises the two-file analysis target.
            fee = billing.with_name("fee.py")
            fee.write_text("def fee(n):\n    return n + 3\n", encoding="utf-8")
            for number in range(497):
                (profiles.parent / f"rule_{number}.py").write_text(
                    f"def rule_{number}(n):\n    return n + {number}\n", encoding="utf-8")

        refresh = "tools/context/refresh.py"
        local = (refresh, "--stale", "--incremental-topology")
        check = (refresh, "--check", "--analysis")
        state = app / "var/context"
        db = state / "topology/topology.sqlite3"
        pending = state / "aggregate-pending.json"
        snapshot = state / "snapshot.json"
        overall = app / "graphify-out/graph.json"
        other = profiles.parent / "graphify-out/graph.json"
        # Install each revision on identical generated inputs at the same absolute
        # path. Neither branch reads the other's graphs, vectors or receipts.
        warm = folder / "warm"
        original = folder / "sources"
        classic = folder / "regular" if release else warm
        if release:
            shutil.copytree(app, original)
            run(release / "install.py", app, "--apply", "--no-dashboard", "--no-discover")
            run(refresh, "--stale")
            run(*check)
            if previous_local:
                run(*local)
                assert db.is_file() and not pending.exists()
            classic_other, classic_overall = other.read_bytes(), overall.read_bytes()
            shutil.copytree(app, classic)
            shutil.rmtree(app)
            shutil.copytree(original, app)
        run(ROOT / "install.py", app, "--apply", "--no-dashboard", "--no-discover")
        run(refresh, "--stale")
        run(*check)
        baseline, untouched = overall.read_bytes(), other.read_bytes()
        first = run(*local)
        assert db.is_file() and not pending.exists(), first
        assert "graphify_all.py" not in first, first
        regular = (refresh, "--stale")
        if pairs:
            shutil.copytree(app, warm)
        rows = []

        def timed(*args):
            start = time.perf_counter()
            output = run(*args)
            return output, round((time.perf_counter() - start) * 1000, 2)

        def probe():
            output = run("-c", PROBE)
            return json.loads(next(line[6:] for line in output.splitlines() if line.startswith("PROBE ")))

        def generation():
            return db.stat().st_mtime_ns if db.exists() else None, snapshot.read_bytes()

        def vectors():
            import numpy as np
            folder = app / "graphs/semantic"
            docs = [json.loads(line)["id"] for line in (folder / "docs.jsonl").read_bytes().splitlines()]
            matrix = np.load(folder / "vectors.npy", allow_pickle=False)
            assert len(set(docs)) == len(docs) == len(matrix)
            return sorted(docs), matrix[np.argsort(docs)]

        control = "previous" if previous_local else "regular"
        for index in range(pairs or 1):
            prior_vectors = None
            order = [control, "incremental"] if pairs else ["incremental"]
            if index % 2:
                order.reverse()
            row = {"pair": index + 1, "order": order}
            for mode in order:
                candidate = mode == "incremental"
                scoped = candidate or previous_local
                if pairs:
                    print(f"Timing pair {index + 1}/{pairs} {mode}", flush=True)
                    # Keep the absolute checkout path and all graph receipts identical.
                    shutil.rmtree(app)
                    shutil.copytree(warm if candidate else classic, app)
                cmd = local if scoped else regular
                billing.write_text("def total(n):\n    return n + 2\n", encoding="utf-8")
                if scale:
                    fee.write_text("def fee(n):\n    return n + 4\n", encoding="utf-8")
                run(*check, *(["--incremental-topology"] if scoped else []), expected=2)
                changed, row[mode + "_edit_ms"] = timed(*cmd)
                evidence = json.loads(snapshot.read_bytes())
                assert evidence["refreshed"]["graphify"] == ["billing"], changed
                assert len(evidence["attempts"]) == 1, changed
                row[mode + "_stages_s"] = {s["stage"]: s["seconds"] for s in evidence["stages"]}
                row[mode + "_semantic"] = evidence["semantic_index"]
                assert other.read_bytes() == (classic_other if release and not candidate else untouched)
                if previous_local:
                    import numpy as np
                    meta = json.loads((app / "graphs/semantic/meta.json").read_bytes())
                    session_expected = candidate or (release / "kit/tools/context/embedding_session.py").is_file()
                    assert bool(meta.get("encoder_session")) == session_expected, (mode, changed)
                    assert meta["embedded_now"] == (2 if scale else 1), meta["embedded_now"]
                    ids, matrix = vectors()
                    if prior_vectors is not None:
                        assert ids == prior_vectors[0]
                        row["max_vector_delta"] = float(np.max(np.abs(prior_vectors[1] - matrix)))
                        np.testing.assert_allclose(prior_vectors[1], matrix, rtol=1e-5, atol=1e-6)
                    prior_vectors = (ids, matrix)
                if release and index == 0:
                    row[mode + "_search"] = probe()
                if scoped:
                    assert evidence["analysis_only"] and pending.is_file(), changed
                    assert evidence["refreshed"]["topology"]["mode"] == "scoped", changed
                    metrics = evidence["refreshed"]["topology"]
                    assert metrics["changed"] == (2 if scale else 1), metrics
                    if candidate:
                        assert metrics["delta"] and metrics["indexed"], metrics
                        assert sum(p["parsed"] for p in metrics["passes"]) == metrics["changed"], metrics
                    row[mode + "_parses"] = metrics["passes"]
                    row[mode + "_topology_s"] = {k: v for k, v in metrics.items() if k.endswith("_s")}
                    assert overall.read_bytes() == (baseline if candidate else classic_overall)
                else:
                    assert "topology" not in evidence["refreshed"] and not pending.exists(), changed
                saved = generation()
                output, row[mode + "_noop_ms"] = timed(*cmd)
                assert "No refresh needed" in output, output
                if scoped:
                    run(*check, "--incremental-topology")
                    run(*check, expected=2)
                assert generation() == saved
                if scoped:
                    sync_key = "catch_up_ms" if candidate else mode + "_catch_up_ms"
                    output, row[sync_key] = timed(*regular)
                    assert "graphify_all.py" in output, output
                    if candidate:
                        assert "Aggregate: verified local topology" in output, output
                        assert "START overall (extract)" not in output, output
                        assert "no extraction" in output and "overall" in output
                        assert generation()[0] == saved[0]
                    row[mode + "_plus_catch_up_ms"] = round(row[mode + "_edit_ms"] + row[sync_key], 2)
                run(*check)
                assert not pending.exists()
                assert json.loads(snapshot.read_bytes())["status"]["overall-graph"]["state"] == "fresh"
            if release and index == 0:
                assert row[control + "_search"] == row["incremental_search"], row
                print("BGE_SEARCH_MATCH " + json.dumps(row["incremental_search"]), flush=True)
            rows.append(row)
        return rows


def test_installed_topology_refresh_and_catch_up():
    _exercise()


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--pairs", type=int, choices=range(1, 6), default=3)
    parser.add_argument("--scale", action="store_true", help="500 files with two edited in one service")
    parser.add_argument("--release", type=Path, help="compare to a separate kit source tree with the real cached BGE model")
    parser.add_argument("--previous-local", action="store_true",
                        help="compare both local paths inside an encoder session using --release as the previous version")
    args = parser.parse_args()
    if args.previous_local and (not args.release or not os.environ.get("BROWNFIELD_ENCODER_SESSION")):
        parser.error("--previous-local requires --release and an encoder session")
    if not __debug__:
        parser.error("timing requires enabled validation assertions")
    results = _exercise(args.pairs, scale=args.scale, release=args.release.resolve() if args.release else None,
                        previous_local=args.previous_local)
    medians = {k: round(median(row[k] for row in results), 2) for k in results[0] if k.endswith("_ms")}
    report = dict(os=platform.system(), release=platform.release(), arch=platform.machine(),
                  python=platform.python_version(), graphify=version("graphifyy"), faiss=version("faiss-cpu"),
                  encoder="BGE" if args.release else "offline test double", services=2, files=500 if args.scale else 2,
                  edited_files=2 if args.scale else 1, pairs=args.pairs,
                  medians=medians, maxima={k: max(row[k] for row in results) for k in medians}, runs=results)
    print("INSTALLED_TIMING " + json.dumps(report), flush=True)
