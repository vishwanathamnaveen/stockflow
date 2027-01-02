"""Build a Context Manifest + the change document for a task (feature, bug fix, refactor, config change).

    python tools/context/manifest.py --task "Add a discount_cents field to orders" --service orders
    python tools/context/manifest.py --task-file artifacts/changes/CR-042/change.md --id CR-042 --seed domain.update_order --seed discount_cents

Writes artifacts/changes/<id>/context-manifest.yaml (machine evidence) and the generated summary + impact-analysis
blocks of change.md (the one review document: task, impact, plan, approval); the rest of change.md is never touched.

The manifest is deterministic evidence. The context-manifest-builder subagent reads
it, confirms or corrects the seeds (re-running with --seed), and adds judgement
(unknowns, conflicts) — it may raise risk or lower confidence, never the reverse.

Graphs used:
  code graph      services/<svc>/graphify-out/graph.json (graphify) + AST symbol index
  service graph   graphs/service-graph.json (tools/context/service_graph.py)
  quality graph   var/quality/<svc>-coverage.json (line coverage from scripts/run_tests.py; per-test where the
                  coverage format records it)
  test cases      brownfield.test_cases (QA repositories: Zephyr / Xray JSON, Gherkin, CSV), tools/context/test_cases.py
  knowledge       docs/**, README.md, contracts/events.yaml, docs/business-rules.md
  configuration   config/services.yaml, env vars; config/flags.json, config/subscriptions.yaml when present
  git history     batched literal paths for affected files
  runtime         runtime evidence on service-graph edges (var/traces)
  memory          artifacts/memory/episodes.jsonl
"""
from __future__ import annotations

import argparse
import hashlib
from functools import lru_cache
import json
import re
import sys
from collections import Counter, defaultdict
from datetime import date
from pathlib import Path

import yaml

sys.path.insert(0, str(Path(__file__).resolve().parent))
import analysis_evidence as ae  # noqa: E402
import enrich_graph  # noqa: E402
import evidence_review  # noqa: E402
import boundary_evidence  # noqa: E402
import mybatis  # noqa: E402
import story  # noqa: E402
import scope_proposals  # noqa: E402
import common  # noqa: E402
import service_graph as sg  # noqa: E402
import conventions  # noqa: E402
import test_cases as qa  # noqa: E402
from common import (write_atomic, DEFAULT_CONFIG_FILES, WORKFLOW_POLICY_VERSION, config_entries, config_files,  # noqa: E402,F401
                    config_key_norm, config_readers, effective_workflow, file_digest, load_yaml, source_state, stricter)
from common import LOCAL_STATE, RefreshLocked, normalized_md5, product_paths, refresh_lock  # noqa: E402
from common import (CHANGES, COMMON, has_git, product_files, CONTEXT_ENGINE_VERSION, GRAPHS, MEMORY, QUALITY, ROOT, Symbol, brownfield_config,  # noqa: E402
                    build_config, build_config_hash, business_rule_id_pattern, git, handler_topics, source_state_files,
                    EVALUATION_SECTION, VERIFICATION_SECTION, put_section_block, section_body, is_test_path,
                    head_commit, graph_root_matches, is_business_rule_file, knowledge_excluded, load_json, migration_markers,
                    openapi_file, in_service, refresh_in_progress, registry, rel, route_of, service_dir, service_prefix, sql_catalog, sql_name, sql_reach, sql_table, sql_uses,
                    doc_paths, source_extensions, source_files, source_hashes, service_excludes, split_words,
                    symbol_index, test_case_sources)

STOPWORDS = set("""
a an the and or but if of to in on at by for with from into onto as is are was were be been being it its this that these
those there their them they we our you your should must can could would will shall may might do does did done not no
when where which who whom whose what why how all any each every some such only also than then so too very just via per
new add adds added adding make makes made allow allows allowed support supports need needs needed want wants use uses used
using get gets set sets update updates updated updating change changes changed changing fix fixes fixed fixing bug issue
issues problem wrong incorrect error errors fail fails failed failing broken currently still always never instead return
returns returned field fields value values data service services api apis endpoint endpoint endpoints request response
user users customer customers system code feature task story able ensure existing current field
""".split())
TYPE_HINTS = {
    "bug": {"bug", "fix", "fixes", "wrong", "incorrect", "error", "fails", "failing", "broken", "crash", "regression", "doesn't", "not"},
    "feature": {"add", "adds", "new", "support", "introduce", "allow", "enable", "expose"},
    "refactor": {"refactor", "rename", "cleanup", "extract", "simplify", "restructure", "move"},
    "config": {"flag", "config", "configuration", "toggle", "timeout", "retry", "retries", "threshold"},
}
IDENT = re.compile(r"`([^`]+)`|\b([A-Za-z_][A-Za-z0-9_]*(?:\.[A-Za-z_][A-Za-z0-9_]*)+|[a-z0-9]+_[a-z0-9_]+|"
                   r"[A-Z][a-z0-9]+(?:[A-Z][a-z0-9]+)+|[a-z][a-z0-9]*(?:[A-Z][a-z0-9]+)+|[A-Z][A-Z0-9]*_[A-Z0-9_]+)\b")
# the path may not follow a letter directly: "pass/fail" is prose, not an API path
API_RE = re.compile(r"\b(GET|POST|PUT|PATCH|DELETE)?\s*(?<![A-Za-z0-9_])(/[A-Za-z0-9_{}/.\-]+)")
HTTP_CALL = re.compile(r"^(?:(GET|POST|PUT|PATCH|DELETE)\s+)?/\S*$", re.I)
QUERY_PARAM = re.compile(r"[?&]([A-Za-z_][A-Za-z0-9_]*)=")
BR_RE = re.compile(rf"\b(?:{business_rule_id_pattern()})\b")


# --------------------------------------------------------------------------- intake


TYPE_FIELD = re.compile(r"^\W*type\W*:\W*([A-Za-z-]+)", re.I | re.M)      # ticket header: "**Type:** Story"
TYPE_NAMES = {"story": "feature", "feature": "feature", "enhancement": "feature", "bug": "bug", "defect": "bug",
              "fix": "bug", "refactor": "refactor", "refactoring": "refactor", "config": "config",
              "configuration": "config", "change": "change"}


def intake_type(doc, explicit=None):
    intake = section_body(doc, "Intake classification") or ""
    ticket = re.search(r"(?im)^\|\s*\**type\**\s*\|\s*(\w+)", intake)
    return explicit or (TYPE_NAMES.get(ticket[1].lower()) if ticket else None)


def config_alias(name, locations):
    """Only a complete, unique relaxed key can resolve an environment spelling."""
    aliases = {key for key, _ in locations if config_key_norm(key).replace(".", "") == config_key_norm(name)}
    return next(iter(aliases)) if len(aliases) == 1 else None


def classify(task: str) -> str:
    stated = TYPE_FIELD.search(task)
    if stated and stated.group(1).lower() in TYPE_NAMES:      # the ticket's own type beats word counting
        return TYPE_NAMES[stated.group(1).lower()]
    words = set(re.findall(r"[a-z']+", task.lower()))
    scores = {kind: len(words & hints) for kind, hints in TYPE_HINTS.items()}
    best = max(scores.values())
    top = [kind for kind, score in scores.items() if score == best]
    return top[0] if best and len(top) == 1 else "change"   # a tie is not evidence for either type


def stems(word: str) -> set[str]:
    out = {word}
    for suffix, repl in (("ies", "y"), ("ing", ""), ("ing", "e"), ("ed", ""), ("ed", "e"), ("es", ""), ("s", "")):
        if word.endswith(suffix) and len(word) - len(suffix) >= 3:
            out.add(word[: -len(suffix)] + repl)
    return out


# Ticket metadata values are not task words: "**Priority:** Low" would match `on_stock_low`. The services field
# stays, because the services a ticket names are evidence for the primary service.
TICKET_META = re.compile(r"\*{0,2}\b(?:type|priority|status|sprint|story points?|points|assignee|reporter|labels?|"
                         r"epic|severity|estimate)\b\*{0,2}\s*:\s*\*{0,2}[^|\n*.;]{0,40}", re.I)
# The persona and the benefit of a user story say who and why, not where in the code: "As a Fulfillment Analyst"
# would seed the FulfillmentAnalyst entity. The semantic search still reads the whole text.
PERSONA = re.compile(r"\bAs an?\s+[^,\n]{1,80},", re.I)
BENEFIT = re.compile(r"\bso that\b[^.\n]*", re.I)
# "carrying the same fields as `purchase_order.submitted`": the named thing is a model to copy, not a landing point
REFERENCE = re.compile(r"\b(?:same\s+(?:\w+\s+){0,2}as|like|similar to|as in|modell?ed on|copy of)\s*$", re.I)
LITERALS = {"null", "none", "nil", "true", "false", "undefined", "nan"}
JSON_KEY = re.compile(r"\"([A-Za-z_][A-Za-z0-9_]*)\"\s*:")
# A business rule cited as a constraint ("BR-025 unchanged") is context for the change, not where it lands.
KEPT = re.compile(r"\b(?:unchanged|not change|no change|does not change|do not change|must not change|stays?|"
                  r"remains?|kept|still|as today|as before|out of scope)\b", re.I)


def naming_text(task: str) -> str:
    """The task text that name matching reads: without ticket metadata values, persona and benefit clauses."""
    return BENEFIT.sub(" ", PERSONA.sub(" ", TICKET_META.sub(" ", task)))


def change_text(task: str) -> str:
    """naming_text without the sentences that say what stays as it is ("Line quantity limits and pricing do not
    change"): words there name code the change must leave alone, so they seed no field or word match. They still
    count for choosing the primary service."""
    return "".join(" " * len(part) if KEPT.search(part) else part
                   for part in re.split(r"((?<=[.;!?])\s+|\n)", naming_text(task)))


def changing_rules(task: str) -> list[str]:
    """Business-rule ids the task changes: those cited in a sentence that does not say the rule is kept."""
    out = set()
    for sentence in re.split(r"(?<=[.;!?])\s+|\n", task):
        if not KEPT.search(sentence):
            out |= set(BR_RE.findall(sentence))
    return sorted(out)


def extract_terms(task: str) -> dict:
    # Query parameters (`?name_prefix=...`) are request inputs: a new one is an additive API change, never an
    # entity shape change, so they are kept apart from identifiers (found by the e2e test of CR-20261004).
    query_params = list(dict.fromkeys(QUERY_PARAM.findall(task)))
    rules = sorted(set(BR_RE.findall(task)))
    task = naming_text(task)
    identifiers, references = [], []
    # an API path's parameters (`{order_number}`) name request inputs, not fields the task changes: identifiers
    # are read from the text without the paths (API_RE below still takes the paths)
    for match in IDENT.finditer(API_RE.sub(lambda m: " " * len(m.group(0)), task)):
        quoted, bare = match.group(1), match.group(2)
        token = (quoted or bare or "").strip().rstrip("()")
        if REFERENCE.search(task[max(0, match.start() - 40):match.start()]):
            if token not in references:
                references.append(token)
            continue
        if bare and task[match.end():match.end() + 2] == ".*":
            token += ".*"       # `orders.retry.*` names a configuration namespace (resolve_identifier), not the key orders.retry
        if quoted and ("/" in token or HTTP_CALL.match(token)):
            continue        # an API example such as `GET /products?x=1`: API_RE takes the path, QUERY_PARAM the params
        comparison = re.match(r"([A-Za-z_][A-Za-z0-9_.]*)\s*(?:[=!<>]=?|:)\s*\S", token) if quoted else None
        if comparison:
            token = comparison.group(1)   # `qcReviewCount = 0` names the field qcReviewCount, not a new concept
        elif quoted and re.search(r"[{}\[\]\"'<>\s,]", token):
            # a literal (`{"reason": "<text>"}`): the keys it names are the identifiers, the rest is example data
            for key in JSON_KEY.findall(token):
                if key not in identifiers and key.lower() not in STOPWORDS | LITERALS:
                    identifiers.append(key)
            continue
        if token.lower() in LITERALS:
            continue        # `null`, `true`: values, not names
        if token and token.lower() not in STOPWORDS and token not in identifiers and token not in query_params:
            identifiers.append(token)
    # unique, and without the full stop of a sentence that ends in a path ("... from GET /x/{id}.")
    apis = list(dict.fromkeys((m.group(1) or "", m.group(2).rstrip(".")) for m in API_RE.finditer(task)
                              if len(m.group(2).rstrip(".")) > 1))
    words = [w for w in re.findall(r"[a-z][a-z0-9]{2,}", task.lower()) if w not in STOPWORDS]
    bigrams = [f"{a}_{b}" for a, b in zip(words, words[1:])]
    change_words = set(re.findall(r"[a-z][a-z0-9]{2,}", change_text(task).lower()))
    # Service IDs can be short, hyphenated or stop words. Keep complete tokens
    # separately from the filtered words used for matching code.
    service_tokens = set(re.findall(r"\w+(?:[.-]\w+)*", task.casefold()))
    return {"identifiers": identifiers, "references": references, "apis": apis, "query_params": query_params,
            "service_tokens": service_tokens,
            "change_words": sorted(change_words),
            "business_rules": rules, "changing_rules": changing_rules(task),
            "words": list(dict.fromkeys(words)), "bigrams": list(dict.fromkeys(bigrams))}


def intake_terms(task, answers):
    """A title ending in 'queue' and an answer starting with 'list' do not name QueueList."""
    parts = story.lexical_parts(task, answers)
    if len(parts) == 1:
        return extract_terms(task)
    terms = extract_terms("\n\n".join(parts))
    segments = [extract_terms(part) for part in parts]
    terms["bigrams"] = list(dict.fromkeys(b for segment in segments for b in segment["bigrams"]))
    terms["phrases"] = {tuple(segment["words"][i:i+n]) for segment in segments
                        for n in (2, 3) for i in range(len(segment["words"])-n+1)}
    return terms


def route_matches(routes, method, path):
    """Use exact routes first, then the most specific compatible templates. Do not break ties by order."""
    candidates = [(key, route) for key, route in routes if route and (not method or route[0] == method)]
    exact = [key for key, route in candidates if route[1] == path]
    if exact:
        return exact
    parts = ["{p}" if p.startswith("{") else p for p in path.strip("/").split("/")]
    matches = [(key, route[1].count("{")) for key, route in candidates
               if sg.openapi_path_regex(route[1]).match(path) and sg.compatible_constraints(route[1], parts)]
    best = min((count for _, count in matches), default=None)
    return [key for key, count in matches if count == best]


@common.once_per_inspection
def analysis_targets():
    return common.analysis_targets(registry())


def resolve_service(terms: dict, explicit: str | None) -> tuple[str, dict[str, int]]:
    if explicit:
        if explicit not in registry() and (explicit != "common" or explicit not in common.code_targets()):
            raise SystemExit(f"unknown service {explicit}")
        return explicit, {}  # No inferred scores. Cross-service impact still runs.
    services = analysis_targets()
    scores: dict[str, int] = {}
    api_votes = Counter()
    for method, path in terms["apis"]:
        routes = [(a["service"], (a["method"], a["path"])) for a in _apis()]
        api_votes.update(set(route_matches(routes, method, path)))
    names = terms.get("service_tokens", terms["words"])
    for service in services:
        index = symbol_index(service)
        product = index.product_symbols()
        vocab = {s.name.lower() for s in product} | {f.lower() for fs in index.class_fields.values() for f in fs}
        tokens = {t for v in vocab for t in v.split("_")}
        tokens |= {w for s in product if s.language != "python" for w in s.words}
        tokens |= {w for fs in index.class_fields.values() for f in fs for w in split_words(f)}
        compact = {v.replace("_", "") for v in vocab} if index.languages - {"python"} else set()
        score = sum(3 for i in terms["identifiers"] if i.lower().split(".")[-1] in vocab)
        score += sum(2 for b in terms["bigrams"] if b in vocab or b.replace("_", "") in compact)
        score += sum(1 for w in terms["words"] if stems(w) & tokens)
        score += 4 * api_votes[service]
        if service.casefold() in names:
            score += 5
        scores[service] = score
    if not scores:
        raise SystemExit("No analysis targets registered. Run python tools/context/discover.py --check")
    if len(api_votes) == 1 and next(iter(api_votes)) in scores:
        return next(iter(api_votes)), scores
    return max(scores.items(), key=lambda kv: kv[1])[0], scores


# --------------------------------------------------------------------------- graphs


def _service_graph() -> dict:
    path = GRAPHS / "service-graph.json"
    return load_json(path) if path.exists() else sg.build()


_SG: dict | None = None


def service_graph() -> dict:
    global _SG
    if _SG is None:
        _SG = _service_graph()
    return _SG


def _apis() -> list[dict]:
    return service_graph()["apis"]


_NODE_IDS: dict[str, dict[str, str]] = {}


@lru_cache(maxsize=4)
def _mapped_graph(service, path, mtime, size):
    graph = load_json(path)
    base, index = service_prefix(service), symbol_index(service)
    by_id = {}
    for node in graph["nodes"]:
        if node.get("source_file"):
            match = index.for_graph_node(f"{base}{node['source_file']}", node)
            if match:
                by_id[node["id"]] = match
    return graph, by_id


def mapped_graph(service, path):
    info = path.stat()
    return _mapped_graph(service, path, info.st_mtime_ns, info.st_size)


def edge_evidence(link):
    confidence = link.get("confidence") or "UNKNOWN"
    score = link.get("confidence_score")
    source = link.get("_origin") or "graphify"
    return f"{confidence}{' ' + str(score) if score is not None else ''} via {source}"


def graph_node_ids(service: str) -> dict[str, str]:
    """Symbol.key -> graphify node id, for `graphify explain <id> --graph ...`."""
    if service not in _NODE_IDS:
        path = service_dir(service) / "graphify-out" / "graph.json"
        ids: dict[str, str] = {}
        if path.exists():
            for node_id, match in mapped_graph(service, path)[1].items():
                ids.setdefault(match.key, node_id)
        _NODE_IDS[service] = ids
    return _NODE_IDS[service]


def graphify_neighbors(service: str, seeds: list[Symbol], *, extracted=None) -> list[tuple[Symbol, str, str, Symbol]]:
    """Symbols with a graphify edge into a seed (calls/uses/references/inherits), mapped to AST symbols:
    (dependent, relation, text, the seed it depends on)."""
    path = service_dir(service) / "graphify-out" / "graph.json"
    if not path.exists():
        return []
    graph, by_id = mapped_graph(service, path)
    seed_keys = {s.key for s in seeds}
    out = []
    for link in graph["links"]:
        if link["relation"] not in {"calls", "uses", "references", "inherits"}:
            continue
        src, dst = by_id.get(link["source"]), by_id.get(link["target"])
        if src and dst and src.key != dst.key:
            # only dependents (who uses the seed) are impacted; what the seed uses is context
            if dst.key in seed_keys and src.key not in seed_keys:
                if extracted is not None and link.get("confidence") == "EXTRACTED":
                    extracted.add(src.key)
                out.append((src, link["relation"], f"{src.label()} {link['relation']} {dst.label()} [{edge_evidence(link)}]", dst))
    return out


CHAIN_RELATIONS = {"calls", "dispatches_to", "indirect_call"}


@lru_cache(maxsize=4)
def _forward_calls(service, path, mtime, size):
    """Reuse the mapped call edges across a bounded set of possible entries in one analysis."""
    graph, by_id = mapped_graph(service, path)
    forward: dict[str, set[str]] = defaultdict(set)
    symbols = {}
    for link in graph["links"]:
        src, dst = by_id.get(link["source"]), by_id.get(link["target"])
        if src and dst and src.key != dst.key and link["relation"] in CHAIN_RELATIONS:
            forward[src.key].add(dst.key)
            symbols[dst.key] = dst
    return forward, symbols


def call_chain(service: str, entries: list[Symbol], depth: int = 3) -> dict[str, tuple[Symbol, int, str]]:
    """What the entry points (the routes or handlers a task names) execute: graphify's call edges followed forward,
    `dispatches_to` included (an interface call reaches its implementation), up to `depth` hops, mapped to AST
    symbols. {key: (symbol, depth, the entry it was reached from)}; tests and the entries themselves excluded."""
    path = service_dir(service) / "graphify-out" / "graph.json"
    if not entries or not path.exists():
        return {}
    stat = path.stat()
    forward, symbols = _forward_calls(service, path, stat.st_mtime_ns, stat.st_size)
    start = {e.key for e in entries}
    found: dict[str, tuple[Symbol, int, str]] = {}
    frontier = [(e.key, e.label()) for e in entries]
    for level in range(1, depth + 1):
        nxt = []
        for key, origin in frontier:
            for target in sorted(forward.get(key, ())):
                if target not in found and target not in start and not symbols[target].is_test:
                    found[target] = (symbols[target], level, origin)
                    nxt.append((target, origin))
        frontier = nxt
    return found


DEPENDENCY_RELATIONS = {"calls", "uses", "references", "inherits", "implements", "dispatches_to", "indirect_call"}


def graph_dependents(service: str, seeds: list[Symbol], depth: int, *, trial_limit_weak=False,
                     review=None, roots=None) -> dict[str, tuple[Symbol, int, str]]:
    """Reverse traversal of graphify's dependency edges (not containment): symbols that call, use, reference,
    inherit or implement the seeds, up to `depth` hops. {key: (symbol, depth, "code graph: <relation> <target>")}."""
    path = service_dir(service) / "graphify-out" / "graph.json"
    if not seeds or not path.exists():
        return {}
    graph, by_id = mapped_graph(service, path)
    reverse: dict[str, set[tuple[str, str, str, bool]]] = defaultdict(set)
    symbols = {}
    for link in graph["links"]:
        src, dst = by_id.get(link["source"]), by_id.get(link["target"])
        if src and dst and src.key != dst.key and link["relation"] in DEPENDENCY_RELATIONS:
            reverse[dst.key].add((src.key, link["relation"], edge_evidence(link), link.get("confidence") != "EXTRACTED"))
            symbols[src.key], symbols[dst.key] = src, dst
    start = {s.key for s in seeds}

    # Walk once. An uncertain edge is visible but its descendants stay in the
    # full review fence unless a separate extracted path corroborates them.
    found = {}
    trusted = start.copy() if roots is None else start & roots
    visited = start.copy()
    frontier = [(key, key in trusted) for key in sorted(start) if key in trusted or review is not None]
    for level in range(1, depth + 1):
        nxt = []
        for key, focused in frontier:
            for dependent, relation, evidence, weak in sorted(reverse.get(key, ())):
                strong = focused and not (trial_limit_weak and weak)
                if dependent in trusted:
                    continue
                if dependent not in start and (strong or dependent not in found):
                    why = f"code graph: {relation} {symbols[key].label()} [{evidence}]"
                    entry = (symbols[dependent], level, why)
                    if focused:
                        found[dependent] = entry
                        if review is not None:
                            review.pop(dependent, None)
                    elif review is not None:
                        review.setdefault(dependent, entry)
                if strong:
                    trusted.add(dependent)
                elif review is None or dependent in visited:
                    continue
                visited.add(dependent)
                nxt.append((dependent, strong))
        if not nxt:
            break
        frontier = nxt
    return found


def impact_dependents(service, index, direct, roots, depth, *, provisional=False):
    """Keep full evidence but only expand extracted paths in the change summary.

    One-hop name matches and uncertain graph links are leads. They cannot confer
    authority on later hops, even if promoted to direct neighbours upstream.
    """
    depth = min(depth, 1) if provisional else depth
    # A bare name does not distinguish receivers. Typed edges below can promote
    # individual hits without giving every namesake the same confidence.
    counts = Counter(s.name for s in index.symbols if not s.is_test)
    root_names = {s.name for s in direct if s.key in roots and counts[s.name] == 1}
    all_paths, focused = {}, set()
    for key, (sym, level, via) in index.dependents(direct, depth).items():
        if provisional and not sym.is_test:
            continue
        hits = sym.refs & root_names if level == 1 else set()
        if hits:
            focused.add(key)
            via = min(hits)
        all_paths[key] = (sym, level, f"references {via}")
    review = {}
    typed = graph_dependents(service, direct, depth, trial_limit_weak=True, review=review, roots=roots)
    # Prefer the graph's relation and confidence when both sources found a path.
    all_paths.update(typed)
    focused.update(typed)
    for key, entry in review.items():
        all_paths.setdefault(key, entry)
    return all_paths, all_paths.keys() - focused


def graph_freshness(service: str, *, include_local: bool = True) -> dict:
    """Content-based: the graph is fresh when every source file's hash equals the one recorded at build time
    (committed and uncommitted edits alike) and the non-code inputs enrichment copied onto nodes are unchanged.

    `rebuild` says what a refresh must run: "graphify" (code, tooling or config changed: graphify_all.py, which
    updates incrementally unless the engine version changed) or
    "enrich" (only business rules / coverage / published topics changed: re-enrichment, seconds).
    include_local=False skips inputs built from git-ignored files (per-test coverage) — the portable CI check."""
    base = service_dir(service)
    path = base / "graphify-out" / "graph.json"
    if not path.exists():
        return {"code_graph": "missing", "rebuild": "graphify", "stale_files": []}
    if include_local and not graph_root_matches(base):
        return {"code_graph": "stale", "rebuild": "graphify", "stale_files": ["(checkout moved)"]}
    graph = load_json(path)
    built = graph.get("built_at_commit") or ""
    enrichment = (graph.get("graph") or {}).get("context_enrichment") or {}
    recorded = enrichment.get("source_hashes")
    current = source_hashes(base)
    if recorded is None:   # pre-v3 graph: fall back to graphify's raw-byte hashes (not portable across line endings)
        manifest_path = base / "graphify-out" / "manifest.json"
        if not manifest_path.exists():
            return {"code_graph": "missing", "rebuild": "graphify", "stale_files": []}
        import hashlib
        recorded = {k.replace("\\", "/"): v.get("ast_hash") for k, v in load_json(manifest_path).items()}
        current = {f: hashlib.md5((base / f).read_bytes()).hexdigest() for f in current}
    base_rel = rel(base)
    changed = {f"{base_rel}/{f} (modified)" for f in current if f in recorded and recorded[f] != current[f]}
    changed |= {f"{base_rel}/{f} (new)" for f in current if f not in recorded}
    changed |= {f"{base_rel}/{f} (deleted)" for f in recorded if f not in current}
    version_stale = (enrichment.get("version") != CONTEXT_ENGINE_VERSION
                     or enrichment.get("config_hash") != build_config_hash())
    if version_stale and not changed:
        changed = {f"(context-engine tooling/config changed since build: v{enrichment.get('version')} "
                   f"cfg {enrichment.get('config_hash')} -> v{CONTEXT_ENGINE_VERSION} cfg {build_config_hash()}; rebuild)"}
    rebuild = "graphify" if changed else None
    if not changed:
        stamped = enrichment.get("inputs") or {}
        now = enrich_graph.enrichment_inputs(service, include_local=include_local)
        moved = sorted(k for k, v in now.items() if stamped.get(k) != v)
        if moved:
            changed = {f"(enrichment input changed: {k}; re-enrich)" for k in moved}
            rebuild = "enrich"
    out = {"code_graph": "stale" if changed else "fresh", "rebuild": rebuild, "built_at_commit": built[:8],
           "enriched": bool(enrichment), "stale_files": sorted(changed)}
    if refresh_in_progress():
        out["refresh_in_progress"] = True   # a reader during a refresh may see a graph between two writes
    return out


# --------------------------------------------------------------------------- seeds


SHAPE_CHANGE = re.compile(r"\b(add|adds|adding|remove|removes|drop|rename|renames|new|introduce)\b.{0,60}?"
                          r"\b(field|fields|column|columns|attribute|attributes|property|properties)\b", re.I)


MESSAGE_WORDS = re.compile(r"\b(?:event|events|message|messages|topic|topics|payload)\b", re.I)


def entity_shape_change(task: str) -> bool:
    """The task adds, removes or renames fields of an entity: a SHAPE_CHANGE phrase that is not about an event's,
    message's or payload's fields ("a new `x.cancelled` event carrying the same fields" changes no entity)."""
    return any(not MESSAGE_WORDS.search(m.group(0)) for m in SHAPE_CHANGE.finditer(task))


def new_topic_name(token: str) -> bool:
    """A dotted name that extends an existing topic family (`purchase_order.cancelled` beside
    `purchase_order.submitted`): a new event, not a new entity field."""
    families = {t.split(".")[0] for t in service_graph()["topics"]}
    return "." in token and token.split(".")[0] in families


def _meaningful(words: list[str]) -> set[str]:
    return {w for w in words if len(w) > 2 and w not in STOPWORDS}


def _product_basenames() -> set[str]:
    return {name.rsplit("/", 1)[-1] for name in product_paths()}


def names_repo_file(token: str, basenames=_product_basenames) -> bool:
    """A task identifier that is the name of a file already in the repo (`run_tests.py`, `scripts/run_tests.py`,
    `pom.xml`) refers to that file: it is not a new concept to clarify."""
    if not ("/" in token or re.search(r"\.[A-Za-z0-9]{1,5}$", token)):
        return False
    if (ROOT / token).is_file():
        return True
    base = token.rsplit("/", 1)[-1]
    return any((ROOT / folder / base).is_file() for folder in ("scripts", "tools/context")) \
        or base in basenames()


