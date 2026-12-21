"""Read-only graph experiments on an installed fixture. No file contents in report."""
from collections import defaultdict
import json
from pathlib import Path
import re
import subprocess
import sys
import time

root = Path(sys.argv[1]).resolve()
sys.path.insert(0, str(root / "tools/context"))
import manifest as m  # noqa: E402


def read(path):
    return json.loads(path.read_bytes())


def compare():
    full = read(root / "graphify-out/graph.json")
    parts = [read(m.service_dir(s) / "graphify-out/graph.json") for s in m.registry()]
    def facts(graphs):
        nodes, edges, sql, communities = set(), set(), set(), set()
        count = 0
        for graph in graphs:
            groups = defaultdict(set)
            for node in graph["nodes"]:
                count += 1
                nodes.add(node["id"])
                groups[node.get("community")].add(node["id"])
                if (node.get("source_file") or "").endswith(".sql"):
                    sql.add(node["id"])
            communities.update(map(frozenset, groups.values()))
            edges.update((e["source"], e["target"], e["relation"]) for e in graph["links"])
        return {"ids":nodes, "edges":edges, "isolated":nodes-{n for a,b,_ in edges for n in (a,b)},
                "communities":communities, "sql":sql}, count-len(nodes)
    a, _ = facts([full])
    b, duplicates = facts(parts)
    result = {k:dict(full=len(v), union=len(b[k]), full_only=len(v-b[k]), union_only=len(b[k]-v)) for k,v in a.items()}
    result["duplicate_ids_between_parts"] = duplicates
    result["decision"] = "keep full extraction"
    return result


def compact(path):
    doc = read(path)
    sizes = {}
    for key, opts in (("pretty", dict(indent=2)), ("compact", dict(separators=(",", ":")))):
        buf = json.dumps(doc, **opts).encode()
        t = time.perf_counter()
        parsed = json.loads(buf)
        sizes[key] = dict(bytes=len(buf), parse_ms=round(1000*(time.perf_counter()-t), 1))
        assert parsed == doc
    return sizes


def inspect(service, name):
    base = m.service_dir(service)
    index = m.symbol_index(service)
    seeds = [s for s in index.find(name) if not s.is_test]
    if len(seeds) != 1:
        raise ValueError(f"expected one seed for {name}")
    one, three = index.dependents(seeds, 1), index.dependents(seeds, 3)
    typed = m.graph_dependents(service, seeds, 3)
    limited = m.graph_dependents(service, seeds, 3, trial_limit_weak=True)
    def files(*parts):
        return {sym.file for part in parts for sym,_,_ in part.values()}
    baseline = files(three, typed)
    ref = files(one)
    variants = {"depth_three":baseline, "names_once":files(one,typed), "limit_weak":files(one,limited)}
    result = dict(seed=name, variants={k:dict(paths=len(v), omitted=len(baseline-v),
                  tests=sum(m.is_test_path(f) for f in v)) for k,v in variants.items()})
    for verb in ("callers","tests"):
        start = time.monotonic()
        p = subprocess.run(["graphify", verb, name, "--graph", "graphify-out/graph.json"], cwd=base,
                           capture_output=True, text=True, timeout=90)
        paths = {m.service_prefix(service)+f for f in re.findall(r'(?:^|\s)(src/[^\s:]+\.java)\b', p.stdout)}
        result[verb] = dict(seconds=round(time.monotonic()-start,3), exit=p.returncode, paths=len(paths),
                            additional_vs_one_hop=len(paths-ref), missing_vs_static=len(
                                {f for f in ref if verb=="callers" or m.is_test_path(f)}-paths))
    return result


print(json.dumps(dict(overall=compare(), serialization=compact(root/"graphify-out/graph.json"),
      probes=[inspect("dolphinscheduler-api", name) for name in
              ("AccessTokenController.queryAccessTokenList", "AccessTokenServiceImpl.queryAccessTokenByUser",
               "ProjectController.queryProjectListPaging","ProjectServiceImpl.queryProjectListPaging")]), indent=2))
