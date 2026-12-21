"""Repository wiki: navigable HTML pages generated from the context engine, every fact linked to its source.

    python tools/context/wiki.py plan                    # the pages the evidence supports (writes nothing)
    python tools/context/wiki.py build                   # build, validate and publish a generation (HTML)
    python tools/context/wiki.py build --level detailed  # ... with module and flow pages and full tables
    python tools/context/wiki.py status                  # does the published wiki still match the code?
    python tools/context/wiki.py pack --pending          # evidence packs for pages whose explanation is missing/stale
    python tools/context/wiki.py pack services.orders    # ... or for named pages
    python tools/context/wiki.py accept var/wiki/drafts/services.orders.json   # validate + store an explanation
    python tools/context/wiki.py validate                # re-check the published generation against the code
    python tools/context/wiki.py query "where is the discount applied?"       # see wiki_query.py

Pages: an application overview, one page per service (purpose, entry points, modules, module dependencies, data
model, configuration, interactions, business rules, tests, known gaps), module pages for larger services, flow
pages for entry points with call edges, a tests guide, a configuration/contracts guide and the change history.

Two levels (`--level`, or `level:` in config/wiki.yaml; default simple). `simple`: the overview, service pages and
guides only, long tables cut to their first rows, no configuration-key tables, explanations for the overview and
service pages, kept short. `detailed`: every page and table above. `status`, `pack`, `accept` and `validate` use the
level the published wiki was built with unless `--level` is given.
Diagrams are drawn only from recorded edges (service graph, code-graph call / reference edges) and say what kind of
edge they show; a flowchart is never presented as execution order.

Two layers. The deterministic layer (this tool) writes every table, diagram and citation from evidence records
(tools/context/wiki_evidence.py). The explanation layer is written by the documentation agent in wiki mode from an
evidence pack (`pack`), validated (`accept`: every claim cites evidence from the pack, no invented identifiers or
rule ids) and shown as "AI-written" only while the page's evidence fingerprint is unchanged.

The wiki is orientation, never evidence for a change: manifest.py does not read it, it never raises confidence or
widens scope, and it is excluded from every input of the engine. Exit codes: 0 ok / current, 1 build or validation
failed, 2 core context stale (build) or wiki stale / absent (status), 3 another build or a refresh is running.
"""
from __future__ import annotations

import argparse
import json
import re
import shutil
import sys
from collections import Counter, defaultdict
from fnmatch import fnmatch
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from common import (ROOT, data_digest, has_common, load_yaml, openapi_file, refresh_in_progress, registry,  # noqa: E402
                    rel, source_state_files, sql_reach, sql_table, sql_uses, symbol_index, write_atomic)
import wiki_store as store  # noqa: E402
from wiki_evidence import Catalog, module_of, snapshot  # noqa: E402

RENDERER_VERSION = "1"
ASSETS = Path(__file__).resolve().parent / "wiki_assets"
MERMAID = "mermaid-11.17.2.min.js"
LEVELS = ("simple", "detailed")
SIMPLE_ROWS = 10                        # rows a table shows at level simple
SIMPLE_NARRATIVE_KINDS = ("application", "service")
SIMPLE_LIMITS = {"sections": 3, "claims": 10, "claim_chars": 300, "unknowns": 5}   # explanation size, level simple
DEFAULT_POLICY = {
    "level": "simple",                  # simple | detailed (see the module docstring)
    "title": None,                      # site title; default "<folder name> wiki"
    "exclude_pages": [],                # page-id globs never generated, e.g. ["services.gateway.*"]
    "purposes": {},                     # page id -> purpose given to the documentation agent for that page
    "module_pages_min_files": 8,        # a service with at least this many source files gets one page per module
    "flow_depth": 5,                    # call levels followed from an entry point (interface -> impl is a level)
    "max_flow_nodes": 25,
    "max_flow_pages": 40,
    "keep_generations": 3,
    "exclude_paths": [],                # source globs never cited (on top of var/, .git/, secrets, wiki output)
    "narrative_kinds": ["application", "service", "flow"],   # pages `pack --pending` asks explanations for
}
PURPOSES = {
    "application": "Orient a new engineer: what the application does, how its services fit together and where to "
                   "start reading.",
    "service": "Explain what this service is responsible for, how a request moves through its layers, what data it "
               "owns and which documented rules it enforces.",
    "module": "Explain the role of this module and of its main classes.",
    "flow": "Walk through what each entry point does, step by step, using only the call edges and code shown. "
            "Say where the static edges stop being certain.",
}


def policy(level: str | None = None, *, published: bool = False) -> dict:
    """Steering from config/wiki.yaml. Level: `level` (the command line) wins; with `published`, the level the
    current generation was built with comes next, so status and packs describe the wiki that is actually published."""
    path = ROOT / "config" / "wiki.yaml"
    cfg = (load_yaml(path).get("wiki") or {}) if path.exists() else {}
    pol = {**DEFAULT_POLICY, **{k: v for k, v in cfg.items() if v is not None}}
    if not level and published:
        level = (store.current_registry() or {}).get("level")
    pol["level"] = level or pol["level"]
    if pol["level"] not in LEVELS:
        raise SystemExit(f"config/wiki.yaml: level must be one of {', '.join(LEVELS)} (got {pol['level']!r})")
    if pol["level"] == "simple":
        pol["narrative_kinds"] = [k for k in pol["narrative_kinds"] if k in SIMPLE_NARRATIVE_KINDS]
    return pol


def policy_digest(pol: dict) -> str:
    return data_digest({**pol, "renderer": RENDERER_VERSION})


# --------------------------------------------------------------------------- page builder


def cell(text) -> str:
    """Plain text safe inside a Markdown table cell."""
    return re.sub(r"\s+", " ", str(text if text is not None else "")).replace("|", "\\|").replace("`", "'").strip()


def code(text) -> str:
    t = re.sub(r"\s+", " ", str(text)).replace("`", "'").strip()
    return f"`{t}`" if t else ""


def _mlabel(text: str) -> str:
    return re.sub(r"[\"`|<>#;\[\]]", "'", re.sub(r"\s+", " ", str(text))).strip()[:60]