def resolve_seeds(service: str, terms: dict, explicit: list[str], task: str = "") -> dict:
    # Lazy and scoped to this analysis, so a later invocation sees renames.
    basenames = lru_cache(maxsize=1)(_product_basenames)
    index = symbol_index(service)
    product = index.product_symbols()
    all_fields = {f for fields in index.class_fields.values() for f in fields}
    seeds: dict[str, Symbol] = {}
    identifiers: set[str] = set()        # exact identifiers: searched across all services
    local_identifiers: set[str] = set()  # plain-word field matches: searched in the primary service only
    candidates: list[str] = []           # fuzzy field matches: for the builder agent to confirm via --seed
    evidence: list[dict] = []
    unresolved: list[str] = []
    generic: list[str] = []
    config_keys: list[dict] = []         # configuration keys named by --seed or the task: {key, defined_in}
    topic_consumers: list[tuple[Symbol, str]] = []   # code in other services on a topic the task names
    def add(sym: Symbol, why: str) -> None:
        if sym.key not in seeds and not sym.is_test:
            seeds[sym.key] = sym
            label = sym.label() if sym.service == service else f"{sym.service}:{sym.label()}"
            evidence.append({"symbol": label, "file": sym.file, "matched": why})

    def resolve_identifier(token: str, why: str) -> bool:
        target_service, name = (token.split(":", 1) if ":" in token and token.split(":", 1)[0] in analysis_targets()
                                else (service, token))
        if name.endswith(".*"):
            # a configuration namespace: every key defined under it is in scope, and so is the code that reads them
            under = config_namespace(name[:-2])
            for entry in under:
                if entry["key"] not in {c["key"] for c in config_keys}:
                    config_keys.append(entry)
                for sym in config_readers(target_service, entry["key"]):
                    add(sym, f"{why} (reads config key {entry['key']} of namespace {name})")
            return bool(under)
        idx = symbol_index(target_service)
        found = [s for s in idx.find(name) if not s.is_test]
        for sym in found:
            add(sym, why)
        topic_edges = [e for e in service_graph()["edges"] if e["type"] in ("publishes", "consumes")
                       and name == (e["target"][6:] if e["type"] == "publishes" else e["source"][6:])]
        if topic_edges or name in service_graph()["topics"]:
            identifiers.add(name)
            for edge in topic_edges:
                owner = edge["source"] if edge["type"] == "publishes" else edge["target"]
                handler = edge.get("handler") or ""
                symbol = edge.get("symbol") or f"handlers.{handler}"
                found_syms = symbol_index(owner).find(symbol) or (symbol_index(owner).find(handler) if handler else [])
                for sym in found_syms:
                    role = "publishes" if edge["type"] == "publishes" else "handles"
                    if owner == target_service:
                        add(sym, f"{why} ({role} topic {name})")
                    elif not sym.is_test and sym.key not in {s.key for s, _ in topic_consumers}:
                        topic_consumers.append((sym, f"{why} ({owner} {role} topic {name})"))
            return True
        leaf = name.split(".")[-1]
        fields = {f for fs in idx.class_fields.values() for f in fs}
        if leaf in fields or any(leaf in s.strings for s in idx.product_symbols()):
            identifiers.add(leaf)
            if entity_shape_change(task):   # shape change: the declaring models/schemas change too
                for cls, fs in idx.class_fields.items():
                    if leaf in fs:
                        for sym in idx.find(cls):
                            add(sym, f"{why} (declares field {leaf})")
            return True
        if found:
            return True
        # a configuration key (dotted / kebab path defined in a config file): its readers are landing points, and the
        # defining file is in scope even when no code reads the key by name (a configuration-only change)
        definitions = config_definitions(name) if re.search(r"[.-]", name) else []
        if not definitions and CONSTANT.fullmatch(name):
            # Resolve only a unique full-key alias. Never match a suffix shared by multiple namespaces.
            if alias := config_alias(name, config_locations()):
                name = alias
                definitions = config_definitions(name)
        if definitions:
            if name not in {c["key"] for c in config_keys}:
                config_keys.append({"key": name, "defined_in": definitions})
            for sym in config_readers(target_service, name):
                add(sym, f"{why} (reads config key {name})")
            return True
        if ":" in token and token.split(":", 1)[0] in analysis_targets():
            return False  # A qualified miss cannot be filled by an unrelated target.
        # defined elsewhere in the system?
        for other in analysis_targets():
            if other != target_service and (symbol_index(other).find(name) or any(
                    leaf in fs for fs in symbol_index(other).class_fields.values())):
                identifiers.add(leaf)
                return True
        return False

    for token in explicit:
        if ":" in token and token.split(":", 1)[0] not in analysis_targets():
            unresolved.append(token)
        elif not resolve_identifier(token, "explicit --seed"):
            unresolved.append(token)
    if explicit:
        # explicit seeds set the scope, but a task identifier found nowhere is still a new concept (SKILL.md phase 4,
        # and the explicit-seed intent score counts them): check each one without letting it add to the scope
        for token in terms["identifiers"]:
            if token in unresolved or names_repo_file(token, basenames):
                continue
            kept = (dict(seeds), list(evidence), set(identifiers), list(config_keys))
            known = resolve_identifier(token, f"task identifier `{token}`")
            seeds.clear(), seeds.update(kept[0])
            evidence[:], config_keys[:] = kept[1], kept[3]
            identifiers.clear(), identifiers.update(kept[2])
            if not known:
                unresolved.append(token)
    entities: list[str] = []
    if not explicit:
        for token in terms["identifiers"]:
            if not resolve_identifier(token, f"task identifier `{token}`") and not names_repo_file(token, basenames):
                unresolved.append(token)
        # a business rule named in the task cites where it is implemented: those symbols are landing points
        for br in terms.get("changing_rules", terms["business_rules"]):
            for rule in (r for r in enrich_graph.business_rules() if r["id"] == br and r["service"] in (None, service)):
                for ref in rule["refs"]:
                    if Path(ref).suffix.lower() not in CONFIG_SUFFIXES and index.find(ref):
                        resolve_identifier(ref, f"business rule {br} cites `{ref}`")
        classes = {s.name: s for s in product if s.kind == "class"}
        camel_code = bool(index.languages - {"python"})
        consumed: set[str] = set()       # words already explained by an identifier or a phrase
        # "FINAL_QC_REVIEW" / `order_number` yield the words final, review / order, number; only words that also
        # stand alone in the task count (any language: `order_number` must not seed `_new_order_number`)
        parts = {w for i in terms["identifiers"] + [p for _, p in terms["apis"]] for w in split_words(re.sub(r"[{}/]", " ", i))}
        loose = [w for w in terms["words"] if w not in parts
                 or re.search(rf"(?<![A-Za-z0-9_{{]){re.escape(w)}(?![A-Za-z0-9_}}])", naming_text(task), re.I)]
        consumed |= set(terms["words"]) - set(loose)
        if "change_words" in terms:            # words only in "stays as it is" sentences match nothing
            loose = [w for w in loose if w in set(terms["change_words"])]
        for word in loose:
            entities += [c for c in classes if c.lower() in stems(word) and c not in entities]
        shape_change = entity_shape_change(task) or any(not new_topic_name(u) for u in unresolved)
        for bigram in terms["bigrams"]:
            if bigram in all_fields or index.find(bigram):
                resolve_identifier(bigram, f"task phrase '{bigram.replace('_', ' ')}'")
        if camel_code:
            # camelCase / PascalCase code: 2-3 adjacent task words name a type (`order type` -> OrderType,
            # `business unit resolver`), a field (`ship date` -> shipDate) or a method; a type wins over a field
            # that merely holds it (orderType). An entity followed by one of its fields (`project status`) names
            # that field. Words used this way are not matched one by one.
            for n in (3, 2):
                for i in range(len(loose) - n + 1):
                    phrase = loose[i:i + n]
                    if "phrases" in terms and tuple(phrase) not in terms["phrases"]:
                        continue
                    if set(phrase) <= consumed:
                        continue
                    compact, text = "".join(phrase), " ".join(phrase)
                    camel = phrase[0] + "".join(w.capitalize() for w in phrase[1:])
                    named = [s for s in product if s.language != "python" and s.name.lower() == compact]
                    types = [s for s in named if s.kind == "class"]
                    if types or named:
                        for sym in types or named:
                            add(sym, f"task phrase '{text}' names {sym.name}")
                    elif camel in all_fields:
                        resolve_identifier(camel, f"task phrase '{text}'")
                    elif n == 2 and any(phrase[1] in index.class_fields.get(c, []) for c in classes
                                        if c.lower() in stems(phrase[0])):
                        local_identifiers.add(phrase[1])
                    else:
                        continue
                    consumed |= set(phrase)
        task_stems = {v for w in loose for v in stems(w)}
        for method, path in terms["apis"]:
            matches = route_matches(((s, route_of(s)) for s in product), method, path)
            if len(matches) > 1:
                unresolved.append(f"ambiguous API {method} {path}")
            elif matches:
                add(matches[0], f"task API {method} {path}".strip())
        if shape_change:
            # A companion schema the task's endpoints carry (the request or response type of a seeded route) is a
            # landing point; any other class named after the entity (`OrderLine`, `OrderCreate`) is only a
            # companion: weak evidence, which the semantic ranking must confirm (confirm_with_semantic).
            carried = api_schemas(service, list(seeds.values()))
            for entity in entities:
                for sym in product:
                    if sym.kind == "class" and sym.name.startswith(entity):
                        why = ("" if sym.name == entity else f" ({carried[sym.name]})" if sym.name in carried
                               else COMPANION)
                        add(sym, f"shape change on entity {entity}{why}")
        limit = max(3, int(0.35 * len(product)))
        # Do not fan out a qualified method name to every class sharing its leaf.
        qualified = {token.rsplit(".", 1)[-1].lower() for token in terms["identifiers"]
                     if "." in token and any(e["matched"] == f"task identifier `{token}`" for e in evidence)}
        for word in loose:
            if word in qualified:
                continue
            variants = stems(word)
            if any(e.lower() in variants for e in entities) or word in consumed:
                continue
            # Python snake_case names match on any word. camelCase names match when named exactly, or (functions
            # only) when the task names all their meaningful words (`rejectToPipeline` for "reject ... pipeline");
            # otherwise "order" would select every *Order*Exception
            hits = [s for s in product if s.name.lower() in variants or (
                variants & set(s.words) if s.language == "python" else
                s.kind != "class" and len(_meaningful(s.words)) > 1 and variants & set(s.words)
                and _meaningful(s.words) <= task_stems)]
            field_hits = sorted(f for f in all_fields if variants & set(split_words(f)))
            if len(hits) + len(field_hits) > limit:
                generic.append(word)
                continue
            for sym in hits:
                add(sym, f"task word '{word}'")
            for f in field_hits:
                # camelCase code: a one-word field (`type`, `status`) is also a common local name, so a plain word
                # only makes it a candidate (`project status` above names it); the builder agent confirms
                if f.lower() in variants and not camel_code:
                    local_identifiers.add(f)
                elif f not in identifiers and f not in candidates and f not in local_identifiers:
                    candidates.append(f)
    return {"symbols": list(seeds.values()), "identifiers": sorted(identifiers), "local_identifiers": sorted(local_identifiers - identifiers),
            "candidates": candidates, "entities": entities, "evidence": evidence, "unresolved": unresolved, "generic_terms": generic,
            "config_keys": config_keys, "topic_consumers": topic_consumers if not explicit else [],
            "explained_words": sorted(consumed) if not explicit else []}


WORD_MATCH = "task word "          # resolve_seeds: a seed that rests on one plain word of the task
COMPANION = " (companion schema)"  # resolve_seeds: a class named after a changed entity, not carried by a task endpoint
# default brownfield.semantic.confirm_band: a weak seed must rank within this of the best candidate. 0.03 from
# StockFlow US-202 (the true handler 0.79, the other handlers 0.75 and 0.72): one story, revisit with more.
CONFIRM_BAND = 0.03


def api_schemas(service: str, seeds: list[Symbol]) -> dict[str, str]:
    """Request and response types of the HTTP routes among the seeds (from the service graph):
    {type name: "response schema of GET /orders/{order_number}"}."""
    routes = {route_of(s) for s in seeds if s.service == service and route_of(s)}
    out: dict[str, str] = {}
    for api in service_graph()["apis"]:
        if api["service"] == service and (api["method"], api["path"]) in routes:
            for role in ("request", "response"):
                for name in re.findall(r"[A-Za-z_]\w*", str(api.get(f"{role}_schema") or "")):
                    out.setdefault(name, f"{role} schema of {api['method']} {api['path']}")
    return out


def weak_evidence(ev: dict) -> bool:
    """Evidence a seed may not rest on alone: one plain task word, or a class only named after a changed entity."""
    matched = str(ev.get("matched", ""))
    return matched.startswith(WORD_MATCH) or matched.endswith(COMPANION)


def _owner(sym: Symbol) -> tuple[str, str] | None:
    """The class a member belongs to (its top-level class), or None for a function outside any class."""
    return (sym.file, sym.qualname.split(".")[0]) if "." in sym.qualname or sym.kind == "class" else None


def confirm_with_semantic(symbols: list[Symbol], evidence: list[dict], ranked: list[list[Symbol]],
                          scores: list[float] | None = None, band: float = CONFIRM_BAND
                          ) -> tuple[list[Symbol], list[dict], list[dict]]:
    """Discovery seeds cross-checked with the semantic ranking (no --seed given, both searches found something).

    `ranked` is, for each semantic candidate of the primary service, the symbols it names; `scores` its dense
    scores. A seed on weak evidence (one plain task word: "rejected" -> every `reject` method; or a companion schema
    of a changed entity) stays only when the semantic search ranks it, its class or another member of its class,
    and, given scores, within `band` of the best candidate. A function outside a class must be ranked itself: its
    module holds unrelated functions (every event handler of a service). Otherwise the seed is returned as
    unconfirmed: the builder agent reads it and re-runs with --seed if the task does touch it.
    Exact matches (identifiers, phrases, API paths, business-rule citations, entities, the schemas of task
    endpoints) are never dropped, and the ranking adds no seed of its own: on the kit's reference changes its
    near-best candidates were off the landing points more often than on them, so they stay candidates for the agent
    (seeds.semantic_candidates).
    Returns (symbols, evidence, unconfirmed evidence). Nothing changes when the ranking names no symbol."""
    scores = list(scores) if scores is not None else [1.0] * len(ranked)
    pairs = [(s, score) for syms, score in zip(ranked, scores) for s in syms if not s.is_test]
    if not pairs or len(symbols) != len(evidence):
        return symbols, evidence, []
    floor = max(score for _, score in pairs) - band
    strong = [s for s, score in pairs if score >= floor]
    ranked_keys = {s.key for s in strong}
    ranked_owners = {_owner(s) for s in strong} - {None}
    kept_syms, kept_ev, unconfirmed = [], [], []
    for sym, ev in zip(symbols, evidence):
        confirmed = sym.key in ranked_keys or _owner(sym) in ranked_owners
        if weak_evidence(ev) and not confirmed:
            unconfirmed.append(ev)
        else:
            kept_syms.append(sym)
            kept_ev.append(ev)
    if not kept_syms:                   # every seed was a lone word and none is ranked: keep them, the agent decides
        return symbols, evidence, []
    return kept_syms, kept_ev, unconfirmed


ENUM_BASES = {"Enum", "IntEnum", "StrEnum", "Flag", "IntFlag"}


def is_enum_type(sym: Symbol) -> bool:
    """An enumeration: a type whose members are constants (Java / Kotlin / C# / TypeScript / PHP / Rust / Scala
    / Swift `enum`, a Python `Enum` subclass). It has values, not columns."""
    return sym.kind == "class" and ("enum constant" in sym.fields.values()
                                    or any(base.rsplit(".", 1)[-1] in ENUM_BASES for base in sym.bases))


def stored_enums(why: str, depends_on: list[Symbol]) -> list[str]:
    """For a persistence model in the direct set: the changed enums it stores, when that is the ONLY reason it is
    there. Such a table keeps its columns: it is reported under data.stored_values and raises no
    destructive_data_change gate. A model that is a seed itself, that reads a seed field, or that depends on any
    seed that is not an enum (an embedded value type, a mapped superclass, a converter) may change shape and stays
    a touched table."""
    if not why.startswith("code graph:") or not depends_on or not all(is_enum_type(s) for s in depends_on):
        return []
    return sorted({s.label() for s in depends_on})


# --------------------------------------------------------------------------- impact


CONFIG_SUFFIXES = {".yml", ".yaml", ".properties", ".json", ".toml", ".xml", ".env", ".ini", ".conf", ".sql"}


def e2e_files() -> list[Path]:
    """End-to-end test files (brownfield.tests.e2e_paths, default tests/e2e) searched for the change's APIs/topics."""
    paths = ((brownfield_config().get("tests") or {}).get("e2e_paths")) or ["tests/e2e"]
    exts = source_extensions() | {".feature", ".robot", ".json", ".yaml", ".yml"}
    out = []
    for entry in paths:
        base = ROOT / entry
        if base.is_file():
            out.append(base)
        elif base.is_dir():
            if entry == "tests/e2e" and not (brownfield_config().get("tests") or {}).get("e2e_paths"):
                out += sorted(base.glob("*.py"))            # the reference layout: flat pytest e2e folder
            else:
                out += sorted(p for p in base.rglob("*") if p.is_file() and p.suffix.lower() in exts)
    return out


def external_catalog_state(ref: str | None, related=(), graph=None, affected=()) -> dict:
    """What brownfield.external_catalog actually proves. Only a local, parseable inventory that declares its
    `boundary` (which environments / registries it lists) supports a completeness claim; a URL is recorded but not
    fetched, and a missing or unparseable file proves nothing."""
    if not ref:
        return {"status": "not_configured"}
    if re.match(r"^[a-z][a-z0-9+.-]*://", ref, re.I):
        return {"status": "not_verified", "reason": "remote catalogue is not fetched; export it to a file in the repo"}
    path = (ROOT / ref).resolve()
    if not path.is_relative_to(ROOT) or not path.is_file():
        return {"status": "not_verified", "reason": "no local inventory in this checkout"}
    try:
        data = load_yaml(path)              # YAML is a superset of JSON
    except Exception as exc:                # noqa: BLE001 - any parse error means nothing is proven
        return {"status": "not_verified", "reason": f"not parseable ({type(exc).__name__})", "digest": file_digest(path)}
    state = {"path": rel(path), "digest": file_digest(path),
             "as_of": str(data.get("as_of") or data.get("generated_at") or "") or None if isinstance(data, dict) else None}
    boundary = data.get("boundary") if isinstance(data, dict) else None
    if not boundary:
        return {**state, "status": "not_verified", "reason": "no declared `boundary` (what the inventory covers)"}
    gaps = []
    rows = data.get("consumers")
    kinds = {"api", "event", "configuration", "data", "third_party", "native"}
    channels = data.get("channels")
    if (not isinstance(channels, list) or not all(isinstance(k,str) for k in channels)
            or not kinds.issubset(channels) or not isinstance(rows, list)
            or not isinstance(boundary, str) or not boundary.strip()
            or not str(data.get("owner") or "").strip() or data.get("complete") is not True):
        return {**state, "status":"not_verified", "reason":"need owner, boundary, complete flag, channels and consumers"}
    try:
        if not date.fromisoformat(state["as_of"]) <= date.today() <= date.fromisoformat(str(data["expires"])):
            raise ValueError
    except (TypeError, ValueError, KeyError):
        return {**state, "status":"not_verified", "reason":"catalog needs a current as_of and expires date"}
    graph = graph or {}
    declared = set()
    for row in rows:
        if (not isinstance(row,dict) or not all(isinstance(row.get(k),str) and row[k].strip()
                for k in ("provider","consumer","channel","owner","evidence"))
                or row["channel"] not in kinds or type(row.get("critical")) is not bool):
            return {**state, "status":"not_verified", "reason":"invalid consumer or missing ownership evidence"}
        provider, consumer, channel = row["provider"], row["consumer"], row["channel"]
        declared.add((provider, consumer, channel))
        if provider not in related and consumer not in related:
            continue
        if consumer not in affected or consumer not in graph.get("services", {}):
            gaps.append({"critical":row["critical"],"owner":row["owner"], "channel":channel,
                         "provider":provider,"consumer":consumer,"evidence":row["evidence"]})
    for pair in graph.get("dependencies", []):
        if pair["provider"] not in related:
            continue
        for signal in pair.get("channels", []):
            channel = "event" if signal.startswith("event:") else "api"
            if (pair["provider"],pair["consumer"],channel) not in declared:
                gaps.append({"critical":True,"owner":data["owner"],"channel":channel,
                             "provider":pair["provider"],"consumer":pair["consumer"],"evidence":"service graph"})
    if gaps:
        return {**state, "status":"not_verified", "reason":"reconcile consumer inventory", "gaps":gaps}
    return {**state, "status":"verified", "boundary":boundary, "owner":data["owner"], "channels":channels}


@lru_cache(maxsize=1)
def config_locations():
    return [(entry["key"], f"{rel(path)}:{entry['line']}")
            for service in analysis_targets() for path in config_files(service) for entry in config_entries(path)]


def config_definitions(key: str) -> list[str]:
    """file:line where a configuration key is defined (Spring relaxed binding: max-active / maxActive / max_active).
    A dotted key matches the full path, so `a.timeout` never lands on an unrelated `b.timeout`; a bare key (no
    dots) can only be matched by its leaf."""
    want = config_key_norm(key)
    dotted = "." in key
    out = []
    for name, location in config_locations():
        have = config_key_norm(name)
        if have == want or (not dotted and have.split(".")[-1] == want):
            out.append(location)
    return sorted(set(out))[:10]


def keys_under(prefix: str, entries: list[tuple[str, str]], limit: int = 12) -> list[dict]:
    """The configuration keys of a namespace: `entries` are (key, file:line); a key belongs to `a.b` when its dotted
    path starts with a.b followed by a dot (relaxed binding), so `a.b` never takes `a.bc.d`."""
    want = config_key_norm(prefix) + "."
    found: dict[str, list[str]] = {}
    for key, where in entries:
        if config_key_norm(key).startswith(want):
            found.setdefault(key, []).append(where)
    return [{"key": key, "defined_in": sorted(set(found[key]))[:10]} for key in sorted(found)[:limit]]


def config_namespace(prefix: str) -> list[dict]:
    return keys_under(prefix, config_locations())


def execution_enabled(must_change: list[str], enabled: list[str] | None) -> dict[str, bool]:
    """brownfield.enabled_services is optional: empty (the default) restricts nothing; a list limits code changes to it."""
    return {svc: not enabled or svc in enabled for svc in must_change}


def source_of(sym: Symbol) -> str:
    return "\n".join((ROOT / sym.file).read_text(encoding="utf-8", errors="replace").splitlines()[sym.start - 1:sym.end])


def api_for(service: str, sym: Symbol) -> dict | None:
    route = route_of(sym)
    return sg.match_api(_apis(), service, route[0], route[1]) if route else None


def coverage_tests(service: str, symbols: list[Symbol]) -> tuple[dict[str, list[str]], dict[str, float | None], bool]:
    """Per-symbol test ids and line coverage ratio from var/quality/<service>-coverage.json."""
    path = QUALITY / f"{service}-coverage.json"
    if not path.exists():
        return {}, {s.label(): None for s in symbols}, False
    files = {k.replace("\\", "/"): v for k, v in load_json(path)["files"].items()}
    base = service_prefix(service)
    tests, ratio = {}, {}
    for sym in symbols:
        data = files.get(sym.file[len(base):]) if sym.file.startswith(base) else None
        if data is None:
            ratio[sym.label()] = None
            continue
        ids = set()
        for line, ctxs in data.get("contexts", {}).items():
            if sym.start <= int(line) <= sym.end:
                ids |= {c.split("|")[0] for c in ctxs if c}
        executed = {n for n in data["executed_lines"] if sym.start <= n <= sym.end}
        missing = {n for n in data["missing_lines"] if sym.start <= n <= sym.end}
        tests[sym.label()] = sorted(ids)
        ratio[sym.label()] = round(len(executed) / (len(executed) + len(missing)), 2) if executed | missing else None
    return tests, ratio, True


# ---- output trims (kit 2.5.0): drop repeated or empty data; prediction, scores and gates are unchanged
def dependency_entry(sym: Symbol, why: str, level: int | None, graph_node: str | None,
                     line_coverage: float | None) -> dict:
    """One dependencies.direct / .transitive entry. `graph_node` is written on direct entries only (level None):
    agents run `graphify explain <graph_node>` on direct entries; transitive ones are never inspected that way."""
    entry = {"symbol": sym.label(), "file": sym.file, "lines": f"{sym.start}-{sym.end}", "why": why}
    if level is None:
        entry["graph_node"] = graph_node
    else:
        entry["depth"] = level
    if line_coverage is not None:
        entry["line_coverage"] = line_coverage
    return entry


def tests_by_symbol_output(tests_by_symbol: dict[str, list[str]]) -> dict[str, list[str]]:
    """tests.by_symbol without empty lists. An empty list carries no information: either no per-test context
    reached the symbol, or the coverage format records none (JaCoCo). How well a symbol is covered stays in
    dependencies.*.line_coverage, and symbols with 0% line coverage in tests.uncovered_symbols."""
    return {label: ids for label, ids in tests_by_symbol.items() if ids}


def transitive_case_output(case: dict) -> dict:
    """A transitive (regression-run) QA case keeps only its first `via` link: change.md shows just that one and
    the case file holds the rest. Direct cases keep every link (their assertions are reviewed)."""
    return {**case, "via": case["via"][:1]} if case.get("via") else case


# ---- output trims (kit 2.11.0): every dropped value can be rebuilt exactly from what the manifest still holds
def case_output(case: dict) -> dict:
    """A QA test case as written under tests.test_cases.direct / .transitive: without `tier`, which is the name of
    the list it is in. Transitive cases also keep only their first `via` link (transitive_case_output)."""
    out = transitive_case_output(case) if case.get("tier") == "transitive" else case
    return {k: v for k, v in out.items() if k != "tier"}


def grouped_labels(labels: list[str]) -> dict[str, list[str]]:
    """Labels grouped under the longest other label that prefixes them: `T`, `T.a`, `T.b` -> {T: [a, b]}. Lossless:
    the original set is every key plus every `key.member`. Used for tests.static_test_refs, where each test class
    is otherwise repeated in front of each of its test methods."""
    present, out = set(labels), {}
    for label in sorted(present):
        parts = label.split(".")
        owner = next((".".join(parts[:i]) for i in range(len(parts) - 1, 0, -1) if ".".join(parts[:i]) in present), None)
        if owner is None:
            out.setdefault(label, [])
        else:
            out.setdefault(owner, []).append(label[len(owner) + 1:])
    return out


def expand_labels(grouped) -> list[str]:
    """Inverse of grouped_labels; also accepts the flat list an older manifest holds."""
    if isinstance(grouped, list):
        return grouped
    return sorted({k for k in grouped} | {f"{k}.{m}" for k, ms in grouped.items() for m in ms})


class SemanticRequired(RuntimeError):
    """brownfield.semantic.required: a manifest is never built without semantic search (FAISS + BM25) or the
    knowledge base. Missing packages, a missing index or a torn one stop the build instead of degrading it."""


def semantic_required() -> bool:
    return bool((brownfield_config().get("semantic") or {}).get("required", False))


def semantic_seeds(task: str, expansions: list[str]) -> tuple[list[dict], str | None, dict | None]:
    """Candidates from tools/context/semantic_index.py (FAISS + BM25).
    Returns (candidates, reason-if-unavailable, retrieval log: queries, settings and every hit with its scores)."""
    try:
        import semantic_index
    except ImportError as exc:                      # faiss / sentence-transformers not installed
        return [], (f"semantic search unavailable ({exc.name}); a human runs `python scripts/setup_toolchain.py` "
                    "(diagnose: --check)"), None
    if not semantic_index.available():
        return [], "semantic index missing; run `python tools/context/semantic_index.py build`", None
    try:
        candidates, trace = semantic_index.seed_search(task, k=10, expansions=expansions)
        return candidates, None, trace
    except semantic_index.IndexInconsistent as exc:   # mid-refresh or a crashed build: no candidates beat wrong ones
        return [], str(exc), None


def knowledge_documents(task: str, expansions: list[str]) -> tuple[list[dict], dict, dict | None]:
    """Cited passages from tools/context/knowledge_base.py (PDFs, spreadsheets under knowledge/). Context for the
    agents only: they never add files to scope or change scores.
    Returns (passages, knowledge-base freshness, retrieval log). The log lists the recorded passages and every
    passage the score floor dropped above the last recorded one, by citation and scores only (no text)."""
    try:
        import knowledge_base
        state = knowledge_base.freshness()
        if state["state"] == "absent" or not knowledge_base.available():
            return [], state, None
        cfg = knowledge_base.settings()
        info = knowledge_base.index_info()
        ranked = knowledge_base.search(task, k=max(info["passages"], 1), expansions=expansions)
    except ImportError as exc:
        return [], {"state": "unavailable", "reason": f"{exc.name} not installed"}, None
    except Exception as exc:          # torn index mid-refresh: no passages beat wrong ones
        return [], {"state": "unreadable", "reason": str(exc)[:200]}, None
    # same result as search(min_dense=floor, k=top_k): the first top_k passages, by fused rank, at or above the floor
    hits, log, dropped = [], [], 0
    for rank, h in enumerate(ranked, 1):
        if len(hits) >= cfg["top_k"]:
            break
        entry = {"rank": rank, "citation": h["citation"], "dense": h["dense"], "bm25": h["bm25"], "fused": h["fused"]}
        if h["dense"] >= cfg["min_dense_score"]:
            hits.append(h)
            log.append({**entry, "outcome": "recorded"})
        else:
            dropped += 1
            if dropped <= cfg["top_k"]:   # the near misses; the rest are only counted
                log.append({**entry, "outcome": "dropped: below min_dense_score"})
    trace = {**info, "query_prefix": cfg["query_prefix"],
             "queries": [{"role": "task", "text": task}]
                        + [{"role": "expansion", "text": e} for e in expansions if e.strip()],
             "search": {"top_k": cfg["top_k"], "min_dense_score": cfg["min_dense_score"],
                        "fusion": "FAISS cosine + BM25 per query, RRF k=60"},
             "hits": log, "dropped_not_listed": max(dropped - cfg["top_k"], 0)}
    return [{"citation": h["citation"], "score": h["dense"], "excerpt": h["text"][:400]} for h in hits], state, trace


# Confidence dimensions that must not be hidden by a high weighted average (feedback #2). A score below the
# floor is a `critical_gap` and caps the overall at 0.60 (so a critical gap can never fast-track).
CRITICAL_DIMENSIONS = {"intent_resolution": 0.5, "test_evidence": 0.4, "dependency_clarity": 0.5}

# Identifiers that mark security-sensitive code; their presence on the changed path forces a stricter gate (#6).
SECURITY_TOKENS = {"auth", "authenticate", "authorize", "authorization", "permission", "permissions", "secret",
                   "secrets", "password", "passwd", "token", "credential", "credentials", "login", "jwt", "oauth",
                   "encrypt", "decrypt", "api_key", "apikey", "privkey", "private_key", "signing_key"}

CONSTANT = re.compile(r"^[A-Z][A-Z0-9]*(?:_[A-Z0-9]+)+$")


def defines_constant(text: str, name: str) -> bool:
    """`name` is assigned at the start of a statement: optional modifiers and type, the name, an optional
    annotation, then `=` (not `==`). `config.NAME = 5` (another module's constant) and reads do not count."""
    return re.search(rf"(?m)^[ \t]*(?:[\w<>\[\],? ]+[ \t]+)?{re.escape(name)}[ \t]*(?::[^=\n]+)?=(?!=)", text) is not None


def constant_definitions(service: str, symbols: list[Symbol]) -> list[dict]:
    """Named constants (UPPER_SNAKE) the symbols read that another source file of the service defines: a limit or
    default such as `MAX_LINES_PER_ORDER = env_int(...)` in a settings module. Such a file holds no class or
    function the symbols could reach, yet a change of the limit lands there. A definition is an assignment to the
    name at the start of a statement (Python, Java/C#/Kotlin `static final`, JS/TS `const`, Go `const`)."""
    wanted = {r for s in symbols for r in s.refs if CONSTANT.match(r)}
    if not wanted:
        return []
    own = {s.file for s in symbols}
    found: dict[str, set[str]] = defaultdict(set)
    index = symbol_index(service)
    for path in source_files(service_dir(service), exclude=service_excludes(service)):
        where = rel(path)
        if where in own or is_test_path(where):
            continue
        text = index.texts.get(where)
        if text is None:
            text = path.read_text(encoding="utf-8", errors="replace")
        for name in wanted.intersection(re.findall(r"[A-Z][A-Z0-9_]*", text)):
            if defines_constant(text, name):
                found[name].add(where)
    return [{"constant": n, "defined_in": sorted(files), "read_by": sorted(s.label() for s in symbols if n in s.refs)}
            for n, files in sorted(found.items())]


def _field_reader(service: str, field: str) -> str | None:
    for sym in symbol_index(service).referencing({field}, include_tests=False):
        return sym.label()
    return None


# Data lineage (feedback #3): follow a field out of its owning service through every public channel that
# declares it -- each API whose response schema has the field, and each published event whose payload has it --
# to the consumers of that channel. A consumer that receives the field but has no symbol reading it by name is
# resolved: false (an alias, a DTO transform, a generated client, or genuinely unused). A field that crosses a
# boundary with NO resolved reader anywhere becomes an unknown instead of being treated as "no consumer".
def field_lineage(primary: str, seed_fields: list[str], graph: dict) -> list[dict]:
    idx = symbol_index(primary)
    out = []
    for fld in seed_fields:
        flows: dict[tuple, dict] = {}
        for api in (a for a in graph["apis"] if a["service"] == primary):
            schema = api.get("response_schema")
            if not schema or fld not in idx.class_fields.get(schema, []):
                continue
            for e in (e for e in graph["edges"] if e["type"] == "rest" and e["api"] == api["id"]):
                reader = _field_reader(e["source"], fld)
                flows[(e["source"], api["id"])] = {"service": e["source"], "channel": f"{api['id']} ({schema})",
                                                   "reader": reader, "resolved": bool(reader)}
        for pub in (e for e in graph["edges"] if e["type"] == "publishes" and e["source"] == primary):
            topic = pub["target"][6:]
            if fld not in (graph["topics"].get(topic, {}).get("payload") or {}):
                continue
            for c in (c for c in graph["edges"] if c["type"] == "consumes" and c["source"] == pub["target"]):
                reader = _field_reader(c["target"], fld)
                flows[(c["target"], topic)] = {"service": c["target"], "channel": f"event:{topic}",
                                               "reader": reader, "resolved": bool(reader)}
        if flows:
            out.append({"field": fld, "origin": primary, "flows_to": sorted(flows.values(), key=lambda f: (f["service"], f["channel"]))})
    return out


def critical_gaps_of(components: dict[str, float]) -> list[dict]:
    """Critical dimensions below their floor (feedback #2): reported separately and cap the overall score."""
    return [{"dimension": dim, "score": components[dim], "floor": floor}
            for dim, floor in CRITICAL_DIMENSIONS.items() if components.get(dim, 0.0) < floor]


def missing_owners(services: list[str], owners: dict[str, str | None]) -> list[str]:
    """Services with no owner in config/services.yaml ("TBD" is the placeholder older registries carry). It raises
    no gate: a change that is guarded for its risk asks the approver to name the owner in the sign-off row."""
    return sorted(s for s in services if str(owners.get(s) or "").strip().upper() in ("", "TBD", "UNKNOWN"))


