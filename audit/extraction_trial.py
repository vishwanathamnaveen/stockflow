"""Opt-in cold Graphify extraction comparison. Source trees are copied to temporary directories."""
import argparse
from concurrent.futures import ThreadPoolExecutor
import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import time


def workers(roots, requested, budget, free_mb, per_worker_mb):
    if any(x == y or x in y.parents or y in x.parents for i, x in enumerate(roots) for y in roots[:i]):
        raise ValueError("overlapping targets")
    if per_worker_mb <= 0 or budget < 1 or requested not in (1, 2, 4):
        raise ValueError("invalid budget")
    return requested if requested <= min(len(roots), budget, free_mb // per_worker_mb) else 1


def trial(roots, concurrency, budget, free_mb, per_worker_mb):
    count = workers(roots, concurrency, budget, free_mb, per_worker_mb)
    exe = shutil.which("graphify")
    if not exe:
        raise ValueError("activate the kit toolchain")
    with tempfile.TemporaryDirectory() as scratch:
        copies = []
        for i, source in enumerate(roots):
            dst = Path(scratch) / str(i) / source.name
            if any(p.is_symlink() for p in source.rglob("*")):
                raise ValueError("linked input")
            shutil.copytree(source, dst, ignore=shutil.ignore_patterns(".git", "graphify-out", "node_modules", "target"))
            copies.append(dst)
        def extract(folder):
            start = time.monotonic()
            env = dict(os.environ, GRAPHIFY_MAX_WORKERS=str(budget // count),
                       GRAPHIFY_OUT="graphify-out", OMP_NUM_THREADS="1", OPENBLAS_NUM_THREADS="1")
            subprocess.run([exe, "extract", ".", "--code-only", "--force"], cwd=folder, check=True,
                           env=env, stdout=subprocess.DEVNULL, timeout=600)
            graph = json.loads((folder / "graphify-out/graph.json").read_text(encoding="utf-8"))
            facts = [sorted(n["id"] for n in graph["nodes"]),
                     sorted((e["source"], e["target"], e["relation"]) for e in graph["links"])]
            return dict(target=folder.name, seconds=round(time.monotonic()-start, 3), nodes=len(facts[0]),
                        edges=len(facts[1]), digest=hashlib.sha256(json.dumps(facts).encode()).hexdigest())
        start = time.monotonic()
        with ThreadPoolExecutor(count) as pool:
            targets = list(pool.map(extract, copies))
        return dict(requested=concurrency, used=count, native_workers=budget//count,
                    elapsed=round(time.monotonic()-start, 3), targets=targets)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("roots", nargs="+", type=Path)
    parser.add_argument("--budget", type=int, required=True)
    parser.add_argument("--free-mb", type=int, required=True)
    parser.add_argument("--per-worker-mb", type=int, required=True)
    args = parser.parse_args()
    runs = [trial([r.resolve(strict=True) for r in args.roots], n, args.budget, args.free_mb,
                  args.per_worker_mb) for n in (1, 2, 4)]
    same = len({tuple(t["digest"] for t in r["targets"]) for r in runs}) == 1
    print(json.dumps(dict(equivalent=same, runs=runs), indent=2))
