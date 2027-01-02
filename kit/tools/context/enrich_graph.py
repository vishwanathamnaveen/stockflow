"""Enrich graphify graph.json nodes with code facts graphify does not store.

    python tools/context/enrich_graph.py              # every service + the shared library + overall graph
    python tools/context/enrich_graph.py orders       # one target

graphify (open-source, AST mode) stores per node: id, label, source_file, source_location (start line),
community. Docstrings become separate "rationale" nodes, and there are no signatures, end lines, bodies or
embeddings. This step adds, on every code node that maps to a symbol of the service's index (any language: see
tools/context/common.py and the language adapters):

  qualname, kind, language, signature, docstring, decorators, bases, fields (class attrs -> type), start_line,
  end_line, service, route (METHOD path), publishes / handles (event topics), business_rules, tests (per-test
  coverage), line_coverage, summary, embedding_text, content_hash

and graph-level metadata under graph["context_enrichment"]. graphify ignores unknown keys, so explain/query/
path/affected keep working. Re-run after every graphify build (scripts/graphify_all.py does it automatically).

The stamp records what the facts were built from: normalised hashes of the service's source files
(`source_hashes`) and digests of the non-code inputs (`inputs`: business rules, per-test coverage, published topics).
A change to source files needs a graphify rebuild; a change to only `inputs` needs just this step again (seconds,
idempotent).
"""
from __future__ import annotations

import argparse
import hashlib
import json
import re
import sys
from collections import defaultdict
from datetime import datetime, timezone
from functools import lru_cache
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from common import (COMMON, CONTEXT_ENGINE_VERSION, GRAPHS, ROOT, Symbol, build_config, build_config_hash,  # noqa: E402
                    business_rule_files, business_rule_id_pattern, code_targets, data_digest, handler_topics,
                    load_json, registry, rel, route_of, service_dir, service_prefix,
                    language_of, inspection, once_per_inspection, service_excludes, source_files, source_hashes, source_state,
                    symbol_index, write_atomic)

BODY_CHARS = 700
FACT_LIMIT = 16_384   # only a batch with both service and overall graphs needs this cache
PROGRESS_NODES = 5_000


def words(identifier: str) -> str:
    """snake_case / CamelCase -> space separated words (helps embedding models)."""
    spaced = re.sub(r"(?<=[a-z0-9])(?=[A-Z])", " ", identifier.replace("_", " "))
    return re.sub(r"\s+", " ", spaced).strip().lower()


@once_per_inspection
def business_rules() -> list[dict]:
    """Rows `| BR-nnn | rule | implemented in |` of the business-rule files (brownfield.business_rules.files).
    The implementing service is the first word of the last column when it names a service ("orders `domain.f`");
    otherwise the service whose code defines the cited symbols (single-service repos cite bare class names)."""
    rules = []
    row = re.compile(rf"\|\s*({business_rule_id_pattern()})\s*\|\s*(.+?)\s*\|\s*(.+?)\s*\|")
    for path in business_rule_files():
        if not path.exists():
            continue
        for line in path.read_text(encoding="utf-8", errors="replace").splitlines():
            m = row.match(line)
            if m:
                br, rule, impl = m.groups()
                service = impl.split()[0] if impl.split() and impl.split()[0] in registry() else None
                refs = re.findall(r"`([^`]+)`", impl)
                if service is None and refs:
                    service = _defining_service(refs)
                rules.append({"id": br, "rule": rule, "implemented_in": impl, "service": service, "refs": refs,
                              "source": rel(path)})
    return rules


def _defining_service(refs: list[str]) -> str | None:
    owners = [s for s in registry() if any(symbol_index(s).find(ref) for ref in refs)]
    return owners[0] if len(owners) == 1 else None


def rules_for(sym: Symbol, rules: list[dict], module_doc: str) -> list[dict]:
    out = []
    for rule in rules:
        cited = rule["service"] == sym.service and any(
            ref == sym.label() or ref == sym.qualname or ref.split(".")[-1] == sym.name and
            (ref.count(".") == 0 or ref.split(".")[0] == sym.module) for ref in rule["refs"])
        in_doc = rule["id"] in sym.docstring
        if cited or in_doc:
            out.append({"id": rule["id"], "rule": rule["rule"], "how": "cited in docs/business-rules.md" if cited else "docstring"})
    return out


@lru_cache(maxsize=16)
def _lines(text: str):
    # Bound additional memory even on large repositories. Key by content, never path.
    return text.splitlines()


def _source(sym: Symbol) -> str:
    text = symbol_index(sym.service).texts.get(sym.file)
    if text is None:
        text = (ROOT / sym.file).read_text(encoding="utf-8", errors="replace")
    return "\n".join(_lines(text)[sym.start - 1:sym.end])