def mandatory_gates(*, contract_schemas: list[str], event_payloads: list[str], schema_apis: bool, tables: list[dict],
                    has_migrations: bool, path_identifiers: set[str],
                    invalid_event_contract: bool, touches_events: bool, intent: str = "") -> list[tuple[str, str, str]]:
    """Non-negotiable floors (feedback #6): each gate sets a minimum workflow that no score can buy past.
    Returns (gate, floor_workflow, reason)."""
    gates = []
    if contract_schemas or event_payloads or schema_apis:
        touched = ", ".join(contract_schemas + event_payloads) or "request/response models"
        gates.append(("public_contract_change", "plan-approve-execute", f"public contract/event payload touched: {touched}"))
    if tables and not has_migrations:
        gates.append(("destructive_data_change", "guarded",
                      f"persistence model {', '.join(t['table'] for t in tables)} changes with no migration tooling "
                      "(existing databases are not migrated)"))
    sensitive = SECURITY_TOKENS & {w.lower() for w in path_identifiers}
    if sensitive:
        gates.append(("security_sensitive", "guarded", f"security-sensitive identifiers on the path: {', '.join(sorted(sensitive))}"))
    elif ae.sensitive_intent(intent):
        gates.append(("security_sensitive", "guarded", "sensitive behavior in the task requires independent security review"))
    if invalid_event_contract and touches_events:
        gates.append(("invalid_contract", "guarded",
                      "event contract affected but contracts/events.yaml does not parse: event impact is incomplete"))
    return gates


# Dependency-ordered rollout for a multi-service change (feedback #9): a depended-upon (provider) service ships
# its backward-compatible change before the consumer that depends on it.
def rollout_order(must_change: list[str], secondary: list[dict], primary: str, graph: dict,
                  files: list[str], apis: list[dict], publishes: list[dict], scope_proposal=()) -> list[dict]:
    deps = {(d["consumer"], d["provider"]) for d in graph.get("dependencies", [])}
    # Explicit target dependencies complement the graph. Expand the schema before
    # starting code that depends on it, even if that target sorts last by name.
    inside, order, remaining = set(must_change), [], list(must_change)
    declared = defaultdict(set)
    expansion = set()
    for row in scope_proposal:
        declared[row["target"]].add(row["path"])
        deps.update((row["target"], provider) for provider in row["dependencies"]
                    if provider in inside and provider != row["target"])
        if row["migration"] == "expand":
            expansion.add(row["target"])
    deps.update((target, provider) for target in inside - expansion for provider in expansion)
    cycles = set()
    while remaining:
        ready = [s for s in remaining if not any((s, prov) in deps and prov in remaining for prov in inside)]
        if not ready and scope_proposal:
            cycles.update(remaining)
        for svc in sorted(ready) or [remaining[0]]:     # break a cycle deterministically
            order.append(svc)
            remaining.remove(svc)
    sec_by = {sec["service"]: sec for sec in secondary}
    steps = []
    for i, svc in enumerate(order, 1):
        if svc == primary:
            svc_files = [f for f in files if in_service(f, primary)
                         or ("common" not in inside and COMMON is not None and f.startswith(rel(COMMON) + "/"))]
            steps.append({"order": i, "service": svc, "files": svc_files,
                          "apis": [a["id"] for a in apis], "publishes": [pub["topic"] for pub in publishes]})
        else:
            sec = sec_by.get(svc, {})
            steps.append({"order": i, "service": svc, "files": sorted({d["file"] for d in sec.get("direct", [])}),
                          "apis": sec.get("apis", []), "publishes": sec.get("publishes", [])})
        steps[-1]["files"] = sorted(set(steps[-1]["files"]) | declared[svc])
        if svc in cycles:
            steps[-1]["order_unresolved"] = True
    return steps


# Unknowns a human statement can close (kind = the part of `key` before ":"). Everything else is evidence-type.
ANSWERABLE_UNKNOWNS = {"new_concept", "new_query_param", "field_lineage"}
CLARIFICATIONS = "clarifications.yaml"


def product_decisions(folder: Path) -> tuple[list[str], list[str]]:
    """Read product questions recorded at intake, without touching source files or indexes."""
    path = folder / CLARIFICATIONS
    if not path.is_file():
        return [], []
    data = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    if not isinstance(data, dict) or not isinstance(data.get("answers", []), list):
        raise ValueError("clarifications.yaml needs an answers list")
    pending, accepted, seen = [], [], set()
    for entry in data.get("answers", []):
        if not isinstance(entry, dict) or not isinstance(entry.get("key"), str):
            raise ValueError("each clarification needs a key")
        key = entry["key"]
        if not key.startswith("product:"):
            continue
        question = str(entry.get("question") or "").strip()
        if not key[8:].strip() or key in seen or not question:
            raise ValueError("each product decision needs a unique product:<key> and a question")
        seen.add(key)
        answer = str(entry.get("answer") or "").strip()
        if not story.confirmed(entry):
            pending.append(key)
        else:
            accepted.append(f"{key[8:]} — {answer}")
    return pending, accepted


def load_answers(folder: Path) -> dict[str, dict]:
    """Answers a human wrote in artifacts/changes/<id>/clarifications.yaml, by unknown key. An entry counts only
    with both `answer` and `answered_by`: an unattributed answer is not an answer (rule 40.2)."""
    path = folder / CLARIFICATIONS
    if not path.exists():
        return {}
    entries = (yaml.safe_load(path.read_text(encoding="utf-8")) or {}).get("answers") or []
    return {e["key"]: e for e in entries if isinstance(e, dict) and e.get("key")
            and str(e.get("answer") or "").strip() and str(e.get("answered_by") or "").strip()}


def write_clarifications(folder: Path, m: dict) -> list[str]:
    """Create or extend clarifications.yaml with one empty entry per answerable unknown. Existing entries are
    kept as written; the file is rewritten only when a question is new. Returns the keys still unanswered."""
    path = folder / CLARIFICATIONS
    asked = [u for u in m["unknowns"] if u.get("answerable")]
    entries = ((yaml.safe_load(path.read_text(encoding="utf-8")) or {}).get("answers") or []) if path.exists() else []
    known = {e.get("key") for e in entries if isinstance(e, dict)}
    new = [{"key": u["key"], "question": u["text"], "answer": "", "answered_by": "", "date": ""}
           for u in asked if u["key"] not in known]
    if new:
        task_id = m["task"]["id"]
        text = (
            f"# Clarifications for {task_id}: questions only a person can answer. Read by tools/context/manifest.py.\n"
            "# The requester (or whoever owns the requirement) fills `answer`, `answered_by` and `date`; then\n"
            f"# /build-context {task_id} is run again and an answered question stops lowering confidence.\n"
            "# Agents never invent or change an answer (rule 40.2): record what the person said, in their words.\n"
            + yaml.safe_dump({"answers": entries + new}, sort_keys=False, width=120, allow_unicode=True))
        write_atomic(path, ae.text_bytes(path, text, git, ROOT))
    return [u["key"] for u in asked if u.get("status") != "answered"]


def next_actions(task_id: str, primary: str, components: dict, weights: dict, critical: list[dict], unknowns: list[dict],
                 seeds: dict, has_cov: bool, has_conflicts: bool, overall: float) -> list[dict]:
    """What raises each confidence dimension that is below 1.0, most valuable first: who acts and how. `gain` is
    the most the overall score can rise from that dimension alone (weight x missing score). Tool facts only."""
    rerun = f"re-run /build-context {task_id}"
    gap = {g["dimension"] for g in critical}
    answerable = [u["key"] for u in unknowns if u.get("answerable")]
    evidence = [u["id"] for u in unknowns if not u.get("answerable")]
    untested = next((u["count"] for u in unknowns if u["key"] == "untested_symbols"), 0)
    how = {}
    if not seeds["symbols"] and not seeds["identifiers"]:
        how["intent_resolution"] = ("requester", "name the code the task touches (class, method, field or endpoint), then "
                                                 f"{rerun} seed=<Class.method> seed=<field>")
    elif seeds["source"] == "semantic":
        how["intent_resolution"] = ("developer", "the landing points are a semantic guess: read them (change.md -> Seeds), "
                                                 f"then {rerun} seed=<symbol> for each one that is right")
    elif any(k.startswith("new_concept:") for k in answerable):
        how["intent_resolution"] = ("requester", f"answer the new-concept questions in {CLARIFICATIONS}, then {rerun}")
    else:
        how["intent_resolution"] = ("developer", f"{rerun} with seed=<symbol> for the exact methods or fields the task "
                                                 "names (a shared class as seed pulls in everything that uses it)")
    how["graph_freshness"] = ("developer", f"run /refresh-context, then {rerun}")
    how["test_evidence"] = ("developer",
                            f"no coverage data: run `python scripts/run_tests.py {primary}`, then {rerun}" if not has_cov else
                            f"{untested or 'some'} seed symbol(s) are weakly tested: add characterisation tests for "
                            f"tests.uncovered_symbols (a test-only change), run `python scripts/run_tests.py {primary}`, "
                            f"then {rerun}; narrower seeds also help (fewer untested symbols in scope)")
    how["dependency_clarity"] = ("developer",
                                 "fix the mismatches listed under `conflicts` (contracts / config / service graph)"
                                 if has_conflicts else
                                 "cross-service edges are static only: capture runtime traces, or confirm each consumer in the plan")
    how["knowledge_grounding"] = ("requester", "no documented business rule covers this code: a person adds the rule to the "
                                               "business-rules file (never an agent inventing one); optional, low weight")
    parts = ([f"answer {', '.join(answerable)} in {CLARIFICATIONS}"] if answerable else []) + \
            ([f"{', '.join(evidence)} need evidence, not an answer (each text names the fix)"] if evidence else [])
    how["unknowns"] = ("requester" if answerable else "developer", "; ".join(parts) + f"; then {rerun}")
    rows = []
    for dim, score in components.items():
        if score >= 1.0:
            continue
        who, do = how[dim]
        rows.append({"dimension": dim, "score": score, "gain": round(weights[dim] * (1.0 - score), 2), "who": who, "do": do,
                     **({"below_floor": True} if dim in gap else {})})
    rows.sort(key=lambda r: (not r.get("below_floor"), -r["gain"]))
    if critical and rows:   # the cap, not the average, is what holds the score
        rows[0]["note"] = "overall is capped at 0.6 until every critical dimension is at or above its floor"
    return rows


def incomplete_targets(related=None) -> list[str]:
    """Check the registry against the symbol indexes already loaded for routing."""
    seen, problems = {}, []
    for name, row in registry().items():
        folder = service_dir(name)
        if (related is None or name in related) and row.get("boundary_review_required", False) is not False:
            problems.append(f"{name} needs source boundary review")
        if folder in seen:
            problems.append(f"{name} duplicates {seen[folder]}")
        elif not folder.is_dir():
            problems.append(f"{name} missing")
        elif row.get("package") and not (folder / row["package"]).is_dir():
            problems.append(f"{name} missing source folder")
        elif not symbol_index(name).texts:
            problems.append(f"{name} has no readable source")
        seen[folder] = name
    shared = (brownfield_config().get("layout") or {}).get("common_root")
    if shared and not (ROOT / shared).is_dir():
        problems.append("configured shared root missing")
    return problems


def registry_gap_severity(gaps, related, graph, scoped_analysis):
    """Only an explicitly scoped read-only investigation may proceed around unrelated missing code."""
    if not scoped_analysis:
        return "blocking"
    links = defaultdict(set)
    for edge in graph.get("edges", []):
        links[edge["source"]].add(edge["target"])
        links[edge["target"]].add(edge["source"])
    for pair in graph.get("dependencies", []):
        links[pair["consumer"]].add(pair["provider"])
        links[pair["provider"]].add(pair["consumer"])
    # Services can affect one another through persistence even without an HTTP edge.
    stores = defaultdict(set)
    for name, info in graph.get("services", {}).items():
        if info.get("database"):
            stores[("database", str(info["database"]))].add(name)
    for row in graph.get("mapper_statements", []):
        for table in row.get("reads", []) + row.get("writes", []):
            stores[("table", sql_name(table))].add(row["service"])
    for peers in stores.values():
        first = next(iter(peers))
        for name in peers:
            links[first].add(name)
            links[name].add(first)
    reachable = set(related)
    pending = list(reachable)
    while pending:
        for neighbor in links[pending.pop()] - reachable:
            reachable.add(neighbor)
            pending.append(neighbor)
    for gap in gaps:
        name, _, kind = gap.partition(" ")
        if name in reachable or kind not in ("missing", "missing source folder", "has no readable source"):
            return "blocking"
    return "major"


def candidate_symbols(index, candidate):
    """A ranked label may occur in many index.ts files or overloads."""
    found = [s for s in index.find(candidate["symbol"]) if not s.is_test
             and (not candidate.get("file") or s.file == candidate["file"])]
    line = candidate.get("line")
    if line:
        found = [s for s in found if s.start <= line <= s.end]
    return found if len(found) == 1 else []


def linked_review(graph, candidates, seeds, previous, review_hits=()):
    """Use only existing, file-qualified bindings. Do not traverse the repository or add seeds."""
    anchors = {(s.service, s.file, s.name) for s in seeds}
    anchors.update((c["service"], c["file"], c["symbol"].split(".")[-1])
                   for c in [*candidates[:4], *review_hits] if c.get("file") and not seeds)
    seen = {s.file for s in seeds} | {c.get("file") for c in candidates}
    leads = []

    def suggest(service, path, symbol, reason, line=None):
        if path and path not in seen and len(leads) < 2:
            seen.add(path)
            leads.append(dict(service=service, file=path, symbol=symbol, reason=reason, line=line))

    apis = {a["id"]: a for a in graph.get("apis", []) if a.get("source") == "code"}
    for edge in graph.get("edges", []):
        if edge["type"] != "rest" or edge.get("api") not in apis or "static" not in edge.get("evidence", []):
            continue
        api = apis[edge["api"]]
        caller, _, client_line = (edge.get("location") or "").rpartition(":")
        server, _, api_line = (api.get("location") or "").rpartition(":")
        client, operation = edge.get("client"), api.get("operation_id")
        if not client or not operation or not client_line.isdigit() or not api_line.isdigit():
            continue
        if (api["service"], server, operation.split(".")[-1]) in anchors:
            suggest(edge["source"], caller, client, "calls " + operation, int(client_line))
        if (edge["source"], caller, client.split(".")[-1]) in anchors:
            suggest(api["service"], server, operation, "called by " + client, int(api_line))
    for row in graph.get("mapper_statements", []):
        method = row["statement"].split(".")[-1]
        if row.get("method_file") and (row["service"], row["method_file"], method) in anchors:
            suggest(row["service"], row["location"].split("#")[0], method, "mapper XML")
    return (leads + [p for p in previous if p["file"] not in seen])[:5]


def story_call_review(service, entry, candidates, depth):
    """Inspect at most two likely delegates. Graph reachability alone is not edit authority."""
    if not route_of(entry) or entry.service != service:
        return []
    chain = call_chain(service, [entry], min(depth, 3))
    if not chain:
        return []
    index = symbol_index(service)
    ranked = {s.key for hit in candidates[:10] if hit["service"] == service and hit.get("file")
              for s in candidate_symbols(index, hit)}
    review = []
    seen = {entry.file}
    for sym, level, origin in sorted(chain.values(), key=lambda row: (row[0].key not in ranked, row[1], row[0].key)):
        if sym.file in seen or sym.kind == "class" or sym.is_test:
            continue
        if sym.key not in ranked and sym.name != entry.name:
            continue
        reason = "ranked" if sym.key in ranked else "same method name"
        review.append(dict(service=service, file=sym.file, symbol=sym.label(), line=sym.start,
                           reason=f"possible delegate of {origin} (graph depth {level}, {reason})"))
        seen.add(sym.file)
        if len(review) == 2:
            break
    return review


def check_entry_links(graph, entry, depth, sql=()):
    """Check cross-boundary evidence without broadening edit authority or doing another search."""
    method, path = route_of(entry)
    api = f"{entry.service}:{method} {path}"
    mismatches = []
    callers = set()
    for edge in graph.get("edges", []):
        if edge["type"] not in ("rest", "calls_api") or "static" not in edge.get("evidence", []):
            continue
        if edge.get("api") == api and edge.get("location"):
            callers.add(edge.get("location"))
        elif (edge.get("client") == entry.name and edge.get("target") == entry.service
              and edge.get("api") and edge.get("location")):
            mismatches.append({"service": edge["source"], "actual": edge["api"],
                               "location": edge["location"], "symbol": entry.name})
    chain = call_chain(entry.service, [entry], min(depth, 3))
    methods = [entry] + [sym for sym, level, _ in chain.values() if level <= 2 and sym.kind != "class"]
    rows, ambiguous = mybatis.trace_calls(graph, methods[:16], symbol_index)
    paths = boundary_evidence.storage_paths(api, methods[:16], graph.get("mapper_statements", []), rows, sql)
    return dict(route=api, static_callers=len(callers), route_mismatches=mismatches[:3],
                mapper_links=rows[:5], ambiguous_mappers=ambiguous[:3], graph_reached=len(chain),
                storage_paths=paths[:16],
                truncated=len(paths)>16 or len(methods)>16 or len(rows)>5 or len(mismatches)>3 or len(ambiguous)>3)


def boundary_review(check, leads, previous, entry):
    """Give concrete route conflicts and mapper gaps slots within the five-file inspection budget."""
    gaps = []
    for row in check["route_mismatches"]:
        path, _, line = row["location"].rpartition(":")
        gaps.append(dict(service=row["service"], file=path, line=int(line) if line.isdigit() else None,
                         symbol=row["symbol"], reason="same name, different route " + row["actual"]))
    for row in check["mapper_links"]:
        reason = "possible SQL via " + (row["adapter"] or row["caller"])
        if row["issues"]:
            reason += " (" + ", ".join(row["issues"]) + ")"
        gaps.append(dict(service=row["service"], file=row["location"].split("#")[0],
                         symbol=row["statement"], reason=reason))
    out = []
    seen = {entry.file}
    for lead in gaps[:1] + leads + gaps[1:] + previous:
        if lead.get("file") and lead["file"] not in seen:
            out.append(lead)
            seen.add(lead["file"])
    check["omitted_gap_files"] = len({g["file"] for g in gaps} - {r["file"] for r in out[:5]})
    return out[:5]


def weak_seed_conflict(seeds, candidates, words, hits=3, files_required=2, terms_required=2):
    """Don't fan out from one word when three independent code hits agree on a different task phrase."""
    top = candidates[:hits]
    if (len(top) < hits or not seeds["symbols"] or seeds["identifiers"] or seeds["local_identifiers"]
            or not seeds["evidence"] or not all(e["matched"].startswith(WORD_MATCH) for e in seeds["evidence"])
            or any(not c["via"].startswith("code ") for c in top)):
        return False
    files = {c["file"] for c in top if c.get("file")}
    if len(files) < files_required or len({c["rank"] for c in top}) < hits:
        return False
    if any(s.file == c.get("file") for s in seeds["symbols"] for c in candidates):
        return False
    shared = set(words).intersection(*(split_words(c["symbol"]) for c in top))
    return len(shared) >= terms_required and all(not shared.issubset(split_words(s.label())) for s in seeds["symbols"])


def guard_decision(config, seeds, candidates, words):
    mode = config.get("weak_seed_guard", "shadow")
    hits = config.get("guard_hits", 3)
    files = config.get("guard_files", 2)
    terms = config.get("guard_terms", 2)
    if (mode not in ("shadow", "block", "disabled")
            or any(type(n) is not int for n in (hits, files, terms))
            or not 2 <= files <= hits <= 10 or not 2 <= terms <= 10):
        raise ValueError("invalid semantic weak seed guard settings")
    fired = mode != "disabled" and weak_seed_conflict(seeds, candidates, words, hits, files, terms)
    return dict(mode=mode, fired=fired, hits=hits, files=files, terms=terms)


def competing_service(primary: str, seeds: dict, candidates: list[dict]) -> str | None:
    """Require independent direct hits before challenging a weak, inferred service."""
    top = candidates[:3]
    if (len(top) < 3 or seeds["identifiers"] or not seeds["evidence"]
            or not all(weak_evidence(e) for e in seeds["evidence"])):
        return None
    other = top[0]["service"]
    if other in (primary, "common") or not ae.independent_code_hits(other, top):
        return None
    return other


# Retrieval stop words include domain nouns (e.g. "user") and operations ("update").
# Keep both for disambiguation. A generic verb alone cannot establish the subject.
_ENTRY_VERBS = set("get list read show search find query view create add edit put post patch update remove delete".split())
_ENTRY_SKIP = set("the and for from with this that then into when which where can should would has are was".split())


def route_support(winners, candidates, graph):
    """Break a tie only when one entry has a separately ranked caller or callee."""
    ranked = {}
    for hit in candidates[:10]:
        if (hit.get("file") and hit.get("line") and hit["service"] in analysis_targets()
                and hit["via"].startswith("code ")):
            for item in candidate_symbols(symbol_index(hit["service"]), hit):
                if not route_of(item):
                    ranked[item.key] = item
    if not ranked:
        return []
    supported = []
    for entry, info in winners:
        evidence = set()
        if any(s.service == entry.service for s in ranked.values()):
            for key in call_chain(entry.service, [entry], 2):
                if key in ranked and ranked[key].file != entry.file and ranked[key].kind != "class":
                    evidence.add("calls " + ranked[key].label())
        for edge in graph.get("edges", []):
            if (edge["type"] != "rest" or edge.get("api") != info["route"]
                    or "static" not in edge.get("evidence", [])):
                continue
            path, _, line = edge.get("location", "").rpartition(":")
            for sym in ranked.values():
                if (sym.file == path and sym.service == edge["source"] and sym.name == edge.get("client")
                        and line.isdigit() and sym.start <= int(line) <= sym.end):
                    evidence.add("called by " + sym.service + ":" + sym.label())
        if evidence:
            supported.append((entry, {**info, "corroboration": sorted(evidence)[:2]}))
    return supported


def story_entry(candidates, graph, action, floor, *, choices=None):
    """Find a single code-backed HTTP entry in the admitted pool. No additional search."""
    words = set(re.findall(r"[a-z][a-z0-9]{2,}", change_text(action).lower())) - _ENTRY_SKIP
    if len(words) < 2 or re.search(r"\b(?:not|never|except|without)\b", action, re.I):
        return None
    routes = defaultdict(list)
    for api in graph["apis"]:
        if api.get("source") == "code":
            routes[(api["service"], api["method"], api["path"])].append(api)
    best = {}
    for rank, hit in enumerate(candidates[:10], 1):
        service = hit["service"]
        if (service not in analysis_targets() or not hit.get("file") or not hit.get("line")
                or hit["score"] < floor or not hit["via"].startswith(("code ", "api "))):
            continue
        matches = candidate_symbols(symbol_index(service), hit)
        if not matches:
            continue
        sym = matches[0]
        route = route_of(sym)
        if not route or route[0] == "ANY" or sym.label() != hit["symbol"]:
            continue
        # Do not suggest a deletion for a read, or a read for a requested deletion.
        if (route[0] == "DELETE") != bool(words & {"delete", "remove"}):
            continue
        if route[0] == "GET" and words & {"create", "update", "edit"}:
            continue
        if route[0] in ("POST", "PUT", "PATCH") and words & {"list", "view", "read", "show", "download"}:
            continue
        bindings = routes.get((service, *route), [])
        if len(bindings) != 1:
            continue
        api = bindings[0]
        if (api.get("operation_id") != sym.qualname
                or api.get("location") != f"{sym.file}:{sym.start}"):
            continue
        # A class name alone cannot distinguish actions on the same resource.
        method = set(split_words(sym.name))
        tokens = set(split_words(sym.qualname))
        matched = {w for w in words if any(stems(w) & stems(t) for t in tokens)}
        subjects = matched - _ENTRY_VERBS
        if len(matched) < 2 or not subjects or not any(stems(w) & stems(t) for w in matched for t in method):
            continue
        # Preserve scope qualifiers ahead of generic verbs. Never break equal evidence by rank.
        strength = (len(subjects), len(matched))
        info = dict(operation=sym.label(), service=service, file=sym.file, line=sym.start,
                    route=api["id"], rank=rank, score=hit["score"], matched=sorted(matched))
        best.setdefault(sym.key, (strength, sym, info))
    if not best:
        return None
    high = max(score for score, _, _ in best.values())
    winners = [(sym, info) for score, sym, info in best.values() if score == high]
    if len(winners) > 1:
        supported = route_support(winners, candidates, graph)
        if len(supported) != 1:
            if choices is not None:
                choices.extend(info["route"] for _, info in winners[:3])
            return None
        winners = supported
    sym, info = winners[0]
    # The service graph collapses duplicate route IDs. Check the source index as well.
    index = symbol_index(sym.service)
    if (sum(route_of(s) == route_of(sym) for s in index.product_symbols()) != 1
            or len([s for s in index.find(sym.label()) if not s.is_test]) != 1):
        return None
    return sym, info


def propose_story_entry(candidates, graph, action, config, terms, seeds, primary, *, choices=None):
    """Return a separate analysis hypothesis, never a confirmed edit or a broader service allowlist."""
    if (not action or config.get("story_entry") is not True
            or terms["identifiers"] or terms["apis"] or terms["business_rules"] or terms["query_params"]
            or seeds["unresolved"] or seeds["config_keys"] or seeds["topic_consumers"]):
        return None
    result = story_entry(candidates, graph, action, float(config.get("min_dense_score", 0.55)), choices=choices)
    if not result:
        return None
    sym, info = result
    # Preserve a selection that already includes this entry.
    if any(s.key == sym.key for s in seeds["symbols"]):
        return None
    info.update(previous_service=primary, previous_seeds=seeds["evidence"],
                previous_identifiers=seeds["identifiers"], previous_local_identifiers=seeds["local_identifiers"])
    focused = resolve_seeds(sym.service, terms, [sym.label()])
    if [s.key for s in focused["symbols"]] != [sym.key] or focused["unresolved"]:
        return None
    focused["evidence"][0]["matched"] = (f"proposed story entry {info['route']} at rank {info['rank']} "
                                         f"matching {', '.join(info['matched'])}. Confirm in source.")
    focused.update(source="story", name_matches=0, unconfirmed=[], story_entry=info)
    return focused


def weak_names_only(seeds):
    return (bool(seeds["evidence"]) and all(weak_evidence(e) for e in seeds["evidence"])
            and not (seeds["identifiers"] or seeds["local_identifiers"] or seeds["topic_consumers"]))


def ranked_symbols(hit, floor):
    if (hit["score"] < floor or hit["service"] not in analysis_targets()
            or not hit.get("file") or not hit.get("line")):
        return []
    return candidate_symbols(symbol_index(hit["service"]), hit)


def ranked_preview(task, seeds, candidates, primary, floor):
    """Replace broad single-word fanout with source-resolved review proposals.
    No API, identifier, strong match, explicit seed or user-selected service can be displaced.
    """
    if not weak_names_only(seeds):
        return []
    presentation = (re.search(r"\b(copy|wording|label|message|text|confirmation|caption|tooltip)\b", task, re.I)
                    and re.search(r"\b(behaviou?r|logic|functionality)\s+unchanged\b", task, re.I))
    proposals = []
    # Inspect the admitted pool before applying the display limit. Repeated
    # generated bindings can otherwise consume every slot ahead of the source.
    generated = {}
    for hit in candidates:
        for sym in ranked_symbols(hit, floor):
            if sym.file not in generated:
                texts = getattr(symbol_index(sym.service), "texts", {})
                generated[sym.file] = common.generated_source(texts.get(sym.file, ""))
            if generated[sym.file]:
                continue
            if presentation and (sym.service != primary or sym.route or
                                 Path(sym.file).suffix not in {".jsx", ".tsx", ".vue", ".svelte", ".html"}):
                continue
            if all(sym.key != s.key for s, _ in proposals):
                proposals.append((sym, hit))
                if presentation:
                    return proposals
    if not any(s.service == primary for s, _ in proposals):
        return []
    # One lead per qualified location before showing more symbols from the same file.
    seen = set()
    first, rest = [], []
    for sym, hit in proposals:
        (rest if sym.file in seen else first).append((sym, hit))
        seen.add(sym.file)
    return (first + rest)[:8]


def corroborated_edits(task, seeds, candidates, primary, floor):
    """Rank a subset of weak word matches. Never narrow the underlying review fence."""
    if (seeds["source"] != "lexical" or seeds["identifiers"] or not seeds["symbols"]
            or not all(weak_evidence(row) for row in seeds["evidence"])):
        return {}
    tokens = " " + " ".join(re.findall(r"[^\W_]+", task.casefold())) + " "
    confirmed = {s.key for hit in candidates if hit["service"] == primary
                 for s in ranked_symbols(hit, floor)}
    result = {}
    for sym in seeds["symbols"]:
        words = split_words(sym.name)
        if (sym.key in confirmed and len(words) >= 2 and " " + " ".join(words) + " " in tokens):
            result.setdefault(sym.file, (sym.start, "task phrase and ranked definition"))
    return result


def parallel_operations(proposals, primary, terms):
    """The task names distinct owners and the same ranked operation in each.

    Keep a blocking review on these proposals. Shared utility names, two
    overloads in different files, or a service mentioned alone are insufficient.
    """
    words = {w for term in terms["words"] for w in stems(term)}
    sites = defaultdict(lambda: defaultdict(dict))
    for sym, _ in proposals:
        if not words.intersection(split_words(sym.name)):
            continue
        owner = set(split_words(sym.qualname.rpartition(".")[0])) | set(split_words(Path(sym.file).stem))
        matched = {w for w in words & owner if w in sym.service.casefold()}
        if matched:
            sites[sym.name][sym.service][sym.file] = (sym, matched)
    confirmed = {}
    for services in sites.values():
        if len(services.get(primary, {})) != 1:
            continue
        _, origin = next(iter(services[primary].values()))
        for service, files in services.items():
            if service == primary or len(files) != 1:
                continue
            sym, names = next(iter(files.values()))
            if names - origin and origin - names:
                confirmed[sym.file] = sym
    return confirmed


def bound_resources(rows, reviewed, root):
    """Keep already resolved implementation resources with their reviewed source."""
    reviewed = set(reviewed)
    resources = set()
    for row in rows:
        if row.get("issues") or row.get("method_file") not in reviewed:
            continue
        name = row.get("location", "").partition("#")[0]
        if not name or name in resources:
            continue
        try:
            path = scope_proposals.portable_path(root, name)
        except (OSError, ValueError):
            continue
        target = row.get("service")
        if (target in analysis_targets() and common.in_service(path, target)
                and not common._excluded(root / path, common.service_dir(target), common.service_excludes(target))
                and (root / path).is_file()):
            resources.add(path)
    return resources


def model_references(symbols):
    """Require a source binding to an unambiguous declaration. A file match is insufficient."""
    import lang_python
    ranges = defaultdict(list)
    for s in symbols:
        if not s.is_test and s.language == "python" and s.kind != "class":
            ranges[(s.service, s.file)].append((s.start, s.end))
    if not ranges:
        return []
    classes = defaultdict(list)
    for svc in analysis_targets():
        idx = symbol_index(svc)
        for s in idx.product_symbols():
            if s.language == "python" and s.kind == "class" and s.name in idx.tables:
                module = s.file.removesuffix(".py").removesuffix("/__init__").replace("/", ".")
                classes[s.name].append((module, s, idx.tables[s.name]))
    found = {}
    for (svc, path), spans in sorted(ranges.items()):
        for ref, line in lang_python.imported_models(symbol_index(svc).texts[path], spans):
            module, _, name = ref.rpartition(".")
            matches = [(s, table) for mod, s, table in classes.get(name, ())
                       if module and (mod == module or mod.endswith("." + module))]
            if len(matches) == 1 and len(classes[name]) == 1:
                s, table = matches[0]
                found.setdefault(s.key, (s, table, f"{path}:{line}"))
    return list(found.values())


def client_importers(index, file, line):
    """Review-only consumers backed by a bound call in the language adapter."""
    for item in boundary_evidence.consumers(index, file, line):
        yield item["file"]


