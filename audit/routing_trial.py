"""Offline, single-label service routing trial. Run once per source checkout.

    python audit/routing_trial.py --kit /path/to/checkout > routing.json

Use the locked toolchain and the cached default BGE model. All six modules,
their code graphs and the semantic index live in a disposable non-Git app.
This measures service selection, not file retrieval or an agent's final answer.
"""
import argparse
import contextlib
from hashlib import sha256
import json
import os
from pathlib import Path
from statistics import median
import subprocess
import sys
from tempfile import TemporaryDirectory
from time import perf_counter_ns


MODULES = {
    "ui": ["summary"], "api": ["schedule"], "app": ["label"], "data": ["window"],
    "billing": ["invoice_summary", "payment_schedule"],
    "shipping": ["parcel_label", "delivery_window"],
}

# Fixed before either run. The first pair reproduces the reported regression.
CASES = [
    ("build", "Build an invoice summary", "billing"),
    ("draft", "Draft an invoice summary", "billing"),
    ("rapid", "Generate the payment schedule rapidly", "billing"),
    ("payment", "Generate the payment schedule", "billing"),
    ("mapping", "Review parcel label mapping", "shipping"),
    ("parcel", "Review the parcel label", "shipping"),
    ("metadata", "Review delivery window metadata", "shipping"),
    ("delivery", "Review the delivery window", "shipping"),
    ("exact-ui", "Review the UI summary", "ui"),
    ("exact-api", "Review the API schedule", "api"),
    ("exact-app", "Review the app label", "app"),
    ("exact-data", "Review the data window", "data"),
]


def run(app, *arguments):
    started = perf_counter_ns()
    result = subprocess.run([sys.executable, *arguments], cwd=app, stdout=subprocess.PIPE,
                            stderr=subprocess.STDOUT, encoding="utf-8", errors="replace")
    if result.returncode:
        raise RuntimeError(f"{arguments[0]} failed ({result.returncode})\n{result.stdout[-1600:]}")
    return round((perf_counter_ns() - started) / 1e6, 3)


def prepare(kit, app):
    (app / "config").mkdir()
    registry = ["services:"]
    for name, functions in MODULES.items():
        directory = app / "services" / name
        directory.mkdir(parents=True)
        registry.extend([f"  {name}:", f"    path: services/{name}", f"    owner: team-{name}"])
        code = "".join(f"def {fn}(value):\n    return value\n\n" for fn in functions)
        (directory / "logic.py").write_text(code, encoding="utf-8")
    (app / "config/services.yaml").write_text("\n".join(registry) + "\n", encoding="utf-8")
    run(app, str(kit / "install.py"), str(app), "--apply", "--no-dashboard")
    refresh_ms = run(app, "tools/context/refresh.py", "--stale")
    check_ms = run(app, "tools/context/refresh.py", "--check", "--analysis")
    for directory in [app, *(app / "services" / n for n in MODULES)]:
        graph = json.loads((directory / "graphify-out/graph.json").read_bytes())
        if not graph["nodes"] or not graph["graph"].get("context_enrichment"):
            raise ValueError("missing enriched graph")
    return {"cold_refresh_ms": refresh_ms, "analysis_check_ms": check_ms,
            "enriched_graphs": len(MODULES) + 1}


def trial(kit, app, repeats):
    metrics = prepare(kit, app)
    sys.path.insert(0, str(app / "tools/context"))
    import manifest
    import semantic_index

    if manifest.ROOT != app or set(manifest.registry()) != set(MODULES) or not manifest.semantic_required():
        raise ValueError("installed registry or retrieval policy mismatch")

    def analyse(label, query):
        start = perf_counter_ns()
        report = manifest.analyse(query, label, None, [], None, "analysis")
        ms = (perf_counter_ns() - start) / 1e6
        search = report["seeds"]["semantic_search"]
        if not (search["required"] and search["ran"]) or search["note"]:
            raise ValueError("hybrid search unavailable")
        return report, ms

    _, first_ms = analyse("warmup", "Review payment totals")
    index, docs, meta, bm25 = semantic_index._loaded()
    if (meta["model"] != "BAAI/bge-small-en-v1.5" or index.d != 384 or not bm25
            or index.ntotal != len(docs) or {d["service"] for d in docs if d["type"] == "code"} != set(MODULES)):
        raise ValueError("missing fixture coverage, BGE or FAISS")
    rows = []
    for label, query, expected in CASES:
        initial, scores = manifest.resolve_service(manifest.extract_terms(query), None)
        rows.append(dict(label=label, expected=expected, initial=initial, scores=scores, timings=[]))
    for iteration in range(repeats):
        # Alternate forward and reverse to avoid always measuring the same order.
        pairs = list(zip(rows, CASES))
        for row, (label, query, _) in (reversed(pairs) if iteration % 2 else pairs):
            report, ms = analyse(label, query)
            final = report["services"]["primary"]
            if row.setdefault("final", final) != final:
                raise ValueError("unstable service selection")
            row["timings"].append(ms)
    for row in rows:
        row["warm_median_ms"] = round(median(row.pop("timings")), 3)
    for phase in ("initial", "final"):
        hits = sum(r[phase] == r["expected"] for r in rows)
        metrics[phase] = {"hits": hits, "queries": len(rows), "precision_at_1": hits / len(rows),
                          "recall_at_1": hits / len(rows)}
    return dict(scope="Synthetic single-label primary service. Final means manifest, before human review.",
                manifest_sha256=sha256(Path(manifest.__file__).read_bytes()).hexdigest(),
                fixture_sha256=sha256(json.dumps([MODULES, CASES]).encode()).hexdigest(),
                model=meta["model"], revision=meta["encoder"].get("revision"),
                vectors=index.ntotal, dimensions=index.d, services=len(MODULES),
                first_analysis_ms=round(first_ms, 3), repeats=repeats,
                warm_median_ms=median(r["warm_median_ms"] for r in rows),
                timing="Median of per-query medians, in-process manifest analysis with warm model and indexes.",
                **metrics, trials=rows)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--kit", type=Path, required=True)
    parser.add_argument("--repeats", type=int, default=5)
    args = parser.parse_args()
    if args.repeats < 1:
        parser.error("repeats must be positive")
    os.environ.update(HF_HUB_OFFLINE="1", TRANSFORMERS_OFFLINE="1", PIP_NO_INDEX="1",
                      PYTHONDONTWRITEBYTECODE="1", PYTHONIOENCODING="utf-8")
    with TemporaryDirectory(prefix="routing-") as directory, contextlib.redirect_stdout(sys.stderr):
        report = trial(args.kit.resolve(), Path(directory).resolve(), args.repeats)
    print(json.dumps(report, indent=2))