@once_per_inspection
def _coverage(service: str) -> dict:
    path = ROOT / "var" / "quality" / f"{service}-coverage.json"
    if not path.exists():
        return {}
    return {k.replace("\\", "/"): _sorted_contexts(v) for k, v in load_json(path)["files"].items()}


def _sorted_contexts(data):
    """coverage.py lists each line's test contexts (per file, function and class) in run-dependent order; sort them
    so an identical test run yields an identical digest."""
    if isinstance(data, dict):
        return {k: ({line: sorted(tests) for line, tests in v.items()} if k == "contexts" and isinstance(v, dict)
                    else _sorted_contexts(v)) for k, v in data.items()}
    return data


LOCAL_INPUTS = {"coverage"}   # built from git-ignored files: verifiable on the machine that ran the tests, not in CI


@once_per_inspection
def _publications():
    """Keep duplicate (target, symbol) pairs for freshness, unique topics for node facts."""
    path = GRAPHS / "service-graph.json"
    inputs, topics = defaultdict(list), defaultdict(set)
    for edge in load_json(path)["edges"] if path.exists() else ():
        if edge["type"] == "publishes" and edge.get("symbol"):
            service, label, target = edge["source"], edge["symbol"], edge["target"]
            inputs[service].append((target, label))
            topics[service, label].add(target[6:])
    return ({s: sorted(rows) for s, rows in inputs.items()},
            {k: sorted(names) for k, names in topics.items()})


def enrichment_inputs(service: str, *, include_local: bool = True) -> dict[str, str | None]:
    """Digests of the non-code inputs whose facts enrichment copies onto nodes. A reworded business rule or a new
    coverage run changes node facts (and embedding text) without touching any .py file."""
    rules = business_rules()
    if rules:
        index = symbol_index(service)
        docstrings = " ".join(s.docstring for s in index.symbols)
        rules = [r for r in rules if r["service"] == service or r["id"] in docstrings]
        languages = index.languages
    else:
        # Without rules no fact below depends on a parsed symbol. Keep the
        # existing adapter format stamp without parsing entire codebases.
        languages = {language_of(p) for p in source_files(service_dir(service), exclude=service_excludes(service))}
    publishes = _publications()[0].get(service, [])
    out = {"business_rules": data_digest(rules), "publishes": data_digest(publishes), "summary_format": "2"}
    if "python" in languages:
        out["python_nested_classes"] = "1"
    if include_local:
        coverage = _coverage(service)
        out["coverage"] = data_digest(coverage) if coverage else None
    return out


def summary_doc(text: str) -> str:
    """Skip a leading license paragraph in the retrieval summary only."""
    paragraphs = re.split(r"\n\s*\n", text.strip())
    for paragraph in paragraphs:
        if not re.match(r"(?i)^(?:licensed (?:to|under) |copyright\b|spdx-license-identifier:|"
                        r"this (?:file|program) is (?:part of|free software)|permission is hereby granted)", paragraph):
            return paragraph.strip()
    return ""


def enrich_symbol(sym: Symbol, ctx: dict) -> dict:
    route = route_of(sym)
    publishes = ctx["publishes"].get((sym.service, sym.label()), []) if ctx["publishes"] else []
    handles = sorted(ctx["handlers"].get((sym.service, sym.qualname), []))
    rules = rules_for(sym, ctx["rules"], ctx["module_docs"].get(sym.file, ""))
    tests, coverage = [], None
    cov = ctx["coverage"].get(sym.service, {})
    base = service_prefix(sym.service) if cov else ""
    data = cov.get(sym.file[len(base):]) if cov and sym.file.startswith(base) else None
    if data:
        ids = set()
        for line, ctxs in data.get("contexts", {}).items():
            if sym.start <= int(line) <= sym.end:
                ids |= {c.split("|")[0] for c in ctxs if c}
        executed = [n for n in data["executed_lines"] if sym.start <= n <= sym.end]
        missing = [n for n in data["missing_lines"] if sym.start <= n <= sym.end]
        tests = sorted(ids)
        coverage = round(len(executed) / (len(executed) + len(missing)), 2) if executed or missing else None

    parts = [f"{sym.kind} {sym.qualname} in the {sym.service} service ({Path(sym.file).name})."]
    if route:
        parts.append(f"HTTP endpoint {route[0]} {route[1]}.")
    description = summary_doc(sym.docstring or "")
    if description:
        parts.append(description)
    elif module := summary_doc(ctx["module_docs"].get(sym.file) or ""):
        parts.append(f"Module: {module.splitlines()[0]}")
    if publishes:
        parts.append(f"Publishes events: {', '.join(publishes)}.")
    if handles:
        parts.append(f"Handles events: {', '.join(handles)}.")
    if sym.fields:
        parts.append("Fields: " + ", ".join(f"{k} ({v})" for k, v in sym.fields.items()) + ".")
    for rule in rules:
        parts.append(f"Business rule {rule['id']}: {rule['rule']}")
    summary = " ".join(parts)
    embedding_text = "\n".join([
        summary,
        f"Name: {words(sym.qualname)}. Signature: {sym.signature}",
        f"Code: {_source(sym)[:BODY_CHARS]}",
    ])
    return {
        "qualname": sym.qualname, "kind": sym.kind, "language": sym.language, "service": sym.service,
        "signature": sym.signature, "docstring": sym.docstring, "decorators": sym.decorators,
        "bases": sym.bases, "fields": sym.fields, "start_line": sym.start, "end_line": sym.end,
        "route": f"{route[0]} {route[1]}" if route else None, "publishes": publishes, "handles": handles,
        "business_rules": rules, "tests": tests, "line_coverage": coverage, "is_test": sym.is_test,
        "summary": summary, "embedding_text": embedding_text,
        "content_hash": hashlib.sha1(embedding_text.encode("utf-8")).hexdigest()[:16],
    }