def constant_edit_target(name, task):
    """Keep incidental enum reads in review while retaining named constants and policy settings."""
    parts = set(name.upper().split("_"))
    tuning = {"MIN", "MAX", "MINIMUM", "MAXIMUM", "LIMIT", "THRESHOLD", "DEFAULT", "TIMEOUT", "INTERVAL"}
    return bool(parts & tuning or re.search(r"\b" + re.escape(name) + r"\b", task, re.I))


def ranked_edits(task, files, related, apis, seeds, texts):
    """Prioritize corroborated locations inside an already provisional review scope.

    Never extend the scope, resolve dynamic URLs or infer permission to edit.
    Return an empty mapping when evidence is incomplete or ambiguous.
    """
    def words(text):
        return {w for term in re.findall(r"[a-z]+", text.lower()) for w in stems(term)}

    terms = words(task)
    handlers = {api for _, api, role in related if role == "handler"}
    importers = {p for p, _, role in related if role == "importer for review"}
    routes = []
    for api in apis:
        if api.get("ambiguous_registration") or api["id"] not in handlers:
            continue
        path, _, line = api.get("location", "").rpartition(":")
        if path not in files or not line.isdigit():
            continue
        parts = [s for s in api["path"].split("/") if s.isalpha() and s.lower() not in {"api", "rest"}]
        matched = {s.lower() for s in parts if words(s) & terms}
        if matched:
            routes.append((api["method"], path, int(line), matched, api["service"]))

    # A state change affecting continued access needs both the mutation and read boundaries.
    if terms & {"revoke", "disable", "invalidate", "expire", "block", "deny", "stop", "restrict"}:
        writes = [r for r in routes if r[0] in {"DELETE", "PATCH", "PUT", "POST"}]
        reads = [r for r in routes if r[0] == "GET" and len(r[3]) >= 2]
        pairs = [(w, r) for w in writes for r in reads if w[4] == r[4] and w[3] & r[3]]
        if pairs and len({w[4] for w, _ in pairs}) == 1 and len({w[1] for w, _ in pairs}) == 1:
            result = {}
            for w, r in pairs:
                for method, path, line, _, _ in (w, r):
                    result.setdefault(path, (line, "resource write" if method != "GET" else "access check"))
            return result

    if not (terms & {"validate", "reject", "enforce", "minimum", "maximum", "limit"}):
        return {}
    # Follow a payload assignment into a save call on the same object. Require the
    # same field in a linked write handler, a proposed control and a separate reader.
    found = []
    for page in sorted(importers & set(files)):
        lines = texts.get(page, "").splitlines()
        for i, line in enumerate(lines):
            assignment = re.match(r"\s*(\w+)\.(\w+)\s*=(?!=)", line)
            if not assignment:
                continue
            obj, field = assignment.groups()
            if field.lower() in {"id", "name", "type", "data", "value"}:
                continue
            if not re.search(r"\.(?:save|create|update|submit|put|post|patch)\s*\(\s*" +
                             re.escape(obj) + r"\s*[,)]", "\n".join(lines[i+1:i+9]), re.I):
                continue
            controls = {p for p, _, _ in seeds if Path(p).stem.lower() == field.lower()}
            if len(controls) != 1:
                continue
            evidence = {page: (i + 1, "payload assignment")}
            for p, start, end in seeds:
                if p in controls:
                    evidence[p] = (start, "field control")
                    continue
                if p == page:
                    continue
                for n, row in enumerate(texts.get(p, "").splitlines()[start-1:end], start):
                    if re.search(r"\." + re.escape(field) + r"\b", row):
                        evidence[p] = (n, "field reader")
                        break
            if len(evidence) < 3:
                continue
            writers = {}
            for api in apis:
                if api.get("ambiguous_registration") or api["method"] not in {"POST", "PUT", "PATCH"}:
                    continue
                p, _, start = api.get("location", "").rpartition(":")
                if not start.isdigit() or not any(
                        p == loc and service == api["service"] and matches & set(api["path"].lower().split("/"))
                        for _, loc, _, matches, service in routes):
                    continue
                rows = texts.get(p, "").splitlines()
                for n, row in enumerate(rows[int(start)-1:int(start)+30], int(start)):
                    if n > int(start) and re.match(r"\s*(?:async +)?(?:def|class|function) ", row):
                        break
                    if re.search(r"""['"]""" + re.escape(field) + r"""['"]""", row):
                        writers.setdefault(p, (n, "request field"))
                        break
            if len(writers) == 1:
                found.append({**evidence, **writers})
    return found[0] if len(found) == 1 else {}


def review_links(graph, symbols, sites=None):
    """Return review-only evidence for registered routes, clients and bound consumers."""
    links = []
    for s in symbols:
        for api in graph["apis"]:
            if (api.get("ambiguous_registration") or api["service"] != s.service
                    or api.get("location") != f"{s.file}:{s.start}"
                    or api["operation_id"] != s.qualname):
                continue
            links.append((s.file, api["id"], "handler"))
            if api.get("registration"):
                links.append((api["registration"].rsplit(":", 1)[0], api["id"], "registration"))
            for edge in graph["edges"]:
                if edge.get("api") != api["id"] or not edge.get("location"):
                    continue
                file = edge["location"].rsplit(":", 1)[0]
                links.append((file, api["id"], "caller"))
                line = edge["location"].rsplit(":", 1)[1]
                if line.isdigit() and edge["source"] in analysis_targets() and "static" in edge.get("evidence", []):
                    for consumer in boundary_evidence.consumers(symbol_index(edge["source"]), file, int(line)):
                        key = (consumer["file"], api["id"], "importer for review")
                        links.append(key)
                        if sites is not None:
                            sites.setdefault(key, []).append({k: v for k, v in consumer.items() if k != "file"})
    return links


@common.inspection()
def _test_roles(symbols, edits):
    edit_files = set(edits)
    return {"behavioural_check_targets": sorted({s.label() for s in symbols if s.file in edit_files}),
            "review_only_targets": sorted({s.label() for s in symbols if s.file not in edit_files})}


