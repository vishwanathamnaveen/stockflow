"""Offline topology experiment. Only writes to a generated temporary fixture."""
from __future__ import annotations

from dataclasses import dataclass
import hashlib
from importlib.metadata import version
import json
import os
from pathlib import Path
import platform
import tempfile
import time
from unittest.mock import patch

from graphify import extract as provider
from graphify.build import build_from_json


@dataclass
class Facts:
    nodes: dict
    edges: set

    def owners(self, names):
        return {key for key, row in self.nodes.items() if row[1] in names}


def read_graph(root, names, refresh):
    """Count actual parser invocations separately from requested paths."""
    paths = [root / name for name in sorted(names)]
    with patch.object(provider, "_safe_extract_with_xaml_root",
                      wraps=provider._safe_extract_with_xaml_root) as parse:
        raw = provider.extract(paths, root=root, cache_root=root, parallel=False,
                               refresh_paths=[root / name for name in refresh])
    parsed = [call.args[1].relative_to(root).as_posix() for call in parse.call_args_list]
    if raw.get("failed_sources"):
        raise RuntimeError("Graphify could not extract all fixture sources")
    graph = build_from_json(raw, root=root)
    nodes = {key: (n.get("label"), n.get("source_file"), n.get("source_location"))
             for key, n in graph.nodes(data=True)}
    edges = {(e.get("_src", a), e.get("_tgt", b), e.get("relation"),
              e.get("source_file"), e.get("source_location"))
             for a, b, e in graph.edges(data=True)}
    return Facts(nodes, edges), parsed


def fingerprint(root):
    # Deliberately conservative for the prototype, including same-size, same-mtime edits.
    result = {}
    for parent, folders, names in os.walk(root):
        if Path(parent) == root and "graphify-out" in folders:
            folders.remove("graphify-out")
        for name in names:
            path = Path(parent) / name
            result[path.relative_to(root).as_posix()] = hashlib.sha256(path.read_bytes()).digest()
    return result


def delta(root, stamps, base):
    now = fingerprint(root)
    if now.keys() != stamps.keys():
        return None, [], set()  # No claim of freshness on additions, removals or renames.
    changed = {p for p in now if now[p] != stamps[p]}
    if not changed:
        return base, [], set()
    old_ids = base.owners(changed)
    nearby = {v for a, b, *_ in base.edges for u, v in ((a, b), (b, a)) if u in old_ids}
    selected = changed | {base.nodes[key][1] for key in nearby if base.nodes[key][1] in now}
    part, parsed = read_graph(root, selected, changed)
    current = part.owners(changed)
    if {part.nodes[key][1] for key in current} != changed:
        return None, parsed, selected
    nodes = {k: v for k, v in base.nodes.items() if k not in old_ids}
    nodes.update({k: part.nodes[k] for k in current})
    # Only the changed files own replacement outgoing edges. Leave unchanged callers
    # intact so that the independent comparison can expose any missed relinking.
    edges = {e for e in base.edges if e[0] not in old_ids}
    edges.update(e for e in part.edges if e[0] in current)
    return Facts(nodes, edges), parsed, selected


def require(ok, message):
    if not ok:
        raise AssertionError(message)


def compare(candidate, reference):
    if candidate is None:
        return False
    return candidate.nodes == reference.nodes and candidate.edges == reference.edges


def fixture(root):
    # The example syntax lives here. Candidate selection uses only graph facts and hashes.
    files = {
        "pricing.py": "def gross(x):\n    return x + 1\n\ndef total(x):\n    return x + 2\n",
        "billing.py": "from pricing import gross, total\n\ndef bill(x):\n    return gross(x)\n",
        "receipt.py": "from billing import bill\n\ndef print_bill(x):\n    return bill(x)\n",
        "checkout.py": "from receipt import print_bill\n\ndef checkout(x):\n    return print_bill(x)\n",
    }
    for i in range(116):
        files[f"other/unit_{i}.py"] = f"def unrelated_{i}():\n    return {i}\n"
    for name, text in files.items():
        path = root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8", newline="\r\n")
    return files


