"""Evidence for a codebase question (`wiki.py query`, used by /ask-codebase). Read-only.

    python tools/context/wiki.py query "where could ordering change if discontinued items are hidden?"
    python tools/context/wiki.py query "how is the SLA computed?" --service orders --out var/wiki/answer.json

1. resolve the snapshot and check the core context is fresh (stale: exit 2 unless --allow-stale, then marked)
2. retrieve with the existing hybrid search (semantic_index.py: FAISS + BM25 over code, rules, APIs, topics,
   documents, configuration); a question need not use the code's vocabulary
3. map every hit to original evidence and expand a bounded set of typed relationships: callers / callees (code
   graph calls; inferred ones labelled), the API a handler serves, REST clients and event publishers / consumers
   (service graph), cited business rules, per-test coverage and QA cases
4. read the spans from the working tree now, so the answer cites current lines
5. list wiki pages that cite the same evidence, only from a published generation that is still fresh, as
   orientation (`derived: true`); behavioural conclusions must cite the original evidence

The result has the fields of the answer contract: snapshot_id, freshness, citations (evidence with excerpts),
related_entities, dependency_paths, wiki_pages, unknowns, truncation. The agent answers from it; this tool never
answers, never edits code and never creates a manifest (a change request goes to /build-context).
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

from common import rel, write_atomic
import wiki_store as store
from wiki_evidence import Catalog, snapshot

MAX_EVIDENCE = 40
MAX_HITS = 12


def _hit_evidence(cat: Catalog, hit: dict) -> tuple[list[str], list]:
    """Evidence ids for one search hit, plus the code symbols it stands for (expanded afterwards)."""
    kind, hid = hit["type"], hit["id"]
    if kind == "code":
        service, node_id = hid[len("code:"):].split(":", 1)
        if service not in cat.targets:
            return [], []
        for key, node in cat.nodes.get(service, {}).items():
            if node["id"].endswith(node_id) or node_id.endswith(node["id"]):
                sym = cat.symbol(key)
                if sym is not None:
                    return [cat.code(sym)], [sym]
        return [], []
    if kind == "api":
        api = next((a for a in cat.sg.get("apis", []) if f"api:{a['id']}" == hid), None)
        if api is None:
            return [], []
        handler = cat.handler(api)
        return [cat.api(api)] + ([cat.code(handler)] if handler else []), [handler] if handler else []
    if kind == "rule":
        rule = next((r for r in cat.rules() if f"rule:{r['id']}" == hid), None)
        if rule is None:
            return [], []
        syms = cat.rule_symbols(rule)
        return [cat.rule(rule)] + [cat.code(s) for s in syms[:3]], syms[:3]
    if kind == "doc":
        path = hid[len("doc:"):].rsplit("#", 1)[0]
        title = hit["title"].split(" — ", 1)[-1].strip()
        sec = next((s for s in cat.doc_sections() if s["file"] == path and s["title"] == title), None)
        return ([cat.doc(sec)] if sec else []), []
    if kind == "config":
        service = hit.get("service")
        prefix = hid.rsplit(":", 1)[-1]
        ids = [i for i in (cat.config(service) if service in cat.services else [])
               if cat.records[i]["facts"]["key"].startswith(prefix)]
        return ids[:6], []
    if kind == "service":
        return [cat.registry_entry(hit["service"])], []
    if kind == "topic":
        topic = hid[len("topic:"):]
        return [cat.sg_edge(e) for e in cat.sg.get("edges", []) if f"topic:{topic}" in (e["source"], e["target"])], []
    return [], []


def evidence_for(question: str, *, service: str | None = None, k: int = 8, allow_stale: bool = False) -> tuple[int, dict]:
    import wiki
    import semantic_index
    core = wiki.core_freshness()
    if core["state"] != "fresh" and not allow_stale:
        return 2, {"error": f"context engine stale ({', '.join(core['stale'])}): run /refresh-context first",
                   "freshness": core}
    if not semantic_index.available():
        return 5, {"error": "semantic search unavailable (faiss / sentence-transformers or graphs/semantic/ missing): "
                            "python scripts/setup_toolchain.py, then /refresh-context"}
    snap, _ = snapshot()
    cat = Catalog(wiki.policy()["exclude_paths"])
    hits = semantic_index.search(question, k=min(k, MAX_HITS), service=service)
    evidence, related, paths, unknowns = [], {}, [], []
    truncated = False

    def add(gid: str) -> None:
        nonlocal truncated
        if gid in evidence:
            return
        if len(evidence) >= MAX_EVIDENCE:
            truncated = True
            return
        evidence.append(gid)

    seeds = []
    for hit in hits:
        ids, syms = _hit_evidence(cat, hit)
        for gid in ids:
            add(gid)
        seeds += [s for s in syms if s is not None]
        if not ids:
            unknowns.append(f"search hit {hit['id']} could not be resolved to source evidence")
    for sym in seeds:
        related[sym.key] = {"symbol": sym.qualname, "service": sym.service, "file": sym.file, "line": sym.start}
        targets = [(sym, None)] + cat.interfaces_of(sym)   # callers also reach an implementation via its interface
        for target, via in targets:
            if via:
                add(cat.code(target))
                add(via)
                paths.append({"path": [_name(target), _name(sym)], "edge": "implemented by", "resolution": "static"})
            callers = cat.callers_of(target)
            for caller, link in [c for c in callers if not c[0].is_test][:4] + [c for c in callers if c[0].is_test][:2]:
                add(cat.code(caller))
                add(cat.link(caller, target, link))
                paths.append({"path": [_name(caller), _name(target)], "edge": "test" if caller.is_test else link["relation"],
                              "resolution": "inferred (name-based)" if link.get("confidence") == "INFERRED" else "static"})
        for callee, link in cat.calls_from(sym)[:4]:
            add(cat.code(callee))
            add(cat.link(sym, callee, link))
            paths.append({"path": [_name(sym), _name(callee)], "edge": link["relation"],
                          "resolution": "inferred (name-based)" if link.get("confidence") == "INFERRED" else "static"})
        for e, how in cat.outbound(sym):
            add(cat.sg_edge(e))
            sources = "+".join(e.get("evidence") or [])
            paths.append({"path": [_name(sym), e["api"] if e["type"] == "rest" else "event " + e["target"][6:]],
                          "edge": e["type"], "resolution": sources if how == "static" else f"{how}; edge: {sources}"})
        for rid in cat.records[cat.code(sym)]["facts"].get("business_rules") or []:
            rule = next((r for r in cat.rules() if r["id"] == rid), None)
            if rule:
                add(cat.rule(rule))
        if not cat.records[cat.code(sym)]["facts"].get("tests"):
            unknowns.append(f"{sym.qualname}: no per-test coverage recorded")
    services = sorted({cat.records[g]["service"] for g in evidence if cat.records[g].get("service")})
    for s in services:
        inbound = [e for e in cat.sg.get("edges", []) if e["type"] in ("rest", "consumes") and e["target"] == s]
        if not inbound:
            unknowns.append(f"no consumers of {s} found in the declared boundary (registered services, contracts, "
                            "code conventions, traces); external callers are unknown, not absent")
    if not hits:
        unknowns.append("semantic search returned nothing for this question")
    wiki_pages = _wiki_pages(set(evidence))
    citations = [{k: cat.records[g].get(k) for k in ("id", "kind", "service", "path", "start", "end", "symbol",
                                                      "resolution", "facts", "excerpt", "truncated")} for g in evidence]
    return 0, {
        "question": question, "snapshot_id": snap["snapshot_id"], "base_commit": snap["base_commit"],
        "working_tree": snap["working_tree"], "freshness": core,
        "retrieval": [{"rank": i + 1, "id": h["id"], "type": h["type"], "service": h["service"], "title": h["title"],
                       "fused": h["fused"]} for i, h in enumerate(hits)],
        "citations": citations, "related_entities": list(related.values()),
        "dependency_paths": list({json.dumps(p, sort_keys=True): p for p in paths}.values())[:40],
        "wiki_pages": wiki_pages, "unknowns": list(dict.fromkeys(unknowns)),
        "truncation": {"evidence_limit": MAX_EVIDENCE, "truncated": truncated, "hits": len(hits)},
        "answer_contract": ["answer", "snapshot_id", "citations", "related_entities", "dependency_paths", "unknowns",
                            "freshness", "truncation"],
    }


def _name(sym) -> str:
    """service:module.qualname, so same-named functions in different modules or services stay distinct."""
    return f"{sym.service}:{sym.label()}"


def _wiki_pages(evidence: set[str]) -> list[dict]:
    """Published pages citing the same evidence: orientation only, and only while the generation is fresh."""
    cur = store.current()
    if cur is None:
        return []
    status_path = store.VAR / "status.json"
    status = json.loads(status_path.read_text(encoding="utf-8")) if status_path.exists() else {}
    stale = set(status.get("stale_pages") or []) | set(status.get("removed_pages") or [])
    if status.get("generation") != cur["generation"] or (status.get("core") or {}).get("state") != "fresh":
        return []    # unknown or stale freshness: never mix stale prose with fresh source
    reg = json.loads((cur["dir"] / "registry.json").read_text(encoding="utf-8"))
    out = []
    for entry in reg["pages"]:
        if entry["page_id"] in stale:
            continue
        record = store.page_record(cur["dir"], entry["page_id"])
        shared = sorted(evidence & set(record["evidence"]))
        if shared:
            out.append({"page_id": entry["page_id"], "title": entry["title"], "generation": cur["generation"],
                        "file": rel(cur["dir"] / "site" / entry["file"]), "shared_evidence": len(shared),
                        "derived": True})
    return sorted(out, key=lambda p: -p["shared_evidence"])[:8]


def main(args, pol: dict) -> int:
    code, result = evidence_for(args.question, service=args.service, k=args.k, allow_stale=args.allow_stale)
    text = json.dumps(result, indent=1)
    if args.out:
        write_atomic(args.out if args.out.is_absolute() else Path.cwd() / args.out, text)
        print(f"{len(result.get('citations', []))} evidence records, {len(result.get('wiki_pages', []))} wiki pages "
              f"-> {args.out}")
    else:
        print(text)
    if code:
        print(result.get("error"), file=sys.stderr)
    return code