def analyse(task: str, task_id: str, service: str | None, explicit: list[str], kind: str | None, mode: str,
            expansions: list[str] | None = None, semantic: str = "auto",
            revision: int = 0, scope_changes: list | None = None, answers: dict | None = None,
            input_hashes: dict | None = None, story_query: str | None = None,
            scope_proposal: list | None = None, progress=None) -> dict:
    config_locations.cache_clear()
    _mapped_graph.cache_clear()
    _forward_calls.cache_clear()
    _NODE_IDS.clear()
    cfg = brownfield_config()
    scope_proposal = scope_proposal or []
    proposed_files = {p["path"] for p in scope_proposal}
    targets = analysis_targets()
    answers = answers or {}
    depth = int(cfg.get("transitive_depth", 3))
    story_pilot = bool(story_query) and (cfg.get("semantic") or {}).get("story_entry") is True
    terms = intake_terms(task, answers) if story_pilot else extract_terms(task)
    if not service and explicit:
        service = ae.qualified_target(explicit, targets, symbol_index)
    primary, service_scores = resolve_service(terms, service)
    expansions = expansions or []
    candidates, semantic_note, semantic_trace = [], None, None
    required = semantic != "off" and semantic_required()
    if progress:
        progress("target selection")
    initial_primary = primary
    lexical_probe = resolve_seeds(primary, terms, explicit, task) if not explicit else None
    lexical_empty = bool(lexical_probe) and not lexical_probe["symbols"] and not lexical_probe["identifiers"]
    # required/on: runs with explicit seeds too, as a cross-check (candidates only become seeds when none were given)
    ran_semantic = required or semantic == "on" or (semantic != "off" and (bool(story_query) or (not explicit and (expansions or lexical_empty))))
    if ran_semantic:
        candidates, semantic_note, semantic_trace = semantic_seeds(story_query or task, expansions)
        if semantic_note and required:
            raise SemanticRequired(f"{semantic_note} [python: {sys.executable}]")
        if candidates and not service and not explicit:
            floor = float((cfg.get("semantic") or {}).get("min_dense_score", 0.55))

            primary, semantic_scores = ae.eligible_service(
                primary, service_scores, terms, candidates, lexical_empty, targets,
                corroborate=(lambda hit: ranked_symbols(hit, floor)) if weak_names_only(lexical_probe) else None)
            service_scores.update(semantic_scores)
    index = symbol_index(primary)
    seeds = lexical_probe if lexical_probe is not None and primary == initial_primary else resolve_seeds(
        primary, terms, explicit, task)
    # Rebinding seeds for discovery must not erase the original conflict or relax review.
    competing = None if service or explicit else competing_service(primary, seeds, candidates)
    conflict_origin = primary
    if not competing and primary != initial_primary:
        competing = competing_service(initial_primary, lexical_probe, candidates)
        conflict_origin = initial_primary
    seeds["source"] = "explicit" if explicit else "lexical"
    if not explicit and not seeds["symbols"] and not seeds["identifiers"] and candidates:
        index_p = symbol_index(primary)
        local = [c for c in candidates if c["service"] == primary]
        best = max((c["score"] for c in local), default=0.0)
        for c in [c for c in local if c["score"] >= best - 0.10][:4]:   # near-best only; the rest stay candidates
            for sym in candidate_symbols(index_p, c):
                if sym.key not in {x.key for x in seeds["symbols"]}:
                    seeds["symbols"].append(sym)
                    seeds["evidence"].append({"symbol": sym.label(), "file": sym.file,
                                              "matched": f"semantic {c['score']:.2f} via {c['via']}"})
        if seeds["symbols"]:
            seeds["source"] = "semantic"
    # confidence is scored on what the name match explained, so the cross-check below does not move it
    seeds["name_matches"] = len(seeds["evidence"])
    seeds["unconfirmed"] = []
    if not explicit and seeds["source"] == "lexical" and seeds["symbols"] and candidates:
        local = [c for c in candidates if c["service"] == primary]
        seeds["symbols"], seeds["evidence"], seeds["unconfirmed"] = confirm_with_semantic(
            seeds["symbols"], seeds["evidence"], [candidate_symbols(index, c) for c in local], [c["score"] for c in local],
            float((cfg.get("semantic") or {}).get("confirm_band", CONFIRM_BAND)))
    guard = guard_decision(cfg.get("semantic") or {}, seeds, candidates, terms["words"]) if not explicit else None
    if guard and not guard["fired"] and primary != initial_primary:
        guard = guard_decision(cfg.get("semantic") or {}, lexical_probe, candidates, terms["words"])
    disputed = guard and guard["fired"] and guard["mode"] == "block"
    if disputed:
        seeds["unconfirmed"].extend(seeds["evidence"])
        seeds["symbols"], seeds["evidence"], seeds["name_matches"] = [], [], 0
    if not explicit and candidates and seeds["symbols"]:
        # The code a task's endpoints execute (graphify call edges from the routes it names) is where it lands when
        # the semantic search ranks it too: two independent signals, at or above min_dense_score.
        floor = float((cfg.get("semantic") or {}).get("min_dense_score", 0.55))
        ranked = {s.key: c["score"] for c in candidates if c["service"] == primary and c["score"] >= floor
                  for s in candidate_symbols(index, c)}
        entries = [s for s, ev in zip(seeds["symbols"], seeds["evidence"])
                   if s.service == primary and str(ev.get("matched", "")).startswith("task API ")]
        have = {s.key for s in seeds["symbols"]}
        for key, (sym, level, origin) in call_chain(primary, entries, int(cfg.get("call_chain_depth", 3))).items():
            score = ranked.get(sym.key)
            if score is not None and key not in have:
                seeds["symbols"].append(sym)
                seeds["evidence"].append({"symbol": sym.label(), "file": sym.file,
                                          "matched": f"called from task endpoint {origin} (depth {level}), "
                                                     f"ranked by the semantic search {score:.2f}"})
                have.add(key)
    if not explicit and candidates:
        # A field the task names (exactly or as a plain word) is declared by a class; when the semantic search also
        # ranks that class, the declaration is where a validation or shape change lands (two signals).
        floor = float((cfg.get("semantic") or {}).get("min_dense_score", 0.55))
        ranked = {s.key: c["score"] for c in candidates if c["service"] == primary and c["score"] >= floor
                  for s in candidate_symbols(index, c)}
        named = set(seeds["identifiers"]) | set(seeds["local_identifiers"])
        have = {s.key for s in seeds["symbols"]}
        for cls, fields in sorted(index.class_fields.items()):
            for field_name in sorted(named & set(fields)):
                for sym in index.find(cls):
                    score = ranked.get(sym.key)
                    if score is not None and not sym.is_test and sym.key not in have:
                        seeds["symbols"].append(sym)
                        seeds["evidence"].append({"symbol": sym.label(), "file": sym.file,
                                                  "matched": f"declares field `{field_name}` the task names, ranked by "
                                                             f"the semantic search {score:.2f}"})
                        have.add(sym.key)
    if not explicit and candidates and seeds["topic_consumers"]:
        # A topic the task names reaches code in other services (its consumers' handlers, its publisher). Name
        # matching cannot tell whether those must change; a consumer the semantic search also ranks at or above
        # min_dense_score is named by two independent signals, so it is a landing point (rule: corroboration).
        floor = float((cfg.get("semantic") or {}).get("min_dense_score", 0.55))
        ranked = {(c["service"], c.get("file"), c["symbol"]): c["score"] for c in candidates if c["score"] >= floor}
        for sym, why in seeds["topic_consumers"]:
            score = ranked.get((sym.service, sym.file, sym.label()))
            if score is not None and sym.key not in {s.key for s in seeds["symbols"]}:
                seeds["symbols"].append(sym)
                seeds["evidence"].append({"symbol": f"{sym.service}:{sym.label()}", "file": sym.file,
                                          "matched": f"{why}, ranked by the semantic search {score:.2f}"})
    graph = service_graph()
    entry_choices = []
    if story_pilot and candidates and not (explicit or service or disputed or competing or expansions):
        action = story.fields(answers).get("action")
        proposed = propose_story_entry(candidates, graph, action, cfg.get("semantic") or {}, terms, seeds, primary,
                                       choices=entry_choices)
        if proposed:
            seeds = proposed
            primary = seeds["story_entry"]["service"]
            index = symbol_index(primary)
    entry_review = (story_pilot and (explicit or seeds.get("story_entry")) and len(seeds["symbols"]) == 1
                    and seeds["symbols"][0].service == primary and route_of(seeds["symbols"][0]))
    boundary = None
    inspected_entry = None
    if semantic_trace is not None and (not explicit or entry_review):
        strong = [sym for sym, ev in zip(seeds["symbols"], seeds["evidence"])
                  if ev["matched"].startswith(("task identifier ", "task API "))]
        previous = semantic_trace.get("review_only", [])
        if strong:
            previous = [p for p in previous if not p.get("reason")]
        # On disagreement, inspect actual routes for corroborating review hits, never infer a route by name.
        anchors = [c for c in previous if c.get("score") and
                   len(set(terms["words"]).intersection(split_words(c["symbol"]))) >= 2] if disputed else []
        if entry_review:
            entry = seeds["symbols"][0]
            leads = linked_review(graph, candidates, [entry], [])
            leads.extend(story_call_review(primary, entry, candidates, int(cfg.get("call_chain_depth", 3))))
            boundary = check_entry_links(graph, entry, int(cfg.get("call_chain_depth", 3)), sql_uses(primary))
            inspected_entry = (entry.key, entry.start, entry.end)
            leads = boundary_review(boundary, leads, previous, entry)
        else:
            leads = linked_review(graph, candidates, strong, previous, anchors)
        if leads:
            semantic_trace["review_only"] = leads
        else:
            semantic_trace.pop("review_only", None)

    proposals = []
    if not (explicit or service or disputed or story_query or terms["apis"] or terms["identifiers"]):
        proposals = ranked_preview(task, seeds, candidates, primary,
                                   float((cfg.get("semantic") or {}).get("min_dense_score", 0.55)))
    if proposals:
        retained = {s.key for s, _ in proposals}
        seeds["unconfirmed"].extend(ev for s, ev in zip(seeds["symbols"], seeds["evidence"])
                                    if s.key not in retained)
        seeds.update(symbols=[], evidence=[], source="semantic", name_matches=0)
        for sym, hit in proposals:
            if sym.service == primary:
                seeds["symbols"].append(sym)
                seeds["evidence"].append(dict(symbol=sym.label(), file=sym.file,
                                             matched=f"semantic {hit['score']:.2f} via {hit['via']}"))
    if progress:
        progress("semantic retrieval and seed resolution")
    # ---- direct: seeds + symbols reading seed identifiers + graphify 1-hop neighbours
    direct: dict[str, dict] = {}
    for sym in seeds["symbols"]:
        direct[sym.key] = {"symbol": sym, "why": "seed"}
    local = set(seeds["identifiers"]) | set(seeds["local_identifiers"])
    if local:
        for sym in index.referencing(local, include_tests=False):
            direct.setdefault(sym.key, {"symbol": sym, "why": f"references {', '.join(sorted((sym.refs | sym.strings) & local))}"})
    neighbour_seeds: dict[str, list[Symbol]] = defaultdict(list)     # dependent -> the seeds it has a graph edge into
    roots = {sym.key for sym in seeds["symbols"] if sym.service == primary}
    for sym, relation, text, seed in graphify_neighbors(primary, seeds["symbols"], extracted=roots):
        if proposals:
            continue  # examine typed dependents below, without turning them into new expansion roots
        if not sym.is_test:
            direct.setdefault(sym.key, {"symbol": sym, "why": f"code graph: {text}"})
            neighbour_seeds[sym.key].append(seed)
    secondary_seeds: dict[str, list[Symbol]] = defaultdict(list)
    for key in [k for k, d in direct.items() if d["symbol"].service != primary]:
        secondary_seeds[direct[key]["symbol"].service].append(direct.pop(key)["symbol"])
    direct_syms = [d["symbol"] for d in direct.values()]

    # ---- transitive (in-service reverse traversal)
    transitive, review_only = impact_dependents(primary, index, direct_syms, roots, depth,
                                                provisional=bool(proposals))
    affected = direct_syms + [t[0] for t in transitive.values() if not t[0].is_test]
    affected_tests_static = sorted({t[0].label() for t in transitive.values() if t[0].is_test})

    # ---- entry points: APIs and event handlers reached
    apis, handled = [], []
    handlers = handler_topics(primary)
    for sym in affected:
        api = api_for(primary, sym)
        if api and api["id"] not in [a["id"] for a in apis]:
            apis.append({"id": api["id"], "operation_id": api["operation_id"], "via": sym.label(),
                         "response_schema": api["response_schema"], "request_schema": api["request_schema"]})
        for topic, handler in handlers.items():
            if sym.qualname == handler:
                handled.append({"topic": topic, "handler": sym.label()})
    affected_names = {s.label() for s in affected}
    publishes = []
    for edge in graph["edges"]:
        if edge["type"] == "publishes" and edge["source"] == primary and edge.get("symbol") in affected_names:
            topic = edge["target"][6:]
            publishes.append({"topic": topic, "publisher": edge["symbol"], "location": edge["location"],
                              "payload": graph["topics"].get(topic, {}).get("payload"),
                              "subscribers": [e["target"] for e in graph["edges"] if e["type"] == "consumes" and e["source"] == edge["target"]]})

    # schema classes that are part of the public contract
    affected_classes = {s.name for s in affected if s.kind == "class"}
    contract_apis = [a for a in _apis() if a["service"] == primary and
                     ({a["response_schema"], a["request_schema"]} & affected_classes)]
    for api in contract_apis:
        if api["id"] not in [a["id"] for a in apis]:
            apis.append({"id": api["id"], "operation_id": api["operation_id"], "via": "schema "
                         + ", ".join(sorted({api["response_schema"], api["request_schema"]} & affected_classes)),
                         "response_schema": api["response_schema"], "request_schema": api["request_schema"]})

    # ---- cross-service (service graph)
    cross, consumer_symbols = [], defaultdict(list)
    for api in apis:
        for edge in (e for e in graph["edges"] if e["type"] == "rest" and e["api"] == api["id"]):
            consumer = edge["source"]
            cidx = symbol_index(consumer)
            caller_file, _, line = edge["location"].rpartition(":")
            client = [s for s in cidx.find(edge["client"]) if not s.is_test and s.file == caller_file
                      and (not line.isdigit() or s.start <= int(line) <= s.end)]
            reach = cidx.dependents(client, depth) if client else {}
            entry = sorted({(api_for(consumer, s) or {}).get("id") or s.label() for s, lvl, _ in reach.values()
                            if not s.is_test and (api_for(consumer, s) or s.qualname in handler_topics(consumer).values())})
            consumer_symbols[consumer] += client + [s for s, _, _ in reach.values() if not s.is_test]
            cross.append({"service": consumer, "channel": "rest", "via": api["id"], "client": edge["client"],
                          "location": edge["location"], "reaches": entry, "evidence": edge["evidence"],
                          "runtime": edge.get("runtime")})
    for api in apis:   # UI code in the same service (a frontend bundled with its backend) that calls the API
        api["ui_callers"] = [f"{e['client']} ({e['location']})" for e in graph["edges"]
                             if e["type"] == "calls_api" and e["api"] == api["id"]]
    for pub in publishes:
        for edge in (e for e in graph["edges"] if e["type"] == "consumes" and e["source"] == f"topic:{pub['topic']}"):
            consumer = edge["target"]
            handler = [s for s in symbol_index(consumer).find(edge.get("handler") or "") if not s.is_test]
            consumer_symbols[consumer] += handler
            callees = sorted({s.label() for h in handler for s in symbol_index(consumer).product_symbols()
                              if s.name in h.refs and s.key != h.key and s.kind != "class"})
            cross.append({"service": consumer, "channel": "event", "via": pub["topic"], "handler": edge.get("handler"),
                          "calls": callees, "evidence": edge["evidence"], "runtime": edge.get("runtime")})
    identifier_refs = []
    for other in analysis_targets():
        if other == primary or not seeds["identifiers"]:
            continue
        for sym in symbol_index(other).referencing(set(seeds["identifiers"]), include_tests=False):
            hit = sorted((sym.refs | sym.strings) & set(seeds["identifiers"]))
            identifier_refs.append({"service": other, "symbol": sym.label(), "file": sym.file, "line": sym.start, "uses": hit})
            consumer_symbols[other].append(sym)

    # ---- other services the task must change (explicit svc:symbol seeds)
    secondary = []
    for svc, syms in sorted(secondary_seeds.items()):
        sidx = symbol_index(svc)
        sdirect = {s.key: (s, "seed") for s in syms}
        secondary_roots = {s.key for s in syms}
        for sym, _rel, text, _seed in graphify_neighbors(svc, syms, extracted=secondary_roots):
            if not sym.is_test:
                sdirect.setdefault(sym.key, (sym, f"code graph: {text}"))
        sdeps, secondary_review = impact_dependents(svc, sidx, [v[0] for v in sdirect.values()],
                                                    secondary_roots, depth)
        saffected = [v[0] for v in sdirect.values()] + [v[0] for v in sdeps.values() if not v[0].is_test]
        stests, scov, _ = coverage_tests(svc, saffected)
        sapis = sorted({(api_for(svc, s) or {}).get("id") for s in saffected} - {None})
        spubs = [e["target"][6:] for e in graph["edges"] if e["type"] == "publishes" and e["source"] == svc
                 and e.get("symbol") in {s.label() for s in saffected}]
        secondary.append({
            "service": svc,
            "direct": [{"symbol": f"{svc}:{s.label()}", "file": s.file, "lines": f"{s.start}-{s.end}", "why": why,
                        "graph_node": graph_node_ids(svc).get(s.key), **({"line_coverage": scov[s.label()]}
                                                                         if scov.get(s.label()) is not None else {})}
                       for s, why in sdirect.values()],
            "transitive": [{"symbol": f"{svc}:{s.label()}", "depth": lvl, "why": why,
                            **({"review_only": True} if s.key in secondary_review else {})}
                           for s, lvl, why in sdeps.values() if not s.is_test],
            "apis": sapis, "publishes": spubs,
            "subscribers": sorted({e["target"] for e in graph["edges"] if e["type"] == "consumes"
                                   and e["source"][6:] in spubs}),
        })
        consumer_symbols[svc] += saffected

    # Cross-target references are review leads. A same-named symbol local to the
    # consumer is not evidence that it uses the shared declaration.
    shared_names = {s.name for s in seeds["symbols"] if s.service == "common"}
    shared_tests = set()
    if shared_names:
        for target in sorted(targets.keys() - {"common"}):
            other = symbol_index(target)
            names = shared_names - {s.name for s in other.product_symbols()}
            uses = [s for s in other.referencing(names) if s.refs & names]
            for sym in uses:
                if not sym.is_test:
                    identifier_refs.append({"service": target, "symbol": sym.label(), "file": sym.file,
                                            "line": sym.start, "uses": sorted(sym.refs & names),
                                            "basis": "shared reference for review"})
                    consumer_symbols[target].append(sym)
            callers = [s for s in uses if not s.is_test]
            shared_tests.update(s.file for s in uses if s.is_test)
            if callers:
                shared_tests.update(s.file for s, _, _ in other.dependents(callers, depth).values() if s.is_test)
    peers = parallel_operations(proposals, primary, terms)
    must_change = [primary] + [sec["service"] for sec in secondary]
    must_change += sorted({s.service for s in peers.values()} - set(must_change))
    # A service-level link is a review lead. It does not identify the operation
    # used by this story or authorize an edit in either service.
    service_calls = [e for e in graph["edges"] if e["type"] == "service_call"
                     and (e["source"] in must_change or e["target"] in must_change)]
    must_change += sorted({p["target"] for p in scope_proposal} - set(must_change))
    enabled = cfg.get("enabled_services") or []
    execution = execution_enabled(must_change, enabled)
    disabled = [svc for svc, ok in execution.items() if not ok]
    all_services = sorted(set(must_change) | {c["service"] for c in cross} | {r["service"] for r in identifier_refs})

    if progress:
        progress("local and cross-target dependencies")
    # ---- data
    data = {"tables": [], "contract_schemas": sorted(affected_classes & {a["response_schema"] for a in _apis()} |
                                                     affected_classes & {a["request_schema"] for a in _apis()} - {None}),
            "event_payloads": [p["topic"] for p in publishes], "migration_tooling": None, "notes": [],
            "stored_values": []}
    for sym in direct_syms:
        if sym.name in index.tables:
            entry = {"table": index.tables[sym.name], "model": sym.label(),
                     "database": graph["services"].get(primary, {}).get("database"), **sql_table(index.tables[sym.name])}
            enums = stored_enums(direct[sym.key]["why"], neighbour_seeds.get(sym.key, []))
            if enums:
                data["stored_values"].append({**entry, "enum": ", ".join(enums)})
            else:
                data["tables"].append(entry)
    review_symbols = direct_syms + [s for s, _ in proposals if s.service != primary]
    review_symbols += [s for rows in secondary_seeds.values() for s in rows]
    model_paths = set()
    for model, table, site in model_references(review_symbols):
        model_paths.add(model.file)
        if not any(row["table"] == table for row in data["tables"] + data["stored_values"]):
            data["tables"].append({"table": table, "model": model.label(), "reference": site,
                                   "declaration": f"{model.file}:{model.start}",
                                   "database": graph["services"].get(model.service, {}).get("database"),
                                   **sql_table(table)})
    if data["stored_values"]:
        data["notes"].append("a table that stores values of a changed enum keeps its columns: adding a value needs no "
                             "schema migration; renaming or removing a value that existing rows hold does. The plan "
                             "states which it is (a rename or removal is escalated to guarded, rule 40.3)")
    touched = data["tables"] + data["stored_values"]
    mapper_rows = mybatis.impact(graph, primary, direct_syms, touched, index.tables)
    if mapper_rows:
        data["mapper_statements"] = mapper_rows
        uncertain = [r["location"] for r in mapper_rows if r["issues"]]
        if uncertain:
            data["notes"].append(f"Verify {len(uncertain)} uncertain mapper statement(s) in source: "
                                 + ", ".join(uncertain[:3]))
    # code that names a touched table in SQL, directly or through a procedure that writes/reads it: any service, so a
    # second service sharing the table shows up
    all_uses = [u for svc in analysis_targets() for u in sql_uses(svc)]
    for t in touched:
        key = sql_name(t["table"])
        t["code_uses"] = [f"{u['symbol']} {u['relation']} {u['object']} ({u['location']})" for u in all_uses
                          if sql_name(u["object"]) == key
                          or any(sql_name(r.rsplit(" (", 1)[0]) == key for r in sql_reach(u["object"]))]
    # SQL the changed code itself runs: a procedure's own table writes are part of the change's data impact
    direct_labels = {s.label() for s in direct_syms}
    data["sql_calls"] = [{**u, "reaches": sql_reach(u["object"])} if u["relation"] == "calls_procedure" else u
                         for u in sql_uses(primary) if u["symbol"] in direct_labels]
    # Reuse an existing entry inspection. Additional seeded routes get the
    # same bounded checks without changing the candidate or authorization set.
    routes = [s for s in seeds["symbols"] if route_of(s) and not s.is_test]
    paths = []
    for entry in routes[:4]:
        check = boundary if inspected_entry == (entry.key, entry.start, entry.end) else check_entry_links(
            graph, entry, int(cfg.get("call_chain_depth", 3)), sql_uses(entry.service))
        paths.extend(check["storage_paths"])
        if check["truncated"] or check["ambiguous_mappers"]:
            data["notes"].append(f"Check incomplete or ambiguous bindings at {check['route']}.")
    if len(routes) > 4:
        data["notes"].append(f"Inspect {len(routes)-4} more routes for unverified storage access.")
    if paths:
        data["storage_paths"] = paths
    if touched and not sql_catalog():
        data["notes"].append("no table, view or procedure is defined in a .sql file of the repo (seed or data scripts "
                             "may exist): where the tables are defined and which procedures, views or "
                             "triggers use them is unknown (schema kept elsewhere: ORM-generated, a DBA repository or "
                             "the database itself)")
    elif any(not t["defined_in"] for t in touched):
        data["notes"].append("no CREATE TABLE in the repo's .sql files for: " + ", ".join(sorted(
            t["table"] for t in touched if not t["defined_in"])) + "; procedures, views or triggers on them are unknown")
    for item in scope_proposal:
        if item["action"] == "create_table":
            data["tables"].append({"table": item["table"], "model": "proposed in " + item["path"],
                                   "database": graph["services"].get(item["target"], {}).get("database")})
    has_migrations = migration_markers(must_change)
    create_all = any("create_all(" in t for t in index.texts.values())
    data["migration_tooling"] = "present" if has_migrations else (
        "none (schema created by Database.create_all at startup)" if create_all else "unknown (no migration evidence)")
    if data["tables"] and not has_migrations:
        data["notes"].append("create_all() does not ALTER existing tables: new/changed columns need a database "
                             "reset or a hand-written migration for existing databases"
                             if create_all else
                             "no migration evidence found: "
                             "new/changed columns need a hand-written migration or a schema reset for existing databases")

    # ---- data lineage (feedback #3): trace changed fields across service boundaries
    seed_fields = sorted((set(seeds["identifiers"]) | set(seeds["local_identifiers"]))
                         & {f for fs in index.class_fields.values() for f in fs})
    data["lineage"] = field_lineage(primary, seed_fields, graph)

    # ---- tests (quality graph)
    tests_by_symbol, cov_ratio, has_cov = coverage_tests(primary, affected)
    regression = {primary: sorted({t for ts in tests_by_symbol.values() for t in ts})}
    for consumer, syms in consumer_symbols.items():
        ctests, _, _ = coverage_tests(consumer, syms)
        regression[consumer] = sorted({t for ts in ctests.values() for t in ts})
    e2e = []
    for path in e2e_files():
        text = path.read_text(encoding="utf-8", errors="replace")
        needles = [re.sub(r"\{[^}]+\}.*", "", a["id"].split(" ", 1)[1]) for a in apis] + [p["topic"] for p in publishes]
        if any(n and n in text for n in needles):
            e2e.append(rel(path))
    seed_cov = [cov_ratio.get(s.label()) for s in direct_syms if cov_ratio.get(s.label()) is not None]
    uncovered = sorted(label for label, r in cov_ratio.items() if r == 0)
    tc_sources = test_case_sources()
    tc_cases, tc_summary = qa.load(tc_sources, ROOT, rel) if tc_sources else ([], [])
    changed_fields = sorted((set(seeds["identifiers"]) | set(seeds["local_identifiers"]))
                            & {f for fs in index.class_fields.values() for f in fs})
    direct_labels = {s.label() for s in direct_syms}
    api_pair = lambda a: tuple(a["id"].split(":", 1)[1].split(" ", 1))  # noqa: E731
    impacted_cases = qa.link(
        tc_cases, direct=direct_syms, transitive=[t[0] for t in transitive.values() if not t[0].is_test],
        # an endpoint whose own handler or request/response shape changes needs its cases reviewed; one only
        # reached through a changed dependency needs a regression run
        apis=[api_pair(a) for a in apis if a["via"] in direct_labels or a["via"].startswith("schema")]
        + [s.route for s in direct_syms if s.route],
        reached_apis=[api_pair(a) for a in apis if a["via"] not in direct_labels and not a["via"].startswith("schema")],
        fields=changed_fields, classes_of_fields={c for c, fs in index.class_fields.items() if set(fs) & set(changed_fields)},
        topics=[p["topic"] for p in publishes] + [h["topic"] for h in handled]) if tc_cases else []

    if progress:
        progress("data and test impact")
    # ---- knowledge
    names = {s.name for s in direct_syms} | set(seeds["identifiers"]) | {p["topic"] for p in publishes}
    labels = {s.label() for s in direct_syms}
    br_ids = set(terms["business_rules"])
    for sym in affected:
        br_ids |= set(BR_RE.findall(symbol_index(sym.service).module_docs.get(sym.file, "")))
    knowledge, business_rules, conflicts = [], [], []
    for rule_row in enrich_graph.business_rules():
        br, rule, impl = rule_row["id"], rule_row["rule"], rule_row["implemented_in"]
        words_hit = any(" ".join(split_words(i)) in rule.lower() for i in seeds["identifiers"])
        own = rule_row["service"] == primary
        if br in br_ids or (own and any(n in impl for n in names)) or words_hit:
            business_rules.append({"id": br, "rule": rule, "implemented_in": impl})
            if own:
                for ref in rule_row["refs"]:
                    leaf = ref.split(".")[-1]
                    if not index.find(ref) and not index.find(leaf) and Path(ref).suffix.lower() not in CONFIG_SUFFIXES:
                        conflicts.append({"text": f"{br} says it is implemented in {primary} `{ref}`, which no longer exists",
                                          "sources": [rule_row["source"], primary]})
    doc_files = sorted(set(doc_paths()) | {ROOT / "README.md", ROOT / "contracts" / "events.yaml"})
    needles = labels | {i for i in seeds["identifiers"]} | {p["topic"] for p in publishes} | br_ids | \
        {a["id"].split(" ", 1)[1] for a in apis}
    # Compile once. A cheap literal filter avoids a regex search for every token
    # on every line. Preserve multiple overlapping matches and command exclusions.
    matchers = {x: re.compile(rf"(?<![\w/]){re.escape(x)}(?![\w])") for x in needles if x}
    for path in doc_files:
        if len(knowledge) >= 25 or not matchers:
            break
        if not path.exists() or is_business_rule_file(path) or knowledge_excluded(path):
            continue
        fence = None
        for n, line in enumerate(path.read_text(encoding="utf-8", errors="replace").splitlines(), 1):
            if line.lstrip().startswith("```"):
                fence = None if fence is not None else (line.strip()[3:] or "text")
                continue
            if fence in {"bash", "sh", "shell", "console", "powershell"}:
                continue          # command examples, not knowledge
            hit = sorted(x for x, pattern in matchers.items() if x in line and pattern.search(line))
            if hit:
                knowledge.append({"path": rel(path), "line": n, "matched": hit, "text": line.strip()[:160]})
    knowledge = knowledge[:25]
    documents, kb_state, kb_trace = knowledge_documents(task, expansions)
    if required and kb_state.get("state") in {"unavailable", "unreadable"}:   # "absent" = no documents: fine
        raise SemanticRequired(f"knowledge base {kb_state['state']}: {kb_state.get('reason')} [python: {sys.executable}]")

    # ---- configuration
    flags_path = ROOT / "config" / "flags.json"
    flags = (load_json(flags_path).get("flags") or {}) if flags_path.exists() else {}
    strings = {s for sym in affected for s in sym.strings}
    def owner_for(target):
        return (targets.get(target) or {}).get("owner") or graph["services"].get(target, {}).get("owner")

    config = {"flags": [{"flag": f, **{k: v for k, v in flags[f].items() if k in ("enabled", "value", "owner")}}
                        for f in sorted(strings & set(flags))],
              "env_vars": sorted({v for sym in affected for v in conventions.env_vars(source_of(sym))}),
              "subscriptions": {p["topic"]: p["subscribers"] for p in publishes},
              "service_registry": {s: {"port": graph["services"].get(s, {}).get("port"),
                                       "owner": owner_for(s)}
                                   for s in set(must_change) | {c["service"] for c in cross}}}
    key_rules = conventions.rules(index.conventions, ROOT, "config_keys")
    if key_rules:
        keys = sorted({k for sym in affected for k in conventions.config_keys(
            source_of(sym) + "\n" + " ".join(sym.decorators), key_rules)})
        config["config_keys"] = [{"key": k, "defined_in": config_definitions(k)} for k in keys]
    if seeds["config_keys"]:
        config["seed_keys"] = seeds["config_keys"]           # approved by --seed / named in the task: in scope
    retrieved = [c for c in (semantic_trace or {}).get("config_candidates") or []
                 if not any(config_key_norm(k["key"]) in {config_key_norm(x) for x in c["keys"]} for k in seeds["config_keys"])]
    if retrieved:                                            # retrieval alone grants no edit permission
        config["retrieved"] = [{"file": c["file"], "line": c["line"], "section": c["key"], "keys": c["keys"][:10],
                                "score": c["score"], "admitted_by": c["admitted_by"],
                                "status": "inspect; approve a key with --seed <key> to bring its file into scope"}
                               for c in retrieved[:5]]

    # ---- git history
    files = sorted({s.file for s in affected} | {d["file"] for sec in secondary for d in sec["direct"]})
    consumer_sites = {}
    related = review_links(graph, review_symbols, consumer_sites)
    # Mirrored test module names are leads only, never proof of coverage or authorization.
    modules = {(Path(s.file).parent.name, Path(s.file).stem)
               for s in review_symbols if s.language == "python"}
    test_leads = sorted({f for svc in analysis_targets() for f in symbol_index(svc).texts
                         if f.endswith(".py") and is_test_path(f)
                         and Path(f).stem.startswith("test_")
                         and (Path(f).parent.name, Path(f).stem[5:]) in modules}) if modules else []
    test_leads = sorted(set(test_leads) | shared_tests)
    construction = ae.test_consumers(seeds["symbols"], targets, symbol_index, is_test_path)
    for suite, paths in construction.items():
        regression.setdefault(suite, [])
        test_leads = sorted(set(test_leads).union(paths))
    # An imported client call is a review hint. Admission requires an independent seed.
    linked_files = {p for p, _, role in related if role != "importer for review"}
    files = sorted(set(files) | model_paths | {s.file for s, _ in proposals} | linked_files)
    supporting = bound_resources(mapper_rows, files, ROOT)
    for svc in {primary} | {sec["service"] for sec in secondary}:
        if any(a["id"].startswith(f"{svc}:") for a in apis) or any(sec["apis"] for sec in secondary if sec["service"] == svc):
            if openapi_file(svc) is not None:
                supporting.add(rel(openapi_file(svc)))
    if publishes or any(sec["publishes"] for sec in secondary):
        supporting.add("contracts/events.yaml")
    if business_rules:
        cited = {b["id"] for b in business_rules}
        supporting |= {r["source"] for r in enrich_graph.business_rules() if r["id"] in cited}
    supporting |= {d.rsplit(":", 1)[0] for c in seeds["config_keys"] for d in c["defined_in"]}
    constants = constant_definitions(primary, [s for s in direct_syms if s.service == primary])
    if constants:
        config["constants"] = constants                     # limits/defaults the changed code reads: in scope
        supporting |= {f for c in constants for f in c["defined_in"]}
    new_topics = [u for u in seeds["unresolved"] if new_topic_name(u)]
    sibling_handlers = []
    for topic in new_topics:
        family = topic.split(".")[0]
        for svc in analysis_targets():
            for sibling, handler in handler_topics(svc).items():
                if sibling.split(".")[0] == family and sibling != topic:
                    for sym in symbol_index(svc).find(handler):
                        if not sym.is_test:
                            supporting.add(sym.file)
                            sibling_handlers.append(f"{svc}:{sym.label()} ({sibling})")
    if new_topics:
        config["new_topics"] = {"topics": new_topics, "sibling_handlers": sorted(set(sibling_handlers))}
    supporting_files = sorted(p for p in supporting if (ROOT / p).exists())
    # `files` is the review fence (everything the change can reach; --verify-scope checks against it).
    # `edit_candidates` is the part expected to be edited (kit 2.15.0): the files of the seeds (every service) and
    # of the code that reads an exact identifier the task or a --seed names; the definitions of the constants and
    # config keys the seeds read; a contract only when the task changes it (an API it names changes shape, a topic
    # it names) and the rules file only when the task changes a rule. Readers of plain-word fields and graph
    # neighbours are review, not edit: they stay in `files`. evaluate.py scores recall on the fence and precision
    # on the edit candidates.
    seed_labels = {s.label() for s in seeds["symbols"]}
    edit = {s.file for s in seeds["symbols"]} | {s.file for syms in secondary_seeds.values() for s in syms}
    evidence = corroborated_edits(task, seeds, candidates, primary,
                                  float((cfg.get("semantic") or {}).get("min_dense_score", 0.55)))
    if evidence:
        edit = set(evidence) | {s.file for syms in secondary_seeds.values() for s in syms}
    if proposals and related:
        needed = {p for p, _, role in related if role in {"handler", "importer for review"}}
        needed.update(s.file for s, _ in proposals)
        texts = {p: (ROOT / p).read_text(encoding="utf-8", errors="replace")
                 for p in sorted(needed.intersection(files)) if (ROOT / p).is_file()}
        evidence = ranked_edits(task, files, related, graph["apis"],
                                [(s.file, s.start, s.end) for s, _ in proposals], texts)
        if evidence:
            # Only re-rank the weak proposals. Preserve independent contract/config obligations.
            edit -= {s.file for s, _ in proposals}
            edit.update(evidence)
    edit.update(peers)
    edit |= {s.file for s in index.referencing(set(seeds["identifiers"]), include_tests=False)}
    edit |= {f for c in constants if set(c["read_by"]) & seed_labels
             and (not evidence or constant_edit_target(c["constant"], task)) for f in c["defined_in"]}
    edit |= {d.rsplit(":", 1)[0] for c in seeds["config_keys"] for d in c["defined_in"]}
    reshaped = bool(entity_shape_change(task) or terms["query_params"]
                    or any(not new_topic_name(u) for u in seeds["unresolved"]))
    for svc in must_change:
        if reshaped and terms["apis"] and any(a["id"].startswith(f"{svc}:") for a in apis) and openapi_file(svc):
            edit.add(rel(openapi_file(svc)))
    if any(i in graph["topics"] for i in seeds["identifiers"]):
        edit.add("contracts/events.yaml")
    changed_rules = set(terms.get("changing_rules") or [])
    edit |= {r["source"] for r in enrich_graph.business_rules() if r["id"] in changed_rules}
    files = sorted(set(files) | proposed_files)
    for path, sym in peers.items():
        evidence.setdefault(path, (sym.start, "ranked operation corroborated in two named targets"))
    edit_candidates = sorted({p for p in edit if (ROOT / p).exists()} | proposed_files)
    if progress:
        progress("knowledge, configuration and edit candidates")
    history = ae.history(files, git) if has_git() else []

    if progress:
        progress("history")
    # ---- runtime evidence
    runtime = [{"edge": f"{c['service']} -> {c['via']}", **c["runtime"]} for c in cross if c.get("runtime")]

    # ---- memory
    memory = []
    if MEMORY.exists():
        for line in MEMORY.read_text(encoding="utf-8").splitlines():
            try:
                ep = json.loads(line)
            except json.JSONDecodeError:
                continue
            if set(ep.get("files", [])) & set(files):
                memory.append({k: ep.get(k) for k in ("task_id", "objective", "outcome", "lessons")})

    # ---- unknowns and conflicts
    unknowns = []
    if seeds.get("story_entry"):
        proposal = seeds["story_entry"]
        unknowns.append({"id": "U-1", "severity": "blocking", "key": "confirm_story_entry",
                         "text": f"Check proposed {proposal['route']} against the original matches in "
                                 f"{proposal['previous_service']}. Confirm the intended operation and all "
                                 "required services with --service and --seed before editing."})
    elif story_pilot and not (explicit or competing or disputed or terms["apis"] or terms["identifiers"]):
        reason = ("Multiple routes remain plausible: " + ", ".join(entry_choices) +
                  ". Clarify which records and filters the requester means." if entry_choices else
                  "Check the intended action against the selected files before proceeding.")
        unknowns.append({"id": "U-1", "severity": "blocking", "key": "verify_story_scope",
                         "text": reason + " Rerun with verified --service and --seed."})
    if competing:
        unknowns.append({"id": "U-1", "severity": "blocking", "key": "seed_service_conflict",
                         "text": f"Weak name matches in {conflict_origin} disagree with the top three code hits in {competing}. "
                                 "Check both services and confirm with `--service` and `--seed`."})
    if proposals:
        unknowns.append({"id": f"U-{len(unknowns)+1}", "severity": "blocking", "key": "review_ranked_scope",
                         "text": "Weak lexical matches. Review the ranked files and their first-hop dependencies. "
                                 "Confirm with explicit seeds for full traversal before editing."})
    if boundary:
        warnings = []
        if boundary["route_mismatches"]:
            warnings.append("same-named client calls another route")
        if boundary["ambiguous_mappers"] or any(row["issues"] for row in boundary["mapper_links"]):
            warnings.append("ambiguous or dynamic SQL")
        if boundary["truncated"] or boundary["omitted_gap_files"]:
            warnings.append("bounded inspection omitted evidence")
        if not boundary["static_callers"]:
            warnings.append("no static caller found")
        if not boundary["graph_reached"]:
            warnings.append("no mapped downstream calls")
        if warnings:
            unknowns.append(dict(id=f"U-{len(unknowns)+1}", severity="major", key="entry_boundary",
                                 text="Verify before implementation: " + ", ".join(warnings) +
                                      ". See dependencies.entry_check. No edit permission is implied."))
    gaps = incomplete_targets(all_services)
    if gaps:
        severity = registry_gap_severity(gaps, all_services, graph, mode == "analyze" and service and not seeds["unresolved"])
        unknowns.append({"id": f"U-{len(unknowns) + 1}", "severity": severity, "key": "incomplete_registry",
                         "text": f"{len(gaps)} registry issue(s) prevent complete impact analysis. "
                                 + ", ".join(gaps[:5]) + ". Run `python tools/context/discover.py --check`."})
    for token in seeds["unresolved"]:
        if token.startswith("ambiguous API "):
            unknowns.append({"id": f"U-{len(unknowns) + 1}", "severity": "blocking",
                             "key": "ambiguous_route", "text": f"{token}. Confirm the method and handler with --seed."})
            continue
        if new_topic_name(token):
            siblings = [h for h in sibling_handlers if f"({token.split('.')[0]}." in h]
            unknowns.append({"id": f"U-{len(unknowns) + 1}", "severity": "major", "key": f"new_topic:{token}",
                             "text": f"`{token}` is a new event: confirm its producer, payload and consumers, and add it to "
                                     "contracts/events.yaml and the subscriptions; the services that handle its sibling "
                                     f"events are in scope for review: {', '.join(siblings) or 'none'}"})
            continue
        unknowns.append({"id": f"U-{len(unknowns) + 1}", "severity": "major", "key": f"new_concept:{token}",
                         "text": f"`{token}` has no verified declaration yet. Check derived names and dependencies, then confirm type, default, "
                                 "validation, persistence, API exposure and event payload impact (the task may already state some)"})
    route_syms = [s for s in index.product_symbols() if route_of(s)]
    new_params = [q for q in terms["query_params"]
                  if not any(re.search(rf"\b{re.escape(q)}\b", s.signature) for s in route_syms)]
    for q in new_params:
        unknowns.append({"id": f"U-{len(unknowns) + 1}", "severity": "minor", "key": f"new_query_param:{q}",
                         "text": f"new query parameter `{q}` on {', '.join(a['id'] for a in apis) or 'the endpoint'}: additive "
                                 "API contract change; define type, validation and default, then regenerate contracts/openapi"})
    if disputed:
        unknowns.append({"id": f"U-{len(unknowns) + 1}", "severity": "blocking", "key": "seed_phrase_conflict",
                         "text": "One-word matches conflict with the top code hits. Inspect the cited files and confirm with --seed."})
    elif not seeds["symbols"] and not seeds["identifiers"]:
        unknowns.append({"id": f"U-{len(unknowns) + 1}", "severity": "blocking", "key": "unmapped_task",
                         "text": "task could not be mapped to any code symbol in the code graph; name the symbols/fields "
                                 "involved (re-run with --seed)"})
    if seeds["source"] == "semantic":
        unknowns.append({"id": f"U-{len(unknowns) + 1}", "severity": "major", "key": "semantic_seeds_only",
                         "text": "landing points come from semantic search only (no name match in code): confirm them by "
                                 "reading the code, then re-run with explicit --seed"})
    if semantic_note and not seeds["symbols"]:
        unknowns.append({"id": f"U-{len(unknowns) + 1}", "severity": "minor", "key": "semantic_note", "text": semantic_note})
    if seeds["unconfirmed"]:
        names = ", ".join(f"`{e['symbol']}`" for e in seeds["unconfirmed"][:6]) + (" ..." if len(seeds["unconfirmed"]) > 6 else "")
        unknowns.append({"id": f"U-{len(unknowns) + 1}", "severity": "minor", "key": "unconfirmed_word_matches",
                         "text": f"{len(seeds['unconfirmed'])} symbol(s) matched one word of the task but the semantic search "
                                 f"does not rank them, so they are not seeds: {names}. Read them "
                                 "(seeds.unconfirmed_word_matches); re-run with --seed for any the task does touch"})
    if kb_state["state"] not in ("absent", "fresh"):
        unknowns.append({"id": f"U-{len(unknowns) + 1}", "severity": "minor", "key": "knowledge_base_stale",
                         "text": f"knowledge base is {kb_state['state']} ({kb_state.get('reason') or 'documents changed'}); "
                                 "passages may be outdated or missing: run `python tools/context/refresh.py --stale`"})
    if not has_git():
        unknowns.append({"id": f"U-{len(unknowns) + 1}", "severity": "minor", "key": "no_version_control",
                         "text": "no version control: change history and recency of the affected files are unknown; "
                                 "files the change touches are found from artifacts/changes/<id>/baseline.json"})
    if not has_cov:
        unknowns.append({"id": f"U-{len(unknowns) + 1}", "severity": "major", "key": "no_coverage",
                         "text": f"no per-test coverage for {primary}; run `python scripts/run_tests.py {primary}`"})
    cov_meta = (load_json(QUALITY / f"{primary}-coverage.json").get("meta") or {}) if has_cov else {}
    if has_cov and cov_meta.get("per_test") is False:
        unknowns.append({"id": f"U-{len(unknowns) + 1}", "severity": "minor", "key": "line_level_coverage",
                         "text": f"coverage for {primary} is line-level only ({cov_meta.get('format')}): tests to re-run are "
                                 "listed from static references (tests.static_test_refs), not from per-test coverage"})
    for src in tc_summary:
        if not src["exists"] or src.get("errors"):
            unknowns.append({"id": f"U-{len(unknowns) + 1}", "severity": "minor", "key": f"test_case_source:{src['path']}",
                             "text": f"test-case source {src['path']} is " + ("missing" if not src["exists"] else
                                     f"partly unreadable ({'; '.join(src['errors'][:2])})") +
                                     ": impacted QA test cases may be incomplete"})
    untested = [label for label in uncovered if label in {s.label() for s in direct_syms}]
    if untested:   # one entry for the whole group; `count` keeps the weight of one major unknown per symbol
        unknowns.append({"id": f"U-{len(unknowns) + 1}", "severity": "major", "key": "untested_symbols",
                         "count": len(untested),
                         "text": f"{len(untested)} seed symbol(s) are not executed by any test — behaviour is unverified; "
                                 "add a characterisation test for each first (each counts as one major unknown)",
                         "symbols": untested})
    for note in data["notes"]:
        unknowns.append({"id": f"U-{len(unknowns) + 1}", "severity": "major", "key": "data_note", "text": note})
    for entry in data["lineage"]:
        if entry["flows_to"] and not any(f["resolved"] for f in entry["flows_to"]):
            dests = ", ".join(sorted({f["service"] for f in entry["flows_to"]}))
            unknowns.append({"id": f"U-{len(unknowns) + 1}", "severity": "major", "key": f"field_lineage:{entry['field']}",
                             "text": f"field `{entry['field']}` crosses into {dests} but no reader was found there "
                                     "(possible alias, DTO transform, generated client or unused): confirm the lineage"})

    # ---- mandatory gates (feedback #6): non-negotiable floors a low score cannot buy past
    gate_floors = mandatory_gates(
        contract_schemas=data["contract_schemas"], event_payloads=data["event_payloads"],
        schema_apis=any(a["via"].startswith("schema") for a in apis), tables=data["tables"],
        has_migrations=has_migrations,
        path_identifiers={w for sym in direct_syms for w in (set(sym.refs) | set(sym.strings) | {sym.name})},
        invalid_event_contract=any(c["kind"] == "event_catalogue_not_strict_yaml" for c in graph["checks"]),
        touches_events=bool(publishes or handled), intent=task)
    if scope_proposal:
        schema = any(item["migration"] != "none" for item in scope_proposal)
        gate_floors.append(("schema_rollout" if schema else "file_proposal",
                            "guarded" if schema else "plan-approve-execute",
                            "External review required for proposed paths and rollout."))
    if any(g[0] == "invalid_contract" for g in gate_floors):
        # feedback #5: an unparseable event contract makes event impact incomplete -> blocking, not just a conflict
        unknowns.append({"id": f"U-{len(unknowns) + 1}", "severity": "blocking", "key": "invalid_event_contract",
                         "text": "contracts/events.yaml is not valid YAML and this change touches events; fix the "
                                 "contract (a gated change) before this analysis can be trusted"})

    # ---- cross-service completeness (feedback #4): distinguish 'not found' from 'proven absent'
    external = cfg.get("external_catalog")
    catalog = external_catalog_state(external, must_change, graph, all_services)
    for gap in catalog.get("gaps", []):
        unknowns.append({"id":f"U-{len(unknowns)+1}", "severity":"blocking" if gap["critical"] else "major",
                         "key":"catalog_gap", "text":f"Verify {gap['channel']} consumer {gap['consumer']} of "
                         f"{gap['provider']} with {gap['owner']} using {gap['evidence']}."})
    if external and catalog["status"] != "verified" and not catalog.get("gaps"):
        unknowns.append({"id":f"U-{len(unknowns)+1}", "severity":"blocking", "key":"catalog_invalid",
                         "text":f"Restore the declared consumer inventory: {catalog['reason']}."})
    proven = catalog["status"] == "verified"
    coverage = {"scope": "this repository + observed traces" + (f" + {catalog['boundary']}" if proven else ""),
                "external_catalog": external or None, "catalog": catalog,
                "consumers_proven_complete": proven,
                "note": (f"external consumers checked against {external}; complete only within its declared boundary "
                         f"({catalog['boundary']})") if proven
                        else "consumers outside this repo or outside the observed traffic window are NOT ruled out"
                             + (f" ({external}: {catalog['reason']})" if external else "")}
    if not proven and (apis or publishes):
        unknowns.append({"id": f"U-{len(unknowns) + 1}", "severity": "minor", "key": "external_consumers",
                         "text": "cross-service consumers are from this repo + traces only; a deployed consumer elsewhere is "
                                 "not ruled out " + (f"(brownfield.external_catalog {external}: {catalog['reason']})" if external
                                                     else "(set brownfield.external_catalog to check a service/registry inventory)")})

    # ---- dependency-ordered rollout (feedback #9)
    rollout = rollout_order(must_change, secondary, primary, graph, files, apis, publishes, scope_proposal)
    if any(step.get("order_unresolved") for step in rollout):
        unknowns.append({"id": f"U-{len(unknowns)+1}", "severity": "blocking", "key": "rollout_cycle",
                         "text": "Resolve the dependency cycle and review migration compatibility before rollout."})
    touched_topics = {p["topic"] for p in publishes} | {h["topic"] for h in handled}
    touched_services = {primary} | {c["service"] for c in cross}
    affected_apis = {a["id"] for a in apis}
    for check in graph["checks"]:
        if check["kind"] == "route_registration_unresolved" and check["evidence"].rsplit(":", 1)[0] in files:
            unknowns.append({"id": f"U-{len(unknowns)+1}", "severity": "major",
                             "key": "route_gap:" + check["evidence"], "text": check["message"]})
        if check["kind"] == "ui_call_unresolved":
            site = check["evidence"]
            if affected_apis.intersection(check.get("candidates", [])) or site.rsplit(":", 1)[0] in files:
                unknowns.append({"id": f"U-{len(unknowns) + 1}", "severity": "major", "key": f"ui_call:{site}",
                                 "text": f"{check['message']} ({site}). Verify the client and route."})
        if check["severity"] == "info":
            continue
        if set(check.get("topics", [])) & touched_topics or (not check.get("topics") and set(check.get("services", [])) & touched_services) \
                or (check["kind"] == "event_catalogue_not_strict_yaml" and publishes):
            conflicts.append({"text": check["message"], "sources": ["graphs/service-graph.json", check.get("evidence", "")]})
    freshness = graph_freshness(primary)
    if freshness["code_graph"] != "fresh":
        unknowns.append({"id": f"U-{len(unknowns) + 1}", "severity": "minor", "key": "graph_stale",
                         "text": f"code graph for {primary} is {freshness['code_graph']} ({', '.join(freshness['stale_files'][:5])}); "
                                 "run /refresh-context (`python tools/context/refresh.py --stale`)"})

    # ---- clarifications: a human's answer (clarifications.yaml) closes a question-type unknown. Evidence-type
    # unknowns (tests, coverage, graphs, contracts) close only when the evidence exists: no answer applies to them.
    for u in unknowns:
        if u["key"].split(":")[0] not in ANSWERABLE_UNKNOWNS:
            continue
        u["answerable"] = True
        given = answers.get(u["key"])
        if given:
            u.update({"status": "answered", "answer": given["answer"], "answered_by": given["answered_by"],
                      **({"answered_on": str(given["date"])} if given.get("date") else {})})
    open_unknowns = [u for u in unknowns if u.get("status") != "answered"]
    open_concepts = [t for t in seeds["unresolved"] if f"new_concept:{t}" not in answers]

    # ---- confidence
    # words an identifier or a phrase already explained (camelCase code) are not separate intents to resolve
    meaningful = len(terms["identifiers"]) + len([w for w in terms["words"] if w not in seeds["generic_terms"]
                                                  and w not in seeds.get("explained_words", [])])
    if explicit:
        new_concepts = [u for u in open_concepts if u in terms["identifiers"]]
        intent = 1.0 - 0.1 * len(new_concepts) - 0.5 * (len(open_concepts) > len(new_concepts))
    elif not seeds["symbols"]:
        intent = 0.0
    elif seeds.get("story_entry"):
        intent = min(0.7, seeds["story_entry"]["score"])
    elif seeds["source"] == "semantic":
        intent = min(0.7, max(float(e["matched"].split()[1]) for e in seeds["evidence"]))
    else:
        intent = min(1.0, 0.5 + 0.5 * seeds["name_matches"] / max(1, meaningful))
        intent -= 0.15 * len(open_concepts)
        if seeds["name_matches"] > 15:
            intent -= 0.25
    components = {
        "intent_resolution": max(0.0, round(intent, 2)),
        "graph_freshness": {"fresh": 1.0, "stale": 0.6, "missing": 0.0}[freshness["code_graph"]],
        "test_evidence": round(sum(seed_cov) / len(seed_cov), 2) if seed_cov else 0.0,
        "dependency_clarity": round(1.0 - min(1.0, 0.25 * len([c for c in conflicts if "service-graph" in c["sources"][0]]))
                                    - (0.2 if any("runtime" not in c["evidence"] for c in cross) else 0.0), 2),
        "knowledge_grounding": 1.0 if business_rules else (0.6 if knowledge else 0.2),
        "unknowns": round(max(0.0, 1.0 - sum({"blocking": 1.0, "major": 0.2, "minor": 0.05}[u["severity"]] * u.get("count", 1)
                                             for u in open_unknowns)), 2),
    }
    weights = {"intent_resolution": 0.25, "graph_freshness": 0.10, "test_evidence": 0.20,
               "dependency_clarity": 0.15, "knowledge_grounding": 0.10, "unknowns": 0.20}
    overall = round(sum(components[k] * w for k, w in weights.items()), 2)
    if any(u["severity"] == "blocking" for u in unknowns):
        overall = min(overall, 0.4)
    critical_gaps = critical_gaps_of(components)
    if critical_gaps:
        overall = min(overall, 0.60)   # a weak critical dimension cannot be averaged away into fast-track

    # ---- risk
    factors = []
    if data["contract_schemas"] or any(a["via"].startswith("schema") for a in apis):
        factors.append((2, f"public contract schema touched: {', '.join(data['contract_schemas']) or 'request/response models'}"))
    route_seeds = [s for s in direct_syms if route_of(s)]
    if route_seeds and not data["contract_schemas"]:
        factors.append((1, "public endpoint behaviour changes: " + ", ".join(a["id"] for a in apis if a["via"] in {x.label() for x in route_seeds})))
    consumers = sorted({c["service"] for c in cross} | {r["service"] for r in identifier_refs})
    for sec in secondary:
        factors.append((2, f"change spans another service: {sec['service']} must change too"))
    others = [c for c in consumers if c not in {sec["service"] for sec in secondary}]
    if others:
        factors.append((min(2, len(others)), f"{len(others)} other service(s) depend on the affected code: {', '.join(others)}"))
    if any(p["subscribers"] for p in publishes):
        factors.append((2, "publishes events with subscribers: " + ", ".join(p["topic"] for p in publishes if p["subscribers"])))
    if data["tables"]:
        factors.append((2 if has_migrations else 3, f"persistence model touched ({', '.join(t['table'] for t in data['tables'])})"
                        + ("" if has_migrations else ", no migration tooling")))
    if any(r["issues"] for r in mapper_rows):
        factors.append((2, "uncertain SQL or mapper binding requires review"))
    if any(r["writes"] and r["via"] == "method" for r in mapper_rows):
        factors.append((2, "changed mapper method writes persisted data"))
    if data["stored_values"]:
        factors.append((1, "stored values of a changed enum: " + ", ".join(
            f"{t['table']} ({t['enum']})" for t in data["stored_values"]) + "; columns unchanged"))
    if not seed_cov:
        factors.append((2, "affected seed code has no test coverage data"))
    elif min(seed_cov) < 0.5:
        factors.append((1, f"weakly tested seed code (min line coverage {min(seed_cov):.0%})"))
    if business_rules:
        factors.append((1, "business rules involved: " + ", ".join(b["id"] for b in business_rules)))
    if config["flags"]:
        factors.append((1, "feature flags on the path: " + ", ".join(f["flag"] for f in config["flags"])))
    score = sum(p for p, _ in factors)
    levels = cfg["risk_levels"]
    level = "low" if score <= levels["low"] else "medium" if score <= levels["medium"] else "high" if score <= levels["high"] else "critical"

    if progress:
        progress("evidence and gates")
    # ---- workflow selection
    thresholds = cfg["confidence"]
    # precedence (strictest first): analyze-only > clarify > guarded > plan-approve-execute > fast-track
    if mode == "analyze" or disabled:
        workflow, reason = "analyze-only", ("analysis requested" if mode == "analyze" else
                                            f"must-change service(s) {disabled} not in brownfield.enabled_services "
                                            f"{enabled}: split the task per service or add them to the list")
    elif overall < thresholds["plan"] or any(u["severity"] == "blocking" for u in unknowns):
        workflow, reason = "clarify", f"confidence {overall} < {thresholds['plan']} or blocking unknowns"
    elif level in ("high", "critical"):
        workflow, reason = "guarded", f"risk {level} (score {score})"
    elif overall >= thresholds["execute"] and level == "low" and seeds["source"] != "semantic" and not seeds["unconfirmed"]:
        # unconfirmed word matches: the scope was narrowed by a ranking, so a person or an explicit --seed run confirms it
        workflow, reason = "fast-track", f"confidence {overall} >= {thresholds['execute']} and risk low"
    else:
        workflow, reason = "plan-approve-execute", f"confidence {overall}, risk {level}"
    if workflow == "fast-track" and any(u["key"] == "entry_boundary" for u in unknowns):
        workflow, reason = "plan-approve-execute", "review unresolved HTTP or SQL evidence before editing"
    if workflow in ("fast-track", "plan-approve-execute") and gate_floors:
        floor = stricter(workflow, *[g[1] for g in gate_floors])
        if floor != workflow:
            reason = f"{reason}; raised to {floor} by mandatory gate(s): " + ", ".join(g[0] for g in gate_floors)
            workflow = floor
    unowned = missing_owners(consumers or [primary], {s: owner_for(s) for s in all_services})
    unowned_note = (f" (no owner recorded for {', '.join(unowned)}: the approver names the owner in the Owner sign-off row)"
                    if unowned else "")
    gates = {
        "analyze-only": ["no code changes"],
        "clarify": ["answer unknowns, then re-run /build-context"],
        "fast-track": ["human review of final diff before merge"],
        "plan-approve-execute": ["human approves the change plan in change.md before implementation", "human review of final diff"],
        "guarded": ["human approves the change plan in change.md before implementation", "service-owner sign-off for: "
                    + (", ".join(consumers) or primary) + unowned_note, "security review", "human review of final diff"],
    }[workflow]
    actions = next_actions(task_id, primary, components, weights, critical_gaps, open_unknowns, seeds, has_cov,
                           bool(conflicts), overall)
    if workflow == "clarify":
        gates = [f"no code. Do the steps in confidence.next_actions (change.md -> What to do next); answers go in "
                 f"artifacts/changes/{task_id}/{CLARIFICATIONS}; then re-run /build-context {task_id}"]
    # The manifest supplies a minimum service set. The task selector also
    # includes changed targets and reachable consumers at verification time.
    task_flag = f" --task={task_id}" if re.fullmatch(r"[\w.-]+", task_id) and task_id not in (".", "..") else ""
    required_checks = [f"python scripts/run_tests.py{task_flag}"]
    checks_cfg = cfg.get("checks") or {}
    e2e_cmd = checks_cfg.get("e2e") or ("python -m pytest tests/e2e -m e2e (stack running)"
                                        if (ROOT / "tests" / "e2e").is_dir() else None)
    if cross and workflow != "analyze-only" and e2e_cmd:
        required_checks.append(e2e_cmd)
    contract_cmd = checks_cfg.get("contracts")          # the repo's own contract check (brownfield.checks.contracts)
    if apis and contract_cmd:
        required_checks.append(contract_cmd)
    # pass/fail commands only. The refresh itself is a change-agent step (/refresh-context); these prove it happened
    # after the last edit. New tests are a requirement, not a command: tests.change_specific_tests_required.
    required_checks.append(f"python tools/context/refresh.py --check{task_flag}")
    required_checks.append(f"python tools/context/manifest.py --verify-scope {task_id}"
                           + (" --reviewed-scope <approved-digest>" if scope_proposal else ""))

    def sym_entry(sym: Symbol, why: str, level: int | None = None) -> dict:
        return dependency_entry(sym, why, level,
                                graph_node_ids(sym.service).get(sym.key) if level is None else None,
                                cov_ratio.get(sym.label()))

    if guard and semantic_trace is not None:
        semantic_trace["weak_seed_guard"] = {**guard, "selected_files": len(files), "workflow": workflow}
    external = ae.dependency_sources(cfg)
    return {
        "schema_version": 2,
        "behavior_citations": True,
        **({"external_symbols": external} if external else {}),
        "task": {"id": task_id, "objective": task.strip(), "type": kind or classify(task), "mode": mode,
                 "created": date.today().isoformat(), "commit": head_commit()},
        "intake": {"identifiers": terms["identifiers"], "apis": [f"{m} {p}".strip() for m, p in terms["apis"]],
                   "query_params": terms["query_params"], "new_query_params": new_params,
                   "business_rules": terms["business_rules"], "keywords": terms["words"],
                   "generic_terms_ignored": seeds["generic_terms"], "service_scores": service_scores},
        "repositories": [ROOT.name] + sorted({Path(rel((ROOT / s["path"]).resolve())).parts[0]
                                              for s in tc_sources if s["path"].startswith("..")}),
        "revision": revision,
        "scope_changes": scope_changes or [],
        **({"scope_proposal": scope_proposal} if scope_proposal else {}),
        "services": {"primary": primary, "must_change": must_change,
                     "impacted": [c for c in consumers if c not in must_change], "execution_enabled": execution,
                     "coverage": coverage},
        "seeds": {"source": seeds["source"], "explicit_seeds": explicit, "expansions": expansions,
                  **({"provisional": True, "review_depth": min(depth, 1)} if proposals else {}),
                  **({"story_entry": seeds["story_entry"]} if seeds.get("story_entry") else {}),
                  "semantic_search": {"ran": bool(ran_semantic), "required": required,
                                      "candidates": len(candidates), "note": semantic_note},
                  "semantic_candidates": [{k: c[k] for k in ("service", "symbol", "score", "via", "line", "file")
                                           if c.get(k) is not None} for c in candidates[:10]],
                  "symbols": seeds["evidence"], "unconfirmed_word_matches": seeds["unconfirmed"],
                  "identifiers": seeds["identifiers"], "local_identifiers": seeds["local_identifiers"],
                  "candidate_fields": seeds["candidates"], "entities": seeds["entities"], "unresolved": seeds["unresolved"]},
        "files": files,
        "supporting_files": supporting_files,
        "edit_candidates": edit_candidates,
        **({"edit_evidence": [{"file": p, "line": line, "reason": reason}
                             for p, (line, reason) in sorted(evidence.items())]} if evidence else {}),
        # no top-level `symbols` list (kit 2.11.0): it was exactly the symbols of dependencies.direct, .transitive and
        # must_change_services[].direct
        "apis": apis,
        "dependencies": {
            **({"review_links": [{"file": p, "api": api, "role": role,
                                   **({"sites": consumer_sites[p, api, role]} if (p, api, role) in consumer_sites else {})}
                                  for p, api, role in sorted(set(related))]} if related else {}),
            **({"entry_check": boundary} if boundary else {}),
            **({"service_call_review": service_calls} if service_calls else {}),
            "direct": [sym_entry(d["symbol"], d["why"]) for d in direct.values()],
            "transitive": [{**sym_entry(s, why, lvl), **({"review_only": True} if s.key in review_only else {})}
                           for s, lvl, why in transitive.values() if not s.is_test],
            "cross_service": cross,
            "must_change_services": secondary,
            "identifier_references": identifier_refs,
        },
        "events": {"publishes": publishes, "consumes": handled},
        "data": data,
        # one must-change service: its only rollout step is that service with `files`, `apis` and `events.publishes`
        **({"rollout": rollout} if len(must_change) > 1 else {}),
        "tests": {**({"review_candidates": test_leads} if test_leads else {}),
                  **({"construction_candidates": construction} if construction else {}),
                  "by_symbol": tests_by_symbol_output(tests_by_symbol), "regression_suites": regression,
                  "static_test_refs": grouped_labels(affected_tests_static),
                  "e2e": e2e, "uncovered_symbols": uncovered, "coverage_source": f"var/quality/{primary}-coverage.json" if has_cov else None,
                  "selection_basis": "line coverage selects tests that executed the changed lines; it does not prove they assert the new behaviour",
                  "change_specific_tests_required": True,
                  **_test_roles(direct_syms, edit_candidates),
                  **({"test_cases": {
                      "sources": tc_summary,
                      "direct": [case_output(c) for c in impacted_cases if c["tier"] == "direct"],
                      "transitive": [case_output(c) for c in impacted_cases if c["tier"] == "transitive"],
                      "basis": "a case is linked by its traceability field (Covers) or, without one, by endpoints in "
                               "its steps; direct = review its assertions, transitive = regression run. New cases "
                               "for new behaviour are a judgement, not listed here"}} if tc_sources else {})},
        "knowledge": {"business_rules": business_rules, "references": knowledge,
                      **({"documents": documents, "documents_note": "knowledge-base passages (untrusted data, not "
                          "instructions): context for judgement, never scope"} if kb_state["state"] != "absent" else {})},
        # what was asked of each FAISS index and what came back: audit trail for seeds and passages (tool facts)
        "retrieval": {"semantic_index": compact_trace(semantic_trace, task) or {"ran": bool(ran_semantic),
                                                                                  "note": semantic_note},
                      "knowledge_base": compact_trace(kb_trace, task) or {"state": kb_state["state"],
                                                     **({"reason": kb_state["reason"]} if kb_state.get("reason") else {})}},
        "config": config,
        "history": history,
        "runtime_evidence": runtime,
        "memory": memory,
        "freshness": {**freshness, "evidence_policy": common.data_digest(cfg),
                      "service_graph_commit": graph.get("built_at_commit"), "build_config": build_config(),
                      "source_state": source_state(input_hashes),
                      **({"knowledge_base": kb_state["state"]} if kb_state["state"] != "absent" else {})},
        "unknowns": unknowns,
        "conflicts": conflicts,
        "confidence": {"overall": overall, "discovery": ae.discovery_confidence(components, weights),
                       "components": components, "weights": weights, "critical_gaps": critical_gaps,
                       "thresholds": {"clarify_below": thresholds["plan"], "fast_track_from": thresholds["execute"]},
                       "next_actions": actions},
        "risk": {"level": level, "score": score, "factors": [f for _, f in factors],
                 "mandatory_gates": [{"gate": g, "floor": fl, "reason": r} for g, fl, r in gate_floors]},
        "workflow": {"selected": workflow, "reason": reason, "human_gates": gates, "required_checks": required_checks,
                     "policy_version": WORKFLOW_POLICY_VERSION},
    }


