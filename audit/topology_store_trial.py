"""Five alternating before/after pairs on identical generated topology snapshots."""
from importlib.util import module_from_spec, spec_from_file_location
import json
import hashlib
from pathlib import Path
import platform
import shutil
from statistics import median
import sys
from tempfile import TemporaryDirectory
from time import perf_counter


def module(tree):
    spec = spec_from_file_location("topology_store", tree / "kit/tools/context/topology_store.py")
    impl = module_from_spec(spec)
    spec.loader.exec_module(impl)
    return impl


def fixture():
    files = {f"unit-{i}": dict(digest=str(i), owner=f"service-{i % 20}") for i in range(1000)}
    nodes = [dict(id=f"symbol-{i}", source_file=f"unit-{i // 10}", label=f"entry-{i}",
                  source_location=f"L{i % 10 + 1}", _origin="ast") for i in range(10000)]
    edges = [dict(source=n["id"], target=nodes[(i + offset) % len(nodes)]["id"],
                  relation="calls", source_file=n["source_file"], source_location=n["source_location"],
                  confidence="EXTRACTED", _origin="ast")
             for i, n in enumerate(nodes) for offset in (1, 2, 11, 500)]
    return dict(files=files, nodes=nodes, edges=edges, meta={"fixture": True})


def measure(old_tree, work):
    stores = {"previous": module(old_tree), "candidate": module(Path(__file__).resolve().parents[1])}
    data = fixture()
    seeds = {}
    for name, store in stores.items():
        seed = work / (name + ".db")
        generation = store.publish(seed, data, expected=None, verify=lambda: True)
        seeds[name] = seed, generation, hashlib.sha256(seed.read_bytes()).digest()
    data["files"]["unit-0"]["digest"] = "next"
    data["nodes"][0]["label"] = "revision"
    data["edges"][0]["target"] = "symbol-908"
    rows = []
    for iteration in range(5):
        for name in (list(stores) if iteration % 2 == 0 else list(reversed(stores))):
            path = work / "current.db"
            seed, initial, digest = seeds[name]
            shutil.copyfile(seed, path)
            store = stores[name]
            start = perf_counter()
            if name == "candidate":
                with path.open("rb") as stream:
                    assert hashlib.file_digest(stream, "sha256").digest() == digest
                previous = store.summary(path)
                part = store.region(path, {"unit-0"}, expected=initial)
            else:
                previous = store.load(path)
            loaded = perf_counter()
            assert previous["generation"] == initial
            if name == "candidate":
                part["files"]["unit-0"]["digest"] = "next"
                part["nodes"][0]["label"] = "revision"
                part["edges"] = [e for e in data["edges"] if e["source_file"] == "unit-0"]
                updated = store.patch(path, part, {"unit-0"}, expected=initial,
                                      verify=lambda: True)["generation"]
                with path.open("rb") as stream:
                    hashlib.file_digest(stream, "sha256")
            else:
                kw = {"previous": previous} if hasattr(store, "_Verified") else {}
                updated = store.publish(path, data, expected=initial, verify=lambda: True, **kw)
            end = perf_counter()
            assert store.load(path) == dict(data, generation=updated)
            rows.append(dict(arm=name, read_ms=round(1000 * (loaded - start), 2),
                             publish_ms=round(1000 * (end - loaded), 2), total_ms=round(1000 * (end - start), 2)))
    medians = {name: {k: median(r[k] for r in rows if r["arm"] == name)
                      for k in ("read_ms", "publish_ms", "total_ms")} for name in stores}
    print("STORE_TIMING", json.dumps(dict(os=platform.system(), pairs=5, nodes=len(data["nodes"]),
                                         edges=len(data["edges"]), medians=medians, runs=rows)), flush=True)


if __name__ == "__main__":
    if not __debug__:
        raise SystemExit("Validation assertions must be enabled")
    with TemporaryDirectory(prefix="bf-store-") as tmp:
        measure(Path(sys.argv[1]).resolve(), Path(tmp).resolve())