@once_per_inspection
def _prefixes():
    # Preserve registry order for nested paths. A root target is the last fallback.
    pairs = [(service_prefix(name), name) for name in registry()]
    root = next((name for prefix, name in pairs if not prefix), None)
    prefixes = [(prefix, name) for prefix, name in pairs if prefix]
    if COMMON is not None:
        prefixes.append((rel(COMMON) + "/", "common"))
    return prefixes, root


@once_per_inspection
def _service_of(path: str) -> str | None:
    prefixes, root = _prefixes()
    for prefix, service in prefixes:
        if path.startswith(prefix):
            return service
    return root


def _facts(sym: Symbol, ctx: dict) -> dict:
    # The same indexed symbol can occur in both the service and overall graphs.
    # Identity distinguishes overloads even on the same line. Retaining the
    # object prevents ID reuse if a service leaves the symbol index LRU.
    cache = ctx.get("facts")
    if cache is None:
        return enrich_symbol(sym, ctx)
    key = id(sym)
    if key in cache:
        return cache[key][1]
    facts = enrich_symbol(sym, ctx)
    if len(cache) < FACT_LIMIT:
        cache[key] = (sym, facts)
    return facts


def _identity(node):
    return (node["id"], node.get("source_file"), node.get("label"), node.get("source_location"))


def _previous(path, changed):
    """Keep only kit facts. Graphify owns current links, community membership and raw node metadata."""
    graph = load_json(path)
    fields = graph["graph"]["context_enrichment"]["fields"] + ["is_test"]
    # Graph-specific rationale can change across service boundaries. Recompute these nodes.
    explained = {e["target"] for e in graph["links"] if e["relation"] == "rationale_for"}
    result = {}
    for node in graph["nodes"]:
        if node.get("file_type") != "code" or not node.get("source_file") or node["id"] in explained:
            continue
        service = _service_of(node["source_file"].replace("\\", "/"))
        if not service or service in changed:
            continue
        keys = fields if node.get("content_hash") else ("docstring", "kind", "service") if node.get("service") else ()
        result[_identity(node)] = {k: node[k] for k in keys if k in node}
    return result


def _load_service(ctx, service):
    if service in ctx["indexed"]:
        return
    ctx["module_docs"].update(symbol_index(service).module_docs)
    if service in registry():
        for topic, handler in handler_topics(service).items():
            ctx["handlers"].setdefault((service, handler), []).append(topic)
    ctx["coverage"][service] = _coverage(service)
    ctx["indexed"].add(service)