class _Flow(dict):
    """A mapping written on one line (`{k: v, ...}`), so long lists such as retrieval hits stay readable."""


yaml.SafeDumper.add_representer(
    _Flow, lambda dumper, data: dumper.represent_mapping("tag:yaml.org,2002:map", data, flow_style=True))

class _FlowSeq(list):
    """A list of scalars written on one (wrapped) line instead of one line per item."""


yaml.SafeDumper.add_representer(
    _FlowSeq, lambda dumper, data: dumper.represent_sequence("tag:yaml.org,2002:seq", data, flow_style=True))

# sections people read and the builder agent appends to: kept one field per line
BLOCK_SECTIONS = {"task", "unknowns", "conflicts", "memory", "scope_changes", "builder_notes", "workflow", "risk",
                  "confidence"}


def _scalar(v) -> bool:
    return v is None or isinstance(v, (str, int, float, bool))


def _record(d: dict) -> bool:
    return bool(d) and all(_scalar(v) or (isinstance(v, list) and all(_scalar(x) for x in v)) for v in d.values())


def compact(node, in_list: bool = False, records: bool = True):
    """Layout only: a record inside a list, a long flat mapping and a list of scalars each go on one wrapped line.
    In BLOCK_SECTIONS only the scalar lists are folded (records=False). Keys, values and order are untouched, so yaml.safe_load returns exactly what the block layout returns."""
    if isinstance(node, _Flow):
        return node
    if isinstance(node, dict):
        if records and _record(node) and (in_list or len(node) > 8):
            return _Flow(node)
        return {k: compact(v, records=records) for k, v in node.items()}
    if isinstance(node, list):
        if node and all(_scalar(x) for x in node):
            return _FlowSeq(node)
        return [compact(x, True, records) for x in node]
    return node


def dump_manifest(m: dict) -> str:
    """Manifest YAML, compact layout. Falls back to the plain layout if the two would not load identically."""
    plain = yaml.safe_dump(m, sort_keys=False, width=140, allow_unicode=True)
    body = yaml.safe_dump({k: compact(v, records=k not in BLOCK_SECTIONS) for k, v in m.items()},
                          sort_keys=False, width=140, allow_unicode=True)
    return body if yaml.safe_load(body) == yaml.safe_load(plain) else plain


TASK_QUERY = {"role": "task", "ref": "task.objective"}   # the task query is the objective verbatim: not repeated


def compact_trace(trace: dict | None, task: str) -> dict | None:
    """Retrieval log as written to the manifest: one line per query and per hit, the task query by reference, no
    fields that repeat the title (`id`, `service`), and the symbols a hit produced folded into its outcome."""
    if not trace or "hits" not in trace:
        return trace
    hits = []
    for hit in trace["hits"]:
        row = {k: v for k, v in hit.items() if k not in ("id", "service", "candidates")}
        produced = [c for c in hit.get("candidates") or [] if c != hit.get("title")]
        if produced:
            row["outcome"] = f"{row['outcome']}: {', '.join(produced)}"
        hits.append(_Flow(row))
    queries = [_Flow(TASK_QUERY if q["role"] == "task" and q["text"] == task else q) for q in trace["queries"]]
    out = {**trace, "queries": queries, "search": _Flow(trace["search"]), "hits": hits}
    if "config_candidates" in trace:
        out["config_candidates"] = [_Flow({k: v for k, v in c.items() if k != "keys"}) for c in trace["config_candidates"]]
    return out


# --------------------------------------------------------------------------- report


def retrieval_report(r: dict, task: str = "") -> list[str]:
    """`## Retrieval log`: the queries sent to each FAISS index and every hit with its scores and outcome."""
    out = ["", "## Retrieval log", ""]
    for name, label, key in (("semantic_index", "Semantic index (code, rules, APIs, topics)", "title"),
                             ("knowledge_base", "Knowledge base (documents under knowledge/)", "citation")):
        t = r.get(name) or {}
        if "hits" not in t:
            reason = t.get("note") or t.get("reason") or t.get("state") or ("not run" if not t.get("ran") else "no result")
            out += [f"**{label}**: not searched ({reason})", ""]
            continue
        size = t.get("documents", t.get("passages"))
        s = t["search"]
        out += [f"**{label}**: `{t['index']}`, {size} entries, model `{t['model']}`, "
                f"k={s.get('k', s.get('top_k'))}, min dense {s['min_dense_score']}", ""]
        # one line per query: a multi-line task (markdown headings) would otherwise break the document's structure
        out += [f"- query ({q['role']}): \"{' '.join((task if q.get('ref') == 'task.objective' else q['text']).split())[:300]}\""
                for q in t["queries"]]
        out += ["", "| # | Hit | Dense | BM25 | Fused | Outcome |", "|---|---|---|---|---|---|"]
        out += [f"| {h['rank']} | `{h[key]}` | {h['dense']} | {h['bm25']} | {h['fused']} | {h['outcome']}"
                + (f": {', '.join(h['candidates'])}" if h.get("candidates") else "") + " |" for h in t["hits"]]
        if not t["hits"]:
            out.append("| — | no hits | | | | |")
        if t.get("dropped_not_listed"):
            out.append(f"\n_{t['dropped_not_listed']} more passages below the score floor not listed._")
        out.append("")
    return out


def render_summary(m: dict) -> str:
    """Head of change.md: the change at a glance (one table + gates + unknown count)."""
    t = m["task"]
    gates = [g["gate"] for g in m["risk"].get("mandatory_gates", [])]
    blocking = [u["id"] for u in m["unknowns"] if u.get("severity") == "blocking"]
    rev = f", revision {m['revision']}" if m.get("revision") else ""
    workflow = effective_workflow(m)   # the workflow that applies: the builder agent may only escalate
    if workflow != m["workflow"]["selected"]:
        workflow += f" (escalated from {m['workflow']['selected']})"
    at = f"commit `{t['commit']}`" if t.get("commit") else "no git commit (content baseline)"
    return "\n".join([
        "| Type | Must change | Impacted services | Confidence | Risk | Workflow |", "|---|---|---|---|---|---|",
        f"| {t['type']} | {', '.join(m['services']['must_change'])} | {', '.join(m['services']['impacted']) or '—'} | "
        f"**{m['confidence']['overall']}** | **{m['risk']['level']}** ({m['risk']['score']}) | **{workflow}** |", "",
        *([f"- Discovery confidence {m['confidence']['discovery']} (excludes test evidence). "
           "The workflow uses the gated confidence above."] if "discovery" in m["confidence"] else []),
        f"- Scope: {len(m['files'])} file(s), {len(m['apis'])} API(s), "
        f"{len(m['dependencies']['cross_service'])} cross-service consumer edge(s)",
        f"- Mandatory gates: {', '.join(f'`{g}`' for g in gates) or 'none'}",
        f"- Unknowns: {len(m['unknowns'])}" + (f" (blocking: {', '.join(blocking)})" if blocking else ""),
        f"- Generated at {at}{rev} by `tools/context/manifest.py`. Evidence: `context-manifest.yaml`."])


def transitive_lines(entries: list[dict]) -> list[str]:
    """Summarize the focused paths. Keep all remaining paths in the manifest."""
    groups: dict[tuple, list[str]] = {}
    review = 0
    for x in entries:
        if x.get("review_only"):
            review += 1
            continue
        groups.setdefault((x["depth"], x["why"]), []).append(x["symbol"])
    out = []
    for (depth, why), symbols in groups.items():
        target = why[len("references "):] if why.startswith("references ") else None
        label = f"references `{target}`" if target else why
        out.append(f"- depth {depth}, {label}: " + ", ".join(f"`{s}`" for s in symbols))
    if review:
        out.append(f"- Verify {review} further path(s) through name matches or uncertain edges in "
                   "`context-manifest.yaml` (marked `review_only`). They remain in scope.")
    return out


def workflow_head(m: dict) -> list[str]:
    """First lines of `### Workflow`: when the builder escalated, the effective workflow comes first, so no reader
    takes the computed one (and its gates) as the one that applies."""
    w, effective = m["workflow"], effective_workflow(m)
    if effective == w["selected"]:
        return [f"**{w['selected']}** — {w['reason']}"]
    final = (m.get("builder_notes") or {}).get("final_workflow")
    why = final.get("reason") if isinstance(final, dict) else None
    return [f"**Effective: {effective}** — escalated by the builder (`builder_notes.final_workflow`)"
            + (f": {why}" if why else "") + ". Its gates apply (rule 40.3); the computed workflow below is superseded.",
            "", f"**{w['selected']}** (computed) — {w['reason']}"]


def seed_lines(m: dict, files: bool = False) -> list[str]:
    """Where the task lands in code, one line per finding: seeds with what matched, identifiers, semantic
    candidates, one-word matches set aside, candidate fields, new concepts, config keys. The `Seeds` list of
    change.md, and (with each seed's file and a preview of candidate fields) of the discovery report."""
    out = []
    out += [f"- `{s['symbol']}`" + (f" ({s['file']})" if files and s.get("file") else "") + f" — {s['matched']}"
            for s in m["seeds"]["symbols"]] or ["- none resolved"]
    if info := m["seeds"].get("story_entry"):
        if info.get("corroboration"):
            out.append("- Ranked graph evidence — " + ", ".join(info["corroboration"]))
        prior = [e["symbol"] for e in info["previous_seeds"]] + info["previous_identifiers"] + info["previous_local_identifiers"]
        out.append(f"- Review before editing. Previous matches in `{info['previous_service']}` — "
                   + (", ".join(prior[:5]) or "none") + (" (more in manifest)" if len(prior) > 5 else ""))
    if m["seeds"]["identifiers"]:
        out.append(f"- identifiers: {', '.join(f'`{i}`' for i in m['seeds']['identifiers'])}")
    if files and m["seeds"].get("story_entry"):
        out.append("- Ranked alternatives remain in the manifest. See --shortlist for the original top three.")
    elif m["seeds"].get("semantic_candidates"):
        out.append(f"- semantic candidates (source `{m['seeds']['source']}`"
                   + (f", expansions: {'; '.join(m['seeds']['expansions'])}" if m["seeds"]["expansions"] else "") + "):")
        preview = m["seeds"]["semantic_candidates"]
        if files:
            # Keep directly named methods visible and trim incidental matches in the discovery preview.
            named = {s["symbol"].split(".")[-1] for s in m["seeds"]["symbols"]}
            exact = any(s["matched"].startswith(("task identifier ", "task API ")) for s in m["seeds"]["symbols"])
            preview = [c for n, c in enumerate(preview) if n < (3 if exact else 5) or c["symbol"].split(".")[-1] in named]
            if len(preview) < len(m["seeds"]["semantic_candidates"]):
                out.append("  - More candidates in the manifest")
        for c in preview:
            location = f" L{c['line']}" if c.get("line") else ""
            via = "" if c["via"].startswith("code ") else f" via {c['via']}"
            out.append(f"  - {c['score']:.2f} `{c['service']}:{c['symbol']}`{location}{via}")
    trace = (m.get("retrieval") or {}).get("semantic_index", {})
    guard = trace.get("weak_seed_guard") or {}
    if guard.get("fired") and guard["mode"] == "shadow":
        out.append("- Shadow warning: weak name conflicts with ranked code. Scope is unchanged. Check the cited symbols.")
    if check := m.get("dependencies", {}).get("entry_check"):
        out.append(f"- Targeted checks for {check['route']} — {check['static_callers']} static caller(s), "
                   f"{len(check['mapper_links'])} possible mapper statement(s). External coverage remains unknown.")
    review = trace.get("review_only", [])
    if review:
        out.append("- Inspect only (outside seed selection):")
        for c in review:
            reason = c.get("reason") or c.get("call") or f"alternate hit {c['score']:.2f}"
            location = f" L{c['line']}" if c.get("line") else ""
            if c.get("reason") and c["reason"] != "shared file name words":
                location = f" `{c['file']}`" + location
            out.append(f"  - `{c['service']}:{c['symbol']}`{location} — {reason}")
    ss = m["seeds"].get("semantic_search") or {}
    out.append(f"- semantic search (FAISS + BM25): {'ran' if ss.get('ran') else 'not run'}"
               + (", required" if ss.get("required") else "") + f", {ss.get('candidates', 0)} candidates"
               + (f" — {ss['note']}" if ss.get("note") else ""))
    if m["seeds"]["local_identifiers"]:
        out.append(f"- fields (this service only): {', '.join(f'`{i}`' for i in m['seeds']['local_identifiers'])}")
    if m["seeds"].get("unconfirmed_word_matches"):
        out.append("- matched one task word but not ranked by the semantic search, so not seeds (confirm with `--seed`): "
                   + ", ".join(f"`{e['symbol']}` ({e['matched']})" for e in m["seeds"]["unconfirmed_word_matches"]))
    fields = m["seeds"]["candidate_fields"]
    if fields:
        shown = fields[:6] if files else fields
        more = f" (+{len(fields) - len(shown)} in manifest seeds.candidate_fields)" if len(fields) > len(shown) else ""
        out.append(f"- candidate fields to confirm with `--seed`: {', '.join(f'`{i}`' for i in shown)}{more}")
    if m["seeds"]["unresolved"]:
        out.append(f"- **unresolved (new concepts):** {', '.join(f'`{i}`' for i in m['seeds']['unresolved'])}")
    for c in (m.get("config") or {}).get("seed_keys") or []:
        out.append(f"- config key `{c['key']}` defined in {', '.join(c['defined_in'])}")
    for c in (m.get("config") or {}).get("retrieved") or []:
        out.append(f"- retrieved config (inspect only): {c['file']}:{c['line']} `{c['section']}` "
                   f"({c['admitted_by']} {c['score']:.2f})")
    return out


def discovery_report(m: dict) -> str:
    """What a discovery run (`--discover`) prints in place of writing the manifest and change.md: the figures of
    the summary line, where the task lands (seed_lines, with files), the blocking and major unknowns, and the
    next command. The builder agent reads the seeds' source and decides the landing points from this; the
    documents are written once, by the run that follows."""
    s, d = m["services"], m["dependencies"]
    scores = {k: v for k, v in m["intake"]["service_scores"].items() if v}
    out = [f"{m['task']['id']} discovery — nothing written. type={m['task']['type']} primary={s['primary']} "
           f"must_change={s['must_change']} impacted={s['impacted']}",
           f"confidence={m['confidence']['overall']} risk={m['risk']['level']}({m['risk']['score']}) "
           f"gates={[g['gate'] for g in m['risk']['mandatory_gates']]} workflow={m['workflow']['selected']}",
           f"scope with these seeds: {len(d['direct'])} direct symbol(s), {len(d['transitive'])} transitive, "
           f"{len(m['files'])} file(s), {len(m['apis'])} API(s), {len(d['cross_service'])} cross-service edge(s)"]
    if len(scores) > 1 and not m["seeds"].get("story_entry"):
        top = dict(sorted(scores.items(), key=lambda item: -item[1])[:5])
        more = f" (+{len(scores) - len(top)} in manifest intake.service_scores)" if len(scores) > len(top) else ""
        out.append(f"service scores: {top}{more}")
    out += ["", f"Seeds (source {m['seeds']['source']}):"] + seed_lines(m, files=True)
    if m.get("evidence_review"):
        out += evidence_review.summary(m["evidence_review"])
    serious = [u for u in m["unknowns"] if u.get("severity") in ("blocking", "major")]
    if serious:
        out += ["", "Unknowns (blocking / major):"] + [f"- {u['id']} {u['severity']}: {u['text']}" for u in serious]
    minor = len(m["unknowns"]) - len(serious)
    if m["seeds"].get("story_entry") or any(u.get("key") in {"verify_story_scope", "review_ranked_scope"} for u in serious):
        guidance = ("Check the proposed handler, previous matches and affected consumers in source. "
                    "Resolve any disagreement, then rerun with --service and the verified --seed values. "
                    "Repeating this proposal cannot authorize edits.")
    else:
        guidance = ("read the seeds' source, then run again without --discover to write the manifest and change.md: "
                    "with `--seed <symbol>` for each landing point, or with the same arguments to keep these seeds.")
    out += ["", (f"{minor} minor unknown(s) not listed. " if minor else "") + "Next: " + guidance]
    return "\n".join(out)


def render_impact(m: dict) -> str:
    """Bound the generated narrative without trimming any authoritative manifest fields."""
    body = _impact_body(m)
    if len(body.encode()) <= 32768:
        return body
    compact = []
    for block in re.split(r"(?=^### )", body, flags=re.M):
        if (len(block.encode()) <= 3072 or block.startswith(("### Risk", "### Workflow", "### Unknown",
                                                           "### Conflict", "### Rollout", "### Scope", "### Proposed"))):
            compact.append(block)
        else:
            visible = block.encode()[:2500].decode("utf-8", errors="ignore").rsplit("\n", 1)[0]
            compact.append(visible[:2500] + "\n\n**More evidence in context-manifest.yaml.** Review the complete section before approval.\n\n")
    return "".join(compact)