def slug(text: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", text.lower()).strip("-") or "x"


class Page:
    def __init__(self, cat: Catalog, page_id: str, title: str, kind: str, *, parent_id: str | None = None,
                 services: list[str] | None = None, nav_title: str | None = None) -> None:
        self.cat, self.page_id, self.title, self.kind, self.parent_id = cat, page_id, title, kind, parent_id
        self.nav_title = nav_title or title
        self.services = services or []
        self.lines: list[str] = []
        self.local: dict[str, str] = {}       # evidence id -> E-n
        self.selectors: list[dict] = []
        self.diagrams: list[dict] = []

    def use(self, gid: str) -> str:
        if gid not in self.local:
            self.local[gid] = f"E-{len(self.local) + 1}"
        return self.local[gid]

    def cite(self, gid: str, label: str | None = None) -> str:
        rec = self.cat.records[gid]
        if label is None:
            label = f"{Path(rec['path']).name}:{rec['start']}" if rec.get("path") and rec.get("start") else \
                (Path(rec["path"]).name if rec.get("path") else rec["kind"])
        return f"[{cell(label).replace('[', '(').replace(']', ')')}](cite:{self.use(gid)})"

    def add(self, *lines: str) -> None:
        self.lines.extend(lines)

    def table(self, headers: list[str], rows: list[list[str]], *, limit: int | None = None, what: str = "rows") -> None:
        if not rows:
            return
        shown = rows[:limit] if limit else rows
        self.add("| " + " | ".join(headers) + " |", "|" + "---|" * len(headers))
        self.add(*("| " + " | ".join(r) + " |" for r in shown))
        if len(shown) < len(rows):
            self.add("", f"*{len(rows) - len(shown)} more {what} not shown (limit {limit}).*"
                         f"{getattr(self.cat, 'more_hint', '')}")
        self.add("")

    def select(self, kind: str, members, **scope) -> None:
        """A discovery selector: what the page was planned from. Its digest covers every member, so a new API or a
        removed class changes the page fingerprint even when no citation pointed at it."""
        members = sorted(set(members))
        self.selectors.append({"kind": kind, **scope, "count": len(members), "result_digest": data_digest(members)})

    def diagram(self, did: str, nodes: dict[str, str], edges: list[dict], *, direction: str = "LR",
                caption: str = "") -> None:
        """Mermaid flowchart from recorded edges only: edges = [{from, to, label, evidence, dotted}]."""
        if not nodes:
            return
        keys = list(nodes)[:store.MAX_DIAGRAM_NODES]
        ids = {k: f"n{i}" for i, k in enumerate(keys)}
        out = ["```mermaid", f"flowchart {direction}"]
        out += [f'  {ids[k]}["{_mlabel(nodes[k])}"]' for k in keys]
        drawn = []
        for e in edges:
            if e["from"] in ids and e["to"] in ids:
                arrow = "-.->" if e.get("dotted") else "-->"
                label = f'|"{_mlabel(e["label"])}"|' if e.get("label") else ""
                out.append(f"  {ids[e['from']]} {arrow}{label} {ids[e['to']]}")
                self.use(e["evidence"])
                drawn.append({"from": nodes[e["from"]], "to": nodes[e["to"]], "evidence": e["evidence"]})
        out.append("```")
        self.add(*out)
        if caption:
            self.add("", f"*{caption}*")
        if len(keys) < len(nodes):
            self.add("", f"*Diagram limited to {len(keys)} of {len(nodes)} nodes.*")
        self.add("")
        self.diagrams.append({"id": did, "nodes": [nodes[k] for k in keys], "edges": drawn})

    def markdown(self) -> str:
        return "\n".join(self.lines).rstrip() + "\n"

    def fingerprint(self, pol_digest: str) -> str:
        """What the page says, independent of where it says it: evidence ids + content hashes (not line numbers),
        the selectors' member digests, the policy and the renderer version."""
        evidence = sorted((gid, self.cat.records[gid]["hash"]) for gid in self.local)
        return data_digest({"page": self.page_id, "kind": self.kind, "policy": pol_digest, "evidence": evidence,
                            "selectors": self.selectors})

    def evidence(self) -> dict[str, dict]:
        return {gid: self.cat.records[gid] for gid in self.local}


def covers_route(case: dict, entry) -> bool:
    """A QA case covers an entry point when its `Covers` names the route (path template match) or the handler."""
    import test_cases
    for item in case["covers"]:
        ep = test_cases._endpoint(item)
        if ep and ep[0] == entry.route[0] and test_cases._path_matches(entry.route[1], ep[1]):
            return True
        if item.strip().rstrip("()") in (entry.qualname, entry.label()):
            return True
    return False


def percent(value) -> str:
    return f"{round(100 * value)}%" if value is not None else "—"


def page_link(page_id: str, label: str) -> str:
    return f"[{cell(label)}](page:{page_id})"


# --------------------------------------------------------------------------- planning


class Planner:
    def __init__(self, cat: Catalog, pol: dict) -> None:
        self.cat, self.pol = cat, pol
        self.simple = pol["level"] == "simple"
        self.pages: list[Page] = []
        self.module_pages: dict[str, list[tuple[str, str]]] = {}
        self.flow_pages: dict[str, list[tuple[str, str]]] = {}

    def keep(self, page_id: str) -> bool:
        return not any(fnmatch(page_id, g) for g in self.pol["exclude_pages"])

    def limit(self, n: int | None = None) -> int | None:
        """Table row limit: as given at level detailed (None = all), at most SIMPLE_ROWS at level simple."""
        return (min(n, SIMPLE_ROWS) if n else SIMPLE_ROWS) if self.simple else n

    def run(self) -> list[Page]:
        services = [s for s in self.cat.services if self.keep(f"services.{s}")]
        bodies = []
        for service in services:
            if not self.simple:               # module and flow pages only at level detailed
                bodies += self.modules(service)
                bodies += self.flows(service)
        service_pages = [self.service(s) for s in services]
        if has_common() and self.keep("services.common"):
            service_pages.append(self.shared_library())
        guides = [g for g in (self.tests_guide(), self.config_guide(), self.changes()) if g and self.keep(g.page_id)]
        app = self.application(services, guides)
        self.pages = [app] + service_pages + bodies + guides
        ids = {p.page_id for p in self.pages}
        for p in self.pages:              # a page whose parent was excluded hangs under the overview
            if p.parent_id and p.parent_id not in ids:
                p.parent_id = "application"
        return self.pages

    # application ----------------------------------------------------------

    def application(self, services: list[str], guides: list[Page]) -> Page:
        cat = self.cat
        title = self.pol["title"] or f"{ROOT.name} wiki"
        p = Page(cat, "application", title, "application", services=services)
        p.add(f"# {title}", "", "Generated by `tools/context/wiki.py` from the context engine's graphs and indexes. "
              "Every fact links to the source it was taken from: click a citation to see the captured lines. "
              "Sections marked **AI-written** are explanations validated against that evidence; everything else is "
              "generated directly from it.", "")
        if self.simple:
            p.add("*Simple wiki: overview, service pages and guides, long tables shortened. "
                  "`/build-wiki level=detailed` adds module and flow pages and the full tables.*", "")
        p.add("## Services", "")
        rows = []
        for s in services:
            reg = cat.registry_entry(s)
            info = cat.sg.get("services", {}).get(s, {})
            apis = [a for a in cat.sg.get("apis", []) if a["service"] == s]
            owner = (registry().get(s) or {}).get("owner")
            rows.append([page_link(f"services.{s}", s), cell((registry().get(s) or {}).get("description") or
                                                               "*no description recorded*") + " " + p.cite(reg, "registry"),
                         cell(", ".join(info.get("languages") or [])), str(len(apis)),
                         cell(owner if owner and owner != "TBD" else "not recorded")])
        p.select("service_inventory", services)
        p.table(["Service", "Description", "Languages", "APIs", "Owner"], rows)
        p.add("## Service topology", "")
        nodes, edges, detail = self.topology(services)
        if edges and self.simple:
            p.diagram("topology", nodes, edges, caption="Solid: REST calls and gateway routes. Dotted: events (publisher "
                      "to consumer). One arrow per service pair and channel; each service page lists its own edges.")
        elif edges:
            p.diagram("topology", nodes, edges, caption="Solid: REST calls and gateway routes. Dotted: events (publisher "
                      "to consumer). One arrow per service pair and channel; the table lists every edge with the "
                      "service-graph evidence that confirms it (config, contract, static code, runtime traces).")
            p.table(["From", "To", "Channel", "What", "Via", "Evidence"],
                    [[cell(d["from"]), cell(d["to"]), cell(d["channel"]), code(d["what"]), code(d["via"]) or "—",
                      p.cite(d["evidence"], "+".join(d["edge"].get("evidence") or []) or "service graph")]
                     for d in sorted(detail, key=lambda d: (d["from"], d["to"], d["channel"], d["what"]))],
                    limit=80, what="edges")
        else:
            p.add("No REST or event edges between services were found in the declared boundary (config, contracts, "
                  "code conventions, traces). That does not prove there are none: clients or channels that no "
                  "convention preset recognises leave no edge.", "")
        hubs = self.hubs(services, top=5 if self.simple else 10)
        if hubs:
            p.add("## Where to start reading", "", "The most connected classes (call, reference and inheritance edges "
                  "in the code graph). They are usually the core abstractions.", "")
            p.table(["Class", "Service", "Edges", "Source"],
                    [[code(sym.qualname), cell(sym.service), str(n), p.cite(cat.code(sym))] for sym, n in hubs])
        rules = [r for r in cat.rules() if r.get("service") in services or r.get("service") is None]
        if rules:
            p.add("## Business rules", "", f"{len(rules)} documented rules. Each service page lists the code they "
                  "are implemented in.", "")
            p.table(["Rule", "Statement", "Service"], [[p.cite(cat.rule(r), r["id"]), cell(r["rule"]),
                                                         cell(r.get("service") or "unresolved")] for r in rules],
                    limit=self.limit(40), what="rules")
        sections = cat.doc_sections()
        if sections:
            p.add("## Documents", "")
            p.table(["Document", "Section"], [[cell(s["file"]), p.cite(cat.doc(s), s["title"])] for s in sections],
                    limit=self.limit(40), what="sections")
        p.add("## Known gaps", "")
        gaps = self.gaps(services, p)
        p.add(*(gaps or ["- none recorded"]), "")
        p.add("## Guides", "")
        p.add(*(f"- {page_link(g.page_id, g.title)}" for g in guides), "")
        return p

    def topology(self, services: list[str]) -> tuple[dict[str, str], list[dict], list[dict]]:
        """Service nodes, one diagram edge per (from, to, channel) and every underlying service-graph edge (for the
        table under the diagram, each with its own citation)."""
        nodes = {s: s for s in services}
        detail = []
        for e in self.cat.sg.get("edges", []):
            if e["type"] in ("rest", "gateway_route") and e["source"] in nodes and e["target"] in nodes:
                detail.append({"from": e["source"], "to": e["target"],
                               "channel": "REST" if e["type"] == "rest" else "gateway route",
                               "what": (e.get("api") or "").split(":", 1)[-1] or e.get("prefix") or "route",
                               "via": e.get("client") or "", "evidence": self.cat.sg_edge(e), "edge": e})
        for e in self.cat.sg.get("edges", []):
            if e["type"] != "consumes" or e["target"] not in nodes:
                continue
            for pub in (x for x in self.cat.sg["edges"] if x["type"] == "publishes" and x["target"] == e["source"]):
                if pub["source"] in nodes:
                    detail.append({"from": pub["source"], "to": e["target"], "channel": "event", "what": e["source"][6:],
                                   "via": f"{pub.get('symbol') or '?'} -> {e.get('handler') or '?'}",
                                   "evidence": self.cat.sg_edge(e), "edge": e})
                    self.cat.sg_edge(pub)
        grouped: dict[tuple, list] = defaultdict(list)
        for d in detail:
            grouped[(d["from"], d["to"], d["channel"])].append(d)
        edges = []
        for (a, b, channel), items in grouped.items():
            what = sorted({i["what"] for i in items})
            noun = {"event": "events", "REST": "REST calls"}.get(channel, "routes")
            label = what[0] if len(what) == 1 else f"{len(what)} {noun}"
            edges.append({"from": a, "to": b, "label": label, "evidence": items[0]["evidence"], "dotted": channel == "event"})
        return nodes, edges, detail

    def hubs(self, services: list[str], top: int = 10) -> list[tuple]:
        degree: Counter = Counter()
        for s in services:
            for a, b, _ in self.cat.links.get(s, []):
                degree[a] += 1
                degree[b] += 1
        out = []
        for key, n in degree.most_common():
            sym = self.cat.symbol(key)
            if sym is not None and sym.kind == "class" and not sym.is_test:
                out.append((sym, n))
            if len(out) >= top:
                break
        return out

    def gaps(self, services: list[str], p: Page) -> list[str]:
        cat, out = self.cat, []
        for c in cat.sg.get("checks", []):
            out.append(f"- **{cell(c.get('severity'))}** {cell(c.get('message'))} {p.cite(cat.check(c), 'service graph')}")
        tbd = [s for s in services if (registry().get(s) or {}).get("owner") in (None, "", "TBD")]
        if tbd:
            out.append(f"- No owner recorded for: {cell(', '.join(tbd))} (`config/services.yaml`).")
        for target, files in cat.unparsed.items():
            if files:
                out.append(f"- {len(files)} file(s) in {cell(target)} could not be parsed and are not in the graphs.")
        for target in cat.missing_graphs:
            out.append(f"- {cell(target)} has no code graph: run `/refresh-context`.")
        return out

    # services -------------------------------------------------------------

    def service(self, s: str) -> Page:
        cat = self.cat
        p = Page(cat, f"services.{s}", f"{s} service", "service", parent_id="application", services=[s], nav_title=s)
        cfg = registry().get(s) or {}
        info = cat.sg.get("services", {}).get(s, {})
        reg = cat.registry_entry(s)
        p.add(f"# {s} service", "")
        p.add("## Purpose", "", f"{cell(cfg.get('description') or 'No description is recorded in the service registry.')} "
              f"{p.cite(reg, 'config/services.yaml')}", "")
        package = f", package `{cell(cfg['package'])}`" if cfg.get("package") else ""
        facts = [f"- Source: `{cell(cfg.get('path') or s)}`{package}"]
        if info.get("languages"):
            facts.append(f"- Languages: {cell(', '.join(info['languages']))}; frameworks recognised: "
                         f"{cell(', '.join(info.get('conventions') or []) or 'none')}")
        owner = cfg.get("owner")
        facts.append(f"- Owner: {cell(owner) if owner and owner != 'TBD' else 'not recorded'}")
        p.add(*facts, "")

        apis = [a for a in cat.sg.get("apis", []) if a["service"] == s]
        p.select("api_inventory", [a["id"] for a in apis], service=s)
        p.add("## Entry points", "")
        if apis:
            rows = []
            for a in apis:
                handler = cat.handler(a)
                rows.append([cell(a["method"]), code(a["path"]),
                             p.cite(cat.code(handler), handler.qualname) if handler else cell(a.get("operation_id") or "—"),
                             cell(a.get("request_schema") or "—"), cell(a.get("response_schema") or "—"),
                             p.cite(cat.api(a), a.get("source") or "code")])
            p.table(["Method", "Path", "Handler", "Request", "Response", "Source"], rows, limit=self.limit(),
                    what="entry points")
            if not openapi_file(s) and all(a.get("source") == "code" for a in apis):
                p.add("*No OpenAPI contract: these APIs were derived from the routes the code declares.*", "")
        else:
            p.add("No HTTP routes were found by the service's convention presets.", "")
        pubs = [e for e in cat.sg.get("edges", []) if e["type"] == "publishes" and e["source"] == s]
        subs = [e for e in cat.sg.get("edges", []) if e["type"] == "consumes" and e["target"] == s]
        p.select("event_inventory", [f"{e['type']}:{e['source']}->{e['target']}" for e in pubs + subs], service=s)
        if pubs or subs:
            p.add("### Events", "")
            p.table(["Direction", "Topic", "Code", "Evidence"],
                    [["publishes", code(e["target"][6:]), code(e.get("symbol") or "—"), self.sg_cite(p, e)] for e in pubs] +
                    [["handles", code(e["source"][6:]), code(e.get("handler") or "—"), self.sg_cite(p, e)] for e in subs],
                    limit=self.limit(), what="events")

        syms = cat.symbols(s)
        groups: dict[str, list] = defaultdict(list)
        for sym in syms:
            groups[module_of(s, sym.file)].append(sym)
        p.select("module_inventory", [sym.key for sym in syms], service=s)
        p.add("## Modules", "")
        rows = []
        for mod in sorted(groups):
            members = groups[mod]
            classes = [m for m in members if m.kind == "class"]
            files = sorted({m.file for m in members})
            target = f"services.{s}.{slug(mod)}"
            label = page_link(target, mod) if target in dict(self.module_pages.get(s, [])) else code(mod)
            rows.append([label, str(len(classes)), str(len(members) - len(classes)), str(len(files)),
                         cell(", ".join(c.name for c in classes[:6]) + (" ..." if len(classes) > 6 else ""))])
        p.table(["Module", "Classes", "Functions / methods", "Files", "Main classes"], rows)
        nodes, edges = self.module_edges(s, groups)
        if edges:
            p.add("### Module dependencies", "")
            p.diagram("modules", nodes, edges, caption="Arrows: code in one module calls, references or extends code in "
                      "another (code graph; the number is how many edges). Dotted: every edge is a name-based "
                      "inference. Dependency is not execution order.")

        entities = [(sym, symbol_index(s).tables[sym.name]) for sym in syms
                    if sym.kind == "class" and sym.name in symbol_index(s).tables]
        sql = {t: sql_table(t) for _, t in entities}
        p.select("data_model", [f"{e.key}={t}:{sql[t]}" for e, t in entities], service=s)
        if entities:
            p.add("## Data model", "")
            p.table(["Entity", "Table", "Fields", "Source", "SQL definition", "Used by SQL"],
                    [[code(e.name), code(t), cell(", ".join(list(e.fields)[:10]) + (" ..." if len(e.fields) > 10 else "")),
                      p.cite(cat.code(e)),
                      ", ".join(p.cite(cat.sql(t, loc)) for loc in sql[t]["defined_in"]) or "not in the repo",
                      cell(", ".join(sql[t]["sql_used_by"]) or "—")] for e, t in entities],
                    limit=self.limit(), what="entities")
            if not any(v["defined_in"] for v in sql.values()):
                p.add("No .sql file in the repository creates these tables, so the procedures, views and triggers "
                      "that use them are unknown.", "")

        uses = sql_uses(s)
        p.select("database_access", [f"{u['symbol']}:{u['relation']}:{u['object']}" for u in uses], service=s)
        if uses:
            p.add("## Database access", "", "SQL statements and procedure names in the code that name objects the "
                  "repository's .sql files define. SQL built at run time is not seen.", "")
            p.table(["Code", "Does", "SQL object", "Which touches", "Where"],
                    [[code(u["symbol"]), u["relation"].replace("_", " "), code(u["object"]),
                      cell(", ".join(sql_reach(u["object"])) or "—"), p.cite(cat.sql(u["object"], u["location"]))]
                     for u in uses], limit=self.limit(), what="statements")

        config = [] if self.simple else cat.config(s)      # configuration keys only at level detailed
        if not self.simple:
            p.select("config_inventory", config, service=s)
        if config:
            p.add("## Configuration", "", "Leaf keys of the service's configuration files. Values of secret-looking "
                  "keys are redacted.", "")
            p.table(["Key", "Value", "Profile", "Where"],
                    [[code(cat.records[c]["facts"]["key"]), cell(cat.records[c]["facts"]["value"] or "—"),
                      cell(cat.records[c]["facts"]["profile"] or "default"), p.cite(c)] for c in config],
                    limit=60, what="keys")

        p.add("## Interactions", "")
        inbound = [e for e in cat.sg.get("edges", []) if e["type"] in ("rest", "gateway_route") and e["target"] == s]
        outbound = [e for e in cat.sg.get("edges", []) if e["type"] == "rest" and e["source"] == s]
        own_ui = [e for e in cat.sg.get("edges", []) if e["type"] == "calls_api" and e["source"] == s]
        p.select("interactions", [f"{e['source']}->{e['target']}:{e.get('api')}" for e in inbound + outbound + own_ui],
                 service=s)
        if inbound or outbound or own_ui:
            p.table(["Direction", "Other service", "API", "Client", "Evidence"],
                    [["called by", cell(e["source"]), code((e.get("api") or e.get("prefix") or "").split(":", 1)[-1]),
                      code(e.get("client") or "—"), self.sg_cite(p, e)] for e in inbound] +
                    [["calls", cell(e["target"]), code((e.get("api") or "").split(":", 1)[-1]),
                      code(e.get("client") or "—"), self.sg_cite(p, e)] for e in outbound] +
                    [["UI code calls", "this service", code(e["api"].split(":", 1)[-1]), code(e.get("client") or "—"),
                      self.sg_cite(p, e)] for e in own_ui],
                    limit=self.limit(), what="interactions")
        p.add("Consumers listed here are the ones found in the declared boundary (registered services, contracts, "
              "code conventions, traces). An empty list means none was found, not that none exists.", "")

        rules = [r for r in cat.rules() if r.get("service") == s]
        p.select("rule_inventory", [r["id"] for r in rules], service=s)
        if rules:
            p.add("## Business rules", "")
            rows = []
            for r in rules:
                impl = cat.rule_symbols(r)
                rows.append([p.cite(cat.rule(r), r["id"]), cell(r["rule"]),
                             " ".join(p.cite(cat.code(x), x.qualname) for x in impl[:4]) or
                             cell(r["implemented_in"]) + " *(not resolved to code)*"])
            p.table(["Rule", "Statement", "Implemented in"], rows, limit=self.limit(), what="rules")

        self.tests_section(p, s, syms, apis)
        gaps = []
        if not openapi_file(s):
            gaps.append("- No OpenAPI contract in `contracts/openapi/`: request/response shapes come from code signatures.")
        if not owner or owner == "TBD":
            gaps.append("- No owner recorded: changes to this service run the guarded workflow.")
        if cat.unparsed.get(s):
            gaps.append(f"- {len(cat.unparsed[s])} file(s) could not be parsed: {cell(', '.join(cat.unparsed[s][:5]))}")
        unresolved = [r["id"] for r in rules if not cat.rule_symbols(r)]
        if unresolved:
            gaps.append(f"- Rules not resolved to code: {cell(', '.join(unresolved))}")
        p.add("## Known gaps", "", *(gaps or ["- none recorded"]), "")
        if self.flow_pages.get(s) or self.module_pages.get(s):
            p.add("## Pages", "")
            p.add(*(f"- {page_link(pid, title)}" for pid, title in self.flow_pages.get(s, [])))
            p.add(*(f"- {page_link(pid, title)}" for pid, title in self.module_pages.get(s, [])), "")
        return p

    def sg_cite(self, p: Page, edge: dict) -> str:
        return p.cite(self.cat.sg_edge(edge), "+".join(edge.get("evidence") or []) or "service graph")

    def tests_section(self, p: Page, s: str, syms, apis) -> None:
        cat = self.cat
        nodes = [cat.node(sym) for sym in syms]
        covered = [n["line_coverage"] for n in nodes if n.get("line_coverage") is not None]
        tested = [sym for sym in syms if cat.node(sym).get("tests")]
        test_syms = [t for t in cat.symbols(s, tests=True) if t.is_test]
        p.add("## Tests", "")
        lines = [f"- Test code: {len({t.file for t in test_syms})} files, "
                 f"{sum(1 for t in test_syms if t.kind != 'class')} test functions / methods."]
        if covered:
            lines.append(f"- Line coverage over {len(covered)} symbols with coverage data: "
                         f"{round(100 * sum(covered) / len(covered))}% (average per symbol).")
        else:
            lines.append("- No coverage data recorded (`var/quality/`): run `/refresh-context --tests`.")
        if tested:
            lines.append(f"- {len(tested)} symbols have per-test coverage links.")
        cmd = (registry().get(s) or {}).get("test_command")
        if cmd:
            lines.append(f"- Run: `{cell(cmd)}`")
        p.add(*lines, "")
        cases = cat.cases_for(s)
        p.select("qa_cases", [c["key"] for c in cases], service=s)
        if cases:
            p.add(f"QA test cases linked to this service ({len(cases)}):", "")
            p.table(["Case", "Name", "Covers"], [[p.cite(cat.case(c), c["key"]), cell(c["name"]),
                                                  cell(", ".join(c["covers"][:3]))] for c in cases],
                    limit=self.limit(40), what="cases")

    def module_edges(self, s: str, groups: dict[str, list]) -> tuple[dict[str, str], list[dict]]:
        of = {sym.key: mod for mod, members in groups.items() for sym in members}
        agg: dict[tuple[str, str], list] = defaultdict(list)
        for a, b, link in self.cat.links.get(s, []):
            ma, mb = of.get(a), of.get(b)
            if ma and mb and ma != mb:
                agg[(ma, mb)].append((a, b, link))
        nodes = {m: m for m in sorted({m for pair in agg for m in pair})}
        edges = []
        for (ma, mb), items in sorted(agg.items()):
            a, b, link = sorted(items, key=lambda x: (x[2].get("confidence") != "EXTRACTED", x[0]))[0]
            ev = self.cat.link(self.cat.symbol(a), self.cat.symbol(b), link)
            edges.append({"from": ma, "to": mb, "label": str(len(items)), "evidence": ev,
                          "dotted": all(i[2].get("confidence") == "INFERRED" for i in items)})
        return nodes, edges

    def shared_library(self) -> Page:
        cat = self.cat
        p = Page(cat, "services.common", "Shared library", "service", parent_id="application", services=["common"])
        p.add("# Shared library", "", "Code shared by the services (`brownfield.layout.common_root`).", "")
        syms = cat.symbols("common")
        p.select("module_inventory", [s.key for s in syms], service="common")
        p.table(["Symbol", "Kind", "Source"], [[code(s.qualname), cell(s.kind), p.cite(cat.code(s))]
                                               for s in syms if s.kind == "class" or "." not in s.qualname],
                limit=80, what="symbols")
        return p

    # modules --------------------------------------------------------------

    def modules(self, s: str) -> list[Page]:
        cat = self.cat
        syms = cat.symbols(s)
        if len({x.file for x in syms}) < self.pol["module_pages_min_files"]:
            return []
        groups: dict[str, list] = defaultdict(list)
        for sym in syms:
            groups[module_of(s, sym.file)].append(sym)
        if len(groups) < 2:
            return []
        of = {sym.key: mod for mod, members in groups.items() for sym in members}
        pages = []
        for mod in sorted(groups):
            pid = f"services.{s}.{slug(mod)}"
            if not self.keep(pid):
                continue
            p = Page(cat, pid, f"{mod} ({s})", "module", parent_id=f"services.{s}", services=[s],
                     nav_title=f"Module {mod}")
            members = groups[mod]
            p.select("module_members", [m.key for m in members], service=s, module=mod)
            p.add(f"# Module {mod}", "", f"Part of the {page_link(f'services.{s}', s + ' service')}. "
                  f"{len({m.file for m in members})} files.", "")
            classes = [m for m in members if m.kind == "class"]
            for c in classes:
                p.add(f"## {c.name}", "", f"{code(c.signature or c.qualname)} {p.cite(cat.code(c))}", "")
                if c.docstring:
                    p.add(cell(c.docstring.strip().split('\n\n')[0])[:400], "")
                if c.fields:
                    p.table(["Field", "Type"], [[code(k), code(v)] for k, v in c.fields.items()], limit=30, what="fields")
                methods = [m for m in members if m.kind != "class" and m.qualname.startswith(c.qualname + ".")]
                if methods:
                    p.table(["Method", "Route", "Tests", "Coverage", "Source"],
                            [[code(m.name), code(f"{m.route[0]} {m.route[1]}") if m.route else "—",
                              str(len(cat.node(m).get("tests") or [])),
                              percent(cat.node(m).get("line_coverage")),
                              p.cite(cat.code(m))] for m in methods], limit=60, what="methods")
            funcs = [m for m in members if m.kind == "function"]
            if funcs:
                p.add("## Functions", "")
                p.table(["Function", "Signature", "Route", "Source"],
                        [[code(f.qualname), code(f.signature)[:120], code(f"{f.route[0]} {f.route[1]}") if f.route else "—",
                          p.cite(cat.code(f))] for f in funcs], limit=80, what="functions")
            out_rows, in_rows = [], []
            for a, b, link in cat.links.get(s, []):
                if of.get(a) == mod and of.get(b) not in (None, mod):
                    out_rows.append((a, b, link))
                elif of.get(b) == mod and of.get(a) not in (None, mod):
                    in_rows.append((a, b, link))
            for heading, rows in (("Depends on", out_rows), ("Used by", in_rows)):
                if rows:
                    p.add(f"## {heading}", "")
                    p.table(["From", "Relation", "To", "Evidence"],
                            [[code(cat.symbol(a).qualname), cell(link["relation"]), code(cat.symbol(b).qualname),
                              p.cite(cat.link(cat.symbol(a), cat.symbol(b), link),
                                     "inferred" if link.get("confidence") == "INFERRED" else "static")]
                             for a, b, link in sorted(rows, key=lambda r: (r[0], r[1]))], limit=40, what="edges")
            pages.append(p)
            self.module_pages.setdefault(s, []).append((pid, f"Module {mod}"))
        return pages

    # flows ----------------------------------------------------------------

    def flows(self, s: str) -> list[Page]:
        """One page per entry class / module: its routes and event handlers, each with the code it reaches."""
        cat = self.cat
        entries: dict[str, list] = defaultdict(list)
        for sym in cat.symbols(s):
            node = cat.node(sym)
            if sym.kind != "class" and (sym.route or node.get("handles")):
                group = sym.qualname.split(".")[0] if "." in sym.qualname else Path(sym.file).stem
                entries[group].append(sym)
        pages = []
        for group in sorted(entries)[: self.pol["max_flow_pages"]]:
            pid = f"flows.{s}.{slug(group)}"
            if not self.keep(pid):
                continue
            p = Page(cat, pid, f"{group} flows ({s})", "flow", parent_id=f"services.{s}", services=[s],
                     nav_title=f"{group} flows")
            p.select("entry_points", [e.key for e in entries[group]], service=s, group=group)
            p.add(f"# {group} flows", "", f"Entry points of the {page_link(f'services.{s}', s + ' service')} "
                  f"declared in `{group}`. Each diagram follows static call edges from the code graph up to "
                  f"{self.pol['flow_depth']} levels; dotted arrows are name-based inferences (a call whose receiver "
                  "type was not resolved) or cross-service edges from the service graph. A flowchart shows what an "
                  "entry point can reach, not the order it runs in.", "")
            for entry in sorted(entries[group], key=lambda e: e.start):
                node = cat.node(entry)
                trigger = f"{entry.route[0]} {entry.route[1]}" if entry.route else \
                    "event " + ", ".join(node.get("handles") or [])
                p.add(f"## {trigger}", "", f"Handled by {code(entry.qualname)} {p.cite(cat.code(entry))}", "")
                nodes, edges, steps = self.reach(entry)
                if edges:
                    p.diagram(f"flow-{slug(entry.qualname)}", nodes, edges, direction="LR")
                    p.table(["Caller", "Calls", "Evidence"], [[code(a), code(b), p.cite(ev, kind)] for a, b, ev, kind in steps],
                            limit=40, what="calls")
                else:
                    p.add("No outgoing call edges were recorded for this entry point.", "")
                if entry.route:
                    cases = [c for c in cat.cases_for(s) if covers_route(c, entry)]
                    if cases:
                        p.add("QA cases: " + ", ".join(p.cite(cat.case(c), c["key"]) for c in cases[:12]), "")
            pages.append(p)
            self.flow_pages.setdefault(s, []).append((pid, f"{group} flows"))
        return pages

    def reach(self, entry) -> tuple[dict[str, str], list[dict], list[tuple]]:
        """Code an entry point can reach: call edges, interface -> implementation edges and, at a REST client or an
        event publisher, the service-graph edge to the other service or topic. Bounded by depth and node count."""
        cat = self.cat
        nodes = {entry.key: entry.qualname}
        edges, steps, frontier = [], [], [entry]
        for _ in range(self.pol["flow_depth"]):
            nxt = []
            for sym in frontier:
                for target, link in cat.calls_from(sym):
                    if len(nodes) >= self.pol["max_flow_nodes"] and target.key not in nodes:
                        continue
                    ev = cat.link(sym, target, link)
                    inferred = link.get("confidence") == "INFERRED"
                    if target.key not in nodes:
                        nodes[target.key] = target.qualname
                        nxt.append(target)
                    edges.append({"from": sym.key, "to": target.key, "label": "", "evidence": ev, "dotted": inferred})
                    steps.append((sym.qualname, target.qualname, ev, "inferred" if inferred else "static"))
                for impl, ev in cat.implementations(sym):   # interface method -> the classes implementing it
                    if len(nodes) >= self.pol["max_flow_nodes"] and impl.key not in nodes:
                        continue
                    if impl.key not in nodes:
                        nodes[impl.key] = impl.qualname
                        nxt.append(impl)
                    edges.append({"from": sym.key, "to": impl.key, "label": "implemented by", "evidence": ev})
                    steps.append((sym.qualname, impl.qualname, ev, "implemented by"))
                for e, how in cat.outbound(sym):   # cross-service: a reached REST client or event publisher
                    ev = cat.sg_edge(e)
                    if e["type"] == "rest":
                        key, label, what = f"api:{e['api']}", "REST", f"{e['target']} {e['api'].split(':', 1)[-1]}"
                        nodes.setdefault(key, f"{e['target']}: {e['api'].split(':', 1)[-1]}")
                    else:
                        key, label, what = e["target"], "publishes", f"event {e['target'][6:]}"
                        nodes.setdefault(key, what)
                    edges.append({"from": sym.key, "to": key, "label": label, "evidence": ev, "dotted": True})
                    steps.append((sym.qualname, what, ev, "service graph" if how == "static" else how))
            frontier = nxt
            if not frontier:
                break
        seen, unique = set(), []
        for e in edges:
            k = (e["from"], e["to"])
            if k not in seen:
                seen.add(k)
                unique.append(e)
        return nodes, unique, list(dict.fromkeys(steps))

    # guides ---------------------------------------------------------------

    def tests_guide(self) -> Page:
        cat = self.cat
        p = Page(cat, "guides.tests", "Tests and quality", "guide", parent_id="application")
        p.add("# Tests and quality", "", "How each service is tested, what coverage data exists and which external "
              "QA test cases the engine links to code.", "")
        rows = []
        for s in cat.services:
            syms = cat.symbols(s)
            tests = [t for t in cat.symbols(s, tests=True) if t.is_test]
            covered = [cat.node(x)["line_coverage"] for x in syms if cat.node(x).get("line_coverage") is not None]
            rows.append([page_link(f"services.{s}", s), str(len({t.file for t in tests})),
                         f"{round(100 * sum(covered) / len(covered))}%" if covered else "no data",
                         code((registry().get(s) or {}).get("test_command") or "default")])
        p.select("test_inventory", [r[0] for r in rows])
        p.table(["Service", "Test files", "Line coverage", "Command"], rows)
        cases, summary = cat.cases()
        if summary:
            p.add("## QA test case sources", "")
            p.table(["Source", "Format", "Cases", "Problems"],
                    [[code(x["path"]), cell(x["format"]), str(x["cases"]), cell("; ".join(x.get("errors") or []) or "—")]
                     for x in summary])
            linked = {c["key"] for s in cat.services for c in cat.cases_for(s)}
            unlinked = [c for c in cases if c["key"] not in linked]
            p.select("qa_unlinked", [c["key"] for c in unlinked])
            p.add(f"{len(linked)} of {len(cases)} cases are linked to a service through their `Covers` field or the "
                  "endpoints in their steps.", "")
            if unlinked:
                p.add("## Cases not linked to code", "")
                p.table(["Case", "Name"], [[p.cite(cat.case(c), c["key"]), cell(c["name"])] for c in unlinked],
                        limit=self.limit(30), what="cases")
        else:
            p.add("No external QA test case sources are configured (`brownfield.test_cases`).", "")
        return p

    def config_guide(self) -> Page:
        cat = self.cat
        p = Page(cat, "guides.config", "Configuration and contracts", "guide", parent_id="application")
        p.add("# Configuration and contracts", "")
        rows = []
        for s in cat.services:
            spec = openapi_file(s)
            files = sorted({cat.records[c]["path"] for c in cat.config(s)})
            rows.append([page_link(f"services.{s}", s), code(rel(spec)) if spec else "none (routes from code)",
                         cell(", ".join(files) or "none found")])
        p.select("contract_inventory", [r[1] for r in rows])
        p.table(["Service", "OpenAPI contract", "Configuration files"], rows)
        events = ROOT / "contracts" / "events.yaml"
        p.add(f"- Event catalogue: {code('contracts/events.yaml') if events.exists() else 'none'}")
        topics = cat.sg.get("topics") or {}
        p.add(f"- Topics in the service graph: {len(topics)}", "")
        if topics:
            p.table(["Topic", "Producer", "Consumers"],
                    [[code(t), cell(i.get("producer") or "—"), cell(", ".join(i.get("consumers") or []) or "none found")]
                     for t, i in sorted(topics.items())], limit=self.limit(60), what="topics")
        files = [rel(f) for f in __import__("common").business_rule_files() if f.exists()]
        p.add(f"- Business-rule tables: {cell(', '.join(files) or 'none')}", "")
        p.add("Configuration values are shown per service; secret-looking keys are always redacted.", "")
        return p

    def changes(self) -> Page | None:
        cat = self.cat
        ids = cat.changes()
        if not ids:
            return None
        p = Page(cat, "changes", "Change history", "guide", parent_id="application")
        p.select("change_inventory", ids)
        p.add("# Change history", "", "Change requests that went through `/build-context` (from their context "
              "manifests).", "")
        p.table(["Task", "Title", "Type", "Workflow", "Risk", "Services", "Evaluated"],
                [[p.cite(i, cat.records[i]["facts"]["task"]), cell(cat.records[i]["facts"]["title"]),
                  cell(cat.records[i]["facts"]["type"]), cell(cat.records[i]["facts"]["workflow"]),
                  cell(cat.records[i]["facts"]["risk"]), cell(", ".join(cat.records[i]["facts"]["services"])),
                  "yes" if cat.records[i]["facts"]["evaluated"] else "no"] for i in ids])
        return p


def plan_pages(pol: dict) -> tuple[Catalog, list[Page]]:
    cat = Catalog(pol["exclude_paths"])
    if pol["level"] == "simple":
        cat.more_hint = " Full list: `/build-wiki level=detailed`."
    planner = Planner(cat, pol)
    return cat, planner.run()


# --------------------------------------------------------------------------- explanation merge


def merge_narrative(p: Page, draft: dict | None, state: str) -> tuple[str, list[dict], list[str]]:
    """The page Markdown with its accepted explanation (if fresh) after the title. Claims cite their evidence."""
    md = p.markdown()
    if state == "stale":
        note = ("> The AI-written explanation of this page was written for earlier evidence and is hidden until it "
                "is regenerated (`/build-wiki`).\n")
        return _after_title(md, note), [], []
    if state != "fresh" or not draft:
        return md, [], []
    out = ["> **AI-written** explanation, validated against the evidence it cites "
           f"({cell(draft.get('generator'))}). Inferences are marked.", ""]
    claims = []
    for section in draft["sections"]:
        out += [f"### {cell(section['heading'])}", ""]
        for c in section["claims"]:
            refs = " ".join(p.cite(r, "source") for r in c["evidence_refs"])
            mark = "*Inferred:* " if c["support"] == "inference" else ""
            out.append(f"- {mark}{c['text'].strip()} {refs}")
            claims.append({"id": c["id"], "text": c["text"], "support": c["support"], "evidence_refs": c["evidence_refs"]})
        out.append("")
    unknowns = draft.get("unknowns") or []
    if unknowns:
        out += ["### Open questions", "", *(f"- {cell(u)}" for u in unknowns), ""]
    return _after_title(md, "\n".join(out)), claims, unknowns


def _after_title(md: str, block: str) -> str:
    lines = md.split("\n")
    idx = next((i for i, l in enumerate(lines) if l.startswith("## ")), len(lines))
    return "\n".join(lines[:idx] + [block.rstrip(), ""] + lines[idx:])


# --------------------------------------------------------------------------- HTML


def _markdown_renderer():
    from markdown_it import MarkdownIt
    return MarkdownIt("commonmark", {"html": False, "linkify": False, "typographer": False}).enable("table")


def to_html(md: str, page_files: dict[str, str]) -> str:
    body = _markdown_renderer().render(md)
    body = re.sub(r'<a href="cite:(E-\d+)">', r'<a href="#\1" class="cite" data-cite="\1">', body)
    body = re.sub(r'<a href="page:([a-z0-9._-]+)">',
                  lambda m: f'<a href="{page_files.get(m.group(1), "index.html")}">', body)
    body = re.sub(r'<pre><code class="language-mermaid">(.*?)</code></pre>', r'<pre class="mermaid">\1</pre>',
                  body, flags=re.S)
    return body


def _nav(entries: list[dict]) -> list[dict]:
    children = defaultdict(list)
    for e in entries:
        children[e.get("parent_id")].append(e)

    def tree(parent):
        return [{**e, "children": tree(e["page_id"])} for e in children.get(parent, [])]
    return tree(None)


def _plain(md: str) -> str:
    text = re.sub(r"```.*?```", " ", md, flags=re.S)
    text = re.sub(r"\[([^\]]*)\]\([^)]*\)", r"\1", text)
    return re.sub(r"[#*|`>_-]+", " ", text)


def write_site(gen_dir: Path, entries: list[dict], pages: dict[str, tuple[str, dict]], meta: dict) -> None:
    from jinja2 import Environment, FileSystemLoader, select_autoescape
    env = Environment(loader=FileSystemLoader(str(ASSETS / "templates")), autoescape=select_autoescape(["html"]))
    template = env.get_template("page.html")
    site = gen_dir / "site"
    site.mkdir(parents=True, exist_ok=True)
    for name in ("wiki.css", "wiki.js"):
        shutil.copyfile(ASSETS / name, site / name)
    assets = store.WIKI / "assets"
    if not (assets / MERMAID).exists():
        assets.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(ASSETS / MERMAID, assets / MERMAID)
        shutil.copyfile(ASSETS / "MERMAID-LICENSE", assets / "MERMAID-LICENSE")
    files = {e["page_id"]: e["file"] for e in entries}
    nav = _nav(entries)
    search = []
    for e in entries:
        md, record = pages[e["page_id"]]
        headings = re.findall(r"(?m)^#{2,3} (.+)$", md)
        search.append({"page": e["file"], "title": e["title"], "headings": headings[:30],
                       "text": re.sub(r"\s+", " ", _plain(md))[:1500]})
        cites = {local: {k: record["evidence"][gid].get(k) for k in
                         ("id", "kind", "path", "start", "end", "symbol", "resolution", "excerpt", "truncated")}
                 for local, gid in record["citations"].items()}
        page_html = template.render(title=e["title"], site_title=meta["site_title"], body=to_html(md, files),
                                    nav=nav, current=e["page_id"], meta=meta, entry=e, mermaid=MERMAID,
                                    evidence=script_json(cites))
        (site / e["file"]).write_text(page_html, encoding="utf-8")
    (site / "search-index.js").write_text("window.WIKI_SEARCH = " + script_json(search) + ";\n", encoding="utf-8")


def script_json(value) -> str:
    """JSON safe inside a <script> element: no `<` survives, so source text cannot close the element."""
    return json.dumps(value).replace("<", "\\u003c")


# --------------------------------------------------------------------------- commands


def core_freshness() -> dict:
    """The engine's own freshness (refresh.py --check, coverage not required): the wiki is built only from fresh
    graphs and indexes, so its facts are never older than the code they cite."""
    import refresh
    report = refresh.status(refresh.targets())
    stale = sorted(n for n, i in report.items() if (i.get("state") or i.get("code_graph")) != "fresh")
    return {"state": "stale" if stale else "fresh", "stale": stale}


def _page_entry(p: Page, fp: str, nstate: str, ndigest: str | None) -> dict:
    """Registry entry. `input_fingerprint` ignores line numbers (an explanation stays valid when code only moves);
    `markdown_digest` does not, so moved lines still republish the page with corrected citations."""
    return {"page_id": p.page_id, "title": p.title, "nav_title": p.nav_title, "parent_id": p.parent_id, "kind": p.kind,
            "services": p.services,
            "file": "index.html" if p.page_id == "application" else f"{p.page_id}.html", "input_fingerprint": fp,
            "markdown_digest": data_digest([p.markdown(), {g: (r["start"], r["end"], r["excerpt"])
                                                           for g, r in p.evidence().items()}]),
            "narrative": nstate, "narrative_digest": ndigest, "evidence_count": len(p.local)}


def build(pol: dict, *, allow_stale: bool = False, force: bool = False) -> int:
    core = core_freshness()
    if core["state"] != "fresh" and not allow_stale:
        print(f"STALE: the context engine is not fresh ({', '.join(core['stale'])}). Run /refresh-context "
              "(python tools/context/refresh.py --stale) first; the wiki is built only from fresh evidence.")
        return 2
    if refresh_in_progress():
        print("BLOCKED: a refresh is running; build the wiki after it finishes")
        return 3
    try:
        with store.build_lock():
            for attempt in (1, 2):
                result = _build_once(pol, core, force)
                if result != "retry":
                    return result
                print(f"inputs changed while the wiki was built (attempt {attempt}/2)")
            print("FAILED: inputs kept changing during the build; stop editing and run it again")
            return 1
    except store.Locked as exc:
        print(f"BLOCKED: {exc}")
        return 3


def _build_once(pol: dict, core: dict, force: bool):
    snap, before = snapshot()
    cat, pages = plan_pages(pol)
    pd = policy_digest(pol)
    prev = store.current_registry()
    prev_pages = {e["page_id"]: e for e in (prev or {}).get("pages", [])}
    entries, rendered = [], {}
    for p in pages:
        fp = p.fingerprint(pd)
        nstate, draft = store.narrative(p.page_id, fp)
        entries.append(_page_entry(p, fp, nstate, data_digest(draft) if draft else None))
    # every page says the same thing with the same citations: keep the generation (its pages record the snapshot
    # they were built from) and record that it was verified against this one, instead of publishing a copy
    unchanged = prev and entries == prev.get("pages") and prev.get("renderer") == RENDERER_VERSION
    if unchanged and not force:
        print(f"wiki is current: generation {prev['generation']} (built at snapshot {prev['snapshot_id']}) "
              f"verified against snapshot {snap['snapshot_id']}")
        write_status_now(pol, cat=cat, pages=pages, snap=snap, core=core)
        return 0
    gen_id = store.generation_id(snap["snapshot_id"])
    tmp = store.GENERATIONS / f".tmp-{gen_id}"
    shutil.rmtree(tmp, ignore_errors=True)
    (tmp / "pages").mkdir(parents=True)
    (tmp / "evidence").mkdir()
    for p, entry in zip(pages, entries):
        nstate, draft = store.narrative(p.page_id, entry["input_fingerprint"])
        md, claims, unknowns = merge_narrative(p, draft, nstate)
        record = {
            "schema_version": store.SCHEMA_VERSION, "page_id": p.page_id, "title": p.title, "parent_id": p.parent_id,
            "kind": p.kind, "services": p.services, "purpose": pol["purposes"].get(p.page_id) or PURPOSES.get(p.kind, ""),
            "source_snapshot_id": snap["snapshot_id"], "verified_snapshot_id": snap["snapshot_id"], "state": "fresh",
            "generation": {"id": gen_id, "renderer": RENDERER_VERSION, "policy_digest": pd,
                           "narrative": {"state": nstate, "generator": (draft or {}).get("generator"),
                                         "prompt_version": (draft or {}).get("prompt_version"),
                                         "accepted_at": (draft or {}).get("accepted_at")}},
            "input_fingerprint": entry["input_fingerprint"], "content_digest": data_digest(md),
            "evidence_refs": sorted(p.local), "citations": {v: k for k, v in p.local.items()},
            "selectors": p.selectors, "diagrams": p.diagrams, "claims": claims, "unknowns": unknowns,
            "evidence": p.evidence(),
        }
        (tmp / "pages" / f"{p.page_id}.md").write_text(md, encoding="utf-8")
        (tmp / "evidence" / f"{p.page_id}.json").write_text(json.dumps(record, indent=1), encoding="utf-8")
        rendered[p.page_id] = (md, record)
    registry_doc = {"schema_version": store.SCHEMA_VERSION, "generation": gen_id, "snapshot_id": snap["snapshot_id"],
                    "snapshot": snap, "core": core, "built_at": store.now(), "renderer": RENDERER_VERSION,
                    "policy_digest": pd, "level": pol["level"], "pages": entries}
    (tmp / "registry.json").write_text(json.dumps(registry_doc, indent=2), encoding="utf-8")
    meta = {"site_title": pol["title"] or f"{ROOT.name} wiki", "generation": gen_id, "snapshot": snap["snapshot_id"],
            "built_at": registry_doc["built_at"], "base_commit": snap["base_commit"] or "no commit",
            "working_tree": snap["working_tree"]}
    write_site(tmp, entries, rendered, meta)
    errors = store.validate_generation(tmp, snap["snapshot_id"], pol["exclude_paths"])
    if errors:
        shutil.rmtree(tmp, ignore_errors=True)
        print("FAILED: the generation did not validate; the previous one stays current")
        print("\n".join(f"  - {e}" for e in errors[:40]))
        return 1
    if source_state_files() != before:
        shutil.rmtree(tmp, ignore_errors=True)
        return "retry"
    store.publish(tmp, gen_id, snap, pol["keep_generations"])
    changed = [e["page_id"] for e in entries
               if any(prev_pages.get(e["page_id"], {}).get(k) != e[k]
                      for k in ("input_fingerprint", "markdown_digest", "narrative", "narrative_digest"))]
    states = Counter(e["narrative"] for e in entries)
    print(f"published generation {gen_id} (snapshot {snap['snapshot_id']}, level {pol['level']}): {len(entries)} pages, "
          f"{len(changed)} changed or new, {len(entries) - len(changed)} unchanged")
    print(f"  explanations: {states.get('fresh', 0)} fresh, {states.get('stale', 0)} stale, {states.get('absent', 0)} absent"
          f"  (optional, costs model tokens: /build-wiki explain=pending)")
    print(f"  open: {rel(store.WIKI / 'index.html')}")
    write_status_now(pol, cat=cat, pages=pages, snap=snap, core=core)
    return 0


def write_status_now(pol: dict, *, cat=None, pages=None, snap=None, core=None) -> dict:
    reg = store.current_registry()
    if reg is None:
        status = {"state": "absent", "checked_at": store.now()}
        store.VAR.mkdir(parents=True, exist_ok=True)
        (store.VAR / "status.json").write_text(json.dumps(status, indent=2), encoding="utf-8")
        return status
    core = core or core_freshness()
    if pages is None:
        snap, _ = snapshot()
        cat, pages = plan_pages(pol)
    pd = policy_digest(pol)
    now = {p.page_id: _page_entry(p, p.fingerprint(pd), "", None) for p in pages}
    old = {e["page_id"]: e for e in reg["pages"]}
    # stale: what the page says changed (its explanation is hidden until rewritten); moved: only cited lines moved
    # (a rebuild corrects the citations and keeps the explanation)
    stale = sorted(pid for pid in now if pid in old and old[pid]["input_fingerprint"] != now[pid]["input_fingerprint"])
    moved = sorted(pid for pid in now if pid in old and pid not in stale
                   and old[pid].get("markdown_digest") != now[pid]["markdown_digest"])
    new = sorted(pid for pid in now if pid not in old)
    removed = sorted(pid for pid in old if pid not in now)
    fresh = core["state"] == "fresh" and not (stale or moved or new or removed)
    status = {"state": "fresh" if fresh else "stale", "checked_at": store.now(), "generation": reg["generation"],
              "generation_snapshot_id": reg["snapshot_id"], "current_snapshot_id": snap["snapshot_id"],
              "verified_snapshot_id": snap["snapshot_id"] if fresh else None, "core": core,
              "stale_pages": stale, "moved_pages": moved, "new_pages": new, "removed_pages": removed}
    store.write_status(status)
    return status


def cmd_status(pol: dict, quiet: bool) -> int:
    status = write_status_now(pol)
    if status["state"] == "absent":
        print("wiki: none published (run /build-wiki)")
        return 2
    if quiet:
        detail = "" if status["state"] == "fresh" else (
            f": {len(status['stale_pages'])} stale, {len(status['moved_pages'])} with moved citations, "
            f"{len(status['new_pages'])} new, {len(status['removed_pages'])} removed page(s)"
            f"{', core context stale' if status['core']['state'] != 'fresh' else ''} -> /build-wiki")
        print(f"wiki: {status['state']} (generation {status['generation']}){detail}")
    else:
        print(json.dumps(status, indent=2))
    return 0 if status["state"] == "fresh" else 2


def cmd_plan(pol: dict) -> int:
    _, pages = plan_pages(pol)
    pd = policy_digest(pol)
    for p in pages:
        nstate, _ = store.narrative(p.page_id, p.fingerprint(pd))
        print(f"{p.page_id:<48} {p.kind:<12} evidence {len(p.local):>4}  explanation {nstate:<7} {p.title}")
    print(f"\n{len(pages)} pages")
    return 0


def cmd_pack(pol: dict, page_ids: list[str], pending: bool) -> int:
    snap, _ = snapshot()
    _, pages = plan_pages(pol)
    pd = policy_digest(pol)
    by_id = {p.page_id: p for p in pages}
    unknown = [pid for pid in page_ids if pid not in by_id]
    if unknown:
        print(f"unknown page(s): {', '.join(unknown)} (see `wiki.py plan`)")
        return 1
    chosen = [by_id[pid] for pid in page_ids] if page_ids else \
        [p for p in pages if pending and p.kind in pol["narrative_kinds"]
         and store.narrative(p.page_id, p.fingerprint(pd))[0] != "fresh"]
    out_dir = store.VAR / "packs"
    for p in chosen:
        pack = {"schema_version": store.SCHEMA_VERSION, "page_id": p.page_id, "title": p.title, "kind": p.kind,
                "purpose": pol["purposes"].get(p.page_id) or PURPOSES.get(p.kind, ""),
                "snapshot_id": snap["snapshot_id"], "input_fingerprint": p.fingerprint(pd),
                "prompt_version": store.PROMPT_VERSION,
                "level": pol["level"],
                "limits": dict(SIMPLE_LIMITS) if pol["level"] == "simple" else
                {"sections": store.MAX_SECTIONS, "claims": store.MAX_CLAIMS,
                 "claim_chars": store.MAX_CLAIM_CHARS, "unknowns": store.MAX_UNKNOWNS},
                "draft_path": rel(store.VAR / "drafts" / f"{p.page_id}.json"),
                "deterministic_markdown": p.markdown(),
                "evidence": [{k: v for k, v in rec.items() if k not in ("verify",)} for rec in p.evidence().values()]}
        write_atomic(out_dir / f"{p.page_id}.json", json.dumps(pack, indent=1))
        print(f"{rel(out_dir / (p.page_id + '.json'))}  ({len(pack['evidence'])} evidence records)")
    if not chosen:
        print("no page needs an explanation")
    return 0


def cmd_accept(pol: dict, drafts: list[Path]) -> int:
    failed = 0
    for path in drafts:
        try:
            draft = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError) as exc:
            print(f"REJECTED {path}: not a readable JSON draft ({exc})")
            failed += 1
            continue
        pack_path = store.VAR / "packs" / f"{draft.get('page_id')}.json"
        if not pack_path.exists():
            print(f"REJECTED {rel(path)}: no pack for page {draft.get('page_id')!r} (run `wiki.py pack` first)")
            failed += 1
            continue
        pack = json.loads(pack_path.read_text(encoding="utf-8"))
        _, pages = plan_pages(pol)
        live = next((p for p in pages if p.page_id == pack["page_id"]), None)
        if live is None or live.fingerprint(policy_digest(pol)) != pack["input_fingerprint"]:
            print(f"REJECTED {rel(path)}: the page's evidence changed since the pack was written; pack it again")
            failed += 1
            continue
        errors = store.accept_draft(draft, pack)
        if errors:
            failed += 1
            print(f"REJECTED {rel(path)}:")
            print("\n".join(f"  - {e}" for e in errors))
        else:
            print(f"accepted {pack['page_id']} -> {rel(store.NARRATIVE / (pack['page_id'] + '.json'))}")
    if not failed:
        print("next: python tools/context/wiki.py build")
    return 1 if failed else 0