def enrich(target: str, ctx: dict) -> dict:
    graph_dir = ROOT if target == "overall" else service_dir(target)
    path = graph_dir / "graphify-out" / "graph.json"
    graph = load_json(path)
    base = "" if target == "overall" else service_prefix(target)
    rationale = {}   # graphify docstring nodes -> text, keyed by the node they explain
    by_id = {n["id"]: n for n in graph["nodes"]}
    for link in graph["links"]:
        if link["relation"] == "rationale_for" and link["source"] in by_id:
            rationale[link["target"]] = by_id[link["source"]]["label"]
    enriched = reused = 0
    previous = ctx.get("previous") if target == "overall" else None
    total = len(graph["nodes"])
    for pos, node in enumerate(graph["nodes"], 1):
        if ctx.get("progress") and pos % PROGRESS_NODES == 0:
            print(f"  {target}  mapping node {pos}/{total}", flush=True)
        if node.get("file_type") != "code" or not node.get("source_file"):
            continue
        file = f"{base}{node['source_file']}".replace("\\", "/")
        service = target if target != "overall" else _service_of(file)
        if service is None:
            continue
        if previous and node["id"] not in rationale:
            facts = previous.get(_identity(node))
            if facts is not None:
                node.update(facts)
                enriched += int("content_hash" in facts)
                reused += 1
                continue
        if "indexed" in ctx:
            _load_service(ctx, service)
        index = symbol_index(service)
        sym = index.for_graph_node(file, node)
        if sym is None:
            if file in index.module_docs and node["label"] == Path(file).name:
                node["docstring"] = index.module_docs[file]
                node["kind"] = "module"
                node["service"] = service
            continue
        node.update(_facts(sym, ctx))
        if not node["docstring"] and node["id"] in rationale:
            node["docstring"] = rationale[node["id"]]
        enriched += 1
    graph["graph"] = graph.get("graph") or {}
    stamp = {
        "version": CONTEXT_ENGINE_VERSION, "config_hash": build_config_hash(), "build_config": ctx["build_config"],
        "tool": "tools/context/enrich_graph.py", "commit": ctx["source_state"]["base_commit"], **ctx["source_state"],
        "enriched_at": datetime.now(timezone.utc).isoformat(timespec="seconds"), "nodes_enriched": enriched,
        "fields": ["qualname", "kind", "language", "service", "signature", "docstring", "decorators", "bases", "fields",
                   "start_line", "end_line", "route", "publishes", "handles", "business_rules", "tests",
                   "line_coverage", "summary", "embedding_text", "content_hash"],
    }
    if target != "overall":   # freshness is checked per service; the overall graph is rebuilt with any of them
        stamp["source_hashes"] = source_hashes(graph_dir)
        stamp["inputs"] = enrichment_inputs(target)
    graph["graph"]["context_enrichment"] = stamp
    if ctx.get("progress") and total >= PROGRESS_NODES:
        print(f"  {target}  writing {total} nodes", flush=True)
    write_atomic(path, json.dumps(graph, separators=(",", ":")))
    code_nodes = sum(1 for n in graph["nodes"] if n.get("file_type") == "code")
    return {"target": target, "code_nodes": code_nodes, "enriched": enriched, "reused": reused}


def context(*, progress=False, reuse=False, services=None) -> dict:
    services = code_targets() if services is None else services
    ctx = {"module_docs": {}, "coverage": {}, "handlers": {}, "indexed": set(),
           "progress": progress, "facts": {} if reuse else None}
    for pos, service in enumerate(services, 1):
        if progress and (pos == 1 or pos % 10 == 0 or pos == len(services)):
            print(f"  Indexing symbols {pos}/{len(services)} ({service})", flush=True)
        _load_service(ctx, service)
    if progress:
        print("  Reading event, coverage and source inputs", flush=True)
    ctx.update(publishes=_publications()[1], rules=business_rules(), build_config=build_config(),
               source_state=source_state())
    return ctx


@inspection()
def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("targets", nargs="*", help="service names, 'common', 'overall' (default: all)")
    parser.add_argument("--previous-overall", type=Path, help=argparse.SUPPRESS)
    parser.add_argument("--changed-leaf", action="append", default=[], help=argparse.SUPPRESS)
    args = parser.parse_args()
    separate = not any(service_dir(t) is not None and service_dir(t).resolve() == ROOT.resolve() for t in code_targets())
    targets = args.targets or code_targets() + (["overall"] if separate else [])
    symbol_index.cache_clear()
    changed = [s for s in targets if s != "overall"]
    # Deferred leaves have already been written. Recompute their aggregate
    # mappings without writing the leaves a second time.
    changed = sorted(set(changed).union(args.changed_leaf)) if args.changed_leaf else changed
    partial = args.previous_overall or "overall" not in targets
    ctx = context(progress=True, reuse=separate and "overall" in targets and len(targets) > 1,
                  services=changed if partial else None)
    if args.previous_overall:
        ctx["previous"] = _previous(args.previous_overall, set(changed))
    failed = False
    for pos, target in enumerate(targets, 1):
        if target == "overall" and not separate:
            continue                       # a service at the repo root: its graph is the overall graph
        graph_dir = ROOT if target == "overall" else (COMMON if target == "common" else service_dir(target))
        if not (graph_dir / "graphify-out" / "graph.json").exists():
            print(f"  FAIL  {target:<13} no graphify-out/graph.json", flush=True)
            failed = True
            continue
        print(f"  Enriching graph {pos}/{len(targets)} ({target})", flush=True)
        result = enrich(target, ctx)
        print(f"  OK    {target:<13} enriched {result['enriched']}/{result['code_nodes']} code nodes"
              f" (reused {result['reused']} mappings)", flush=True)
    return int(failed)


if __name__ == "__main__":
    sys.exit(main())