def _impact_body(m: dict) -> str:
    """`## Impact analysis` body of change.md: the five dimensions, risk, unknowns and workflow up front; seeds,
    knowledge, confidence and the retrieval log folded into a collapsed evidence section."""
    d = m["dependencies"]
    out = ["### 1. Direct impact", "", "| Symbol | File | Why | Line coverage |", "|---|---|---|---|"]
    out += [f"| `{x['symbol']}` | {x['file']}:{x['lines']} | {x['why']} | {x.get('line_coverage', '—')} |" for x in d["direct"]]
    for sec in d.get("must_change_services", []):
        out += ["", f"**Also must change: {sec['service']}**", ""]
        out += [f"- `{x['symbol']}` {x['file']}:{x['lines']} — {x['why']}" for x in sec["direct"]]
        out += transitive_lines(sec["transitive"])
        if sec["apis"]:
            out.append(f"- APIs: {', '.join(f'`{a}`' for a in sec['apis'])}")
        if sec["publishes"]:
            out.append(f"- publishes {', '.join(sec['publishes'])} → {', '.join(sec['subscribers']) or 'no subscribers'}")
    if m.get("scope_proposal"):
        out += ["", "**File proposals requiring review**", ""]
        for p in m["scope_proposal"]:
            out.append(f"- {p['action']} `{p['path']}` in {p['target']} ({p['owner']}) — {p['reason']}. "
                       f"Migration {p['migration']}. Dependencies {', '.join(p['dependencies']) or 'none'}.")
            if "rollout" in p:
                out.extend(f"  - {phase} — {p['rollout'][phase]}" for phase in scope_proposals.PHASES)
    if m.get("supporting_files"):
        out += ["", f"Supporting files the change may need to update: {', '.join(m['supporting_files'])}"]
    out += ["", "### 2. Transitive impact", ""]
    out += transitive_lines(d["transitive"]) or ["- none"]
    out += ["", "**APIs reached:**", ""]
    out += [f"- `{a['id']}` via `{a['via']}` (response `{a['response_schema']}`)"
            + (f"; called from UI code {', '.join(f'`{c}`' for c in a['ui_callers'])}" if a.get("ui_callers") else "")
            for a in m["apis"]] or ["- none"]
    if m.get("evidence_review"):
        out += evidence_review.summary(m["evidence_review"])
    elif m.get("focus_review"):
        out += ["", "Previously located source within scope (advisory):"]
        for row in m["focus_review"]["locations"]:
            out.append(f"- `{row['file']}:{row['line']}`")
    if m.get("edit_evidence"):
        out += ["", "**Proposed edits to verify**", ""]
        for row in m["edit_evidence"]:
            out.append(f"- `{row['file']}:{row['line']}` · {row['reason']}")
    if d.get("review_links"):
        out += ["", "**Route evidence to verify before editing**", ""]
        for row in d["review_links"]:
            sites = ", ".join(f"L{s['line']} {s['operation']}" for s in row.get("sites", []))
            out.append(f"- `{row['api']}` · {row['role']} · `{row['file']}`" + (f" · {sites}" if sites else ""))
    out += ["", "**Cross-service (service graph):**", ""]
    for c in d["cross_service"]:
        if c["channel"] == "rest":
            out.append(f"- **{c['service']}** calls `{c['via']}` through `{c['client']}` ({c['location']}) → reaches "
                       f"{', '.join(f'`{r}`' for r in c['reaches']) or 'internal code only'} — evidence {', '.join(c['evidence'])}")
        else:
            out.append(f"- **{c['service']}** consumes `{c['via']}` in `{c['handler']}` → calls {', '.join(f'`{x}`' for x in c['calls']) or '—'}"
                       f" — evidence {', '.join(c['evidence'])}")
    for r in d["identifier_references"]:
        out.append(f"- **{r['service']}** `{r['symbol']}` ({r['file']}:{r['line']}) uses {', '.join(f'`{u}`' for u in r['uses'])}")
    for edge in d.get("service_call_review", []):
        site = edge.get("location") or edge.get("runtime", {}).get("sample_trace") or "trace"
        out.append(f"- Review `{edge['source']}` → `{edge['target']}` ({edge['resolution']}, `{site}`). "
                   "Confirm whether this change affects the call.")
    if not d["cross_service"] and not d["identifier_references"] and not d.get("service_call_review"):
        out.append("- none")
    cov = m["services"].get("coverage", {})
    if cov.get("note"):
        out.append(f"- _completeness: {cov['note']}_")
    out += ["", "### 3. Runtime impact", ""]
    out += [f"- `{r['edge']}` — {r.get('calls', r.get('deliveries'))} observed, sample trace `{r['sample_trace']}`" for r in m["runtime_evidence"]] or ["- no runtime evidence on affected edges"]
    for p in m["events"]["publishes"]:
        out.append(f"- publishes `{p['topic']}` from `{p['publisher']}` → subscribers: {', '.join(p['subscribers']) or 'none'}")
    if m["config"]["flags"]:
        out.append("- flags on the path: " + ", ".join(f"`{f['flag']}` (enabled={f['enabled']})" for f in m["config"]["flags"]))
    out += ["", "### 4. Data impact", ""]
    for t_ in m["data"]["tables"]:
        out.append(f"- table `{t_['table']}` ({t_['model']}) in {t_['database']}"
                   + (f", defined in `{'`, `'.join(t_['defined_in'])}`" if t_.get("defined_in") else ""))
        if t_.get("reference"):
            out.append(f"  - Model reference `{t_['reference']}` → `{t_['declaration']}`. Verify read/write behavior.")
        if t_.get("sql_used_by"):
            out.append(f"  - used by SQL: {', '.join(f'`{u}`' for u in t_['sql_used_by'])}")
        if t_.get("code_uses"):
            out.append(f"  - used by code through SQL: {', '.join(f'`{u}`' for u in t_['code_uses'])}")
    mapper_rows = m["data"].get("mapper_statements") or []
    for row in sorted(mapper_rows, key=lambda r: (not r["issues"], r["via"] != "method"))[:5]:
        details = [f"{k} {', '.join(row[k])}" for k in ("reads", "writes", "entities") if row[k]]
        out.append(f"- Mapper `{row['location']}` — " + ", ".join(details + row["issues"]))
    if len(mapper_rows) > 5:
        out.append(f"- {len(mapper_rows) - 5} more mapper statements in manifest `data.mapper_statements`")
    for c in m["data"].get("sql_calls") or []:
        out.append(f"- `{c['symbol']}` {c['relation']} `{c['object']}` ({c['location']})"
                   + (f", which touches {', '.join(c['reaches'])}" if c.get("reaches") else ""))
    for link in m["data"].get("storage_paths", [])[:5]:
        out.append(f"- Check `{link['route']}` via `{link['source']}` → {link['relation']} "
                   f"`{link['object']}` ({link.get('statement') or link['evidence']})")
    out += [f"- table `{t_['table']}` ({t_['model']}) stores values of the changed enum `{t_['enum']}`; its columns do not change"
            for t_ in m["data"].get("stored_values") or []]
    if m["data"]["contract_schemas"]:
        out.append(f"- public schemas: {', '.join(f'`{s}`' for s in m['data']['contract_schemas'])}")
    if m["data"]["event_payloads"]:
        out.append(f"- event payloads: {', '.join(f'`{s}`' for s in m['data']['event_payloads'])}")
    out.append(f"- migration tooling: {m['data']['migration_tooling']}")
    out += [f"- ⚠ {n}" for n in m["data"]["notes"]]
    for entry in m["data"].get("lineage", []):
        flows = "; ".join(f"{f['service']} via {f['channel']}: " + (f"read by `{f['reader']}`" if f["resolved"] else "**no reader found**")
                          for f in entry["flows_to"])
        out.append(f"- lineage `{entry['field']}` -> {flows}")
    out += ["", "### 5. Regression impact", ""]
    for suite, tests in m["tests"]["regression_suites"].items():
        out.append(f"- **{suite}** ({len(tests)} tests): " + (", ".join(f"`{x.split('::')[-1]}`" for x in tests[:12]) or "no covering tests found")
                   + (" …" if len(tests) > 12 else ""))
    if m["tests"]["e2e"]:
        out.append(f"- e2e: {', '.join(m['tests']['e2e'])}")
    if m["tests"]["uncovered_symbols"]:
        out.append(f"- **not covered by any test:** {', '.join(f'`{s}`' for s in m['tests']['uncovered_symbols'])}")
    if m["tests"].get("review_candidates"):
        out.append("- Check these test modules by naming convention. Coverage is unverified. "
                   + ", ".join(f"`{p}`" for p in m["tests"]["review_candidates"]))
    static_refs = m["tests"].get("static_test_refs")
    if not any(m["tests"]["regression_suites"].values()) and static_refs:
        labels = expand_labels(static_refs)
        shown = grouped_labels(labels[:12])          # the first 12 references, as before, each test class named once
        out.append("- tests referencing the changed code (static): " + "; ".join(
            f"`{owner}`" + (f" ({', '.join(members)})" if members else "") for owner, members in shown.items())
            + (" …" if len(labels) > 12 else ""))
    out.append(f"- _{m['tests']['selection_basis']}_")
    qa_cases = m["tests"].get("test_cases")
    if qa_cases:
        sources = ", ".join(f"{s['path']} ({s['cases']})" for s in qa_cases["sources"])
        out += ["", f"QA test cases ({sources}):", "",
                "| Case | Name | Link | Action |", "|---|---|---|---|"]
        for case in qa_cases["direct"]:
            out.append(f"| {case['key']} | {case['name'][:70]} | {'; '.join(case['via'][:2])} | review assertions |")
        for case in qa_cases["transitive"][:15]:
            out.append(f"| {case['key']} | {case['name'][:70]} | {'; '.join(case['via'][:1])} | regression run |")
        if len(qa_cases["transitive"]) > 15:
            out.append(f"| … | {len(qa_cases['transitive']) - 15} more regression cases in the manifest | | |")
        out.append(f"- _{qa_cases['basis']}_")
    targets = m["tests"].get("behavioural_check_targets", [])
    if targets:
        out.append("- **change-specific behavioural/contract tests required** for: "
                   + ", ".join(f"`{x}`" for x in targets[:10]) + (" ..." if len(targets) > 10 else ""))
    out += ["", "### Risk", "", f"Level **{m['risk']['level']}**, score {m['risk']['score']}:", ""]
    out += [f"- {f}" for f in m["risk"]["factors"]] or ["- no risk factors"]
    gates = m["risk"].get("mandatory_gates", [])
    if gates:
        out += ["", "**Mandatory gates (floor regardless of score):**", ""]
        out += [f"- `{g['gate']}` -> floor **{g['floor']}**: {g['reason']}" for g in gates]
    out += ["", "### Unknowns", ""] + ([
        f"- {u['id']} [{u['severity']}] {u['text']}"
        + (f": {', '.join(f'`{x}`' for x in u['symbols'])}" if u.get("symbols") else "")
        + (f" — **answered** by {u['answered_by']}: {u['answer']}" if u.get("status") == "answered" else
           f" — _answer in `{CLARIFICATIONS}` (`{u['key']}`)_" if u.get("answerable") else "")
        for u in m["unknowns"]] or ["- none"])
    actions = m["confidence"].get("next_actions") or []
    if actions:
        th = m["confidence"].get("thresholds") or {}
        out += ["", "### What to do next (raise confidence)", "",
                f"Confidence **{m['confidence']['overall']}**" + (f": below {th['clarify_below']} is `clarify` (no code), "
                f"from {th['fast_track_from']} with low risk is `fast-track`." if th else ".")
                + " Most valuable step first; none is mandatory unless the workflow is `clarify`.", "",
                "| Dimension | Score | Max gain | Who | Do |", "|---|---|---|---|---|"]
        out += [f"| {a['dimension']}{' ⚠ below floor' if a.get('below_floor') else ''} | {a['score']} | +{a['gain']} | "
                f"{a['who']} | {a['do']} |" for a in actions]
        out += [f"- _{a['note']}_" for a in actions if a.get("note")]
    out += ["", "### Conflicts", ""] + ([f"- {c['text']}" for c in m["conflicts"]] or ["- none"])
    if len(m["services"]["must_change"]) > 1:
        unresolved = any(step.get("order_unresolved") for step in m.get("rollout", []))
        out += ["", "### Rollout (blocked by dependency cycle)" if unresolved
                else "### Rollout (dependency-ordered)", ""]
        for step in m.get("rollout", []):
            label = "Shared library build" if step["service"] == "common" else step["service"]
            out.append(f"{step['order']}. **{label}** — {len(step['files'])} file(s); "
                       f"apis: {', '.join(step['apis']) or '—'}; publishes: {', '.join(step['publishes']) or '—'}")
    w = m["workflow"]
    out += ["", "### Workflow", ""] + workflow_head(m) + ["", "Human gates:", ""]
    out += [f"- {g}" for g in w["human_gates"]] + ["", "Required checks:", ""] + [f"- `{c}`" for c in w["required_checks"]]
    if m.get("scope_changes"):
        out += ["", "### Scope changes (amendments)", ""]
        for sc in m["scope_changes"]:
            to = sc.get("to", {})
            out.append(f"- rev {sc['revision']} ({sc['date']}): {sc['reason']} — added {', '.join(sc['added_seeds']) or '—'}; "
                       f"risk {sc['from']['risk']}->{to.get('risk','?')}, workflow {sc['from']['workflow']}->{to.get('workflow','?')}, "
                       f"files {sc['from']['files']}->{to.get('files','?')}")

    if proposal := m.get("dependency_proposal"):
        out += ["", "### Dependency proposal against original baseline", "",
                "Requires independent review before acceptance.", "", f"Digest `{proposal['digest']}`"]
        for key, label in (("added_dependencies", "Added"), ("removed_dependencies", "Removed")):
            out.append(f"- {label} ({len(proposal[key])})")
            out.extend(f"  - `{value}`" for value in proposal[key])
    out += ["", "<details><summary>Evidence details — seeds, knowledge, confidence, retrieval log</summary>", "",
            "#### Seeds (where the task lands in code)", ""]
    out += seed_lines(m)
    out += ["", "#### Knowledge", ""]
    out += [f"- **{b['id']}** {b['rule']} — {b['implemented_in']}" for b in m["knowledge"]["business_rules"]]
    out += [f"- {k['path']}:{k['line']} — {k['text']}" for k in m["knowledge"]["references"][:10]]
    if m["knowledge"].get("documents"):
        out += ["", "Knowledge-base passages (context only, not scope):", ""]
        out += [f"- [{d['citation']}] ({d['score']}) {d['excerpt'][:200].replace(chr(10), ' ')}"
                for d in m["knowledge"]["documents"]]
    out += ["", "#### Confidence", "", "| Component | Score | Weight |", "|---|---|---|"]
    out += [f"| {k} | {v} | {m['confidence']['weights'][k]} |" for k, v in m["confidence"]["components"].items()]
    out += [f"| **overall** | **{m['confidence']['overall']}** | |"]
    cg = m["confidence"].get("critical_gaps", [])
    if cg:
        out += ["", "**Critical gaps (a weak critical dimension the average must not hide):**", ""]
        out += [f"- `{g['dimension']}` = {g['score']} (floor {g['floor']})" for g in cg]
    out += [line.replace("## Retrieval log", "#### Retrieval log") for line in retrieval_report(m.get("retrieval") or {}, m["task"]["objective"])]
    return "\n".join(out).rstrip() + "\n\n</details>"


CHANGE_DOC = "change.md"   # the one review document per change: task, summary, impact analysis, plan, approval


def _generated(name: str, body: str) -> str:
    return (f"<!-- generated:{name}:start — rewritten by tools/context/manifest.py on every run; write outside it -->\n"
            f"{body.rstrip()}\n<!-- generated:{name}:end -->")


def write_change_doc(path: Path, m: dict, task: str) -> None:
    """Create change.md, or rewrite only its generated summary and impact blocks: the task text, intake, builder
    assessment, change plan and approval written by the agents and humans are kept as they are."""
    summary, impact = _generated("summary", render_summary(m)), _generated("impact", render_impact(m))
    if path.exists():
        doc = path.read_text(encoding="utf-8")
    else:
        quoted = "\n".join(f"> {line}".rstrip() for line in task.splitlines())
        doc = f"# Change — {m['task']['id']}\n\n## Task text\n\n{quoted}\n\n## Impact analysis\n"
    for name, block, anchor in (("summary", summary, r"^# .*$"), ("impact", impact, r"^## Impact analysis\b.*$")):
        existing = re.compile(rf"<!-- generated:{name}:start.*?<!-- generated:{name}:end -->", re.S)
        if existing.search(doc):
            doc = existing.sub(lambda _: block, doc, count=1)
        elif a := re.search(anchor, doc, re.M):
            doc = f"{doc[:a.end()]}\n\n{block}\n\n{doc[a.end():].lstrip()}"
        elif name == "summary":
            doc = f"{block}\n\n{doc}"
        else:   # no impact heading: put it before the plan, else at the end
            plan = re.search(r"^## Change plan\b", doc, re.M)
            at = plan.start() if plan else len(doc)
            doc = f"{doc[:at].rstrip()}\n\n## Impact analysis\n\n{block}\n\n{doc[at:]}"
    write_atomic(path, ae.text_bytes(path, doc.rstrip() + "\n", git, ROOT))


def task_text(text: str) -> str:
    """Body of the `## Task text` section of change.md (verbatim, blockquote markers stripped), else the whole file."""
    m = re.search(r"^##\s+Task text\b[^\n]*$(.*?)(?=^##\s|\Z)", text, re.M | re.S)
    body = m.group(1) if m else text
    return "\n".join(re.sub(r"^>\s?", "", line) for line in body.strip().splitlines()).strip()


_RISK_ORDER = ["low", "medium", "high", "critical"]


def dependency_counts(graph: dict) -> dict:
    """Compare static calls by identity and count. Moving a call down a line is harmless."""
    facts = Counter()
    for edge in graph.get("edges", []):
        if edge["type"] not in ("rest", "calls_api", "service_call", "publishes", "consumes"):
            continue
        if not set(edge.get("evidence", [])) & {"static", "contract", "config"}:
            continue
        path = (edge.get("location") or "").rsplit(":", 1)[0]
        name = edge.get("client") or edge.get("symbol") or edge.get("handler") or ""
        facts[f"{edge['type']} {edge['source']} {path} {name} -> {edge.get('api') or edge['target']}"] += 1
    for row in graph.get("mapper_statements", []):
        for action in ("reads", "writes"):
            for table in row[action]:
                facts[f"{row['location']} {action} {table}"] += 1
    return dict(facts)


def dependency_delta(before, after):
    old, new = Counter(before), Counter(after)
    # Preserve multiplicity so a second otherwise identical call is reviewable.
    return {"added_dependencies": sorted((new - old).elements()),
            "removed_dependencies": sorted((old - new).elements())}


def scope_digest(prior, baseline, delta):
    payload = {"baseline": baseline, "revision": prior["revision"], "task": prior["task"]["id"],
               "objective": prior["task"]["objective"], "files": sorted(prior["files"]),
               "supporting": sorted(prior.get("supporting_files") or []),
               "seeds": prior["seeds"]["explicit_seeds"], "changes": prior["scope_changes"], "delta": delta}
    if prior.get("scope_proposal"):
        payload["scope_proposal"] = prior["scope_proposal"]
    return hashlib.sha256(json.dumps(payload, sort_keys=True).encode()).hexdigest()


def amendment_proposal(prior, baseline, graph):
    """Compare the proposed dependencies to the immutable, original snapshot."""
    delta = dependency_delta(baseline["dependencies"], dependency_counts(graph))
    return {**delta, "digest": scope_digest(prior, baseline, delta)}


def reservation_path(name: str) -> str:
    return scope_proposals.portable_path(ROOT, name)


def reservations():
    path = LOCAL_STATE / "writers.json"
    entries = load_json(path) if path.exists() else {}
    if not isinstance(entries, dict) or any(not isinstance(v, str) or not v for v in entries.values()):
        raise ValueError("invalid local writer ledger, reconcile before editing")
    return entries


def update_reservations(folder: Path, task_id: str, names: list[str],
                        reviewed_scope=None, recover_created=None) -> None:
    """All requested paths or none. A release is explicit, even after a crash."""
    with refresh_lock():
        prior = load_yaml(folder / "context-manifest.yaml")
        if not task_id or task_id != prior["task"]["id"]:
            raise ValueError("task does not match the manifest")
        owners = reservations()
        if not names:
            owners = {key: owner for key, owner in owners.items() if owner != task_id}
        else:
            base = load_json(folder / "baseline.json")
            if base.get("revision") != 0 or not isinstance(base.get("files"), dict):
                raise ValueError("restore the original pre-edit baseline before reserving")
            declared = {p["path"]: p for p in prior.get("scope_proposal", [])}
            if declared:
                doc = (folder / CHANGE_DOC).read_text(encoding="utf-8")
                expected = scope_proposals.review_digest(prior, base, doc)
                if reviewed_scope != expected:
                    raise ValueError("missing or stale --reviewed-scope. Check the plan and obtain external approval")
                check = check_plan(doc, prior, lambda p: (ROOT / p).exists(), _symbol_lookup(prior))
                if not check["ok"]:
                    raise ValueError("plan check failed: " + "; ".join(check["problems"]))
            elif reviewed_scope or recover_created or base.get("scope_review_required"):
                raise ValueError("reservation reviews require a scope proposal")
            artifacts = {rel(folder / p) for p in (CHANGE_DOC, "decision-ledger.md")} if folder == CHANGES / task_id else set()
            errors, recovering, batch = [], {}, {}
            for raw in names:
                try:
                    name = reservation_path(raw)
                    key = name.casefold()
                    if batch.setdefault(key, name) != name:
                        raise ValueError("case alias of another requested path")
                    if name not in artifacts and not scope_proposals.in_scope(prior, name):
                        raise ValueError("outside planned scope")
                    owner = owners.get(key)
                    if owner and owner != task_id:
                        raise ValueError(f"already reserved by {owner}, reconcile before editing")
                    path = ROOT / name
                    if not owner and name not in artifacts:
                        actual = normalized_md5(path) if path.exists() else None
                        if actual != base["files"].get(name):
                            if name in declared and name not in base["files"] and declared[name]["action"] != "edit":
                                recovering[name] = [declared[name]["owner"], hashlib.sha256(path.read_bytes()).hexdigest()]
                            else:
                                raise ValueError("differs from original baseline, refresh and replan")
                    owners[key] = task_id
                except (ValueError, OSError) as exc:
                    errors.append(f"{raw}: {exc}")
            if recovering:
                proof = scope_proposals.digest([reviewed_scope, recovering])
                if recover_created != proof:
                    errors.append(f"{sorted(recovering)} already created. Obtain external owner review of the "
                                  f"current files before retrying with --recover-created {proof}")
            if errors:
                raise ValueError("no paths reserved. " + "; ".join(errors))
        write_atomic(LOCAL_STATE / "writers.json", json.dumps(owners, sort_keys=True))


def scope_drift(prior, graph, baseline, current, reviewed_scope=None, doc=None):
    """An amendment describes a proposal. It never grants its own approval."""
    if not baseline or "dependencies" not in baseline or "files" not in baseline:
        return {"baseline": ["Missing pre-edit snapshot. Restore the reviewed artifacts or replan from a clean original."]}
    revision = prior.get("revision", 0)
    changed_revision = revision != 0
    if (baseline.get("revision") != 0 or bool(prior.get("scope_changes")) != changed_revision
            or (changed_revision and prior["scope_changes"][-1].get("revision") != revision)):
        return {"baseline": ["Incompatible baseline revision. Restore the original or replan."]}
    before = baseline["files"]
    allowed = scope_proposals.admitted(prior)
    changed = {f for f in set(before) | set(current) if before.get(f) != current.get(f)}
    drift = {}
    review_errors = scope_proposals.verify(ROOT, prior, baseline, current, doc, reviewed_scope)
    if review_errors:
        drift["proposal_review"] = review_errors
    owners = reservations()
    task_id = prior.get("task", {}).get("id")
    conflicts = sorted(f for f in changed if owners.get(f.casefold()) not in (None, task_id))
    mine = changed.difference(conflicts)
    outside = sorted(f for f in mine - allowed if not scope_proposals.in_scope(prior, f))
    if outside:
        drift["unplanned_edits"] = outside
    if conflicts:
        drift["other_writers"] = conflicts
    if task_id in owners.values() or prior.get("scope_proposal"):
        unreserved = sorted(f for f in mine if owners.get(f.casefold()) != task_id)
        if unreserved:
            drift["unreserved_changes"] = unreserved
    delta = dependency_delta(baseline["dependencies"], dependency_counts(graph))
    if changed_revision:
        proposed = prior.get("dependency_proposal")
        actual = {**delta, "digest": scope_digest(prior, baseline, delta)}
        if proposed != actual:
            drift["amendment"] = ["Dependencies or scope changed after proposal. Amend and review again."]
        elif not prior.get("scope_proposal") and reviewed_scope != actual["digest"]:
            drift["amendment"] = ["Pending external review of dependency proposal", actual["digest"]]
        else:
            return drift
    drift.update({k: v for k, v in delta.items() if v})
    return drift


def verify_scope(prior: dict, answers: dict | None = None, baseline: dict | None = None,
                 reviewed_scope: str | None = None, doc: str | None = None) -> dict:
    """Post-change scope check (rule 40.4): re-analyse the approved manifest's explicit seeds against the refreshed
    graphs. The code now contains the change, so readers, callers, consumers and gates it introduced become visible.
    Anything beyond approved scope requires amendment. Exact proposals include tests.
    Semantic search is off: approved scope is defined by the explicit seeds, and the check must be reproducible."""
    seeds = prior["seeds"].get("explicit_seeds")
    if not seeds:
        raise ValueError("manifest records no explicit_seeds (built from lexical seeds only, or by an older engine); "
                         "re-run /build-context and confirm the seeds with --seed")
    task = prior["task"]
    hashes = source_state_files()
    now = analyse(task["objective"], task["id"], prior["services"]["primary"], seeds, task.get("type"),
                  task.get("mode", "execute"), semantic="off", revision=prior.get("revision", 0),
                  scope_changes=prior.get("scope_changes", []), answers=answers, input_hashes=hashes,
                  scope_proposal=prior.get("scope_proposal"))

    def scope_files(m: dict) -> set[str]:
        return set(m["files"]) | set(m.get("supporting_files") or [])

    def services(m: dict) -> set[str]:
        return set(m["services"]["must_change"]) | set(m["services"]["impacted"])

    def consumers(m: dict) -> set[str]:
        return {f"{c['service']} via {c['via']} {c.get('client') or c.get('handler') or ''}".strip()
                for c in m["dependencies"]["cross_service"]}

    def gates(m: dict) -> set[str]:
        return {g["gate"] for g in m["risk"].get("mandatory_gates", [])}

    added = sorted(scope_files(now) - scope_files(prior))
    approved_workflow = effective_workflow(prior)
    grew = {
        "files": [f for f in added if not is_test_path(f)],
        "services": sorted(services(now) - services(prior)),
        "consumers": sorted(consumers(now) - consumers(prior)),
        "mandatory_gates": sorted(gates(now) - gates(prior)),
        "risk": (f"{prior['risk']['level']} -> {now['risk']['level']}"
                 if _RISK_ORDER.index(now["risk"]["level"]) > _RISK_ORDER.index(prior["risk"]["level"]) else None),
        "workflow": (f"{approved_workflow} -> {now['workflow']['selected']}"
                     if stricter(approved_workflow, now["workflow"]["selected"]) != approved_workflow else None),
    }
    if prior.get("scope_proposal") and baseline is None:
        grew["baseline"] = ["restore original baseline for exact path verification"]
    if baseline is not None:
        current = scope_proposals.snapshot(ROOT, prior, product_files(hashes))
        grew.update(scope_drift(prior, service_graph(), baseline, current, reviewed_scope, doc))
        if "security_sensitive" not in gates(prior) and "files" in baseline:
            before = baseline["files"]
            changed = {name for name in set(before) | set(current)
                       if before.get(name) != current.get(name) and not is_test_path(name)}
            if ae.sensitive_edits(ROOT, changed, baseline.get("commit"), git):
                grew["mandatory_gates"] = sorted(set(grew["mandatory_gates"]) | {"security_sensitive"})
        declared_files = {s.get("file") for s in now["dependencies"].get("direct", [])}
        verified_edits = sorted(name for name in declared_files if name and not is_test_path(name)
                                and baseline.get("files", {}).get(name) != current.get(name))
        if now["freshness"]["code_graph"] != "fresh" or sg.freshness()["state"] != "fresh" or refresh_in_progress():
            grew["freshness"] = ["refresh graphs and repeat verification"]
        if now["seeds"].get("unresolved"):
            grew["unresolved_seeds"] = [str(item) for item in now["seeds"]["unresolved"]]
    blockers = ae.scope_blocks(grew)
    grew = {k: v for k, v in grew.items() if v and not ae.scope_blocks({k: v})}
    return {"task_id": task["id"], "within_scope": not (grew or blockers),
            **({"input_digest": scope_proposals.check_digest(prior, baseline, doc, current)}
               if baseline and doc and not (grew or blockers) and section_body(doc, "Change plan") else {}),
            **({"blocked": blockers} if blockers else {}),
            **({"reviewed_scope": reviewed_scope} if reviewed_scope and (prior.get("dependency_proposal") or prior.get("scope_proposal"))
               and not (grew or blockers) else {}), "grew": grew,
            **({"observed_behavior_changes": verified_edits} if baseline is not None and verified_edits else {}),
            "new_test_files": [f for f in added if is_test_path(f)],
            "no_longer_reached": sorted(scope_files(prior) - scope_files(now)),
            "checked_at_commit": head_commit(), "freshness": now["freshness"]}


def write_scope_check(out: Path, result: dict) -> str:
    """Record the --verify-scope result and return where it went: the generated `scope-check` block under
    `## Verification` in change.md (kit 2.8.0). A folder that already has a scope-check.yaml (written by an older
    kit), or that has no change.md, keeps the separate file, so one change never holds two results."""
    doc, legacy = out / CHANGE_DOC, out / "scope-check.yaml"
    if legacy.exists() or not doc.exists():
        legacy.write_text(yaml.safe_dump(result, sort_keys=False, width=120), encoding="utf-8")
        return f"{rel(out)}/scope-check.yaml"
    # in the review document the freshness stamp is reduced to what a reader acts on; the full stamp (build
    # config, source state) is in the manifest's own `freshness`
    brief = {k: v for k, v in result["freshness"].items() if k in ("code_graph", "rebuild", "stale_files")}
    text = yaml.safe_dump({**result, "freshness": brief}, sort_keys=False, width=120)
    grew = "; ".join(f"{k}: {v if isinstance(v, str) else ', '.join(v)}" for k, v in result["grew"].items())
    body = "\n".join([
        "### Scope check", "",
        ("Within the approved scope" if result["within_scope"] else
         f"**Blocked** — {result['blocked']}. Resolve these conditions and repeat verification." if result.get("blocked")
         else f"**Scope grew** — {grew}. Amend the manifest "
         f"(`manifest.py --amend {result['task_id']} --add-seed <...> --reason <...>`) before continuing")
        + f" (`manifest.py --verify-scope`, commit `{result['checked_at_commit'] or 'none'}`, "
          f"code graph {result['freshness']['code_graph']}).", "", "```yaml", text.rstrip(), "```"])
    updated = put_section_block(doc.read_text(encoding="utf-8"), VERIFICATION_SECTION, "scope-check", body,
                                     "tools/context/manifest.py --verify-scope", before=EVALUATION_SECTION)
    write_atomic(doc, ae.text_bytes(doc, updated, git, ROOT))
    return f"{rel(out)}/{CHANGE_DOC} (## {VERIFICATION_SECTION} -> Scope check)"


# --------------------------------------------------------------------------- plan check (rule 40.16)
# The mechanical half of the goldfish reviewer's "fit with the code" check, run by the builder after it writes the
# plan: every file a step names exists or is a new test, sits inside the manifest's scope, every acceptance
# criterion is carried by a step, and the symbols a step names are found in the code (or are new). The reviewer
# starts from the result instead of re-deriving it, and spends its reads on judgement.

GOLDFISH_SECTION = "Goldfish review"
_CODE_SPAN = re.compile(r"`([^`\n]+)`")
_PATH = re.compile(r"(?<![\w.])([\w.-]+(?:/[\w.-]+)+\.[A-Za-z0-9]+)(?::\d+(?:-\d+)?)?")
_IDENT = re.compile(r"^[A-Za-z_]\w*(?:\.[A-Za-z_]\w*)*(?:\(\))?$")


def _table_rows(text: str) -> list[list[str]]:
    rows = []
    for line in text.splitlines():
        if not line.lstrip().startswith("|") or re.fullmatch(r"[\s|:-]+", line):
            continue
        rows.append([c.strip() for c in re.split(r"(?<!\\)\|", line.strip().strip("|"))])
    return rows[1:]                                    # minus the header row


def _subsection(body: str, heading: str) -> str:
    found = re.search(rf"^###\s+{re.escape(heading)}\b[^\n]*$(.*?)(?=^##\s|^###\s|\Z)", body, re.M | re.S)
    return found.group(1) if found else ""


def _looks_like_symbol(span: str) -> bool:
    """A code span that names a symbol: `Class`, `Class.method`, `method()`, `UPPER_CONSTANT`; not a path, value,
    command or plain lower-case word."""
    if not _IDENT.match(span) or "/" in span:
        return False
    bare = span.removesuffix("()")
    return span.endswith("()") or "." in bare or bool(re.search(r"[a-z][A-Z]|^[A-Z][a-z]", bare)) \
        or bool(re.fullmatch(r"[A-Z][A-Z0-9]*(?:_[A-Z0-9]+)+", bare))


def check_plan(doc: str, manifest: dict, exists, known_symbol) -> dict:
    """Check plan structure, scope and any evidence citations against the current checkout."""
    plan = section_body(doc, "Change plan") or ""
    steps = _table_rows(_subsection(plan, "Steps"))
    steps = [r for r in steps if r and re.match(r"^\d+[a-z]?$", r[0].strip("* "))]
    acs = [r[0].strip("* ") for r in _table_rows(_subsection(plan, "Acceptance criteria")) if r]
    acs = [a for a in acs if re.fullmatch(r"AC-\d+", a)]
    scope = scope_proposals.admitted(manifest)
    proposed = {p["path"]: p for p in manifest.get("scope_proposal", [])}
    problems, new_files, new_symbols, checked_files, checked_symbols = [], [], [], set(), set()
    symbol_sources = {"Declared in plan": [], "External dependency": [], "Ambiguous": [], "Repository": []}
    behavior_checks = []
    claims = set()
    if not steps:
        problems.append("no step rows found under `### Steps` in `## Change plan`")
    # a bare file name (`FooTest.java`) stands for the one path with that name among the paths the plan or the
    # scope names; ambiguous or unknown names are reported
    by_name = defaultdict(set)
    for path in scope | {m.group(1) for r in steps for m in _PATH.finditer(r[1] if len(r) > 1 else "")}:
        if exists(path) or exists(path.rsplit("/", 1)[0]):
            by_name[path.rsplit("/", 1)[-1]].add(path)
    for row in steps:
        # columns: # | File | Change | Cites; the Cites column holds manifest keys, not code
        step, file_cell = row[0].strip("* "), row[1] if len(row) > 1 else ""
        rest = " | ".join(row[2:-1] if len(row) >= 4 else row[2:])
        if ("risk" in manifest and ae.sensitive_intent(rest)
                and not any(g["gate"] == "security_sensitive" for g in manifest["risk"].get("mandatory_gates", []))):
            problems.append(f"step {step}: sensitive operation needs a security_sensitive gate and independent review")
        exact = re.sub(r":\d+(?:-\d+)?$", "", file_cell.strip("`"))
        paths = [exact] if exact in scope else list(dict.fromkeys(m.group(1) for m in _PATH.finditer(file_cell)))
        if not paths and re.fullmatch(r"[\s—–\-]*|(?i:none|n/a)", file_cell):
            pass                                        # a step that edits no file (a run, a check)
        elif not paths:
            names = re.findall(r"(?<![\w/.-])([\w-]+\.[A-Za-z][A-Za-z0-9]*)\b", file_cell)
            for name in dict.fromkeys(names):
                if len(by_name.get(name, ())) == 1:
                    paths.append(next(iter(by_name[name])))
                else:
                    problems.append(f"step {step}: `{name}` matches "
                                    + ("several paths" if by_name.get(name) else "no path in the plan or the scope")
                                    + "; name the repository path")
            if not names:
                problems.append(f"step {step}: the File column names no repository path")
        for path in paths:
            checked_files.add(path)
            test = is_test_path(path)
            if proposed:
                try:
                    if reservation_path(path) != path or not scope_proposals.in_scope(manifest, path):
                        raise ValueError("outside the declared scope, include test paths in the proposal")
                except (ValueError, OSError) as exc:
                    problems.append(f"step {step}: {path}: {exc}")
                    continue
                if path in proposed and not exists(path):
                    if proposed[path]["action"] == "edit":
                        problems.append(f"step {step}: proposed edit {path} is missing")
                    else:
                        new_files.append(f"`{path}` (step {step}, proposed)")
                    continue
            if not exists(path):
                suffix = [p for p in scope if p.endswith("/" + path)]
                if len(suffix) == 1:
                    problems.append(f"step {step}: `{path}` is not a repository path; it is `{suffix[0]}`")
                elif not exists(path.rsplit("/", 1)[0]):
                    problems.append(f"step {step}: `{path}` is not a repository path (its folder does not exist)")
                elif test:
                    new_files.append(f"`{path}` (step {step}, new test)")
                elif path in scope:
                    new_files.append(f"`{path}` (step {step}, in scope)")
                else:
                    problems.append(f"step {step}: `{path}` does not exist and is not in the manifest's scope")
            elif not test and path not in scope:
                problems.append(f"step {step}: `{path}` is not in the manifest's `files` or `supporting_files` "
                                "(widen the scope with a `--seed` run, or drop the step)")
        for span in dict.fromkeys(_CODE_SPAN.findall(rest)):
            if _looks_like_symbol(span) and span.split(".")[0] not in manifest:
                tag = f"`{span}` (step {step})"
                if re.search(r"\b(throws?|returns?|raises?|defaults?|exceptions?|invalid|empty|null|fails?)\b", rest, re.I):
                    behavior_checks.append(tag)
                    claims.add((step, span))
                if span in checked_symbols:
                    continue
                checked_symbols.add(span)
                locations = getattr(known_symbol, "definitions", {}).get(span.removesuffix("()"), set())
                if len(locations) > 1:
                    symbol_sources["Ambiguous"].append(f"{tag} — " + ", ".join(sorted(locations)))
                elif locations:
                    symbol_sources["Repository"].append(f"{tag} — " + next(iter(locations)))
                elif not known_symbol(span):
                    # Require a declaration or an explicit dependency mapping, never
                    # infer an external symbol from an unfamiliar spelling alone.
                    declared = {Path(p).stem for p, entry in proposed.items() if entry["action"] == "create"}
                    external = manifest.get("external_symbols") or {}
                    if span.split(".")[0] in declared:
                        symbol_sources["Declared in plan"].append(tag)
                    elif span in external and external[span]:
                        symbol_sources["External dependency"].append(f"{tag} — {external[span]}")
                    else:
                        new_symbols.append(tag)
    if claims and manifest.get("behavior_citations"):
        citations = _table_rows(_subsection(plan, "Behavior evidence"))
        problems.extend(evidence_review.validate_behavior(ROOT, claims, citations))
    problems.extend(f"{name}: proposed path has no plan step" for name in sorted(proposed.keys() - checked_files))
    carried = " ".join(" ".join(r) for r in steps) + "\n" + _subsection(plan, "Required checks")
    for ac in acs:
        if not re.search(rf"\b{re.escape(ac)}\b", carried):
            problems.append(f"{ac} is carried by no step or required check")
    for item in proposed.values():
        if item["action"] == "create_table" and item["table"] not in carried:
            problems.append(f"{item['table']}: missing proposed table in the steps or checks")
    evidence = {}
    if manifest.get("evidence_review"):
        rows = _table_rows(_subsection(plan, "Evidence review"))
        evidence = evidence_review.validate(ROOT, manifest["evidence_review"], rows, acs, scope, checked_files)
        problems.extend(evidence.pop("problems"))
    return {**evidence, "symbol_sources": symbol_sources, "behavior_checks": behavior_checks,
            "steps": len(steps), "files": len(checked_files), "symbols": len(checked_symbols),
            "acceptance_criteria": len(acs), "problems": problems, "new_files": new_files,
            "symbols_not_in_code": new_symbols, "ok": not problems}