def cmd_validate(pol: dict, draft: Path | None) -> int:
    if draft:
        try:
            d = json.loads(draft.read_text(encoding="utf-8"))
        except (OSError, ValueError) as exc:
            print(f"not a readable JSON draft: {exc}")
            return 1
        pack_path = store.VAR / "packs" / f"{d.get('page_id')}.json"
        if not pack_path.exists():
            print(f"no pack for {d.get('page_id')!r}")
            return 1
        errors = store.validate_draft(d, json.loads(pack_path.read_text(encoding="utf-8")))
    else:
        cur = store.current()
        if cur is None:
            print("no published wiki")
            return 2
        errors = store.validate_generation(cur["dir"], cur["snapshot_id"], pol["exclude_paths"])
    print("\n".join(f"  - {e}" for e in errors) if errors else "valid")
    return 1 if errors else 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = parser.add_subparsers(dest="cmd", required=True)
    pl = sub.add_parser("plan")
    b = sub.add_parser("build")
    b.add_argument("--force", action="store_true", help="publish a new generation even when nothing changed")
    b.add_argument("--allow-stale", action="store_true", help=argparse.SUPPRESS)
    s = sub.add_parser("status")
    s.add_argument("--quiet", action="store_true")
    pk = sub.add_parser("pack")
    pk.add_argument("pages", nargs="*")
    pk.add_argument("--pending", action="store_true", help="pages whose explanation is missing or stale")
    a = sub.add_parser("accept")
    a.add_argument("drafts", nargs="+", type=Path)
    v = sub.add_parser("validate")
    v.add_argument("--draft", type=Path)
    for p in (pl, b, s, pk, a, v):
        p.add_argument("--level", choices=LEVELS,
                       help="simple: overview, service pages, guides, short tables; detailed: every page and table "
                            "(default: build uses config/wiki.yaml, the others the published wiki's level)")
    q = sub.add_parser("query")
    q.add_argument("question")
    q.add_argument("--service")
    q.add_argument("--refresh", action="store_true", help="refresh stale inputs and publish the current wiki before querying")
    q.add_argument("-k", type=int, default=8)
    q.add_argument("--out", type=Path)
    q.add_argument("--allow-stale", action="store_true", help="answer from stale context (marked in the result)")
    args = parser.parse_args(argv)
    pol = policy(getattr(args, "level", None), published=args.cmd != "build")
    if args.cmd == "plan":
        return cmd_plan(pol)
    if args.cmd == "build":
        return build(pol, allow_stale=args.allow_stale, force=args.force)
    if args.cmd == "status":
        return cmd_status(pol, args.quiet)
    if args.cmd == "pack":
        if not args.pages and not args.pending:
            parser.error("name pages or use --pending")
        return cmd_pack(pol, args.pages, args.pending)
    if args.cmd == "accept":
        return cmd_accept(pol, args.drafts)
    if args.cmd == "validate":
        return cmd_validate(pol, args.draft)
    if args.refresh:
        import subprocess
        if args.allow_stale:
            parser.error("--refresh cannot be combined with --allow-stale")
        for cmd in ([sys.executable, str(ROOT/"tools/context/refresh.py"), "--stale"],
                    [sys.executable, str(ROOT/"tools/context/wiki.py"), "build", "--level", pol["level"]]):
            code = subprocess.call(cmd, cwd=ROOT, stdout=sys.stderr)
            if code:
                return code
        # Refresh ran outside this interpreter. Clear cached symbols before reading new evidence.
        import wiki_evidence
        wiki_evidence.reset_cache()
    import wiki_query
    return wiki_query.main(args, pol)


if __name__ == "__main__":
    sys.exit(main())
