"""Evidence for the repository wiki (tools/context/wiki.py): snapshot identity, evidence records and citations.

Every fact a wiki page shows is an evidence record built here from what the context engine already computed: the
symbol index and enriched code graphs (code, call edges, tests, coverage, rules), the service graph (APIs, topics,
REST / event edges and the sources that confirm them), the service registry, business-rule tables, document
sections, configuration keys, QA test cases and change manifests. Nothing is inferred here; the wiki adds no
graph edge and no business rule of its own.

A record:

    {id, kind, service, path, symbol, start, end, hash, resolution, facts, excerpt, truncated, verify}

  id          stable, never a line number alone: code:<service>:<file>::<qualname>, api:<api id>, rule:<BR id>,
              doc:<path>#<slug>, config:<path>#<key>, qa:<case key>, sg:<edge>, link:<relation>:<from>-><to>, ...
  hash        of the cited text (CRLF folded), not of its position: lines that only move keep their hash, so the
              page fingerprint (and the explanation written for it) survives a non-semantic edit
  resolution  how the fact was established: parsed, static, inferred (name-based), contract, config, runtime, ...
  verify      "span" when the hash can be re-checked against the file at publication time

Generated wiki output is never an input here (artifacts/, var/ and graphs/ are not source; see is_generated).
"""
from __future__ import annotations

import hashlib
import re
import sys
from collections import defaultdict
from fnmatch import fnmatch
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from common import (CHANGES, GRAPHS, ROOT, Symbol, evaluation_recorded, business_rule_files, business_rule_id_pattern,  # noqa: E402
                    code_targets, config_entries, config_files, data_digest, doc_paths, is_business_rule_file,
                    knowledge_excluded, load_json, load_yaml, package_dir, registry, rel, service_dir, service_prefix,
                    source_state, source_state_files, symbol_index, test_case_sources)

EXCERPT_LINES = 60
# never cited, even when a selector or a hit points at them: local state, VCS internals, secrets, generated output
PROHIBITED = [".git/*", "var/*", ".venv*/*", "*/.env", ".env", "*.pem", "*.key", "*id_rsa*", "artifacts/wiki/*",
              "graphs/wiki/*"]
GENERATED_ROOTS = ("artifacts/wiki/", "var/wiki/", "graphs/wiki/")
LINK_RELATIONS = {"calls", "references", "inherits", "implements"}


def is_generated(path: str) -> bool:
    """Wiki output: never an input to the engine, the corpus, the knowledge base or another wiki page."""
    return any(path.replace("\\", "/").startswith(r) for r in GENERATED_ROOTS)


def prohibited(path: str, extra: list[str] | None = None) -> bool:
    p = path.replace("\\", "/")
    return p.startswith("../") or Path(p).is_absolute() or any(fnmatch(p, g) for g in PROHIBITED + (extra or []))


def text_hash(text: str) -> str:
    return hashlib.sha1(text.replace("\r\n", "\n").encode("utf-8")).hexdigest()[:16]


_LINES: dict[str, tuple[str, ...]] = {}


def file_lines(path: str) -> tuple[str, ...]:
    """Lines of a repo-relative file, read once per build (reset_cache() before a new build)."""
    if path not in _LINES:
        p = ROOT / path
        _LINES[path] = tuple(p.read_text(encoding="utf-8", errors="replace").splitlines()) if p.is_file() else ()
    return _LINES[path]


def reset_cache() -> None:
    _LINES.clear()
    symbol_index.cache_clear()


def span_text(path: str, start: int, end: int | None = None) -> str:
    return "\n".join(file_lines(path)[start - 1:(end or start)])


def current_span_hash(path: str, start: int, end: int | None) -> str | None:
    """Hash of the span as the file is now (uncached): publication re-checks every span it cites."""
    p = ROOT / path
    if not p.is_file():
        return None
    lines = p.read_text(encoding="utf-8", errors="replace").splitlines()
    if start < 1 or (end or start) > len(lines):
        return None
    return text_hash("\n".join(lines[start - 1:(end or start)]))


def _excerpt(text: str) -> tuple[str, bool]:
    lines = text.splitlines()
    return "\n".join(lines[:EXCERPT_LINES]), len(lines) > EXCERPT_LINES