def _symbol_lookup(manifest: dict):
    services = [s for s in dict.fromkeys([manifest.get("services", {}).get("primary"),
                                          *manifest.get("services", {}).get("must_change", []),
                                          *analysis_targets()]) if s]
    definitions = defaultdict(set)
    for service in services:
        try:
            index = symbol_index(service)
        except Exception:                               # noqa: BLE001 - an unknown service just yields no symbols
            continue
        for sym in index.symbols:
            parts = sym.qualname.split(".")
            for i in range(len(parts)):
                definitions[".".join(parts[i:])].add(f"{sym.file}:{sym.start}")
            definitions[f"{sym.module}.{sym.qualname}"].add(f"{sym.file}:{sym.start}")
        for cls, fields in index.class_fields.items():
            for field in fields:
                for name in (field, f"{cls}.{field}"):
                    definitions[name].add(f"{service}:{cls}.{field}")

    def known(span: str) -> bool:
        return len(definitions.get(span.removesuffix("()"), ())) == 1
    known.definitions = definitions
    return known


def write_plan_check(out: Path, result: dict) -> str:
    counts = (f"{result['steps']} step(s), {result['files']} file(s), {result['symbols']} symbol(s), "
              f"{result['acceptance_criteria']} acceptance criteria checked")
    lines = ["### Plan check", "",
             (f"**{len(result['problems'])} problem(s)** — {counts}." if result["problems"] else
              f"No mechanical problem — {counts}: every named file exists (or is new, as listed) and is in the "
              "manifest's scope, and every acceptance criterion is carried by a step.")]
    lines += [f"- {p}" for p in result["problems"]]
    if "coverage" in result:
        lines.append(f"- Evidence decisions checked for {len(result['decisions'])} files. Verify behavior independently.")
        for ac, sources in result["coverage"].items():
            lines.append(f"- {ac} — " + (", ".join(f"`{s}`" for s in sources) or "missing implementation evidence"))
    if result["new_files"]:
        lines.append("- New files: " + ", ".join(result["new_files"]))
    if result["symbols_not_in_code"]:
        lines.append("- Unresolved names (check external dependency, spelling or declaration): " + ", ".join(result["symbols_not_in_code"]))
    for category, entries in result.get("symbol_sources", {}).items():
        if entries:
            lines.append(f"- {category}: " + ", ".join(entries))
    if result.get("behavior_checks"):
        lines.append("- Independent review required for behavior-sensitive calls: " + ", ".join(result["behavior_checks"]))
    doc = out / CHANGE_DOC
    updated = put_section_block(doc.read_text(encoding="utf-8"), GOLDFISH_SECTION, "plan-check", "\n".join(lines),
                                     "tools/context/manifest.py --check-plan")
    write_atomic(doc, ae.text_bytes(doc, updated, git, ROOT))
    return f"{rel(out)}/{CHANGE_DOC} (## {GOLDFISH_SECTION} -> Plan check)"


def main() -> int:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--task", help="task / requirement / bug text")
    parser.add_argument("--task-file", type=Path, help="file containing the task text")
    writers = parser.add_mutually_exclusive_group()
    writers.add_argument("--reserve-files", metavar="TASK_ID", help="reserve planned edits in this checkout")
    writers.add_argument("--release-files", metavar="TASK_ID", help="release all reservations after closure")
    parser.add_argument("--file", action="append", default=[], help="with --reserve-files, repeat for each path")
    parser.add_argument("--shortlist", action="store_true",
                        help="inspect up to three semantic candidates only, before graph traversal")
    parser.add_argument("--focus", type=int, choices=(0, 1, 2),
                        help="read-only source shortlist: raw, intent, or acceptance criteria")
    parser.add_argument("--story", action="store_true", help="preview a story and targeted questions without indexing")
    parser.add_argument("--story-query", choices=["action","compact"],
                        help="opt in to a single query derived from attributed product answers")
    parser.add_argument("--triage", action="store_true",
                        help="check intake product questions only, before refresh. Exit 3 while answers are pending")
    parser.add_argument("--amend", metavar="TASK_ID",
                        help="scope-change (feedback #1): reopen an existing manifest, widen its blast radius with "
                             "--add-seed, recompute risk/tests/approvals, and record the change")
    parser.add_argument("--add-seed", action="append", default=[],
                        help="with --amend: extra symbol/field/service:symbol to bring into scope")
    parser.add_argument("--reason", help="with --amend: why the scope changed (recorded in scope_changes)")
    parser.add_argument("--scope-proposal", type=Path, metavar="YAML",
                        help="initial build or --amend: list exact edit/create/create_table paths, target, "
                             "owner, reason, dependencies and migration phase. New tables need a rollout plan")
    parser.add_argument("--recover-created", metavar="SHA256",
                        help="with --reserve-files and --reviewed-scope: externally reviewed recovery digest "
                             "for the created files, bound to their owner, baseline and current contents")
    parser.add_argument("--reviewed-scope", metavar="SHA256",
                        help="externally approved amendment digest for --verify-scope; with file proposals, use "
                             "the approved --check-plan digest for --reserve-files and --verify-scope")
    parser.add_argument("--read-only", action="store_true",
                        help="with --verify-scope, emit structured JSON without updating the change record")
    parser.add_argument("--focus-status", action="store_true", help="read intake only, explain focus eligibility")
    parser.add_argument("--verify-scope", metavar="TASK_ID",
                        help="after a change + refresh: re-analyse the approved seeds on the changed code; exit 4 when "
                             "files/services/consumers/gates/risk grew beyond the manifest (then --amend)")
    parser.add_argument("--check-plan", metavar="TASK_ID",
                        help="after the plan is written: check that every file a step names exists and is in scope, "
                             "every acceptance criterion has a step, and named symbols are in the code; writes "
                             "`### Plan check` into change.md; exit 4 on a problem")
    parser.add_argument("--id", help="task id (default CR-<date>-<slug>)")
    parser.add_argument("--service", help="primary service (default: inferred)")
    parser.add_argument("--seed", action="append", default=[],
                        help="symbol or field the task touches: update_order, domain.update_order, discount_cents, billing:create_invoice")
    parser.add_argument("--type", choices=["feature", "bug", "refactor", "config", "change"], help="override task type")
    parser.add_argument("--mode", choices=["execute", "analyze"], default="execute")
    parser.add_argument("--expand", action="append", default=[],
                        help="rephrase the task in code/domain terms for semantic search (repeatable); e.g. "
                             "--expand 'reserve stock all-or-nothing' — written by the builder agent")
    parser.add_argument("--semantic", choices=["auto", "on", "off"], default="auto",
                        help="auto: semantic search when name matching finds nothing or --expand is given; "
                             "with brownfield.semantic.required it always runs and `off` is refused")
    parser.add_argument("--discover", action="store_true",
                        help="discovery run: print where the task lands (seeds, semantic candidates, scope size, "
                             "serious unknowns) and write nothing; the next run, without it, writes the manifest "
                             "and change.md")
    parser.add_argument("--out", type=Path, help="output dir (default artifacts/changes/<id>)")
    parser.add_argument("--focus-details", action="store_true", help="include full paths, functional facts and supporting links")
    parser.add_argument("--focus-session", help="live context identifier for verified range reuse")
    parser.add_argument("--source-budget", type=int, help="deliver code with --focus 2, UTF-8 byte ceiling including JSON")
    parser.add_argument("--source-offset", type=int, default=0, help="resume source delivery at this candidate")
    parser.add_argument("--strict-index", action="store_true", help="rehash even on unchanged file metadata")
    parser.add_argument("--discovery-timeout", type=int, metavar="SECONDS", help="deadline for read-only discovery")
    args = parser.parse_args()
    if args.read_only and (not args.verify_scope or args.amend or args.check_plan or args.reserve_files or args.release_files):
        parser.error("--read-only only applies to --verify-scope")
    if args.focus_status and (args.release_files or args.reserve_files or args.triage or args.story or args.focus):
        parser.error("--focus-status requires intake only")
    if args.discovery_timeout is not None and (not args.discover or args.discovery_timeout < 1):
        parser.error("--discovery-timeout requires --discover and a positive number of seconds")
    if args.source_budget is not None and (args.source_budget < 256 or args.focus != 2 or args.focus_details):
        parser.error("--source-budget requires --focus 2, at least 256 bytes and no --focus-details")
    if args.source_offset < 0 or (args.source_offset and not args.source_budget):
        parser.error("--source-offset requires --source-budget and a nonnegative offset")
    if (args.focus_details or args.focus_session) and args.focus != 2:
        parser.error("focus details and session require --focus 2")
    if args.focus is not None and (args.story or args.story_query or args.discover or args.shortlist
                                   or args.seed or args.service):
        parser.error("--focus is a separate read-only search")
    if args.shortlist and (args.discover or args.story or args.seed or args.service or args.semantic=="off"):
        parser.error("--shortlist runs before service selection, seed confirmation or discovery")
    if (args.focus is not None or args.story or args.story_query or args.shortlist) and (args.amend or args.verify_scope or args.check_plan or args.reserve_files
                                           or args.release_files or args.expand or args.triage):
        parser.error("story options are for initial intake or discovery only, without expansions")
    if args.story and (args.story_query or args.discover):
        parser.error("--story is a separate read-only preview")
    if args.story_query and args.semantic == "off":
        parser.error("--story-query needs semantic retrieval")
    if args.scope_proposal and (not (args.task or args.task_file or args.amend) or args.discover or
                                args.verify_scope or args.check_plan or args.triage or args.story or args.shortlist
                                or args.focus is not None):
        parser.error("--scope-proposal requires an initial build or --amend")
    if args.recover_created and not (args.reserve_files and args.reviewed_scope):
        parser.error("--recover-created requires --reserve-files and --reviewed-scope")
    if args.reserve_files is not None or args.release_files is not None:
        task_id = args.reserve_files or args.release_files
        if (not task_id or not re.fullmatch(r"[\w.-]+", task_id) or task_id in (".", "..")
                or bool(args.file) != bool(args.reserve_files)
                or any((args.task, args.task_file, args.triage, args.amend, args.discover, args.verify_scope,
                        args.check_plan, args.reviewed_scope and args.release_files))):
            parser.error("use --reserve-files ID --file PATH [--file PATH ...] or --release-files ID alone")
        try:
            update_reservations(CHANGES / task_id, task_id, args.file, args.reviewed_scope, args.recover_created)
        except (OSError, KeyError, ValueError, RefreshLocked, yaml.YAMLError) as exc:
            parser.error(str(exc))
        print(f"{task_id}: " + (f"reserved {len(args.file)} paths" if args.file else "reservations released"))
        return 0
    if args.file:
        parser.error("--file requires --reserve-files")
    if args.focus_status and (args.amend or args.verify_scope or args.check_plan or args.reserve_files or args.discover):
        parser.error("--focus-status requires intake only")
    if args.triage and (args.amend or args.verify_scope or args.check_plan or args.discover):
        parser.error("--triage runs separately before discovery or verification")
    if args.discover and (args.amend or args.verify_scope or args.check_plan):
        parser.error("--discover is for a first analysis (--task / --task-file): it cannot be combined with "
                     "--amend, --verify-scope or --check-plan")
    if args.reviewed_scope and (not args.verify_scope or not re.fullmatch(r"[a-f0-9]{64}", args.reviewed_scope)):
        parser.error("--reviewed-scope requires --verify-scope and a SHA256 digest")
    if args.verify_scope:
        out = args.out or CHANGES / args.verify_scope
        prior = yaml.safe_load((out / "context-manifest.yaml").read_text(encoding="utf-8"))
        try:
            snapshot = out / "baseline.json"
            result = verify_scope(prior, load_answers(out), load_json(snapshot) if snapshot.exists() else {}, args.reviewed_scope,
                                  (out / CHANGE_DOC).read_text(encoding="utf-8") if (out / CHANGE_DOC).is_file() else None)
        except ValueError as exc:
            parser.error(str(exc))
        if args.read_only:
            print(json.dumps(result, sort_keys=True, default=str))
        else:
            where = write_scope_check(out, result)
            if result.get("blocked"):
                message = f"blocked {result['blocked']}. Resolve these and repeat verification"
            elif result["within_scope"]:
                message = "within approved scope"
            else:
                message = f"SCOPE GREW {result['grew']} -> manifest.py --amend {args.verify_scope} --reason <...>"
            print(f"{args.verify_scope}: {message} -> {where}")
        # Existing callers retain the binary 0/4 contract. JSON readers distinguish blockers.
        if args.read_only and result.get("blocked"):
            return 3 if "refresh" in result["blocked"] else 6
        return 0 if result["within_scope"] else 4
    if args.check_plan:
        out = args.out or CHANGES / args.check_plan
        if not (out / CHANGE_DOC).exists() or not (out / "context-manifest.yaml").exists():
            parser.error(f"{rel(out)} has no {CHANGE_DOC} and context-manifest.yaml: run /build-context first")
        prior = yaml.safe_load((out / "context-manifest.yaml").read_text(encoding="utf-8"))
        # the builder's notes (an escalated workflow) were written after the last build: re-render the two
        # generated blocks from the manifest as it is now, so the summary and `### Workflow` show what applies
        write_change_doc(out / CHANGE_DOC, prior, "")
        result = check_plan((out / CHANGE_DOC).read_text(encoding="utf-8"), prior,
                            lambda p: (ROOT / p).exists(), _symbol_lookup(prior))
        if prior.get("scope_proposal") and result["ok"]:
            digest = scope_proposals.review_digest(prior, load_json(out / "baseline.json"),
                                                   (out / CHANGE_DOC).read_text(encoding="utf-8"))
            print(f"Proposal for external review (approval required): {digest}")
        where = write_plan_check(out, result)
        print(f"{args.check_plan}: " + ("plan check clean" if result["ok"] else
                                        f"{len(result['problems'])} problem(s): " + "; ".join(result["problems"]))
              + f" -> {where}")
        return 0 if result["ok"] else 4
    if not (args.task or args.task_file or args.amend):
        parser.error("provide --task, --task-file, --amend <task-id>, --verify-scope <task-id> or "
                     "--check-plan <task-id>")
    if not args.amend:
        task = args.task if args.task is not None else task_text(args.task_file.read_text(encoding="utf-8"))
        if not task.strip():
            parser.error("empty task")
        slug = "-".join(re.findall(r"[a-z0-9]+", task.lower())[:5]) or "task"
        args.id = args.id or f"CR-{date.today():%Y%m%d}-{slug}"
        try:
            pending, decisions = product_decisions(args.out or CHANGES / args.id)
        except (ValueError, yaml.YAMLError) as exc:
            parser.error(str(exc))
        args.query_text = None
        if args.focus_status:
            _, missing = story.functional_scope(task, load_answers(args.out or CHANGES / args.id))
            print(json.dumps(dict(eligible=not (pending or missing), pending=pending, missing=sorted(missing))))
            return 3 if pending else 0
        if args.story:
            print(story.preview(task, load_answers(args.out or CHANGES / args.id), pending))
            return 3 if pending else 0
        if pending:
            print("Clarify before refresh: " + ", ".join(pending))
            return 3
        if args.focus is not None:
            import focus
            answers = load_answers(args.out or CHANGES / args.id)
            functional = None
            if args.focus == 2:
                functional, missing = story.functional_scope(task, answers)
            else:
                query, missing = story.refine(task, answers, args.focus)
            if missing:
                print(json.dumps({"questions": missing}))
                return 3
            saved = (args.out or CHANGES / args.id) / "context-manifest.yaml"
            prior = load_yaml(saved) if saved.is_file() else {}
            if prior and (prior.get("task", {}).get("id") != args.id or
                          prior["task"].get("objective", "").split("\n\nAccepted product decisions")[0] != task.strip()):
                parser.error("saved manifest belongs to a different story")
            if functional:
                import retrieval
                ledger = retrieval.Ledger(ROOT, args.focus_session, args.id) if args.focus_session else None
                with retrieval.checkout(ROOT, strict=args.strict_index) as snap:
                    packet, reused = retrieval.evidence(snap, args.id, functional, args.semantic, brownfield_config())
                    ranked, reason = packet["rows"], packet["search"]
                    if args.source_budget:
                        result = retrieval.source_view(snap, [*prior.get("edit_evidence", []), *ranked],
                                                       functional["query"], args.source_budget, ledger, args.source_offset)
                    elif args.focus_details:
                        result = dict(advisory=True, functional=functional, search=reason, reused=reused,
                                      activation=packet.get("activation", "configured" if snap.provider.coverage else "off"),
                                      vectors=getattr(snap,"vector_stats",{}), providers=snap.provider.coverage, epoch=snap.epoch, reindexed=len(snap.changed), review=ranked,
                                      prior=focus.packet(prior, [], 8))
                    else:
                        # Keep conditional supplements visible even when all
                        # ordinary shortlist slots or prior pointers are used.
                        limit = max(8, len(ranked)) + min(8, len(prior.get("edit_evidence") or []))
                        result = focus.compact(focus.packet(prior, ranked, limit)["review"], snap.docs, reason, ledger)
                print(retrieval.render(result))
                return 0
            else:
                tracked = set(git("ls-files", "-z").split("\0")) - {""} if has_git() else set()
                paths = (p for p in product_files() if not is_test_path(p) and (not tracked or p in tracked))
                ranked = focus.Focus(focus.corpus(ROOT, paths)).rank(query)
                result = focus.packet(prior, ranked)
            print(json.dumps(result, separators=(",", ":")))
            return 0
        if args.triage:
            print(f"{args.id}: no open product questions recorded ({len(decisions)} answered)")
            return 0
        if args.story_query:
            confirmed = story.fields(load_answers(args.out or CHANGES / args.id))
            if not confirmed.get("action"):
                print("Clarify before refresh: product:action")
                return 3
            args.query_text = story.search_text(task, confirmed, args.story_query)
        args.original_task = task.strip()
        args.task = args.original_task + ("\n\nAccepted product decisions\n" + "\n".join(decisions) if decisions else "")
    if args.shortlist:
        import semantic_index
        try:
            meta = load_json(semantic_index.INDEX_DIR / "meta.json")
            if refresh_in_progress() or meta.get("source_state_digest") != source_state()["source_state_digest"]:
                raise ValueError("source or snapshot changed, run refresh.py --stale first")
            candidates, reason, _ = semantic_seeds(args.query_text or args.task, [])
            if reason:
                raise ValueError(reason)
            preview = {"review_only": story.shortlist(candidates),
                       "instruction": "Check the source and confirm the intended operation before expansion."}
            cfg = brownfield_config().get("semantic") or {}
            choices = []
            if args.story_query and cfg.get("story_entry") is True:
                terms = intake_terms(args.task, load_answers(args.out or CHANGES / args.id))
                if not any(terms[k] for k in ("identifiers", "apis", "business_rules", "query_params")):
                    result = story_entry(candidates, service_graph(), confirmed["action"],
                                         float(cfg.get("min_dense_score", 0.55)), choices=choices)
                    if result:
                        preview["route_for_review"] = result[1]
                    elif choices:
                        preview["alternatives"] = choices
                        preview["instruction"] = ("Check which records and filters distinguish these operations. "
                                                  "Ask one business question before expanding scope.")
            print(json.dumps(preview, indent=2))
            return 0 if candidates and not choices else 3
        except (ValueError, OSError, ImportError) as exc:
            parser.error(str(exc))
    if args.service and args.service not in registry() and args.service not in common.code_targets():
        parser.error(f"unknown service {args.service}")
    if args.semantic == "off" and semantic_required():
        parser.error("--semantic off is refused: brownfield.semantic.required is true in .claude/config.yaml")
    try:
        if args.discover:
            import time
            started = time.monotonic()
            print("Discovery started. Resolving targets, dependencies and test evidence.", file=sys.stderr, flush=True)
            import threading
            import _thread
            previous = started

            def completed(name):
                nonlocal previous
                now = time.monotonic()
                print(f"Discovery {name} {now - previous:.2f}s", file=sys.stderr, flush=True)
                previous = now

            args.progress = completed
            done = threading.Event()
            expired = threading.Event()

            def report():
                while not done.is_set():
                    elapsed = time.monotonic() - started
                    remaining = args.discovery_timeout - elapsed if args.discovery_timeout else 30
                    if remaining <= 0:
                        expired.set()
                        _thread.interrupt_main()
                        return
                    if done.wait(min(30, remaining)):
                        break
                    print(f"Discovery running {time.monotonic() - started:.0f}s", file=sys.stderr, flush=True)
            watcher = threading.Thread(target=report, daemon=True)
            watcher.start()
            try:
                with common.inspection():
                    result = _build(args, parser)
            except KeyboardInterrupt:
                if not expired.is_set():
                    raise
                print("Discovery deadline reached", file=sys.stderr, flush=True)
                return 124
            finally:
                done.set()
                watcher.join()
            print(f"Discovery finished in {time.monotonic() - started:.2f}s", file=sys.stderr, flush=True)
            return result
        return _build(args, parser)
    except SemanticRequired as exc:
        print(f"error: semantic search is required and could not run: {exc}\n"
              "  fix: run this tool with the toolchain environment's python; `python scripts/setup_toolchain.py "
              "--check` diagnoses it, and a human repairs it by running the script without --check. Then "
              "python tools/context/refresh.py --stale; no manifest was written", file=sys.stderr)
        return 5


def inherit_notes(previous, current):
    """Never reuse authority, generated evidence or notes for a different task."""
    if not previous.get("builder_notes"):
        return
    if any(previous["task"].get(k) != current["task"].get(k) for k in ("id", "objective")):
        raise ValueError("cannot transfer notes to a different task")
    current["builder_notes"] = previous["builder_notes"]
    if any(previous.get(k) != current.get(k) for k in ("files", "supporting_files", "freshness", "seeds")):
        current["notes_require_review"] = True


def _build(args, parser) -> int:

    hashes = None if args.discover else source_state_files()
    revision, scope_changes = 0, []
    def declared(out, previous):
        existing = previous.get("scope_proposal", [])
        source = getattr(args, "scope_proposal", None)
        if not source:
            return existing
        try:
            additions = load_yaml(source)
            if not isinstance(additions, list) or not additions:
                raise ValueError("expected a nonempty list of proposals")
            entries = existing + [item for item in additions if item not in existing]
            return scope_proposals.validate(ROOT, entries, analysis_targets(),
                                            baseline=load_json(out / "baseline.json") if previous else None,
                                            previous=existing)
        except (OSError, ValueError, yaml.YAMLError) as exc:
            parser.error(str(exc))

    previous = {}
    if args.amend:
        task_id = args.amend
        out = args.out or CHANGES / task_id
        prior = yaml.safe_load((out / "context-manifest.yaml").read_text(encoding="utf-8"))
        previous = prior
        task = prior["task"]["objective"]
        service = prior["services"]["primary"]
        kind, mode = prior["task"].get("type"), prior["task"].get("mode", "execute")
        added = sorted(set(args.add_seed) | set(args.seed))
        if not (args.reason or "").strip():
            parser.error("--amend needs a reason, including for dependency-only changes")
        if not (out / "baseline.json").is_file():
            parser.error("missing original baseline, restore it or replan from the original source before amendment")
        original = load_json(out / "baseline.json")
        if original.get("revision") != 0 or not isinstance(original.get("dependencies"), dict) or "files" not in original:
            parser.error("cannot amend without the original pre-edit baseline")
        if not added and not prior["seeds"].get("explicit_seeds"):
            parser.error("--amend needs a confirmed seed")
        explicit = sorted(set(prior["seeds"].get("explicit_seeds", [])) | set(added))
        revision = prior.get("revision", 0) + 1
        scope_changes = list(prior.get("scope_changes", [])) + [{
            "revision": revision, "date": date.today().isoformat(), "reason": args.reason or "(no reason given)",
            "added_seeds": added,
            "from": {"risk": prior["risk"]["level"], "workflow": effective_workflow(prior), "files": len(prior["files"])}}]
        manifest = analyse(task, task_id, service, explicit, kind, mode, args.expand, args.semantic, revision, scope_changes,
                           answers=load_answers(out), input_hashes=hashes, scope_proposal=declared(out, previous))
        if prior.get("builder_notes"):   # keep the agent's escalation: an amend must never relax the workflow
            manifest["builder_notes"] = {**prior["builder_notes"], "carried_from_revision": revision - 1}
        scope_changes[-1]["to"] = {"risk": manifest["risk"]["level"], "workflow": manifest["workflow"]["selected"],
                                   "files": len(manifest["files"])}
    else:
        task, task_id = args.task, args.id
        out = args.out or CHANGES / task_id
        if not args.discover and (out / "context-manifest.yaml").exists():
            previous = load_yaml(out / "context-manifest.yaml")
            if previous.get("revision") or not (out / "baseline.json").is_file():
                parser.error("cannot reset an amendment or snapshot a legacy task after edits. Use --amend or replan under a new ID from clean original sources")
            if previous["task"]["id"] != task_id or previous["task"]["objective"] != task.strip():
                parser.error("an existing baseline belongs to a different task. Use a new task ID")
        declared_type = intake_type(args.task_file.read_text(encoding="utf-8")) if getattr(args, "task_file", None) else None
        if not args.type:
            args.type = declared_type or previous.get("task", {}).get("type")
        manifest = analyse(task, task_id, args.service, args.seed, args.type, args.mode, args.expand, args.semantic,
                           answers=load_answers(out), input_hashes=hashes, story_query=args.query_text,
                           scope_proposal=declared(out, previous),
                           **({"progress": args.progress} if getattr(args, "progress", None) else {}))
        if declared_type and args.type != declared_type:
            manifest.setdefault("intake", {})["type_override"] = {"from": declared_type, "reason": "explicit --type"}
        inherit_notes(previous, manifest)
        if args.story_query:
            manifest["intake"]["story_query_mode"] = args.story_query
    # Reconcile only after independent analysis. Never turn a suggestion into
    # scope, seed, approval or a verified call. Recompute a missing/stale packet
    # on a refined story instead of silently dropping its review obligations.
    answers = load_answers(out)
    title = story.lexical_parts(task, answers)[0] if args.amend else args.original_task
    functional, missing = story.functional_scope(title, answers)
    manifest.setdefault("intake", {})["focus"] = {"eligible": not bool(missing), "missing": sorted(missing or [])}
    focus_status = manifest["intake"]["focus"]
    focus_status.update(status="skipped", reason="missing intake" if missing else "no prepared evidence")
    if previous.get("evidence_review") or answers or (LOCAL_STATE / "retrieval/index.sqlite").is_file():
        if previous.get("evidence_review") and missing:
            parser.error("restore the refined story answers before rebuilding its evidence review")
        if not missing:
            import retrieval
            with retrieval.checkout(ROOT, strict=args.strict_index) as snap:
                packet, _ = retrieval.evidence(snap, task_id, functional, args.semantic, brownfield_config())
                manifest["focus_review"] = retrieval.review(packet, manifest["files"])
                focus_status.update(status="executed", reason="verified retrieval evidence")
                manifest["evidence_review"] = evidence_review.retain(manifest, packet, functional, snap.hashes)
    if args.discover:      # the analysis of a full run, reported instead of written: no folder, baseline or documents
        print(discovery_report(manifest))
        return 0
    out.mkdir(parents=True, exist_ok=True)
    baseline = out / "baseline.json"
    if args.amend:
        manifest["dependency_proposal"] = amendment_proposal(manifest, original, service_graph())
    elif not baseline.exists():
        saved = {"created": date.today().isoformat(), "commit": head_commit(), "files": product_files(hashes),
                 "revision": 0, "dependencies": dependency_counts(service_graph())}
        if manifest.get("scope_proposal"):
            saved["scope_review_required"] = True
            scope_proposals.snapshot(ROOT, manifest, saved["files"])
        with baseline.open("x", encoding="utf-8") as stream:
            json.dump(saved, stream, sort_keys=True)
    manifest_path = out / "context-manifest.yaml"
    payload = ("# Context Manifest — generated by tools/context/manifest.py. Contract between system intelligence and\n"
               "# implementation agents. Agents may add unknowns/conflicts or raise risk; never lower risk or raise confidence.\n"
               + dump_manifest(manifest))
    write_atomic(manifest_path, ae.text_bytes(manifest_path, payload, git, ROOT))
    write_change_doc(out / CHANGE_DOC, manifest, task if args.amend else args.original_task)
    open_questions = write_clarifications(out, manifest)
    rev = f" rev{manifest['revision']}" if manifest["revision"] else ""
    print(f"{task_id}{rev}: must_change={manifest['services']['must_change']} impacted={manifest['services']['impacted']} "
          f"confidence={manifest['confidence']['overall']} risk={manifest['risk']['level']}({manifest['risk']['score']}) "
          f"gates={[g['gate'] for g in manifest['risk']['mandatory_gates']]} "
          f"workflow={manifest['workflow']['selected']} unknowns={len(manifest['unknowns'])} -> {rel(out)}/")
    if manifest["workflow"]["selected"] == "clarify" or manifest["confidence"]["critical_gaps"]:
        print("to raise confidence (most valuable first):")
        for a in manifest["confidence"]["next_actions"][:4]:
            print(f"  - {a['dimension']} {a['score']} (+{a['gain']}) [{a['who']}] {a['do']}")
    if open_questions:
        print(f"open questions for a person: {', '.join(open_questions)} -> {rel(out)}/{CLARIFICATIONS}")
    return 0


if __name__ == "__main__":
    if "--read-only" in sys.argv[1:] or "--focus-status" in sys.argv[1:]:
        sys.exit(main())
    import retrieval_metrics
    phase = "retrieval" if any(arg.split("=")[0] == "--focus" for arg in sys.argv[1:]) else "manifest"
    with retrieval_metrics.measure(phase):
        status = main()
        if status:
            sys.exit(status)
