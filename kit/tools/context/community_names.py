"""Name graphify communities from the code they contain, so a reader sees "Shipment: persistence + services"
instead of "Community 4".

    python tools/context/community_names.py              # every service + the shared library + overall graph
    python tools/context/community_names.py orders       # one target
    python tools/context/community_names.py --print      # show the names, write nothing
    python tools/context/community_names.py --keep-labels   # keep saved names (LLM labels), derive only the rest

graphify clusters a graph into communities and, without an LLM, calls them "Community N". This step derives a name
from facts already on the enriched nodes (no LLM, nothing leaves the machine, same graph -> same names):

  feature   the words that dominate the community's class names, weighted by how connected each class is, with
            layer words (Controller, Service, Repository, ...) left out                       -> "Shipment"
  layers    the package folder of its symbols (controller, service, repository, dto, ...), else the class-name
            suffix; the one or two layers that hold at least a fifth of the symbols          -> "persistence + services"

A community of tests only is "<feature>: tests"; one with no indexed symbol is "Other code: <folder>" or
"External: <hub>"; two communities that would share a name get their most connected class appended.

A person renames a community in config/communities.yaml (`names:`, keyed by a class in the community, so the
rename survives rebuilds); `acronyms:` and `layers:` adjust the wording. Overrides always win.

Written, per target, next to graph.json:
  graph.json                    `community_name` on every node, graph["community_names"] (what named each one)
  .graphify_labels.json (+ .sig) graphify's own label file: `graphify export html|callflow-html|...` read it
  GRAPH_REPORT.md               community headings, the navigation list and "Community N" mentions

The communities themselves are not touched: clustering is not re-run (it is order-sensitive, a second run would
move nodes). Run by scripts/graphify_all.py after enrichment; safe to re-run by hand after editing the overrides.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import re
import sys
from collections import Counter, defaultdict
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import common  # noqa: E402
from common import COMMON, ROOT, code_targets, load_json, load_yaml, rel, service_dir, write_atomic  # noqa: E402

OVERRIDES = ROOT / "config" / "communities.yaml"
LABELS = ".graphify_labels.json"
MIN_FEATURE_SHARE = 0.15     # a word names the community when it carries at least this share of the weight
MIN_LAYER_SHARE = 0.20       # a layer is named when it holds at least this share of the community's symbols

# folder or class-name word (singular, lower case) -> the layer shown in the name
LAYERS = {
    "controller": "API", "resource": "API", "rest": "API", "api": "API", "endpoint": "API", "route": "API",
    "router": "API", "handler": "API",
    "service": "services", "impl": "services", "usecase": "services", "manager": "services", "facade": "services",
    "repository": "persistence", "repo": "persistence", "dao": "persistence", "entity": "persistence",
    "persistence": "persistence", "migration": "persistence",
    "dto": "DTOs", "request": "DTOs", "response": "DTOs", "payload": "DTOs", "schema": "DTOs",
    "model": "models", "enum": "enums", "exception": "errors", "error": "errors",
    "util": "utilities", "helper": "utilities", "mapper": "mapping", "converter": "mapping",
    "config": "configuration", "configuration": "configuration", "property": "configuration",
    "setting": "configuration",
    "client": "clients", "listener": "messaging", "consumer": "messaging", "publisher": "messaging",
    "producer": "messaging", "event": "messaging", "job": "jobs", "task": "jobs", "scheduler": "jobs",
    "component": "UI components", "page": "UI pages", "view": "UI pages", "hook": "UI hooks", "store": "UI state",
    "script": "scripts", "tool": "tooling", "test": "tests",
}
# words that say nothing about the feature (plus every layer word)
NOISE = {"abstract", "base", "default", "global", "generic", "common", "java", "main", "src", "com", "org", "net",
         "io", "example", "domain", "app", "application", "id", "get", "set", "is", "to", "of", "and", "the", "it",
         "py", "js", "ts", "kt", "cs", "go", "index", "init"}


def words(name: str) -> list[str]:
    """`QcReviewRepository` / `qc_review_repository` -> [qc, review, repository]."""
    return [w.lower() for w in re.findall(r"[A-Z]+(?![a-z])|[A-Z]?[a-z]+|\d+", name)]


def _singular(word: str) -> str:
    if word.endswith("ies") and len(word) > 4:
        return word[:-3] + "y"
    return word[:-1] if word.endswith("s") and not word.endswith("ss") and len(word) > 3 else word


def _layer(word: str, layers: dict[str, str]) -> str | None:
    return layers.get(word) or layers.get(_singular(word))


def _owner(node: dict) -> str:
    """The class (or top-level function / module) a node belongs to."""
    return str(node.get("qualname") or node.get("label") or "").split(".")[0]


def load_overrides(path: Path | None = None) -> dict:
    """config/communities.yaml `communities:` -> {names: {class: name}, acronyms: [..], layers: {word: layer}}."""
    path = path or OVERRIDES
    cfg = (load_yaml(path).get("communities") or {}) if path.exists() else {}
    return {"names": dict(cfg.get("names") or {}), "acronyms": list(cfg.get("acronyms") or []),
            "layers": {str(k).lower(): str(v) for k, v in (cfg.get("layers") or {}).items()}}


def _degrees(graph: dict) -> Counter:
    degree: Counter = Counter()
    for link in graph.get("links") or []:
        degree[link["source"]] += 1
        degree[link["target"]] += 1
    return degree


def _members(graph: dict) -> dict[int, list[dict]]:
    groups: dict[int, list[dict]] = defaultdict(list)
    for node in graph["nodes"]:
        if node.get("community") is not None:
            groups[int(node["community"])].append(node)
    return dict(sorted(groups.items()))


def _hub(nodes: list[dict], degree: Counter) -> dict:
    """Most connected node; ties broken by id so the choice is the same on every run."""
    return min(nodes, key=lambda n: (-degree[n["id"]], str(n["id"])))


def _title(word: str, acronyms: set[str]) -> str:
    return word.upper() if word.upper() in acronyms else word.capitalize()


def describe(members: list[dict], degree: Counter, layers: dict[str, str], acronyms: set[str]) -> tuple[str, str]:
    """(name, hub class) of one community, from the indexed symbols in it."""
    code = [n for n in members if n.get("kind")]                     # nodes enrichment matched to a symbol
    product = [n for n in code if not n.get("is_test")] or code
    if not product:
        hub = _hub(members, degree)
        files = Counter(str(n["source_file"]).replace("\\", "/").split("/")[0] for n in members
                        if n.get("file_type") == "code" and n.get("source_file"))
        if files:
            return f"Other code: {min(files, key=lambda f: (-files[f], f))}", str(hub.get("label") or hub["id"])
        return f"External: {hub.get('label') or hub['id']}", str(hub.get("label") or hub["id"])
    noise = NOISE | set(layers)
    feature_weight: Counter = Counter()
    layer_count: Counter = Counter()
    position: dict[str, int] = {}                # where the word stands in a class name: `SlaCalculator` reads
    for node in product:                         # "Sla Calculator", also when both words weigh the same
        owner = _owner(node)
        if node.get("kind") == "class" or "." not in str(node.get("qualname") or ""):
            for at, word in enumerate(words(owner)):
                if len(word) > 1 and word not in noise and _singular(word) not in noise and not word.isdigit():
                    feature_weight[word] += 1 + degree[node["id"]]
                    position[word] = min(at, position.get(word, at))
        folders = [p.lower() for p in Path(str(node.get("source_file") or "").replace("\\", "/")).parent.parts]
        layer = next((hit for hit in (_layer(p, layers) for p in reversed(folders)) if hit), None) \
            or next((hit for hit in (_layer(w, layers) for w in reversed(words(owner))) if hit), None)
        if layer:
            layer_count[layer] += 1
    total = sum(feature_weight.values()) or 1
    top = sorted(feature_weight, key=lambda w: (-feature_weight[w], position[w], w))[:2]
    feature = " ".join(_title(w, acronyms) for w in top if feature_weight[w] / total >= MIN_FEATURE_SHARE)
    ranked = sorted(layer_count, key=lambda layer: (-layer_count[layer], layer))[:2]
    shown = [layer for layer in ranked if layer_count[layer] / len(product) >= MIN_LAYER_SHARE]
    if all(n.get("is_test") for n in code):
        shown = ["tests"]
    hub = _owner(_hub(product, degree))
    if feature and shown:
        return f"{feature}: {' + '.join(shown)}", hub
    if feature:
        return feature, hub
    if shown:
        joined = " + ".join(shown)
        return f"{joined[0].upper()}{joined[1:]} ({hub})", hub
    return hub, hub


def name_communities(graph: dict, overrides: dict | None = None, saved: dict[int, str] | None = None
                     ) -> tuple[dict[int, str], dict[int, str], list[str]]:
    """-> ({community: name}, {community: derived | override | saved}, warnings).
    `saved`: names to keep as they are (LLM labels from `graphify_all.py --label`); placeholders are never kept."""
    overrides = overrides or {"names": {}, "acronyms": [], "layers": {}}
    layers = {**LAYERS, **overrides.get("layers", {})}
    acronyms = {str(a).upper() for a in overrides.get("acronyms", [])}
    degree = _degrees(graph)
    groups = _members(graph)
    names, source, hubs = {}, {}, {}
    for cid, members in groups.items():
        kept = (saved or {}).get(cid)
        derived, hubs[cid] = describe(members, degree, layers, acronyms)
        if kept and kept != f"Community {cid}":
            names[cid], source[cid] = kept, "saved"
        else:
            names[cid], source[cid] = derived, "derived"
    taken = Counter(names.values())                                   # same name twice: append the hub class
    for cid in groups:
        if source[cid] == "derived" and taken[names[cid]] > 1:
            names[cid] = f"{names[cid]} [{hubs[cid]}]"
    taken = Counter(names.values())
    for cid in groups:
        if source[cid] == "derived" and taken[names[cid]] > 1:
            names[cid] = f"{names[cid]} #{cid}"
    warnings = []
    owner_of = {}
    for cid, members in groups.items():
        for node in members:
            for key in {str(node.get("qualname") or ""), str(node.get("label") or "")} - {""}:
                owner_of.setdefault(key, cid)
    for key, name in overrides.get("names", {}).items():
        cid = owner_of.get(str(key))
        if cid is None:
            warnings.append(f"override `{key}`: no node with that name in this graph")
        elif source[cid] == "override":
            warnings.append(f"override `{key}`: its community is already named \"{names[cid]}\" by an earlier entry")
        else:
            names[cid], source[cid] = str(name), "override"
    return names, source, warnings


def member_signatures(graph: dict) -> dict[int, str]:
    """graphify's membership fingerprint per community (cluster.community_member_sigs): with it beside the labels,
    a later `graphify cluster-only` keeps a name only where the community still has the same members."""
    out = {}
    for cid, members in _members(graph).items():
        digest = hashlib.sha256()
        for node_id in sorted(str(n["id"]) for n in members):
            digest.update(node_id.encode("utf-8", "replace"))
            digest.update(b"\x00")
        out[cid] = digest.hexdigest()[:16]
    return out


HEADING = re.compile(r"^(### Community (\d+) - )\"(.*)\"\s*$")
NAVIGATION = "## Community Hubs"


def rename_in_report(text: str, names: dict[int, str], previous: dict[int, str]) -> str:
    """GRAPH_REPORT.md with the new names: each community heading, the navigation list, and every "Community N"
    placeholder. `previous` (the names of the last run) lets a re-run rename the navigation list again."""
    old_to_new = {old: names[cid] for cid, old in previous.items() if cid in names}
    out, in_navigation = [], False
    for line in text.splitlines():
        heading = HEADING.match(line)
        if heading and int(heading.group(2)) in names:
            out.append(f"{heading.group(1)}\"{names[int(heading.group(2))]}\"")
            continue
        if line.startswith("## "):
            in_navigation = line.startswith(NAVIGATION)
        elif in_navigation and line.startswith("- ") and line[2:].strip() in old_to_new:
            line = f"- {old_to_new[line[2:].strip()]}"
        if not line.startswith("### Community "):
            line = re.sub(r"\bCommunity (\d+)\b",
                          lambda m: names.get(int(m.group(1)), m.group(0)), line)
        out.append(line)
    return "\n".join(out) + ("\n" if text.endswith("\n") else "")


def _saved_labels(path: Path) -> dict[int, str]:
    if not path.exists():
        return {}
    data = load_json(path)
    if not isinstance(data, dict) or any(not k.isdecimal() or str(int(k)) != k or not isinstance(v, str)
                                         for k, v in data.items()):
        raise ValueError(f"invalid label data in {path}")
    return {int(k): v for k, v in data.items()}


def _review_file(directory: Path) -> Path:
    # Keep this outside graphify-out: extraction can replace the entire directory.
    key = hashlib.sha256(rel(directory).encode()).hexdigest()
    return common.LOCAL_STATE / "community-labels" / f"{key}.json"


def _reviewed(directory: Path, graph: dict, previous: dict[int, str]) -> dict[str, str]:
    """Retain edits and saved names by member signature. Generated names remain disposable."""
    path = _review_file(directory)
    reviewed = load_json(path) if path.exists() else {}
    if not isinstance(reviewed, dict) or any(not isinstance(v, str) for v in reviewed.values()):
        raise ValueError(f"invalid label recovery file {path}")
    if not previous:
        return reviewed
    provenance = ((graph.get("graph") or {}).get("community_names") or {}).get("named_by", {})
    printed = {int(n["community"]): n.get("community_name") for n in graph.get("nodes", [])
               if n.get("community") is not None}
    edits = {k: v for k, v in previous.items() if v and v != f"Community {k}"
             and (v != printed.get(k) or provenance.get(str(k)) not in ("derived", "override"))}
    if edits:
        signed = _saved_labels(directory / "graphify-out" / (LABELS + ".sig"))
        members = member_signatures(graph) if graph else {}
        for k, name in edits.items():
            if k not in members or signed.get(k) != members[k]:
                raise ValueError(f"cannot verify membership for label {k}")
            reviewed[members[k]] = name
    return reviewed


def protect_labels(directory: Path, graph: dict) -> None:
    """Capture edits before either Graphify extraction path can replace the labels."""
    labels = directory / "graphify-out" / LABELS
    if labels.exists():
        reviewed = _reviewed(directory, graph, _saved_labels(labels))
        if reviewed:
            write_atomic(_review_file(directory), json.dumps(reviewed, ensure_ascii=False))


def apply(graph_dir: Path, *, keep_labels: bool = False, write: bool = True, staged: Path | None = None) -> dict:
    # The checkout owns overrides and saved labels even when building in isolation.
    out_dir = staged or graph_dir / "graphify-out"
    graph_path, labels_path = out_dir / "graph.json", out_dir / LABELS
    graph = load_json(graph_path)
    previous = _saved_labels(labels_path)
    # A fresh Graphify output has no kit naming stamp. Its labels are generated,
    # while the reviewed names were captured before reclustering.
    stamped = (graph.get("graph") or {}).get("community_names")
    reviewed = _reviewed(graph_dir, graph, previous if stamped else {})
    signatures = member_signatures(graph)
    saved = previous.copy() if keep_labels else {}
    for cid, signature in signatures.items():
        if signature in reviewed:
            saved[cid] = reviewed.pop(signature)
    names, source, warnings = name_communities(graph, load_overrides(), saved)
    path = _review_file(graph_dir)
    if reviewed:
        warnings.append(f"Membership changed. Review {len(reviewed)} saved name(s) in {path} "
                        "and migrate them to config/communities.yaml.")
    result = {"names": names, "source": source, "warnings": warnings}
    if not write:
        return result
    for node in graph["nodes"]:
        if node.get("community") is not None:
            node["community_name"] = names[int(node["community"])]
    graph["graph"] = graph.get("graph") or {}
    graph["graph"]["community_names"] = {
        "tool": "tools/context/community_names.py", "overrides": rel(OVERRIDES) if OVERRIDES.exists() else None,
        "named_by": {str(cid): how for cid, how in source.items()}}
    write_atomic(graph_path, json.dumps(graph, separators=(",", ":")))
    write_atomic(labels_path, json.dumps({str(cid): name for cid, name in names.items()}, ensure_ascii=False, indent=2))
    write_atomic(out_dir / f"{LABELS}.sig", json.dumps(signatures))
    if reviewed:
        write_atomic(path, json.dumps(reviewed, ensure_ascii=False))
    elif path.exists():
        path.unlink()
    report = out_dir / "GRAPH_REPORT.md"
    if report.exists():
        fallback = {cid: f"Community {cid}" for cid in names}
        write_atomic(report, rename_in_report(report.read_text(encoding="utf-8"), names, {**fallback, **previous}))
    return result


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("targets", nargs="*", help="service names, 'common', 'overall' (default: all)")
    parser.add_argument("--keep-labels", action="store_true",
                        help="keep the names already saved in .graphify_labels.json (LLM labels); derive the rest")
    parser.add_argument("--print", action="store_true", dest="show", help="print the names, write nothing")
    args = parser.parse_args()
    at_root = any(service_dir(t) is not None and service_dir(t).resolve() == ROOT.resolve() for t in code_targets())
    targets = args.targets or code_targets() + ([] if at_root else ["overall"])
    for target in targets:
        if target == "overall" and at_root:
            continue                       # a service at the repo root: its graph is the overall graph
        graph_dir = ROOT if target == "overall" else (COMMON if target == "common" else service_dir(target))
        if not (graph_dir / "graphify-out" / "graph.json").exists():
            print(f"  skip  {target:<13} no graphify-out/graph.json")
            continue
        result = apply(graph_dir, keep_labels=args.keep_labels, write=not args.show)
        how = Counter(result["source"].values())
        print(f"  {'names' if args.show else 'OK   '} {target:<13} {len(result['names'])} communities named ("
              + ", ".join(f"{count} {kind}" for kind, count in sorted(how.items())) + ")")
        for warning in result["warnings"]:
            print(f"        warning: {warning}")
        if args.show:
            for cid, name in result["names"].items():
                print(f"        {cid:>3}  {name}  [{result['source'][cid]}]")
    return 0


if __name__ == "__main__":
    sys.exit(main())