def make(kind: str, rid: str, *, service: str | None = None, path: str | None = None, symbol: str | None = None,
         start: int | None = None, end: int | None = None, resolution: str = "parsed", facts: dict | None = None,
         text: str | None = None, excerpt: str | None = None) -> dict:
    """One evidence record. With `path` + `start` and no `text`, the cited span is read from the file and its hash
    can be re-verified at publication; otherwise the hash covers the facts (or the given text)."""
    verify = None
    if text is None and path and start:
        text = span_text(path, start, end)
        verify = "span"
    if text is None and excerpt is None:   # facts only (a service-graph edge, a check): show them as lines
        excerpt = "\n".join(f"{k}: {', '.join(map(str, v)) if isinstance(v, list) else v}"
                            for k, v in (facts or {}).items() if v not in (None, "", [], {}))
        text = data_digest(facts or {})
    if text is None:
        text = excerpt
    shown, truncated = _excerpt(excerpt if excerpt is not None else text)
    return {"id": rid, "kind": kind, "service": service, "path": path, "symbol": symbol, "start": start,
            "end": end if end else start, "hash": text_hash(text), "resolution": resolution, "facts": facts or {},
            "excerpt": shown, "truncated": truncated, "verify": verify}


def snapshot() -> tuple[dict, dict[str, str]]:
    """Identity of everything the wiki is built from: the source state plus the identity of each graph/index read.
    Returns (snapshot, source-state files) so a build can compare the files before and after it read them."""
    files = source_state_files()
    state = source_state(files)
    graphs = {}
    for target in code_targets():
        path = service_dir(target) / "graphify-out" / "graph.json"
        if path.exists():
            stamp = (load_json(path).get("graph") or {}).get("context_enrichment") or {}
            graphs[target] = {"source_state_digest": stamp.get("source_state_digest"),
                              "config_hash": stamp.get("config_hash"), "enriched_at": stamp.get("enriched_at")}
    sg_path = GRAPHS / "service-graph.json"
    sg = load_json(sg_path).get("inputs_digest") if sg_path.exists() else None
    sem_path = GRAPHS / "semantic" / "meta.json"
    sem = {k: load_json(sem_path).get(k) for k in ("documents", "model", "built_at", "docs_sha256")} \
        if sem_path.exists() else None
    identity = {"source_state_digest": state["source_state_digest"], "graphs": graphs, "service_graph": sg,
                "semantic_index": sem}
    return {"snapshot_id": data_digest(identity), **state, **identity}, files


# --------------------------------------------------------------------------- the catalogue of evidence


def module_of(service: str, file: str) -> str:
    """Module group of a source file: its first folder below the service's source root, or the file stem for files
    directly in it (flat Python packages group by module). A file outside the source root (a script under
    src/main/resources/static/js of a Java service) is grouped by its own folder (`js`)."""
    root = rel(package_dir(service))
    if _outside(root, file):
        return Path(file).parent.name or Path(file).stem
    inner = file[len(root) + 1:] if root not in ("", ".") else file
    prefix = _common_dir(service)
    if prefix and inner.startswith(prefix + "/"):
        inner = inner[len(prefix) + 1:]
    parts = inner.split("/")
    return parts[0] if len(parts) > 1 else Path(parts[0]).stem


_COMMON_DIRS: dict[str, str] = {}


def _outside(root: str, file: str) -> bool:
    """True for a file that is not under the service's source root."""
    return root not in ("", ".") and not file.startswith(root + "/")


def _common_dir(service: str) -> str:
    """Folder prefix every product file under the service's source root shares (com/example/orders for a Java
    service). Files outside the source root do not count: one script under resources/ would otherwise leave no
    shared prefix and collapse every module into `com`."""
    if service not in _COMMON_DIRS:
        root = rel(package_dir(service))
        dirs = []
        for sym in symbol_index(service).product_symbols():
            if _outside(root, sym.file):
                continue
            inner = sym.file[len(root) + 1:] if root not in ("", ".") else sym.file
            dirs.append(inner.split("/")[:-1])
        common: list[str] = []
        for parts in zip(*dirs) if dirs else []:
            if len(set(parts)) != 1:
                break
            common.append(parts[0])
        # keep one level when every file sits in the same folder, so modules stay meaningful
        if dirs and all(len(d) == len(common) for d in dirs):
            common = common[:-1]
        _COMMON_DIRS[service] = "/".join(common)
    return _COMMON_DIRS[service]