def trial(root):
    files = fixture(root)
    stamps = fingerprint(root)
    base, parsed = read_graph(root, stamps, stamps)
    require(set(parsed) == set(files), "incomplete cold baseline")
    require({v[1] for v in base.nodes.values()} >= set(files), "missing baseline owners")
    same, work, _ = delta(root, stamps, base)
    require(same is base and not work, "no-op must avoid extraction")
    rows = []
    for direction in ("forward", "reverse"):
        billing = root / "billing.py"
        old = billing.stat()
        code = files["billing.py"]
        receipt = files["receipt.py"]
        if direction == "forward":
            code = code.replace("return gross(x)", "return total(x)")
            receipt += "\ndef duplicate(x):\n    return bill(x)\n"
        billing.write_text(code, encoding="utf-8", newline="\r\n")
        os.utime(billing, ns=(old.st_atime_ns, old.st_mtime_ns))
        (root / "receipt.py").write_text(receipt, encoding="utf-8", newline="\r\n")
        start = time.perf_counter()
        candidate, parsed, selected = delta(root, stamps, base)
        elapsed = time.perf_counter() - start
        require(sorted(parsed) == ["billing.py", "receipt.py"], "unexpected file parses")
        require(len(selected) < len(files), "scope expanded to whole fixture")
        start = time.perf_counter()
        warm, warm_parsed = read_graph(root, stamps, parsed)
        warm_time = time.perf_counter() - start
        require(sorted(warm_parsed) == sorted(parsed), "unexpected full-scope cache misses")
        start = time.perf_counter()
        reference, rebuilt = read_graph(root, stamps, stamps)
        reference_time = time.perf_counter() - start
        require(set(rebuilt) == set(files), "reference must bypass all cached parses")
        require(compare(warm, reference), "warm full-scope graph diverged")
        require(compare(candidate, reference), "node, location or directed relationship divergence")
        added, removed = reference.edges - base.edges, base.edges - reference.edges
        require(any(e[2] == "calls" for e in added) and any(e[2] == "calls" for e in removed),
                "fixture must change call relationships in both directions")
        require(not compare(Facts(candidate.nodes, candidate.edges - added), reference),
                "comparison accepted a dropped dependency")
        rows.append(dict(direction=direction, selected=len(selected), parsed=len(parsed),
                         nodes=len(reference.nodes), edges=len(reference.edges),
                         added=len(added), removed=len(removed), delta_ms=round(elapsed * 1000, 2),
                         warm_full_ms=round(warm_time * 1000, 2),
                         uncached_reference_ms=round(reference_time * 1000, 2)))
        base, stamps = reference, fingerprint(root)
    # No fallback case should silently publish a partial graph.
    source = root / "pricing.py"
    renamed = source.with_name("Pricing.py")
    source.rename(root / "hold.tmp")
    (root / "hold.tmp").rename(renamed)
    require(delta(root, stamps, base)[0] is None, "case-only rename missed")
    renamed.unlink()
    require(delta(root, stamps, base)[0] is None, "deletion missed")
    source.write_text(files["pricing.py"], encoding="utf-8", newline="\r\n")
    (root / "added.py").write_text("value = 1\n", encoding="utf-8")
    require(delta(root, stamps, base)[0] is None, "addition missed")
    return dict(os=platform.system(), arch=platform.machine(), graphify=version("graphifyy"),
                files=len(files), noop_parsed=0, parity=rows, rejected=["rename", "delete", "add"])


if __name__ == "__main__":
    with tempfile.TemporaryDirectory(prefix="bf-") as tmp:
        path = Path(tmp).resolve() / "Team space Ω"
        path.mkdir()
        results = trial(path)
    print("TOPOLOGY_RESULTS " + json.dumps(results), flush=True)
    if os.getenv("GITHUB_STEP_SUMMARY"):
        with open(os.environ["GITHUB_STEP_SUMMARY"], "a", encoding="utf-8") as output:
            print("~~~json", json.dumps(results, indent=2), "~~~", sep="\n", file=output)