class Catalog:
    """Evidence records for one build, keyed by id, plus the indexes pages are planned from."""

    def __init__(self, exclude_paths: list[str] | None = None) -> None:
        reset_cache()
        _COMMON_DIRS.clear()
        self.exclude = list(exclude_paths or [])
        self.records: dict[str, dict] = {}
        sg_path = GRAPHS / "service-graph.json"
        self.sg = load_json(sg_path) if sg_path.exists() else {"services": {}, "apis": [], "edges": [],
                                                               "dependencies": [], "topics": {}, "checks": []}
        self.services = sorted(registry())
        self.targets = code_targets()
        self.nodes: dict[str, dict[str, dict]] = {}       # target -> symbol key -> enriched graph node
        self.links: dict[str, list[tuple[str, str, dict]]] = {}   # target -> (from key, to key, link)
        self.unparsed: dict[str, list[str]] = {}
        self.missing_graphs: list[str] = []
        for target in self.targets:
            self._load_graph(target)
        self._rules = None
        self._cases = None

    # graph ------------------------------------------------------------------

    def _load_graph(self, target: str) -> None:
        index = symbol_index(target)
        self.unparsed[target] = list(index.unparsed)
        path = service_dir(target) / "graphify-out" / "graph.json"
        by_key: dict[str, dict] = {}
        id_to_key: dict[str, str] = {}
        if not path.exists():
            self.missing_graphs.append(target)
            self.nodes[target], self.links[target] = {}, []
            return
        graph = load_json(path)
        base = service_prefix(target)
        syms = {(s.file, s.qualname): s for s in index.symbols}
        for node in graph["nodes"]:
            if not node.get("qualname") or not node.get("source_file"):
                continue
            file = f"{base}{node['source_file']}".replace("\\", "/")
            sym = syms.get((file, node["qualname"]))
            if sym is not None:
                by_key[sym.key] = node
                id_to_key[node["id"]] = sym.key
        links = []
        for link in graph["links"]:
            if link.get("relation") in LINK_RELATIONS and link["source"] in id_to_key and link["target"] in id_to_key:
                a, b = id_to_key[link["source"]], id_to_key[link["target"]]
                if a != b:
                    links.append((a, b, link))
        self.nodes[target], self.links[target] = by_key, links

    def symbols(self, service: str, *, tests: bool = False) -> list[Symbol]:
        index = symbol_index(service)
        return [s for s in index.symbols if (tests or not s.is_test) and not prohibited(s.file, self.exclude)]

    def symbol(self, key: str) -> Symbol | None:
        service = key.split(":", 1)[0]
        return next((s for s in symbol_index(service).symbols if s.key == key), None) if service in self.targets else None

    def node(self, sym: Symbol) -> dict:
        return self.nodes.get(sym.service, {}).get(sym.key, {})

    def calls_from(self, sym: Symbol) -> list[tuple[Symbol, dict]]:
        out = []
        for a, b, link in self.links.get(sym.service, []):
            if a == sym.key and link["relation"] == "calls":
                target = self.symbol(b)
                if target is not None and not target.is_test:
                    out.append((target, link))
        return out

    def implementations(self, sym: Symbol) -> list[tuple[Symbol, str]]:
        """For a method of an interface / base class: the same-named method of each class the code graph records
        as implementing or extending it (a call to `FooService.run` can execute `FooServiceImpl.run`), with the
        evidence id of the implements / inherits edge."""
        if "." not in sym.qualname:
            return []
        owner, name = sym.qualname.rsplit(".", 1)
        owner_key = f"{sym.service}:{sym.file}::{owner}"
        out = []
        for a, b, link in self.links.get(sym.service, []):
            if b == owner_key and link["relation"] in ("implements", "inherits"):
                impl_class = self.symbol(a)
                if impl_class is None or impl_class.is_test:
                    continue
                method = self.symbol(f"{impl_class.key}.{name}")
                if method is not None:
                    out.append((method, self.link(impl_class, self.symbol(owner_key), link)))
        return out

    def outbound(self, sym: Symbol) -> list[tuple[dict, str]]:
        """Service-graph edges leaving the service at this symbol: it is the REST client / event publisher the
        service graph recorded ("static"), or its body names that client's method, e.g. `clients.catalog.get_product`
        for CatalogClient.get_product, whose receiver type the code graph does not resolve ("inferred (name-based)")."""
        out = []
        for e in self.sg.get("edges", []):
            if e["type"] not in ("rest", "publishes") or e["source"] != sym.service:
                continue
            owner = e.get("client") if e["type"] == "rest" else e.get("symbol")
            if not owner:
                continue
            if owner in (sym.qualname, sym.label()):
                out.append((e, "static"))
            elif e["type"] == "rest" and owner.rsplit(".", 1)[-1] in sym.refs and not owner.startswith(sym.qualname):
                out.append((e, "inferred (name-based)"))
        return out

    def callers_of(self, sym: Symbol) -> list[tuple[Symbol, dict]]:
        """Direct callers, product code before tests (tests are evidence of use, not the production path)."""
        out = []
        for a, b, link in self.links.get(sym.service, []):
            if b == sym.key and link["relation"] == "calls":
                source = self.symbol(a)
                if source is not None:
                    out.append((source, link))
        return sorted(out, key=lambda c: c[0].is_test)

    def interfaces_of(self, sym: Symbol) -> list[tuple[Symbol, str]]:
        """The reverse of implementations(): for `FooServiceImpl.run`, the `FooService.run` it implements (callers
        reach the implementation through it), with the evidence id of the implements / inherits edge."""
        if "." not in sym.qualname:
            return []
        owner, name = sym.qualname.rsplit(".", 1)
        owner_key = f"{sym.service}:{sym.file}::{owner}"
        out = []
        for a, b, link in self.links.get(sym.service, []):
            if a == owner_key and link["relation"] in ("implements", "inherits"):
                base = self.symbol(b)
                method = self.symbol(f"{b}.{name}") if base is not None else None
                if method is not None:
                    out.append((method, self.link(self.symbol(owner_key), base, link)))
        return out

    # records ----------------------------------------------------------------

    def _put(self, rec: dict) -> str:
        if rec["path"] and prohibited(rec["path"], self.exclude):
            raise ValueError(f"prohibited path cited: {rec['path']}")
        self.records.setdefault(rec["id"], rec)
        return rec["id"]

    def code(self, sym: Symbol) -> str:
        rid = f"code:{sym.key}"
        if rid in self.records:
            return rid
        node = self.node(sym)
        facts = {"kind": sym.kind, "language": sym.language, "signature": sym.signature,
                 "route": f"{sym.route[0]} {sym.route[1]}" if sym.route else None,
                 "decorators": sym.decorators[:8], "fields": dict(list(sym.fields.items())[:20]),
                 "bases": sym.bases, "docstring": (sym.docstring or "").strip()[:400],
                 "tests": list(node.get("tests") or [])[:20], "line_coverage": node.get("line_coverage"),
                 "business_rules": [r["id"] for r in node.get("business_rules") or []],
                 "is_test": sym.is_test}
        return self._put(make("code", rid, service=sym.service, path=sym.file, symbol=sym.qualname, start=sym.start,
                              end=sym.end, facts=facts))

    def link(self, a: Symbol, b: Symbol, link: dict) -> str:
        rid = f"link:{link['relation']}:{a.key}->{b.key}"
        if rid in self.records:
            return rid
        line = str(link.get("source_location") or "").lstrip("L")
        start = int(line) if line.isdigit() else a.start
        start = start if start <= len(file_lines(a.file)) else a.start
        inferred = link.get("confidence") == "INFERRED"
        return self._put(make("link", rid, service=a.service, path=a.file, symbol=f"{a.qualname} -> {b.qualname}",
                              start=start, resolution="inferred (name-based)" if inferred else "static",
                              facts={"relation": link["relation"], "from": a.qualname, "to": b.qualname,
                                     "confidence": link.get("confidence"),
                                     "confidence_score": link.get("confidence_score")}))

    def registry_entry(self, service: str) -> str:
        rid = f"registry:{service}"
        if rid in self.records:
            return rid
        cfg = registry().get(service) or {}
        path = "config/services.yaml"
        lines = file_lines(path)
        start = next((i for i, l in enumerate(lines, 1) if re.match(rf"^\s+['\"]?{re.escape(service)}['\"]?\s*:", l)), None)
        end = start
        if start:
            indent = len(lines[start - 1]) - len(lines[start - 1].lstrip())
            for i in range(start, len(lines)):
                line = lines[i]
                if line.strip() and len(line) - len(line.lstrip()) <= indent:
                    break
                end = i + 1
        facts = {"description": cfg.get("description"), "owner": cfg.get("owner"), "path": cfg.get("path"),
                 "package": cfg.get("package"), "test_command": cfg.get("test_command") or cfg.get("tests")}
        return self._put(make("registry", rid, service=service, path=path, symbol=service, start=start, end=end,
                              resolution="registry", facts=facts))

    def api(self, api: dict) -> str:
        rid = f"api:{api['id']}"
        if rid in self.records:
            return rid
        facts = {k: api.get(k) for k in ("method", "path", "operation_id", "summary", "request_schema",
                                          "response_schema", "source")}
        path, start, end = None, None, None
        if api.get("location") and ":" in api["location"]:
            path, line = api["location"].rsplit(":", 1)
            start = int(line) if line.isdigit() else None
            handler = self.handler(api)
            if handler is not None and handler.file == path:
                start, end = handler.start, handler.end
        elif api.get("source") == "contract":
            from common import openapi_file
            spec = openapi_file(api["service"])
            path = rel(spec) if spec else None
        if path and start:
            return self._put(make("api", rid, service=api["service"], path=path, symbol=api.get("operation_id"),
                                  start=start, end=end, resolution=api.get("source") or "code", facts=facts))
        return self._put(make("api", rid, service=api["service"], path=path, symbol=api.get("operation_id"),
                              resolution=api.get("source") or "code", facts=facts))

    def handler(self, api: dict) -> Symbol | None:
        """The symbol serving an API: the route the conventions resolved, else the operation id."""
        service = api["service"]
        if service not in self.targets:
            return None
        for sym in symbol_index(service).product_symbols():
            if sym.route and sym.route[0] == api["method"] and sym.route[1] == api["path"]:
                return sym
        op = api.get("operation_id")
        found = symbol_index(service).find(op) if op else []
        return found[0] if found else None

    def sg_edge(self, edge: dict) -> str:
        detail = next((edge[k] for k in ("api", "symbol", "handler", "client", "prefix") if edge.get(k)), "")
        rid = f"sg:{edge['type']}:{edge['source']}->{edge['target']}:{detail}"
        if rid in self.records:
            return rid
        facts = {k: edge.get(k) for k in ("type", "source", "target", "api", "client", "symbol", "handler", "prefix",
                                          "evidence")}
        if edge.get("runtime"):
            facts["runtime"] = {k: v for k, v in edge["runtime"].items() if k != "sample_trace"}
        resolution = "+".join(edge.get("evidence") or []) or "static"
        loc = edge.get("location") or ""
        if ":" in loc and loc.rsplit(":", 1)[1].isdigit() and (ROOT / loc.rsplit(":", 1)[0]).is_file():
            path, line = loc.rsplit(":", 1)
            return self._put(make("service-edge", rid, service=edge["source"] if ":" not in edge["source"] else None,
                                  path=path, start=int(line), resolution=resolution, facts=facts))
        return self._put(make("service-edge", rid, resolution=resolution, facts=facts,
                              service=edge["source"] if ":" not in edge["source"] else edge["target"]))

    def check(self, check: dict) -> str:
        rid = f"check:{check['kind']}:{data_digest(check)[:8]}"
        return self._put(make("service-check", rid, resolution="service graph check", facts=check))

    # business rules ---------------------------------------------------------

    def rules(self) -> list[dict]:
        """Rows of the business-rule tables with their line, implementing service and cited symbols."""
        if self._rules is None:
            import enrich_graph
            by_id = {r["id"]: r for r in enrich_graph.business_rules()}
            row = re.compile(rf"^\s*\|\s*({business_rule_id_pattern()})\s*\|")
            out = []
            for path in business_rule_files():
                if not path.exists():
                    continue
                file = rel(path)
                for n, line in enumerate(file_lines(file), 1):
                    m = row.match(line)
                    if m and m.group(1) in by_id:
                        rule = by_id[m.group(1)]
                        out.append({**rule, "file": file, "line": n})
            self._rules = out
        return self._rules

    def rule(self, rule: dict) -> str:
        rid = f"rule:{rule['id']}"
        return self._put(make("rule", rid, service=rule.get("service"), path=rule["file"], symbol=rule["id"],
                              start=rule["line"], resolution="documented rule",
                              facts={"rule": rule["rule"], "implemented_in": rule["implemented_in"],
                                     "refs": rule["refs"]}))

    def rule_symbols(self, rule: dict) -> list[Symbol]:
        service = rule.get("service")
        if service not in self.targets:
            return []
        index = symbol_index(service)
        return [s for ref in rule["refs"] for s in index.find(ref) if not s.is_test]

    # documents --------------------------------------------------------------

    def doc_sections(self) -> list[dict]:
        """Markdown sections (h1-h3) of the documents the engine reads: docs roots, service docs/ and README.md.
        Business-rule files are cited row by row instead; tooling docs (knowledge_exclude) are left out."""
        out = []
        files = sorted(set(doc_paths()) | ({ROOT / "README.md"} if (ROOT / "README.md").exists() else set()))
        for path in files:
            file = rel(path)
            if not path.exists() or is_generated(file) or knowledge_excluded(path) or is_business_rule_file(path) \
                    or prohibited(file, self.exclude):
                continue
            lines = file_lines(file)
            heads = [i for i, l in enumerate(lines, 1) if re.match(r"^#{1,3} ", l)] or [1]
            if heads[0] != 1:
                heads = [1] + heads
            seen: dict[str, int] = defaultdict(int)
            for j, start in enumerate(heads):
                end = (heads[j + 1] - 1) if j + 1 < len(heads) else len(lines)
                heading = lines[start - 1] if lines else ""
                title = heading.lstrip("# ").strip() if heading.startswith("#") else Path(file).stem
                body = "\n".join(lines[start - 1:end]).strip()
                if len(body) < 40:
                    continue
                slug = re.sub(r"[^a-z0-9]+", "-", title.lower()).strip("-") or "section"
                seen[slug] += 1
                slug = slug if seen[slug] == 1 else f"{slug}-{seen[slug]}"
                mentioned = [s for s in self.services if re.search(rf"\b{re.escape(s)}\b", body)]
                out.append({"file": file, "start": start, "end": end, "title": title, "slug": slug,
                            "services": mentioned})
        return out

    def doc(self, section: dict) -> str:
        rid = f"doc:{section['file']}#{section['slug']}"
        return self._put(make("doc", rid, service=section["services"][0] if len(section["services"]) == 1 else None,
                              path=section["file"], symbol=section["title"], start=section["start"],
                              end=section["end"], resolution="document", facts={"title": section["title"]}))

    # configuration ----------------------------------------------------------

    def sql(self, name: str, location: str) -> str:
        """A line that defines or uses a SQL object (location `path:line`): a CREATE statement graphify found in a
        .sql file, or a SQL statement / procedure name in code."""
        rid = f"sql:{location}:{name}"
        if rid in self.records:
            return rid
        path, line = location.rsplit(":", 1)
        return self._put(make("sql", rid, path=path, start=int(line), facts={"object": name}))

    def config(self, service: str) -> list[str]:
        """Leaf keys of the service's configuration files. Secret-looking values are redacted by config_entries and
        the excerpt is rebuilt from key + value, so a raw secret line is never copied into the wiki."""
        ids = []
        for path in config_files(service):
            file = rel(path)
            if prohibited(file, self.exclude):
                continue
            for entry in config_entries(path):
                key = entry["key"] + (f"@{entry['profile']}" if entry.get("profile") else "")
                shown = f"{entry['key']}: {entry['value'] if entry['value'] is not None else '(block)'}"
                ids.append(self._put(make("config", f"config:{file}#{key}", service=service, path=file,
                                          symbol=entry["key"], start=entry["line"], resolution="config",
                                          facts={"key": entry["key"], "value": entry["value"],
                                                 "profile": entry.get("profile"), "comment": entry.get("comment")},
                                          excerpt=shown)))
        return ids

    # QA test cases ----------------------------------------------------------

    def cases(self) -> tuple[list[dict], list[dict]]:
        """QA cases, one per key: the same case exported twice (Zephyr JSON and its Gherkin feature) is listed once,
        with every file it was found in."""
        if self._cases is None:
            import test_cases
            cases, summary = test_cases.load(test_case_sources(), ROOT, rel)
            by_key: dict[str, dict] = {}
            for case in cases:
                first = by_key.setdefault(case["key"], {**case, "also_in": []})
                if first is not case and first["file"] != case["file"]:
                    first["also_in"].append(case["file"])
                    first["covers"] = list(dict.fromkeys(first["covers"] + case["covers"]))
            natural = lambda k: [int(t) if t.isdigit() else t for t in re.split(r"(\d+)", k)]  # noqa: E731
            self._cases = (sorted(by_key.values(), key=lambda c: (c.get("folder") or "", natural(c["key"]))), summary)
        return self._cases

    def case(self, case: dict) -> str:
        file, _, line = case["file"].partition(":")
        start = int(line) if line.isdigit() else None
        text = f"{case['key']}: {case['name']}" + (f"\nCovers: {', '.join(case['covers'])}" if case["covers"] else "")
        return self._put(make("qa-case", f"qa:{case['key']}", path=file, symbol=case["key"], start=None,
                              resolution="test-management export", excerpt=text,
                              facts={"name": case["name"], "covers": case["covers"][:12], "folder": case.get("folder"),
                                     "priority": case.get("priority"), "line": start,
                                     "also_in": case.get("also_in") or []}))

    def cases_for(self, service: str) -> list[dict]:
        """Cases whose `Covers` names one of the service's APIs or symbols, or whose steps call one of its APIs."""
        import test_cases
        cases, _ = self.cases()
        apis = [(a["method"], a["path"]) for a in self.sg.get("apis", []) if a["service"] == service]
        names = set()
        for sym in self.symbols(service):
            names |= {sym.qualname, sym.name, sym.label()}
        out = []
        for case in cases:
            hit = False
            for item in case["covers"]:
                ep = test_cases._endpoint(item)
                if ep and any(m == ep[0] and test_cases._path_matches(p, ep[1]) for m, p in apis):
                    hit = True
                elif item.strip().rstrip("()") in names:
                    hit = True
            if not hit and not case["covers"]:
                for m, p in test_cases.ENDPOINT.findall(case.get("text") or ""):
                    if any(m == am and test_cases._path_matches(ap, p) for am, ap in apis):
                        hit = True
                        break
            if hit:
                out.append(case)
        return out

    # change history ---------------------------------------------------------

    def changes(self) -> list[str]:
        ids = []
        for path in sorted(CHANGES.glob("*/context-manifest.yaml")) if CHANGES.is_dir() else []:
            try:
                m = load_yaml(path)
            except Exception as exc:   # listed, never hidden: a broken manifest is a finding
                task = path.parent.name
                where = getattr(exc, "problem_mark", None)
                facts = {"task": task, "title": "manifest does not parse" + (f" (line {where.line + 1})" if where else ""),
                         "type": None, "created": None, "workflow": None, "risk": None, "services": [],
                         "evaluated": evaluation_recorded(path.parent), "error": str(exc)[:200]}
                ids.append(self._put(make("change", f"change:{task}", path=rel(path), symbol=task,
                                          resolution="context manifest (unreadable)", facts=facts,
                                          excerpt=f"{task}: {facts['title']}")))
                continue
            task = m.get("task") or {}
            objective = str(task.get("objective") or "").strip().splitlines()
            title = next((l.lstrip("# ").strip() for l in objective if l.strip()), "")
            facts = {"task": task.get("id") or path.parent.name, "title": title, "type": task.get("type"),
                     "created": task.get("created"), "workflow": (m.get("workflow") or {}).get("selected"),
                     "risk": (m.get("risk") or {}).get("level"),
                     "services": (m.get("services") or {}).get("must_change") or [],
                     "evaluated": evaluation_recorded(path.parent)}
            ids.append(self._put(make("change", f"change:{facts['task']}", path=rel(path), symbol=facts["task"],
                                      resolution="context manifest", facts=facts,
                                      excerpt=f"{facts['task']}: {title}")))
        return ids
